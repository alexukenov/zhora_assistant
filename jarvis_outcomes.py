"""Evidence about actions, independent of what the assistant said."""
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from difflib import SequenceMatcher

ACTION_TOOLS = {
    "spotify_control": ("spotify", "control"),
    "spotify_play_search": ("spotify", "play"),
    "spotify_play_mix": ("spotify", "play"),
    "telegram_send_message": ("telegram", "send"),
    "telegram_send_digest": ("telegram", "send"),
}
OPERATIONS = {
    "play", "pause", "next", "prev", "queue", "volume", "shuffle_on", "shuffle_off",
    "repeat_off", "repeat_track", "repeat_context", "send",
}
OUTCOMES = {
    "confirmed", "partial", "accepted_unverified", "state_unconfirmed", "state_unavailable",
    "buffering", "dispatch_unknown", "delivery_unknown", "receipt_missing", "rejected",
    "command_error", "catalog_error", "history_error", "no_history", "no_match", "no_tracks",
    "invalid_track", "invalid_intent", "not_configured", "budget_exhausted", "clarification",
    "retry_suppressed", "no_content",
}
SEND_INTENT = re.compile(r"\b(?:пришли|отправь|скинь|скидывай|перешли|кинь|закинь|вышли)\b")
TELEGRAM = re.compile(r"\b(?:телег\w*|telegram|тг|tg)\b")
LINK = re.compile(r"\b(?:ссылк\w*|url)\b")
MUSIC = re.compile(r"\b(?:музык\w*|трек\w*|песн\w*|плейлист\w*|альбом\w*|spotify|спотифа?й?)\b")
OTHER_PLAYER = re.compile(r"\b(?:youtube|ютуб\w*|видео|фильм\w*|яндекс\s+музык\w*)\b")
MUSIC_ACTIONS = {
    "queue": r"\bдобавь\b.*\b(?:в очередь|в конец очереди)\b",
    "play": r"\b(?:включи|поставь|запусти|проиграй|подбери|продолжи)\b",
    "pause": r"\b(?:пауза|паузу|приостанови)\b",
    "next": r"\b(?:переключи|пропусти|следующ\w+)\b",
    "prev": r"\b(?:предыдущ\w+|верни\s+(?:трек|песню))\b",
}


def greeting_kind(text):
    normalized = " ".join(re.findall(r"\w+", text.casefold().replace("ё", "е")))
    match = re.fullmatch(
        r"(?:джарвис )?(?:(?:я )?говорю )?(доброе утро|спокойной ночи)(?: джарвис)?", normalized
    )
    if match:
        return "morning" if match[1] == "доброе утро" else "goodnight"


MUSIC_SCENARIOS = ("wake_music", "wake_music_ru", "indie_folk", "focus_music", "tea_music", "sport_music", "evening_music", "romance_music")


def playlist_scenario(text):
    """Match the whole command so that artist, service and scheduling qualifiers survive."""
    normalized = " ".join(re.findall(r"\w+", text.casefold().replace("ё", "е")))
    prefix = r"(?:джарвис )?(?:(?:нормально|хорошо|ладно) )?(?:пожалуйста )?"
    command = r"(?:включи|поставь|запусти)(?: мне)?(?: пожалуйста)?"
    request = re.fullmatch(fr"{prefix}{command} (.+?)(?: пожалуйста)?", normalized)
    if not request:
        request = re.fullmatch(fr"{prefix}(.+?) {command}", normalized)
    if not request:
        return None
    subject = request[1]
    if re.fullmatch(r"(?:плейлист )?(?:инди ?фоль?к|indie folk)", subject):
        return "indie_folk"
    activity = re.fullmatch(r"(?:(?:какую|что) нибудь )?(?:фоновую )?(?:музык[ау]|плейлист) для (чайной церемонии|работы)", subject)
    if activity:
        return "focus_music" if activity[1] == "работы" else "tea_music"
    mood = re.fullmatch(r"(?:(?:какую нибудь )?музык[ау]|что нибудь) для (спорта|тренировки|вечернего расслабления|отдыха вечером|романтики|романтического вечера)", subject)
    if mood:
        if mood[1] in ("спорта", "тренировки"):
            return "sport_music"
        return "romance_music" if mood[1].startswith("роман") else "evening_music"
    russian = bool(re.search(r"\b(?:русскую|русская|русский|русскоязычную|на русском)\b", subject))
    subject = " ".join(re.sub(r"\b(?:русскую|русская|русский|русскоязычную|на русском)\b", "", subject).split())
    music = r"(?:какую нибудь )?музык[ау]|(?:какой нибудь )?плейлист|что нибудь"
    morning = r"(?:какую нибудь )?утренн(?:юю|яя) музык[ау]|(?:какой нибудь )?утренний плейлист|что нибудь утреннее"
    purpose = r"для пробуждения|чтобы проснуться|для утра"
    if re.fullmatch(fr"(?:{morning})(?: (?:{purpose}))?|(?:{music}|утреннюю) (?:{purpose})", subject):
        return "wake_music_ru" if russian else "wake_music"
    return None


def intent_hints(text):
    """Only explicit commands are useful as evidence of a possibly missed route."""
    text = text.casefold().replace("ё", "е")
    if re.search(r"\b(?:не надо|не нужно|не хочется|не включай|не отправляй|как (?:мне )?)\b", text):
        return []
    hints = []
    if SEND_INTENT.search(text) and TELEGRAM.search(text):
        hints.append("telegram.link" if LINK.search(text) else "telegram.send")
    if (MUSIC.search(text) or playlist_scenario(text)) and not OTHER_PLAYER.search(text):
        for action, pattern in MUSIC_ACTIONS.items():
            if re.search(pattern, text):
                hints.append(f"spotify.{action}")
                break
    return hints


def possible_repeat(user, previous):
    words = re.findall(r"\w+", user.casefold().replace("ё", "е"))
    earlier = re.findall(r"\w+", previous.casefold().replace("ё", "е"))
    scenario = playlist_scenario(user)
    return ((scenario is not None and scenario == playlist_scenario(previous))
            or (len(words) >= 3 and words == earlier)
            or (min(len(words), len(earlier)) >= 4
                and SequenceMatcher(None, earlier, words).ratio() >= 0.8))


def telegram_receipt(response):
    if not response.get("ok"):
        return "rejected"
    message_id = (response.get("result") or {}).get("message_id")
    return "confirmed" if type(message_id) is int and message_id > 0 else "receipt_missing"


def step_details(name, result):
    """Copy only fixed statuses and counts into the private journal."""
    if name not in ACTION_TOOLS or not isinstance(result, dict):
        return {}
    evidence = {}
    if result.get("recovery") in ("verified_cache", "playlist_alias", "gemini_plan", "gemini_rewrite"):
        evidence["recovery"] = result["recovery"]
        if result.get("initial_outcome") in OUTCOMES:
            evidence["initial_outcome"] = result["initial_outcome"]
    for flag in ("dispatch_uncertain", "direct_playlist", "already_playing", "pause_retried"):
        if result.get(flag) is True:
            evidence[flag] = True
    if result.get("outcome") in OUTCOMES:
        evidence["outcome"] = result["outcome"]
    if result.get("operation") in OPERATIONS:
        evidence["action"] = result["operation"]
    if result.get("remaining_outcome") in OUTCOMES:
        evidence["remaining_outcome"] = result["remaining_outcome"]
    for key in ("links_sent", "messages_confirmed", "messages_expected"):
        count = result.get(key)
        if type(count) is int and count >= 0:
            evidence[key] = count
    return evidence


def action_report(timeline, feedback):
    repeated = {item["id"]: item.get("previous_id") for item in feedback if "possible_retry" in item["tags"]}
    possible_retries = set(repeated) | set(repeated.values())
    details = []
    totals = {}
    last_play = {}
    for event in timeline:
        if event["kind"] != "chat":
            continue
        attempts = defaultdict(list)
        for step in event.get("steps", []):
            if step["name"] in ACTION_TOOLS and step.get("outcome") != "retry_suppressed":
                service, action = ACTION_TOOLS[step["name"]]
                attempts[service].append((step.get("action", action), step))
        expected = defaultdict(set)
        # Re-evaluate older missed commands without overwriting the original trace.
        if playlist_scenario(event.get("user", "")):
            expected["spotify"].add("play")
        for hint in event.get("intent_hints", []):
            service, action = hint.split(".")
            expected[service].add(action)
        for service in sorted(attempts.keys() | expected.keys()):
            steps = attempts[service]
            actual = {action for action, _ in steps}
            wanted = expected[service]
            required = {"send"} if service == "telegram" and wanted else wanted
            if not steps:
                status = ("proxy_error" if event.get("error") or event.get("status") != 200 else "no_action_observed")
            elif required - actual and "control" not in actual:
                status = "possible_misroute"
            else:
                states = [
                    "confirmed" if step["name"] == "spotify_play_mix" and step.get("outcome") == "ok"
                    else step.get("outcome", "unfinished")
                    for _, step in steps
                ]
                if all(state == "confirmed" for state in states):
                    status = "confirmed"
                    if "link" in wanted and not any(step.get("links_sent", 0) for _, step in steps):
                        status = "link_unconfirmed"
                elif "confirmed" in states or "partial" in states:
                    status = "partial"
                else:
                    status = states[-1] if states[-1] != "ok" else "legacy_unverified"
            repeat_signal = event["id"] in possible_retries or event.get("repeat_from_context", False)
            detail = {
                "id": event["id"], "ts": event["ts"], "source": event["source"], "service": service,
                "expected": sorted(wanted), "observed": sorted(actual), "outcome": status,
                "repeat_signal": repeat_signal, "previous_id": repeated.get(event["id"]),
            }
            details.append(detail)
            counters = totals.setdefault(service, Counter())
            counters["observed_requests"] += 1
            counters["confirmed"] += status == "confirmed"
            counters["confirmed_without_repeat_signal"] += status == "confirmed" and not repeat_signal
            counters["requests_with_repeat_signal"] += bool(repeat_signal)
            if status != "confirmed":
                counters[status] += 1
            if service == "spotify" and status == "confirmed":
                when = datetime.fromisoformat(event["ts"])
                channel = event["source"]
                if "next" in actual:
                    previous = last_play.pop(channel, None)
                    if previous and timedelta(0) <= when - previous[0] <= timedelta(seconds=35):
                        detail["skip_after_play_id"] = previous[1]
                        counters["rapid_skips_after_confirmed_play"] += 1
                if "play" in actual:
                    last_play[channel] = (when, event["id"])
    return {service: dict(counts) for service, counts in totals.items()}, details
