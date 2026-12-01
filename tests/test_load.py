from __future__ import annotations

from bot.handlers import handle_group_message
from bot.notifier import Notifier

from tests.helpers import FakeBot, make_ctx, make_message


async def test_100_link_messages_are_deleted_and_notifications_are_aggregated(tmp_path):
    bot = FakeBot(admin_status="member")
    notifier = Notifier(bot, {1}, summary_window=60.0, summary_threshold=5)
    ctx = make_ctx(tmp_path, dry_run=False, bot=bot, notifier=notifier)
    await ctx.storage.add(-1001)

    try:
        for index in range(100):
            await handle_group_message(
                ctx,
                make_message(
                    message_id=index + 1,
                    chat_id=-1001,
                    user_id=42,
                    text=f"спам {index}: site{index}.com",
                ),
            )

        assert len(bot.deleted) == 100
        assert ctx.state.snapshot.deletions_total == 100
        # 60-second admin cache: one API call for all 100 messages.
        assert bot.get_chat_member_calls == 1
        # First five are individual, the rest are waiting for one summary.
        assert notifier._queue.qsize() == 5

        await notifier.flush_summary()
        assert notifier._queue.qsize() == 6

        notifier.start()
        await notifier.wait_idle()

        assert len(bot.sent) == 6
        assert all(chat_id == 1 for chat_id, _, _ in bot.sent)
        assert "100" in bot.sent[-1][1]
        assert "Удалено" in bot.sent[-1][1]
    finally:
        await notifier.aclose()
        await ctx.state.aclose()
