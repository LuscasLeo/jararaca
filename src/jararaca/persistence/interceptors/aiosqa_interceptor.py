# SPDX-FileCopyrightText: 2025 Lucas S
#
# SPDX-License-Identifier: GPL-3.0-or-later

from contextlib import asynccontextmanager, contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, AsyncGenerator, Generator, Protocol

from sqlalchemy.ext.asyncio import (
    AsyncSession,
    AsyncSessionTransaction,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.ext.asyncio.engine import AsyncEngine

from jararaca.microservice import AppInterceptor, AppTransactionContext
from jararaca.observability.hooks import start_span
from jararaca.persistence.interceptors.constants import DEFAULT_CONNECTION_NAME
from jararaca.persistence.interceptors.decorators import (
    INJECT_PERSISTENCE_SESSION_METADATA_TEMPLATE,
)
from jararaca.reflect.metadata import get_metadata_value


class SessionManager(Protocol):
    def spawn_session(self, connection_name: str | None = None) -> AsyncSession: ...


ctx_session_manager: ContextVar[SessionManager | None] = ContextVar(
    "ctx_session_manager", default=None
)


@contextmanager
def providing_session_manager(
    session_manager: SessionManager,
) -> Generator[None, Any, None]:
    """
    Context manager to provide a session manager for the current context.
    """
    token = ctx_session_manager.set(session_manager)
    try:
        yield
    finally:
        with suppress(ValueError):
            ctx_session_manager.reset(token)


def use_session_manager() -> SessionManager:
    """
    Retrieve the current session manager from the context variable.
    Raises ValueError if no session manager is set.
    """
    session_manager = ctx_session_manager.get()
    if session_manager is None:
        raise ValueError("No session manager set in the context.")
    return session_manager


ctx_default_connection_name: ContextVar[str] = ContextVar(
    "ctx_default_connection_name", default=DEFAULT_CONNECTION_NAME
)


def ensure_name(name: str | None) -> str:
    return ctx_default_connection_name.get()


@dataclass
class PersistenceCtx:
    session: AsyncSession
    tx: AsyncSessionTransaction


ctx_session_map = ContextVar[dict[str, PersistenceCtx]]("ctx_session_map", default={})


@contextmanager
def providing_session(
    session: AsyncSession,
    tx: AsyncSessionTransaction,
    connection_name: str | None = None,
) -> Generator[None, Any, None]:
    """
    Context manager to provide a session and transaction for a specific connection name.
    If no connection name is provided, it uses the default connection name from the context variable.
    """
    connection_name = ensure_name(connection_name)
    current_map = ctx_session_map.get({})

    token = ctx_session_map.set(
        {**current_map, connection_name: PersistenceCtx(session, tx)}
    )

    try:
        yield
    finally:
        with suppress(ValueError):
            ctx_session_map.reset(token)


provide_session = providing_session
"""
Alias for `providing_session` to maintain backward compatibility.
"""


@asynccontextmanager
async def providing_new_session(
    connection_name: str | None = None,
) -> AsyncGenerator[AsyncSession, None]:
    """
    Async context manager that always opens a new session and transaction.

    The new session is bound to the same engine as the one managed by the current
    session manager and is made available in the context for the duration of the
    block. The transaction is committed on normal exit and rolled back if an
    exception is raised.

    Args:
        connection_name: Name of the connection. Defaults to the current default
            connection name.

    Yields:
        The newly created `AsyncSession`.
    """
    with start_span(
        name="Providing Session for connection",
        attributes={
            "connection_name": ensure_name(connection_name),
            "name": "providing_new_session",
            "is_loose": True,
        },
    ):
        session_manager = use_session_manager()
        current_session = session_manager.spawn_session(connection_name)

        async with AsyncSession(
            current_session.bind,
        ) as new_session, new_session.begin() as new_tx:
            with providing_session(new_session, new_tx, connection_name):
                try:
                    yield new_session
                    if new_tx.is_active and new_session.is_active:
                        await new_tx.commit()
                except Exception:
                    if new_tx.is_active:
                        await new_tx.rollback()
                    raise


@asynccontextmanager
async def providing_new_or_current_session(
    connection_name: str | None = None,
) -> AsyncGenerator[AsyncSession, None]:
    """
    Async context manager that yields the existing session from the context if one is present,
    or creates and provides a new session if none exists.
    """
    resolved_name = ensure_name(connection_name)
    current_map = ctx_session_map.get({})
    if resolved_name in current_map:
        yield current_map[resolved_name].session
    else:
        async with providing_new_session(connection_name) as session:
            yield session


def use_session(connection_name: str | None = None) -> AsyncSession:
    """
    Returns the session provided in the current context for a connection.

    Args:
        connection_name: Name of the connection. Defaults to the current default
            connection name.

    Raises:
        ValueError: If no session is available for the connection.
    """
    connection_name = ensure_name(connection_name)
    current_map = ctx_session_map.get({})
    if connection_name not in current_map:
        raise ValueError(
            f'Session not found for connection "{connection_name}" in context. Check if your interceptor is correctly set up.'
        )

    return current_map[connection_name].session


@contextmanager
def providing_transaction(
    tx: AsyncSessionTransaction,
    connection_name: str | None = None,
) -> Generator[None, Any, None]:
    """
    Context manager that provides the given transaction for a connection.

    The session already present in the context for the connection is kept and
    paired with `tx` while the block runs.

    Args:
        tx: The transaction to provide.
        connection_name: Name of the connection. Defaults to the current default
            connection name.

    Raises:
        ValueError: If no session exists in the context for the connection.
    """
    connection_name = ensure_name(connection_name)

    current_map = ctx_session_map.get({})

    if connection_name not in current_map:
        raise ValueError(f"No session found for connection {connection_name}")

    with providing_session(current_map[connection_name].session, tx, connection_name):
        yield


def use_transaction(connection_name: str | None = None) -> AsyncSessionTransaction:
    """
    Returns the transaction provided in the current context for a connection.

    Args:
        connection_name: Name of the connection. Looked up as given, without
            resolving the default connection name.

    Raises:
        ValueError: If no transaction is available for the connection.
    """
    current_map = ctx_session_map.get({})
    if connection_name not in current_map:
        raise ValueError(f"Transaction not found for connection {connection_name}")

    return current_map[connection_name].tx


class AIOSQAConfig:
    """
    Configuration for `AIOSqlAlchemySessionInterceptor`.

    Attributes:
        url: Database URL or an already created `AsyncEngine`.
        connection_name: Name under which the session is registered.
        inject_default: Whether a session is injected by default in entrypoints
            that do not override the persistence metadata.
    """

    url: str | AsyncEngine
    connection_name: str
    inject_default: bool

    def __init__(
        self,
        url: str | AsyncEngine,
        connection_name: str = DEFAULT_CONNECTION_NAME,
        inject_default: bool = True,
    ):
        """
        Initialize the ``AIOSQAConfig``.

        Args:
            url: Database URL or an already created `AsyncEngine`.
            connection_name: Name under which the session is registered.
            inject_default: Whether to inject a session by default.
        """
        self.url = url
        self.connection_name = connection_name
        self.inject_default = inject_default


class AIOSqlAlchemySessionInterceptor(AppInterceptor, SessionManager):
    """
    App interceptor that provides an async SQLAlchemy session per transaction.

    For each app transaction it opens a session and a transaction, makes them
    available through `use_session` / `use_transaction`, commits on success and
    rolls back on error. It also acts as the `SessionManager` used to spawn new
    sessions (e.g. by `providing_new_session`).

    Example::

        AIOSqlAlchemySessionInterceptor(
            AIOSQAConfig(url="postgresql+asyncpg://user:pass@localhost/db")
        )
    """

    def __init__(self, config: AIOSQAConfig):
        """
        Initialize the ``AIOSqlAlchemySessionInterceptor``.

        Args:
            config: The connection configuration. The engine is created from the
                URL when a string is given, otherwise the engine is used as is.
        """
        self.config = config
        self.engine = (
            create_async_engine(self.config.url)
            if isinstance(self.config.url, str)
            else self.config.url
        )

        self.sessionmaker = async_sessionmaker(self.engine)

    @asynccontextmanager
    async def intercept(
        self, app_context: AppTransactionContext
    ) -> AsyncGenerator[None, None]:
        """
        Wraps an app transaction with a session and a database transaction.

        Skips session creation when the persistence metadata for the connection
        disables injection. Commits on success and rolls back on any exception.

        Args:
            app_context: The context of the app transaction being intercepted.
        """

        with providing_session_manager(self):
            uses_connection_metadata = get_metadata_value(
                INJECT_PERSISTENCE_SESSION_METADATA_TEMPLATE.format(
                    connection_name=self.config.connection_name
                ),
                self.config.inject_default,
            )

            if not uses_connection_metadata:
                yield
                return

            with start_span(
                name="Starting Persistence Session Interceptor for connection {}".format(
                    self.config.connection_name
                ),
                attributes={
                    "name": "persistence_session_interceptor",
                    "connection_name": self.config.connection_name,
                    "is_loose": False,
                },
            ):
                async with self.sessionmaker() as session, session.begin() as tx:
                    token = ctx_default_connection_name.set(self.config.connection_name)
                    with providing_session(session, tx, self.config.connection_name):
                        try:
                            yield
                            if tx.is_active and session.is_active:
                                await tx.commit()
                        except Exception as e:
                            if tx.is_active:
                                await tx.rollback()
                            raise e
                        finally:
                            with suppress(ValueError):
                                ctx_default_connection_name.reset(token)

    def spawn_session(self, connection_name: str | None = None) -> AsyncSession:
        """
        Creates a new, not yet started, session from this interceptor's engine.

        Args:
            connection_name: Name of the connection (resolved but not otherwise
                used, as the interceptor manages a single engine).
        """
        connection_name = ensure_name(connection_name)
        session = self.sessionmaker()
        return session
