#!/usr/bin/env python3
"""Unified configuration, paths, secret redaction, and SSH helpers for Station Zhora."""
from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
from datetime import timezone
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

APP_NAME = "StationZhora"
APP_TITLE = "Станция Жора"
_DEFAULT_APP_VERSION = "1.0.0-beta.1"
_DEFAULT_APP_VERSION_CODE = 10002
_DEFAULT_APP_CHANNEL = "beta"


def _load_version_meta() -> tuple[str, int, str]:
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "version.json")
    candidates.append(Path(__file__).resolve().parent / "version.json")
    for path in candidates:
        try:
            if not path.is_file():
                continue
            raw = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                continue
            ver = str(raw.get("version") or _DEFAULT_APP_VERSION).strip() or _DEFAULT_APP_VERSION
            code = int(raw.get("version_code") or _DEFAULT_APP_VERSION_CODE)
            ch = str(raw.get("channel") or _DEFAULT_APP_CHANNEL).strip().lower() or _DEFAULT_APP_CHANNEL
            return ver, code, ch
        except Exception:
            continue
    return _DEFAULT_APP_VERSION, _DEFAULT_APP_VERSION_CODE, _DEFAULT_APP_CHANNEL


APP_VERSION, APP_VERSION_CODE, APP_CHANNEL = _load_version_meta()
APP_VERSION_LABEL = f"{APP_VERSION}+{APP_VERSION_CODE}" if APP_VERSION_CODE > 0 else APP_VERSION
DEFAULT_RELEASE_API_URL = "https://zhora.pro/api/release"
DEFAULT_DONATE_URL = "https://zhora.pro/donate"
DEFAULT_DONATE_API_URL = "https://zhora.pro/api/donate"
DEFAULT_DONATE_RU_URL = "https://zhora.pro/api/donate?go=ru"
DEFAULT_DONATE_WORLD_URL = "https://zhora.pro/api/donate?go=world"
_LEGACY_DONATE_PLACEHOLDER = "https://boosty.to/your-handle"


def resolve_donate_url(cfg: dict | None) -> str:
    raw = str((((cfg or {}).get("system") or {}).get("donate_url")) or "").strip()
    if not raw or raw.rstrip("/") == _LEGACY_DONATE_PLACEHOLDER or not raw.startswith(("http://", "https://")):
        return DEFAULT_DONATE_URL
    return raw

DEFAULT_CONFIG: dict = {
    "assistant": {
        "name": "Жора",
        "user_name": "",
        "voice": "ermil",
        "wakeword_sensitivity": 60,
        "listen_after_reply": True,
        "persona_style": "friendly",  # friendly | witty | concise | formal
        "custom_prompt": "",
        "city": "Москва",
        "timezone": "Europe/Moscow",
        "allow_profanity_mirror": False,
        "kids_mode": False,
    },
    "llm": {
        "provider": "gemini",  # gemini | openai_compatible
        "api_key": "",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "model": "gemini-3.1-flash-lite",
        "fallback_models": [
            "gemini-flash-lite-latest",
            "gemini-3.1-flash-lite-preview",
            "gemini-3-flash-preview",
            "gemini-3.5-flash-lite",
        ],
        "force_ipv4": True,
    },
    "station": {
        "ip": "",
        "mac": "",
        "platform": "",
        "ssh_port": 2222,
        "ssh_user": "root",
        "ssh_key_path": "",
        "proxy_port": 8787,
        "mode": "standalone",  # standalone | pc_bridge
        "vpn_enabled": False,
        "vpn_config": "",
        "vpn_fallback_configs": [],
    },
    "vpn_proxy": {
        "enabled": True,
        "http_port": 8788,
        "socks_port": 8789,
    },
    "spotify": {
        "enabled": False,
        "client_id": "",
        "client_secret": "",
        "soloist_key": "",
        "refresh_token": "",
        "account_name": "",
        "duck_volume_pct": 50,
    },
    "yandex_music": {
        "enabled": False,
        "oauth_token": "",
        "session_cookie": "",
        "user_id": "",
        "account_name": "",
        "device_id": "",
        "device_platform": "",
    },
    "calendar": {
        "enabled": False,
        "ics_url": "",
        "ics_urls": [],
        "user_email_hint": "",
        "remind_leads": [10, 2],
        "quiet_start": "22:00",
        "quiet_end": "08:30",
        "speak_reminders": True,
    },
    "reminders": {
        "default_lead_minutes": 30,
        "speak_reminders": True,
    },
    "alarms": {
        "engine": "zhora",  # zhora | alice
        "default_sound_type": "music",
        "default_music_query": "",
        "default_music_kind": "mix",
        "snooze_minutes": 10,
        "fade_in_seconds": 25,
        "max_ring_minutes": 15,
        "notify_telegram": True,
    },
    "telegram_bot": {
        "enabled": False,
        "bot_token": "",
        "chat_id": "",
        "voice_bot_enabled": True,
    },
    "telegram_personal": {
        "enabled": False,
        "api_id": "",
        "api_hash": "",
    },
    "tracker": {
        "enabled": False,
        "oauth_token": "",
        "org_id": "",
        "org_type": "org",  # org | cloud
        "default_queue": "",
        "daily_hours": 8,
    },
    "gitlab": {
        "enabled": False,
        "host": "",
        "token": "",
        "projects": [],
    },
    "pc_control": {
        "enabled": True,
        "bookmarks": [],
        "bridge_port": 18791,
        "bridge_token": "",
    },
    "system": {
        "ffmpeg_path": "",
        "auto_start": False,
        "minimize_to_tray": True,
        "station_watchdog_enabled": False,
        "donate_url": DEFAULT_DONATE_URL,
    },
}

_SECRET_PATHS = (
    ("llm", "api_key"),
    ("station", "vpn_config"),
    ("spotify", "client_secret"),
    ("spotify", "soloist_key"),
    ("spotify", "refresh_token"),
    ("yandex_music", "oauth_token"),
    ("yandex_music", "session_cookie"),
    ("calendar", "ics_url"),
    ("telegram_bot", "bot_token"),
    ("telegram_personal", "api_hash"),
    ("tracker", "oauth_token"),
    ("gitlab", "token"),
    ("pc_control", "bridge_token"),
)

_LOCK = threading.Lock()
_CACHE: dict = {"path": None, "mtime_ns": None, "cfg": None}


def get_data_dir() -> Path:
    """Return cross-platform user data directory for Station Zhora."""
    env_dir = (os.environ.get("ZHORA_DATA_DIR") or "").strip()
    if env_dir:
        d = Path(env_dir).expanduser()
    elif os.name == "nt":
        appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        d = Path(appdata) / APP_NAME
    elif sys_is_macos():
        d = Path.home() / "Library" / "Application Support" / APP_NAME
    else:
        xdg = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
        d = Path(xdg) / "station-zhora"

    d.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        try:
            os.chmod(d, 0o700)
        except OSError:
            pass
    return d


def sys_is_macos() -> bool:
    import sys
    return sys.platform == "darwin"


def get_config_path() -> Path:
    return get_data_dir() / "config.json"


def _deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    if not isinstance(override, dict):
        return out
    for k, v in override.items():
        if k in out and isinstance(out[k], dict) and isinstance(v, dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def config_exists() -> bool:
    return get_config_path().exists()


SUPPORTED_STATION_VOICES = (
    "ermil",
    "zahar",
    "valtz",
    "anton_samokhvalov",
    "kostya",
    "zahar:pitch_down",
    "ermil:pitch_down",
    "zahar:fast",
)
_VOICE_FALLBACKS = {
    "filipp": "ermil",
    "dude": "ermil",
    "smoky": "ermil",
    "robot": "ermil",
    "zombie": "ermil",
    "kolya": "kostya",
    "krosh": "kostya",
    "alena": "ermil",
    "oksana": "ermil",
    "jane": "ermil",
    "omazh": "ermil",
    "shitova.us": "ermil",
}


def format_speaker_tag(voice: str) -> str:
    """Return a self-contained Yandex SpeechKit/Uniproxy <speaker ...> opening tag."""
    v = normalize_station_voice(voice)
    if v == "zahar:pitch_down":
        return '<speaker voice="zahar" effect="pitch_down">'
    if v == "ermil:pitch_down":
        return '<speaker voice="ermil" effect="pitch_down">'
    if v == "zahar:fast":
        return '<speaker voice="zahar" speed="1.15">'
    return f'<speaker voice="{v}">'


def normalize_station_voice(voice: str) -> str:
    """Map unsupported Cloud SpeechKit voices (filipp/alena) to Uniproxy-safe station voices."""
    v = str(voice or "").strip().lower()
    if v in SUPPORTED_STATION_VOICES:
        return v
    if v in _VOICE_FALLBACKS:
        return _VOICE_FALLBACKS[v]
    return "ermil"


def normalize_duck_volume_pct(val: object) -> int:
    """Return Spotify ducking level in 15..100 (100 = disabled). Defaults to 50."""
    if val is None or val == "":
        return 50
    try:
        n = int(round(float(val)))
    except (TypeError, ValueError):
        return 50
    return max(15, min(100, n))


def normalize_wakeword_sensitivity(val: object) -> int:
    """Return wake-word sensitivity in 10..100. Defaults to 60 (balanced thr 0.45)."""
    if val is None or val == "":
        return 60
    try:
        n = int(round(float(val)))
    except (TypeError, ValueError):
        return 60
    return max(10, min(100, n))


def wakeword_thresholds_for_sensitivity(sensitivity: int, mode: str = "zhora_only") -> tuple[str, str]:
    """Map UI sensitivity (10..100) to (thresholds, subthresholds) strings for spotter flags.txt."""
    s = normalize_wakeword_sensitivity(sensitivity)
    if s <= 60:
        z_thr = 0.85 - (s - 10) * (0.85 - 0.45) / 50.0
    else:
        z_thr = 0.45 - (s - 60) * (0.45 - 0.32) / 40.0
    z_sub = round(z_thr * 0.645, 2)
    norm_mode = "zhora_and_alisa" if str(mode or "").strip().lower() == "zhora_and_alisa" else "zhora_only"
    alisa_thr, alisa_sub = ("0.65", "0.42") if norm_mode == "zhora_and_alisa" else ("0.99", "0.99")
    return f"{alisa_thr}:{z_thr:.2f}", f"{alisa_sub}:{z_sub:.2f}"


def sensitivity_from_wakeword_thresholds(thresholds_str: str) -> int | None:
    """Inverse-map spotter flags.txt thresholds string ('0.99:0.45') back to 10..100 step 5."""
    raw = str(thresholds_str or "").strip()
    if ":" not in raw:
        return None
    try:
        z_thr = float(raw.split(":", 1)[1].strip())
    except ValueError:
        return None
    if z_thr < 0.10 or z_thr > 0.96:
        return None
    if z_thr >= 0.45:
        s = 60.0 - (z_thr - 0.45) * 50.0 / (0.85 - 0.45)
    else:
        s = 60.0 + (0.45 - z_thr) * 40.0 / (0.45 - 0.32)
    snapped = int(round(s / 5.0) * 5)
    return max(10, min(100, snapped))


def load_config(force_reload: bool = False) -> dict:
    """Load config.json deep-merged with DEFAULT_CONFIG, cached by mtime."""
    path = get_config_path()
    with _LOCK:
        try:
            mtime_ns = path.stat().st_mtime_ns if path.exists() else -1
        except OSError:
            mtime_ns = -1

        if (
            not force_reload
            and _CACHE["path"] == str(path)
            and _CACHE["mtime_ns"] == mtime_ns
            and _CACHE["cfg"] is not None
        ):
            return copy.deepcopy(_CACHE["cfg"])

        user_cfg = {}
        if path.exists():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    user_cfg = raw
            except Exception:
                user_cfg = {}

        merged = _deep_merge(DEFAULT_CONFIG, user_cfg)
        if isinstance(merged.get("assistant"), dict):
            merged["assistant"]["voice"] = normalize_station_voice(merged["assistant"].get("voice") or "ermil")
        _CACHE["path"] = str(path)
        _CACHE["mtime_ns"] = mtime_ns
        _CACHE["cfg"] = merged
        return copy.deepcopy(merged)


def save_config(cfg: dict) -> dict:
    """Atomically write config.json with 0600 permissions on POSIX."""
    path = get_config_path()
    merged = _deep_merge(DEFAULT_CONFIG, cfg if isinstance(cfg, dict) else {})
    tmp = path.with_suffix(".json.tmp")
    text = json.dumps(merged, ensure_ascii=False, indent=2) + "\n"
    tmp.write_text(text, encoding="utf-8")
    if os.name != "nt":
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
    os.replace(tmp, path)
    if os.name != "nt":
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    with _LOCK:
        try:
            mtime_ns = path.stat().st_mtime_ns
        except OSError:
            mtime_ns = -1
        _CACHE["path"] = str(path)
        _CACHE["mtime_ns"] = mtime_ns
        _CACHE["cfg"] = copy.deepcopy(merged)
    return copy.deepcopy(merged)


def update_config(patch: dict) -> dict:
    """Deep-merge a partial patch into the currently saved config without wiping other sections."""
    current = load_config(force_reload=True)
    merged = _deep_merge(current, patch if isinstance(patch, dict) else {})
    return save_config(merged)


def ensure_pc_bridge_token(cfg: dict | None = None) -> str:
    """Return existing PC-control bridge token or generate and persist a fresh one."""
    data = cfg if isinstance(cfg, dict) else load_config()
    tok = str(((data.get("pc_control") or {}).get("bridge_token")) or "").strip()
    if tok:
        return tok
    tok = secrets.token_urlsafe(24)
    update_config({"pc_control": {"bridge_token": tok}})
    return tok


def invalidate_cache() -> None:
    with _LOCK:
        _CACHE["path"] = None
        _CACHE["mtime_ns"] = None
        _CACHE["cfg"] = None


def normalize_ics_url(url: str) -> str:
    """Trim whitespace and normalize webcal:// URLs to https://."""
    s = str(url or "").strip()
    if s.lower().startswith("webcal://"):
        s = "https://" + s[len("webcal://"):]
    return s


def infer_calendar_name(url: str) -> str:
    """Infer a friendly calendar provider label from an ICS URL hostname."""
    norm = normalize_ics_url(url)
    try:
        host = (urlparse(norm).hostname or "").lower()
    except Exception:
        host = ""
    if "google." in host:
        return "Google"
    if "yandex." in host:
        return "Яндекс"
    if "icloud.com" in host or "apple.com" in host:
        return "Apple iCloud"
    if "outlook." in host or "office365." in host or "live.com" in host:
        return "Outlook"
    if "mail.ru" in host:
        return "Mail.ru"
    return "Календарь"


def get_calendar_feeds(cfg: dict | None = None) -> list[dict]:
    """Return deduplicated normalized [{'name': ..., 'url': ...}, ...] ICS feeds."""
    data = cfg if isinstance(cfg, dict) else load_config()
    cal = data.get("calendar") or {}
    feeds: list[dict] = []
    seen: set[str] = set()
    raw_list = cal.get("ics_urls")
    if isinstance(raw_list, list):
        for item in raw_list:
            if isinstance(item, dict):
                url = normalize_ics_url(item.get("url") or "")
                raw_name = str(item.get("name") or "").strip()
            elif isinstance(item, str):
                url = normalize_ics_url(item)
                raw_name = ""
            else:
                continue
            if not url or url in seen:
                continue
            seen.add(url)
            feeds.append({"name": raw_name or infer_calendar_name(url), "url": url})
    if not feeds:
        legacy = normalize_ics_url(cal.get("ics_url") or "")
        if legacy:
            feeds.append({"name": infer_calendar_name(legacy), "url": legacy})
    return feeds


def collect_secret_values(cfg: dict | None = None) -> list[str]:
    """Return list of non-empty secret strings (longest first) for redaction."""
    data = cfg if isinstance(cfg, dict) else load_config()
    vals: list[str] = []

    def _add_secret(raw: object) -> None:
        if not isinstance(raw, str):
            return
        s = raw.strip()
        if len(s) >= 6:
            vals.append(s)
            # Also redact token query param inside ICS URLs
            if "private_token=" in s:
                token_part = s.split("private_token=", 1)[1].split("&", 1)[0].strip()
                if len(token_part) >= 6:
                    vals.append(token_part)

    for sec, key in _SECRET_PATHS:
        _add_secret((data.get(sec) or {}).get(key))
    for fb_vpn in ((data.get("station") or {}).get("vpn_fallback_configs") or []):
        _add_secret(fb_vpn)
    for feed in get_calendar_feeds(data):
        _add_secret(feed.get("url"))
    # Deduplicate longest-first
    return sorted(set(vals), key=len, reverse=True)


def redact_secrets(text: str, cfg: dict | None = None) -> str:
    """Replace any configured secret values in log lines with '***'."""
    if not text:
        return text
    out = str(text)
    for secret in collect_secret_values(cfg):
        if secret in out:
            out = out.replace(secret, "***")
    # Mask inline PrivateKey lines and proxy URI credentials if present in logs
    out = re.sub(r"(?i)(privatekey\s*=\s*)(\S+)", r"\1***", out)
    out = re.sub(r"(?i)((?:vless|trojan|ss)://)([^@\s/]+)@", r"\1***@", out)
    out = re.sub(r"(?i)(vmess://)([A-Za-z0-9+/=_-]+)", r"\1***", out)
    return out


def get_tz(cfg: dict | None = None):
    """Return configured ZoneInfo with safe fallbacks."""
    data = cfg if isinstance(cfg, dict) else load_config()
    tz_name = str(((data.get("assistant") or {}).get("timezone")) or "Europe/Moscow").strip()
    for candidate in (tz_name, "Europe/Moscow"):
        if not candidate:
            continue
        try:
            return ZoneInfo(candidate)
        except Exception:
            continue
    return timezone.utc


def parse_hhmm(value: str, fallback: tuple[int, int]) -> tuple[int, int]:
    """Parse 'HH:MM' into (hour, minute)."""
    try:
        parts = str(value or "").strip().split(":")
        h, m = int(parts[0]), int(parts[1])
        if 0 <= h <= 23 and 0 <= m <= 59:
            return (h, m)
    except Exception:
        pass
    return fallback


def find_binary(name: str, configured: str = "") -> str:
    """Locate an executable cross-platform across configured path, PATH, and standard dirs."""
    candidates: list[str] = []
    if configured:
        candidates.append(os.path.expanduser(configured))
    which = shutil.which(name)
    if which:
        candidates.append(which)
    if os.name == "nt":
        exe = name if name.lower().endswith(".exe") else f"{name}.exe"
        which_exe = shutil.which(exe)
        if which_exe:
            candidates.append(which_exe)
        sys_root = os.environ.get("SystemRoot", r"C:\Windows")
        candidates.append(os.path.join(sys_root, "System32", "OpenSSH", exe))
        for base in (
            os.environ.get("ProgramFiles", ""),
            os.environ.get("ProgramFiles(x86)", ""),
            os.environ.get("LOCALAPPDATA", ""),
        ):
            if base:
                candidates.append(os.path.join(base, name, "bin", exe))
                candidates.append(os.path.join(base, name, exe))
    else:
        for prefix in ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"):
            candidates.append(os.path.join(prefix, name))
    for cand in candidates:
        if cand and os.path.isfile(cand):
            return cand
    return configured or name


def get_ssh_control_path(
    cfg: dict | None = None,
    host_override: str = "",
) -> Path | None:
    """Return a short, target-specific SSH ControlMaster socket path (None on Windows)."""
    if os.name == "nt":
        return None
    data = cfg if isinstance(cfg, dict) else load_config()
    st = data.get("station") or {}
    host = (host_override or st.get("ip") or "").strip()
    user = (st.get("ssh_user") or "root").strip()
    port = int(st.get("ssh_port") or 2222)
    tag = hashlib.sha256(f"{user}@{host}:{port}".encode("utf-8")).hexdigest()[:12]
    ctl_dir = Path(tempfile.gettempdir()) / "zhora-ssh"
    return ctl_dir / f"ctl-{tag}"


def build_ssh_cmd(
    remote_cmd: str,
    cfg: dict | None = None,
    connect_timeout: int = 5,
    use_control_master: bool = True,
    host_override: str = "",
    ignore_host_key: bool = True,
) -> list[str]:
    """Build cross-platform OpenSSH command for the Yandex Station."""
    data = cfg if isinstance(cfg, dict) else load_config()
    st = data.get("station") or {}
    host = (host_override or st.get("ip") or "").strip()
    user = (st.get("ssh_user") or "root").strip()
    port = int(st.get("ssh_port") or 2222)
    key_path = (st.get("ssh_key_path") or "").strip()

    ssh_bin = find_binary("ssh")
    cmd = [ssh_bin]

    ctl_path = get_ssh_control_path(data, host_override=host) if use_control_master else None
    if ctl_path is not None:
        try:
            ctl_path.parent.mkdir(parents=True, exist_ok=True)
            os.chmod(ctl_path.parent, 0o700)
        except OSError:
            pass
        cmd.extend([
            "-o", "ControlMaster=auto",
            "-o", f"ControlPath={ctl_path}",
            "-o", "ControlPersist=10m",
            "-o", "ServerAliveInterval=15",
            "-o", "ServerAliveCountMax=2",
        ])
    elif os.name != "nt":
        cmd.extend(["-S", "none"])

    cmd.extend([
        "-o", f"ConnectTimeout={int(connect_timeout)}",
        "-o", "BatchMode=yes",
    ])
    if ignore_host_key:
        null_hosts = "NUL" if os.name == "nt" else "/dev/null"
        cmd.extend([
            "-o", "StrictHostKeyChecking=no",
            "-o", f"UserKnownHostsFile={null_hosts}",
            "-o", "LogLevel=ERROR",
        ])
    else:
        cmd.extend(["-o", "StrictHostKeyChecking=accept-new"])
    if key_path:
        kp = Path(key_path).expanduser()
        if kp.exists():
            cmd.extend(["-i", str(kp)])
    if os.name == "nt" and _is_rfc1918_ipv4(host):
        try:
            lan_ip = detect_lan_ip(host)
            if lan_ip and lan_ip != host:
                cmd.extend(["-b", lan_ip])
        except Exception:
            pass
    cmd.extend(["-p", str(port), f"{user}@{host}", remote_cmd])
    return cmd


def _is_ipv4(value: str) -> bool:
    try:
        socket.inet_aton(value)
        return value.count(".") == 3 and not value.startswith("127.") and value != "0.0.0.0"
    except OSError:
        return False


def _is_vpn_or_bogus_ipv4(value: str) -> bool:
    if not _is_ipv4(value):
        return True
    parts = [int(p) for p in value.split(".")]
    a, b = parts[0], parts[1]
    if a == 127 or value == "0.0.0.0":
        return True
    if a == 169 and b == 254:
        return True
    if a == 198 and b in (18, 19):
        return True
    if a == 100 and 64 <= b <= 127:
        return True
    return False


def _is_rfc1918_ipv4(value: str) -> bool:
    if not _is_ipv4(value):
        return False
    parts = [int(p) for p in value.split(".")]
    a, b = parts[0], parts[1]
    return a == 10 or (a == 172 and 16 <= b <= 31) or (a == 192 and b == 168)


_WIN_VIRTUAL_ADAPTER_RE = re.compile(
    r"(happ|xray|sing-?box|clash|mihomo|nekoray|nekobox|amnezia|awg|wintun|v2ray|wireguard|\bwg\d*\b|"
    r"tailscale|zerotier|radmin|openvpn|nordlynx|\btun\d*\b|\btap\d*\b|vethernet|hyper-v|vmware|"
    r"virtualbox|vbox|docker|\bwsl\b|loopback|bluetooth)",
    re.I,
)
_WIN_LAN_ADAPTER_RE = re.compile(r"(wireless|wi-fi|wifi|ethernet|беспровод|локальн)", re.I)


def _decode_windows_oem(raw: bytes) -> str:
    """Decode Windows console command output (e.g. ipconfig) using the system OEM codepage."""
    enc_candidates: list[str] = []
    try:
        import ctypes
        oem_cp = ctypes.windll.kernel32.GetOEMCP()  # type: ignore[attr-defined]
        if oem_cp:
            enc_candidates.append(f"cp{oem_cp}")
    except Exception:
        pass
    enc_candidates.extend(["cp866", "utf-8"])
    for enc in enc_candidates:
        try:
            return raw.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", errors="replace")


def _parse_windows_ipconfig_lan_ip(decoded_text: str, target_ip: str = "") -> str:
    """Pick the best physical LAN IPv4 address from decoded Windows `ipconfig` output."""
    sections: list[tuple[str, list[str]]] = []
    cur_header = ""
    cur_lines: list[str] = []
    for raw_line in (decoded_text or "").splitlines():
        line = raw_line.rstrip()
        if not line.strip():
            continue
        if not line[0].isspace() and line.strip().endswith(":"):
            header = line.strip()
            low_h = header.lower()
            if cur_header:
                sections.append((cur_header, cur_lines))
            if "windows ip configuration" in low_h or "настройка протокола ip" in low_h:
                cur_header = ""
                cur_lines = []
            else:
                cur_header = header
                cur_lines = []
        elif cur_header:
            cur_lines.append(line)
    if cur_header:
        sections.append((cur_header, cur_lines))

    target_prefix = ""
    t = (target_ip or "").strip()
    if _is_rfc1918_ipv4(t):
        target_prefix = ".".join(t.split(".")[:3]) + "."

    candidates: list[tuple[int, str]] = []
    for header, lines in sections:
        if _WIN_VIRTUAL_ADAPTER_RE.search(header):
            continue
        body = "\n".join(lines)
        m_ip = re.search(r"(?:IPv4 Address|IPv4-адрес|IP Address)[^:]*:\s*(\d{1,3}(?:\.\d{1,3}){3})", body, re.I)
        if not m_ip:
            continue
        ipv4 = m_ip.group(1)
        if not _is_rfc1918_ipv4(ipv4):
            continue
        m_mask = re.search(r"(?:Subnet Mask|Маска подсети)[^:]*:\s*(\d{1,3}(?:\.\d{1,3}){3})", body, re.I)
        mask = m_mask.group(1) if m_mask else ""
        if mask in ("255.255.255.252", "255.255.255.255"):
            continue
        m_gw = re.search(r"(?:Default Gateway|Основной шлюз)[^:]*:\s*(\d{1,3}(?:\.\d{1,3}){3})", body, re.I)
        gw = m_gw.group(1) if m_gw else ""
        score = 0
        if target_prefix and ipv4.startswith(target_prefix):
            score += 4
        if gw and _is_rfc1918_ipv4(gw):
            score += 2
        if _WIN_LAN_ADAPTER_RE.search(header):
            score += 1
        candidates.append((score, ipv4))

    if not candidates:
        return ""
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def _parse_windows_ipconfig_gateway(decoded_text: str, target_ip: str = "", local_ip: str = "") -> str:
    """Pick the best physical LAN RFC1918 default gateway from decoded Windows `ipconfig` output."""
    sections: list[tuple[str, list[str]]] = []
    cur_header = ""
    cur_lines: list[str] = []
    for raw_line in (decoded_text or "").splitlines():
        line = raw_line.rstrip()
        if not line.strip():
            continue
        if not line[0].isspace() and line.strip().endswith(":"):
            header = line.strip()
            low_h = header.lower()
            if cur_header:
                sections.append((cur_header, cur_lines))
            if "windows ip configuration" in low_h or "настройка протокола ip" in low_h:
                cur_header = ""
                cur_lines = []
            else:
                cur_header = header
                cur_lines = []
        elif cur_header:
            cur_lines.append(line)
    if cur_header:
        sections.append((cur_header, cur_lines))

    local_prefix = ""
    loc = (local_ip or "").strip()
    if _is_rfc1918_ipv4(loc):
        local_prefix = ".".join(loc.split(".")[:3]) + "."
    target_prefix = ""
    t = (target_ip or "").strip()
    if _is_rfc1918_ipv4(t):
        target_prefix = ".".join(t.split(".")[:3]) + "."

    candidates: list[tuple[int, str]] = []
    for header, lines in sections:
        if _WIN_VIRTUAL_ADAPTER_RE.search(header):
            continue
        body = "\n".join(lines)
        m_ip = re.search(r"(?:IPv4 Address|IPv4-адрес|IP Address)[^:]*:\s*(\d{1,3}(?:\.\d{1,3}){3})", body, re.I)
        if not m_ip:
            continue
        ipv4 = m_ip.group(1)
        if not _is_rfc1918_ipv4(ipv4):
            continue
        m_mask = re.search(r"(?:Subnet Mask|Маска подсети)[^:]*:\s*(\d{1,3}(?:\.\d{1,3}){3})", body, re.I)
        mask = m_mask.group(1) if m_mask else ""
        if mask in ("255.255.255.252", "255.255.255.255"):
            continue
        m_gw = re.search(r"(?:Default Gateway|Основной шлюз)[^:]*:\s*(\d{1,3}(?:\.\d{1,3}){3})", body, re.I)
        if not m_gw:
            continue
        gw = m_gw.group(1)
        if not _is_rfc1918_ipv4(gw) or _is_vpn_or_bogus_ipv4(gw):
            continue
        own_prefix = ".".join(ipv4.split(".")[:3]) + "."
        score = 0
        if local_prefix and gw.startswith(local_prefix):
            score += 8
        if target_prefix and gw.startswith(target_prefix):
            score += 4
        if gw.startswith(own_prefix):
            score += 4
        if _WIN_LAN_ADAPTER_RE.search(header):
            score += 1
        candidates.append((score, gw))

    if not candidates:
        return ""
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def _parse_darwin_default_en_ifaces(netstat_text: str) -> tuple[str, ...]:
    """Return physical en* interfaces that hold a default IPv4 route with an RFC1918 gateway."""
    ifaces: list[str] = []
    for line in (netstat_text or "").splitlines():
        cols = line.split()
        if len(cols) < 4 or cols[0] != "default":
            continue
        iface = cols[-1]
        gw = cols[1]
        if not re.fullmatch(r"en\d+", iface):
            continue
        if not _is_rfc1918_ipv4(gw) or _is_vpn_or_bogus_ipv4(gw):
            continue
        if iface not in ifaces:
            ifaces.append(iface)
    return tuple(ifaces)


def _parse_darwin_ifconfig_lan_ip(
    ifconfig_text: str,
    target_ip: str = "",
    default_ifaces: tuple[str, ...] = (),
) -> str:
    """Pick the best physical LAN RFC1918 IPv4 address from macOS `ifconfig` output."""
    sections: list[tuple[str, list[str]]] = []
    cur_iface = ""
    cur_lines: list[str] = []
    for raw_line in (ifconfig_text or "").splitlines():
        m_hdr = re.match(r"^([a-zA-Z0-9]+):\s+flags=", raw_line)
        if m_hdr:
            if cur_iface:
                sections.append((cur_iface, cur_lines))
            cur_iface = m_hdr.group(1)
            cur_lines = []
        elif cur_iface:
            cur_lines.append(raw_line)
    if cur_iface:
        sections.append((cur_iface, cur_lines))

    target_prefix = ""
    t = (target_ip or "").strip()
    if _is_rfc1918_ipv4(t):
        target_prefix = ".".join(t.split(".")[:3]) + "."
    def_set = set(default_ifaces or ())

    candidates: list[tuple[int, str]] = []
    for iface, lines in sections:
        if not re.fullmatch(r"en\d+", iface):
            continue
        body = "\n".join(lines)
        if re.search(r"^\s*status:\s*inactive\b", body, re.M):
            continue
        is_active = bool(re.search(r"^\s*status:\s*active\b", body, re.M))
        for m_inet in re.finditer(
            r"\binet\s+(\d{1,3}(?:\.\d{1,3}){3})(?:\s+netmask\s+(0x[0-9a-fA-F]+))?",
            body,
        ):
            ipv4 = m_inet.group(1)
            mask = (m_inet.group(2) or "").lower()
            if not _is_rfc1918_ipv4(ipv4) or _is_vpn_or_bogus_ipv4(ipv4):
                continue
            if mask in ("0xfffffffc", "0xffffffff"):
                continue
            score = 0
            if target_prefix and ipv4.startswith(target_prefix):
                score += 8
            if iface in def_set:
                score += 4
            if is_active:
                score += 1
            candidates.append((score, ipv4))

    if not candidates:
        return ""
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def _parse_darwin_netstat_gateway(
    netstat_text: str,
    target_ip: str = "",
    local_ip: str = "",
) -> str:
    """Pick the best physical LAN RFC1918 default gateway from macOS `netstat -rn -f inet` output."""
    local_prefix = ""
    loc = (local_ip or "").strip()
    if _is_rfc1918_ipv4(loc):
        local_prefix = ".".join(loc.split(".")[:3]) + "."
    target_prefix = ""
    t = (target_ip or "").strip()
    if _is_rfc1918_ipv4(t):
        target_prefix = ".".join(t.split(".")[:3]) + "."

    candidates: list[tuple[int, str]] = []
    for line in (netstat_text or "").splitlines():
        cols = line.split()
        if len(cols) < 4 or cols[0] != "default":
            continue
        gw = cols[1]
        iface = cols[-1]
        if not re.fullmatch(r"en\d+", iface):
            continue
        if not _is_rfc1918_ipv4(gw) or _is_vpn_or_bogus_ipv4(gw):
            continue
        score = 0
        if local_prefix and gw.startswith(local_prefix):
            score += 8
        if target_prefix and gw.startswith(target_prefix):
            score += 4
        candidates.append((score, gw))

    if not candidates:
        return ""
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def detect_lan_ip(target_ip: str = "") -> str:
    """Detect this computer's primary LAN IPv4 address, preferring RFC1918 over VPN TUN."""
    t = (target_ip or "").strip()
    if sys.platform == "win32":
        try:
            res = subprocess.run(
                ["ipconfig"],
                capture_output=True,
                timeout=1.5,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            win_ip = _parse_windows_ipconfig_lan_ip(_decode_windows_oem(res.stdout or b""), t)
            if win_ip:
                return win_ip
        except Exception:
            pass
    elif sys.platform == "darwin":
        try:
            if_res = subprocess.run(
                ["ifconfig"],
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
            )
            ns_res = subprocess.run(
                ["netstat", "-rn", "-f", "inet"],
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
            )
            def_ifaces = _parse_darwin_default_en_ifaces(ns_res.stdout or "")
            mac_ip = _parse_darwin_ifconfig_lan_ip(
                if_res.stdout or "",
                target_ip=t,
                default_ifaces=def_ifaces,
            )
            if mac_ip:
                return mac_ip
        except Exception:
            pass

    probes = []
    if t:
        probes.append((t, 2222))
    probes.extend([("192.168.1.1", 80), ("192.168.0.1", 80), ("10.0.0.1", 80), ("1.1.1.1", 80)])
    fallback = ""
    for host, port in probes:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.settimeout(0.6)
                s.connect((host, port))
                ip = s.getsockname()[0]
                if not ip or not _is_ipv4(ip):
                    continue
                if _is_rfc1918_ipv4(ip):
                    return ip
                if not fallback and not _is_vpn_or_bogus_ipv4(ip):
                    fallback = ip
        except OSError:
            continue

    if sys.platform == "darwin":
        if_ips: list[str] = []
        for iface in ("en0", "en1", "en2", "en3"):
            try:
                res = subprocess.run(
                    ["ipconfig", "getifaddr", iface],
                    capture_output=True,
                    text=True,
                    timeout=1.0,
                    check=False,
                )
                cand = (res.stdout or "").strip()
                if _is_rfc1918_ipv4(cand):
                    if_ips.append(cand)
            except Exception:
                continue
        if if_ips:
            if _is_rfc1918_ipv4(t):
                prefix = ".".join(t.split(".")[:3]) + "."
                for cand in if_ips:
                    if cand.startswith(prefix):
                        return cand
            return if_ips[0]
    elif sys.platform.startswith("linux"):
        try:
            res = subprocess.run(["ip", "-o", "-4", "addr", "show"], capture_output=True, text=True, timeout=1.0, check=False)
            if_ips = []
            for ln in (res.stdout or "").splitlines():
                m = re.search(r"\binet\s+(\d{1,3}(?:\.\d{1,3}){3})/", ln)
                if m and _is_rfc1918_ipv4(m.group(1)):
                    if_ips.append(m.group(1))
            if if_ips:
                if _is_rfc1918_ipv4(t):
                    prefix = ".".join(t.split(".")[:3]) + "."
                    for cand in if_ips:
                        if cand.startswith(prefix):
                            return cand
                return if_ips[0]
        except Exception:
            pass

    return fallback


def detect_gateway_ip(target_ip: str = "") -> str:
    """Detect the default gateway (router) IPv4 address."""
    try:
        if sys.platform == "darwin":
            lan_hint = detect_lan_ip(target_ip)
            lan_prefix = ".".join(lan_hint.split(".")[:3]) + "." if _is_rfc1918_ipv4(lan_hint) else ""
            ns = subprocess.run(
                ["netstat", "-rn", "-f", "inet"],
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
            )
            ns_gw = _parse_darwin_netstat_gateway(
                ns.stdout or "",
                target_ip=target_ip,
                local_ip=lan_hint,
            )
            if ns_gw:
                return ns_gw
            res = subprocess.run(
                ["route", "-n", "get", "default"],
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
            )
            rt_out = res.stdout or ""
            m_gw = re.search(r"gateway:\s*(\d{1,3}(?:\.\d{1,3}){3})", rt_out)
            m_if = re.search(r"interface:\s*(\S+)", rt_out)
            if (
                m_gw
                and m_if
                and re.fullmatch(r"en\d+", m_if.group(1))
                and _is_rfc1918_ipv4(m_gw.group(1))
                and not _is_vpn_or_bogus_ipv4(m_gw.group(1))
                and (not lan_prefix or m_gw.group(1).startswith(lan_prefix))
            ):
                return m_gw.group(1)
            t = (target_ip or "").strip()
            if _is_rfc1918_ipv4(t):
                rt = subprocess.run(
                    ["route", "-n", "get", t],
                    capture_output=True,
                    text=True,
                    timeout=1.5,
                    check=False,
                )
                rt_t_out = rt.stdout or ""
                mt = re.search(r"gateway:\s*(\d{1,3}(?:\.\d{1,3}){3})", rt_t_out)
                mi = re.search(r"interface:\s*(\S+)", rt_t_out)
                iface_t = mi.group(1) if mi else ""
                if (
                    mt
                    and not re.match(r"^(utun|ppp|ipsec)", iface_t)
                    and _is_rfc1918_ipv4(mt.group(1))
                    and not _is_vpn_or_bogus_ipv4(mt.group(1))
                ):
                    return mt.group(1)
        elif sys.platform.startswith("linux"):
            route_path = Path("/proc/net/route")
            if route_path.is_file():
                for line in route_path.read_text(encoding="utf-8", errors="ignore").splitlines()[1:]:
                    cols = line.split()
                    if len(cols) >= 3 and cols[1] == "00000000" and len(cols[2]) == 8:
                        raw = bytes.fromhex(cols[2])
                        cand = ".".join(str(b) for b in reversed(raw))
                        if _is_ipv4(cand):
                            return cand
        elif os.name == "nt":
            res = subprocess.run(
                ["ipconfig"],
                capture_output=True,
                timeout=1.5,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            decoded_out = _decode_windows_oem(res.stdout or b"")
            lan_hint = detect_lan_ip(target_ip)
            win_gw = _parse_windows_ipconfig_gateway(decoded_out, target_ip=target_ip, local_ip=lan_hint)
            if win_gw:
                return win_gw
    except Exception:
        pass

    lan = detect_lan_ip(target_ip)
    if lan and _is_ipv4(lan):
        parts = lan.split(".")
        return f"{parts[0]}.{parts[1]}.{parts[2]}.1"
    return "192.168.1.1"


def _bundle_base_dir() -> Path:
    import sys
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parent


def generate_quasar_bridge_config(cfg: dict | None = None) -> dict:
    """Generate a ready-to-use Quasar Bridge config.json for the speaker."""
    data = cfg if isinstance(cfg, dict) else load_config()
    st = data.get("station") or {}
    llm = data.get("llm") or {}
    assistant = data.get("assistant") or {}

    tpl_path = _bundle_base_dir() / "quasar-bridge-config.example.json"
    if tpl_path.exists():
        qb = json.loads(tpl_path.read_text(encoding="utf-8"))
    else:
        qb = {
            "listen": "localhost:8443",
            "mode": "hybrid",
            "tls_cert": "certs/server.pem",
            "tls_key": "certs/server.key",
            "allowed_ips": [],
            "llm_api": "chat_completions",
            "llm_tts_markup": True,
            "routing": {"rules": []},
        }

    lan_ip = detect_lan_ip(st.get("ip", "")) or "<IP_КОМПЬЮТЕРА>"
    proxy_port = int(st.get("proxy_port") or 8787)
    is_standalone = str(st.get("mode") or "").strip().lower() == "standalone"
    # Match on-device Quasar Bridge 0.8.2 format (HTTP loopback, no TLS, no responses-only fields)
    qb["listen"] = "127.0.0.1:8443"
    qb["mode"] = "hybrid"
    qb["tls_cert"] = ""
    qb["tls_key"] = ""
    qb["allowed_ips"] = ["127.0.0.1", "::1"]
    qb["llm_api"] = "chat_completions"
    qb["llm_base_url"] = "http://127.0.0.1:8787/v1" if is_standalone else f"http://{lan_ip}:{proxy_port}/v1"
    qb["llm_model"] = str(llm.get("model") or "gemini-3.1-flash-lite").strip()
    qb["llm_system_prompt"] = ""
    qb.pop("llm_reasoning_effort", None)
    if not qb.get("llm_hosted_tools"):
        qb.pop("llm_hosted_tools", None)
    qb["listen_after_reply"] = bool((data.get("assistant") or {}).get("listen_after_reply", True))
    qb["local_progress"] = {
        "enabled": False,
        "after_ms": 2000,
        "interval_ms": 4000,
    }
    qb["dialogue_context"] = {
        "enabled": True,
        "ttl_seconds": 300,
        "max_turns": 6,
        "max_chars": 12000,
    }
    qb["conversation_log"] = {
        "enabled": True,
        "path": "/tmp/quasar-conv.jsonl",
        "max_size_mb": 1,
        "max_backups": 1,
        "max_text_chars": 4000,
    }
    qb.setdefault("routing", {})
    qb["routing"]["default_route"] = "llm"
    rules: list[dict] = []
    if bool((data.get("spotify") or {}).get("enabled", False)):
        rules.append(
            {
                "name": "yandex_music_stop",
                "route": "yandex",
                "match": {
                    "contains_any": [
                        "выключи яндекс музык",
                        "останови яндекс музык",
                        "отключи яндекс музык",
                        "яндекс музыку на паузу",
                        "поставь яндекс музыку на паузу",
                        "хватит яндекс музык",
                    ]
                },
            }
        )
    if bool((data.get("pc_control") or {}).get("enabled", False)):
        rules.append(
            {
                "name": "pc_explicit",
                "route": "llm",
                "match": {
                    "contains_any": [
                        "на комп",
                        "на пк",
                        "на ноут",
                        "на мак",
                        "компьютер",
                    ]
                },
            }
        )
    alm_engine = str((data.get("alarms") or {}).get("engine") or "zhora").strip().lower()
    if alm_engine != "alice":
        alm_engine = "zhora"
    hw_terms = [
        "таймер",
        "засеки",
        "отсчитай",
        "блютуз",
        "bluetooth",
        "громкость",
        "громче",
        "тише",
        "потише",
        "погромче",
        "прибавь звук",
        "убавь звук",
        "сделай звук",
        "звук на",
        "хватит громкости",
    ]
    if alm_engine == "alice":
        hw_terms.extend(["будильник", "разбуд", "побудк"])
    else:
        rules.append(
            {
                "name": "zhora_alarms",
                "route": "llm",
                "match": {
                    "contains_any": [
                        "будильник",
                        "разбуд",
                        "побудк",
                    ]
                },
            }
        )
    rules.extend([
        {
            "name": "speaker_hardware",
            "route": "yandex",
            "match": {
                "contains_any": hw_terms
            },
        },
        {
            "name": "speaker_time",
            "route": "yandex",
            "match": {
                "contains_any": ["который час", "сколько времени"]
            },
        },
    ])
    qb["routing"]["rules"] = rules
    sp_on = bool((data.get("spotify") or {}).get("enabled"))
    ym = data.get("yandex_music") or {}
    ym_smart = bool(ym.get("enabled") and str(ym.get("oauth_token") or "").strip())
    if not sp_on and not ym_smart:
        qb["routing"]["rules"].append(
            {
                "name": "native_yandex_music",
                "route": "yandex",
                "match": {
                    "contains_any": [
                        "включи музыку",
                        "поставь музыку",
                        "включи песню",
                        "поставь песню",
                        "включи трек",
                        "поставь трек",
                        "включи альбом",
                        "включи плейлист",
                        "моя волна",
                        "следующий трек",
                        "предыдущий трек",
                        "следующая песня",
                        "предыдущая песня",
                        "пауза",
                        "поставь на паузу",
                        "продолжи музыку",
                        "выключи музыку",
                        "лайк",
                        "дизлайк",
                    ]
                },
            }
        )
    qb.setdefault("assistant_tools", {})
    qb["assistant_tools"]["enabled"] = False
    qb["assistant_tools"]["timezone"] = str(assistant.get("timezone") or "Europe/Moscow")
    return qb


def generate_standalone_config(cfg: dict | None = None) -> dict:
    """Generate config.json for the on-device Go zhora-standalone engine."""
    data = cfg if isinstance(cfg, dict) else load_config()
    asst = data.get("assistant") or {}
    llm = data.get("llm") or {}
    st = data.get("station") or {}
    sp = data.get("spotify") or {}
    ym = data.get("yandex_music") or {}
    tg = data.get("telegram_bot") or {}
    tr = data.get("tracker") or {}
    gl = data.get("gitlab") or {}
    cal = data.get("calendar") or {}
    pc_cfg = data.get("pc_control") or {}
    pc_enabled = bool(pc_cfg.get("enabled", False))
    pc_tok = str(pc_cfg.get("bridge_token") or "").strip()
    pc_port = int(pc_cfg.get("bridge_port") or 18791)
    pc_host = detect_lan_ip(st.get("ip", ""))
    vpn_raw = str(st.get("vpn_config") or "").strip()
    vpn_enabled = bool(st.get("vpn_enabled", False) and vpn_raw)

    base_url = str(llm.get("base_url") or "https://generativelanguage.googleapis.com/v1beta/openai").strip()
    is_gemini_base = "googleapis.com" in base_url.lower()
    dead_gemini_models = {"gemini-2.5-flash-lite", "gemini-2.5-flash"}
    deferred_gemini_models = {"gemini-3.5-flash-lite", "gemini-3.5-flash"}
    healthy_fallbacks = [
        "gemini-flash-lite-latest",
        "gemini-3.1-flash-lite-preview",
        "gemini-3-flash-preview",
        "gemini-3.5-flash-lite",
    ]
    raw_fallbacks = list(llm.get("fallback_models") or [])
    fallbacks: list[str] = []
    if is_gemini_base:
        deferred_degraded: list[str] = []
        for m in raw_fallbacks:
            ms = str(m or "").strip()
            low = ms.lower()
            if not ms or low in dead_gemini_models:
                continue
            if low in deferred_gemini_models:
                if ms not in deferred_degraded:
                    deferred_degraded.append(ms)
                continue
            if ms not in fallbacks:
                fallbacks.append(ms)
        for ms in healthy_fallbacks:
            if ms in deferred_gemini_models:
                if ms not in deferred_degraded:
                    deferred_degraded.append(ms)
            elif ms not in fallbacks:
                fallbacks.append(ms)
        for ms in deferred_degraded:
            if ms not in fallbacks:
                fallbacks.append(ms)
    else:
        for m in raw_fallbacks:
            ms = str(m or "").strip()
            if ms and ms not in fallbacks:
                fallbacks.append(ms)

    gl_projects = []
    for p in (gl.get("projects") or []):
        if not isinstance(p, dict):
            continue
        pid = p.get("id")
        path = str(p.get("path") or p.get("path_with_namespace") or "").strip()
        if not pid or not path:
            continue
        name = str(p.get("name") or path).strip()
        aliases = [str(a).strip() for a in (p.get("aliases") or [name]) if str(a).strip()]
        gl_projects.append({"id": int(pid), "name": name, "path": path, "aliases": aliases})

    cal_feeds = get_calendar_feeds(data)
    rem = data.get("reminders") or {}
    rem_lead_raw = rem.get("default_lead_minutes", 30)
    try:
        rem_lead = int(rem_lead_raw) if rem_lead_raw is not None else 30
    except (TypeError, ValueError):
        rem_lead = 30
    if rem_lead < 0:
        rem_lead = 0
    alm = data.get("alarms") or {}
    alm_engine = str(alm.get("engine") or "zhora").strip().lower()
    if alm_engine != "alice":
        alm_engine = "zhora"
    alm_sound = str(alm.get("default_sound_type") or "music").strip().lower()
    if alm_sound not in ("music", "chime"):
        alm_sound = "music"
    alm_kind = str(alm.get("default_music_kind") or "mix").strip().lower()
    if alm_kind not in ("auto", "track", "artist", "playlist", "mix"):
        alm_kind = "mix"
    try:
        alm_snooze = max(1, min(60, int(alm.get("snooze_minutes", 10))))
    except (TypeError, ValueError):
        alm_snooze = 10
    try:
        alm_fade = max(0, min(120, int(alm.get("fade_in_seconds", 25))))
    except (TypeError, ValueError):
        alm_fade = 25
    try:
        alm_max_ring = max(1, min(60, int(alm.get("max_ring_minutes", 15))))
    except (TypeError, ValueError):
        alm_max_ring = 15
    cal_leads_out = []
    for x in (cal.get("remind_leads") or [10, 2]):
        try:
            n = int(x)
            if n >= 0 and n not in cal_leads_out:
                cal_leads_out.append(n)
        except (TypeError, ValueError):
            pass
    kids_mode = bool(asst.get("kids_mode", False))
    return {
        "listen": "127.0.0.1:8787",
        "data_dir": "/data/opt/zhora-standalone",
        "assistant": {
            "name": str(asst.get("name") or "Жора").strip(),
            "user_name": str(asst.get("user_name") or "").strip(),
            "city": str(asst.get("city") or "Москва").strip(),
            "timezone": str(asst.get("timezone") or "Europe/Moscow").strip(),
            "voice": normalize_station_voice(asst.get("voice") or "ermil"),
            "wakeword_sensitivity": normalize_wakeword_sensitivity(asst.get("wakeword_sensitivity", 60)),
            "listen_after_reply": bool(asst.get("listen_after_reply", True)),
            "persona_style": str(asst.get("persona_style") or "friendly").strip(),
            "allow_profanity_mirror": bool(asst.get("allow_profanity_mirror", False)) and not kids_mode,
            "kids_mode": kids_mode,
            "custom_prompt": str(asst.get("custom_prompt") or "").strip(),
        },
        "llm": {
            "provider": str(llm.get("provider") or "gemini").strip(),
            "api_key": str(llm.get("api_key") or "").strip(),
            "base_url": str(llm.get("base_url") or "https://generativelanguage.googleapis.com/v1beta/openai").strip(),
            "model": str(llm.get("model") or "gemini-3.1-flash-lite").strip(),
            "fallback_models": fallbacks,
            "force_ipv4": bool(llm.get("force_ipv4", True)),
        },
        "spotify": {
            "enabled": bool(sp.get("enabled", False)),
            "client_id": str(sp.get("client_id") or "").strip(),
            "client_secret": str(sp.get("client_secret") or "").strip(),
            "refresh_token": str(sp.get("refresh_token") or "").strip(),
            "soloist_dir": "",
            "duck_volume_pct": normalize_duck_volume_pct(sp.get("duck_volume_pct", 50)),
        },
        "yandex_music": {
            "enabled": bool(ym.get("enabled", False)),
            "oauth_token": str(ym.get("oauth_token") or "").strip(),
            "session_cookie": str(ym.get("session_cookie") or "").strip(),
            "user_id": str(ym.get("user_id") or "").strip(),
            "account_name": str(ym.get("account_name") or "").strip(),
            "device_id": str(ym.get("device_id") or "").strip(),
            "device_platform": str(ym.get("device_platform") or "").strip(),
        },
        "telegram_bot": {
            "enabled": bool(tg.get("enabled", False)),
            "bot_token": str(tg.get("bot_token") or "").strip(),
            "chat_id": str(tg.get("chat_id") or "").strip(),
        },
        "tracker": {
            "enabled": bool(tr.get("enabled", False)),
            "oauth_token": str(tr.get("oauth_token") or "").strip(),
            "org_id": str(tr.get("org_id") or "").strip(),
            "org_type": str(tr.get("org_type") or "org").strip().lower(),
            "default_queue": str(tr.get("default_queue") or "").strip().upper(),
            "daily_hours": int(tr.get("daily_hours") or 8),
        },
        "gitlab": {
            "enabled": bool(gl.get("enabled", False)),
            "host": str(gl.get("host") or "").strip(),
            "token": str(gl.get("token") or "").strip(),
            "projects": gl_projects,
        },
        "calendar": {
            "enabled": bool(cal.get("enabled", False)),
            "ics_url": cal_feeds[0]["url"] if cal_feeds else "",
            "ics_urls": cal_feeds,
            "user_email_hint": str(cal.get("user_email_hint") or "").strip(),
            "remind_leads": cal_leads_out,
            "quiet_start": str(cal.get("quiet_start") or "22:00").strip(),
            "quiet_end": str(cal.get("quiet_end") or "08:30").strip(),
            "speak_reminders": bool(cal.get("speak_reminders", True)),
        },
        "reminders": {
            "default_lead_minutes": rem_lead,
            "speak_reminders": bool(rem.get("speak_reminders", True)),
        },
        "alarms": {
            "engine": alm_engine,
            "default_sound_type": alm_sound,
            "default_music_query": str(alm.get("default_music_query") or "").strip(),
            "default_music_kind": alm_kind,
            "snooze_minutes": alm_snooze,
            "fade_in_seconds": alm_fade,
            "max_ring_minutes": alm_max_ring,
            "notify_telegram": bool(alm.get("notify_telegram", True)),
        },
        "pc_control": {
            "enabled": bool(pc_enabled and pc_tok and pc_host),
            "host": pc_host,
            "port": pc_port,
            "token": pc_tok,
        },
        "vpn": {
            "enabled": vpn_enabled,
            "config": vpn_raw if vpn_enabled else "",
            "fallback_configs": [
                str(x).strip()
                for x in (st.get("vpn_fallback_configs") or [])
                if str(x).strip()
            ][:3]
            if vpn_enabled
            else [],
            "proxy_listen": "127.0.0.1:10808",
        },
    }


def _looks_like_subscription_url(raw: str) -> bool:
    s = str(raw or "").strip().lower()
    return s.startswith(("https://", "http://", "ssconf://"))


def merge_standalone_config_into_local(
    local_cfg: dict,
    station_sa_cfg: dict,
    soloist_key: str = "",
    wakeword_sensitivity: int | None = None,
) -> tuple[dict, list[str]]:
    """Merge live /data/opt/zhora-standalone/config.json from the speaker into local config.

    Preserves PC-local fields (station IP/SSH credentials, pc_control bridge token/port/bookmarks,
    system, vpn_proxy, telegram_personal, telegram_bot.voice_bot_enabled).
    Returns (merged_config, changed_sections).
    """
    merged = _deep_merge(DEFAULT_CONFIG, local_cfg if isinstance(local_cfg, dict) else {})
    before = copy.deepcopy(merged)
    sa = station_sa_cfg if isinstance(station_sa_cfg, dict) else {}
    changed: list[str] = []

    def _mark_if_changed(section: str) -> None:
        if merged.get(section) != before.get(section):
            changed.append(section)

    # assistant
    if isinstance(sa.get("assistant"), dict):
        sa_a = sa["assistant"]
        a = merged.setdefault("assistant", {})
        if "name" in sa_a:
            a["name"] = str(sa_a.get("name") or "Жора").strip()
        if "user_name" in sa_a:
            a["user_name"] = str(sa_a.get("user_name") or "").strip()
        if "city" in sa_a:
            a["city"] = str(sa_a.get("city") or "Москва").strip()
        if "timezone" in sa_a:
            a["timezone"] = str(sa_a.get("timezone") or "Europe/Moscow").strip()
        if "voice" in sa_a:
            a["voice"] = normalize_station_voice(sa_a.get("voice") or "ermil")
        if wakeword_sensitivity is not None:
            a["wakeword_sensitivity"] = normalize_wakeword_sensitivity(wakeword_sensitivity)
        elif "wakeword_sensitivity" in sa_a:
            a["wakeword_sensitivity"] = normalize_wakeword_sensitivity(sa_a.get("wakeword_sensitivity"))
        if "listen_after_reply" in sa_a:
            a["listen_after_reply"] = bool(sa_a.get("listen_after_reply", True))
        if "persona_style" in sa_a:
            a["persona_style"] = str(sa_a.get("persona_style") or "friendly").strip()
        if "kids_mode" in sa_a:
            a["kids_mode"] = bool(sa_a.get("kids_mode", False))
        if "allow_profanity_mirror" in sa_a:
            a["allow_profanity_mirror"] = bool(sa_a.get("allow_profanity_mirror", False)) and not bool(a.get("kids_mode", False))
        if "custom_prompt" in sa_a:
            a["custom_prompt"] = str(sa_a.get("custom_prompt") or "").strip()
    elif wakeword_sensitivity is not None:
        merged.setdefault("assistant", {})["wakeword_sensitivity"] = normalize_wakeword_sensitivity(wakeword_sensitivity)
    _mark_if_changed("assistant")

    # llm
    if isinstance(sa.get("llm"), dict):
        sa_l = sa["llm"]
        l = merged.setdefault("llm", {})
        if "provider" in sa_l:
            l["provider"] = str(sa_l.get("provider") or "gemini").strip()
        if "api_key" in sa_l:
            l["api_key"] = str(sa_l.get("api_key") or "").strip()
        if "base_url" in sa_l:
            l["base_url"] = str(sa_l.get("base_url") or DEFAULT_CONFIG["llm"]["base_url"]).strip()
        if "model" in sa_l:
            l["model"] = str(sa_l.get("model") or DEFAULT_CONFIG["llm"]["model"]).strip()
        if "fallback_models" in sa_l and isinstance(sa_l.get("fallback_models"), list):
            l["fallback_models"] = [str(m).strip() for m in sa_l["fallback_models"] if str(m).strip()]
        if "force_ipv4" in sa_l:
            l["force_ipv4"] = bool(sa_l.get("force_ipv4", True))
    _mark_if_changed("llm")

    # spotify
    if isinstance(sa.get("spotify"), dict) or str(soloist_key or "").strip():
        sa_sp = sa.get("spotify") if isinstance(sa.get("spotify"), dict) else {}
        sp = merged.setdefault("spotify", {})
        prev_rt = str(sp.get("refresh_token") or "").strip()
        if "enabled" in sa_sp:
            sp["enabled"] = bool(sa_sp.get("enabled", False))
        if "client_id" in sa_sp:
            sp["client_id"] = str(sa_sp.get("client_id") or "").strip()
        if "client_secret" in sa_sp:
            sp["client_secret"] = str(sa_sp.get("client_secret") or "").strip()
        if "refresh_token" in sa_sp:
            new_rt = str(sa_sp.get("refresh_token") or "").strip()
            sp["refresh_token"] = new_rt
            if not new_rt or new_rt != prev_rt:
                sp["account_name"] = ""
        if "duck_volume_pct" in sa_sp:
            sp["duck_volume_pct"] = normalize_duck_volume_pct(sa_sp.get("duck_volume_pct"))
        clean_sk = str(soloist_key or "").strip()
        if clean_sk:
            sp["soloist_key"] = clean_sk
    _mark_if_changed("spotify")

    # yandex_music
    if isinstance(sa.get("yandex_music"), dict):
        sa_ym = sa["yandex_music"]
        ym = merged.setdefault("yandex_music", {})
        for k in ("oauth_token", "session_cookie", "user_id", "account_name", "device_id", "device_platform"):
            if k in sa_ym:
                ym[k] = str(sa_ym.get(k) or "").strip()
        if "enabled" in sa_ym:
            ym["enabled"] = bool(sa_ym.get("enabled", False))
    _mark_if_changed("yandex_music")

    # telegram_bot (preserve local voice_bot_enabled)
    if isinstance(sa.get("telegram_bot"), dict):
        sa_tg = sa["telegram_bot"]
        tg = merged.setdefault("telegram_bot", {})
        if "enabled" in sa_tg:
            tg["enabled"] = bool(sa_tg.get("enabled", False))
        if "bot_token" in sa_tg:
            tg["bot_token"] = str(sa_tg.get("bot_token") or "").strip()
        if "chat_id" in sa_tg:
            tg["chat_id"] = str(sa_tg.get("chat_id") or "").strip()
    _mark_if_changed("telegram_bot")

    # tracker
    if isinstance(sa.get("tracker"), dict):
        sa_tr = sa["tracker"]
        tr = merged.setdefault("tracker", {})
        if "enabled" in sa_tr:
            tr["enabled"] = bool(sa_tr.get("enabled", False))
        if "oauth_token" in sa_tr:
            tr["oauth_token"] = str(sa_tr.get("oauth_token") or "").strip()
        if "org_id" in sa_tr:
            tr["org_id"] = str(sa_tr.get("org_id") or "").strip()
        if "org_type" in sa_tr:
            tr["org_type"] = str(sa_tr.get("org_type") or "org").strip().lower()
        if "default_queue" in sa_tr:
            tr["default_queue"] = str(sa_tr.get("default_queue") or "").strip().upper()
        if "daily_hours" in sa_tr:
            try:
                tr["daily_hours"] = int(sa_tr.get("daily_hours") or 8)
            except (TypeError, ValueError):
                tr["daily_hours"] = 8
    _mark_if_changed("tracker")

    # gitlab
    if isinstance(sa.get("gitlab"), dict):
        sa_gl = sa["gitlab"]
        gl = merged.setdefault("gitlab", {})
        if "enabled" in sa_gl:
            gl["enabled"] = bool(sa_gl.get("enabled", False))
        if "host" in sa_gl:
            gl["host"] = str(sa_gl.get("host") or "").strip()
        if "token" in sa_gl:
            gl["token"] = str(sa_gl.get("token") or "").strip()
        if "projects" in sa_gl and isinstance(sa_gl.get("projects"), list):
            gl_projects = []
            for p in sa_gl["projects"]:
                if not isinstance(p, dict):
                    continue
                pid = p.get("id")
                path = str(p.get("path") or p.get("path_with_namespace") or "").strip()
                if not pid or not path:
                    continue
                name = str(p.get("name") or path).strip()
                aliases = [str(x).strip() for x in (p.get("aliases") or [name]) if str(x).strip()]
                gl_projects.append({"id": int(pid), "name": name, "path": path, "aliases": aliases})
            gl["projects"] = gl_projects
    _mark_if_changed("gitlab")

    # calendar
    if isinstance(sa.get("calendar"), dict):
        sa_cal = sa["calendar"]
        cal = merged.setdefault("calendar", {})
        if "enabled" in sa_cal:
            cal["enabled"] = bool(sa_cal.get("enabled", False))
        if "user_email_hint" in sa_cal:
            cal["user_email_hint"] = str(sa_cal.get("user_email_hint") or "").strip()
        if "ics_urls" in sa_cal or "ics_url" in sa_cal:
            feeds = []
            raw_feeds = sa_cal.get("ics_urls") if isinstance(sa_cal.get("ics_urls"), list) else []
            for f in raw_feeds:
                if isinstance(f, dict):
                    u = str(f.get("url") or "").strip()
                    if u:
                        entry = {"url": u}
                        nm = str(f.get("name") or "").strip()
                        if nm:
                            entry["name"] = nm
                        feeds.append(entry)
                elif isinstance(f, str) and f.strip():
                    feeds.append({"url": f.strip()})
            single = str(sa_cal.get("ics_url") or "").strip()
            if not feeds and single:
                feeds = [{"url": single}]
            cal["ics_urls"] = feeds
            cal["ics_url"] = feeds[0]["url"] if feeds else ""
        if "remind_leads" in sa_cal and isinstance(sa_cal.get("remind_leads"), list):
            leads = []
            for x in sa_cal["remind_leads"]:
                try:
                    n = int(x)
                    if n >= 0 and n not in leads:
                        leads.append(n)
                except (TypeError, ValueError):
                    pass
            cal["remind_leads"] = leads
        if "quiet_start" in sa_cal:
            cal["quiet_start"] = str(sa_cal.get("quiet_start") or "22:00").strip()
        if "quiet_end" in sa_cal:
            cal["quiet_end"] = str(sa_cal.get("quiet_end") or "08:30").strip()
        if "speak_reminders" in sa_cal:
            cal["speak_reminders"] = bool(sa_cal.get("speak_reminders", True))
    _mark_if_changed("calendar")

    # reminders
    if isinstance(sa.get("reminders"), dict):
        sa_rem = sa["reminders"]
        rem = merged.setdefault("reminders", {})
        if "default_lead_minutes" in sa_rem:
            try:
                val = int(sa_rem.get("default_lead_minutes"))
                rem["default_lead_minutes"] = max(0, val)
            except (TypeError, ValueError):
                pass
        if "speak_reminders" in sa_rem:
            rem["speak_reminders"] = bool(sa_rem.get("speak_reminders", True))
    _mark_if_changed("reminders")

    # alarms
    if isinstance(sa.get("alarms"), dict):
        sa_alm = sa["alarms"]
        alm = merged.setdefault("alarms", {})
        if "engine" in sa_alm:
            ev = str(sa_alm.get("engine") or "zhora").strip().lower()
            alm["engine"] = "alice" if ev == "alice" else "zhora"
        if "default_sound_type" in sa_alm:
            sv = str(sa_alm.get("default_sound_type") or "music").strip().lower()
            alm["default_sound_type"] = sv if sv in ("music", "chime") else "music"
        if "default_music_query" in sa_alm:
            alm["default_music_query"] = str(sa_alm.get("default_music_query") or "").strip()
        if "default_music_kind" in sa_alm:
            kv = str(sa_alm.get("default_music_kind") or "mix").strip().lower()
            alm["default_music_kind"] = kv if kv in ("auto", "track", "artist", "playlist", "mix") else "mix"
        for k, lo, hi in (
            ("snooze_minutes", 1, 60),
            ("fade_in_seconds", 0, 120),
            ("max_ring_minutes", 1, 60),
        ):
            if k in sa_alm:
                try:
                    alm[k] = max(lo, min(hi, int(sa_alm.get(k))))
                except (TypeError, ValueError):
                    pass
        if "notify_telegram" in sa_alm:
            alm["notify_telegram"] = bool(sa_alm.get("notify_telegram", True))
    _mark_if_changed("alarms")

    # station (only mode & vpn fields; preserve local ip/ssh_*/proxy_port)
    st = merged.setdefault("station", {})
    st["mode"] = "standalone"
    if isinstance(sa.get("vpn"), dict):
        sa_vpn = sa["vpn"]
        sa_vpn_on = bool(sa_vpn.get("enabled", False))
        sa_vpn_cfg = str(sa_vpn.get("config") or "").strip()
        sa_vpn_fbs = [str(x).strip() for x in (sa_vpn.get("fallback_configs") or []) if str(x).strip()]
        local_vpn_cfg = str(st.get("vpn_config") or "").strip()
        local_vpn_fbs = [str(x).strip() for x in (st.get("vpn_fallback_configs") or []) if str(x).strip()]
        st["vpn_enabled"] = sa_vpn_on
        sa_nodes = {x for x in [sa_vpn_cfg, *sa_vpn_fbs] if x}
        keep_local_sub = (
            sa_vpn_on
            and _looks_like_subscription_url(local_vpn_cfg)
            and bool(sa_nodes.intersection(local_vpn_fbs))
        )
        if not keep_local_sub:
            st["vpn_config"] = sa_vpn_cfg
            st["vpn_fallback_configs"] = sa_vpn_fbs
    _mark_if_changed("station")

    # pc_control (only enabled flag; preserve local bridge_port/bridge_token/bookmarks)
    if isinstance(sa.get("pc_control"), dict):
        pc = merged.setdefault("pc_control", {})
        pc["enabled"] = bool(sa["pc_control"].get("enabled", False))
    _mark_if_changed("pc_control")

    return merged, changed
