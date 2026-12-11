# SPDX-FileCopyrightText: 2025 Lucas S
#
# SPDX-License-Identifier: GPL-3.0-or-later

from contextlib import asynccontextmanager
from typing import AsyncContextManager, AsyncGenerator, Protocol

from jararaca.broker_backend import MessageBrokerBackend
from jararaca.messagebus.interceptors.message_publisher_collector import (
    MessagePublisherCollector,
)
from jararaca.messagebus.publisher import (
    InternalMessagePublisher,
    provide_message_publisher,
)
from jararaca.microservice import AppInterceptor, AppTransactionContext


class MessageBusConnectionFactory(Protocol):

    def provide_connection(self) -> AsyncContextManager[InternalMessagePublisher]: ...


class MessageBusPublisherInterceptor(AppInterceptor):
    """Interceptor that makes a message publisher available to each transaction.

    Messages published during a transaction are flushed to the broker when the
    transaction completes. WebSocket transactions are ignored.
    """

    def __init__(
        self,
        connection_factory: MessageBusConnectionFactory,
        connection_name: str = "default",
        message_scheduler: MessageBrokerBackend | None = None,
        *,
        open_connection_at_end_of_transaction: bool = False,
    ):
        """
        Initialize the ``MessageBusPublisherInterceptor``.

        Args:
            connection_factory: Factory that provides the broker connection used to
            publish.
            connection_name: Name the publisher is registered under, which
            ``use_publisher`` looks up.
            message_scheduler: Backend used to schedule delayed messages.
            open_connection_at_end_of_transaction: When True, messages are collected
            in memory and the connection is only opened once the transaction
            ends, and only if something was published. When False, the
            connection is opened for the flush after the transaction body runs.
        """
        self.connection_factory = connection_factory
        self.connection_name = connection_name
        self.message_scheduler = message_scheduler
        self.open_connection_at_end_of_transaction = (
            open_connection_at_end_of_transaction
        )

    @asynccontextmanager
    async def intercept(
        self, app_context: AppTransactionContext
    ) -> AsyncGenerator[None, None]:
        """Provide the publisher around the transaction and flush it afterwards.

        Args:
            app_context: Context of the transaction being intercepted.
        """
        if app_context.transaction_data.context_type == "websocket":
            yield
            return

        if self.open_connection_at_end_of_transaction:

            collector = MessagePublisherCollector()
            with provide_message_publisher(self.connection_name, collector):
                yield

            if collector.has_messages():
                async with self.connection_factory.provide_connection() as connection:
                    await collector.fill(connection)
                    await connection.flush()
                    return
        else:

            yield

            async with self.connection_factory.provide_connection() as connection:
                with provide_message_publisher(self.connection_name, connection):

                    await connection.flush()
