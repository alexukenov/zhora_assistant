"""Private local telemetry shared by Jarvis services and the daily review."""
import datetime as dt
import json
import os
import re
import sqlite3
import time
import uuid
from contextlib import closing
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

import zhora_config as ZC

BASE = Path(__file__).resolve().parent
STATE = ZC.get_data_dir() / "journal"
TZ = ZC.get_tz()
RETENTION_DAYS = 30
MAX_TEXT = 1200
PRIVATE_CONTEXT = re.compile(
    r"заметк|напоминан|парол|токен|секретн|календар|созвон|конференц|телемост|"
    r"трекер|gitlab|git\s*lab|studio[- ]?\d|непрочитан|кто (?:мне )?писал|личн\w+ переписк",
    re.I,
)
SECRET_PATTERN = re.compile(
    r"(?:https?://|webcal://)\S+|www\.\S+|"
    r"\b(?:bearer|basic)\s+[\w+./=-]+|"
    r"\b\d{6,}:\S+|\b[\w+=/-]{28,}\b|"
    r"""(?:api[_ -]?key|bot[_ -]?token|access[_ -]?token|client[_ -]?secret)\s*["']?\s*[:=]\s*["']?[^\s"',}]+""",
    re.I,
)


def timestamp():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="microseconds")


def state_dir():
    STATE.mkdir(parents=True, mode=0o700, exist_ok=True)
    STATE.chmod(0o700)
    return STATE


def connect():
    path = state_dir() / "events.sqlite3"
    os.close(os.open(path, os.O_WRONLY | os.O_CREAT, 0o600))
    path.chmod(0o600)
    db = sqlite3.connect(path, timeout=0.25)
    try:
        db.execute("PRAGMA secure_delete = ON")
        db.execute("""CREATE TABLE IF NOT EXISTS events (
            id TEXT PRIMARY KEY, ts TEXT NOT NULL, source TEXT NOT NULL,
            kind TEXT NOT NULL, data TEXT NOT NULL
        )""")
        db.execute("CREATE INDEX IF NOT EXISTS events_by_time ON events(ts)")
        db.execute("CREATE INDEX IF NOT EXISTS events_by_source ON events(source, ts)")
    except Exception:
        db.close()
        raise
    return db


@lru_cache(maxsize=1)
def _known_secrets():
    values = set()
    for path in (BASE / "gemini.key", BASE / "soloist.key", BASE / "calendar_url.txt",
                 Path.home() / ".tracker_token"):
        try:
            values.add(path.read_text().strip())
        except (OSError, ValueError):
            pass
    for name, keys in (
        ("jarvis_tg_bot.json", ("bot_token", "chat_id")),
        ("spotify_api.json", ("client_id", "client_secret")),
        ("tg_creds.json", ("api_id", "api_hash", "phone")),
    ):
        try:
            data = json.loads((BASE / name).read_text())
            values.update(str(data[key]) for key in keys if isinstance(data.get(key), (str, int)))
        except (OSError, ValueError, AttributeError):
            pass
    return tuple(sorted((v for v in values if len(v) >= 5), key=len, reverse=True))


def private_context(value):
    return isinstance(value, str) and bool(PRIVATE_CONTEXT.search(value))


@lru_cache(maxsize=4)
def _saved_texts(path, _mtime_ns):
    try:
        entries = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ()
    if not isinstance(entries, list):
        return ()
    texts = (" ".join(entry["text"].split()).casefold() for entry in entries
             if isinstance(entry, dict) and isinstance(entry.get("text"), str))
    return tuple(text for text in texts if len(text) >= 8)


def _contains_saved_text(value):
    for name in ("notes.json", "reminders.json"):
        path = BASE / name
        try:
            texts = _saved_texts(path, path.stat().st_mtime_ns)
        except OSError:
            continue
        if any(text in value for text in texts):
            return True
    return False


def redact(value, private=False, *, reviewed=False):
    if not isinstance(value, str) or not value.strip():
        return ""
    if private or (not reviewed and private_context(value)):
        return "[личный или рабочий контекст скрыт]"
    for secret in _known_secrets():
        value = value.replace(secret, "[скрыто]")
    value = SECRET_PATTERN.sub("[скрыто]", value)
    value = re.sub(r"</?speaker\b[^>]*>", "", value, flags=re.I)
    value = " ".join(value.split())
    if _contains_saved_text(value.casefold()):
        return "[личный или рабочий контекст скрыт]"
    return value[:MAX_TEXT]


def outcome(result):
    if isinstance(result, dict) and (result.get("error") or result.get("ok") is False):
        return "error"
    return "ok"


def ms(start):
    return round((time.monotonic() - start) * 1000)


def row(source, kind, data, *, event_id=None, ts=None):
    return (event_id or uuid.uuid4().hex, ts or timestamp(), source, kind,
            json.dumps(data, ensure_ascii=False, separators=(",", ":")))


def insert(db, rows):
    db.executemany("INSERT OR IGNORE INTO events VALUES (?, ?, ?, ?, ?)", rows)


def record(source, kind, *, event_id=None, ts=None, **data):
    """A telemetry failure must leave the service available."""
    try:
        with closing(connect()) as db, db:
            insert(db, [row(source, kind, data, event_id=event_id, ts=ts)])
    except (OSError, sqlite3.Error, ValueError) as error:
        print(f"[jarvis-journal] write failed: {type(error).__name__}", flush=True)


def profile_context():
    """Only reviewed local settings enter the prompt. Journal rows never enter it."""
    try:
        with (STATE / "profile.json").open(encoding="utf-8") as file:
            body = file.read(16385)
        if len(body) > 16384:
            return ""
        profile = json.loads(body)
    except (OSError, ValueError):
        return ""
    if not isinstance(profile, dict) or not isinstance(profile.get("preferences"), list):
        return ""
    instructions = []
    for item in profile["preferences"][:8]:
        if not isinstance(item, dict):
            continue
        rule = item.get("instruction")
        evidence = item.get("evidence")
        if (isinstance(rule, str) and 0 < len(rule) <= 240 and isinstance(evidence, list)
                and any(isinstance(ref, str) and ref for ref in evidence)):
            clean_rule = redact(rule, reviewed=True)
            if clean_rule and not clean_rule.startswith("["):
                instructions.append(clean_rule)
    return "\n".join(instructions)
