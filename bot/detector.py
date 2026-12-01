"""Pure message inspection rules.

The module deliberately does not import aiogram: every function accepts plain
objects (duck typing) and never sends or deletes anything.  This makes the
moderation rules easy to test and keeps them independent from the transport.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from typing import Any, Iterable, Mapping, Sequence


class Reason(str, Enum):
    FORWARD = "forward"
    URL = "url"
    HIDDEN_URL = "hidden_url"
    BUTTON = "button"
    BARE_DOMAIN = "bare_domain"
    LINK_PREVIEW = "link_preview"
    MENTION = "mention"


REASON_LABELS_RU: dict[Reason, str] = {
    Reason.FORWARD: "пересылка",
    Reason.URL: "ссылка в тексте",
    Reason.HIDDEN_URL: "скрытая ссылка",
    Reason.BUTTON: "кнопка со ссылкой",
    Reason.BARE_DOMAIN: "домен без протокола",
    Reason.LINK_PREVIEW: "предпросмотр ссылки",
    Reason.MENTION: "упоминание",
}


@dataclass(frozen=True, slots=True)
class Violation:
    reason: Reason
    sample: str | None = None


# ---------------------------------------------------------------------------
# URL detection
# ---------------------------------------------------------------------------

# Popular TLDs.  The list is intentionally finite so that ordinary sentences
# such as "т.е." or numbers such as "1.5" are never treated as domains.
TLDS: frozenset[str] = frozenset(
    {
        "com", "ru", "uz", "org", "net", "io", "me", "xyz", "info", "bot",
        "link", "store", "site", "online", "shop", "top", "pro", "club",
        "app", "dev", "tech", "space", "website", "biz", "tv", "cc", "su",
        "by", "kz", "ua", "de", "uk", "us", "fr", "it", "es", "nl", "pl",
        "tr", "in", "cn", "jp", "br", "eu", "co", "ai", "gg", "gl", "ly",
        "to", "ws", "fun", "live", "life", "world", "today", "money", "plus",
        "email", "media", "news", "blog", "cloud", "digital", "agency",
        "studio", "support", "services", "solutions", "systems", "network",
        "center", "company", "group", "team", "work", "zone", "website",
        "рф",
    }
)

_TLD_RE = "|".join(sorted(TLDS, key=len, reverse=True))
_LABEL_RE = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
# Plain dot, or common obfuscations: [.] (.) {.} [dot] (dot)
_DOT_RE = r"(?:\.|\[\s*\.\s*\]|\(\s*\.\s*\)|\{\s*\.\s*\}|\[\s*dot\s*\]|\(\s*dot\s*\))"

_PROTOCOL_URL_RE = re.compile(
    r"(?i)(?<![\w])(?:(?:https?|ftp)://|www\.|t\.me/|telegram\.me/|tg://)"
    r"[^\s<>\"']+"
)

_BARE_DOMAIN_RE = re.compile(
    rf"(?i)(?<![A-Za-z0-9_@./-])"
    rf"{_LABEL_RE}(?:\s*{_DOT_RE}\s*{_LABEL_RE}){{0,2}}"
    rf"\s*{_DOT_RE}\s*(?:{_TLD_RE})"
    rf"(?![A-Za-z0-9-])"
)

_MENTION_RE = re.compile(r"(?<![\w@])@[A-Za-z][A-Za-z0-9_]{4,31}\b")


def _first_match(pattern: re.Pattern[str], text: str | None) -> str | None:
    if not text:
        return None
    match = pattern.search(text)
    return match.group(0) if match else None


def find_link(text: str | None) -> tuple[Reason, str] | None:
    """Return the first URL/domain found in *text*.

    Protocol URLs win over bare domains; the reason distinguishes them for
    admin notifications.
    """

    if not text:
        return None
    match = _PROTOCOL_URL_RE.search(text)
    if match:
        return Reason.URL, match.group(0)
    match = _BARE_DOMAIN_RE.search(text)
    if match:
        return Reason.BARE_DOMAIN, match.group(0)
    return None


def find_mention(text: str | None) -> str | None:
    return _first_match(_MENTION_RE, text)


# ---------------------------------------------------------------------------
# Duck-typed helpers for Telegram objects
# ---------------------------------------------------------------------------


def _get(obj: Any, name: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _iter_markup_buttons(reply_markup: Any) -> Iterable[Any]:
    if reply_markup is None:
        return ()
    inline_keyboard = _get(reply_markup, "inline_keyboard")
    if not inline_keyboard:
        return ()
    buttons: list[Any] = []
    try:
        rows = list(inline_keyboard)
    except TypeError:
        return ()
    for row in rows:
        try:
            buttons.extend(list(row))
        except TypeError:
            continue
    return buttons


def _button_has_link(button: Any) -> bool:
    for field in ("url", "login_url", "web_app"):
        if _get(button, field):
            return True
    # Aiogram serialises WebAppInfo objects; also accept a plain dict.
    web_app = _get(button, "web_app")
    if isinstance(web_app, Mapping) and web_app.get("url"):
        return True
    return False


def _entity_is_link(entity: Any) -> Reason | None:
    entity_type = _get(entity, "type")
    if entity_type == "text_link":
        return Reason.HIDDEN_URL
    if entity_type == "url":
        return Reason.URL
    return None


def _entity_sample(entity: Any, text: str | None) -> str | None:
    url = _get(entity, "url")
    if url:
        return str(url)
    if not text:
        return None
    offset = _get(entity, "offset")
    length = _get(entity, "length")
    if not isinstance(offset, int) or not isinstance(length, int):
        return None
    try:
        # Telegram entity offsets are UTF-16 code units.
        raw = text.encode("utf-16-le")
        fragment = raw[offset * 2 : (offset + length) * 2]
        return fragment.decode("utf-16-le", errors="ignore")
    except (UnicodeError, ValueError):
        return None


SERVICE_FIELDS: tuple[str, ...] = (
    "new_chat_members",
    "left_chat_member",
    "new_chat_title",
    "new_chat_photo",
    "delete_chat_photo",
    "group_chat_created",
    "supergroup_chat_created",
    "channel_chat_created",
    "pinned_message",
    "migrate_to_chat_id",
    "migrate_from_chat_id",
    "message_auto_delete_timer_changed",
    "video_chat_started",
    "video_chat_ended",
    "video_chat_participants_invited",
    "video_chat_scheduled",
    "forum_topic_created",
    "forum_topic_closed",
    "forum_topic_reopened",
    "forum_topic_edited",
    "general_forum_topic_hidden",
    "general_forum_topic_unhidden",
    "write_access_allowed",
    "users_shared",
    "chat_shared",
    "connected_website",
    "proximity_alert_triggered",
    "boost_added",
    "chat_background_set",
    "giveaway_created",
    "giveaway_completed",
    "successful_payment",
    "refunded_payment",
)


def is_service_message(message: Any) -> bool:
    content_type = _get(message, "content_type")
    if content_type in {
        "new_chat_members",
        "left_chat_member",
        "new_chat_title",
        "new_chat_photo",
        "delete_chat_photo",
        "group_chat_created",
        "supergroup_chat_created",
        "channel_chat_created",
        "pinned_message",
        "migrate_to_chat_id",
        "migrate_from_chat_id",
        "video_chat_started",
        "video_chat_ended",
        "video_chat_participants_invited",
        "video_chat_scheduled",
        "forum_topic_created",
        "forum_topic_closed",
        "forum_topic_reopened",
        "forum_topic_edited",
        "general_forum_topic_hidden",
        "general_forum_topic_unhidden",
        "write_access_allowed",
        "users_shared",
        "chat_shared",
        "connected_website",
        "proximity_alert_triggered",
        "boost_added",
        "chat_background_set",
        "giveaway_created",
        "giveaway_completed",
        "successful_payment",
        "refunded_payment",
    }:
        return True
    return any(_get(message, field) is not None for field in SERVICE_FIELDS)


def is_exempt_message(message: Any, *, bot_id: int | None = None) -> bool:
    """Cheap, API-free exemptions from moderation."""

    if _get(message, "is_automatic_forward") is True:
        return True
    if is_service_message(message):
        return True

    chat = _get(message, "chat")
    sender_chat = _get(message, "sender_chat")
    chat_id = _get(chat, "id")
    sender_chat_id = _get(sender_chat, "id")
    if chat_id is not None and sender_chat_id is not None and int(sender_chat_id) == int(chat_id):
        # Anonymous group administrator posting as the group itself.
        return True

    from_user = _get(message, "from_user")
    from_user_id = _get(from_user, "id")
    if bot_id is not None and from_user_id is not None and int(from_user_id) == int(bot_id):
        return True
    return False


def detect_message(message: Any, *, delete_mentions: bool = False) -> Violation | None:
    """Inspect one message and return a violation without any side effects."""

    if _get(message, "forward_origin") is not None:
        return Violation(Reason.FORWARD)
    # Compatibility with older Bot API fields / simple test doubles.
    for legacy_field in ("forward_from", "forward_from_chat", "forward_sender_name"):
        if _get(message, legacy_field) is not None:
            return Violation(Reason.FORWARD)

    text = _get(message, "text")
    caption = _get(message, "caption")
    entities = _get(message, "entities") or ()
    caption_entities = _get(message, "caption_entities") or ()

    for collection, source in ((entities, text), (caption_entities, caption)):
        for item in collection:
            hidden = _entity_is_link(item)
            if hidden is not None:
                return Violation(hidden, _entity_sample(item, source))
            if delete_mentions and _get(item, "type") == "mention":
                return Violation(Reason.MENTION, _entity_sample(item, source))

    for button in _iter_markup_buttons(_get(message, "reply_markup")):
        if _button_has_link(button):
            url = _get(button, "url") or _get(button, "login_url")
            if not url:
                web_app = _get(button, "web_app")
                url = _get(web_app, "url") if web_app else None
            return Violation(Reason.BUTTON, str(url) if url else None)

    for content in (text, caption):
        found = find_link(content)
        if found:
            return Violation(*found)

    link_preview = _get(message, "link_preview_options")
    if link_preview is not None and _get(link_preview, "url"):
        return Violation(Reason.LINK_PREVIEW, str(_get(link_preview, "url")))

    if delete_mentions:
        for content in (text, caption):
            mention = find_mention(content)
            if mention:
                return Violation(Reason.MENTION, mention)

    return None


def should_moderate(
    message: Any,
    *,
    sender_is_admin: bool = False,
    is_bot_admin: bool = False,
    bot_id: int | None = None,
    delete_mentions: bool = False,
) -> Violation | None:
    """Full pure decision used by handlers and by tests.

    ``sender_is_admin`` is the cached result of ``get_chat_member`` for the
    author (administrator/creator).  ``is_bot_admin`` means the author is one
    of the bot's own ADMIN_IDS.
    """

    if is_bot_admin or sender_is_admin:
        return None
    if is_exempt_message(message, bot_id=bot_id):
        return None
    return detect_message(message, delete_mentions=delete_mentions)
