# SPDX-FileCopyrightText: 2025 Lucas S
#
# SPDX-License-Identifier: GPL-3.0-or-later

from contextlib import asynccontextmanager
from typing import AsyncContextManager, AsyncGenerator, Protocol

from jararaca.microservice import (
    AppInterceptor,
    AppInterceptorWithLifecycle,
    AppTransactionContext,
    Container,
    Microservice,
)
from jararaca.observability.decorators import (
    TracingContextProvider,
    provide_tracing_ctx_provider,
)


class ObservabilityProvider(Protocol):

    def root_setup(
        self, app_context: AppTransactionContext
    ) -> AsyncContextManager[None]: ...

    def start_provider(
        self, app_context: AppTransactionContext
    ) -> TracingContextProvider: ...

    def setup(
        self, app: Microservice, container: Container
    ) -> AsyncContextManager[None]: ...


class ObservabilityInterceptor(AppInterceptor, AppInterceptorWithLifecycle):
    """Interceptor that wires an ``ObservabilityProvider`` into the application.

    It sets the provider up when the app starts, and makes a tracing provider
    available to ``jararaca.observability.hooks`` and ``TracedFunc`` for the
    duration of each transaction.

    Example::

        Microservice(interceptors=[ObservabilityInterceptor(provider)])
    """

    def __init__(
        self,
        observability_provider: ObservabilityProvider,
    ) -> None:
        """
        Initialize the ``ObservabilityInterceptor``.

        Args:
            observability_provider: Provider that sets up telemetry and creates the
            tracing provider of each transaction.
        """
        self.observability_provider = observability_provider

    @asynccontextmanager
    async def intercept(
        self, app_context: AppTransactionContext
    ) -> AsyncGenerator[None, None]:
        """Run the transaction inside the provider root setup and tracing context.

        Args:
            app_context: Context of the transaction being intercepted.
        """

        async with self.observability_provider.root_setup(app_context):

            with provide_tracing_ctx_provider(
                self.observability_provider.start_provider(app_context)
            ):

                yield

    @asynccontextmanager
    async def lifecycle(
        self, app: Microservice, container: Container
    ) -> AsyncGenerator[None, None]:
        """Keep the provider set up for as long as the application runs.

        Args:
            app: The application being started.
            container: Container of the application.
        """

        async with self.observability_provider.setup(app, container):
            yield
