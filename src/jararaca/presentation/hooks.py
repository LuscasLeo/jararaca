# SPDX-FileCopyrightText: 2025 Lucas S
#
# SPDX-License-Identifier: GPL-3.0-or-later

from contextlib import contextmanager
from typing import Any, ContextManager, Generator, Type

from fastapi import HTTPException


@contextmanager
def raises_http_exception_on(
    exc_type: Type[BaseException],
    status_code: int = 500,
    details: Any = "Internal server error",
) -> Generator[None, None, None]:
    """
    Context manager translating *exc_type* into an ``HTTPException``.

    Args:
        exc_type: Exception type to catch.
        status_code: HTTP status code of the raised exception.
        details: ``detail`` of the raised exception.

    Raises:
        HTTPException: When the body raises *exc_type*.
    """
    try:
        yield
    except exc_type:
        raise HTTPException(
            status_code=status_code,
            detail=details,
        )


def raises_200_on(
    exc_type: Type[BaseException], details: Any = "OK"
) -> ContextManager[None]:
    """Raises a 200 HTTP exception when the decorated function raises the specified exception. Please note that this is not a common use case. (Don't judge me)"""
    return raises_http_exception_on(exc_type, status_code=200, details=details)


def raises_422_on(
    exc_type: Type[BaseException], details: Any = "Unprocessable entity"
) -> ContextManager[None]:
    """Raise an HTTP 422 ``HTTPException`` when the body raises *exc_type*."""
    return raises_http_exception_on(exc_type, status_code=422, details=details)


def raises_404_on(
    exc_type: Type[BaseException], details: Any = "Not found"
) -> ContextManager[None]:
    """Raise an HTTP 404 ``HTTPException`` when the body raises *exc_type*."""
    return raises_http_exception_on(exc_type, status_code=404, details=details)


def raises_400_on(
    exc_type: Type[BaseException], details: Any = "Bad request"
) -> ContextManager[None]:
    """Raise an HTTP 400 ``HTTPException`` when the body raises *exc_type*."""
    return raises_http_exception_on(exc_type, status_code=400, details=details)


def raises_401_on(
    exc_type: Type[BaseException], details: Any = "Unauthorized"
) -> ContextManager[None]:
    """Raise an HTTP 401 ``HTTPException`` when the body raises *exc_type*."""
    return raises_http_exception_on(exc_type, status_code=401, details=details)


def raises_403_on(
    exc_type: Type[BaseException], details: Any = "Forbidden"
) -> ContextManager[None]:
    """Raise an HTTP 403 ``HTTPException`` when the body raises *exc_type*."""
    return raises_http_exception_on(exc_type, status_code=403, details=details)


def raises_500_on(
    exc_type: Type[BaseException], details: Any = "Internal server error"
) -> ContextManager[None]:
    """Raise an HTTP 500 ``HTTPException`` when the body raises *exc_type*."""
    return raises_http_exception_on(exc_type, status_code=500, details=details)
