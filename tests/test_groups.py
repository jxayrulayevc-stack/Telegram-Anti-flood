from __future__ import annotations

from bot.handlers import handle_group_message, handle_my_chat_member
from bot.middleware import AllowedChatMiddleware

from tests.helpers import FakeBot, make_ctx, make_message, make_my_chat_member


async def test_admin_adds_bot_to_two_groups(tmp_path):
    ctx = make_ctx(tmp_path)

    await handle_my_chat_member(
        ctx, make_my_chat_member(chat_id=-1001, old="left", new="administrator", from_id=1)
    )
    await handle_my_chat_member(
        ctx, make_my_chat_member(chat_id=-1002, old="left", new="administrator", from_id=1)
    )

    assert ctx.storage.ids == frozenset({-1001, -1002})
    assert len(ctx.notifier.broadcasts) == 2
    assert all("готов к работе" in text for text in ctx.notifier.broadcasts)


async def test_stranger_add_leaves_and_notification_has_only_ids(tmp_path):
    ctx = make_ctx(tmp_path)
    event = make_my_chat_member(
        chat_id=-1003,
        old="left",
        new="administrator",
        from_id=777,
        title="Secret Private Group",
    )

    await handle_my_chat_member(ctx, event)

    assert ctx.storage.ids == frozenset()
    assert ctx.bot.left == [-1003]
    assert len(ctx.notifier.broadcasts) == 1
    text = ctx.notifier.broadcasts[0]
    assert "-1003" in text
    assert "Secret Private Group" not in text
    assert "777" not in text


async def test_anonymous_admin_add_leaves(tmp_path):
    ctx = make_ctx(tmp_path)

    await handle_my_chat_member(
        ctx,
        make_my_chat_member(chat_id=-1004, old="left", new="administrator", from_id=None),
    )

    assert ctx.storage.ids == frozenset()
    assert ctx.bot.left == [-1004]


async def test_channel_add_always_leaves(tmp_path):
    ctx = make_ctx(tmp_path)

    await handle_my_chat_member(
        ctx,
        make_my_chat_member(
            chat_id=-100555,
            old="left",
            new="administrator",
            from_id=1,
            chat_type="channel",
        ),
    )

    assert ctx.storage.ids == frozenset()
    assert ctx.bot.left == [-100555]


async def test_registered_chat_rights_change_does_not_check_adder(tmp_path):
    ctx = make_ctx(tmp_path)
    await handle_my_chat_member(
        ctx, make_my_chat_member(chat_id=-1005, old="left", new="member", from_id=1)
    )
    ctx.bot.left.clear()
    ctx.notifier.broadcasts.clear()

    await handle_my_chat_member(
        ctx,
        make_my_chat_member(chat_id=-1005, old="member", new="administrator", from_id=777),
    )

    assert ctx.storage.ids == frozenset({-1005})
    assert ctx.bot.left == []
    assert any("готов к работе" in text for text in ctx.notifier.broadcasts)


async def test_bot_removed_from_group_is_unregistered(tmp_path):
    ctx = make_ctx(tmp_path)
    await handle_my_chat_member(
        ctx, make_my_chat_member(chat_id=-1006, old="left", new="administrator", from_id=1)
    )
    ctx.notifier.broadcasts.clear()

    await handle_my_chat_member(
        ctx, make_my_chat_member(chat_id=-1006, old="administrator", new="left", from_id=1)
    )

    assert ctx.storage.ids == frozenset()
    assert any("-1006" in text for text in ctx.notifier.broadcasts)


async def test_middleware_drops_unknown_chat_and_leaves_once(tmp_path):
    ctx = make_ctx(tmp_path)
    middleware = AllowedChatMiddleware(ctx)
    called: list[int] = []

    async def handler(event, data):
        called.append(1)
        return "handled"

    first = await middleware(
        handler, make_message(chat_id=-1009, text="https://spam.example"), {}
    )
    second = await middleware(
        handler, make_message(chat_id=-1009, text="https://spam.example"), {}
    )

    assert first is None
    assert second is None
    assert called == []
    assert ctx.bot.left == [-1009]  # throttled: one leave per 10 minutes
    assert len(ctx.notifier.broadcasts) == 1


async def test_allowed_chat_passes_through_middleware(tmp_path):
    ctx = make_ctx(tmp_path)
    await ctx.storage.add(-1001)
    middleware = AllowedChatMiddleware(ctx)
    called: list[int] = []

    async def handler(event, data):
        called.append(1)
        return "handled"

    result = await middleware(handler, make_message(chat_id=-1001, text="ok"), {})

    assert result == "handled"
    assert called == [1]


async def test_migration_to_supergroup_updates_chat_id(tmp_path):
    ctx = make_ctx(tmp_path)
    await ctx.storage.add(-1001)

    message = make_message(
        chat_id=-1001,
        text=None,
        content_type="migrate_to_chat_id",
        migrate_to_chat_id=-100999,
    )
    await handle_group_message(ctx, message)

    assert ctx.storage.ids == frozenset({-100999})
    assert any("супергруппу" in text for text in ctx.notifier.broadcasts)


async def test_migration_from_old_group_updates_chat_id(tmp_path):
    ctx = make_ctx(tmp_path)
    await ctx.storage.add(-1002)

    message = make_message(
        chat_id=-100888,
        text=None,
        content_type="migrate_from_chat_id",
        migrate_from_chat_id=-1002,
    )
    await handle_group_message(ctx, message)

    assert ctx.storage.ids == frozenset({-100888})
    assert any("супергруппу" in text for text in ctx.notifier.broadcasts)


async def test_migration_message_passes_middleware_in_new_chat(tmp_path):
    ctx = make_ctx(tmp_path)
    await ctx.storage.add(-1002)
    middleware = AllowedChatMiddleware(ctx)
    called: list[int] = []

    async def handler(event, data):
        called.append(1)
        return "handled"

    message = make_message(
        chat_id=-100888,
        text=None,
        content_type="migrate_from_chat_id",
        migrate_from_chat_id=-1002,
    )
    result = await middleware(handler, message, {})

    assert result == "handled"
    assert called == [1]
    assert ctx.bot.left == []


async def test_group_admin_message_is_not_deleted(tmp_path):
    bot = FakeBot(admin_status="administrator")
    ctx = make_ctx(tmp_path, bot=bot)
    await ctx.storage.add(-1001)

    await handle_group_message(
        ctx, make_message(chat_id=-1001, user_id=42, text="https://example.com")
    )

    assert bot.deleted == []
    assert bot.get_chat_member_calls == 1


async def test_bot_admin_message_is_not_deleted(tmp_path):
    bot = FakeBot()
    ctx = make_ctx(tmp_path, admin_ids=(1,), bot=bot)
    await ctx.storage.add(-1001)

    await handle_group_message(
        ctx, make_message(chat_id=-1001, user_id=1, text="https://example.com")
    )

    assert bot.deleted == []
    assert bot.get_chat_member_calls == 0


async def test_automatic_forward_is_not_deleted(tmp_path):
    bot = FakeBot()
    ctx = make_ctx(tmp_path, bot=bot)
    await ctx.storage.add(-1001)

    message = make_message(
        chat_id=-1001,
        user_id=None,
        text="https://example.com",
        sender_chat=__import__("types").SimpleNamespace(id=-100777),
        is_automatic_forward=True,
    )
    await handle_group_message(ctx, message)

    assert bot.deleted == []
    assert bot.get_chat_member_calls == 0


async def test_pause_disables_deletion_and_notifications(tmp_path):
    bot = FakeBot()
    ctx = make_ctx(tmp_path, bot=bot, dry_run=False)
    await ctx.storage.add(-1001)
    await ctx.state.set_paused(True)

    await handle_group_message(
        ctx, make_message(chat_id=-1001, user_id=42, text="https://example.com")
    )

    assert bot.deleted == []
    assert ctx.notifier.deletions == []


async def test_edited_message_link_is_deleted(tmp_path):
    bot = FakeBot()
    ctx = make_ctx(tmp_path, bot=bot, dry_run=False)
    await ctx.storage.add(-1001)

    await handle_group_message(
        ctx,
        make_message(
            chat_id=-1001,
            user_id=42,
            text="теперь тут example.com",
            edit_date=1700000000,
        ),
        edited=True,
    )

    assert bot.deleted == [(-1001, 1)]
    assert len(ctx.notifier.deletions) == 1
