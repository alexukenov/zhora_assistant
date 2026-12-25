#!/usr/bin/env python3
"""Proactive meeting & personal reminder daemon for Station Zhora.
Polls configured ICS calendar and reminders.json, checks schedule every 20 seconds,
and announces upcoming events on the Yandex Station (with optional Telegram alerts).
"""
import argparse
import asyncio
import datetime
import html
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))
import zhora_config as ZC
import zhora_platform as ZP
import jarvis_calendar as JC
import jarvis_journal as journal
import jarvis_tools as JT

BOT_CFG = ZC.get_data_dir() / "tg_bot.json"
REMINDERS_FILE = ZC.get_data_dir() / "reminders.json"

TZ = ZC.get_tz()
STATE_FILE = ZC.get_data_dir() / "cal-notified.json"
VOICE = "ru-RU-DmitryNeural"
PIPER_PYTHON = ZC.get_data_dir() / "piper" / "bin" / "python"
PIPER_MODEL = ZC.get_data_dir() / "piper" / "ru_RU-dmitri-medium.onnx"
LEAD_MINUTES = [10, 2]
QUIET_START = (22, 0)
QUIET_END = (8, 30)


def _active_tz():
    return ZC.get_tz() if ZC.config_exists() else TZ


def _quiet_bounds() -> tuple[tuple[int, int], tuple[int, int]]:
    cal_cfg = ZC.load_config().get("calendar") or {}
    return (
        ZC.parse_hhmm(cal_cfg.get("quiet_start", "22:00"), QUIET_START),
        ZC.parse_hhmm(cal_cfg.get("quiet_end", "08:30"), QUIET_END),
    )


def _lead_minutes() -> list[int]:
    leads = (ZC.load_config().get("calendar") or {}).get("remind_leads")
    if isinstance(leads, list) and leads:
        try:
            return sorted({int(x) for x in leads if int(x) > 0}, reverse=True)
        except Exception:
            pass
    return list(LEAD_MINUTES)


def _user_prefix() -> str:
    uname = str(((ZC.load_config().get("assistant") or {}).get("user_name")) or "").strip()
    return f"{uname}, " if uname else ""


def _bot_creds() -> tuple[str, str]:
    tg = ZC.load_config().get("telegram_bot") or {}
    token = str(tg.get("bot_token") or "").strip()
    chat_id = str(tg.get("chat_id") or "").strip()
    if token and chat_id:
        return token, chat_id
    if BOT_CFG.exists():
        try:
            data = json.loads(BOT_CFG.read_text(encoding="utf-8"))
            return str(data.get("bot_token") or "").strip(), str(data.get("chat_id") or "").strip()
        except Exception:
            pass
    return "", ""


def is_quiet_hours(now: datetime.datetime) -> bool:
    qs, qe = _quiet_bounds()
    hm = (now.hour, now.minute)
    return hm >= qs or hm < qe


def load_notified() -> dict:
    if STATE_FILE.exists():
        try:
            d = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            # Prune entries older than 2 days
            cutoff = time.time() - 172800
            return {k: v for k, v in d.items() if v > cutoff}
        except Exception:
            return {}
    return {}


def save_notified(d: dict):
    try:
        STATE_FILE.write_text(json.dumps(d), encoding="utf-8")
    except Exception:
        pass


def clean_meeting_title(title: str) -> str:
    t = re.sub(r"\[[^\]]+\]", "", title or "")
    t = t.replace("//", ",").replace("|", ",").replace("/", ",")
    t = re.sub(r"\s+", " ", t).strip(" ,.-")
    return t or "рабочая встреча"


async def _synth_mp3(text: str, out_mp3: str):
    import edge_tts
    comm = edge_tts.Communicate(text, VOICE, rate="+4%")
    await comm.save(out_mp3)


def _synth_to_pcm(text: str, out_pcm: str, tmpdir: str):
    """Synthesize Russian male TTS -> 48kHz stereo s16le PCM.
    Priority: 1) Local offline Piper neural TTS (ru_RU-dmitri-medium, never blocked by VPN),
    2) edge-tts fallback, 3) macOS say fallback.
    """
    src_audio = None
    # 1. Local Piper neural TTS (fast, offline, reliable)
    if PIPER_PYTHON.exists() and PIPER_MODEL.exists():
        wav = os.path.join(tmpdir, "say.wav")
        try:
            subprocess.run(
                [str(PIPER_PYTHON), "-m", "piper", "--model", str(PIPER_MODEL), "--output_file", wav],
                input=text,
                text=True,
                timeout=15,
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
            )
            if os.path.exists(wav) and os.path.getsize(wav) > 1000:
                src_audio = wav
        except Exception as e:
            print(f"[calendar-watcher] piper TTS failed, trying fallback: {e}", flush=True)

    # 2. Fallback: edge-tts
    if src_audio is None:
        mp3 = os.path.join(tmpdir, "say.mp3")
        try:
            asyncio.run(_synth_mp3(text, mp3))
            if os.path.exists(mp3) and os.path.getsize(mp3) > 500:
                src_audio = mp3
        except Exception as e:
            print(f"[calendar-watcher] edge-tts failed, trying macOS say: {e}", flush=True)

    # 3. Last-resort offline fallback: native OS TTS
    if src_audio is None:
        src_audio = ZP.synth_fallback_audio(text, tmpdir)
    if not src_audio:
        raise RuntimeError("Не удалось синтезировать речь (нет Piper, edge-tts и системного TTS)")

    ffmpeg_cfg = str(((ZC.load_config().get("system") or {}).get("ffmpeg_path")) or "").strip()
    ffmpeg_bin = ZC.find_binary("ffmpeg", ffmpeg_cfg)
    # Slight volume boost & resample to 48kHz stereo s16le for ALSA dmix on speaker
    subprocess.check_call(
        [ffmpeg_bin, "-y", "-loglevel", "error", "-i", src_audio,
         "-af", "volume=1.35",
         "-f", "s16le", "-acodec", "pcm_s16le", "-ar", "48000", "-ac", "2", out_pcm],
        timeout=15,
    )


def speak_on_station(text: str, dry_run: bool = False):
    print("[calendar-watcher] preparing speech", flush=True)
    with tempfile.TemporaryDirectory() as td:
        pcm = os.path.join(td, "say.pcm")
        _synth_to_pcm(text, pcm, td)
        size = os.path.getsize(pcm)
        if dry_run:
            print(f"[calendar-watcher] DRY-RUN ok: synthesized {size} bytes PCM ({size / (48000*4):.1f}s)", flush=True)
            return

        cfg = ZC.load_config()
        if not str(((cfg.get("station") or {}).get("ip")) or "").strip():
            print("[calendar-watcher] station IP not configured, skipping speech", flush=True)
            return
        if not (cfg.get("calendar") or {}).get("speak_reminders", True):
            return

        # Duck Spotify if currently playing
        prev_vol = None
        try:
            sp = JT.spotify_now_playing()
            if sp.get("status") == "playing" and isinstance(sp.get("volume"), int) and sp["volume"] > 25:
                prev_vol = sp["volume"]
                JT.spotify_control("volume", "20")
                time.sleep(0.25)
        except Exception:
            pass

        try:
            cmd = ZC.build_ssh_cmd(
                "/usr/bin/aplay -q -D default -f S16_LE -c 2 -r 48000 -t raw",
                cfg=cfg,
                connect_timeout=4,
                use_control_master=True,
            )
            with open(pcm, "rb") as f:
                subprocess.run(cmd, stdin=f, timeout=45, check=True)
        finally:
            if prev_vol is not None:
                try:
                    time.sleep(0.3)
                    JT.spotify_control("volume", str(prev_vol))
                except Exception:
                    pass


def send_meeting_telegram(ev: dict, lead_min: int) -> bool:
    """Send meeting reminder with one-click join button to configured Telegram bot."""
    token, chat_id = _bot_creds()
    if not token or not chat_id:
        return False
    try:

        title = html.escape(ev.get("summary") or "Встреча")
        t_start = ev["start"].strftime("%H:%M")
        t_end = ev["end"].strftime("%H:%M")
        link = (ev.get("link") or "").strip()
        event_url = (ev.get("event_url") or "").strip()

        lines = [
            f"🔔 <b>Через {lead_min} мин встреча:</b>",
            f"<b>{title}</b>",
            f"🕒 <code>{t_start}–{t_end}</code>",
        ]
        if link:
            lines.append(f"🔗 {html.escape(link)}")
        elif ev.get("location"):
            lines.append(f"📍 {html.escape(str(ev['location']))}")

        payload = {
            "chat_id": chat_id,
            "text": "\n".join(lines),
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        buttons = []
        if link:
            buttons.append({"text": "🎥 Подключиться", "url": link})
        elif event_url:
            buttons.append({"text": "📅 Открыть в календаре", "url": event_url})
        if buttons:
            payload["reply_markup"] = {"inline_keyboard": [buttons]}

        req = urllib.request.Request(
            f"https://api.telegram.org/bot{token}/sendMessage",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=8.0) as r:
            res = json.loads(r.read().decode("utf-8"))
        ok = bool(res.get("ok"))
        print(f"[calendar-watcher] TG sent ok={ok}", flush=True)
        return ok
    except Exception as e:
        print(f"[calendar-watcher] TG error: {type(e).__name__}", flush=True)
        return False


def format_reminder_text(title: str, lead_min: int) -> str:
    clean = clean_meeting_title(title)
    prefix = _user_prefix()
    if lead_min <= 2:
        return f"{prefix}через две минуты начинается встреча: {clean}." if prefix else f"Через две минуты начинается встреча: {clean}."
    return f"{prefix}напоминаю: через {lead_min} минут встреча — {clean}." if prefix else f"Напоминаю: через {lead_min} минут встреча — {clean}."


def send_reminder_telegram(rem: dict, dt: datetime.datetime) -> bool:
    """Send personal background reminder to configured Telegram bot."""
    token, chat_id = _bot_creds()
    if not token or not chat_id:
        return False
    try:
        text = html.escape(rem.get("text") or "Напоминание")
        hhmm = dt.strftime("%H:%M")
        payload = {
            "chat_id": chat_id,
            "text": f"⏰ <b>Напоминание ({hhmm}):</b>\n{text}",
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{token}/sendMessage",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=8.0) as r:
            res = json.loads(r.read().decode("utf-8"))
        ok = bool(res.get("ok"))
        print(f"[calendar-watcher] REMINDER TG ok={ok}", flush=True)
        return ok
    except Exception as e:
        print(f"[calendar-watcher] REMINDER TG error: {type(e).__name__}", flush=True)
        return False


def check_reminders(dry_run: bool = False):
    """Fire user-created reminders from reminders.json (works at any hour, ignores quiet hours)."""
    if not REMINDERS_FILE.exists():
        return
    try:
        items = json.loads(REMINDERS_FILE.read_text(encoding="utf-8"))
        if not isinstance(items, list) or not items:
            return
    except Exception:
        return

    now = datetime.datetime.now(TZ)
    changed = False
    kept = []
    for rem in items:
        try:
            dt = datetime.datetime.fromisoformat(rem["remind_at"]).astimezone(TZ)
        except Exception:
            continue
        # Prune already-fired reminders older than 2 days
        if rem.get("fired"):
            if (now - dt).total_seconds() < 172800:
                kept.append(rem)
            else:
                changed = True
            continue

        sec_past = (now - dt).total_seconds()
        if sec_past >= -5:  # Fire on time (within 5s early tolerance)
            if sec_past <= 7200:  # Don't fire stale >2h old reminders after long Mac sleep
                start = time.monotonic()
                text = (rem.get("text") or "").strip()
                tg_ok = False if dry_run else send_reminder_telegram(rem, dt)
                spoken_ok = False
                try:
                    prefix = _user_prefix()
                    phrase = f"{prefix}напоминаю: {text}." if prefix else f"Напоминаю: {text}."
                    speak_on_station(phrase, dry_run=dry_run)
                    spoken_ok = True
                except Exception as e:
                    print(f"[calendar-watcher] reminder speak error: {type(e).__name__}", flush=True)
                if not dry_run:
                    journal.record("calendar_watcher", "personal_reminder", telegram=tg_ok, station=spoken_ok,
                                   delay_ms=round(sec_past * 1000), ms=journal.ms(start))
                if spoken_ok or tg_ok or dry_run:
                    rem["fired"] = True
                    changed = True
            else:
                if not dry_run:
                    journal.record("calendar_watcher", "stale_reminder", delay_ms=round(sec_past * 1000))
                rem["fired"] = True
                changed = True
        kept.append(rem)

    if changed and not dry_run:
        try:
            tmp = REMINDERS_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(kept, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, REMINDERS_FILE)
        except Exception as e:
            print(f"[calendar-watcher] save reminders error: {e}", flush=True)


def check_once(notified: dict, dry_run: bool = False):
    # 1. Personal user reminders always fire on time (even during quiet hours)
    check_reminders(dry_run=dry_run)

    # 2. Automatic calendar meeting reminders (respect quiet hours)
    cal_cfg = ZC.load_config().get("calendar") or {}
    if not cal_cfg.get("enabled") and not dry_run:
        return
    now = datetime.datetime.now(_active_tz())
    if is_quiet_hours(now) and not dry_run:
        return
    evs = JC.fetch_events(now - datetime.timedelta(minutes=5), now + datetime.timedelta(hours=2), max_age_sec=180.0)
    for ev in evs:
        if ev["all_day"]:
            continue
        sec_left = (ev["start"] - now).total_seconds()
        min_left = sec_left / 60.0
        for lead in _lead_minutes():
            # Fire within [lead - 1.5, lead + 0.5] minutes window
            if (lead - 1.5) <= min_left <= (lead + 0.5):
                key = f"{ev['uid']}|{ev['start'].isoformat()}|{lead}"
                if key in notified:
                    continue
                start = time.monotonic()
                tg_ok = False
                if lead <= 2 and not dry_run:
                    tg_ok = send_meeting_telegram(ev, lead)
                msg = format_reminder_text(ev["summary"], lead)
                spoken_ok = False
                try:
                    speak_on_station(msg, dry_run=dry_run)
                    spoken_ok = True
                except Exception as e:
                    print(f"[calendar-watcher] speak error: {type(e).__name__}", flush=True)
                if not dry_run:
                    journal.record("calendar_watcher", "meeting_reminder", lead_min=lead, station=spoken_ok,
                                   telegram=tg_ok if lead <= 2 else None, ms=journal.ms(start))
                if spoken_ok or tg_ok:
                    notified[key] = time.time()
                    save_notified(notified)


def _poll_delay(error, failures):
    # Retry one dropped calendar connection promptly. Respect HTTP errors including 429.
    if failures == 1 and isinstance(error, (urllib.error.URLError, TimeoutError, ConnectionError)):
        if not isinstance(error, urllib.error.HTTPError):
            return 2
    return 20


def run_loop(stop_event: threading.Event | None = None):
    qs, qe = _quiet_bounds()
    print(f"[calendar-watcher] started (leads={_lead_minutes()}m, quiet={qs[0]:02d}:{qs[1]:02d}-{qe[0]:02d}:{qe[1]:02d})", flush=True)
    notified = load_notified()
    loop_failures = 0
    while stop_event is None or not stop_event.is_set():
        delay = 20
        try:
            check_once(notified)
            if loop_failures:
                journal.record("calendar_watcher", "poll_recovered", attempts=loop_failures)
                loop_failures = 0
        except Exception as e:
            print(f"[calendar-watcher] loop error: {type(e).__name__}", flush=True)
            if not loop_failures:
                journal.record("calendar_watcher", "poll_error", error=type(e).__name__)
            loop_failures += 1
            delay = _poll_delay(e, loop_failures)
        if stop_event is not None:
            stop_event.wait(delay)
        else:
            time.sleep(delay)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--test-tts", help="Synthesize and play a test phrase on the speaker right now")
    ap.add_argument("--test-tg", action="store_true", help="Send a preview Telegram alert for the next upcoming meeting")
    ap.add_argument("--dry-run", action="store_true", help="Test TTS synthesis locally without playing on speaker")
    args = ap.parse_args()

    if args.test_tg:
        now = datetime.datetime.now(_active_tz())
        evs = JC.fetch_events(now, now + datetime.timedelta(days=7), max_age_sec=0)
        if not evs:
            print("No upcoming meetings in next 7 days")
            return
        send_meeting_telegram(evs[0], 2)
        return

    if args.test_tts:
        speak_on_station(args.test_tts, dry_run=args.dry_run)
        return
    if args.dry_run:
        speak_on_station("Напоминаю: через 10 минут встреча — Планирование.", dry_run=True)
        return

    run_loop()


if __name__ == "__main__":
    main()
