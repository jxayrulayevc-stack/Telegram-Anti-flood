from __future__ import annotations

from types import SimpleNamespace

import pytest
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions

from bot.detector import (
    Reason,
    detect_message,
    find_link,
    is_exempt_message,
    should_moderate,
)


def make_message(**overrides):
    base = dict(
        message_id=1,
        date=None,
        chat=SimpleNamespace(id=-1001, type="supergroup", title="Test group"),
        from_user=SimpleNamespace(
            id=10, is_bot=False, first_name="User", username="user"
        ),
        text=None,
        caption=None,
        entities=None,
        caption_entities=None,
        forward_origin=None,
        reply_markup=None,
        link_preview_options=None,
        sender_chat=None,
        is_automatic_forward=False,
        via_bot=None,
        content_type="text",
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def entity(kind: str, *, url: str | None = None, offset: int = 0, length: int = 1):
    return SimpleNamespace(type=kind, url=url, offset=offset, length=length)


# ---------------------------------------------------------------------------
# Links
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "смотри https://example.com/page",
        "http://site.ru",
        "заходи www.example.org",
        "t.me/somechannel",
        "tg://resolve?domain=test",
        "ftp://files.example.net",
    ],
)
def test_plain_links_detected(text):
    violation = detect_message(make_message(text=text))
    assert violation is not None
    assert violation.reason is Reason.URL


def test_url_entity_detected_even_without_protocol_in_text():
    message = make_message(
        text="example.com",
        entities=[entity("url", url="https://example.com", offset=0, length=11)],
    )
    violation = detect_message(message)
    assert violation is not None
    assert violation.reason is Reason.URL
    assert violation.sample == "https://example.com"


def test_hidden_text_link_detected():
    message = make_message(
        text="жми сюда",
        entities=[entity("text_link", url="https://evil.example", offset=0, length=9)],
    )
    violation = detect_message(message)
    assert violation is not None
    assert violation.reason is Reason.HIDDEN_URL
    assert violation.sample == "https://evil.example"


def test_link_in_caption_detected():
    message = make_message(caption="реклама site.com", content_type="photo")
    violation = detect_message(message)
    assert violation is not None
    assert violation.reason is Reason.BARE_DOMAIN


def test_caption_entities_detected():
    message = make_message(
        caption="подпись",
        content_type="photo",
        caption_entities=[entity("url", url="https://x.example", offset=0, length=7)],
    )
    assert detect_message(message).reason is Reason.URL


@pytest.mark.parametrize(
    "text",
    [
        "site.com",
        "sub.site.ru",
        "shop[.]example[.]com",
        "shop (.) example (.) com",
        "promo {.} site {.} uz",
        "domain[dot]info",
        "site.com/path?q=1",
        "example.store",
        "test.xyz",
    ],
)
def test_bare_domains_detected(text):
    violation = detect_message(make_message(text=text))
    assert violation is not None
    assert violation.reason is Reason.BARE_DOMAIN


@pytest.mark.parametrize(
    "text",
    [
        "т.е. это не ссылка",
        "e.g. пример",
        "версия 1.5",
        "скидка 10.5% сегодня",
        "файл document.pdf",
        "конец предложения. Начало",
        "цена 100.50 руб.",
        "встреча в 18.30",
        "user@example.com",
        "обычный текст без ссылок",
    ],
)
def test_false_positives_not_detected(text):
    assert detect_message(make_message(text=text)) is None


# ---------------------------------------------------------------------------
# Buttons, forwards, previews
# ---------------------------------------------------------------------------


def test_inline_button_url_detected():
    message = make_message(
        text="кнопка",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="open", url="https://x.example")]]
        ),
    )
    violation = detect_message(message)
    assert violation is not None
    assert violation.reason is Reason.BUTTON


def test_inline_button_login_url_detected():
    message = make_message(
        reply_markup=SimpleNamespace(
            inline_keyboard=[[SimpleNamespace(text="login", login_url="https://x.example")]]
        )
    )
    assert detect_message(message).reason is Reason.BUTTON


def test_inline_button_web_app_detected():
    message = make_message(
        reply_markup=SimpleNamespace(
            inline_keyboard=[
                [
                    SimpleNamespace(
                        text="app",
                        web_app=SimpleNamespace(url="https://x.example/app"),
                    )
                ]
            ]
        )
    )
    assert detect_message(message).reason is Reason.BUTTON


def test_reply_keyboard_without_urls_is_ignored():
    message = make_message(
        reply_markup=SimpleNamespace(
            keyboard=[[SimpleNamespace(text="yes"), SimpleNamespace(text="no")]]
        ),
        text="выбор",
    )
    assert detect_message(message) is None


def test_any_forward_detected():
    message = make_message(text="обычный текст", forward_origin=SimpleNamespace(type="user"))
    violation = detect_message(message)
    assert violation is not None
    assert violation.reason is Reason.FORWARD


def test_forwarded_media_without_caption_detected():
    message = make_message(
        content_type="photo",
        forward_origin=SimpleNamespace(type="channel"),
    )
    assert detect_message(message).reason is Reason.FORWARD


def test_link_preview_detected():
    message = make_message(
        text="без entity",
        link_preview_options=LinkPreviewOptions(url="https://hidden.example"),
    )
    violation = detect_message(message)
    assert violation is not None
    assert violation.reason is Reason.LINK_PREVIEW


# ---------------------------------------------------------------------------
# Mentions
# ---------------------------------------------------------------------------


def test_mentions_ignored_by_default():
    assert detect_message(make_message(text="привет @somebody")) is None


def test_mentions_detected_when_enabled():
    violation = detect_message(make_message(text="привет @somebody"), delete_mentions=True)
    assert violation is not None
    assert violation.reason is Reason.MENTION


def test_email_is_not_a_mention():
    assert detect_message(make_message(text="mail: user@example.com"), delete_mentions=True) is None


# ---------------------------------------------------------------------------
# Exceptions and edited messages
# ---------------------------------------------------------------------------


def test_admin_message_is_exempt():
    message = make_message(text="https://example.com")
    assert should_moderate(message, sender_is_admin=True) is None


def test_bot_admin_message_is_exempt():
    message = make_message(text="https://example.com")
    assert should_moderate(message, is_bot_admin=True) is None


def test_anonymous_admin_message_is_exempt():
    message = make_message(
        text="https://example.com",
        from_user=None,
        sender_chat=SimpleNamespace(id=-1001),
    )
    assert is_exempt_message(message)
    assert should_moderate(message) is None


def test_automatic_forward_from_channel_is_exempt():
    message = make_message(
        text="https://example.com",
        from_user=None,
        sender_chat=SimpleNamespace(id=-100555),
        is_automatic_forward=True,
    )
    assert is_exempt_message(message)
    assert should_moderate(message) is None


def test_own_bot_message_is_exempt():
    message = make_message(
        text="https://example.com",
        from_user=SimpleNamespace(id=999, is_bot=True),
    )
    assert should_moderate(message, bot_id=999) is None


def test_service_message_is_exempt():
    message = make_message(
        text=None,
        content_type="pinned_message",
        pinned_message=SimpleNamespace(message_id=2),
    )
    assert should_moderate(message) is None


def test_edited_message_text_is_checked_the_same_way():
    # edited_message has the same payload as message; the handler calls the
    # same detector for both update types.
    message = make_message(
        text="теперь тут ссылка example.com",
        edit_date=1700000000,
    )
    violation = detect_message(message)
    assert violation is not None
    assert violation.reason is Reason.BARE_DOMAIN


def test_clean_message_is_not_detected():
    assert detect_message(make_message(text="просто общение")) is None


def test_find_link_prefers_protocol_url():
    found = find_link("смотри https://example.com и site.ru")
    assert found is not None
    assert found[0] is Reason.URL
    assert "https://example.com" in found[1]
