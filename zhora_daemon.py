#!/usr/bin/env python3
"""Unified background daemon & local Control API for Station Zhora desktop app."""
from __future__ import annotations

import argparse
import base64
from collections import deque
import datetime
import errno
import hashlib
import hmac
import html as _html
import http.client
import http.server
import importlib.util
import io
import json
import os
from pathlib import Path
import platform
import re
import secrets
import signal
import socket
import socketserver
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zoneinfo

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import zhora_app_vpn as ZAPPVPN
import zhora_config as ZC
import zhora_diagnostics as ZDIAG
import zhora_discovery as ZDISC
import zhora_platform as ZP
from provisioner import zhora_provisioner as ZPROV
from provisioner import router_dns as RDNS
import jarvis_tools as JT
import jarvis_calendar as JC
import calendar_watcher as CW
import tg_voice_bot as TVB
import station_watchdog as SW


def _load_module_by_path(name: str, filename: str):
    path = Path(getattr(sys, "_MEIPASS", BASE_DIR)) / filename
    if not path.exists():
        path = BASE_DIR / filename
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Не удалось загрузить модуль {filename}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


# ---------------- Redacted ring-buffer log sink ----------------

class LogBuffer:
    def __init__(self, maxlen: int = 500):
        self._lock = threading.Lock()
        self._lines: deque[dict] = deque(maxlen=maxlen)
        self._seq = 0

    def append(self, text: str, level: str = "info"):
        clean = ZC.redact_secrets((text or "").rstrip("\r\n"))
        if not clean:
            return
        ts = datetime.datetime.now().strftime("%H:%M:%S")
        with self._lock:
            self._seq += 1
            self._lines.append({"id": self._seq, "time": ts, "level": level, "text": clean})
        if level in ("error", "warn"):
            ZDIAG.record_event("daemon", level, clean)

    def get(self, limit: int = 200) -> list[dict]:
        with self._lock:
            items = list(self._lines)
        return items[-max(1, min(500, limit)):]

    def clear(self):
        with self._lock:
            self._lines.clear()


class _StreamTee(io.TextIOBase):
    def __init__(self, orig, sink: LogBuffer, level: str = "info"):
        self._orig = orig
        self._sink = sink
        self._level = level
        self._buf = ""

    def write(self, s):
        if self._orig is not None:
            try:
                self._orig.write(s)
            except Exception:
                pass
        self._buf += str(s)
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            self._sink.append(line, self._level)
        return len(s)

    def flush(self):
        if self._orig is not None:
            try:
                self._orig.flush()
            except Exception:
                pass


LOG_BUFFER = LogBuffer()
LAST_INSPECT_INFO: dict = {}


# ---------------- Service manager ----------------

SERVICE_NAMES = ("llm_proxy", "vpn_proxy", "calendar_watcher", "tg_voice_bot", "station_watchdog")


def _friendly_service_error(name: str, exc: Exception, port: int | None = None) -> str:
    err_no = getattr(exc, "errno", None)
    if isinstance(exc, OSError) and err_no in (48, 98, 10048):
        p_txt = f" {port}" if port else ""
        return f"Порт{p_txt} уже занят другой программой. Нажми «Подобрать свободные порты» на Дашборде."
    if isinstance(exc, PermissionError) or err_no == 13:
        p_txt = f" {port}" if port else ""
        return f"Нет прав открыть порт{p_txt}."
    return f"{type(exc).__name__}: {exc}"


def _is_port_free(port: int) -> bool:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind(("0.0.0.0", int(port)))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def _pick_free_port(preferred: int, candidates: tuple[int, ...], exclude: set[int] | None = None) -> int:
    skip = exclude or set()
    for p in (preferred, *candidates):
        if p and p not in skip and _is_port_free(p):
            return int(p)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("0.0.0.0", 0))
    p = sock.getsockname()[1]
    sock.close()
    return int(p)


class ServiceManager:
    def __init__(self):
        self._lock = threading.Lock()
        self._state: dict[str, dict] = {
            name: {"status": "stopped", "error": "", "started_at": None}
            for name in SERVICE_NAMES
        }
        self._runners: dict[str, dict] = {}
        self._proxy_mod = None
        self._vpn_mod = None

    def _get_proxy_mod(self):
        if self._proxy_mod is None:
            self._proxy_mod = _load_module_by_path("zhora_llm_proxy", "gemini-proxy.py")
        return self._proxy_mod

    def _get_vpn_mod(self):
        if self._vpn_mod is None:
            self._vpn_mod = _load_module_by_path("zhora_vpn_proxy", "lan-vpn-proxy.py")
        return self._vpn_mod

    def _set_state(self, name: str, status: str, error: str = ""):
        with self._lock:
            entry = self._state[name]
            entry["status"] = status
            entry["error"] = ZC.redact_secrets(error)
            entry["started_at"] = datetime.datetime.now().isoformat(timespec="seconds") if status == "running" else None

    def status_snapshot(self) -> dict[str, dict]:
        with self._lock:
            return {k: dict(v) for k, v in self._state.items()}

    def should_run(self, name: str, cfg: dict) -> bool:
        if name == "llm_proxy":
            return True
        if name == "vpn_proxy":
            return bool((cfg.get("vpn_proxy") or {}).get("enabled", True))
        if name == "calendar_watcher":
            cal_on = bool((cfg.get("calendar") or {}).get("enabled") and ZC.get_calendar_feeds(cfg))
            has_rems = JT.REMINDERS_FILE.exists()
            return cal_on or has_rems
        if name == "tg_voice_bot":
            if str((cfg.get("station") or {}).get("mode") or "").strip().lower() == "standalone":
                return False
            tg = cfg.get("telegram_bot") or {}
            return bool(tg.get("enabled") and tg.get("bot_token") and tg.get("chat_id"))
        if name == "station_watchdog":
            return bool((cfg.get("system") or {}).get("station_watchdog_enabled") and ((cfg.get("station") or {}).get("ip") or "").strip())
        return False

    def start(self, name: str, cfg: dict | None = None):
        if name not in SERVICE_NAMES:
            raise ValueError(f"Неизвестный сервис: {name}")
        data = cfg if isinstance(cfg, dict) else ZC.load_config()
        self.stop(name)
        stop_ev = threading.Event()

        try:
            if name == "llm_proxy":
                JT.enable_live_spotify_preflight(True)
                mod = self._get_proxy_mod()
                port = int(((data.get("station") or {}).get("proxy_port")) or 8787)
                srv = mod.create_server("0.0.0.0", port)
                t = threading.Thread(target=srv.serve_forever, daemon=True, name="zhora-llm-proxy")
                t.start()
                self._start_spotify_auth_monitor(stop_ev)
                self._runners[name] = {"stop_ev": stop_ev, "server": srv, "thread": t}
                self._set_state(name, "running")
                LOG_BUFFER.append(f"[daemon] llm_proxy started on 0.0.0.0:{port}")
                return

            if name == "vpn_proxy":
                mod = self._get_vpn_mod()
                vp = data.get("vpn_proxy") or {}
                svc = mod.VPNProxyService(int(vp.get("http_port") or 8788), int(vp.get("socks_port") or 8789))
                svc.start()
                self._runners[name] = {"stop_ev": stop_ev, "vpn": svc}
                self._set_state(name, "running")
                LOG_BUFFER.append(f"[daemon] vpn_proxy started ({svc.http_port}/{svc.socks_port})")
                return

            if name == "calendar_watcher":
                def _run_cal():
                    try:
                        CW.run_loop(stop_ev)
                    except Exception as exc:
                        self._set_state(name, "error", f"{type(exc).__name__}: {exc}")
                        LOG_BUFFER.append(f"[calendar-watcher] crashed: {type(exc).__name__}", "error")
                t = threading.Thread(target=_run_cal, daemon=True, name="zhora-calendar")
                t.start()
                self._runners[name] = {"stop_ev": stop_ev, "thread": t}
                self._set_state(name, "running")
                return

            if name == "tg_voice_bot":
                def _run_tg():
                    try:
                        TVB.run_loop(stop_ev)
                    except Exception as exc:
                        self._set_state(name, "error", f"{type(exc).__name__}: {exc}")
                        LOG_BUFFER.append(f"[tg-voice] crashed: {type(exc).__name__}", "error")
                t = threading.Thread(target=_run_tg, daemon=True, name="zhora-tg-voice")
                t.start()
                self._runners[name] = {"stop_ev": stop_ev, "thread": t}
                self._set_state(name, "running")
                return

            if name == "station_watchdog":
                def _run_wd():
                    try:
                        SW.run_loop(stop_ev)
                    except Exception as exc:
                        self._set_state(name, "error", f"{type(exc).__name__}: {exc}")
                        LOG_BUFFER.append(f"[watchdog] crashed: {type(exc).__name__}", "error")
                t = threading.Thread(target=_run_wd, daemon=True, name="zhora-watchdog")
                t.start()
                self._runners[name] = {"stop_ev": stop_ev, "thread": t}
                self._set_state(name, "running")
                return
        except Exception as exc:
            err_port = None
            if name == "llm_proxy":
                err_port = int(((data.get("station") or {}).get("proxy_port")) or 8787)
            elif name == "vpn_proxy":
                err_port = int(((data.get("vpn_proxy") or {}).get("http_port")) or 8788)
            friendly = _friendly_service_error(name, exc, err_port)
            self._set_state(name, "error", friendly)
            LOG_BUFFER.append(f"[daemon] failed to start {name}: {friendly}", "error")

    @staticmethod
    def _start_spotify_auth_monitor(stop_ev: threading.Event) -> None:
        def _loop():
            if stop_ev.wait(0.5):
                return
            last_code = ""
            checked_proxy = False
            while not stop_ev.is_set():
                cfg = ZC.load_config()
                ip = str((cfg.get("station") or {}).get("ip") or "").strip()
                sp_on = bool((cfg.get("spotify") or {}).get("enabled", True))
                wait_sec = 300.0
                if ip and sp_on:
                    if not checked_proxy or last_code in ("not_logged_in", "soloist_not_running"):
                        rep = JT.ensure_station_soloist_proxy(timeout=15.0)
                        checked_proxy = True
                        if rep.get("repaired"):
                            LOG_BUFFER.append("[spotify] Автоматически обновлён прокси Spotify на колонке.", "info")
                            if stop_ev.wait(2.0):
                                return
                    res = JT.check_station_spotify_auth(timeout=4.0)
                    issue = res.get("issue") or {}
                    code = str(issue.get("code") or "") if res.get("logged_in") is False else ""
                    if code in ("not_logged_in", "soloist_not_running"):
                        wait_sec = 60.0
                    if code and code != last_code:
                        LOG_BUFFER.append(f"[spotify] {issue.get('message') or code}", "warn")
                    elif res.get("logged_in") is True and last_code in JT.SOLOIST_ISSUE_CODES:
                        LOG_BUFFER.append("[spotify] Вход в Spotify на колонке подтверждён.", "info")
                    last_code = code
                if stop_ev.wait(wait_sec):
                    return
        threading.Thread(target=_loop, daemon=True, name="zhora-spotify-auth").start()

    def stop(self, name: str):
        runner = self._runners.pop(name, None)
        if not runner:
            self._set_state(name, "stopped")
            return
        try:
            runner["stop_ev"].set()
            if "server" in runner:
                srv = runner["server"]
                srv.shutdown()
                srv.server_close()
            if "vpn" in runner:
                runner["vpn"].stop(timeout=2.0)
            if "thread" in runner:
                runner["thread"].join(timeout=2.0)
        except Exception as exc:
            LOG_BUFFER.append(f"[daemon] stop {name} warning: {type(exc).__name__}", "warn")
        self._set_state(name, "stopped")

    def restart(self, name: str, cfg: dict | None = None):
        self.stop(name)
        self.start(name, cfg)

    def sync_all(self, cfg: dict | None = None, restart_running: bool = False):
        data = cfg if isinstance(cfg, dict) else ZC.load_config()
        for name in SERVICE_NAMES:
            want = self.should_run(name, data)
            is_running = self._state[name]["status"] == "running"
            if want and (not is_running or restart_running):
                self.start(name, data)
            elif not want and is_running:
                self.stop(name)

    def stop_all(self):
        for name in reversed(SERVICE_NAMES):
            self.stop(name)


# ---------------- Live connection tests ----------------

def _http_json(url: str, data: dict | None = None, headers: dict | None = None, timeout: float = 10.0) -> tuple[int, object]:
    body = json.dumps(data, ensure_ascii=False).encode("utf-8") if data is not None else None
    hdrs = dict(headers or {})
    if body is not None and "Content-Type" not in hdrs:
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=hdrs, method="POST" if body is not None else "GET")
    try:
        with ZAPPVPN.open_url(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8") or "{}"
            return resp.status, json.loads(raw)
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace") if e.fp else ""
        try:
            parsed = json.loads(raw)
        except Exception:
            parsed = {"raw": raw[:400]}
        return e.code, parsed


def test_llm(params: dict) -> dict:
    cfg = ZC.load_config().get("llm") or {}
    api_key = str(params.get("api_key") or cfg.get("api_key") or "").strip()
    base_url = str(params.get("base_url") or cfg.get("base_url") or "https://generativelanguage.googleapis.com/v1beta/openai").strip().rstrip("/")
    model = str(params.get("model") or cfg.get("model") or "gemini-3.1-flash-lite").strip()
    if not api_key:
        return {"ok": False, "error": "Не указан API-ключ нейросети"}
    t0 = time.monotonic()
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": "Ответь одним словом: ОК"}],
        "max_tokens": 16,
        "temperature": 0,
    }
    try:
        status, body = _http_json(
            f"{base_url}/chat/completions",
            data=payload,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=15.0,
        )
        ms = int((time.monotonic() - t0) * 1000)
        if status == 200 and isinstance(body, dict):
            reply = ((((body.get("choices") or [{}])[0]).get("message") or {}).get("content") or "").strip()
            return {"ok": True, "latency_ms": ms, "model": model, "reply": reply or "ОК"}
        if status in (401, 403):
            return {"ok": False, "status": status, "error": "Ключ отклонён. Проверь, что скопирован целиком (или включи VPN для доступа к Google AI Studio)."}
        if status == 404:
            return {"ok": False, "status": status, "error": f"Модель «{model}» не найдена по адресу {base_url}."}
        if status == 429:
            return {"ok": False, "status": status, "error": "Превышен лимит запросов (429). Подожди минуту или проверь квоту."}
        return {"ok": False, "status": status, "error": f"HTTP {status}: {ZC.redact_secrets(str(body)[:240])}"}
    except Exception as exc:
        return {
            "ok": False,
            "error": f"Нет соединения ({type(exc).__name__}). Если ты в РФ, добавь ключ VPN на шаге «Доступ к сервисам» (или включи VPN).",
        }


def test_station(params: dict) -> dict:
    cfg = ZC.load_config()
    st = dict(cfg.get("station") or {})
    for k in ("ip", "ssh_port", "ssh_user", "ssh_key_path"):
        if params.get(k) not in (None, ""):
            st[k] = params[k]
    ip = str(st.get("ip") or "").strip()
    if not ip:
        return {"ok": False, "error": "Не указан IP-адрес колонки"}
    port = int(st.get("ssh_port") or 2222)
    # 1. TCP check
    try:
        with socket.create_connection((ip, port), timeout=3.0):
            pass
    except OSError:
        return {"ok": False, "error": f"Порт {ip}:{port} недоступен. Проверь, что колонка включена, в той же Wi-Fi сети и на ней настроен SSH (dropbear)."}

    tmp_cfg = {**cfg, "station": st}
    probe = "echo SSH_OK; sh /data/opt/quasar-bridge/app/control.sh status 2>/dev/null || echo QB_UNKNOWN; /etc/init.d/S97soloist status 2>/dev/null || echo SOLOIST_UNKNOWN"
    cmd = ZC.build_ssh_cmd(probe, cfg=tmp_cfg, connect_timeout=4, use_control_master=False)
    try:
        out = subprocess.check_output(cmd, text=True, stderr=subprocess.STDOUT, timeout=10).strip()
        return {"ok": "SSH_OK" in out, "output": out[:500], "ip": ip, "port": port}
    except subprocess.CalledProcessError as e:
        return {"ok": False, "error": f"SSH подключился, но отклонил вход (проверь SSH-ключ на колонке): {(e.output or '').strip()[:240]}"}
    except Exception as e:
        return {"ok": False, "error": f"Ошибка SSH: {type(e).__name__}: {e}"}


def _spotify_oauth_http(req: urllib.request.Request, timeout: float = 12.0) -> bytes:
    """Open a Spotify OAuth request via APP_VPN when active, falling back to local lan-vpn-proxy."""
    try:
        with ZAPPVPN.open_url(req, timeout=timeout) as resp:
            return resp.read()
    except urllib.error.HTTPError:
        raise
    except (OSError, urllib.error.URLError):
        vp = ZC.load_config().get("vpn_proxy") or {}
        http_port = int(vp.get("http_port") or 8788)
        if not vp.get("enabled", True) or http_port <= 0:
            raise
        proxy_url = f"http://127.0.0.1:{http_port}"
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})
        )
        with opener.open(req, timeout=timeout) as resp:
            return resp.read()


SPOTIFY_OAUTH_REDIRECT_PORT = 8888
SPOTIFY_OAUTH_REDIRECT_URI = f"http://127.0.0.1:{SPOTIFY_OAUTH_REDIRECT_PORT}/callback"
SPOTIFY_OAUTH_SCOPES = "user-library-read user-top-read user-read-recently-played"


def build_spotify_auth_url(client_id: str, state: str, code_challenge: str) -> str:
    params = urllib.parse.urlencode({
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": SPOTIFY_OAUTH_REDIRECT_URI,
        "scope": SPOTIFY_OAUTH_SCOPES,
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "show_dialog": "false",
    })
    return f"https://accounts.spotify.com/authorize?{params}"


def _oauth_result_html(ok: bool, title: str, subtitle: str) -> bytes:
    accent = "#34d399" if ok else "#f87171"
    body = f"""<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<title>{_html.escape(title)}</title>
<style>
  body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;
         background:#141210; color:#f5f0e8; display:flex; align-items:center;
         justify-content:center; min-height:100vh; }}
  .card {{ background:#1f1c18; border:1px solid #332d26; border-radius:18px;
          padding:36px 40px; max-width:420px; text-align:center;
          box-shadow:0 20px 60px rgba(0,0,0,.45); }}
  .dot {{ width:14px; height:14px; border-radius:50%; background:{accent};
         display:inline-block; margin-bottom:14px; }}
  h1 {{ font-size:20px; margin:0 0 10px; }}
  p {{ font-size:14px; color:#b8afa2; line-height:1.5; margin:0; }}
</style>
</head>
<body>
  <div class="card">
    <div class="dot"></div>
    <h1>{_html.escape(title)}</h1>
    <p>{_html.escape(subtitle)}</p>
  </div>
</body>
</html>"""
    return body.encode("utf-8")


class _SpotifyOAuthFlow:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._server: http.server.ThreadingHTTPServer | None = None
        self._timer: threading.Timer | None = None
        self._state = ""
        self._verifier = ""
        self._client_id = ""
        self._client_secret = ""
        self._phase = "idle"  # idle | waiting | done | error
        self._error = ""
        self._account_name = ""

    def _stop_server_locked(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        srv = self._server
        self._server = None
        if srv is not None:
            threading.Thread(target=lambda: (srv.shutdown(), srv.server_close()), daemon=True).start()

    def start(self, client_id: str = "", client_secret: str = "") -> dict:
        sp = ZC.load_config().get("spotify") or {}
        cid = str(client_id or sp.get("client_id") or "").strip()
        csec = str(client_secret or sp.get("client_secret") or "").strip()
        if not cid or not csec:
            return {"ok": False, "error": "Сначала введи Client ID и Client Secret из Spotify Dashboard."}

        state = secrets.token_hex(16)
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
        flow = self

        class CallbackHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, _fmt, *_args):
                return

            def do_GET(self):
                parsed = urllib.parse.urlparse(self.path)
                if parsed.path != "/callback":
                    self.send_response(404)
                    self.end_headers()
                    return
                qs = urllib.parse.parse_qs(parsed.query)
                got_state = (qs.get("state") or [""])[0]
                got_err = (qs.get("error") or [""])[0]
                got_code = (qs.get("code") or [""])[0]
                ok, title, subtitle = flow._handle_callback(got_state, got_code, got_err)
                payload = _oauth_result_html(ok, title, subtitle)
                self.send_response(200 if ok else 400)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        with self._lock:
            self._stop_server_locked()
            try:
                srv = http.server.ThreadingHTTPServer(("127.0.0.1", SPOTIFY_OAUTH_REDIRECT_PORT), CallbackHandler)
            except OSError:
                return {
                    "ok": False,
                    "error": f"Порт {SPOTIFY_OAUTH_REDIRECT_PORT} занят другой программой. Закрой её и попробуй ещё раз.",
                }
            self._server = srv
            self._state = state
            self._verifier = verifier
            self._client_id = cid
            self._client_secret = csec
            self._phase = "waiting"
            self._error = ""
            self._account_name = ""
            threading.Thread(target=srv.serve_forever, daemon=True, name="zhora-spotify-oauth").start()
            timer = threading.Timer(300.0, self._expire, args=(state,))
            timer.daemon = True
            timer.start()
            self._timer = timer

        auth_url = build_spotify_auth_url(cid, state, challenge)
        return {"ok": True, "auth_url": auth_url, "state": state}

    def _expire(self, expected_state: str) -> None:
        with self._lock:
            if self._state == expected_state and self._phase == "waiting":
                self._phase = "error"
                self._error = "Время ожидания входа в браузере истекло. Попробуй снова."
                self._stop_server_locked()

    def _handle_callback(self, got_state: str, code: str, err_param: str) -> tuple[bool, str, str]:
        with self._lock:
            if not self._state or got_state != self._state:
                return False, "Неверный запрос", "Вернись в Станцию Жора и нажми «Войти в Spotify» ещё раз."
            cid = self._client_id
            csec = self._client_secret
            verifier = self._verifier
            self._stop_server_locked()

        if err_param or not code:
            msg = "Вход в Spotify отменён." if err_param == "access_denied" else "Spotify не подтвердил вход."
            with self._lock:
                self._phase = "error"
                self._error = msg
            return False, "Не удалось подключить Spotify", msg

        try:
            auth_hdr = base64.b64encode(f"{cid}:{csec}".encode("utf-8")).decode("ascii")
            form = urllib.parse.urlencode({
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": SPOTIFY_OAUTH_REDIRECT_URI,
                "code_verifier": verifier,
            }).encode("utf-8")
            tok_req = urllib.request.Request(
                "https://accounts.spotify.com/api/token",
                data=form,
                headers={"Authorization": f"Basic {auth_hdr}", "Content-Type": "application/x-www-form-urlencoded"},
                method="POST",
            )
            tok_data = json.loads(_spotify_oauth_http(tok_req, timeout=12.0).decode("utf-8"))
            access_token = str(tok_data.get("access_token") or "").strip()
            refresh_token = str(tok_data.get("refresh_token") or "").strip()
            if not access_token or not refresh_token:
                raise ValueError("missing tokens")

            account_name = "Spotify"
            try:
                me_req = urllib.request.Request(
                    "https://api.spotify.com/v1/me",
                    headers={"Authorization": f"Bearer {access_token}"},
                )
                me = json.loads(_spotify_oauth_http(me_req, timeout=10.0).decode("utf-8"))
                account_name = str(me.get("display_name") or me.get("id") or "Spotify").strip()
            except Exception:
                pass

            ZC.update_config({
                "spotify": {
                    "enabled": True,
                    "client_id": cid,
                    "client_secret": csec,
                    "refresh_token": refresh_token,
                    "account_name": account_name,
                },
            })
            with self._lock:
                self._phase = "done"
                self._account_name = account_name
                self._error = ""
            LOG_BUFFER.append(f"[spotify] OAuth connected account={account_name}")
            return (
                True,
                "Spotify подключён к Станции Жора",
                f"Аккаунт «{account_name}» успешно привязан. Эту вкладку можно закрыть и вернуться в приложение.",
            )
        except urllib.error.HTTPError as e:
            err_msg = f"Spotify отклонил вход (HTTP {e.code}). Проверь Redirect URI http://127.0.0.1:8888/callback в Dashboard."
            with self._lock:
                self._phase = "error"
                self._error = err_msg
            return False, "Не удалось подключить Spotify", err_msg
        except Exception:
            err_msg = "Не удалось связаться с Spotify для завершения входа. Проверь интернет или VPN."
            with self._lock:
                self._phase = "error"
                self._error = err_msg
            return False, "Ошибка соединения", err_msg

    def status(self) -> dict:
        sp = ZC.load_config().get("spotify") or {}
        connected = bool(str(sp.get("refresh_token") or "").strip())
        account_name = str(sp.get("account_name") or "").strip()
        with self._lock:
            return {
                "ok": True,
                "state": self._phase,
                "connected": connected,
                "account_name": account_name or self._account_name,
                "error": self._error,
            }

    def disconnect(self) -> dict:
        with self._lock:
            self._stop_server_locked()
            self._phase = "idle"
            self._error = ""
            self._account_name = ""
        ZC.update_config({"spotify": {"refresh_token": "", "account_name": ""}})
        LOG_BUFFER.append("[spotify] OAuth disconnected")
        return {"ok": True, "connected": False}


SPOTIFY_OAUTH = _SpotifyOAuthFlow()


def test_spotify(params: dict) -> dict:
    sp = ZC.load_config().get("spotify") or {}
    cid = str(params.get("client_id") or sp.get("client_id") or "").strip()
    csec = str(params.get("client_secret") or sp.get("client_secret") or "").strip()
    if not cid or not csec:
        return {"ok": False, "error": "Заполни Client ID и Client Secret из Spotify Developer Dashboard"}
    auth = base64.b64encode(f"{cid}:{csec}".encode("utf-8")).decode("ascii")
    req = urllib.request.Request(
        "https://accounts.spotify.com/api/token",
        data=b"grant_type=client_credentials",
        headers={"Authorization": f"Basic {auth}", "Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with ZAPPVPN.open_url(req, timeout=8.0) as r:
            d = json.loads(r.read().decode("utf-8"))
        return {"ok": bool(d.get("access_token")), "expires_in": d.get("expires_in")}
    except urllib.error.HTTPError as e:
        return {"ok": False, "status": e.code, "error": "Spotify отклонил Client ID / Client Secret."}
    except Exception as e:
        return {"ok": False, "error": f"Нет доступа к Spotify ({type(e).__name__}). Возможно, нужен VPN."}


def test_telegram(params: dict) -> dict:
    tg = ZC.load_config().get("telegram_bot") or {}
    token = str(params.get("bot_token") or tg.get("bot_token") or "").strip()
    chat_id = str(params.get("chat_id") or tg.get("chat_id") or "").strip()
    send_test = bool(params.get("send_test", False))
    send_test_if_found = bool(params.get("send_test_if_found", False))
    if not token:
        return {"ok": False, "error": "Не указан токен Telegram-бота от @BotFather"}
    try:
        st, me = _http_json(f"https://api.telegram.org/bot{token}/getMe", timeout=8.0)
        if st != 200 or not isinstance(me, dict) or not me.get("ok"):
            return {"ok": False, "error": "Токен бота недействителен"}
        username = ((me.get("result") or {}).get("username")) or ""
        detected_chat_id = chat_id
        conflict = ""
        conflict_hint = ""
        if not detected_chat_id:
            st2, upd = _http_json(f"https://api.telegram.org/bot{token}/getUpdates", timeout=8.0)
            if st2 == 200 and isinstance(upd, dict):
                for u in reversed(upd.get("result") or []):
                    if not isinstance(u, dict):
                        continue
                    for src in (
                        u.get("message"),
                        u.get("edited_message"),
                        u.get("channel_post"),
                        u.get("my_chat_member"),
                        (u.get("callback_query") or {}).get("message") if isinstance(u.get("callback_query"), dict) else None,
                    ):
                        if not isinstance(src, dict):
                            continue
                        cid = (src.get("chat") or {}).get("id")
                        if cid:
                            detected_chat_id = str(cid)
                            break
                    if detected_chat_id:
                        break
            elif st2 == 409:
                desc = str((upd or {}).get("description") or "") if isinstance(upd, dict) else ""
                if "webhook" in desc.lower():
                    conflict = "webhook"
                    conflict_hint = (
                        "У этого бота включён webhook в другом сервисе, поэтому Chat ID нельзя получить автоматически. "
                        "Создай отдельного бота в @BotFather или узнай свой Chat ID у @userinfobot и впиши его вручную."
                    )
                else:
                    conflict = "polling"
                    conflict_hint = (
                        "Этот бот уже запущен в другом месте (например, в другом окне или старом фоновом скрипте), "
                        "поэтому Telegram не отдаёт сюда /start. Останови старый процесс, создай отдельного бота в @BotFather "
                        "— или просто узнай свой Chat ID у @userinfobot и впиши вручную."
                    )

        should_send = send_test or (send_test_if_found and bool(detected_chat_id))
        if should_send:
            if not detected_chat_id:
                return {
                    "ok": False,
                    "bot_username": username,
                    "conflict": conflict,
                    "error": conflict_hint or (
                        f"Сначала нужен Chat ID. Напиши боту @{username} команду /start и нажми «Проверить и найти мой чат», "
                        "либо узнай свой ID у @userinfobot и впиши вручную."
                    ),
                }
            welcome_text = (
                "Станция Жора подключена! Теперь сюда будут приходить сводки и напоминания, "
                "а голосовые сообщения можно отправлять прямо в этот чат."
                if send_test_if_found and not send_test
                else "✅ Станция Жора успешно подключена к этому боту!"
            )
            st3, sm = _http_json(
                f"https://api.telegram.org/bot{token}/sendMessage",
                data={"chat_id": detected_chat_id, "text": welcome_text},
                timeout=8.0,
            )
            sent = st3 == 200 and isinstance(sm, dict) and bool(sm.get("ok"))
            if not sent:
                reason = str((sm or {}).get("description") or f"HTTP {st3}") if isinstance(sm, dict) else f"HTTP {st3}"
                return {
                    "ok": False,
                    "bot_username": username,
                    "chat_id": detected_chat_id,
                    "error": (
                        f"Бот @{username} подключён, но не смог отправить сообщение в чат {detected_chat_id}: {reason}. "
                        "Убедись, что ты нажал Start в чате с ботом и Chat ID указан верно."
                    ),
                }
        else:
            sent = False

        if detected_chat_id:
            hint = ""
        elif conflict_hint:
            hint = conflict_hint
        else:
            hint = (
                f"Напиши боту @{username} команду /start в Telegram и нажми «Проверить» ещё раз — Chat ID определится сам. "
                "Если не появляется — узнай свой ID у @userinfobot и впиши вручную."
            )
        return {
            "ok": True,
            "bot_username": username,
            "chat_id": detected_chat_id,
            "sent_test": sent,
            "conflict": conflict,
            "hint": hint,
        }
    except Exception as e:
        return {"ok": False, "error": f"Ошибка связи с Telegram: {type(e).__name__}"}


def test_calendar(params: dict) -> dict:
    import icalendar
    import recurring_ical_events
    import jarvis_calendar as JC

    feeds: list[dict] = []
    single_raw = params.get("single_url")
    if single_raw is None and params.get("ics_url") and not params.get("ics_urls"):
        single_raw = params.get("ics_url")

    if single_raw is not None:
        u = ZC.normalize_ics_url(single_raw)
        if u:
            name = str(params.get("name") or "").strip() or ZC.infer_calendar_name(u)
            feeds = [{"name": name, "url": u}]
    elif isinstance(params.get("ics_urls"), list) and params.get("ics_urls"):
        seen: set[str] = set()
        for item in params["ics_urls"]:
            if isinstance(item, dict):
                u = ZC.normalize_ics_url(item.get("url") or "")
                raw_name = str(item.get("name") or "").strip()
            elif isinstance(item, str):
                u = ZC.normalize_ics_url(item)
                raw_name = ""
            else:
                continue
            if not u or u in seen:
                continue
            seen.add(u)
            feeds.append({"name": raw_name or ZC.infer_calendar_name(u), "url": u})
    else:
        feeds = ZC.get_calendar_feeds(ZC.load_config())

    if not feeds:
        return {"ok": False, "error": "Не указана приватная .ics-ссылка календаря"}

    now = datetime.datetime.now(ZC.get_tz())
    end = now + datetime.timedelta(days=7)
    merged_events: list[tuple[datetime.datetime, str]] = []
    seen_ev: set[tuple[str, str]] = set()
    ok_feeds = 0
    failed: list[dict] = []

    for feed in feeds:
        try:
            req = urllib.request.Request(feed["url"], headers={"User-Agent": "StationZhoraCalendar/1.0"})
            with ZAPPVPN.open_url(req, timeout=10.0) as resp:
                raw = resp.read()
            cal = icalendar.Calendar.from_ical(raw)
            evs = recurring_ical_events.of(cal).between(now, end)
            ok_feeds += 1
            for ev in evs:
                if JC._is_declined_by_me(ev):
                    continue
                sdt, _ = JC._to_local_dt(ev.get("DTSTART"))
                if sdt is None:
                    continue
                title = str(ev.get("SUMMARY", "Встреча")).strip()
                key = (title.lower(), sdt.isoformat())
                if key in seen_ev:
                    continue
                seen_ev.add(key)
                merged_events.append((sdt, title))
        except Exception as e:
            failed.append({"name": feed["name"], "error": type(e).__name__})

    if ok_feeds == 0:
        err_name = failed[0]["error"] if failed else "Error"
        return {"ok": False, "error": f"Не удалось загрузить или разобрать календарь ({err_name}). Проверь .ics-ссылку."}

    merged_events.sort(key=lambda pair: pair[0])
    next_title = merged_events[0][1] if merged_events else ""
    return {
        "ok": True,
        "events_next_7d": len(merged_events),
        "next_event": next_title,
        "calendars_ok": ok_feeds,
        "calendars_total": len(feeds),
        "failed": failed,
    }


def test_tracker(params: dict) -> dict:
    tr = ZC.load_config().get("tracker") or {}
    token = str(params.get("oauth_token") or tr.get("oauth_token") or "").strip()
    org_id = str(params.get("org_id") or tr.get("org_id") or "").strip()
    explicit_type = str(params.get("org_type") or "").strip().lower()
    if not token or not org_id:
        return {"ok": False, "error": "Укажи OAuth-токен и ID организации"}

    if explicit_type == "cloud":
        candidates = [("cloud", "X-Cloud-Org-ID"), ("org", "X-Org-ID")]
    elif explicit_type == "org":
        candidates = [("org", "X-Org-ID"), ("cloud", "X-Cloud-Org-ID")]
    elif org_id.isdigit():
        candidates = [("org", "X-Org-ID"), ("cloud", "X-Cloud-Org-ID")]
    else:
        candidates = [("cloud", "X-Cloud-Org-ID"), ("org", "X-Org-ID")]

    last_st = 0
    for idx, (otype, org_header) in enumerate(candidates):
        st, data = _http_json(
            "https://api.tracker.yandex.net/v3/myself",
            headers={"Authorization": f"OAuth {token}", org_header: org_id},
            timeout=8.0,
        )
        last_st = st
        if st == 200 and isinstance(data, dict):
            return {
                "ok": True,
                "display": data.get("display") or data.get("login") or "OK",
                "org_type": otype,
            }
        if idx == 0 and st not in (401, 403, 404):
            break
    return {
        "ok": False,
        "status": last_st,
        "error": f"Трекер не принял токен или ID организации (HTTP {last_st}). Проверь данные и право tracker:read.",
    }


def _http_json_direct_lan(url: str, data: dict | None = None, headers: dict | None = None, timeout: float = 6.0) -> tuple[int, object]:
    """Request JSON bypassing system HTTP proxy and (on Windows) binding to the physical LAN IP."""
    body = json.dumps(data, ensure_ascii=False).encode("utf-8") if data is not None else None
    hdrs = dict(headers or {})
    if body is not None and "Content-Type" not in hdrs:
        hdrs["Content-Type"] = "application/json"

    if os.name == "nt":
        lan_ip = ZC.detect_lan_ip("")
        if lan_ip:
            parsed = urllib.parse.urlparse(url)
            is_https = parsed.scheme.lower() == "https"
            host = parsed.hostname or ""
            port = parsed.port or (443 if is_https else 80)
            path = parsed.path or "/"
            if parsed.query:
                path += "?" + parsed.query
            method = "POST" if body is not None else "GET"
            conn = None
            try:
                if is_https:
                    conn = http.client.HTTPSConnection(
                        host,
                        port,
                        timeout=timeout,
                        source_address=(lan_ip, 0),
                        context=ssl.create_default_context(),
                    )
                else:
                    conn = http.client.HTTPConnection(
                        host,
                        port,
                        timeout=timeout,
                        source_address=(lan_ip, 0),
                    )
                conn.request(method, path, body=body, headers=hdrs)
                resp = conn.getresponse()
                raw = resp.read().decode("utf-8", errors="replace") or "{}"
                try:
                    parsed_body = json.loads(raw)
                except Exception:
                    parsed_body = {"raw": raw[:400]}
                return resp.status, parsed_body
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass

    req = urllib.request.Request(url, data=body, headers=hdrs, method="POST" if body is not None else "GET")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace") or "{}"
            return resp.status, json.loads(raw)
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace") if e.fp else ""
        try:
            parsed_body = json.loads(raw)
        except Exception:
            parsed_body = {"raw": raw[:400]}
        return e.code, parsed_body


def test_gitlab(params: dict) -> dict:
    gl = ZC.load_config().get("gitlab") or {}
    host = re.sub(r"^https?://", "", str(params.get("host") or gl.get("host") or "").strip(), flags=re.I).strip("/")
    token = str(params.get("token") or gl.get("token") or "").strip()
    if not host or not token:
        return {"ok": False, "error": "Укажи адрес GitLab и токен доступа (read_api)"}

    url = f"https://{host}/api/v4/user"
    hdrs = {"PRIVATE-TOKEN": token, "User-Agent": "StationZhoraGitLab/1.0"}
    last_exc: Exception | None = None
    st = 0
    data: object = {}

    # Try direct LAN first (bypasses Windows VPN TUN for .ru / corporate GitLab), then default/proxy.
    for fn, tout in ((_http_json_direct_lan, 6.0), (_http_json, 7.0)):
        try:
            st, data = fn(url, headers=hdrs, timeout=tout)
            last_exc = None
            break
        except Exception as e:
            last_exc = e

    if last_exc is not None:
        reason = getattr(last_exc, "reason", last_exc)
        msg = f"{type(last_exc).__name__} {type(reason).__name__} {reason}".lower()
        if isinstance(last_exc, TimeoutError) or isinstance(reason, TimeoutError) or "timed out" in msg or "timeout" in msg:
            return {
                "ok": False,
                "timeout": True,
                "error": "Сервер GitLab не ответил вовремя. Если это корпоративный GitLab — проверь, нужен ли рабочий VPN, или сохрани без проверки.",
            }
        if isinstance(reason, socket.gaierror) or "getaddrinfo" in msg or "name or service not known" in msg:
            return {"ok": False, "error": "Адрес GitLab не найден — проверь, нет ли опечатки в домене."}
        if isinstance(last_exc, ssl.SSLError) or isinstance(reason, ssl.SSLError) or "certificate" in msg:
            return {"ok": False, "error": "Не удалось проверить SSL-сертификат сервера GitLab."}
        return {"ok": False, "error": "Не удалось подключиться к серверу GitLab. Проверь адрес и сеть."}

    if st == 200 and isinstance(data, dict):
        return {"ok": True, "username": data.get("username") or data.get("name") or "OK"}
    if st in (401, 403):
        return {"ok": False, "status": st, "error": "Токен отклонён. Проверь, что он не истёк и включено право read_api."}
    if st == 404:
        return {"ok": False, "status": st, "error": "API GitLab не найден по этому адресу — проверь домен сервера."}
    return {"ok": False, "status": st, "error": f"GitLab вернул ошибку HTTP {st}."}


# ---------------- Station setup helpers ----------------

def generate_ssh_key() -> dict:
    data_dir = ZC.get_data_dir()
    key_path = data_dir / "zhora_station_ed25519"
    pub_path = data_dir / "zhora_station_ed25519.pub"
    if not key_path.exists():
        ssh_keygen = ZC.find_binary("ssh-keygen")
        subprocess.run(
            [ssh_keygen, "-t", "ed25519", "-N", "", "-C", "station-zhora", "-f", str(key_path)],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
        if os.name != "nt":
            try:
                os.chmod(key_path, 0o600)
            except OSError:
                pass
    pub_key = pub_path.read_text(encoding="utf-8").strip() if pub_path.exists() else ""
    cfg = ZC.load_config()
    cfg["station"]["ssh_key_path"] = str(key_path)
    ZC.save_config(cfg)
    return {"ok": True, "key_path": str(key_path), "public_key": pub_key}


def push_quasar_config() -> dict:
    cfg = ZC.load_config()
    if not str(((cfg.get("station") or {}).get("ip")) or "").strip():
        return {"ok": False, "error": "Сначала укажи IP колонки"}
    qb_json = json.dumps(ZC.generate_quasar_bridge_config(cfg), ensure_ascii=False, indent=2) + "\n"
    remote = (
        "set -e; "
        "if [ -f /data/opt/quasar-bridge/config.json ]; then "
        "cp /data/opt/quasar-bridge/config.json /data/opt/quasar-bridge/config.json.bak; fi; "
        "cat > /data/opt/quasar-bridge/config.json; "
        "/etc/init.d/S96quasar-bridge restart >/dev/null 2>&1 || true; "
        "echo PUSHED_OK"
    )
    cmd = ZC.build_ssh_cmd(remote, cfg=cfg, connect_timeout=5, use_control_master=False)
    try:
        out = subprocess.check_output(cmd, input=qb_json, text=True, stderr=subprocess.STDOUT, timeout=15).strip()
        return {"ok": "PUSHED_OK" in out, "output": out}
    except Exception as e:
        return {"ok": False, "error": f"Не удалось отправить конфиг на колонку: {type(e).__name__}: {e}"}


# ---------------- Progress & status ----------------

_DONATE_LINKS_CACHE: tuple[float, dict] | None = None
_DONATE_LINKS_TTL_SEC = 600.0
_DONATE_LINKS_LOCK = threading.Lock()


def _valid_https_url(raw: object) -> str:
    if not isinstance(raw, str):
        return ""
    u = raw.strip()
    return u if u.lower().startswith("https://") else ""


def get_donate_links(force_refresh: bool = False) -> dict:
    """Return dynamic donation links from zhora.pro with safe offline fallback."""
    global _DONATE_LINKS_CACHE
    now = time.monotonic()
    with _DONATE_LINKS_LOCK:
        if not force_refresh and _DONATE_LINKS_CACHE is not None:
            ts, cached = _DONATE_LINKS_CACHE
            if (now - ts) < _DONATE_LINKS_TTL_SEC:
                return dict(cached)

    fallback = {
        "ok": True,
        "source": "fallback",
        "page_url": ZC.DEFAULT_DONATE_URL,
        "ru": {
            "provider": "cloudtips",
            "title": "Из России · СБП и карта",
            "url": ZC.DEFAULT_DONATE_RU_URL,
            "configured": False,
        },
        "world": {
            "provider": "tribute",
            "title": "Другие страны · Telegram",
            "url": ZC.DEFAULT_DONATE_WORLD_URL,
            "configured": False,
        },
    }

    raw_bytes = b""
    try:
        req = urllib.request.Request(
            ZC.DEFAULT_DONATE_API_URL,
            headers={"Accept": "application/json", "User-Agent": f"StationZhora/{ZC.APP_VERSION}"},
        )
        with urllib.request.urlopen(req, timeout=4.0) as resp:
            if getattr(resp, "status", 200) == 200:
                raw_bytes = resp.read(32768)
    except Exception:
        try:
            with ZAPPVPN.open_url(ZC.DEFAULT_DONATE_API_URL, timeout=4.0, prefer_proxy=True) as resp:
                if getattr(resp, "status", 200) == 200:
                    raw_bytes = resp.read(32768)
        except Exception:
            raw_bytes = b""

    if not raw_bytes:
        return fallback

    try:
        remote = json.loads(raw_bytes.decode("utf-8", errors="replace"))
        if not isinstance(remote, dict) or not remote.get("ok"):
            return fallback
        page_url = _valid_https_url(remote.get("page_url")) or ZC.DEFAULT_DONATE_URL
        r_ru = remote.get("ru") if isinstance(remote.get("ru"), dict) else {}
        r_world = remote.get("world") if isinstance(remote.get("world"), dict) else {}
        ru_url = _valid_https_url(r_ru.get("url"))
        world_url = _valid_https_url(r_world.get("url"))
        result = {
            "ok": True,
            "source": "remote",
            "page_url": page_url,
            "ru": {
                "provider": "cloudtips",
                "title": "Из России · СБП и карта",
                "url": ru_url or ZC.DEFAULT_DONATE_RU_URL,
                "configured": bool(ru_url),
            },
            "world": {
                "provider": "tribute",
                "title": "Другие страны · Telegram",
                "url": world_url or ZC.DEFAULT_DONATE_WORLD_URL,
                "configured": bool(world_url),
            },
        }
        with _DONATE_LINKS_LOCK:
            _DONATE_LINKS_CACHE = (now, result)
        return dict(result)
    except Exception:
        return fallback


_UPDATE_CACHE_LOCK = threading.Lock()
_UPDATE_CACHE: tuple[float, dict[str, Any]] | None = None
_ALLOWED_INSTALLER_EXTS = (".dmg", ".exe", ".appimage", ".deb", ".zip")


def _current_download_platform_key() -> str:
    if sys.platform == "darwin":
        arch = platform.machine().lower()
        return "mac_arm64" if arch in ("arm64", "aarch64") else "mac_x64"
    if os.name == "nt":
        return "win_x64"
    return "linux_appimage"


def _valid_update_url(raw: Any, allow_localhost: bool = False) -> str:
    if not isinstance(raw, str):
        return ""
    u = raw.strip()
    if not u:
        return ""
    parsed = urllib.parse.urlparse(u)
    if parsed.scheme == "https" and parsed.netloc:
        return u
    if allow_localhost and parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost"):
        return u
    return ""


def _sanitize_installer_filename(raw: str, fallback_url: str = "") -> str:
    name = os.path.basename((raw or "").strip())
    if not name and fallback_url:
        name = os.path.basename(urllib.parse.urlparse(fallback_url).path or "")
    name = re.sub(r"[^A-Za-z0-9._\-\s()а-яА-ЯёЁ]", "", name).strip()
    if not name or not name.lower().endswith(_ALLOWED_INSTALLER_EXTS):
        plat_key = _current_download_platform_key()
        ext = ".dmg" if plat_key.startswith("mac_") else (".exe" if plat_key == "win_x64" else ".AppImage")
        name = f"StationZhora-{ZC.APP_VERSION}{ext}"
    return name[:128]


def check_for_updates(force_refresh: bool = False) -> dict[str, Any]:
    """Check https://zhora.pro/api/release for a newer build matching current platform."""
    global _UPDATE_CACHE
    now = time.monotonic()
    with _UPDATE_CACHE_LOCK:
        if not force_refresh and _UPDATE_CACHE and (now - _UPDATE_CACHE[0]) < 1800.0:
            return dict(_UPDATE_CACHE[1])

    override_url = (os.environ.get("ZHORA_UPDATE_URL") or "").strip()
    base_url = override_url or ZC.DEFAULT_RELEASE_API_URL
    allow_local = bool(override_url)
    upd_token = (os.environ.get("ZHORA_UPDATE_TOKEN") or "").strip()

    params = {
        "client": "app",
        "channel": ZC.APP_CHANNEL,
        "code": str(ZC.APP_VERSION_CODE),
        "os": platform.system().lower(),
        "arch": platform.machine().lower(),
    }
    if upd_token:
        params["token"] = upd_token
    sep = "&" if "?" in base_url else "?"
    check_url = f"{base_url}{sep}{urllib.parse.urlencode(params)}"

    base_res: dict[str, Any] = {
        "ok": True,
        "available": False,
        "update_available": False,
        "current_version": ZC.APP_VERSION,
        "current_version_code": ZC.APP_VERSION_CODE,
        "current_version_label": ZC.APP_VERSION_LABEL,
        "channel": ZC.APP_CHANNEL,
        "platform_key": _current_download_platform_key(),
    }

    raw_bytes = b""
    try:
        req = urllib.request.Request(
            check_url,
            headers={"Accept": "application/json", "User-Agent": f"StationZhora/{ZC.APP_VERSION_LABEL}"},
        )
        with urllib.request.urlopen(req, timeout=6.0) as resp:
            if getattr(resp, "status", 200) == 200:
                raw_bytes = resp.read(65536)
    except Exception:
        if not override_url:
            try:
                with ZAPPVPN.open_url(check_url, timeout=6.0, prefer_proxy=True) as resp:
                    if getattr(resp, "status", 200) == 200:
                        raw_bytes = resp.read(65536)
            except Exception:
                raw_bytes = b""

    if not raw_bytes:
        return {**base_res, "ok": False, "error": "Не удалось проверить обновления."}

    try:
        remote = json.loads(raw_bytes.decode("utf-8", errors="replace"))
        if not isinstance(remote, dict) or not remote.get("ok"):
            return {**base_res, "ok": False, "error": "Сервер обновлений вернул некорректный ответ."}
    except Exception:
        return {**base_res, "ok": False, "error": "Не удалось разобрать ответ сервера обновлений."}

    if not remote.get("available"):
        with _UPDATE_CACHE_LOCK:
            _UPDATE_CACHE = (now, base_res)
        return dict(base_res)

    latest_ver = str(remote.get("version") or "").strip()
    try:
        latest_code = int(remote.get("version_code") or 0)
    except (TypeError, ValueError):
        latest_code = 0
    downloads = remote.get("downloads") if isinstance(remote.get("downloads"), dict) else {}
    plat_key = _current_download_platform_key()
    artifact = downloads.get(plat_key) if isinstance(downloads.get(plat_key), dict) else {}
    if not artifact.get("configured") and plat_key == "linux_appimage":
        alt = downloads.get("linux_deb") if isinstance(downloads.get("linux_deb"), dict) else {}
        if alt.get("configured"):
            artifact = alt
            plat_key = "linux_deb"

    dl_url = _valid_update_url(artifact.get("url") or "", allow_localhost=allow_local)
    dl_sha = str(artifact.get("sha256") or "").strip().lower()
    if dl_sha and not re.match(r"^[a-f0-9]{64}$", dl_sha):
        dl_sha = ""
    dl_name = _sanitize_installer_filename(str(artifact.get("filename") or ""), dl_url) if dl_url else ""
    try:
        dl_size = round(max(0.0, float(artifact.get("size_mb") or 0)), 1)
    except (TypeError, ValueError):
        dl_size = 0.0

    raw_notes = remote.get("notes") if isinstance(remote.get("notes"), list) else []
    notes = [str(n).strip()[:240] for n in raw_notes[:12] if str(n).strip()]

    update_available = bool(latest_code > ZC.APP_VERSION_CODE and dl_url)
    result = {
        **base_res,
        "available": True,
        "update_available": update_available,
        "latest_version": latest_ver,
        "latest_version_code": latest_code,
        "latest_version_label": f"{latest_ver}+{latest_code}" if latest_code > 0 else latest_ver,
        "released_at": str(remote.get("released_at") or "").strip(),
        "notes": notes,
        "platform_key": plat_key,
        "download": {
            "url": dl_url,
            "filename": dl_name,
            "size_mb": dl_size,
            "sha256": dl_sha,
            "configured": bool(dl_url),
        },
    }
    with _UPDATE_CACHE_LOCK:
        _UPDATE_CACHE = (now, result)
    return dict(result)


class UpdateDownloadManager:
    """Thread-safe streaming downloader for update installers into ~/Downloads with sha256 verification."""

    def __init__(self, downloads_dir: Path | None = None):
        self._lock = threading.Lock()
        self._custom_dir = downloads_dir
        self._state = "idle"
        self._downloaded = 0
        self._total = 0
        self._file_path = ""
        self._filename = ""
        self._error = ""

    def _target_dir(self) -> Path:
        if self._custom_dir is not None:
            return Path(self._custom_dir)
        return Path.home() / "Downloads"

    def status(self) -> dict[str, Any]:
        with self._lock:
            pct = int(min(100, round((self._downloaded / self._total) * 100))) if self._total > 0 else 0
            return {
                "state": self._state,
                "downloaded_bytes": self._downloaded,
                "total_bytes": self._total,
                "pct": pct,
                "file_path": self._file_path,
                "filename": self._filename,
                "error": self._error,
            }

    def start(self, url: str, filename: str = "", expected_sha256: str = "") -> dict[str, Any]:
        allow_local = bool((os.environ.get("ZHORA_UPDATE_URL") or "").strip())
        valid_url = _valid_update_url(url, allow_localhost=allow_local)
        if not valid_url:
            return {"ok": False, "error": "Некорректная ссылка на обновление."}
        safe_name = _sanitize_installer_filename(filename, valid_url)
        exp_sha = (expected_sha256 or "").strip().lower()
        if exp_sha and not re.match(r"^[a-f0-9]{64}$", exp_sha):
            exp_sha = ""

        with self._lock:
            if self._state == "downloading":
                return {"ok": True, "status": self._status_unlocked()}
            self._state = "downloading"
            self._downloaded = 0
            self._total = 0
            self._file_path = ""
            self._filename = safe_name
            self._error = ""

        threading.Thread(
            target=self._download_worker,
            args=(valid_url, safe_name, exp_sha),
            daemon=True,
            name="zhora-update-dl",
        ).start()
        return {"ok": True, "status": self.status()}

    def _status_unlocked(self) -> dict[str, Any]:
        pct = int(min(100, round((self._downloaded / self._total) * 100))) if self._total > 0 else 0
        return {
            "state": self._state,
            "downloaded_bytes": self._downloaded,
            "total_bytes": self._total,
            "pct": pct,
            "file_path": self._file_path,
            "filename": self._filename,
            "error": self._error,
        }

    def _download_worker(self, url: str, filename: str, expected_sha256: str) -> None:
        dl_dir = self._target_dir()
        part_path = dl_dir / (filename + ".part")
        final_path = dl_dir / filename
        try:
            dl_dir.mkdir(parents=True, exist_ok=True)
            req = urllib.request.Request(
                url,
                headers={"User-Agent": f"StationZhora/{ZC.APP_VERSION_LABEL}"},
            )
            try:
                resp = urllib.request.urlopen(req, timeout=20.0)
            except Exception:
                if urllib.parse.urlparse(url).hostname in ("127.0.0.1", "localhost"):
                    raise
                resp = ZAPPVPN.open_url(url, timeout=20.0, prefer_proxy=True)

            with resp:
                try:
                    total = int(resp.headers.get("Content-Length") or 0)
                except (TypeError, ValueError):
                    total = 0
                with self._lock:
                    self._total = max(0, total)
                hasher = hashlib.sha256()
                written = 0
                with part_path.open("wb") as fh:
                    while True:
                        chunk = resp.read(256 * 1024)
                        if not chunk:
                            break
                        fh.write(chunk)
                        hasher.update(chunk)
                        written += len(chunk)
                        with self._lock:
                            self._downloaded = written

            if expected_sha256 and hasher.hexdigest().lower() != expected_sha256:
                try:
                    part_path.unlink(missing_ok=True)
                except OSError:
                    pass
                with self._lock:
                    self._state = "error"
                    self._error = "Контрольная сумма файла не совпала. Попробуй скачать снова."
                return

            os.replace(part_path, final_path)
            with self._lock:
                self._state = "ready"
                self._downloaded = written
                if self._total == 0:
                    self._total = written
                self._file_path = str(final_path)
        except Exception as exc:
            try:
                part_path.unlink(missing_ok=True)
            except OSError:
                pass
            with self._lock:
                self._state = "error"
                self._error = f"Не удалось скачать обновление: {ZC.redact_secrets(str(exc))[:200]}"


UPDATE_MGR = UpdateDownloadManager()


def compute_setup_progress(cfg: dict, services: dict) -> dict:
    llm_ok = bool(((cfg.get("llm") or {}).get("api_key") or "").strip())
    proxy_ok = services.get("llm_proxy", {}).get("status") == "running"
    station_ok = bool(((cfg.get("station") or {}).get("ip") or "").strip())
    spotify_ok = bool((cfg.get("spotify") or {}).get("enabled") and (cfg.get("spotify") or {}).get("client_id"))
    tg_ok = bool((cfg.get("telegram_bot") or {}).get("enabled") and (cfg.get("telegram_bot") or {}).get("bot_token"))
    cal_ok = bool((cfg.get("calendar") or {}).get("enabled") and ZC.get_calendar_feeds(cfg))
    steps = [
        {"id": "llm", "label": "Ключ нейросети (Gemini / LLM)", "done": llm_ok, "required": True},
        {"id": "proxy", "label": "Локальный движок запущен", "done": proxy_ok, "required": True},
        {"id": "station", "label": "Яндекс Станция указана", "done": station_ok, "required": False},
        {"id": "spotify", "label": "Spotify подключён", "done": spotify_ok, "required": False},
        {"id": "telegram", "label": "Telegram-бот подключён", "done": tg_ok, "required": False},
        {"id": "calendar", "label": "Календарь подключён", "done": cal_ok, "required": False},
    ]
    required_done = sum(1 for s in steps if s["required"] and s["done"])
    required_total = sum(1 for s in steps if s["required"])
    total_done = sum(1 for s in steps if s["done"])
    return {
        "steps": steps,
        "required_done": required_done,
        "required_total": required_total,
        "done": total_done,
        "total": len(steps),
        "percent": round((total_done / len(steps)) * 100),
    }


def _load_notes() -> list[dict]:
    if not JT.NOTES_FILE.exists():
        return []
    try:
        data = json.loads(JT.NOTES_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _load_reminders() -> list[dict]:
    if not JT.REMINDERS_FILE.exists():
        return []
    try:
        data = json.loads(JT.REMINDERS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


_CITY_ALIASES: dict[str, str] = {
    "мск": "Москва",
    "спб": "Санкт-Петербург",
    "питер": "Санкт-Петербург",
    "екб": "Екатеринбург",
    "нск": "Новосибирск",
    "нн": "Нижний Новгород",
    "рнд": "Ростов-на-Дону",
    "крд": "Краснодар",
    "кзн": "Казань",
}

_BUILTIN_CITIES: list[dict] = [
    {"name": "Москва", "admin1": "Москва", "country": "Россия", "country_code": "RU", "timezone": "Europe/Moscow", "lat": 55.7558, "lon": 37.6173},
    {"name": "Санкт-Петербург", "admin1": "Санкт-Петербург", "country": "Россия", "country_code": "RU", "timezone": "Europe/Moscow", "lat": 59.9343, "lon": 30.3351},
    {"name": "Калининград", "admin1": "Калининградская область", "country": "Россия", "country_code": "RU", "timezone": "Europe/Kaliningrad", "lat": 54.7104, "lon": 20.4522},
    {"name": "Казань", "admin1": "Татарстан", "country": "Россия", "country_code": "RU", "timezone": "Europe/Moscow", "lat": 55.7961, "lon": 49.1064},
    {"name": "Нижний Новгород", "admin1": "Нижегородская область", "country": "Россия", "country_code": "RU", "timezone": "Europe/Moscow", "lat": 56.2965, "lon": 43.9361},
    {"name": "Краснодар", "admin1": "Краснодарский край", "country": "Россия", "country_code": "RU", "timezone": "Europe/Moscow", "lat": 45.0355, "lon": 38.9753},
    {"name": "Ростов-на-Дону", "admin1": "Ростовская область", "country": "Россия", "country_code": "RU", "timezone": "Europe/Moscow", "lat": 47.2357, "lon": 39.7015},
    {"name": "Сочи", "admin1": "Краснодарский край", "country": "Россия", "country_code": "RU", "timezone": "Europe/Moscow", "lat": 43.5855, "lon": 39.7231},
    {"name": "Воронеж", "admin1": "Воронежская область", "country": "Россия", "country_code": "RU", "timezone": "Europe/Moscow", "lat": 51.6608, "lon": 39.2003},
    {"name": "Волгоград", "admin1": "Волгоградская область", "country": "Россия", "country_code": "RU", "timezone": "Europe/Volgograd", "lat": 48.7080, "lon": 44.5133},
    {"name": "Самара", "admin1": "Самарская область", "country": "Россия", "country_code": "RU", "timezone": "Europe/Samara", "lat": 53.1959, "lon": 50.1002},
    {"name": "Ижевск", "admin1": "Удмуртия", "country": "Россия", "country_code": "RU", "timezone": "Europe/Samara", "lat": 56.8527, "lon": 53.2115},
    {"name": "Саратов", "admin1": "Саратовская область", "country": "Россия", "country_code": "RU", "timezone": "Europe/Saratov", "lat": 51.5336, "lon": 46.0343},
    {"name": "Астрахань", "admin1": "Астраханская область", "country": "Россия", "country_code": "RU", "timezone": "Europe/Astrakhan", "lat": 46.3497, "lon": 48.0408},
    {"name": "Екатеринбург", "admin1": "Свердловская область", "country": "Россия", "country_code": "RU", "timezone": "Asia/Yekaterinburg", "lat": 56.8389, "lon": 60.6057},
    {"name": "Уфа", "admin1": "Башкортостан", "country": "Россия", "country_code": "RU", "timezone": "Asia/Yekaterinburg", "lat": 54.7388, "lon": 55.9721},
    {"name": "Челябинск", "admin1": "Челябинская область", "country": "Россия", "country_code": "RU", "timezone": "Asia/Yekaterinburg", "lat": 55.1644, "lon": 61.4368},
    {"name": "Пермь", "admin1": "Пермский край", "country": "Россия", "country_code": "RU", "timezone": "Asia/Yekaterinburg", "lat": 58.0105, "lon": 56.2502},
    {"name": "Тюмень", "admin1": "Тюменская область", "country": "Россия", "country_code": "RU", "timezone": "Asia/Yekaterinburg", "lat": 57.1522, "lon": 65.5272},
    {"name": "Омск", "admin1": "Омская область", "country": "Россия", "country_code": "RU", "timezone": "Asia/Omsk", "lat": 54.9885, "lon": 73.3242},
    {"name": "Новосибирск", "admin1": "Новосибирская область", "country": "Россия", "country_code": "RU", "timezone": "Asia/Novosibirsk", "lat": 55.0084, "lon": 82.9357},
    {"name": "Томск", "admin1": "Томская область", "country": "Россия", "country_code": "RU", "timezone": "Asia/Tomsk", "lat": 56.4977, "lon": 84.9744},
    {"name": "Барнаул", "admin1": "Алтайский край", "country": "Россия", "country_code": "RU", "timezone": "Asia/Barnaul", "lat": 53.3548, "lon": 83.7698},
    {"name": "Красноярск", "admin1": "Красноярский край", "country": "Россия", "country_code": "RU", "timezone": "Asia/Krasnoyarsk", "lat": 56.0153, "lon": 92.8932},
    {"name": "Кемерово", "admin1": "Кемеровская область", "country": "Россия", "country_code": "RU", "timezone": "Asia/Novokuznetsk", "lat": 55.3547, "lon": 86.0873},
    {"name": "Иркутск", "admin1": "Иркутская область", "country": "Россия", "country_code": "RU", "timezone": "Asia/Irkutsk", "lat": 52.2870, "lon": 104.3050},
    {"name": "Улан-Удэ", "admin1": "Бурятия", "country": "Россия", "country_code": "RU", "timezone": "Asia/Irkutsk", "lat": 51.8335, "lon": 107.5841},
    {"name": "Якутск", "admin1": "Саха (Якутия)", "country": "Россия", "country_code": "RU", "timezone": "Asia/Yakutsk", "lat": 62.0397, "lon": 129.7422},
    {"name": "Чита", "admin1": "Забайкальский край", "country": "Россия", "country_code": "RU", "timezone": "Asia/Chita", "lat": 52.0515, "lon": 113.4712},
    {"name": "Владивосток", "admin1": "Приморский край", "country": "Россия", "country_code": "RU", "timezone": "Asia/Vladivostok", "lat": 43.1155, "lon": 131.8855},
    {"name": "Хабаровск", "admin1": "Хабаровский край", "country": "Россия", "country_code": "RU", "timezone": "Asia/Vladivostok", "lat": 48.4827, "lon": 135.0838},
    {"name": "Магадан", "admin1": "Магаданская область", "country": "Россия", "country_code": "RU", "timezone": "Asia/Magadan", "lat": 59.5612, "lon": 150.8301},
    {"name": "Южно-Сахалинск", "admin1": "Сахалинская область", "country": "Россия", "country_code": "RU", "timezone": "Asia/Sakhalin", "lat": 46.9591, "lon": 142.7380},
    {"name": "Петропавловск-Камчатский", "admin1": "Камчатский край", "country": "Россия", "country_code": "RU", "timezone": "Asia/Kamchatka", "lat": 53.0245, "lon": 158.6435},
    {"name": "Минск", "admin1": "Минск", "country": "Беларусь", "country_code": "BY", "timezone": "Europe/Minsk", "lat": 53.9006, "lon": 27.5590},
    {"name": "Алматы", "admin1": "Алматы", "country": "Казахстан", "country_code": "KZ", "timezone": "Asia/Almaty", "lat": 43.2220, "lon": 76.8512},
    {"name": "Астана", "admin1": "Астана", "country": "Казахстан", "country_code": "KZ", "timezone": "Asia/Almaty", "lat": 51.1694, "lon": 71.4491},
    {"name": "Ташкент", "admin1": "Ташкент", "country": "Узбекистан", "country_code": "UZ", "timezone": "Asia/Tashkent", "lat": 41.2995, "lon": 69.2401},
    {"name": "Бишкек", "admin1": "Бишкек", "country": "Кыргызстан", "country_code": "KG", "timezone": "Asia/Bishkek", "lat": 42.8746, "lon": 74.5698},
    {"name": "Тбилиси", "admin1": "Тбилиси", "country": "Грузия", "country_code": "GE", "timezone": "Asia/Tbilisi", "lat": 41.7151, "lon": 44.8271},
    {"name": "Ереван", "admin1": "Ереван", "country": "Армения", "country_code": "AM", "timezone": "Asia/Yerevan", "lat": 40.1792, "lon": 44.4991},
    {"name": "Баку", "admin1": "Баку", "country": "Азербайджан", "country_code": "AZ", "timezone": "Asia/Baku", "lat": 40.4093, "lon": 49.8671},
    {"name": "Киев", "admin1": "Киев", "country": "Украина", "country_code": "UA", "timezone": "Europe/Kyiv", "lat": 50.4501, "lon": 30.5234},
    {"name": "Кишинёв", "admin1": "Кишинёв", "country": "Молдова", "country_code": "MD", "timezone": "Europe/Chisinau", "lat": 47.0105, "lon": 28.8638},
    {"name": "Стамбул", "admin1": "Стамбул", "country": "Турция", "country_code": "TR", "timezone": "Europe/Istanbul", "lat": 41.0082, "lon": 28.9784},
    {"name": "Дубай", "admin1": "Дубай", "country": "ОАЭ", "country_code": "AE", "timezone": "Asia/Dubai", "lat": 25.2048, "lon": 55.2708},
    {"name": "Берлин", "admin1": "Берлин", "country": "Германия", "country_code": "DE", "timezone": "Europe/Berlin", "lat": 52.5200, "lon": 13.4050},
    {"name": "Варшава", "admin1": "Мазовецкое воеводство", "country": "Польша", "country_code": "PL", "timezone": "Europe/Warsaw", "lat": 52.2297, "lon": 21.0122},
    {"name": "Прага", "admin1": "Прага", "country": "Чехия", "country_code": "CZ", "timezone": "Europe/Prague", "lat": 50.0755, "lon": 14.4378},
    {"name": "Белград", "admin1": "Белград", "country": "Сербия", "country_code": "RS", "timezone": "Europe/Belgrade", "lat": 44.7866, "lon": 20.4489},
    {"name": "Лондон", "admin1": "Англия", "country": "Великобритания", "country_code": "GB", "timezone": "Europe/London", "lat": 51.5074, "lon": -0.1278},
    {"name": "Париж", "admin1": "Иль-де-Франс", "country": "Франция", "country_code": "FR", "timezone": "Europe/Paris", "lat": 48.8566, "lon": 2.3522},
    {"name": "Лимасол", "admin1": "Лимасол", "country": "Кипр", "country_code": "CY", "timezone": "Asia/Nicosia", "lat": 34.7071, "lon": 33.0226},
    {"name": "Тель-Авив", "admin1": "Тель-Авив", "country": "Израиль", "country_code": "IL", "timezone": "Asia/Jerusalem", "lat": 32.0853, "lon": 34.7818},
    {"name": "Бангкок", "admin1": "Бангкок", "country": "Таиланд", "country_code": "TH", "timezone": "Asia/Bangkok", "lat": 13.7563, "lon": 100.5018},
    {"name": "Денпасар", "admin1": "Бали", "country": "Индонезия", "country_code": "ID", "timezone": "Asia/Makassar", "lat": -8.6705, "lon": 115.2126},
    {"name": "Токио", "admin1": "Токио", "country": "Япония", "country_code": "JP", "timezone": "Asia/Tokyo", "lat": 35.6762, "lon": 139.6503},
    {"name": "Нью-Йорк", "admin1": "Нью-Йорк", "country": "США", "country_code": "US", "timezone": "America/New_York", "lat": 40.7128, "lon": -74.0060},
    {"name": "Лос-Анджелес", "admin1": "Калифорния", "country": "США", "country_code": "US", "timezone": "America/Los_Angeles", "lat": 34.0522, "lon": -118.2437},
    {"name": "Буэнос-Айрес", "admin1": "Буэнос-Айрес", "country": "Аргентина", "country_code": "AR", "timezone": "America/Argentina/Buenos_Aires", "lat": -34.6037, "lon": -58.3816},
]


def search_cities(query: str) -> dict:
    """Resolve a city query via Open-Meteo geocoding with offline fallback."""
    q = str(query or "").strip()
    if len(q) < 2:
        return {"ok": True, "results": [], "offline": False}
    q_norm = _CITY_ALIASES.get(q.lower(), q)
    url = (
        "https://geocoding-api.open-meteo.com/v1/search?name="
        + urllib.parse.quote(q_norm)
        + "&count=7&language=ru&format=json"
    )
    req = urllib.request.Request(url, headers={"User-Agent": "StationZhora/1.0"})
    try:
        with ZAPPVPN.open_url(req, timeout=4.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception:
        ql = q_norm.lower()
        prefix_matches: list[dict] = []
        sub_matches: list[dict] = []
        for c in _BUILTIN_CITIES:
            nm = c["name"].lower()
            if nm.startswith(ql):
                prefix_matches.append(dict(c))
            elif ql in nm:
                sub_matches.append(dict(c))
        return {
            "ok": True,
            "results": (prefix_matches + sub_matches)[:7],
            "source": "offline",
            "offline": True,
        }

    items: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    for raw in (data.get("results") or []):
        name = str(raw.get("name") or "").strip()
        tz = str(raw.get("timezone") or "").strip()
        if not name or not tz:
            continue
        admin1 = str(raw.get("admin1") or "").strip()
        country = str(raw.get("country") or "").strip()
        cc = str(raw.get("country_code") or "").strip().upper()
        key = (name.lower(), admin1.lower(), cc.lower())
        if key in seen:
            continue
        seen.add(key)
        items.append({
            "name": name,
            "admin1": admin1,
            "country": country,
            "country_code": cc,
            "timezone": tz,
            "lat": raw.get("latitude"),
            "lon": raw.get("longitude"),
        })
        if len(items) >= 7:
            break
    return {"ok": True, "results": items, "source": "open-meteo", "offline": False}


def verify_and_save_yandex_music_auth(oauth_token: str, session_cookie: str = "") -> dict:
    """Verify Yandex OAuth token via Yandex Music + Quasar device_list and persist config."""
    token = str(oauth_token or "").strip()
    cookie = str(session_cookie or "").strip()
    if not token:
        return {"ok": False, "error": "Не получен токен входа Яндекса."}

    account_name = ""
    user_id = ""
    has_plus = False
    try:
        req = urllib.request.Request(
            "https://api.music.yandex.net/account/status",
            headers={
                "Authorization": f"OAuth {token}",
                "X-Yandex-Music-Client": "YandexMusicAndroid/24023621",
                "User-Agent": "StationZhora/1.0",
            },
        )
        with urllib.request.urlopen(req, timeout=6.0) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        res_obj = payload.get("result") or {}
        acc = res_obj.get("account") or {}
        if acc.get("uid") is not None:
            user_id = str(acc.get("uid")).strip()
        account_name = str(acc.get("displayName") or acc.get("fullName") or acc.get("login") or "").strip()
        plus_obj = res_obj.get("plus") or {}
        has_plus = bool(plus_obj.get("hasPlus"))
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            return {"ok": False, "error": "Токен Яндекса отклонён — попробуй войти ещё раз."}
        return {"ok": False, "error": f"Не удалось проверить Яндекс Музыку (HTTP {e.code})."}
    except Exception as e:
        return {"ok": False, "error": f"Нет связи с Яндекс Музыкой: {ZC.redact_secrets(str(e))}"}

    device_id = ""
    device_platform = ""
    device_name = ""
    cfg = ZC.load_config()
    want_plat = str(((cfg.get("station") or {}).get("platform")) or "").strip().lower()

    def _fetch_devices(use_cookie: bool) -> list[dict]:
        hdrs = {"User-Agent": "StationZhora/1.0"}
        if use_cookie:
            hdrs["Cookie"] = cookie
        else:
            hdrs["Authorization"] = f"OAuth {token}"
        r = urllib.request.Request("https://quasar.yandex.net/glagol/device_list", headers=hdrs)
        with urllib.request.urlopen(r, timeout=6.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return [d for d in (data.get("devices") or []) if isinstance(d, dict)]

    devices: list[dict] = []
    try:
        devices = _fetch_devices(False)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403) and cookie:
            try:
                devices = _fetch_devices(True)
            except Exception:
                devices = []
    except Exception:
        devices = []

    if devices:
        pick = None
        if want_plat:
            for d in devices:
                if str(d.get("platform") or "").strip().lower() == want_plat:
                    pick = d
                    break
        if pick is None:
            for d in devices:
                if d.get("glagol") or d.get("id"):
                    pick = d
                    break
        if pick is not None:
            device_id = str(pick.get("id") or "").strip()
            device_platform = str(pick.get("platform") or "").strip()
            device_name = str(pick.get("name") or "").strip()

    patch = {
        "yandex_music": {
            "enabled": True,
            "oauth_token": token,
            "session_cookie": cookie,
            "user_id": user_id,
            "account_name": account_name or "Яндекс",
            "device_id": device_id,
            "device_platform": device_platform,
        },
        "spotify": {
            "enabled": False,
        },
    }
    ZC.update_config(patch)
    return {
        "ok": True,
        "account_name": account_name or "Яндекс",
        "user_id": user_id,
        "has_plus": has_plus,
        "device_id": device_id,
        "device_platform": device_platform,
        "device_name": device_name,
    }


def dispatch_pc_bridge_action(action: str, args: dict | None = None) -> dict:
    """Execute a PC-control command forwarded from an autonomous speaker over LAN."""
    act = str(action or "").strip().lower()
    a = args if isinstance(args, dict) else {}
    if act == "open_site":
        return JT.mac_open_site(str(a.get("site") or ""), str(a.get("query") or ""), str(a.get("section") or ""))
    if act == "open_app":
        return JT.mac_open_app(str(a.get("app_name") or ""))
    if act == "volume":
        lvl = a.get("level")
        level_int = int(lvl) if isinstance(lvl, (int, float)) else None
        return JT.mac_volume(str(a.get("action") or "get"), level_int)
    if act == "status":
        return JT.mac_status()
    if act == "power":
        return JT.mac_power(str(a.get("action") or ""))
    return {"ok": False, "error": f"Неизвестная команда ПК: {act}"}


class PCBridgeManager:
    """Authenticated local LAN HTTP endpoint allowing a standalone speaker to control this PC when online."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._server: ThreadingControlServer | None = None
        self._thread: threading.Thread | None = None
        self._port: int = 0
        self._token: str = ""

    def _make_handler(self, expected_token: str):
        class PCBridgeHandler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):
                pass

            def _send(self, status: int, payload: dict):
                raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(raw)

            def _authorized(self) -> bool:
                if not expected_token:
                    return False
                auth = (self.headers.get("Authorization") or "").strip()
                if not auth.lower().startswith("bearer "):
                    return False
                got = auth[7:].strip()
                return hmac.compare_digest(got, expected_token)

            def do_GET(self):
                if not self._authorized():
                    self._send(401, {"ok": False, "error": "Unauthorized"})
                    return
                if self.path == "/pc/health":
                    self._send(200, {"ok": True, "platform": platform.system()})
                    return
                self._send(404, {"ok": False, "error": "Not found"})

            def do_POST(self):
                if not self._authorized():
                    self._send(401, {"ok": False, "error": "Unauthorized"})
                    return
                if self.path != "/pc/exec":
                    self._send(404, {"ok": False, "error": "Not found"})
                    return
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                    raw = self.rfile.read(min(max(length, 0), 65536)) if length > 0 else b"{}"
                    body = json.loads(raw.decode("utf-8")) if raw else {}
                    res = dispatch_pc_bridge_action(str(body.get("action") or ""), body.get("args"))
                    if not isinstance(res, dict):
                        res = {"ok": True, "result": res}
                    elif "ok" not in res:
                        res["ok"] = "error" not in res
                    self._send(200, res)
                except Exception as exc:
                    self._send(500, {"ok": False, "error": ZC.redact_secrets(str(exc))})

        return PCBridgeHandler

    def sync(self, cfg: dict) -> bool:
        pc_cfg = (cfg or {}).get("pc_control") or {}
        enabled = bool(pc_cfg.get("enabled", False))
        if not enabled:
            self.stop()
            return False
        raw_port = pc_cfg.get("bridge_port")
        port = 18791 if raw_port is None or raw_port == "" else int(raw_port)
        tok = str(pc_cfg.get("bridge_token") or "").strip()
        if not tok:
            tok = ZC.ensure_pc_bridge_token(cfg)
        with self._lock:
            if self._server is not None and self._port == port and self._token == tok:
                return True
        self.stop()
        try:
            srv = ThreadingControlServer(("0.0.0.0", port), self._make_handler(tok))
        except OSError as exc:
            LOG_BUFFER.append(f"[pc-bridge] port {port} unavailable: {exc}")
            return False
        actual_port = int(srv.server_address[1])
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        with self._lock:
            self._server = srv
            self._thread = th
            self._port = actual_port
            self._token = tok
        LOG_BUFFER.append(f"[pc-bridge] listening on 0.0.0.0:{actual_port}")
        return True

    def stop(self) -> None:
        with self._lock:
            srv = self._server
            self._server = None
            self._thread = None
            self._port = 0
            self._token = ""
        if srv is not None:
            try:
                srv.shutdown()
            except Exception:
                pass
            try:
                srv.server_close()
            except Exception:
                pass


PC_BRIDGE = PCBridgeManager()


# ---------------- Control HTTP Server ----------------

class ThreadingControlServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _is_client_disconnect_error(exc: BaseException) -> bool:
    if isinstance(exc, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)):
        return True
    if isinstance(exc, OSError):
        if getattr(exc, "winerror", None) in (10053, 10054):
            return True
        if exc.errno in (errno.EPIPE, errno.ECONNRESET, errno.ECONNABORTED):
            return True
    return False


def make_handler(manager: ServiceManager, control_token: str):
    class ControlHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            pass

        def _send(self, status: int, payload: dict):
            if not getattr(self, "_body_consumed", False):
                self._body_consumed = True
                try:
                    rem = int(self.headers.get("Content-Length", "0") or "0")
                    if 0 < rem <= 1024 * 1024:
                        self.rfile.read(rem)
                except Exception:
                    pass
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(raw)
            except OSError as exc:
                if _is_client_disconnect_error(exc):
                    self.close_connection = True
                    return
                raise

        def _authorized(self) -> bool:
            if not control_token:
                return True
            return self.headers.get("X-Zhora-Token", "") == control_token

        def _read_json(self) -> dict:
            self._body_consumed = True
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length <= 0:
                return {}
            raw = self.rfile.read(length).decode("utf-8")
            data = json.loads(raw or "{}")
            return data if isinstance(data, dict) else {}

        def _route(self, method: str):
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)

            if path == "/api/health" and method == "GET":
                self._send(200, {
                    "ok": True,
                    "app": ZC.APP_NAME,
                    "version": ZC.APP_VERSION,
                    "version_code": ZC.APP_VERSION_CODE,
                    "version_label": ZC.APP_VERSION_LABEL,
                    "channel": ZC.APP_CHANNEL,
                })
                return

            if not self._authorized():
                self._send(401, {"ok": False, "error": "Unauthorized"})
                return

            try:
                if path == "/api/geo/search" and method == "GET":
                    q = (qs.get("q") or [""])[0].strip()
                    self._send(200, search_cities(q))
                    return

                if path == "/api/app-vpn/status" and method == "GET":
                    self._send(200, {"ok": True, **ZAPPVPN.APP_VPN.status()})
                    return

                if path == "/api/donate/links" and method == "GET":
                    force = (qs.get("refresh") or ["0"])[0] in ("1", "true", "yes")
                    self._send(200, get_donate_links(force_refresh=force))
                    return

                if path == "/api/updates/check" and method == "GET":
                    force = (qs.get("force") or ["0"])[0] in ("1", "true", "yes")
                    self._send(200, check_for_updates(force_refresh=force))
                    return

                if path == "/api/updates/download" and method == "POST":
                    body = self._read_json()
                    url = str(body.get("url") or "").strip()
                    fname = str(body.get("filename") or "").strip()
                    sha = str(body.get("sha256") or "").strip()
                    if not url:
                        chk = check_for_updates(force_refresh=False)
                        dl = chk.get("download") if isinstance(chk.get("download"), dict) else {}
                        url = str(dl.get("url") or "").strip()
                        fname = fname or str(dl.get("filename") or "").strip()
                        sha = sha or str(dl.get("sha256") or "").strip()
                    res = UPDATE_MGR.start(url, filename=fname, expected_sha256=sha)
                    self._send(200 if res.get("ok") else 400, res)
                    return

                if path == "/api/updates/download-status" and method == "GET":
                    self._send(200, {"ok": True, **UPDATE_MGR.status()})
                    return

                if path == "/api/status" and method == "GET":
                    cfg = ZC.load_config()
                    services = manager.status_snapshot()
                    st = cfg.get("station") or {}
                    llm_err = (services.get("llm_proxy") or {}).get("error") or ""
                    vpn_err = (services.get("vpn_proxy") or {}).get("error") or ""
                    ports_conflict = any("уже занят" in e for e in (llm_err, vpn_err))
                    self._send(200, {
                        "ok": True,
                        "version": ZC.APP_VERSION,
                        "version_code": ZC.APP_VERSION_CODE,
                        "version_label": ZC.APP_VERSION_LABEL,
                        "channel": ZC.APP_CHANNEL,
                        "platform": platform.system(),
                        "platform_release": platform.release(),
                        "data_dir": str(ZC.get_data_dir()),
                        "lan_ip": ZC.detect_lan_ip(st.get("ip", "")),
                        "services": services,
                        "app_vpn": ZAPPVPN.APP_VPN.status(),
                        "engine_error": llm_err,
                        "ports_conflict": ports_conflict,
                        "setup_progress": compute_setup_progress(cfg, services),
                        "spotify_issue": JT.get_spotify_issue(),
                        "notes_count": len(_load_notes()),
                        "reminders_count": sum(1 for r in _load_reminders() if not r.get("fired")),
                        "donate_url": ZC.resolve_donate_url(cfg),
                    })
                    return

                if path == "/api/services/fix-ports" and method == "POST":
                    cfg = ZC.load_config()
                    used: set[int] = set()
                    cur_proxy = int(((cfg.get("station") or {}).get("proxy_port")) or 8787)
                    new_proxy = _pick_free_port(cur_proxy, (8787, 18787, 28787), used)
                    used.add(new_proxy)
                    cur_http = int(((cfg.get("vpn_proxy") or {}).get("http_port")) or 8788)
                    new_http = _pick_free_port(cur_http, (8788, 18788, 28788), used)
                    used.add(new_http)
                    cur_socks = int(((cfg.get("vpn_proxy") or {}).get("socks_port")) or 8789)
                    new_socks = _pick_free_port(cur_socks, (8789, 18789, 28789), used)

                    changed = {}
                    if new_proxy != cur_proxy:
                        cfg["station"]["proxy_port"] = new_proxy
                        changed["proxy_port"] = new_proxy
                    if new_http != cur_http:
                        cfg["vpn_proxy"]["http_port"] = new_http
                        changed["http_port"] = new_http
                    if new_socks != cur_socks:
                        cfg["vpn_proxy"]["socks_port"] = new_socks
                        changed["socks_port"] = new_socks

                    saved = ZC.save_config(cfg)
                    manager.restart("llm_proxy", saved)
                    if (saved.get("vpn_proxy") or {}).get("enabled", True):
                        manager.restart("vpn_proxy", saved)
                    LOG_BUFFER.append(f"[daemon] ports adjusted: {changed or 'already free'}")
                    self._send(200, {
                        "ok": True,
                        "config": saved,
                        "services": manager.status_snapshot(),
                        "changed": changed,
                    })
                    return

                if path == "/api/config" and method == "GET":
                    self._send(200, {"ok": True, "config": ZC.load_config()})
                    return

                if path == "/api/config" and method == "POST":
                    body = self._read_json()
                    incoming = body.get("config") if isinstance(body.get("config"), dict) else body
                    saved = ZC.save_config(incoming)
                    # Refresh module-level TZ / STATION_IP cache
                    JT.STATION_IP = str(((saved.get("station") or {}).get("ip")) or "").strip()
                    JT.TZ = ZC.get_tz(saved)
                    manager.sync_all(saved, restart_running=bool(body.get("restart", False)))
                    PC_BRIDGE.sync(saved)
                    ZAPPVPN.APP_VPN.sync(saved)
                    LOG_BUFFER.append("[daemon] configuration saved")
                    self._send(200, {"ok": True, "config": saved, "services": manager.status_snapshot()})
                    return

                m_svc = re.fullmatch(r"/api/services/([a-z_]+)/(start|stop|restart)", path)
                if m_svc and method == "POST":
                    name, action = m_svc.group(1), m_svc.group(2)
                    if action == "start":
                        manager.start(name)
                    elif action == "stop":
                        manager.stop(name)
                    else:
                        manager.restart(name)
                    self._send(200, {"ok": True, "services": manager.status_snapshot()})
                    return

                if path == "/api/logs" and method == "GET":
                    limit = int((qs.get("limit") or ["200"])[0])
                    self._send(200, {"ok": True, "logs": LOG_BUFFER.get(limit)})
                    return

                if path == "/api/logs/clear" and method == "POST":
                    LOG_BUFFER.clear()
                    self._send(200, {"ok": True})
                    return

                if path == "/api/diagnostics/preview" and method == "GET":
                    trigger = (qs.get("trigger") or ["manual"])[0].strip()
                    inc_station = (qs.get("station_diag") or ["0"])[0].strip() not in ("0", "false", "no")
                    inc_conv = (qs.get("include_conversations") or ["0"])[0].strip() in ("1", "true", "yes")
                    cfg = ZC.load_config()
                    bundle = ZDIAG.build_diagnostic_bundle(
                        cfg,
                        trigger=trigger,
                        stand_status=ROOT_STAND.status(),
                        provision_status=PROVISION_MGR.status(),
                        inspect_info=LAST_INSPECT_INFO,
                        recent_logs=LOG_BUFFER.get(200),
                        app_version=ZC.APP_VERSION,
                        app_version_code=ZC.APP_VERSION_CODE,
                        app_channel=ZC.APP_CHANNEL,
                        include_station_diag=inc_station,
                        include_conversations=inc_conv,
                    )
                    self._send(200, {"ok": True, "bundle": bundle, "endpoint": ZDIAG.get_report_url()})
                    return

                if path == "/api/diagnostics/submit" and method == "POST":
                    body = self._read_json()
                    trigger = str(body.get("trigger") or "manual").strip()
                    user_note = str(body.get("user_note") or "").strip()
                    inc_station = bool(body.get("include_station_diag", True))
                    inc_conv = bool(body.get("include_conversations", False))
                    cfg = ZC.load_config()
                    bundle = ZDIAG.build_diagnostic_bundle(
                        cfg,
                        trigger=trigger,
                        stand_status=ROOT_STAND.status(),
                        provision_status=PROVISION_MGR.status(),
                        inspect_info=LAST_INSPECT_INFO,
                        recent_logs=LOG_BUFFER.get(200),
                        app_version=ZC.APP_VERSION,
                        app_version_code=ZC.APP_VERSION_CODE,
                        app_channel=ZC.APP_CHANNEL,
                        include_station_diag=inc_station,
                        include_conversations=inc_conv,
                    )
                    res = ZDIAG.submit_diagnostic_report(bundle, user_note=user_note, cfg=cfg)
                    self._send(200 if res.get("ok") else 400, res)
                    return

                if path.startswith("/api/test/") and method == "POST":
                    target = path.removeprefix("/api/test/")
                    params = self._read_json()
                    handlers = {
                        "llm": test_llm,
                        "station": test_station,
                        "spotify": test_spotify,
                        "telegram": test_telegram,
                        "calendar": test_calendar,
                        "tracker": test_tracker,
                        "gitlab": test_gitlab,
                    }
                    fn = handlers.get(target)
                    if not fn:
                        self._send(404, {"ok": False, "error": f"Unknown test: {target}"})
                        return
                    self._send(200, fn(params))
                    return

                if path == "/api/chat/test" and method == "POST":
                    body = self._read_json()
                    message = str(body.get("message") or "").strip()
                    history = body.get("history") if isinstance(body.get("history"), list) else []
                    if not message:
                        self._send(400, {"ok": False, "error": "Пустое сообщение"})
                        return
                    cfg = ZC.load_config()
                    port = int(((cfg.get("station") or {}).get("proxy_port")) or 8787)
                    key = str(((cfg.get("llm") or {}).get("api_key")) or "").strip()
                    if not key:
                        self._send(200, {"ok": False, "error": "Сначала укажи ключ Gemini API (Мастер настройки → Шаг 2 или Токены и настройки → Нейросеть)."})
                        return
                    if manager.status_snapshot().get("llm_proxy", {}).get("status") != "running":
                        self._send(200, {"ok": False, "error": "Локальный движок не запущен. Открой Дашборд — возможно, порт занят другой программой."})
                        return
                    msgs = [
                        {"role": m["role"], "content": m["content"]}
                        for m in history[-8:]
                        if isinstance(m, dict) and m.get("role") in ("user", "assistant") and m.get("content")
                    ]
                    msgs.append({"role": "user", "content": message})
                    t0 = time.monotonic()
                    hdrs = {"Content-Type": "application/json", "X-Jarvis-Source": "local", "Authorization": f"Bearer {key}"}
                    try:
                        st, resp = _http_json(
                            f"http://127.0.0.1:{port}/v1/chat/completions",
                            data={"messages": msgs, "stream": False},
                            headers=hdrs,
                            timeout=65.0,
                        )
                    except Exception as exc:
                        self._send(200, {"ok": False, "error": f"Не удалось связаться с локальным движком ({type(exc).__name__})."})
                        return
                    ms = int((time.monotonic() - t0) * 1000)
                    if st == 200 and isinstance(resp, dict):
                        content = (((resp.get("choices") or [{}])[0]).get("message") or {}).get("content") or ""
                        clean = re.sub(r"<speaker[^>]*>", "", content).strip()
                        self._send(200, {"ok": True, "reply": clean, "latency_ms": ms})
                    else:
                        self._send(200, {"ok": False, "status": st, "error": ZC.redact_secrets(str(resp)[:260]), "latency_ms": ms})
                    return

                if path == "/api/station/quasar-config" and method == "GET":
                    qb = ZC.generate_quasar_bridge_config()
                    self._send(200, {"ok": True, "config": qb, "json": json.dumps(qb, ensure_ascii=False, indent=2)})
                    return

                if path == "/api/station/discover" and method in ("GET", "POST"):
                    res = ZDISC.discover_devices()
                    self._send(200, res)
                    return

                if path == "/api/station/generate-ssh-key" and method == "POST":
                    self._send(200, generate_ssh_key())
                    return

                if path == "/api/station/push-quasar-config" and method == "POST":
                    self._send(200, push_quasar_config())
                    return

                if path == "/api/station/sync-standalone-config" and method == "POST":
                    body = self._read_json()
                    cfg = ZC.load_config()
                    if (cfg.get("pc_control") or {}).get("enabled"):
                        ZC.ensure_pc_bridge_token(cfg)
                        cfg = ZC.load_config(force_reload=True)
                        PC_BRIDGE.sync(cfg)
                    ip = str(body.get("ip") or (cfg.get("station") or {}).get("ip") or "").strip()
                    self._send(200, ZPROV.sync_standalone_config_to_station(ip=ip, cfg=cfg))
                    return

                if path == "/api/station/pull-standalone-config" and method == "POST":
                    body = self._read_json()
                    cfg = ZC.load_config()
                    ip = str(body.get("ip") or (cfg.get("station") or {}).get("ip") or "").strip()
                    res = ZPROV.pull_standalone_config_from_station(ip=ip, cfg=cfg)
                    if res.get("ok") and res.get("has_standalone_config"):
                        fresh_cfg = res.get("config") or cfg
                        if res.get("changed"):
                            try:
                                ZAPPVPN.APP_VPN.sync(fresh_cfg)
                            except Exception:
                                pass
                        tz_name = str((fresh_cfg.get("assistant") or {}).get("timezone") or "Europe/Moscow").strip()
                        formatted_rem = _format_active_reminders(res.get("reminders") or [], tz_name)
                        formatted_alarms = _format_alarms(res.get("alarms") or [], tz_name)
                        self._send(200, {
                            "ok": True,
                            "has_standalone_config": True,
                            "connected_via": res.get("connected_via", ""),
                            "ssh_paired": bool(res.get("ssh_paired")),
                            "changed": bool(res.get("changed")),
                            "changed_sections": res.get("changed_sections") or [],
                            "config": fresh_cfg,
                            "reminders": formatted_rem,
                            "alarms": formatted_alarms,
                            "notes": res.get("notes") or [],
                        })
                        return
                    self._send(200, res)
                    return

                if path == "/api/reminders":
                    cfg = ZC.load_config()
                    rem_cfg = cfg.get("reminders") or {}
                    def_lead = int(rem_cfg.get("default_lead_minutes", 30)) if rem_cfg.get("default_lead_minutes") is not None else 30
                    tz_name = str((cfg.get("assistant") or {}).get("timezone") or "Europe/Moscow").strip()
                    if method == "GET":
                        loaded = _reminders_load(cfg)
                        if not loaded.get("ok"):
                            self._send(200, loaded)
                            return
                        self._send(200, {
                            "ok": True,
                            "source": loaded.get("source", "local"),
                            "default_lead_minutes": def_lead,
                            "reminders": _format_active_reminders(loaded.get("reminders") or [], tz_name),
                        })
                        return

                    if method == "POST":
                        body = self._read_json()
                        text = str(body.get("text") or "").strip()
                        raw_at = str(body.get("event_at") or body.get("at") or "").strip()
                        if not text:
                            self._send(400, {"ok": False, "error": "Напиши текст напоминания."})
                            return
                        if not raw_at:
                            self._send(400, {"ok": False, "error": "Выбери дату и время."})
                            return
                        lead_raw = body.get("lead_minutes")
                        lead_val = def_lead if lead_raw is None or lead_raw == "" else max(0, int(lead_raw))
                        times = _compute_reminder_times(raw_at, lead_val, tz_name)
                        if not times.get("ok"):
                            self._send(400, times)
                            return
                        loaded = _reminders_load(cfg)
                        if not loaded.get("ok"):
                            self._send(200, loaded)
                            return
                        items = list(loaded.get("reminders") or [])
                        now_utc = datetime.datetime.now(datetime.timezone.utc)
                        items.append({
                            "id": str(time.time_ns()),
                            "text": text,
                            "event_at": times["event_at"],
                            "remind_at": times["remind_at"],
                            "lead_minutes": times["lead_minutes"],
                            "fired": False,
                            "created_at": now_utc.isoformat().replace("+00:00", "Z"),
                        })
                        saved = _reminders_save(cfg, items)
                        if not saved.get("ok"):
                            self._send(200, saved)
                            return
                        self._send(200, {
                            "ok": True,
                            "source": saved.get("source", "local"),
                            "default_lead_minutes": def_lead,
                            "reminders": _format_active_reminders(items, tz_name),
                        })
                        return

                    if method == "PUT":
                        body = self._read_json()
                        rid = str(body.get("id") or "").strip()
                        if not rid:
                            self._send(400, {"ok": False, "error": "Не указан ID напоминания."})
                            return
                        loaded = _reminders_load(cfg)
                        if not loaded.get("ok"):
                            self._send(200, loaded)
                            return
                        items = list(loaded.get("reminders") or [])
                        idx = next((i for i, it in enumerate(items) if str(it.get("id") or "") == rid), -1)
                        if idx < 0:
                            self._send(404, {"ok": False, "error": "Напоминание не найдено."})
                            return
                        it = dict(items[idx])
                        if "text" in body and str(body.get("text") or "").strip():
                            it["text"] = str(body.get("text")).strip()
                        if "event_at" in body or "at" in body or "lead_minutes" in body:
                            raw_at = str(body.get("event_at") or body.get("at") or it.get("event_at") or it.get("remind_at") or "").strip()
                            lead_raw = body.get("lead_minutes")
                            lead_val = int(it.get("lead_minutes") or 0) if lead_raw is None or lead_raw == "" else max(0, int(lead_raw))
                            times = _compute_reminder_times(raw_at, lead_val, tz_name)
                            if not times.get("ok"):
                                self._send(400, times)
                                return
                            it["event_at"] = times["event_at"]
                            it["remind_at"] = times["remind_at"]
                            it["lead_minutes"] = times["lead_minutes"]
                            it["fired"] = False
                            it.pop("fired_at", None)
                        items[idx] = it
                        saved = _reminders_save(cfg, items)
                        if not saved.get("ok"):
                            self._send(200, saved)
                            return
                        self._send(200, {
                            "ok": True,
                            "source": saved.get("source", "local"),
                            "default_lead_minutes": def_lead,
                            "reminders": _format_active_reminders(items, tz_name),
                        })
                        return

                    if method == "DELETE":
                        body = self._read_json()
                        rid = str(body.get("id") or "").strip()
                        if not rid:
                            self._send(400, {"ok": False, "error": "Не указан ID напоминания."})
                            return
                        loaded = _reminders_load(cfg)
                        if not loaded.get("ok"):
                            self._send(200, loaded)
                            return
                        items = [it for it in (loaded.get("reminders") or []) if str(it.get("id") or "") != rid]
                        saved = _reminders_save(cfg, items)
                        if not saved.get("ok"):
                            self._send(200, saved)
                            return
                        self._send(200, {
                            "ok": True,
                            "source": saved.get("source", "local"),
                            "default_lead_minutes": def_lead,
                            "reminders": _format_active_reminders(items, tz_name),
                        })
                        return

                if path == "/api/alarms":
                    cfg = ZC.load_config()
                    tz_name = str((cfg.get("assistant") or {}).get("timezone") or "Europe/Moscow").strip()
                    st_mode = str((cfg.get("station") or {}).get("mode") or "").strip().lower()
                    if method == "GET":
                        loaded = _alarms_load(cfg)
                        if not loaded.get("ok"):
                            self._send(200, loaded)
                            return
                        ringing = None
                        if st_mode == "standalone":
                            st_res = ZPROV.control_station_alarm("status", cfg=cfg)
                            if st_res.get("ok") and st_res.get("ringing"):
                                ringing = st_res
                        self._send(200, {
                            "ok": True,
                            "source": loaded.get("source", "local"),
                            "alarms": _format_alarms(loaded.get("alarms") or [], tz_name),
                            "ringing": ringing,
                        })
                        return

                    if method == "POST":
                        body = self._read_json()
                        t_norm = _normalize_alarm_time(str(body.get("time") or ""))
                        if not t_norm:
                            self._send(400, {"ok": False, "error": "Укажи время будильника в формате ЧЧ:ММ."})
                            return
                        rep = _normalize_alarm_repeat_days(body.get("repeat_days"))
                        date_str = str(body.get("date") or "").strip()
                        if not rep:
                            if not date_str:
                                date_str = _next_alarm_date(t_norm, tz_name)
                        else:
                            date_str = ""
                        sound_type = str(body.get("sound_type") or "default").strip().lower()
                        if sound_type not in ("default", "music", "chime"):
                            sound_type = "default"
                        music_query = str(body.get("music_query") or "").strip()
                        music_kind = str(body.get("music_kind") or "auto").strip().lower()
                        if music_kind not in ("auto", "track", "artist", "playlist", "mix"):
                            music_kind = "auto"
                        if music_query and sound_type == "default":
                            sound_type = "music"
                        loaded = _alarms_load(cfg)
                        if not loaded.get("ok"):
                            self._send(200, loaded)
                            return
                        items = list(loaded.get("alarms") or [])
                        now_utc = datetime.datetime.now(datetime.timezone.utc)
                        items.append({
                            "id": str(time.time_ns()),
                            "time": t_norm,
                            "date": date_str,
                            "repeat_days": rep,
                            "label": str(body.get("label") or "").strip(),
                            "sound_type": sound_type,
                            "music_query": music_query,
                            "music_kind": music_kind,
                            "enabled": bool(body.get("enabled", True)),
                            "created_at": now_utc.isoformat().replace("+00:00", "Z"),
                        })
                        saved = _alarms_save(cfg, items)
                        if not saved.get("ok"):
                            self._send(200, saved)
                            return
                        self._send(200, {
                            "ok": True,
                            "source": saved.get("source", "local"),
                            "alarms": _format_alarms(items, tz_name),
                        })
                        return

                    if method == "PUT":
                        body = self._read_json()
                        aid = str(body.get("id") or "").strip()
                        if not aid:
                            self._send(400, {"ok": False, "error": "Не указан ID будильника."})
                            return
                        loaded = _alarms_load(cfg)
                        if not loaded.get("ok"):
                            self._send(200, loaded)
                            return
                        items = list(loaded.get("alarms") or [])
                        idx = next((i for i, it in enumerate(items) if str(it.get("id") or "") == aid), -1)
                        if idx < 0:
                            self._send(404, {"ok": False, "error": "Будильник не найден."})
                            return
                        it = dict(items[idx])
                        if "time" in body:
                            t_norm = _normalize_alarm_time(str(body.get("time") or ""))
                            if not t_norm:
                                self._send(400, {"ok": False, "error": "Укажи время будильника в формате ЧЧ:ММ."})
                                return
                            it["time"] = t_norm
                            it.pop("last_fired_key", None)
                            it.pop("snooze_until", None)
                        if "repeat_days" in body:
                            rep = _normalize_alarm_repeat_days(body.get("repeat_days"))
                            it["repeat_days"] = rep
                            if rep:
                                it["date"] = ""
                            elif not body.get("date") and not it.get("date"):
                                it["date"] = _next_alarm_date(str(it.get("time") or "08:00"), tz_name)
                        if "date" in body and not (it.get("repeat_days") or []):
                            d = str(body.get("date") or "").strip()
                            it["date"] = d or _next_alarm_date(str(it.get("time") or "08:00"), tz_name)
                            it.pop("last_fired_key", None)
                        if "label" in body:
                            it["label"] = str(body.get("label") or "").strip()
                        if "sound_type" in body:
                            sv = str(body.get("sound_type") or "default").strip().lower()
                            it["sound_type"] = sv if sv in ("default", "music", "chime") else "default"
                        if "music_query" in body:
                            it["music_query"] = str(body.get("music_query") or "").strip()
                        if "music_kind" in body:
                            kv = str(body.get("music_kind") or "auto").strip().lower()
                            it["music_kind"] = kv if kv in ("auto", "track", "artist", "playlist", "mix") else "auto"
                        if "enabled" in body:
                            it["enabled"] = bool(body.get("enabled"))
                            it.pop("snooze_until", None)
                        items[idx] = it
                        saved = _alarms_save(cfg, items)
                        if not saved.get("ok"):
                            self._send(200, saved)
                            return
                        self._send(200, {
                            "ok": True,
                            "source": saved.get("source", "local"),
                            "alarms": _format_alarms(items, tz_name),
                        })
                        return

                    if method == "DELETE":
                        body = self._read_json()
                        aid = str(body.get("id") or "").strip()
                        if not aid:
                            self._send(400, {"ok": False, "error": "Не указан ID будильника."})
                            return
                        loaded = _alarms_load(cfg)
                        if not loaded.get("ok"):
                            self._send(200, loaded)
                            return
                        items = [it for it in (loaded.get("alarms") or []) if str(it.get("id") or "") != aid]
                        saved = _alarms_save(cfg, items)
                        if not saved.get("ok"):
                            self._send(200, saved)
                            return
                        self._send(200, {
                            "ok": True,
                            "source": saved.get("source", "local"),
                            "alarms": _format_alarms(items, tz_name),
                        })
                        return

                if path == "/api/alarms/control" and method == "POST":
                    cfg = ZC.load_config()
                    body = self._read_json()
                    action = str(body.get("action") or "status").strip().lower()
                    minutes = int(body.get("minutes") or 0)
                    res = ZPROV.control_station_alarm(action, minutes=minutes, cfg=cfg)
                    self._send(200, res)
                    return

                if path == "/api/spotify/check-station" and method == "POST":
                    res = JT.check_station_spotify_auth(timeout=5.0, auto_repair_proxy=True)
                    self._send(200, {"ok": True, **res})
                    return

                if path == "/api/spotify/oauth/start" and method == "POST":
                    body = self._read_json()
                    res = SPOTIFY_OAUTH.start(
                        client_id=str(body.get("client_id") or "").strip(),
                        client_secret=str(body.get("client_secret") or "").strip(),
                    )
                    self._send(200, res)
                    return

                if path == "/api/spotify/oauth/status" and method == "GET":
                    self._send(200, SPOTIFY_OAUTH.status())
                    return

                if path == "/api/spotify/oauth/disconnect" and method == "POST":
                    self._send(200, SPOTIFY_OAUTH.disconnect())
                    return

                if path == "/api/yandex-music/complete-auth" and method == "POST":
                    body = self._read_json()
                    res = verify_and_save_yandex_music_auth(
                        oauth_token=str(body.get("oauth_token") or "").strip(),
                        session_cookie=str(body.get("session_cookie") or "").strip(),
                    )
                    self._send(200, res)
                    return

                if path == "/api/yandex-music/disconnect" and method == "POST":
                    saved = ZC.update_config({
                        "yandex_music": {
                            "enabled": False,
                            "oauth_token": "",
                            "session_cookie": "",
                            "user_id": "",
                            "account_name": "",
                            "device_id": "",
                            "device_platform": "",
                        }
                    })
                    self._send(200, {"ok": True, "config": saved})
                    return

                if path == "/api/provision/inspect" and method == "POST":
                    body = self._read_json()
                    cfg = ZC.load_config()
                    st_cfg = cfg.get("station") or {}
                    ip = str(body.get("ip") or st_cfg.get("ip") or "").strip()
                    auto_relocate = bool(body.get("auto_relocate", True))
                    res = ZPROV.inspect_station(ip, cfg=cfg)
                    if not res.get("reachable") and auto_relocate and ip:
                        reloc = ZPROV.relocate_station_ip(ip, cfg=cfg, require_ssh=False, timeout=1.8)
                        if reloc and reloc.get("ip") and reloc["ip"] != ip:
                            new_ip = str(reloc["ip"]).strip()
                            ZPROV.persist_station_identity(
                                new_ip,
                                mac=str(reloc.get("mac") or ""),
                                platform=str(reloc.get("platform") or ""),
                            )
                            JT.STATION_IP = new_ip
                            LOG_BUFFER.append(f"[inspect] station relocated {ip} -> {new_ip}")
                            res = ZPROV.inspect_station(new_ip, cfg=ZC.load_config(force_reload=True))
                            res["relocated_from"] = ip
                            res["mac"] = str(res.get("mac") or reloc.get("mac") or "").strip().lower()
                            res["platform"] = str(res.get("platform") or reloc.get("platform") or "").strip().lower()
                            if res["mac"] or res["platform"]:
                                ZPROV.persist_station_identity(
                                    new_ip,
                                    mac=res["mac"],
                                    platform=res["platform"],
                                )
                    elif res.get("reachable") and (res.get("mac") or res.get("platform")):
                        cur_cfg_ip = str(st_cfg.get("ip") or "").strip()
                        if (not cur_cfg_ip or cur_cfg_ip == ip) and (
                            (res.get("mac") and not str(st_cfg.get("mac") or "").strip())
                            or (res.get("platform") and not str(st_cfg.get("platform") or "").strip())
                        ):
                            ZPROV.persist_station_identity(
                                ip,
                                mac=str(res.get("mac") or ""),
                                platform=str(res.get("platform") or ""),
                            )
                    if isinstance(res, dict):
                        LAST_INSPECT_INFO.clear()
                        LAST_INSPECT_INFO.update(res)
                    self._send(200, res)
                    return

                if path == "/api/provision/stand/start" and method == "POST":
                    body = self._read_json()
                    saved_mac = str((ZC.load_config().get("station") or {}).get("mac") or "")
                    res = ROOT_STAND.start(
                        mode=str(body.get("mode") or "activate"),
                        ip=str(body.get("ip") or ""),
                        firmware_zip=str(body.get("firmware_zip") or ""),
                        dhcp_auto=bool(body.get("dhcp_auto", False)),
                        target_mac=str(body.get("mac") or saved_mac),
                        force_l2_arp=bool(body.get("force_l2_arp", False)),
                    )
                    self._send(200 if res.get("ok") else 400, res)
                    return

                if path == "/api/provision/stand/stop" and method == "POST":
                    body = self._read_json()
                    if bool(body.get("restore_router")):
                        res = _safe_restore_router_and_stop_stand(str(body.get("reason") or "ui_leave"))
                        self._send(200 if res.get("ok", True) else 400, {**res, "status": ROOT_STAND.status()})
                    else:
                        self._send(200, ROOT_STAND.stop())
                    return

                if path == "/api/provision/stand/status" and method == "GET":
                    self._send(200, {"ok": True, **ROOT_STAND.status()})
                    return

                if path == "/api/provision/hotspot/start" and method == "POST":
                    res = ZPROV.start_windows_hotspot()
                    self._send(200, res)
                    return

                if path == "/api/provision/hotspot/stop" and method == "POST":
                    res = ZPROV.stop_windows_hotspot()
                    self._send(200, res)
                    return

                if path == "/api/provision/npcap/install" and method == "POST":
                    res = ZPROV.install_windows_npcap()
                    self._send(200, res)
                    return

                if path == "/api/provision/windows/caps" and method == "GET":
                    self._send(200, {"ok": True, **ZPROV.detect_windows_network_capabilities(force_refresh=True)})
                    return

                if path == "/api/provision/router/status" and method == "GET":
                    station_ip = str((ZC.load_config().get("station") or {}).get("ip") or "").strip()
                    router_ip = ZC.detect_gateway_ip(station_ip)
                    pc_ip = ZC.detect_lan_ip(station_ip)
                    info = ZPROV.detect_router_info(router_ip)
                    self._send(200, ROUTER_DNS_MGR.status(router_ip=router_ip, pc_ip=pc_ip, router_info=info))
                    return

                if path == "/api/provision/router/apply" and method == "POST":
                    body = self._read_json()
                    station_ip = str((ZC.load_config().get("station") or {}).get("ip") or "").strip()
                    router_ip = str(body.get("router_ip") or ZC.detect_gateway_ip(station_ip) or "").strip()
                    pc_ip = str(body.get("pc_ip") or ZC.detect_lan_ip(station_ip) or "").strip()
                    brand = str(body.get("brand") or "").strip().lower()
                    if not brand:
                        brand = str(ZPROV.detect_router_info(router_ip).get("brand") or "")
                    res = ROUTER_DNS_MGR.apply(
                        router_ip=router_ip,
                        brand=brand,
                        username=str(body.get("username") or "admin"),
                        password=str(body.get("password") or ""),
                        pc_ip=pc_ip,
                    )
                    self._send(200 if res.get("ok") else 400, res)
                    return

                if path == "/api/provision/router/restore" and method == "POST":
                    body = self._read_json()
                    res = ROUTER_DNS_MGR.restore(
                        router_ip=str(body.get("router_ip") or "").strip(),
                        username=str(body.get("username") or "").strip(),
                        password=str(body.get("password") or ""),
                    )
                    self._send(200 if res.get("ok") else 400, res)
                    return

                if path == "/api/provision/start" and method == "POST":
                    body = self._read_json()
                    req_ip = str(body.get("ip") or "").strip()
                    st = ROOT_STAND.status()
                    det_ip = str(st.get("detected_ip") or "").strip()
                    if st.get("adb_detected") and det_ip and det_ip != req_ip:
                        if (
                            not ZPROV._tcp_open(req_ip, 2222, 0.5)
                            and not ZPROV._tcp_open(req_ip, 5555, 0.5)
                            and (ZPROV._tcp_open(det_ip, 5555, 0.5) or ZPROV._tcp_open(det_ip, 2222, 0.5))
                        ):
                            body = {**body, "ip": det_ip}
                            req_ip = det_ip
                            ZPROV.persist_station_identity(det_ip)
                            JT.STATION_IP = det_ip
                    cur_ip = str(body.get("ip") or "").strip()
                    if cur_ip and not ZPROV._tcp_open(cur_ip, 2222, 0.6) and not ZPROV._tcp_open(cur_ip, 5555, 0.6):
                        reloc = ZPROV.relocate_station_ip(cur_ip, cfg=ZC.load_config(), require_open_access=True, timeout=1.8)
                        if reloc and reloc.get("ip") and reloc["ip"] != cur_ip:
                            new_ip = str(reloc["ip"]).strip()
                            body = {**body, "ip": new_ip}
                            ZPROV.persist_station_identity(
                                new_ip,
                                mac=str(reloc.get("mac") or ""),
                                platform=str(reloc.get("platform") or ""),
                            )
                            JT.STATION_IP = new_ip
                            LOG_BUFFER.append(f"[provision] start relocated {cur_ip} -> {new_ip}")
                    cfg_cur = ZC.load_config()
                    if (cfg_cur.get("pc_control") or {}).get("enabled"):
                        ZC.ensure_pc_bridge_token(cfg_cur)
                        PC_BRIDGE.sync(ZC.load_config(force_reload=True))
                    res = PROVISION_MGR.start(body)
                    self._send(200 if res.get("ok") else 400, res)
                    return

                if path == "/api/provision/status" and method == "GET":
                    self._send(200, {"ok": True, **PROVISION_MGR.status()})
                    return

                if path == "/api/provision/cancel" and method == "POST":
                    res = PROVISION_MGR.cancel()
                    _safe_restore_router_and_stop_stand("provision_cancelled")
                    self._send(200, res)
                    return

                if path == "/api/provision/wakeword-info" and method == "GET":
                    self._send(200, ZPROV.get_wakeword_model_info())
                    return

                if path == "/api/provision/vpn/parse" and method == "POST":
                    body = self._read_json()
                    self._send(200, ZPROV.parse_vpn_config_preview(str(body.get("config") or "")))
                    return

                if path == "/api/provision/vpn/test" and method == "POST":
                    body = self._read_json()
                    cfg = ZC.load_config()
                    raw_vpn_cfg = str(body.get("config") or "")
                    ip = str(body.get("ip") or (cfg.get("station") or {}).get("ip") or "").strip()
                    res = ZPROV.test_standalone_vpn(
                        raw_vpn_cfg,
                        station_ip=ip,
                        cfg=cfg,
                    )
                    if res.get("ok"):
                        ZAPPVPN.APP_VPN.activate_resolved(
                            raw_vpn_cfg,
                            str(res.get("resolved_config") or raw_vpn_cfg),
                            list(res.get("fallback_configs") or []),
                        )
                    self._send(200, res)
                    return

                if path == "/api/provision/rollback" and method == "POST":
                    body = self._read_json()
                    ip = str(body.get("ip") or (ZC.load_config().get("station") or {}).get("ip") or "").strip()
                    res = ZPROV.rollback_station(
                        ip,
                        restore_ota=bool(body.get("restore_ota", False)),
                        restore_wakeword=bool(body.get("restore_wakeword", False)),
                    )
                    self._send(200 if res.get("ok") else 400, res)
                    return

                if path == "/api/notes" and method == "GET":
                    cfg = ZC.load_config()
                    loaded = _notes_load(cfg)
                    if not loaded.get("ok"):
                        self._send(200, loaded)
                        return
                    self._send(200, {"ok": True, "source": loaded.get("source", "local"), "notes": loaded.get("notes") or []})
                    return

                if path == "/api/notes" and method == "POST":
                    body = self._read_json()
                    txt = str(body.get("text") or "").strip()
                    if not txt:
                        self._send(400, {"ok": False, "error": "Пустая заметка"})
                        return
                    cfg = ZC.load_config()
                    if str(((cfg.get("station") or {}).get("mode")) or "").strip().lower() == "standalone":
                        loaded = _notes_load(cfg)
                        if not loaded.get("ok"):
                            self._send(200, loaded)
                            return
                        notes = list(loaded.get("notes") or [])
                        notes.append({
                            "text": txt,
                            "created_at": datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
                        })
                        saved = _notes_save(cfg, notes)
                        if not saved.get("ok"):
                            self._send(200, saved)
                            return
                        self._send(200, {"ok": True, "source": saved.get("source", "station"), "notes": notes})
                        return
                    JT.jarvis_notes("add", txt)
                    self._send(200, {"ok": True, "source": "local", "notes": _load_notes()})
                    return

                m_note_del = re.fullmatch(r"/api/notes/(\d+)", path)
                if m_note_del and method == "DELETE":
                    idx = int(m_note_del.group(1))
                    cfg = ZC.load_config()
                    if str(((cfg.get("station") or {}).get("mode")) or "").strip().lower() == "standalone":
                        loaded = _notes_load(cfg)
                        if not loaded.get("ok"):
                            self._send(200, loaded)
                            return
                        notes = list(loaded.get("notes") or [])
                        if 0 <= idx < len(notes):
                            notes.pop(idx)
                            saved = _notes_save(cfg, notes)
                            if not saved.get("ok"):
                                self._send(200, saved)
                                return
                        self._send(200, {"ok": True, "source": "station", "notes": notes})
                        return
                    notes = _load_notes()
                    if 0 <= idx < len(notes):
                        notes.pop(idx)
                        JT.NOTES_FILE.write_text(json.dumps(notes, ensure_ascii=False, indent=2), encoding="utf-8")
                    self._send(200, {"ok": True, "source": "local", "notes": notes})
                    return

                if path == "/api/reminders" and method == "GET":
                    items = [r for r in _load_reminders() if not r.get("fired")]
                    items.sort(key=lambda x: x.get("remind_at", ""))
                    self._send(200, {"ok": True, "reminders": items})
                    return

                if path == "/api/reminders" and method == "POST":
                    body = self._read_json()
                    res = JT.jarvis_reminders(
                        "add",
                        str(body.get("text") or ""),
                        str(body.get("remind_at") or ""),
                        body.get("in_minutes"),
                    )
                    if not res.get("ok"):
                        self._send(400, {"ok": False, "error": res.get("error") or "Не удалось добавить напоминание"})
                        return
                    items = [r for r in _load_reminders() if not r.get("fired")]
                    items.sort(key=lambda x: x.get("remind_at", ""))
                    self._send(200, {"ok": True, "created": res, "reminders": items})
                    return

                m_rem_del = re.fullmatch(r"/api/reminders/([^/]+)", path)
                if m_rem_del and method == "DELETE":
                    rid = urllib.parse.unquote(m_rem_del.group(1))
                    items = _load_reminders()
                    kept = [r for r in items if str(r.get("id")) != rid]
                    JT._save_reminders(kept)
                    active = [r for r in kept if not r.get("fired")]
                    self._send(200, {"ok": True, "reminders": active})
                    return

                self._send(404, {"ok": False, "error": "Not found"})
            except OSError as exc:
                if _is_client_disconnect_error(exc):
                    self.close_connection = True
                    return
                LOG_BUFFER.append(f"[control-api] {method} {path} error: {type(exc).__name__}: {exc}", "error")
                self._send(500, {"ok": False, "error": ZC.redact_secrets(f"{type(exc).__name__}: {exc}")})
            except Exception as exc:
                LOG_BUFFER.append(f"[control-api] {method} {path} error: {type(exc).__name__}: {exc}", "error")
                self._send(500, {"ok": False, "error": ZC.redact_secrets(f"{type(exc).__name__}: {exc}")})

        def do_GET(self):
            self._route("GET")

        def do_POST(self):
            self._route("POST")

        def do_PUT(self):
            self._route("PUT")

        def do_DELETE(self):
            self._route("DELETE")

    return ControlHandler


def _reminder_tz(tz_name: str) -> datetime.tzinfo:
    try:
        return zoneinfo.ZoneInfo(str(tz_name or "Europe/Moscow").strip())
    except Exception:
        return datetime.timezone.utc


def _parse_reminder_dt(raw: str, tz: datetime.tzinfo) -> datetime.datetime | None:
    s = str(raw or "").strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=tz)
        return dt.astimezone(tz)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.datetime.strptime(s, fmt).replace(tzinfo=tz)
        except ValueError:
            pass
    return None


def _compute_reminder_times(raw_at: str, lead_minutes: int, tz_name: str) -> dict[str, Any]:
    tz = _reminder_tz(tz_name)
    now = datetime.datetime.now(tz)
    ev = _parse_reminder_dt(raw_at, tz)
    if ev is None:
        return {"ok": False, "error": "Не получилось распознать дату и время."}
    if ev <= now - datetime.timedelta(seconds=30):
        return {"ok": False, "error": "Это время уже прошло. Выбери будущую дату."}
    lead = max(0, int(lead_minutes or 0))
    rem = ev - datetime.timedelta(minutes=lead)
    if lead > 0 and rem <= now:
        rem = min(now + datetime.timedelta(minutes=1), ev)
        lead = max(0, round((ev - rem).total_seconds() / 60))
    return {
        "ok": True,
        "event_at": ev.astimezone(datetime.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "remind_at": rem.astimezone(datetime.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "lead_minutes": lead,
    }


def _format_active_reminders(items: list[dict[str, Any]], tz_name: str) -> list[dict[str, Any]]:
    tz = _reminder_tz(tz_name)
    out = []
    for it in items:
        if not isinstance(it, dict) or it.get("fired"):
            continue
        row = dict(it)
        ev_dt = _parse_reminder_dt(str(it.get("event_at") or ""), tz)
        rem_dt = _parse_reminder_dt(str(it.get("remind_at") or ""), tz)
        if ev_dt is not None:
            row["event_at_input"] = ev_dt.strftime("%Y-%m-%dT%H:%M")
        elif rem_dt is not None:
            row["event_at_input"] = rem_dt.strftime("%Y-%m-%dT%H:%M")
        out.append(row)
    out.sort(key=lambda r: str(r.get("remind_at") or ""))
    return out


def _local_reminders_path() -> Path:
    return ZC.APP_DIR / "reminders.json"


def _notes_load(cfg: dict[str, Any]) -> dict[str, Any]:
    st = cfg.get("station") or {}
    if str(st.get("mode") or "").strip().lower() == "standalone":
        return ZPROV.read_station_notes(ip=str(st.get("ip") or ""), cfg=cfg)
    return {"ok": True, "source": "local", "notes": _load_notes()}


def _notes_save(cfg: dict[str, Any], items: list[dict[str, Any]]) -> dict[str, Any]:
    st = cfg.get("station") or {}
    if str(st.get("mode") or "").strip().lower() == "standalone":
        return ZPROV.write_station_notes(items, ip=str(st.get("ip") or ""), cfg=cfg)
    JT.NOTES_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = JT.NOTES_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(JT.NOTES_FILE)
    return {"ok": True, "source": "local"}


def _reminders_load(cfg: dict[str, Any]) -> dict[str, Any]:
    st = cfg.get("station") or {}
    if str(st.get("mode") or "").strip().lower() == "standalone":
        return ZPROV.read_station_reminders(ip=str(st.get("ip") or ""), cfg=cfg)
    path = _local_reminders_path()
    if not path.exists():
        return {"ok": True, "source": "local", "reminders": []}
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
        return {"ok": True, "source": "local", "reminders": parsed if isinstance(parsed, list) else []}
    except Exception:
        return {"ok": True, "source": "local", "reminders": []}


def _reminders_save(cfg: dict[str, Any], items: list[dict[str, Any]]) -> dict[str, Any]:
    st = cfg.get("station") or {}
    if str(st.get("mode") or "").strip().lower() == "standalone":
        return ZPROV.write_station_reminders(items, ip=str(st.get("ip") or ""), cfg=cfg)
    path = _local_reminders_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    return {"ok": True, "source": "local"}


def _normalize_alarm_time(raw: str) -> str:
    s = str(raw or "").strip().replace(".", ":")
    parts = s.split(":")
    if len(parts) != 2:
        return ""
    try:
        h, m = int(parts[0]), int(parts[1])
    except ValueError:
        return ""
    if 0 <= h <= 23 and 0 <= m <= 59:
        return f"{h:02d}:{m:02d}"
    return ""


def _normalize_alarm_repeat_days(raw: Any) -> list[int]:
    if not isinstance(raw, list):
        return []
    out = sorted({int(x) for x in raw if str(x).isdigit() and 1 <= int(x) <= 7})
    return out


def _next_alarm_date(hhmm: str, tz_name: str) -> str:
    tz = _reminder_tz(tz_name)
    now = datetime.datetime.now(tz)
    h, m = (int(x) for x in hhmm.split(":"))
    cand = now.replace(hour=h, minute=m, second=0, microsecond=0)
    if cand <= now + datetime.timedelta(seconds=10):
        cand += datetime.timedelta(days=1)
    return cand.strftime("%Y-%m-%d")


def _format_alarms(items: list[dict[str, Any]], tz_name: str) -> list[dict[str, Any]]:
    tz = _reminder_tz(tz_name)
    now = datetime.datetime.now(tz)
    out = []
    for it in items:
        if not isinstance(it, dict):
            continue
        row = dict(it)
        rep = _normalize_alarm_repeat_days(it.get("repeat_days"))
        row["repeat_days"] = rep
        row["enabled"] = bool(it.get("enabled", True))
        su = str(it.get("snooze_until") or "").strip()
        if su:
            dt = _parse_reminder_dt(su, tz)
            if dt is not None and dt > now:
                row["snooze_until_local"] = dt.strftime("%H:%M")
            else:
                row.pop("snooze_until", None)
        out.append(row)
    out.sort(key=lambda r: (0 if r.get("enabled") else 1, str(r.get("time") or ""), str(r.get("created_at") or "")))
    return out


def _local_alarms_path() -> Path:
    return ZC.get_data_dir() / "alarms.json"


def _alarms_load(cfg: dict[str, Any]) -> dict[str, Any]:
    st = cfg.get("station") or {}
    if str(st.get("mode") or "").strip().lower() == "standalone":
        return ZPROV.read_station_alarms(ip=str(st.get("ip") or ""), cfg=cfg)
    path = _local_alarms_path()
    if not path.exists():
        return {"ok": True, "source": "local", "alarms": []}
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
        return {"ok": True, "source": "local", "alarms": parsed if isinstance(parsed, list) else []}
    except Exception:
        return {"ok": True, "source": "local", "alarms": []}


def _alarms_save(cfg: dict[str, Any], items: list[dict[str, Any]]) -> dict[str, Any]:
    st = cfg.get("station") or {}
    if str(st.get("mode") or "").strip().lower() == "standalone":
        return ZPROV.write_station_alarms(items, ip=str(st.get("ip") or ""), cfg=cfg)
    path = _local_alarms_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    return {"ok": True, "source": "local"}


ROOT_STAND = ZPROV.RootStandController()
ROUTER_DNS_MGR = RDNS.RouterDnsManager(ZC.get_data_dir() / "equasar")


def _safe_restore_router_and_stop_stand(reason: str) -> dict[str, Any]:
    """Restore router DNS before stopping the eQuasar stand so home Wi-Fi never breaks."""
    result: dict[str, Any] = {"ok": True, "reason": reason, "restored": False, "stand_stopped": False}
    try:
        st = ROUTER_DNS_MGR.status()
    except Exception as exc:
        LOG_BUFFER.append(f"[router-dns] status error ({reason}): {exc}", "error")
        return {"ok": False, "reason": reason, "error": str(exc)}

    can_stop_stand = True
    if st.get("has_backup"):
        if st.get("can_auto_restore"):
            try:
                r = ROUTER_DNS_MGR.restore()
            except Exception as exc:
                r = {"ok": False, "error": str(exc)}
            if r.get("ok"):
                result["restored"] = True
                LOG_BUFFER.append(f"[router-dns] DNS роутера автоматически возвращён ({reason}).", "info")
            else:
                result["ok"] = False
                result["error"] = str(r.get("error") or "restore failed")
                LOG_BUFFER.append(
                    f"[router-dns] Не удалось вернуть DNS ({reason}): {result['error']}",
                    "error",
                )
                if reason != "daemon_shutdown":
                    can_stop_stand = False
        else:
            LOG_BUFFER.append(
                f"[router-dns] Для возврата DNS роутера нужны логин и пароль ({reason}).",
                "warn",
            )
            if reason != "daemon_shutdown":
                can_stop_stand = False

    if can_stop_stand:
        try:
            if ROOT_STAND.status().get("running") or ROOT_STAND._own_equasar_running():
                ROOT_STAND.stop()
                result["stand_stopped"] = True
                LOG_BUFFER.append(f"[stand] Стенд eQuasar остановлен ({reason}).", "info")
        except Exception as exc:
            LOG_BUFFER.append(f"[stand] stop error ({reason}): {exc}", "error")
    return result


PROVISION_MGR = ZPROV.ProvisionJobManager(
    on_access_secured=lambda: _safe_restore_router_and_stop_stand("access_secured"),
    on_finish=lambda state: _safe_restore_router_and_stop_stand(f"provision_{state}") if state in ("done", "cancelled", "error") else None,
)


def _run_equasar_mode(argv: list[str]) -> int:
    """Execute bundled equasar_server.py directly inside frozen zhora-engine."""
    script = ZPROV._resource_path("provisioner/equasar/equasar_server.py")
    if not script.is_file():
        print(f"equasar_server.py not found at {script}", file=sys.stderr)
        return 1
    sys.argv = [str(script)] + argv
    spec = importlib.util.spec_from_file_location("zhora_equasar_server", str(script))
    if spec is None or spec.loader is None:
        print("Failed to load equasar_server.py", file=sys.stderr)
        return 1
    mod = importlib.util.module_from_spec(spec)
    sys.modules["zhora_equasar_server"] = mod
    spec.loader.exec_module(mod)
    mod.main()
    return 0


def _run_transcribe_test_mode(argv: list[str]) -> int:
    """Transcribe a single audio file using Gemini native audio and print JSON."""
    if not argv:
        print(json.dumps({"ok": False, "error": "missing audio path"}, ensure_ascii=False))
        return 2
    audio_path = argv[0]
    try:
        text = TVB.transcribe_audio(audio_path)
        print(json.dumps({"ok": True, "text": text}, ensure_ascii=False))
        return 0
    except Exception as exc:
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False))
        return 1


def main() -> int:
    if len(sys.argv) >= 2 and sys.argv[1] == "--run-equasar":
        return _run_equasar_mode(sys.argv[2:])
    if len(sys.argv) >= 2 and sys.argv[1] == "--transcribe-test":
        return _run_transcribe_test_mode(sys.argv[2:])

    ap = argparse.ArgumentParser(description="Station Zhora background daemon")
    ap.add_argument("--control-port", type=int, default=int(os.environ.get("ZHORA_CONTROL_PORT") or 18790))
    ap.add_argument("--no-services", action="store_true", help="Start only the Control API without child services")
    args = ap.parse_args()

    control_token = (os.environ.get("ZHORA_CONTROL_TOKEN") or "").strip()

    # Ensure UTF-8 console streams on Windows before teeing stdout/stderr
    if os.name == "nt":
        for _stream in (sys.stdout, sys.stderr):
            if _stream is not None and hasattr(_stream, "reconfigure"):
                try:
                    _stream.reconfigure(encoding="utf-8", errors="replace")
                except Exception:
                    pass

    # Tee stdout/stderr into redacted log buffer for desktop UI
    sys.stdout = _StreamTee(sys.stdout, LOG_BUFFER, "info")  # type: ignore[assignment]
    sys.stderr = _StreamTee(sys.stderr, LOG_BUFFER, "error")  # type: ignore[assignment]

    cfg = ZC.load_config()
    manager = ServiceManager()
    if not args.no_services:
        manager.sync_all(cfg)
        PC_BRIDGE.sync(cfg)
        ZAPPVPN.APP_VPN.sync(cfg)

    srv = ThreadingControlServer(("127.0.0.1", args.control_port), make_handler(manager, control_token))
    LOG_BUFFER.append(
        f"[daemon] {ZC.APP_TITLE} v{ZC.APP_VERSION} (code={ZC.APP_VERSION_CODE}, channel={ZC.APP_CHANNEL}) ready on 127.0.0.1:{args.control_port}"
    )

    def _cleanup_orphan_stand() -> None:
        try:
            _safe_restore_router_and_stop_stand("daemon_startup")
        except Exception:
            pass

    threading.Thread(target=_cleanup_orphan_stand, daemon=True, name="zhora-stand-startup-cleanup").start()

    stopping = threading.Event()

    def _handle_stop(*_):
        if not stopping.is_set():
            stopping.set()
            threading.Thread(target=srv.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _handle_stop)
    signal.signal(signal.SIGINT, _handle_stop)

    try:
        srv.serve_forever()
    finally:
        try:
            _safe_restore_router_and_stop_stand("daemon_shutdown")
        except Exception:
            pass
        manager.stop_all()
        PC_BRIDGE.stop()
        ZAPPVPN.APP_VPN.stop()
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
