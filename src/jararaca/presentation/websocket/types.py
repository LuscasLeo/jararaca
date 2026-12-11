# SPDX-FileCopyrightText: 2025 Lucas S
#
# SPDX-License-Identifier: GPL-3.0-or-later

from jararaca.presentation.websocket.base_types import WebSocketMessageBase
from jararaca.presentation.websocket.context import use_ws_message_sender


class WebSocketMessage(WebSocketMessageBase):
    """
    Base class of WebSocket messages that can send themselves.

    Example::

        class OrderUpdated(WebSocketMessage):
            MESSAGE_ID = "order-updated"
            order_id: int

        await OrderUpdated(order_id=1).send("room-1")
    """

    async def send(self, *rooms: str) -> None:
        """
        Send this message to the given rooms through the current message sender.

        Args:
            *rooms: Names of the rooms that receive the message.
        """
        await use_ws_message_sender().send(list(rooms), self)
