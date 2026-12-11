# SPDX-FileCopyrightText: 2025 Lucas S
#
# SPDX-License-Identifier: GPL-3.0-or-later

import asyncio
import logging
import os
import signal
from contextlib import asynccontextmanager
from signal import SIGINT, SIGTERM
from typing import Any, AsyncGenerator

from fastapi import Depends, FastAPI, HTTPException, Request, Response, WebSocket
from starlette.types import ASGIApp

from jararaca.core.uow import UnitOfWorkContextProvider
from jararaca.di import Container
from jararaca.lifecycle import AppLifecycle
from jararaca.microservice import (
    AppTransactionContext,
    HttpTransactionData,
    ShutdownState,
    WebSocketTransactionData,
    provide_shutdown_state,
    providing_app_type,
)
from jararaca.presentation.client_cancellation import ClientDisconnected
from jararaca.presentation.decorators import RestController
from jararaca.presentation.exceptions import PresentationException
from jararaca.presentation.http_microservice import HttpMicroservice
from jararaca.reflect.controller_inspect import ControllerMemberReflect

logger = logging.getLogger(__name__)


class HttpAppLifecycle:

    def __init__(
        self,
        http_app: HttpMicroservice,
        lifecycle: AppLifecycle,
        uow_provider: UnitOfWorkContextProvider,
    ) -> None:
        self.lifecycle = lifecycle
        self.uow_provider = uow_provider
        self.http_app = http_app

    @asynccontextmanager
    async def __call__(self, api: FastAPI) -> AsyncGenerator[None, None]:

        with providing_app_type("http"):
            async with self.lifecycle():

                # App-wide middlewares apply to every controller route, once.
                for middleware in self.http_app.middlewares:
                    middleware_instance = self.lifecycle.container.get_by_type(
                        middleware
                    )
                    api.router.dependencies.append(
                        Depends(middleware_instance.intercept)
                    )

                for controller_t in self.lifecycle.app.controllers:
                    controller = RestController.get_last(controller_t)

                    if controller is None:
                        continue

                    instance: Any = self.lifecycle.container.get_by_type(controller_t)

                    controller.register_routes(self.lifecycle, instance, api.router)

                yield


class HttpShutdownState(ShutdownState):
    def __init__(self) -> None:
        self._requested = False
        self.old_signal_handlers = {
            SIGINT: signal.getsignal(SIGINT),
            SIGTERM: signal.getsignal(SIGTERM),
        }
        self.aevent = asyncio.Event()

    def request_shutdown(self) -> None:
        if not self._requested:
            self._requested = True
            os.kill(os.getpid(), SIGINT)

    def is_shutdown_requested(self) -> bool:
        return self._requested

    def handle_signal(self, signum: int, frame: Any) -> None:
        logger.warning(f"Received signal {signum}, initiating shutdown...")
        self.aevent.set()
        if self._requested:
            logger.warning("Shutdown already requested, ignoring signal.")
            return
        logger.warning("Requesting shutdown...")
        self._requested = True

        # remove the signal handler to prevent recursion
        for sig in (SIGINT, SIGTERM):
            if self.old_signal_handlers[sig] is not None:
                signal.signal(sig, self.old_signal_handlers[sig])

        signal.raise_signal(signum)

    async def wait_for_shutdown(self) -> None:
        await self.aevent.wait()

    def setup_signal_handlers(self) -> None:
        signal.signal(SIGINT, self.handle_signal)
        signal.signal(SIGTERM, self.handle_signal)


class HttpUowContextProviderDependency:

    def __init__(
        self,
        uow_provider: UnitOfWorkContextProvider,
        raise_presentation_exception_if_unhandled: bool,
    ) -> None:
        self.uow_provider = uow_provider
        self.raise_presentation_exception_if_unhandled = (
            raise_presentation_exception_if_unhandled
        )
        self.shutdown_state = HttpShutdownState()
        self.shutdown_state.setup_signal_handlers()

    async def __call__(
        self, websocket: WebSocket = None, request: Request = None, response: Response = None  # type: ignore
    ) -> AsyncGenerator[None, None]:
        if request:
            endpoint = request.scope["endpoint"]
        elif websocket:
            endpoint = websocket.scope["endpoint"]
        else:
            raise ValueError("Either request or websocket must be provided.")

        member = getattr(endpoint, "controller_member_reflect", None)

        if member is None:
            raise ValueError("The endpoint does not have a controller member reflect.")

        assert isinstance(member, ControllerMemberReflect), (
            "Expected endpoint.controller_member_reflect to be of type "
            "ControllerMemberReflect, but got: {}".format(type(member))
        )

        with provide_shutdown_state(self.shutdown_state):
            async with self.uow_provider(
                AppTransactionContext(
                    controller_member_reflect=member,
                    transaction_data=(
                        HttpTransactionData(request=request, response=response)
                        if request
                        else WebSocketTransactionData(websocket=websocket)
                    ),
                )
            ):
                try:
                    yield
                except (HTTPException, ClientDisconnected):
                    # ClientDisconnected only exists when the opt-in cancellation guard
                    # is in use; it has its own handler and must not become a 500.
                    raise

                except Exception as e:
                    if self.raise_presentation_exception_if_unhandled:
                        raise PresentationException(
                            original_exception=e,
                            request=request,
                            response=response,
                            websocket=websocket,
                        )
                    else:
                        raise


def create_http_server(
    http_app: HttpMicroservice,
    *,
    raise_presentation_exception_if_unhandled: bool = True,
) -> ASGIApp:
    """
    Build the ASGI application serving *http_app*.

    Creates the container and unit of work provider, builds the FastAPI app (with
    ``http_app.factory`` when set) and registers the dependency opening the unit
    of work context for each request.

    Args:
        http_app: The microservice and its HTTP configuration.
        raise_presentation_exception_if_unhandled: Whether an unhandled exception
            is wrapped in :class:`PresentationException` before being raised.

    Returns:
        The ASGI application.
    """

    app = http_app.app
    factory = http_app.factory
    container = Container(app)

    uow_provider = UnitOfWorkContextProvider(app, container)
    http_uow_context_provider_dependency = HttpUowContextProviderDependency(
        uow_provider,
        raise_presentation_exception_if_unhandled=raise_presentation_exception_if_unhandled,
    )

    lifespan = HttpAppLifecycle(
        http_app,
        AppLifecycle(app, container),
        uow_provider,
    )

    fastapi_app = (
        factory(lifespan) if factory is not None else FastAPI(lifespan=lifespan)
    )

    fastapi_app.router.dependencies.append(
        Depends(http_uow_context_provider_dependency)
    )

    return fastapi_app
