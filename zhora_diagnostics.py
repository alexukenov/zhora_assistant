#!/usr/bin/env python3
"""Local bounded diagnostics logging, strict secret/PII scrubbing, and opt-in crash reports.

Privacy guarantees:
  - Nothing is ever sent automatically; reports are submitted strictly on user click.
  - Conversation contents, notes, reminders, calendars, API keys, tokens, VPN URIs,
    emails, local OS usernames in paths, public IPs, and full MAC addresses are stripped.
  - Local structured JSONL event log is bounded to 2 x 2.5 MB (~5 MB max).
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import platform as _platform
import re
import ssl
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import zhora_config as ZC

DEFAULT_REPORT_URL = "https://zhora.pro/api/report"
DEFAULT_MAX_LOG_BYTES = int(2.5 * 1024 * 1024)  # 2.5 MB active + 2.5 MB .1 = 5 MB max
MAX_BUNDLE_BYTES = 120 * 1024
MAX_USER_NOTE_LEN = 500
SCHEMA_VERSION = 1

_VPN_URI_RE = re.compile(
    r"\b(?:vless|vmess|trojan|ss|ssr|socks5?|wg|awg|amneziawg|hysteria2?|tuic)://[^\s\"'<>)\]]+",
    re.IGNORECASE,
)
_KEY_PATTERNS = (
    re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}\b"),
    re.compile(r"\bsk-(?:proj-|live-|test-)?[0-9A-Za-z_\-]{16,}\b"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[0-9A-Za-z]{20,}\b"),
    re.compile(r"\bglpat-[0-9A-Za-z_\-]{16,}\b"),
    re.compile(r"\by0_[0-9A-Za-z_\-]{20,}\b"),
    re.compile(r"\b\d{8,11}:[A-Za-z0-9_\-]{30,}\b"),
)
_AUTH_HDR_RE = re.compile(
    r"(?i)(authorization|proxy-authorization|cookie|set-cookie|x-api-key)\s*[:=]\s*([^\r\n\"'&]+)"
)
_BEARER_RE = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-+/=]{12,}")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
_POSIX_USER_RE = re.compile(r"(/Users/|/home/)([^/\s\"'`<>:;,]+)")
_WIN_USER_RE = re.compile(r"(?i)([A-Z]:\\Users\\)([^\\\s\"'`<>:;,]+)")
_MAC_RE = re.compile(r"\b([0-9a-fA-F]{2})([:-])([0-9a-fA-F]{2})\2([0-9a-fA-F]{2})\2[0-9a-fA-F]{2}\2[0-9a-fA-F]{2}\2[0-9a-fA-F]{2}\b")
_IPV4_RE = re.compile(r"\b(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})\b")


def get_report_url() -> str:
    override = (os.environ.get("ZHORA_REPORT_URL") or "").strip()
    return override if override else DEFAULT_REPORT_URL


def _is_local_ipv4(a: int, b: int, c: int, d: int) -> bool:
    if any(x > 255 for x in (a, b, c, d)):
        return False
    if a == 10 or a == 127 or a == 0:
        return True
    if a == 192 and b == 168:
        return True
    if a == 172 and 16 <= b <= 31:
        return True
    if a == 169 and b == 254:
        return True
    return False


def _mask_ipv4(match: re.Match[str]) -> str:
    a, b, c, d = (int(match.group(i)) for i in range(1, 5))
    if any(x > 255 for x in (a, b, c, d)):
        return match.group(0)
    if _is_local_ipv4(a, b, c, d):
        return match.group(0)
    return "<public-ip>"


def _mask_mac(match: re.Match[str]) -> str:
    sep = match.group(2)
    return f"{match.group(1).lower()}{sep}{match.group(3).lower()}{sep}{match.group(4).lower()}{sep}xx{sep}xx{sep}xx"


def sanitize_text(text: str, cfg: dict | None = None, max_len: int = 1000) -> str:
    out = ZC.redact_secrets(str(text or ""), cfg)
    if not out:
        return ""
    out = _VPN_URI_RE.sub(lambda m: m.group(0).split("://", 1)[0].lower() + "://***", out)
    out = _AUTH_HDR_RE.sub(lambda m: f"{m.group(1)}: ***", out)
    out = _BEARER_RE.sub("Bearer ***", out)
    for pat in _KEY_PATTERNS:
        out = pat.sub("***", out)
    out = _EMAIL_RE.sub("<email>", out)
    out = _POSIX_USER_RE.sub(r"\1***", out)
    out = _WIN_USER_RE.sub(r"\1***", out)
    out = _MAC_RE.sub(_mask_mac, out)
    out = _IPV4_RE.sub(_mask_ipv4, out)
    if max_len > 0 and len(out) > max_len:
        out = out[:max_len] + "..."
    return out


def sanitize_payload(obj: Any, cfg: dict | None = None, _depth: int = 0) -> Any:
    if _depth > 12:
        return "<truncated>"
    if isinstance(obj, str):
        return sanitize_text(obj, cfg=cfg, max_len=1200)
    if isinstance(obj, (int, float, bool)) or obj is None:
        return obj
    if isinstance(obj, list):
        return [sanitize_payload(item, cfg=cfg, _depth=_depth + 1) for item in obj[:200]]
    if isinstance(obj, tuple):
        return [sanitize_payload(item, cfg=cfg, _depth=_depth + 1) for item in obj[:200]]
    if isinstance(obj, dict):
        cleaned: dict[str, Any] = {}
        for k, v in obj.items():
            ks = str(k)
            low = ks.lower()
            if any(sec in low for sec in ("api_key", "apikey", "password", "secret", "bot_token", "access_token", "refresh_token", "vpn_config", "soloist_key")):
                cleaned[ks] = "***" if v else ""
            else:
                cleaned[ks] = sanitize_payload(v, cfg=cfg, _depth=_depth + 1)
        return cleaned
    return sanitize_text(str(obj), cfg=cfg, max_len=400)


def extract_vpn_protocol(vpn_uri: str) -> str:
    raw = str(vpn_uri or "").strip().lower()
    if not raw:
        return "none"
    if raw.startswith(("http://", "https://", "ssconf://")):
        return "subscription"
    if "[interface]" in raw and ("jc =" in raw or "jmin =" in raw):
        return "amneziawg"
    if "[interface]" in raw:
        return "wg"
    if "://" in raw:
        scheme = raw.split("://", 1)[0]
        if scheme in ("vless", "vmess", "trojan", "ss", "ssr", "socks", "socks5", "wg", "awg", "amneziawg", "hysteria", "hysteria2", "tuic"):
            return scheme
        return "other"
    return "unknown"


class RotatingJsonlLogger:
    """Thread-safe JSONL event logger bounded to 2 x max_bytes on disk."""

    def __init__(self, path: Path, max_bytes: int = DEFAULT_MAX_LOG_BYTES):
        self._path = Path(path)
        self._max_bytes = max(1024, int(max_bytes))
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        return self._path

    def _rotate_unlocked(self) -> None:
        bak = self._path.with_name(self._path.name + ".1")
        try:
            if bak.exists():
                bak.unlink()
        except OSError:
            pass
        try:
            if self._path.exists():
                os.replace(self._path, bak)
        except OSError:
            pass

    def append(self, category: str, level: str, message: str, meta: dict | None = None, cfg: dict | None = None) -> None:
        entry: dict[str, Any] = {
            "ts": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
            "category": str(category or "system")[:32],
            "level": str(level or "info")[:12],
            "msg": sanitize_text(message, cfg=cfg, max_len=500),
        }
        if meta:
            entry["meta"] = sanitize_payload(meta, cfg=cfg)
        raw = (json.dumps(entry, ensure_ascii=False) + "\n").encode("utf-8")
        with self._lock:
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                if self._path.is_file() and self._path.stat().st_size + len(raw) > self._max_bytes:
                    self._rotate_unlocked()
                with self._path.open("ab") as fh:
                    fh.write(raw)
            except OSError:
                pass


_GLOBAL_LOGGER_LOCK = threading.Lock()
_GLOBAL_LOGGER: RotatingJsonlLogger | None = None


def _get_logger() -> RotatingJsonlLogger:
    global _GLOBAL_LOGGER
    with _GLOBAL_LOGGER_LOCK:
        target = ZC.get_data_dir() / "logs" / "events.jsonl"
        if _GLOBAL_LOGGER is None or _GLOBAL_LOGGER.path != target:
            _GLOBAL_LOGGER = RotatingJsonlLogger(target, DEFAULT_MAX_LOG_BYTES)
        return _GLOBAL_LOGGER


def record_event(
    category: str,
    level: str,
    message: str,
    meta: dict | None = None,
    cfg: dict | None = None,
) -> None:
    try:
        _get_logger().append(category, level, message, meta=meta, cfg=cfg)
    except Exception:
        pass


def fetch_station_diag(cfg: dict, timeout: float = 2.5) -> dict | None:
    """Best-effort fetch of /health/diag from standalone speaker over SSH."""
    station = cfg.get("station") or {}
    ip = str(station.get("ip") or "").strip()
    mode = str(station.get("mode") or "").strip().lower()
    if not ip or mode != "standalone":
        return None
    transport = None
    try:
        from provisioner import zhora_provisioner as ZPROV
        if not ZPROV._tcp_open(ip, 2222, timeout=0.6):
            return None
        transport = ZPROV.open_transport(ip, cfg=cfg, prefer="ssh")
        rc, out = transport.run(
            "curl -fsS --max-time 2 http://127.0.0.1:8787/health/diag",
            timeout=timeout,
        )
        if rc != 0 or not (out or "").strip():
            return None
        parsed = json.loads(out.strip())
        if isinstance(parsed, dict):
            return sanitize_payload(parsed, cfg=cfg)
    except Exception:
        pass
    finally:
        if transport is not None:
            try:
                transport.close()
            except Exception:
                pass
    return None


def _compact_steps(steps: list[dict] | None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for s in (steps or [])[:20]:
        if not isinstance(s, dict):
            continue
        out.append({
            "id": str(s.get("id") or ""),
            "status": str(s.get("status") or ""),
            "detail": sanitize_text(str(s.get("detail") or ""), max_len=160),
            "duration_ms": s.get("duration_ms"),
        })
    return out


def _detect_local_vpn_hint(lan_ip: str) -> bool:
    if not lan_ip:
        return False
    return lan_ip.startswith(("198.18.", "198.19.", "240.0."))


def build_diagnostic_bundle(
    cfg: dict,
    *,
    trigger: str = "manual",
    stand_status: dict | None = None,
    provision_status: dict | None = None,
    inspect_info: dict | None = None,
    recent_logs: list[dict] | None = None,
    app_version: str = "1.0.0",
    include_station_diag: bool = True,
) -> dict[str, Any]:
    station = cfg.get("station") or {}
    stand = stand_status or {}
    prov = provision_status or {}
    insp = inspect_info or {}

    try:
        lan_ip = ZC.detect_lan_ip(str(station.get("ip") or ""))
    except Exception:
        lan_ip = ""
    router_info = stand.get("router_info") if isinstance(stand.get("router_info"), dict) else {}

    started = prov.get("started_at")
    finished = prov.get("finished_at")
    prov_duration = None
    if isinstance(started, (int, float)) and isinstance(finished, (int, float)) and finished >= started:
        prov_duration = int(finished - started)

    prov_state = str(prov.get("state") or "idle")
    failed_step = str(prov.get("current_step") or "") if prov_state == "error" else ""

    runtime_issues: list[dict[str, str]] = []
    for entry in (recent_logs or []):
        if not isinstance(entry, dict):
            continue
        lvl = str(entry.get("level") or "info").lower()
        if lvl not in ("error", "warn"):
            continue
        runtime_issues.append({
            "time": str(entry.get("time") or ""),
            "level": lvl,
            "text": sanitize_text(str(entry.get("text") or ""), cfg=cfg, max_len=300),
        })
    runtime_issues = runtime_issues[-40:]

    speaker_mac = str(prov.get("mac") or insp.get("mac") or station.get("mac") or "")
    speaker_platform = str(prov.get("platform") or insp.get("platform") or station.get("platform") or "")
    firmware_before = str(prov.get("firmware_before") or insp.get("version_full") or insp.get("firmware_version") or "")
    firmware_after = str(prov.get("firmware_after") or "")

    station_diag = fetch_station_diag(cfg) if include_station_diag else None

    bundle: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "created_at": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
        "trigger": str(trigger or "manual")[:32],
        "app": {
            "version": str(app_version or "1.0.0"),
            "os": _platform.system().lower(),
            "os_release": _platform.release(),
            "arch": _platform.machine().lower(),
            "mode": str(station.get("mode") or "standalone"),
        },
        "network": {
            "local_vpn_detected": bool(_detect_local_vpn_hint(lan_ip) or stand.get("dns_blocked_locally")),
            "station_vpn_enabled": bool(station.get("vpn_enabled", False)),
            "station_vpn_protocol": extract_vpn_protocol(str(station.get("vpn_config") or "")) if station.get("vpn_enabled") else "none",
            "router_brand": str(router_info.get("brand") or "unknown"),
            "router_auto_dns": bool(router_info.get("auto_dns_supported", False)),
        },
        "speaker": {
            "platform": speaker_platform,
            "mac_oui": sanitize_text(speaker_mac, cfg=cfg, max_len=32),
            "firmware_before": firmware_before,
            "firmware_after": firmware_after,
            "reachable": bool(insp.get("reachable", False)),
            "ssh_ok": bool(insp.get("ssh_ok", False)),
            "adb_ok": bool(insp.get("adb_ok", False)),
            "standalone_running": bool(insp.get("standalone_running", False)),
            "quasar_bridge_healthy": bool(insp.get("quasar_bridge_healthy", False)),
            "soloist_running": bool(insp.get("soloist_running", False)),
            "wakeword_installed": bool(insp.get("wakeword_installed", False)),
        },
        "stand": {
            "mode": str(stand.get("mode") or ""),
            "running": bool(stand.get("running", False)),
            "server_ready": bool(stand.get("server_ready", False)),
            "dhcp_auto": bool(stand.get("dhcp_auto", False)),
            "dhcp_active": bool(stand.get("dhcp_active", False)),
            "dhcp_discover_seen": bool(stand.get("dhcp_discover_seen", False)),
            "dhcp_ack_seen": bool(stand.get("dhcp_ack_seen", False)),
            "dhcp_router_faster": bool(stand.get("dhcp_router_faster", False)),
            "rdnss_active": bool(stand.get("rdnss_active", False)),
            "rdnss_rs_seen": bool(stand.get("rdnss_rs_seen", False)),
            "rdnss_ra_sent": int(stand.get("rdnss_ra_sent") or 0),
            "rdnss_ipv6_dns_seen": bool(stand.get("rdnss_ipv6_dns_seen", False)),
            "dns_queries": int(stand.get("dns_queries") or 0),
            "dns_quasar_seen": bool(stand.get("dns_quasar_seen", False)),
            "http_quasar_seen": bool(stand.get("http_quasar_seen", False)),
            "tls_cert_rejected": bool(stand.get("tls_cert_rejected", False)),
            "tls_cert_reason": str(stand.get("tls_cert_reason") or ""),
            "factory_ota_active": bool(stand.get("factory_ota_active", False)),
            "factory_ota_platform": str(stand.get("factory_ota_platform") or ""),
            "factory_ota_version": str(stand.get("factory_ota_version") or ""),
            "dns_blocked_locally": bool(stand.get("dns_blocked_locally", False)),
            "adb_detected": bool(stand.get("adb_detected", False)),
            "port_warnings": [sanitize_text(str(w), cfg=cfg, max_len=200) for w in (stand.get("port_warnings") or [])[:10]],
            "last_error": sanitize_text(str(stand.get("last_error") or ""), cfg=cfg, max_len=300),
            "log_tail": [sanitize_text(str(ln), cfg=cfg, max_len=280) for ln in (stand.get("log_tail") or [])[-40:]],
        },
        "provisioning": {
            "state": prov_state,
            "percent": int(prov.get("percent") or 0),
            "current_step": str(prov.get("current_step") or ""),
            "failed_step": failed_step,
            "error": sanitize_text(str(prov.get("error") or ""), cfg=cfg, max_len=400),
            "duration_sec": prov_duration,
            "firmware_before": firmware_before,
            "firmware_after": firmware_after,
            "steps": _compact_steps(prov.get("steps")),
            "warnings": [sanitize_text(str(w), cfg=cfg, max_len=220) for w in (prov.get("warnings") or [])[:20]],
            "log_tail": [sanitize_text(str(ln), cfg=cfg, max_len=280) for ln in (prov.get("log_tail") or prov.get("logs") or [])[-60:]],
        },
        "runtime": {
            "errors": runtime_issues,
            "error_count": len(runtime_issues),
        },
        "station_diag": station_diag,
    }

    sanitized = sanitize_payload(bundle, cfg=cfg)
    raw = json.dumps(sanitized, ensure_ascii=False).encode("utf-8")
    if len(raw) > MAX_BUNDLE_BYTES:
        sanitized["stand"]["log_tail"] = sanitized["stand"]["log_tail"][-15:]
        sanitized["provisioning"]["log_tail"] = sanitized["provisioning"]["log_tail"][-20:]
        sanitized["runtime"]["errors"] = sanitized["runtime"]["errors"][-15:]
    return sanitized


def _post_json(url: str, body: bytes, timeout: float = 15.0) -> bytes:
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
            "User-Agent": "station-zhora-diagnostics/1.0",
        },
    )
    if os.name != "nt":
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()

    handlers: list[Any] = [urllib.request.ProxyHandler({})]
    try:
        import certifi
        ctx = ssl.create_default_context(cafile=certifi.where())
        handlers.append(urllib.request.HTTPSHandler(context=ctx))
    except Exception:
        pass
    direct_opener = urllib.request.build_opener(*handlers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except (urllib.error.URLError, OSError):
        with direct_opener.open(req, timeout=timeout) as resp:
            return resp.read()


def submit_diagnostic_report(
    bundle: dict[str, Any],
    user_note: str = "",
    endpoint: str | None = None,
    timeout: float = 15.0,
    cfg: dict | None = None,
) -> dict[str, Any]:
    url = (endpoint or get_report_url()).strip()
    if not url.startswith(("https://", "http://")):
        return {"ok": False, "error": "Некорректный адрес сервера отчётов."}

    payload = sanitize_payload(bundle, cfg=cfg)
    if not isinstance(payload, dict):
        return {"ok": False, "error": "Не удалось подготовить отчёт."}
    clean_note = sanitize_text(str(user_note or "").strip(), cfg=cfg, max_len=MAX_USER_NOTE_LEN)
    if clean_note:
        payload["user_note"] = clean_note
    payload.setdefault("schema_version", SCHEMA_VERSION)

    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if len(body) > 256 * 1024:
        return {"ok": False, "error": "Отчёт слишком большой. Попробуй очистить старые логи и повторить."}

    try:
        raw_resp = _post_json(url, body, timeout=timeout)
        data = json.loads(raw_resp.decode("utf-8", errors="replace"))
        if isinstance(data, dict) and data.get("ok") and data.get("report_id"):
            return {"ok": True, "report_id": str(data["report_id"])}
        err = data.get("error") if isinstance(data, dict) else ""
        return {"ok": False, "error": str(err or "Сервер не принял отчёт. Попробуй позже.")}
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            return {"ok": False, "error": "Слишком много отчётов за последний час. Попробуй немного позже."}
        return {"ok": False, "error": "Сервер отчётов временно недоступен. Попробуй позже или скопируй JSON."}
    except Exception:
        return {"ok": False, "error": "Не удалось отправить отчёт. Проверь интернет и попробуй ещё раз."}
