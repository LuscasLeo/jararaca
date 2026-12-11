# SPDX-FileCopyrightText: 2025 Lucas S
#
# SPDX-License-Identifier: GPL-3.0-or-later

import logging
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from datetime import tzinfo as _TzInfo
from typing import Any, AsyncGenerator

import aio_pika
import tenacity
from aio_pika.abc import AbstractConnection
from pydantic import BaseModel

from jararaca.broker_backend import MessageBrokerBackend
from jararaca.messagebus.aiopika import gen_routing_key
from jararaca.messagebus.interceptors.publisher_interceptor import (
    MessageBusConnectionFactory,
)
from jararaca.messagebus.publisher import (
    DelayedMessageIdempotencyPayloadPolicy,
    DelayedMessageIdempotencyTimePolicy,
    IMessage,
    InternalMessagePublisher,
)
from jararaca.observability.hooks import record_message_sent, start_message_publish_span
from jararaca.scheduler.types import DelayedMessageData

logger = logging.getLogger(__name__)


class AIOPikaMessagePublisher(InternalMessagePublisher):

    def __init__(
        self,
        channel: aio_pika.abc.AbstractChannel,
        exchange_name: str,
        message_broker_backend: MessageBrokerBackend | None = None,
    ):

        self.channel = channel
        self.exchange_name = exchange_name
        self.message_broker_backend = message_broker_backend
        self.staged_delayed_messages: list[DelayedMessageData] = []
        self.staged_messages: list[IMessage] = []

    async def publish(self, message: IMessage, topic: str) -> None:
        self.staged_messages.append(message)

    async def _publish(self, message: IMessage, topic: str) -> None:
        exchange = await self.channel.get_exchange(self.exchange_name, ensure=False)
        if not exchange:
            logging.warning(f"Exchange {self.exchange_name} not found")
            return
        routing_key = gen_routing_key(message.__class__)

        with start_message_publish_span(
            topic=message.MESSAGE_TOPIC,
            destination=self.exchange_name,
            routing_key=routing_key,
            message_name=type(message).__qualname__,
            message_module=type(message).__module__,
            message_type=message.MESSAGE_TYPE,
            message_category=message.MESSAGE_CATEGORY,
        ) as publish_headers:
            await exchange.publish(
                aio_pika.Message(
                    body=message.model_dump_json().encode(),
                    headers={**publish_headers},
                    delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
                ),
                routing_key=routing_key,
                mandatory=message.MESSAGE_TYPE == "task",
            )

    async def delay(
        self,
        message: IMessage,
        seconds: int,
        *,
        idempotency_key: str | None = None,
        payload_policy: DelayedMessageIdempotencyPayloadPolicy = "ignore",
        time_policy: DelayedMessageIdempotencyTimePolicy = "replace",
    ) -> None:
        if not self.message_broker_backend:
            raise NotImplementedError(
                "Delay is not implemented for AIOPikaMessagePublisher"
            )
        self.staged_delayed_messages.append(
            DelayedMessageData(
                message_topic=message.MESSAGE_TOPIC,
                payload=message.model_dump_json().encode(),
                dispatch_time=int(
                    (datetime.now(tz=None) + timedelta(seconds=seconds)).timestamp()
                ),
                idempotency_key=idempotency_key,
                payload_policy=payload_policy,
                time_policy=time_policy,
            )
        )

    async def schedule(
        self,
        message: IMessage,
        when: datetime,
        timezone: _TzInfo,
        *,
        idempotency_key: str | None = None,
        payload_policy: DelayedMessageIdempotencyPayloadPolicy = "ignore",
        time_policy: DelayedMessageIdempotencyTimePolicy = "replace",
    ) -> None:
        if not self.message_broker_backend:
            raise NotImplementedError(
                "Schedule is not implemented for AIOPikaMessagePublisher"
            )
        self.staged_delayed_messages.append(
            DelayedMessageData(
                message_topic=message.MESSAGE_TOPIC,
                payload=message.model_dump_json().encode(),
                dispatch_time=int(when.timestamp()),
                idempotency_key=idempotency_key,
                payload_policy=payload_policy,
                time_policy=time_policy,
            )
        )

    async def flush(self) -> None:
        for message in self.staged_messages:
            logger.debug(
                f"Publishing message {message.MESSAGE_TOPIC} with payload: {message.model_dump_json()}"
            )
            await self._publish(message, message.MESSAGE_TOPIC)

            # Record metric for sent message
            record_message_sent(
                topic=message.MESSAGE_TOPIC,
                message_type=message.MESSAGE_TYPE,
                message_category=message.MESSAGE_CATEGORY,
            )

        if len(self.staged_delayed_messages) > 0:
            if not self.message_broker_backend:
                raise NotImplementedError(
                    "MessageBrokerBackend is required to publish delayed messages"
                )

            for delayed_message in self.staged_delayed_messages:
                logger.debug(
                    f"Scheduling delayed message {delayed_message.message_topic} with payload: {delayed_message.payload.decode()}"
                )

                with start_message_publish_span(
                    topic=delayed_message.message_topic,
                    destination=delayed_message.target_queue or self.exchange_name,
                    message_id=delayed_message.message_id,
                    mode="delayed",
                    dispatch_time=delayed_message.dispatch_time,
                ) as publish_headers:
                    # The beat worker forwards these headers verbatim when the delay
                    # elapses, so the consumer still links back to this publish moment
                    # rather than to the beat dispatch that merely relayed it.
                    delayed_message.headers = {
                        **(delayed_message.headers or {}),
                        **{
                            key: value
                            for key, value in publish_headers.items()
                            if value is not None
                        },
                    }
                    await self.message_broker_backend.enqueue_delayed_message(
                        delayed_message
                    )

                # Note: For delayed messages, we don't have the full message object,
                # so we can't record complete metrics here. The metric will be recorded
                # when the message is actually dispatched.


class GenericPoolConfig(BaseModel):
    """Configuration of a connection or channel pool.

    Attributes:
        max_size: Maximum number of items the pool holds.
    """

    max_size: int


default_retry = tenacity.retry(
    wait=tenacity.wait_exponential_jitter(initial=1, max=60),
    before_sleep=tenacity.before_sleep_log(logger, logging.WARNING),
)

default_retry_channel = tenacity.retry(
    wait=tenacity.wait_exponential_jitter(initial=1, max=60),
    before_sleep=tenacity.before_sleep_log(logger, logging.WARNING),
    stop=tenacity.stop_after_attempt(5),
)


class AIOPikaConnectionFactory(MessageBusConnectionFactory):
    """Connection factory that publishes through RabbitMQ using ``aio_pika``.

    It opens (optionally pooled) connections and channels, retrying with
    exponential backoff, and hands out a transactional publisher bound to one
    channel.
    """

    def __init__(
        self,
        url: str,
        exchange: str,
        connection_pool_config: GenericPoolConfig | None = None,
        channel_pool_config: GenericPoolConfig | None = None,
        message_broker_backend: MessageBrokerBackend | None = None,
    ):
        """
        Initialize the ``AIOPikaConnectionFactory``.

        Args:
            url: AMQP URL of the broker.
            exchange: Name of the exchange messages are published to.
            connection_pool_config: When given, connections are pooled with this
            configuration instead of being opened on every use.
            channel_pool_config: When given, a channel pool is enabled with this
            configuration.
            message_broker_backend: Backend used to store delayed messages.
        """
        self.url = url
        self.exchange = exchange
        self.message_broker_backend = message_broker_backend
        self.connection_pool: aio_pika.pool.Pool[AbstractConnection] | None = None
        self.channel_pool: aio_pika.pool.Pool[aio_pika.abc.AbstractChannel] | None = (
            None
        )

        if connection_pool_config:

            @default_retry
            async def get_connection() -> AbstractConnection:
                return await aio_pika.connect(self.url)

            self.connection_pool = aio_pika.pool.Pool[AbstractConnection](
                get_connection,
                max_size=connection_pool_config.max_size,
            )

        if channel_pool_config:

            @default_retry_channel
            async def get_channel() -> aio_pika.abc.AbstractChannel:
                async with self.acquire_connection() as connection:
                    return await connection.channel(publisher_confirms=False)

            self.channel_pool = aio_pika.pool.Pool[aio_pika.abc.AbstractChannel](
                get_channel, max_size=channel_pool_config.max_size
            )

    @default_retry
    async def _connect(self) -> AbstractConnection:
        return await aio_pika.connect(self.url)

    @asynccontextmanager
    async def acquire_connection(self) -> AsyncGenerator[AbstractConnection, Any]:
        """Yield a broker connection, from the pool when one is configured.

        A fresh connection is opened (and closed on exit) when there is no pool.
        """
        if not self.connection_pool:
            async with await self._connect() as connection:
                yield connection
        else:

            async with self.connection_pool.acquire() as connection:
                yield connection

    @asynccontextmanager
    async def acquire_channel(
        self,
    ) -> AsyncGenerator[aio_pika.abc.AbstractChannel, Any]:
        """Yield a channel without publisher confirms, retrying on connection failures.

        The retry uses exponential backoff with jitter and has no attempt limit.
        """

        async for attempt in tenacity.AsyncRetrying(
            wait=tenacity.wait_exponential_jitter(initial=1, max=10),
            before_sleep=tenacity.before_sleep_log(logger, logging.WARNING),
            # stop=tenacity.stop_after_attempt(9000),
        ):
            with attempt:

                if not self.connection_pool or not self.channel_pool:
                    async with self.acquire_connection() as connection:
                        yield await connection.channel(publisher_confirms=False)
                else:

                    async with self.connection_pool.acquire() as connection:
                        if not connection.connected.is_set():
                            await connection.connect()

                        async with connection.channel(
                            publisher_confirms=False
                        ) as channel:
                            yield channel
                        # await connection.close()
                if attempt.retry_state.attempt_number > 1:
                    logger.warning(
                        "Later successful connection attempt #%d",
                        attempt.retry_state.attempt_number,
                    )

    @asynccontextmanager
    async def provide_connection(self) -> AsyncGenerator[AIOPikaMessagePublisher, Any]:
        """Yield a publisher bound to a channel with an open AMQP transaction.

        The transaction is committed when the block exits normally and rolled back
        when it raises.
        """

        async with self.acquire_channel() as channel:
            tx = channel.transaction()

            await tx.select()

            try:
                yield AIOPikaMessagePublisher(
                    channel,
                    exchange_name=self.exchange,
                    message_broker_backend=self.message_broker_backend,
                )
                await tx.commit()
            except Exception as e:
                await tx.rollback()
                raise e
