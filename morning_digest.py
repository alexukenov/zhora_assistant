#!/usr/bin/env python3
"""Workday Plan & Task Digest -> Telegram Bot (optional Tracker integration).
Features:
- Fetches open Tracker tasks (Status Type != done/cancelled), excludes 'Требуется информация'
- Parses ISO-8601 time estimates (estimation / originalEstimation - spent)
- Groups cleanly by project
- Builds a workday plan (default 8h, configurable)
- Sends clean HTML messages to Telegram
"""
import argparse
import datetime
import html
import json
import re
import sys
import urllib.error
import urllib.request
from collections import defaultdict
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))
import zhora_config as ZC
import jarvis_calendar as JC
from jarvis_outcomes import telegram_receipt
import jarvis_tools as JT

BOT_CFG = ZC.get_data_dir() / "tg_bot.json"
TZ = ZC.get_tz()
TARGET_DAY_MINUTES = int((ZC.load_config().get("tracker") or {}).get("daily_hours") or 8) * 60

RU_MONTHS = [
    "", "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
]
RU_WEEKDAYS = ["Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье"]
EXCLUDED_STATUSES = {"требуется информация", "need info", "needs info"}
PRIORITY_RANK = {"blocker": 0, "critical": 1, "major": 2, "normal": 3, "minor": 4, "trivial": 5}


def short_project_name(raw_name: str) -> str:
    s = (raw_name or "").strip()
    if not s or s.lower() == "без проекта":
        return "Без проекта"
    return "📁 " + s.split("//")[0].split("/")[0].strip()


def parse_iso_duration_min(val: str) -> int:
    """Parse Yandex Tracker ISO-8601 duration like P1W, P2D, PT1H30M, PT10M -> minutes (1D = 8h, 1W = 40h)."""
    if not val or not isinstance(val, str):
        return 0
    m = re.match(r"^P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$", val.strip())
    if not m:
        return 0
    w, d, h, mi, sec = [int(x or 0) for x in m.groups()]
    total = (w * 40 * 60) + (d * 8 * 60) + (h * 60) + mi + (1 if sec >= 30 else 0)
    return total


def fmt_minutes(mins: int) -> str:
    if mins <= 0:
        return "без оценки"
    h, m = divmod(int(mins), 60)
    if h and m:
        return f"{h} ч {m} мин"
    if h:
        return f"{h} ч"
    return f"{m} мин"


def current_sprint_bounds(now: datetime.datetime) -> tuple[datetime.date, datetime.date]:
    """Current sprint = current week Monday..Sunday inclusive."""
    monday = now.date() - datetime.timedelta(days=now.weekday())
    sunday = monday + datetime.timedelta(days=6)
    return monday, sunday


def fetch_all_active_tasks(week_start: datetime.date, week_end: datetime.date):
    """Fetch open tasks for the current sprint (Mon..Sun inclusive),
    excluding done/cancelled, 'Требуется информация', and unestimated tasks."""
    raw = []
    page = 1
    while page <= 5:
        chunk = JT._tracker_api(
            f"/issues/_search?perPage=100&page={page}",
            body={"query": 'Assignee: me() "Status Type": !"done" "Status Type": !"cancelled" "Sort by": Updated DESC'},
            timeout=6.0,
        ) or []
        raw.extend(chunk)
        if len(chunk) < 100:
            break
        page += 1

    ws_str = week_start.isoformat()
    we_str = week_end.isoformat()
    tasks = []
    stats = {"skipped_info": 0, "skipped_unestimated": 0, "skipped_other_sprint": 0}
    for it in raw:
        if (it.get("statusType") or {}).get("key") in ("done", "cancelled"):
            continue
        st = (it.get("status") or {}).get("display") or "Открыт"
        dl = (it.get("deadline") or "")[:10]
        if not (ws_str <= dl <= we_str):
            stats["skipped_other_sprint"] += 1
            continue
        if st.strip().lower() in EXCLUDED_STATUSES:
            stats["skipped_info"] += 1
            continue
        est_min = parse_iso_duration_min(it.get("estimation") or it.get("originalEstimation") or "")
        if est_min <= 0:
            stats["skipped_unestimated"] += 1
            continue
        spent_min = parse_iso_duration_min(it.get("spent") or "")
        rem_min = max(0, est_min - spent_min)
        proj_raw = ((it.get("project") or {}).get("primary") or {}).get("display") or ""
        prio_key = ((it.get("priority") or {}).get("key") or "normal").lower()
        tasks.append({
            "key": it.get("key", ""),
            "status": st,
            "project": short_project_name(proj_raw),
            "summary": (it.get("summary") or "").strip(),
            "deadline": dl,
            "est_min": est_min,
            "spent_min": spent_min,
            "rem_min": rem_min,
            "prio_rank": PRIORITY_RANK.get(prio_key, 3),
        })
    return tasks, stats


def select_8h_plan(tasks: list[dict], meetings_min: int):
    """Split current-sprint estimated tasks into:
    - plan_today: tasks filling up <=8h workday (including meetings_min)
    - in_test: tasks currently in QA / review
    - backlog: remaining open tasks of the current sprint (shown below)
    """
    in_progress = [t for t in tasks if t["status"].lower() == "в работе"]
    in_test = [t for t in tasks if "тест" in t["status"].lower() or "ревью" in t["status"].lower()]
    opened = [t for t in tasks if t not in in_progress and t not in in_test]

    # Sort open tasks: tasks with remaining time first, nearest deadline, priority, shorter first
    opened.sort(key=lambda t: (0 if t["rem_min"] > 0 else 1, t["deadline"] or "9999-99-99", t["prio_rank"], t["rem_min"]))
    in_progress.sort(key=lambda t: (t["deadline"] or "9999-99-99", t["prio_rank"]))

    plan = []
    used_min = meetings_min

    # Always include all "В работе"
    for t in in_progress:
        plan.append(t)
        used_min += t["rem_min"]

    # Fill remaining capacity strictly up to 8 hours (480 min)
    backlog = []
    for t in opened:
        cost = t["rem_min"]
        if cost == 0:
            # Estimate already fully spent on an open task: include in plan without eating 8h budget
            plan.append(t)
        elif used_min + cost <= TARGET_DAY_MINUTES or (len(plan) == 0 and used_min < TARGET_DAY_MINUTES):
            plan.append(t)
            used_min += cost
        else:
            backlog.append(t)

    # Second pass: try to pack smaller tasks that fit cleanly into remaining minutes
    if used_min < TARGET_DAY_MINUTES:
        still_backlog = []
        for t in backlog:
            cost = t["rem_min"]
            if used_min + cost <= TARGET_DAY_MINUTES:
                plan.append(t)
                used_min += cost
            else:
                still_backlog.append(t)
        backlog = still_backlog

    return plan, used_min, in_test, backlog


def _fmt_task_line(t: dict, show_status: bool = False, is_test: bool = False) -> str:
    k = html.escape(t["key"])
    s = html.escape(t["summary"])
    if is_test:
        time_str = f"<b>{fmt_minutes(t['est_min'])}</b>"
    elif t["spent_min"] == 0:
        time_str = f"<b>{fmt_minutes(t['est_min'])}</b>"
    elif t["rem_min"] > 0:
        time_str = f"<b>ост. {fmt_minutes(t['rem_min'])}</b> из {fmt_minutes(t['est_min'])}"
    else:
        time_str = f"<b>{fmt_minutes(t['est_min'])}</b> · списано {fmt_minutes(t['spent_min'])}"
    st = f" · <i>{html.escape(t['status'])}</i>" if show_status and t["status"].lower() == "в работе" else ""
    return f"• <a href=\"https://tracker.yandex.ru/{k}\">{k}</a> [{time_str}]{st} — {s}"


def _group_by_project_html(items: list[dict], show_status: bool = False, is_test: bool = False) -> list[str]:
    by_proj = defaultdict(list)
    for t in items:
        by_proj[t["project"]].append(t)
    ordered = sorted(
        by_proj.items(),
        key=lambda kv: (-sum(x["rem_min"] for x in kv[1]), -sum(x["est_min"] for x in kv[1]), -len(kv[1])),
    )
    blocks = []
    for proj, plist in ordered:
        if is_test:
            p_est = sum(x["est_min"] for x in plist)
            sum_tag = f" ({fmt_minutes(p_est)})" if p_est > 0 else ""
        else:
            p_rem = sum(x["rem_min"] for x in plist)
            p_est = sum(x["est_min"] for x in plist)
            if p_rem > 0 and p_rem != p_est:
                sum_tag = f" (ост. {fmt_minutes(p_rem)} · оценка {fmt_minutes(p_est)})"
            elif p_rem > 0:
                sum_tag = f" ({fmt_minutes(p_rem)})"
            else:
                sum_tag = f" (оценка {fmt_minutes(p_est)}, списано)"
        lines = [f"<b>{html.escape(proj)}</b>{sum_tag}:"]
        for t in plist:
            lines.append(_fmt_task_line(t, show_status=show_status, is_test=is_test))
        blocks.append("\n".join(lines))
    return blocks


def _chunk_html_blocks(header: str, blocks: list[str], limit: int = 3850) -> list[str]:
    msgs = []
    cur = header
    for blk in blocks:
        candidate = (cur + "\n\n" + blk) if cur else blk
        if len(candidate) > limit and cur:
            msgs.append(cur)
            cur = blk
        else:
            cur = candidate
    if cur:
        msgs.append(cur)
    return msgs


def build_digest_bundle() -> tuple[list[str], dict]:
    """Returns (list_of_telegram_html_messages, compact_voice_summary_dict)."""
    now = datetime.datetime.now(TZ)
    uname = str(((ZC.load_config().get("assistant") or {}).get("user_name")) or "").strip()
    greet = f"План на день, {html.escape(uname)}!" if uname else "План на день"
    header = f"☀️ <b>{greet}</b>\n<i>{RU_WEEKDAYS[now.weekday()]}, {now.day} {RU_MONTHS[now.month]}</i>"

    # 1. Weather
    weather_line = ""
    weather_short = ""
    w = JT.get_weather(JT._default_city())
    if "error" not in w:
        mm = w.get("today_min_max")
        rng = f", днём {mm[0]}…{mm[1]}°C" if mm else ""
        weather_line = f"🌡 <b>Погода:</b> {w['temp_c']}°C (ощущается {w['feels_like_c']}°C), {w['condition']}{rng}"
        weather_short = f"{w['temp_c']}°C, {w['condition']}"

    # 2. Meetings today + total meeting minutes
    meetings_min = 0
    cal_lines = []
    meetings_brief = []
    try:
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        raw_evs = JC.fetch_events(today_start, today_start + datetime.timedelta(days=1))
        today_evs = [e for e in raw_evs if not e["all_day"] and e["end"] > now]
        if today_evs:
            for e in today_evs:
                dur_m = max(15, int((e["end"] - e["start"]).total_seconds() // 60))
                meetings_min += dur_m
                tr = f"{e['start'].strftime('%H:%M')}–{e['end'].strftime('%H:%M')}"
                title = html.escape(e["summary"])
                meetings_brief.append(f"{e['start'].strftime('%H:%M')} {e['summary']}")
                if e.get("link"):
                    link = html.escape(e["link"], quote=True)
                    cal_lines.append(f"• <code>{tr}</code> ({fmt_minutes(dur_m)}) — <a href=\"{link}\">{title}</a>")
                else:
                    cal_lines.append(f"• <code>{tr}</code> ({fmt_minutes(dur_m)}) — {title}")
            cal_block = f"📅 <b>Встречи сегодня ({len(today_evs)}, {fmt_minutes(meetings_min)}):</b>\n" + "\n".join(cal_lines)
        else:
            cal_block = "📅 <b>Встречи сегодня:</b> нет, день полностью под задачи"
    except Exception as e:
        cal_block = f"📅 <b>Календарь:</b> ошибка ({html.escape(str(e)[:80])})"

    # 3. Tracker tasks (current sprint Mon..Sun, estimated only) -> 8h plan + remaining sprint tasks
    week_start, week_end = current_sprint_bounds(now)
    sprint_label = f"{week_start.strftime('%d.%m')}–{week_end.strftime('%d.%m')}"
    tasks, stats = fetch_all_active_tasks(week_start, week_end)
    plan, used_min, in_test, backlog = select_8h_plan(tasks, meetings_min)

    plan_rem_min = sum(t["rem_min"] for t in plan)
    plan_est_min = sum(t["est_min"] for t in plan)
    if plan:
        time_part = f"ост. {fmt_minutes(plan_rem_min)}" if plan_rem_min > 0 else f"оценка {fmt_minutes(plan_est_min)}, всё списано"
        if meetings_min:
            time_part += f" + встречи {fmt_minutes(meetings_min)} = {fmt_minutes(plan_rem_min + meetings_min)}"
        elif plan_rem_min > 0 and plan_rem_min != plan_est_min:
            time_part += f" (из {fmt_minutes(plan_est_min)})"
        plan_title = f"🎯 <b>План на сегодня · спринт {sprint_label} ({len(plan)} задач · {time_part}):</b>"
    else:
        plan_title = f"🎯 <b>План на сегодня · спринт {sprint_label}:</b> открытых оценённых задач нет"

    msg1_blocks = [b for b in [weather_line, cal_block] if b]
    msg1_blocks.append(plan_title)
    if plan:
        msg1_blocks.extend(_group_by_project_html(plan, show_status=True))

    # Notes
    notes = JT.jarvis_notes("list").get("notes") or []
    if notes:
        n_lines = [f"📝 <b>Твои заметки ({len(notes)}):</b>"] + [f"• {html.escape(n['text'])}" for n in notes[-6:]]
        msg1_blocks.append("\n".join(n_lines))

    # Extra blocks: remaining open tasks of the current sprint + QA/Test + filter note
    extra_blocks = []
    if backlog:
        b_rem = sum(t["rem_min"] for t in backlog)
        b_est = sum(t["est_min"] for t in backlog)
        b_time = f"ост. {fmt_minutes(b_rem)}" if b_rem != b_est else fmt_minutes(b_est)
        extra_blocks.append(f"📋 <b>Остальные задачи спринта {sprint_label} ({len(backlog)} · {b_time}):</b>")
        extra_blocks.extend(_group_by_project_html(backlog, show_status=False))
    if in_test:
        t_est = sum(t["est_min"] for t in in_test)
        extra_blocks.append(f"🧪 <b>На внутреннем тесте ({len(in_test)} · {fmt_minutes(t_est)}):</b>")
        extra_blocks.extend(_group_by_project_html(in_test, show_status=False, is_test=True))

    filter_parts = [f"спринт {sprint_label}", "только оценённые"]
    if stats["skipped_info"]:
        filter_parts.append(f"скрыто «Требуется информация»: {stats['skipped_info']}")
    if stats["skipped_unestimated"]:
        filter_parts.append(f"без оценки в спринте: {stats['skipped_unestimated']}")
    extra_blocks.append(f"<i>Фильтр: {', '.join(filter_parts)}</i>")

    # Pack into 1 message if compact, or split cleanly if >3850 chars
    messages = _chunk_html_blocks(header, msg1_blocks + extra_blocks)

    # Compact summary for Jarvis to briefly narrate today's focus aloud
    plan_by_proj = defaultdict(list)
    for t in plan:
        pname = re.sub(r"^[^\wА-Яа-яЁё]+\s*", "", t["project"]).strip()
        dur_label = fmt_minutes(t["rem_min"]) if t["rem_min"] > 0 else f"оценка {fmt_minutes(t['est_min'])}, списано"
        plan_by_proj[pname].append(f"{t['summary']} ({dur_label})")

    voice_summary = {
        "sent_messages_count": len(messages),
        "sprint": sprint_label,
        "weather": weather_short,
        "meetings_today": meetings_brief,
        "meetings_total": fmt_minutes(meetings_min) if meetings_min else "нет встреч",
        "plan_tasks_count": len(plan),
        "plan_remaining_time": fmt_minutes(plan_rem_min + meetings_min) if (plan_rem_min + meetings_min) > 0 else "0 мин",
        "plan_by_project": dict(plan_by_proj),
        "backlog_in_sprint_count": len(backlog),
        "in_test_count": len(in_test),
        "skipped_need_info": stats["skipped_info"],
    }
    return messages, voice_summary


def _load_bot_cfg() -> dict:
    tg = ZC.load_config().get("telegram_bot") or {}
    token = str(tg.get("bot_token") or "").strip()
    chat_id = tg.get("chat_id")
    if token:
        return {"bot_token": token, "chat_id": chat_id or None, "_source": "zhora_config"}
    if BOT_CFG.exists():
        data = json.loads(BOT_CFG.read_text(encoding="utf-8"))
        return {"bot_token": str(data.get("bot_token") or "").strip(), "chat_id": data.get("chat_id"), "_source": "file"}
    return {}


def _resolve_chat_id(cfg: dict) -> int | str | None:
    if cfg.get("chat_id"):
        return cfg["chat_id"]
    token = (cfg.get("bot_token") or "").strip()
    if not token:
        return None
    try:
        with urllib.request.urlopen(f"https://api.telegram.org/bot{token}/getUpdates", timeout=5.0) as r:
            d = json.loads(r.read().decode("utf-8"))
        for u in reversed(d.get("result") or []):
            msg = u.get("message") or u.get("edited_message") or {}
            chat = msg.get("chat") or {}
            if chat.get("id"):
                cid = chat["id"]
                cfg["chat_id"] = cid
                if cfg.get("_source") == "zhora_config":
                    full = ZC.load_config()
                    full["telegram_bot"]["chat_id"] = str(cid)
                    ZC.save_config(full)
                elif cfg.get("_source") == "file":
                    BOT_CFG.write_text(json.dumps({"bot_token": token, "chat_id": cid}), encoding="utf-8")
                return cid
    except Exception:
        pass
    return None


def send_telegram_html(text_html: str, *, deadline=None) -> dict:
    try:
        cfg = _load_bot_cfg()
        token = (cfg.get("bot_token") or "").strip()
        if not token:
            raise ValueError("no token")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {"not_configured": True, "outcome": "not_configured", "error": "Бот Telegram ещё не настроен"}
    chat_id = _resolve_chat_id(cfg)
    if not chat_id:
        return {"outcome": "not_configured", "error": "Чат владельца для бота ещё не настроен"}
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = json.dumps({
        "chat_id": chat_id,
        "text": text_html[:4000],
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=JT._time_left(deadline, 8.0)) as r:
            res = json.loads(r.read().decode("utf-8"))
        outcome = telegram_receipt(res)
    except JT.ToolBudgetExpired:
        return {"ok": False, "outcome": "budget_exhausted", "error": "Время на отправку истекло"}
    except urllib.error.HTTPError as error:
        outcome = "rejected" if 400 <= error.code < 500 and error.code != 408 else "delivery_unknown"
    except (OSError, ValueError, TypeError, AttributeError):
        outcome = "delivery_unknown"
    if outcome != "confirmed":
        return {"ok": False, "outcome": outcome, "error": "Telegram не подтвердил отправку"}
    return {"ok": True, "outcome": outcome, "message_id": res["result"]["message_id"]}


def send_full_digest(*, deadline=None) -> dict:
    messages, summary = build_digest_bundle()
    sent_ids = []
    for m in messages:
        res = send_telegram_html(m, deadline=deadline)
        if not res.get("ok"):
            outcome = "partial" if sent_ids else res.get("outcome", "delivery_unknown")
            return {**res, "outcome": outcome, "remaining_outcome": res.get("outcome"),
                    "messages_confirmed": len(sent_ids), "messages_expected": len(messages)}
        sent_ids.append(res.get("message_id"))
    if not sent_ids:
        return {"ok": False, "outcome": "no_content", "error": "Сводка пуста"}
    return {"ok": True, "outcome": "confirmed", "message_ids": sent_ids, "summary": summary,
            "messages_confirmed": len(sent_ids), "messages_expected": len(messages)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="Print digest without sending to Telegram")
    args = ap.parse_args()
    if args.dry_run:
        msgs, summary = build_digest_bundle()
        for i, m in enumerate(msgs, 1):
            print(f"===== MESSAGE {i}/{len(msgs)} ({len(m)} chars) =====")
            print(m)
        print("===== VOICE SUMMARY =====")
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return
    res = send_full_digest()
    print(json.dumps(res, ensure_ascii=False))


if __name__ == "__main__":
    main()
