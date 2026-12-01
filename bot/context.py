"""Shared bot dependencies passed to handlers and middleware."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable

from bot.admin_cache import AdminCache
from bot.config import Settings
from bot.notifier import Notifier
from bot.storage import ChatStore, StateStore


class LeaveGuard:
    """Rate limit for leave_chat attempts/notifications: once per chat per 10 min."""

    def __init__(self, cooldown: float = 600.0, clock: Callable[[], float] | None = None) -> None:
        self.cooldown = max(0.0, float(cooldown))
        self._clock = clock or time.monotonic
        self._last: dict[int, float] = {}

    def allow(self, chat_id: int) -> bool:
        now = self._clock()
        last = self._last.get(int(chat_id))
        if last is not None and now - last < self.cooldown:
            return False
        self._last[int(chat_id)] = now
        return True


@dataclass
class BotContext:
    settings: Settings
    bot: Any
    bot_id: int
    storage: ChatStore
    state: StateStore
    cache: AdminCache
    notifier: Notifier
    leave_guard: LeaveGuard = field(default_factory=LeaveGuard)
    rights_notified_at: dict[int, float] = field(default_factory=dict)
    clock: Callable[[], float] = time.monotonic
