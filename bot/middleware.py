"""Earliest gate: drop updates from groups that are not in data/chats.json."""

from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware

from bot.context import BotContext
from bot.handlers import GROUP_TYPES, _leave_chat_and_notify

logger = logging.getLogger(__name__)


class AllowedChatMiddleware(BaseMiddleware):
    def __init__(self, ctx: BotContext) -> None:
        self.ctx = ctx

    async def __call__(
        self,
        handler: Callable[[Any, dict[str, Any]], Awaitable[Any]],
        event: Any,
        data: dict[str, Any],
    ) -> Any:
        try:
            chat = getattr(event, "chat", None)
            if chat is None:
                return await handler(event, data)
            chat_type = str(getattr(chat, "type", ""))
            if chat_type not in GROUP_TYPES:
                return await handler(event, data)
            chat_id = int(chat.id)
            if self.ctx.storage.is_allowed(chat_id):
                return await handler(event, data)

            # A group -> supergroup migration arrives from an id that is not
            # stored yet.  Allow it through only when the other side is known.
            for field in ("migrate_from_chat_id", "migrate_to_chat_id"):
                value = getattr(event, field, None)
                if value is None:
                    continue
                try:
                    other_id = int(value)
                except (TypeError, ValueError):
                    continue
                if self.ctx.storage.is_allowed(other_id):
                    return await handler(event, data)

            logger.info("dropping update from unregistered chat_id=%s", chat_id)
            await _leave_chat_and_notify(
                self.ctx, chat_id, "чат не зарегистрирован"
            )
            return None
        except Exception:
            logger.exception("allowed-chat middleware failed")
            return None
