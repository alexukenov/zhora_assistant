#!/usr/bin/env python3
"""Read-only Telegram messages & dialogs reader for Jarvis (Telethon).
Does NOT mark messages as read.
"""
import argparse
import asyncio
from datetime import datetime, timedelta, timezone
import json
import socket
import sys
from pathlib import Path
from telethon import TelegramClient

BASE_DIR = Path(__file__).resolve().parent
SESSION = str(BASE_DIR / "tg_jarvis")
CREDS = BASE_DIR / "tg_creds.json"
EKAT_TZ = timezone(timedelta(hours=5))
TELEGRAM_SERVICE_ID = 777000

_CYR_TO_LAT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}
_LAT_TO_CYR_PAIRS = [
    ("shch", "щ"), ("zh", "ж"), ("kh", "х"), ("ts", "ц"), ("ch", "ч"),
    ("sh", "ш"), ("yu", "ю"), ("ya", "я"), ("yo", "ё"), ("ye", "е"),
    ("a", "а"), ("b", "б"), ("v", "в"), ("w", "в"), ("g", "г"), ("d", "д"),
    ("e", "е"), ("z", "з"), ("i", "и"), ("j", "й"), ("y", "й"), ("k", "к"),
    ("c", "к"), ("l", "л"), ("m", "м"), ("n", "н"), ("o", "о"), ("p", "п"),
    ("r", "р"), ("s", "с"), ("t", "т"), ("u", "у"), ("f", "ф"), ("h", "х"),
]


def _enable_ipv4_only() -> None:
    """Force IPv4 DNS resolution to avoid IPv6 stalls over some VPNs."""
    orig = socket.getaddrinfo

    def _ipv4(host, port, family=0, type=0, proto=0, flags=0):
        return orig(host, port, socket.AF_INET, type, proto, flags)

    socket.getaddrinfo = _ipv4


def transliterate_variants(query: str) -> list[str]:
    """Return lowercased query and basic cyrillic<->latin variants for chat matching."""
    q = (query or "").strip().lower().lstrip("@")
    if not q:
        return []
    variants = [q]
    # cyrillic -> latin
    lat = "".join(_CYR_TO_LAT.get(ch, ch) for ch in q)
    if lat and lat not in variants:
        variants.append(lat)
    # also common Russian name variants like x -> ks / алекс -> alex
    if "алекс" in q:
        variants.append(q.replace("алекс", "alex"))
    if "кс" in q:
        variants.append(lat.replace("ks", "x"))
    # latin -> cyrillic
    cyr = q
    for src, dst in _LAT_TO_CYR_PAIRS:
        cyr = cyr.replace(src, dst)
    if cyr and cyr not in variants:
        variants.append(cyr)
    return variants


def match_dialog_query(query: str, name: str, username: str = "") -> int:
    """Return match score (0 = no match, 1 = substring, 2 = exact/prefix)."""
    variants = transliterate_variants(query)
    if not variants:
        return 0
    hay_name = (name or "").lower()
    hay_user = (username or "").lower().lstrip("@")
    best = 0
    for v in variants:
        if v == hay_name or (hay_user and v == hay_user):
            return 2
        if hay_name.startswith(v) or (hay_user and hay_user.startswith(v)):
            best = max(best, 2)
        elif v in hay_name or (hay_user and v in hay_user):
            best = max(best, 1)
    return best


def format_rel_time(dt: datetime | None, now: datetime | None = None) -> str:
    """Format message datetime in configured timezone relative to now."""
    if dt is None:
        return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    local_dt = dt.astimezone(EKAT_TZ)
    ref = (now or datetime.now(EKAT_TZ)).astimezone(EKAT_TZ)
    diff = ref - local_dt
    sec = int(diff.total_seconds())
    if sec < 60:
        return "только что"
    if sec < 3600:
        return f"{sec // 60} мин назад"
    if local_dt.date() == ref.date():
        return f"сегодня {local_dt.strftime('%H:%M')}"
    if local_dt.date() == (ref - timedelta(days=1)).date():
        return f"вчера {local_dt.strftime('%H:%M')}"
    return local_dt.strftime("%d.%m %H:%M")


def describe_message_text(msg, limit: int = 220) -> str:
    """Extract clean text or media placeholder from a Telethon message."""
    if msg is None:
        return ""
    text = (getattr(msg, "text", None) or getattr(msg, "message", None) or "").strip()
    if text:
        one_line = " ".join(text.split())
        return one_line[:limit] + ("…" if len(one_line) > limit else "")
    if getattr(msg, "voice", None):
        return "[голосовое]"
    if getattr(msg, "video_note", None):
        return "[видеокружок]"
    if getattr(msg, "sticker", None):
        return "[стикер]"
    if getattr(msg, "photo", None):
        return "[фото]"
    if getattr(msg, "video", None):
        return "[видео]"
    if getattr(msg, "document", None):
        return "[файл]"
    return "[медиа/вложение]"


def sender_display_name(sender, fallback: str = "") -> str:
    """Build readable display name from a Telethon User/Chat/Channel object."""
    if sender is None:
        return fallback or "Собеседник"
    first = getattr(sender, "first_name", None) or ""
    last = getattr(sender, "last_name", None) or ""
    full = f"{first} {last}".strip()
    if full:
        return full
    title = getattr(sender, "title", None)
    if title:
        return title
    username = getattr(sender, "username", None)
    if username:
        return f"@{username}"
    return fallback or "Собеседник"


def classify_dialog_summary(
    *,
    name: str,
    is_user: bool,
    is_group: bool,
    is_channel: bool,
    is_bot: bool,
    entity_id: int | None,
    unread_count: int,
    unread_mentions: int,
    last_out: bool,
    last_dt: datetime | None,
    last_text: str,
    now: datetime | None = None,
) -> dict:
    """Pure helper that classifies a dialog into unread / awaiting_reply / my_recent."""
    ref = (now or datetime.now(EKAT_TZ)).astimezone(EKAT_TZ)
    is_recent = True
    if last_dt is not None:
        dt_aware = last_dt if last_dt.tzinfo else last_dt.replace(tzinfo=timezone.utc)
        is_recent = (ref - dt_aware.astimezone(EKAT_TZ)) <= timedelta(days=7)

    is_service = entity_id == TELEGRAM_SERVICE_ID
    is_unread = unread_count > 0 and not is_channel
    is_direct_awaiting = (
        is_user
        and not is_bot
        and not is_service
        and not last_out
        and is_recent
    )
    is_group_awaiting = is_group and unread_mentions > 0 and is_recent
    is_my_recent = not is_channel and not is_service and last_out and is_recent

    return {
        "chat": name or "Без имени",
        "chat_type": "group" if is_group else ("channel" if is_channel else ("bot" if is_bot else "direct")),
        "unread_count": unread_count,
        "unread_mentions": unread_mentions,
        "awaiting_reply": is_direct_awaiting or is_group_awaiting,
        "awaiting_reason": (
            "упоминание в группе"
            if is_group_awaiting
            else ("непрочитано" if unread_count > 0 else "прочитано, без ответа")
        ),
        "is_unread": is_unread,
        "is_my_recent": is_my_recent,
        "last_from": "Я" if last_out else (name or "Собеседник"),
        "time": format_rel_time(last_dt, ref),
        "last_message": last_text,
    }


async def _fetch_recent_messages(client: TelegramClient, entity, limit: int, unread_count: int = 0) -> list[dict]:
    msgs = []
    idx = 0
    async for m in client.iter_messages(entity, limit=limit):
        text = describe_message_text(m)
        if not text:
            idx += 1
            continue
        if getattr(m, "out", False):
            who = "Я"
        else:
            sender = getattr(m, "sender", None)
            if sender is None:
                try:
                    sender = await m.get_sender()
                except Exception:
                    sender = None
            who = sender_display_name(sender)
        msgs.append({
            "from": who,
            "text": text,
            "time": format_rel_time(getattr(m, "date", None)),
            "unread": idx < unread_count and not getattr(m, "out", False),
        })
        idx += 1
    msgs.reverse()  # chronological order
    return msgs


async def run_reader(mode: str = "overview", query: str = "", limit: int = 50) -> dict:
    if not CREDS.exists():
        return {"error": "Не найден tg_creds.json, запусти setup_telegram.py"}
    creds = json.loads(CREDS.read_text(encoding="utf-8"))
    client = TelegramClient(SESSION, int(creds["api_id"]), creds["api_hash"])
    await client.connect()
    try:
        if not await client.is_user_authorized():
            return {"error": "Сессия Telegram не авторизована, запусти setup_telegram.py"}

        now = datetime.now(EKAT_TZ)
        if query and mode == "overview":
            mode = "chat"

        if mode == "chat":
            if not query.strip():
                return {"error": "Не указан собеседник или чат для поиска."}
            candidates = []
            async for d in client.iter_dialogs(limit=max(limit, 60)):
                name = d.name or "Без имени"
                username = getattr(d.entity, "username", None) or ""
                score = match_dialog_query(query, name, username)
                if score > 0:
                    candidates.append((score, d))
            candidates.sort(key=lambda item: item[0], reverse=True)
            chats = []
            for idx, (_, d) in enumerate(candidates[:3]):
                msg_limit = 8 if idx == 0 else 3
                msgs = await _fetch_recent_messages(client, d.entity, limit=msg_limit, unread_count=d.unread_count)
                last_msg = d.message
                chats.append({
                    "chat": d.name or "Без имени",
                    "chat_type": "group" if d.is_group else ("channel" if getattr(d.entity, "broadcast", False) else "direct"),
                    "unread_count": d.unread_count,
                    "awaiting_reply": bool(last_msg and not getattr(last_msg, "out", False) and not getattr(d.entity, "broadcast", False)),
                    "messages": msgs,
                })
            return {"mode": "chat", "filter": query, "chats": chats}

        unread_list = []
        awaiting_list = []
        my_recent_list = []
        unread_entities = []

        async for d in client.iter_dialogs(limit=limit):
            msg = d.message
            if msg is None:
                continue
            entity = d.entity
            is_channel = bool(getattr(entity, "broadcast", False))
            is_bot = bool(getattr(entity, "bot", False))
            entity_id = getattr(entity, "id", None)
            unread_mentions = int(getattr(d, "unread_mentions_count", 0) or 0)
            info = classify_dialog_summary(
                name=d.name or "Без имени",
                is_user=bool(d.is_user),
                is_group=bool(d.is_group),
                is_channel=is_channel,
                is_bot=is_bot,
                entity_id=entity_id,
                unread_count=int(d.unread_count or 0),
                unread_mentions=unread_mentions,
                last_out=bool(getattr(msg, "out", False)),
                last_dt=getattr(msg, "date", None),
                last_text=describe_message_text(msg),
                now=now,
            )

            if info["is_unread"]:
                unread_entities.append((d, info))
            if info["awaiting_reply"]:
                awaiting_list.append({
                    "chat": info["chat"],
                    "chat_type": info["chat_type"],
                    "unread_count": info["unread_count"],
                    "unread_mentions": info["unread_mentions"],
                    "reason": info["awaiting_reason"],
                    "time": info["time"],
                    "last_message": info["last_message"],
                })
            if info["is_my_recent"]:
                my_recent_list.append({
                    "chat": info["chat"],
                    "chat_type": info["chat_type"],
                    "time": info["time"],
                    "last_message": info["last_message"],
                })

        if mode == "my_recent":
            return {
                "mode": "my_recent",
                "my_recent_count": len(my_recent_list),
                "my_recent": my_recent_list[:8],
            }

        if mode == "awaiting_reply":
            return {
                "mode": "awaiting_reply",
                "awaiting_reply_count": len(awaiting_list),
                "awaiting_reply": awaiting_list[:10],
            }

        # Default "overview": enrich top-5 unread dialogs with up to 3 recent messages (shows group senders!)
        for idx, (d, info) in enumerate(unread_entities[:8]):
            entry = {
                "chat": info["chat"],
                "chat_type": info["chat_type"],
                "unread_count": info["unread_count"],
                "unread_mentions": info["unread_mentions"],
                "time": info["time"],
                "last_message": info["last_message"],
            }
            if idx < 5 and (info["unread_count"] > 1 or info["chat_type"] == "group"):
                entry["messages"] = await _fetch_recent_messages(
                    client, d.entity, limit=min(max(info["unread_count"], 1), 3), unread_count=info["unread_count"]
                )
            unread_list.append(entry)

        return {
            "mode": "overview",
            "unread_chats_count": len(unread_entities),
            "unread": unread_list,
            "awaiting_reply_count": len(awaiting_list),
            "awaiting_reply": awaiting_list[:8],
        }
    finally:
        await client.disconnect()


def main():
    parser = argparse.ArgumentParser(description="Read-only Telegram reader for Jarvis")
    parser.add_argument("positional_query", nargs="?", default="", help="Optional chat/sender filter")
    parser.add_argument("--mode", choices=["overview", "awaiting_reply", "chat", "my_recent"], default="overview")
    parser.add_argument("--query", default="", help="Chat/sender filter")
    parser.add_argument("--limit", type=int, default=50)
    args = parser.parse_args()

    query = (args.query or args.positional_query or "").strip()
    mode = args.mode
    if query and mode == "overview":
        mode = "chat"

    _enable_ipv4_only()
    result = asyncio.run(run_reader(mode=mode, query=query, limit=args.limit))
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
