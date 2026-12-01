"""Cached get_chat_member lookups for group administrators."""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Any, Callable

from aiogram.exceptions import TelegramAPIError

logger = logging.getLogger(__name__)

ADMIN_STATUSES = frozenset({"administrator", "creator"})


@dataclass(slots=True)
class _Entry:
    status: str
    expires_at: float


class AdminCache:
    """TTL cache (60 seconds) with per-user locking to collapse parallel calls."""

    def __init__(
        self,
        bot: Any,
        *,
        ttl: float = 60.0,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._bot = bot
        self._ttl = max(1.0, float(ttl))
        self._clock = clock or time.monotonic
        self._entries: dict[tuple[int, int], _Entry] = {}
        self._locks: dict[tuple[int, int], asyncio.Lock] = {}

    def _get_lock(self, key: tuple[int, int]) -> asyncio.Lock:
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        return lock

    async def get_status(self, chat_id: int, user_id: int) -> str:
        key = (int(chat_id), int(user_id))
        now = self._clock()
        entry = self._entries.get(key)
        if entry is not None and entry.expires_at > now:
            return entry.status

        async with self._get_lock(key):
            now = self._clock()
            entry = self._entries.get(key)
            if entry is not None and entry.expires_at > now:
                return entry.status
            try:
                member = await self._bot.get_chat_member(key[0], key[1])
            except TelegramAPIError as exc:
                logger.warning(
                    "get_chat_member failed chat_id=%s user_id=%s: %s",
                    key[0],
                    key[1],
                    type(exc).__name__,
                )
                return "unknown"
            except Exception:
                logger.exception(
                    "get_chat_member crashed chat_id=%s user_id=%s", key[0], key[1]
                )
                return "unknown"
            status = str(getattr(member, "status", "unknown"))
            self._entries[key] = _Entry(status=status, expires_at=self._clock() + self._ttl)
            return status

    def is_admin_status(self, status: str) -> bool:
        return status in ADMIN_STATUSES

    def invalidate_chat(self, chat_id: int) -> None:
        chat_id = int(chat_id)
        for key in [key for key in self._entries if key[0] == chat_id]:
            self._entries.pop(key, None)
