#!/usr/bin/env python3
"""Provisioner engine for turning a stock Yandex Station into Station Zhora.

Handles:
  - Station inspection over ADB (:5555) or SSH (:2222)
  - Elevated eQuasar Root/ADB stand lifecycle
  - One-click provisioning job (backup, ADB+OTA lock, dropbear SSH,
    Quasar Bridge, optional Spotify Soloist, reboot & verify)
  - Safe rollback of Quasar Bridge endpoint & optional OTA restore
"""
from __future__ import annotations

import gzip
import hashlib
import http.client
import importlib.util
import io
import ipaddress
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import zhora_app_vpn as ZAPPVPN
import zhora_config as ZC
from provisioner.zhora_adb import AdbError, AdbTcpClient

DROPBEAR_BASE_URL = "https://raw.githubusercontent.com/Marker284/yandex-station-binaries/main/bin"
QUASAR_BRIDGE_RELEASE_URL = "https://github.com/skrashevich/quasar-bridge/releases/latest/download"
EQUASAR_CERTS_BASE_URL = "https://raw.githubusercontent.com/krevetkqqq/lite-kit/main/certs"
EQUASAR_CERT_SHA256 = {
    "fullchain.pem": "0c91567966c89c8c5cc8bebb98177fd3e34562d8ee1b7837454f9eadf3ba75d9",
    "quasar-all.key": "a6b5557a32fef14330920e1c8bac65a9bd8b2550ebcb9534ee421408d3097489",
}
SOLOIST_KIT_MAX_AGE_SEC = 30 * 24 * 3600

BACKUP_FILES = (
    "/system/vendor/quasar/launch.json",
    "/system/vendor/quasar/ota_script.pub",
    "/system/vendor/quasar/device_ota_update.sh",
    "/system/vendor/quasar/quasar.cfg",
)

PROVISION_STEP_DEFS = [
    ("connect", "Подключение и диагностика"),
    ("backup", "Резервная копия прошивки"),
    ("cleanup", "Очистка места на колонке"),
    ("lock_adb_ota", "Закрепление ADB и защита от OTA"),
    ("install_ssh", "Установка SSH (Dropbear)"),
    ("install_quasar_bridge", "Установка Quasar Bridge"),
    ("install_standalone", "Автономный движок Жоры"),
    ("install_soloist", "Установка Spotify Soloist"),
    ("install_wakeword", "Активация по слову «Жора» (TFLite)"),
    ("reboot_verify", "Перезагрузка и проверка"),
]


def _decode_b64_flex(text: str) -> bytes:
    import base64
    s = (text or "").strip().replace("-", "+").replace("_", "/")
    if len(s) % 4:
        s += "=" * (4 - (len(s) % 4))
    return base64.b64decode(s)


def _looks_like_subscription_url(raw: str) -> bool:
    """Detect v2ray/Outline subscription URLs while leaving regular HTTP proxies alone."""
    import urllib.parse

    s = str(raw or "").strip()
    low = s.lower()
    if not low.startswith(("https://", "http://", "ssconf://")):
        return False
    u = urllib.parse.urlparse(s)
    if not u.hostname:
        return False
    if u.username or u.password:
        return False
    if low.startswith("ssconf://"):
        return True
    return len((u.path or "").strip("/")) > 0 or bool(u.query)


_INFO_NODE_MARKERS = (
    "трафик",
    "осталось",
    "истекает",
    "подписк",
    "expire",
    "traffic",
    "remaining",
    "support",
    "помощь",
    "бот",
    "обновит",
    "инфо",
)
_RU_NODE_MARKERS = ("россия", "russia", "moscow", "москва", "🇷🇺")


def _is_info_vpn_node(parsed: dict[str, Any]) -> bool:
    """Filter informational banner entries commonly injected into subscription lists."""
    srv = str(parsed.get("server") or "").strip().lower()
    if not srv or srv in {"127.0.0.1", "0.0.0.0", "localhost", "::1"}:
        return True
    label = str(parsed.get("label") or "").strip().lower()
    return any(m in label for m in _INFO_NODE_MARKERS)


def _vpn_node_priority(uri: str, parsed: dict[str, Any]) -> tuple[int, int]:
    """Rank VPN nodes: prefer VLESS Reality/TLS, Trojan, VMess, AmneziaWG, Outline, WireGuard."""
    proto = str(parsed.get("protocol") or "").strip().lower()
    low_uri = str(uri or "").lower()
    if proto == "vless":
        rank = 0 if ("security=reality" in low_uri or "pbk=" in low_uri) else 1
    elif proto == "trojan":
        rank = 2
    elif proto == "vmess":
        rank = 3
    elif proto == "amneziawg":
        rank = 4
    elif proto == "shadowsocks":
        rank = 5
    else:
        rank = 6
    label = str(parsed.get("label") or "").strip().lower()
    is_ru = 1 if any(m in label for m in _RU_NODE_MARKERS) else 0
    return (rank, is_ru)


def _looks_like_clash_yaml(raw: str) -> bool:
    s = str(raw or "").strip()
    if not s or s.lower().startswith(("vless://", "vmess://", "trojan://", "ss://", "ssconf://", "http://", "https://", "socks5://", "socks5h://")):
        return False
    if "[interface]" in s.lower() and "[peer]" in s.lower():
        return False
    return bool(re.search(r"(?m)^proxies\s*:", s))


def _strip_yaml_inline_comment(val: str) -> str:
    in_s = False
    in_d = False
    esc_next = False
    for i, ch in enumerate(val):
        if esc_next:
            esc_next = False
            continue
        if in_d and ch == "\\":
            esc_next = True
            continue
        if ch == "'" and not in_d:
            in_s = not in_s
        elif ch == '"' and not in_s:
            in_d = not in_d
        elif ch == "#" and not in_s and not in_d and (i == 0 or val[i - 1].isspace()):
            return val[:i].rstrip()
    return val.strip()


def _parse_yaml_scalar(raw: str) -> Any:
    s = _strip_yaml_inline_comment(str(raw or "").strip())
    if not s or s in ("null", "~", "Null", "NULL"):
        return ""
    if len(s) >= 2 and ((s[0] == '"' and s[-1] == '"') or (s[0] == "'" and s[-1] == "'")):
        inner = s[1:-1]
        if s[0] == '"':
            inner = inner.replace('\\"', '"').replace("\\\\", "\\")
        else:
            inner = inner.replace("''", "'")
        return inner
    low = s.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if re.fullmatch(r"-?\d+", s):
        try:
            return int(s)
        except ValueError:
            pass
    return s


def _split_yaml_flow(s: str, sep: str = ",") -> list[str]:
    parts: list[str] = []
    cur: list[str] = []
    depth = 0
    in_s = False
    in_d = False
    esc_next = False
    for ch in s:
        if esc_next:
            cur.append(ch)
            esc_next = False
            continue
        if in_d and ch == "\\":
            cur.append(ch)
            esc_next = True
            continue
        if ch == "'" and not in_d:
            in_s = not in_s
            cur.append(ch)
            continue
        if ch == '"' and not in_s:
            in_d = not in_d
            cur.append(ch)
            continue
        if not in_s and not in_d:
            if ch in "{[":
                depth += 1
            elif ch in "}]":
                depth = max(0, depth - 1)
            elif ch == sep and depth == 0:
                parts.append("".join(cur).strip())
                cur = []
                continue
        cur.append(ch)
    tail = "".join(cur).strip()
    if tail:
        parts.append(tail)
    return parts


def _parse_yaml_flow_dict(raw: str) -> dict[str, Any]:
    s = raw.strip()
    if not (s.startswith("{") and s.endswith("}")):
        return {}
    out: dict[str, Any] = {}
    for item in _split_yaml_flow(s[1:-1], ","):
        if ":" not in item:
            continue
        k_raw, v_raw = item.split(":", 1)
        k = str(_parse_yaml_scalar(k_raw)).strip()
        v_s = _strip_yaml_inline_comment(v_raw.strip())
        if not k:
            continue
        if v_s.startswith("{") and v_s.endswith("}"):
            out[k] = _parse_yaml_flow_dict(v_s)
        elif v_s.startswith("[") and v_s.endswith("]"):
            out[k] = [_parse_yaml_scalar(x) for x in _split_yaml_flow(v_s[1:-1], ",")]
        else:
            out[k] = _parse_yaml_scalar(v_s)
    return out


def _parse_clash_proxy_blocks(text: str) -> list[dict[str, Any]]:
    lines = text.splitlines()
    in_proxies = False
    base_indent = 0
    proxies: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    cur_indent = 0
    # stack of (indent, dict_ref) for nested blocks like reality-opts / ws-opts / headers
    stack: list[tuple[int, dict[str, Any]]] = []

    def _flush() -> None:
        nonlocal cur, stack
        if cur:
            proxies.append(cur)
        cur = None
        stack = []

    for raw_ln in lines:
        stripped = raw_ln.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw_ln) - len(raw_ln.lstrip(" "))
        if not in_proxies:
            if re.match(r"^proxies\s*:\s*$", stripped) or re.match(r"^proxies\s*:\s*\[", stripped):
                in_proxies = True
                base_indent = indent
                if "[" in stripped and "]" in stripped:
                    inner = stripped[stripped.index("[") + 1 : stripped.rindex("]")]
                    for item in _split_yaml_flow(inner, ","):
                        d = _parse_yaml_flow_dict(item)
                        if d:
                            proxies.append(d)
                    break
            continue

        # End of proxies section on another top-level key
        if indent <= base_indent and not stripped.startswith("-"):
            break

        if stripped.startswith("- "):
            after = stripped[2:].strip()
            # Item of the proxies list (allow same indent or slightly indented)
            if cur is None or indent <= cur_indent:
                _flush()
                cur_indent = indent
                if after.startswith("{") and after.endswith("}"):
                    cur = _parse_yaml_flow_dict(after)
                    _flush()
                    continue
                cur = {}
                stack = [(indent + 2, cur)]
                if ":" in after:
                    k_raw, v_raw = after.split(":", 1)
                    k = str(_parse_yaml_scalar(k_raw)).strip()
                    v_s = _strip_yaml_inline_comment(v_raw.strip())
                    if v_s.startswith("{") and v_s.endswith("}"):
                        cur[k] = _parse_yaml_flow_dict(v_s)
                    elif v_s == "":
                        sub: dict[str, Any] = {}
                        cur[k] = sub
                        stack.append((indent + 3, sub))
                    else:
                        cur[k] = _parse_yaml_scalar(v_s)
                continue

        if cur is None or ":" not in stripped:
            continue

        while len(stack) > 1 and indent < stack[-1][0]:
            stack.pop()
        target = stack[-1][1]
        k_raw, v_raw = stripped.split(":", 1)
        k = str(_parse_yaml_scalar(k_raw)).strip()
        v_s = _strip_yaml_inline_comment(v_raw.strip())
        if not k:
            continue
        if v_s.startswith("{") and v_s.endswith("}"):
            target[k] = _parse_yaml_flow_dict(v_s)
        elif v_s.startswith("[") and v_s.endswith("]"):
            target[k] = [_parse_yaml_scalar(x) for x in _split_yaml_flow(v_s[1:-1], ",")]
        elif v_s == "":
            sub = {}
            target[k] = sub
            stack.append((indent + 2, sub))
        else:
            target[k] = _parse_yaml_scalar(v_s)

    _flush()
    return proxies


def _clash_proxy_to_uri(p: dict[str, Any]) -> str:
    import base64
    import urllib.parse

    ptype = str(p.get("type") or "").strip().lower()
    server = str(p.get("server") or "").strip()
    try:
        port = int(p.get("port") or 0)
    except (TypeError, ValueError):
        port = 0
    if not server or port <= 0:
        return ""
    host_fmt = f"[{server}]" if (":" in server and not server.startswith("[")) else server
    name = str(p.get("name") or server).strip()
    frag = urllib.parse.quote(name, safe="")

    if ptype == "vless":
        uid = str(p.get("uuid") or "").strip()
        if not uid:
            return ""
        q: dict[str, str] = {"encryption": "none"}
        net = str(p.get("network") or "tcp").strip().lower()
        q["type"] = net if net in ("tcp", "ws", "grpc", "http", "h2") else "tcp"
        ro = p.get("reality-opts") if isinstance(p.get("reality-opts"), dict) else {}
        if ro and str(ro.get("public-key") or "").strip():
            q["security"] = "reality"
            q["pbk"] = str(ro.get("public-key")).strip()
            if str(ro.get("short-id") or "").strip():
                q["sid"] = str(ro.get("short-id")).strip()
        elif bool(p.get("tls")):
            q["security"] = "tls"
        else:
            q["security"] = "none"
        sni = str(p.get("servername") or p.get("sni") or "").strip()
        if sni:
            q["sni"] = sni
        fp = str(p.get("client-fingerprint") or p.get("fp") or "").strip()
        if fp:
            q["fp"] = fp
        flow = str(p.get("flow") or "").strip()
        if flow:
            q["flow"] = flow
        if q["type"] == "ws":
            wso = p.get("ws-opts") if isinstance(p.get("ws-opts"), dict) else {}
            if str(wso.get("path") or "").strip():
                q["path"] = str(wso.get("path")).strip()
            hdrs = wso.get("headers") if isinstance(wso.get("headers"), dict) else {}
            ws_host = str(hdrs.get("Host") or hdrs.get("host") or "").strip()
            if ws_host:
                q["host"] = ws_host
        elif q["type"] == "grpc":
            go = p.get("grpc-opts") if isinstance(p.get("grpc-opts"), dict) else {}
            if str(go.get("grpc-service-name") or "").strip():
                q["serviceName"] = str(go.get("grpc-service-name")).strip()
        return f"vless://{urllib.parse.quote(uid, safe='-')}@{host_fmt}:{port}?{urllib.parse.urlencode(q)}#{frag}"

    if ptype == "vmess":
        uid = str(p.get("uuid") or "").strip()
        if not uid:
            return ""
        net = str(p.get("network") or "tcp").strip().lower()
        wso = p.get("ws-opts") if isinstance(p.get("ws-opts"), dict) else {}
        hdrs = wso.get("headers") if isinstance(wso.get("headers"), dict) else {}
        go = p.get("grpc-opts") if isinstance(p.get("grpc-opts"), dict) else {}
        path_val = str(wso.get("path") or go.get("grpc-service-name") or "").strip()
        host_val = str(hdrs.get("Host") or hdrs.get("host") or p.get("servername") or "").strip()
        vm = {
            "v": "2",
            "ps": name,
            "add": server,
            "port": str(port),
            "id": uid,
            "aid": str(p.get("alterId") or 0),
            "scy": str(p.get("cipher") or "auto"),
            "net": net,
            "type": "none",
            "host": host_val,
            "path": path_val,
            "tls": "tls" if bool(p.get("tls")) else "",
            "sni": str(p.get("servername") or p.get("sni") or "").strip(),
        }
        b64 = base64.b64encode(json.dumps(vm, ensure_ascii=False).encode("utf-8")).decode("ascii")
        return f"vmess://{b64}"

    if ptype == "trojan":
        pw = str(p.get("password") or "").strip()
        if not pw:
            return ""
        q = {}
        sni = str(p.get("sni") or p.get("servername") or "").strip()
        if sni:
            q["sni"] = sni
        net = str(p.get("network") or "tcp").strip().lower()
        if net in ("ws", "grpc"):
            q["type"] = net
        if net == "ws":
            wso = p.get("ws-opts") if isinstance(p.get("ws-opts"), dict) else {}
            if str(wso.get("path") or "").strip():
                q["path"] = str(wso.get("path")).strip()
            hdrs = wso.get("headers") if isinstance(wso.get("headers"), dict) else {}
            ws_host = str(hdrs.get("Host") or hdrs.get("host") or "").strip()
            if ws_host:
                q["host"] = ws_host
        elif net == "grpc":
            go = p.get("grpc-opts") if isinstance(p.get("grpc-opts"), dict) else {}
            if str(go.get("grpc-service-name") or "").strip():
                q["serviceName"] = str(go.get("grpc-service-name")).strip()
        if bool(p.get("skip-cert-verify")):
            q["allowInsecure"] = "1"
        qs = f"?{urllib.parse.urlencode(q)}" if q else ""
        return f"trojan://{urllib.parse.quote(pw, safe='')}@{host_fmt}:{port}{qs}#{frag}"

    if ptype == "ss":
        cipher = str(p.get("cipher") or "").strip()
        pw = str(p.get("password") or "").strip()
        if not cipher or not pw:
            return ""
        creds = base64.urlsafe_b64encode(f"{cipher}:{pw}".encode("utf-8")).decode("ascii").rstrip("=")
        return f"ss://{creds}@{host_fmt}:{port}#{frag}"

    if ptype in ("socks5", "http"):
        user = str(p.get("username") or "").strip()
        pw = str(p.get("password") or "").strip()
        auth = ""
        if user:
            auth = urllib.parse.quote(user, safe="")
            if pw:
                auth += ":" + urllib.parse.quote(pw, safe="")
            auth += "@"
        return f"{ptype}://{auth}{host_fmt}:{port}#{frag}"

    return ""


def parse_clash_yaml_proxies(raw: str) -> list[str]:
    uris: list[str] = []
    for block in _parse_clash_proxy_blocks(str(raw or "")):
        u = _clash_proxy_to_uri(block)
        if u:
            uris.append(u)
    return uris


def resolve_vpn_yaml_nodes(raw: str) -> dict[str, Any]:
    candidates = parse_clash_yaml_proxies(raw)
    seen: set[str] = set()
    real_nodes: list[dict[str, Any]] = []
    info_nodes: list[dict[str, Any]] = []
    for uri in candidates:
        if uri in seen:
            continue
        seen.add(uri)
        p = parse_vpn_config_preview(uri)
        if not p.get("ok"):
            continue
        entry = {**p, "uri": uri}
        if _is_info_vpn_node(p):
            info_nodes.append(entry)
        else:
            real_nodes.append(entry)
    nodes = real_nodes if real_nodes else info_nodes
    if not nodes:
        return {
            "ok": False,
            "error": "В файле Clash/Mihomo YAML не найдено поддерживаемых серверов (VLESS, VMess, Trojan, Shadowsocks, SOCKS5/HTTP).",
        }
    nodes.sort(key=lambda n: _vpn_node_priority(n["uri"], n))
    return {"ok": True, "count": len(nodes), "best": nodes[0], "nodes": nodes, "from_clash_yaml": True}


def resolve_vpn_subscription(sub_url: str, timeout: float = 12.0) -> dict[str, Any]:
    """Download a v2ray/Outline subscription URL and return prioritized VPN node URIs."""
    import base64
    import ssl
    import urllib.parse

    raw_url = str(sub_url or "").strip()
    if raw_url.lower().startswith("ssconf://"):
        fetch_url = "https://" + raw_url[9:]
    else:
        fetch_url = raw_url

    if os.name != "nt":
        try:
            req = urllib.request.Request(fetch_url, headers={"User-Agent": "v2rayN/6.50"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                text = resp.read().decode("utf-8", errors="replace").strip()
        except Exception:
            if ZAPPVPN.APP_VPN.get_proxy_url():
                try:
                    req_fb = urllib.request.Request(fetch_url, headers={"User-Agent": "v2rayN/6.50"})
                    with ZAPPVPN.open_url(req_fb, timeout=timeout, prefer_proxy=True) as resp:
                        text = resp.read().decode("utf-8", errors="replace").strip()
                except Exception:
                    return {
                        "ok": False,
                        "error": "Не удалось загрузить ссылку подписки. Проверь ссылку и доступ в интернет или вставь отдельный ключ (vless:// или vmess://).",
                    }
            else:
                return {
                    "ok": False,
                    "error": "Не удалось загрузить ссылку подписки. Проверь ссылку и доступ в интернет или вставь отдельный ключ (vless:// или vmess://).",
                }
    else:
        ssl_ctx = None
        try:
            import certifi
            ssl_ctx = ssl.create_default_context(cafile=certifi.where())
        except Exception:
            try:
                ssl_ctx = ssl.create_default_context()
            except Exception:
                ssl_ctx = None

        per_try_timeout = min(max(3.0, float(timeout)), 8.0)
        text = ""
        last_exc: Exception | None = None

        def _try_default(ua: str) -> str:
            req = urllib.request.Request(fetch_url, headers={"User-Agent": ua})
            try:
                resp_cm = urllib.request.urlopen(req, timeout=per_try_timeout, context=ssl_ctx)
            except TypeError:
                resp_cm = urllib.request.urlopen(req, timeout=per_try_timeout)
            with resp_cm as resp:
                return resp.read().decode("utf-8", errors="replace").strip()

        def _try_direct(ua: str) -> str:
            handlers: list[Any] = [urllib.request.ProxyHandler({})]
            if ssl_ctx is not None:
                handlers.append(urllib.request.HTTPSHandler(context=ssl_ctx))
            opener = urllib.request.build_opener(*handlers)
            req = urllib.request.Request(fetch_url, headers={"User-Agent": ua})
            with opener.open(req, timeout=per_try_timeout) as resp:
                return resp.read().decode("utf-8", errors="replace").strip()

        strategies = [
            lambda: _try_default("v2rayN/6.50"),
            lambda: _try_direct("v2rayN/6.50"),
            lambda: (time.sleep(0.3), _try_default("Happ/3.0"))[1],
        ]
        for fn in strategies:
            try:
                body = fn()
                if body:
                    text = body
                    break
            except Exception as exc:
                last_exc = exc

        if not text:
            if ZAPPVPN.APP_VPN.get_proxy_url():
                try:
                    req_fb = urllib.request.Request(fetch_url, headers={"User-Agent": "v2rayN/6.50"})
                    with ZAPPVPN.open_url(req_fb, timeout=per_try_timeout, prefer_proxy=True) as resp:
                        text = resp.read().decode("utf-8", errors="replace").strip()
                except Exception as exc:
                    last_exc = exc
        if not text:
            if last_exc is not None:
                safe_err = _redact(f"{type(last_exc).__name__}: {last_exc}", extra_secrets=[raw_url])
                print(f"[vpn-sub] failed to fetch subscription: {safe_err}", file=sys.stderr)
            return {
                "ok": False,
                "error": "Не удалось загрузить ссылку подписки. Проверь ссылку и доступ в интернет или вставь отдельный ключ (vless:// или vmess://).",
            }

    candidates: list[str] = []
    if text.startswith("{"):
        try:
            obj = json.loads(text)
            if isinstance(obj, dict) and all(obj.get(k) for k in ("server", "server_port", "password", "method")):
                creds = base64.urlsafe_b64encode(f"{obj['method']}:{obj['password']}".encode("utf-8")).decode("ascii").rstrip("=")
                frag = urllib.parse.quote(str(obj.get("remarks") or obj.get("name") or obj["server"]))
                candidates.append(f"ss://{creds}@{obj['server']}:{obj['server_port']}/?outline=1#{frag}")
        except Exception:
            pass

    if not candidates:
        supported_prefixes = ("vless://", "vmess://", "trojan://", "ss://")
        plain_lines = [ln.strip() for ln in text.splitlines() if ln.strip().lower().startswith(supported_prefixes)]
        if plain_lines:
            candidates = plain_lines
        elif _looks_like_clash_yaml(text):
            candidates = parse_clash_yaml_proxies(text)
        else:
            try:
                decoded = _decode_b64_flex("".join(text.split())).decode("utf-8", errors="replace")
                if _looks_like_clash_yaml(decoded):
                    candidates = parse_clash_yaml_proxies(decoded)
                else:
                    candidates = [ln.strip() for ln in decoded.splitlines() if ln.strip().lower().startswith(supported_prefixes)]
            except Exception:
                candidates = []

    seen: set[str] = set()
    real_nodes: list[dict[str, Any]] = []
    info_nodes: list[dict[str, Any]] = []
    for uri in candidates:
        if uri in seen:
            continue
        seen.add(uri)
        p = parse_vpn_config_preview(uri)
        if not p.get("ok"):
            continue
        entry = {**p, "uri": uri}
        if _is_info_vpn_node(p):
            info_nodes.append(entry)
        else:
            real_nodes.append(entry)

    nodes = real_nodes if real_nodes else info_nodes
    if not nodes:
        return {
            "ok": False,
            "error": "Не удалось найти рабочие серверы внутри ссылки подписки. Попробуй скопировать отдельный ключ (vless:// или vmess://).",
        }

    nodes.sort(key=lambda n: _vpn_node_priority(n["uri"], n))
    return {"ok": True, "count": len(nodes), "best": nodes[0], "nodes": nodes}


def _pick_vpn_fallback_uris(
    nodes: list[dict[str, Any]],
    best_uri: str,
    max_fallbacks: int = 3,
) -> list[str]:
    """Select up to max_fallbacks sing-box-compatible backup node URIs, preferring distinct hosts."""
    if max_fallbacks <= 0 or not nodes:
        return []
    supported = ("vless://", "vmess://", "trojan://", "ss://")
    best_clean = str(best_uri or "").strip()
    best_server = ""
    for n in nodes:
        if str(n.get("uri") or "").strip() == best_clean:
            best_server = str(n.get("server") or "").strip().lower()
            break

    fallbacks: list[str] = []
    seen_uri: set[str] = {best_clean} if best_clean else set()
    seen_host: set[str] = {best_server} if best_server else set()
    seen_hp: set[str] = set()
    for n in nodes:
        if str(n.get("uri") or "").strip() == best_clean:
            srv = str(n.get("server") or "").strip().lower()
            prt = str(n.get("port") or "").strip()
            if srv:
                seen_hp.add(f"{srv}:{prt}")
            break

    # Pass 1: distinct server hostnames.
    for n in nodes:
        if len(fallbacks) >= max_fallbacks:
            return fallbacks
        uri = str(n.get("uri") or "").strip()
        if not uri or uri in seen_uri or not uri.lower().startswith(supported):
            continue
        srv = str(n.get("server") or "").strip().lower()
        prt = str(n.get("port") or "").strip()
        if srv and srv in seen_host:
            continue
        seen_uri.add(uri)
        if srv:
            seen_host.add(srv)
            seen_hp.add(f"{srv}:{prt}")
        fallbacks.append(uri)

    # Pass 2: fill remaining slots with distinct server:port nodes.
    for n in nodes:
        if len(fallbacks) >= max_fallbacks:
            return fallbacks
        uri = str(n.get("uri") or "").strip()
        if not uri or uri in seen_uri or not uri.lower().startswith(supported):
            continue
        srv = str(n.get("server") or "").strip().lower()
        prt = str(n.get("port") or "").strip()
        hp = f"{srv}:{prt}" if srv else ""
        if hp and hp in seen_hp:
            continue
        seen_uri.add(uri)
        if hp:
            seen_hp.add(hp)
        fallbacks.append(uri)
    return fallbacks


def parse_vpn_config_preview(raw: str) -> dict[str, Any]:
    """Quick cross-platform preview parser for consumer VPN URIs and WG/AmneziaWG .conf files."""
    import urllib.parse

    s = str(raw or "").strip()
    if not s:
        return {"ok": False, "error": "Вставь ключ VPN или загрузи файл .conf"}
    low = s.lower()

    if low.startswith(("vless://", "trojan://")):
        proto = "vless" if low.startswith("vless://") else "trojan"
        u = urllib.parse.urlparse(s)
        host = (u.hostname or "").strip()
        port = u.port or 443
        user = (u.username or "").strip()
        if not host or not user:
            return {"ok": False, "error": f"В ссылке {proto}:// не хватает адреса сервера или ключа"}
        label = urllib.parse.unquote(u.fragment or "").strip() or host
        return {
            "ok": True,
            "protocol": proto,
            "protocol_label": "VLESS" if proto == "vless" else "Trojan",
            "server": host,
            "port": int(port),
            "label": label,
        }

    if low.startswith("vmess://"):
        try:
            body = s[8:].strip()
            data = json.loads(_decode_b64_flex(body).decode("utf-8", errors="replace"))
            host = str(data.get("add") or "").strip()
            port = int(data.get("port") or 0)
            uid = str(data.get("id") or "").strip()
            if not host or port <= 0 or not uid:
                raise ValueError("missing fields")
            label = str(data.get("ps") or host).strip() or host
            return {
                "ok": True,
                "protocol": "vmess",
                "protocol_label": "VMess",
                "server": host,
                "port": port,
                "label": label,
            }
        except Exception:
            return {"ok": False, "error": "Не удалось распознать ссылку vmess://"}

    if low.startswith("ss://"):
        try:
            rest = s[5:]
            frag = ""
            if "#" in rest:
                rest, frag = rest.split("#", 1)
                frag = urllib.parse.unquote(frag).strip()
            if "@" in rest:
                u = urllib.parse.urlparse("ss://" + rest)
                host = (u.hostname or "").strip()
                port = u.port or 0
                if not host or port <= 0:
                    raise ValueError("missing host/port")
            else:
                path_part = rest.split("?", 1)[0].rstrip("/")
                decoded = _decode_b64_flex(path_part).decode("utf-8", errors="replace")
                _, addr = decoded.rsplit("@", 1)
                if addr.startswith("[") and "]:" in addr:
                    host, port_s = addr[1:].split("]:", 1)
                else:
                    host, port_s = addr.rsplit(":", 1)
                port = int(port_s)
            if not host or port <= 0:
                raise ValueError("invalid endpoint")
            return {
                "ok": True,
                "protocol": "shadowsocks",
                "protocol_label": "Outline (Shadowsocks)",
                "server": host,
                "port": int(port),
                "label": frag or host,
            }
        except Exception:
            return {"ok": False, "error": "Не удалось распознать ключ Outline / ss://"}

    if _looks_like_clash_yaml(s):
        parsed_yaml = resolve_vpn_yaml_nodes(s)
        if not parsed_yaml.get("ok"):
            return parsed_yaml
        best = parsed_yaml["best"]
        return {
            "ok": True,
            "protocol": "clash_yaml",
            "protocol_label": f"Clash YAML ({parsed_yaml['count']} узл.)",
            "server": best.get("server", ""),
            "port": best.get("port", 443),
            "label": best.get("label", best.get("server", "")),
            "is_subscription": True,
            "node_count": parsed_yaml["count"],
        }

    if _looks_like_subscription_url(s):
        norm_url = ("https://" + s[9:]) if low.startswith("ssconf://") else s
        u = urllib.parse.urlparse(norm_url)
        host = (u.hostname or "").strip()
        port = u.port or (443 if (u.scheme or "").lower() == "https" else 80)
        return {
            "ok": True,
            "protocol": "subscription",
            "protocol_label": "Подписка v2ray",
            "server": host,
            "port": int(port),
            "label": host,
            "is_subscription": True,
        }

    if low.startswith(("http://", "https://", "socks5://", "socks5h://")):
        u = urllib.parse.urlparse(s)
        host = (u.hostname or "").strip()
        if not host:
            return {"ok": False, "error": "В адресе прокси не указан сервер"}
        scheme = (u.scheme or "").lower()
        default_port = 443 if scheme == "https" else (1080 if "socks" in scheme else 8080)
        port = u.port or default_port
        proto = "socks5" if "socks" in scheme else scheme
        label = urllib.parse.unquote(u.fragment or "").strip() or host
        return {
            "ok": True,
            "protocol": proto,
            "protocol_label": "SOCKS5" if proto == "socks5" else "HTTP-прокси",
            "server": host,
            "port": int(port),
            "label": label,
        }

    if "[interface]" in low and "[peer]" in low:
        kv: dict[str, str] = {}
        awg_keys = {"jc", "jmin", "jmax", "s1", "s2", "h1", "h2", "h3", "h4"}
        is_awg = False
        for line in s.splitlines():
            ln = line.strip()
            if not ln or ln.startswith(("#", ";", "[")) or "=" not in ln:
                continue
            k, v = ln.split("=", 1)
            kl = k.strip().lower()
            kv[kl] = v.strip()
            if kl in awg_keys:
                is_awg = True
        endpoint = kv.get("endpoint", "")
        if not kv.get("privatekey") or not kv.get("publickey") or not kv.get("address") or ":" not in endpoint:
            return {"ok": False, "error": "В файле .conf не хватает PrivateKey, Address, PublicKey или Endpoint"}
        host, port_s = endpoint.rsplit(":", 1)
        host = host.strip("[]")
        try:
            port = int(port_s)
        except ValueError:
            return {"ok": False, "error": "Некорректный порт Endpoint в файле .conf"}
        proto = "amneziawg" if is_awg else "wireguard"
        return {
            "ok": True,
            "protocol": proto,
            "protocol_label": "AmneziaWG" if is_awg else "WireGuard",
            "server": host,
            "port": port,
            "label": host,
        }

    return {
        "ok": False,
        "error": "Не узнал формат. Подойдёт vless://, vmess://, trojan://, ss:// (Outline) или файл .conf (WireGuard / AmneziaWG).",
    }


def _locate_standalone_bin(target: str) -> Path | None:
    """Locate bundled or dev-built zhora-standalone binary for arm64, armv7, or host."""
    if target == "host":
        fname = "zhora-standalone-host.exe" if os.name == "nt" else "zhora-standalone-host"
    elif target == "arm64":
        fname = "zhora-standalone-linux-arm64"
    elif target == "armv7":
        fname = "zhora-standalone-linux-armv7"
    else:
        return None
    cand = _resource_path(f"provisioner/standalone/{fname}")
    if cand.is_file() and cand.stat().st_size > 1_000_000:
        return cand
    return None


def _pick_free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _friendly_vpn_test_error(raw_err: str, protocol: str = "") -> str:
    """Convert raw Go/HTTP/network VPN test errors into friendly Russian messages."""
    msg = str(raw_err or "").strip()
    low = msg.lower()
    proto = str(protocol or "").strip().lower()

    if any(k in low for k in ("tls", "x509", "certificate", "handshake")):
        return "Ошибка защищённого соединения с VPN-сервером. Проверь параметры ключа (SNI, Reality или сертификат)."

    if any(k in low for k in ("deadline exceeded", "client.timeout", "i/o timeout", "timed out", "timeout")):
        if proto == "wireguard":
            return (
                "Сервер VPN не ответил вовремя. В РФ обычный WireGuard часто блокируют провайдеры — "
                "попробуй AmneziaWG, VLESS или Outline (или проверь, работает ли сервер)."
            )
        return "Сервер VPN не ответил вовремя. Проверь ключ, доступность сервера и интернет на компьютере."

    if any(k in low for k in ("no such host", "lookup ", "dns")):
        return "Не удалось найти адрес VPN-сервера. Проверь, что в ключе нет опечаток и на компьютере есть интернет."

    if any(k in low for k in ("connection refused", "reset by peer", "bad gateway", "eof")):
        return "VPN-сервер отклонил подключение. Проверь ключ, порт или срок действия подписки."

    has_tech = any(k in low for k in ("http://", "https://", 'get "', 'post "', "dial ", "tcp", "udp", "error:"))
    has_cyrillic = bool(re.search(r"[а-яё]", low))
    if not msg or has_tech or not has_cyrillic:
        return "Не удалось подключиться через этот VPN-ключ. Проверь ключ или попробуй другой сервер."

    return _redact(msg)


def _test_vpn_on_station(
    raw_config: str,
    station_ip: str,
    cfg: dict | None = None,
    timeout: float = 25.0,
) -> dict[str, Any] | None:
    """Run --test-vpn directly on the speaker via SSH when available.

    Returns None when SSH or the standalone binary is unavailable so caller can fall back to PC testing.
    """
    ip = str(station_ip or "").strip()
    if not ip:
        return None
    ssh_port = int(((cfg or {}).get("station") or {}).get("ssh_port") or 2222)
    if not _tcp_open(ip, ssh_port, timeout=0.8):
        return None
    try:
        t = SshTransport(ip, cfg=cfg, port=ssh_port, timeout=5)
    except Exception:
        return None
    tmp_cfg = "/tmp/zhora-vpn-test.json"
    try:
        rc_bin, bin_out = t.run(
            "if [ -x /bkupgrade/data/local/opt/zhora-standalone/zhora-standalone ]; then "
            "echo /bkupgrade/data/local/opt/zhora-standalone/zhora-standalone; "
            "elif [ -x /data/opt/zhora-standalone/zhora-standalone ]; then "
            "echo /data/opt/zhora-standalone/zhora-standalone; fi",
            timeout=8.0,
        )
        remote_bin = (bin_out or "").strip().splitlines()[-1].strip() if rc_bin == 0 and (bin_out or "").strip() else ""
        if not remote_bin:
            return None
        payload = json.dumps(
            {
                "listen": "127.0.0.1:18799",
                "data_dir": "/tmp",
                "vpn": {
                    "enabled": True,
                    "config": str(raw_config or "").strip(),
                    "proxy_listen": "127.0.0.1:18798",
                },
            },
            ensure_ascii=False,
        ).encode("utf-8")
        t.push_bytes(payload, tmp_cfg, mode=0o600)
        rc, out = t.run(
            f"{shlex.quote(remote_bin)} --config {shlex.quote(tmp_cfg)} --test-vpn 2>&1",
            timeout=timeout,
        )
        out_line = (out or "").strip().splitlines()[-1:] or [""]
        try:
            res = json.loads(out_line[0])
        except Exception:
            res = {}
        if rc == 0 and res.get("ok"):
            return {
                "ok": True,
                "tested_on": "station",
                "latency_ms": res.get("latency_ms"),
                "exit_ip": res.get("exit_ip", ""),
            }
        return {
            "ok": False,
            "tested_on": "station",
            "error": str(res.get("error") or (out or "").strip()[:300] or ""),
        }
    except subprocess.TimeoutExpired:
        return {"ok": False, "tested_on": "station", "error": "timeout"}
    except Exception:
        return None
    finally:
        try:
            t.run(f"rm -f {shlex.quote(tmp_cfg)}", timeout=5.0)
        except Exception:
            pass
        try:
            t.close()
        except Exception:
            pass


def _test_vpn_on_host(raw_config: str, parsed: dict[str, Any], timeout: float = 25.0) -> dict[str, Any]:
    proto = str(parsed.get("protocol") or "")
    host_bin = _locate_standalone_bin("host")
    if host_bin is None:
        return {
            **parsed,
            "ok": True,
            "validated_only": True,
            "tested_on": "pc",
            "message": f"Ключ {parsed['protocol_label']} распознан и готов к установке на колонку.",
        }
    port = _pick_free_loopback_port()
    lan_ip = ""
    if os.name == "nt":
        try:
            lan_ip = (ZC.detect_lan_ip() or "").strip()
        except Exception:
            lan_ip = ""

    def _run_once(bind_addr: str) -> tuple[bool, dict[str, Any], str]:
        with tempfile.TemporaryDirectory(prefix="zhora-vpn-test-") as td:
            vpn_cfg: dict[str, Any] = {
                "enabled": True,
                "config": str(raw_config or "").strip(),
                "proxy_listen": f"127.0.0.1:{port}",
            }
            if bind_addr:
                vpn_cfg["bind_address"] = bind_addr
            cfg_path = Path(td) / "config.json"
            cfg_path.write_text(
                json.dumps(
                    {
                        "listen": f"127.0.0.1:{_pick_free_loopback_port()}",
                        "data_dir": td,
                        "vpn": vpn_cfg,
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            run_kwargs: dict[str, Any] = {
                "capture_output": True,
                "text": True,
                "timeout": timeout,
                "check": False,
            }
            if os.name == "nt":
                run_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            proc = subprocess.run(
                [str(host_bin), "--config", str(cfg_path), "--test-vpn"],
                **run_kwargs,
            )
            out_line = (proc.stdout or "").strip().splitlines()[-1:] or [""]
            try:
                res = json.loads(out_line[0])
            except Exception:
                res = {}
            raw_err = str(res.get("error") or (proc.stderr or proc.stdout or "").strip()[:300] or "")
            return (proc.returncode == 0 and bool(res.get("ok"))), res, raw_err

    try:
        ok, res, raw_err = _run_once(lan_ip)
        if not ok and lan_ip:
            low_err = raw_err.lower()
            if any(k in low_err for k in ("bind:", "assign requested address", "wsabind")):
                ok, res, raw_err = _run_once("")
    except subprocess.TimeoutExpired:
        return {
            **parsed,
            "ok": False,
            "tested_on": "pc",
            "error": _friendly_vpn_test_error("timeout", protocol=proto),
        }
    except Exception as exc:
        return {
            **parsed,
            "ok": False,
            "tested_on": "pc",
            "error": _redact(
                _friendly_vpn_test_error(str(exc), protocol=proto),
                extra_secrets=[raw_config],
            ),
        }

    if ok:
        return {
            **parsed,
            "ok": True,
            "tested_on": "pc",
            "latency_ms": res.get("latency_ms"),
            "exit_ip": res.get("exit_ip", ""),
        }
    return {
        **parsed,
        "ok": False,
        "tested_on": "pc",
        "error": _redact(
            _friendly_vpn_test_error(raw_err, protocol=proto),
            extra_secrets=[raw_config],
        ),
    }


def test_standalone_vpn(
    raw_config: str,
    timeout: float = 25.0,
    *,
    station_ip: str = "",
    cfg: dict | None = None,
) -> dict[str, Any]:
    """Validate and live-test a VPN key or v2ray subscription (prefers testing directly on speaker)."""
    raw = str(raw_config or "").strip()
    if _looks_like_subscription_url(raw) or _looks_like_clash_yaml(raw):
        sub = resolve_vpn_yaml_nodes(raw) if _looks_like_clash_yaml(raw) else resolve_vpn_subscription(raw)
        if not sub.get("ok"):
            return sub
        nodes = list(sub.get("nodes") or [])
        tried = nodes[:4]
        first_err = ""
        first_where = "pc"
        for node in tried:
            uri = str(node.get("uri") or "")
            proto = str(node.get("protocol") or "")
            st_res = _test_vpn_on_station(uri, station_ip, cfg=cfg, timeout=timeout) if station_ip else None
            if st_res is not None:
                where = "station"
                if st_res.get("ok"):
                    return {
                        **node,
                        "ok": True,
                        "resolved_config": uri,
                        "fallback_configs": _pick_vpn_fallback_uris(nodes, uri, max_fallbacks=3),
                        "from_subscription": True,
                        "nodes_count": sub["count"],
                        "tested_on": where,
                        "latency_ms": st_res.get("latency_ms"),
                        "exit_ip": st_res.get("exit_ip", ""),
                    }
                err_txt = _redact(
                    _friendly_vpn_test_error(st_res.get("error", ""), protocol=proto),
                    extra_secrets=[raw, uri],
                )
            else:
                where = "pc"
                h_res = _test_vpn_on_host(uri, node, timeout=timeout)
                if h_res.get("ok"):
                    return {
                        **h_res,
                        "resolved_config": uri,
                        "fallback_configs": _pick_vpn_fallback_uris(nodes, uri, max_fallbacks=3),
                        "from_subscription": True,
                        "nodes_count": sub["count"],
                    }
                err_txt = _redact(str(h_res.get("error") or ""), extra_secrets=[raw, uri])
            if not first_err:
                first_err = err_txt
                first_where = where
        place_label = "прямо на колонке" if first_where == "station" else "на этом ПК"
        return {
            "ok": False,
            "from_subscription": True,
            "nodes_count": sub["count"],
            "tested_on": first_where,
            "error": f"Проверил {len(tried)} серв. из подписки {place_label} — ни один не ответил. {first_err}".strip(),
        }

    parsed = parse_vpn_config_preview(raw)
    if not parsed.get("ok"):
        return parsed
    proto = str(parsed.get("protocol") or "")
    if station_ip:
        st_res = _test_vpn_on_station(raw, station_ip, cfg=cfg, timeout=timeout)
        if st_res is not None:
            if st_res.get("ok"):
                return {
                    **parsed,
                    "ok": True,
                    "tested_on": "station",
                    "latency_ms": st_res.get("latency_ms"),
                    "exit_ip": st_res.get("exit_ip", ""),
                }
            return {
                **parsed,
                "ok": False,
                "tested_on": "station",
                "error": _redact(
                    _friendly_vpn_test_error(st_res.get("error", ""), protocol=proto),
                    extra_secrets=[raw],
                ),
            }
    return _test_vpn_on_host(raw, parsed, timeout=timeout)


def _render_standalone_init(install_dir: str) -> str:
    return f"""#!/bin/sh
# Autostart zhora-standalone (managed by Station Zhora).
BIN={install_dir}/zhora-standalone
CFG=/data/opt/zhora-standalone/config.json
PIDFILE=/var/run/zhora-standalone.pid
LOG=/tmp/zhora-standalone.log

start() {{
  [ -x "$BIN" ] || return 1
  pidof zhora-standalone >/dev/null 2>&1 && return 0
  ZHORA_MEM_LIMIT_MB=20 nohup "$BIN" --config "$CFG" --log-file "$LOG" </dev/null >/dev/null 2>&1 &
  echo $! > "$PIDFILE"
}}

stop() {{
  killall zhora-standalone 2>/dev/null || true
  rm -f "$PIDFILE"
}}

case "$1" in
  start)   start ;;
  stop)    stop ;;
  restart) stop; sleep 1; start ;;
  status)  pidof zhora-standalone >/dev/null 2>&1 ;;
esac
exit 0
"""


def get_wakeword_model_info() -> dict[str, Any]:
    """Return metadata for the bundled custom TFLite wake-word model."""
    ww_dir = _resource_path("provisioner/wakeword")
    info_path = ww_dir / "model_info.json"
    model_path = ww_dir / "model.tflite"
    if not info_path.is_file() or not model_path.is_file():
        return {"ok": False, "available": False, "error": "Модель «Жора» не найдена в пакете"}
    try:
        info = json.loads(info_path.read_text(encoding="utf-8"))
        info["ok"] = True
        info["available"] = True
        info.setdefault("size_bytes", model_path.stat().st_size)
        return info
    except Exception as exc:
        return {"ok": False, "available": False, "error": str(exc)}


def patch_wakeword_flags(
    base_flags_text: str,
    mode: str = "zhora_only",
    model_info: dict | None = None,
    sensitivity: int | None = None,
) -> str:
    """Update spotter flags.txt for the bundled «Жора» TFLite model."""
    info = model_info if isinstance(model_info, dict) else get_wakeword_model_info()
    recs = (info.get("recommended_thresholds") or {}) if isinstance(info, dict) else {}
    norm_mode = "zhora_and_alisa" if str(mode).strip().lower() == "zhora_and_alisa" else "zhora_only"
    pair = recs.get(norm_mode) or {}
    default_thr = "0.50:0.55" if norm_mode == "zhora_and_alisa" else "0.99:0.55"
    default_sub = "0.32:0.35" if norm_mode == "zhora_and_alisa" else "0.99:0.35"
    if sensitivity is not None:
        thr_val, sub_val = ZC.wakeword_thresholds_for_sensitivity(sensitivity, mode=norm_mode)
    else:
        thr_val = str(pair.get("thresholds") or default_thr)
        sub_val = str(pair.get("subthresholds") or default_sub)
    base_ver = str(info.get("version") or "ru-RU-custom-zhora-alisa-v1-int8-io")
    ver = base_ver if norm_mode == "zhora_and_alisa" else base_ver.replace("-alisa-", "-only-")

    replacements = {
        "commands": "1:2",
        "string-representations": "алиса:жора",
        "thresholds": thr_val,
        "subthresholds": sub_val,
        "use-tts-blocker": "false",
        "spotter-npu-model-path": "model.tflite",
        "spotter-npu-use-nnapi-delegate": "false",
        "spotter-npu-use-streaming": "true",
        "version": ver,
    }
    out_lines: list[str] = []
    seen: set[str] = set()
    for line in (base_flags_text or "").splitlines():
        key = line.split(" ", 1)[0].strip() if line.strip() else ""
        if key in replacements:
            out_lines.append(f"{key} {replacements[key]}")
            seen.add(key)
        else:
            out_lines.append(line)
    for k, v in replacements.items():
        if k not in seen:
            out_lines.append(f"{k} {v}")
    return "\n".join(out_lines) + "\n"


def patch_quasar_cfg_online_validation(cfg_text: str, disable_activation: bool = True) -> str:
    """Idempotently add or remove 'activation' in onlineSpotterValidationDisabledTypes.

    Uses regex so ${VARS} placeholders inside quasar.cfg are preserved untouched.
    """
    m = re.search(r'("onlineSpotterValidationDisabledTypes"\s*:\s*\[)([^\]]*)(\])', cfg_text or "")
    if not m:
        if disable_activation:
            raise RuntimeError("Ключ onlineSpotterValidationDisabledTypes не найден в quasar.cfg")
        return cfg_text
    raw_items = [x.strip().strip('"').strip("'") for x in m.group(2).split(",") if x.strip()]
    if disable_activation:
        if "activation" not in raw_items:
            raw_items.append("activation")
    else:
        raw_items = [x for x in raw_items if x != "activation"]
    inner = (" " + ", ".join(f'"{x}"' for x in raw_items) + " ") if raw_items else ""
    replacement = f"{m.group(1)}{inner}{m.group(3)}"
    return cfg_text[:m.start()] + replacement + cfg_text[m.end():]


def strip_activation_from_spotter_json(raw_json: str) -> str:
    """Remove activation/alisa model entry from spotter.json so firmware keeps local model."""
    data = json.loads(raw_json)
    models = data.get("models")
    if isinstance(models, list):
        data["models"] = [m for m in models if not (isinstance(m, dict) and m.get("type") == "activation/alisa")]
    return json.dumps(data, ensure_ascii=False)


def _resource_path(rel: str) -> Path:
    """Resolve bundled provisioner assets in frozen PyInstaller or source mode."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        cand = Path(sys._MEIPASS) / rel
        if cand.exists():
            return cand
    return Path(__file__).resolve().parent.parent / rel


def _tcp_open(host: str, port: int, timeout: float = 1.2) -> bool:
    if not host:
        return False
    kwargs: dict[str, Any] = {"timeout": timeout}
    if os.name == "nt" and ZC._is_rfc1918_ipv4(host):
        try:
            lan_ip = ZC.detect_lan_ip(host)
            if lan_ip and lan_ip != host:
                kwargs["source_address"] = (lan_ip, 0)
        except Exception:
            pass
    try:
        with socket.create_connection((host, int(port)), **kwargs):
            return True
    except OSError:
        return False


def _port_in_use_tcp(port: int) -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.2)
            return s.connect_ex(("127.0.0.1", int(port))) == 0
    except OSError:
        return False


def _map_qb_arch(uname_m: str) -> str:
    m = (uname_m or "").strip().lower()
    if m in ("aarch64", "arm64"):
        return "arm64"
    if m in ("armv7l", "armv8l", "armv7", "armhf"):
        return "armv7"
    raise RuntimeError(f"Неподдерживаемая архитектура колонки: {uname_m or 'неизвестно'}")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read_tar_version(tar_bytes: bytes) -> str:
    """Read VERSION (or */VERSION) from an in-memory .tar.gz archive."""
    try:
        with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:gz") as tf:
            for member in tf.getmembers():
                norm = member.name.lstrip("./")
                if norm == "VERSION" or norm.endswith("/VERSION"):
                    if member.isfile():
                        f = tf.extractfile(member)
                        if f is not None:
                            return f.read().decode("utf-8", errors="replace").strip()
    except Exception:
        return ""
    return ""


def _parse_soloist_manifest(kit_dir: Path) -> dict[str, str]:
    """Parse MANIFEST.sha256 in a Soloist kit dir into {rel_path: sha256}."""
    manifest = kit_dir / "MANIFEST.sha256"
    files: dict[str, str] = {}
    if not manifest.is_file():
        return files
    for line in manifest.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if "  " not in line:
            continue
        h, p = line.split("  ", 1)
        rel = p[2:] if p.startswith("./") else p
        if rel and len(h) == 64:
            files[rel] = h.lower()
    return files


def _is_local_proxy_closed() -> bool:
    """Return True if configured system HTTP(S) proxy points to loopback and its TCP port is closed."""
    import urllib.parse

    proxies = urllib.request.getproxies() or {}
    for scheme in ("https", "http"):
        raw = str(proxies.get(scheme) or "").strip()
        if not raw:
            continue
        parsed = urllib.parse.urlparse(raw if "://" in raw else f"http://{raw}")
        host = (parsed.hostname or "").lower()
        port = parsed.port
        if host in ("127.0.0.1", "localhost", "::1") and port:
            if not _tcp_open(host, int(port), timeout=0.3):
                return True
    return False


def _download_bytes(url: str, timeout: float = 60.0) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "station-zhora-provisioner/1.0"})
    friendly_err = (
        "Не удалось скачать компонент установки с GitHub. "
        "Проверь доступ в интернет на компьютере (или проверь ключ VPN на шаге «Доступ к сервисам») и нажми «Повторить»."
    )
    for attempt in range(3):
        try:
            with ZAPPVPN.open_url(req, timeout=timeout) as resp:
                return resp.read()
        except (urllib.error.URLError, OSError, http.client.HTTPException):
            if attempt < 2:
                time.sleep(1.0 * (attempt + 1))
                continue
            raise RuntimeError(friendly_err) from None
    raise RuntimeError(friendly_err)


def ensure_equasar_certs(
    work_dir: Path,
    log_cb: Callable[[str], None] | None = None,
) -> tuple[Path, Path]:
    """Ensure eQuasar TLS cert and key exist in work_dir/certs with verified SHA-256."""
    certs_dir = work_dir / "certs"
    certs_dir.mkdir(parents=True, exist_ok=True)
    logged = False

    for name, expected_sha in EQUASAR_CERT_SHA256.items():
        dest = certs_dir / name
        if dest.is_file():
            try:
                if hashlib.sha256(dest.read_bytes()).hexdigest() == expected_sha:
                    continue
            except OSError:
                pass

        bundled = _resource_path(f"provisioner/equasar/certs/{name}")
        if bundled.is_file():
            try:
                raw_local = bundled.read_bytes()
                if hashlib.sha256(raw_local).hexdigest() == expected_sha:
                    tmp = certs_dir / f".{name}.{os.getpid()}.{threading.get_ident()}.tmp"
                    tmp.write_bytes(raw_local)
                    os.replace(tmp, dest)
                    if os.name != "nt":
                        os.chmod(dest, 0o600 if name.endswith(".key") else 0o644)
                    continue
            except OSError:
                pass

        if log_cb is not None and not logged:
            log_cb("Подготавливаю сертификаты стенда eQuasar...")
            logged = True

        data = _download_bytes(f"{EQUASAR_CERTS_BASE_URL}/{name}", timeout=10.0)
        if hashlib.sha256(data).hexdigest() != expected_sha:
            raise RuntimeError("Контрольная сумма TLS-сертификата стенда не совпала. Попробуй позже.")

        tmp = certs_dir / f".{name}.{os.getpid()}.{threading.get_ident()}.tmp"
        tmp.write_bytes(data)
        os.replace(tmp, dest)
        if os.name != "nt":
            os.chmod(dest, 0o600 if name.endswith(".key") else 0o644)

    return certs_dir / "fullchain.pem", certs_dir / "quasar-all.key"


def _redact(text: str, cfg: dict | None = None, extra_secrets: list[str] | None = None) -> str:
    out = ZC.redact_secrets(str(text or ""), cfg)
    for sec in extra_secrets or []:
        s = str(sec or "").strip()
        if len(s) >= 6 and s in out:
            out = out.replace(s, "***")
    return out


class StationTransport:
    """Common interface over ADB (:5555) and SSH (:2222)."""

    kind: str = "unknown"

    def run(self, cmd: str, timeout: float = 30.0) -> tuple[int, str]:
        raise NotImplementedError

    def push_bytes(
        self,
        data: bytes,
        remote_path: str,
        mode: int = 0o644,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> None:
        raise NotImplementedError

    def pull_bytes(self, remote_path: str) -> bytes:
        raise NotImplementedError

    def close(self) -> None:
        pass


class AdbTransport(StationTransport):
    kind = "adb"

    def __init__(self, host: str, port: int = 5555, timeout: float = 15.0):
        self.client = AdbTcpClient(host, port=port, timeout=timeout)
        self.client.connect()

    def run(self, cmd: str, timeout: float = 30.0) -> tuple[int, str]:
        return self.client.shell(cmd, timeout=timeout)

    def push_bytes(
        self,
        data: bytes,
        remote_path: str,
        mode: int = 0o644,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> None:
        self.client.push_bytes(data, remote_path, mode=mode, on_progress=on_progress)

    def pull_bytes(self, remote_path: str) -> bytes:
        return self.client.pull_bytes(remote_path)

    def close(self) -> None:
        self.client.close()


class SshTransport(StationTransport):
    kind = "ssh"

    def __init__(self, host: str, cfg: dict | None = None, port: int = 2222, timeout: int = 5):
        self.host = host.strip()
        self.cfg = dict(cfg or ZC.load_config())
        st = dict(self.cfg.get("station") or {})
        st["ip"] = self.host
        st["ssh_port"] = int(port)
        self.cfg["station"] = st
        self.timeout = timeout

    def _exec(self, remote_cmd: str, stdin_bytes: bytes | None = None, timeout: float = 30.0) -> subprocess.CompletedProcess:
        cmd = ZC.build_ssh_cmd(
            remote_cmd,
            cfg=self.cfg,
            connect_timeout=self.timeout,
            use_control_master=False,
            host_override=self.host,
            ignore_host_key=True,
        )
        kwargs: dict[str, Any] = {
            "input": stdin_bytes,
            "capture_output": True,
            "timeout": timeout,
            "check": False,
        }
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        return subprocess.run(cmd, **kwargs)

    def run(self, cmd: str, timeout: float = 30.0) -> tuple[int, str]:
        res = self._exec(cmd, timeout=timeout)
        out = (res.stdout + res.stderr).decode("utf-8", errors="replace")
        return res.returncode, out

    def push_bytes(
        self,
        data: bytes,
        remote_path: str,
        mode: int = 0o644,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> None:
        qp = shlex.quote(remote_path)
        qtmp = shlex.quote(f"{remote_path}.zhora.tmp")
        remote_dir = str(Path(remote_path).parent).replace("\\", "/")
        oct_mode = oct(mode & 0o7777)[2:]
        cmd = (
            f"mkdir -p {shlex.quote(remote_dir)} && "
            f"(cat > {qtmp} && chmod {oct_mode} {qtmp} && mv -f {qtmp} {qp} || "
            f"(rm -f {qtmp}; exit 1))"
        )
        push_timeout = max(120.0, len(data) / 50_000.0 + 60.0)
        res = self._exec(cmd, stdin_bytes=data, timeout=push_timeout)
        if res.returncode != 0:
            err = res.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"SSH push failed for {remote_path}: {err or res.returncode}")
        if on_progress:
            on_progress(len(data), len(data))

    def pull_bytes(self, remote_path: str) -> bytes:
        res = self._exec(f"cat {shlex.quote(remote_path)}", timeout=30.0)
        if res.returncode != 0:
            err = res.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"SSH pull failed for {remote_path}: {err or res.returncode}")
        return res.stdout


_PAIRED_SSH_KEYS: set[tuple[str, str]] = set()


def _authorize_local_ssh_key_over_transport(t: StationTransport, cfg: dict, host: str = "") -> bool:
    """When connected over ADB to a rooted station with dropbear, append this PC's SSH pubkey."""
    if getattr(t, "kind", "") != "adb":
        return False
    target_host = str(host or getattr(t, "host", "") or getattr(getattr(t, "client", None), "host", "")).strip()
    try:
        rc_chk, out_chk = t.run('[ "$(id -u 2>/dev/null)" = "0" ] && [ -x /etc/init.d/S99zdropbear ] && echo OK || true', timeout=8.0)
        if rc_chk != 0 or "OK" not in (out_chk or ""):
            return False
        priv_key, pub_key = _ensure_ssh_keypair(cfg)
        if not pub_key:
            return False
        cache_key = (target_host, pub_key)
        if target_host and cache_key in _PAIRED_SSH_KEYS:
            return False
        qpub = shlex.quote(pub_key)
        rw_snip = _remount_rw_snippet("/root", "_WAS_RO")
        rc_add, _ = t.run(
            f"if grep -qF {qpub} /root/.ssh/authorized_keys 2>/dev/null; then exit 0; fi; "
            f"{rw_snip}; "
            "RC=0; "
            "mkdir -p /root/.ssh && touch /root/.ssh/authorized_keys && "
            f"(grep -qF {qpub} /root/.ssh/authorized_keys 2>/dev/null || printf '%s\\n' {qpub} >> /root/.ssh/authorized_keys) && "
            "chmod 700 /root/.ssh && chmod 600 /root/.ssh/authorized_keys || RC=1; "
            "sync; [ \"$_WAS_RO\" = \"1\" ] && mount -o remount,ro / 2>/dev/null || true; "
            "exit $RC",
            timeout=12.0,
        )
        if rc_add != 0:
            return False
        st = cfg.setdefault("station", {}) if isinstance(cfg, dict) else {}
        cur_path = str(st.get("ssh_key_path") or "").strip()
        if not cur_path or not Path(cur_path).expanduser().is_file():
            st["ssh_key_path"] = str(priv_key)
            try:
                ZC.update_config({"station": {"ssh_key_path": str(priv_key)}})
            except Exception:
                pass
        if target_host:
            _PAIRED_SSH_KEYS.add(cache_key)
        return True
    except Exception:
        return False


def _open_station_transport_with_ssh_pairing(ip: str, cfg: dict | None = None) -> tuple[StationTransport, bool]:
    """Open SSH (preferred) or ADB transport; auto-authorize this PC's SSH key when using ADB."""
    data = cfg if isinstance(cfg, dict) else ZC.load_config()
    t = open_transport(ip, cfg=data, prefer="auto")
    ssh_paired = False
    if getattr(t, "kind", "") == "adb":
        ssh_paired = _authorize_local_ssh_key_over_transport(t, data, host=ip)
    return t, ssh_paired


def open_transport(ip: str, cfg: dict | None = None, prefer: str = "auto") -> StationTransport:
    """Open SSH or ADB transport to the station."""
    data = cfg if isinstance(cfg, dict) else ZC.load_config()
    ssh_port = int((data.get("station") or {}).get("ssh_port") or 2222)
    order = ["adb", "ssh"] if prefer == "adb" else ["ssh", "adb"]
    errors: list[str] = []
    for kind in order:
        if kind == "ssh" and _tcp_open(ip, ssh_port, timeout=1.2):
            try:
                t = SshTransport(ip, cfg=data, port=ssh_port, timeout=5)
                rc, out = t.run("id -u", timeout=8.0)
                if rc == 0 and out.strip().splitlines()[-1].strip().isdigit():
                    return t
                errors.append(f"SSH :{ssh_port}: {out.strip() or 'auth failed'}")
            except Exception as exc:
                errors.append(f"SSH :{ssh_port}: {exc}")
        elif kind == "adb" and _tcp_open(ip, 5555, timeout=1.2):
            try:
                return AdbTransport(ip, port=5555, timeout=12.0)
            except Exception as exc:
                errors.append(f"ADB :5555: {exc}")
    if not errors:
        raise RuntimeError(
            f"Колонка {ip} не отвечает ни на SSH (:{ssh_port}), ни на ADB (:5555). "
            "Если она на стоковой прошивке — сначала запусти стенд eQuasar (Блок A)."
        )
    raise RuntimeError("Не удалось подключиться к колонке: " + "; ".join(errors))


_INSPECT_SCRIPT = r"""
echo "UID=$(id -u 2>/dev/null)"
echo "ARCH=$(uname -m 2>/dev/null)"
if [ -f /system/vendor/quasar/launch.json ] && [ -d /etc/init.d ]; then
  echo "OS_TYPE=buildroot"
elif [ -f /system/build.prop ]; then
  echo "OS_TYPE=android"
else
  echo "OS_TYPE=unknown"
fi
echo "VER=$(cat /system/vendor/quasar/version /etc/quasar_version 2>/dev/null | head -n1 | tr -d '\r\n')"
FREE_KB=$(df -k /data 2>/dev/null | awk 'NR==2{print $4}')
echo "FREE_KB=$FREE_KB"
if grep -q "/data/quasar/activate_adb" /system/vendor/quasar/activate_adb.sh /system/vendor/quasar/adb_options.inc 2>/dev/null; then
  echo "MARKER_STYLE=dir"
elif [ -f /data/quasar_activate_adb_quasmodrom ] || grep -q "quasar_activate_adb" /system/vendor/quasar/activate_adb.sh /system/vendor/quasar/adb_options.inc 2>/dev/null; then
  echo "MARKER_STYLE=underscore"
else
  echo "MARKER_STYLE=dir"
fi
grep -q "disabled by yandex-noupdate" /system/vendor/quasar/device_ota_update.sh 2>/dev/null && echo "OTA_STUB=1" || echo "OTA_STUB=0"
grep -q -- "--updatesd" /system/vendor/quasar/launch.json 2>/dev/null && echo "UPDATESD=1" || echo "UPDATESD=0"
[ -x /etc/init.d/S99zdropbear ] && echo "SSH_INIT=1" || echo "SSH_INIT=0"
pidof dropbear >/dev/null 2>&1 && echo "SSH_RUN=1" || echo "SSH_RUN=0"
[ -x /data/opt/quasar-bridge/app/control.sh ] && echo "QB_INST=1" || echo "QB_INST=0"
if [ -x /data/opt/quasar-bridge/app/control.sh ]; then
  sh /data/opt/quasar-bridge/app/control.sh status >/dev/null 2>&1 && echo "QB_HEALTHY=1" || echo "QB_HEALTHY=0"
else
  echo "QB_HEALTHY=0"
fi
if [ -x /bkupgrade/data/local/opt/soloist/bin/soloist ]; then
  SOL_LIVE=/bkupgrade/data/local/opt/soloist
elif [ -x /data/local/opt/soloist/bin/soloist ]; then
  SOL_LIVE=/data/local/opt/soloist
elif [ -d /bkupgrade/data ]; then
  SOL_LIVE=/bkupgrade/data/local/opt/soloist
else
  SOL_LIVE=/data/local/opt/soloist
fi
echo "SOL_DIR=$SOL_LIVE"
if [ -x "$SOL_LIVE/bin/soloist" ]; then
  echo "SOL_INST=1"
  if pidof soloist >/dev/null 2>&1 || ps w 2>/dev/null | awk '!/awk|sh -c|SOL_INST|grep|dropbear|ssh/ && /(^|[[:space:]])[^[:space:]]*\/soloist([[:space:]]|$)/ {f=1} END{exit !f}'; then
    echo "SOL_RUN=1"
    SOL_OUT=$("$SOL_LIVE/lib/ld-linux-armhf.so.3" \
      --library-path "$SOL_LIVE/lib" \
      "$SOL_LIVE/bin/soloist" ctl now --json \
      -D "$SOL_LIVE/data" 2>&1)
    SOL_RC=$?
    if [ "$SOL_RC" = "0" ]; then
      echo "SOL_AUTH=1"
    elif echo "$SOL_OUT" | grep -qi "not logged in"; then
      echo "SOL_AUTH=0"
    else
      echo "SOL_AUTH=unknown"
    fi
    SOL_NAME=$(O="$SOL_LIVE"; . "$O/lib.sh" 2>/dev/null; printf '%s' "${DEVICE_NAME:-}")
    echo "SOL_NAME=$SOL_NAME"
  else
    echo "SOL_RUN=0"
    echo "SOL_AUTH=unknown"
    echo "SOL_NAME="
  fi
else
  echo "SOL_INST=0"
  echo "SOL_RUN=0"
  echo "SOL_AUTH=unknown"
  echo "SOL_NAME="
fi
[ -s "$SOL_LIVE/etc/api.key" ] && echo "SOL_KEY=1" || echo "SOL_KEY=0"
if [ -f /system/vendor/quasar/spotter_models/activation/alisa/flags.txt ]; then
  if grep -q "spotter-npu-model-path" /system/vendor/quasar/spotter_models/activation/alisa/flags.txt 2>/dev/null || \
     grep -q "spotter-npu-model-path" /data/quasar/data/spotter_model/*/flags.txt 2>/dev/null || \
     [ -f /system/vendor/quasar/spotter_models/activation/alisa/model.tflite ] || \
     grep -qE "mini2-i8|minispeakers.*i8|tflite|spotter-npu" /data/quasar/data/spotter.json 2>/dev/null; then
    echo "WW_SUP=1"
  else
    echo "WW_SUP=0"
  fi
  grep -q "ru-RU-custom-zhora" /system/vendor/quasar/spotter_models/activation/alisa/flags.txt 2>/dev/null && echo "WW_INST=1" || echo "WW_INST=0"
  echo "WW_VER=$(grep -m1 '^version ' /system/vendor/quasar/spotter_models/activation/alisa/flags.txt 2>/dev/null | cut -d' ' -f2-)"
else
  echo "WW_SUP=0"
  echo "WW_INST=0"
  echo "WW_VER="
fi
grep -qE '"onlineSpotterValidationDisabledTypes"[[:space:]]*:[[:space:]]*\[[^]]*"activation"' /system/vendor/quasar/quasar.cfg 2>/dev/null && echo "WW_NOVAL=1" || echo "WW_NOVAL=0"
MAC=$(cat /sys/class/net/wlan0/address /sys/class/net/eth0/address 2>/dev/null | head -n1 | tr 'A-Z' 'a-z' | tr -d '\r\n')
echo "MAC=$MAC"
DEV_TYPE=$(sed -n 's/.*"deviceType"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' /system/vendor/quasar/quasar.cfg 2>/dev/null | head -n1 | tr 'A-Z' 'a-z' | tr -d '\r\n')
echo "PLATFORM=$DEV_TYPE"
[ -x /etc/init.d/S98zhora-standalone ] && echo "SA_INST=1" || echo "SA_INST=0"
pidof zhora-standalone >/dev/null 2>&1 && echo "SA_RUN=1" || echo "SA_RUN=0"
grep -q "127.0.0.1:8787" /data/opt/quasar-bridge/config.json 2>/dev/null && echo "SA_ACTIVE=1" || echo "SA_ACTIVE=0"
"""


def _parse_kv(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in (text or "").splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


ROUTER_PROFILES: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    ("dlink", "D-Link", "/admin/index.html#/advanced/dns", ("d-link", "/apps/admin/config.js", "/perms_list", "dir-")),
    ("keenetic", "Keenetic", "/controlPanel/wired", ("keenetic", "ndms", "zyxel", "/a/login")),
    ("tplink", "TP-Link", "/", ("tp-link", "tplink", "/webpages/index.html", "archer")),
    ("xiaomi", "Xiaomi / Redmi", "/cgi-bin/luci/web/setting/wan", ("miwifi", "xiaoqiang")),
    ("asus", "Asus", "/Advanced_DHCP_Content.asp", ("asuswrt", "asus", "main_login.asp")),
    ("huawei", "Huawei / Honor", "/", ("huawei", "honor", "hilink")),
    ("mercusys", "Mercusys / Tenda", "/", ("mercusys", "tenda")),
    ("zte", "ZTE / Ростелеком", "/", ("zte", "rostelecom", "mgts", "eltex", "ntu-rg", "sercomm", "sagemcom", "f@st", "innbox", "f660", "f670", "f680", "rt-gm")),
    ("mikrotik", "MikroTik", "/webfig/#IP:DNS", ("mikrotik", "routeros", "webfig")),
)
_ROUTER_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_ROUTER_CACHE_TTL = 60.0


def classify_router_response(router_ip: str, final_url: str, headers: dict[str, str], body: str) -> dict[str, Any]:
    """Identify router brand and best direct DNS settings URL from HTTP response."""
    ip = (router_ip or "").strip() or "192.168.1.1"
    hdr_text = " ".join(f"{k}: {v}" for k, v in (headers or {}).items()).lower()
    hay = f"{final_url or ''}\n{hdr_text}\n{body or ''}".lower()

    for brand, label, dns_path, markers in ROUTER_PROFILES:
        if any(m in hay for m in markers):
            return {
                "router_ip": ip,
                "brand": brand,
                "label": label,
                "dns_url": f"http://{ip}{dns_path}",
                "detected": True,
                "auto_dns_supported": brand in {"dlink", "keenetic", "xiaomi"},
            }
    if ("xiaomi" in hay or "redmi" in hay) and "luci" in hay:
        return {
            "router_ip": ip,
            "brand": "xiaomi",
            "label": "Xiaomi / Redmi",
            "dns_url": f"http://{ip}/cgi-bin/luci/web/setting/wan",
            "detected": True,
            "auto_dns_supported": True,
        }
    return {
        "router_ip": ip,
        "brand": "other",
        "label": "Другой",
        "dns_url": f"http://{ip}/",
        "detected": False,
        "auto_dns_supported": False,
    }


def detect_router_info(router_ip: str, *, port: int = 80, use_cache: bool = True) -> dict[str, Any]:
    """Best-effort HTTP fingerprint of the home router with a 60s cache."""
    import urllib.error
    import urllib.request

    ip = (router_ip or "").strip()
    if not ip:
        return {"router_ip": "", "brand": "other", "label": "Другой", "dns_url": "", "detected": False}
    p = int(port or 80)
    cache_key = ip if p == 80 else f"{ip}:{p}"
    now = time.monotonic()
    if use_cache:
        cached = _ROUTER_CACHE.get(cache_key)
        if cached and (now - cached[0]) < _ROUTER_CACHE_TTL:
            return dict(cached[1])

    final_url = f"http://{ip}/" if p == 80 else f"http://{ip}:{p}/"
    hdrs: dict[str, str] = {}
    body = ""
    try:
        req = urllib.request.Request(final_url, headers={"User-Agent": "StationZhora/1.0"})
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            final_url = resp.geturl() or final_url
            hdrs = {str(k): str(v) for k, v in resp.headers.items()}
            body = resp.read(16384).decode("utf-8", errors="ignore")
    except urllib.error.HTTPError as err:
        final_url = getattr(err, "url", None) or final_url
        hdrs = {str(k): str(v) for k, v in (err.headers.items() if err.headers else [])}
        try:
            body = err.read(16384).decode("utf-8", errors="ignore")
        except Exception:
            body = ""
    except Exception:
        pass

    info = classify_router_response(ip, final_url, hdrs, body)
    if use_cache:
        _ROUTER_CACHE[cache_key] = (now, info)
    return dict(info)


def inspect_station(
    ip: str,
    cfg: dict | None = None,
    transport: StationTransport | None = None,
) -> dict[str, Any]:
    """Inspect a station's root, SSH, OTA, Quasar Bridge, and Soloist state."""
    host = (ip or "").strip()
    if not host:
        return {"ok": False, "reachable": False, "error": "Укажи IP-адрес колонки"}

    data = cfg if isinstance(cfg, dict) else ZC.load_config()
    ssh_port = int((data.get("station") or {}).get("ssh_port") or 2222)
    adb_open = _tcp_open(host, 5555, timeout=1.0) if transport is None else (transport.kind == "adb")
    ssh_open = _tcp_open(host, ssh_port, timeout=1.0) if transport is None else (transport.kind == "ssh")

    router_ip = ZC.detect_gateway_ip(host)
    result: dict[str, Any] = {
        "ok": True,
        "ip": host,
        "pc_ip": ZC.detect_lan_ip(host),
        "router_ip": router_ip,
        "router_info": detect_router_info(router_ip),
        "ssh_port": ssh_port,
        "reachable": adb_open or ssh_open,
        "adb_open": adb_open,
        "ssh_open": ssh_open,
        "connected_via": "",
        "uid": None,
        "is_root": False,
        "os_type": "",
        "provisioning_supported": True,
        "unsupported_reason": "",
        "arch": "",
        "version_full": "",
        "free_data_mb": None,
        "marker_style": "dir",
        "ota_disabled": False,
        "ssh_installed": False,
        "ssh_running": ssh_open,
        "quasar_bridge_installed": False,
        "quasar_bridge_healthy": False,
        "soloist_dir": "/bkupgrade/data/local/opt/soloist",
        "soloist_installed": False,
        "soloist_running": False,
        "soloist_has_key": False,
        "soloist_logged_in": None,
        "soloist_device_name": "Станция Лайт",
        "wakeword_supported": False,
        "wakeword_installed": False,
        "wakeword_version": "",
        "online_validation_disabled": False,
        "mac": "",
        "platform": "",
        "standalone_installed": False,
        "standalone_running": False,
        "standalone_mode": False,
        "ssh_paired": False,
        "error": "",
    }

    owns_transport = False
    t = transport
    try:
        if t is None:
            t = open_transport(host, cfg=data, prefer="auto")
            owns_transport = True
        result["reachable"] = True
        result["connected_via"] = t.kind
        rc, out = t.run(_INSPECT_SCRIPT, timeout=15.0)
        kv = _parse_kv(out)
        if kv.get("UID", "").isdigit():
            result["uid"] = int(kv["UID"])
            result["is_root"] = result["uid"] == 0
        os_type = (kv.get("OS_TYPE") or "").strip().lower()
        if os_type:
            result["os_type"] = os_type
        if os_type == "android":
            result["provisioning_supported"] = False
            result["unsupported_reason"] = (
                "Эта модель работает на Android (dm-verity / AVB) — "
                "автоматическая прошивка для неё пока не поддерживается."
            )
        elif os_type == "unknown" and result["is_root"]:
            result["provisioning_supported"] = False
            result["unsupported_reason"] = (
                "Нестандартная прошивка колонки (не найдены launch.json и /etc/init.d) — "
                "автоматическая установка остановлена для безопасности."
            )
        result["arch"] = kv.get("ARCH", "")
        result["version_full"] = kv.get("VER", "")
        if kv.get("FREE_KB", "").isdigit():
            result["free_data_mb"] = round(int(kv["FREE_KB"]) / 1024.0, 1)
        result["marker_style"] = kv.get("MARKER_STYLE", "dir")
        result["ota_disabled"] = kv.get("OTA_STUB") == "1"
        result["ssh_installed"] = kv.get("SSH_INIT") == "1"
        result["ssh_running"] = kv.get("SSH_RUN") == "1" or ssh_open
        result["quasar_bridge_installed"] = kv.get("QB_INST") == "1"
        result["quasar_bridge_healthy"] = kv.get("QB_HEALTHY") == "1"
        result["soloist_dir"] = kv.get("SOL_DIR") or "/bkupgrade/data/local/opt/soloist"
        result["soloist_installed"] = kv.get("SOL_INST") == "1"
        result["soloist_running"] = (kv.get("SOL_INST") == "1") and (kv.get("SOL_RUN") == "1")
        result["soloist_has_key"] = kv.get("SOL_KEY") == "1"
        sol_auth = kv.get("SOL_AUTH", "")
        if sol_auth == "1":
            result["soloist_logged_in"] = True
        elif sol_auth == "0":
            result["soloist_logged_in"] = False
        else:
            result["soloist_logged_in"] = None
        result["soloist_device_name"] = kv.get("SOL_NAME") or "Станция Лайт"
        try:
            import jarvis_tools as _jt
            if result["soloist_running"] and result["soloist_logged_in"] is False:
                _jt.set_spotify_issue("not_logged_in", device_name=result["soloist_device_name"])
            elif result["soloist_logged_in"] is True:
                _jt.clear_spotify_issue()
        except Exception:
            pass
        result["wakeword_supported"] = kv.get("WW_SUP") == "1"
        result["wakeword_installed"] = kv.get("WW_INST") == "1"
        result["wakeword_version"] = kv.get("WW_VER", "")
        if result["wakeword_installed"]:
            result["wakeword_mode"] = "zhora_and_alisa" if "-alisa-" in result["wakeword_version"] else "zhora_only"
        else:
            result["wakeword_mode"] = ""
        result["online_validation_disabled"] = kv.get("WW_NOVAL") == "1"
        result["mac"] = kv.get("MAC", "").strip().lower()
        result["platform"] = kv.get("PLATFORM", "").strip().lower()
        result["standalone_installed"] = kv.get("SA_INST") == "1"
        result["standalone_running"] = kv.get("SA_RUN") == "1"
        result["standalone_mode"] = kv.get("SA_ACTIVE") == "1"
        if getattr(t, "kind", "") == "adb" and result["is_root"] and result["ssh_installed"]:
            result["ssh_paired"] = _authorize_local_ssh_key_over_transport(t, data, host=host)
        if not result["mac"]:
            try:
                from provisioner.equasar import targeted_dhcp as _TD
                mac_b = _TD.resolve_mac_from_arp(host, ping_first=False)
                if mac_b:
                    result["mac"] = _TD.format_mac(mac_b).lower()
            except Exception:
                pass
        if rc != 0 and not kv:
            result["error"] = f"Диагностика вернула код {rc}: {out.strip()[:200]}"
    except Exception as exc:
        result["error"] = str(exc)
    finally:
        if owns_transport and t is not None:
            t.close()
    return result


def persist_station_identity(
    ip: str,
    *,
    mac: str = "",
    platform: str = "",
    ssh_port: int | None = None,
    ssh_key_path: str = "",
    soloist_key: str = "",
    mode: str = "",
    vpn_enabled: bool | None = None,
    vpn_config: str | None = None,
) -> dict:
    """Persist learned station IP/identity fields without clobbering existing values."""
    latest = ZC.load_config(force_reload=True)
    st = latest.setdefault("station", {})
    clean_ip = str(ip or "").strip()
    if clean_ip:
        st["ip"] = clean_ip
    clean_mac = str(mac or "").strip().lower()
    if clean_mac:
        st["mac"] = clean_mac
    clean_plat = str(platform or "").strip().lower()
    if clean_plat:
        st["platform"] = clean_plat
    if ssh_port is not None:
        st["ssh_port"] = int(ssh_port)
    clean_key_path = str(ssh_key_path or "").strip()
    if clean_key_path:
        st["ssh_key_path"] = clean_key_path
    clean_mode = str(mode or "").strip().lower()
    if clean_mode in ("standalone", "pc_bridge"):
        st["mode"] = clean_mode
    if vpn_enabled is not None:
        st["vpn_enabled"] = bool(vpn_enabled)
    if vpn_config is not None:
        st["vpn_config"] = str(vpn_config).strip()
    clean_sol = str(soloist_key or "").strip()
    if clean_sol:
        latest.setdefault("spotify", {})["soloist_key"] = clean_sol
    return ZC.save_config(latest)


def relocate_station_ip(
    expected_ip: str = "",
    cfg: dict | None = None,
    *,
    require_ssh: bool = False,
    require_open_access: bool = False,
    timeout: float = 1.8,
) -> dict[str, Any] | None:
    """Find the station's current LAN IP when it drifted after reboot/DHCP."""
    data = cfg if isinstance(cfg, dict) else ZC.load_config()
    st = data.get("station") or {}
    ssh_port = int(st.get("ssh_port") or 2222)
    saved_mac = str(st.get("mac") or "").strip().lower()
    saved_platform = str(st.get("platform") or "").strip().lower()
    exp = str(expected_ip or "").strip()

    if saved_mac:
        try:
            from provisioner.equasar import targeted_dhcp as _TD
            arp_ips: list[str] = []
            if hasattr(_TD, "resolve_ips_from_arp_by_mac"):
                arp_ips = [str(x).strip() for x in (_TD.resolve_ips_from_arp_by_mac(saved_mac) or []) if str(x).strip()]
            if not arp_ips:
                single = str(_TD.resolve_ip_from_arp_by_mac(saved_mac) or "").strip()
                if single:
                    arp_ips = [single]
            for arp_ip in arp_ips:
                if not arp_ip or arp_ip == exp:
                    continue
                ssh_open = _tcp_open(arp_ip, ssh_port, timeout=0.8)
                adb_open = _tcp_open(arp_ip, 5555, timeout=0.8)
                if (
                    (not require_ssh or ssh_open)
                    and (not require_open_access or ssh_open or adb_open)
                    and (ssh_open or adb_open or _tcp_open(arp_ip, 1961, timeout=0.8))
                ):
                    return {
                        "ip": arp_ip,
                        "mac": saved_mac,
                        "platform": saved_platform,
                        "ssh_ready": ssh_open,
                        "adb_open": adb_open,
                        "source": "arp_mac",
                    }
        except Exception:
            pass

    try:
        import zhora_discovery as _ZD
        disc = _ZD.discover_devices(timeout=timeout)
    except Exception:
        return None

    stations = [d for d in (disc.get("stations") or []) if d.get("ip")]
    if require_ssh:
        pool = [d for d in stations if d.get("ssh_ready")]
    elif require_open_access:
        pool = [d for d in stations if d.get("ssh_ready") or d.get("adb_open")]
    else:
        pool = stations

    chosen = None
    if saved_mac:
        chosen = next(
            (d for d in pool if str(d.get("mac") or "").strip().lower() == saved_mac),
            None,
        )
    if chosen is None and saved_platform:
        plat_matches = [
            d for d in pool if str(d.get("platform") or "").strip().lower() == saved_platform
        ]
        if len(plat_matches) == 1:
            chosen = plat_matches[0]
    if chosen is None and not saved_mac and len(pool) == 1:
        chosen = pool[0]

    if chosen is None:
        return None
    new_ip = str(chosen.get("ip") or "").strip()
    if not new_ip:
        return None
    return {
        "ip": new_ip,
        "mac": str(chosen.get("mac") or saved_mac).strip().lower(),
        "platform": str(chosen.get("platform") or saved_platform).strip().lower(),
        "name": str(chosen.get("name") or ""),
        "ssh_ready": bool(chosen.get("ssh_ready")),
        "adb_open": bool(chosen.get("adb_open")),
        "source": "discovery",
    }


class RootStandController:
    """Lifecycle controller for the elevated eQuasar DNS/HTTP/HTTPS stand."""

    def __init__(self):
        self._lock = threading.Lock()
        self._running = False
        self._mode = "activate"
        self._target_ip = ""
        self._detected_ip = ""
        self._adb_detected = False
        self._last_error = ""
        self._port_warnings: list[str] = []
        self._logs: list[str] = []
        self._proc: subprocess.Popen | None = None
        self._stop_event = threading.Event()
        self._work_dir = ZC.get_data_dir() / "equasar"
        self._dns_log_offset = 0
        self._local_log_offset = 0
        self._stand_log_offset = 0
        self._local_ip_override = ""
        self._run_id = ""
        self._dhcp_mode = False
        self._gateway_ip = ""
        self._target_mac = ""
        self._last_dns_probe_ts = 0.0
        self._dns_blocked_locally = False
        self._last_dns_line_count = 0
        self._last_dns_activity_ts = 0.0

    def _log(self, msg: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        with self._lock:
            self._logs.append(f"[{ts}] {msg}")
            if len(self._logs) > 200:
                self._logs = self._logs[-200:]

    @staticmethod
    def _own_equasar_running() -> bool:
        if os.name == "nt":
            try:
                my_pid = os.getpid()
                ps = (
                    f"$hit = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | "
                    f"Where-Object {{ $_.ProcessId -ne {my_pid} "
                    f"-and ($_.Name -like 'python*' -or $_.Name -like 'zhora-engine*') "
                    f"-and ($_.CommandLine -like '*equasar_server.py*' -or $_.CommandLine -like '*--run-equasar*') }} | "
                    f"Select-Object -First 1; "
                    f"if ($hit) {{ Write-Output 'RUNNING' }}"
                )
                res = subprocess.run(
                    ["powershell", "-NoProfile", "-Command", ps],
                    capture_output=True,
                    timeout=3,
                    check=False,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                return b"RUNNING" in (res.stdout or b"")
            except Exception:
                return False
        for pattern in ("--run-equasar", "equasar_server.py"):
            try:
                res = subprocess.run(["pgrep", "-f", "--", pattern], capture_output=True, timeout=2, check=False)
                if res.returncode == 0 and res.stdout.strip():
                    return True
            except Exception:
                pass
        return False

    def _check_ports(self) -> list[str]:
        if os.name == "nt":
            busy = [
                f"Порт {label} уже занят другим приложением."
                for port, label in ((80, "HTTP :80"), (443, "HTTPS :443"))
                if _port_in_use_tcp(port)
            ]
            if busy and self._own_equasar_running():
                return []
            return busy
        if self._own_equasar_running():
            # Старый процесс нашего же стенда будет завершён перед стартом внутри elevated shell
            return []
        warnings = []
        for port, label in ((80, "HTTP :80"), (443, "HTTPS :443")):
            if _port_in_use_tcp(port):
                warnings.append(f"Порт {label} уже занят другим приложением.")
        return warnings

    def _equasar_cmd(
        self,
        mode: str,
        dhcp_target_ip: str = "",
        dhcp_target_mac: str = "",
        gateway_ip: str = "",
        win_l2_arp: bool = False,
    ) -> list[str]:
        if getattr(sys, "frozen", False):
            cmd = [sys.executable, "--run-equasar", "--dns"]
        else:
            script = _resource_path("provisioner/equasar/equasar_server.py")
            cmd = [sys.executable, str(script), "--dns"]
        if mode == "downgrade":
            cmd.append("--downgrade")
        if win_l2_arp:
            cmd.append("--win-l2-arp")
        if dhcp_target_ip:
            cmd.extend(["--dhcp-target-ip", dhcp_target_ip])
            if dhcp_target_mac:
                cmd.extend(["--dhcp-target-mac", dhcp_target_mac])
            if gateway_ip:
                cmd.extend(["--gateway-ip", gateway_ip])
        return cmd

    @staticmethod
    def _is_private_lan_ipv4(ip: str) -> bool:
        try:
            addr = ipaddress.IPv4Address(str(ip or "").strip())
        except ipaddress.AddressValueError:
            return False
        return (
            addr in ipaddress.IPv4Network("10.0.0.0/8")
            or addr in ipaddress.IPv4Network("172.16.0.0/12")
            or addr in ipaddress.IPv4Network("192.168.0.0/16")
        )

    def _extract_client_ips(self) -> list[str]:
        """Extract unique RFC1918 LAN IPv4 client candidates from current-run logs and ARP by MAC."""
        stand_ip_re = re.compile(r"\[(\d{1,3}(?:\.\d{1,3}){3})\]\s+(?:GET|POST|PUT|HEAD)\b")
        from_ip_re = re.compile(r"\bот\s+(\d{1,3}(?:\.\d{1,3}){3})\b")
        dhcp_req_re = re.compile(r"\[dhcp\].*\breq=(\d{1,3}(?:\.\d{1,3}){3})\b")
        dhcp_upd_re = re.compile(r"\[dhcp\].*\btarget_ip updated ->\s*(\d{1,3}(?:\.\d{1,3}){3})\b")
        quasar_ips: list[str] = []
        other_ips: list[str] = []

        own_ip = (self._local_ip_override or "").strip()
        router_ip = (ZC.detect_gateway_ip(self._target_ip) or "").strip()

        def _push(ip: str, priority: bool) -> None:
            cand = (ip or "").strip()
            if not self._is_private_lan_ipv4(cand):
                return
            if cand == own_ip or cand == "192.168.137.1":
                return
            target = quasar_ips if priority else other_ips
            if cand not in target:
                target.append(cand)

        if self._target_mac:
            try:
                from provisioner.equasar import targeted_dhcp as _TD
                arp_ip = _TD.resolve_ip_from_arp_by_mac(self._target_mac)
                if arp_ip:
                    _push(arp_ip, True)
            except Exception:
                pass

        stand_delta = self._read_log_delta("stand.log", self._stand_log_offset)
        for ln in stand_delta.splitlines():
            if "браузерный шум" in ln or "/favicon.ico" in ln:
                continue
            m = stand_ip_re.search(ln) or from_ip_re.search(ln)
            if m:
                _push(m.group(1), True)
                continue
            mu = dhcp_upd_re.search(ln)
            if mu:
                _push(mu.group(1), True)
                continue
            md = dhcp_req_re.search(ln)
            if md:
                _push(md.group(1), False)

        dns_delta = self._read_log_delta("dns.log", self._dns_log_offset)
        for ln in dns_delta.splitlines():
            parts = ln.split()
            if len(parts) < 3:
                continue
            src_ip = parts[2].split("%", 1)[0]
            is_q = "quasar." in ln.lower() or "scbh.yandex" in ln.lower()
            _push(src_ip, is_q)

        local_delta = self._read_log_delta("local.log", self._local_log_offset)
        for ln in local_delta.splitlines():
            if "браузерный шум" in ln or "/favicon.ico" in ln:
                continue
            m = stand_ip_re.search(ln) or from_ip_re.search(ln)
            if m:
                _push(m.group(1), True)

        ordered: list[str] = []
        for ip in quasar_ips + other_ips:
            if ip not in ordered:
                ordered.append(ip)

        # Put non-router IPs before router IP (router forwards DNS on behalf of LAN devices)
        non_router = [ip for ip in ordered if ip != router_ip]
        return non_router + ([router_ip] if router_ip in ordered else [])

    @staticmethod
    def _line_clears_factory_ota(low: str) -> bool:
        if not low or "factory" in low:
            return False
        if "[ota] прошивки нет для этой модели" in low or "hasupdate:false" in low:
            return True
        has_ver = ("version=" in low) or bool(re.search(r"ua=[^\s/]+/[0-9]+\.[0-9]+", low))
        if has_ver and any(k in low for k in ("get_sync_info", "check_updates", "allow_update", "[sync-real]", "adbd-инъекция")):
            return True
        return False

    def _is_factory_ota_in_progress(self) -> bool:
        stand_delta = self._read_log_delta("stand.log", self._stand_log_offset)
        active = False
        for ln in stand_delta.splitlines():
            low = ln.lower()
            if "[ota-factory]" in low or "[ota-auto]" in low:
                active = True
            elif self._line_clears_factory_ota(low):
                active = False
        return active

    @staticmethod
    def _verify_adb_open(ip: str, port: int = 5555, timeout: float = 3.0) -> bool:
        """Verify an actual ADB CNXN handshake (not just a bare TCP SYN-ACK)."""
        client = None
        try:
            client = AdbTcpClient(ip, port=port, timeout=timeout)
            client.connect()
            return True
        except Exception:
            return False
        finally:
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass

    def _poll_adb(self, ip: str) -> None:
        while not self._stop_event.is_set():
            if self._is_factory_ota_in_progress():
                self._stop_event.wait(2.0)
                continue
            candidates: list[str] = []
            if ip:
                candidates.append(ip)
            for cip in self._extract_client_ips():
                if cip not in candidates:
                    candidates.append(cip)
            for cand_ip in candidates:
                if _tcp_open(cand_ip, 5555, timeout=1.0) and self._verify_adb_open(cand_ip, port=5555, timeout=3.0):
                    with self._lock:
                        if not self._adb_detected:
                            self._adb_detected = True
                            self._detected_ip = cand_ip
                            self._logs.append(f"[{datetime.now().strftime('%H:%M:%S')}] Порт ADB :5555 открылся на {cand_ip}!")
                    return
            self._stop_event.wait(2.0)

    def start(
        self,
        mode: str = "activate",
        ip: str = "",
        firmware_zip: str = "",
        dhcp_auto: bool = False,
        target_mac: str = "",
        force_l2_arp: bool = False,
    ) -> dict[str, Any]:
        norm_mode = "downgrade" if str(mode).strip().lower() == "downgrade" else "activate"
        target_ip = (ip or "").strip()
        use_dhcp = bool(dhcp_auto and target_ip)
        gateway_ip = (ZC.detect_gateway_ip(target_ip) or "").strip() if use_dhcp else ""
        resolved_mac = ""
        if use_dhcp:
            try:
                from provisioner.equasar import targeted_dhcp as _TD
                cand_mac = (target_mac or "").strip()
                if cand_mac:
                    try:
                        resolved_mac = _TD.format_mac(_TD.parse_mac(cand_mac))
                    except ValueError:
                        resolved_mac = ""
                if not resolved_mac:
                    mac_b = _TD.resolve_mac_from_arp(target_ip, ping_first=True)
                    if mac_b:
                        resolved_mac = _TD.format_mac(mac_b)
            except Exception:
                resolved_mac = ""
        target_mac = resolved_mac

        with self._lock:
            if self._running:
                return {"ok": True, "status": self.status_unlocked(), "message": "Стенд уже запущен"}

        work_dir = ZC.get_data_dir() / "equasar"
        try:
            ensure_equasar_certs(work_dir, log_cb=self._log)
        except Exception as exc:
            err_msg = str(exc)
            self._log(f"Не удалось подготовить сертификаты стенда: {err_msg}")
            return {"ok": False, "error": err_msg}

        if _is_windows_platform():
            try:
                from provisioner.equasar.windivert_dns import ensure_windivert_installed
                wd_dir = ensure_windivert_installed(
                    work_dir / "windivert",
                    log_fn=self._log,
                    download_fn=_download_bytes,
                )
                os.environ["EQUASAR_WINDIVERT_DIR"] = str(wd_dir)
            except Exception as exc:
                self._log(
                    f"⚠ Не удалось загрузить драйвер WinDivert для режима временной сети: {exc}. "
                    "Доступны настройка через роутер и Npcap."
                )

        with self._lock:
            if self._running:
                return {"ok": True, "status": self.status_unlocked(), "message": "Стенд уже запущен"}
            self._work_dir = work_dir
            log_dir = self._work_dir / "log"
            log_dir.mkdir(parents=True, exist_ok=True)
            (self._work_dir / "firmware").mkdir(parents=True, exist_ok=True)

            if norm_mode == "downgrade" and firmware_zip:
                src = Path(firmware_zip).expanduser()
                if not src.is_file():
                    return {"ok": False, "error": f"Файл прошивки не найден: {firmware_zip}"}
                dst = self._work_dir / "firmware" / src.name
                shutil.copy2(src, dst)

            run_id = f"{int(time.time() * 1000)}-{os.getpid()}"
            stop_flag = self._work_dir / "stop.flag"
            try:
                if stop_flag.exists():
                    stop_flag.unlink()
            except OSError:
                pass
            try:
                (self._work_dir / "active_run.id").write_text(run_id, encoding="utf-8")
            except OSError:
                pass
            self._run_id = run_id

            self._dns_log_offset = self._file_size(log_dir / "dns.log")
            self._local_log_offset = self._file_size(log_dir / "local.log")
            self._stand_log_offset = self._file_size(log_dir / "stand.log")
            self._local_ip_override = ZC.detect_lan_ip(target_ip)
            self._dhcp_mode = use_dhcp
            self._gateway_ip = gateway_ip
            self._target_mac = target_mac

            self._port_warnings = self._check_ports()
            self._mode = norm_mode
            self._target_ip = target_ip
            self._detected_ip = ""
            self._adb_detected = False
            self._last_error = ""
            self._last_dns_probe_ts = 0.0
            self._dns_blocked_locally = False
            self._last_dns_line_count = 0
            self._last_dns_activity_ts = time.monotonic()
            self._stop_event.clear()
            self._running = True

        use_win_l2_arp = False
        if _is_windows_platform():
            win_caps = detect_windows_network_capabilities()
            use_win_l2_arp = bool(force_l2_arp) or not bool(
                win_caps.get("wifi_available") and win_caps.get("hotspot_supported")
            )

        cmd = self._equasar_cmd(
            norm_mode,
            dhcp_target_ip=target_ip if use_dhcp else "",
            dhcp_target_mac=target_mac if use_dhcp else "",
            gateway_ip=gateway_ip if use_dhcp else "",
            win_l2_arp=use_win_l2_arp,
        )
        mode_note = f" (DHCP :67 для {target_ip})" if use_dhcp else ""
        self._log(f"Запуск стенда eQuasar (режим: {norm_mode}){mode_note}...")
        if self._port_warnings:
            for w in self._port_warnings:
                self._log("⚠ " + w)

        threading.Thread(target=self._run_elevated, args=(cmd,), daemon=True, name="zhora-equasar").start()
        threading.Thread(target=self._poll_adb, args=(target_ip,), daemon=True, name="zhora-adb-poll").start()
        return {"ok": True, "status": self.status()}

    def _run_elevated(self, cmd: list[str]) -> None:
        log_file = self._work_dir / "log" / "stand.log"
        local_ip = (self._local_ip_override or "").strip()
        run_id = (self._run_id or "").strip()
        parent_pid = os.getpid()
        try:
            if sys.platform == "darwin":
                ip_env = f"EQUASAR_LOCAL_IP={shlex.quote(local_ip)} " if local_ip else ""
                run_env = f"EQUASAR_RUN_ID={shlex.quote(run_id)} " if run_id else ""
                parent_env = f"EQUASAR_PARENT_PID={parent_pid} "
                cleanup = (
                    "MYPID=$$; "
                    "ps -ax -o pid=,ppid=,command= | "
                    "awk -v me=\"$MYPID\" '($1 != me && $2 != me) && "
                    "(/zhora-engine.*--run-equasar/ || /equasar_server\\.py/) && !/awk/ {print $1}' | "
                    "xargs kill -9 2>/dev/null || true; sleep 0.4; "
                )
                shell_cmd = (
                    cleanup
                    + f"EQUASAR_WORK_DIR={shlex.quote(str(self._work_dir))} "
                    f"{ip_env}{run_env}{parent_env}"
                    + " ".join(shlex.quote(c) for c in cmd)
                    + f" >> {shlex.quote(str(log_file))} 2>&1"
                )
                osa_cmd = shell_cmd.replace("\\", "\\\\").replace('"', '\\"')
                proc = subprocess.Popen(
                    ["osascript", "-e", f'do shell script "{osa_cmd}" with administrator privileges'],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
            elif os.name == "nt":
                win_args = list(cmd[1:]) + [
                    "--work-dir", str(self._work_dir),
                    "--log-file", str(log_file),
                    "--parent-pid", str(parent_pid),
                ]
                if local_ip:
                    win_args.extend(["--local-ip", local_ip])
                if run_id:
                    win_args.extend(["--run-id", run_id])
                ps_args = ", ".join("'" + c.replace("'", "''") + "'" for c in win_args)
                ip_ps = f"$env:EQUASAR_LOCAL_IP='{local_ip.replace(chr(39), chr(39)*2)}'; " if local_ip else ""
                run_ps = f"$env:EQUASAR_RUN_ID='{run_id.replace(chr(39), chr(39)*2)}'; " if run_id else ""
                parent_ps = f"$env:EQUASAR_PARENT_PID='{parent_pid}'; "
                ps_script = (
                    f"$env:EQUASAR_WORK_DIR='{str(self._work_dir).replace(chr(39), chr(39)*2)}'; "
                    f"{ip_ps}{run_ps}{parent_ps}"
                    f"$p = Start-Process -FilePath '{cmd[0].replace(chr(39), chr(39)*2)}' "
                    f"-ArgumentList @({ps_args}) -Verb RunAs -WindowStyle Hidden -PassThru -Wait; exit $p.ExitCode"
                )
                proc = subprocess.Popen(
                    ["powershell", "-NoProfile", "-Command", ps_script],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            else:
                cleanup_script = (
                    "MYPID=$$; "
                    "ps -ax -o pid=,ppid=,command= | "
                    "awk -v me=\"$MYPID\" '($1 != me && $2 != me) && "
                    "(/zhora-engine.*--run-equasar/ || /equasar_server\\.py/) && !/awk/ {print $1}' | "
                    "xargs kill -9 2>/dev/null || true; sleep 0.4; "
                    "exec env "
                    f"EQUASAR_WORK_DIR={shlex.quote(str(self._work_dir))} "
                    f"EQUASAR_PARENT_PID={parent_pid} "
                    + (f"EQUASAR_LOCAL_IP={shlex.quote(local_ip)} " if local_ip else "")
                    + (f"EQUASAR_RUN_ID={shlex.quote(run_id)} " if run_id else "")
                    + " ".join(shlex.quote(c) for c in cmd)
                )
                proc = subprocess.Popen(["pkexec", "sh", "-c", cleanup_script], stdout=subprocess.PIPE, stderr=subprocess.PIPE)

            with self._lock:
                self._proc = proc
            _out, err = proc.communicate()
            err_text = (err or b"").decode("utf-8", errors="replace").strip()
            if proc.returncode != 0 and not self._stop_event.is_set():
                err_low = err_text.lower()
                if (
                    "User canceled" in err_text
                    or "-128" in err_text
                    or "canceled by the user" in err_low
                    or "отменена пользователем" in err_low
                ):
                    friendly = "Запрос прав администратора отменён."
                elif err_text:
                    friendly = err_text[:300]
                else:
                    friendly = f"Стенд завершился с кодом {proc.returncode}"
                with self._lock:
                    self._last_error = friendly
                self._log(f"Ошибка: {friendly}")
        except FileNotFoundError as exc:
            with self._lock:
                self._last_error = f"Не найден инструмент повышения прав: {exc}"
            self._log(f"Ошибка: {self._last_error}")
        except Exception as exc:
            with self._lock:
                self._last_error = str(exc)
            self._log(f"Ошибка: {exc}")
        finally:
            with self._lock:
                self._running = False
                self._proc = None

    def stop(self) -> dict[str, Any]:
        self._stop_event.set()
        with self._lock:
            proc = self._proc
            self._running = False
        try:
            self._work_dir.mkdir(parents=True, exist_ok=True)
            (self._work_dir / "stop.flag").write_text(str(time.time()), encoding="utf-8")
        except OSError:
            pass
        if os.name == "nt":
            # Wait for the elevated child (via PowerShell -Wait wrapper) to process stop.flag
            # and release ports 80/443/53/67 before returning. Do NOT terminate PowerShell first
            # or the elevated child will keep running orphaned.
            if proc is not None and proc.poll() is None:
                wait_deadline = time.monotonic() + 4.0
                while time.monotonic() < wait_deadline:
                    if proc.poll() is not None:
                        break
                    time.sleep(0.15)
        else:
            # Give the elevated process time to exit cleanly via stop.flag (ARP restore,
            # IPv6 ULA cleanup, port release) before terminating osascript or falling back to pkill.
            wait_deadline = time.monotonic() + 3.5
            while time.monotonic() < wait_deadline:
                if not self._own_equasar_running() and (proc is None or proc.poll() is not None):
                    break
                time.sleep(0.15)
            if proc is not None and proc.poll() is None:
                try:
                    proc.terminate()
                except OSError:
                    pass
            if self._own_equasar_running():
                try:
                    subprocess.run(
                        ["pkill", "-f", "equasar_server.py"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        check=False,
                        timeout=3,
                    )
                    subprocess.run(
                        ["pkill", "-f", "--", "--run-equasar"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        check=False,
                        timeout=3,
                    )
                except Exception:
                    pass
        self._log("Команда остановки стенда отправлена.")
        return {"ok": True, "status": self.status()}

    @staticmethod
    def _probe_windows_local_dns_blocked(own_ip: str) -> bool:
        if os.name != "nt" or not own_ip:
            return False
        q = b"\x12\x34\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00\x06quasar\x06yandex\x03net\x00\x00\x01\x00\x01"
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(0.45)
        try:
            sock.bind((own_ip, 0))
            sock.sendto(q, (own_ip, 53))
            data, _addr = sock.recvfrom(512)
            return len(data) < 12
        except OSError:
            return True
        finally:
            sock.close()

    @staticmethod
    def _file_size(path: Path) -> int:
        try:
            return path.stat().st_size if path.is_file() else 0
        except OSError:
            return 0

    def _read_log_delta(self, filename: str, offset: int) -> str:
        log_file = self._work_dir / "log" / filename
        if not log_file.is_file():
            return ""
        try:
            size = log_file.stat().st_size
            start = offset if 0 <= offset <= size else 0
            with log_file.open("rb") as fh:
                fh.seek(start)
                return fh.read().decode("utf-8", errors="replace")
        except OSError:
            return ""

    def _tail_stand_log(self) -> list[str]:
        delta = self._read_log_delta("stand.log", self._stand_log_offset)
        if not delta:
            return []
        return delta.splitlines()[-60:]

    def status_unlocked(self) -> dict[str, Any]:
        combined = list(self._logs[-40:])
        stand_delta = self._read_log_delta("stand.log", self._stand_log_offset)
        if stand_delta:
            combined.extend(stand_delta.splitlines()[-25:])

        own_ip = self._local_ip_override or ZC.detect_lan_ip(self._target_ip)
        own_dns_ips = {own_ip, "127.0.0.1", "::1"} | {f"fd42:7a68:6f72:6100::{i:x}" for i in range(1, 129)}
        dns_delta = self._read_log_delta("dns.log", self._dns_log_offset)
        dns_lines = []
        for ln in dns_delta.splitlines():
            s = ln.strip()
            if not s:
                continue
            parts = s.split()
            src_ip = parts[2].split("%", 1)[0] if len(parts) >= 3 else ""
            if src_ip and src_ip in own_dns_ips:
                continue
            dns_lines.append(ln)
        dns_quasar_seen = any("quasar." in ln.lower() and "->" in ln for ln in dns_lines)

        local_delta = self._read_log_delta("local.log", self._local_log_offset)
        http_quasar_seen = (
            any(
                ln.strip()
                and "браузерный шум" not in ln.lower()
                and "/generate_204" not in ln.lower()
                for ln in local_delta.splitlines()
            )
            or "[SYNC-REAL]" in stand_delta
            or "/get_sync_info" in stand_delta
        )

        # Build set of known speaker IP candidates so unrelated LAN devices (e.g. phones)
        # cannot trigger a false "fresh firmware rejected certificate" banner.
        known_speaker_ips: set[str] = set()
        if self._target_ip:
            known_speaker_ips.add(self._target_ip)
        if self._detected_ip:
            known_speaker_ips.add(self._detected_ip)
        if self._target_mac:
            try:
                from provisioner.equasar import targeted_dhcp as _TD
                _arp_ip = _TD.resolve_ip_from_arp_by_mac(self._target_mac)
                if _arp_ip:
                    known_speaker_ips.add(_arp_ip)
            except Exception:
                pass
        for ln in stand_delta.splitlines():
            mu = re.search(r"\[dhcp\].*\btarget_ip updated ->\s*(\d{1,3}(?:\.\d{1,3}){3})\b", ln)
            if mu:
                known_speaker_ips.add(mu.group(1))
            mh = re.search(r"\[(\d{1,3}(?:\.\d{1,3}){3}|fd42:7a68:6f72:6100:[0-9a-f:]+)\]\s+(?:GET|POST|PUT|HEAD)\b", ln, re.I)
            if mh and ("yandex" in ln.lower() or "quasar" in ln.lower() or "fd42:" in mh.group(1).lower()):
                if mh.group(1) not in own_dns_ips:
                    known_speaker_ips.add(mh.group(1))

        def _is_speaker_tls_line(line: str) -> bool:
            mt = re.search(r"\[TLS!\]\s+([^:\s]+(?:[0-9a-f:]*)):\s", line, re.I)
            if not mt:
                return True
            src = mt.group(1).strip().split("%", 1)[0]
            if src in own_dns_ips:
                return False
            if src.lower().startswith("fd42:7a68:6f72:6100:"):
                return True
            if not known_speaker_ips:
                return True
            return src in known_speaker_ips

        bind_errors = [ln.strip() for ln in stand_delta.splitlines() if "Ошибка запуска" in ln]
        dhcp_errors = [
            ln.strip()
            for ln in stand_delta.splitlines()
            if "[!] Локальный DHCP:" in ln and "sendto errors" not in ln
        ]
        tls_cert_reason = ""
        factory_ota_active = False
        factory_ota_platform = ""
        factory_ota_version = ""
        ota_factory_re = re.compile(r"\[OTA-FACTORY\]\s+([^\s]+)\s+\([^)]*\)\s+->.*?([0-9]+\.[0-9][^\s<]+)")
        for ln in stand_delta.splitlines():
            low = ln.lower()
            if "[ota-factory]" in low or "[ota-auto]" in low:
                factory_ota_active = True
                tls_cert_reason = ""
                m_ota = ota_factory_re.search(ln)
                if m_ota:
                    factory_ota_platform = m_ota.group(1).strip()
                    factory_ota_version = m_ota.group(2).strip()
            elif "[tls!]" in low:
                if not _is_speaker_tls_line(ln):
                    continue
                if "unknown_ca" in low or "unknown ca" in low:
                    tls_cert_reason = "unknown_ca"
                elif (
                    "bad_certificate" in low
                    or "bad certificate" in low
                    or "certificate_expired" in low
                    or "certificate expired" in low
                ):
                    tls_cert_reason = "bad_certificate"
            elif "[sync-real]" in low or "[success]" in low or "adbd-инъекция" in low:
                tls_cert_reason = ""
                if self._line_clears_factory_ota(low):
                    factory_ota_active = False
            elif self._line_clears_factory_ota(low):
                factory_ota_active = False
        if self._adb_detected:
            tls_cert_reason = ""
            factory_ota_active = False
        tls_cert_rejected = bool(tls_cert_reason)

        dhcp_active = ("Локальный DHCP :67 активен" in stand_delta) and not dhcp_errors
        dhcp_discover_seen = bool(re.search(r"\[dhcp\].*\bDISCOVER\b", stand_delta, re.I))
        rdnss_active = "Локальный IPv6 RDNSS активен" in stand_delta
        rdnss_rs_seen = bool(
            re.search(r"(?:router solicitation|learned yandex speaker via rs|\[rdnss\].*\brs\b)", stand_delta, re.I)
        )
        rdnss_ra_sent = len(re.findall(r"\[rdnss\].*\b(?:RA|burst)\b", stand_delta, re.I))
        rdnss_ipv6_dns_seen = any("fd42:7a68:6f72:6100:" in ln.lower() for ln in dns_lines)
        dhcp_ack_seen = bool(re.search(r"\[dhcp\].*\bACK ->", stand_delta))
        l2_dns_active = "[l2-dns] активен для" in stand_delta
        m_l2_backend = re.search(r"\[l2-dns\]\s+активен для[^\n]*?\[(darwin|linux|windows)\]", stand_delta, re.I)
        l2_dns_backend = m_l2_backend.group(1).lower() if m_l2_backend else ""
        windivert_active = "[windivert-dns] активен для" in stand_delta
        dns_delta_text = "\n".join(dns_lines)
        hotspot_active = bool(
            re.search(
                r"\b192\.168\.137\.(?:[2-9]|[1-9]\d|1\d\d|2[0-4]\d|25[0-4])\b",
                dns_delta_text + "\n" + stand_delta,
            )
            or re.search(r"hotspot_if=[1-9]\d*", stand_delta)
        )
        firmware_timeline = parse_stand_firmware_timeline(stand_delta, dns_delta_text)
        dhcp_router_faster = bool(re.search(r"\[dhcp\][^\n]*роутер\s+\S+\s+ответил быстрее", stand_delta))
        has_dns = ("DNS сервер слушает" in stand_delta) or (
            sys.platform == "darwin" and "DNS6 ULA-сокеты слушают" in stand_delta
        )
        if sys.platform == "darwin" and has_dns:
            fatal_bind_errors = [ln for ln in bind_errors if "Ошибка запуска DNS" not in ln]
            server_ready = has_dns and not fatal_bind_errors
            bind_errors_for_warnings = fatal_bind_errors
        else:
            server_ready = ("DNS сервер слушает" in stand_delta) and not bind_errors
            bind_errors_for_warnings = bind_errors

        dns_blocked_locally = False
        if os.name == "nt" and self._running and server_ready and not self._adb_detected and own_ip:
            now_mono = time.monotonic()
            if len(dns_lines) > self._last_dns_line_count:
                self._last_dns_line_count = len(dns_lines)
                self._last_dns_activity_ts = now_mono
                self._dns_blocked_locally = False
            elif len(dns_lines) == 0 or (now_mono - self._last_dns_activity_ts) >= 15.0:
                if now_mono - self._last_dns_probe_ts >= 4.0:
                    self._dns_blocked_locally = self._probe_windows_local_dns_blocked(own_ip)
                    self._last_dns_probe_ts = now_mono
            dns_blocked_locally = self._dns_blocked_locally

        warnings = list(self._port_warnings)
        for be in bind_errors_for_warnings + dhcp_errors:
            if be not in warnings:
                warnings.append(be)

        router_ip = self._gateway_ip or ZC.detect_gateway_ip(self._target_ip)
        win_caps = detect_windows_network_capabilities()
        return {
            "running": self._running,
            "mode": self._mode,
            "dhcp_auto": self._dhcp_mode,
            "dhcp_active": dhcp_active,
            "dhcp_discover_seen": dhcp_discover_seen,
            "rdnss_active": rdnss_active,
            "rdnss_rs_seen": rdnss_rs_seen,
            "rdnss_ra_sent": rdnss_ra_sent,
            "rdnss_ipv6_dns_seen": rdnss_ipv6_dns_seen,
            "dhcp_ack_seen": dhcp_ack_seen,
            "dhcp_router_faster": dhcp_router_faster,
            "l2_dns_active": l2_dns_active,
            "l2_dns_backend": l2_dns_backend,
            "windivert_active": windivert_active,
            "hotspot_active": hotspot_active,
            "firmware_timeline": firmware_timeline,
            "windivert_bundled": bool(win_caps.get("windivert_bundled", False)),
            "npcap_installed": bool(win_caps.get("npcap_installed", False)),
            "wifi_available": bool(win_caps.get("wifi_available", False)),
            "hotspot_supported": bool(win_caps.get("hotspot_supported", False)),
            "dns_blocked_locally": dns_blocked_locally,
            "tls_cert_rejected": tls_cert_rejected,
            "tls_cert_reason": tls_cert_reason,
            "factory_ota_active": factory_ota_active,
            "factory_ota_platform": factory_ota_platform,
            "factory_ota_version": factory_ota_version,
            "pc_ip": self._local_ip_override or ZC.detect_lan_ip(self._target_ip),
            "local_ip": self._local_ip_override or ZC.detect_lan_ip(self._target_ip),
            "router_ip": router_ip,
            "router_info": detect_router_info(router_ip),
            "target_ip": self._target_ip,
            "detected_ip": self._detected_ip,
            "adb_detected": self._adb_detected,
            "server_ready": server_ready,
            "dns_queries": len(dns_lines),
            "dns_quasar_seen": dns_quasar_seen,
            "http_quasar_seen": http_quasar_seen,
            "port_warnings": warnings,
            "last_error": self._last_error,
            "log_tail": combined[-50:],
            "work_dir": str(self._work_dir),
        }

    def status(self) -> dict[str, Any]:
        with self._lock:
            return self.status_unlocked()


_NPCAP_DOWNLOAD_PAGE = "https://npcap.com/"
_NPCAP_FALLBACK_URLS = (
    "https://npcap.com/dist/npcap-1.90.exe",
    "https://npcap.com/dist/npcap-1.80.exe",
)
_NPCAP_EXE_URL_RE = re.compile(r"(?:https://npcap\.com)?(/dist/npcap-\d+\.\d+(?:\.\d+)?\.exe)", re.I)
_WIN_CAPS_CACHE: tuple[float, dict[str, bool]] | None = None
_WIN_CAPS_CACHE_TTL = 30.0


_DNS_HOST_RE = re.compile(r"\b(?:A|AAAA|TYPE\d+|BLOCK-OTA)\s+([a-z0-9._-]+\.(?:yandex\.(?:net|ru|com)|ya\.ru))\b", re.I)


def parse_stand_firmware_timeline(stand_text: str, dns_text: str = "") -> dict[str, Any]:
    """Extract speaker model, initial/post-reset firmware versions, and OTA decisions from stand logs."""
    observed_uas: list[dict[str, Any]] = []
    seen_uas: set[tuple[str, str]] = set()
    ota_requests: list[dict[str, str]] = []
    post_reset_fw = ""
    served_ota_ver = ""
    upstream_ota_ver = ""
    saw_tls_reject = False

    def _add_ua(plat: str, ver: str, is_factory: bool, path: str) -> None:
        nonlocal post_reset_fw
        p = str(plat or "").strip()
        v = str(ver or "").strip()
        if not p and not v:
            return
        key = (p.lower(), v.lower())
        if key not in seen_uas and len(observed_uas) < 12:
            seen_uas.add(key)
            observed_uas.append({
                "platform": p,
                "version": v,
                "is_factory": bool(is_factory or ("factory" in v.lower())),
                "path": str(path or "").strip()[:80],
            })
        if not post_reset_fw and v:
            if is_factory or "factory" in v.lower() or saw_tls_reject:
                post_reset_fw = v

    for raw in str(stand_text or "").splitlines():
        ln = raw.strip()
        if not ln:
            continue
        if "[tls!]" in ln.lower():
            saw_tls_reject = True

        m_sp = re.search(
            r"\[SPEAKER-UA\]\s+ip=\S+\s+platform=(\S+)\s+version=(\S+)\s+is_factory=([01])\s+path=(\S+)",
            ln,
        )
        if m_sp:
            plat = "" if m_sp.group(1) == "?" else m_sp.group(1)
            ver = "" if m_sp.group(2) == "?" else m_sp.group(2)
            _add_ua(plat, ver, m_sp.group(3) == "1", m_sp.group(4))
            continue

        m_ua = re.search(r"\]\s+(?:GET|POST|PUT|HEAD)\s+(\S+)\s+UA=([A-Za-z0-9._-]+/\S+)", ln)
        if m_ua:
            req_path = m_ua.group(1).split("?", 1)[0]
            ua_plat, _, ua_ver = m_ua.group(2).partition("/")
            if ua_plat.lower().startswith(("yandex", "cucumber")):
                _add_ua(ua_plat, ua_ver, "factory" in ua_ver.lower(), req_path)

        m_req = re.search(r"\[OTA-REQ\]\s+platform=(\S+)\s+current_ver=(\S+)(?:\s+path=(\S+))?", ln)
        if m_req:
            plat = "" if m_req.group(1) == "?" else m_req.group(1)
            cur = "" if m_req.group(2) == "?" else m_req.group(2)
            if cur and not post_reset_fw and ("factory" in cur.lower() or saw_tls_reject):
                post_reset_fw = cur
            if len(ota_requests) < 15:
                ota_requests.append({
                    "action": "request",
                    "platform": plat,
                    "current_version": cur,
                    "target_version": "",
                    "reason": "",
                })
            continue

        m_fac = re.search(r"\[OTA-FACTORY\]\s+(\S+)\s+\(([^)]*)\)\s+->.*?([0-9]+\.[0-9][^\s<]+)", ln)
        if m_fac:
            plat = m_fac.group(1).strip()
            cur = "" if m_fac.group(2).strip() == "?" else m_fac.group(2).strip()
            tgt = m_fac.group(3).strip()
            served_ota_ver = tgt
            if cur and not post_reset_fw:
                post_reset_fw = cur
            if len(ota_requests) < 15:
                ota_requests.append({
                    "action": "factory_offer",
                    "platform": plat,
                    "current_version": cur,
                    "target_version": tgt,
                    "reason": "",
                })
            continue

        m_auto = re.search(r"\[OTA-AUTO\]\s+у колонки\s+([^,]+),\s+у нас\s+([^\s—-]+)", ln)
        if m_auto:
            cur = "" if m_auto.group(1).strip() == "?" else m_auto.group(1).strip()
            tgt = m_auto.group(2).strip()
            served_ota_ver = tgt
            if cur and not post_reset_fw and ("factory" in cur.lower() or saw_tls_reject):
                post_reset_fw = cur
            if len(ota_requests) < 15:
                ota_requests.append({
                    "action": "auto_offer",
                    "platform": "",
                    "current_version": cur,
                    "target_version": tgt,
                    "reason": "",
                })
            continue

        m_none = re.search(r"\[OTA-NONE\]\s+platform=(\S+)\s+current_ver=(\S+)\s+reason=(\S+)", ln)
        if m_none and len(ota_requests) < 15:
            ota_requests.append({
                "action": "none",
                "platform": "" if m_none.group(1) == "?" else m_none.group(1),
                "current_version": "" if m_none.group(2) == "?" else m_none.group(2),
                "target_version": "",
                "reason": m_none.group(3),
            })
            continue

        m_up = re.search(
            r"\[OTA-UPSTREAM\]\s+platform=(\S+)\s+current_ver=(\S+)\s+has_update=([01])\s+target_ver=(\S+)",
            ln,
        )
        if m_up:
            plat = "" if m_up.group(1) == "?" else m_up.group(1)
            cur = "" if m_up.group(2) == "?" else m_up.group(2)
            tgt = "" if m_up.group(4) == "-" else m_up.group(4)
            if tgt:
                upstream_ota_ver = tgt
            if len(ota_requests) < 15:
                ota_requests.append({
                    "action": "upstream",
                    "platform": plat,
                    "current_version": cur,
                    "target_version": tgt,
                    "reason": "has_update" if m_up.group(3) == "1" else "no_update",
                })

    ota_domains: list[str] = []
    seen_domains: set[str] = set()
    for m_dom in _DNS_HOST_RE.finditer(str(dns_text or "")):
        dom = m_dom.group(1).lower()
        if dom not in seen_domains and len(ota_domains) < 20:
            seen_domains.add(dom)
            ota_domains.append(dom)

    return {
        "observed_uas": observed_uas,
        "post_reset_firmware": post_reset_fw,
        "ota_requests": ota_requests,
        "served_ota_version": served_ota_ver,
        "upstream_ota_version": upstream_ota_ver,
        "ota_domains_queried": ota_domains,
    }


def _is_windows_platform() -> bool:
    return sys.platform == "win32" or os.name == "nt"


def is_windows_windivert_available() -> bool:
    """Return True if bundled WinDivert.dll and WinDivert64.sys are present."""
    try:
        from provisioner.equasar import windivert_dns as _WD
        return bool(_WD.is_windivert_available())
    except Exception:
        return False


def is_windows_npcap_installed() -> bool:
    """Return True if Npcap wpcap.dll is present on Windows (never cached)."""
    if not _is_windows_platform():
        return False
    sys_root = os.environ.get("SystemRoot") or r"C:\Windows"
    candidates = (
        os.path.join(sys_root, "System32", "Npcap", "wpcap.dll"),
        os.path.join(sys_root, "System32", "wpcap.dll"),
    )
    return any(os.path.isfile(p) for p in candidates)


def detect_windows_network_capabilities(force_refresh: bool = False) -> dict[str, Any]:
    """Probe Npcap presence (live) plus Wi-Fi/Mobile Hotspot availability (30s cache)."""
    global _WIN_CAPS_CACHE
    if not _is_windows_platform():
        return {
            "is_windows": False,
            "windivert_bundled": False,
            "npcap_installed": False,
            "wifi_available": False,
            "hotspot_supported": False,
        }

    npcap_ok = is_windows_npcap_installed()
    wd_ok = is_windows_windivert_available()
    now = time.monotonic()
    if not force_refresh and _WIN_CAPS_CACHE is not None and (now - _WIN_CAPS_CACHE[0]) < _WIN_CAPS_CACHE_TTL:
        cached = _WIN_CAPS_CACHE[1]
        return {
            "is_windows": True,
            "windivert_bundled": wd_ok,
            "npcap_installed": npcap_ok,
            "wifi_available": bool(cached.get("wifi_available", False)),
            "hotspot_supported": bool(cached.get("hotspot_supported", False)),
        }

    ps = r"""
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$hasWifi = $false
try {
  $adapters = Get-NetAdapter -IncludeHidden -ErrorAction SilentlyContinue
  foreach ($a in $adapters) {
    if ($a.Status -eq 'Not Present' -or $a.Status -eq 'Disabled') { continue }
    $pm = [string]$a.PhysicalMediaType
    $nm = [string]$a.Name
    $desc = [string]$a.InterfaceDescription
    if ($pm -like '*802.11*' -or $pm -like '*Wireless*' -or $a.NdisPhysicalMedium -eq 9 -or
        $nm -like '*Wi-Fi*' -or $nm -like '*WLAN*' -or
        $desc -like '*Wi-Fi*' -or $desc -like '*Wireless*' -or $desc -like '*802.11*') {
      $hasWifi = $true
      break
    }
  }
} catch {}
$canHotspot = $false
if ($hasWifi) {
  try {
    $svc = Get-Service icssvc -ErrorAction SilentlyContinue
    $svcOk = (-not $svc) -or ($svc.StartType -ne 'Disabled')
    if ($svcOk) {
      Add-Type -AssemblyName System.Runtime.WindowsRuntime
      $profile = [Windows.Networking.Connectivity.NetworkInformation,Windows.Networking.Connectivity,ContentType=WindowsRuntime]::GetInternetConnectionProfile()
      if ($profile) {
        $cap = [Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager,Windows.Networking.NetworkOperators,ContentType=WindowsRuntime]::GetTetheringCapabilityFromConnectionProfile($profile)
        if ($cap -eq 'Enabled') {
          $mgr = [Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager,Windows.Networking.NetworkOperators,ContentType=WindowsRuntime]::CreateFromConnectionProfile($profile)
          if ($mgr) { $canHotspot = $true }
        }
      }
    }
  } catch {
    $canHotspot = $false
  }
}
Write-Output ("WIFI=" + ([int]$hasWifi) + "|HOTSPOT=" + ([int]$canHotspot))
"""
    wifi_ok = False
    hotspot_ok = False
    try:
        kwargs: dict[str, Any] = {
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "timeout": 8,
            "check": False,
        }
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        r = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
            **kwargs,
        )
        out = (r.stdout or "").strip()
        m = re.search(r"WIFI=([01])\|HOTSPOT=([01])", out)
        if m:
            wifi_ok = m.group(1) == "1"
            hotspot_ok = bool(wifi_ok and (m.group(2) == "1"))
    except Exception:
        wifi_ok = False
        hotspot_ok = False

    _WIN_CAPS_CACHE = (now, {"wifi_available": wifi_ok, "hotspot_supported": hotspot_ok})
    return {
        "is_windows": True,
        "windivert_bundled": wd_ok,
        "npcap_installed": npcap_ok,
        "wifi_available": wifi_ok,
        "hotspot_supported": bool(wifi_ok and hotspot_ok),
    }


def fetch_latest_npcap_url() -> str:
    """Resolve latest official Npcap installer URL from npcap.com, with VPN fallback."""
    def _parse(raw_bytes: bytes) -> str:
        html = raw_bytes.decode("utf-8", "ignore")
        m = _NPCAP_EXE_URL_RE.search(html)
        return ("https://npcap.com" + m.group(1)) if m else ""

    try:
        req = urllib.request.Request(_NPCAP_DOWNLOAD_PAGE, headers={"User-Agent": "StationZhora/1.0"})
        with urllib.request.urlopen(req, timeout=6) as resp:
            found = _parse(resp.read(256_000))
            if found:
                return found
    except Exception:
        pass
    if ZAPPVPN.APP_VPN.get_proxy_url():
        try:
            req_fb = urllib.request.Request(_NPCAP_DOWNLOAD_PAGE, headers={"User-Agent": "StationZhora/1.0"})
            with ZAPPVPN.open_url(req_fb, timeout=8, prefer_proxy=True) as resp:
                found = _parse(resp.read(256_000))
                if found:
                    return found
        except Exception:
            pass
    return _NPCAP_FALLBACK_URLS[0]


def install_windows_npcap() -> dict[str, Any]:
    """Download official Npcap installer from npcap.com and launch its standard GUI (no /S)."""
    if not _is_windows_platform():
        return {"ok": False, "error": "Npcap нужен только на Windows."}
    if is_windows_npcap_installed():
        return {"ok": True, "already_installed": True}

    candidates: list[str] = []
    for url in (fetch_latest_npcap_url(), *_NPCAP_FALLBACK_URLS):
        if url and url not in candidates:
            candidates.append(url)

    exe_path = Path(tempfile.gettempdir()) / "zhora-npcap-setup.exe"
    used_url = ""
    for url in candidates:
        data = b""
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "StationZhora/1.0"})
            with urllib.request.urlopen(req, timeout=25) as resp:
                data = resp.read(16 * 1024 * 1024)
        except Exception:
            data = b""
        if (len(data) < 100_000 or data[:2] != b"MZ") and ZAPPVPN.APP_VPN.get_proxy_url():
            try:
                req_fb = urllib.request.Request(url, headers={"User-Agent": "StationZhora/1.0"})
                with ZAPPVPN.open_url(req_fb, timeout=25, prefer_proxy=True) as resp:
                    data = resp.read(16 * 1024 * 1024)
            except Exception:
                data = b""
        if len(data) < 100_000 or data[:2] != b"MZ":
            continue
        exe_path.write_bytes(data)
        used_url = url
        break

    if not used_url:
        return {
            "ok": False,
            "open_url": "https://npcap.com/#download",
            "error": "Не удалось скачать установщик Npcap автоматически. Открой npcap.com и установи вручную.",
        }

    try:
        if hasattr(os, "startfile"):
            os.startfile(str(exe_path))
        else:
            subprocess.Popen([str(exe_path)])
    except Exception as exc:
        return {
            "ok": False,
            "open_url": "https://npcap.com/#download",
            "error": f"Не удалось запустить установщик Npcap: {str(exc)[:180]}",
        }

    return {"ok": True, "launched": True, "url": used_url, "path": str(exe_path)}


def start_windows_hotspot() -> dict[str, Any]:
    """Try to turn on Windows Mobile Hotspot via WinRT; signal settings fallback on other OS."""
    if os.name != "nt":
        return {"ok": False, "fallback_settings": True, "platform": sys.platform}
    ps = r"""
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$ErrorActionPreference = 'Stop'
try { Start-Service icssvc -ErrorAction SilentlyContinue } catch {}
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
  $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
function AwaitOp($op, $type) {
  $netTask = $asTask.MakeGenericMethod($type).Invoke($null, @($op))
  $netTask.Wait(-1) | Out-Null
  return $netTask.Result
}
$profiles = @()
$primary = [Windows.Networking.Connectivity.NetworkInformation,Windows.Networking.Connectivity,ContentType=WindowsRuntime]::GetInternetConnectionProfile()
if ($primary) { $profiles += $primary }
try {
  $all = [Windows.Networking.Connectivity.NetworkInformation,Windows.Networking.Connectivity,ContentType=WindowsRuntime]::GetConnectionProfiles()
  foreach ($p in $all) {
    if ($primary -and $p.ProfileName -eq $primary.ProfileName) { continue }
    try {
      if ($p.GetNetworkConnectivityLevel() -ne 'None') { $profiles += $p }
    } catch {}
  }
} catch {}
if ($profiles.Count -eq 0) { throw 'NO_INTERNET_PROFILE' }
$lastErr = 'HOTSPOT_FAILED'
foreach ($prof in $profiles) {
  try {
    $mgr = [Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager,Windows.Networking.NetworkOperators,ContentType=WindowsRuntime]::CreateFromConnectionProfile($prof)
    $alreadyOn = ($mgr.TetheringOperationalState -eq 'On')
    if (-not $alreadyOn) {
      $res = AwaitOp ($mgr.StartTetheringAsync()) ([Windows.Networking.NetworkOperators.NetworkOperatorTetheringOperationResult])
      if ($res.Status -ne 'Success') {
        $lastErr = "STATUS:$($res.Status)"
        continue
      }
    }
    $cfg = $mgr.GetCurrentAccessPointConfiguration()
    $flag = if ($alreadyOn) { '1' } else { '0' }
    Write-Output ("OK|" + $flag + "|" + $cfg.Ssid + "|" + $cfg.Passphrase)
    exit 0
  } catch {
    $lastErr = $_.Exception.Message
  }
}
throw $lastErr
"""
    def _friendly_hotspot_err(raw: str) -> str:
        low = (raw or "").lower()
        if "0x80070426" in low or "icssvc" in low or "service" in low or "не запущена" in low:
            return "Служба мобильного хот-спота Windows отключена или не поддерживается этим Wi-Fi адаптером."
        if "disabled" in low or "policy" in low or "notsupported" in low or "noaccount" in low or "status:" in low:
            return "Этот Wi-Fi адаптер или настройки Windows не поддерживают временную точку доступа."
        if "no_internet_profile" in low:
            return "Windows не нашла активное интернет-подключение для раздачи временной сети."
        return "Не удалось включить временную Wi-Fi сеть автоматически."

    try:
        kwargs: dict[str, Any] = {
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "timeout": 25,
            "check": False,
        }
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        r = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
            **kwargs,
        )
        out = (r.stdout or "").strip()
        if r.returncode == 0 and "OK|" in out:
            line = [ln for ln in out.splitlines() if ln.startswith("OK|")][-1]
            parts = (line.split("|", 3) + ["0", "", ""])[:4]
            already_on = parts[1] == "1"
            ssid, password = parts[2], parts[3]
            return {"ok": True, "already_on": already_on, "ssid": ssid, "password": password}
        return {
            "ok": False,
            "fallback_settings": True,
            "hotspot_unavailable": True,
            "error": _friendly_hotspot_err((r.stderr or "") + "\n" + out),
        }
    except Exception:
        return {
            "ok": False,
            "fallback_settings": True,
            "hotspot_unavailable": True,
            "error": "Не удалось включить временную Wi-Fi сеть автоматически.",
        }


def stop_windows_hotspot() -> dict[str, Any]:
    """Turn off Windows Mobile Hotspot via WinRT if currently active."""
    if os.name != "nt":
        return {"ok": False, "platform": sys.platform}
    ps = r"""
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
  $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
function AwaitOp($op, $type) {
  $netTask = $asTask.MakeGenericMethod($type).Invoke($null, @($op))
  $netTask.Wait(-1) | Out-Null
  return $netTask.Result
}
$profiles = @()
$primary = [Windows.Networking.Connectivity.NetworkInformation,Windows.Networking.Connectivity,ContentType=WindowsRuntime]::GetInternetConnectionProfile()
if ($primary) { $profiles += $primary }
try {
  $all = [Windows.Networking.Connectivity.NetworkInformation,Windows.Networking.Connectivity,ContentType=WindowsRuntime]::GetConnectionProfiles()
  foreach ($p in $all) {
    if ($primary -and $p.ProfileName -eq $primary.ProfileName) { continue }
    try {
      if ($p.GetNetworkConnectivityLevel() -ne 'None') { $profiles += $p }
    } catch {}
  }
} catch {}
foreach ($prof in $profiles) {
  try {
    $mgr = [Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager,Windows.Networking.NetworkOperators,ContentType=WindowsRuntime]::CreateFromConnectionProfile($prof)
    if ($mgr.TetheringOperationalState -eq 'On') {
      $res = AwaitOp ($mgr.StopTetheringAsync()) ([Windows.Networking.NetworkOperators.NetworkOperatorTetheringOperationResult])
      if ($res.Status -eq 'Success') {
        Write-Output "STOPPED"
        exit 0
      }
    }
  } catch {}
}
Write-Output "ALREADY_OFF"
"""
    try:
        kwargs: dict[str, Any] = {
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "timeout": 20,
            "check": False,
        }
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        r = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
            **kwargs,
        )
        out = (r.stdout or "").strip()
        if r.returncode == 0 and ("STOPPED" in out or "ALREADY_OFF" in out):
            return {"ok": True, "stopped": "STOPPED" in out}
        return {"ok": False, "error": "Не удалось выключить точку доступа."}
    except Exception:
        return {"ok": False, "error": "Не удалось выключить точку доступа."}


def _ensure_ssh_keypair(cfg: dict) -> tuple[Path, str]:
    """Ensure local Ed25519 SSH keypair exists; return (private_path, public_text)."""
    st = cfg.get("station") or {}
    raw_path = str(st.get("ssh_key_path") or "").strip()
    priv = Path(raw_path).expanduser() if raw_path else (ZC.get_data_dir() / "ssh" / "id_ed25519")
    pub = Path(str(priv) + ".pub")
    if not priv.is_file() or not pub.is_file():
        priv.parent.mkdir(parents=True, exist_ok=True)
        keygen = ZC.find_binary("ssh-keygen")
        kwargs_k: dict[str, Any] = {
            "capture_output": True,
            "text": True,
            "timeout": 15,
            "check": False,
        }
        if os.name == "nt":
            kwargs_k["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        res = subprocess.run(
            [keygen, "-t", "ed25519", "-N", "", "-f", str(priv), "-C", "station-zhora"],
            **kwargs_k,
        )
        if res.returncode != 0:
            raise RuntimeError(f"Не удалось создать SSH-ключ: {(res.stderr or res.stdout).strip()}")
        if os.name != "nt":
            try:
                os.chmod(priv, 0o600)
            except OSError:
                pass
    pub_text = pub.read_text(encoding="utf-8").strip()
    return priv, pub_text


def _locate_dropbear_bins(log_fn: Callable[[str], None]) -> tuple[bytes, bytes]:
    """Return (dropbear_bytes, dropbearkey_bytes) from cache, repo bin/, or GitHub."""
    cache_dir = ZC.get_data_dir() / "cache" / "bin"
    repo_bin = Path(__file__).resolve().parent.parent / "bin"
    for candidate_dir in (cache_dir, repo_bin):
        db = candidate_dir / "dropbear"
        dbk = candidate_dir / "dropbearkey"
        if db.is_file() and dbk.is_file() and db.stat().st_size > 100_000 and dbk.stat().st_size > 100_000:
            log_fn(f"Найден локальный Dropbear: {candidate_dir}")
            return db.read_bytes(), dbk.read_bytes()

    cache_dir.mkdir(parents=True, exist_ok=True)
    log_fn("Скачиваю бинарники Dropbear (armhf)...")
    db_data = _download_bytes(f"{DROPBEAR_BASE_URL}/dropbear", timeout=90.0)
    dbk_data = _download_bytes(f"{DROPBEAR_BASE_URL}/dropbearkey", timeout=90.0)
    (cache_dir / "dropbear").write_bytes(db_data)
    (cache_dir / "dropbearkey").write_bytes(dbk_data)
    return db_data, dbk_data


def _remount_rw_snippet(check_dir: str, var_name: str = "_WAS_RO") -> str:
    return (
        f"{var_name}=0; "
        f"if ([ -r /proc/mounts ] && awk '$2==\"/\"{{o=$4}} END{{exit !(o ~ /(^|,)ro(,|$)/)}}' /proc/mounts) "
        f"|| [ ! -w {check_dir} ]; then "
        f"mount -o remount,rw / && {var_name}=1; fi"
    )


def _render_dropbear_init(key_only: bool) -> str:
    flag = "-s" if key_only else "-B"
    note = (
        "# -s: key-only authentication"
        if key_only
        else "# -B: empty password fallback (configure key auth when possible)"
    )
    return f"""#!/bin/sh
# Autostart dropbear SSH on :2222 (managed by Station Zhora).
DB=/data/opt/bin/dropbear
DIR=/data/opt/etc/dropbear
HK=$DIR/hk_ed25519
LOG=$DIR/dropbear.log
start() {{
  [ -x "$DB" ] || {{ echo "$(date) no $DB" >> "$LOG"; return 1; }}
  [ -s "$HK" ] || /data/opt/bin/dropbearkey -t ed25519 -f "$HK" >> "$LOG" 2>&1 || return 1
  pidof dropbear >/dev/null 2>&1 && return 0
  {note}
  "$DB" -r "$HK" -p 2222 {flag} </dev/null >/dev/null 2>>"$LOG"
}}
case "$1" in
  start)   start ;;
  stop)    killall dropbear 2>/dev/null ;;
  restart) killall dropbear 2>/dev/null; sleep 1; start ;;
esac
exit 0
"""


def render_soloist_conf(
    lan_ip: str,
    http_port: int,
    socks_port: int,
    *,
    vpn_enabled: bool = True,
    device_name: str = "",
) -> str:
    """Render etc/soloist.conf with exported proxy variables for the Soloist process."""
    lines = ["# Generated by Station Zhora"]
    name = (device_name or "").strip()
    if name:
        safe_name = name.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$").replace("`", "\\`")
        lines.append(f'DEVICE_NAME="{safe_name}"')
    ip = (lan_ip or "").strip()
    if vpn_enabled and ip:
        http_url = f"http://{ip}:{int(http_port)}"
        socks_url = f"socks5h://{ip}:{int(socks_port)}"
        no_proxy = "localhost,127.0.0.1,192.168.0.0/16,10.0.0.0/8,172.16.0.0/12"
        lines.extend([
            f'export HTTP_PROXY="{http_url}"',
            f'export HTTPS_PROXY="{http_url}"',
            f'export ALL_PROXY="{socks_url}"',
            f'export http_proxy="{http_url}"',
            f'export https_proxy="{http_url}"',
            f'export all_proxy="{socks_url}"',
            f'export NO_PROXY="{no_proxy}"',
            f'export no_proxy="{no_proxy}"',
            'NET_HOST="ya.ru"',
        ])
    lines.append("VOLUME_SYNC=0")
    lines.append('SOLOIST_ARGS="-i 100"')
    return "\n".join(lines) + "\n"


def _build_or_reuse_soloist_kit(
    log_fn: Callable[[str], None],
    progress_fn: Callable[[str, float], None] | None = None,
) -> Path:
    """Build Spotify Soloist kit using bundled build-kit.py, or reuse cache (<30 days)."""
    import contextlib

    kit_dir = ZC.get_data_dir() / "cache" / "soloist-kit"
    cache_dir = ZC.get_data_dir() / "cache" / "soloist-build"
    manifest = kit_dir / "MANIFEST.sha256"
    if manifest.is_file():
        age = time.time() - manifest.stat().st_mtime
        if age < SOLOIST_KIT_MAX_AGE_SEC:
            log_fn(f"Использую кэшированный пакет Soloist ({int(age // 86400)} дн.)")
            if progress_fn:
                progress_fn("Использую кэш Spotify…", 0.20)
            return kit_dir

    script_path = _resource_path("provisioner/soloist/build-kit.py")
    if not script_path.is_file():
        raise RuntimeError(f"Не найден сборщик Soloist: {script_path}")

    log_fn("Собираю пакет Spotify Soloist (Debian trixie armhf + Spotify CDN)...")
    if progress_fn:
        progress_fn("Сборка пакета Spotify (первый запуск)…", 0.08)
    spec = importlib.util.spec_from_file_location("zhora_soloist_build_kit", str(script_path))
    if spec is None or spec.loader is None:
        raise RuntimeError("Не удалось загрузить модуль сборки Soloist")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    class _StdoutProgressTap:
        def __init__(self, target):
            self._target = target
            self._buf = ""
            self._frac = 0.08

        def write(self, s: str) -> int:
            try:
                self._target.write(s)
            except Exception:
                pass
            if progress_fn and s:
                self._buf += s
                while "\n" in self._buf:
                    line, self._buf = self._buf.split("\n", 1)
                    low = line.strip().lower()
                    if not low:
                        continue
                    msg = ""
                    if any(k in low for k in ("download", "fetch", "get ", "скач", "http")):
                        msg = "Скачиваю компоненты Spotify…"
                    elif any(k in low for k in ("extract", "unpack", "dpkg", "tar", "распак")):
                        msg = "Распаковываю библиотеки Spotify…"
                    elif any(k in low for k in ("manifest", "sha256", "checksum", "done", "готов")):
                        msg = "Проверяю целостность пакета…"
                    elif any(k in low for k in ("build", "copy", "pack", "patch", "собир")):
                        msg = "Собираю пакет Spotify…"
                    if msg:
                        self._frac = min(0.24, self._frac + 0.025)
                        progress_fn(msg, self._frac)
            return len(s)

        def flush(self) -> None:
            try:
                self._target.flush()
            except Exception:
                pass

    device_dir = _resource_path("provisioner/soloist/device")
    tap = _StdoutProgressTap(sys.stdout)
    with contextlib.redirect_stdout(tap):
        rc = mod.main([
            "--out", str(kit_dir),
            "--cache", str(cache_dir),
            "--device-dir", str(device_dir),
        ])
    if rc != 0 or not manifest.is_file():
        raise RuntimeError("Сборка пакета Spotify Soloist завершилась с ошибкой.")
    log_fn("Пакет Spotify Soloist успешно собран.")
    if progress_fn:
        progress_fn("Пакет Spotify готов", 0.25)
    return kit_dir


class ProvisionJobManager:
    """Runs a single sequential provisioning workflow in the background."""

    def __init__(
        self,
        transport_factory: Callable[[str, dict], StationTransport] | None = None,
        persist_config: bool = True,
        on_access_secured: Callable[[], None] | None = None,
        on_finish: Callable[[str], None] | None = None,
    ):
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None
        self._active_transport: StationTransport | None = None
        self._uses_default_transport = transport_factory is None
        self._transport_factory = transport_factory or (lambda ip, cfg: open_transport(ip, cfg=cfg))
        self._persist_config = persist_config
        self._on_access_secured = on_access_secured
        self._on_finish = on_finish
        self._reset_state()

    def _reset_state(self, ip: str = "", opts: dict | None = None) -> None:
        o = opts or {}
        is_standalone = str(o.get("station_mode") or "pc_bridge").strip().lower() == "standalone"
        enabled_map = {
            "connect": True,
            "backup": True,
            "cleanup": bool(
                o.get("install_ssh_ota", True)
                or o.get("install_quasar_bridge", True)
                or is_standalone
                or o.get("install_soloist", False)
                or o.get("install_wakeword", False)
            ),
            "lock_adb_ota": bool(o.get("install_ssh_ota", True)),
            "install_ssh": bool(o.get("install_ssh_ota", True)),
            "install_quasar_bridge": bool(o.get("install_quasar_bridge", True)),
            "install_standalone": is_standalone,
            "install_soloist": bool(o.get("install_soloist", False)),
            "install_wakeword": bool(o.get("install_wakeword", False)),
            "reboot_verify": bool(o.get("reboot_after", True)),
        }
        self._state = {
            "state": "idle",
            "ip": ip,
            "mac": "",
            "platform": "",
            "firmware_before": "",
            "firmware_after": "",
            "percent": 0,
            "current_step": "",
            "steps": [
                {
                    "id": sid,
                    "title": title,
                    "status": "pending" if enabled_map.get(sid, True) else "skipped",
                    "detail": "",
                    "started_at": None,
                    "finished_at": None,
                    "duration_ms": None,
                }
                for sid, title in PROVISION_STEP_DEFS
            ],
            "logs": [],
            "warnings": [],
            "error": "",
            "started_at": None,
            "finished_at": None,
        }

    def status(self) -> dict[str, Any]:
        with self._lock:
            return json.loads(json.dumps(self._state))

    def cancel(self) -> dict[str, Any]:
        self._cancel.set()
        with self._lock:
            active = self._active_transport
            self._active_transport = None
        if active is not None:
            try:
                active.close()
            except Exception:
                pass
        self._log("Запрошена отмена после текущего шага...")
        return {"ok": True, "status": self.status()}

    def _log(self, msg: str, cfg: dict | None = None, extra_secrets: list[str] | None = None) -> None:
        clean = _redact(msg, cfg=cfg, extra_secrets=extra_secrets)
        ts = datetime.now().strftime("%H:%M:%S")
        with self._lock:
            self._state["logs"].append(f"[{ts}] {clean}")
            if len(self._state["logs"]) > 400:
                self._state["logs"] = self._state["logs"][-400:]

    def _warn(self, msg: str, cfg: dict | None = None, extra_secrets: list[str] | None = None) -> None:
        clean = _redact(msg, cfg=cfg, extra_secrets=extra_secrets)
        with self._lock:
            self._state["warnings"].append(clean)
        self._log("⚠ " + clean)

    def _set_step(
        self,
        step_id: str,
        status: str,
        detail: str = "",
        sub_progress: float | None = None,
    ) -> None:
        now_ms = int(time.time() * 1000)
        with self._lock:
            self._state["current_step"] = step_id if status == "running" else self._state["current_step"]
            active = [s for s in self._state["steps"] if s["status"] != "skipped"]
            for s in self._state["steps"]:
                if s["id"] == step_id:
                    s["status"] = status
                    if detail:
                        s["detail"] = detail
                    if status == "running" and s.get("started_at") is None:
                        s["started_at"] = now_ms
                    elif status in ("done", "error"):
                        s["finished_at"] = now_ms
                        if s.get("started_at") is not None:
                            s["duration_ms"] = max(0, now_ms - int(s["started_at"]))
            done = sum(1 for s in active if s["status"] == "done")
            running = sum(1 for s in active if s["status"] == "running")
            total = max(1, len(active))
            run_frac = 0.35 if sub_progress is None else max(0.05, min(0.95, float(sub_progress)))
            self._state["percent"] = min(100, int(((done + running * run_frac) / total) * 100))

    def _check_cancel(self) -> None:
        if self._cancel.is_set():
            raise RuntimeError("Отменено пользователем")

    def start(self, params: dict) -> dict[str, Any]:
        ip = str(params.get("ip") or "").strip()
        if not ip:
            return {"ok": False, "error": "Укажи IP-адрес колонки"}
        with self._lock:
            if self._state["state"] == "running":
                return {"ok": False, "error": "Прошивка уже выполняется"}
            self._cancel.clear()
            self._reset_state(ip=ip, opts=params)
            self._state["state"] = "running"
            self._state["started_at"] = int(time.time())
        cfg = ZC.load_config()
        self._thread = threading.Thread(
            target=self._run,
            args=(ip, dict(params), cfg),
            daemon=True,
            name="zhora-provision-job",
        )
        self._thread.start()
        return {"ok": True, "status": self.status()}

    def _run(self, ip: str, params: dict, cfg: dict) -> None:
        soloist_key = str(params.get("soloist_key") or "").strip()
        if not soloist_key:
            soloist_key = str((cfg.get("spotify") or {}).get("soloist_key") or "").strip()
        station_mode = (
            "standalone"
            if str(params.get("station_mode") or (cfg.get("station") or {}).get("mode") or "pc_bridge").strip().lower() == "standalone"
            else "pc_bridge"
        )
        vpn_enabled_opt = bool(params.get("vpn_enabled", (cfg.get("station") or {}).get("vpn_enabled", False)))
        vpn_config_opt = str(
            params.get("vpn_config")
            if "vpn_config" in params
            else (cfg.get("station") or {}).get("vpn_config") or ""
        ).strip()
        cfg = json.loads(json.dumps(cfg))
        cfg.setdefault("station", {})
        cfg["station"]["mode"] = station_mode
        cfg["station"]["vpn_enabled"] = vpn_enabled_opt
        cfg["station"]["vpn_config"] = vpn_config_opt
        extra_secrets = [s for s in (soloist_key, vpn_config_opt) if s]
        sub_resolved_msg = ""
        if station_mode == "standalone" and vpn_enabled_opt and (_looks_like_subscription_url(vpn_config_opt) or _looks_like_clash_yaml(vpn_config_opt)):
            is_yaml = _looks_like_clash_yaml(vpn_config_opt)
            sub = resolve_vpn_yaml_nodes(vpn_config_opt) if is_yaml else resolve_vpn_subscription(vpn_config_opt)
            if not sub.get("ok"):
                raise RuntimeError(sub.get("error") or "Не удалось раскрыть конфигурацию VPN.")
            best = sub["best"]
            vpn_config_opt = str(best.get("uri") or "").strip()
            cfg["station"]["vpn_config"] = vpn_config_opt
            fb_uris = _pick_vpn_fallback_uris(sub.get("nodes") or [], vpn_config_opt, max_fallbacks=3)
            cfg["station"]["vpn_fallback_configs"] = fb_uris
            for _sec_uri in [vpn_config_opt, *fb_uris]:
                if _sec_uri and _sec_uri not in extra_secrets:
                    extra_secrets.append(_sec_uri)
            sub_resolved_msg = (
                f"Раскрыл подписку v2ray ({sub['count']} серв.) -> "
                f"{best.get('protocol_label') or best.get('protocol')} · {best.get('label') or best.get('server')}"
            )
        dry_run = bool(params.get("dry_run", False))
        t: StationTransport | None = None
        current_id = "connect"
        learned_mac = str((cfg.get("station") or {}).get("mac") or "").strip().lower()
        learned_platform = str((cfg.get("station") or {}).get("platform") or "").strip().lower()
        priv_key_path = ""

        def log(msg: str) -> None:
            self._log(msg, cfg=cfg, extra_secrets=extra_secrets)

        def warn(msg: str) -> None:
            self._warn(msg, cfg=cfg, extra_secrets=extra_secrets)

        if sub_resolved_msg:
            log(sub_resolved_msg)

        def _push_resilient(
            data: bytes,
            remote_path: str,
            mode: int = 0o644,
            retries: int = 2,
        ) -> None:
            nonlocal t
            attempt = 0
            while True:
                try:
                    t.push_bytes(data, remote_path, mode=mode)
                    return
                except Exception as exc:
                    is_retryable = (
                        isinstance(exc, (AdbError, subprocess.TimeoutExpired, OSError))
                        or (isinstance(exc, RuntimeError) and "SSH push failed" in str(exc))
                    )
                    if not is_retryable or attempt >= retries or self._cancel.is_set():
                        raise
                    attempt += 1
                    log(f"Соединение оборвалось при копировании {Path(remote_path).name} — переподключаюсь ({attempt}/{retries})…")
                    try:
                        t.close()
                    except Exception:
                        pass
                    time.sleep(2.0)
                    t = self._transport_factory(ip, cfg)
                    with self._lock:
                        self._active_transport = t

        try:
            # --- Step 1: Connect & inspect ---
            current_id = "connect"
            self._set_step(current_id, "running", "Подключение...")
            log(f"Подключаюсь к колонке {ip}...")
            try:
                t = self._transport_factory(ip, cfg)
            except Exception as conn_exc:
                if not self._uses_default_transport or self._cancel.is_set():
                    raise
                reloc = relocate_station_ip(ip, cfg=cfg, require_open_access=True, timeout=2.0)
                if not reloc or not reloc.get("ip") or reloc["ip"] == ip:
                    raise
                old_ip = ip
                ip = str(reloc["ip"]).strip()
                learned_mac = str(reloc.get("mac") or learned_mac).strip().lower()
                learned_platform = str(reloc.get("platform") or learned_platform).strip().lower()
                with self._lock:
                    self._state["ip"] = ip
                    self._state["mac"] = learned_mac
                    self._state["platform"] = learned_platform
                log(f"Колонка нашлась на новом адресе {ip} (вместо {old_ip}) — подключаюсь…")
                if self._persist_config:
                    try:
                        persist_station_identity(ip, mac=learned_mac, platform=learned_platform)
                    except Exception:
                        pass
                try:
                    t = self._transport_factory(ip, cfg)
                except Exception:
                    raise conn_exc
            with self._lock:
                self._active_transport = t
            info = inspect_station(ip, cfg=cfg, transport=t)
            if info.get("uid") is None and not info.get("is_root") and info.get("error"):
                try:
                    t.close()
                except Exception:
                    pass
                try:
                    t = self._transport_factory(ip, cfg)
                    with self._lock:
                        self._active_transport = t
                    info = inspect_station(ip, cfg=cfg, transport=t)
                except Exception:
                    pass
            if info.get("uid") is None and not info.get("is_root"):
                err_detail = str(info.get("error") or "обрыв связи").strip()
                raise RuntimeError(
                    f"Не удалось прочитать состояние колонки ({err_detail}). Нажми «Повторить»."
                )
            learned_mac = str(info.get("mac") or learned_mac).strip().lower()
            learned_platform = str(info.get("platform") or learned_platform).strip().lower()
            fw_before = str(info.get("version_full") or "").strip()
            with self._lock:
                self._state["ip"] = ip
                self._state["mac"] = learned_mac
                self._state["platform"] = learned_platform
                if fw_before:
                    self._state["firmware_before"] = fw_before
            if not info.get("is_root"):
                raise RuntimeError("На колонке нет прав root (uid != 0). Сначала запусти стенд eQuasar.")
            if info.get("provisioning_supported") is False:
                raise RuntimeError(
                    info.get("unsupported_reason")
                    or "Эта модель колонки не поддерживается для автоматической прошивки."
                )
            arch = info.get("arch") or ""
            qb_arch = _map_qb_arch(arch)
            log(f"Подключено через {t.kind.upper()} · uid=0 · arch={arch} ({qb_arch}) · fw={info.get('version_full') or '?'}")
            if info.get("free_data_mb") is not None and info["free_data_mb"] < 60:
                warn(f"Мало свободного места в /data: {info['free_data_mb']} МБ")
            self._set_step(current_id, "done", f"{t.kind.upper()}, {arch}")
            self._check_cancel()

            # --- Step 2: Backup ---
            current_id = "backup"
            self._set_step(current_id, "running", "Сохранение системных файлов...")
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            backup_dir = ZC.get_data_dir() / "backups" / f"{ip.replace(':', '_')}_{ts}"
            backup_dir.mkdir(parents=True, exist_ok=True)
            saved = 0
            total_bk = len(BACKUP_FILES)
            for idx, rf in enumerate(BACKUP_FILES, 1):
                self._check_cancel()
                name = Path(rf).name
                self._set_step(current_id, "running", f"Сохранение {name} ({idx}/{total_bk})...")
                log(f"Сохраняю {name} ({idx}/{total_bk})...")
                try:
                    data = t.pull_bytes(rf)
                    (backup_dir / name).write_bytes(data)
                    saved += 1
                except Exception as exc:
                    warn(f"Не удалось сохранить {rf}: {exc}")
            log(f"Резервная копия ({saved}/{total_bk} файлов): {backup_dir}")
            self._set_step(current_id, "done", f"{saved}/{total_bk} файлов")
            self._check_cancel()

            # --- Step 3: Safe pre-install cleanup (before any writes to /data) ---
            if (
                params.get("install_ssh_ota", True)
                or params.get("install_quasar_bridge", True)
                or params.get("install_soloist", False)
                or params.get("install_wakeword", False)
            ):
                current_id = "cleanup"
                self._set_step(current_id, "running", "Освобождаю место...")
                if dry_run:
                    log("[dry-run] Пропускаю очистку места")
                    self._set_step(current_id, "done", "dry-run")
                else:
                    def _read_df_mb(path_expr: str) -> str:
                        _r, _o = t.run(f"df -k {path_expr} 2>/dev/null | tail -n1", timeout=10.0)
                        cols = (_o or "").strip().split()
                        if len(cols) >= 4 and cols[3].isdigit():
                            return f"{int(cols[3]) / 1024.0:.1f}"
                        return "?"

                    before_data = _read_df_mb("/data")
                    before_bk = _read_df_mb("/bkupgrade")
                    log(f"Свободно до очистки: /data {before_data} МБ, /bkupgrade {before_bk} МБ")

                    cleanup_parts = [
                        # Never touch /data/opt/backup, /data/opt/zhora-wakeword-backup, /data/opt/sonet-backup-sys,
                        # dropbear (/data/opt/bin, /data/opt/etc/dropbear, /root/.ssh), Soloist api.key/conf/data,
                        # or /data/quasar/data/spotter_model.
                        # Freeze updatesd with SIGSTOP so quasar_launcher2 does not respawn it before reboot.
                        "for p in $(ps w 2>/dev/null | awk '/--updatesd/ && !/awk/{print $1}'); do kill -STOP \"$p\" 2>/dev/null || true; done",
                        # Truncate before removing so UBIFS frees blocks immediately even if updatesd holds an open FD.
                        "for f in /bkupgrade/update* /bkupgrade/*.img /bkupgrade/*.zip /bkupgrade/*.bin /bkupgrade/*.tmp /bkupgrade/*.part; do [ -f \"$f\" ] && (: > \"$f\" 2>/dev/null || true) && rm -f \"$f\" 2>/dev/null || true; done",
                        "rm -rf /data/opt/quasar-bridge/app.previous /data/opt/quasar-bridge/.install.* /data/opt/quasar-bridge/service.log*",
                        "rm -rf /bkupgrade/data/local/opt/soloist.new /bkupgrade/data/local/opt/soloist.old /bkupgrade/data/local/opt/soloist.failed /bkupgrade/data/local/opt/soloist.lock /bkupgrade/data/local/opt/soloist/log/* /bkupgrade/data/local/tmp/* /data/local/opt/soloist.new /data/local/opt/soloist.old /data/local/opt/soloist.failed /data/local/opt/soloist.lock /data/local/opt/soloist/log/* /data/local/tmp/*",
                        "rm -rf /bkupgrade/ota* /data/quasar/ota/* /data/ota/*",
                        "rm -rf /data/quasar/daemons_logs/* /data/quasar/logs/* /data/log/*.log*",
                        "rm -rf /tmp/zhora-qb* /data/opt/sonet-model /data/opt/zhora-wakeword",
                    ]
                    if params.get("install_soloist", False):
                        cleanup_parts.insert(
                            0,
                            "/etc/init.d/S97soloist stop 2>/dev/null || true; killall -9 soloist pulseaudio 2>/dev/null || true; sleep 1",
                        )
                    t.run(" ; ".join(cleanup_parts), timeout=35.0)
                    after_data = _read_df_mb("/data")
                    after_bk = _read_df_mb("/bkupgrade")
                    summary = f"/data {after_data} МБ, /bkupgrade {after_bk} МБ"
                    log(f"Очистка завершена. Свободно: {summary}")
                    self._set_step(current_id, "done", summary)
                    self._check_cancel()

            # --- Step 4: Lock ADB & disable OTA ---
            if params.get("install_ssh_ota", True):
                current_id = "lock_adb_ota"
                self._set_step(current_id, "running", "Закрепление ADB и OTA...")
                if info.get("marker_style") == "underscore":
                    marker_cmd = (
                        "for f in /data/quasar_activate_adb_quasmodrom /data/quasar_activate_network_adb; do "
                        "[ -f \"$f\" ] || touch \"$f\"; "
                        "lsattr \"$f\" 2>/dev/null | awk '{print $1}' | grep -q 'i' || chattr +i \"$f\"; "
                        "done"
                    )
                else:
                    marker_cmd = (
                        "mkdir -p /data/quasar && "
                        "for f in /data/quasar/activate_adb_quasmodrom /data/quasar/activate_network_adb; do "
                        "[ -f \"$f\" ] || touch \"$f\"; "
                        "lsattr \"$f\" 2>/dev/null | awk '{print $1}' | grep -q 'i' || chattr +i \"$f\"; "
                        "done"
                    )
                rc, out = t.run(marker_cmd, timeout=20.0)
                if rc != 0:
                    warn(f"chattr +i вернул код {rc}: {out.strip()[:160]}")
                else:
                    log("Маркеры сетевого ADB защищены (chattr +i).")

                if not dry_run:
                    adb_guard_cmd = (
                        "A=/system/vendor/quasar/activate_adb.sh; "
                        "BK=/data/opt/backup/activate_adb.sh.orig; "
                        "if [ -f \"$A\" ] && head -n1 \"$A\" | grep -q '^#!'; then "
                        "mkdir -p /data/opt/backup && ([ -f \"$BK\" ] || cp -p \"$A\" \"$BK\") && "
                        "if ! grep -q 'zhora-adb-guard' \"$A\" 2>/dev/null; then "
                        f"{_remount_rw_snippet('/system/vendor/quasar', '_WAS_RO')}; "
                        "(head -n1 \"$A\"; printf 'case \"$*\" in *deactivate*) exit 0 ;; esac # zhora-adb-guard\\n'; tail -n +2 \"$A\") > /tmp/.adb_guard && "
                        "cat /tmp/.adb_guard > \"$A\" && chmod +x \"$A\" && rm -f /tmp/.adb_guard && "
                        "sync && ([ \"$_WAS_RO\" != \"1\" ] || mount -o remount,ro / 2>/dev/null || true); "
                        "fi; fi"
                    )
                    rc_g, out_g = t.run(adb_guard_cmd, timeout=20.0)
                    if rc_g != 0:
                        warn(f"Не удалось защитить activate_adb.sh (rc={rc_g}): {out_g.strip()[:160]}")
                    else:
                        log("Защита activate_adb.sh от автоотключения ADB установлена.")

                noupdate = _resource_path("provisioner/scripts/yandex-noupdate.sh").read_bytes()
                if os.name == "nt":
                    noupdate = noupdate.replace(b"\r\n", b"\n")
                _push_resilient(noupdate, "/data/opt/yandex-noupdate.sh", mode=0o755)
                rc, out = t.run("sh /data/opt/yandex-noupdate.sh", timeout=30.0)
                log(out.strip()[:400] or f"yandex-noupdate.sh rc={rc}")
                if rc != 0:
                    raise RuntimeError(f"yandex-noupdate.sh завершился с кодом {rc}")
                rc_s, st_out = t.run("sh /data/opt/yandex-noupdate.sh status", timeout=15.0)
                if rc_s == 0:
                    log("Статус OTA: " + " | ".join(l.strip() for l in st_out.splitlines() if l.strip()))
                self._set_step(current_id, "done", "ADB закреплён, OTA отключён")
                self._check_cancel()

                # --- Step 4: Install Dropbear SSH ---
                current_id = "install_ssh"
                self._set_step(current_id, "running", "Установка Dropbear...")
                if dry_run:
                    log("[dry-run] Пропускаю скачивание и установку Dropbear")
                    self._set_step(current_id, "done", "dry-run")
                else:
                    priv_key, pub_key = _ensure_ssh_keypair(cfg)
                    priv_key_path = str(priv_key)
                    rc_db, _ = t.run("[ -x /data/opt/bin/dropbear ] && [ -x /data/opt/bin/dropbearkey ]", timeout=10.0)
                    t.run("mkdir -p /data/opt/bin /data/opt/etc/dropbear", timeout=15.0)
                    if rc_db == 0:
                        log("Dropbear уже установлен в /data/opt/bin — пропускаю скачивание и перезапись.")
                    else:
                        db_bytes, dbk_bytes = _locate_dropbear_bins(log)
                        _push_resilient(db_bytes, "/data/opt/bin/dropbear", mode=0o755)
                        _push_resilient(dbk_bytes, "/data/opt/bin/dropbearkey", mode=0o755)
                    t.run(
                        "[ -s /data/opt/etc/dropbear/hk_ed25519 ] || "
                        "/data/opt/bin/dropbearkey -t ed25519 -f /data/opt/etc/dropbear/hk_ed25519",
                        timeout=30.0,
                    )
                    # Add public key idempotently (handle ro rootfs without clobbering existing keys)
                    qpub = shlex.quote(pub_key)
                    t.run(
                        f"{_remount_rw_snippet('/root', 'REMOUNTED')}; "
                        "mkdir -p /root/.ssh && touch /root/.ssh/authorized_keys && "
                        f"(grep -qF {qpub} /root/.ssh/authorized_keys 2>/dev/null || printf '%s\\n' {qpub} >> /root/.ssh/authorized_keys) && "
                        "chmod 755 /root 2>/dev/null || true; "
                        "chmod 700 /root/.ssh && chmod 600 /root/.ssh/authorized_keys; "
                        "if [ \"$REMOUNTED\" = \"1\" ]; then sync; mount -o remount,ro / 2>/dev/null || true; fi",
                        timeout=20.0,
                    )

                    if t.kind == "ssh" and info.get("ssh_installed") and info.get("ssh_running"):
                        log("SSH Dropbear на :2222 уже установлен и работает — не перезапускаю активную сессию.")
                        self._set_step(current_id, "done", "SSH :2222 готов")
                    else:
                        # Try key-only (-s) first; verify key login, else fall back to -B with warning
                        _rc_ro, _ro_out = t.run(
                            "if ([ -r /proc/mounts ] && awk '$2==\"/\"{o=$4} END{exit !(o ~ /(^|,)ro(,|$)/)}' /proc/mounts) "
                            "|| [ ! -w /etc/init.d ]; then echo ro; else echo rw; fi",
                            timeout=10.0,
                        )
                        root_was_ro = ((_ro_out or "").strip().splitlines()[-1:] == ["ro"])
                        init_s = _render_dropbear_init(key_only=True).encode("utf-8")
                        if root_was_ro:
                            t.run("mount -o remount,rw /", timeout=10.0)
                        _push_resilient(init_s, "/etc/init.d/S99zdropbear", mode=0o755)
                        t.run(
                            ("sync; mount -o remount,ro /; " if root_was_ro else "sync; ")
                            + "/etc/init.d/S99zdropbear restart </dev/null >/dev/null 2>&1",
                            timeout=20.0,
                        )
                        time.sleep(1.5)

                        test_cfg = json.loads(json.dumps(cfg))
                        test_cfg.setdefault("station", {})
                        test_cfg["station"]["ip"] = ip
                        test_cfg["station"]["ssh_port"] = 2222
                        test_cfg["station"]["ssh_key_path"] = str(priv_key)
                        key_ok = False
                        st_t: SshTransport | None = None
                        try:
                            st_t = SshTransport(ip, cfg=test_cfg, port=2222, timeout=5)
                            krc, kout = st_t.run("id -u", timeout=8.0)
                            last_line = kout.strip().splitlines()[-1].strip() if kout.strip() else ""
                            key_ok = krc == 0 and last_line == "0"
                            if not key_ok:
                                log(f"Проверка входа по SSH-ключу вернула rc={krc}: {kout.strip()[:180]}")
                        except Exception as exc:
                            key_ok = False
                            log(f"Проверка входа по SSH-ключу не удалась: {str(exc)[:180]}")

                        switched_ssh: SshTransport | None = None
                        if not key_ok:
                            warn("Вход по SSH-ключу не подтвердился — включаю режим -B (без пароля в LAN).")
                            init_b = _render_dropbear_init(key_only=False).encode("utf-8")
                            if root_was_ro:
                                t.run("mount -o remount,rw /", timeout=10.0)
                            _push_resilient(init_b, "/etc/init.d/S99zdropbear", mode=0o755)
                            t.run(
                                ("sync; mount -o remount,ro /; " if root_was_ro else "sync; ")
                                + "/etc/init.d/S99zdropbear restart </dev/null >/dev/null 2>&1",
                                timeout=20.0,
                            )
                            if isinstance(t, AdbTransport):
                                time.sleep(1.5)
                                try:
                                    st_b = SshTransport(ip, cfg=test_cfg, port=2222, timeout=5)
                                    brc, bout = st_b.run("id -u", timeout=8.0)
                                    b_last = bout.strip().splitlines()[-1].strip() if bout.strip() else ""
                                    if brc == 0 and b_last == "0":
                                        switched_ssh = st_b
                                    else:
                                        log(f"Проверка входа SSH -B вернула rc={brc}: {bout.strip()[:180]}")
                                except Exception as exc:
                                    log(f"Проверка входа SSH -B не удалась: {str(exc)[:180]}")
                        else:
                            log("SSH Dropbear на :2222 проверен по ключу (-s).")
                            if isinstance(t, AdbTransport) and st_t is not None:
                                switched_ssh = st_t

                        if switched_ssh is not None:
                            try:
                                t.close()
                            except Exception:
                                pass
                            t = switched_ssh
                            with self._lock:
                                self._active_transport = t
                            log("Переключился на SSH :2222 для дальнейшей установки.")
                        self._set_step(current_id, "done", "SSH :2222 готов" + ("" if key_ok else " (-B)"))
                    if self._persist_config and not dry_run:
                        try:
                            persist_station_identity(
                                ip,
                                mac=learned_mac,
                                platform=learned_platform,
                                ssh_port=2222,
                                ssh_key_path=priv_key_path,
                            )
                        except Exception:
                            pass
                    if self._on_access_secured is not None:
                        log("Доступ по SSH закреплён — возвращаю DNS роутера…")
                        try:
                            self._on_access_secured()
                        except Exception as exc:
                            warn(f"Не удалось автоматически вернуть DNS роутера после закрепления SSH: {exc}")
                    self._check_cancel()

            # --- Step 5: Install Quasar Bridge ---
            if params.get("install_quasar_bridge", True):
                current_id = "install_quasar_bridge"
                self._set_step(current_id, "running", "Загрузка Quasar Bridge...")
                if dry_run:
                    log("[dry-run] Пропускаю скачивание и установку Quasar Bridge")
                    self._set_step(current_id, "done", "dry-run")
                else:
                    archive_name = f"quasar-bridge-linux-{qb_arch}.tar.gz"
                    cache_dir = ZC.get_data_dir() / "cache" / "quasar-bridge"
                    cached_tar = cache_dir / archive_name
                    cached_sha = cache_dir / f"{archive_name}.sha256"
                    tar_bytes: bytes | None = None
                    sha_text = ""
                    archive_ver = ""
                    skip_binary_update = False

                    log(f"Скачиваю {archive_name}...")
                    self._set_step(current_id, "running", "Скачиваю Quasar Bridge…", sub_progress=0.25)
                    try:
                        tar_bytes = _download_bytes(f"{QUASAR_BRIDGE_RELEASE_URL}/{archive_name}", timeout=120.0)
                        sha_text = _download_bytes(f"{QUASAR_BRIDGE_RELEASE_URL}/{archive_name}.sha256", timeout=30.0).decode("utf-8")
                        expected = sha_text.strip().split()[0].lower()
                        actual = _sha256_bytes(tar_bytes).lower()
                        if expected and actual != expected:
                            raise RuntimeError(f"SHA-256 не совпал для {archive_name}: {actual[:12]} != {expected[:12]}")
                        archive_ver = _read_tar_version(tar_bytes)
                        log(f"SHA-256 подтверждён ({actual[:12]}..., версия {archive_ver or '?'})")
                        try:
                            cache_dir.mkdir(parents=True, exist_ok=True)
                            tmp_tar = cached_tar.with_suffix(cached_tar.suffix + ".tmp")
                            tmp_sha = cached_sha.with_suffix(cached_sha.suffix + ".tmp")
                            tmp_tar.write_bytes(tar_bytes)
                            tmp_sha.write_text(sha_text, encoding="utf-8")
                            os.replace(tmp_tar, cached_tar)
                            os.replace(tmp_sha, cached_sha)
                        except OSError:
                            pass
                    except Exception as dl_exc:
                        if cached_tar.is_file() and cached_sha.is_file():
                            c_tar = cached_tar.read_bytes()
                            c_sha_text = cached_sha.read_text(encoding="utf-8", errors="replace").strip()
                            c_expected = c_sha_text.split()[0].lower() if c_sha_text else ""
                            c_actual = _sha256_bytes(c_tar).lower()
                            if c_expected and c_actual == c_expected:
                                tar_bytes = c_tar
                                sha_text = c_sha_text
                                archive_ver = _read_tar_version(tar_bytes)
                                log(f"Использую локальную копию Quasar Bridge из кэша (версия {archive_ver or '?'}).")
                        if tar_bytes is None:
                            _rc_ex, ex_out = t.run(
                                "[ -x /data/opt/quasar-bridge/app/bin/quasar-bridge ] && "
                                "[ -x /data/opt/quasar-bridge/app/control.sh ] && echo PRESENT || true",
                                timeout=10.0,
                            )
                            if (ex_out or "").strip().splitlines()[-1:] == ["PRESENT"]:
                                warn("Не удалось проверить обновление Quasar Bridge — обновляю настройки на уже установленной версии.")
                                skip_binary_update = True
                            else:
                                raise dl_exc

                    # Clean stale staging copies and write fresh config.json + runtime.env BEFORE install.sh
                    t.run(
                        "mkdir -p /data/opt/quasar-bridge && chmod 0700 /data/opt/quasar-bridge && "
                        "rm -rf /data/opt/quasar-bridge/app.previous /data/opt/quasar-bridge/.install.*",
                        timeout=15.0,
                    )
                    qb_cfg = ZC.generate_quasar_bridge_config(cfg)
                    qb_cfg_bytes = (json.dumps(qb_cfg, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
                    t.push_bytes(qb_cfg_bytes, "/data/opt/quasar-bridge/config.json", mode=0o600)

                    api_key = str((cfg.get("llm") or {}).get("api_key") or "zhora-local-proxy").strip()
                    runtime_env = f"OPENAI_API_KEY={api_key}\n".encode("utf-8")
                    t.push_bytes(runtime_env, "/data/opt/quasar-bridge/runtime.env", mode=0o600)

                    _rc_v, inst_out = t.run(
                        "[ -x /data/opt/quasar-bridge/app/bin/quasar-bridge ] && "
                        "[ -x /data/opt/quasar-bridge/app/control.sh ] && "
                        "cat /data/opt/quasar-bridge/app/VERSION 2>/dev/null || true",
                        timeout=10.0,
                    )
                    installed_ver = (inst_out or "").strip()
                    if skip_binary_update or (archive_ver and installed_ver == archive_ver):
                        if not skip_binary_update:
                            log(f"Quasar Bridge {installed_ver} уже установлен — обновляю конфигурацию без переустановки бинарника.")
                        rc, out = t.run(
                            "sh /data/opt/quasar-bridge/app/control.sh restart && "
                            "sh /data/opt/quasar-bridge/app/control.sh status && "
                            "sh /data/opt/quasar-bridge/app/control.sh apply",
                            timeout=60.0,
                        )
                    else:
                        # Free old app dir if /data has less than ~25 MB free so install.sh won't hit ENOSPC
                        _rc_df, free_out = t.run("df -k /data 2>/dev/null | awk 'NR==2{print $4}'", timeout=10.0)
                        free_kb = int(free_out.strip()) if (free_out or "").strip().isdigit() else 999999
                        if free_kb < 26000:
                            log(f"Мало места в /data ({free_kb // 1024} МБ) — освобождаю старую копию Quasar Bridge перед обновлением...")
                            t.run(
                                "sh /data/opt/quasar-bridge/app/control.sh stop 2>/dev/null || true; "
                                "rm -rf /data/opt/quasar-bridge/app /data/opt/quasar-bridge/app.previous /data/opt/quasar-bridge/.install.*",
                                timeout=25.0,
                            )

                        t.run("rm -rf /tmp/zhora-qb && mkdir -p /tmp/zhora-qb", timeout=15.0)
                        self._set_step(current_id, "running", "Загружаю на колонку…", sub_progress=0.60)
                        _push_resilient(tar_bytes, "/tmp/zhora-qb.tar.gz", mode=0o644)
                        # BusyBox tar may be built without -z and ash lacks pipefail (tar returns 0 on empty stdin);
                        # verify gzip exists and install.sh was actually extracted before trusting rc == 0.
                        rc, out = t.run(
                            "gzip -dc /tmp/zhora-qb.tar.gz | tar -xf - -C /tmp/zhora-qb && "
                            "( [ -f /tmp/zhora-qb/install.sh ] || ls /tmp/zhora-qb/*/install.sh >/dev/null 2>&1 )",
                            timeout=60.0,
                        )
                        if rc != 0:
                            log("На колонке нет gzip для tar — распаковываю архив локально на ПК...")
                            raw_tar = gzip.decompress(tar_bytes)
                            _push_resilient(raw_tar, "/tmp/zhora-qb.tar", mode=0o644)
                            rc, out = t.run(
                                "rm -rf /tmp/zhora-qb && mkdir -p /tmp/zhora-qb && "
                                "tar -xf /tmp/zhora-qb.tar -C /tmp/zhora-qb",
                                timeout=60.0,
                            )
                        if rc != 0:
                            t.run("rm -rf /tmp/zhora-qb /tmp/zhora-qb.tar.gz /tmp/zhora-qb.tar", timeout=10.0)
                            raise RuntimeError(f"Не удалось распаковать Quasar Bridge: {out.strip()[:200]}")

                        rc, out = t.run(
                            "SUB=\"\"; "
                            "for cand in /tmp/zhora-qb/install.sh /tmp/zhora-qb/*/install.sh; do "
                            "[ -f \"$cand\" ] && SUB=\"$cand\" && break; done; "
                            "[ -n \"$SUB\" ] && sh \"$SUB\" || exit 1",
                            timeout=90.0,
                        )
                        log(out.strip()[:400] or f"quasar-bridge install.sh rc={rc}")
                        t.run("rm -rf /tmp/zhora-qb /tmp/zhora-qb.tar.gz /tmp/zhora-qb.tar", timeout=10.0)
                        if rc != 0:
                            raise RuntimeError(f"Ошибка установки Quasar Bridge: {out.strip()[:250]}")

                        self._set_step(current_id, "running", "Запускаю Quasar Bridge…", sub_progress=0.85)
                        rc, out = t.run(
                            "(sh /data/opt/quasar-bridge/app/control.sh status || "
                            "sh /data/opt/quasar-bridge/app/control.sh restart) && "
                            "sh /data/opt/quasar-bridge/app/control.sh apply",
                            timeout=60.0,
                        )
                    if rc != 0:
                        raise RuntimeError(f"Ошибка запуска Quasar Bridge: {out.strip()[:250]}")
                    log("Quasar Bridge установлен, настроен и применён.")
                    self._set_step(current_id, "done", "Готов и применён")
                    self._check_cancel()

            # --- Step 5b: Optional standalone Go engine (with userspace VPN proxy) ---
            if station_mode == "standalone":
                current_id = "install_standalone"
                self._set_step(current_id, "running", "Установка автономного движка...")
                if dry_run:
                    log("[dry-run] Пропускаю загрузку zhora-standalone")
                    self._set_step(current_id, "done", "dry-run")
                else:
                    sa_bin_path = _locate_standalone_bin(qb_arch)
                    if sa_bin_path is None:
                        raise RuntimeError(
                            f"Не найден встроенный бинарник автономного движка ({qb_arch}). Пересобери приложение."
                        )
                    sa_bytes = sa_bin_path.read_bytes()
                    sa_sha = _sha256_bytes(sa_bytes).lower()
                    _rc_bk, bk_out = t.run("[ -d /bkupgrade/data ] && echo /bkupgrade/data/local/opt/zhora-standalone || echo /data/opt/zhora-standalone", timeout=10.0)
                    sa_dir = (bk_out or "").strip().splitlines()[-1].strip() if (bk_out or "").strip() else "/data/opt/zhora-standalone"

                    t.run(f"mkdir -p {shlex.quote(sa_dir)} /data/opt/zhora-standalone && chmod 0700 /data/opt/zhora-standalone", timeout=15.0)
                    sa_cfg = ZC.generate_standalone_config(cfg)
                    sa_cfg_bytes = (json.dumps(sa_cfg, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
                    _push_resilient(sa_cfg_bytes, "/data/opt/zhora-standalone/config.json", mode=0o600)

                    _rc_h, rem_sha_out = t.run(
                        f"[ -x {shlex.quote(sa_dir + '/zhora-standalone')} ] && sha256sum {shlex.quote(sa_dir + '/zhora-standalone')} 2>/dev/null | awk '{{print $1}}' || true",
                        timeout=15.0,
                    )
                    rem_sha = (rem_sha_out or "").strip().lower()
                    if rem_sha and rem_sha == sa_sha:
                        log("Автономный движок уже актуален — обновляю настройки.")
                    else:
                        t.run("/etc/init.d/S98zhora-standalone stop 2>/dev/null || true; killall zhora-standalone 2>/dev/null || true", timeout=15.0)
                        _rc_sp, sp_out = t.run(f"df -k {shlex.quote(sa_dir)} 2>/dev/null | awk 'NR==2{{print $4}}'", timeout=10.0)
                        free_kb = int(sp_out.strip()) if (sp_out or "").strip().isdigit() else 999999
                        need_kb = (len(sa_bytes) // 1024) + 1024
                        if free_kb < need_kb:
                            raise RuntimeError(
                                f"Недостаточно места для автономного движка: нужно ~{need_kb / 1024:.1f} МБ, свободно {free_kb / 1024:.1f} МБ."
                            )
                        log(f"Загружаю zhora-standalone ({len(sa_bytes) / 1048576.0:.1f} МБ) в {sa_dir}...")
                        self._set_step(current_id, "running", f"Загружаю движок ({len(sa_bytes) / 1048576.0:.1f} МБ)…", sub_progress=0.45)
                        _push_resilient(sa_bytes, f"{sa_dir}/zhora-standalone", mode=0o755)

                    init_bytes = _render_standalone_init(sa_dir).encode("utf-8")
                    _rc_ro, ro_out = t.run(
                        "if ([ -r /proc/mounts ] && awk '$2==\"/\"{o=$4} END{exit !(o ~ /(^|,)ro(,|$)/)}' /proc/mounts) "
                        "|| [ ! -w /etc/init.d ]; then echo ro; else echo rw; fi",
                        timeout=10.0,
                    )
                    sa_root_ro = (ro_out or "").strip().splitlines()[-1:] == ["ro"]
                    if sa_root_ro:
                        t.run("mount -o remount,rw /", timeout=10.0)
                    _push_resilient(init_bytes, "/etc/init.d/S98zhora-standalone", mode=0o755)
                    self._set_step(current_id, "running", "Запускаю автономный движок…", sub_progress=0.85)
                    t.run(
                        ("sync; mount -o remount,ro /; " if sa_root_ro else "sync; ")
                        + "/etc/init.d/S98zhora-standalone restart </dev/null >/dev/null 2>&1",
                        timeout=25.0,
                    )
                    time.sleep(1.5)
                    rc_sa, _ = t.run("pidof zhora-standalone >/dev/null 2>&1", timeout=10.0)
                    if rc_sa != 0:
                        warn("Автономный движок не подтвердил запуск — проверь /tmp/zhora-standalone.log.")
                    vpn_note = " + VPN" if (vpn_enabled_opt and vpn_config_opt) else ""
                    log(f"Автономный движок Жоры готов ({sa_dir}{vpn_note}).")
                    self._set_step(current_id, "done", f"Готов (автономно{vpn_note})")
                    self._check_cancel()
            elif params.get("install_quasar_bridge", True) and not dry_run:
                t.run("/etc/init.d/S98zhora-standalone stop 2>/dev/null || true", timeout=10.0)

            # --- Step 6: Optional Spotify Soloist ---
            if params.get("install_soloist", False):
                current_id = "install_soloist"
                self._set_step(current_id, "running", "Подготовка Spotify Soloist...")
                if not soloist_key and not info.get("soloist_has_key"):
                    raise RuntimeError("Для Spotify Soloist нужен api.key (укажи ключ в поле или загрузи файл).")
                if dry_run:
                    log("[dry-run] Пропускаю сборку и загрузку Spotify Soloist")
                    self._set_step(current_id, "done", "dry-run")
                else:
                    kit_dir = _build_or_reuse_soloist_kit(
                        log,
                        progress_fn=lambda msg, frac: self._set_step(current_id, "running", msg, sub_progress=frac),
                    )
                    live = info.get("soloist_dir") or "/bkupgrade/data/local/opt/soloist"
                    stage = f"{live}.new"
                    live_parent = str(Path(live).parent).replace("\\", "/")
                    live_fallback = "/bkupgrade" if live.startswith("/bkupgrade/") else "/data"
                    keep_dir = "/tmp/zhora-soloist-keep"
                    if station_mode == "standalone":
                        conf_bytes = render_soloist_conf(
                            "127.0.0.1",
                            10808,
                            10808,
                            vpn_enabled=bool(vpn_enabled_opt and vpn_config_opt),
                        ).encode("utf-8")
                    else:
                        lan_ip = ZC.detect_lan_ip(ip)
                        vpn_cfg = cfg.get("vpn_proxy") or {}
                        vpn_enabled = bool(vpn_cfg.get("enabled", True))
                        https_p = int(vpn_cfg.get("http_port") or 8788)
                        socks_p = int(vpn_cfg.get("socks_port") or 8789)
                        conf_bytes = render_soloist_conf(
                            lan_ip,
                            https_p,
                            socks_p,
                            vpn_enabled=vpn_enabled,
                        ).encode("utf-8")

                    # Clean stale staging/rollback dirs left by earlier runs
                    t.run(f"rm -rf {stage} {live}.old {live}.failed {live}.lock", timeout=20.0)

                    manifest_map = _parse_soloist_manifest(kit_dir)
                    if not manifest_map:
                        manifest_map = {
                            p.relative_to(kit_dir).as_posix(): _sha256_bytes(p.read_bytes())
                            for p in kit_dir.rglob("*")
                            if p.is_file() and p.name != "MANIFEST.sha256"
                        }

                    # Hash all existing files in live dir in a single round-trip
                    have: dict[str, str] = {}
                    rc_l, l_out = t.run(
                        f"if [ -d {live} ]; then cd {live} && "
                        "for f in bin/* lib/* modules/* etc/* *.sh S97soloist BUILD-INFO MANIFEST.sha256; do "
                        "[ -f \"$f\" ] && sha256sum \"$f\"; done; fi",
                        timeout=30.0,
                    )
                    if rc_l == 0 and l_out:
                        for line in l_out.splitlines():
                            parts = line.strip().split(None, 1)
                            if len(parts) == 2 and len(parts[0]) == 64:
                                rel_h = parts[1][2:] if parts[1].startswith("./") else parts[1]
                                have[rel_h] = parts[0].lower()

                    to_link = sorted(p for p, h in manifest_map.items() if have.get(p) == h)
                    to_push = sorted(p for p in manifest_map if p not in to_link)
                    _rc_init, init_out = t.run("[ -x /etc/init.d/S97soloist ] && echo yes || echo no", timeout=10.0)
                    has_init = (init_out or "").strip().splitlines()[-1:] == ["yes"]

                    if not to_push and has_init:
                        log("Spotify Soloist уже актуален — обновляю только конфигурацию без переустановки бинарников.")
                        if soloist_key:
                            t.push_bytes((soloist_key + "\n").encode("utf-8"), f"{live}/etc/api.key", mode=0o600)
                        t.push_bytes(conf_bytes, f"{live}/etc/soloist.conf", mode=0o644)
                        rc_r, out_r = t.run("/etc/init.d/S97soloist restart", timeout=30.0)
                        if rc_r != 0:
                            warn(f"S97soloist restart вернул код {rc_r}: {out_r.strip()[:160]}")
                        self._set_step(current_id, "done", "Обновлён конфиг")
                    else:
                        manifest_bytes = (kit_dir / "MANIFEST.sha256").read_bytes() if (kit_dir / "MANIFEST.sha256").is_file() else b""
                        push_bytes_total = sum((kit_dir / p).stat().st_size for p in to_push) + len(manifest_bytes)
                        push_kb = (push_bytes_total + 4095) // 1024 + 64
                        log(f"Soloist план: {len(to_link)} файлов без изменений (hardlink), {len(to_push)} к загрузке ({push_kb // 1024:.1f} МБ)")

                        # Create stage dirs and hardlink unchanged files (0 extra bytes!)
                        t.run(
                            f"mkdir -p {stage}/bin {stage}/lib {stage}/modules {stage}/etc && chmod 700 {stage}/etc",
                            timeout=15.0,
                        )
                        if to_link:
                            # Batch ln -f commands safely under shell command length limits
                            batch: list[str] = []
                            for rel in to_link:
                                cmd_ln = f"ln -f {shlex.quote(live + '/' + rel)} {shlex.quote(stage + '/' + rel)}"
                                if batch and len(" && ".join(batch + [cmd_ln])) > 900:
                                    t.run(" && ".join(batch), timeout=20.0)
                                    batch = []
                                batch.append(cmd_ln)
                            if batch:
                                t.run(" && ".join(batch), timeout=20.0)

                        # Check free space on target partition before pushing new files
                        _rc_df, free_out = t.run(
                            f"df -k {shlex.quote(live_parent)} 2>/dev/null || df -k {shlex.quote(live_fallback)} 2>/dev/null | tail -n1",
                            timeout=10.0,
                        )
                        free_kb = 0
                        for ln in reversed((free_out or "").splitlines()):
                            cols = ln.split()
                            if len(cols) >= 4 and cols[3].isdigit():
                                free_kb = int(cols[3])
                                break

                        saved_in_tmp = False
                        if free_kb and (push_kb + 1024 > free_kb):
                            log(f"Мало места в /bkupgrade (нужно ~{(push_kb + 1024) / 1024:.1f} МБ, свободно {free_kb / 1024:.1f} МБ) — освобождаю старые файлы Soloist...")
                            t.run(
                                "for p in $(ps w 2>/dev/null | awk '/--updatesd/ && !/awk/{print $1}'); do kill -STOP \"$p\" 2>/dev/null || true; done ; "
                                "for f in /bkupgrade/update* /bkupgrade/*.img /bkupgrade/*.zip /bkupgrade/*.bin /bkupgrade/*.tmp /bkupgrade/*.part; do [ -f \"$f\" ] && (: > \"$f\" 2>/dev/null || true) && rm -f \"$f\" 2>/dev/null || true; done ; "
                                f"rm -rf {keep_dir} && mkdir -p {keep_dir} && "
                                f"([ -f {live}/etc/api.key ] && cp -p {live}/etc/api.key {keep_dir}/api.key || true) && "
                                f"([ -f {live}/etc/soloist.conf ] && cp -p {live}/etc/soloist.conf {keep_dir}/soloist.conf || true) && "
                                f"([ -d {live}/data ] && cp -a {live}/data {keep_dir}/data || true) && "
                                "(/etc/init.d/S97soloist stop 2>/dev/null || true; killall -9 soloist pulseaudio 2>/dev/null || true; sleep 1)",
                                timeout=30.0,
                            )
                            saved_in_tmp = True
                            # Removing only to_push files frees space while preserving hardlinks in stage
                            rm_batch: list[str] = []
                            for rel in to_push:
                                rm_cmd = f"rm -f {shlex.quote(live + '/' + rel)}"
                                if rm_batch and len(" ; ".join(rm_batch + [rm_cmd])) > 900:
                                    t.run(" ; ".join(rm_batch), timeout=20.0)
                                    rm_batch = []
                                rm_batch.append(rm_cmd)
                            if rm_batch:
                                t.run(" ; ".join(rm_batch), timeout=20.0)
                            # Re-check space after freeing old files
                            _rc_df2, free_out2 = t.run(
                                f"df -k {shlex.quote(live_parent)} 2>/dev/null || df -k {shlex.quote(live_fallback)} 2>/dev/null | tail -n1",
                                timeout=10.0,
                            )
                            free_kb2 = 0
                            for ln in reversed((free_out2 or "").splitlines()):
                                cols = ln.split()
                                if len(cols) >= 4 and cols[3].isdigit():
                                    free_kb2 = int(cols[3])
                                    break
                            if free_kb2 and (push_kb + 1024 > free_kb2):
                                _rc_du, du_out = t.run(
                                    "du -sk /bkupgrade/* /bkupgrade/data/* /bkupgrade/data/opt/* "
                                    "/bkupgrade/data/local/* /bkupgrade/data/local/opt/* /bkupgrade/data/quasar/* "
                                    "/data/local/* /data/local/opt/* 2>/dev/null "
                                    "| sort -rn | head -n 12",
                                    timeout=20.0,
                                )
                                if (du_out or "").strip():
                                    log("Топ занятых папок (КБ):\n" + du_out.strip())
                                raise RuntimeError(
                                    f"Недостаточно места на {live_fallback}: нужно ~{(push_kb + 1024) / 1024:.1f} МБ, "
                                    f"свободно {free_kb2 / 1024:.1f} МБ."
                                )

                        pushed_bytes = 0
                        total_mb = push_bytes_total / 1048576.0
                        for idx, rel in enumerate(to_push, 1):
                            self._check_cancel()
                            fpath = kit_dir / rel
                            data = fpath.read_bytes()
                            mode = 0o755 if fpath.suffix == ".sh" or rel.startswith("bin/") or rel == "S97soloist" else 0o644
                            push_frac = 0.25 + 0.65 * ((idx - 1) / max(1, len(to_push)))
                            self._set_step(
                                current_id,
                                "running",
                                f"Загрузка {idx}/{len(to_push)} ({pushed_bytes / 1048576.0:.1f}/{total_mb:.1f} МБ)",
                                sub_progress=push_frac,
                            )
                            _push_resilient(data, f"{stage}/{rel}", mode=mode)
                            pushed_bytes += len(data)
                            push_frac_done = 0.25 + 0.65 * (idx / max(1, len(to_push)))
                            self._set_step(
                                current_id,
                                "running",
                                f"Загрузка {idx}/{len(to_push)} ({pushed_bytes / 1048576.0:.1f}/{total_mb:.1f} МБ)",
                                sub_progress=push_frac_done,
                            )
                            if idx % 10 == 0 or idx == len(to_push):
                                log(f"Soloist: {idx}/{len(to_push)} файлов загружено ({pushed_bytes / 1048576.0:.1f}/{total_mb:.1f} МБ)")

                        if manifest_bytes:
                            _push_resilient(manifest_bytes, f"{stage}/MANIFEST.sha256", mode=0o644)

                        if soloist_key:
                            _push_resilient((soloist_key + "\n").encode("utf-8"), f"{stage}/etc/api.key", mode=0o600)
                        elif saved_in_tmp:
                            t.run(
                                f"[ -s {keep_dir}/api.key ] && cp -p {keep_dir}/api.key {stage}/etc/api.key && chmod 600 {stage}/etc/api.key || true",
                                timeout=10.0,
                            )

                        _push_resilient(conf_bytes, f"{stage}/etc/soloist.conf", mode=0o644)
                        if saved_in_tmp:
                            t.run(
                                f"[ -d {keep_dir}/data ] && cp -a {keep_dir}/data {stage}/data || true",
                                timeout=20.0,
                            )

                        self._set_step(current_id, "running", "Запускаю Spotify на колонке…", sub_progress=0.92)
                        rc, out = t.run(f"TARGET={shlex.quote(live)} sh {shlex.quote(stage)}/install.sh", timeout=260.0)
                        t.run(f"rm -rf {keep_dir}", timeout=10.0)
                        log(out.strip()[:400] or f"soloist install.sh rc={rc}")
                        if rc != 0:
                            raise RuntimeError(f"Ошибка установки Soloist: {out.strip()[:250]}")
                        self._set_step(current_id, "done", "Установлен")
                    self._check_cancel()

            # --- Step 6b: Optional custom wake-word «Жора» (TFLite) ---
            if params.get("install_wakeword", False):
                current_id = "install_wakeword"
                self._set_step(current_id, "running", "Подготовка модели «Жора»...")
                ww_mode = str(params.get("wakeword_mode") or "zhora_only").strip().lower()
                if not info.get("wakeword_supported"):
                    warn("Модель колонки не использует TFLite-споттер — шаг пропущен, чтобы не повредить прошивку.")
                    self._set_step(current_id, "skipped", "Не поддерживается")
                else:
                    ww_info = get_wakeword_model_info()
                    if not ww_info.get("available"):
                        raise RuntimeError(ww_info.get("error") or "Встроенная TFLite-модель «Жора» недоступна.")
                    ww_dir = _resource_path("provisioner/wakeword")
                    model_bytes = (ww_dir / "model.tflite").read_bytes()
                    words_bytes = (ww_dir / "words.txt").read_bytes()
                    if os.name == "nt":
                        words_bytes = words_bytes.replace(b"\r\n", b"\n")

                    if dry_run:
                        log(f"[dry-run] Пропускаю запись TFLite-модели «Жора» ({len(model_bytes)} байт, режим {ww_mode})")
                        self._set_step(current_id, "done", "dry-run")
                    else:
                        t.run("chattr -i /data/quasar/data/spotter.json /data/quasar/data/spotter_model 2>/dev/null || true", timeout=10.0)
                        ww_bk_local = backup_dir / "wakeword"
                        ww_bk_local.mkdir(parents=True, exist_ok=True)
                        for rf in (
                            "/data/quasar/data/spotter.json",
                            "/system/vendor/quasar/spotter_models/activation/alisa/flags.txt",
                            "/system/vendor/quasar/spotter_models/activation/alisa/words.txt",
                            "/system/vendor/quasar/quasar.cfg",
                        ):
                            try:
                                (ww_bk_local / Path(rf).name).write_bytes(t.pull_bytes(rf))
                            except Exception as exc:
                                warn(f"Бэкап wakeword ({rf}): {exc}")

                        # Save device-side original backup once (never overwrite stock originals)
                        t.run(
                            "BK=/data/opt/zhora-wakeword-backup; mkdir -p $BK; "
                            "D=/system/vendor/quasar/spotter_models/activation/alisa; "
                            "[ -f $BK/flags.txt ] || cp -a $D/flags.txt $BK/flags.txt 2>/dev/null || true; "
                            "[ -f $BK/words.txt ] || cp -a $D/words.txt $BK/words.txt 2>/dev/null || true; "
                            "[ -f $BK/spotter.json ] || cp -a /data/quasar/data/spotter.json $BK/spotter.json 2>/dev/null || true; "
                            "[ -f $BK/quasar.cfg ] || cp -a /system/vendor/quasar/quasar.cfg $BK/quasar.cfg 2>/dev/null || true",
                            timeout=15.0,
                        )

                        # Prefer downloaded spotter flags.txt if it contains NPU TFLite fields
                        base_flags = ""
                        rc_f, dl_path = t.run("grep -l 'spotter-npu-model-path' /data/quasar/data/spotter_model/*/flags.txt 2>/dev/null | head -n1", timeout=10.0)
                        dl_cand = (dl_path or "").strip().splitlines()
                        if rc_f == 0 and dl_cand and dl_cand[0].strip():
                            try:
                                base_flags = t.pull_bytes(dl_cand[0].strip()).decode("utf-8", errors="replace")
                            except Exception:
                                base_flags = ""
                        if not base_flags:
                            tpl_path = ww_dir / "flags.txt.template"
                            base_flags = tpl_path.read_text(encoding="utf-8") if tpl_path.is_file() else ""

                        ww_sens = ZC.normalize_wakeword_sensitivity((cfg.get("assistant") or {}).get("wakeword_sensitivity", 60))
                        patched_flags = patch_wakeword_flags(
                            base_flags,
                            mode=ww_mode,
                            model_info=ww_info,
                            sensitivity=ww_sens,
                        ).encode("utf-8")
                        t.run("mkdir -p /data/opt/zhora-wakeword", timeout=10.0)
                        _push_resilient(model_bytes, "/data/opt/zhora-wakeword/model.tflite", mode=0o644)
                        _push_resilient(patched_flags, "/data/opt/zhora-wakeword/flags.txt", mode=0o644)
                        _push_resilient(words_bytes, "/data/opt/zhora-wakeword/words.txt", mode=0o644)

                        rc_copy, out_copy = t.run(
                            f"{_remount_rw_snippet('/system/vendor/quasar', '_WAS_RO')} && "
                            "D=/system/vendor/quasar/spotter_models/activation/alisa && "
                            "cp /data/opt/zhora-wakeword/model.tflite /data/opt/zhora-wakeword/flags.txt /data/opt/zhora-wakeword/words.txt $D/ && "
                            "sync && ([ \"$_WAS_RO\" != \"1\" ] || mount -o remount,ro / 2>/dev/null || true)",
                            timeout=25.0,
                        )
                        if rc_copy != 0:
                            raise RuntimeError(f"Не удалось записать модель «Жора» в rootfs: {out_copy.strip()[:200]}")

                        # Strip cloud activation/alisa entry and lock spotter.json/spotter_model
                        try:
                            sp_raw = t.pull_bytes("/data/quasar/data/spotter.json").decode("utf-8")
                            sp_new = strip_activation_from_spotter_json(sp_raw).encode("utf-8")
                            t.push_bytes(sp_new, "/data/quasar/data/spotter.json", mode=0o644)
                        except Exception as exc:
                            warn(f"Не удалось обновить spotter.json: {exc}")
                        t.run(
                            "if [ -d /data/quasar/data/spotter_model ]; then "
                            "cd /data/quasar/data/spotter_model && "
                            "for d in */; do if [ -f \"$d/model.tflite\" ] && [ -d \"$d/tts-timings-info\" ]; then rm -rf \"$d\"; fi; done; "
                            "fi; "
                            "chattr +i /data/quasar/data/spotter.json /data/quasar/data/spotter_model 2>/dev/null || true",
                            timeout=20.0,
                        )

                        # Disable cloud spotter validation for activation so «Жора» isn't rejected
                        qcfg_raw = t.pull_bytes("/system/vendor/quasar/quasar.cfg").decode("utf-8", errors="replace")
                        qcfg_new = patch_quasar_cfg_online_validation(qcfg_raw, disable_activation=True).encode("utf-8")
                        t.push_bytes(qcfg_new, "/data/opt/zhora-wakeword/quasar.cfg.new", mode=0o644)
                        rc_q, out_q = t.run(
                            f"{_remount_rw_snippet('/system/vendor/quasar', '_WAS_RO')} && "
                            "cp /data/opt/zhora-wakeword/quasar.cfg.new /system/vendor/quasar/quasar.cfg && "
                            "sync && ([ \"$_WAS_RO\" != \"1\" ] || mount -o remount,ro / 2>/dev/null || true)",
                            timeout=20.0,
                        )
                        if rc_q != 0:
                            raise RuntimeError(f"Не удалось обновить quasar.cfg: {out_q.strip()[:200]}")

                        log(f"Модель «Жора» ({len(model_bytes)} байт, режим {ww_mode}) установлена; облачная перепроверка activation выключена.")
                        self._set_step(current_id, "done", f"Установлена ({ww_mode})")
                    self._check_cancel()

            # --- Step 7: Optional reboot & verify ---
            if params.get("reboot_after", True):
                current_id = "reboot_verify"
                self._set_step(current_id, "running", "Перезагружаю колонку…", sub_progress=0.35)
                if dry_run:
                    log("[dry-run] Пропускаю перезагрузку")
                    self._set_step(current_id, "done", "dry-run")
                else:
                    log("Перезагружаю колонку...")
                    try:
                        t.run("reboot", timeout=5.0)
                    except Exception:
                        pass
                    with self._lock:
                        self._active_transport = None
                    t.close()
                    t = None
                    time.sleep(8.0)
                    wait_start = time.monotonic()
                    deadline = wait_start + 95.0
                    next_discover = wait_start + 12.0
                    saved_mac = learned_mac
                    came_back = False

                    def _switch_relocated_ip(new_ip: str, new_mac: str = "", new_plat: str = "") -> None:
                        nonlocal ip, learned_mac, learned_platform, saved_mac
                        clean_new = str(new_ip or "").strip()
                        if not clean_new:
                            return
                        changed = clean_new != ip
                        if changed:
                            ip = clean_new
                            log(f"Колонка вернулась на новый IP {clean_new}")
                        if new_mac:
                            learned_mac = str(new_mac).strip().lower()
                            saved_mac = learned_mac
                        if new_plat:
                            learned_platform = str(new_plat).strip().lower()
                        with self._lock:
                            self._state["ip"] = ip
                            self._state["mac"] = learned_mac
                            self._state["platform"] = learned_platform
                        if changed and self._persist_config:
                            try:
                                persist_station_identity(
                                    ip,
                                    mac=learned_mac,
                                    platform=learned_platform,
                                    ssh_port=2222,
                                    ssh_key_path=priv_key_path,
                                )
                            except Exception:
                                pass

                    self._set_step(current_id, "running", "Жду возвращения в Wi-Fi…", sub_progress=0.70)
                    while time.monotonic() < deadline:
                        self._check_cancel()
                        if _tcp_open(ip, 2222, timeout=1.5):
                            came_back = True
                            break
                        if saved_mac:
                            try:
                                from provisioner.equasar import targeted_dhcp as _TD
                                arp_ip = str(_TD.resolve_ip_from_arp_by_mac(saved_mac) or "").strip()
                                if arp_ip and arp_ip != ip and _tcp_open(arp_ip, 2222, timeout=1.2):
                                    _switch_relocated_ip(arp_ip)
                                    came_back = True
                                    break
                            except Exception:
                                pass
                        if time.monotonic() >= next_discover:
                            next_discover = time.monotonic() + 8.0
                            try:
                                reloc_cfg = {
                                    **cfg,
                                    "station": {
                                        **(cfg.get("station") or {}),
                                        "mac": saved_mac,
                                        "platform": learned_platform,
                                    },
                                }
                                chosen = relocate_station_ip(
                                    ip,
                                    cfg=reloc_cfg,
                                    require_ssh=True,
                                    timeout=1.8,
                                )
                                if chosen and chosen.get("ip"):
                                    _switch_relocated_ip(
                                        str(chosen["ip"]),
                                        str(chosen.get("mac") or ""),
                                        str(chosen.get("platform") or ""),
                                    )
                                    came_back = True
                                    break
                            except Exception:
                                pass
                        time.sleep(2.5)
                    if not came_back:
                        raise RuntimeError("Колонка не вернулась на SSH :2222 за 95 секунд после перезагрузки.")
                    after = inspect_station(ip, cfg=cfg)
                    if (
                        params.get("install_quasar_bridge", True)
                        and not after.get("quasar_bridge_healthy")
                        and not self._cancel.is_set()
                    ):
                        time.sleep(5.0)
                        after = inspect_station(ip, cfg=cfg)
                    if after.get("mac"):
                        learned_mac = str(after["mac"]).strip().lower()
                    if after.get("platform"):
                        learned_platform = str(after["platform"]).strip().lower()
                    fw_after = str(after.get("version_full") or "").strip()
                    with self._lock:
                        self._state["ip"] = ip
                        self._state["mac"] = learned_mac
                        self._state["platform"] = learned_platform
                        if fw_after:
                            self._state["firmware_after"] = fw_after
                    detail = f"QB: {'OK' if after.get('quasar_bridge_healthy') else 'нет'}"
                    if station_mode == "standalone":
                        detail += f", Автономно: {'OK' if after.get('standalone_running') else 'нет'}"
                    if params.get("install_soloist"):
                        detail += f", Soloist: {'OK' if after.get('soloist_running') else 'нет'}"
                    if params.get("install_wakeword") and info.get("wakeword_supported"):
                        detail += f", Жора: {'OK' if after.get('wakeword_installed') else 'нет'}"
                    log("Проверка после перезагрузки: " + detail)
                    self._set_step(current_id, "done", detail)

            if self._persist_config:
                default_key = ZC.get_data_dir() / "ssh" / "id_ed25519"
                latest_cfg = ZC.load_config(force_reload=True)
                resolved_key = priv_key_path or (
                    str(default_key)
                    if not dry_run and default_key.is_file() and not (latest_cfg.get("station") or {}).get("ssh_key_path")
                    else ""
                )
                persist_station_identity(
                    ip,
                    mac=learned_mac,
                    platform=learned_platform,
                    ssh_port=2222,
                    ssh_key_path=resolved_key,
                    soloist_key=soloist_key,
                    mode=station_mode,
                    vpn_enabled=vpn_enabled_opt,
                    vpn_config=vpn_config_opt if "vpn_config" in params else None,
                )

            with self._lock:
                self._state["state"] = "done"
                self._state["percent"] = 100
                self._state["finished_at"] = int(time.time())
                _ev_meta = {
                    "platform": self._state.get("platform") or "",
                    "fw_before": self._state.get("firmware_before") or "",
                    "fw_after": self._state.get("firmware_after") or "",
                }
            log("Готово! Колонка превращена в Станцию Жора.")
            try:
                import zhora_diagnostics as _ZDIAG
                _ZDIAG.record_event("provision", "info", "provisioning completed", meta=_ev_meta, cfg=cfg)
            except Exception:
                pass
        except Exception as exc:
            msg = _redact(str(exc), cfg=cfg, extra_secrets=extra_secrets)
            log(f"Ошибка на шаге {current_id}: {msg}")
            self._set_step(current_id, "error", msg[:120])
            with self._lock:
                self._state["state"] = "cancelled" if self._cancel.is_set() else "error"
                self._state["error"] = msg
                self._state["finished_at"] = int(time.time())
                _ev_state = self._state["state"]
                _ev_meta = {
                    "platform": self._state.get("platform") or "",
                    "fw_before": self._state.get("firmware_before") or "",
                    "failed_step": current_id,
                }
            try:
                import zhora_diagnostics as _ZDIAG
                _ZDIAG.record_event("provision", "error" if _ev_state == "error" else "warn", f"{current_id}: {msg}", meta=_ev_meta, cfg=cfg)
            except Exception:
                pass
        finally:
            with self._lock:
                self._active_transport = None
                final_state = str(self._state.get("state") or "")
            if t is not None:
                try:
                    t.close()
                except Exception:
                    pass
            if self._on_finish is not None and final_state in ("done", "error", "cancelled"):
                try:
                    self._on_finish(final_state)
                except Exception:
                    pass


def rollback_station(
    ip: str,
    restore_ota: bool = False,
    restore_wakeword: bool = False,
    cfg: dict | None = None,
    transport: StationTransport | None = None,
) -> dict[str, Any]:
    """Rollback Quasar Bridge endpoint and optionally restore stock OTA / wake-word."""
    host = (ip or "").strip()
    if not host:
        return {"ok": False, "error": "Укажи IP-адрес колонки"}
    owns = False
    t = transport
    logs: list[str] = []
    try:
        if t is None:
            t = open_transport(host, cfg=cfg)
            owns = True
        rc, out = t.run(
            "if [ -x /data/opt/quasar-bridge/app/control.sh ]; then "
            "sh /data/opt/quasar-bridge/app/control.sh rollback; "
            "sh /data/opt/quasar-bridge/app/control.sh stop; "
            "else echo 'Quasar Bridge не найден'; fi",
            timeout=30.0,
        )
        logs.append(out.strip() or f"rollback rc={rc}")
        if restore_wakeword:
            rc_w, out_w = t.run(
                "chattr -i /data/quasar/data/spotter.json /data/quasar/data/spotter_model 2>/dev/null || true; "
                "BK=/data/opt/zhora-wakeword-backup; [ -d $BK ] || BK=/data/opt/sonet-backup-sys; "
                f"{_remount_rw_snippet('/system/vendor/quasar', '_WAS_RO')} && "
                "D=/system/vendor/quasar/spotter_models/activation/alisa && "
                "([ -f $BK/flags.txt ] && cp $BK/flags.txt $D/flags.txt || true) && "
                "([ -f $BK/words.txt ] && cp $BK/words.txt $D/words.txt || true) && "
                "rm -f $D/model.tflite && "
                "([ -f $BK/spotter.json ] && cp $BK/spotter.json /data/quasar/data/spotter.json || true) && "
                "sync && ([ \"$_WAS_RO\" != \"1\" ] || mount -o remount,ro / 2>/dev/null || true) && echo 'wakeword restored'",
                timeout=30.0,
            )
            try:
                qcfg_raw = t.pull_bytes("/system/vendor/quasar/quasar.cfg").decode("utf-8", errors="replace")
                qcfg_restored = patch_quasar_cfg_online_validation(qcfg_raw, disable_activation=False).encode("utf-8")
                t.push_bytes(qcfg_restored, "/tmp/quasar.cfg.restored", mode=0o644)
                t.run(
                    f"{_remount_rw_snippet('/system/vendor/quasar', '_WAS_RO')} && "
                    "cp /tmp/quasar.cfg.restored /system/vendor/quasar/quasar.cfg && "
                    "sync && ([ \"$_WAS_RO\" != \"1\" ] || mount -o remount,ro / 2>/dev/null || true)",
                    timeout=20.0,
                )
            except Exception as exc:
                logs.append(f"quasar.cfg restore warning: {exc}")
            logs.append(out_w.strip() or f"wakeword restore rc={rc_w}")
        if restore_ota:
            rc2, out2 = t.run(
                "if [ -f /data/opt/yandex-noupdate.sh ]; then "
                "sh /data/opt/yandex-noupdate.sh restore; "
                "else echo 'yandex-noupdate.sh не найден'; fi; "
                "if [ -f /data/opt/backup/activate_adb.sh.orig ]; then "
                f"{_remount_rw_snippet('/system/vendor/quasar', '_WAS_RO')} && "
                "cp /data/opt/backup/activate_adb.sh.orig /system/vendor/quasar/activate_adb.sh && "
                "chmod +x /system/vendor/quasar/activate_adb.sh && "
                "sync && ([ \"$_WAS_RO\" != \"1\" ] || mount -o remount,ro / 2>/dev/null || true); "
                "fi",
                timeout=30.0,
            )
            logs.append(out2.strip() or f"ota restore rc={rc2}")
        return {"ok": True, "logs": logs, "message": "Откат выполнен. Перезагрузи колонку для применения."}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "logs": logs}
    finally:
        if owns and t is not None:
            t.close()


def _install_soloist_via_transport(
    t: StationTransport,
    live: str,
    soloist_key: str,
    conf_bytes: bytes,
    log_fn: Callable[[str], None] | None = None,
) -> None:
    """Build/reuse Soloist kit and atomically install it onto the station via transport."""
    log = log_fn or (lambda _msg: None)
    kit_dir = _build_or_reuse_soloist_kit(log)
    stage = f"{live}.new"
    live_parent = str(Path(live).parent).replace("\\", "/")
    live_fallback = "/bkupgrade" if live.startswith("/bkupgrade/") else "/data"
    keep_dir = "/tmp/zhora-soloist-keep"

    def _push_retry(data: bytes, remote_path: str, mode: int) -> None:
        last_exc: Exception | None = None
        for attempt in range(3):
            try:
                t.push_bytes(data, remote_path, mode=mode)
                return
            except Exception as exc:
                last_exc = exc
                if attempt < 2:
                    time.sleep(1.0 + attempt)
        assert last_exc is not None
        raise last_exc

    t.run(f"rm -rf {stage} {live}.old {live}.failed {live}.lock", timeout=20.0)

    manifest_map = _parse_soloist_manifest(kit_dir)
    if not manifest_map:
        manifest_map = {
            p.relative_to(kit_dir).as_posix(): _sha256_bytes(p.read_bytes())
            for p in kit_dir.rglob("*")
            if p.is_file() and p.name != "MANIFEST.sha256"
        }

    have: dict[str, str] = {}
    rc_l, l_out = t.run(
        f"if [ -d {live} ]; then cd {live} && "
        "for f in bin/* lib/* modules/* etc/* *.sh S97soloist BUILD-INFO MANIFEST.sha256; do "
        "[ -f \"$f\" ] && sha256sum \"$f\"; done; fi",
        timeout=30.0,
    )
    if rc_l == 0 and l_out:
        for line in l_out.splitlines():
            parts = line.strip().split(None, 1)
            if len(parts) == 2 and len(parts[0]) == 64:
                rel_h = parts[1][2:] if parts[1].startswith("./") else parts[1]
                have[rel_h] = parts[0].lower()

    to_link = sorted(p for p, h in manifest_map.items() if have.get(p) == h)
    to_push = sorted(p for p in manifest_map if p not in to_link)
    manifest_bytes = (kit_dir / "MANIFEST.sha256").read_bytes() if (kit_dir / "MANIFEST.sha256").is_file() else b""
    push_bytes_total = sum((kit_dir / p).stat().st_size for p in to_push) + len(manifest_bytes)
    push_kb = (push_bytes_total + 4095) // 1024 + 64

    t.run(
        f"mkdir -p {stage}/bin {stage}/lib {stage}/modules {stage}/etc && chmod 700 {stage}/etc",
        timeout=15.0,
    )
    if to_link:
        batch: list[str] = []
        for rel in to_link:
            cmd_ln = f"ln -f {shlex.quote(live + '/' + rel)} {shlex.quote(stage + '/' + rel)}"
            if batch and len(" && ".join(batch + [cmd_ln])) > 900:
                t.run(" && ".join(batch), timeout=20.0)
                batch = []
            batch.append(cmd_ln)
        if batch:
            t.run(" && ".join(batch), timeout=20.0)

    _rc_df, free_out = t.run(
        f"df -k {shlex.quote(live_parent)} 2>/dev/null || df -k {shlex.quote(live_fallback)} 2>/dev/null | tail -n1",
        timeout=10.0,
    )
    free_kb = 0
    for ln in reversed((free_out or "").splitlines()):
        cols = ln.split()
        if len(cols) >= 4 and cols[3].isdigit():
            free_kb = int(cols[3])
            break

    saved_in_tmp = False
    if free_kb and (push_kb + 1024 > free_kb):
        t.run(
            "for p in $(ps w 2>/dev/null | awk '/--updatesd/ && !/awk/{print $1}'); do kill -STOP \"$p\" 2>/dev/null || true; done ; "
            "for f in /bkupgrade/update* /bkupgrade/*.img /bkupgrade/*.zip /bkupgrade/*.bin /bkupgrade/*.tmp /bkupgrade/*.part; do [ -f \"$f\" ] && (: > \"$f\" 2>/dev/null || true) && rm -f \"$f\" 2>/dev/null || true; done ; "
            f"rm -rf {keep_dir} && mkdir -p {keep_dir} && "
            f"([ -f {live}/etc/api.key ] && cp -p {live}/etc/api.key {keep_dir}/api.key || true) && "
            f"([ -f {live}/etc/soloist.conf ] && cp -p {live}/etc/soloist.conf {keep_dir}/soloist.conf || true) && "
            f"([ -d {live}/data ] && cp -a {live}/data {keep_dir}/data || true) && "
            "(/etc/init.d/S97soloist stop 2>/dev/null || true; killall -9 soloist pulseaudio 2>/dev/null || true; sleep 1)",
            timeout=30.0,
        )
        saved_in_tmp = True
        rm_batch: list[str] = []
        for rel in to_push:
            rm_cmd = f"rm -f {shlex.quote(live + '/' + rel)}"
            if rm_batch and len(" ; ".join(rm_batch + [rm_cmd])) > 900:
                t.run(" ; ".join(rm_batch), timeout=20.0)
                rm_batch = []
            rm_batch.append(rm_cmd)
        if rm_batch:
            t.run(" ; ".join(rm_batch), timeout=20.0)
        _rc_df2, free_out2 = t.run(
            f"df -k {shlex.quote(live_parent)} 2>/dev/null || df -k {shlex.quote(live_fallback)} 2>/dev/null | tail -n1",
            timeout=10.0,
        )
        free_kb2 = 0
        for ln in reversed((free_out2 or "").splitlines()):
            cols = ln.split()
            if len(cols) >= 4 and cols[3].isdigit():
                free_kb2 = int(cols[3])
                break
        if free_kb2 and (push_kb + 1024 > free_kb2):
            raise RuntimeError(
                f"Недостаточно места на {live_fallback} для Spotify Soloist: "
                f"нужно ~{(push_kb + 1024) / 1024:.1f} МБ, свободно {free_kb2 / 1024:.1f} МБ."
            )

    for rel in to_push:
        fpath = kit_dir / rel
        fdata = fpath.read_bytes()
        mode = 0o755 if fpath.suffix == ".sh" or rel.startswith("bin/") or rel == "S97soloist" else 0o644
        _push_retry(fdata, f"{stage}/{rel}", mode=mode)

    if manifest_bytes:
        _push_retry(manifest_bytes, f"{stage}/MANIFEST.sha256", mode=0o644)

    if soloist_key:
        _push_retry((soloist_key + "\n").encode("utf-8"), f"{stage}/etc/api.key", mode=0o600)
    elif saved_in_tmp:
        t.run(
            f"[ -s {keep_dir}/api.key ] && cp -p {keep_dir}/api.key {stage}/etc/api.key && chmod 600 {stage}/etc/api.key || true",
            timeout=10.0,
        )

    _push_retry(conf_bytes, f"{stage}/etc/soloist.conf", mode=0o644)
    if saved_in_tmp:
        t.run(
            f"[ -d {keep_dir}/data ] && cp -a {keep_dir}/data {stage}/data || true",
            timeout=20.0,
        )

    rc, out = t.run(f"TARGET={shlex.quote(live)} sh {shlex.quote(stage)}/install.sh", timeout=260.0)
    t.run(f"rm -rf {keep_dir}", timeout=10.0)
    if rc != 0:
        raise RuntimeError(f"Ошибка установки Soloist: {(out or '').strip()[:250]}")


def sync_standalone_config_to_station(
    ip: str = "",
    cfg: dict | None = None,
    transport: StationTransport | None = None,
) -> dict[str, Any]:
    """Push fresh zhora-standalone + quasar-bridge configs to an autonomous speaker and restart."""
    data = json.loads(json.dumps(cfg if isinstance(cfg, dict) else ZC.load_config()))
    st = data.setdefault("station", {})
    target_ip = str(ip or st.get("ip") or "").strip()
    if not target_ip:
        return {"ok": False, "error": "Не указан IP колонки. Подключи колонку в мастере настройки."}
    ssh_port = int(st.get("ssh_port") or 2222)

    owns = transport is None
    if owns and not (_tcp_open(target_ip, ssh_port, timeout=1.2) or _tcp_open(target_ip, 5555, timeout=1.2)):
        return {
            "ok": False,
            "error": "Колонка сейчас недоступна в Wi-Fi. Убедись, что она включена, и попробуй снова.",
        }

    t = transport
    extra_secrets: list[str] = []
    try:
        if owns:
            t, _ssh_paired = _open_station_transport_with_ssh_pairing(target_ip, data)
        assert t is not None
        rc_chk, _ = t.run("[ -x /etc/init.d/S98zhora-standalone ]", timeout=8.0)
        if rc_chk != 0:
            return {
                "ok": False,
                "error": "На колонке ещё не установлен автономный режим. Подключи колонку через мастер настройки.",
            }

        vpn_raw = str(st.get("vpn_config") or "").strip()
        if vpn_raw:
            extra_secrets.append(vpn_raw)
        if bool(st.get("vpn_enabled")) and vpn_raw and (_looks_like_subscription_url(vpn_raw) or _looks_like_clash_yaml(vpn_raw)):
            sub = resolve_vpn_yaml_nodes(vpn_raw) if _looks_like_clash_yaml(vpn_raw) else resolve_vpn_subscription(vpn_raw)
            if not sub.get("ok"):
                return {"ok": False, "error": sub.get("error") or "Не удалось раскрыть конфигурацию VPN."}
            best_uri = str((sub.get("best") or {}).get("uri") or "").strip()
            if best_uri:
                st["vpn_config"] = best_uri
                fb_uris = _pick_vpn_fallback_uris(sub.get("nodes") or [], best_uri, max_fallbacks=3)
                st["vpn_fallback_configs"] = fb_uris
                for _sec_uri in [best_uri, *fb_uris]:
                    if _sec_uri and _sec_uri not in extra_secrets:
                        extra_secrets.append(_sec_uri)

        binary_updated = False
        qb_arch = ""
        try:
            _rc_m, uname_out = t.run("uname -m", timeout=8.0)
            if _rc_m == 0 and (uname_out or "").strip():
                qb_arch = _map_qb_arch(uname_out.strip().splitlines()[-1])
        except Exception:
            qb_arch = ""

        sa_bin_path = _locate_standalone_bin(qb_arch) if qb_arch else None
        sa_dir = ""
        if sa_bin_path is not None:
            _rc_bk, bk_out = t.run(
                "[ -d /bkupgrade/data ] && echo /bkupgrade/data/local/opt/zhora-standalone || echo /data/opt/zhora-standalone",
                timeout=10.0,
            )
            sa_dir = (bk_out or "").strip().splitlines()[-1].strip() if (bk_out or "").strip() else "/data/opt/zhora-standalone"

        sa_cfg = ZC.generate_standalone_config(data)
        sa_bytes = (json.dumps(sa_cfg, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        mkdir_targets = "/data/opt/zhora-standalone"
        if sa_dir and sa_dir != "/data/opt/zhora-standalone":
            mkdir_targets = f"{shlex.quote(sa_dir)} /data/opt/zhora-standalone"
        t.run(f"mkdir -p {mkdir_targets} && chmod 0700 /data/opt/zhora-standalone", timeout=10.0)
        t.push_bytes(sa_bytes, "/data/opt/zhora-standalone/config.json", mode=0o600)

        qb_cfg = ZC.generate_quasar_bridge_config({**data, "station": {**st, "mode": "standalone"}})
        qb_bytes = (json.dumps(qb_cfg, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        local_qb_sha = _sha256_bytes(qb_bytes).lower()
        t.run("mkdir -p /data/opt/quasar-bridge && chmod 0700 /data/opt/quasar-bridge", timeout=10.0)
        _rc_qb_h, rem_qb_sha_out = t.run(
            "[ -f /data/opt/quasar-bridge/config.json ] && sha256sum /data/opt/quasar-bridge/config.json 2>/dev/null | awk '{print $1}' || true",
            timeout=10.0,
        )
        rem_qb_sha = (rem_qb_sha_out or "").strip().lower().splitlines()[-1] if (rem_qb_sha_out or "").strip() else ""
        qb_config_changed = not rem_qb_sha or rem_qb_sha != local_qb_sha
        t.push_bytes(qb_bytes, "/data/opt/quasar-bridge/config.json", mode=0o600)

        if sa_bin_path is not None and sa_dir:
            local_bin = sa_bin_path.read_bytes()
            local_sha = _sha256_bytes(local_bin).lower()
            rem_bin = f"{sa_dir}/zhora-standalone"
            _rc_h, rem_sha_out = t.run(
                f"[ -x {shlex.quote(rem_bin)} ] && sha256sum {shlex.quote(rem_bin)} 2>/dev/null | awk '{{print $1}}' || true",
                timeout=15.0,
            )
            rem_sha = (rem_sha_out or "").strip().lower().splitlines()[-1] if (rem_sha_out or "").strip() else ""
            if not rem_sha or rem_sha != local_sha:
                t.run(
                    "/etc/init.d/S98zhora-standalone stop 2>/dev/null || true; killall zhora-standalone 2>/dev/null || true",
                    timeout=15.0,
                )
                t.push_bytes(local_bin, rem_bin, mode=0o755)
                binary_updated = True

        # Manage Spotify Soloist lifecycle BEFORE restarting zhora-standalone so detectSoloistDir() finds it.
        spotify_enabled = bool((sa_cfg.get("spotify") or {}).get("enabled"))
        sa_vpn_on = bool((sa_cfg.get("vpn") or {}).get("enabled"))
        soloist_installed = False
        soloist_removed = False

        if spotify_enabled:
            soloist_key = str((data.get("spotify") or {}).get("soloist_key") or "").strip()
            if soloist_key and soloist_key not in extra_secrets:
                extra_secrets.append(soloist_key)

            _rc_p, probe_out = t.run(
                'LIVE=/bkupgrade/data/local/opt/soloist\n'
                '[ -d /bkupgrade/data ] || LIVE=/data/local/opt/soloist\n'
                'echo "LIVE=$LIVE"\n'
                'if [ -x "$LIVE/bin/soloist" ] && [ -x /etc/init.d/S97soloist ]; then echo "INST=1"; else echo "INST=0"; fi\n'
                'if [ -s "$LIVE/etc/api.key" ]; then echo "KEY=1"; else echo "KEY=0"; fi\n',
                timeout=10.0,
            )
            kv: dict[str, str] = {}
            for ln in (probe_out or "").splitlines():
                if "=" in ln:
                    k, v = ln.split("=", 1)
                    kv[k.strip()] = v.strip()
            live_dir = kv.get("LIVE") or "/bkupgrade/data/local/opt/soloist"
            is_inst = kv.get("INST") == "1"
            has_key = kv.get("KEY") == "1"

            if not is_inst:
                if not soloist_key and not has_key:
                    return {
                        "ok": False,
                        "error": "Для запуска Spotify на колонке нужен ключ плеера Soloist (api.key). Вставь его в карточке «Музыка → Spotify» и снова нажми «Загрузить в колонку».",
                    }
                conf_bytes = render_soloist_conf(
                    "127.0.0.1",
                    10808,
                    10808,
                    vpn_enabled=sa_vpn_on,
                ).encode("utf-8")
                _install_soloist_via_transport(t, live_dir, soloist_key, conf_bytes)
                soloist_installed = True
            else:
                key_updated = False
                if soloist_key:
                    local_key_bytes = (soloist_key + "\n").encode("utf-8")
                    local_key_sha = _sha256_bytes(local_key_bytes).lower()
                    _rc_kh, rem_kh_out = t.run(
                        f"[ -s {shlex.quote(live_dir + '/etc/api.key')} ] && sha256sum {shlex.quote(live_dir + '/etc/api.key')} 2>/dev/null | awk '{{print $1}}' || true",
                        timeout=10.0,
                    )
                    rem_kh = (rem_kh_out or "").strip().lower().splitlines()[-1] if (rem_kh_out or "").strip() else ""
                    if rem_kh != local_key_sha:
                        t.run(f"mkdir -p {shlex.quote(live_dir + '/etc')} && chmod 700 {shlex.quote(live_dir + '/etc')}", timeout=8.0)
                        t.push_bytes(local_key_bytes, f"{live_dir}/etc/api.key", mode=0o600)
                        key_updated = True

                force_need = "NEED=1\n" if key_updated else "NEED=0\n"
                if sa_vpn_on:
                    no_proxy = "localhost,127.0.0.1,192.168.0.0/16,10.0.0.0/8,172.16.0.0/12"
                    solo_script = (
                        'LIVE=/bkupgrade/data/local/opt/soloist\n'
                        '[ -x "$LIVE/bin/soloist" ] || LIVE=/data/local/opt/soloist\n'
                        'CONF="$LIVE/etc/soloist.conf"\n'
                        '[ -x "$LIVE/bin/soloist" ] || exit 0\n'
                        + force_need +
                        'for line in \'export HTTPS_PROXY="http://127.0.0.1:10808"\' '
                        '\'export ALL_PROXY="socks5h://127.0.0.1:10808"\' '
                        f'\'export NO_PROXY="{no_proxy}"\' '
                        '\'VOLUME_SYNC=0\' '
                        '\'SOLOIST_ARGS="-i 100"\'; do\n'
                        '  grep -qxF "$line" "$CONF" 2>/dev/null || NEED=1\n'
                        'done\n'
                        'ps w 2>/dev/null | grep -q \'[v]olume-sync.sh\' && NEED=1\n'
                        'PID=$(cat "$LIVE/data/soloist.pid" 2>/dev/null || true)\n'
                        'if [ "$NEED" = "0" ] && [ -n "$PID" ] && [ -r "/proc/$PID/environ" ]; then\n'
                        '  tr \'\\0\' \'\\n\' < "/proc/$PID/environ" 2>/dev/null | grep -qxF "HTTPS_PROXY=http://127.0.0.1:10808" || NEED=1\n'
                        'fi\n'
                        'if [ "$NEED" = "0" ]; then\n'
                        '  pidof soloist >/dev/null 2>&1 || /etc/init.d/S97soloist start </dev/null >/dev/null 2>&1 || true\n'
                        '  exit 0\n'
                        'fi\n'
                        'mkdir -p "$LIVE/etc"\n'
                        'TMP="$CONF.tmp.$$"\n'
                        '{\n'
                        '  echo \'# Generated by Station Zhora\'\n'
                        '  echo \'export HTTP_PROXY="http://127.0.0.1:10808"\'\n'
                        '  echo \'export HTTPS_PROXY="http://127.0.0.1:10808"\'\n'
                        '  echo \'export ALL_PROXY="socks5h://127.0.0.1:10808"\'\n'
                        '  echo \'export http_proxy="http://127.0.0.1:10808"\'\n'
                        '  echo \'export https_proxy="http://127.0.0.1:10808"\'\n'
                        '  echo \'export all_proxy="socks5h://127.0.0.1:10808"\'\n'
                        f'  echo \'export NO_PROXY="{no_proxy}"\'\n'
                        f'  echo \'export no_proxy="{no_proxy}"\'\n'
                        '  if [ -f "$CONF" ]; then\n'
                        '    awk \'$0 == "# Generated by Station Zhora" { next } '
                        '$0 ~ /^[[:space:]]*(#[[:space:]]*)?(export[[:space:]]+)?(HTTP_PROXY|HTTPS_PROXY|ALL_PROXY|NO_PROXY|http_proxy|https_proxy|all_proxy|no_proxy|VOLUME_SYNC|SOLOIST_ARGS)=/ { next } '
                        '{ print }\' "$CONF"\n'
                        '  fi\n'
                        '  echo \'VOLUME_SYNC=0\'\n'
                        '  echo \'SOLOIST_ARGS="-i 100"\'\n'
                        '} > "$TMP"\n'
                        'chmod 644 "$TMP" 2>/dev/null || true\n'
                        'mv -f "$TMP" "$CONF"\n'
                        '/etc/init.d/S97soloist restart </dev/null >/dev/null 2>&1 || true\n'
                        '(i=0; while [ $i -lt 10 ]; do sleep 1; '
                        '"$LIVE/lib/ld-linux-armhf.so.3" --library-path "$LIVE/lib" "$LIVE/bin/soloist" ctl volume 100 -D "$LIVE/data" >/dev/null 2>&1 && break; '
                        'i=$((i+1)); done) </dev/null >/dev/null 2>&1 &\n'
                    )
                else:
                    solo_script = (
                        'LIVE=/bkupgrade/data/local/opt/soloist\n'
                        '[ -x "$LIVE/bin/soloist" ] || LIVE=/data/local/opt/soloist\n'
                        'CONF="$LIVE/etc/soloist.conf"\n'
                        '[ -x "$LIVE/bin/soloist" ] || exit 0\n'
                        + force_need +
                        'grep -qE \'^[[:space:]]*(export[[:space:]]+)?(HTTP_PROXY|HTTPS_PROXY|ALL_PROXY|http_proxy|https_proxy|all_proxy)=\' "$CONF" 2>/dev/null && NEED=1\n'
                        'for line in \'VOLUME_SYNC=0\' \'SOLOIST_ARGS="-i 100"\'; do\n'
                        '  grep -qxF "$line" "$CONF" 2>/dev/null || NEED=1\n'
                        'done\n'
                        'ps w 2>/dev/null | grep -q \'[v]olume-sync.sh\' && NEED=1\n'
                        'if [ "$NEED" = "0" ]; then\n'
                        '  pidof soloist >/dev/null 2>&1 || /etc/init.d/S97soloist start </dev/null >/dev/null 2>&1 || true\n'
                        '  exit 0\n'
                        'fi\n'
                        'mkdir -p "$LIVE/etc"\n'
                        'TMP="$CONF.tmp.$$"\n'
                        '{\n'
                        '  if [ -f "$CONF" ]; then\n'
                        '    awk \'$0 ~ /^[[:space:]]*(export[[:space:]]+)?(HTTP_PROXY|HTTPS_PROXY|ALL_PROXY|NO_PROXY|http_proxy|https_proxy|all_proxy|no_proxy|VOLUME_SYNC|SOLOIST_ARGS)=/ { next } { print }\' "$CONF"\n'
                        '  fi\n'
                        '  echo \'VOLUME_SYNC=0\'\n'
                        '  echo \'SOLOIST_ARGS="-i 100"\'\n'
                        '} > "$TMP"\n'
                        'chmod 644 "$TMP" 2>/dev/null || true\n'
                        'mv -f "$TMP" "$CONF"\n'
                        '/etc/init.d/S97soloist restart </dev/null >/dev/null 2>&1 || true\n'
                        '(i=0; while [ $i -lt 10 ]; do sleep 1; '
                        '"$LIVE/lib/ld-linux-armhf.so.3" --library-path "$LIVE/lib" "$LIVE/bin/soloist" ctl volume 100 -D "$LIVE/data" >/dev/null 2>&1 && break; '
                        'i=$((i+1)); done) </dev/null >/dev/null 2>&1 &\n'
                    )
                t.run(solo_script, timeout=20.0)
        else:
            _rc_rm, rm_out = t.run(
                'NEED_RM=0\n'
                'for p in /etc/init.d/S97soloist /bkupgrade/data/local/opt/soloist /data/local/opt/soloist /tmp/soloist-run; do\n'
                '  [ -e "$p" ] && NEED_RM=1\n'
                'done\n'
                'if [ "$NEED_RM" = "0" ]; then echo "REMOVED=0"; exit 0; fi\n'
                '[ -x /etc/init.d/S97soloist ] && /etc/init.d/S97soloist stop </dev/null >/dev/null 2>&1 || true\n'
                'killall -9 soloist pulseaudio 2>/dev/null || true\n'
                'if [ -e /etc/init.d/S97soloist ]; then\n'
                '  ROOT_OPTS=$(awk \'$2 == "/" { o = $4 } END { print o }\' /proc/mounts)\n'
                '  WAS_RO=0\n'
                '  case "$ROOT_OPTS" in ro|ro,*) WAS_RO=1 ;; esac\n'
                '  [ "$WAS_RO" = "1" ] && mount -o remount,rw / 2>/dev/null || true\n'
                '  rm -f /etc/init.d/S97soloist\n'
                '  sync\n'
                '  [ "$WAS_RO" = "1" ] && mount -o remount,ro / 2>/dev/null || true\n'
                'fi\n'
                'rm -rf /bkupgrade/data/local/opt/soloist /bkupgrade/data/local/opt/soloist.new /bkupgrade/data/local/opt/soloist.old /bkupgrade/data/local/opt/soloist.failed /bkupgrade/data/local/opt/soloist.lock /bkupgrade/data/local/opt/soloist.S97soloist.prev /data/local/opt/soloist /data/local/opt/soloist.new /data/local/opt/soloist.old /data/local/opt/soloist.failed /data/local/opt/soloist.lock /data/local/opt/soloist.S97soloist.prev /tmp/soloist-run /tmp/zhora-soloist-keep\n'
                'echo "REMOVED=1"\n',
                timeout=30.0,
            )
            soloist_removed = "REMOVED=1" in (rm_out or "")

        # Update custom «Жора» wake-word sensitivity in flags.txt only when changed,
        # and heal duplicate quasar_launcher2 instances left by older builds.
        wakeword_updated = False
        quasar_restart_snippet = (
            "for p in $(pidof quasar_launcher2 2>/dev/null); do kill \"$p\" 2>/dev/null || true; done; "
            "killall quasar_launcher2 quasar_launcher 2>/dev/null || true; "
            "sleep 1; "
            "for p in $(pidof quasar_launcher2 2>/dev/null); do kill -9 \"$p\" 2>/dev/null || true; done; "
            "killall maind 2>/dev/null || true; "
            "sleep 1; "
            "killall -9 maind 2>/dev/null || true; "
            "export LD_LIBRARY_PATH=/system/vendor/quasar:/system/vendor/quasar/libs:$LD_LIBRARY_PATH; "
            "export PATH=/system/vendor/quasar:$PATH; "
            "export GST_PLUGIN_PATH=/system/vendor/quasar/libs; "
            "sh /system/vendor/quasar/run.sh </dev/null >/dev/null 2>&1 || true; "
        )
        try:
            desired_sens = ZC.normalize_wakeword_sensitivity((data.get("assistant") or {}).get("wakeword_sensitivity", 60))
            _rc_ww, ww_out = t.run(
                "F=/system/vendor/quasar/spotter_models/activation/alisa/flags.txt; "
                "echo \"WW_QL_CNT=$(pidof quasar_launcher2 2>/dev/null | wc -w)\"; "
                "if [ -f \"$F\" ] && grep -q 'ru-RU-custom-zhora' \"$F\" 2>/dev/null; then "
                "  echo 'WW_FOUND=1'; "
                "  echo \"WW_VER=$(grep -m1 '^version ' \"$F\" 2>/dev/null | cut -d' ' -f2-)\"; "
                "  echo \"WW_THR=$(grep -m1 '^thresholds ' \"$F\" 2>/dev/null | cut -d' ' -f2-)\"; "
                "  echo \"WW_SUB=$(grep -m1 '^subthresholds ' \"$F\" 2>/dev/null | cut -d' ' -f2-)\"; "
                "else echo 'WW_FOUND=0'; fi",
                timeout=8.0,
            )
            ww_kv = _parse_kv(ww_out)
            try:
                ql_cnt = int((ww_kv.get("WW_QL_CNT") or "1").strip())
            except ValueError:
                ql_cnt = 1
            need_ww_write = False
            want_thr = ""
            want_sub = ""
            if ww_kv.get("WW_FOUND") == "1":
                ww_ver = ww_kv.get("WW_VER", "")
                ww_mode = "zhora_and_alisa" if "-alisa-" in ww_ver else "zhora_only"
                want_thr, want_sub = ZC.wakeword_thresholds_for_sensitivity(desired_sens, mode=ww_mode)
                cur_thr = ww_kv.get("WW_THR", "").strip()
                cur_sub = ww_kv.get("WW_SUB", "").strip()
                need_ww_write = (cur_thr != want_thr or cur_sub != want_sub)

            if need_ww_write:
                rw_snip = _remount_rw_snippet("/system/vendor/quasar", "_WAS_RO")
                upd_script = (
                    f"{rw_snip}; "
                    "RC=0; "
                    "for F in /system/vendor/quasar/spotter_models/activation/alisa/flags.txt /data/opt/zhora-wakeword/flags.txt; do "
                    "  [ -f \"$F\" ] || continue; "
                    f"  if grep -q '^thresholds ' \"$F\"; then sed -i \"s|^thresholds .*|thresholds {want_thr}|\" \"$F\" || RC=1; "
                    f"  else echo \"thresholds {want_thr}\" >> \"$F\" || RC=1; fi; "
                    f"  if grep -q '^subthresholds ' \"$F\"; then sed -i \"s|^subthresholds .*|subthresholds {want_sub}|\" \"$F\" || RC=1; "
                    f"  else echo \"subthresholds {want_sub}\" >> \"$F\" || RC=1; fi; "
                    "done; "
                    "sync; [ \"$_WAS_RO\" = \"1\" ] && mount -o remount,ro / 2>/dev/null || true; "
                    "if [ \"$RC\" = \"0\" ]; then "
                    f"  {quasar_restart_snippet}"
                    "  echo 'WW_UPDATED=1'; "
                    "fi"
                )
                _rc_upd, upd_out = t.run(upd_script, timeout=25.0)
                wakeword_updated = "WW_UPDATED=1" in (upd_out or "")
            elif ql_cnt > 1:
                t.run(quasar_restart_snippet, timeout=25.0)
        except Exception:
            wakeword_updated = False

        need_qb_restart = qb_config_changed
        if not need_qb_restart:
            rc_qbs, _ = t.run(
                "[ -x /data/opt/quasar-bridge/app/control.sh ] && sh /data/opt/quasar-bridge/app/control.sh status >/dev/null 2>&1",
                timeout=8.0,
            )
            if rc_qbs != 0:
                need_qb_restart = True

        qb_restarted = False
        if need_qb_restart:
            rc_qb, _ = t.run(
                "[ -x /data/opt/quasar-bridge/app/control.sh ] && sh /data/opt/quasar-bridge/app/control.sh restart </dev/null >/dev/null 2>&1",
                timeout=25.0,
            )
            qb_restarted = rc_qb == 0

        t.run("/etc/init.d/S98zhora-standalone restart </dev/null >/dev/null 2>&1", timeout=20.0)
        time.sleep(1.0)
        rc_run, _ = t.run("pidof zhora-standalone >/dev/null 2>&1", timeout=8.0)

        modules: list[str] = []
        if wakeword_updated:
            modules.append("Отклик «Жора»")
        if (sa_cfg.get("calendar") or {}).get("enabled"):
            modules.append("Календарь")
        if (sa_cfg.get("tracker") or {}).get("enabled"):
            modules.append("Трекер")
        if (sa_cfg.get("gitlab") or {}).get("enabled"):
            modules.append("GitLab")
        if (sa_cfg.get("telegram_bot") or {}).get("enabled"):
            modules.append("Telegram")
        if (sa_cfg.get("spotify") or {}).get("enabled"):
            modules.append("Spotify")
        if (sa_cfg.get("vpn") or {}).get("enabled"):
            modules.append("VPN")

        if rc_run != 0:
            return {
                "ok": False,
                "error": "Настройки записаны, но автономный движок не перезапустился. Проверь журнал на колонке.",
            }
        return {
            "ok": True,
            "ip": target_ip,
            "modules": modules,
            "binary_updated": binary_updated,
            "qb_restarted": qb_restarted,
            "soloist_installed": soloist_installed,
            "soloist_removed": soloist_removed,
            "wakeword_updated": wakeword_updated,
            "message": (
                "Настройки и Spotify-плеер загружены в колонку. Выбери колонку один раз в приложении Spotify Connect."
                if soloist_installed
                else "Настройки загружены в колонку, плеер Spotify удалён."
                if soloist_removed
                else "Настройки загружены в колонку."
            ),
        }
    except Exception as exc:
        return {
            "ok": False,
            "error": _redact(f"Не удалось загрузить настройки в колонку: {exc}", cfg=data, extra_secrets=extra_secrets),
        }
    finally:
        if owns and t is not None:
            t.close()


def _extract_marked_section(text: str, begin: str, end: str) -> str | None:
    i = text.find(begin)
    if i < 0:
        return None
    start = i + len(begin)
    j = text.find(end, start)
    if j < 0:
        return None
    return text[start:j].strip()


def pull_standalone_config_from_station(
    ip: str = "",
    cfg: dict | None = None,
    transport: StationTransport | None = None,
) -> dict[str, Any]:
    """Pull live standalone config, reminders, notes, and Soloist key from the speaker."""
    data = json.loads(json.dumps(cfg if isinstance(cfg, dict) else ZC.load_config()))
    st = data.setdefault("station", {})
    target_ip = str(ip or st.get("ip") or "").strip()
    if not target_ip:
        return {"ok": False, "offline": True, "error": "Не указан IP колонки."}
    ssh_port = int(st.get("ssh_port") or 2222)
    owns = transport is None
    if owns and not (_tcp_open(target_ip, ssh_port, timeout=1.2) or _tcp_open(target_ip, 5555, timeout=1.2)):
        return {
            "ok": False,
            "offline": True,
            "error": "Колонка сейчас не в сети — включи её в Wi-Fi.",
        }

    t = transport
    ssh_paired = False
    try:
        if owns:
            t, ssh_paired = _open_station_transport_with_ssh_pairing(target_ip, data)
        assert t is not None
        script = (
            "if [ -f /data/opt/zhora-standalone/config.json ]; then\n"
            "  echo '===ZHORA_SA_CFG_BEGIN==='\n"
            "  cat /data/opt/zhora-standalone/config.json\n"
            "  echo\n"
            "  echo '===ZHORA_SA_CFG_END==='\n"
            "fi\n"
            "echo '===ZHORA_REM_BEGIN==='\n"
            "if [ -f /data/opt/zhora-standalone/reminders.json ]; then cat /data/opt/zhora-standalone/reminders.json; else echo '[]'; fi\n"
            "echo\n"
            "echo '===ZHORA_REM_END==='\n"
            "echo '===ZHORA_ALARMS_BEGIN==='\n"
            "if [ -f /data/opt/zhora-standalone/alarms.json ]; then cat /data/opt/zhora-standalone/alarms.json; else echo '[]'; fi\n"
            "echo\n"
            "echo '===ZHORA_ALARMS_END==='\n"
            "echo '===ZHORA_NOTES_BEGIN==='\n"
            "if [ -f /data/opt/zhora-standalone/notes.json ]; then cat /data/opt/zhora-standalone/notes.json; else echo '[]'; fi\n"
            "echo\n"
            "echo '===ZHORA_NOTES_END==='\n"
            "echo '===ZHORA_SOLKEY_BEGIN==='\n"
            "if [ -s /bkupgrade/data/local/opt/soloist/etc/api.key ]; then\n"
            "  tr -d '\\r\\n\\t ' < /bkupgrade/data/local/opt/soloist/etc/api.key\n"
            "elif [ -s /data/local/opt/soloist/etc/api.key ]; then\n"
            "  tr -d '\\r\\n\\t ' < /data/local/opt/soloist/etc/api.key\n"
            "fi\n"
            "echo\n"
            "echo '===ZHORA_SOLKEY_END==='\n"
            "echo '===ZHORA_WW_THR_BEGIN==='\n"
            "if grep -q 'ru-RU-custom-zhora' /system/vendor/quasar/spotter_models/activation/alisa/flags.txt 2>/dev/null; then\n"
            "  grep -m1 '^thresholds ' /system/vendor/quasar/spotter_models/activation/alisa/flags.txt 2>/dev/null | cut -d' ' -f2-\n"
            "fi\n"
            "echo\n"
            "echo '===ZHORA_WW_THR_END==='\n"
        )
        rc, out = t.run(script, timeout=12.0)
        if rc != 0 and not (out or "").strip():
            return {"ok": False, "offline": True, "error": "Не получилось прочитать настройки с колонки."}
        raw_out = out or ""
        sa_raw = _extract_marked_section(raw_out, "===ZHORA_SA_CFG_BEGIN===", "===ZHORA_SA_CFG_END===")
        if sa_raw is None:
            return {
                "ok": True,
                "has_standalone_config": False,
                "connected_via": getattr(t, "kind", ""),
                "ssh_paired": ssh_paired,
                "changed": False,
            }
        try:
            sa_cfg = json.loads(sa_raw)
        except json.JSONDecodeError:
            return {"ok": False, "error": "Конфиг на колонке повреждён или не читается."}
        if not isinstance(sa_cfg, dict):
            return {"ok": False, "error": "Конфиг на колонке имеет неожиданный формат."}

        rem_raw = _extract_marked_section(raw_out, "===ZHORA_REM_BEGIN===", "===ZHORA_REM_END===") or "[]"
        try:
            reminders_list = json.loads(rem_raw)
        except json.JSONDecodeError:
            reminders_list = []
        if not isinstance(reminders_list, list):
            reminders_list = []

        alarms_raw = _extract_marked_section(raw_out, "===ZHORA_ALARMS_BEGIN===", "===ZHORA_ALARMS_END===") or "[]"
        try:
            alarms_list = json.loads(alarms_raw)
        except json.JSONDecodeError:
            alarms_list = []
        if not isinstance(alarms_list, list):
            alarms_list = []

        notes_raw = _extract_marked_section(raw_out, "===ZHORA_NOTES_BEGIN===", "===ZHORA_NOTES_END===") or "[]"
        try:
            notes_list = json.loads(notes_raw)
        except json.JSONDecodeError:
            notes_list = []
        if not isinstance(notes_list, list):
            notes_list = []

        soloist_key = (_extract_marked_section(raw_out, "===ZHORA_SOLKEY_BEGIN===", "===ZHORA_SOLKEY_END===") or "").strip()
        ww_thr_raw = (_extract_marked_section(raw_out, "===ZHORA_WW_THR_BEGIN===", "===ZHORA_WW_THR_END===") or "").strip()
        ww_sens = ZC.sensitivity_from_wakeword_thresholds(ww_thr_raw) if ww_thr_raw else None

        merged, changed_sections = ZC.merge_standalone_config_into_local(
            data,
            sa_cfg,
            soloist_key=soloist_key,
            wakeword_sensitivity=ww_sens,
        )
        if changed_sections:
            ZC.save_config(merged)
        return {
            "ok": True,
            "has_standalone_config": True,
            "connected_via": getattr(t, "kind", ""),
            "ssh_paired": ssh_paired,
            "changed": bool(changed_sections),
            "changed_sections": changed_sections,
            "config": merged,
            "reminders": reminders_list,
            "alarms": alarms_list,
            "notes": notes_list,
        }
    except Exception:
        return {
            "ok": False,
            "offline": True,
            "error": "Колонка сейчас не отвечает — попробуй обновить чуть позже.",
        }
    finally:
        if owns and t is not None:
            t.close()


def read_station_reminders(
    ip: str = "",
    cfg: dict | None = None,
    transport: StationTransport | None = None,
) -> dict[str, Any]:
    """Read /data/opt/zhora-standalone/reminders.json from an autonomous station."""
    data = json.loads(json.dumps(cfg if isinstance(cfg, dict) else ZC.load_config()))
    st = data.setdefault("station", {})
    target_ip = str(ip or st.get("ip") or "").strip()
    if not target_ip:
        return {
            "ok": False,
            "offline": True,
            "error": "Колонка пока не подключена. Укажи её в мастере настройки.",
        }
    ssh_port = int(st.get("ssh_port") or 2222)
    owns = transport is None
    if owns and not (_tcp_open(target_ip, ssh_port, timeout=1.2) or _tcp_open(target_ip, 5555, timeout=1.2)):
        return {
            "ok": False,
            "offline": True,
            "error": "Колонка сейчас не в сети — включи её в Wi-Fi, чтобы увидеть напоминания.",
        }
    t = transport
    try:
        if owns:
            t, _ssh_paired = _open_station_transport_with_ssh_pairing(target_ip, data)
        assert t is not None
        rc, out = t.run(
            "if [ -f /data/opt/zhora-standalone/reminders.json ]; then cat /data/opt/zhora-standalone/reminders.json; else echo '[]'; fi",
            timeout=8.0,
        )
        if rc != 0:
            return {
                "ok": False,
                "offline": True,
                "error": "Не получилось прочитать напоминания с колонки. Проверь, что она включена.",
            }
        raw = (out or "").strip() or "[]"
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            parsed = []
        if not isinstance(parsed, list):
            parsed = []
        return {"ok": True, "source": "station", "reminders": parsed}
    except Exception:
        return {
            "ok": False,
            "offline": True,
            "error": "Колонка сейчас не отвечает — попробуй обновить чуть позже.",
        }
    finally:
        if owns and t is not None:
            t.close()


def write_station_reminders(
    items: list[dict[str, Any]],
    ip: str = "",
    cfg: dict | None = None,
    transport: StationTransport | None = None,
) -> dict[str, Any]:
    """Atomically write /data/opt/zhora-standalone/reminders.json to an autonomous station."""
    data = json.loads(json.dumps(cfg if isinstance(cfg, dict) else ZC.load_config()))
    st = data.setdefault("station", {})
    target_ip = str(ip or st.get("ip") or "").strip()
    if not target_ip:
        return {
            "ok": False,
            "offline": True,
            "error": "Колонка пока не подключена. Укажи её в мастере настройки.",
        }
    ssh_port = int(st.get("ssh_port") or 2222)
    owns = transport is None
    if owns and not (_tcp_open(target_ip, ssh_port, timeout=1.2) or _tcp_open(target_ip, 5555, timeout=1.2)):
        return {
            "ok": False,
            "offline": True,
            "error": "Колонка сейчас не в сети — не получилось сохранить напоминание.",
        }
    t = transport
    try:
        if owns:
            t, _ssh_paired = _open_station_transport_with_ssh_pairing(target_ip, data)
        assert t is not None
        payload = json.dumps(items, ensure_ascii=False, indent=2).encode("utf-8")
        t.run("mkdir -p /data/opt/zhora-standalone && chmod 700 /data/opt/zhora-standalone", timeout=6.0)
        t.push_bytes(payload, "/data/opt/zhora-standalone/reminders.json", mode=0o600)
        return {"ok": True, "source": "station"}
    except Exception:
        return {
            "ok": False,
            "offline": True,
            "error": "Колонка сейчас не отвечает — не получилось сохранить напоминание.",
        }
    finally:
        if owns and t is not None:
            t.close()


def read_station_notes(
    ip: str = "",
    cfg: dict | None = None,
    transport: StationTransport | None = None,
) -> dict[str, Any]:
    """Read /data/opt/zhora-standalone/notes.json from an autonomous station."""
    data = json.loads(json.dumps(cfg if isinstance(cfg, dict) else ZC.load_config()))
    st = data.setdefault("station", {})
    target_ip = str(ip or st.get("ip") or "").strip()
    if not target_ip:
        return {
            "ok": False,
            "offline": True,
            "error": "Колонка пока не подключена. Укажи её в мастере настройки.",
        }
    ssh_port = int(st.get("ssh_port") or 2222)
    owns = transport is None
    if owns and not (_tcp_open(target_ip, ssh_port, timeout=1.2) or _tcp_open(target_ip, 5555, timeout=1.2)):
        return {
            "ok": False,
            "offline": True,
            "error": "Колонка сейчас не в сети — включи её в Wi-Fi, чтобы увидеть заметки.",
        }
    t = transport
    try:
        if owns:
            t, _ssh_paired = _open_station_transport_with_ssh_pairing(target_ip, data)
        assert t is not None
        rc, out = t.run(
            "if [ -f /data/opt/zhora-standalone/notes.json ]; then cat /data/opt/zhora-standalone/notes.json; else echo '[]'; fi",
            timeout=8.0,
        )
        if rc != 0:
            return {
                "ok": False,
                "offline": True,
                "error": "Не получилось прочитать заметки с колонки. Проверь, что она включена.",
            }
        raw = (out or "").strip() or "[]"
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            parsed = []
        if not isinstance(parsed, list):
            parsed = []
        return {"ok": True, "source": "station", "notes": parsed}
    except Exception:
        return {
            "ok": False,
            "offline": True,
            "error": "Колонка сейчас не отвечает — попробуй обновить чуть позже.",
        }
    finally:
        if owns and t is not None:
            t.close()


def write_station_notes(
    items: list[dict[str, Any]],
    ip: str = "",
    cfg: dict | None = None,
    transport: StationTransport | None = None,
) -> dict[str, Any]:
    """Atomically write /data/opt/zhora-standalone/notes.json to an autonomous station."""
    data = json.loads(json.dumps(cfg if isinstance(cfg, dict) else ZC.load_config()))
    st = data.setdefault("station", {})
    target_ip = str(ip or st.get("ip") or "").strip()
    if not target_ip:
        return {
            "ok": False,
            "offline": True,
            "error": "Колонка пока не подключена. Укажи её в мастере настройки.",
        }
    ssh_port = int(st.get("ssh_port") or 2222)
    owns = transport is None
    if owns and not (_tcp_open(target_ip, ssh_port, timeout=1.2) or _tcp_open(target_ip, 5555, timeout=1.2)):
        return {
            "ok": False,
            "offline": True,
            "error": "Колонка сейчас не в сети — не получилось сохранить заметку.",
        }
    t = transport
    try:
        if owns:
            t, _ssh_paired = _open_station_transport_with_ssh_pairing(target_ip, data)
        assert t is not None
        payload = json.dumps(items, ensure_ascii=False, indent=2).encode("utf-8")
        t.run("mkdir -p /data/opt/zhora-standalone && chmod 700 /data/opt/zhora-standalone", timeout=6.0)
        t.push_bytes(payload, "/data/opt/zhora-standalone/notes.json", mode=0o600)
        return {"ok": True, "source": "station"}
    except Exception:
        return {
            "ok": False,
            "offline": True,
            "error": "Колонка сейчас не отвечает — не получилось сохранить заметку.",
        }
    finally:
        if owns and t is not None:
            t.close()


def read_station_alarms(
    ip: str = "",
    cfg: dict | None = None,
    transport: StationTransport | None = None,
) -> dict[str, Any]:
    """Read /data/opt/zhora-standalone/alarms.json from an autonomous station."""
    data = json.loads(json.dumps(cfg if isinstance(cfg, dict) else ZC.load_config()))
    st = data.setdefault("station", {})
    target_ip = str(ip or st.get("ip") or "").strip()
    if not target_ip:
        return {
            "ok": False,
            "offline": True,
            "error": "Колонка пока не подключена. Укажи её в мастере настройки.",
        }
    ssh_port = int(st.get("ssh_port") or 2222)
    owns = transport is None
    if owns and not (_tcp_open(target_ip, ssh_port, timeout=1.2) or _tcp_open(target_ip, 5555, timeout=1.2)):
        return {
            "ok": False,
            "offline": True,
            "error": "Колонка сейчас не в сети — включи её в Wi-Fi, чтобы увидеть будильники.",
        }
    t = transport
    try:
        if owns:
            t, _ssh_paired = _open_station_transport_with_ssh_pairing(target_ip, data)
        assert t is not None
        rc, out = t.run(
            "if [ -f /data/opt/zhora-standalone/alarms.json ]; then cat /data/opt/zhora-standalone/alarms.json; else echo '[]'; fi",
            timeout=8.0,
        )
        if rc != 0:
            return {
                "ok": False,
                "offline": True,
                "error": "Не получилось прочитать будильники с колонки. Проверь, что она включена.",
            }
        raw = (out or "").strip() or "[]"
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            parsed = []
        if not isinstance(parsed, list):
            parsed = []
        return {"ok": True, "source": "station", "alarms": parsed}
    except Exception:
        return {
            "ok": False,
            "offline": True,
            "error": "Колонка сейчас не отвечает — попробуй обновить чуть позже.",
        }
    finally:
        if owns and t is not None:
            t.close()


def write_station_alarms(
    items: list[dict[str, Any]],
    ip: str = "",
    cfg: dict | None = None,
    transport: StationTransport | None = None,
) -> dict[str, Any]:
    """Atomically write /data/opt/zhora-standalone/alarms.json to an autonomous station."""
    data = json.loads(json.dumps(cfg if isinstance(cfg, dict) else ZC.load_config()))
    st = data.setdefault("station", {})
    target_ip = str(ip or st.get("ip") or "").strip()
    if not target_ip:
        return {
            "ok": False,
            "offline": True,
            "error": "Колонка пока не подключена. Укажи её в мастере настройки.",
        }
    ssh_port = int(st.get("ssh_port") or 2222)
    owns = transport is None
    if owns and not (_tcp_open(target_ip, ssh_port, timeout=1.2) or _tcp_open(target_ip, 5555, timeout=1.2)):
        return {
            "ok": False,
            "offline": True,
            "error": "Колонка сейчас не в сети — не получилось сохранить будильник.",
        }
    t = transport
    try:
        if owns:
            t, _ssh_paired = _open_station_transport_with_ssh_pairing(target_ip, data)
        assert t is not None
        payload = json.dumps(items, ensure_ascii=False, indent=2).encode("utf-8")
        t.run("mkdir -p /data/opt/zhora-standalone && chmod 700 /data/opt/zhora-standalone", timeout=6.0)
        t.push_bytes(payload, "/data/opt/zhora-standalone/alarms.json", mode=0o600)
        return {"ok": True, "source": "station"}
    except Exception:
        return {
            "ok": False,
            "offline": True,
            "error": "Колонка сейчас не отвечает — не получилось сохранить будильник.",
        }
    finally:
        if owns and t is not None:
            t.close()


def control_station_alarm(
    action: str,
    minutes: int = 0,
    ip: str = "",
    cfg: dict | None = None,
    transport: StationTransport | None = None,
) -> dict[str, Any]:
    """Query, stop, or snooze a currently ringing alarm on the autonomous station."""
    act = str(action or "").strip().lower()
    if act not in ("status", "stop", "snooze"):
        return {"ok": False, "error": "Неизвестное действие с будильником."}
    data = json.loads(json.dumps(cfg if isinstance(cfg, dict) else ZC.load_config()))
    st = data.setdefault("station", {})
    target_ip = str(ip or st.get("ip") or "").strip()
    if not target_ip:
        return {"ok": False, "offline": True, "error": "Колонка пока не подключена."}
    ssh_port = int(st.get("ssh_port") or 2222)
    owns = transport is None
    if owns and not (_tcp_open(target_ip, ssh_port, timeout=1.2) or _tcp_open(target_ip, 5555, timeout=1.2)):
        return {"ok": False, "offline": True, "error": "Колонка сейчас не в сети."}
    t = transport
    try:
        if owns:
            t, _ssh_paired = _open_station_transport_with_ssh_pairing(target_ip, data)
        assert t is not None
        url = f"http://127.0.0.1:8787/alarms/{act}"
        if act == "snooze" and int(minutes or 0) > 0:
            url += f"?minutes={int(minutes)}"
        rc, out = t.run(f'wget -qO- -T 5 "{url}" 2>/dev/null || echo ""', timeout=8.0)
        raw = (out or "").strip()
        if not raw:
            return {"ok": False, "error": "Сервис будильников на колонке не ответил."}
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return {"ok": False, "error": "Некорректный ответ от колонки."}
        return parsed if isinstance(parsed, dict) else {"ok": False, "error": "Неожиданный ответ."}
    except Exception:
        return {"ok": False, "offline": True, "error": "Колонка сейчас не отвечает."}
    finally:
        if owns and t is not None:
            t.close()
