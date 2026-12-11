# SPDX-FileCopyrightText: 2025 Lucas S
#
# SPDX-License-Identifier: GPL-3.0-or-later

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Generator

FieldValue = bool | float | int | None | str

ImplicitHeaders = dict[str, FieldValue]

implicit_headers_ctx = ContextVar[ImplicitHeaders]("implicit_headers_ctx", default={})


def use_implicit_headers() -> ImplicitHeaders:
    """Return the implicit headers bound to the current context."""
    return implicit_headers_ctx.get()


@contextmanager
def provide_implicit_headers(
    implicit_headers: ImplicitHeaders,
    *,
    reset: bool = False,
) -> Generator[None, Any, None]:
    """Bind implicit headers for the duration of the ``with`` block.

    The headers are attached to the messages published inside the block and are
    restored to their previous value on exit.

    Args:
        implicit_headers: Headers to add to the current ones. On a name clash the
            new value wins.
        reset: When True the current headers are discarded instead of merged.
    """
    previous_implicit_headers = implicit_headers_ctx.get() if not reset else {}
    new_implicit_headers = previous_implicit_headers | implicit_headers
    token = implicit_headers_ctx.set(new_implicit_headers)
    try:
        yield
    finally:
        implicit_headers_ctx.reset(token)
