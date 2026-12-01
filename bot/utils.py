"""Typing and text helpers shared by the bot modules."""

from __future__ import annotations

from datetime import datetime


def truncate(text: str | None, limit: int) -> str:
    if not text:
        return ""
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)] + "…"


def short_for_log(text: str | None, limit: int = 200) -> str:
    """Single-line, length-limited representation for log records."""

    if not text:
        return ""
    return truncate(text.replace("\r", " ").replace("\n", " "), limit)


def now_local() -> datetime:
    return datetime.now().astimezone()


def format_time(value: datetime) -> str:
    return value.astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
