#!/usr/bin/env python3
"""Read-only ICS calendar reader (Yandex 360 / Google Calendar / Nextcloud / Apple iCloud).
Supports recurring events, configurable timezone, filtering cancelled/declined events,
and extracting meeting links (Telemost/Meet/Zoom/Tolk/Teams/Jitsi).
"""
import datetime
import re
import subprocess
import time
import urllib.request
from pathlib import Path

import icalendar
import recurring_ical_events

import zhora_config as ZC

BASE_DIR = Path(__file__).resolve().parent
CAL_URL_FILE = ZC.get_data_dir() / "calendar_url.txt"
TZ = ZC.get_tz()
USER_EMAIL_HINT = ""

MEETING_LINK_RE = re.compile(
    r"https?://(?:[\w.-]*telemost\.[\w.-]*yandex\.[a-z]+|meet\.google\.com|[\w.-]*zoom\.us|"
    r"[\w.-]*ktalk\.ru|teams\.microsoft\.com|meet\.jit\.si|jazz\.sber\.ru|salutejazz\.ru|"
    r"[\w.-]*mts-link\.ru|[\w.-]*trueconf\.[a-z]+|[\w.-]*webinar\.ru)/[^\s<>\"')]+",
    re.I,
)
ANY_URL_RE = re.compile(r"https?://[^\s<>\"')]+", re.I)

_ICS_CACHE: dict[str, dict] = {}


def _get_calendar_feeds() -> list[dict]:
    feeds = ZC.get_calendar_feeds()
    if not feeds and CAL_URL_FILE.exists():
        legacy = ZC.normalize_ics_url(CAL_URL_FILE.read_text(encoding="utf-8"))
        if legacy:
            feeds = [{"name": ZC.infer_calendar_name(legacy), "url": legacy}]
    return feeds


def _load_single_calendar(url: str, max_age_sec: float = 60.0):
    norm_url = ZC.normalize_ics_url(url)
    now_m = time.monotonic()
    cached = _ICS_CACHE.get(norm_url)
    if cached and cached.get("cal") is not None and (now_m - float(cached.get("ts") or 0.0)) < max_age_sec:
        return cached["cal"]
    req = urllib.request.Request(norm_url, headers={"User-Agent": "StationZhoraCalendar/1.0"})
    with urllib.request.urlopen(req, timeout=8.0) as resp:
        raw = resp.read()
    cal = icalendar.Calendar.from_ical(raw)
    _ICS_CACHE[norm_url] = {"ts": now_m, "cal": cal}
    return cal


def _load_calendar(max_age_sec: float = 60.0):
    feeds = _get_calendar_feeds()
    if not feeds:
        raise RuntimeError("ICS-ссылка календаря не указана в настройках")
    return _load_single_calendar(feeds[0]["url"], max_age_sec=max_age_sec)


def _is_declined_by_me(event) -> bool:
    if str(event.get("STATUS", "")).upper() == "CANCELLED":
        return True
    hint = (str(((ZC.load_config().get("calendar") or {}).get("user_email_hint")) or USER_EMAIL_HINT)).strip().lower()
    if not hint:
        return False
    attendees = event.get("ATTENDEE")
    if not attendees:
        return False
    if not isinstance(attendees, list):
        attendees = [attendees]
    for att in attendees:
        val = str(att).lower()
        if hint in val:
            partstat = str(att.params.get("PARTSTAT", "")).upper() if hasattr(att, "params") else ""
            if partstat == "DECLINED":
                return True
    return False


def _extract_meeting_link(event) -> str:
    # 1. Check RFC 7986 CONFERENCE property (Yandex 360 puts Telemost link here)
    conf = event.get("CONFERENCE")
    if conf:
        items = conf if isinstance(conf, list) else [conf]
        for item in items:
            s = str(item or "").strip()
            if s.lower().startswith(("http://", "https://")):
                return s.rstrip(".,;)")
    # 2. Search known meeting URLs across DESCRIPTION / LOCATION / URL
    fields = [
        str(event.get("DESCRIPTION", "") or ""),
        str(event.get("LOCATION", "") or ""),
        str(event.get("URL", "") or ""),
    ]
    joined = "\n".join(fields)
    m = MEETING_LINK_RE.search(joined)
    if m:
        return m.group(0).rstrip(".,;)")
    loc = str(event.get("LOCATION", "") or "")
    m2 = ANY_URL_RE.search(loc)
    return m2.group(0).rstrip(".,;)") if m2 else ""


def _to_local_dt(val):
    if val is None:
        return None, False
    dt = val.dt if hasattr(val, "dt") else val
    if isinstance(dt, datetime.datetime):
        if dt.tzinfo is None:
            return dt.replace(tzinfo=TZ), False
        return dt.astimezone(TZ), False
    if isinstance(dt, datetime.date):
        return datetime.datetime(dt.year, dt.month, dt.day, 0, 0, tzinfo=TZ), True
    return None, False


def fetch_events(start_dt: datetime.datetime, end_dt: datetime.datetime, max_age_sec: float = 60.0) -> list[dict]:
    feeds = _get_calendar_feeds()
    if not feeds:
        raise RuntimeError("ICS-ссылка календаря не указана в настройках")
    out: list[dict] = []
    seen_uid: dict[tuple[str, str], dict] = {}
    seen_sig: dict[tuple[str, str, str], dict] = {}
    ok_count = 0
    last_err: Exception | None = None

    for feed in feeds:
        feed_url = feed["url"]
        feed_name = feed["name"]
        try:
            cal = _load_single_calendar(feed_url, max_age_sec=max_age_sec)
            raw_events = recurring_ical_events.of(cal).between(start_dt, end_dt)
            ok_count += 1
        except Exception as e:
            last_err = e
            print(f"[calendar] feed '{feed_name}' failed: {type(e).__name__}", flush=True)
            continue

        for ev in raw_events:
            if _is_declined_by_me(ev):
                continue
            sdt, is_all_day = _to_local_dt(ev.get("DTSTART"))
            edt, _ = _to_local_dt(ev.get("DTEND"))
            if sdt is None:
                continue
            if edt is None:
                edt = sdt + datetime.timedelta(minutes=30)
            summary = str(ev.get("SUMMARY", "Встреча без названия")).strip()
            uid = str(ev.get("UID", "")) or summary
            link = _extract_meeting_link(ev)
            event_url = str(ev.get("URL", "") or "").strip()

            uid_key = (uid, sdt.isoformat())
            sig_key = (summary.lower(), sdt.isoformat(), edt.isoformat())
            existing = seen_uid.get(uid_key) or seen_sig.get(sig_key)
            if existing is not None:
                if link and not existing.get("link"):
                    existing["link"] = link
                if event_url and not existing.get("event_url"):
                    existing["event_url"] = event_url
                continue

            item = {
                "uid": uid,
                "summary": summary,
                "start": sdt,
                "end": edt,
                "all_day": is_all_day,
                "link": link,
                "event_url": event_url,
                "location": str(ev.get("LOCATION", "") or "").strip()[:120],
                "calendar": feed_name,
            }
            seen_uid[uid_key] = item
            seen_sig[sig_key] = item
            out.append(item)

    if ok_count == 0 and last_err is not None:
        raise last_err
    out.sort(key=lambda x: x["start"])
    return out


RU_WEEKDAYS_SHORT = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]


def _fmt_event(e: dict, now: datetime.datetime) -> dict:
    sdt = e["start"]
    edt = e["end"]
    delta_min = int((sdt - now).total_seconds() // 60)
    res = {
        "title": e["summary"],
        "day": f"{RU_WEEKDAYS_SHORT[sdt.weekday()]} {sdt.strftime('%d.%m')}",
        "time": "весь день" if e["all_day"] else f"{sdt.strftime('%H:%M')}–{edt.strftime('%H:%M')}",
        "starts_in_min": delta_min,
        "has_link": bool(e["link"]),
        "link": e["link"],
    }
    if e.get("calendar"):
        res["calendar"] = e["calendar"]
    return res


def get_schedule(scope: str = "upcoming") -> dict:
    """scope: 'today', 'tomorrow', 'week', 'next', 'upcoming'."""
    now = datetime.datetime.now(TZ)
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    s = (scope or "upcoming").strip().lower()
    try:
        if s == "today":
            evs = fetch_events(today_start, today_start + datetime.timedelta(days=1))
            # Keep ongoing or future events today, plus mention count
            items = [_fmt_event(e, now) for e in evs if e["end"] > now or e["all_day"]]
            return {"scope": "сегодня", "count": len(items), "events": items[:10]}
        if s == "tomorrow":
            t0 = today_start + datetime.timedelta(days=1)
            evs = fetch_events(t0, t0 + datetime.timedelta(days=1))
            return {"scope": "завтра", "count": len(evs), "events": [_fmt_event(e, now) for e in evs[:10]]}
        if s == "week":
            evs = fetch_events(now - datetime.timedelta(minutes=30), today_start + datetime.timedelta(days=7))
            return {"scope": "ближайшие 7 дней", "count": len(evs), "events": [_fmt_event(e, now) for e in evs[:15]]}
        # 'next' or 'upcoming': check today first, if empty show next 7 days
        evs = fetch_events(now - datetime.timedelta(minutes=15), today_start + datetime.timedelta(days=7))
        timed = [e for e in evs if not e["all_day"] and e["end"] > now]
        today_evs = [e for e in timed if e["start"].date() == now.date()]
        return {
            "scope": "ближайшие встречи",
            "today_count": len(today_evs),
            "today_events": [_fmt_event(e, now) for e in today_evs[:8]],
            "next_events_7d": [_fmt_event(e, now) for e in timed[:8]],
        }
    except Exception as e:
        return {"error": f"Ошибка чтения календаря: {e}"}


def open_next_meeting_link() -> dict:
    now = datetime.datetime.now(TZ)
    try:
        evs = fetch_events(now - datetime.timedelta(minutes=30), now + datetime.timedelta(days=3))
        for e in evs:
            if not e["all_day"] and e["end"] > now and e["link"]:
                subprocess.Popen(["open", e["link"]])
                return {
                    "ok": True,
                    "opened": e["link"],
                    "title": e["summary"],
                    "time": e["start"].strftime("%d.%m %H:%M"),
                }
        return {"error": "У ближайших встреч не найдена ссылка на созвон"}
    except Exception as e:
        return {"error": f"Не удалось открыть ссылку встречи: {e}"}
