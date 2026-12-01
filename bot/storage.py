"""JSON-only persistence for allowed chats and runtime state."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


def _validate_chat_id(value: Any) -> int:
    if isinstance(value, bool):
        raise ValueError("boolean is not a chat id")
    if isinstance(value, int):
        number = value
    elif isinstance(value, str) and re.fullmatch(r"-?[0-9]+", value.strip()):
        number = int(value.strip())
    else:
        raise ValueError("chat id must be an integer")
    if number == 0:
        raise ValueError("chat id must not be zero")
    return number


def _validate_counter(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, int) and value >= 0:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]+", value.strip()):
        return int(value.strip())
    return default


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _backup_corrupt(path: Path, exc: Exception) -> None:
    stamp = int(time.time())
    backup = path.with_name(f"{path.name}.corrupt-{stamp}")
    try:
        path.replace(backup)
    except OSError:
        logger.exception("could not move corrupt file %s aside", path.name)
    logger.error("invalid JSON in %s (%s); starting with defaults", path.name, type(exc).__name__)


class ChatStore:
    """Allowed group ids stored as a JSON array of integers."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._ids: set[int] = set()
        self._lock = asyncio.Lock()

    def load(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self._ids = set()
            _atomic_write_json(self.path, [])
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            _backup_corrupt(self.path, exc)
            self._ids = set()
            _atomic_write_json(self.path, [])
            return
        if not isinstance(raw, list):
            logger.error("%s must contain a JSON array; starting empty", self.path.name)
            self._ids = set()
            return
        ids: set[int] = set()
        for index, item in enumerate(raw):
            try:
                ids.add(_validate_chat_id(item))
            except ValueError:
                logger.warning("ignoring invalid chat id at index %s in %s", index, self.path.name)
        self._ids = ids

    @property
    def ids(self) -> frozenset[int]:
        return frozenset(self._ids)

    def is_allowed(self, chat_id: int | str) -> bool:
        try:
            return _validate_chat_id(chat_id) in self._ids
        except ValueError:
            return False

    def _write_sync(self) -> None:
        _atomic_write_json(self.path, sorted(self._ids))

    async def add(self, chat_id: int | str) -> bool:
        number = _validate_chat_id(chat_id)
        async with self._lock:
            if number in self._ids:
                return False
            self._ids.add(number)
            self._write_sync()
            return True

    async def remove(self, chat_id: int | str) -> bool:
        number = _validate_chat_id(chat_id)
        async with self._lock:
            if number not in self._ids:
                return False
            self._ids.remove(number)
            self._write_sync()
            return True

    async def replace(self, old_id: int | str, new_id: int | str) -> bool:
        old_number = _validate_chat_id(old_id)
        new_number = _validate_chat_id(new_id)
        if old_number == new_number:
            return False
        async with self._lock:
            changed = False
            if old_number in self._ids:
                self._ids.remove(old_number)
                changed = True
            if new_number not in self._ids:
                self._ids.add(new_number)
                changed = True
            if changed:
                self._write_sync()
            return changed


@dataclass(frozen=True, slots=True)
class StateSnapshot:
    paused: bool
    dry_run: bool
    deletions_total: int
    dry_run_detected_total: int
    deletions_by_chat: dict[int, int]


class StateStore:
    """Pause flag, dry-run flag and counters in data/state.json."""

    def __init__(self, path: Path, *, default_dry_run: bool = True, save_delay: float = 1.0) -> None:
        self.path = Path(path)
        self._default_dry_run = bool(default_dry_run)
        self._save_delay = max(0.0, float(save_delay))
        self._paused = False
        self._dry_run = self._default_dry_run
        self._deletions_total = 0
        self._dry_run_detected_total = 0
        self._by_chat: dict[int, int] = {}
        self._dirty = False
        self._lock = asyncio.Lock()
        self._save_task: asyncio.Task[None] | None = None

    def load(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self._write_sync()
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            _backup_corrupt(self.path, exc)
            self._write_sync()
            return
        if not isinstance(raw, dict):
            logger.error("%s must contain a JSON object; using defaults", self.path.name)
            self._write_sync()
            return

        paused = raw.get("paused")
        dry_run = raw.get("dry_run")
        self._paused = paused if isinstance(paused, bool) else False
        self._dry_run = dry_run if isinstance(dry_run, bool) else self._default_dry_run
        self._deletions_total = _validate_counter(raw.get("deletions_total"))
        self._dry_run_detected_total = _validate_counter(raw.get("dry_run_detected_total"))

        by_chat: dict[int, int] = {}
        raw_by_chat = raw.get("deletions_by_chat")
        if isinstance(raw_by_chat, dict):
            for key, value in raw_by_chat.items():
                try:
                    chat_id = _validate_chat_id(key)
                except ValueError:
                    continue
                by_chat[chat_id] = _validate_counter(value)
        self._by_chat = by_chat

    @property
    def paused(self) -> bool:
        return self._paused

    @property
    def dry_run(self) -> bool:
        return self._dry_run

    @property
    def snapshot(self) -> StateSnapshot:
        return StateSnapshot(
            paused=self._paused,
            dry_run=self._dry_run,
            deletions_total=self._deletions_total,
            dry_run_detected_total=self._dry_run_detected_total,
            deletions_by_chat=dict(self._by_chat),
        )

    def _write_sync(self) -> None:
        _atomic_write_json(
            self.path,
            {
                "paused": self._paused,
                "dry_run": self._dry_run,
                "deletions_total": self._deletions_total,
                "dry_run_detected_total": self._dry_run_detected_total,
                "deletions_by_chat": {
                    str(key): value for key, value in sorted(self._by_chat.items())
                },
            },
        )

    async def set_paused(self, value: bool) -> None:
        async with self._lock:
            self._paused = bool(value)
            self._write_sync()
            self._dirty = False

    async def set_dry_run(self, value: bool) -> None:
        async with self._lock:
            self._dry_run = bool(value)
            self._write_sync()
            self._dirty = False

    async def record_deletion(self, chat_id: int, *, dry_run: bool) -> None:
        async with self._lock:
            if dry_run:
                self._dry_run_detected_total += 1
            else:
                self._deletions_total += 1
            self._by_chat[chat_id] = self._by_chat.get(chat_id, 0) + 1
            self._dirty = True
        self._schedule_save()

    def _schedule_save(self) -> None:
        if self._save_task is None or self._save_task.done():
            self._save_task = asyncio.create_task(self._delayed_save())

    async def _delayed_save(self) -> None:
        try:
            await asyncio.sleep(self._save_delay)
            await self.flush()
        except asyncio.CancelledError:
            raise

    async def flush(self) -> None:
        async with self._lock:
            if not self._dirty:
                return
            self._write_sync()
            self._dirty = False

    async def aclose(self) -> None:
        task = self._save_task
        self._save_task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        await self.flush()
