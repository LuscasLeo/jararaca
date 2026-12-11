# SPDX-FileCopyrightText: 2025 Lucas S
#
# SPDX-License-Identifier: GPL-3.0-or-later

from dataclasses import dataclass, field
from typing import Any, AsyncGenerator, Callable, Protocol

from fastapi import FastAPI
from starlette.types import Lifespan

from jararaca.microservice import Microservice


class HttpMiddleware(Protocol):
    """
    Protocol of an HTTP middleware, used through :class:`UseMiddleware`.

    Implementations are resolved from the container and ``intercept`` runs as a
    FastAPI dependency around the request, so it can be an async generator that
    yields once.
    """

    def intercept(self, *args: Any, **kwargs: Any) -> AsyncGenerator[None, Any]:
        """
        Run around the request: code before ``yield`` is the entry, after it the exit.
        """
        ...


@dataclass
class HttpMicroservice:
    """
    Configuration of an application served over HTTP.

    Attributes:
        app: The microservice to serve.
        factory: Optional factory building the ``FastAPI`` app from the lifespan;
            a plain ``FastAPI(lifespan=...)`` is used when ``None``.
        middlewares: Middleware types applied to the application.
    """

    app: Microservice
    factory: Callable[[Lifespan[FastAPI]], FastAPI] | None = None
    middlewares: list[type[HttpMiddleware]] = field(default_factory=list)
