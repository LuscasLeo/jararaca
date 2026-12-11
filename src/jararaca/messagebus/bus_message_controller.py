# SPDX-FileCopyrightText: 2025 Lucas S
#
# SPDX-License-Identifier: GPL-3.0-or-later

from contextlib import contextmanager, suppress
from contextvars import ContextVar
from typing import Any, Generator, Literal, NoReturn, Protocol

MessageDisposition = Literal["ack", "nack", "reject", "retry"]


class MessageDisposed(BaseException):
    """
    Unwinds the handler after it decided the fate of the message itself.

    `retry`, `retry_later`, `nack` and `reject` hand the message back to the broker (or
    schedule a fresh copy of it), so any code that keeps running afterwards is racing
    against a redelivery of the very same message — potentially in another worker,
    concurrently. Raising stops the handler at the point of decision instead.

    It derives from `BaseException` on purpose: a broad `except Exception` around
    business logic must not silently turn a "give this message back" decision into
    "keep going".
    """

    def __init__(self, disposition: MessageDisposition) -> None:
        """
        Initialize the ``MessageDisposed``.

        Args:
            disposition: What the handler decided to do with the message.
        """
        self.disposition: MessageDisposition = disposition
        super().__init__(f"Message disposed by the handler ({disposition})")


class BusMessageController(Protocol):

    @property
    def disposition(self) -> MessageDisposition | None:
        """The disposition applied by the handler, or None while still undecided."""
        ...

    async def ack(self) -> None:
        pass

    async def nack(self) -> NoReturn:
        raise MessageDisposed("nack")

    async def reject(self) -> NoReturn:
        raise MessageDisposed("reject")

    async def retry(self) -> NoReturn:
        raise MessageDisposed("retry")

    async def retry_later(self, delay: int) -> NoReturn:
        raise MessageDisposed("retry")


bus_message_controller_ctxvar = ContextVar[BusMessageController](
    "bus_message_controller"
)


@contextmanager
def provide_bus_message_controller(
    controller: BusMessageController,
) -> Generator[None, Any, None]:
    token = bus_message_controller_ctxvar.set(controller)
    try:
        yield
    finally:
        with suppress(LookupError):
            bus_message_controller_ctxvar.reset(token)


def use_bus_message_controller() -> BusMessageController:
    """Return the controller of the message currently being handled.

    Raises:
        LookupError: If called outside of a message handler.
    """
    return bus_message_controller_ctxvar.get()


async def ack() -> None:
    """Acknowledge the message being handled right away, instead of at handler exit.

    Does not stop the handler. Must be called from inside a message handler.
    """
    controller = use_bus_message_controller()
    await controller.ack()


async def nack() -> NoReturn:
    """Hand the message being handled back to the broker (negative acknowledgement).

    Raises:
        MessageDisposed: Always, to unwind the handler at the point of decision.
    """
    controller = use_bus_message_controller()
    await controller.nack()


async def reject() -> NoReturn:
    """Reject the message being handled without requeueing it.

    Raises:
        MessageDisposed: Always, to unwind the handler at the point of decision.
    """
    controller = use_bus_message_controller()
    await controller.reject()


async def retry() -> NoReturn:
    """Schedule a retry of the message being handled and stop the handler.

    Raises:
        MessageDisposed: Always, to unwind the handler at the point of decision.
    """
    controller = use_bus_message_controller()
    await controller.retry()


async def retry_later(delay: int) -> NoReturn:
    """Schedule a retry of the message being handled after ``delay`` seconds.

    Args:
        delay: Seconds to wait before the message is redispatched.

    Raises:
        MessageDisposed: Always, to unwind the handler at the point of decision.
    """
    controller = use_bus_message_controller()
    await controller.retry_later(delay)
