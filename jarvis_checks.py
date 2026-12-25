"""Offline evidence for fixes. Only fixed labels, counts, timings and event IDs leave this module."""
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from statistics import median

from jarvis_outcomes import MUSIC_SCENARIOS, greeting_kind, playlist_scenario

SCENARIOS = ("morning", "goodnight", *MUSIC_SCENARIOS, "calendar_retry")


def attention(timeline, actions, feedback=()):
    groups = defaultdict(list)
    for event in timeline:
        if event["kind"] == "station_request" and event["delivered"]:
            elapsed = event.get("ms")
            if elapsed is not None and elapsed >= 13500:
                groups["over_budget" if elapsed >= 15000 else "near_budget"].append(event["id"])
        if event["kind"] == "chat" and event["source"] in ("station", "telegram"):
            if event.get("status", 0) != 200:
                groups["proxy_error"].append(event["id"])
            for step in event.get("steps", []):
                if step.get("outcome") == "error":
                    groups["tool_error"].append(event["id"])
    for item in feedback:
        if item["source"] in ("station", "telegram"):
            for tag in item["tags"]:
                if tag in {"correction", "possible_retry", "possible_wrong_wake", "possible_missing_capability"}:
                    groups[tag].append(item["id"])
    for action in actions:
        if action["source"] not in ("station", "telegram"):
            continue
        if action["outcome"] != "confirmed":
            groups[action["service"] + "." + action["outcome"]].append(action["id"])
        if action.get("skip_after_play_id"):
            groups["quick_skip"].append(action["id"])
    return {name: {"count": len(set(ids)), "recent_ids": list(dict.fromkeys(ids))[-3:]}
            for name, ids in groups.items()}


def _voice_result(chat, station, action, scenario):
    elapsed = station.get("ms")
    if chat.get("status") != 200 or (elapsed is not None and elapsed >= 15000):
        return "failed"
    if scenario in MUSIC_SCENARIOS:
        if not action:
            return "missed_route"
        if action["outcome"] in {"no_match", "no_tracks", "catalog_error", "command_error",
                                  "possible_misroute", "no_action_observed", "budget_exhausted"}:
            return "failed"
        if action["outcome"] != "confirmed" or "play" not in action["observed"]:
            return "unverified"
        if action["repeat_signal"]:
            return "check_repeat"
        if any(s.get("name") == "spotify_play_search" for s in chat.get("steps", [])):
            return "check_personalization"
    if not station.get("delivered") or station.get("cancelled") or elapsed is None or not chat.get("sent"):
        return "unverified"
    return "confirmed"


def samples(timeline, actions):
    # Count one sample per Quasar request, even when proxy attribution is ambiguous.
    chats = {e["id"]: e for e in timeline if e["kind"] == "chat" and e["source"] == "station"}
    spotify = {a["id"]: a for a in actions if a["service"] == "spotify"}
    skipped = {a["skip_after_play_id"] for a in actions if a.get("skip_after_play_id")}
    pending = None
    for event in timeline:
        if event["source"] == "calendar_watcher":
            if event["kind"] == "poll_error":
                if pending:
                    yield "calendar_retry", pending, "unverified", None
                pending = event if event.get("error") in {"URLError", "TimeoutError", "ConnectionError"} else None
            elif event["kind"] == "poll_recovered" and pending:
                ms = round((datetime.fromisoformat(event["ts"]) - datetime.fromisoformat(pending["ts"])).total_seconds() * 1000)
                yield "calendar_retry", pending, "under_20s" if ms < 20000 else "slow_recovery", ms
                pending = None
        if event["kind"] != "station_request":
            continue
        text = event.get("user", "")
        scenario = greeting_kind(text) or playlist_scenario(text)
        if not scenario:
            continue
        chat = chats.get(event.get("proxy_id"))
        if not chat:
            yield scenario, event, "unverified", event.get("ms")
            continue
        result = _voice_result(chat, event, spotify.get(chat["id"]), scenario)
        if result == "confirmed" and chat["id"] in skipped:
            result = "check_skip"
        yield scenario, chat, result, event.get("ms")
    if pending:
        yield "calendar_retry", pending, "unverified", None


def compare(markers, timeline, actions):
    buckets = {key: {"before": [], "after": []} for key in markers}
    starts = {key: (datetime.fromisoformat(ts) - timedelta(days=1)).isoformat(timespec="microseconds")
              for key, ts in markers.items()}
    for scenario, event, outcome, ms in samples(timeline, actions):
        if scenario in markers and event["ts"] >= starts[scenario]:
            phase = "after" if event["ts"] >= markers[scenario] else "before"
            buckets[scenario][phase].append((event["id"], outcome, ms))
    checks = {}
    for scenario, phases in buckets.items():
        check = {"since": markers[scenario]}
        for phase, rows in phases.items():
            durations = [ms for _, _, ms in rows if ms is not None]
            check[phase] = {"count": len(rows), "outcomes": dict(Counter(r[1] for r in rows)),
                            "median_ms": median(durations) if durations else None}
        after = phases["after"]
        problems = [key for key, result, _ in after if result not in {"confirmed", "under_20s"}]
        check["state"] = "awaiting_data" if not after else "review" if problems else "observed_ok"
        check["evidence"] = problems[-3:] or [r[0] for r in (after or phases["before"])[-3:]]
        checks[scenario] = check
    return checks
