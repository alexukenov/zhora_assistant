#!/usr/bin/env python3
"""App-level local VPN proxy powered by bundled zhora-standalone-host.

Runs zhora-standalone-host in --vpn-proxy-only --watch-stdin mode so the desktop
app can reach Gemini, Spotify, Telegram, GitHub, and Debian repos without a
system-wide VPN/TUN client that interferes with LAN discovery, port 53, or DHCP.

When VPN is disabled or empty (e.g. outside Russia or standard macOS setup),
zero background processes are started and HTTP behavior stays unchanged.
"""
from __future__ import annotations

import atexit
import hashlib
import ipaddress
import json
import os
import queue
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import zhora_config as ZC

_NEVER_PROXY_DOMAINS = (
    "yandex.ru",
    "yandex.net",
    "yandex.com",
    "yandex.by",
    "yandex.kz",
    "ya.ru",
    "yastatic.net",
    "local",
)

_PREFER_PROXY_DOMAINS = (
    "googleapis.com",
    "google.com",
    "gstatic.com",
    "openai.com",
    "spotify.com",
    "scdn.co",
    "telegram.org",
    "github.com",
    "githubusercontent.com",
    "githubassets.com",
    "debian.org",
    "icloud.com",
)


def _match_domain(host: str, suffixes: tuple[str, ...]) -> bool:
    h = str(host or "").strip().lower().rstrip(".")
    if not h:
        return False
    for suf in suffixes:
        if h == suf or h.endswith("." + suf):
            return True
    return False


def _is_never_proxy_host(host: str) -> bool:
    """Return True for loopback, private/LAN IPs, and Yandex domains."""
    h = str(host or "").strip().lower().strip("[]").rstrip(".")
    if not h or h == "localhost" or h.endswith(".localhost"):
        return True
    try:
        ip = ipaddress.ip_address(h)
        if ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return True
    except ValueError:
        pass
    return _match_domain(h, _NEVER_PROXY_DOMAINS)


def _is_prefer_proxy_host(host: str) -> bool:
    """Return True for hosts commonly blocked or throttled in Russia."""
    return _match_domain(host, _PREFER_PROXY_DOMAINS)


def _build_ssl_context() -> ssl.SSLContext | None:
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        try:
            return ssl.create_default_context()
        except Exception:
            return None


def _tcp_open(host: str, port: int, timeout: float = 0.3) -> bool:
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def _is_local_proxy_closed() -> bool:
    """Detect stale 127.0.0.1 proxy settings left behind by closed VPN clients."""
    try:
        proxies = urllib.request.getproxies() or {}
    except Exception:
        return False
    for raw in proxies.values():
        if not raw:
            continue
        parsed = urllib.parse.urlparse(raw if "://" in raw else f"http://{raw}")
        host = (parsed.hostname or "").lower()
        port = parsed.port
        if host in ("127.0.0.1", "localhost", "::1") and port:
            if not _tcp_open(host, int(port), timeout=0.3):
                return True
    return False


def _pick_free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _resource_path(rel: str) -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base / rel


def _locate_host_binary() -> Path | None:
    fname = "zhora-standalone-host.exe" if os.name == "nt" else "zhora-standalone-host"
    cand = _resource_path(f"provisioner/standalone/{fname}")
    if cand.is_file() and cand.stat().st_size > 1_000_000:
        return cand
    return None


def _make_fingerprint(raw_cfg: str, fallbacks: list[str] | tuple[str, ...]) -> str:
    h = hashlib.sha256()
    h.update((raw_cfg or "").strip().encode("utf-8", errors="replace"))
    for fb in fallbacks:
        h.update(b"\x00")
        h.update(str(fb or "").strip().encode("utf-8", errors="replace"))
    return h.hexdigest()[:24]


def _normalize_proxy_urls(proxy_listen: str) -> tuple[str, str]:
    """Return (http_proxy_url_for_urllib, proxy_rule_for_electron)."""
    raw = str(proxy_listen or "").strip()
    if not raw:
        return "", ""
    if "://" in raw:
        low = raw.lower()
        if low.startswith(("http://", "https://")):
            return raw, raw
        if low.startswith("socks"):
            # urllib doesn't natively handle socks5://, Electron does
            return "", raw
        return "", ""
    url = f"http://{raw}"
    return url, url


def _safe_redact(text: str, cfg: dict | None = None, extra_secrets: list[str] | None = None) -> str:
    out = ZC.redact_secrets(str(text or ""), cfg)
    for sec in extra_secrets or []:
        s = str(sec or "").strip()
        if len(s) >= 6 and s in out:
            out = out.replace(s, "***")
    return out


def _read_first_line(stream: Any, timeout: float = 12.0) -> str:
    """Read one line from a subprocess pipe safely on Windows, macOS, and Linux."""
    q: queue.Queue[str] = queue.Queue(maxsize=1)

    def _reader() -> None:
        try:
            line = stream.readline()
            q.put(line or "")
        except Exception:
            q.put("")

    t = threading.Thread(target=_reader, daemon=True)
    t.start()
    try:
        return q.get(timeout=timeout)
    except queue.Empty:
        return ""


class AppVpnProxyManager:
    """Manages an optional app-local mixed HTTP/SOCKS5 proxy via zhora-standalone-host."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._tmp_dir: str = ""
        self._proxy_url: str = ""
        self._electron_proxy_url: str = ""
        self._fingerprint: str = ""
        self._gen: int = 0
        self._enabled: bool = False
        self._starting: bool = False
        self._protocol: str = ""
        self._server: str = ""
        self._node_count: int = 0
        self._error: str = ""

    def status(self) -> dict[str, Any]:
        with self._lock:
            alive = self._is_live_locked()
            proxy_url = self._proxy_url if alive else ""
            electron_url = self._electron_proxy_url if alive else ""
            return {
                "enabled": self._enabled,
                "active": bool(proxy_url or electron_url),
                "starting": self._starting,
                "proxy_url": proxy_url or electron_url,
                "protocol": self._protocol if alive else "",
                "server": self._server if alive else "",
                "node_count": self._node_count if alive else 0,
                "error": self._error,
            }

    def _is_live_locked(self) -> bool:
        if self._proc is not None:
            return self._proc.poll() is None
        return bool(self._proxy_url or self._electron_proxy_url)

    def get_proxy_url(self) -> str:
        """Return live HTTP(S) proxy URL for urllib, or empty string if inactive."""
        with self._lock:
            if not self._is_live_locked():
                return ""
            return self._proxy_url

    def _cleanup_resources(self, proc: subprocess.Popen[str] | None, tmp_dir: str) -> None:
        if proc is not None:
            try:
                if proc.stdin is not None:
                    proc.stdin.close()
            except Exception:
                pass
            if proc.poll() is None:
                try:
                    proc.wait(timeout=1.2)
                except Exception:
                    try:
                        proc.terminate()
                        proc.wait(timeout=1.5)
                    except Exception:
                        try:
                            proc.kill()
                        except Exception:
                            pass
            for s in (proc.stdout, proc.stderr):
                try:
                    if s is not None:
                        s.close()
                except Exception:
                    pass
        if tmp_dir:
            try:
                shutil.rmtree(tmp_dir, ignore_errors=True)
            except Exception:
                pass

    def stop(self) -> None:
        with self._lock:
            self._gen += 1
            proc = self._proc
            tmp_dir = self._tmp_dir
            self._proc = None
            self._tmp_dir = ""
            self._proxy_url = ""
            self._electron_proxy_url = ""
            self._fingerprint = ""
            self._enabled = False
            self._starting = False
            self._protocol = ""
            self._server = ""
            self._node_count = 0
            self._error = ""
        self._cleanup_resources(proc, tmp_dir)

    def sync(self, cfg: dict | None = None, *, blocking: bool = False) -> None:
        data = cfg if isinstance(cfg, dict) else ZC.load_config()
        st = data.get("station") or {}
        raw_cfg = str(st.get("vpn_config") or "").strip()
        enabled = bool(st.get("vpn_enabled", False) and raw_cfg)
        fallbacks = [str(x).strip() for x in (st.get("vpn_fallback_configs") or []) if str(x).strip()]

        if not enabled:
            self.stop()
            return

        fp = _make_fingerprint(raw_cfg, fallbacks)
        with self._lock:
            if self._fingerprint == fp and (self._starting or self._is_live_locked()):
                return
            self._gen += 1
            gen = self._gen
            old_proc = self._proc
            old_tmp = self._tmp_dir
            self._proc = None
            self._tmp_dir = ""
            self._proxy_url = ""
            self._electron_proxy_url = ""
            self._fingerprint = fp
            self._enabled = True
            self._starting = True
            self._error = ""
        self._cleanup_resources(old_proc, old_tmp)

        if blocking:
            self._start_worker(gen, raw_cfg, fallbacks, None, None)
        else:
            threading.Thread(
                target=self._start_worker,
                args=(gen, raw_cfg, fallbacks, None, None),
                daemon=True,
                name="zhora-app-vpn",
            ).start()

    def activate_resolved(
        self,
        source_config: str,
        primary_uri: str,
        fallback_uris: list[str] | None = None,
        *,
        blocking: bool = False,
    ) -> None:
        """Start proxy immediately using already-resolved URI(s) from /api/provision/vpn/test."""
        src = str(source_config or "").strip()
        pri = str(primary_uri or "").strip()
        if not pri:
            return
        fbs = [str(x).strip() for x in (fallback_uris or []) if str(x).strip()]
        fp = _make_fingerprint(src or pri, fbs if not src or src == pri else [])

        with self._lock:
            self._gen += 1
            gen = self._gen
            old_proc = self._proc
            old_tmp = self._tmp_dir
            self._proc = None
            self._tmp_dir = ""
            self._proxy_url = ""
            self._electron_proxy_url = ""
            self._fingerprint = fp
            self._enabled = True
            self._starting = True
            self._error = ""
        self._cleanup_resources(old_proc, old_tmp)

        if blocking:
            self._start_worker(gen, src or pri, [], pri, fbs)
        else:
            threading.Thread(
                target=self._start_worker,
                args=(gen, src or pri, [], pri, fbs),
                daemon=True,
                name="zhora-app-vpn",
            ).start()

    def _is_gen_current(self, gen: int) -> bool:
        with self._lock:
            return self._gen == gen

    def _spawn_proxy_process(
        self,
        host_bin: Path,
        primary_uri: str,
        fallback_uris: list[str],
        bind_addr: str,
    ) -> tuple[bool, subprocess.Popen[str] | None, str, dict[str, Any], str]:
        tmp_dir = tempfile.mkdtemp(prefix="zhora-app-vpn-")
        port = _pick_free_loopback_port()
        vpn_cfg: dict[str, Any] = {
            "enabled": True,
            "config": primary_uri,
            "proxy_listen": f"127.0.0.1:{port}",
        }
        if fallback_uris:
            vpn_cfg["fallback_configs"] = fallback_uris[:3]
        if bind_addr:
            vpn_cfg["bind_address"] = bind_addr
        cfg_path = Path(tmp_dir) / "config.json"
        cfg_path.write_text(
            json.dumps(
                {
                    "listen": f"127.0.0.1:{_pick_free_loopback_port()}",
                    "data_dir": tmp_dir,
                    "vpn": vpn_cfg,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        popen_kwargs: dict[str, Any] = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "bufsize": 1,
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            proc = subprocess.Popen(
                [str(host_bin), "--config", str(cfg_path), "--vpn-proxy-only", "--watch-stdin"],
                **popen_kwargs,
            )
        except Exception as exc:
            self._cleanup_resources(None, tmp_dir)
            return False, None, "", {}, str(exc)

        line = _read_first_line(proc.stdout, timeout=12.0)
        if not line:
            err_tail = ""
            try:
                if proc.poll() is not None and proc.stderr is not None:
                    err_tail = proc.stderr.read().strip()[:300]
            except Exception:
                pass
            self._cleanup_resources(proc, tmp_dir)
            return False, None, "", {}, err_tail or "proxy did not report ready"

        try:
            payload = json.loads(line.strip())
        except Exception:
            self._cleanup_resources(proc, tmp_dir)
            return False, None, "", {}, "invalid proxy startup response"

        if not payload.get("ok"):
            err_msg = str(payload.get("error") or "proxy startup failed")
            self._cleanup_resources(proc, tmp_dir)
            return False, None, "", payload, err_msg

        return True, proc, tmp_dir, payload, ""

    def _start_worker(
        self,
        gen: int,
        raw_cfg: str,
        raw_fallbacks: list[str],
        resolved_primary: str | None,
        resolved_fallbacks: list[str] | None,
    ) -> None:
        primary_uri = (resolved_primary or raw_cfg).strip()
        fallback_uris = list(resolved_fallbacks) if resolved_fallbacks is not None else list(raw_fallbacks)

        # Resolve subscription URL when not already resolved
        if resolved_primary is None:
            try:
                from provisioner import zhora_provisioner as ZPROV
                if ZPROV._looks_like_subscription_url(raw_cfg):
                    sub = ZPROV.resolve_vpn_subscription(raw_cfg)
                    if not sub.get("ok"):
                        if self._is_gen_current(gen):
                            with self._lock:
                                if self._gen == gen:
                                    self._starting = False
                                    self._error = _safe_redact(str(sub.get("error") or "Не удалось загрузить подписку VPN."), extra_secrets=[raw_cfg])
                        return
                    nodes = list(sub.get("nodes") or [])
                    best = sub.get("best") or (nodes[0] if nodes else {})
                    primary_uri = str(best.get("uri") or "").strip()
                    fallback_uris = ZPROV._pick_vpn_fallback_uris(nodes, primary_uri, max_fallbacks=3)
            except Exception as exc:
                if self._is_gen_current(gen):
                    with self._lock:
                        if self._gen == gen:
                            self._starting = False
                            self._error = _safe_redact(str(exc), extra_secrets=[raw_cfg])
                return

        if not self._is_gen_current(gen):
            return

        # Direct HTTP/HTTPS proxy URL requires no subprocess
        low = primary_uri.lower()
        if low.startswith(("http://", "https://")):
            parsed = urllib.parse.urlparse(primary_uri)
            with self._lock:
                if self._gen != gen:
                    return
                self._proxy_url = primary_uri
                self._electron_proxy_url = primary_uri
                self._protocol = parsed.scheme.lower()
                self._server = parsed.hostname or ""
                self._node_count = 1
                self._starting = False
                self._error = ""
            return

        host_bin = _locate_host_binary()
        if host_bin is None:
            with self._lock:
                if self._gen == gen:
                    self._starting = False
                    self._error = "Встроенный модуль VPN не найден."
            return

        # On Windows bind outbound sockets to the physical LAN IP (prevents routing loops
        # if a third-party TUN is briefly active). Never set bind_address on macOS/Linux.
        bind_addr = ""
        if os.name == "nt":
            try:
                bind_addr = (ZC.detect_lan_ip() or "").strip()
            except Exception:
                bind_addr = ""

        ok, proc, tmp_dir, payload, err_msg = self._spawn_proxy_process(host_bin, primary_uri, fallback_uris, bind_addr)
        if not ok and bind_addr and self._is_gen_current(gen):
            low_err = err_msg.lower()
            if any(k in low_err for k in ("bind:", "assign requested address", "wsabind")):
                ok, proc, tmp_dir, payload, err_msg = self._spawn_proxy_process(host_bin, primary_uri, fallback_uris, "")

        if not self._is_gen_current(gen):
            self._cleanup_resources(proc, tmp_dir)
            return

        if not ok or proc is None:
            with self._lock:
                if self._gen == gen:
                    self._starting = False
                    self._error = _safe_redact(err_msg or "Не удалось запустить встроенный VPN.", extra_secrets=[raw_cfg, primary_uri])
            return

        vpn_info = payload.get("vpn") if isinstance(payload.get("vpn"), dict) else {}
        proxy_listen = str(payload.get("proxy_listen") or vpn_info.get("proxy_listen") or "").strip()
        http_url, elec_url = _normalize_proxy_urls(proxy_listen)
        if not http_url and not elec_url:
            self._cleanup_resources(proc, tmp_dir)
            with self._lock:
                if self._gen == gen:
                    self._starting = False
                    self._error = "Встроенный VPN не вернул локальный адрес прокси."
            return

        with self._lock:
            if self._gen != gen:
                self._cleanup_resources(proc, tmp_dir)
                return
            self._proc = proc
            self._tmp_dir = tmp_dir
            self._proxy_url = http_url
            self._electron_proxy_url = elec_url
            self._protocol = str(vpn_info.get("protocol") or "")
            self._server = str(vpn_info.get("server") or "")
            self._node_count = int(vpn_info.get("node_count") or 1)
            self._starting = False
            self._error = ""


APP_VPN = AppVpnProxyManager()
atexit.register(APP_VPN.stop)


def open_url(
    req_or_url: str | urllib.request.Request,
    timeout: float = 15.0,
    *,
    prefer_proxy: bool | None = None,
    allow_proxy: bool = True,
):
    """Open a URL with smart routing through APP_VPN when active.

    - Loopback, private LAN IPs, and Yandex domains never use APP_VPN.
    - HTTPError (4xx/5xx) is always raised immediately without retrying another route.
    - When APP_VPN is inactive, POSIX uses standard urllib.request.urlopen untouched.
    """
    req = req_or_url if isinstance(req_or_url, urllib.request.Request) else urllib.request.Request(str(req_or_url))
    full_url = req.full_url if hasattr(req, "full_url") else str(req_or_url)
    host = (urllib.parse.urlparse(full_url).hostname or "").lower()

    ssl_ctx = _build_ssl_context()
    direct_handlers: list[Any] = [urllib.request.ProxyHandler({})]
    if ssl_ctx is not None:
        direct_handlers.append(urllib.request.HTTPSHandler(context=ssl_ctx))
    direct_opener = urllib.request.build_opener(*direct_handlers)

    def _open_default():
        if ssl_ctx is not None and os.name == "nt":
            try:
                return urllib.request.urlopen(req, timeout=timeout, context=ssl_ctx)
            except TypeError:
                pass
        return urllib.request.urlopen(req, timeout=timeout)

    def _open_no_app_proxy():
        if os.name != "nt":
            return urllib.request.urlopen(req, timeout=timeout)
        try:
            has_sys_proxy = bool(urllib.request.getproxies())
        except Exception:
            has_sys_proxy = False
        if not has_sys_proxy:
            return _open_default()
        attempts = (_open_default, lambda: direct_opener.open(req, timeout=timeout))
        if _is_local_proxy_closed():
            attempts = (lambda: direct_opener.open(req, timeout=timeout), _open_default)
        last_exc: Exception | None = None
        for fn in attempts:
            try:
                return fn()
            except urllib.error.HTTPError:
                raise
            except (urllib.error.URLError, OSError) as exc:
                last_exc = exc
        assert last_exc is not None
        raise last_exc

    if not allow_proxy or _is_never_proxy_host(host):
        return _open_no_app_proxy()

    proxy_url = APP_VPN.get_proxy_url()
    if not proxy_url:
        return _open_no_app_proxy()

    proxy_handlers: list[Any] = [
        urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url}),
    ]
    if ssl_ctx is not None:
        proxy_handlers.append(urllib.request.HTTPSHandler(context=ssl_ctx))
    proxy_opener = urllib.request.build_opener(*proxy_handlers)

    use_proxy_first = prefer_proxy if prefer_proxy is not None else _is_prefer_proxy_host(host)
    if use_proxy_first:
        route_order = (
            lambda: proxy_opener.open(req, timeout=timeout),
            lambda: direct_opener.open(req, timeout=min(timeout, 8.0)),
        )
    else:
        route_order = (
            lambda: direct_opener.open(req, timeout=min(timeout, 8.0)),
            lambda: proxy_opener.open(req, timeout=timeout),
        )

    last_exc: Exception | None = None
    for fn in route_order:
        try:
            return fn()
        except urllib.error.HTTPError:
            raise
        except (urllib.error.URLError, OSError) as exc:
            last_exc = exc
    assert last_exc is not None
    raise last_exc
