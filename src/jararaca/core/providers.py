# SPDX-FileCopyrightText: 2025 Lucas S
#
# SPDX-License-Identifier: GPL-3.0-or-later

from dataclasses import dataclass
from typing import Any, Callable, Generic, Type, TypeVar

T = TypeVar("T")


@dataclass(frozen=True)
class Token(Generic[T]):
    """Typed key used to register and look up a dependency in the container.

    Tokens let several providers share the same Python type, or bind an interface
    to a concrete value, by distinguishing them by ``name``. They are frozen, so
    they are hashable and safe to use as dictionary keys.

    Example::

        DB_URL = Token(str, "DB_URL")
        ProviderSpec(provide=DB_URL, use_value="postgresql://...")

    Attributes:
        type_: The type of the value the token resolves to.
        name: Human readable name that identifies the token.
    """

    type_: Type[T]
    name: str

    @classmethod
    def create(cls, type_: Type[T], name: str) -> "Token[T]":
        """Create a token for ``type_`` identified by ``name``."""
        return cls(type_=type_, name=name)


@dataclass
class ProviderSpec:
    """Explicit description of how the container should provide a dependency.

    Use it in ``Microservice.providers`` when registering a bare class is not
    enough. ``use_value``, ``use_class`` and ``use_factory`` are evaluated in that
    order of precedence and the first one that is set wins.

    Example::

        ProviderSpec(provide=Settings, use_factory=load_settings)

    Attributes:
        provide: The type or ``Token`` that dependents ask the container for.
        use_value: Ready-made value bound to ``provide`` as is. Falsy values are
            ignored, so the next strategy is tried instead.
        use_factory: Callable invoked with its own annotated dependencies resolved.
            Its result is bound to ``provide``.
        use_class: Class instantiated with its dependencies resolved and bound to
            ``provide``.
        after_interceptors: When True the provider is only instantiated after the
            interceptors have been set up, instead of before them.
    """

    provide: type[Any] | Token[Any]
    use_value: Any | Token[Any] | None = None
    use_factory: Callable[..., Any] | None = None
    use_class: type[Any] | None = None
    after_interceptors: bool = False
