#!/usr/bin/env python3
"""Automatic home-router DNS configurator with safe snapshot/restore.

Supports browser-free setup for the most common routers in Russia:
- D-Link Russia (dsysinit/anweb JSON-RPC at /login? + /cpe or /jsonrpc)
- Keenetic (NDMS RCI REST API at /auth + /rci/)
- Xiaomi / Redmi (MiWiFi LuCI API at /cgi-bin/luci/api/...)

Credentials are kept strictly in memory only while the temporary DNS override is
active and are never written to disk. Only the original DNS snapshot metadata is
persisted in router_dns_backup.json so restore stays safe across retries.
"""
from __future__ import annotations

import hashlib
import http.cookiejar
import ipaddress
import json
import os
import random
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

AUTO_DNS_BRANDS = frozenset({"dlink", "keenetic", "xiaomi"})
_BRAND_LABELS = {
    "dlink": "D-Link",
    "keenetic": "Keenetic",
    "xiaomi": "Xiaomi / Redmi",
}
_DLINK_DHCP_PREFIX = "Device.Network.Server.DHCP.1.DHCPv4."


def _is_ipv4(value: str) -> bool:
    try:
        ipaddress.IPv4Address((value or "").strip())
        return True
    except ipaddress.AddressValueError:
        return False


def _http_json_request(
    url: str,
    *,
    method: str = "GET",
    payload: Any = None,
    headers: dict[str, str] | None = None,
    timeout: float = 6.0,
    opener: urllib.request.OpenerDirector | None = None,
) -> tuple[int, dict[str, str], Any]:
    hdrs = {"Accept": "application/json"}
    if headers:
        hdrs.update(headers)
    data = None
    if payload is not None:
        if isinstance(payload, (bytes, bytearray)):
            data = bytes(payload)
        elif isinstance(payload, str):
            data = payload.encode("utf-8")
        else:
            data = json.dumps(payload).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    fn = opener.open if opener is not None else urllib.request.urlopen
    try:
        with fn(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            code = int(getattr(resp, "status", 200))
            rhdrs = {k.lower(): v for k, v in resp.headers.items()}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
        code = int(exc.code)
        rhdrs = {k.lower(): v for k, v in (exc.headers.items() if exc.headers else [])}
    parsed: Any = None
    if raw.strip():
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            parsed = raw
    return code, rhdrs, parsed


class DLinkJsonRpcDriver:
    """D-Link Russia (dsysinit/anweb) JSON-RPC DNS driver."""

    _RPC_ENDPOINTS = ("/cpe", "/jsonrpc")

    def __init__(self, timeout: float = 6.0, port: int = 80):
        self._timeout = timeout
        self._port = int(port or 80)
        self._seq = 1
        self._endpoint: str | None = None

    def _base_url(self, router_ip: str) -> str:
        return f"http://{router_ip}" if self._port == 80 else f"http://{router_ip}:{self._port}"

    def _next_id(self) -> int:
        val = self._seq
        self._seq += 1
        return val

    def _login(self, router_ip: str, username: str, password: str) -> str:
        url = f"{self._base_url(router_ip)}/login?"
        body = {
            "login": urllib.parse.quote(username, safe=""),
            "password": password,
            "staysigned": False,
        }
        code, _hdrs, data = _http_json_request(url, method="POST", payload=body, timeout=self._timeout)
        if code >= 400 and not isinstance(data, dict):
            raise RuntimeError(f"Роутер D-Link отклонил вход (HTTP {code}). Проверь логин и пароль.")
        if not isinstance(data, dict):
            raise RuntimeError("Неожиданный ответ роутера D-Link при входе.")
        err = data.get("error")
        if err:
            ban = err.get("banTimeRemain") if isinstance(err, dict) else None
            if ban:
                raise RuntimeError(f"Слишком много попыток входа. Подожди {int(ban)} сек и попробуй снова.")
            raise RuntimeError("Неверный логин или пароль от роутера D-Link.")
        res = data.get("result") or {}
        token = str(res.get("AccessToken") or "").strip()
        if not token:
            raise RuntimeError("Роутер D-Link не выдал токен сессии. Проверь логин и пароль.")
        return token

    def _rpc(self, router_ip: str, token: str, method: str, params: dict[str, Any]) -> Any:
        endpoints = (self._endpoint,) if self._endpoint else self._RPC_ENDPOINTS
        last_err = "Не удалось получить корректный ответ D-Link RPC."
        for ep in endpoints:
            url = f"{self._base_url(router_ip)}{ep}"
            req = {
                "jsonrpc": "2.0",
                "method": method,
                "params": params,
                "id": self._next_id(),
            }
            code, hdrs, data = _http_json_request(
                url,
                method="POST",
                payload=req,
                headers={"Cookie": f"DMSD-Access-Token={token}"},
                timeout=self._timeout,
            )
            if code in (401, 403):
                raise RuntimeError("Сессия D-Link отклонена (проверь логин и пароль роутера).")
            if isinstance(data, dict) and ("result" in data or "error" in data):
                self._endpoint = ep
                if data.get("error"):
                    err = data["error"]
                    err_code = err.get("code") if isinstance(err, dict) else None
                    msg = err.get("message") if isinstance(err, dict) else str(err)
                    if err_code == 10003:
                        raise RuntimeError("Сессия D-Link отклонена (Access denied). Проверь логин и пароль роутера.")
                    raise RuntimeError(f"Ошибка D-Link RPC ({method}): {msg}")
                return data.get("result")
            ct = (hdrs.get("content-type") or "unknown").split(";")[0].strip()
            last_err = f"Некорректный ответ D-Link {ep} (HTTP {code}, {ct})."
        raise RuntimeError(last_err)

    def _read_dhcp_v4(self, router_ip: str, token: str) -> dict[str, Any]:
        res = self._rpc(
            router_ip,
            token,
            "GetParameterValues",
            {"ParameterNames": [_DLINK_DHCP_PREFIX], "IgnoreAccessError": True},
        )
        plist = (res or {}).get("ParameterList") if isinstance(res, dict) else []
        if not plist:
            raise RuntimeError("Роутер D-Link не вернул настройки DHCPv4 (неподдерживаемая прошивка). Настрой DNS вручную.")
        dns_mode = "Default"
        dns_source = ""
        servers: dict[str, str] = {}
        srv_prefix = _DLINK_DHCP_PREFIX + "DNSServers."
        for item in plist or []:
            if not isinstance(item, dict):
                continue
            name = str(item.get("Name") or "")
            val = item.get("Value")
            if name == _DLINK_DHCP_PREFIX + "DNSMode" and val is not None:
                dns_mode = str(val)
            elif name == _DLINK_DHCP_PREFIX + "DNSSource" and val is not None:
                dns_source = str(val)
            elif name.startswith(srv_prefix) and name.endswith(".IPAddress"):
                mid = name[len(srv_prefix) : -len(".IPAddress")]
                if mid and "." not in mid and val is not None:
                    servers[mid] = str(val)
        return {"dns_mode": dns_mode, "dns_source": dns_source, "servers": servers}

    @staticmethod
    def _sort_inst_keys(servers: dict[str, str]) -> list[str]:
        return sorted(servers.keys(), key=lambda k: (0, int(k)) if k.isdigit() else (1, k))

    def apply_dns(self, router_ip: str, username: str, password: str, pc_ip: str) -> dict[str, Any]:
        token = self._login(router_ip, username, password)
        snap = self._read_dhcp_v4(router_ip, token)

        srv_diff: dict[str, Any] = {}
        keys = self._sort_inst_keys(snap["servers"])
        if keys:
            first_key = keys[0]
            if snap["servers"].get(first_key) != pc_ip:
                srv_diff[first_key] = {"IPAddress": pc_ip}
            for extra in keys[1:]:
                srv_diff[f"-{extra}"] = {}
        else:
            srv_diff["+1"] = {"IPAddress": pc_ip}

        dhcp_diff: dict[str, Any] = {}
        if snap["dns_mode"] != "None":
            dhcp_diff["DNSMode"] = "None"
        if snap["dns_source"] != "":
            dhcp_diff["DNSSource"] = ""
        if srv_diff:
            dhcp_diff["DNSServers"] = srv_diff
        if dhcp_diff:
            diff = {"Device": {"Network": {"Server": {"DHCP": {"1": {"DHCPv4": dhcp_diff}}}}}}
            self._rpc(router_ip, token, "ApplyDifference", {"ConfigDifference": diff, "NeedSaveConfig": True})
        return {
            "ok": True,
            "snapshot": snap,
            "message": f"DNS на D-Link переключён на {pc_ip}.",
        }

    def restore_dns(self, router_ip: str, username: str, password: str, snapshot: dict[str, Any]) -> dict[str, Any]:
        token = self._login(router_ip, username, password)
        current = self._read_dhcp_v4(router_ip, token)
        cur_keys = self._sort_inst_keys(current["servers"])

        orig_mode = str(snapshot.get("dns_mode") or "Default")
        orig_source = str(snapshot.get("dns_source") or "")
        orig_servers = snapshot.get("servers") or {}

        srv_diff: dict[str, Any] = {f"-{k}": {} for k in cur_keys}
        if orig_mode == "None":
            saved_ips = [orig_servers[k] for k in self._sort_inst_keys(orig_servers) if orig_servers.get(k)]
            for idx, ip in enumerate(saved_ips, start=1):
                srv_diff[f"+{idx}"] = {"IPAddress": ip}

        dhcp_diff: dict[str, Any] = {}
        if current["dns_mode"] != orig_mode:
            dhcp_diff["DNSMode"] = orig_mode
        if current["dns_source"] != orig_source:
            dhcp_diff["DNSSource"] = orig_source
        if srv_diff:
            dhcp_diff["DNSServers"] = srv_diff
        if dhcp_diff:
            diff = {"Device": {"Network": {"Server": {"DHCP": {"1": {"DHCPv4": dhcp_diff}}}}}}
            self._rpc(router_ip, token, "ApplyDifference", {"ConfigDifference": diff, "NeedSaveConfig": True})
        return {"ok": True, "message": "Настройки DNS на D-Link возвращены."}


class KeeneticRciDriver:
    """Keenetic NDMS RCI REST API driver."""

    def __init__(self, timeout: float = 6.0, port: int = 80):
        self._timeout = timeout
        self._port = int(port or 80)

    def _base_url(self, router_ip: str) -> str:
        return f"http://{router_ip}" if self._port == 80 else f"http://{router_ip}:{self._port}"

    def _make_opener(self) -> urllib.request.OpenerDirector:
        jar = http.cookiejar.CookieJar()
        return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

    def _login(self, opener: urllib.request.OpenerDirector, router_ip: str, username: str, password: str) -> None:
        auth_url = f"{self._base_url(router_ip)}/auth"
        code, hdrs, _data = _http_json_request(auth_url, method="GET", timeout=self._timeout, opener=opener)
        if code == 200:
            return
        if code != 401:
            raise RuntimeError(f"Keenetic /auth вернул HTTP {code}.")
        realm = hdrs.get("x-ndm-realm") or ""
        challenge = hdrs.get("x-ndm-challenge") or ""
        if not realm or not challenge:
            raise RuntimeError("Keenetic не прислал параметры авторизации (X-NDM-Realm/Challenge).")
        md5_hex = hashlib.md5(f"{username}:{realm}:{password}".encode("utf-8")).hexdigest()
        sha_hex = hashlib.sha256(f"{challenge}{md5_hex}".encode("utf-8")).hexdigest()
        pcode, _phdrs, _pdata = _http_json_request(
            auth_url,
            method="POST",
            payload={"login": username, "password": sha_hex},
            timeout=self._timeout,
            opener=opener,
        )
        if pcode in (401, 403):
            raise RuntimeError("Неверный логин или пароль от роутера Keenetic.")
        if pcode >= 400:
            raise RuntimeError(f"Ошибка входа на Keenetic (HTTP {pcode}).")

    def apply_dns(self, router_ip: str, username: str, password: str, pc_ip: str) -> dict[str, Any]:
        opener = self._make_opener()
        self._login(opener, router_ip, username, password)
        base = self._base_url(router_ip)
        pool = "_WEBADMIN"
        code, _hdrs, cur = _http_json_request(
            f"{base}/rci/ip/dhcp/pool/{pool}",
            method="GET",
            timeout=self._timeout,
            opener=opener,
        )
        if code == 404 or not isinstance(cur, dict):
            pcode_all, _ph_all, pools = _http_json_request(
                f"{base}/rci/ip/dhcp/pool",
                method="GET",
                timeout=self._timeout,
                opener=opener,
            )
            if pcode_all < 400 and isinstance(pools, dict) and pools:
                pool = next(iter(pools.keys()))
                cur = pools[pool]
                code = pcode_all
        if code >= 400 or not isinstance(cur, dict):
            raise RuntimeError(f"Не удалось прочитать DHCP-пул Keenetic (HTTP {code}).")
        orig_dns = cur.get("dns")
        snap_dns = list(orig_dns) if isinstance(orig_dns, list) else ([orig_dns] if isinstance(orig_dns, str) and orig_dns else [])
        snapshot = {"pool": pool, "dns": snap_dns}

        cmds = [
            {"ip": {"dhcp": {"pool": {pool: {"dns": [pc_ip]}}}}},
            {"system": {"configuration": {"save": {}}}},
        ]
        pcode, _phdrs, _pdata = _http_json_request(
            f"{base}/rci/",
            method="POST",
            payload=cmds,
            timeout=self._timeout,
            opener=opener,
        )
        if pcode >= 400:
            raise RuntimeError(f"Keenetic не принял новый DNS (HTTP {pcode}).")
        return {
            "ok": True,
            "snapshot": snapshot,
            "message": f"DNS на Keenetic переключён на {pc_ip}.",
        }

    def restore_dns(self, router_ip: str, username: str, password: str, snapshot: dict[str, Any]) -> dict[str, Any]:
        opener = self._make_opener()
        self._login(opener, router_ip, username, password)
        base = self._base_url(router_ip)
        pool = str(snapshot.get("pool") or "_WEBADMIN")
        saved_dns = snapshot.get("dns") or []
        dns_cmd: Any = list(saved_dns) if saved_dns else {"no": True}
        cmds = [
            {"ip": {"dhcp": {"pool": {pool: {"dns": dns_cmd}}}}},
            {"system": {"configuration": {"save": {}}}},
        ]
        pcode, _phdrs, _pdata = _http_json_request(
            f"{base}/rci/",
            method="POST",
            payload=cmds,
            timeout=self._timeout,
            opener=opener,
        )
        if pcode >= 400:
            raise RuntimeError(f"Не удалось вернуть DNS на Keenetic (HTTP {pcode}).")
        return {"ok": True, "message": "Настройки DNS на Keenetic возвращены."}


class XiaomiLuciDriver:
    """Xiaomi / Redmi MiWiFi LuCI API driver."""

    def __init__(self, timeout: float = 6.0, port: int = 80):
        self._timeout = timeout
        self._port = int(port or 80)

    def _base_url(self, router_ip: str) -> str:
        return f"http://{router_ip}" if self._port == 80 else f"http://{router_ip}:{self._port}"

    def _login(self, router_ip: str, username: str, password: str) -> str:
        nonce = f"0_{int(time.time())}_{random.randint(1000, 9999)}"
        form = urllib.parse.urlencode(
            {"username": username or "admin", "password": password, "logtype": "2", "nonce": nonce}
        ).encode("utf-8")
        code, _hdrs, data = _http_json_request(
            f"{self._base_url(router_ip)}/cgi-bin/luci/api/xqsystem/login",
            method="POST",
            payload=form,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=self._timeout,
        )
        if not isinstance(data, dict) or data.get("code") != 0 or not data.get("token"):
            raise RuntimeError(f"Неверный пароль или несовместимая прошивка Xiaomi/Redmi (HTTP {code}).")
        return str(data["token"])

    def apply_dns(self, router_ip: str, username: str, password: str, pc_ip: str) -> dict[str, Any]:
        token = self._login(router_ip, username, password)
        base = f"{self._base_url(router_ip)}/cgi-bin/luci/;stok={token}/api/xqnetwork"
        code, _hdrs, cur = _http_json_request(f"{base}/lan_dhcp", method="GET", timeout=self._timeout)
        if code >= 400 or not isinstance(cur, dict) or cur.get("code") not in (0, None):
            raise RuntimeError(f"Не удалось прочитать DHCP на Xiaomi/Redmi (HTTP {code}).")
        info = cur.get("info") if isinstance(cur.get("info"), dict) else cur
        snapshot = {
            "start": str(info.get("start") or ""),
            "end": str(info.get("end") or ""),
            "leasetime": str(info.get("leasetime") or "12h"),
            "ignore": str(info.get("ignore") or "0"),
            "dns1": str(info.get("dns1") or ""),
            "dns2": str(info.get("dns2") or ""),
        }
        form_data = dict(snapshot)
        form_data["dns1"] = pc_ip
        form_data["dns2"] = ""
        pcode, _phdrs, pdata = _http_json_request(
            f"{base}/set_lan_dhcp",
            method="POST",
            payload=urllib.parse.urlencode(form_data).encode("utf-8"),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=self._timeout,
        )
        if pcode >= 400 or (isinstance(pdata, dict) and pdata.get("code") not in (0, None)):
            raise RuntimeError(f"Xiaomi/Redmi не принял новый DNS (HTTP {pcode}).")
        return {
            "ok": True,
            "snapshot": snapshot,
            "message": f"DNS на Xiaomi / Redmi переключён на {pc_ip}.",
        }

    def restore_dns(self, router_ip: str, username: str, password: str, snapshot: dict[str, Any]) -> dict[str, Any]:
        token = self._login(router_ip, username, password)
        base = f"{self._base_url(router_ip)}/cgi-bin/luci/;stok={token}/api/xqnetwork"
        form_data = {
            "start": str(snapshot.get("start") or ""),
            "end": str(snapshot.get("end") or ""),
            "leasetime": str(snapshot.get("leasetime") or "12h"),
            "ignore": str(snapshot.get("ignore") or "0"),
            "dns1": str(snapshot.get("dns1") or ""),
            "dns2": str(snapshot.get("dns2") or ""),
        }
        pcode, _phdrs, pdata = _http_json_request(
            f"{base}/set_lan_dhcp",
            method="POST",
            payload=urllib.parse.urlencode(form_data).encode("utf-8"),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=self._timeout,
        )
        if pcode >= 400 or (isinstance(pdata, dict) and pdata.get("code") not in (0, None)):
            raise RuntimeError(f"Не удалось вернуть DNS на Xiaomi/Redmi (HTTP {pcode}).")
        return {"ok": True, "message": "Настройки DNS на Xiaomi / Redmi возвращены."}


def _make_driver(brand: str):
    b = (brand or "").strip().lower()
    if b == "dlink":
        return DLinkJsonRpcDriver()
    if b == "keenetic":
        return KeeneticRciDriver()
    if b == "xiaomi":
        return XiaomiLuciDriver()
    return None


class RouterDnsManager:
    """Thread-safe manager for automatic router DNS apply and safe restore."""

    def __init__(self, work_dir: Path | str, driver_factory=_make_driver):
        self._work_dir = Path(work_dir)
        self._backup_path = self._work_dir / "router_dns_backup.json"
        self._driver_factory = driver_factory
        self._lock = threading.Lock()
        self._mem_creds: tuple[str, str] | None = None

    def _read_backup(self) -> dict[str, Any] | None:
        if not self._backup_path.is_file():
            return None
        try:
            data = json.loads(self._backup_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except (OSError, json.JSONDecodeError):
            return None

    def _write_backup(self, data: dict[str, Any]) -> None:
        self._work_dir.mkdir(parents=True, exist_ok=True)
        # Never persist password in backup file.
        clean = {
            "brand": str(data.get("brand") or ""),
            "router_ip": str(data.get("router_ip") or ""),
            "pc_ip": str(data.get("pc_ip") or ""),
            "snapshot": data.get("snapshot") or {},
            "applied_at": float(data.get("applied_at") or time.time()),
        }
        tmp = self._backup_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(clean, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, self._backup_path)

    def _remove_backup(self) -> None:
        try:
            self._backup_path.unlink(missing_ok=True)
        except OSError:
            pass

    def _status_unlocked(
        self,
        router_ip: str = "",
        pc_ip: str = "",
        router_info: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        backup = self._read_backup()
        info = router_info or {}
        brand = str(info.get("brand") or (backup or {}).get("brand") or "other").strip().lower()
        rip = str(router_ip or info.get("router_ip") or (backup or {}).get("router_ip") or "").strip()
        label = str(info.get("label") or _BRAND_LABELS.get(brand) or "Роутер")
        supported = brand in AUTO_DNS_BRANDS
        has_backup = backup is not None
        return {
            "ok": True,
            "supported": supported,
            "brand": brand,
            "label": label,
            "router_ip": rip,
            "pc_ip": str(pc_ip or (backup or {}).get("pc_ip") or "").strip(),
            "applied": has_backup,
            "applied_pc_ip": str((backup or {}).get("pc_ip") or "") if backup else "",
            "has_backup": has_backup,
            "can_auto_restore": has_backup and (self._mem_creds is not None),
        }

    def status(
        self,
        router_ip: str = "",
        pc_ip: str = "",
        router_info: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            return self._status_unlocked(router_ip=router_ip, pc_ip=pc_ip, router_info=router_info)

    def apply(
        self,
        router_ip: str,
        brand: str,
        username: str,
        password: str,
        pc_ip: str,
    ) -> dict[str, Any]:
        rip = (router_ip or "").strip()
        pip = (pc_ip or "").strip()
        b = (brand or "").strip().lower()
        user = (username or "").strip() or "admin"
        pwd = password if password is not None else ""

        if not _is_ipv4(rip):
            return {"ok": False, "error": "Не удалось определить IP роутера."}
        if not _is_ipv4(pip):
            return {"ok": False, "error": "Не удалось определить IP этого компьютера."}
        driver = self._driver_factory(b)
        if driver is None:
            return {"ok": False, "error": "Авто-настройка для этой марки роутера пока не поддерживается."}

        with self._lock:
            existing = self._read_backup()
            try:
                res = driver.apply_dns(rip, user, pwd, pip)
            except Exception as exc:
                return {"ok": False, "error": str(exc)}
            if not res.get("ok"):
                return {"ok": False, "error": str(res.get("error") or "Не удалось настроить роутер.")}

            # Preserve the original pre-change snapshot if user applies twice before restoring.
            if existing and existing.get("brand") == b and existing.get("router_ip") == rip:
                snap = existing.get("snapshot") or res.get("snapshot") or {}
            else:
                snap = res.get("snapshot") or {}
            self._write_backup(
                {
                    "brand": b,
                    "router_ip": rip,
                    "pc_ip": pip,
                    "snapshot": snap,
                    "applied_at": time.time(),
                }
            )
            self._mem_creds = (user, pwd)
            st = self._status_unlocked(
                router_ip=rip,
                pc_ip=pip,
                router_info={"brand": b, "label": _BRAND_LABELS.get(b, b), "router_ip": rip},
            )
            return {"ok": True, "message": res.get("message") or f"DNS переключён на {pip}.", "status": st}

    def restore(
        self,
        router_ip: str = "",
        username: str = "",
        password: str = "",
    ) -> dict[str, Any]:
        with self._lock:
            backup = self._read_backup()
            if not backup:
                st = self._status_unlocked(router_ip=router_ip)
                return {"ok": True, "message": "Откат DNS не требуется.", "status": st}

            b = str(backup.get("brand") or "").strip().lower()
            rip = str(router_ip or backup.get("router_ip") or "").strip()
            driver = self._driver_factory(b)
            if driver is None:
                return {"ok": False, "error": "Неизвестная марка роутера в резервной копии DNS."}

            if password:
                creds = ((username or "").strip() or "admin", password)
            elif self._mem_creds is not None:
                creds = self._mem_creds
            else:
                return {
                    "ok": False,
                    "needs_credentials": True,
                    "error": "Приложение было перезапущено — введи логин и пароль роутера, чтобы вернуть DNS.",
                }

            try:
                res = driver.restore_dns(rip, creds[0], creds[1], backup.get("snapshot") or {})
            except Exception as exc:
                return {"ok": False, "error": str(exc)}
            if not res.get("ok"):
                return {"ok": False, "error": str(res.get("error") or "Не удалось вернуть DNS.")}

            self._remove_backup()
            self._mem_creds = None
            st = self._status_unlocked(
                router_ip=rip,
                router_info={"brand": b, "label": _BRAND_LABELS.get(b, b), "router_ip": rip},
            )
            return {"ok": True, "message": res.get("message") or "Настройки DNS возвращены.", "status": st}
