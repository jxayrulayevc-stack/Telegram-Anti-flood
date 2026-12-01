"""Telegram handlers: moderation, group lifecycle and admin commands."""

from __future__ import annotations

import asyncio
import html
import logging
from enum import Enum
from typing import Any

from aiogram import F, Router
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramRetryAfter,
)
from aiogram.filters import Command

from bot.admin_cache import ADMIN_STATUSES
from bot.context import BotContext
from bot.detector import (
    REASON_LABELS_RU,
    detect_message,
    is_exempt_message,
    is_service_message,
)
from bot.notifier import DeletionEvent
from bot.utils import now_local, short_for_log, truncate

logger = logging.getLogger(__name__)

GROUP_TYPES = frozenset({"group", "supergroup"})
_RIGHTS_NOTIFY_INTERVAL = 600.0


class DeleteOutcome(Enum):
    DELETED = "deleted"
    NOT_FOUND = "not_found"
    NO_RIGHTS = "no_rights"
    ERROR = "error"


def _esc(value: Any) -> str:
    return html.escape(str(value), quote=False)


def _group_label(chat_id: int, title: str | None) -> str:
    if title:
        return f"<b>{_esc(title)}</b> (<code>{chat_id}</code>)"
    return f"<code>{chat_id}</code>"


async def _safe_chat_title(ctx: BotContext, chat_id: int) -> str | None:
    try:
        chat = await ctx.bot.get_chat(chat_id)
    except Exception as exc:
        logger.warning(
            "get_chat failed chat_id=%s: %s", chat_id, type(exc).__name__
        )
        return None
    title = getattr(chat, "title", None)
    return str(title) if title else None


async def _can_delete_messages(ctx: BotContext, chat_id: int, member: Any = None) -> bool | None:
    if member is not None:
        value = getattr(member, "can_delete_messages", None)
        if value is not None:
            return bool(value)
    try:
        member = await ctx.bot.get_chat_member(chat_id, ctx.bot_id)
    except Exception as exc:
        logger.warning(
            "get_chat_member(bot) failed chat_id=%s: %s", chat_id, type(exc).__name__
        )
        return None
    value = getattr(member, "can_delete_messages", None)
    if value is not None:
        return bool(value)
    if str(getattr(member, "status", "")) == "creator":
        return True
    return None


async def _leave_chat_and_notify(ctx: BotContext, chat_id: int, reason: str) -> None:
    if not ctx.leave_guard.allow(chat_id):
        return
    left = False
    try:
        await ctx.bot.leave_chat(chat_id)
        left = True
    except TelegramAPIError as exc:
        logger.warning("leave_chat failed chat_id=%s: %s", chat_id, type(exc).__name__)
    except Exception:
        logger.exception("leave_chat crashed chat_id=%s", chat_id)

    logger.info("leave attempt chat_id=%s reason=%s success=%s", chat_id, reason, left)
    if left:
        text = f"🚪 Бот вышел из группы <code>{chat_id}</code>: {_esc(reason)}."
    else:
        text = (
            f"⚠️ Не удалось выйти из группы <code>{chat_id}</code>: {_esc(reason)}. "
            "Проверьте вручную."
        )
    try:
        await ctx.notifier.broadcast(text)
    except Exception:
        logger.exception("failed to notify admins about leave chat_id=%s", chat_id)


async def _handle_migration(ctx: BotContext, message: Any, chat_id: int) -> bool:
    migrate_to = getattr(message, "migrate_to_chat_id", None)
    migrate_from = getattr(message, "migrate_from_chat_id", None)
    if migrate_to is None and migrate_from is None:
        return False
    try:
        if migrate_to is not None:
            old_id, new_id = chat_id, int(migrate_to)
        else:
            old_id, new_id = int(migrate_from), chat_id
    except (TypeError, ValueError):
        logger.warning("invalid migration ids chat_id=%s", chat_id)
        return True

    if not (ctx.storage.is_allowed(old_id) or ctx.storage.is_allowed(new_id)):
        return False

    changed = await ctx.storage.replace(old_id, new_id)
    if changed:
        ctx.cache.invalidate_chat(old_id)
        ctx.cache.invalidate_chat(new_id)
        logger.info("chat migrated old_chat_id=%s new_chat_id=%s", old_id, new_id)
        await ctx.notifier.broadcast(
            "♻️ <b>Группа превратилась в супергруппу</b>\n"
            f"Старый chat_id: <code>{old_id}</code>\n"
            f"Новый chat_id: <code>{new_id}</code>"
        )
    return True


async def _delete_message(ctx: BotContext, chat_id: int, message_id: int) -> DeleteOutcome:
    for attempt in range(2):
        try:
            await ctx.bot.delete_message(chat_id, message_id)
            return DeleteOutcome.DELETED
        except TelegramRetryAfter as exc:
            if attempt == 0:
                logger.warning(
                    "delete TelegramRetryAfter=%s chat_id=%s message_id=%s",
                    exc.retry_after,
                    chat_id,
                    message_id,
                )
                await asyncio.sleep(exc.retry_after)
                continue
            logger.warning(
                "delete TelegramRetryAfter again chat_id=%s message_id=%s",
                chat_id,
                message_id,
            )
            return DeleteOutcome.ERROR
        except TelegramForbiddenError:
            return DeleteOutcome.NO_RIGHTS
        except TelegramBadRequest as exc:
            lowered = str(exc).lower()
            if "message to delete not found" in lowered or "message not found" in lowered:
                return DeleteOutcome.NOT_FOUND
            if (
                "not enough rights" in lowered
                or "message can't be deleted" in lowered
                or "have no rights" in lowered
            ):
                return DeleteOutcome.NO_RIGHTS
            logger.warning(
                "delete failed chat_id=%s message_id=%s: %s",
                chat_id,
                message_id,
                type(exc).__name__,
            )
            return DeleteOutcome.ERROR
        except TelegramAPIError as exc:
            logger.warning(
                "delete failed chat_id=%s message_id=%s: %s",
                chat_id,
                message_id,
                type(exc).__name__,
            )
            return DeleteOutcome.ERROR
        except Exception:
            logger.exception(
                "delete crashed chat_id=%s message_id=%s", chat_id, message_id
            )
            return DeleteOutcome.ERROR
    return DeleteOutcome.ERROR


def _rights_notification_allowed(ctx: BotContext, chat_id: int) -> bool:
    now = ctx.clock()
    last = ctx.rights_notified_at.get(chat_id)
    if last is not None and now - last < _RIGHTS_NOTIFY_INTERVAL:
        return False
    ctx.rights_notified_at[chat_id] = now
    return True


async def _notify_missing_rights(ctx: BotContext, chat_id: int, title: str | None) -> None:
    if not _rights_notification_allowed(ctx, chat_id):
        return
    await ctx.notifier.broadcast(
        "⚠️ <b>Не удалось удалить сообщение</b>\n"
        f"Группа: {_group_label(chat_id, title)}\n"
        "Причина: нет права «Удаление сообщений». Выдайте боту это право."
    )


def _sender_fields(message: Any) -> tuple[int | None, str, str | None]:
    from_user = getattr(message, "from_user", None)
    if from_user is None:
        return None, "неизвестен", None
    user_id = getattr(from_user, "id", None)
    first_name = getattr(from_user, "first_name", None) or ""
    last_name = getattr(from_user, "last_name", None) or ""
    name = " ".join(part for part in (first_name, last_name) if part).strip() or "без имени"
    username = getattr(from_user, "username", None)
    return (int(user_id) if user_id is not None else None), name, username


async def handle_group_message(
    ctx: BotContext, message: Any, *, edited: bool = False
) -> None:
    chat = getattr(message, "chat", None)
    if chat is None:
        return
    chat_type = str(getattr(chat, "type", ""))
    if chat_type not in GROUP_TYPES:
        return
    chat_id = int(chat.id)

    if await _handle_migration(ctx, message, chat_id):
        return

    if not ctx.storage.is_allowed(chat_id):
        return

    if ctx.state.paused:
        return

    if is_service_message(message):
        return

    from_user = getattr(message, "from_user", None)
    from_user_id = getattr(from_user, "id", None) if from_user is not None else None
    if from_user_id is not None and int(from_user_id) in ctx.settings.admin_ids:
        return

    if is_exempt_message(message, bot_id=ctx.bot_id):
        return

    violation = detect_message(message, delete_mentions=ctx.settings.delete_mentions)
    if violation is None:
        return

    if from_user_id is not None:
        status = await ctx.cache.get_status(chat_id, int(from_user_id))
        if status in ADMIN_STATUSES:
            return
        if status == "unknown":
            logger.warning(
                "skip moderation: cannot verify admin status chat_id=%s user_id=%s",
                chat_id,
                int(from_user_id),
            )
            return

    reason = REASON_LABELS_RU.get(violation.reason, str(violation.reason))
    text = getattr(message, "text", None)
    if text is None:
        text = getattr(message, "caption", None)
    user_id, user_name, username = _sender_fields(message)
    message_id = int(message.message_id)
    dry_run = ctx.state.dry_run
    title = getattr(chat, "title", None)

    if dry_run:
        await ctx.state.record_deletion(chat_id, dry_run=True)
        logger.info(
            "dry_run detect chat_id=%s message_id=%s user_id=%s reason=%s edited=%s text=%r",
            chat_id,
            message_id,
            user_id,
            reason,
            edited,
            short_for_log(text, 200),
        )
    else:
        outcome = await _delete_message(ctx, chat_id, message_id)
        if outcome is DeleteOutcome.NOT_FOUND:
            logger.debug(
                "message already gone chat_id=%s message_id=%s", chat_id, message_id
            )
            return
        if outcome is DeleteOutcome.NO_RIGHTS:
            logger.warning(
                "no delete rights chat_id=%s message_id=%s", chat_id, message_id
            )
            await _notify_missing_rights(ctx, chat_id, title)
            return
        if outcome is not DeleteOutcome.DELETED:
            return
        await ctx.state.record_deletion(chat_id, dry_run=False)
        logger.info(
            "deleted chat_id=%s message_id=%s user_id=%s reason=%s edited=%s text=%r",
            chat_id,
            message_id,
            user_id,
            reason,
            edited,
            short_for_log(text, 200),
        )

    event = DeletionEvent(
        chat_id=chat_id,
        chat_title=str(title) if title else None,
        user_id=user_id,
        user_name=user_name,
        username=username,
        reason=reason,
        text=truncate(text, 500),
        occurred_at=now_local(),
        dry_run=dry_run,
    )
    ctx.notifier.record_deletion(event)


async def handle_my_chat_member(ctx: BotContext, event: Any) -> None:
    chat = getattr(event, "chat", None)
    if chat is None:
        return
    chat_id = int(chat.id)
    chat_type = str(getattr(chat, "type", ""))
    old_status = str(getattr(getattr(event, "old_chat_member", None), "status", ""))
    new_status = str(getattr(getattr(event, "new_chat_member", None), "status", ""))
    from_user = getattr(event, "from_user", None)
    from_user_id = getattr(from_user, "id", None) if from_user is not None else None

    if new_status in {"left", "kicked"}:
        removed = await ctx.storage.remove(chat_id)
        if removed:
            ctx.cache.invalidate_chat(chat_id)
            logger.info("bot removed from chat_id=%s", chat_id)
            await ctx.notifier.broadcast(
                f"➖ Бот удалён из группы <code>{chat_id}</code>."
            )
        return

    if chat_type == "channel":
        if new_status in {"member", "administrator"}:
            await _leave_chat_and_notify(ctx, chat_id, "каналы не поддерживаются")
        return

    if chat_type not in GROUP_TYPES:
        return

    was_out = old_status in {"left", "kicked"}
    now_in = new_status in {"member", "administrator"}
    if not now_in:
        return

    newly_added = False
    if was_out:
        if from_user_id is None:
            await _leave_chat_and_notify(ctx, chat_id, "добавлен анонимно")
            return
        if (
            int(from_user_id) not in ctx.settings.admin_ids
            and not ctx.storage.is_allowed(chat_id)
        ):
            await _leave_chat_and_notify(ctx, chat_id, "добавлен не админом")
            return
        newly_added = await ctx.storage.add(chat_id)
        if newly_added:
            ctx.cache.invalidate_chat(chat_id)
            logger.info("chat registered chat_id=%s", chat_id)

    if not ctx.storage.is_allowed(chat_id):
        await _leave_chat_and_notify(ctx, chat_id, "чат не зарегистрирован")
        return

    title = await _safe_chat_title(ctx, chat_id)
    label = _group_label(chat_id, title)

    if new_status == "administrator":
        can_delete = await _can_delete_messages(ctx, chat_id, event.new_chat_member)
        if can_delete is True:
            if newly_added:
                text = f"✅ Бот добавлен в группу {label} и готов к работе."
            else:
                text = f"✅ Бот готов к работе в группе {label}."
        elif can_delete is False:
            text = (
                f"⚠️ В группе {label} нет права «Удаление сообщений». "
                "Выдайте боту это право."
            )
        else:
            text = (
                f"⚠️ Не удалось проверить право «Удаление сообщений» в группе {label}. "
                "Проверьте права вручную."
            )
        await ctx.notifier.broadcast(text)
    elif newly_added:
        await ctx.notifier.broadcast(
            f"➕ Бот добавлен в группу {label}, но пока не администратор. "
            "Выдайте права администратора и право «Удаление сообщений»."
        )


# ---------------------------------------------------------------------------
# Routers
# ---------------------------------------------------------------------------


def build_group_router(ctx: BotContext) -> Router:
    router = Router(name="group")

    @router.message()
    async def on_message(message: Any) -> None:
        try:
            await handle_group_message(ctx, message, edited=False)
        except Exception:
            logger.exception(
                "message handler failed chat_id=%s message_id=%s",
                getattr(getattr(message, "chat", None), "id", None),
                getattr(message, "message_id", None),
            )

    @router.edited_message()
    async def on_edited_message(message: Any) -> None:
        try:
            await handle_group_message(ctx, message, edited=True)
        except Exception:
            logger.exception(
                "edited_message handler failed chat_id=%s message_id=%s",
                getattr(getattr(message, "chat", None), "id", None),
                getattr(message, "message_id", None),
            )

    @router.my_chat_member()
    async def on_my_chat_member(event: Any) -> None:
        try:
            await handle_my_chat_member(ctx, event)
        except Exception:
            logger.exception(
                "my_chat_member handler failed chat_id=%s",
                getattr(getattr(event, "chat", None), "id", None),
            )

    return router


def _is_bot_admin(ctx: BotContext, message: Any) -> bool:
    user = getattr(message, "from_user", None)
    if user is None or int(user.id) not in ctx.settings.admin_ids:
        return False
    mark_reachable = getattr(ctx.notifier, "mark_reachable", None)
    if callable(mark_reachable):
        mark_reachable(int(user.id))
    return True


def _mode_lines(ctx: BotContext) -> str:
    snap = ctx.state.snapshot
    return (
        f"Пауза: {'да' if snap.paused else 'нет'}\n"
        f"DRY RUN: {'включён' if snap.dry_run else 'выключен'}\n"
        f"Удалено сообщений: {snap.deletions_total}\n"
        f"Обнаружено в dry-run: {snap.dry_run_detected_total}"
    )


def build_private_router(ctx: BotContext) -> Router:
    router = Router(name="private")
    router.message.filter(F.chat.type == "private")

    @router.message(Command("start"))
    async def cmd_start(message: Any) -> None:
        if not _is_bot_admin(ctx, message):
            return
        await message.answer(
            "👋 <b>Anti-link бот</b>\n\n"
            f"{_mode_lines(ctx)}\n\n"
            "Команды:\n"
            "/status — группы, права и счётчики\n"
            "/pause — пауза удалений\n"
            "/resume — снять паузу\n"
            "/dryrun on|off — режим проверки",
            parse_mode="HTML",
        )

    @router.message(Command("status"))
    async def cmd_status(message: Any) -> None:
        if not _is_bot_admin(ctx, message):
            return
        snap = ctx.state.snapshot
        lines = [
            "📊 <b>Статус</b>",
            f"Пауза: <b>{'да' if snap.paused else 'нет'}</b>",
            f"DRY RUN: <b>{'включён' if snap.dry_run else 'выключен'}</b>",
            f"Удалено сообщений: <b>{snap.deletions_total}</b>",
            f"Обнаружено в dry-run: <b>{snap.dry_run_detected_total}</b>",
            "",
        ]
        chat_ids = sorted(ctx.storage.ids)
        if not chat_ids:
            lines.append("Разрешённых групп нет.")
        else:
            lines.append(f"<b>Группы ({len(chat_ids)}):</b>")
            for chat_id in chat_ids:
                title = await _safe_chat_title(ctx, chat_id)
                label = _group_label(chat_id, title)
                try:
                    member = await ctx.bot.get_chat_member(chat_id, ctx.bot_id)
                    status = str(getattr(member, "status", "unknown"))
                    can_delete = getattr(member, "can_delete_messages", None)
                    if can_delete is None:
                        rights = "нет данных"
                    else:
                        rights = "да" if can_delete else "нет"
                except Exception as exc:
                    status = "недоступна"
                    rights = "нет данных"
                    logger.warning(
                        "status get_chat_member failed chat_id=%s: %s",
                        chat_id,
                        type(exc).__name__,
                    )
                lines.append(f"• {label}")
                lines.append(f"  бот: {_esc(status)}; удаление: {_esc(rights)}")
        await message.answer("\n".join(lines), parse_mode="HTML")

    @router.message(Command("pause"))
    async def cmd_pause(message: Any) -> None:
        if not _is_bot_admin(ctx, message):
            return
        await ctx.state.set_paused(True)
        logger.info("admin command /pause admin_id=%s", int(message.from_user.id))
        await message.answer(
            "⏸ Пауза включена. Удаления и уведомления об удалениях отключены.",
            parse_mode="HTML",
        )

    @router.message(Command("resume"))
    async def cmd_resume(message: Any) -> None:
        if not _is_bot_admin(ctx, message):
            return
        await ctx.state.set_paused(False)
        logger.info("admin command /resume admin_id=%s", int(message.from_user.id))
        await message.answer(
            "▶️ Пауза снята. Модерация снова работает.", parse_mode="HTML"
        )

    @router.message(Command("dryrun"))
    async def cmd_dryrun(message: Any) -> None:
        if not _is_bot_admin(ctx, message):
            return
        text = (getattr(message, "text", None) or "").strip()
        parts = text.split(maxsplit=1)
        if len(parts) < 2:
            state = "включён" if ctx.state.snapshot.dry_run else "выключен"
            await message.answer(
                f"DRY RUN сейчас {state}. Использование: /dryrun on|off",
                parse_mode="HTML",
            )
            return
        value = parts[1].strip().lower()
        if value in {"on", "1", "true", "yes"}:
            enabled = True
        elif value in {"off", "0", "false", "no"}:
            enabled = False
        else:
            await message.answer("Использование: /dryrun on|off", parse_mode="HTML")
            return
        await ctx.state.set_dry_run(enabled)
        logger.info(
            "admin command /dryrun admin_id=%s enabled=%s",
            int(message.from_user.id),
            enabled,
        )
        await message.answer(
            f"DRY RUN {'включён' if enabled else 'выключен'}.",
            parse_mode="HTML",
        )

    return router
