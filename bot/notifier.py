"""Admin notifications with aggregation, queueing and rate limiting."""

from __future__ import annotations

import asyncio
import contextlib
import html
import logging
import time
from collections import Counter, deque
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Iterable

from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramRetryAfter,
)
from aiogram.types import LinkPreviewOptions

from bot.utils import format_time, short_for_log, truncate

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class DeletionEvent:
    chat_id: int
    chat_title: str | None
    user_id: int | None
    user_name: str
    username: str | None
    reason: str
    text: str | None
    occurred_at: datetime
    dry_run: bool


def _esc(value: Any) -> str:
    return html.escape(str(value), quote=False)


def _sender_html(event: DeletionEvent) -> str:
    name = _esc(event.user_name or "неизвестен")
    if event.user_id is None:
        return f"{name} (id неизвестен)"
    if event.username:
        return f"{name} (@{_esc(event.username)}, <code>{event.user_id}</code>)"
    return f"{name} (<code>{event.user_id}</code>)"


def _sender_short(event: DeletionEvent) -> str:
    name = _esc(event.user_name or "неизвестен")
    if event.user_id is None:
        return name
    if event.username:
        return f"{name} (@{_esc(event.username)}, <code>{event.user_id}</code>)"
    return f"{name} (<code>{event.user_id}</code>)"


def _chat_html(event: DeletionEvent) -> str:
    if event.chat_title:
        return f"<b>{_esc(event.chat_title)}</b> (<code>{event.chat_id}</code>)"
    return f"<code>{event.chat_id}</code>"


def format_deletion(event: DeletionEvent) -> str:
    header = (
        "🧪 <b>DRY RUN: удалил бы сообщение</b>"
        if event.dry_run
        else "🗑 <b>Удалено сообщение</b>"
    )
    body = truncate(event.text, 500)
    body_html = _esc(body) if body else "—"
    return "\n".join(
        [
            header,
            f"<b>Группа:</b> {_chat_html(event)}",
            f"<b>Отправитель:</b> {_sender_html(event)}",
            f"<b>Причина:</b> {_esc(event.reason)}",
            f"<b>Время:</b> {_esc(format_time(event.occurred_at))}",
            "<b>Текст:</b>",
            f"<pre>{body_html}</pre>",
        ]
    )


def format_summary(events: Iterable[DeletionEvent], total: int | None = None) -> str:
    items = list(events)
    if total is None:
        total = len(items)
    dry_run = bool(items) and all(item.dry_run for item in items)
    if dry_run:
        header = f"🧪 <b>DRY RUN: обнаружил бы {total} сообщений за минуту</b>"
    else:
        header = f"🗑 <b>Удалено {total} сообщений за минуту</b>"

    lines = [header]

    counter: Counter[tuple[int | None, str, str | None]] = Counter()
    for item in items:
        counter[(item.user_id, item.user_name, item.username)] += 1

    if counter:
        lines.append("<b>Топ нарушителей:</b>")
        for index, ((user_id, name, username), count) in enumerate(counter.most_common(5), start=1):
            sample = DeletionEvent(
                chat_id=items[0].chat_id,
                chat_title=None,
                user_id=user_id,
                user_name=name,
                username=username,
                reason="",
                text=None,
                occurred_at=items[0].occurred_at,
                dry_run=dry_run,
            )
            lines.append(f"{index}. {_sender_short(sample)} — {count}")

    examples = items[-3:]
    if examples:
        lines.append("<b>Примеры:</b>")
        for index, item in enumerate(examples, start=1):
            excerpt = _esc(short_for_log(item.text, 120)) if item.text else "—"
            lines.append(
                f"{index}. {_esc(item.reason)} — <code>{item.chat_id}</code>: {excerpt}"
            )
    return "\n".join(lines)


def _looks_unreachable(error: str) -> bool:
    lowered = error.lower()
    return any(
        marker in lowered
        for marker in (
            "chat not found",
            "user is deactivated",
            "bot was blocked",
            "peer_id_invalid",
            "user not found",
        )
    )


class Notifier:
    """Queue notifications; deletions never wait for delivery."""

    def __init__(
        self,
        bot: Any,
        admin_ids: Iterable[int],
        *,
        queue_size: int = 500,
        max_per_minute: int = 20,
        summary_window: float = 60.0,
        summary_threshold: int = 5,
        clock: Callable[[], float] | None = None,
        max_summary_events: int = 2000,
    ) -> None:
        self._bot = bot
        self.admin_ids = tuple(sorted({int(item) for item in admin_ids}))
        self._queue: asyncio.Queue[str] = asyncio.Queue(maxsize=max(1, int(queue_size)))
        self._max_per_minute = max(1, int(max_per_minute))
        self._summary_window = max(1.0, float(summary_window))
        self._summary_threshold = max(1, int(summary_threshold))
        self._clock = clock or time.monotonic

        self._worker_task: asyncio.Task[None] | None = None
        self._summary_task: asyncio.Task[None] | None = None
        self._window_start: float | None = None
        self._window_total = 0
        self._window_events: deque[DeletionEvent] = deque(
            maxlen=max(1, int(max_summary_events))
        )

        self._send_times: dict[int, deque[float]] = {}
        self._unreachable: set[int] = set()
        self._closed = False

        self.dropped = 0
        self.sent = 0

    # -- lifecycle ---------------------------------------------------------

    def start(self) -> None:
        if self._worker_task is None or self._worker_task.done():
            self._worker_task = asyncio.create_task(self._worker_loop(), name="notifier")

    async def aclose(self) -> None:
        self._closed = True
        task = self._summary_task
        self._summary_task = None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        worker = self._worker_task
        self._worker_task = None
        if worker is not None and not worker.done():
            worker.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await worker

    async def wait_idle(self) -> None:
        await self._queue.join()

    # -- events ------------------------------------------------------------

    def record_deletion(self, event: DeletionEvent) -> None:
        if self._closed:
            return
        now = self._clock()
        if self._window_start is None or now - self._window_start >= self._summary_window:
            self._finalize_window()
            self._window_start = now
        self._window_total += 1
        self._window_events.append(event)

        if self._window_total <= self._summary_threshold:
            self._enqueue(format_deletion(event))
            return

        if self._summary_task is None or self._summary_task.done():
            delay = max(0.0, self._window_start + self._summary_window - now)
            self._summary_task = asyncio.create_task(
                self._summary_timer(delay), name="notifier-summary"
            )

    async def flush_summary(self) -> None:
        """Force the current aggregation window out (used by tests and shutdown)."""

        task = self._summary_task
        self._summary_task = None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self._finalize_window()

    def _finalize_window(self) -> None:
        task = self._summary_task
        self._summary_task = None
        if task is not None and not task.done():
            task.cancel()
        events = self._window_events
        total = self._window_total
        self._window_events.clear()
        self._window_total = 0
        self._window_start = None
        if total > self._summary_threshold:
            self._enqueue(format_summary(events, total))

    async def _summary_timer(self, delay: float) -> None:
        try:
            await asyncio.sleep(delay)
        except asyncio.CancelledError:
            return
        self._summary_task = None
        self._finalize_window()

    # -- direct broadcast (lifecycle, rights) ------------------------------

    async def broadcast(self, text: str) -> None:
        if self._closed:
            return
        await self._send_to_admins(text)

    def mark_reachable(self, admin_id: int) -> None:
        """An admin wrote to the bot, so retry notifications to them again."""

        self._unreachable.discard(int(admin_id))

    # -- queue -------------------------------------------------------------

    def _enqueue(self, text: str) -> None:
        if self._closed:
            return
        try:
            self._queue.put_nowait(text)
            return
        except asyncio.QueueFull:
            pass
        try:
            dropped = self._queue.get_nowait()
            self._queue.task_done()
            self.dropped += 1
            logger.warning(
                "notification queue full; dropped oldest item (len=%s, queue=%s)",
                len(dropped),
                self._queue.qsize(),
            )
        except asyncio.QueueEmpty:
            pass
        try:
            self._queue.put_nowait(text)
        except asyncio.QueueFull:
            self.dropped += 1
            logger.warning("notification queue still full; dropped new item")

    async def _worker_loop(self) -> None:
        while True:
            text = await self._queue.get()
            try:
                await self._send_to_admins(text)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("notification worker failed")
            finally:
                self._queue.task_done()

    async def _send_to_admins(self, text: str) -> None:
        for admin_id in self.admin_ids:
            await self._send_one(admin_id, text)

    def _rate_allowed(self, admin_id: int, now: float) -> bool:
        bucket = self._send_times.setdefault(admin_id, deque())
        cutoff = now - 60.0
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        return len(bucket) < self._max_per_minute

    async def _send_one(self, admin_id: int, text: str) -> None:
        if admin_id in self._unreachable:
            return
        for attempt in range(2):
            now = self._clock()
            if not self._rate_allowed(admin_id, now):
                logger.warning(
                    "notification rate limit (%s/min) reached for admin_id=%s; dropping",
                    self._max_per_minute,
                    admin_id,
                )
                return
            try:
                await self._bot.send_message(
                    admin_id,
                    text,
                    parse_mode="HTML",
                    link_preview_options=LinkPreviewOptions(is_disabled=True),
                )
            except TelegramRetryAfter as exc:
                if attempt == 0:
                    logger.warning(
                        "TelegramRetryAfter=%s for admin_id=%s; waiting",
                        exc.retry_after,
                        admin_id,
                    )
                    await asyncio.sleep(exc.retry_after)
                    continue
                logger.warning("TelegramRetryAfter again for admin_id=%s; giving up", admin_id)
                return
            except TelegramForbiddenError:
                self._unreachable.add(admin_id)
                logger.warning(
                    "admin_id=%s blocked the bot or did not press /start; skipping", admin_id
                )
                return
            except TelegramBadRequest as exc:
                if _looks_unreachable(str(exc)):
                    self._unreachable.add(admin_id)
                    logger.warning(
                        "admin_id=%s is unreachable (%s); skipping",
                        admin_id,
                        type(exc).__name__,
                    )
                else:
                    logger.warning(
                        "send_message failed admin_id=%s: %s",
                        admin_id,
                        type(exc).__name__,
                    )
                return
            except TelegramAPIError as exc:
                logger.warning(
                    "send_message failed admin_id=%s: %s", admin_id, type(exc).__name__
                )
                return
            except Exception:
                logger.exception("send_message crashed admin_id=%s", admin_id)
                return
            else:
                self._send_times.setdefault(admin_id, deque()).append(self._clock())
                self.sent += 1
                return
