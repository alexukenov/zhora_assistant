#!/usr/bin/env python3
"""Local bounded diagnostics logging, strict secret/PII scrubbing, and opt-in reports.

Privacy guarantees:
  - Nothing is ever sent automatically; reports are submitted strictly on user click.
  - API keys, tokens, VPN URIs, emails, local OS usernames in paths, public IPs,
    and full MAC addresses are always stripped (even when conversations are opted in).
  - Conversation history is strictly opt-in (`include_conversations=True`) and omitted
    by default.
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
MAX_BUNDLE_BYTES = 220 * 1024
MAX_SUBMIT_BYTES = 235 * 1024  # Fits both legacy 256 KB server cap and new 512 KB cap
MAX_USER_NOTE_LEN = 600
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
        return [sanitize_payload(item, cfg=cfg, _depth=_depth + 1) for item in obj[:250]]
    if isinstance(obj, tuple):
        return [sanitize_payload(item, cfg=cfg, _depth=_depth + 1) for item in obj[:250]]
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
            "v": ZC.APP_VERSION_LABEL,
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


def _read_tail_lines(path: Path, max_lines: int, cfg: dict | None = None, max_line_len: int = 320) -> list[str]:
    if not path.is_file() or max_lines <= 0:
        return []
    try:
        size = path.stat().st_size
        read_from = max(0, size - 256 * 1024)
        with path.open("rb") as fh:
            if read_from > 0:
                fh.seek(read_from)
            raw = fh.read().decode("utf-8", errors="replace")
        lines = raw.splitlines()
        if read_from > 0 and len(lines) > 1:
            lines = lines[1:]
        return [sanitize_text(ln, cfg=cfg, max_len=max_line_len) for ln in lines[-max_lines:] if ln.strip()]
    except OSError:
        return []


def _read_recent_events(path: Path, max_entries: int = 60, cfg: dict | None = None) -> list[dict[str, Any]]:
    raw_lines = _read_tail_lines(path, max_entries, cfg=cfg, max_line_len=900)
    items: list[dict[str, Any]] = []
    for ln in raw_lines:
        try:
            obj = json.loads(ln)
            if isinstance(obj, dict):
                items.append(sanitize_payload(obj, cfg=cfg))
        except Exception:
            continue
    return items[-max_entries:]


def _read_local_dialogs(path: Path, max_entries: int = 20, cfg: dict | None = None) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[-max_entries:]
    except OSError:
        return []
    out: list[dict[str, Any]] = []
    for ln in lines:
        if not ln.strip():
            continue
        try:
            obj = json.loads(ln)
            if isinstance(obj, dict):
                out.append({
                    "ts": str(obj.get("ts") or ""),
                    "source": str(obj.get("source") or "copilot"),
                    "user": sanitize_text(str(obj.get("user") or ""), cfg=cfg, max_len=400),
                    "assistant": sanitize_text(str(obj.get("assistant") or ""), cfg=cfg, max_len=400),
                })
        except Exception:
            continue
    return out[-max_entries:]


def _merge_log_tail(disk_lines: list[str], mem_lines: list[str], max_lines: int) -> list[str]:
    if not disk_lines:
        return mem_lines[-max_lines:]
    if not mem_lines:
        return disk_lines[-max_lines:]
    seen: set[str] = set()
    merged: list[str] = []
    for ln in disk_lines + mem_lines:
        if not ln:
            continue
        if ln in seen and merged and merged[-1] == ln:
            continue
        if ln not in seen or len(merged) > len(disk_lines):
            merged.append(ln)
            seen.add(ln)
    return merged[-max_lines:]


def fetch_station_diag(cfg: dict, timeout: float = 2.5, include_dialogs: bool = False) -> dict | None:
    """Best-effort fetch of /health/diag and standalone log tail over SSH."""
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
        query = "?include_dialogs=1" if include_dialogs else ""
        diag_url = f"http://127.0.0.1:8787/health/diag{query}"
        rc, out = transport.run(
            f"curl -fsS --max-time 2 '{diag_url}' 2>/dev/null || wget -qO- -T 2 '{diag_url}' 2>/dev/null",
            timeout=timeout,
        )
        if rc != 0 or not (out or "").strip():
            return None
        parsed = json.loads(out.strip())
        if not isinstance(parsed, dict):
            return None
        if not include_dialogs:
            parsed.pop("recent_dialogs", None)
        rc_log, out_log = transport.run("tail -n 60 /tmp/zhora-standalone.log 2>/dev/null || true", timeout=2.0)
        if rc_log == 0 and (out_log or "").strip():
            parsed["_station_log_tail"] = [
                sanitize_text(ln, cfg=cfg, max_len=280)
                for ln in out_log.splitlines()[-60:]
                if ln.strip()
            ]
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


def _parse_firmware_timeline_safe(stand_lines: list[str], dns_lines: list[str]) -> dict[str, Any]:
    empty: dict[str, Any] = {
        "observed_uas": [],
        "post_reset_firmware": "",
        "ota_requests": [],
        "served_ota_version": "",
        "upstream_ota_version": "",
        "ota_domains_queried": [],
    }
    try:
        from provisioner import zhora_provisioner as ZPROV
        if hasattr(ZPROV, "parse_stand_firmware_timeline"):
            return ZPROV.parse_stand_firmware_timeline("\n".join(stand_lines), "\n".join(dns_lines))
    except Exception:
        pass
    return empty


def _fit_bundle_to_budget(payload: dict[str, Any], max_bytes: int = MAX_SUBMIT_BYTES) -> dict[str, Any]:
    """Progressively trim lower-priority log tails so submission never hits 413.

    Never drops `speaker`, `speaker.firmware_timeline`, `network`, or `provisioning.steps`.
    """
    def _size() -> int:
        return len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))

    if _size() <= max_bytes:
        return payload

    trim_plan = (
        (("conversations",), (10, 5, 3)),
        (("runtime", "events_tail"), (35, 15, 5)),
        (("stand", "dns_log_tail"), (60, 25, 10)),
        (("stand", "local_log_tail"), (40, 15, 5)),
        (("station_log_tail",), (30, 12, 0)),
        (("stand", "log_tail"), (80, 40, 20)),
        (("provisioning", "log_tail"), (40, 20, 10)),
        (("runtime", "errors"), (20, 10, 5)),
    )
    for step_idx in range(3):
        for path_keys, limits in trim_plan:
            if _size() <= max_bytes:
                return payload
            cur: Any = payload
            for k in path_keys[:-1]:
                cur = cur.get(k) if isinstance(cur, dict) else None
                if cur is None:
                    break
            if isinstance(cur, dict) and isinstance(cur.get(path_keys[-1]), list):
                lim = limits[step_idx]
                lst = cur[path_keys[-1]]
                if lim == 0:
                    cur[path_keys[-1]] = []
                elif len(lst) > lim:
                    cur[path_keys[-1]] = lst[-lim:]
    return payload


def build_diagnostic_bundle(
    cfg: dict,
    *,
    trigger: str = "manual",
    stand_status: dict | None = None,
    provision_status: dict | None = None,
    inspect_info: dict | None = None,
    recent_logs: list[dict] | None = None,
    app_version: str | None = None,
    app_version_code: int | None = None,
    app_channel: str | None = None,
    include_station_diag: bool = True,
    include_conversations: bool = False,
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

    data_dir = ZC.get_data_dir()
    eq_log_dir = data_dir / "equasar" / "log"
    disk_stand_tail = _read_tail_lines(eq_log_dir / "stand.log", 150, cfg=cfg, max_line_len=300)
    mem_stand_tail = [sanitize_text(str(ln), cfg=cfg, max_len=280) for ln in (stand.get("log_tail") or [])[-80:]]
    stand_log_tail = _merge_log_tail(disk_stand_tail, mem_stand_tail, 150)
    dns_log_tail = _read_tail_lines(eq_log_dir / "dns.log", 120, cfg=cfg, max_line_len=260)
    local_log_tail = _read_tail_lines(eq_log_dir / "local.log", 80, cfg=cfg, max_line_len=280)
    events_tail = _read_recent_events(data_dir / "logs" / "events.jsonl", 60, cfg=cfg)

    firmware_timeline = _parse_firmware_timeline_safe(stand_log_tail, dns_log_tail)
    status_timeline = stand.get("firmware_timeline")
    if isinstance(status_timeline, dict):
        if not firmware_timeline.get("post_reset_firmware") and status_timeline.get("post_reset_firmware"):
            firmware_timeline["post_reset_firmware"] = status_timeline["post_reset_firmware"]
        if not firmware_timeline.get("served_ota_version") and status_timeline.get("served_ota_version"):
            firmware_timeline["served_ota_version"] = status_timeline["served_ota_version"]
        if not firmware_timeline.get("upstream_ota_version") and status_timeline.get("upstream_ota_version"):
            firmware_timeline["upstream_ota_version"] = status_timeline["upstream_ota_version"]
        if not firmware_timeline.get("observed_uas") and status_timeline.get("observed_uas"):
            firmware_timeline["observed_uas"] = status_timeline["observed_uas"]
        if not firmware_timeline.get("ota_requests") and status_timeline.get("ota_requests"):
            firmware_timeline["ota_requests"] = status_timeline["ota_requests"]
        if not firmware_timeline.get("ota_domains_queried") and status_timeline.get("ota_domains_queried"):
            firmware_timeline["ota_domains_queried"] = status_timeline["ota_domains_queried"]

    speaker_mac = str(prov.get("mac") or insp.get("mac") or station.get("mac") or "")
    speaker_platform = str(
        prov.get("platform")
        or insp.get("platform")
        or stand.get("factory_ota_platform")
        or station.get("platform")
        or ""
    )
    firmware_before = str(prov.get("firmware_before") or insp.get("version_full") or insp.get("firmware_version") or "")
    firmware_after = str(prov.get("firmware_after") or "")

    station_diag = fetch_station_diag(cfg, include_dialogs=include_conversations) if include_station_diag else None
    station_log_tail: list[str] = []
    conversations: list[dict[str, Any]] = []
    if isinstance(station_diag, dict):
        raw_st_log = station_diag.pop("_station_log_tail", None)
        if isinstance(raw_st_log, list):
            station_log_tail = [str(ln) for ln in raw_st_log[-60:]]
        raw_dialogs = station_diag.pop("recent_dialogs", None)
        if include_conversations and isinstance(raw_dialogs, list):
            conversations.extend(raw_dialogs)

    if include_conversations:
        conversations.extend(_read_local_dialogs(data_dir / "logs" / "dialogs.jsonl", 20, cfg=cfg))
        conversations = conversations[-25:]

    ver = str(app_version if app_version is not None else ZC.APP_VERSION).strip() or ZC.APP_VERSION
    try:
        code = int(app_version_code if app_version_code is not None else ZC.APP_VERSION_CODE)
    except (TypeError, ValueError):
        code = ZC.APP_VERSION_CODE
    ch = str(app_channel if app_channel is not None else ZC.APP_CHANNEL).strip().lower() or ZC.APP_CHANNEL

    bundle: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "created_at": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
        "trigger": str(trigger or "manual")[:32],
        "includes_conversations": bool(include_conversations),
        "app": {
            "version": ver,
            "version_code": code,
            "version_label": f"{ver}+{code}" if code > 0 else ver,
            "channel": ch,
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
            "npcap_installed": bool(stand.get("npcap_installed", False)),
            "wifi_available": bool(stand.get("wifi_available", False)),
            "hotspot_supported": bool(stand.get("hotspot_supported", False)),
        },
        "speaker": {
            "platform": speaker_platform,
            "mac_oui": sanitize_text(speaker_mac, cfg=cfg, max_len=32),
            "firmware_before": firmware_before,
            "firmware_after": firmware_after,
            "post_reset_firmware": str(firmware_timeline.get("post_reset_firmware") or ""),
            "target_ota_version": str(
                firmware_timeline.get("served_ota_version")
                or firmware_timeline.get("upstream_ota_version")
                or stand.get("factory_ota_version")
                or ""
            ),
            "firmware_timeline": firmware_timeline,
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
            "l2_dns_active": bool(stand.get("l2_dns_active", False)),
            "l2_dns_backend": str(stand.get("l2_dns_backend") or ""),
            "windivert_active": bool(stand.get("windivert_active", False)),
            "hotspot_active": bool(stand.get("hotspot_active", False)),
            "npcap_installed": bool(stand.get("npcap_installed", False)),
            "wifi_available": bool(stand.get("wifi_available", False)),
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
            "log_tail": stand_log_tail,
            "dns_log_tail": dns_log_tail,
            "local_log_tail": local_log_tail,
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
            "log_tail": [sanitize_text(str(ln), cfg=cfg, max_len=280) for ln in (prov.get("log_tail") or prov.get("logs") or [])[-80:]],
        },
        "runtime": {
            "errors": runtime_issues,
            "error_count": len(runtime_issues),
            "events_tail": events_tail,
        },
        "station_diag": station_diag,
        "station_log_tail": station_log_tail,
    }
    if include_conversations:
        bundle["conversations"] = conversations

    sanitized = sanitize_payload(bundle, cfg=cfg)
    return _fit_bundle_to_budget(sanitized, MAX_BUNDLE_BYTES)


def _build_ssl_context() -> ssl.SSLContext | None:
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return None


def _post_json(url: str, body: bytes, timeout: float = 15.0) -> bytes:
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
            "User-Agent": "station-zhora-diagnostics/1.1",
        },
    )
    ssl_ctx = _build_ssl_context()
    default_handlers: list[Any] = []
    direct_handlers: list[Any] = [urllib.request.ProxyHandler({})]
    if ssl_ctx is not None:
        https_handler = urllib.request.HTTPSHandler(context=ssl_ctx)
        default_handlers.append(https_handler)
        direct_handlers.append(https_handler)
    default_opener = urllib.request.build_opener(*default_handlers)
    direct_opener = urllib.request.build_opener(*direct_handlers)

    last_exc: Exception | None = None
    for attempt in range(2):
        for label, opener in (("default", default_opener), ("direct", direct_opener)):
            try:
                with opener.open(req, timeout=timeout) as resp:
                    return resp.read()
            except urllib.error.HTTPError as exc:
                if exc.code < 500:
                    raise
                last_exc = exc
                record_event("diagnostics", "warn", f"report POST HTTP {exc.code} via {label} (attempt {attempt + 1})")
            except (urllib.error.URLError, OSError, ssl.SSLError) as exc:
                last_exc = exc
                record_event("diagnostics", "warn", f"report POST failed via {label} (attempt {attempt + 1}): {type(exc).__name__}")
        if attempt == 0:
            time.sleep(0.8)
    if last_exc is not None:
        raise last_exc
    raise RuntimeError("report POST failed without exception")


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
    payload = _fit_bundle_to_budget(payload, MAX_SUBMIT_BYTES)

    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if len(body) > 512 * 1024:
        return {"ok": False, "error": "Отчёт слишком большой. Нажми «Скопировать текстом» и отправь вручную."}

    try:
        raw_resp = _post_json(url, body, timeout=timeout)
        data = json.loads(raw_resp.decode("utf-8", errors="replace"))
        if isinstance(data, dict) and data.get("ok") and data.get("report_id"):
            return {"ok": True, "report_id": str(data["report_id"])}
        err = data.get("error") if isinstance(data, dict) else ""
        return {"ok": False, "error": str(err or "Сервер не принял отчёт. Попробуй позже.")}
    except urllib.error.HTTPError as exc:
        record_event("diagnostics", "error", f"report submit HTTP {exc.code}")
        if exc.code == 429:
            return {"ok": False, "error": "Слишком много отчётов за последний час. Попробуй немного позже."}
        if exc.code == 413:
            return {"ok": False, "error": "Отчёт оказался слишком большим для сервера. Нажми «Скопировать текстом»."}
        return {"ok": False, "error": "Сервер отчётов временно недоступен. Попробуй позже или скопируй текстом."}
    except Exception as exc:
        record_event("diagnostics", "error", f"report submit failed: {type(exc).__name__}")
        return {"ok": False, "error": "Не удалось отправить отчёт. Проверь интернет (или временно выключи VPN) и попробуй ещё раз."}
