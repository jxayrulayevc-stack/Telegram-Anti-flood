"""Configuration loaded exclusively from environment / .env."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class ConfigError(RuntimeError):
    pass


def _as_bool(raw: str | None, default: bool) -> bool:
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _parse_admin_ids(raw: str | None) -> frozenset[int]:
    if not raw or not raw.strip():
        raise ConfigError("ADMIN_IDS is empty; set at least one numeric Telegram user id")
    result: set[int] = set()
    for chunk in raw.split(","):
        value = chunk.strip()
        if not value:
            continue
        if not re.fullmatch(r"[0-9]+", value):
            raise ConfigError("ADMIN_IDS must be a comma-separated list of numeric ids")
        number = int(value)
        if number <= 0:
            raise ConfigError("ADMIN_IDS values must be positive")
        result.add(number)
    if not result:
        raise ConfigError("ADMIN_IDS is empty; set at least one numeric Telegram user id")
    return frozenset(result)


@dataclass(frozen=True, slots=True)
class Settings:
    bot_token: str
    admin_ids: frozenset[int]
    delete_mentions: bool
    dry_run: bool
    log_level: str
    data_dir: Path
    log_dir: Path

    @property
    def chats_file(self) -> Path:
        return self.data_dir / "chats.json"

    @property
    def state_file(self) -> Path:
        return self.data_dir / "state.json"

    @classmethod
    def from_env(
        cls,
        env_file: str | Path | None = None,
        environ: Mapping[str, str] | None = None,
    ) -> "Settings":
        if environ is None:
            load_dotenv(env_file or PROJECT_ROOT / ".env", override=False)
            env: Mapping[str, str] = os.environ
        else:
            env = environ

        token = (env.get("BOT_TOKEN") or "").strip()
        if not token or ":" not in token:
            raise ConfigError("BOT_TOKEN is not set or looks invalid")

        admin_ids = _parse_admin_ids(env.get("ADMIN_IDS"))
        delete_mentions = _as_bool(env.get("DELETE_MENTIONS"), False)
        dry_run = _as_bool(env.get("DRY_RUN"), True)

        log_level = (env.get("LOG_LEVEL") or "INFO").strip().upper()
        if log_level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            log_level = "INFO"

        data_dir = Path(env.get("DATA_DIR") or (PROJECT_ROOT / "data")).expanduser()
        log_dir = Path(env.get("LOG_DIR") or (PROJECT_ROOT / "logs")).expanduser()

        return cls(
            bot_token=token,
            admin_ids=admin_ids,
            delete_mentions=delete_mentions,
            dry_run=dry_run,
            log_level=log_level,
            data_dir=data_dir,
            log_dir=log_dir,
        )
