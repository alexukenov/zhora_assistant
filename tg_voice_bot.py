#!/usr/bin/env python3
"""Telegram voice & text message handler for Station Zhora.
- Long-polls Telegram Bot API (`getUpdates`) strictly for the owner's `chat_id`.
- Transcribes voice/audio messages natively via Gemini (`generateContent` inline_data) — zero Whisper bloat.
- Sends text to local LLM proxy with full Station Zhora tools and replies with text.
"""
import base64
import json
import os
import re
import signal
import socket
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

import zhora_config as ZC
import jarvis_journal as journal
from jarvis_outcomes import telegram_receipt

# Force IPv4 so VPN tunnels never stall on IPv6 TLS handshakes to api.telegram.org
_orig_getaddrinfo = socket.getaddrinfo
if ZC.load_config().get("llm", {}).get("force_ipv4", True):
    socket.getaddrinfo = lambda h, p, f=0, t=0, pr=0, fl=0: _orig_getaddrinfo(h, p, socket.AF_INET, t, pr, fl)

BASE_DIR = Path(__file__).resolve().parent
BOT_CFG_FILE = ZC.get_data_dir() / "tg_bot.json"
OFFSET_FILE = ZC.get_data_dir() / ".tg_voice_offset"

CONTEXT_TTL = 600.0
MAX_CONTEXT_TURNS = 8
MAX_VOICE_BYTES = 10 * 1024 * 1024


def _get_bot_settings() -> tuple[str, int, str]:
    cfg = ZC.load_config()
    tg = cfg.get("telegram_bot") or {}
    token = str(tg.get("bot_token") or "").strip()
    chat_id_raw = str(tg.get("chat_id") or "").strip()
    if (not token or not chat_id_raw) and BOT_CFG_FILE.exists():
        raw = json.loads(BOT_CFG_FILE.read_text(encoding="utf-8"))
        token = token or str(raw.get("bot_token") or "").strip()
        chat_id_raw = chat_id_raw or str(raw.get("chat_id") or "").strip()
    chat_id = int(chat_id_raw) if chat_id_raw.lstrip("-").isdigit() else 0
    proxy_port = int(((cfg.get("station") or {}).get("proxy_port")) or 8787)
    proxy_url = f"http://127.0.0.1:{proxy_port}/v1/chat/completions"
    return token, chat_id, proxy_url


def tg_api(token: str, method: str, payload: dict | None = None, timeout: float = 35.0) -> dict:
    url = f"https://api.telegram.org/bot{token}/{method}"
    last_err = None
    attempts = 1 if method == "sendMessage" else 3
    for attempt in range(attempts):
        try:
            if payload is not None:
                req = urllib.request.Request(
                    url,
                    data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                    headers={"Content-Type": "application/json", "Connection": "close"},
                    method="POST",
                )
            else:
                req = urllib.request.Request(url, headers={"Connection": "close"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:
            last_err = e
            if attempt + 1 < attempts:
                time.sleep(0.4)
    raise last_err


def download_tg_file(token: str, file_id: str, dst_path: str):
    info = tg_api(token, "getFile", {"file_id": file_id}, timeout=10.0)
    fpath = (info.get("result") or {}).get("file_path")
    if not fpath:
        raise RuntimeError("Telegram getFile returned no file_path")
    url = f"https://api.telegram.org/file/bot{token}/{fpath}"
    last_err = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"Connection": "close"})
            with urllib.request.urlopen(req, timeout=20.0) as r:
                Path(dst_path).write_bytes(r.read())
                return
        except Exception as e:
            last_err = e
            if attempt < 2:
                time.sleep(0.4)
    raise last_err


def _guess_audio_mime(audio_path: str, explicit_mime: str = "") -> str:
    em = str(explicit_mime or "").strip().lower()
    if em.startswith("audio/"):
        return em
    ext = Path(audio_path).suffix.lower()
    return {
        ".oga": "audio/ogg",
        ".ogg": "audio/ogg",
        ".wav": "audio/wav",
        ".mp3": "audio/mpeg",
        ".m4a": "audio/mp4",
        ".mp4": "audio/mp4",
        ".flac": "audio/flac",
        ".webm": "audio/webm",
    }.get(ext, "audio/ogg")


def _candidate_gemini_models(llm_cfg: dict) -> list[str]:
    out: list[str] = []
    primary = str(llm_cfg.get("model") or "gemini-3.1-flash-lite").strip()
    fallbacks = list(llm_cfg.get("fallback_models") or [])
    for m in [primary] + fallbacks + ["gemini-2.5-flash-lite", "gemini-2.5-flash"]:
        ms = str(m or "").strip()
        if ms and ms not in out:
            out.append(ms)
    return out


def transcribe_audio(audio_path: str, mime_type: str = "") -> str:
    """Transcribe a voice/audio file via Gemini native generateContent API."""
    p = Path(audio_path)
    raw_bytes = p.read_bytes()
    if not raw_bytes:
        return ""
    if len(raw_bytes) > MAX_VOICE_BYTES:
        raise RuntimeError("Голосовое сообщение слишком большое")

    llm_cfg = (ZC.load_config().get("llm") or {})
    api_key = str(llm_cfg.get("api_key") or "").strip()
    if not api_key:
        raise RuntimeError("Не указан API-ключ Gemini — проверь настройки нейросети")

    mime = _guess_audio_mime(audio_path, mime_type)
    payload = json.dumps(
        {
            "contents": [
                {
                    "parts": [
                        {
                            "text": (
                                "Расшифруй голосовое сообщение точно на русском языке. "
                                "Верни только текст без комментариев и форматирования."
                            )
                        },
                        {
                            "inline_data": {
                                "mime_type": mime,
                                "data": base64.b64encode(raw_bytes).decode("ascii"),
                            }
                        },
                    ]
                }
            ],
            "generationConfig": {"temperature": 0},
        },
        ensure_ascii=False,
    ).encode("utf-8")

    last_err: Exception | None = None
    for model in _candidate_gemini_models(llm_cfg):
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
        req = urllib.request.Request(
            url,
            data=payload,
            headers={"Content-Type": "application/json", "Connection": "close"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=25.0) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            cands = data.get("candidates") or []
            if not cands:
                return ""
            parts = ((cands[0].get("content") or {}).get("parts") or [])
            text = " ".join(str(pt.get("text") or "") for pt in parts if isinstance(pt, dict)).strip()
            return _clean_asr(text)
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                raise RuntimeError("Ключ Gemini отклонён — проверь настройки нейросети") from exc
            last_err = exc
            if exc.code in (404, 429) or exc.code >= 500:
                continue
            raise RuntimeError(f"Gemini STT HTTP {exc.code}") from exc
        except Exception as exc:
            last_err = exc
            continue

    raise RuntimeError(f"Не удалось расшифровать голосовое через Gemini: {type(last_err).__name__ if last_err else 'unknown'}")


def transcribe_wav(wav_path: str) -> str:
    """Backwards-compatible alias for transcribe_audio."""
    return transcribe_audio(wav_path, mime_type="audio/wav")


def _clean_asr(txt: str) -> str:
    s = (txt or "").strip()
    s = re.sub(r"\*[^*]+\*|\[[^\]]+\]|\([^)]+\)", "", s).strip()
    low = s.lower().strip(" .!?,")
    if not low or low in ("субтитры сделал dimatorzok", "продолжение следует", "спасибо за просмотр", "музыка", "звук"):
        return ""
    s = re.sub(r"^(?:жора|джарвис|jarvis|жарвис)[,:\s!?.-]*", "", s, flags=re.I).strip()
    return s


def ask_jarvis(user_text: str, history: list[dict], ref: str) -> str:
    cfg = ZC.load_config()
    key = str(((cfg.get("llm") or {}).get("api_key")) or "").strip()
    _, _, proxy_url = _get_bot_settings()
    now_m = time.monotonic()
    history[:] = [m for m in history if (now_m - m["ts"]) < CONTEXT_TTL]
    msgs = [{"role": m["role"], "content": m["content"]} for m in history[-(MAX_CONTEXT_TURNS * 2):]]
    msgs.append({"role": "user", "content": user_text})
    req_body = json.dumps({"messages": msgs, "stream": False}, ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "X-Jarvis-Source": "telegram",
        "X-Jarvis-Turn": ref,
    }
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(proxy_url, data=req_body, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=65.0) as r:
        data = json.loads(r.read().decode("utf-8"))
    content = (((data.get("choices") or [{}])[0]).get("message") or {}).get("content") or ""
    content = re.sub(r"<speaker[^>]*>", "", content).strip()
    history.append({"role": "user", "content": user_text, "ts": now_m})
    history.append({"role": "assistant", "content": content, "ts": now_m})
    return content


def _split_tg_text(text: str, limit: int = 4000) -> list[str]:
    s = (text or "").strip()
    if len(s) <= limit:
        return [s] if s else []
    chunks: list[str] = []
    while s:
        if len(s) <= limit:
            chunks.append(s)
            break
        cut = s.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = s.rfind(" ", 0, limit)
        if cut < limit // 2:
            cut = limit
        chunks.append(s[:cut].rstrip())
        s = s[cut:].lstrip()
    return [c for c in chunks if c]


def _send_tg_reply(token: str, chat_id: int, text: str, reply_to_message_id: int | None = None) -> dict:
    chunks = _split_tg_text(text) or [""]
    last_res: dict = {}
    for idx, chunk in enumerate(chunks):
        payload: dict = {
            "chat_id": chat_id,
            "text": chunk,
            "disable_web_page_preview": True,
        }
        if idx == 0 and reply_to_message_id is not None:
            payload["reply_to_message_id"] = reply_to_message_id
        last_res = tg_api(token, "sendMessage", payload, timeout=10.0)
    return last_res


def handle_text(token: str, owner_chat_id: int, msg: dict, history: list[dict], ref: str, trace: dict):
    raw = (msg.get("text") or "").strip()
    if not raw:
        return
    msg_id = msg.get("message_id")
    cmd = raw.split()[0].lower().split("@")[0]

    if cmd == "/start":
        trace["phase"] = "reply_delivery"
        result = _send_tg_reply(
            token,
            owner_chat_id,
            "Привет! Жора на связи. Пиши сюда текстом или отправляй голосовые сообщения.",
            reply_to_message_id=msg_id,
        )
        trace["reply_present"] = True
        trace["reply_outcome"] = telegram_receipt(result)
        trace["delivered"] = trace["reply_outcome"] == "confirmed"
        return

    if cmd == "/help":
        trace["phase"] = "reply_delivery"
        result = _send_tg_reply(
            token,
            owner_chat_id,
            "Можешь писать текстом или отправлять голосовые: погода, новости, заметки, напоминания, календарь, Spotify, поиск в интернете.",
            reply_to_message_id=msg_id,
        )
        trace["reply_present"] = True
        trace["reply_outcome"] = telegram_receipt(result)
        trace["delivered"] = trace["reply_outcome"] == "confirmed"
        return

    stripped = re.sub(r"^(?:жора|джарвис|jarvis|жарвис)[,:\s!?.-]*", "", raw, flags=re.I).strip()
    text = stripped or raw
    try:
        tg_api(token, "sendChatAction", {"chat_id": owner_chat_id, "action": "typing"}, timeout=5.0)
    except Exception:
        pass

    t0 = time.monotonic()
    trace["phase"] = "proxy"
    reply = ask_jarvis(text, history, ref)
    trace["reply_present"] = bool(reply)
    print(f"[tg-text] REPLY ({journal.ms(t0)}ms, present={bool(reply)})", flush=True)
    if not reply:
        reply = "Не получилось выдать ответ — попробуй переформулировать."
    trace["phase"] = "reply_delivery"
    result = _send_tg_reply(token, owner_chat_id, reply, reply_to_message_id=msg_id)
    trace["reply_outcome"] = telegram_receipt(result)
    trace["delivered"] = trace["reply_outcome"] == "confirmed"


def init_offset(token: str) -> int:
    if OFFSET_FILE.exists():
        try:
            return int(OFFSET_FILE.read_text().strip())
        except Exception:
            pass
    # Skip any old pending updates (e.g. wake-word training voice messages) on very first start
    try:
        res = tg_api(token, "getUpdates", {"offset": -1, "limit": 1, "timeout": 0}, timeout=8.0)
        items = res.get("result") or []
        if items:
            nxt = items[-1]["update_id"] + 1
            OFFSET_FILE.write_text(str(nxt))
            return nxt
    except Exception:
        pass
    return 0


def handle_voice(token: str, owner_chat_id: int, msg: dict, history: list[dict], ref: str, trace: dict):
    v = msg.get("voice") or msg.get("audio")
    if not v:
        return
    msg_id = msg.get("message_id")
    try:
        tg_api(token, "sendChatAction", {"chat_id": owner_chat_id, "action": "typing"}, timeout=5.0)
    except Exception:
        pass

    t0 = time.monotonic()
    with tempfile.TemporaryDirectory() as td:
        oga = os.path.join(td, "in.oga")
        trace["phase"] = "download"
        download_tg_file(token, v["file_id"], oga)
        trace["phase"] = "asr"
        asr_start = time.monotonic()
        text = transcribe_audio(oga, mime_type=str(v.get("mime_type") or ""))
        trace["asr_ms"] = journal.ms(asr_start)

    trace["recognized"] = bool(text)
    print(f"[tg-voice] ASR ({journal.ms(t0)}ms, recognized={bool(text)})", flush=True)
    if not text:
        trace["phase"] = "reply_delivery"
        result = tg_api(token, "sendMessage", {
            "chat_id": owner_chat_id,
            "text": "Не разобрал голосовое — там тишина или шум. Скажи ещё раз.",
            "reply_to_message_id": msg_id,
        }, timeout=10.0)
        trace["reply_outcome"] = telegram_receipt(result)
        trace["delivered"] = trace["reply_outcome"] == "confirmed"
        return

    try:
        tg_api(token, "sendChatAction", {"chat_id": owner_chat_id, "action": "typing"}, timeout=5.0)
    except Exception:
        pass

    trace["phase"] = "proxy"
    reply = ask_jarvis(text, history, ref)
    trace["reply_present"] = bool(reply)
    print(f"[tg-voice] REPLY ({journal.ms(t0)}ms, present={bool(reply)})", flush=True)
    if not reply:
        reply = "Не получилось выдать ответ — попробуй переформулировать."
    trace["phase"] = "reply_delivery"
    result = _send_tg_reply(token, owner_chat_id, reply, reply_to_message_id=msg_id)
    trace["reply_outcome"] = telegram_receipt(result)
    trace["delivered"] = trace["reply_outcome"] == "confirmed"


def run_loop(stop_event: threading.Event | None = None):
    token, owner_chat_id, _ = _get_bot_settings()
    if not token or not owner_chat_id:
        raise RuntimeError("Не указаны bot_token или chat_id для Telegram-бота")

    offset = init_offset(token)
    history: list[dict] = []
    print(f"[tg-voice] started (offset={offset}, engine=gemini)", flush=True)

    poll_failures = 0
    while stop_event is None or not stop_event.is_set():
        try:
            res = tg_api(token, "getUpdates", {
                "offset": offset,
                "timeout": 20,
                "allowed_updates": ["message"],
            }, timeout=27.0)
            if poll_failures:
                journal.record("telegram", "poll_recovered", attempts=poll_failures)
                poll_failures = 0
            for upd in (res.get("result") or []):
                if stop_event is not None and stop_event.is_set():
                    break
                uid = upd["update_id"]
                offset = uid + 1
                OFFSET_FILE.write_text(str(offset))
                msg = upd.get("message") or {}
                chat_id = (msg.get("chat") or {}).get("id")
                if chat_id != owner_chat_id:
                    continue
                if msg.get("voice") or msg.get("audio"):
                    voice_enabled = bool((ZC.load_config().get("telegram_bot") or {}).get("voice_bot_enabled", True))
                    if not voice_enabled:
                        continue
                    ref = uuid.uuid4().hex
                    started_at = journal.timestamp()
                    start = time.monotonic()
                    trace = {}
                    try:
                        handle_voice(token, owner_chat_id, msg, history, ref, trace)
                    except Exception as e:
                        trace["error"] = type(e).__name__
                        print(f"[tg-voice] handle_voice error: {trace['error']}", flush=True)
                        if trace.get("phase") == "reply_delivery":
                            rejected = isinstance(e, urllib.error.HTTPError) and 400 <= e.code < 500 and e.code != 408
                            trace["reply_outcome"] = "rejected" if rejected else "delivery_unknown"
                        else:
                            try:
                                tg_api(token, "sendMessage", {
                                    "chat_id": owner_chat_id,
                                    "text": "Не получилось обработать голосовое. Попробуй ещё раз.",
                                    "reply_to_message_id": msg.get("message_id"),
                                }, timeout=8.0)
                            except Exception:
                                pass
                    finally:
                        journal.record("telegram", "voice", event_id=ref, ts=started_at, ms=journal.ms(start), **trace)
                elif (msg.get("text") or "").strip():
                    ref = uuid.uuid4().hex
                    started_at = journal.timestamp()
                    start = time.monotonic()
                    trace = {}
                    try:
                        handle_text(token, owner_chat_id, msg, history, ref, trace)
                    except Exception as e:
                        trace["error"] = type(e).__name__
                        print(f"[tg-text] handle_text error: {trace['error']}", flush=True)
                        if trace.get("phase") == "reply_delivery":
                            rejected = isinstance(e, urllib.error.HTTPError) and 400 <= e.code < 500 and e.code != 408
                            trace["reply_outcome"] = "rejected" if rejected else "delivery_unknown"
                        else:
                            try:
                                tg_api(token, "sendMessage", {
                                    "chat_id": owner_chat_id,
                                    "text": "Не получилось обработать сообщение. Попробуй ещё раз.",
                                    "reply_to_message_id": msg.get("message_id"),
                                }, timeout=8.0)
                            except Exception:
                                pass
                    finally:
                        journal.record("telegram", "text", event_id=ref, ts=started_at, ms=journal.ms(start), **trace)
        except Exception as e:
            print(f"[tg-voice] poll error: {type(e).__name__}", flush=True)
            if not poll_failures:
                journal.record("telegram", "poll_error", error=type(e).__name__)
            poll_failures += 1
            if stop_event is not None:
                stop_event.wait(3.0)
            else:
                time.sleep(3.0)


def main():
    stop_event = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop_event.set())
    signal.signal(signal.SIGINT, lambda *_: stop_event.set())
    run_loop(stop_event)


if __name__ == "__main__":
    main()
