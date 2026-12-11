# SPDX-FileCopyrightText: 2025 Lucas S
#
# SPDX-License-Identifier: GPL-3.0-or-later

from typing import TypedDict, TypeVar

from jararaca.presentation.websocket.base_types import WebSocketMessageBase
from jararaca.reflect.decorators import StackableDecorator

DECORATED_CLASS = TypeVar("DECORATED_CLASS")


class WebSocketEndpointOptions(TypedDict): ...


class WebSocketEndpoint(StackableDecorator):
    """
    Decorator mapping a controller method to a WebSocket route.

    Used inside a :class:`~jararaca.presentation.decorators.RestController`; the
    route path is the controller path followed by ``path``.

    Example::

        @WebSocketEndpoint("/ws")
        async def ws(self, websocket: WebSocket) -> None: ...
    """

    ORDER_COUNTER = 0

    def __init__(self, path: str, options: WebSocketEndpointOptions = {}) -> None:
        """
        Initialize the ``WebSocketEndpoint``.

        Args:
            path: Route path, relative to the controller path.
            options: Extra options forwarded to ``add_api_websocket_route``.
        """
        self.path = path
        self.options = options
        WebSocketEndpoint.ORDER_COUNTER += 1
        self.order = WebSocketEndpoint.ORDER_COUNTER


INHERITS_WS_MESSAGE = TypeVar("INHERITS_WS_MESSAGE", bound=WebSocketMessageBase)


class RegisterWebSocketMessage(StackableDecorator):
    """
    Decorator declaring the message types a WebSocket endpoint can emit.

    The types are registered so that they are exposed to code generators.
    """

    def __init__(self, *message_types: type[INHERITS_WS_MESSAGE]) -> None:
        """
        Initialize the ``RegisterWebSocketMessage``.

        Args:
            *message_types: ``WebSocketMessageBase`` subclasses to register.
        """
        self.message_types = message_types
