# SPDX-FileCopyrightText: 2025 Lucas S
#
# SPDX-License-Identifier: GPL-3.0-or-later


import inspect
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Literal, TypeVar, cast, get_args

from jararaca.messagebus.message import INHERITS_MESSAGE_CO, Message, MessageOf
from jararaca.messagebus.publisher import IMessage
from jararaca.reflect.controller_inspect import (
    ControllerMemberReflect,
    inspect_controller,
)
from jararaca.reflect.decorators import (
    FUNC_OR_TYPE_T,
    GenericStackableDecorator,
    StackableDecorator,
)
from jararaca.reflect.helpers import is_generic_alias
from jararaca.scheduler.decorators import ScheduledAction, ScheduledActionData
from jararaca.utils.env_parse_utils import get_env_bool, get_env_int, get_env_str
from jararaca.utils.retry import RetryPolicy

AcceptableHandler = (
    Callable[[Any, MessageOf[Any]], Awaitable[None]]
    | Callable[[Any, Any], Awaitable[None]]
)
MessageHandlerT = TypeVar("MessageHandlerT", bound=AcceptableHandler)

DEFAULT_TIMEOUT = get_env_int("JARARACA_MESSAGEBUS_HANDLER_TIMEOUT")
DEFAULT_NACK_ON_EXCEPTION = get_env_bool(
    "JARARACA_MESSAGEBUS_NACK_ON_EXCEPTION", default=False
)
DEFAULT_AUTO_ACK = get_env_bool("JARARACA_MESSAGEBUS_AUTO_ACK", default=False)
DEFAULT_NACK_DELAY_ON_EXCEPTION = get_env_int(
    "JARARACA_MESSAGEBUS_NACK_DELAY_ON_EXCEPTION"
)

DEFAULT = "DEFAULT"

DEFAULT_MESSAGE_HANDLER_GROUP = (
    get_env_str("JARARACA_MESSAGEBUS_HANDLER_GROUP") or DEFAULT
)

DEFAULT_CHANNEL_ID = get_env_str("JARARACA_MESSAGEBUS_CHANNEL_ID") or DEFAULT


class MessageHandler(GenericStackableDecorator[AcceptableHandler]):
    """Decorator that marks an async controller method as a message bus handler.

    The decorated method must be a coroutine with exactly two parameters
    (``self`` and the message), where the message is annotated either with a
    ``Message`` subclass or with ``MessageOf[YourMessage]``. The enclosing class
    must be decorated with ``MessageBusController`` for the handler to be
    discovered.

    Example::

        @MessageBusController()
        class OrderHandlers:
            @MessageHandler(OrderCreated, timeout=30, nack_on_exception=True)
            async def on_order_created(self, message: MessageOf[OrderCreated]) -> None:
                order = message.payload()
    """

    def __init__(
        self,
        message: type[INHERITS_MESSAGE_CO],
        *,
        timeout: int | None = DEFAULT_TIMEOUT if DEFAULT_TIMEOUT is not False else None,
        exception_handler: Callable[[BaseException], None] | None = None,
        nack_on_exception: bool = DEFAULT_NACK_ON_EXCEPTION,
        nack_delay_on_exception: float = DEFAULT_NACK_DELAY_ON_EXCEPTION or 5.0,
        auto_ack: bool = DEFAULT_AUTO_ACK,
        name: str | None = None,
        retry_config: RetryPolicy | None = None,
        group: str | None = None,
        channel_id: str | None = None,
    ) -> None:
        """
        Initialize the ``MessageHandler``.

        Args:
            message: The ``Message`` subclass this handler consumes.
            timeout: Maximum seconds a single handling may take. Defaults to the
            ``JARARACA_MESSAGEBUS_HANDLER_TIMEOUT`` environment variable, or no
            timeout when it is unset.
            exception_handler: Callback invoked with the exception raised by the
            handler.
            nack_on_exception: Whether an exception raised by the handler makes the
            message be nacked. Defaults to ``JARARACA_MESSAGEBUS_NACK_ON_EXCEPTION``
            (False when unset).
            nack_delay_on_exception: Seconds to wait before the nacked message is
            redelivered. Defaults to ``JARARACA_MESSAGEBUS_NACK_DELAY_ON_EXCEPTION``
            or 5.0.
            auto_ack: Whether the message is acknowledged automatically as soon as
            it is received. Defaults to ``JARARACA_MESSAGEBUS_AUTO_ACK`` (False
            when unset).
            name: Optional name that identifies this handler.
            retry_config: Retry policy applied to failures of this handler.
            group: Handler group used to select which handlers a worker runs.
            Defaults to ``JARARACA_MESSAGEBUS_HANDLER_GROUP`` or ``"DEFAULT"``.
            channel_id: Optional identifier of the channel the handler consumes
            through. Falls back to the worker default when None.
        """
        self.message_type = message

        self.timeout = timeout
        self.exception_handler = exception_handler
        self.nack_on_exception = nack_on_exception
        self.nack_delay_on_exception = nack_delay_on_exception

        self.auto_ack = auto_ack
        self.name = name
        self.retry_config = retry_config
        self.group = group or DEFAULT_MESSAGE_HANDLER_GROUP
        self.channel_id = channel_id

    def __call__(self, subject: MessageHandlerT) -> MessageHandlerT:
        return cast(MessageHandlerT, super().__call__(subject))

    def pre_decorated(self, subject: FUNC_OR_TYPE_T) -> None:
        """Validate the decorated function signature before the decorator is applied.

        Raises:
            RuntimeError: If the signature does not follow the handler contract. See
                ``validate_decorated_fn``.
        """
        MessageHandler.validate_decorated_fn(subject)

    @staticmethod
    def validate_decorated_fn(
        subject: FUNC_OR_TYPE_T,
    ) -> tuple[Literal["WRAPPED", "DIRECT"], type[Message]]:
        """Validates that the decorated function has the correct signature
        the decorated must follow one of the patterns:

        async def handler(self, message: MessageOf[YourMessageType]) -> None:
            ...

        async def handler(self, message: YourMessageType) -> None:
            ...

        """

        if not inspect.iscoroutinefunction(subject):
            raise RuntimeError(
                "Message handler '%s' must be a coroutine function"
                % (subject.__qualname__)
            )

        signature = inspect.signature(subject)

        parameters = list(signature.parameters.values())

        if len(parameters) != 2:
            raise RuntimeError(
                "Message handler '%s' must have exactly two parameters (self, message)"
                % (subject.__qualname__)
            )

        message_param = parameters[1]

        if message_param.annotation is inspect.Parameter.empty:
            raise RuntimeError(
                "Message handler '%s' must have type annotation for the message parameter"
                % (subject.__qualname__)
            )

        annotation_type = message_param.annotation
        mode: Literal["WRAPPED", "DIRECT"]
        if is_generic_alias(annotation_type):

            message_model_type = get_args(annotation_type)[0]

            mode = "WRAPPED"

        else:
            message_model_type = annotation_type

            mode = "DIRECT"

        if not inspect.isclass(message_model_type) or not issubclass(
            message_model_type, Message
        ):
            raise RuntimeError(
                "Message handler '%s' message parameter must be of type 'MessageOf[YourMessageType]' or 'YourMessageType' where 'YourMessageType' is a subclass of 'Message'"
                % (subject.__qualname__)
            )

        return mode, message_model_type


@dataclass(frozen=True)
class MessageHandlerData:
    message_type: type[IMessage]
    spec: MessageHandler
    instance_callable: Callable[..., Awaitable[None]]
    controller_member: ControllerMemberReflect


@dataclass(frozen=True)
class ScheduleDispatchData:
    timestamp: float


SCHEDULED_ACTION_DATA_SET = set[ScheduledActionData]

MESSAGE_HANDLER_DATA_SET = set[MessageHandlerData]


def get_messagebus_member_specs(
    controller_type: type[Any],
) -> list[tuple[str, ControllerMemberReflect, MessageHandler | ScheduledAction]]:
    """
    The message handler and scheduled action specs declared on a controller class,
    read from the class alone, without instantiating it. A member carrying both
    decorators counts as a message handler, as in the messagebus factory, which is
    built on this same reading.
    """
    _, members = inspect_controller(controller_type)

    specs: list[
        tuple[str, ControllerMemberReflect, MessageHandler | ScheduledAction]
    ] = []
    for name, member in members.items():
        message_handler = MessageHandler.get_last(member.member_function)
        if message_handler is not None:
            specs.append((name, member, message_handler))
            continue
        scheduled_action = ScheduledAction.get_last(member.member_function)
        if scheduled_action is not None:
            specs.append((name, member, scheduled_action))
    return specs


class MessageBusController(StackableDecorator):
    """Class decorator that registers a class as a message bus controller.

    Every method of the class (and, by default, of its bases) decorated with
    ``MessageHandler`` or ``ScheduledAction`` is collected so the worker and
    scheduler can dispatch to it.

    Example::

        @MessageBusController()
        class OrderHandlers:
            @MessageHandler(OrderCreated)
            async def on_order_created(self, message: MessageOf[OrderCreated]) -> None:
                ...
    """

    def __init__(
        self,
        *,
        inherit_class_decorators: bool = True,
        inherit_methods_decorators: bool = True,
    ) -> None:
        """
        Initialize the ``MessageBusController``.

        Args:
            inherit_class_decorators: Whether decorators declared on base classes
            are taken into account.
            inherit_methods_decorators: Whether decorators declared on overridden
            base class methods are taken into account.
        """
        self.messagebus_factory: (
            Callable[[Any], tuple[MESSAGE_HANDLER_DATA_SET, SCHEDULED_ACTION_DATA_SET]]
            | None
        ) = None

        self.inherit_class_decorators = inherit_class_decorators
        self.inherit_methods_decorators = inherit_methods_decorators

    def get_messagebus_factory(
        self,
    ) -> Callable[
        [FUNC_OR_TYPE_T], tuple[MESSAGE_HANDLER_DATA_SET, SCHEDULED_ACTION_DATA_SET]
    ]:
        """Return the factory that extracts the handlers and scheduled actions.

        The factory receives a controller instance and returns the set of message
        handlers and the set of scheduled actions declared by it.

        Raises:
            Exception: If the class has not been decorated yet.
        """
        if self.messagebus_factory is None:
            raise Exception("MessageBus factory is not set")
        return self.messagebus_factory

    def post_decorated(self, subject: FUNC_OR_TYPE_T) -> None:
        """Build the messagebus factory for the decorated class."""

        def messagebus_factory(
            instance: FUNC_OR_TYPE_T,
        ) -> tuple[MESSAGE_HANDLER_DATA_SET, SCHEDULED_ACTION_DATA_SET]:
            handlers: MESSAGE_HANDLER_DATA_SET = set()

            schedulers: SCHEDULED_ACTION_DATA_SET = set()

            assert inspect.isclass(
                subject
            ), "MessageBusController can only be applied to classes"

            for name, member, decoration in get_messagebus_member_specs(subject):
                if isinstance(decoration, MessageHandler):

                    if not inspect.iscoroutinefunction(member.member_function):
                        raise Exception(
                            "Message incoming handler '%s' from '%s.%s' must be a coroutine function"
                            % (name, subject.__module__, subject.__qualname__)
                        )

                    handlers.add(
                        MessageHandlerData(
                            message_type=decoration.message_type,
                            spec=decoration,
                            instance_callable=getattr(instance, name),
                            controller_member=member,
                        )
                    )
                else:
                    if not inspect.iscoroutinefunction(member.member_function):
                        raise Exception(
                            "Scheduled action handler '%s' from '%s.%s' must be a coroutine function"
                            % (name, subject.__module__, subject.__qualname__)
                        )
                    instance_callable = getattr(instance, name)

                    schedulers.add(
                        ScheduledActionData(
                            controller_member=member,
                            spec=decoration,
                            callable=instance_callable,
                        )
                    )

            return handlers, schedulers

        self.messagebus_factory = messagebus_factory
