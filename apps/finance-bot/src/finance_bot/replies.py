"""How the bot answers a message: plain in private chat, threaded in a group.

Shared by the handlers that reply to a user's message, so threading is consistent everywhere.
"""

from __future__ import annotations

from typing import Any

from finance_bot.middlewares import GROUP_CHAT_TYPES


def is_group(message: Any) -> bool:
    return getattr(getattr(message, "chat", None), "type", "private") in GROUP_CHAT_TYPES


def reply_kwargs(message: Any) -> dict[str, Any]:
    """In a group thread onto the message that caused the reply; private chat as before."""
    if not is_group(message):
        return {}
    return {"reply_to_message_id": message.message_id, "allow_sending_without_reply": True}
