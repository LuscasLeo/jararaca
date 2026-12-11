# SPDX-FileCopyrightText: 2025 Lucas S
#
# SPDX-License-Identifier: GPL-3.0-or-later

from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Generator, Mapping, TypeVar, Union

from jararaca.reflect.decorators import StackableDecorator

DECORATED = TypeVar("DECORATED", bound=Union[Callable[..., Awaitable[Any]], type])


@dataclass(frozen=True)
class TransactionMetadata:
    """Metadata value available during the current transaction context."""

    value: Any
    """The value of the metadata."""

    inherited_from_controller: bool
    """Whether the metadata was inherited from a parent class."""


metadata_context: ContextVar[Mapping[str, TransactionMetadata]] = ContextVar(
    "metadata_context"
)


def get_metadata(key: str) -> TransactionMetadata | None:
    """Return the ``TransactionMetadata`` for ``key`` in the current context, or None."""
    return metadata_context.get({}).get(key)


def get_metadata_value(key: str, default: Any | None = None) -> Any:
    """Return the value of the metadata ``key`` in the current context.

    Args:
        key: Metadata key.
        default: Returned when the key is not present.
    """
    metadata = get_metadata(key)
    if metadata is None:
        return default
    return metadata.value


def get_all_metadata() -> Mapping[str, TransactionMetadata]:
    """Return all metadata of the current context, by key (empty if none)."""
    return metadata_context.get({})


@contextmanager
def start_transaction_metadata_context(
    metadata: Mapping[str, TransactionMetadata],
) -> Generator[None, Any, None]:
    """Context manager that merges ``metadata`` into the current metadata context.

    The previous context is restored on exit.
    """

    current_metadata = metadata_context.get({})

    token = metadata_context.set({**current_metadata, **metadata})
    try:
        yield
    finally:
        with suppress(ValueError):
            metadata_context.reset(token)


@contextmanager
def start_providing_metadata(
    **metadata: Any,
) -> Generator[None, Any, None]:
    """Context manager that provides metadata values to the current context.

    Keyword arguments become metadata keys (marked as not inherited from the controller)
    and are merged over the metadata already in the context. The previous context is
    restored on exit.

    Example::

        with start_providing_metadata(tenant="acme"):
            get_metadata_value("tenant")  # "acme"
    """

    with start_transaction_metadata_context(
        {
            key: TransactionMetadata(value=value, inherited_from_controller=False)
            for key, value in metadata.items()
        }
    ):
        yield


class SetMetadata(StackableDecorator):
    """Decorator that attaches a key/value metadata pair to a controller or member.

    Metadata set on a controller class is inherited by its members and can be read at
    runtime with ``get_metadata`` / ``get_metadata_value``.

    Example::

        @SetMetadata("requires_auth", True)
        @Get("/me")
        async def me(self) -> User: ...
    """

    def __init__(self, key: str, value: Any) -> None:
        """Initialize the instance.

        Args:
            key: Metadata key.
            value: Metadata value.
        """
        self.key = key
        self.value = value
