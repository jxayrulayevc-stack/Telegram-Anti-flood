from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from bot.admin_cache import AdminCache
from bot.config import Settings
from bot.context import BotContext, LeaveGuard
from bot.notifier import Notifier
from bot.storage import ChatStore, StateStore


class FakeBot:
    id = 999

    def __init__(self, *, admin_status: str = "member", can_delete: bool = True) -> None:
        self.sent: list[tuple[int, str, dict]] = []
        self.left: list[int] = []
        self.deleted: list[tuple[int, int]] = []
        self.admin_status = admin_status
        self.can_delete = can_delete
        self.title_map: dict[int, str] = {}
        self.get_chat_member_calls = 0
        self.get_chat_calls = 0

    async def send_message(self, chat_id, text, **kwargs):
        self.sent.append((int(chat_id), text, kwargs))
        return SimpleNamespace(message_id=len(self.sent))

    async def leave_chat(self, chat_id):
        self.left.append(int(chat_id))
        return True

    async def delete_message(self, chat_id, message_id):
        self.deleted.append((int(chat_id), int(message_id)))
        return True

    async def get_chat(self, chat_id):
        self.get_chat_calls += 1
        chat_id = int(chat_id)
        return SimpleNamespace(
            id=chat_id,
            title=self.title_map.get(chat_id, f"Group {chat_id}"),
            type="supergroup",
        )

    async def get_chat_member(self, chat_id, user_id):
        self.get_chat_member_calls += 1
        status = self.admin_status
        return SimpleNamespace(
            status=status,
            can_delete_messages=self.can_delete if status == "administrator" else None,
        )


class FakeNotifier:
    def __init__(self) -> None:
        self.broadcasts: list[str] = []
        self.deletions: list = []

    async def broadcast(self, text: str) -> None:
        self.broadcasts.append(text)

    def record_deletion(self, event) -> None:
        self.deletions.append(event)


def make_settings(
    tmp_path: Path,
    *,
    admin_ids: tuple[int, ...] = (1,),
    dry_run: bool = True,
    delete_mentions: bool = False,
) -> Settings:
    return Settings(
        bot_token="test-token",
        admin_ids=frozenset(admin_ids),
        delete_mentions=delete_mentions,
        dry_run=dry_run,
        log_level="INFO",
        data_dir=tmp_path / "data",
        log_dir=tmp_path / "logs",
    )


def make_ctx(
    tmp_path: Path,
    *,
    admin_ids: tuple[int, ...] = (1,),
    dry_run: bool = True,
    bot: FakeBot | None = None,
    notifier=None,
    clock=None,
) -> BotContext:
    settings = make_settings(tmp_path, admin_ids=admin_ids, dry_run=dry_run)
    storage = ChatStore(settings.chats_file)
    storage.load()
    state = StateStore(settings.state_file, default_dry_run=dry_run)
    state.load()
    bot = bot or FakeBot()
    notifier = notifier or FakeNotifier()
    cache = AdminCache(bot)
    return BotContext(
        settings=settings,
        bot=bot,
        bot_id=999,
        storage=storage,
        state=state,
        cache=cache,
        notifier=notifier,
        leave_guard=LeaveGuard(clock=clock),
        clock=clock or (lambda: 1000.0),
    )


def make_message(
    *,
    chat_id: int = -1001,
    user_id: int | None = 10,
    text: str | None = None,
    caption: str | None = None,
    message_id: int = 1,
    content_type: str = "text",
    chat_type: str = "supergroup",
    title: str = "Test group",
    **overrides,
):
    from_user = (
        SimpleNamespace(
            id=user_id,
            is_bot=False,
            first_name="User",
            last_name="Test",
            username="user",
        )
        if user_id is not None
        else None
    )
    base = dict(
        message_id=message_id,
        date=None,
        chat=SimpleNamespace(id=chat_id, type=chat_type, title=title),
        from_user=from_user,
        text=text,
        caption=caption,
        entities=None,
        caption_entities=None,
        forward_origin=None,
        reply_markup=None,
        link_preview_options=None,
        sender_chat=None,
        is_automatic_forward=False,
        via_bot=None,
        content_type=content_type,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def make_my_chat_member(
    *,
    chat_id: int,
    old: str,
    new: str,
    from_id: int | None = 1,
    chat_type: str = "supergroup",
    title: str = "Test group",
    can_delete: bool = True,
):
    new_member = SimpleNamespace(status=new)
    if new == "administrator":
        new_member.can_delete_messages = can_delete
    from_user = (
        SimpleNamespace(
            id=from_id,
            is_bot=False,
            first_name="Admin",
            last_name="",
            username="admin",
        )
        if from_id is not None
        else None
    )
    return SimpleNamespace(
        chat=SimpleNamespace(id=chat_id, type=chat_type, title=title),
        old_chat_member=SimpleNamespace(status=old),
        new_chat_member=new_member,
        from_user=from_user,
    )
