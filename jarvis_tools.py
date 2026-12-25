#!/usr/bin/env python3
"""Station Zhora local tools executed on the host computer inside the proxy.
All network/subprocess calls have short timeouts so the Yandex Station never stalls.
Secrets/tokens are read at runtime from zhora_config (or legacy fallback files) and never logged.
"""
import datetime
import json
import os
import re
import subprocess
import threading
import time
import unicodedata
import urllib.parse
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

from jarvis_deadline import read_with_timeout
import zhora_config as ZC
import zhora_platform as ZP

BASE_DIR = Path(__file__).resolve().parent
NOTES_FILE = ZC.get_data_dir() / "notes.json"
REMINDERS_FILE = ZC.get_data_dir() / "reminders.json"
TG_SESSION = ZC.get_data_dir() / "tg_zhora.session"
TG_CREDS = ZC.get_data_dir() / "tg_creds.json"
SPOTIFY_API_FILE = ZC.get_data_dir() / "spotify_api.json"
PLAYLIST_CHOICES = ZC.get_data_dir() / "playlist_choices.json"
STATION_IP = str(((ZC.load_config().get("station") or {}).get("ip")) or "").strip()
TZ = ZC.get_tz()

_CACHE = {}
_RECENT_WEB_RESULTS: list[dict] = []  # Last web searches with real URLs (TTL 30 min)
SOLOIST_DEFAULT_DEVICE_NAME = "Станция Лайт"
SOLOIST_ISSUE_CODES = ("not_logged_in", "soloist_not_installed", "soloist_not_running")
SPOTIFY_USER_ISSUE_OUTCOMES = (
    "not_logged_in",
    "soloist_not_installed",
    "soloist_not_running",
    "spotify_disabled",
    "not_configured",
    "spotify_not_configured",
    "station_not_configured",
)
_SPOTIFY_ISSUE_LOCK = threading.Lock()
_SPOTIFY_ISSUE: dict | None = None
_SPOTIFY_READY_AT = 0.0
_LIVE_SPOTIFY_PREFLIGHT = False
_SPOTIFY_READY_TTL_SEC = 60.0


def enable_live_spotify_preflight(enabled: bool = True) -> None:
    global _LIVE_SPOTIFY_PREFLIGHT
    with _SPOTIFY_ISSUE_LOCK:
        _LIVE_SPOTIFY_PREFLIGHT = bool(enabled)


def spotify_issue_message(code: str, device_name: str = "") -> str:
    name = (device_name or "").strip() or SOLOIST_DEFAULT_DEVICE_NAME
    if code == "not_logged_in":
        return (
            f"Spotify на колонке ещё не привязан к аккаунту. "
            f"Открой приложение Spotify на телефоне или компьютере и один раз выбери «{name}» в списке устройств."
        )
    if code == "soloist_not_installed":
        return (
            "Spotify ещё не установлен на колонке. Открой приложение Станция Жора на компьютере, "
            "зайди во вкладку «Колонка», включи «Подключить Spotify на колонке» и нажми «Превратить колонку в Жору»."
        )
    if code == "soloist_not_running":
        return (
            "Плеер Spotify на колонке сейчас запускается или остановлен. "
            "Подожди полминуты и попробуй ещё раз, либо проверь статус во вкладке «Колонка» в приложении Станция Жора."
        )
    if code == "spotify_disabled":
        return (
            "Spotify сейчас выключен в настройках Станции Жора. "
            "Открой приложение на компьютере, вкладку «Возможности» и включи Spotify."
        )
    if code in ("not_configured", "spotify_not_configured"):
        return (
            "Для поиска музыки в Spotify нужны ключи Spotify API. "
            "Открой приложение Станция Жора на компьютере, вкладку «Возможности» → «Spotify» и добавь Client ID и Client Secret."
        )
    if code == "station_not_configured":
        return (
            "Колонка ещё не подключена в приложении Станция Жора. "
            "Открой вкладку «Колонка» и выбери свою Яндекс Станцию."
        )
    return "Spotify на колонке сейчас недоступен. Проверь статус во вкладке «Колонка» в приложении Станция Жора."


def soloist_not_logged_in_message(device_name: str = "") -> str:
    return spotify_issue_message("not_logged_in", device_name)


def _soloist_error_kind(error) -> str:
    parts = []
    out = getattr(error, "output", None)
    if isinstance(out, bytes):
        parts.append(out.decode("utf-8", errors="ignore"))
    elif out:
        parts.append(str(out))
    parts.append(str(error))
    hay = " ".join(parts).lower()
    if "not logged in" in hay:
        return "not_logged_in"
    if ("no such file or directory" in hay or "not found" in hay) and "soloist" in hay:
        return "soloist_not_installed"
    if (
        "cannot determine websocket port" in hay
        or "connection refused" in hay
        or "failed to connect" in hay
        or "ws.port" in hay
        or (
            isinstance(error, subprocess.CalledProcessError)
            and error.returncode == 2
            and ("websocket" in hay or "socket" in hay or "port" in hay)
        )
    ):
        return "soloist_not_running"
    return ""


def set_spotify_issue(code: str, device_name: str = "", message: str = "") -> dict:
    global _SPOTIFY_ISSUE, _SPOTIFY_READY_AT
    with _SPOTIFY_ISSUE_LOCK:
        existing_name = (_SPOTIFY_ISSUE or {}).get("device_name") or ""
        resolved_name = (device_name or "").strip() or existing_name or SOLOIST_DEFAULT_DEVICE_NAME
        resolved_msg = (message or "").strip() or spotify_issue_message(str(code), resolved_name)
        _SPOTIFY_ISSUE = {
            "code": str(code),
            "device_name": resolved_name,
            "message": resolved_msg,
            "updated_at": time.time(),
        }
        _SPOTIFY_READY_AT = 0.0
        return dict(_SPOTIFY_ISSUE)


def clear_spotify_issue(*, mark_ready: bool = False) -> None:
    global _SPOTIFY_ISSUE, _SPOTIFY_READY_AT
    with _SPOTIFY_ISSUE_LOCK:
        _SPOTIFY_ISSUE = None
        _SPOTIFY_READY_AT = time.monotonic() if mark_ready else 0.0


def get_spotify_issue() -> dict | None:
    with _SPOTIFY_ISSUE_LOCK:
        return dict(_SPOTIFY_ISSUE) if _SPOTIFY_ISSUE is not None else None


def _has_spotify_catalog_creds(cfg: dict) -> bool:
    sp_cfg = cfg.get("spotify") or {}
    if str(sp_cfg.get("client_id") or "").strip() and str(sp_cfg.get("client_secret") or "").strip():
        return True
    if SPOTIFY_API_FILE.exists():
        try:
            creds = json.loads(SPOTIFY_API_FILE.read_text(encoding="utf-8"))
            return bool(str(creds.get("client_id") or "").strip() and str(creds.get("client_secret") or "").strip())
        except (OSError, ValueError, AttributeError):
            return False
    return False


def spotify_preflight(
    *,
    need_catalog: bool = False,
    timeout: float = 2.0,
    allow_live_probe: bool = True,
    check_config: bool | None = None,
) -> dict | None:
    """Return a user-friendly issue dict if Spotify cannot play right now, else None."""
    with _SPOTIFY_ISSUE_LOCK:
        live_enabled = _LIVE_SPOTIFY_PREFLIGHT
        ready_at = _SPOTIFY_READY_AT
        current_issue = dict(_SPOTIFY_ISSUE) if _SPOTIFY_ISSUE is not None else None

    do_cfg_check = live_enabled if check_config is None else bool(check_config)
    if do_cfg_check and ZC.config_exists():
        cfg = _cfg()
        sp_cfg = cfg.get("spotify") or {}
        if sp_cfg.get("enabled") is False:
            return {"outcome": "spotify_disabled", "error": spotify_issue_message("spotify_disabled")}
        host = str(((cfg.get("station") or {}).get("ip")) or "").strip() or STATION_IP
        if not host:
            return {"outcome": "station_not_configured", "error": spotify_issue_message("station_not_configured")}
        if need_catalog and not _has_spotify_catalog_creds(cfg):
            return {"outcome": "not_configured", "error": spotify_issue_message("not_configured")}

    if current_issue and current_issue.get("code") in SOLOIST_ISSUE_CODES:
        auth = check_station_spotify_auth(timeout=timeout)
        if auth.get("logged_in") is True:
            return None
        if auth.get("logged_in") is False:
            issue = auth.get("issue") or current_issue
            code = str(issue.get("code") or current_issue.get("code"))
            msg = issue.get("message") or spotify_issue_message(code, issue.get("device_name") or "")
            return {"outcome": code, "error": msg, "issue": issue}
        return {
            "outcome": str(current_issue["code"]),
            "error": current_issue.get("message") or spotify_issue_message(str(current_issue["code"]), current_issue.get("device_name") or ""),
            "issue": current_issue,
        }

    if allow_live_probe and live_enabled:
        if ready_at == 0.0 or (time.monotonic() - ready_at) >= _SPOTIFY_READY_TTL_SEC:
            auth = check_station_spotify_auth(timeout=timeout)
            if auth.get("logged_in") is False:
                issue = auth.get("issue") or {}
                code = str(issue.get("code") or "not_logged_in")
                msg = issue.get("message") or spotify_issue_message(code, issue.get("device_name") or "")
                return {"outcome": code, "error": msg, "issue": issue}
    return None


def _cfg() -> dict:
    return ZC.load_config()


def _active_tz():
    if ZC.config_exists():
        return ZC.get_tz(_cfg())
    return TZ


def _default_city() -> str:
    city = str(((_cfg().get("assistant") or {}).get("city")) or "").strip()
    return city or "Москва"


def _tracker_enabled() -> bool:
    if not ZC.config_exists():
        return False
    tr = _cfg().get("tracker") or {}
    return bool(tr.get("enabled") and (tr.get("oauth_token") or "").strip() and (tr.get("org_id") or "").strip())


def _gitlab_enabled() -> bool:
    if not ZC.config_exists():
        return False
    gl = _cfg().get("gitlab") or {}
    return bool(gl.get("enabled") and (gl.get("host") or "").strip() and (gl.get("token") or "").strip())


def _remember_web_search(query: str, items: list[dict]):
    now = time.monotonic()
    _RECENT_WEB_RESULTS[:] = [x for x in _RECENT_WEB_RESULTS if (now - x["ts"]) < 1800]
    _RECENT_WEB_RESULTS.append({"ts": now, "query": query, "items": items[:5]})
    if len(_RECENT_WEB_RESULTS) > 3:
        del _RECENT_WEB_RESULTS[:-3]


def _get_recent_web_context() -> str:
    now = time.monotonic()
    fresh = [x for x in _RECENT_WEB_RESULTS if (now - x["ts"]) < 1800]
    if not fresh:
        return ""
    compact = [
        {"query": x["query"], "results": x["items"]}
        for x in fresh[-2:]
    ]
    return "Недавние результаты веб-поиска (используй ТОЛЬКО эти реальные URL, если пользователь просит скинуть ссылки/статьи): " + json.dumps(compact, ensure_ascii=False)


def _cache_get(key, ttl):
    item = _CACHE.get(key)
    if item and (time.monotonic() - item[0]) < ttl:
        return item[1]
    return None


def _cache_set(key, val):
    _CACHE[key] = (time.monotonic(), val)
    return val


# ---------------- 1. SPOTIFY (via SSH ControlMaster to Mini 2) ----------------

SPOTIFY_TIMEOUT = 60.0


def _station_ssh(remote: str, timeout: float) -> str:
    cfg = _cfg()
    host = str(((cfg.get("station") or {}).get("ip")) or "").strip() or STATION_IP
    if not host:
        raise RuntimeError("Не указан IP Яндекс Станции в настройках")
    cmd = ZC.build_ssh_cmd(remote, cfg=cfg, connect_timeout=5, use_control_master=True, host_override=host)
    try:
        return subprocess.check_output(cmd, text=True, stderr=subprocess.STDOUT, timeout=timeout).strip()
    except subprocess.CalledProcessError as err:
        if err.returncode == 255:
            ctl = ZC.get_ssh_control_path(cfg=cfg, host_override=host)
            if ctl is not None:
                try:
                    ctl.unlink(missing_ok=True)
                except OSError:
                    pass
        raise


def _station_soloist(args: str, timeout: float = 20.0) -> str:
    remote = (
        "SOL=/bkupgrade/data/local/opt/soloist; "
        '[ -x "$SOL/bin/soloist" ] || SOL=/data/local/opt/soloist; '
        '"$SOL/lib/ld-linux-armhf.so.3" '
        '--library-path "$SOL/lib" '
        f'"$SOL/bin/soloist" ctl {args} '
        '-D "$SOL/data"'
    )
    return _station_ssh(remote, timeout)


def _spotify_item_identity(item: dict) -> tuple[str, list[str]]:
    decorations = item.get("decorations") or {}
    title = (decorations.get("identity") or {}).get("name") or ""
    artists = [
        (((creator.get("entity") or {}).get("decorations") or {}).get("identity") or {}).get("name")
        for creator in decorations.get("creators") or []
    ]
    return title, [artist for artist in artists if artist]


def _spotify_name(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value.casefold())
    return " ".join(re.findall(r"\w+", "".join(c for c in normalized if not unicodedata.combining(c))))


def _spotify_target_playing(state: dict, uri: str, kind: str, title: str, artists: list[str]) -> bool:
    if not state.get("is_active") or state.get("status") != "playing":
        return False
    item = state.get("item") or {}
    context_matches = (state.get("context") or {}).get("uri") == uri
    if kind == "artist":
        artist_id = uri.removeprefix("spotify:artist:")
        popular = "spotify:list:popular-release-segments-main-roles:artist_" + artist_id
        _, actual = _spotify_item_identity(item)
        return (context_matches or (state.get("context") or {}).get("uri") == popular) and (
            bool(title) and _spotify_name(title) in {_spotify_name(a) for a in actual})
    if kind == "playlist" and artists:
        # Soloist can already report the new context while an old queued track is playing.
        _, actual = _spotify_item_identity(item)
        return context_matches and bool(set(map(_spotify_name, artists)) & set(map(_spotify_name, actual)))
    if kind != "track":
        return context_matches
    if item.get("uri") == uri:
        return True
    actual_title, actual_artists = _spotify_item_identity(item)
    actual_artists += [", ".join(actual_artists)]
    return (context_matches and bool(title) and _spotify_name(actual_title) == _spotify_name(title)
            and bool(set(map(_spotify_name, artists)) & set(map(_spotify_name, actual_artists))))


class ToolBudgetExpired(Exception):
    pass


def _time_left(deadline, maximum):
    remaining = maximum if deadline is None else min(maximum, deadline - time.monotonic())
    if remaining <= 0.05:
        raise ToolBudgetExpired
    return remaining


def ensure_station_soloist_proxy(timeout: float = 15.0) -> dict:
    """Ensure Soloist on the station uses the right proxy (on-device VPN in standalone, PC LAN proxy in pc_bridge)."""
    cfg = _cfg()
    st_cfg = cfg.get("station") or {}
    host = str(st_cfg.get("ip") or "").strip() or STATION_IP
    sp_enabled = bool((cfg.get("spotify") or {}).get("enabled", True))
    if not host or not sp_enabled:
        return {"ok": True, "repaired": False}

    station_mode = str(st_cfg.get("mode") or "").strip().lower()
    if station_mode == "standalone":
        st_vpn_on = bool(st_cfg.get("vpn_enabled") and str(st_cfg.get("vpn_config") or "").strip())
        if not st_vpn_on:
            return {"ok": True, "repaired": False}
        http_url = "http://127.0.0.1:10808"
        socks_url = "socks5h://127.0.0.1:10808"
    else:
        vpn_cfg = cfg.get("vpn_proxy") or {}
        vpn_enabled = bool(vpn_cfg.get("enabled", True))
        if not vpn_enabled:
            return {"ok": True, "repaired": False}
        lan_ip = ZC.detect_lan_ip(host)
        if not lan_ip:
            return {"ok": False, "repaired": False}
        http_p = int(vpn_cfg.get("http_port") or 8788)
        socks_p = int(vpn_cfg.get("socks_port") or 8789)
        http_url = f"http://{lan_ip}:{http_p}"
        socks_url = f"socks5h://{lan_ip}:{socks_p}"
    no_proxy = "localhost,127.0.0.1,192.168.0.0/16,10.0.0.0/8,172.16.0.0/12"

    remote_script = f"""
LIVE=/bkupgrade/data/local/opt/soloist
[ -x "$LIVE/bin/soloist" ] || LIVE=/data/local/opt/soloist
CONF="$LIVE/etc/soloist.conf"
[ -x "$LIVE/bin/soloist" ] || {{ echo "NO_SOLOIST"; exit 0; }}
NEED_REPAIR=0
for line in \
  'export HTTPS_PROXY="{http_url}"' \
  'export ALL_PROXY="{socks_url}"' \
  'export NO_PROXY="{no_proxy}"' \
  'VOLUME_SYNC=0' \
  'SOLOIST_ARGS="-i 100"'; do
  if ! grep -qxF "$line" "$CONF" 2>/dev/null; then
    NEED_REPAIR=1
  fi
done
ps w 2>/dev/null | grep -q '[v]olume-sync.sh' && NEED_REPAIR=1
PID=$(cat "$LIVE/data/soloist.pid" 2>/dev/null || true)
if [ "$NEED_REPAIR" = "0" ] && [ -n "$PID" ] && [ -r "/proc/$PID/environ" ]; then
  if ! tr '\\0' '\\n' < "/proc/$PID/environ" 2>/dev/null | grep -qxF "HTTPS_PROXY={http_url}"; then
    NEED_REPAIR=1
  fi
fi
if [ "$NEED_REPAIR" = "0" ]; then
  echo "OK"
  exit 0
fi
mkdir -p "$LIVE/etc"
TMP="$CONF.tmp.$$"
{{
  echo '# Generated by Station Zhora'
  echo 'export HTTP_PROXY="{http_url}"'
  echo 'export HTTPS_PROXY="{http_url}"'
  echo 'export ALL_PROXY="{socks_url}"'
  echo 'export http_proxy="{http_url}"'
  echo 'export https_proxy="{http_url}"'
  echo 'export all_proxy="{socks_url}"'
  echo 'export NO_PROXY="{no_proxy}"'
  echo 'export no_proxy="{no_proxy}"'
  if [ -f "$CONF" ]; then
    awk '
      $0 == "# Generated by Station Zhora" {{ next }}
      $0 ~ /^[[:space:]]*(#[[:space:]]*)?(export[[:space:]]+)?(HTTP_PROXY|HTTPS_PROXY|ALL_PROXY|NO_PROXY|http_proxy|https_proxy|all_proxy|no_proxy|VOLUME_SYNC|SOLOIST_ARGS)=/ {{ next }}
      {{ print }}
    ' "$CONF"
  fi
  echo 'VOLUME_SYNC=0'
  echo 'SOLOIST_ARGS="-i 100"'
}} > "$TMP"
chmod 644 "$TMP" 2>/dev/null || true
mv -f "$TMP" "$CONF"
/etc/init.d/S97soloist restart >/dev/null 2>&1 || true
(i=0; while [ $i -lt 10 ]; do sleep 1; "$LIVE/lib/ld-linux-armhf.so.3" --library-path "$LIVE/lib" "$LIVE/bin/soloist" ctl volume 100 -D "$LIVE/data" >/dev/null 2>&1 && break; i=$((i+1)); done) </dev/null >/dev/null 2>&1 &
echo "REPAIRED"
"""
    try:
        out = _station_ssh(remote_script, timeout=timeout)
        return {"ok": True, "repaired": "REPAIRED" in out, "status": out}
    except (OSError, subprocess.SubprocessError, RuntimeError):
        return {"ok": False, "repaired": False}


def check_station_spotify_auth(timeout: float = 4.0, *, auto_repair_proxy: bool = False) -> dict:
    proxy_repaired = False
    if auto_repair_proxy:
        rep = ensure_station_soloist_proxy(timeout=max(timeout, 15.0))
        if rep.get("repaired"):
            proxy_repaired = True
            time.sleep(2.0)
    try:
        raw = _station_soloist("now --json", timeout=timeout)
        data = json.loads(raw)
        if isinstance(data, dict):
            clear_spotify_issue(mark_ready=True)
            return {"ok": True, "logged_in": True, "issue": None, "proxy_repaired": proxy_repaired}
        return {"ok": False, "logged_in": None, "error": "Некорректный ответ Spotify на колонке", "issue": get_spotify_issue(), "proxy_repaired": proxy_repaired}
    except subprocess.CalledProcessError as err:
        kind = _soloist_error_kind(err)
        if kind in SOLOIST_ISSUE_CODES:
            issue = set_spotify_issue(kind)
            return {"ok": True, "logged_in": False, "issue": issue, "proxy_repaired": proxy_repaired}
        return {"ok": False, "logged_in": None, "error": "Не удалось проверить статус Spotify на колонке", "issue": get_spotify_issue(), "proxy_repaired": proxy_repaired}
    except (OSError, ValueError, subprocess.SubprocessError, RuntimeError):
        return {"ok": False, "logged_in": None, "error": "Колонка сейчас недоступна", "issue": get_spotify_issue(), "proxy_repaired": proxy_repaired}


def _spotify_state(deadline, maximum=10.0):
    try:
        state = json.loads(_station_soloist("now --json", timeout=_time_left(deadline, maximum)))
        if isinstance(state, dict):
            clear_spotify_issue(mark_ready=True)
            return state
        return {}
    except subprocess.CalledProcessError as err:
        kind = _soloist_error_kind(err)
        if kind in SOLOIST_ISSUE_CODES:
            set_spotify_issue(kind)
        return {}
    except (OSError, ValueError, subprocess.SubprocessError, ToolBudgetExpired):
        return {}


def spotify_playback_status(timeout: float = 1.5) -> str:
    """Fast playback status check for local short voice commands ('playing' | 'paused' | '')."""
    with _SPOTIFY_ISSUE_LOCK:
        live = _LIVE_SPOTIFY_PREFLIGHT
    if not live:
        return ""
    try:
        data = json.loads(_station_soloist("now --json", timeout=timeout))
        if isinstance(data, dict):
            clear_spotify_issue(mark_ready=True)
            if data.get("is_active"):
                st = str(data.get("status") or "").lower()
                if st in ("playing", "buffering"):
                    return "playing"
                if st == "paused":
                    return "paused"
    except subprocess.CalledProcessError as err:
        kind = _soloist_error_kind(err)
        if kind in SOLOIST_ISSUE_CODES:
            set_spotify_issue(kind)
    except (OSError, ValueError, subprocess.SubprocessError, RuntimeError):
        pass
    return ""


def _verify_spotify(deadline, matches, *, window=None, cancelled=None, keep_waiting=None):
    """Read back the device state briefly. Never replay a command to verify it."""
    end = deadline if window is None else min(deadline, time.monotonic() + window)
    soft_end = min(end, time.monotonic() + 20.0) if keep_waiting else end
    state = {}
    while end - time.monotonic() > 0.05:
        if cancelled and cancelled():
            return "superseded", state
        sample = _spotify_state(end, maximum=5.0)
        if sample:
            state = sample
            if matches(state):
                return "confirmed", state
        now = time.monotonic()
        if keep_waiting and now >= soft_end and not keep_waiting(state):
            break
        time.sleep(max(0, min(0.25, end - now)))
    return ("state_unconfirmed" if state else "state_unavailable"), state


def _verify_spotify_target(deadline, uri, kind, title, artists, *, cancelled=None):
    def buffering_target(sample):
        return (sample.get("is_active") and sample.get("status") == "buffering"
                and uri in ((sample.get("context") or {}).get("uri"), (sample.get("item") or {}).get("uri")))

    outcome, state = _verify_spotify(
        deadline, lambda sample: _spotify_target_playing(sample, uri, kind, title, artists),
        cancelled=cancelled, keep_waiting=buffering_target,
    )
    if outcome == "superseded":
        return "superseded"
    if outcome == "state_unconfirmed" and buffering_target(state):
        return "buffering"
    return outcome


def _spotify_dispatch_error(error):
    kind = _soloist_error_kind(error)
    if kind in SOLOIST_ISSUE_CODES:
        set_spotify_issue(kind)
        return kind
    if isinstance(error, ToolBudgetExpired):
        return "budget_exhausted"
    if isinstance(error, (TimeoutError, subprocess.TimeoutExpired)):
        return "dispatch_unknown"
    return "command_error"


def spotify_now_playing() -> dict:
    if _LIVE_SPOTIFY_PREFLIGHT and ZC.config_exists():
        cfg = _cfg()
        if (cfg.get("spotify") or {}).get("enabled") is False:
            return {"outcome": "spotify_disabled", "error": spotify_issue_message("spotify_disabled")}
        if not (str(((cfg.get("station") or {}).get("ip")) or "").strip() or STATION_IP):
            return {"outcome": "station_not_configured", "error": spotify_issue_message("station_not_configured")}
    try:
        raw = _station_soloist("now --json", timeout=3.5)
        data = json.loads(raw)
        clear_spotify_issue(mark_ready=True)
        item = data.get("item") or {}
        dec = item.get("decorations") or {}
        title, artists = _spotify_item_identity(item)
        album = (((dec.get("parent") or {}).get("entity") or {}).get("decorations") or {}).get("identity", {}).get("name", "")
        dur_ms = ((dec.get("playback") or {}).get("duration_ms")) or 0
        pos_ms = (data.get("position") or {}).get("position_ms") or 0
        status = data.get("status") or "unknown"
        opts = data.get("options") or {}

        queue_lines = []
        try:
            qraw = _station_soloist("queue 3", timeout=2.5)
            for line in qraw.splitlines():
                s = re.sub(r"^\s*\d+\.\s*(?:\[[^\]]+\]\s*)?", "", line).strip()
                if s:
                    queue_lines.append(s)
        except Exception:
            pass

        def fmt_ms(ms):
            sec = max(0, int(ms) // 1000)
            return f"{sec // 60}:{sec % 60:02d}"

        return {
            "status": status,
            "track": title or "нет активного трека",
            "artist": ", ".join(artists) or "неизвестен",
            "album": album,
            "position": fmt_ms(pos_ms),
            "duration": fmt_ms(dur_ms),
            "volume": data.get("volume"),
            "shuffle": opts.get("shuffle"),
            "repeat": opts.get("repeat"),
            "next_in_queue": queue_lines[:3],
        }
    except Exception as e:
        kind = _soloist_error_kind(e)
        if kind in SOLOIST_ISSUE_CODES:
            issue = set_spotify_issue(kind)
            return {"outcome": kind, "error": issue["message"]}
        return {"error": f"Не удалось прочитать статус Spotify: {e}"}


def spotify_control(action: str, value: str = "", *, deadline=None) -> dict:
    action = (action or "").strip().lower()
    mapping = {
        "play": "play",
        "pause": "pause",
        "next": "next",
        "prev": "prev",
        "shuffle_on": "shuffle on",
        "shuffle_off": "shuffle off",
        "repeat_off": "repeat off",
        "repeat_track": "repeat track",
        "repeat_context": "repeat context",
    }
    command = mapping.get(action)
    if action == "volume" and value.isdecimal():
        try:
            volume = min(100, int(value))
        except ValueError:
            return {"outcome": "invalid_intent", "error": "Некорректная громкость Spotify"}
        command = f"volume {volume}"
    if command is None:
        return {"outcome": "invalid_intent", "error": "Неизвестная команда или некорректная громкость Spotify"}
    if _LIVE_SPOTIFY_PREFLIGHT and ZC.config_exists():
        cfg = _cfg()
        if (cfg.get("spotify") or {}).get("enabled") is False:
            return {"outcome": "spotify_disabled", "operation": action, "error": spotify_issue_message("spotify_disabled")}
        if not (str(((cfg.get("station") or {}).get("ip")) or "").strip() or STATION_IP):
            return {"outcome": "station_not_configured", "operation": action, "error": spotify_issue_message("station_not_configured")}
    try:
        before = _spotify_state(deadline) if action in ("next", "prev") and deadline is not None else {}
        if action == "play" and (deadline is None or deadline - time.monotonic() > 0.5):
            try:
                _station_soloist("activate", timeout=_time_left(deadline, 15.0))
            except subprocess.CalledProcessError as err:
                kind = _soloist_error_kind(err)
                if kind in SOLOIST_ISSUE_CODES:
                    issue = set_spotify_issue(kind)
                    return {"outcome": kind, "operation": action, "error": issue["message"]}
            except (OSError, subprocess.SubprocessError, ToolBudgetExpired):
                pass
        result = {"ok": True, "action": command, "operation": action, "outcome": "accepted_unverified"}
        try:
            _station_soloist(command, timeout=_time_left(deadline, 15.0))
        except (TimeoutError, subprocess.TimeoutExpired):
            if action != "pause" or deadline is None:
                raise
            # Pause is idempotent. Never repeat next, prev or play on an uncertain dispatch.
            result["dispatch_uncertain"] = True
            observed = _spotify_state(deadline, maximum=5.0)
            if observed.get("is_active") and observed.get("status") == "paused":
                return {**result, "outcome": "confirmed"}
            if deadline - time.monotonic() < 1.5:
                return {**result, "outcome": "dispatch_unknown"}
            _station_soloist("pause", timeout=_time_left(deadline, 15.0))
            result["pause_retried"] = True
        if deadline is None:
            return result

        before_uri = (before.get("item") or {}).get("uri")
        before_position = (before.get("position") or {}).get("position_ms") or 0

        def matches(state):
            if action in ("play", "pause"):
                return state.get("is_active") and state.get("status") == ("playing" if action == "play" else "paused")
            if action in ("next", "prev"):
                item_uri = (state.get("item") or {}).get("uri")
                return state.get("is_active") and before_uri and item_uri and before_uri != item_uri
            if action == "volume":
                return state.get("volume") == volume
            options = state.get("options") or {}
            if action.startswith("shuffle_"):
                return options.get("shuffle") is (action == "shuffle_on")
            return options.get("repeat") == command.split()[-1]

        if action in ("next", "prev") and not before_uri:
            return result
        # A second prev is needed only when the first demonstrably restarted the same track.
        if action == "prev" and before_position > 3500:
            state = _spotify_state(deadline)
            if matches(state):
                return {**result, "outcome": "confirmed"}
            position = (state.get("position") or {}).get("position_ms")
            if (state.get("is_active") and (state.get("item") or {}).get("uri") == before_uri
                    and isinstance(position, (int, float)) and position < 1500):
                _station_soloist("prev", timeout=_time_left(deadline, 10.0))
        result["outcome"], _ = _verify_spotify(deadline, matches, window=15.0 if action == "play" else 5.0)
        return result
    except (OSError, ValueError, TypeError, subprocess.SubprocessError, ToolBudgetExpired) as error:
        outcome = _spotify_dispatch_error(error)
        if outcome in SOLOIST_ISSUE_CODES:
            return {
                "outcome": outcome,
                "operation": action,
                "error": spotify_issue_message(outcome, (get_spotify_issue() or {}).get("device_name") or ""),
            }
        return {"outcome": outcome, "operation": action,
                "error": "Не удалось выполнить команду на колонке"}


def _spotify_web_token(timeout: float = SPOTIFY_TIMEOUT) -> str:
    tok = _cache_get("spotify_web_token", 3000)
    if tok:
        return tok
    sp_cfg = _cfg().get("spotify") or {}
    cid = str(sp_cfg.get("client_id") or "").strip()
    csec = str(sp_cfg.get("client_secret") or "").strip()
    if not (cid and csec):
        if not SPOTIFY_API_FILE.exists():
            raise RuntimeError("SPOTIFY_API_NOT_CONFIGURED")
        creds = json.loads(SPOTIFY_API_FILE.read_text(encoding="utf-8"))
        cid, csec = creds["client_id"].strip(), creds["client_secret"].strip()
    import base64
    auth = base64.b64encode(f"{cid}:{csec}".encode("utf-8")).decode("ascii")
    req = urllib.request.Request(
        "https://accounts.spotify.com/api/token",
        data=b"grant_type=client_credentials",
        headers={
            "Authorization": f"Basic {auth}",
            "Content-Type": "application/x-www-form-urlencoded",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read().decode("utf-8"))
    return _cache_set("spotify_web_token", d["access_token"])


def _spotify_play_uri(uri: str, deadline=None) -> None:
    try:
        _station_soloist(f"play {uri}", timeout=_time_left(deadline, SPOTIFY_TIMEOUT))
    except subprocess.CalledProcessError as error:
        kind = _soloist_error_kind(error)
        if kind in SOLOIST_ISSUE_CODES:
            set_spotify_issue(kind)
            raise
        # A lost SSH connection or timeout can hide a successful play.
        if error.returncode == 255 or _spotify_state(deadline).get("is_active") is not False:
            raise
        _station_soloist("activate", timeout=_time_left(deadline, SPOTIFY_TIMEOUT))
        _station_soloist(f"play {uri}", timeout=_time_left(deadline, SPOTIFY_TIMEOUT))


def _pick_spotify_item(items: list[dict], query: str, kind: str) -> dict:
    q_norm = _spotify_name(query)
    q_words = set(q_norm.split())
    want_remix = "remix" in q_norm or "ремикс" in q_norm

    def score(pair: tuple[int, dict]) -> tuple:
        idx, item = pair
        name_norm = _spotify_name(item.get("name") or "")
        artists_norm = [_spotify_name(a.get("name") or "") for a in item.get("artists") or []]
        all_words = set(name_norm.split())
        for artist in artists_norm:
            all_words.update(artist.split())
        exact_name = int(bool(q_norm) and name_norm == q_norm)
        exact_artist = int(kind == "track" and any(a and (a == q_norm or a in q_words) for a in artists_norm))
        word_hits = len(q_words & all_words)
        non_remix = int(want_remix or kind != "track" or "remix" not in name_norm)
        return (exact_name, exact_artist, word_hits, non_remix, -idx)

    return max(enumerate(items), key=score)[1]


def _playlist_rank(item, query):
    name = _spotify_name(item.get("name") or "")
    owner = item.get("owner") or {}
    artist = _spotify_name(owner.get("display_name") or "")
    q = _spotify_name(query)
    if not q or not re.fullmatch(r"spotify:playlist:[A-Za-z0-9]{22}", item.get("uri") or ""):
        return 0
    if name in (q, "this is " + q) and owner.get("id") == "spotify":
        return 4
    if artist == q and name in (q, q + " complete discography", q + " discography", q + " all songs"):
        return 3
    if name == q:
        return 2 if item["name"].strip().casefold() == query.strip().casefold() else 1
    return 0


def preferred_artist(query):
    try:
        path = PLAYLIST_CHOICES.with_name("artist_choices.json")
        entry = json.loads(path.read_text(encoding="utf-8")).get(_spotify_name(query))
        if (isinstance(entry, dict) and _spotify_name(entry.get("name", "")) == _spotify_name(query)
                and re.fullmatch(r"spotify:artist:[A-Za-z0-9]{22}", entry.get("uri", ""))):
            return {"kind": "artist", "name": entry["name"], "uri": entry["uri"], "creators": []}
    except (OSError, ValueError, AttributeError, TypeError):
        pass
    return None


def _preferred_playlist(query):
    try:
        entry = json.loads(PLAYLIST_CHOICES.read_text(encoding="utf-8")).get(_spotify_name(query))
        if not isinstance(entry, dict) or _playlist_rank(entry, query) < 3:
            return None
        return entry
    except (OSError, ValueError, AttributeError, TypeError):
        return None


def _spotify_search(q: str, kind: str, token: str, timeout: float = SPOTIFY_TIMEOUT, *, offset=0) -> list[dict]:
    params = urllib.parse.urlencode({"q": q, "type": kind, "limit": 10 if kind == "playlist" else 5, "offset": offset})
    req = urllib.request.Request(f"https://api.spotify.com/v1/search?{params}", headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=timeout) as response:
        bucket = json.load(response).get(kind + "s") or {}
    return [item for item in bucket.get("items") or [] if item]


def _spotify_lookup(query: str, kind: str, deadline) -> dict:
    q = (query or "").strip()
    if not q:
        return {"outcome": "invalid_intent", "error": "Пустой поисковый запрос"}
    kind = (kind or "track").strip().lower()
    if kind not in ("track", "artist", "album", "playlist"):
        kind = "track"
    if kind == "artist":
        artist = preferred_artist(q)
        if artist:
            return artist
    if kind == "playlist":
        preferred = _preferred_playlist(q)
        if preferred:
            return {"kind": kind, "name": preferred["name"], "uri": preferred["uri"],
                    "creators": [preferred["owner"]["display_name"]] if _playlist_rank(preferred, q) == 3 else []}
    try:
        try:
            token = _spotify_web_token(timeout=_time_left(deadline, SPOTIFY_TIMEOUT))
        except OSError:
            token = _spotify_web_token(timeout=_time_left(deadline, SPOTIFY_TIMEOUT))
    except RuntimeError as e:
        if "SPOTIFY_API_NOT_CONFIGURED" in str(e):
            msg = spotify_issue_message("not_configured")
            return {
                "not_configured": True,
                "outcome": "not_configured",
                "error": msg,
                "message": msg,
            }
        return {"outcome": "catalog_error", "error": "Не удалось получить доступ к каталогу Spotify"}
    except ToolBudgetExpired:
        return {"outcome": "budget_exhausted", "error": "Не хватило времени на поиск в Spotify"}
    except Exception:
        return {"outcome": "catalog_error", "error": "Ошибка авторизации Spotify Web API"}

    try:
        try:
            items = _spotify_search(q, kind, token, timeout=_time_left(deadline, SPOTIFY_TIMEOUT))
        except urllib.error.HTTPError as e:
            if e.code != 401:
                raise
            if _cache_get("spotify_web_token", 3000) == token:
                _CACHE.pop("spotify_web_token", None)
            token = _spotify_web_token(timeout=_time_left(deadline, SPOTIFY_TIMEOUT))
            items = _spotify_search(q, kind, token, timeout=_time_left(deadline, SPOTIFY_TIMEOUT))
        except OSError:
            items = _spotify_search(q, kind, token, timeout=_time_left(deadline, SPOTIFY_TIMEOUT))
        if kind == "playlist":
            if items and not any(_playlist_rank(item, q) for item in items):
                items = _spotify_search(q, kind, token, offset=10, timeout=_time_left(deadline, SPOTIFY_TIMEOUT))
            items = [item for item in items if _playlist_rank(item, q)]
        if not items:
            # An unrelated track is not a substitute for a requested playlist.
            if kind in ("album", "artist"):
                return _spotify_lookup(q, "track", deadline)
            return {"outcome": "no_match", "error": "В Spotify ничего не найдено по запросу"}

        chosen = (max(items, key=lambda item: _playlist_rank(item, q)) if kind == "playlist"
                  else _pick_spotify_item(items, q, kind))

        uri = chosen.get("uri", "")
        if not re.fullmatch(rf"spotify:{kind}:[A-Za-z0-9]{{22}}", uri):
            return {"outcome": "catalog_error", "error": "Каталог Spotify вернул некорректную запись"}
        name = chosen.get("name") or ""
        creators = [a["name"] for a in chosen.get("artists") or [] if a.get("name")]
        if kind == "playlist" and _playlist_rank(chosen, q) == 3:
            creators = [chosen["owner"]["display_name"]]
    except ToolBudgetExpired:
        return {"outcome": "budget_exhausted", "error": "Не хватило времени на поиск в Spotify"}
    except Exception:
        return {"outcome": "catalog_error", "error": "Ошибка поиска в каталоге Spotify"}

    return {"kind": kind, "name": name, "creators": creators, "uri": uri}


def spotify_play_search(query: str, kind: str = "track", add_to_queue: bool = False, *, deadline=None, cancelled=None) -> dict:
    normalized = (query or "").strip().casefold()
    key = ("spotify_verified", kind, normalized)
    recovery = {}
    try:
        if deadline is None:
            target = _spotify_lookup(query, kind, None)
        else:
            # Only the read is allowed to outlive the request. A late result cannot start music.
            budget = _time_left(deadline, SPOTIFY_TIMEOUT)
            target = read_with_timeout(budget, _spotify_lookup, query, kind, time.monotonic() + budget)
    except (TimeoutError, ToolBudgetExpired):
        target = {"outcome": "budget_exhausted"}
    if target.get("outcome") in ("catalog_error", "budget_exhausted") and not add_to_queue:
        cached = _cache_get(key, 6 * 3600)
        if cached and (deadline is None or deadline - time.monotonic() >= 2):
            recovery = {"recovery": "verified_cache", "initial_outcome": target["outcome"]}
            target = cached
    if "outcome" in target:
        return target
    if cancelled and cancelled():
        return {"outcome": "superseded"}
    uri, name, creators, kind = (target[k] for k in ("uri", "name", "creators", "kind"))
    result = {"ok": True, "kind": kind, "name": name, "artist": ", ".join(creators), "uri": uri, **recovery}
    try:
        if add_to_queue and kind == "track":
            _station_soloist(f"add-to-queue {uri}", timeout=_time_left(deadline, SPOTIFY_TIMEOUT))
            return {**result, "operation": "queue", "outcome": "accepted_unverified"}
        _spotify_play_uri(uri, deadline)
    except (OSError, subprocess.SubprocessError, ToolBudgetExpired) as error:
        kind = _soloist_error_kind(error)
        if kind in SOLOIST_ISSUE_CODES:
            issue = set_spotify_issue(kind)
            return {"outcome": kind, "error": issue["message"], **recovery}
        uncertain = isinstance(error, (TimeoutError, subprocess.TimeoutExpired, OSError)) or (
            isinstance(error, subprocess.CalledProcessError) and error.returncode == 255)
        if not uncertain or add_to_queue or deadline is None:
            return {"outcome": "dispatch_unknown" if uncertain else _spotify_dispatch_error(error),
                    "error": "Не удалось запустить Spotify на колонке", **recovery}
        # Read back the target below instead of sending play twice.
        result["dispatch_uncertain"] = True

    if deadline is None:
        return {**result, "operation": "play", "outcome": "accepted_unverified", "playing": False}
    outcome = _verify_spotify_target(deadline, uri, kind, name, creators, cancelled=cancelled)
    if outcome == "confirmed":
        clear_spotify_issue(mark_ready=True)
        _cache_set(key, target)
    return {**result, "operation": "play", "outcome": outcome, "playing": outcome == "confirmed"}


# ---------------- 2. YANDEX TRACKER (optional module) ----------------

def _tracker_api(path: str, body=None, timeout: float = 5.0):
    tr = _cfg().get("tracker") or {}
    token = str(tr.get("oauth_token") or "").strip()
    org_id = str(tr.get("org_id") or "").strip()
    org_type = str(tr.get("org_type") or "org").strip().lower()
    if not tr.get("enabled") or not token or not org_id:
        raise RuntimeError("Модуль Яндекс Трекера не включён или не заполнены OAuth-токен / Org ID")
    url = f"https://api.tracker.yandex.net/v3{path}"
    data = json.dumps(body).encode("utf-8") if body is not None else None
    org_header = "X-Cloud-Org-ID" if org_type == "cloud" else "X-Org-ID"
    headers = {
        "Authorization": f"OAuth {token}",
        org_header: org_id,
        "Accept-Language": "ru",
    }
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8") or "null")


def tracker_my_tasks(status_filter: str = "") -> dict:
    try:
        issues = _cache_get("tracker_mine", 45)
        if issues is None:
            raw = _tracker_api(
                "/issues/_search?perPage=100",
                body={"query": 'Assignee: me() "Status Type": !"done" "Status Type": !"cancelled" "Sort by": Updated DESC'},
                timeout=5.0,
            ) or []
            issues = [
                i for i in raw
                if (i.get("statusType") or {}).get("key") not in ("done", "cancelled")
            ]
            _cache_set("tracker_mine", issues)

        by_status = {}
        filtered = []
        sf = (status_filter or "").strip().lower()
        for it in issues:
            st = (it.get("status") or {}).get("display") or "Без статуса"
            by_status[st] = by_status.get(st, 0) + 1
            if not sf or sf in st.lower():
                proj = ((it.get("project") or {}).get("primary") or {}).get("display") or ""
                filtered.append({
                    "key": it.get("key"),
                    "project": proj,
                    "status": st,
                    "estimation": it.get("estimation") or it.get("originalEstimation") or "",
                    "summary": it.get("summary"),
                    "deadline": it.get("deadline"),
                })

        # Prioritize "В работе" first, then "Требуется информация", then rest
        order = {"в работе": 0, "требуется информация": 1, "тест внутренний": 2, "открыт": 3}
        filtered.sort(key=lambda x: order.get((x["status"] or "").lower(), 9))
        return {
            "total_open_on_me": len(issues),
            "counts_by_status": by_status,
            "top_tasks": filtered[:10],
        }
    except Exception as e:
        return {"error": f"Ошибка Яндекс Трекера: {e}"}


def tracker_issue_details(issue_key: str) -> dict:
    raw_key = (issue_key or "").strip().upper()
    default_queue = str(((_cfg().get("tracker") or {}).get("default_queue")) or "").strip().upper()
    m_full = re.search(r"([A-Z][A-Z0-9_]{1,20}-\d{1,7})", raw_key)
    if m_full:
        key = m_full.group(1)
    else:
        m_num = re.search(r"(\d{1,7})", raw_key)
        if not m_num or not default_queue:
            return {"error": f"Не распознан ключ задачи: {issue_key}. Укажи полный ключ (например PROJ-123) или задай очередь по умолчанию в настройках."}
        key = f"{default_queue}-{m_num.group(1)}"
    try:
        it = _tracker_api(f"/issues/{key}", timeout=5.0)
        comments = []
        try:
            raw_c = _tracker_api(f"/issues/{key}/comments", timeout=4.0) or []
            for c in raw_c[-2:]:
                comments.append({
                    "author": (c.get("createdBy") or {}).get("display"),
                    "text": (c.get("text") or "")[:260],
                })
        except Exception:
            pass
        return {
            "key": it.get("key"),
            "summary": it.get("summary"),
            "status": (it.get("status") or {}).get("display"),
            "priority": (it.get("priority") or {}).get("display"),
            "assignee": (it.get("assignee") or {}).get("display"),
            "author": (it.get("createdBy") or {}).get("display"),
            "deadline": it.get("deadline"),
            "description": (it.get("description") or "")[:500],
            "last_comments": comments,
        }
    except Exception as e:
        return {"error": f"Не удалось получить {key}: {e}"}


def tracker_search(query_text: str) -> dict:
    q = (query_text or "").strip()
    if not q:
        return tracker_my_tasks()
    try:
        default_queue = str(((_cfg().get("tracker") or {}).get("default_queue")) or "").strip().upper()
        if ":" in q:
            tql = q
        elif default_queue:
            safe = q.replace('"', "")
            tql = f'Queue: {default_queue} "{safe}" "Sort by": Updated DESC'
        else:
            safe = q.replace('"', "")
            tql = f'"{safe}" "Sort by": Updated DESC'
        raw = _tracker_api("/issues/_search?perPage=30", body={"query": tql}, timeout=5.0) or []
        issues = [
            i for i in raw
            if (i.get("statusType") or {}).get("key") not in ("done", "cancelled")
        ]
        return {
            "query": tql,
            "found": len(issues),
            "tasks": [
                {
                    "key": it.get("key"),
                    "status": (it.get("status") or {}).get("display"),
                    "assignee": (it.get("assignee") or {}).get("display"),
                    "summary": it.get("summary"),
                }
                for it in issues[:8]
            ],
        }
    except Exception as e:
        return {"error": f"Ошибка поиска в Трекере: {e}"}


# ---------------- 3. GITLAB CI (optional module) ----------------

def project_status(project: str = "", check_ci: bool = True) -> dict:
    return _call_gitlab("gitlab_project_overview", project)


# ---------------- 4. PC CONTROL (Browser, Apps, Volume, Status, Notes) ----------------

def mac_open_youtube(query: str = "") -> dict:
    q = (query or "").strip()
    if q:
        url = "https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(q)
    else:
        url = "https://www.youtube.com/"
    res = ZP.open_url(url)
    if res.get("ok"):
        res["query"] = q
    return res


SITE_BOOKMARKS = [
    # (aliases, home_url, search_url_template_or_None)
    (["appstoreconnect", "app store connect", "апп стор коннект", "testflight", "тестфлайт"],
     "https://appstoreconnect.apple.com/", None),
    (["google play console", "play console", "плей консоль", "google play"],
     "https://play.google.com/console/", None),
    (["rustore", "рустор"],
     "https://console.rustore.ru/", None),
    (["firebase", "файрбейз"],
     "https://console.firebase.google.com/", None),
    (["figma", "фигма", "макеты"],
     "https://www.figma.com/", None),
    (["календарь", "яндекс календарь", "calendar"],
     "https://calendar.yandex.ru/", None),
    (["почта", "яндекс почта", "mail"],
     "https://mail.yandex.ru/", None),
    (["диск", "яндекс диск", "disk"],
     "https://disk.yandex.ru/", None),
    (["github", "гитхаб", "гит хаб"],
     "https://github.com/", "https://github.com/search?q={q}"),
    (["pub.dev", "pub dev"],
     "https://pub.dev/", "https://pub.dev/packages?q={q}"),
    (["ai studio", "google ai studio", "gemini studio"],
     "https://aistudio.google.com/", None),
    (["chatgpt", "чат гпт", "чатгпт"],
     "https://chatgpt.com/", None),
    (["youtube", "ютуб", "ютюб"],
     "https://www.youtube.com/", "https://www.youtube.com/results?search_query={q}"),
    (["ozon", "озон"],
     "https://www.ozon.ru/", "https://www.ozon.ru/search/?text={q}"),
    (["wildberries", "вайлдберриз", "вб", "wb"],
     "https://www.wildberries.ru/", "https://www.wildberries.ru/catalog/0/search.aspx?search={q}"),
    (["яндекс маркет", "маркет", "yandex market"],
     "https://market.yandex.ru/", "https://market.yandex.ru/search?text={q}"),
    (["авито", "avito"],
     "https://www.avito.ru/", "https://www.avito.ru/?q={q}"),
    (["хабр", "habr"],
     "https://habr.com/ru/", "https://habr.com/ru/search/?q={q}"),
    (["кинопоиск", "kinopoisk"],
     "https://www.kinopoisk.ru/", "https://www.kinopoisk.ru/index.php?kp_query={q}"),
    (["википедия", "wikipedia", "википедию"],
     "https://ru.wikipedia.org/", "https://ru.wikipedia.org/w/index.php?search={q}"),
    (["переводчик", "translate", "яндекс переводчик"],
     "https://translate.yandex.ru/", "https://translate.yandex.ru/?text={q}"),
    (["карты", "яндекс карты", "maps"],
     "https://yandex.ru/maps/", "https://yandex.ru/maps/?text={q}"),
    (["google", "гугл"],
     "https://www.google.com/", "https://www.google.com/search?q={q}"),
    (["яндекс", "yandex"],
     "https://ya.ru/", "https://ya.ru/search/?text={q}"),
    (["twitch", "твич"],
     "https://www.twitch.tv/", "https://www.twitch.tv/search?term={q}"),
    (["reddit", "реддит"],
     "https://www.reddit.com/", "https://www.reddit.com/search/?q={q}"),
]


def _all_bookmarks() -> list[tuple[list[str], str, str | None]]:
    items = list(SITE_BOOKMARKS)
    cfg = _cfg()
    if _tracker_enabled():
        items.append((
            ["трекер", "яндекс трекер", "tracker", "мои задачи", "список задач", "задачи"],
            "https://tracker.yandex.ru/pages/my",
            "https://tracker.yandex.ru/issues?query={q}",
        ))
    gl_host = str(((cfg.get("gitlab") or {}).get("host")) or "").strip().rstrip("/")
    if _gitlab_enabled() and gl_host:
        items.append((
            ["гитлаб", "gitlab", "гит лаб"],
            f"https://{gl_host}/",
            f"https://{gl_host}/search?search={{q}}",
        ))
    for bm in ((cfg.get("pc_control") or {}).get("bookmarks") or []):
        if not isinstance(bm, dict):
            continue
        url = str(bm.get("url") or "").strip()
        aliases = bm.get("aliases") or ([bm.get("name")] if bm.get("name") else [])
        aliases = [str(a).strip().lower() for a in aliases if str(a).strip()]
        if url and aliases:
            items.append((aliases, url, bm.get("search_url") or None))
    return items


def mac_open_url(url: str) -> dict:
    return ZP.open_url(url)


def mac_open_site(site: str, query: str = "", section: str = "") -> dict:
    """Open a named service, optional Tracker issue/GitLab project, marketplace search, or URL in default browser."""
    raw = (site or "").strip()
    q = (query or "").strip()
    sec = (section or "").strip().lower()
    low = raw.lower()

    if not raw:
        return {"error": "Не указан сайт для открытия"}

    # 1. Direct URL
    if re.match(r"^https?://", raw, re.I) or (re.match(r"^[a-z0-9.-]+\.[a-z]{2,}(/.*)?$", low) and " " not in low):
        return ZP.open_url(raw)

    # 2. Optional Yandex Tracker issue (configured default_queue)
    if _tracker_enabled():
        default_queue = str(((_cfg().get("tracker") or {}).get("default_queue")) or "").strip().upper()
        m_full = re.search(r"([a-z][a-z0-9_]{1,20}-\d{1,7})", low)
        if m_full:
            return ZP.open_url(f"https://tracker.yandex.ru/{m_full.group(1).upper()}")
        if default_queue:
            m_q = re.search(rf"{re.escape(default_queue.lower())}[\s-]*(\d{{1,7}})", low)
            if m_q:
                return ZP.open_url(f"https://tracker.yandex.ru/{default_queue}-{m_q.group(1)}")

    # 3. Optional GitLab project / pipelines / MRs directly
    gl_host = str(((_cfg().get("gitlab") or {}).get("host")) or "").strip().rstrip("/")
    if _gitlab_enabled() and gl_host and (
        re.search(r"гитлаб|gitlab|пайплайн|мерж|\bмр\b|репозитор", low) or sec in ("pipelines", "mrs", "merge_requests", "commits")
    ):
        resolved = _call_gitlab("resolve_project", f"{raw} {q}", False)
        if isinstance(resolved, tuple):
            _, name, path = resolved
            suffix = ""
            if sec == "pipelines" or "пайплайн" in low:
                suffix = "/-/pipelines"
            elif sec in ("mrs", "merge_requests") or re.search(r"мерж|\bмр\b", low):
                suffix = "/-/merge_requests"
            elif sec == "commits" or "коммит" in low:
                suffix = "/-/commits"
            url = f"https://{gl_host}/{path}{suffix}"
            res = ZP.open_url(url)
            if res.get("ok"):
                res["project"] = name
            return res

    # 4. Known bookmarks (longest matching alias wins)
    best = None
    best_len = 0
    for aliases, home_url, search_tpl in _all_bookmarks():
        for a in aliases:
            if a == low or a in low:
                if len(a) > best_len:
                    best = (home_url, search_tpl)
                    best_len = len(a)
    if best:
        home_url, search_tpl = best
        if q and search_tpl:
            url = search_tpl.format(q=urllib.parse.quote_plus(q))
        else:
            url = home_url
        res = ZP.open_url(url)
        if res.get("ok"):
            res.update({"site": raw, "query": q})
        return res

    # 5. Unknown site -> try quick web search to get official URL, else Google search
    ws = web_search(f"{raw} {q}".strip(), max_results=2)
    results = ws.get("results") or []
    if results and results[0].get("url"):
        url = results[0]["url"]
        res = ZP.open_url(url)
        if res.get("ok"):
            res["title"] = results[0].get("title", "")
        return res
    fallback_url = "https://www.google.com/search?q=" + urllib.parse.quote_plus(f"{raw} {q}".strip())
    return ZP.open_url(fallback_url)


def mac_open_app(app_name: str) -> dict:
    return ZP.open_app(app_name)


def mac_volume(action: str, level: int = None) -> dict:
    return ZP.pc_volume(action, level)


def mac_status() -> dict:
    return ZP.pc_status()


def mac_power(action: str) -> dict:
    return ZP.pc_power(action)


def jarvis_notes(action: str, text: str = "") -> dict:
    notes = []
    if NOTES_FILE.exists():
        try:
            notes = json.loads(NOTES_FILE.read_text(encoding="utf-8"))
        except Exception:
            notes = []
    a = (action or "list").strip().lower()
    if a == "add" and text.strip():
        now = datetime.datetime.now(TZ).strftime("%d.%m %H:%M")
        notes.append({"time": now, "text": text.strip()})
        NOTES_FILE.write_text(json.dumps(notes, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"ok": True, "added": text.strip(), "total": len(notes)}
    if a == "clear":
        NOTES_FILE.write_text("[]", encoding="utf-8")
        return {"ok": True, "cleared": True}
    return {"total": len(notes), "notes": notes[-10:]}


def _load_reminders() -> list[dict]:
    if not REMINDERS_FILE.exists():
        return []
    try:
        data = json.loads(REMINDERS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_reminders(items: list[dict]):
    tmp = REMINDERS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, REMINDERS_FILE)


def _parse_remind_at(remind_at: str, in_minutes, now: datetime.datetime) -> datetime.datetime | None:
    if in_minutes is not None:
        try:
            mins = float(in_minutes)
            if mins > 0:
                return now + datetime.timedelta(minutes=mins)
        except Exception:
            pass
    s = (remind_at or "").strip()
    if not s:
        return None
    m_hm = re.fullmatch(r"(\d{1,2}):(\d{2})", s)
    if m_hm:
        hh, mm = int(m_hm.group(1)), int(m_hm.group(2))
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            cand = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
            if cand <= now:
                cand += datetime.timedelta(days=1)
            return cand
        return None
    try:
        dt = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=TZ)
        else:
            dt = dt.astimezone(TZ)
        return dt
    except Exception:
        return None


def _fmt_remind_when(dt: datetime.datetime, now: datetime.datetime) -> str:
    hhmm = dt.strftime("%H:%M")
    if dt.date() == now.date():
        return f"сегодня в {hhmm}"
    if dt.date() == (now.date() + datetime.timedelta(days=1)):
        return f"завтра в {hhmm}"
    return f"{dt.strftime('%d.%m')} в {hhmm}"


def jarvis_reminders(action: str, text: str = "", remind_at: str = "", in_minutes=None) -> dict:
    """Create, list, delete, or clear background reminders (spoken on speaker + sent to Telegram at exact time)."""
    now = datetime.datetime.now(TZ)
    items = _load_reminders()
    act = (action or "list").strip().lower()

    if act == "add":
        clean_text = (text or "").strip()
        if not clean_text:
            return {"error": "Не указан текст напоминания"}
        target = _parse_remind_at(remind_at, in_minutes, now)
        if target is None:
            return {"error": "Не удалось распознать время напоминания — передай remind_at (YYYY-MM-DDTHH:MM или HH:MM) или in_minutes"}
        if target <= now - datetime.timedelta(seconds=30):
            return {"error": f"Указанное время ({target.strftime('%d.%m %H:%M')}) уже прошло"}
        rem = {
            "id": f"r{int(time.time() * 1000)}",
            "text": clean_text,
            "remind_at": target.isoformat(),
            "created_at": now.isoformat(),
            "fired": False,
        }
        items.append(rem)
        _save_reminders(items)
        return {
            "ok": True,
            "id": rem["id"],
            "text": clean_text,
            "when": _fmt_remind_when(target, now),
            "remind_at": rem["remind_at"],
            "delivery": "голосом на колонке + в Telegram",
        }

    if act == "list":
        active = []
        for r in items:
            if r.get("fired"):
                continue
            try:
                dt = datetime.datetime.fromisoformat(r["remind_at"]).astimezone(TZ)
            except Exception:
                continue
            active.append({"text": r["text"], "when": _fmt_remind_when(dt, now), "remind_at": r["remind_at"]})
        active.sort(key=lambda x: x["remind_at"])
        return {"count": len(active), "reminders": active}

    if act == "delete":
        q = (text or "").strip().lower()
        removed = []
        kept = []
        for r in items:
            if not r.get("fired") and (not q or q in (r.get("text") or "").lower()):
                removed.append(r.get("text"))
            else:
                kept.append(r)
        if not removed and q:
            return {"error": f"Не нашёл активное напоминание про «{text}»"}
        _save_reminders(kept)
        return {"ok": True, "removed": removed}

    if act == "clear":
        kept = [r for r in items if r.get("fired")]
        _save_reminders(kept)
        return {"ok": True, "cleared": True}

    return {"error": f"Неизвестное действие напоминаний: {action}"}


# ---------------- 5. WEATHER & CURRENCY ----------------

WMO_RU = {
    0: "ясно", 1: "преимущественно ясно", 2: "переменная облачность", 3: "пасмурно",
    45: "туман", 48: "изморозь", 51: "слабая морось", 53: "морось", 55: "сильная морось",
    61: "небольшой дождь", 63: "дождь", 65: "сильный дождь",
    71: "небольшой снег", 73: "снег", 75: "сильный снег", 77: "снежные зёрна",
    80: "ливень", 85: "снегопад", 95: "гроза",
}


def get_weather(city: str = "") -> dict:
    target_city = (city or "").strip() or _default_city()
    cached = _cache_get(f"weather:{target_city.lower()}", 300)
    if cached is not None:
        return cached
    try:
        lat, lon, label = 55.7558, 37.6173, target_city
        gurl = "https://geocoding-api.open-meteo.com/v1/search?count=1&language=ru&name=" + urllib.parse.quote(target_city)
        with urllib.request.urlopen(gurl, timeout=3.5) as r:
            gd = json.loads(r.read().decode("utf-8"))
            if gd.get("results"):
                hit = gd["results"][0]
                lat, lon, label = hit["latitude"], hit["longitude"], hit.get("name", target_city)
        tz_name = str(((_cfg().get("assistant") or {}).get("timezone")) or "Europe/Moscow").strip()
        url = (
            f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}"
            "&current=temperature_2m,apparent_temperature,weather_code,wind_speed_10m"
            "&daily=temperature_2m_max,temperature_2m_min,weather_code"
            f"&timezone={urllib.parse.quote(tz_name)}&forecast_days=2"
        )
        with urllib.request.urlopen(url, timeout=4.0) as r:
            d = json.loads(r.read().decode("utf-8"))
        cur = d.get("current") or {}
        daily = d.get("daily") or {}
        res = {
            "city": label,
            "temp_c": round(cur.get("temperature_2m", 0)),
            "feels_like_c": round(cur.get("apparent_temperature", 0)),
            "condition": WMO_RU.get(cur.get("weather_code"), "облачно"),
            "wind_kmh": round(cur.get("wind_speed_10m", 0)),
            "today_min_max": [round(daily["temperature_2m_min"][0]), round(daily["temperature_2m_max"][0])] if daily.get("temperature_2m_min") else None,
            "tomorrow_min_max": [round(daily["temperature_2m_min"][1]), round(daily["temperature_2m_max"][1])] if daily.get("temperature_2m_min") and len(daily["temperature_2m_min"]) > 1 else None,
        }
        return _cache_set(f"weather:{target_city.lower()}", res)
    except Exception as e:
        return {"error": f"Не удалось получить погоду: {e}"}


def get_currency_rates() -> dict:
    cached = _cache_get("currency", 300)
    if cached is not None:
        return cached
    res = {}
    try:
        with urllib.request.urlopen("https://www.cbr-xml-daily.ru/daily_json.js", timeout=4.0) as r:
            d = json.loads(r.read().decode("utf-8"))
        v = d.get("Valute") or {}
        if "USD" in v:
            res["USD_RUB"] = round(v["USD"]["Value"], 2)
        if "EUR" in v:
            res["EUR_RUB"] = round(v["EUR"]["Value"], 2)
        if "CNY" in v:
            res["CNY_RUB"] = round(v["CNY"]["Value"], 2)
    except Exception as e:
        res["cbr_error"] = str(e)
    try:
        with urllib.request.urlopen("https://api.binance.com/api/v3/ticker/price?symbol=BTCUSDT", timeout=3.0) as r:
            b = json.loads(r.read().decode("utf-8"))
            res["BTC_USD"] = round(float(b["price"]))
    except Exception:
        pass
    return _cache_set("currency", res)


# ---------------- 5b. WEB SEARCH (Brave -> Bing via ddgs, ~1.2s) ----------------

def _clean_search_query(q: str) -> str:
    s = (q or "").strip()
    s = re.sub(
        r"^(?:алиса|джарвис)?[,\s]*(?:пожалуйста[,\s]*)?"
        r"(?:поищи|найди(?:\s+в\s+(?:интернете|сети|гугле))?|погугли|загугли|пробей|узнай(?:\s+в\s+интернете)?|посмотри(?:\s+в\s+интернете)?)"
        r"[,\s]*(?:пожалуйста[,\s]*)?",
        "",
        s,
        flags=re.I,
    ).strip(" ,.?!:")
    return s or q.strip()


def web_search(query: str, max_results: int = 5) -> dict:
    clean = _clean_search_query(query)
    if not clean:
        return {"error": "Пустой запрос"}
    cached = _cache_get(f"web:{clean.lower()}", 300)
    if cached is not None:
        _remember_web_search(clean, cached.get("results") or [])
        return cached
    try:
        from ddgs import DDGS
    except ImportError:
        return {"error": "Модуль ddgs не установлен в окружении"}

    low = clean.lower()
    is_news = bool(re.search(r"новост|случил|происшеств|пишут", low))
    if is_news:
        items = []
        try:
            news_q = re.sub(r"\b(?:новости|новостей|сегодня|свежие|последние|рассказывай|расскажи|что|чё|че|какие|пишут|в|на|про|интернете|и|там)\b", " ", clean, flags=re.I)
            news_q = re.sub(r"[^\wА-Яа-яЁё\s-]", " ", news_q)
            news_q = re.sub(r"\s+", " ", news_q).strip()
            if re.search(r"\bгород[ае]?\b|местн", low):
                news_q = _default_city()
            elif not news_q:
                news_q = "Россия мир"
            raw_news = list(DDGS(timeout=4).news(news_q, region="ru-ru", max_results=6))
            seen_u = set()
            for r in raw_news:
                u = (r.get("url") or "").strip()
                if u and u not in seen_u:
                    seen_u.add(u)
                    items.append({
                        "title": (r.get("title") or "")[:140],
                        "url": u[:300],
                        "date": (r.get("date") or "")[:16],
                        "snippet": (r.get("body") or "")[:240],
                    })
        except Exception:
            pass
        if items:
            items = items[:6]
            _remember_web_search(clean, items)
            return _cache_set(f"web:{clean.lower()}", {"query": clean, "backend": "news", "results": items})

    last_err = None
    for backend in ("bing", "brave"):
        try:
            raw = list(DDGS(timeout=4).text(clean, region="ru-ru", max_results=max_results, backend=backend))
            if raw:
                items = []
                for r in raw[:max_results]:
                    href = (r.get("href") or "").strip()
                    item = {
                        "title": (r.get("title") or "")[:120],
                        "snippet": (r.get("body") or "")[:280],
                    }
                    if href.startswith(("http://", "https://")):
                        item["url"] = href[:300]
                    items.append(item)
                _remember_web_search(clean, items)
                return _cache_set(f"web:{clean.lower()}", {"query": clean, "backend": backend, "results": items})
        except Exception as e:
            last_err = e
    return {"error": f"Поиск не дал результатов ({last_err})", "query": clean}


# ---------------- 6. TELEGRAM (Telethon read-only if authorized) ----------------

def telegram_unread(sender_filter: str = "", mode: str = "overview") -> dict:
    tg_p = _cfg().get("telegram_personal") or {}
    if not (tg_p.get("enabled") and tg_p.get("api_id") and tg_p.get("api_hash")) and not (TG_SESSION.exists() and TG_CREDS.exists()):
        return {
            "not_configured": True,
            "message": (
                "Личный Telegram пока не подключён. "
                "Укажи api_id и api_hash с my.telegram.org в настройках и выполни первичную авторизацию, "
                "после чего я смогу читать непрочитанные в режиме только для чтения."
            ),
        }
    try:
        helper = BASE_DIR / "tg_reader.py"
        if not helper.exists():
            return {"error": "Не найден tg_reader.py"}
        tg_py = BASE_DIR / "tg_venv" / "bin" / "python"
        py = str(tg_py) if tg_py.exists() else "python3"
        valid_mode = mode if mode in ("overview", "awaiting_reply", "chat", "my_recent") else "overview"
        if sender_filter and valid_mode == "overview":
            valid_mode = "chat"
        cmd = [py, str(helper), "--mode", valid_mode]
        if sender_filter:
            cmd.extend(["--query", sender_filter])
        out = subprocess.check_output(cmd, text=True, stderr=subprocess.STDOUT, timeout=7.0)
        return json.loads(out)
    except Exception as e:
        return {"error": f"Ошибка чтения Telegram: {e}"}


# ---------------- TOOL SCHEMAS & DISPATCHER ----------------

TOOL_GROUPS = {
    "spotify": [
        {
            "type": "function",
            "function": {
                "name": "spotify_play_search",
                "description": "Найти и СРАЗУ ВКЛЮЧИТЬ в Spotify на колонке конкретную песню, трек, исполнителя, альбом или плейлист по названию (или добавить в очередь).",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "Название трека, исполнителя, альбома или плейлиста (например 'Spanish Sahara Foals', 'Bon Iver', 'Кино Группа крови')"},
                        "fallback_query": {"type": "string", "description": "Если есть вариант, сразу дай запасное написание того же запроса для пустой выдачи Spotify. Сохрани артиста, название и версию. Для тематического плейлиста допустим английский синоним."},
                        "kind": {"type": "string", "enum": ["track", "artist", "album", "playlist"], "description": "Тип поиска: track для песни, artist для исполнителя, album для альбома, playlist для плейлиста"},
                        "add_to_queue": {"type": "boolean", "description": "true если просили добавить в очередь, false если включить сразу"},
                    },
                    "required": ["query"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "spotify_now_playing",
                "description": "Узнать, какой трек, исполнитель и альбом реально сейчас играют в Spotify на колонке, статус и следующие треки в очереди.",
                "parameters": {"type": "object", "properties": {}},
            },
        },
        {
            "type": "function",
            "function": {
                "name": "spotify_control",
                "description": "Управление Spotify на колонке: play, pause, next, prev, shuffle_on, shuffle_off, repeat_off, repeat_track, repeat_context, volume.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "action": {"type": "string", "enum": ["play", "pause", "next", "prev", "shuffle_on", "shuffle_off", "repeat_off", "repeat_track", "repeat_context", "volume"]},
                        "value": {"type": "string", "description": "Громкость 0-100 для action=volume"},
                    },
                    "required": ["action"],
                },
            },
        },
    ],
    "work": [
        {
            "type": "function",
            "function": {
                "name": "tracker_my_tasks",
                "description": "Показать количество и список незакрытых задач пользователя в Яндекс Трекере.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "status_filter": {"type": "string", "description": "Необязательный фильтр по статусу, например 'В работе', 'Открыт', 'Требуется информация'"},
                    },
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "tracker_issue_details",
                "description": "Получить подробности конкретной задачи из Яндекс Трекера по ключу (например PROJ-123).",
                "parameters": {
                    "type": "object",
                    "properties": {"issue_key": {"type": "string", "description": "Ключ или номер задачи"}},
                    "required": ["issue_key"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "tracker_search",
                "description": "Поиск открытых задач в Яндекс Трекере по ключевому слову или TQL-запросу.",
                "parameters": {
                    "type": "object",
                    "properties": {"query_text": {"type": "string"}},
                    "required": ["query_text"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "gitlab_pipelines",
                "description": "Показать актуальный статус пайплайнов и джоб в подключённом GitLab для конкретного проекта или по всем проектам.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "project": {"type": "string", "description": "Имя проекта или пусто для всех проектов"},
                        "limit": {"type": "integer", "description": "Сколько последних пайплайнов вернуть (по умолчанию 4)"},
                    },
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "gitlab_merge_requests",
                "description": "Показать открытые или недавно вмерженные Merge Request (MR) в подключённом GitLab.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "project": {"type": "string", "description": "Имя проекта или пусто для всех проектов"},
                        "state": {"type": "string", "enum": ["opened", "merged", "all"], "description": "opened (открытые) или merged (вмерженные)"},
                        "limit": {"type": "integer"},
                    },
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "gitlab_project_overview",
                "description": "Срез состояния проекта в GitLab: последние вмерженные MR, коммиты, теги/релизы, открытые MR и последний пайплайн.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "project": {"type": "string", "description": "Имя проекта в GitLab"},
                    },
                    "required": ["project"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "gitlab_search_feature",
                "description": "Проверить по коду и Merge Request проекта в GitLab, реализована ли конкретная функциональность.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "project": {"type": "string", "description": "Имя проекта"},
                        "query": {"type": "string", "description": "Ключевое слово для поиска"},
                        "alt_query": {"type": "string", "description": "Альтернативное ключевое слово"},
                    },
                    "required": ["project", "query"],
                },
            },
        },
    ],
    "mac": [
        {
            "type": "function",
            "function": {
                "name": "mac_open_youtube",
                "description": "Открыть YouTube на компьютере (главную или сразу поиск по запросу).",
                "parameters": {
                    "type": "object",
                    "properties": {"query": {"type": "string", "description": "Что найти на YouTube (пусто = открыть главную)"}},
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "mac_open_url",
                "description": (
                    "Открыть конкретный URL (https://...) в браузере на компьютере. "
                    "Используй для открытия ссылок на статьи/страницы из недавнего поиска или диалога."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {"url": {"type": "string", "description": "Полный реальный https:// URL"}},
                    "required": ["url"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "mac_open_site",
                "description": (
                    "Открыть любой сайт, сервис, поиск на маркетплейсе или URL в браузере на компьютере. "
                    "Поддерживает популярные сайты (YouTube, Ozon, Wildberries, Кинопоиск, Хабр, GitHub, Figma, Google, Яндекс и т.д.) "
                    "и пользовательские закладки из настроек."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "site": {"type": "string", "description": "Название сервиса, сайта или проекта"},
                        "query": {"type": "string", "description": "Необязательный поисковый запрос на этом сайте"},
                        "section": {"type": "string", "enum": ["", "pipelines", "mrs", "commits"], "description": "Для GitLab: раздел проекта"},
                    },
                    "required": ["site"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "mac_open_app",
                "description": "Открыть приложение на компьютере (Telegram, Spotify, Yandex, Chrome, Firefox, Discord, VS Code, Terminal, Calculator).",
                "parameters": {
                    "type": "object",
                    "properties": {"app_name": {"type": "string"}},
                    "required": ["app_name"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "mac_volume",
                "description": "Управлять громкостью компьютера: get, up, down, set, mute, unmute.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "action": {"type": "string", "enum": ["get", "up", "down", "set", "mute", "unmute"]},
                        "level": {"type": "integer", "description": "Уровень 0-100 для action=set"},
                    },
                    "required": ["action"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "mac_status",
                "description": "Узнать статус компьютера: питание/батарея, свободное место на диске, ОС.",
                "parameters": {"type": "object", "properties": {}},
            },
        },
        {
            "type": "function",
            "function": {
                "name": "mac_power",
                "description": "Выключить/заблокировать экран компьютера (sleep_display) или перевести в сон (sleep).",
                "parameters": {
                    "type": "object",
                    "properties": {"action": {"type": "string", "enum": ["sleep_display", "sleep"]}},
                    "required": ["action"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "jarvis_notes",
                "description": "Голосовые заметки БЕЗ времени напоминания: добавить (add), прочитать список (list) или очистить (clear).",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "action": {"type": "string", "enum": ["add", "list", "clear"]},
                        "text": {"type": "string", "description": "Текст заметки для action=add"},
                    },
                    "required": ["action"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "jarvis_reminders",
                "description": (
                    "Фоновые напоминания на точное время или через N минут: срабатывают автоматически голосом на колонке и пушем в Telegram. "
                    "Используй когда пользователь говорит «напомни в 5 часов дня...», «напомни через 20 минут...», «напомни завтра в 10 утра...», "
                    "«какие у меня напоминания», «удали напоминание про...»."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "action": {"type": "string", "enum": ["add", "list", "delete", "clear"]},
                        "text": {"type": "string", "description": "О чём напомнить или ключевое слово для delete"},
                        "remind_at": {"type": "string", "description": "Точное время в часовом поясе пользователя: 'YYYY-MM-DDTHH:MM' или 'HH:MM'"},
                        "in_minutes": {"type": "number", "description": "Через сколько минут напомнить"},
                    },
                    "required": ["action"],
                },
            },
        },
    ],
    "telegram": [
        {
            "type": "function",
            "function": {
                "name": "telegram_unread",
                "description": (
                    "Прочитать личный Telegram пользователя (read-only, не помечая прочитанным): "
                    "непрочитанные сообщения, чаты где ждут ответа (даже уже прочитанные, если последнее сообщение входящее), "
                    "переписку с конкретным человеком/чатом (включая мои сообщения) и мои недавние сообщения."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "sender_filter": {"type": "string", "description": "Необязательный фильтр по имени собеседника, @username или названию чата"},
                        "mode": {
                            "type": "string",
                            "enum": ["overview", "awaiting_reply", "chat", "my_recent"],
                            "description": "Режим: overview (непрочитанные + где ждут ответа), awaiting_reply (кому нужно ответить), chat (история с собеседником по sender_filter), my_recent (мои недавние сообщения)",
                        },
                    },
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "telegram_send_digest",
                "description": "Отправить пользователю прямо сейчас в Telegram-бот полную сводку: погоду, встречи на сегодня, активные задачи из Трекера (без 'Требуется информация') и заметки.",
                "parameters": {"type": "object", "properties": {}},
            },
        },
        {
            "type": "function",
            "function": {
                "name": "telegram_send_message",
                "description": (
                    "Отправить пользователю в Telegram-бот компактное, полезное сообщение в свободной форме: "
                    "выжимку из разговора, интересные факты, статьи, подборку ссылок, рецепт, команды или заметку. "
                    "Сам реши, что оставить, а что отбросить, и как лучше оформить. "
                    "ВАЖНО: будь лаконичен — 3–5 коротких пунктов или 2–3 абзаца (ориентир 300–700 символов, никогда не шли простыни). "
                    "В links передавай до 3–4 самых полезных РЕАЛЬНЫХ URL из результатов поиска или диалога — никогда не выдумывай ссылки."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "title": {
                            "type": "string",
                            "description": "Короткий заголовок с уместным эмодзи (необязательно, до 80 символов)",
                        },
                        "body": {
                            "type": "string",
                            "description": "Основной текст: лаконично, тезисами (через «- ») или короткими абзацами, без воды",
                        },
                        "links": {
                            "type": "array",
                            "description": "Опциональный список реальных ссылок (до 5 штук)",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "label": {"type": "string", "description": "Короткое название ссылки/статьи"},
                                    "url": {"type": "string", "description": "Полный реальный https:// URL"},
                                },
                                "required": ["label", "url"],
                            },
                        },
                    },
                    "required": ["body"],
                },
            },
        },
    ],
    "info": [
        {
            "type": "function",
            "function": {
                "name": "get_weather",
                "description": "Узнать актуальную погоду и прогноз на сегодня и завтра.",
                "parameters": {
                    "type": "object",
                    "properties": {"city": {"type": "string", "description": "Город (пусто = город из настроек)"}},
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "get_currency_rates",
                "description": "Узнать актуальные курсы USD, EUR, CNY к рублю и курс Bitcoin (BTC).",
                "parameters": {"type": "object", "properties": {}},
            },
        },
        {
            "type": "function",
            "function": {
                "name": "web_search",
                "description": "Поиск актуальной информации в интернете (цены, туры, билеты, новости, спорт, факты 2026 года).",
                "parameters": {
                    "type": "object",
                    "properties": {"query": {"type": "string", "description": "Поисковый запрос на русском или английском"}},
                    "required": ["query"],
                },
            },
        },
    ],
    "calendar": [
        {
            "type": "function",
            "function": {
                "name": "calendar_schedule",
                "description": "Показать встречи из рабочего Яндекс Календаря на сегодня, завтра, ближайшую неделю или ближайшие встречи.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "scope": {"type": "string", "enum": ["today", "tomorrow", "week", "upcoming"], "description": "Период: today, tomorrow, week или upcoming"},
                    },
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "calendar_open_meeting_link",
                "description": "Открыть в браузере на Маке ссылку (Телемост/Meet/Zoom) на текущую или ближайшую рабочую встречу из календаря.",
                "parameters": {"type": "object", "properties": {}},
            },
        },
    ],
}

DISPATCH = {
    "spotify_play_search": lambda a: spotify_play_search(a.get("query", ""), a.get("kind", "track"),
                                                         bool(a.get("add_to_queue", False)),
                                                         deadline=a.get("_deadline"), cancelled=a.get("_cancelled")),
    "spotify_now_playing": lambda a: spotify_now_playing(),
    "spotify_control": lambda a: spotify_control(a.get("action", ""), str(a.get("value", "")), deadline=a.get("_deadline")),
    "tracker_my_tasks": lambda a: tracker_my_tasks(a.get("status_filter", "")),
    "tracker_issue_details": lambda a: tracker_issue_details(a.get("issue_key", "")),
    "tracker_search": lambda a: tracker_search(a.get("query_text", "")),
    "project_status": lambda a: _call_gitlab("gitlab_project_overview", a.get("project", "")),
    "gitlab_pipelines": lambda a: _call_gitlab("gitlab_pipelines", a.get("project", ""), int(a.get("limit") or 4)),
    "gitlab_merge_requests": lambda a: _call_gitlab("gitlab_merge_requests", a.get("project", ""), a.get("state", "opened"), int(a.get("limit") or 8)),
    "gitlab_project_overview": lambda a: _call_gitlab("gitlab_project_overview", a.get("project", "")),
    "gitlab_search_feature": lambda a: _call_gitlab("gitlab_search_feature", a.get("project", ""), a.get("query", ""), a.get("alt_query", "")),
    "mac_open_youtube": lambda a: mac_open_youtube(a.get("query", "")),
    "mac_open_url": lambda a: mac_open_url(a.get("url", "")),
    "mac_open_site": lambda a: mac_open_site(a.get("site", ""), a.get("query", ""), a.get("section", "")),
    "mac_open_app": lambda a: mac_open_app(a.get("app_name", "")),
    "mac_volume": lambda a: mac_volume(a.get("action", "get"), a.get("level")),
    "mac_status": lambda a: mac_status(),
    "mac_power": lambda a: mac_power(a.get("action", "")),
    "jarvis_notes": lambda a: jarvis_notes(a.get("action", "list"), a.get("text", "")),
    "jarvis_reminders": lambda a: jarvis_reminders(a.get("action", "list"), a.get("text", ""), a.get("remind_at", ""), a.get("in_minutes")),
    "telegram_unread": lambda a: telegram_unread(a.get("sender_filter", ""), a.get("mode", "overview")),
    "telegram_send_digest": lambda a: _call_digest(a.get("_deadline")),
    "telegram_send_message": lambda a: _call_send_message(a.get("title", ""), a.get("body", ""), a.get("links") or [],
                                                          deadline=a.get("_deadline"), require_link=a.get("_require_link", False)),
    "telegram_send_text": lambda a: _call_send_message("", a.get("text", ""), []),
    "get_weather": lambda a: get_weather(a.get("city", "")),
    "get_currency_rates": lambda a: get_currency_rates(),
    "web_search": lambda a: web_search(a.get("query", "")),
    "calendar_schedule": lambda a: _call_calendar("get_schedule", a.get("scope", "upcoming")),
    "calendar_open_meeting_link": lambda a: _call_calendar("open_next_meeting_link"),
}


def _call_gitlab(fn_name: str, *args):
    try:
        import jarvis_gitlab as jg
        return getattr(jg, fn_name)(*args)
    except Exception as e:
        return {"error": f"Ошибка модуля GitLab: {e}"}


def _call_calendar(fn_name: str, *args):
    try:
        import jarvis_calendar as jc
        return getattr(jc, fn_name)(*args)
    except Exception as e:
        return {"error": f"Ошибка модуля календаря: {e}"}


def _call_digest(deadline=None):
    try:
        import morning_digest as md
        return md.send_full_digest(deadline=deadline)
    except Exception:
        return {"outcome": "no_content", "error": "Не удалось собрать сводку для Telegram"}


def _trim_compact(text: str, max_chars: int = 1000) -> str:
    s = (text or "").strip()
    if len(s) <= max_chars:
        return s
    cut = s[:max_chars]
    # Prefer cutting at paragraph/line or sentence boundary
    for sep in ("\n\n", "\n", ". ", "! ", "? "):
        idx = cut.rfind(sep)
        if idx >= int(max_chars * 0.55):
            return cut[: idx + (1 if sep in (". ", "! ", "? ") else 0)].rstrip() + "…"
    return cut.rsplit(" ", 1)[0].rstrip(" ,;:-") + "…"


def _format_light_html(text: str) -> str:
    """Safely convert light markdown (**bold**, `code`, bullet lists) to clean Telegram HTML."""
    import html as _html
    escaped = _html.escape(text)
    # Convert leading "- " or "* " bullets to "• "
    escaped = re.sub(r"(?m)^[ \t]*[-*]\s+", "• ", escaped)
    # **bold** -> <b>bold</b>
    escaped = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", escaped)
    # `code` -> <code>code</code>
    escaped = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", escaped)
    return escaped


def _call_send_message(title: str = "", body: str = "", links: list | None = None, *, deadline=None, require_link=False):
    try:
        import html as _html
        import morning_digest as md

        parts = []
        clean_title = (title or "").strip()[:90]
        if clean_title:
            parts.append(f"<b>{_html.escape(clean_title)}</b>")

        clean_body = _trim_compact(body or "", max_chars=1000)
        if clean_body:
            parts.append(_format_light_html(clean_body))

        valid_links = []
        seen_urls = set()
        for item in (links or [])[:5]:
            if not isinstance(item, dict):
                continue
            url = (item.get("url") or "").strip()
            if not url.startswith(("http://", "https://")) or url in seen_urls:
                continue
            seen_urls.add(url)
            label = (item.get("label") or url).strip()[:90]
            valid_links.append(f"🔗 <a href=\"{_html.escape(url, quote=True)}\">{_html.escape(label)}</a>")
        if valid_links:
            parts.append("\n".join(valid_links))

        body_urls = set(re.findall(r"https?://[^\s<>]+", clean_body))
        if require_link and not (seen_urls or body_urls):
            return {"outcome": "no_content", "error": "Для отправки не нашлось ссылки"}
        if not parts:
            return {"outcome": "no_content", "error": "Пустое сообщение для отправки в Telegram"}

        final_html = "\n\n".join(parts)
        res = md.send_telegram_html(final_html, deadline=deadline)
        if res.get("ok"):
            return {"ok": True, "outcome": res["outcome"], "chars": len(final_html),
                    "links_sent": len(seen_urls | body_urls)}
        return res
    except (ValueError, TypeError, AttributeError):
        return {"outcome": "invalid_intent", "error": "Не удалось собрать сообщение для Telegram"}


def select_tools_and_preload(user_text: str, prev_assistant_text: str = "", observe=None, *, deadline=None):
    """Fast local intent router (0.1ms):
    - Returns (preload_context_str, tools_list)
    - The chat proxy exposes Spotify separately so the model can interpret music requests in context.
    """
    t = (user_text or "").lower()
    prev_a = (prev_assistant_text or "").lower()
    preloads = []
    groups = set()

    def preload(name, call, *args):
        if observe is None:
            return call(*args)
        start = time.monotonic()
        result = call(*args)
        observe(name, result, start)
        return result

    if re.search(r"погод|градус|холодно|тепло на улице|дожд|снег|прогноз", t):
        # Fast preload for default city unless another city is explicitly mentioned
        if not re.search(r"\bв\s+(?:москв|питер|санкт|сочи|дуба|казани|новосиб|нижн|краснодар|самар|ростов|омск|уф|лондон|париж|берлин|токио)", t):
            city = _default_city()
            w = preload("weather", get_weather, city)
            preloads.append(f"Актуальная погода ({city}): " + json.dumps(w, ensure_ascii=False))
        else:
            groups.add("info")

    if re.search(r"курс |доллар|евро|юан|биткоин|btc|крипт", t):
        c = preload("currency", get_currency_rates)
        preloads.append("Актуальные курсы валют: " + json.dumps(c, ensure_ascii=False))

    # Detect flexible Telegram send intent (any natural phrasing: "скинуть мне", "пришли", "отправь", "в telegram",
    # OR short confirmation/follow-up like "да / давай / нашел что-нибудь" right after assistant offered to send to TG!)
    wants_tg_send = bool(
        re.search(r"телег|telegram|\bтг\b|\btg\b", t)
        and re.search(r"пришл|отправ|скин|вышл|перешл|кин|закин|сохран|подел", t)
    ) or bool(
        re.search(r"\b(?:скин\w*|пришл\w*|отправ\w*|вышл\w*|перешл\w*|закин\w*)\b", t)
        and not re.search(r"громкост|звук|таймер|будильник|звонок|вызов", t)
    ) or bool(
        re.search(r"ссылк|сылк|силк", t) and not re.search(r"браузер|встреч|созвон|календар|телемост", t)
    ) or bool(
        re.search(r"телег|telegram|ссылк|отправ", prev_a)
        and re.search(r"^(?:да\b|давай|ок\b|хорошо|конечно|отправляй|присылай|скидывай|попробуй|наш[её]л|ну что|где )", t.strip())
    )

    # Fast web search preload for explicit search / prices / articles / products / gifts / news / sports / 2026 facts
    # Note: do NOT trigger web search on pure "скинь ссылку на эту новость" so we preserve recent_web URLs!
    is_pure_link_followup = bool(re.search(r"ссылк|сылк|силк", t)) and not re.search(r"найди|поищи|погугли", t)
    wants_web_search = (not is_pure_link_followup) and bool(re.search(
        r"погугл\w*|загугл\w*|"
        r"сколько (?:сейчас )?стоит|цен[аыу] на |билет[ыа]|тур[ыа] в |слетать|"
        r"\bновост\w*|в интернет\w*|в сети|пишут (?:в |на )|"
        r"что (?:нового|случилось) в (?:мире|россии|городе)|"
        r"кто выиграл|какой счёт|какой счет|когда выйдет|когда выходит|в 2026",
        t,
    ))
    if not wants_web_search and re.search(r"поищ\w*|поиск\w*|\bнайд\w*|\bнайти\b|подбер\w*|подобра\w*", t):
        # A bare request to find or pick something can mean a Spotify selection or a web search.
        groups.add("info")
    web_preloaded_now = False
    if (
        not preloads
        and not re.search(r"ютуб|youtube|трекер|задач|трек|песн|музык|спотиф|spotify|гитлаб|gitlab|в коде|заметк|календар|встреч", t)
        and wants_web_search
    ):
        # Clean out "можешь найти мне ... и отправить ссылку в telegram" wrapper before searching the web
        search_q = re.sub(
            r"(?:и\s+)?(?:пришл\w*|отправ\w*|скин\w*|вышл\w*|перешл\w*|кин\w*|закин\w*).*",
            "",
            user_text,
            flags=re.I,
        ).strip()
        search_q = re.sub(
            r"^(?:можешь\s+|пожалуйста\s+|попробуй\s+)*(?:поискать|поищи|найти|найди|подбери|подобрать)(?:\s+мне)?\s+",
            "",
            search_q,
            flags=re.I,
        ).strip()
        ws = preload("web_search", web_search, search_q or user_text)
        preloads.append("Результаты живого веб-поиска прямо сейчас (включая реальные URL): " + json.dumps(ws, ensure_ascii=False))
        web_preloaded_now = True

    # Direct fast-path: "пришли/скинь/отправь задачи/сводку/план дня в телеграм" -> send 8h plan + full list, and briefly narrate today's focus!
    if re.search(
        r"(?:пришли|отправь|скинь|вышли|перешли|кинь).*(?:задач|сводк|дайджест|список\s+(?:задач|дел)|план(?:\s+на\s+день|\s+дня|\s+работ)|мои\s+дела)|"
        r"(?:задач|сводк|дайджест|список\s+(?:задач|дел)|план(?:\s+на\s+день|\s+дня)).*(?:телег|telegram|\bтг\b|\btg\b|в бот|в чат)",
        t,
    ):
        res = preload("telegram_send_digest", _call_digest, deadline)
        if res.get("ok"):
            preloads.append(
                "ДЕЙСТВИЕ УЖЕ ВЫПОЛНЕНО: полный список задач по проектам и план на день УЖЕ отправлены пользователю в Telegram-бот. "
                "Подтверди отправку и КРАТКО (в 2–3 живых предложениях, не перечисляя весь бэклог) "
                "расскажи, чем сегодня занимаемся по плану (встречи + ключевые задачи + итого часов). "
                "Данные плана: " + json.dumps(res.get("summary", {}), ensure_ascii=False)
            )
        else:
            preloads.append("Ошибка отправки сводки в Telegram: " + json.dumps(res, ensure_ascii=False))
        return "\n".join(preloads), []

    # Calendar: fast preload for schedule queries + tool for opening meeting link
    if re.search(r"календар|встреч|созвон|дейли|daily|планерк|планёрк|расписани.*(?:встреч|на сегодня|на завтра|рабоч)|синк|телемост", t):
        if re.search(r"открой|подключ|ссылк|телемост", t):
            groups.add("calendar")
        else:
            scope = "tomorrow" if "завтра" in t else ("week" if re.search(r"недел|ближайш", t) else ("today" if "сегодня" in t else "upcoming"))
            cal_data = preload("calendar", _call_calendar, "get_schedule", scope)
            preloads.append("Актуальные данные рабочего Яндекс Календаря: " + json.dumps(cal_data, ensure_ascii=False))

    # Detect browser-open intent
    wants_browser_open = bool(re.search(
        r"(?:открой|открыть|покажи|перейди|зайди|запусти).*(?:браузер|сайт|вкладк|ссылк|стать|трекер|задач|гитлаб|gitlab|app\s*store|appstore|апп\s*стор|play\s*console|плей\s*консол|rustore|рустор|firebase|файрбейз|figma|фигм|вики|github|гитхаб|озон|ozon|вайлдберриз|wildberries|маркет|хабр|habr|гугл|google|яндекс|почт|диск|календар|ютуб|youtube|е[её]\b|его\b|их\b|это\b|эт[уо]\s)|"
        r"(?:в браузер\w*).*(?:открой|покажи|найди|поищи|задач|ссылк|стать|сайт)",
        t,
    ))

    # Optional GitLab fast preload (only when enabled in settings)
    work_enabled = _tracker_enabled() or _gitlab_enabled()
    is_tracker_or_code = bool(wants_browser_open or re.search(r"трекер|задач|в коде|реализован|есть ли.*(?:метод|функц|фич|экран|кнопк)", t))
    gitlab_preloaded = False
    if _gitlab_enabled() and not is_tracker_or_code:
        if re.search(r"пайплайн|билд|сборк|тестфлайт|testflight|апк\b|apk\b|\bci\b", t):
            resolved = _call_gitlab("resolve_project", t, False)
            proj_arg = resolved[1] if isinstance(resolved, tuple) else ""
            if proj_arg or re.search(r"всем|всех|проект|гитлаб|gitlab|пайплайн", t):
                gl_data = preload("gitlab_pipelines", _call_gitlab, "gitlab_pipelines", proj_arg, 4)
                preloads.append("Актуальные данные GitLab Pipelines: " + json.dumps(gl_data, ensure_ascii=False))
                gitlab_preloaded = True
        elif re.search(r"\bмр\b|\bмры\b|\bмров\b|мерж|merge\s*request|запрос\w* на слияни|что нового в|что вмерж|последн\w* (?:коммит|релиз|фич|верси)", t):
            resolved = _call_gitlab("resolve_project", t, False)
            proj_arg = resolved[1] if isinstance(resolved, tuple) else ""
            wants_overview = bool(
                proj_arg and re.search(r"что нового|последн\w* (?:коммит|релиз|фич|верси)|вмерж.*открыт|открыт.*вмерж|всё по |статус проект", t)
            )
            if wants_overview:
                gl_data = preload("gitlab_project_overview", _call_gitlab, "gitlab_project_overview", proj_arg)
                preloads.append("Актуальный срез проекта в GitLab: " + json.dumps(gl_data, ensure_ascii=False))
                gitlab_preloaded = True
            else:
                st = "merged" if re.search(r"вмерж|слил|слит|недавн", t) else "opened"
                gl_data = preload("gitlab_merge_requests", _call_gitlab, "gitlab_merge_requests", proj_arg, st, 8)
                preloads.append("Актуальные Merge Request в GitLab: " + json.dumps(gl_data, ensure_ascii=False))
                gitlab_preloaded = True

    # Optional Work / Tracker / GitLab toolset
    if work_enabled and not gitlab_preloaded and not wants_browser_open and re.search(
        r"трекер|задач|пайплайн|билд|сборк|гитлаб|gitlab|коммит|релиз|тестфлайт|testflight|апк\b|apk\b|"
        r"ci\b|мр\b|мры|мерж|merge|ветк|бэк|бэкенд|фронт|репозитор|в коде|функционал|фич|что нового в|работ",
        t,
    ):
        groups.add("work")

    # Telegram (read unread / awaiting reply / chat history OR flexibly send summaries / articles / links)
    wants_tg_read = bool(re.search(
        r"телеграм|телег[аеуи]|telegram|\bв\s*тг\b|\bв\s*tg\b|"
        r"кто (?:мне )?писал|кто (?:мне )?пишет|непрочитан|сообщени|"
        r"ждут ответа|жд[её]т ответа|кому (?:я )?не ответил|кому (?:надо|нужно) ответить|"
        r"чатик|личк[аеу]|мои сообщения|кому я писал",
        t,
    ))
    if wants_tg_send or wants_tg_read:
        groups.add("telegram")
        if wants_tg_send:
            # Always attach recent real URLs from previous web searches (last 30m) if we didn't just search fresh
            if not web_preloaded_now:
                recent_web = _get_recent_web_context()
                if recent_web:
                    preloads.append(recent_web)
                groups.add("info")
        elif wants_tg_read and not preloads:
            if re.search(r"ждут ответа|жд[её]т ответа|кому (?:я )?не ответил|кому (?:надо|нужно) ответить", t):
                tg_data = preload("telegram_unread", telegram_unread, "", "awaiting_reply")
                preloads.append("Чаты в Telegram, где ждут ответа (read-only): " + json.dumps(tg_data, ensure_ascii=False))
            elif re.search(r"мои сообщения|кому я писал|что я писал", t):
                tg_data = preload("telegram_unread", telegram_unread, "", "my_recent")
                preloads.append("Недавние исходящие сообщения в Telegram (read-only): " + json.dumps(tg_data, ensure_ascii=False))
            elif not re.search(
                r"(?:писал|пишет|написал|ответил|переписк\w*|чат(?:ик)?\s+с)\s+(?!(?:в|мне|тебе|ли|что)\b)[а-яa-zё]{3,}"
                r"|\b(?!(?:кто|что|мне|тебе|вам|нам|там|тут|уже|ещё|еще|не|ли|в|из|о|про)\b)[а-яa-zё]{3,}\s+(?:писал|пишет|написал|ответил)",
                t,
            ):
                tg_data = preload("telegram_unread", telegram_unread, "", "overview")
                preloads.append("Сводка личного Telegram (read-only): " + json.dumps(tg_data, ensure_ascii=False))

    # Follow-up questions about just-discussed search/news ("а что там про ...", "расскажи подробнее")
    if not web_preloaded_now and not wants_tg_send and re.search(r"что там про|подробнее|расскажи про", t):
        recent_web = _get_recent_web_context()
        if recent_web and recent_web not in preloads:
            preloads.append(recent_web)

    # Mac control, Browser, Notes & Background Reminders
    if wants_browser_open or re.search(r"ютуб|youtube|браузер|открой|запусти|маке|мака|макбук|компьютер|экран|в сон|усыпи|батаре|заряд|свободн.*мест|заметк|запиши|напомн|не забудь|не забыть|что открыто", t):
        groups.add("mac")
        if wants_browser_open:
            # Always attach recent real URLs from previous web searches so "открой её в браузере" opens the exact article!
            if not web_preloaded_now:
                recent_web = _get_recent_web_context()
                if recent_web and recent_web not in preloads:
                    preloads.append(recent_web)

    tools = []
    for g in groups:
        tools.extend(TOOL_GROUPS[g])
    return "\n".join(preloads), tools


def run_tool(name: str, args_json: str, *, deadline=None, require_link=False, cancelled=None) -> str:
    fn = DISPATCH.get(name)
    if not fn:
        return json.dumps({"error": f"unknown tool {name}"}, ensure_ascii=False)
    try:
        args = json.loads(args_json) if isinstance(args_json, str) and args_json.strip() else (args_json or {})
    except Exception:
        args = {}
    try:
        if name in ("spotify_control", "spotify_play_search", "telegram_send_message", "telegram_send_digest"):
            args = {**args, "_deadline": deadline, "_require_link": require_link}
            if name == "spotify_play_search":
                args["_cancelled"] = cancelled
        res = fn(args)
        return json.dumps(res, ensure_ascii=False)
    except Exception as e:
        return json.dumps({"error": str(e)}, ensure_ascii=False)
