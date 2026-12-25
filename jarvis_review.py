#!/usr/bin/env python3
"""Collect Quasar events and prepare a local day of evidence for Codex."""
import argparse
import datetime as dt
import hashlib
import json
import os
import plistlib
import re
import subprocess
import sys
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path
from statistics import median

import jarvis_checks as checks
import jarvis_journal as journal
from jarvis_outcomes import action_report, possible_repeat

import zhora_config as ZC
_cfg_station = str(((ZC.load_config().get("station") or {}).get("ip")) or "").strip()
_cfg_user = str(((ZC.load_config().get("station") or {}).get("ssh_user")) or "root").strip()
STATION = f"{_cfg_user}@{_cfg_station}" if _cfg_station else ""
REMOTE_LOG = "/tmp/quasar-conv.jsonl"
LABEL = "app.stationzhora.review-collector"
EVENTS = {"request", "transcript", "route", "response", "cancel", "progress", "cloud_response"}
KINDS = {"VoiceInput", "TextInput", "AsrResult", "AliceResponse", "DeferredAliceResponse", "CancelRequest"}
MARKERS = {
    "correction": r"^(?:нет[, ]+)?(?:я (?:не это |другое )?(?:просил|сказал)|не то\b|не так\b|"
                  r"ты (?:не понял|перепутал|ослышался)|я имел в виду|не об этом|я про\b)",
    "preference": r"\b(?:мне (?:не )?нравится|я (?:не люблю|предпочитаю|люблю)|"
                  r"давай (?:всегда|больше не)|(?:никогда|всегда) (?:не говори|говори|отвечай)|"
                  r"отвечай (?:короче|кратко|подробнее)|не хочу,? чтобы ты)\b",
    "mood_self_report": r"\b(?:у меня (?:сегодня )?(?:хорошее|плохое|ужасное|отличное) настроение|"
                        r"я (?:сегодня )?(?:злюсь|расстроен[а]?|устал[а]?|рад[а]?|на взводе))\b",
    "possible_wrong_wake": r"\b(?:я тебя не (?:звал|вызывал)|я не к тебе|это не тебе|ложное срабатывание)\b",
    "possible_new_scenario": r"\b(?:умеешь ли ты|ты умеешь|было бы (?:удобно|круто|здорово),? если)\b",
}
CAPABILITY_GAP = re.compile(r"\b(?:не умею|нет (?:такого инструмента|доступа|возможности)|могу только)\b", re.I)


def utc(value):
    return value.astimezone(dt.timezone.utc).isoformat(timespec="microseconds")


def station_rows(raw):
    parsed = []
    private_requests = set()
    for line in raw.splitlines():
        try:
            item = json.loads(line)
            request = item["request"]
            event = item["event"]
            ts = dt.datetime.fromisoformat(item["time"])
            if not ts.tzinfo or event not in EVENTS or not re.fullmatch(r"[a-fA-F0-9]{32}", request):
                continue
        except (ValueError, KeyError, TypeError):
            continue
        value = item.get("text")
        if journal.private_context(value):
            private_requests.add(request)
        parsed.append((line, item, request, event, value, utc(ts)))

    for line, item, request, event, value, ts in parsed:
        data = {"request": request}
        session = item.get("session", "")
        if isinstance(session, str) and re.fullmatch(r"[a-fA-F0-9-]{36}", session):
            data["session"] = session
        kind = item.get("kind")
        if isinstance(kind, str) and kind in KINDS:
            data["message_kind"] = kind
        if item.get("route") in ("llm", "yandex"):
            data["route"] = item["route"]
        for field in ("elapsed_ms", "delivered", "truncated"):
            if type(item.get(field)) in (int, bool):
                data[field] = item[field]
        if event in ("transcript", "request", "response") and isinstance(value, str) and value.strip():
            data["text"] = journal.redact(value, request in private_requests)
        event_id = hashlib.sha256(line.encode()).hexdigest()[:24]
        yield journal.row("quasar", event, data, event_id=event_id, ts=ts)


def collect():
    now = dt.datetime.now(dt.timezone.utc)
    with closing(journal.connect()) as db:
        # Poll by the last successful read and overlap for partial lines and rotation.
        checkpoint = db.execute(
            "SELECT max(ts) FROM events WHERE source='collector' AND kind='ok'"
        ).fetchone()[0]
    keep_from = now - dt.timedelta(days=journal.RETENTION_DAYS)
    since = dt.datetime.fromisoformat(checkpoint) - dt.timedelta(minutes=5) if checkpoint else keep_from
    cutoff = max(since, keep_from).strftime("%Y-%m-%dT%H:%M:%S")
    command = (
        f'base={REMOTE_LOG}; test -r "$base" || exit 3; '
        'for f in "$base.1" "$base"; do '
        'if test -r "$f"; then '
        f"""awk -v cutoff='{cutoff}' 'match($0, /"time"[[:space:]]*:[[:space:]]*"/) """
        """{if (substr($0, RSTART+RLENGTH, 19) >= cutoff) print}' "$f" || exit 4; """
        'fi; done'
    )
    try:
        remote = subprocess.run(
            ["/usr/bin/ssh", "-S", "none", "-T", "-p", "2222", "-o", "BatchMode=yes",
             "-o", "ConnectTimeout=4", STATION, command],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=12, check=True,
        )
        entries = list(station_rows(remote.stdout.decode("utf-8", errors="replace")))
        state = journal.row("collector", "ok", {"read": len(entries)}, ts=utc(now))
    except (OSError, subprocess.SubprocessError) as error:
        entries = []
        state = journal.row("collector", "error", {"error": type(error).__name__}, ts=utc(now))

    with closing(journal.connect()) as db, db:
        before = db.total_changes
        journal.insert(db, entries)
        imported = db.total_changes - before
        journal.insert(db, [state])
        db.execute("DELETE FROM events WHERE ts < ?", (utc(keep_from),))
    result = {"station": state[3], "station_events_added": imported}
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return 0 if state[3] == "ok" else 1


def summarize_station(requests):
    grouped = []
    for events in requests.values():
        signals = [e for e in events if e.get("kind") == "transcript" and e.get("text")]
        replies = [e for e in events if e.get("kind") == "response" and e.get("delivered")]
        routes = [e["route"] for e in events if e.get("route")]
        voice = any(e.get("message_kind") == "VoiceInput" for e in events)
        user_text = signals[-1]["text"] if signals else next(
            (e["text"] for e in events if e["kind"] == "request" and e.get("text")), ""
        )
        entry = {
            "id": events[0]["id"], "ts": events[0]["ts"], "source": "quasar",
            "kind": "station_request", "session": events[0].get("session"),
            "request": events[0]["request"], "route": routes[-1] if routes else None,
            "voice": voice, "user": user_text, "delivered": bool(replies),
            "cancelled": any(e["kind"] == "cancel" for e in events),
            "reply": next((e["text"] for e in reversed(replies) if e.get("text")), ""),
            "ms": replies[-1].get("elapsed_ms") if replies else None,
            "events": [{k: v for k, v in e.items() if k not in ("source", "session", "request")} for e in events],
        }
        grouped.append(entry)
    return grouped


def _words(text):
    return tuple(re.findall(r"\w+", text.casefold().replace("ё", "е")))


def link_station_chats(station, timeline):
    chats = defaultdict(list)
    for event in timeline:
        text = event.get("user", "")
        if event["source"] == "station" and event["kind"] == "chat" and text and not text.startswith("["):
            chats[_words(text)].append(event)

    matches = []
    tolerance = dt.timedelta(seconds=3)
    for entry in station:
        text = entry["user"]
        if entry["route"] != "llm" or not text or text.startswith("["):
            continue
        start = dt.datetime.fromisoformat(entry["ts"]) - tolerance
        end = dt.datetime.fromisoformat(entry["events"][-1]["ts"]) + tolerance
        candidates = [e for e in chats[_words(text)] if start <= dt.datetime.fromisoformat(e["ts"]) <= end]
        if len(candidates) == 1:
            matches.append((entry, candidates[0]))

    reuse = Counter(chat["id"] for _, chat in matches)
    for entry, chat in matches:
        if reuse[chat["id"]] == 1:
            entry["proxy_id"] = chat["id"]
            chat["station_id"] = entry["id"]


def feedback(timeline):
    candidates = []
    recent = {}
    for entry in timeline:
        if entry["kind"] == "chat":
            channel = entry["source"]
        elif entry["kind"] == "station_request" and not entry.get("proxy_id"):
            channel = "station"
        else:
            continue
        user = entry.get("user", "")
        if not user or user.startswith("["):
            continue
        tags = [name for name, pattern in MARKERS.items() if re.search(pattern, user, re.I)]
        if CAPABILITY_GAP.search(entry.get("reply", "")):
            tags.append("possible_missing_capability")
        previous = recent.get(channel)
        when = dt.datetime.fromisoformat(entry["ts"])
        previous_id = None
        if previous and dt.timedelta(0) <= when - previous[0] <= dt.timedelta(minutes=2):
            previous_id = previous[1]["id"]
            if possible_repeat(user, previous[1]["user"]):
                tags.append("possible_retry")
        if tags:
            candidates.append({"id": entry["id"], "previous_id": previous_id, "ts": entry["ts"],
                               "source": channel, "tags": tags})
        recent[channel] = (when, entry)
    return candidates


def analyze(rows):
    counts = Counter()
    health = []
    quasar_requests = defaultdict(list)
    timeline = []
    tool_outcomes = Counter()
    completed = {}
    chat_times = defaultdict(list)
    for event_id, ts, source, kind, raw in rows:
        if source in ("probe", "review"):
            continue
        counts[f"{source}.{kind}"] += 1
        event = {"id": event_id, "ts": ts, "source": source, "kind": kind, **json.loads(raw)}
        if source == "quasar":
            quasar_requests[event["request"]].append(event)
        elif source == "station" and kind == "music_result":
            completed[event["step"]["job_id"]] = event
        elif source == "collector":
            health.append(event)
        else:
            timeline.append(event)
            if kind == "chat":
                chat_times[source].append(event["ms"])
    for event in timeline:
        if event["kind"] != "chat":
            continue
        for step in event["steps"]:
            result = completed.get(step.get("job_id"))
            if result and event["source"] == "station":
                step.update(result["step"])
                event.setdefault("upstream", []).extend(result.get("upstream", []))
                event["music_completed_at"] = result["ts"]
            tool_outcomes[f"{step['name']}.{step.get('outcome', 'unfinished')}"] += 1

    station = summarize_station(quasar_requests)
    link_station_chats(station, timeline)
    timeline.extend(station)
    timeline.sort(key=lambda e: e["ts"])
    candidates = feedback(timeline)
    action_totals, action_details = action_report(timeline, candidates)
    summary = {
        "event_counts": dict(counts),
        "attention": checks.attention(timeline, action_details, candidates),
        "station_requests": len(station),
        "station_requests_linked_to_proxy": sum("proxy_id" in e for e in station),
        "station_voice_without_text_or_delivery": sum(e["voice"] and not e["delivered"] and not e["user"] for e in station),
        "station_cancelled_requests": sum(e["cancelled"] for e in station),
        "station_delivered_responses": sum(e["delivered"] for e in station),
        "chat_statuses": dict(Counter(f"{e['source']}.{e.get('status', 'unknown')}" for e in timeline if e["kind"] == "chat")),
        "chat_finish_reasons": dict(Counter(e["finish"] for e in timeline if e["kind"] == "chat" and e.get("finish"))),
        "chat_latency_ms": {k: {"median": median(v), "max": max(v)} for k, v in chat_times.items()},
        "tool_outcomes": dict(tool_outcomes),
        "music_selection": dict(Counter(
            step["selection"] for e in timeline if e["source"] in ("station", "telegram")
            for step in e.get("steps", []) if step.get("selection")
        )),
        "spotify_recovery": dict(Counter(
            f"{step['recovery']}.{step.get('outcome', 'unfinished')}"
            for e in timeline if e["source"] in ("station", "telegram")
            for step in e.get("steps", []) if step.get("recovery")
        )),
        "action_outcomes": action_totals,
        "telegram_voice_replies": dict(Counter(
            e.get("reply_outcome") or ("legacy_accepted" if e.get("delivered") else "no_receipt")
            for e in timeline if e["source"] == "telegram" and e["kind"] == "voice"
        )),
        "feedback_candidates": dict(Counter(tag for e in candidates for tag in e["tags"])),
        "collector_first_poll": health[0]["ts"] if health else None,
        "collector_last_poll": health[-1]["ts"] if health else None,
        "collector_gaps_over_three_minutes": [
            {"from": a["ts"], "to": b["ts"]} for a, b in zip(health, health[1:])
            if dt.datetime.fromisoformat(b["ts"]) - dt.datetime.fromisoformat(a["ts"]) > dt.timedelta(minutes=3)
        ],
    }
    return summary, candidates, action_details, timeline, health


def mark_fixes(scenarios, *, ts=None):
    ts = ts or journal.timestamp()
    with closing(journal.connect()) as db, db:
        journal.insert(db, [journal.row("review", "fix", {"scenario": name}, ts=ts)
                            for name in sorted(set(scenarios))])
    print(json.dumps({"since": ts, "scenarios": scenarios}))


def fix_checks(db, end):
    # Only the latest deployment visible on the requested date defines each comparison.
    markers = {}
    for ts, raw in db.execute(
        "SELECT ts, data FROM events WHERE source='review' AND kind='fix' AND ts < ? ORDER BY ts",
        (utc(end),),
    ):
        name = json.loads(raw).get("scenario")
        if name in checks.SCENARIOS:
            markers[name] = ts
    if not markers:
        return {}
    start = dt.datetime.fromisoformat(min(markers.values())) - dt.timedelta(days=1)
    rows = db.execute(
        "SELECT id, ts, source, kind, data FROM events WHERE ts >= ? AND ts < ? "
        "AND source IN ('station','quasar','calendar_watcher') ORDER BY ts, rowid",
        (utc(start), utc(end)),
    )
    _, _, actions, timeline, _ = analyze(rows)
    return checks.compare(markers, timeline, actions)


def report(day, summary_only):
    start = dt.datetime.combine(day, dt.time.min, tzinfo=journal.TZ)
    end = start + dt.timedelta(days=1)
    with closing(journal.connect()) as db:
        rows = db.execute(
            "SELECT id, ts, source, kind, data FROM events WHERE ts >= ? AND ts < ? ORDER BY ts, rowid",
            (utc(start), utc(end)),
        ).fetchall()
        comparisons = fix_checks(db, end)
    summary, candidates, action_details, timeline, health = analyze(rows)
    summary = {"date": day.isoformat(), "timezone": str(journal.TZ), "fix_checks": comparisons, **summary}
    result = {"summary": summary}
    if not summary_only:
        result.update(feedback=candidates, actions=action_details, timeline=timeline, collector=health)
    print(json.dumps(result, ensure_ascii=False, indent=2))


def install():
    path = Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"
    path.parent.mkdir(parents=True, exist_ok=True)
    state = journal.state_dir()
    payload = plistlib.dumps({
        "Label": LABEL,
        "ProgramArguments": [sys.executable, str(Path(__file__).resolve()), "collect"],
        "WorkingDirectory": str(journal.BASE),
        "RunAtLoad": True,
        "StartInterval": 60,
        "StandardOutPath": os.devnull,
        "StandardErrorPath": str(state / "collector-error.log"),
    })
    domain = f"gui/{os.getuid()}"
    loaded = subprocess.run(["launchctl", "print", f"{domain}/{LABEL}"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
    if not path.exists() or path.read_bytes() != payload:
        path.write_bytes(payload)
        if loaded:
            subprocess.run(["launchctl", "bootout", f"{domain}/{LABEL}"], check=True)
            loaded = False
    if not loaded:
        subprocess.run(["launchctl", "bootstrap", domain, str(path)], check=True)
    print(f"{LABEL} loaded (60s)")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("install")
    commands.add_parser("collect")
    mark = commands.add_parser("mark-fix", help="Start tracking real outcomes after deployment")
    mark.add_argument("scenarios", nargs="+", choices=checks.SCENARIOS)
    review = commands.add_parser("report")
    review.add_argument("--date", type=dt.date.fromisoformat, default=dt.datetime.now(journal.TZ).date())
    review.add_argument("--summary-only", action="store_true")
    args = parser.parse_args()
    if args.command == "install":
        install()
    elif args.command == "collect":
        return collect()
    elif args.command == "mark-fix":
        mark_fixes(args.scenarios)
    else:
        report(args.date, args.summary_only)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
