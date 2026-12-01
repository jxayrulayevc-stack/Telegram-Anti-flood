"""Application entry point: long polling with aiogram 3."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any

from aiogram import Bot, Dispatcher
from aiogram.exceptions import TelegramRetryAfter
from aiogram.types import ErrorEvent

from bot.admin_cache import AdminCache
from bot.config import Settings
from bot.context import BotContext, LeaveGuard
from bot.handlers import build_group_router, build_private_router
from bot.logging_setup import setup_logging
from bot.middleware import AllowedChatMiddleware
from bot.notifier import Notifier
from bot.storage import ChatStore, StateStore
from bot.utils import format_time, now_local

logger = logging.getLogger(__name__)

ALLOWED_UPDATES = ["message", "edited_message", "my_chat_member"]


async def on_error(event: ErrorEvent) -> bool:
    exc = event.exception
    if isinstance(exc, TelegramRetryAfter):
        logger.warning("unhandled TelegramRetryAfter=%s; sleeping", exc.retry_after)
        await asyncio.sleep(exc.retry_after)
        return True
    logger.error(
        "unhandled update error: %s: %s",
        type(exc).__name__,
        exc,
        exc_info=(type(exc), exc, exc.__traceback__),
    )
    return True


def _startup_text(ctx: BotContext) -> str:
    snap = ctx.state.snapshot
    return (
        "🚀 <b>Anti-link бот запущен</b>\n"
        f"Время: {format_time(now_local())}\n"
        f"DRY RUN: {'включён' if snap.dry_run else 'выключен'}\n"
        f"Пауза: {'да' if snap.paused else 'нет'}\n"
        f"Групп в списке: {len(ctx.storage.ids)}"
    )


async def run() -> None:
    settings = Settings.from_env()
    setup_logging(settings.log_dir, settings.log_level)
    logger.info("starting anti-link bot")

    settings.data_dir.mkdir(parents=True, exist_ok=True)

    storage = ChatStore(settings.chats_file)
    storage.load()
    state = StateStore(settings.state_file, default_dry_run=settings.dry_run)
    state.load()

    bot = Bot(token=settings.bot_token)
    try:
        me = await bot.get_me()
        bot_id = int(me.id)
        logger.info("authorized as bot_id=%s", bot_id)

        await bot.delete_webhook(drop_pending_updates=True)

        notifier = Notifier(bot, settings.admin_ids)
        notifier.start()
        cache = AdminCache(bot)
        ctx = BotContext(
            settings=settings,
            bot=bot,
            bot_id=bot_id,
            storage=storage,
            state=state,
            cache=cache,
            notifier=notifier,
            leave_guard=LeaveGuard(),
        )

        dp = Dispatcher()
        dp.message.outer_middleware(AllowedChatMiddleware(ctx))
        dp.edited_message.outer_middleware(AllowedChatMiddleware(ctx))
        dp.include_router(build_private_router(ctx))
        dp.include_router(build_group_router(ctx))
        dp.errors.register(on_error)

        await notifier.broadcast(_startup_text(ctx))
        logger.info(
            "polling started allowed_updates=%s chats=%s dry_run=%s paused=%s",
            ",".join(ALLOWED_UPDATES),
            len(storage.ids),
            state.dry_run,
            state.paused,
        )
        try:
            await dp.start_polling(bot, allowed_updates=ALLOWED_UPDATES)
        finally:
            logger.info("shutting down")
            with contextlib.suppress(Exception):
                await notifier.flush_summary()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(notifier.wait_idle(), timeout=5)
            await notifier.aclose()
            await state.aclose()
    finally:
        await bot.session.close()


def main() -> None:
    try:
        asyncio.run(run())
    except (KeyboardInterrupt, SystemExit):
        raise
    except Exception:
        logging.getLogger(__name__).exception("fatal error")
        raise


if __name__ == "__main__":
    main()
