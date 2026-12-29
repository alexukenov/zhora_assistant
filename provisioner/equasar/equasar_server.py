#!/usr/bin/env python3
"""
equasar_server.py — Кроссплатформенный локальный сервер eQuasar (Linux / Windows / macOS)
Имитирует сервер активации Яндекса, отдавая Станции Лайт команду на включение постоянного ADB
или манифест даунгрейда на уязвимую прошивку.
Работает на портах 80 (HTTP) и 443 (HTTPS) с встроенными сертификатами eMudhra.
"""

import errno
import http.server
import ssl
import sys
import os
import threading
import socketserver
import argparse
import socket
import struct
import http.client
import json
import time
import urllib.request
import urllib.parse

# Windows-консоль по умолчанию cp1251 — принудительно UTF-8, иначе падаем на «←»/«→»
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

_EQUASAR_LOG_FH = None


def _bootstrap_cli_overrides(argv):
    """Apply UAC-safe CLI overrides before BASE_DIR/LOG_DIR/LOCAL_IP are computed."""
    global _EQUASAR_LOG_FH
    flag_to_env = {
        "--work-dir": "EQUASAR_WORK_DIR",
        "--local-ip": "EQUASAR_LOCAL_IP",
        "--run-id": "EQUASAR_RUN_ID",
        "--parent-pid": "EQUASAR_PARENT_PID",
    }
    log_file = ""
    i = 0
    while i < len(argv):
        tok = str(argv[i])
        val = None
        key = tok
        if "=" in tok and tok.startswith("--"):
            key, val = tok.split("=", 1)
        elif tok in flag_to_env or tok == "--log-file":
            if i + 1 < len(argv):
                val = str(argv[i + 1])
                i += 1
        if val is not None:
            if key in flag_to_env and val.strip():
                os.environ[flag_to_env[key]] = val.strip()
            elif key == "--log-file" and val.strip():
                log_file = val.strip()
        i += 1
    if log_file:
        try:
            parent = os.path.dirname(log_file)
            if parent:
                os.makedirs(parent, exist_ok=True)
            fh = open(log_file, "a", encoding="utf-8", errors="replace", buffering=1)
            _EQUASAR_LOG_FH = fh
            sys.stdout = fh
            sys.stderr = fh
        except OSError:
            pass


_bootstrap_cli_overrides(sys.argv[1:])

UPSTREAM_HOST = "quasar.yandex.net"


def _parse_dns_first_a(resp, mine=None):
    """Return the first valid public IPv4 A record from a raw DNS UDP response."""
    if not resp or len(resp) < 12:
        return None
    mine = mine or set()
    try:
        qdcount = int.from_bytes(resp[4:6], "big")
        ancount = int.from_bytes(resp[6:8], "big")
        pos = 12
        n = len(resp)

        def _skip_name(offset):
            while offset < n:
                length = resp[offset]
                if length == 0:
                    return offset + 1
                if (length & 0xC0) == 0xC0:
                    if offset + 1 >= n:
                        return -1
                    return offset + 2
                if length & 0xC0:
                    return -1
                offset += 1 + length
            return -1

        for _ in range(qdcount):
            pos = _skip_name(pos)
            if pos < 0 or pos + 4 > n:
                return None
            pos += 4

        for _ in range(ancount):
            pos = _skip_name(pos)
            if pos < 0 or pos + 10 > n:
                return None
            rtype = int.from_bytes(resp[pos:pos + 2], "big")
            rclass = int.from_bytes(resp[pos + 2:pos + 4], "big")
            rdlen = int.from_bytes(resp[pos + 8:pos + 10], "big")
            pos += 10
            if pos + rdlen > n:
                return None
            if rtype == 1 and rclass == 1 and rdlen == 4:
                ip = socket.inet_ntoa(resp[pos:pos + 4])
                if ip and ip not in mine and not _is_vpn_or_virtual_ip(ip):
                    return ip
            pos += rdlen
    except Exception:
        return None
    return None


def real_ip(host=UPSTREAM_HOST):
    """Настоящий IP: DoH -> системный DNS -> известный адрес (свой IP не отдаём)."""
    # LOCAL_IP может быть дополнительным адресом интерфейса: gethostbyname_ex его не видит
    mine = set(local_ips()) if "local_ips" in globals() else set()
    if "LOCAL_IP" in globals():
        mine.add(LOCAL_IP)
    if sys.platform == "darwin":
        fwd = globals().get("_dns_forward")
        if callable(fwd) and host:
            try:
                labels = b"".join(bytes([len(p)]) + p.encode("ascii") for p in str(host).strip(".").split(".") if p)
                if labels:
                    query = b"\x00\x01\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00" + labels + b"\x00\x00\x01\x00\x01"
                    resp = fwd(query)
                    ip = _parse_dns_first_a(resp, mine=mine)
                    if ip:
                        return ip
            except Exception:
                pass
    try:
        u = "https://dns.google/resolve?name=%s&type=A" % host
        d = json.loads(urllib.request.urlopen(u, timeout=5).read())
        for a in d.get("Answer", []):
            ip = a.get("data")
            if a.get("type") == 1 and ip and ip not in mine:
                if sys.platform == "darwin" and _is_vpn_or_virtual_ip(ip):
                    continue
                return ip
    except Exception:
        pass
    try:
        ip = socket.gethostbyname(host)
        if ip and ip not in mine:
            if not (sys.platform == "darwin" and _is_vpn_or_virtual_ip(ip)):
                return ip
    except Exception:
        pass
    return "213.180.193.230"


class PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, host, ip, **kw):
        super().__init__(host, **kw)
        self._ip = ip

    def connect(self):
        port = self.port or 443
        raw_sock = None
        if sys.platform == "darwin" and self._ip and not _is_private_lan_ip(self._ip) and not self._ip.startswith("127."):
            ifidx_fn = globals().get("_darwin_lan_ifindex")
            ifidx = ifidx_fn() if callable(ifidx_fn) else 0
            if ifidx > 0:
                try:
                    cand = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    cand.setsockopt(socket.IPPROTO_IP, _DARWIN_IP_BOUND_IF, struct.pack("I", ifidx))
                    if self.timeout is not None:
                        cand.settimeout(self.timeout)
                    cand.connect((self._ip, port))
                    raw_sock = cand
                except OSError:
                    try:
                        cand.close()
                    except OSError:
                        pass
                    raw_sock = None
        if raw_sock is None:
            raw_sock = socket.create_connection((self._ip, port), self.timeout)
        self.sock = self._context.wrap_socket(raw_sock, server_hostname=self.host)

SYNC_INFO_PAYLOAD = b'{"status":"ok","config":{"account_config":{"spotter":"alisa"},"device_config":{"name":"quasar"},"system_config":{"adbd":{"remoteActivation":true,"network":true,"fullDurationMs":31536000000}},"adbd":{"remoteActivation":true,"network":true,"fullDurationMs":31536000000}},"subscription":{"mode":"transaction"}}'

NO_UPDATE_PAYLOAD = b'{"hasUpdate":false}'

BASE_DIR = os.environ.get("EQUASAR_WORK_DIR") or os.path.dirname(os.path.abspath(__file__))


def _is_vpn_or_virtual_ip(ip):
    """Отсекаем loopback, link-local, fake-IP VPN (198.18/15), sing-box/Happ TUN (172.18–19.0.1) и CGNAT (100.64/10)."""
    if not ip:
        return True
    if ip.startswith(("127.", "169.254.", "198.18.", "198.19.")):
        return True
    if os.name == "nt" and ip in ("172.18.0.1", "172.19.0.1"):
        return True
    if ip.startswith("100."):
        try:
            second = int(ip.split(".")[1])
            if 64 <= second <= 127:
                return True
        except Exception:
            pass
    if sys.platform == "darwin":
        try:
            first = int(ip.split(".", 1)[0])
            if first >= 240:
                return True
        except Exception:
            pass
    return False


def _is_private_lan_ip(ip):
    if not ip or _is_vpn_or_virtual_ip(ip):
        return False
    if ip.startswith(("192.168.", "10.")):
        return True
    if ip.startswith("172."):
        try:
            second = int(ip.split(".")[1])
            return 16 <= second <= 31
        except Exception:
            return False
    return False


def _local_ip():
    """IP этой машины в локалке — чтобы колонка могла скачать прошивку с нас."""
    env_ip = os.environ.get("EQUASAR_LOCAL_IP", "").strip()
    if env_ip and not _is_vpn_or_virtual_ip(env_ip):
        return env_ip
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        if not _is_vpn_or_virtual_ip(ip):
            return ip
    except Exception:
        pass
    return "127.0.0.1"


def _find_ota():
    """Ищем образ прошивки и метаданные в firmware/ (модель может быть любой)."""
    import glob
    d = os.path.join(BASE_DIR, "firmware")
    zips = sorted(glob.glob(os.path.join(d, "*.zip")))
    meta = {}
    try:
        meta = json.load(open(os.path.join(d, "manifest.json"), encoding="utf-8"))
    except Exception:
        pass
    if not zips:
        return None, meta
    # если в манифесте указан filename — берём его, иначе самый свежий по имени
    want = meta.get("filename")
    path = os.path.join(d, want) if want and os.path.exists(os.path.join(d, want)) else zips[-1]
    return path, meta


OTA_FILE, OTA_META = _find_ota()
_OTA_NAME = os.path.basename(OTA_FILE) if OTA_FILE else ""


def _guess_platform(name):
    """Платформа по имени файла прошивки.

    0.x  -> yandexmicro (Лайт 1)
    1.3x -> yandexmini  (Мини 1)
    иначе 1.x -> yandexstation
    """
    b = os.path.basename(name or "")
    if b.startswith("0."):
        return "yandexmicro"
    if b.startswith("1.3"):
        return "yandexmini"
    return "yandexstation"


MIRROR_URL = os.environ.get("MIRROR_URL", "http://144.76.194.29:62891").rstrip("/")
_PLAT_CACHE = {}


def mirror_platform(version):
    """К какой платформе на зеркале относится эта версия (для «просто zip» без папки)."""
    if not version:
        return None
    if version in _PLAT_CACHE:
        return _PLAT_CACHE[version]
    try:
        import urllib.request
        root = urllib.request.urlopen(MIRROR_URL + "/", timeout=8).read().decode("utf-8", "replace")
        import re as _re
        plats = _re.findall(r'href="([^"/]+)/"', root)
        for plat in plats:
            url = "%s/%s/%s/metadata.json" % (MIRROR_URL, plat, version)
            try:
                with urllib.request.urlopen(url, timeout=6) as r:
                    if r.status == 200:
                        _PLAT_CACHE[version] = plat
                        print(f"  >>> [OTA] версия {version} на зеркале относится к {plat} <<<")
                        return plat
            except Exception:
                continue
    except Exception as e:
        print(f"  !!! [OTA] не смог проверить зеркало для {version}: {e!r}")
    _PLAT_CACHE[version] = None
    return None


def fw_manifest(platform):
    """Прошивка для платформы из firmware/<platform>/<версия>.zip (+ manifest.json рядом)."""
    if not platform:
        return None
    import glob
    d = os.path.join(BASE_DIR, "firmware", platform)
    meta = {}
    try:
        meta = json.load(open(os.path.join(d, "manifest.json"), encoding="utf-8"))
    except Exception:
        pass
    path = None
    name = meta.get("filename")
    if name and os.path.exists(os.path.join(d, name)):
        path = os.path.join(d, name)
    else:
        zips = sorted(glob.glob(os.path.join(d, "*.zip")))
        if zips:
            path = zips[-1]
    if not path:
        return None
    return {
        "path": path,
        "name": os.path.basename(path),
        "version": os.path.basename(path)[:-4],
        "platform": meta.get("platform") or platform,
        "crc32": meta.get("crc32"),
    }


_CRC_CACHE = {}


def fw_crc(fw):
    import zlib
    p = fw["path"]
    if p in _CRC_CACHE:
        return _CRC_CACHE[p]
    crc = 0
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            crc = zlib.crc32(chunk, crc)
    _CRC_CACHE[p] = crc & 0xFFFFFFFF
    return _CRC_CACHE[p]


def ota_platform():
    """Платформа прошивки: из firmware/manifest.json (его пишет install-firmware),
    иначе из имени файла. По версии модель НЕ определить: у mini_2, midi, plum тоже 0.x."""
    try:
        m = json.load(open(os.path.join(BASE_DIR, "firmware", "manifest.json"), encoding="utf-8"))
        if m.get("platform"):
            return m["platform"]
    except Exception:
        pass
    return _guess_platform(OTA_FILE) if OTA_FILE else ""


# версия и модель берутся ИЗ ИМЕНИ ФАЙЛА — манифест в firmware/ может быть устаревшим
OTA_VERSION = _OTA_NAME[:-4] if _OTA_NAME.endswith(".zip") else _OTA_NAME
OTA_PLATFORM = _guess_platform(_OTA_NAME)
OTA_PREFIX = "/%s/ota/" % OTA_PLATFORM
_OTA_CRC = {"v": None}


def _ota_crc():
    """CRC32 реального файла (с кэшем). Манифесту не доверяем — он часто не совпадает."""
    if _OTA_CRC["v"] is not None:
        return _OTA_CRC["v"]
    if not OTA_FILE or not os.path.exists(OTA_FILE):
        return 0
    import zlib
    crc = 0
    with open(OTA_FILE, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            crc = zlib.crc32(chunk, crc)
    _OTA_CRC["v"] = crc & 0xFFFFFFFF
    return _OTA_CRC["v"]


# Официальные проверенные OTA-манифесты с живых URL Яндекса (CDN + S3 fallback)
# Используются автоматически при выходе со старой/factory-прошивки на совместимую с ADB.
OFFICIAL_OTA_OFFERS = {
    "yandexmini_2": {
        "hasUpdate": True,
        "version": "0.369.1.46.4778262943.20261013.299",
        "downloadUrl": "https://cdnriqbxswemmatxzibl.svc.cdn.yandex.net/yandexmini_2/ota/user/7ce77cd8-0dba-45ab-8938-b751dc2d1988/0.369.1.46.4778262943.20261013.299.zip",
        "crc32": 1524631406,
        "critical": True,
        "fallbackUrl": "https://quasar.s3.yandex.net/yandexmini_2/ota/user/7ce77cd8-0dba-45ab-8938-b751dc2d1988/0.369.1.46.4778262943.20261013.299.zip",
        "fallbackIp": "93.158.134.158",
        "updateId": "150477",
    },
    "yandexmicro": {
        "hasUpdate": True,
        "version": "0.369.1.48.4790768027.20261019.297",
        "downloadUrl": "https://cdnriqbxswemmatxzibl.svc.cdn.yandex.net/yandexmicro/ota/user/ef296679-9bfd-4e13-b5ea-01526a4074ec/0.369.1.48.4790768027.20261019.297.zip",
        "crc32": 627265552,
        "critical": True,
        "fallbackUrl": "https://quasar.s3.yandex.net/yandexmicro/ota/user/ef296679-9bfd-4e13-b5ea-01526a4074ec/0.369.1.48.4790768027.20261019.297.zip",
        "fallbackIp": "93.158.134.158",
        "updateId": "154302",
    },
    "yandexmidi": {
        "hasUpdate": True,
        "version": "0.369.1.46.4793639783.20261020.295",
        "downloadUrl": "https://cdnriqbxswemmatxzibl.svc.cdn.yandex.net/yandexmidi/ota/user/49d9c82b-1f52-4349-ae5b-076e59e51084/0.369.1.46.4793639783.20261020.295.zip",
        "crc32": 335971040,
        "critical": True,
        "fallbackUrl": "https://quasar.s3.yandex.net/yandexmidi/ota/user/49d9c82b-1f52-4349-ae5b-076e59e51084/0.369.1.46.4793639783.20261020.295.zip",
        "fallbackIp": "93.158.134.158",
        "updateId": "154294",
    },
    "cucumber": {
        "hasUpdate": True,
        "version": "0.369.1.46.4778262955.20261013.160",
        "downloadUrl": "https://cdnriqbxswemmatxzibl.svc.cdn.yandex.net/cucumber/ota/user/8e1e25f9-1ff0-45cc-b30f-f920200539a5/0.369.1.46.4778262955.20261013.160.zip",
        "crc32": 3103154577,
        "critical": True,
        "fallbackUrl": "https://quasar.s3.yandex.net/cucumber/ota/user/8e1e25f9-1ff0-45cc-b30f-f920200539a5/0.369.1.46.4778262955.20261013.160.zip",
        "fallbackIp": "93.158.134.158",
        "updateId": "150478",
    },
    "yandexmini": {
        "hasUpdate": True,
        "version": "1.369.4.46.4793632185.20261020",
        "downloadUrl": "https://cdnriqbxswemmatxzibl.svc.cdn.yandex.net/yandexmini/ota/release/91bd1dda-b696-47de-be3a-a02da0804b1d/1.369.4.46.4793632185.20261020.zip",
        "crc32": 1878283424,
        "critical": True,
        "fallbackUrl": "https://quasar.s3.yandex.net/yandexmini/ota/release/91bd1dda-b696-47de-be3a-a02da0804b1d/1.369.4.46.4793632185.20261020.zip",
        "fallbackIp": "93.158.134.158",
        "updateId": "154292",
    },
}


def _parse_firmware_tuple(version):
    v = (version or "").strip().lower()
    if len(v) >= 2 and v[0] == "v" and v[1].isdigit():
        v = v[1:]
    parts = []
    for seg in v.split("."):
        if not seg.isdigit():
            break
        parts.append(int(seg))
        if len(parts) == 4:
            break
    if len(parts) < 2:
        return None
    while len(parts) < 4:
        parts.append(0)
    return tuple(parts)


def _is_factory_or_too_old(version, platform):
    v = (version or "").strip().lower()
    if not v:
        return False
    if "factory" in v:
        return True
    p = (platform or "").strip().lower()
    offer = OFFICIAL_OTA_OFFERS.get(p)
    if offer:
        cur_t = _parse_firmware_tuple(v)
        tgt_t = _parse_firmware_tuple(offer.get("version"))
        if cur_t is not None and tgt_t is not None:
            return cur_t < tgt_t
    if p == "yandexmini" and v.startswith(("1.3.", "1.0.", "0.")):
        return True
    if p in {"yandexmini_2", "yandexmicro", "yandexmidi", "cucumber"} and v.startswith(
        ("0.1.", "0.5.", "0.9.", "0.17.", "0.18.")
    ):
        return True
    return False


def _official_ota_offer(platform, cur_version):
    offer = OFFICIAL_OTA_OFFERS.get((platform or "").strip().lower())
    if not offer or no_downgrade():
        return None
    target_ver = offer["version"]
    already = bool(cur_version) and (cur_version.startswith(target_ver) or target_ver.startswith(cur_version))
    if already:
        return None
    if _is_factory_or_too_old(cur_version, platform) or MODE_DOWNGRADE:
        return offer
    return None


def _downgrade_payload(fw=None):
    if fw:
        name, ver = fw["name"], fw["version"]
        pfx = "/%s/ota/" % (fw.get("platform") or OTA_PLATFORM)
        crc = fw["crc32"] if fw.get("crc32") is not None else fw_crc(fw)
    else:
        name, ver = (os.path.basename(OTA_FILE) if OTA_FILE else ""), OTA_VERSION
        pfx = OTA_PREFIX
        crc = _ota_crc()
    return json.dumps({
        "hasUpdate": True,
        "version": ver,
        "downloadUrl": "https://quasar.yandex.net" + pfx + name,
        "crc32": crc,
        "critical": True,
        "fallbackUrl": "https://quasar.yandex.net" + pfx + name,
        "fallbackIp": LOCAL_IP,
        "updateId": "150484",
    }).encode()


# --- опциональные настройки через окружение (все необязательные) ---
LOCAL_IP = os.environ.get("LOCAL_IP") or _local_ip()
# адрес, на котором слушают DNS/HTTP/HTTPS; 0.0.0.0 — все интерфейсы
BIND_IP = os.environ.get("BIND_IP") or "0.0.0.0"
COLUMN_IPS = {ip.strip() for ip in os.environ.get("COLUMN_IPS", "").split(",") if ip.strip()}
COLUMN_ID = os.environ.get("COLUMN_ID", "LP00000000000001982300007d20fe15")

MODE_DOWNGRADE = False
BUILD = "V7-LOCAL-SYNC"
MODE_PASSTHROUGH = False   # всё прозрачно в настоящий Яндекс (диагностика)
MODE_OTA_ONLY = False      # только прошивка: /check_updates + zip, остальное — в Яндекс (Mini)
SYNC_LOCAL = os.environ.get("SYNC_LOCAL") == "1"   # аварийно: отдавать локальный шаблон вместо Яндекса
# повторы при 429/5xx: сколько всего попыток и пауза между ними
RETRY_ATTEMPTS = max(1, int(os.environ.get("SYNC_RETRIES", "3")))
RETRY_DELAY = max(0.0, float(os.environ.get("SYNC_RETRY_DELAY", "2.5")))
UPSTREAM_TIMEOUT = max(2.0, float(os.environ.get("UPSTREAM_TIMEOUT", "8")))


SYNC_DUMP = os.path.join(BASE_DIR, "log", "sync_real.json")
SYNC_TEMPLATE = os.path.join(BASE_DIR, "log", "sync_template.json")
# базовый шаблон — «обычные» станции, он лежит в репозитории и не зависит от Mini
SYNC_BASE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sync_template.json")
if not os.path.exists(SYNC_BASE):
    SYNC_BASE = os.path.join(BASE_DIR, "scripts", "sync_template.json")
ADBD = {"remoteActivation": True, "network": True, "fullDurationMs": 31536000000}
# Android TV / YaOS (Станция Макс, Дуо Макс): ADB включается не через quasar-ключ
# system_config.adbd, а через настройки приложения com.yandex.tv.services.platform.
# Оно пишет Settings.Global.ADB_ENABLED / DEVELOPMENT_SETTINGS_ENABLED.
TV_PLATFORM = {"adbEnabled": True, "developmentSettingsEnabled": True}
# У yandexstation_2 (Макс) и yandexstation (Станция 1, Android) в quasar.cfg НЕТ
# quasmodromNetworkActivateCmd. Если отдать network=true, AdbService выберет пустую
# команду и ничего не запустит. У этих платформ activate_adb.sh и без --network
# прописывает service.adb.tcp.port=5555, поэтому network нужно выключать.
ADB_NO_NETWORK_PLATFORMS = {"yandexstation_2", "yandexstation"}

_TEMPLATE = {"loaded": False, "data": None}


def _sanitize(d):
    """Убираем из шаблона секреты и привязку к конкретному устройству."""
    if not isinstance(d, dict):
        return d
    d.pop("glagol", None)                       # там локальные серт+ключ
    cfg = d.get("config")
    if isinstance(cfg, dict):
        acc = cfg.get("account_config")
        if isinstance(acc, dict):
            acc.pop("user_wifi_config", None)   # хеш Wi-Fi пользователя
        dev = cfg.get("device_config")
        if isinstance(dev, dict):
            dev.pop("location", None)           # координаты пользователя
    return d


def _load_template():
    """Шаблон: базовый (Lite) -> сгенерированный; дамп Mini — только по USE_SYNC_DUMP=1."""
    paths = [SYNC_BASE, SYNC_TEMPLATE]
    if os.environ.get("USE_SYNC_DUMP") == "1":
        paths.append(SYNC_DUMP)
    for path in paths:
        if not os.path.exists(path):
            continue
        try:
            d = _sanitize(json.load(open(path, encoding="utf-8")))
        except Exception:
            continue
        return d
    return None


def _native_adb_state(d):
    """ADB-поля в ответе Яндекса ДО нашей инъекции — для сравнения моделей."""
    cfg = d.get("config") or {}
    syscfg = cfg.get("system_config") or {}
    dev = cfg.get("device_config") or {}
    return {
        "system.adbd": syscfg.get("adbd"),
        "device.adbd": dev.get("adbd"),
        "top.adbd": d.get("adbd"),
        "tv.platform": syscfg.get("com.yandex.tv.services.platform"),
    }


def _inject_tv_platform(section):
    """Android TV / YaOS: com.yandex.tv.services.platform.adbEnabled.

    На Максе (yandexstation_2) нет quasar-демона, который читает
    system_config.adbd. Настройку ADB обрабатывает системное приложение
    YandexTvPlatformServices: оно ставит Settings.Global.ADB_ENABLED=1.
    В /vendor/build.prop у Макса уже прописан service.adb.tcp.port=5555,
    поэтому после этого adbd начинает слушать сетевой порт.
    """
    if not isinstance(section, dict):
        return
    current = section.get("com.yandex.tv.services.platform")
    tv = dict(current) if isinstance(current, dict) else {}
    tv.update(TV_PLATFORM)          # не затираем другие флаги платформы
    section["com.yandex.tv.services.platform"] = tv


def _adbd_config(platform=None):
    """ADB-флаги с учётом платформы (у Макса нет network-команды в quasar.cfg)."""
    d = dict(ADBD)
    if (platform or "").lower() in ADB_NO_NETWORK_PLATFORMS:
        d["network"] = False
    return d


def _inject_adbd(d, platform=None):
    """Вписывает ADB во все ветки, которые читают разные прошивки."""
    adbd = _adbd_config(platform)
    cfg = d.setdefault("config", {})
    for section in ("system_config", "device_config"):
        cfg.setdefault(section, {})["adbd"] = dict(adbd)
    cfg["adbd"] = dict(adbd)
    d["adbd"] = dict(adbd)
    # Android TV (Макс/Дуо Макс): отдельный ключ, Buildroot-моделям он не мешает.
    _inject_tv_platform(cfg.setdefault("system_config", {}))
    _inject_tv_platform(cfg)
    d.setdefault("status", "ok")
    return d


UNBOUND_REFUSE = (
    'local-zone: "clck.yandex.net." refuse',
    'local-zone: "clck.yasmina.yango.com." refuse',
)


def unbound_privacy():
    """По желанию: UNBOUND_PRIVACY=1 или touch run/unbound_privacy."""
    return (os.environ.get("UNBOUND_PRIVACY") == "1"
            or os.path.exists(os.path.join(BASE_DIR, "run", "unbound_privacy")))


def _inject_unbound(d):
    """unbound колонки без DNS Яндекса (77.88.8.x) и без телеметрии clck.

    Пустые forwarders: хук dhcpcd сам допишет DNS из DHCP, и quasar.* дальше
    разрешаются через DNS стенда. Колонка хранит этот блок в user_config.dat и
    при каждой синхронизации перезаписывает его тем, что пришло, поэтому
    править его на колонке бесполезно — только здесь.
    """
    if not unbound_privacy():
        return d
    ub = d.setdefault("config", {}).setdefault("system_config", {}).setdefault("unbound", {})
    ub["forwarders"] = []
    params = ub.setdefault("serverParams", [])
    for line in UNBOUND_REFUSE:
        if line not in params:
            params.append(line)
    return d


def sync_payload(source=None, platform=None):
    """Ответ /get_sync_info со включённым ADB.

    platform — платформа колонки из query (`yandexstation_2`, `yandexmini`, …).
    source — готовый dict (например, настоящий ответ Яндекса); иначе шаблон.
    """
    if source is not None:
        d = json.loads(json.dumps(source))       # копия, оригинал не портим
        return json.dumps(_inject_unbound(_inject_adbd(d, platform)), ensure_ascii=False).encode()
    if not _TEMPLATE["loaded"]:
        _TEMPLATE["data"] = _load_template()
        _TEMPLATE["loaded"] = True
    base = _TEMPLATE["data"]
    if base is None:
        d = json.loads(SYNC_INFO_PAYLOAD.decode())
    else:
        d = json.loads(json.dumps(base))        # копия
    return json.dumps(_inject_unbound(_inject_adbd(d, platform)), ensure_ascii=False).encode()


OK_PAYLOAD = b'{"status":"ok"}'
# 429/5xx Яндекса колонке не отдаём вообще: она считает это провалом активации.
UPSTREAM_SOFT_ERRORS = (429,)


def no_downgrade():
    """Аварийный выключатель авто-раздачи прошивки: touch run/no_downgrade."""
    return os.path.exists(os.path.join(BASE_DIR, "run", "no_downgrade"))


def is_sync_path(path):
    """Sync-подобный запрос: /get_sync_info, /sync, ... — отвечаем локально."""
    return "sync" in (path or "").lower()


def upstream_soft_error(status):
    """Ответы, которые нельзя пробрасывать колонке (лимиты и перегрузка Яндекса)."""
    return status in UPSTREAM_SOFT_ERRORS or status >= 500


# ключи, значения которых не должны попадать в лог
SECRET_MARKERS = ("token", "secret", "password", "private", "authorization",
                  "cookie", "wifi_hash", "latitude", "longitude", "certificate")


def _masked(obj):
    if isinstance(obj, dict):
        return {k: ("<скрыто>" if any(m in str(k).lower() for m in SECRET_MARKERS)
                    else _masked(v)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_masked(x) for x in obj]
    return obj


def _masked_json(payload):
    """JSON для лога: секреты/координаты заменены на <скрыто>."""
    try:
        return json.dumps(_masked(json.loads(payload)), ensure_ascii=False)
    except Exception:
        return payload[:1000].decode("utf-8", "replace")


CACHE_DIR = os.path.join(BASE_DIR, "log", "cache")
LOG_DIR = os.path.join(BASE_DIR, "log")
_LOG_LOCK = threading.Lock()


_last_log = {}
_LOG_DEDUP_SEC = 5


def _log_to(name, msg):
    """Пишет строку в log/<name> (yandex.log, local.log, dns.log)."""
    key = (name, msg)
    now = time.time()
    prev = _last_log.get(key, 0)
    if now - prev < _LOG_DEDUP_SEC:
        return
    _last_log[key] = now
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        with _LOG_LOCK:
            with open(os.path.join(LOG_DIR, name), "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")
    except OSError:
        pass


def log_yandex(msg):
    _log_to("yandex.log", msg)


def log_local(msg):
    _log_to("local.log", msg)


def log_dns(msg):
    _log_to("dns.log", msg)


def _dns_name(qname):
    """Имя из DNS-запроса для лога (idna-кодек не принимает errors=...)."""
    try:
        return (qname or b"?").decode("ascii", "replace")
    except Exception:
        return "?"


def _cache_file(path_qs):
    import hashlib
    return os.path.join(CACHE_DIR, hashlib.sha1(path_qs.encode()).hexdigest() + ".cache")


class EquasarHandler(http.server.BaseHTTPRequestHandler):
    # старые прошивки (Mini 2019) ждут HTTP/1.1, на HTTP/1.0 считают проверку связи неудачной
    protocol_version = "HTTP/1.1"

    def handle_one_request(self):
        # Один handler обслуживает несколько запросов keep-alive соединения.
        # Кэш тела относится только к текущему запросу.
        self._body = None
        return super().handle_one_request()

    def log_message(self, format, *args):
        client = self.client_address[0]
        ua = self.headers.get("User-Agent", "-")
        # При ошибке разбора метод может содержать непрочитанное тело с токеном.
        method = self.command if self.command in {
            "GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "CONNECT", "TRACE"
        } else "<invalid-method>"
        status = "OK"
        if len(args) > 1 and str(args[1]).isdigit():
            status = str(args[1])
        elif args and isinstance(args[0], int):
            status = str(args[0])
        print(f"[{client}] {method} {self.path} UA={ua} -> {status}")
        sys.stdout.flush()

    def do_GET(self):
        self.handle_request()

    def do_POST(self):
        self.handle_request()

    def do_HEAD(self):
        # оказывается, алиска через этот эндпоинт не только проверяет связь, но и ставит часы
        if self.path.split("?")[0] == "/generate_204":
            ua_head = self.headers.get("User-Agent") or ""
            _log_speaker_ua(self.client_address[0], ua_head, self.path)
            if "factory" in ua_head.lower():
                global _LAST_FACTORY_204_TS
                _LAST_FACTORY_204_TS = time.monotonic()
                if sys.platform == "darwin":
                    srv = _ACTIVE_RDNSS_SRV
                    if srv is not None:
                        try:
                            srv.trigger_burst("factory-204", delays=(0.15, 0.5, 1.2, 2.5))
                        except Exception:
                            pass
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.send_header("X-Start-Time", str(time.time_ns() // 1000))
            self.end_headers()
            return
        self.send_response(200)
        self.end_headers()

    def _drain_body(self):
        self._read_body()

    def _read_body(self):
        """Читает тело запроса один раз. Поддерживает Content-Length и chunked."""
        if getattr(self, "_body", None) is None:
            body = b""
            try:
                if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
                    while True:
                        line = self.rfile.readline(65536).strip()
                        if not line:
                            break
                        try:
                            size = int(line.split(b";")[0], 16)
                        except ValueError:
                            break
                        if size == 0:
                            self.rfile.readline(65536)      # трейлер
                            break
                        body += self.rfile.read(size)
                        self.rfile.read(2)                  # CRLF после чанка
                else:
                    n = int(self.headers.get("Content-Length") or 0)
                    body = self.rfile.read(n) if n > 0 else b""
            except (ValueError, OSError):
                body = b""
            self._body = body
        return self._body

    def _send_json(self, payload, code=200):
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)

    def _request_platform(self):
        """platform= из query (yandexstation_2, yandexmini, …) или пусто."""
        try:
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            return (q.get("platform") or [""])[0]
        except Exception:
            return ""

    def _log_sync_request(self):
        """Что именно спросила колонка: путь, заголовки, тело (секреты маскируются)."""
        body = self._read_body() if self.command in ("POST", "PUT") else b""
        hdrs = "; ".join(
            f"{k}: {'<скрыто>' if any(m in k.lower() for m in SECRET_MARKERS) else v}"
            for k, v in self.headers.items()
            if k.lower() not in ("host", "connection", "content-length"))
        print(f"  <<< [SYNC←] {self.command} {self.path} от {self.client_address[0]}")
        print(f"      заголовки: {hdrs[:800]}")
        if body:
            print(f"      тело {len(body)}b: {_masked_json(body)}")
        sys.stdout.flush()

    def _log_payload(self, tag, payload, source):
        """Что именно уходит колонке: размер, состояние adbd и сам JSON (без секретов)."""
        status = "нет данных"
        try:
            d = json.loads(payload)
            cfg = d.get("config") or {}
            syscfg = cfg.get("system_config") or {}
            tv = syscfg.get("com.yandex.tv.services.platform") or {}
            adb = syscfg.get("adbd") if isinstance(syscfg.get("adbd"), dict) else {}
            marks = {
                "config.system_config.adbd": syscfg.get("adbd"),
                "config.system_config.adbd.network": adb.get("network"),
                "config.device_config.adbd": (cfg.get("device_config") or {}).get("adbd"),
                "config.adbd": cfg.get("adbd"),
                "top.adbd": d.get("adbd"),
                "tv.adbEnabled": tv.get("adbEnabled"),
                "tv.developmentSettingsEnabled": tv.get("developmentSettingsEnabled"),
            }
            status = ", ".join(f"{k}={'on' if v else 'НЕТ'}" for k, v in marks.items())
            text = _masked_json(payload)
        except Exception:
            text = payload[:1000].decode("utf-8", "replace")
        print(f"  >>> [{tag}] payload {len(payload)}b, источник: {source}, adbd: {status}")
        print(f"      {text[:4000]}{' …(обрезано)' if len(text) > 4000 else ''}")
        sys.stdout.flush()

    def _send_local_fallback(self, kind, why):
        """Апстрим ответил 429/5xx — колонке всё равно отдаём 200.

        kind="sync" — полный конфиг с adbd.remoteActivation=true,
        иначе — короткий {"status":"ok"}, чтобы активация не срывалась.
        """
        if kind == "register":
            payload = b'{"message":"allvalid","status":"ok"}'   # чтобы колонка не долбила /register
        elif kind == "sync":
            payload = sync_payload(platform=self._request_platform())
        else:
            payload = OK_PAYLOAD
        self._send_json(payload)
        log_local(f"FALLBACK {self.path}: {why}")
        if kind in ("register",):
            try:
                log_local(f"FALLBACK-BODY {self.path.split('?')[0]}: {payload.decode('utf-8')}")
            except Exception:
                pass
        _what = {"sync": "sync + adbd:true", "register": "allvalid", "ok": "ok"}.get(kind, "ok")
        print(f"  >>> [FALLBACK] {why} — отдаю локально 200 ({_what}) <<<")
        if kind == "sync":
            self._log_payload("SYNC→", payload, "локальный шаблон (fallback)")

    def _upstream(self, host, ip, body, hdrs):
        """Запрос в Яндекс с повторами на 429/5xx: 3 попытки, пауза 2.5с по умолчанию."""
        last = (None, b"")
        for attempt in range(1, RETRY_ATTEMPTS + 1):
            conn = PinnedHTTPS(host, ip, timeout=UPSTREAM_TIMEOUT)
            conn.request(self.command, self.path, body=body, headers=hdrs)
            r = conn.getresponse()
            data = r.read()
            if not upstream_soft_error(r.status):
                return r, data
            last = (r, data)
            if attempt < RETRY_ATTEMPTS:
                print(f"  ... [RETRY] upstream {r.status} на {self.path.split('?')[0]}, "
                      f"попытка {attempt}/{RETRY_ATTEMPTS}, пауза {RETRY_DELAY:g}с")
                sys.stdout.flush()
                time.sleep(RETRY_DELAY)
        print(f"  ... [RETRY] upstream {last[0].status if last[0] else '-'} после "
              f"{RETRY_ATTEMPTS} попыток — сдаюсь, отдаю локально")
        sys.stdout.flush()
        return last

    def handle_request(self):
        clean_path = self.path.split("?")[0]
        if is_sync_path(clean_path) and not SYNC_LOCAL:
            # реальный ответ Яндекса (родные поля устройства) + adbd; при 429/5xx — шаблон
            self.serve_sync_real(dump_path=os.path.join(BASE_DIR, "log", "sync_real.json"))
            return
        if MODE_PASSTHROUGH:
            # режим «сквозь»: ничего не подменяем, просто проксируем в настоящий Яндекс
            self.proxy_upstream()
            return
        if MODE_OTA_ONLY:
            # только доставка прошивки: манифест и сам zip отдаём мы, всё прочее — в Яндекс
            if clean_path.endswith(".zip") or clean_path.startswith(OTA_PREFIX):
                self.serve_ota()
                return
            if clean_path.startswith("/check_updates") or clean_path.startswith("/allow_update"):
                # отдаём манифест всем, кто спросил про обновление (это безопасно: только прошивка)
                payload = _downgrade_payload()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                print("  >>> [OTA-ONLY] выдан манифест прошивки <<<")
                return
            self.proxy_upstream()
            return
        # подменяем ответы ТОЛЬКО самой колонке; телефон/приложение идут в настоящий Яндекс
        ua = self.headers.get("User-Agent", "")
        ua_l = ua.lower()
        path_l = self.path.lower()
        is_column = (
            (COLUMN_ID in self.path)
            or (self.client_address[0] in COLUMN_IPS)
            or _is_speaker_dns_client(self.client_address[0])
            or any(k in ua_l for k in ("yandexstation", "yandexmicro", "yandexmini", "yandexmidi", "cucumber"))
            # станция иногда приходит без User-Agent — узнаём по характерным параметрам
            or ("platform=yandex" in path_l)
            or (path_l.startswith("/get_sync_info") and "device_id=" in path_l)
            or (path_l.startswith("/check_updates") and "device_id=" in path_l)
        )


        if is_column:
            _log_speaker_ua(self.client_address[0], ua, self.path)

        # --- то, что не наше: кэшируем, чтобы 429 от Яндекса не долетал до колонки ---
        if path_l.startswith("/glagol/") or path_l.startswith("/telemetry") or path_l.startswith("/metrics"):
            self.serve_cached()
            return

        # --- раздача OTA со своего диска (кусками, с Range) ---
        m_zip = None
        if clean_path.endswith(".zip"):
            import re as _re
            m_zip = _re.match(r"^/([^/]+)/ota/(.+)$", clean_path)
        if m_zip:
            plat, name = m_zip.group(1), m_zip.group(2)
            if MODE_OTA_ONLY or not no_downgrade():
                if self.serve_ota(plat, name):
                    return
            print("  >>> [OTA] нет файла или run/no_downgrade — 404 <<<")
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        
        if clean_path in ("/", "/favicon.ico"):
            # это браузер открыл адрес стенда — в Яндекс такое гонять незачем
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            log_local(f"GET {clean_path} от {self.client_address[0]} -> 404 (браузерный шум)")
            return

        if clean_path == "/generate_204":
            if "factory" in ua_l:
                global _LAST_FACTORY_204_TS
                _LAST_FACTORY_204_TS = time.monotonic()
                if sys.platform == "darwin":
                    srv = _ACTIVE_RDNSS_SRV
                    if srv is not None:
                        try:
                            srv.trigger_burst("factory-204", delays=(0.15, 0.5, 1.2, 2.5))
                        except Exception:
                            pass
            log_local(f"GET /generate_204 от {self.client_address[0]} -> 204")
            self.send_response(204)
            self.send_header("X-Start-Time", str(time.time_ns() // 1000))
            self.end_headers()
            return
            
        # локальных заглушек больше нет: register / capability / update_state идут в Яндекс
        if "get_sync_info" in clean_path.lower():
            self._log_sync_request()
            try:
                _p = sync_payload(platform=self._request_platform())
            except Exception as e:
                print(f"  !!! [SYNC] шаблон сломан ({e!r}), отдаю встроенный")
                _p = SYNC_INFO_PAYLOAD
            self._send_json(_p)
            print("  >>> [SUCCESS] Колонке отправлена команда активации ADB (локальный режим) <<<")
            log_local(f"SYNC (SYNC_LOCAL=1) {self.path}")
            self._log_payload("SYNC→", _p, "локальный шаблон")
            return
            
        # любые варианты пути (в т.ч. /quasar/check_updates, /check_updates/v2) — не только точный
        if ("check_updates" in clean_path.lower() or "allow_update" in clean_path.lower()) and is_column:
            # Предлагаем обновление ВСЕГДА, пока колонка не на этой версии.
            # Если попытка не удалась — она осталась на старой версии и получит предложение снова.
            cur = ""
            plat = ""
            try:
                import urllib.parse as _u
                q = _u.parse_qs(_u.urlparse(self.path).query)
                cur = (q.get("version") or [""])[0]
                plat = (q.get("platform") or q.get("device_type") or [""])[0]
            except Exception:
                pass
            if (not plat or not cur) and "/" in ua:
                ua_plat, _, ua_ver = ua.partition("/")
                ua_plat = ua_plat.strip()
                ua_ver = ua_ver.strip().split()[0] if ua_ver.strip() else ""
                if not plat and ua_plat:
                    plat = ua_plat
                if not cur and ua_ver:
                    cur = ua_ver
            print(
                f"[OTA-REQ] platform={plat or '?'} current_ver={cur or '?'} path={clean_path}",
                flush=True,
            )
            fw = fw_manifest(plat) if plat else None
            if not fw and OTA_FILE:
                # старая плоская раскладка firmware/<версия>.zip
                legacy_plat = ota_platform()
                # если в манифесте нет платформы — по версии её не определить, спрашиваем зеркало
                flat = True
                try:
                    _m = json.load(open(os.path.join(BASE_DIR, "firmware", "manifest.json"), encoding="utf-8"))
                    flat = not _m.get("platform")
                except Exception:
                    flat = True
                if flat:
                    legacy_plat = mirror_platform(OTA_VERSION) or legacy_plat
                if not plat or plat == legacy_plat:
                    fw = {"path": OTA_FILE, "name": os.path.basename(OTA_FILE),
                          "version": OTA_VERSION, "platform": legacy_plat}
            if plat and fw and plat != (fw.get("platform") or plat):
                print(f"  >>> [OTA] платформа колонки {plat} != прошивки {fw.get('platform')} — прошивку не даю <<<")
                fw = None
            _ver = (fw or {}).get("version", OTA_VERSION)
            already = bool(cur) and (cur.startswith(_ver) or _ver.startswith(cur))
            if fw and not no_downgrade() and not already:
                # авто: в firmware/ лежит другая версия -> предлагаем её (единственный локальный ответ)
                payload = _downgrade_payload(fw)
                print(f"  >>> [OTA-AUTO] у колонки {cur or '?'}, у нас {_ver} — "
                      f"отдаю манифест прошивки <<<")
                log_local(f"OTA-AUTO {self.path} -> манифест {_ver} ({fw.get('platform')})")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            offer = _official_ota_offer(plat, cur)
            if offer:
                payload = json.dumps(offer, ensure_ascii=False).encode("utf-8")
                print(
                    f"  >>> [OTA-FACTORY] {plat} ({cur or '?'}) -> автоматически отдаю проверенную {offer['version']} <<<",
                    flush=True,
                )
                log_local(f"OTA-FACTORY {self.path} -> {offer['version']} ({plat})")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            # прошивки нет (или версия совпала, или run/no_downgrade) — обновлений не предлагаем
            if already:
                ota_reason = "already_on_target"
            elif no_downgrade():
                ota_reason = "no_downgrade"
            else:
                ota_reason = "unsupported_or_not_factory"
            payload = NO_UPDATE_PAYLOAD
            print(
                f"  >>> [OTA-NONE] platform={plat or '?'} current_ver={cur or '?'} "
                f"reason={ota_reason} — hasUpdate:false <<<",
                flush=True,
            )
            log_local(f"OTA-NONE {self.path} reason={ota_reason} -> hasUpdate:false")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
            
        if "register" in path_l:
            self.register_passthrough()
            return

        # Всё остальное (/register, /get_config, ...) — пробрасываем в настоящий Яндекс,
        # иначе колонка получает "OK" вместо реального ответа и ругается "что-то не так".
        # Но 429/5xx от Яндекса колонке не отдаём: она принимает это за провал синка.
        if "/update_device_state" in clean_path or "/set_device_capability" in clean_path:
            _fb = "ok"
        else:
            _fb = "sync" if is_sync_path(self.path) else ("register" if "register" in path_l else "ok")
        self.proxy_upstream(fallback=_fb)

    def register_passthrough(self):
        """Отправляем /register в Яндекс, но колонке ВСЕГДА отвечаем allvalid."""
        host = (self.headers.get("Host") or UPSTREAM_HOST).split(":")[0]
        ip = real_ip(host)
        try:
            body = self._read_body() if self.command in ("POST", "PUT") else None
            skip = ("host", "connection", "content-length", "accept-encoding", "transfer-encoding")
            hdrs = {k: v for k, v in self.headers.items() if k.lower() not in skip}
            r, data = self._upstream(host, ip, body, hdrs)
            log_yandex(f"REGISTER {self.command} {self.path} -> {r.status} ({len(data)}b)")
            print(f"  >>> [REGISTER] Яндекс: {r.status} ({len(data)}b) — колонке отдаю allvalid <<<")
        except Exception as e:
            log_yandex(f"REGISTER ERROR {self.path}: {e!r}")
            print(f"  !!! [REGISTER] Яндекс недоступен ({e!r}) — колонке отдаю allvalid")
        payload = b'{"message":"allvalid","status":"ok"}'
        self._send_json(payload)
        log_local(f"REGISTER allvalid {self.path}")
        print("  >>> [REGISTER] отдано allvalid <<<")

    def serve_ota(self, platform=None, name=None):
        """Отдача OTA из firmware/<platform>/<name> с Range. Возвращает True, если отдал."""
        import os
        path = None
        if platform and name:
            cand = os.path.join(BASE_DIR, "firmware", platform, name)
            if os.path.exists(cand):
                path = cand
        if not path:
            fw = fw_manifest(platform) if platform else None
            if not fw and OTA_FILE and os.path.exists(OTA_FILE):
                fw = {"path": OTA_FILE}
            if not fw:
                return False
            path = fw["path"]
        size = os.path.getsize(path)
        start, end = 0, size - 1
        rng = self.headers.get("Range")
        code = 200
        if rng and rng.startswith("bytes="):
            try:
                a, _, b = rng[6:].partition("-")
                if a:
                    start = int(a)
                if b:
                    end = int(b)
                code = 206
            except Exception:
                start, end, code = 0, size - 1, 200
        length = max(0, end - start + 1)
        self.send_response(code)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        if code == 206:
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
        self.end_headers()
        if self.command == "HEAD":
            return True
        with open(path, "rb") as f:
            f.seek(start)
            left = length
            while left > 0:
                chunk = f.read(min(65536, left))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except Exception:
                    return True
                left -= len(chunk)
        if start == 0 and end == size - 1:
            print("  >>> [OTA] файл отдан ПОЛНОСТЬЮ (%d б) <<<" % size)
        print(f"  >>> [OTA] отдано {length}б (bytes {start}-{end}/{size}) <<<")
        log_local(f"OTA {self.path} -> {code} {length}b")
        sys.stdout.flush()
        return True

    def serve_sync_real(self, dump_path=None):
        """Настоящий ответ Яндекса + вписанный ADB.

        Ответ отдаётся как есть (со всеми полями устройства), меняется/добавляется
        только adbd. Любая проблема (429/5xx/не JSON/обрыв) — локальный шаблон с ADB.
        Сырой ответ пишется в dump_path только при DUMP_SYNC=1.
        """
        host = (self.headers.get("Host") or UPSTREAM_HOST).split(":")[0]
        ip = real_ip(host)
        self._log_sync_request()
        try:
            body = self._read_body() if self.command in ("POST", "PUT") else None
            skip = ("host", "connection", "content-length", "accept-encoding", "transfer-encoding")
            hdrs = {k: v for k, v in self.headers.items() if k.lower() not in skip}
            r, data = self._upstream(host, ip, body, hdrs)
            log_yandex(f"SYNC {self.command} {self.path} -> {r.status} ({len(data)}b)")
            if r.status == 200:
                try:
                    d = json.loads(data)
                except (ValueError, UnicodeDecodeError):
                    d = None
                if isinstance(d, dict) and d:
                    native = _native_adb_state(d)
                    print(f"  >>> [SYNC-NATIVE] platform={self._request_platform() or '?'} "
                          f"system.adbd={native['system.adbd']} "
                          f"device.adbd={native['device.adbd']} "
                          f"top.adbd={native['top.adbd']} "
                          f"tv.platform={native['tv.platform']}")
                    if dump_path and os.environ.get("DUMP_SYNC") == "1":
                        try:
                            with open(dump_path, "wb") as f:
                                f.write(data)
                            print(f"  >>> [DUMP] сырой ответ сохранён: {dump_path} ({len(data)}b)")
                        except OSError as e:
                            print(f"  >>> [DUMP] не смог сохранить: {e}")
                    payload = sync_payload(source=d, platform=self._request_platform())
                    self._send_json(payload)
                    print(f"  >>> [SYNC-REAL] ответ Яндекса + adbd ({len(data)}b) <<<")
                    log_local(f"SYNC adbd-инъекция {self.path} ({len(payload)}b)")
                    self._log_payload("SYNC-REAL→", payload, "настоящий ответ Яндекса")
                    return
                print("  !!! [SYNC-REAL] 200, но не JSON — беру локальный шаблон")
            else:
                print(f"  !!! [SYNC-REAL] upstream {r.status} — беру локальный шаблон")
            self._send_local_fallback("sync", f"upstream {r.status} на sync")
        except Exception as e:
            self._send_local_fallback("sync", f"нет связи с Яндексом ({e!r})")

    def serve_cached(self, ttl_ok=True, dump_path=None):
        """Проксируем с кэшем: 200 — кэшируем и отдаём; ошибка/429 — отдаём кэш, если есть."""
        key = self.path
        cache = _cache_file(key)
        host = (self.headers.get("Host") or UPSTREAM_HOST).split(":")[0]
        ip = real_ip(host)
        kind = "sync" if is_sync_path(self.path) else "ok"
        body = self._read_body() if self.command in ("POST", "PUT") else None
        skip = ("host", "connection", "content-length", "accept-encoding", "transfer-encoding")
        hdrs = {k: v for k, v in self.headers.items() if k.lower() not in skip}
        try:
            r, data = self._upstream(host, ip, body, hdrs)
            log_yandex(f"{self.command} {self.path} -> {r.status} ({len(data)}b)")
            path_low = (self.path or "").lower()
            if ("check_updates" in path_low or "allow_update" in path_low) and data:
                try:
                    import urllib.parse as _u
                    u_info = json.loads(data.decode("utf-8", errors="ignore"))
                    if isinstance(u_info, dict) and (
                        "hasUpdate" in u_info or "version" in u_info or "downloadUrl" in u_info
                    ):
                        plat_u, cur_u = _parse_speaker_ua_and_query(self.headers.get("User-Agent", ""), self.path)
                        has_upd = "1" if u_info.get("hasUpdate") else "0"
                        tgt_ver = str(u_info.get("version") or "-")
                        dl_url = str(u_info.get("downloadUrl") or "")
                        dl_host = _u.urlparse(dl_url).hostname if dl_url else ""
                        print(
                            f"[OTA-UPSTREAM] platform={plat_u or '?'} current_ver={cur_u or '?'} "
                            f"has_update={has_upd} target_ver={tgt_ver or '-'} host={dl_host or '-'}",
                            flush=True,
                        )
                except Exception:
                    pass
            if r.status == 200:
                try:
                    os.makedirs(CACHE_DIR, exist_ok=True)
                    with open(cache, "wb") as f:
                        f.write(data)
                except OSError:
                    pass
                self.send_response(200)
                self.send_header("Content-Type", r.getheader("Content-Type") or "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            if os.path.exists(cache):
                with open(cache, "rb") as f:
                    data = f.read()
                print(f"  >>> [CACHE] upstream {r.status}, отдаю кэш ({len(data)}b)")
                log_local(f"CACHE {self.path} (upstream {r.status})")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            # кэша нет, а Яндекс ответил 429/5xx — колонке отдаём локальный 200
            if upstream_soft_error(r.status):
                self._send_local_fallback(kind, f"upstream {r.status} на {self.path}")
                return
            self.send_response(r.status)
            self.end_headers()
        except Exception as e:
            if os.path.exists(cache):
                with open(cache, "rb") as f:
                    data = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            self._send_local_fallback(kind, f"нет связи с Яндексом ({e!r})")

    def proxy_upstream(self, dump_path=None, fallback=None):
        host = (self.headers.get("Host") or UPSTREAM_HOST).split(":")[0]
        ip = real_ip(host)
        try:
            body = self._read_body() if self.command in ("POST", "PUT") else None
            skip = ("host", "connection", "content-length", "accept-encoding", "transfer-encoding")
            hdrs = {k: v for k, v in self.headers.items() if k.lower() not in skip}
            r, data = self._upstream(host, ip, body, hdrs)
            log_yandex(f"{self.command} {self.path} -> {r.status} ({len(data)}b)")
            path_low = (self.path or "").lower()
            if ("check_updates" in path_low or "allow_update" in path_low) and data:
                try:
                    import urllib.parse as _u
                    u_info = json.loads(data.decode("utf-8", errors="ignore"))
                    if isinstance(u_info, dict) and (
                        "hasUpdate" in u_info or "version" in u_info or "downloadUrl" in u_info
                    ):
                        plat_u, cur_u = _parse_speaker_ua_and_query(self.headers.get("User-Agent", ""), self.path)
                        has_upd = "1" if u_info.get("hasUpdate") else "0"
                        tgt_ver = str(u_info.get("version") or "-")
                        dl_url = str(u_info.get("downloadUrl") or "")
                        dl_host = _u.urlparse(dl_url).hostname if dl_url else ""
                        print(
                            f"[OTA-UPSTREAM] platform={plat_u or '?'} current_ver={cur_u or '?'} "
                            f"has_update={has_upd} target_ver={tgt_ver or '-'} host={dl_host or '-'}",
                            flush=True,
                        )
                except Exception:
                    pass
            if dump_path and r.status == 200:
                try:
                    with open(dump_path, "wb") as f:
                        f.write(data)
                    print(f"  >>> [DUMP] настоящий ответ сохранён: {dump_path} ({len(data)}b)")
                except OSError as e:
                    print(f"  >>> [DUMP] не смог сохранить: {e}")
            elif dump_path:
                print(f"  >>> [DUMP] пропущен: Яндекс ответил {r.status}, в шаблон не пишем")
            # лимит/перегрузка Яндекса не должна долетать до колонки
            if fallback and upstream_soft_error(r.status):
                self._send_local_fallback(fallback, f"upstream {r.status} на {self.path}")
                return
            self.send_response(r.status)
            for k, v in r.getheaders():
                if k.lower() in ("content-type", "content-length", "cache-control", "etag", "last-modified"):
                    self.send_header(k, v)
            if not r.getheader("Content-Length"):
                self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)
            print(f"  >>> [PROXY] {self.command} {self.path} -> {r.status} ({len(data)}b) <<<")
            sys.stdout.flush()
        except Exception as e:
            if fallback:
                self._send_local_fallback(fallback, f"нет связи с Яндексом ({e!r})")
                return
            self.send_response(502)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")
            print(f"  !!! [PROXY] ошибка {self.path}: {e!r}")
            log_yandex(f"ERROR {self.path}: {e!r}")
            sys.stdout.flush()

# --- встроенный DNS (Windows: dnsmasq там нет) ---
DNS_NAMES = {b"quasar.yandex.net", b"scbh.yandex.net"}
SPEAKER_ONLY_DNS_NAMES = {b"quasar.yandex.ru"}
TARGET_SPEAKER_IPS = set()
_ACTIVE_DHCP_SRV = None
_ACTIVE_RDNSS_SRV = None
_LAST_FACTORY_204_TS = 0.0
_SEEN_SPEAKER_UAS = set()
_SEEN_SPEAKER_UAS_LOCK = threading.Lock()


def _parse_speaker_ua_and_query(ua, path):
    plat = ""
    ver = ""
    try:
        import urllib.parse as _u
        q = _u.parse_qs(_u.urlparse(path or "").query)
        ver = (q.get("version") or [""])[0].strip()
        plat = (q.get("platform") or q.get("device_type") or [""])[0].strip()
    except Exception:
        pass
    ua_s = str(ua or "").strip()
    if (not plat or not ver) and "/" in ua_s:
        ua_plat, _, ua_rest = ua_s.partition("/")
        ua_plat = ua_plat.strip()
        ua_ver = ua_rest.strip().split()[0] if ua_rest.strip() else ""
        if not plat and ua_plat:
            plat = ua_plat
        if not ver and ua_ver:
            ver = ua_ver
    return plat, ver


def _log_speaker_ua(client_ip, ua, path):
    plat, ver = _parse_speaker_ua_and_query(ua, path)
    if not plat and not ver:
        return
    clean_path = (path or "").split("?", 1)[0]
    key = (plat.lower(), ver.lower())
    with _SEEN_SPEAKER_UAS_LOCK:
        if key in _SEEN_SPEAKER_UAS:
            return
        _SEEN_SPEAKER_UAS.add(key)
    is_factory = "1" if ("factory" in ver.lower() or "factory" in str(ua or "").lower()) else "0"
    print(
        f"[SPEAKER-UA] ip={client_ip} platform={plat or '?'} version={ver or '?'} "
        f"is_factory={is_factory} path={clean_path or '/'}",
        flush=True,
    )
OTA_BLOCK_EXACT = {b"quasar.s3.yandex.net", b"storage.mds.yandex.net"}
OTA_BLOCK_SUFFIXES = (b".cdn.yandex.net",)
BLOCK_OTA_CDN = os.environ.get("EQUASAR_BLOCK_OTA_CDN") == "1"


def _is_speaker_dns_client(client_ip):
    ip = str(client_ip or "").strip().split("%", 1)[0].lower()
    if not ip:
        return False
    if ip.startswith("fd42:7a68:6f72:6100:") or ip.startswith("fe80:"):
        return True
    if ip.startswith("192.168.137.") and ip != "192.168.137.1":
        return True
    if ip in TARGET_SPEAKER_IPS or ip in COLUMN_IPS:
        return True
    if _ACTIVE_DHCP_SRV is not None:
        cur = str(getattr(_ACTIVE_DHCP_SRV, "target_ip", "") or "").strip().lower()
        if cur and ip == cur:
            return True
    return False


def _should_spoof_dns(qname, client_ip=None):
    if qname in DNS_NAMES:
        return True
    if qname in SPEAKER_ONLY_DNS_NAMES and _is_speaker_dns_client(client_ip):
        return True
    return False


def _is_ota_download_domain(qname):
    if not qname:
        return False
    if qname in OTA_BLOCK_EXACT:
        return True
    return any(qname.endswith(sfx) for sfx in OTA_BLOCK_SUFFIXES)


def _should_block_ota_domain(qname):
    return (
        BLOCK_OTA_CDN
        and (not MODE_DOWNGRADE)
        and (not MODE_OTA_ONLY)
        and (not MODE_PASSTHROUGH)
        and _is_ota_download_domain(qname)
    )


def _interface_ipv4s():
    """Собирает активные IPv4 со всех интерфейсов (включая хот-спот bridge100 / Mobile Hotspot)."""
    import re
    import subprocess
    found = []
    cmds = (
        [["ipconfig"]]
        if os.name == "nt"
        else [["ip", "-4", "addr", "show"], ["ifconfig"]]
    )
    ip_re = re.compile(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b")
    for cmd in cmds:
        try:
            out = subprocess.check_output(cmd, stderr=subprocess.DEVNULL, timeout=2).decode("utf-8", errors="ignore")
        except Exception:
            continue
        if cmd[0] == "ipconfig":
            for ln in out.splitlines():
                if "IPv4" in ln or "IP-адрес" in ln:
                    for m in ip_re.findall(ln):
                        if m not in found:
                            found.append(m)
        else:
            cur_iface = ""
            is_ifconfig = cmd[0] == "ifconfig"
            for ln in out.splitlines():
                if is_ifconfig and ln and not ln[0].isspace():
                    hdr_tok = ln.split(":", 1)[0].strip()
                    if hdr_tok:
                        cur_iface = hdr_tok
                s = ln.strip()
                if s.startswith("inet "):
                    if is_ifconfig and cur_iface and not (
                        cur_iface.startswith("en") or cur_iface.startswith("bridge")
                    ):
                        continue
                    parts = s.split()
                    if len(parts) >= 2:
                        ip = parts[1].split("/", 1)[0]
                        if ip_re.fullmatch(ip) and ip not in found:
                            found.append(ip)
        if found:
            break
    return found


_DARWIN_LOCAL_IPS_CACHE = (0.0, [])
_DARWIN_LOCAL_IPS_LOCK = threading.Lock()
_DARWIN_IP_BOUND_IF = 25
_DARWIN_LAN_IFINDEX = None


def _darwin_lan_ifindex():
    global _DARWIN_LAN_IFINDEX
    if sys.platform != "darwin":
        return 0
    if _DARWIN_LAN_IFINDEX is not None:
        return _DARWIN_LAN_IFINDEX
    idx = 0
    try:
        here = os.path.dirname(os.path.abspath(__file__))
        if here not in sys.path:
            sys.path.insert(0, here)
        import targeted_dhcp as _TD
        lan_ip = os.environ.get("EQUASAR_LOCAL_IP", "").strip()
        if not lan_ip or _is_vpn_or_virtual_ip(lan_ip):
            ips = local_ips()
            lan_ip = ips[0] if ips else ""
        iface = _TD.find_lan_iface_for_ip(lan_ip) if lan_ip else ""
        if iface:
            idx = socket.if_nametoindex(iface)
    except Exception:
        idx = 0
    _DARWIN_LAN_IFINDEX = idx
    return idx


def local_ips():
    """Все реальные LAN IPv4 этой машины (включая хот-споты, без VPN TUN 198.18/15 и виртуальных сетей)."""
    global _DARWIN_LOCAL_IPS_CACHE
    if sys.platform == "darwin":
        now_m = time.monotonic()
        with _DARWIN_LOCAL_IPS_LOCK:
            ts, cached = _DARWIN_LOCAL_IPS_CACHE
            if cached and (now_m - ts) < 10.0:
                return list(cached)
    env_ip = os.environ.get("EQUASAR_LOCAL_IP", "").strip()
    raw = []
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            if ip and not _is_vpn_or_virtual_ip(ip) and ip not in raw:
                raw.append(ip)
    except Exception:
        pass
    for ip in _interface_ipv4s():
        if ip and not _is_vpn_or_virtual_ip(ip) and ip not in raw:
            raw.append(ip)
    primary = _local_ip()
    if primary and not _is_vpn_or_virtual_ip(primary) and primary not in raw:
        raw.insert(0, primary)

    lan_first = [ip for ip in raw if _is_private_lan_ip(ip)]
    others = [ip for ip in raw if not _is_private_lan_ip(ip)]
    ordered = lan_first + others

    if env_ip and not _is_vpn_or_virtual_ip(env_ip):
        if os.name == "nt":
            env_prefix = ".".join(env_ip.split(".")[:2]) + "."
            kept = [env_ip]
            for ip in ordered:
                if ip == env_ip:
                    continue
                if ip == "192.168.137.1" or ip.startswith(env_prefix):
                    kept.append(ip)
            ordered = kept
        else:
            ordered = [env_ip] + [ip for ip in ordered if ip != env_ip]

    if ordered:
        result = ordered
    else:
        result = [LOCAL_IP] if (LOCAL_IP and not _is_vpn_or_virtual_ip(LOCAL_IP)) else ([env_ip] if env_ip else [LOCAL_IP])
    if sys.platform == "darwin":
        with _DARWIN_LOCAL_IPS_LOCK:
            _DARWIN_LOCAL_IPS_CACHE = (time.monotonic(), list(result))
    return result
DNS_UPSTREAMS = [("77.88.8.8", 53), ("8.8.8.8", 53), ("1.1.1.1", 53)]
DARWIN_DNS_UPSTREAMS = [("1.1.1.1", 53), ("8.8.8.8", 53), ("77.88.8.8", 53)]
_DARWIN_DNS_CACHE = {}
_DARWIN_DNS_CACHE_LOCK = threading.Lock()
_DARWIN_DNS_CACHE_TTL = 30.0
_ACTIVE_GATEWAY_IP = ""
_DNS_FWD_CACHE = {}
_DNS_FWD_CACHE_LOCK = threading.Lock()
_DNS_FWD_CACHE_TTL = 30.0
_DNS_FWD_FAIL_LOG_TS = {}
ACTIVE_ULA_IPV6 = ""
_DNS_FWD_POOL = None
_DNS_FWD_LOCK = threading.Lock()


def _dns_qname(data):
    """Возвращает (имя в нижнем регистре, qtype) или (None, None)."""
    try:
        if len(data) < 12:
            return None, None
        i = 12
        labels = []
        while i < len(data) and data[i]:
            n = data[i]
            if n & 0xC0:
                return None, None
            labels.append(data[i + 1:i + 1 + n])
            i += 1 + n
        qtype = int.from_bytes(data[i + 1:i + 3], "big") if i + 3 <= len(data) else None
        return b".".join(labels).lower(), qtype
    except Exception:
        return None, None


def _dns_reply(query, an_ip=None, an_ipv6=None):
    """Ответ: an_ip -> A-записи, an_ipv6 -> AAAA-записи; иначе NODATA."""
    qname, qtype = _dns_qname(query)
    # обрезаем question ровно до конца QNAME + 4 байта (qtype+qclass)
    i = 12
    while i < len(query) and query[i]:
        i += 1 + query[i]
    qend = min(len(query), i + 5)
    question = query[12:qend]
    flags = b"\x81\x80"                     # ответ, рекурсия доступна
    ttl = int(os.environ.get("DNS_TTL", "300")).to_bytes(4, "big")
    if an_ipv6 is not None:
        ips6 = [an_ipv6] if isinstance(an_ipv6, str) else [x for x in an_ipv6 if x]
        if not ips6:
            return _dns_reply(query)
        header = query[:2] + flags + b"\x00\x01" + len(ips6).to_bytes(2, "big") + b"\x00\x00\x00\x00"
        answer = b"".join(b"\xc0\x0c" + b"\x00\x1c" + b"\x00\x01" + ttl +
                          b"\x00\x10" + socket.inet_pton(socket.AF_INET6, ip6) for ip6 in ips6)
        return header + question + answer
    if an_ip is not None:
        ips = [an_ip] if isinstance(an_ip, str) else [x for x in an_ip if x]
        if not ips:
            return _dns_reply(query)
        header = query[:2] + flags + b"\x00\x01" + len(ips).to_bytes(2, "big") + b"\x00\x00\x00\x00"
        answer = b"".join(b"\xc0\x0c" + b"\x00\x01" + b"\x00\x01" + ttl +
                          b"\x00\x04" + socket.inet_aton(ip) for ip in ips)
        return header + question + answer
    header = query[:2] + flags + b"\x00\x01\x00\x00\x00\x00\x00\x00"
    return header + question


def _dns_nxdomain(query):
    i = 12
    while i < len(query) and query[i]:
        i += 1 + query[i]
    qend = min(len(query), i + 5)
    question = query[12:qend]
    # Response + recursion available + RCODE=3 (NXDOMAIN)
    return query[:2] + b"\x81\x83\x00\x01\x00\x00\x00\x00\x00\x00" + question


def _dns_forward(query):
    if sys.platform == "darwin":
        qname, qtype = _dns_qname(query)
        cache_key = (qname, qtype) if qname is not None else None
        if cache_key is not None and len(query) >= 2:
            now = time.monotonic()
            with _DARWIN_DNS_CACHE_LOCK:
                entry = _DARWIN_DNS_CACHE.get(cache_key)
                if entry is not None:
                    ts, cached = entry
                    if (now - ts) < _DARWIN_DNS_CACHE_TTL and len(cached) >= 12:
                        return query[:2] + cached[2:]
                    _DARWIN_DNS_CACHE.pop(cache_key, None)
        ifidx = _darwin_lan_ifindex()
        gw = str(_ACTIVE_GATEWAY_IP or "").strip()
        gw_valid = False
        if gw and _is_private_lan_ip(gw):
            try:
                mine_gw = set(local_ips())
            except Exception:
                mine_gw = set()
            gw_valid = gw not in mine_gw
        attempts = []
        seen_attempts = set()

        def _add_attempt(host, port, timeout_s, bound_if):
            key = (host, port, bound_if)
            if key not in seen_attempts:
                seen_attempts.add(key)
                attempts.append((host, port, timeout_s, bound_if))

        if ifidx > 0:
            _add_attempt("1.1.1.1", 53, 0.5, ifidx)
            _add_attempt("77.88.8.8", 53, 0.5, ifidx)
            if gw_valid:
                _add_attempt(gw, 53, 0.5, ifidx)
        if gw_valid:
            _add_attempt(gw, 53, 0.6, 0)
        for idx, (host, port) in enumerate(DARWIN_DNS_UPSTREAMS):
            _add_attempt(host, port, 0.6 if idx < 2 else 1.2, 0)
        t0 = time.monotonic()
        for host, port, timeout_s, bound_if in attempts:
            s = None
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                if bound_if > 0:
                    s.setsockopt(socket.IPPROTO_IP, _DARWIN_IP_BOUND_IF, struct.pack("I", bound_if))
                s.settimeout(timeout_s)
                s.sendto(query, (host, port))
                data, _ = s.recvfrom(4096)
                if data and len(data) >= 12:
                    if cache_key is not None:
                        now = time.monotonic()
                        with _DARWIN_DNS_CACHE_LOCK:
                            if len(_DARWIN_DNS_CACHE) > 256:
                                oldest_key = min(_DARWIN_DNS_CACHE, key=lambda k: _DARWIN_DNS_CACHE[k][0])
                                _DARWIN_DNS_CACHE.pop(oldest_key, None)
                            _DARWIN_DNS_CACHE[cache_key] = (now, data)
                    elapsed_ms = (time.monotonic() - t0) * 1000.0
                    if elapsed_ms > 300.0:
                        via = f"{host}(direct)" if bound_if > 0 else host
                        print(f"[dns-fwd] slow {elapsed_ms:.0f}ms {_dns_name(qname)} via {via}", flush=True)
                    return data
            except Exception:
                pass
            finally:
                if s is not None:
                    try:
                        s.close()
                    except Exception:
                        pass
        if qtype == 1 and qname:
            try:
                name_str = _dns_name(qname)
                mine = set(local_ips())
                if "LOCAL_IP" in globals():
                    mine.add(LOCAL_IP)
                infos = socket.getaddrinfo(name_str, None, socket.AF_INET)
                ips = []
                for info in infos:
                    cand = info[4][0]
                    if cand and cand not in mine and not _is_vpn_or_virtual_ip(cand) and cand not in ips:
                        ips.append(cand)
                if ips:
                    resp = _dns_reply(query, ips)
                    if cache_key is not None and len(resp) >= 12:
                        now = time.monotonic()
                        with _DARWIN_DNS_CACHE_LOCK:
                            if len(_DARWIN_DNS_CACHE) > 256:
                                oldest_key = min(_DARWIN_DNS_CACHE, key=lambda k: _DARWIN_DNS_CACHE[k][0])
                                _DARWIN_DNS_CACHE.pop(oldest_key, None)
                            _DARWIN_DNS_CACHE[cache_key] = (now, resp)
                    return resp
            except Exception:
                pass
        if qname:
            name_str = _dns_name(qname)
            now = time.monotonic()
            with _DARWIN_DNS_CACHE_LOCK:
                last_ts = _DNS_FWD_FAIL_LOG_TS.get(name_str, 0.0)
                should_log = (now - last_ts) >= 15.0
                if should_log:
                    _DNS_FWD_FAIL_LOG_TS[name_str] = now
            if should_log:
                print(f"[dns-fwd] failed {name_str}", flush=True)
        return None
    qname, qtype = _dns_qname(query)
    cache_key = (qname, qtype) if qname is not None else None
    if cache_key is not None and len(query) >= 2:
        now = time.monotonic()
        with _DNS_FWD_CACHE_LOCK:
            entry = _DNS_FWD_CACHE.get(cache_key)
            if entry is not None:
                ts, cached = entry
                if (now - ts) < _DNS_FWD_CACHE_TTL and len(cached) >= 12:
                    return query[:2] + cached[2:]
                _DNS_FWD_CACHE.pop(cache_key, None)

    upstreams = []
    gw = str(_ACTIVE_GATEWAY_IP or "").strip()
    if gw and _is_private_lan_ip(gw):
        try:
            mine = set(local_ips())
        except Exception:
            mine = set()
        if gw not in mine:
            upstreams.append((gw, 53))
    for hp in DNS_UPSTREAMS:
        if hp not in upstreams:
            upstreams.append(hp)

    for host, port in upstreams:
        s = None
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.settimeout(0.7)
            s.sendto(query, (host, port))
            data, _ = s.recvfrom(4096)
            if data and len(data) >= 12:
                if cache_key is not None:
                    now = time.monotonic()
                    with _DNS_FWD_CACHE_LOCK:
                        if len(_DNS_FWD_CACHE) > 256:
                            oldest_key = min(_DNS_FWD_CACHE, key=lambda k: _DNS_FWD_CACHE[k][0])
                            _DNS_FWD_CACHE.pop(oldest_key, None)
                        _DNS_FWD_CACHE[cache_key] = (now, data)
                return data
        except Exception:
            pass
        finally:
            if s is not None:
                try:
                    s.close()
                except Exception:
                    pass

    if qtype == 1 and qname:
        try:
            name_str = _dns_name(qname)
            mine = set(local_ips())
            if "LOCAL_IP" in globals():
                mine.add(LOCAL_IP)
            infos = socket.getaddrinfo(name_str, None, socket.AF_INET)
            ips = []
            for info in infos:
                cand = info[4][0]
                if cand and cand not in mine and not _is_vpn_or_virtual_ip(cand) and cand not in ips:
                    ips.append(cand)
            if ips:
                resp = _dns_reply(query, ips)
                if cache_key is not None and len(resp) >= 12:
                    now = time.monotonic()
                    with _DNS_FWD_CACHE_LOCK:
                        _DNS_FWD_CACHE[cache_key] = (now, resp)
                return resp
        except Exception:
            pass

    if qname:
        name_str = _dns_name(qname)
        now = time.monotonic()
        with _DNS_FWD_CACHE_LOCK:
            last_ts = _DNS_FWD_FAIL_LOG_TS.get(name_str, 0.0)
            should_log = (now - last_ts) >= 15.0
            if should_log:
                _DNS_FWD_FAIL_LOG_TS[name_str] = now
        if should_log:
            print(f"[dns-fwd] failed {name_str}", flush=True)
    return None


def _best_ips(client_ip=None):
    """Если клиент пришёл из другой подсети (хот-спот, второй Wi-Fi) — отвечаем IP из ЕГО сети."""
    cip = str(client_ip or "").strip().split("%", 1)[0]
    if cip.startswith("192.168.137.") and cip != "192.168.137.1":
        return ["192.168.137.1"]
    ips = local_ips()
    if client_ip and not client_ip.startswith("127."):
        net = client_ip.rsplit(".", 1)[0] + "."
        same = [ip for ip in ips if ip.startswith(net)]
        if same:
            return same
    # нет совпадения по подсети (или клиент локальный) — отдаём только основной IP,
    # чтобы не подсовывать VPN/виртуальные адаптеры
    return ips[:1]


def _dns_dst_tag(dst_ip):
    if not dst_ip:
        return ""
    s = str(dst_ip).strip()
    if s.startswith(("l2:", "wd:")):
        return f" [{s}]"
    if sys.platform != "darwin":
        return ""
    if s.startswith("fd42:7a68:6f72:6100:"):
        short = s[len("fd42:7a68:6f72:6100"):]
        return f" [@{short}]"
    return f" [@{s}]"


def _dns_handle(query, client_ip=None, dst_ip=None):
    qname, qtype = _dns_qname(query)
    dst_tag = _dns_dst_tag(dst_ip)
    if _should_spoof_dns(qname, client_ip):
        if qtype == 28 and ACTIVE_ULA_IPV6 and client_ip and ":" in str(client_ip):
            log_dns(f"{client_ip} AAAA {_dns_name(qname)} -> {ACTIVE_ULA_IPV6}{dst_tag}")
            return _dns_reply(query, an_ipv6=[ACTIVE_ULA_IPV6])
        # A спрашивают -> отдаём свой IP (или несколько); остальное -> NODATA
        ips = _best_ips(client_ip) if qtype == 1 else []
        log_dns(f"{client_ip or '-'} {'A' if qtype == 1 else 'TYPE' + str(qtype)} "
                f"{_dns_name(qname)} -> {','.join(ips) if ips else 'NODATA'}{dst_tag}")
        return _dns_reply(query, ips) if ips else _dns_reply(query)
    if _should_block_ota_domain(qname):
        log_dns(f"{client_ip or '-'} BLOCK-OTA {_dns_name(qname)} (type {qtype}) -> NXDOMAIN{dst_tag}")
        return _dns_nxdomain(query)
    if qtype == 28 and ACTIVE_ULA_IPV6:
        log_dns(f"{client_ip or '-'} AAAA-NODATA {_dns_name(qname)} -> NODATA{dst_tag}")
        return _dns_reply(query)
    log_dns(f"{client_ip or '-'} FORWARD {_dns_name(qname)} (type {qtype}){dst_tag}")
    return _dns_forward(query) or _dns_reply(query)


def _get_dns_fwd_pool():
    global _DNS_FWD_POOL
    if _DNS_FWD_POOL is None:
        with _DNS_FWD_LOCK:
            if _DNS_FWD_POOL is None:
                from concurrent.futures import ThreadPoolExecutor

                _DNS_FWD_POOL = ThreadPoolExecutor(max_workers=16, thread_name_prefix="equasar-dns-fwd")
    return _DNS_FWD_POOL


def _send_forwarded(sock, data, addr, dst_ip=None):
    try:
        sock.sendto(_dns_handle(data, addr[0], dst_ip=dst_ip), addr)
    except OSError:
        pass
    except Exception as e:
        print(f"[!] DNS FWD: {e!r}", flush=True)


def _dns_dispatch_udp(sock, data, addr, dst_ip=None):
    qname, qtype = _dns_qname(data)
    if _should_spoof_dns(qname, addr[0]) or _should_block_ota_domain(qname) or (qtype == 28 and ACTIVE_ULA_IPV6):
        sock.sendto(_dns_handle(data, addr[0], dst_ip=dst_ip), addr)
        return
    _get_dns_fwd_pool().submit(_send_forwarded, sock, data, addr, dst_ip)


def run_dns(port=53):
    try:
        udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        udp.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if sys.platform == "darwin" and hasattr(socket, "SO_REUSEPORT"):
            try:
                udp.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            except OSError:
                pass
        win_bind_ip = os.environ.get("EQUASAR_LOCAL_IP", "").strip() if os.name == "nt" else ""
        mac_bind_ip = (os.environ.get("EQUASAR_LOCAL_IP", "").strip() or globals().get("LOCAL_IP", "")) if sys.platform == "darwin" else ""
        if win_bind_ip and not _is_vpn_or_virtual_ip(win_bind_ip):
            try:
                udp.bind((win_bind_ip, port))
            except OSError:
                udp.bind((BIND_IP, port))
        elif sys.platform == "darwin":
            bound_specific = False
            if mac_bind_ip and not _is_vpn_or_virtual_ip(mac_bind_ip):
                try:
                    udp.bind((mac_bind_ip, port))
                    bound_specific = True
                except OSError:
                    bound_specific = False
            if not bound_specific:
                udp.bind((BIND_IP, port))
        else:
            udp.bind((BIND_IP, port))
        _ips = ", ".join(local_ips())
        print(f"[*] DNS сервер слушает UDP {port} (quasar.* -> {_ips})", flush=True)

        def udp_loop():
            dst_tag = (mac_bind_ip or "v4") if sys.platform == "darwin" else None
            while True:
                try:
                    data, addr = udp.recvfrom(4096)
                    if data:
                        _dns_dispatch_udp(udp, data, addr, dst_ip=dst_tag)
                except ConnectionResetError as e:
                    if os.name == "nt":
                        continue
                    print(f"[!] DNS UDP: {e!r}")
                except Exception as e:
                    print(f"[!] DNS UDP: {e!r}")

        threading.Thread(target=udp_loop, daemon=True).start()

        # Optional IPv6 DNS (UDP/TCP :53) for unicast RDNSS mode
        try:
            udp6 = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
            udp6.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if hasattr(socket, "SO_REUSEPORT"):
                try:
                    udp6.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
                except OSError:
                    pass
            udp6.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            udp6.bind(("::", port))

            def udp6_loop():
                dst_tag = "::" if sys.platform == "darwin" else None
                while True:
                    try:
                        data, addr = udp6.recvfrom(4096)
                        if data:
                            _dns_dispatch_udp(udp6, data, addr, dst_ip=dst_tag)
                    except ConnectionResetError as e:
                        if os.name == "nt":
                            continue
                        print(f"[!] DNS6 UDP: {e!r}")
                    except Exception as e:
                        print(f"[!] DNS6 UDP: {e!r}")

            threading.Thread(target=udp6_loop, daemon=True).start()

            tcp6 = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
            tcp6.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if sys.platform == "darwin" and hasattr(socket, "SO_REUSEPORT"):
                try:
                    tcp6.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
                except OSError:
                    pass
            tcp6.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            tcp6.bind(("::", port))
            tcp6.listen(16)

            def tcp6_loop():
                while True:
                    try:
                        conn, _ = tcp6.accept()
                    except Exception:
                        continue
                    threading.Thread(target=_dns_tcp_conn, args=(conn,), daemon=True).start()

            threading.Thread(target=tcp6_loop, daemon=True).start()
            print(f"[*] DNS6 сервер слушает UDP/TCP {port} (IPv6 -> {_ips})", flush=True)
        except OSError as e6:
            print(f"[!] IPv6 DNS :{port} недоступен: {e6}", flush=True)

        if sys.platform == "darwin":
            tcp = None
            try:
                tcp_cand = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                tcp_cand.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                if hasattr(socket, "SO_REUSEPORT"):
                    try:
                        tcp_cand.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
                    except OSError:
                        pass
                bound_specific = False
                if mac_bind_ip and not _is_vpn_or_virtual_ip(mac_bind_ip):
                    try:
                        tcp_cand.bind((mac_bind_ip, port))
                        bound_specific = True
                    except OSError:
                        bound_specific = False
                if not bound_specific:
                    tcp_cand.bind((BIND_IP, port))
                tcp_cand.listen(16)
                tcp = tcp_cand
            except OSError as e_tcp:
                print(f"[!] IPv4 TCP DNS :{port} недоступен (UDP :{port} активен): {e_tcp}", flush=True)
                while True:
                    time.sleep(60)
        else:
            tcp = None
            try:
                tcp_cand = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                tcp_cand.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                if os.name == "nt" and win_bind_ip and not _is_vpn_or_virtual_ip(win_bind_ip):
                    try:
                        tcp_cand.bind((win_bind_ip, port))
                    except OSError:
                        tcp_cand.bind((BIND_IP, port))
                else:
                    tcp_cand.bind((BIND_IP, port))
                tcp_cand.listen(16)
                tcp = tcp_cand
            except OSError as e_tcp:
                if os.name == "nt":
                    print(f"[!] IPv4 TCP DNS :{port} недоступен (UDP :{port} активен): {e_tcp}", flush=True)
                    while True:
                        time.sleep(60)
                raise

        while True:
            try:
                conn, _ = tcp.accept()
            except Exception:
                continue
            threading.Thread(target=_dns_tcp_conn, args=(conn,), daemon=True).start()
    except Exception as e:
        print(f"[!] Ошибка запуска DNS на порту {port}: {e}")


def start_ula_dns_listeners(port, ula_ips):
    """Bind per-ULA UDP6 sockets on :port so replies always carry the exact destination source IP."""
    bound = []
    if not ula_ips:
        return bound

    def _loop(sock, ip6):
        while True:
            try:
                data, addr = sock.recvfrom(4096)
            except ConnectionResetError:
                if os.name == "nt":
                    continue
                break
            except OSError as exc:
                if sys.platform == "darwin":
                    if exc.errno == errno.EBADF or not ACTIVE_ULA_IPV6:
                        break
                    print(f"[!] DNS6 ULA recv ({ip6}): {exc}", flush=True)
                    continue
                break
            except Exception as e:
                print(f"[!] DNS6 ULA ({ip6}): {e!r}", flush=True)
                continue
            if data:
                if sys.platform == "darwin":
                    try:
                        _dns_dispatch_udp(sock, data, addr, dst_ip=ip6)
                    except OSError as exc:
                        print(f"[!] DNS6 ULA send ({ip6} -> {addr[0]}): {exc}", flush=True)
                        continue
                    except Exception as e:
                        print(f"[!] DNS6 ULA ({ip6}): {e!r}", flush=True)
                else:
                    try:
                        _dns_dispatch_udp(sock, data, addr)
                    except ConnectionResetError:
                        if os.name == "nt":
                            continue
                        break
                    except OSError:
                        break
                    except Exception as e:
                        print(f"[!] DNS6 ULA ({ip6}): {e!r}", flush=True)

    for ip6 in ula_ips:
        s = None
        for attempt in range(2):
            try:
                cand = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
                cand.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                if hasattr(socket, "SO_REUSEPORT"):
                    try:
                        cand.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
                    except OSError:
                        pass
                cand.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
                cand.bind((ip6, port))
                s = cand
                break
            except OSError as exc:
                try:
                    cand.close()
                except OSError:
                    pass
                if exc.errno in (49, 10049) and attempt == 0:
                    time.sleep(0.6)
                    continue
                print(f"[!] DNS6 ULA bind {ip6}:{port}: {exc}", flush=True)
                break
        if s is not None:
            bound.append(s)
            threading.Thread(target=_loop, args=(s, ip6), daemon=True, name=f"equasar-dns6-{ip6}").start()

    if bound:
        print(
            f"[*] DNS6 ULA-сокеты слушают :{port} на {len(bound)} адресах "
            f"({ula_ips[0]}..{ula_ips[-1]})",
            flush=True,
        )
    return bound


def _dns_tcp_conn(conn):
    try:
        peer = conn.getpeername()[0]
        conn.settimeout(5)
        head = conn.recv(2)
        if len(head) < 2:
            return
        n = int.from_bytes(head, "big")
        data = b""
        while len(data) < n:
            chunk = conn.recv(n - len(data))
            if not chunk:
                break
            data += chunk
        resp = _dns_handle(data, peer)
        conn.sendall(len(resp).to_bytes(2, "big") + resp)
    except Exception:
        pass
    finally:
        try:
            conn.close()
        except Exception:
            pass


class ReusableServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    allow_reuse_address = True
    ssl_context = None

    def finish_request(self, request, client_address):
        if self.ssl_context is not None:
            ssl_sock = None
            try:
                request.settimeout(10)
                ssl_sock = self.ssl_context.wrap_socket(
                    request,
                    server_side=True,
                    do_handshake_on_connect=False,
                )
                ssl_sock.do_handshake()
                request = ssl_sock
            except (ssl.SSLError, OSError) as exc:
                sni = getattr(ssl_sock, "_zhora_sni", "") or getattr(request, "_zhora_sni", "")
                sni_tag = f" (sni={sni})" if sni else ""
                print(f"[TLS!] {client_address[0]}: {exc!r}{sni_tag}", flush=True)
                for sock_to_close in (ssl_sock, request):
                    if sock_to_close is not None:
                        try:
                            sock_to_close.close()
                        except OSError:
                            pass
                return
        return super().finish_request(request, client_address)


class ReusableServer6(ReusableServer):
    address_family = socket.AF_INET6
    allow_reuse_address = True

    def server_bind(self):
        self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        super().server_bind()


def run_http(port=80):
    try:
        try:
            httpd6 = ReusableServer6(("::", port), EquasarHandler)
            threading.Thread(target=httpd6.serve_forever, daemon=True, name="equasar-http6").start()
            print(f"[*] HTTP6 сервер слушает порт {port}...", flush=True)
        except OSError as e6:
            print(f"[!] IPv6 HTTP :{port} недоступен: {e6}", flush=True)
        httpd = ReusableServer((BIND_IP, port), EquasarHandler)
        print(f"[*] HTTP сервер слушает порт {port}...", flush=True)
        httpd.serve_forever()
    except Exception as e:
        print(f"[!] Ошибка запуска HTTP на порту {port}: {e}")

def run_https(cert_file, key_file, port=443):
    try:
        ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        # старые прошивки (Mini 2019) умеют только TLS 1.2 и ниже — не отсекаем их
        try:
            ctx.minimum_version = ssl.TLSVersion.TLSv1
            ctx.set_ciphers("DEFAULT@SECLEVEL=0")
        except (AttributeError, ValueError, ssl.SSLError):
            pass
        ctx.load_cert_chain(certfile=cert_file, keyfile=key_file)
        def _factory_sni_cb(ssl_sock, server_name, _ctx):
            try:
                ssl_sock._zhora_sni = str(server_name or "")
                ts_204 = _LAST_FACTORY_204_TS
                if ts_204 > 0.0:
                    elapsed = time.monotonic() - ts_204
                    if 0.0 <= elapsed < 2.5:
                        wait = min(2.5, 2.5 - elapsed)
                        print(
                            f"[TLS] factory clock-sync wait {wait:.2f}s "
                            f"(sni={server_name or '-'})",
                            flush=True,
                        )
                        time.sleep(wait)
            except Exception:
                pass
            return None

        ctx.sni_callback = _factory_sni_cb
        try:
            httpd6 = ReusableServer6(("::", port), EquasarHandler)
            httpd6.ssl_context = ctx
            threading.Thread(target=httpd6.serve_forever, daemon=True, name="equasar-https6").start()
            print(f"[*] HTTPS6 сервер слушает порт {port} (с сертификатами)...", flush=True)
        except OSError as e6:
            print(f"[!] IPv6 HTTPS :{port} недоступен: {e6}", flush=True)
        httpd = ReusableServer((BIND_IP, port), EquasarHandler)
        httpd.ssl_context = ctx
        print(f"[*] HTTPS сервер слушает порт {port} (с сертификатами)...", flush=True)
        httpd.serve_forever()
    except Exception as e:
        print(f"[!] Ошибка запуска HTTPS на порту {port}: {e}")

def find_certificates():
    base_dir = os.path.dirname(os.path.abspath(__file__))
    candidates = [
        (os.path.join(BASE_DIR, "certs", "fullchain.pem"),
         os.path.join(BASE_DIR, "certs", "quasar-all.key")),
        (os.path.join(base_dir, "certs", "fullchain.pem"),
         os.path.join(base_dir, "certs", "quasar-all.key")),
        (os.path.join(base_dir, "..", "certs", "fullchain.pem"),
         os.path.join(base_dir, "..", "certs", "quasar-all.key")),
        (os.path.join(base_dir, "..", "nginx-win", "nginx-1.26.2", "conf", "certs", "fullchain.pem"),
         os.path.join(base_dir, "..", "nginx-win", "nginx-1.26.2", "conf", "certs", "quasar-all.key")),
    ]
    for cert_path, key_path in candidates:
        if os.path.exists(cert_path) and os.path.exists(key_path):
            return cert_path, key_path
    return None, None

def _is_parent_alive(parent_pid):
    """Cross-platform check whether the parent daemon process is still running."""
    if parent_pid <= 1:
        return True
    if os.name == "nt":
        try:
            import ctypes
            SYNCHRONIZE = 0x00100000
            WAIT_OBJECT_0 = 0
            h = ctypes.windll.kernel32.OpenProcess(SYNCHRONIZE, False, int(parent_pid))
            if not h:
                return False
            try:
                rc = ctypes.windll.kernel32.WaitForSingleObject(h, 0)
                return rc != WAIT_OBJECT_0
            finally:
                ctypes.windll.kernel32.CloseHandle(h)
        except Exception:
            return True
    try:
        os.kill(int(parent_pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return True


def _start_stop_watcher(on_stop=None):
    """Следит за stop.flag, active_run.id, родительским PID и лимитом времени жизни."""
    stop_flag = os.path.join(BASE_DIR, "stop.flag")
    active_run_file = os.path.join(BASE_DIR, "active_run.id")
    my_run_id = os.environ.get("EQUASAR_RUN_ID", "").strip()
    try:
        parent_pid = int(os.environ.get("EQUASAR_PARENT_PID", "0") or 0)
    except ValueError:
        parent_pid = 0
    try:
        max_life = float(os.environ.get("EQUASAR_MAX_LIFETIME_SEC", "1800") or 1800)
    except ValueError:
        max_life = 1800.0
    max_life = max(60.0, max_life)
    started = time.monotonic()

    def _finish(superseded=False):
        if on_stop is not None:
            def _invoke():
                try:
                    on_stop(superseded=superseded)
                except TypeError:
                    on_stop()
                except Exception:
                    pass
            if os.name == "nt":
                t = threading.Thread(target=_invoke, daemon=True, name="equasar-on-stop")
                t.start()
                t.join(timeout=8.0)
            else:
                _invoke()
        sys.stdout.flush()
        os._exit(0)

    def _watch():
        while True:
            try:
                if os.path.exists(stop_flag):
                    print("[stop] stop.flag detected, exiting")
                    _finish(superseded=False)
                if my_run_id and os.path.exists(active_run_file):
                    with open(active_run_file, "r", encoding="utf-8", errors="ignore") as f:
                        current = f.read().strip()
                    if current and current != my_run_id:
                        print(f"[stop] superseded by run {current}, exiting")
                        _finish(superseded=True)
                if parent_pid > 1 and not _is_parent_alive(parent_pid):
                    print(f"[stop] parent pid {parent_pid} exited, stopping stand")
                    _finish(superseded=False)
                if (time.monotonic() - started) >= max_life:
                    print(f"[stop] max lifetime ({int(max_life)}s) reached, exiting")
                    _finish(superseded=False)
            except Exception:
                pass
            time.sleep(0.5)

    threading.Thread(target=_watch, daemon=True, name="equasar-stop-watch").start()


def main():
    global MODE_DOWNGRADE, MODE_PASSTHROUGH, MODE_OTA_ONLY
    parser = argparse.ArgumentParser(description="eQuasar Server for Yandex Station Lite 1")
    parser.add_argument("--downgrade", action="store_true", help="Включить режим даунгрейда на уязвимую прошивку")
    parser.add_argument("--ota-only", action="store_true",
                        help="Только прошивка (Mini): отдавать манифест и zip, всё остальное — в Яндекс")
    parser.add_argument("--passthrough", action="store_true",
                        help="Прозрачный режим: всё проксируется в настоящий Яндекс (для диагностики TLS)")
    parser.add_argument("--dns", action="store_true",
                        help="Поднять встроенный DNS на :53 (Windows; на Linux/macOS обычно dnsmasq)")
    parser.add_argument("--dhcp-target-ip", default="",
                        help="Безопасный локальный DHCP :67 строго для указанного IP/MAC колонки")
    parser.add_argument("--dhcp-target-mac", default="",
                        help="MAC-адрес колонки для локального DHCP :67")
    parser.add_argument("--gateway-ip", default="",
                        help="IP домашнего роутера (шлюза) для локального DHCP :67")
    parser.add_argument("--win-l2-arp", action="store_true",
                        help="Включить L2 ARP/DNS перехват на Windows без Wi-Fi (если установлен Npcap)")
    parser.add_argument("--work-dir", default="", help="Рабочий каталог данных стенда")
    parser.add_argument("--local-ip", default="", help="Локальный IPv4 LAN для DNS/HTTP")
    parser.add_argument("--run-id", default="", help="Идентификатор запуска стенда")
    parser.add_argument("--parent-pid", default="", help="PID родительского процесса")
    parser.add_argument("--log-file", default="", help="Путь для записи лога стенда")
    args = parser.parse_args()

    if args.downgrade or os.environ.get("EQUASAR_MODE") == "downgrade":
        MODE_DOWNGRADE = True
    if args.ota_only or os.environ.get("EQUASAR_MODE") == "ota":
        MODE_OTA_ONLY = True
    if args.passthrough or os.environ.get("EQUASAR_MODE") == "passthrough":
        MODE_PASSTHROUGH = True

    # создаём файлы логов сразу, чтобы они были даже без активности
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        for _n in ("yandex.log", "local.log", "dns.log"):
            open(os.path.join(LOG_DIR, _n), "a", encoding="utf-8").close()
    except OSError as e:
        print(f"[!] не смог создать логи в {LOG_DIR}: {e}")

    if os.name == "nt":
        try:
            import subprocess as _sp
            _flags = getattr(_sp, "CREATE_NO_WINDOW", 0)
            _my_pid = os.getpid()
            _my_ppid = os.getppid()
            _cleanup_ps = (
                f"$killed = 0; "
                f"Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | "
                f"Where-Object {{ $_.ProcessId -ne {_my_pid} -and $_.ProcessId -ne {_my_ppid} "
                f"-and ($_.Name -like 'python*' -or $_.Name -like 'zhora-engine*') "
                f"-and ($_.CommandLine -like '*equasar_server.py*' -or $_.CommandLine -like '*--run-equasar*') }} | "
                f"ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue; $killed++ }}; "
                f"if ($killed -gt 0) {{ Write-Output 'KILLED' }}"
            )
            _cl = _sp.run(
                ["powershell", "-NoProfile", "-Command", _cleanup_ps],
                capture_output=True,
                timeout=5,
                check=False,
                creationflags=_flags,
            )
            if b"KILLED" in (_cl.stdout or b""):
                time.sleep(0.5)
        except Exception:
            pass
        try:
            import subprocess as _sp
            _rule_name = "Station Zhora Setup"
            _flags = getattr(_sp, "CREATE_NO_WINDOW", 0)
            _chk = _sp.run(
                ["netsh", "advfirewall", "firewall", "show", "rule", f"name={_rule_name}", "verbose"],
                capture_output=True,
                timeout=4,
                check=False,
                creationflags=_flags,
            )
            _chk_out = (_chk.stdout or b"").decode("utf-8", errors="replace").lower()
            if _chk.returncode != 0 or sys.executable.lower() not in _chk_out:
                if _chk.returncode == 0:
                    _sp.run(
                        ["netsh", "advfirewall", "firewall", "delete", "rule", f"name={_rule_name}"],
                        capture_output=True,
                        timeout=4,
                        check=False,
                        creationflags=_flags,
                    )
                _sp.run(
                    [
                        "netsh", "advfirewall", "firewall", "add", "rule",
                        f"name={_rule_name}", "dir=in", "action=allow",
                        f"program={sys.executable}", "profile=private,domain,public",
                    ],
                    capture_output=True,
                    timeout=5,
                    check=False,
                    creationflags=_flags,
                )
        except Exception:
            pass

    cert_path, key_path = find_certificates()
    if not cert_path or not key_path:
        print("[!] Ошибка: Сертификаты fullchain.pem и quasar-all.key не найдены.")
        sys.exit(1)

    if OTA_FILE:
        print(f"[OTA] {os.path.basename(OTA_FILE)} | версия {OTA_VERSION} | crc32 {_ota_crc()} | "
              f"модель {OTA_PLATFORM} | отдаём по {OTA_PREFIX}")
    else:
        print("[OTA] в firmware/ нет .zip — режим отката будет отдавать 404")
    print("==================================================================")
    print("      eQuasar Server — Кроссплатформенный сервер eQuasar          ")
    print(f"      build {BUILD}")
    if MODE_PASSTHROUGH:
        print("[РЕЖИМ] PASSTHROUGH — всё уходит в настоящий Яндекс, подмены выключены")
    if MODE_OTA_ONLY:
        print("[РЕЖИМ] OTA-ONLY — только прошивка: манифест и zip, всё остальное в Яндекс (ADB не включаем)")
    if SYNC_LOCAL:
        print("[РЕЖИМ] SYNC_LOCAL=1 — sync из локального шаблона (Яндекс не спрашиваем)")
    else:
        print("[РЕЖИМ] sync: настоящий ответ Яндекса + adbd (429/5xx → локальный шаблон)")
    print("==================================================================")
    if MODE_DOWNGRADE:
        print("РЕЖИМ: [ДАУНГРЕЙД] — Отдача официальной уязвимой прошивки Яндекса")
    else:
        print("РЕЖИМ: [ВЗЛОМ / АКТИВАЦИЯ] — Включение ADB, обновления заблокированы")
    print("Сертификаты загружены из:", os.path.dirname(cert_path))
    print("Готов принимать запросы от Станции Лайт на портах 80 и 443.")
    print("Нажмите Ctrl+C для остановки.")
    print("------------------------------------------------------------------")

    # порты можно переопределить (удобно для проверки, когда 80/443 заняты)
    dhcp_srv = None
    rdnss_srv = None
    l2_dns_srv = None
    wd_dns_srv = None
    ula_dns_socks = []
    wire_diag_proc = None
    wire_diag_file = None
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    dhcp_ip = (args.dhcp_target_ip or os.environ.get("EQUASAR_DHCP_TARGET_IP") or "").strip()
    dhcp_mac = (args.dhcp_target_mac or os.environ.get("EQUASAR_DHCP_TARGET_MAC") or "").strip()
    global _ACTIVE_DHCP_SRV, _ACTIVE_GATEWAY_IP
    gateway_ip = (args.gateway_ip or os.environ.get("EQUASAR_GATEWAY_IP") or "").strip()
    local_for_dhcp = (local_ips() or [LOCAL_IP])[0]
    fallback_gw = local_for_dhcp.rsplit(".", 1)[0] + ".1"
    if (
        gateway_ip
        and _is_private_lan_ip(gateway_ip)
        and gateway_ip != local_for_dhcp
        and gateway_ip.rsplit(".", 1)[0] == local_for_dhcp.rsplit(".", 1)[0]
    ):
        gw_for_dhcp = gateway_ip
    else:
        gw_for_dhcp = fallback_gw
        if gateway_ip:
            print(
                f"[!] Игнорирую шлюз {gateway_ip} (не из подсети {local_for_dhcp}) -> использую {gw_for_dhcp}",
                flush=True,
            )
    _ACTIVE_GATEWAY_IP = gw_for_dhcp

    def _on_mac_learned(mac_b):
        if rdnss_srv is not None:
            rdnss_srv.set_target_mac(mac_b)
        if l2_dns_srv is not None:
            l2_dns_srv.set_target_mac(mac_b)

    def _on_l2_ip_learned(ip_str):
        norm = str(ip_str or "").strip().lower()
        if norm:
            TARGET_SPEAKER_IPS.add(norm)
            if dhcp_srv is not None and dhcp_srv.target_ip != ip_str:
                dhcp_srv.target_ip = ip_str

    def _on_dhcp_ip_learned(ip_str):
        norm = str(ip_str or "").strip().lower()
        if norm:
            TARGET_SPEAKER_IPS.add(norm)
            if l2_dns_srv is not None:
                l2_dns_srv.set_target_ip(ip_str)

    if dhcp_ip:
        TARGET_SPEAKER_IPS.add(dhcp_ip.lower())
        here = os.path.dirname(os.path.abspath(__file__))
        if here not in sys.path:
            sys.path.insert(0, here)
        try:
            import targeted_dhcp as _TD

            dhcp_srv = _TD.TargetedDhcpServer(
                target_ip=dhcp_ip,
                local_ip=local_for_dhcp,
                gateway_ip=gw_for_dhcp,
                target_mac=dhcp_mac,
                lease_seconds=300,
                log_fn=lambda msg: print(msg, flush=True),
                on_activity_fn=lambda ev: rdnss_srv.trigger_burst(f"dhcp-{ev.lower()}") if rdnss_srv is not None else None,
                on_mac_learned_fn=_on_mac_learned,
                on_ip_learned_fn=_on_dhcp_ip_learned,
            )
            _ACTIVE_DHCP_SRV = dhcp_srv
        except Exception as exc:
            print(f"[!] Локальный DHCP: {exc}", flush=True)
            dhcp_srv = None

        try:
            import targeted_rdnss as _TR

            rdnss_srv = _TR.TargetedRdnssAdvertiser(
                target_ip=dhcp_ip,
                local_ip=local_for_dhcp,
                target_mac=dhcp_mac,
                lease_seconds=120,
                log_fn=lambda msg: print(msg, flush=True),
            )
        except Exception as exc:
            print(f"[!] Локальный IPv6 RDNSS: {exc}", flush=True)
            rdnss_srv = None

        try:
            if os.name != "nt" or args.win_l2_arp or os.environ.get("EQUASAR_WIN_L2_ARP") == "1":
                import targeted_l2_dns as _TL2

                l2_dns_srv = _TL2.TargetedL2DnsInterceptor(
                    target_ip=dhcp_ip,
                    local_ip=local_for_dhcp,
                    gateway_ip=gw_for_dhcp,
                    dns_handler=lambda q, cip, dip: _dns_handle(q, cip, dst_ip=f"l2:{dip}"),
                    target_mac=dhcp_mac,
                    log_fn=lambda msg: print(msg, flush=True),
                    on_ip_learned_fn=_on_l2_ip_learned,
                )
        except Exception as exc:
            print(f"[!] [l2-dns] init: {exc}", flush=True)
            l2_dns_srv = None

    if os.name == "nt" and (args.dns or os.environ.get("BUILTIN_DNS") == "1"):
        try:
            import windivert_dns as _WD

            wd_dns_srv = _WD.WinDivertHotspotDnsInterceptor(
                dns_handler=lambda q, cip, dip: _dns_handle(q, cip, dst_ip=f"wd:{dip}"),
                log_fn=lambda msg: print(msg, flush=True),
                on_ip_learned_fn=_on_l2_ip_learned,
            )
        except Exception as exc:
            print(f"[!] [windivert-dns] init: {exc}", flush=True)
            wd_dns_srv = None

    def _stop_helpers(superseded=False):
        global ACTIVE_ULA_IPV6, _ACTIVE_DHCP_SRV, _ACTIVE_RDNSS_SRV
        nonlocal wire_diag_proc, wire_diag_file
        if wd_dns_srv is not None:
            try:
                wd_dns_srv.stop(keep_firewall_rule=superseded)
            except Exception:
                pass
        if l2_dns_srv is not None:
            try:
                l2_dns_srv.stop(restore_arp=(not superseded))
            except Exception:
                pass
        ACTIVE_ULA_IPV6 = ""
        _ACTIVE_DHCP_SRV = None
        _ACTIVE_RDNSS_SRV = None
        if wire_diag_proc is not None:
            try:
                wire_diag_proc.terminate()
                wire_diag_proc.wait(timeout=1.5)
            except Exception:
                try:
                    wire_diag_proc.kill()
                except Exception:
                    pass
            wire_diag_proc = None
        if wire_diag_file is not None:
            try:
                wire_diag_file.close()
            except Exception:
                pass
            wire_diag_file = None
        for s in list(ula_dns_socks):
            try:
                s.close()
            except OSError:
                pass
        ula_dns_socks.clear()
        if rdnss_srv is not None:
            try:
                rdnss_srv.stop(keep_shared=superseded)
            except Exception:
                pass
        if dhcp_srv is not None:
            try:
                dhcp_srv.stop()
            except Exception:
                pass

    _start_stop_watcher(on_stop=_stop_helpers if (dhcp_srv or rdnss_srv or l2_dns_srv or wd_dns_srv) else None)
    _hp = int(os.environ.get("HTTP_PORT", "80"))
    _sp = int(os.environ.get("HTTPS_PORT", "443"))
    t_http = threading.Thread(target=run_http, args=(_hp,), daemon=True)
    t_https = threading.Thread(target=run_https, args=(cert_path, key_path, _sp), daemon=True)
    t_dns = None
    if args.dns or os.environ.get("BUILTIN_DNS") == "1":
        _dp = int(os.environ.get("DNS_PORT", "53"))
        t_dns = threading.Thread(target=run_dns, args=(_dp,), daemon=True)

    t_http.start()
    t_https.start()
    if t_dns:
        t_dns.start()
        if rdnss_srv is not None:
            time.sleep(0.2)

    if dhcp_srv is not None:
        try:
            dhcp_srv.start()
        except Exception as exc:
            print(f"[!] Локальный DHCP: {exc}", flush=True)
            dhcp_srv = None

    if rdnss_srv is not None:
        global ACTIVE_ULA_IPV6, _ACTIVE_RDNSS_SRV
        try:
            if dhcp_srv is not None and dhcp_srv.target_mac and rdnss_srv.target_mac is None:
                rdnss_srv.target_mac = dhcp_srv.target_mac
            if rdnss_srv.start():
                _ACTIVE_RDNSS_SRV = rdnss_srv
                if (
                    os.environ.get("EQUASAR_WIRE_DIAG") == "1"
                    and sys.platform == "darwin"
                    and os.path.isfile("/usr/sbin/tcpdump")
                ):
                    try:
                        import subprocess as _sp
                        iface = getattr(rdnss_srv, "_iface", "")
                        mac_b = getattr(rdnss_srv, "target_mac", None)
                        if iface and mac_b and len(mac_b) == 6:
                            mac_str = ":".join(f"{b:02x}" for b in mac_b)
                            bpf = (
                                f"(ether host {mac_str} and "
                                "(icmp6 or udp port 53 or tcp port 80 or tcp port 443)) "
                                "or udp port 67 or udp port 68"
                            )
                            os.makedirs(LOG_DIR, exist_ok=True)
                            wire_diag_file = open(
                                os.path.join(LOG_DIR, "wire_diag.log"),
                                "w",
                                encoding="utf-8",
                                buffering=1,
                            )
                            wire_diag_proc = _sp.Popen(
                                [
                                    "/usr/sbin/tcpdump",
                                    "-l", "-n", "-e", "-tt",
                                    "-i", iface,
                                    "-c", "2000",
                                    bpf,
                                ],
                                stdin=_sp.DEVNULL,
                                stdout=wire_diag_file,
                                stderr=_sp.STDOUT,
                            )
                            print(
                                f"[rdnss] macOS wire_diag capture started -> log/wire_diag.log "
                                f"(iface={iface}, mac={mac_str})",
                                flush=True,
                            )
                    except Exception as exc:
                        print(f"[!] macOS wire_diag capture failed: {exc}", flush=True)
                        if wire_diag_file is not None:
                            try:
                                wire_diag_file.close()
                            except Exception:
                                pass
                            wire_diag_file = None
                if getattr(rdnss_srv, "_ula_added", False):
                    ACTIVE_ULA_IPV6 = getattr(rdnss_srv, "_local_ipv6", "")
                    if t_dns is not None:
                        _dp = int(os.environ.get("DNS_PORT", "53"))
                        ula_dns_socks.extend(
                            start_ula_dns_listeners(_dp, getattr(rdnss_srv, "_ula_ips", []))
                        )
            else:
                rdnss_srv = None
        except Exception as exc:
            print(f"[!] Локальный IPv6 RDNSS: {exc}", flush=True)
            rdnss_srv = None

    if wd_dns_srv is not None:
        try:
            if not wd_dns_srv.start():
                wd_dns_srv = None
        except Exception as exc:
            print(f"[!] [windivert-dns]: {exc}", flush=True)
            wd_dns_srv = None

    if l2_dns_srv is not None:
        try:
            if dhcp_srv is not None and dhcp_srv.target_mac and l2_dns_srv.target_mac is None:
                l2_dns_srv.target_mac = dhcp_srv.target_mac
            elif rdnss_srv is not None and rdnss_srv.target_mac and l2_dns_srv.target_mac is None:
                l2_dns_srv.target_mac = rdnss_srv.target_mac
            if not l2_dns_srv.start():
                l2_dns_srv = None
        except Exception as exc:
            print(f"[!] [l2-dns]: {exc}", flush=True)
            l2_dns_srv = None

    try:
        t_http.join()
        t_https.join()
        if t_dns:
            t_dns.join()
    except KeyboardInterrupt:
        print("\n[*] Сервер остановлен.")
    finally:
        _stop_helpers()

if __name__ == "__main__":
    main()
