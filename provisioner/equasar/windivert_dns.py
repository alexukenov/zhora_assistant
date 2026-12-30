#!/usr/bin/env python3
"""Windows Mobile Hotspot DNS interceptor powered by bundled WinDivert 2.2.2 (LGPLv3).

Captures UDP:53 DNS queries from clients in the Windows Mobile Hotspot subnet
(192.168.137.2..254) on both NETWORK (queries addressed to 192.168.137.1, bypassing
SharedAccess port 53 conflicts) and NETWORK_FORWARD (queries addressed to hardcoded
servers like 77.88.8.8 / 8.8.8.8), and injects valid spoofed IPv4+UDP responses.

Also manages a scoped Windows Defender Firewall rule allowing TCP 80,443 from
192.168.137.0/24 while the interceptor is active so the hotspot's Public profile
does not block speaker HTTP/HTTPS requests to eQuasar.

Safe to import on macOS and Linux (all WinDivert/WinDLL calls are Windows-gated).
"""
from __future__ import annotations

import ctypes
import hashlib
import io
import ipaddress
import os
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.request
import zipfile
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

WINDIVERT_LAYER_NETWORK = 0
WINDIVERT_LAYER_NETWORK_FORWARD = 1
WINDIVERT_SHUTDOWN_BOTH = 3
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
_HOTSPOT_GW_IP = "192.168.137.1"
_HOTSPOT_FW_RULE_NAME = "StationZhora-Equasar-Hotspot"
_DOH_DNS_IPS = (
    "77.88.8.1",
    "77.88.8.2",
    "77.88.8.8",
    "77.88.8.88",
    "8.8.8.8",
    "8.8.4.4",
    "1.1.1.1",
    "1.0.0.1",
)
_QUASAR_HOSTS = ("quasar.yandex.net", "quasar.yandex.ru", "scbh.yandex.net")
_HOTSPOT_DNS_NET_FILTER = (
    "inbound and ip and udp.DstPort == 53 "
    "and ip.SrcAddr >= 192.168.137.2 and ip.SrcAddr <= 192.168.137.254"
)
_HOTSPOT_DNS_FWD_FILTER = (
    "ip and udp.DstPort == 53 "
    "and ip.SrcAddr >= 192.168.137.2 and ip.SrcAddr <= 192.168.137.254"
)


class WinDivertDataNetwork(ctypes.Structure):
    _fields_ = [
        ("IfIdx", ctypes.c_uint32),
        ("SubIfIdx", ctypes.c_uint32),
    ]


class _WinDivertDataUnion(ctypes.Union):
    _fields_ = [
        ("Network", WinDivertDataNetwork),
        ("Reserved3", ctypes.c_uint8 * 64),
    ]


class WinDivertAddress(ctypes.Structure):
    """Exact 80-byte WinDivert 2.2 WINDIVERT_ADDRESS ABI layout."""

    _fields_ = [
        ("Timestamp", ctypes.c_int64),
        ("Layer", ctypes.c_uint64, 8),
        ("Event", ctypes.c_uint64, 8),
        ("Sniffed", ctypes.c_uint64, 1),
        ("Outbound", ctypes.c_uint64, 1),
        ("Loopback", ctypes.c_uint64, 1),
        ("Impostor", ctypes.c_uint64, 1),
        ("IPv6", ctypes.c_uint64, 1),
        ("IPChecksum", ctypes.c_uint64, 1),
        ("TCPChecksum", ctypes.c_uint64, 1),
        ("UDPChecksum", ctypes.c_uint64, 1),
        ("Reserved1", ctypes.c_uint64, 40),
        ("Data", _WinDivertDataUnion),
    ]


if ctypes.sizeof(WinDivertAddress) != 80 or WinDivertAddress.Data.offset != 16:
    raise RuntimeError(
        f"WinDivertAddress ABI mismatch: sizeof={ctypes.sizeof(WinDivertAddress)}, "
        f"Data.offset={WinDivertAddress.Data.offset}"
    )


def _is_windows() -> bool:
    return sys.platform == "win32" or os.name == "nt"


WINDIVERT_RELEASE_URL = "https://github.com/basil00/WinDivert/releases/download/v2.2.2/WinDivert-2.2.2-A.zip"
WINDIVERT_DLL_SHA256 = "c1e060ee19444a259b2162f8af0f3fe8c4428a1c6f694dce20de194ac8d7d9a2"
WINDIVERT_SYS_SHA256 = "8da085332782708d8767bcace5327a6ec7283c17cfb85e40b03cd2323a90ddc2"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def find_windivert_dir() -> Path | None:
    """Locate WinDivert directory (on-demand data dir, env override, frozen bundle, or dev checkout)."""
    candidates: list[Path] = []
    env_wd = str(os.environ.get("EQUASAR_WINDIVERT_DIR") or "").strip()
    if env_wd:
        candidates.append(Path(env_wd))
    env_work = str(os.environ.get("EQUASAR_WORK_DIR") or "").strip()
    if env_work:
        candidates.append(Path(env_work) / "windivert")
    env_data = str(os.environ.get("ZHORA_DATA_DIR") or "").strip()
    if env_data:
        candidates.append(Path(env_data) / "equasar" / "windivert")
    if _is_windows():
        appdata = str(os.environ.get("APPDATA") or "").strip()
        if appdata:
            candidates.append(Path(appdata) / "StationZhora" / "equasar" / "windivert")
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        candidates.append(Path(sys._MEIPASS) / "provisioner" / "equasar" / "windivert")
    candidates.append(Path(__file__).resolve().parent / "windivert")
    for cand in candidates:
        if (cand / "WinDivert.dll").is_file() and (cand / "WinDivert64.sys").is_file():
            return cand
    return None


def is_windivert_available() -> bool:
    """Return True if WinDivert.dll and WinDivert64.sys are present."""
    return find_windivert_dir() is not None


def ensure_windivert_installed(
    dest_dir: Path,
    log_fn=print,
    download_fn=None,
) -> Path:
    """Download official signed WinDivert 2.2.2 (LGPLv3) x64 files on demand and verify SHA-256."""
    dest = Path(dest_dir)
    dll_path = dest / "WinDivert.dll"
    sys_path = dest / "WinDivert64.sys"
    lic_path = dest / "LICENSE.txt"

    if dll_path.is_file() and sys_path.is_file():
        if (
            _sha256_file(dll_path) == WINDIVERT_DLL_SHA256
            and _sha256_file(sys_path) == WINDIVERT_SYS_SHA256
        ):
            return dest

    log_fn("Скачиваю официальный драйвер WinDivert 2.2.2 (LGPLv3) для режима временной сети…")
    if download_fn is not None:
        archive_bytes = download_fn(WINDIVERT_RELEASE_URL, timeout=60.0)
    else:
        with urllib.request.urlopen(WINDIVERT_RELEASE_URL, timeout=60.0) as resp:
            archive_bytes = resp.read()

    if not archive_bytes:
        raise RuntimeError("Пустой ответ при загрузке WinDivert 2.2.2.")

    with zipfile.ZipFile(io.BytesIO(archive_bytes), "r") as zf:
        names = zf.namelist()
        dll_member = next((n for n in names if n.endswith("/x64/WinDivert.dll")), "")
        sys_member = next((n for n in names if n.endswith("/x64/WinDivert64.sys")), "")
        lic_member = next((n for n in names if n.endswith("/LICENSE")), "")
        if not dll_member or not sys_member:
            raise RuntimeError("В архиве WinDivert отсутствуют x64/WinDivert.dll или x64/WinDivert64.sys.")
        dll_bytes = zf.read(dll_member)
        sys_bytes = zf.read(sys_member)
        if dll_bytes[:2] != b"MZ" or sys_bytes[:2] != b"MZ":
            raise RuntimeError("Файлы WinDivert не прошли проверку PE-заголовка (MZ).")
        dll_hash = hashlib.sha256(dll_bytes).hexdigest()
        sys_hash = hashlib.sha256(sys_bytes).hexdigest()
        if dll_hash != WINDIVERT_DLL_SHA256 or sys_hash != WINDIVERT_SYS_SHA256:
            raise RuntimeError(
                "Контрольная сумма SHA-256 файлов WinDivert не совпадает с официальным релизом 2.2.2."
            )
        dest.mkdir(parents=True, exist_ok=True)
        dll_path.write_bytes(dll_bytes)
        sys_path.write_bytes(sys_bytes)
        header = (
            "WinDivert 2.2.2 (LGPLv3) - Unmodified binaries from official release\r\n"
            "Source: https://github.com/basil00/WinDivert\r\n"
            "Release: https://github.com/basil00/WinDivert/releases/tag/v2.2.2\r\n\r\n"
        )
        lic_body = zf.read(lic_member).decode("utf-8", errors="replace") if lic_member else ""
        lic_path.write_text(header + lic_body, encoding="utf-8")

    log_fn("WinDivert 2.2.2 загружен и проверен по SHA-256.")
    return dest


def _configure_windivert_dll(dll):
    """Attach 64-bit-safe ctypes prototypes to a loaded WinDivert.dll."""
    dll.WinDivertOpen.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_int16, ctypes.c_uint64]
    dll.WinDivertOpen.restype = ctypes.c_void_p

    dll.WinDivertRecv.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.POINTER(ctypes.c_uint),
        ctypes.POINTER(WinDivertAddress),
    ]
    dll.WinDivertRecv.restype = ctypes.c_int

    dll.WinDivertSend.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.POINTER(ctypes.c_uint),
        ctypes.POINTER(WinDivertAddress),
    ]
    dll.WinDivertSend.restype = ctypes.c_int

    dll.WinDivertHelperCalcChecksums.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.POINTER(WinDivertAddress),
        ctypes.c_uint64,
    ]
    dll.WinDivertHelperCalcChecksums.restype = ctypes.c_int

    dll.WinDivertShutdown.argtypes = [ctypes.c_void_p, ctypes.c_int]
    dll.WinDivertShutdown.restype = ctypes.c_int

    dll.WinDivertClose.argtypes = [ctypes.c_void_p]
    dll.WinDivertClose.restype = ctypes.c_int
    return dll


def load_windivert():
    """Load bundled WinDivert.dll via ctypes.WinDLL on Windows, or return None."""
    if not _is_windows():
        return None
    wd_dir = find_windivert_dir()
    if wd_dir is None:
        return None
    if hasattr(os, "add_dll_directory"):
        try:
            os.add_dll_directory(str(wd_dir))
        except OSError:
            pass
    try:
        dll = ctypes.WinDLL(str(wd_dir / "WinDivert.dll"), use_last_error=True)
        return _configure_windivert_dll(dll)
    except (OSError, AttributeError):
        return None


def _inet_checksum(data: bytes) -> int:
    if len(data) % 2:
        data = data + b"\x00"
    total = 0
    for i in range(0, len(data), 2):
        total += (data[i] << 8) | data[i + 1]
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return (~total) & 0xFFFF


def build_ipv4_udp_packet(
    src_ip: str,
    dst_ip: str,
    src_port: int,
    dst_port: int,
    payload: bytes,
    ip_id: int = 0,
) -> bytes:
    """Build a raw IPv4 + UDP packet (no Ethernet header) with valid checksums."""
    src_ip_b = socket.inet_aton(src_ip)
    dst_ip_b = socket.inet_aton(dst_ip)
    udp_len = 8 + len(payload)
    ip_total = 20 + udp_len

    udp_hdr_zero = struct.pack("!HHHH", int(src_port) & 0xFFFF, int(dst_port) & 0xFFFF, udp_len, 0)
    pseudo = src_ip_b + dst_ip_b + struct.pack("!BBH", 0, 17, udp_len)
    udp_csum = _inet_checksum(pseudo + udp_hdr_zero + payload)
    if udp_csum == 0:
        udp_csum = 0xFFFF
    udp_hdr = struct.pack("!HHHH", int(src_port) & 0xFFFF, int(dst_port) & 0xFFFF, udp_len, udp_csum)

    ip_hdr_zero = struct.pack(
        "!BBHHHBBH4s4s",
        0x45,
        0,
        ip_total,
        int(ip_id) & 0xFFFF,
        0,
        64,
        17,
        0,
        src_ip_b,
        dst_ip_b,
    )
    ip_csum = _inet_checksum(ip_hdr_zero)
    ip_hdr = struct.pack(
        "!BBHHHBBH4s4s",
        0x45,
        0,
        ip_total,
        int(ip_id) & 0xFFFF,
        0,
        64,
        17,
        ip_csum,
        src_ip_b,
        dst_ip_b,
    )
    return ip_hdr + udp_hdr + payload


def parse_ipv4_udp_dns(packet: bytes) -> tuple[str, str, int, int, bytes] | None:
    """Parse a raw IPv4+UDP packet targeting port 53; return (src_ip, dst_ip, src_port, dst_port, payload)."""
    if not packet or len(packet) < 28:
        return None
    ver_ihl = packet[0]
    if (ver_ihl >> 4) != 4:
        return None
    ihl = (ver_ihl & 0x0F) * 4
    if ihl < 20 or len(packet) < ihl + 8:
        return None
    if packet[9] != 17:
        return None
    src_ip = socket.inet_ntoa(packet[12:16])
    dst_ip = socket.inet_ntoa(packet[16:20])
    src_port, dst_port, udp_len = struct.unpack("!HHH", packet[ihl : ihl + 6])
    if dst_port != 53 or udp_len < 8:
        return None
    dns_end = min(len(packet), ihl + udp_len)
    payload = packet[ihl + 8 : dns_end]
    if not payload:
        return None
    return (src_ip, dst_ip, src_port, dst_port, payload)


def _unix_to_ntp_bytes(t: float) -> bytes:
    sec = int(t) + 2208988800
    frac = int((t - int(t)) * (1 << 32)) & 0xFFFFFFFF
    return struct.pack("!II", sec & 0xFFFFFFFF, frac)


def build_ntp_reply(req_payload: bytes, now_unix: float | None = None) -> bytes | None:
    """Build a 48-byte RFC 5905 NTPv4 server reply (mode=4) for a client request (mode=3)."""
    if not req_payload or len(req_payload) < 48:
        return None
    if (req_payload[0] & 0x07) != 3:
        return None
    ts = time.time() if now_unix is None else float(now_unix)
    if ts < 1700000000.0:
        return None
    vn = (req_payload[0] >> 3) & 0x07
    if vn not in (3, 4):
        vn = 4
    flags = (0 << 6) | (vn << 3) | 4
    poll = req_payload[2] or 6
    hdr = struct.pack("!BBBbII4s", flags, 2, poll, -20, 0, 0x00000100, b"LOCL")
    ref_ts = _unix_to_ntp_bytes(ts - 1.0)
    orig_ts = req_payload[40:48]
    rx_ts = _unix_to_ntp_bytes(ts)
    tx_ts = _unix_to_ntp_bytes(ts)
    return hdr + ref_ts + orig_ts + rx_ts + tx_ts


def parse_ipv4_udp_ntp(packet: bytes) -> tuple[str, str, int, int, bytes] | None:
    """Parse a raw IPv4+UDP packet targeting NTP port 123; return (src_ip, dst_ip, src_port, dst_port, payload)."""
    if not packet or len(packet) < 28 + 48:
        return None
    ver_ihl = packet[0]
    if (ver_ihl >> 4) != 4:
        return None
    ihl = (ver_ihl & 0x0F) * 4
    if ihl < 20 or len(packet) < ihl + 8:
        return None
    if packet[9] != 17:
        return None
    src_ip = socket.inet_ntoa(packet[12:16])
    dst_ip = socket.inet_ntoa(packet[16:20])
    src_port, dst_port, udp_len = struct.unpack("!HHH", packet[ihl : ihl + 6])
    if dst_port != 123 or udp_len < 56:
        return None
    ntp_end = min(len(packet), ihl + udp_len)
    payload = packet[ihl + 8 : ntp_end]
    if len(payload) < 48:
        return None
    return (src_ip, dst_ip, src_port, dst_port, payload)


def parse_ipv4_tcp(packet: bytes) -> tuple[str, str, int, int, int, int, int, int] | None:
    """Parse a raw IPv4+TCP packet; return (src_ip, dst_ip, src_port, dst_port, seq, ack, flags, payload_len)."""
    if not packet or len(packet) < 40:
        return None
    ver_ihl = packet[0]
    if (ver_ihl >> 4) != 4:
        return None
    ihl = (ver_ihl & 0x0F) * 4
    if ihl < 20 or len(packet) < ihl + 20:
        return None
    if packet[9] != 6:
        return None
    total_len = struct.unpack("!H", packet[2:4])[0]
    if total_len < ihl + 20 or total_len > len(packet):
        total_len = len(packet)
    src_ip = socket.inet_ntoa(packet[12:16])
    dst_ip = socket.inet_ntoa(packet[16:20])
    src_port, dst_port, seq, ack, off_flags = struct.unpack("!HHIIH", packet[ihl : ihl + 14])
    data_offset = ((off_flags >> 12) & 0x0F) * 4
    if data_offset < 20 or ihl + data_offset > total_len:
        return None
    flags = off_flags & 0x3F
    payload_len = max(0, total_len - (ihl + data_offset))
    return (src_ip, dst_ip, src_port, dst_port, seq, ack, flags, payload_len)


def build_ipv4_tcp_rst_packet(
    src_ip: str,
    dst_ip: str,
    src_port: int,
    dst_port: int,
    seq: int,
    ack: int,
    flags: int = 0x14,
    ip_id: int = 0,
) -> bytes:
    """Build a raw 40-byte IPv4 + TCP RST/ACK packet with valid checksums."""
    src_ip_b = socket.inet_aton(src_ip)
    dst_ip_b = socket.inet_aton(dst_ip)
    tcp_hdr_zero = struct.pack(
        "!HHIIBBHHH",
        int(src_port) & 0xFFFF,
        int(dst_port) & 0xFFFF,
        int(seq) & 0xFFFFFFFF,
        int(ack) & 0xFFFFFFFF,
        0x50,  # data offset = 5 (20 bytes)
        int(flags) & 0xFF,
        0,  # window
        0,  # checksum placeholder
        0,  # urgent pointer
    )
    pseudo = src_ip_b + dst_ip_b + struct.pack("!BBH", 0, 6, 20)
    tcp_csum = _inet_checksum(pseudo + tcp_hdr_zero)
    tcp_hdr = struct.pack(
        "!HHIIBBHHH",
        int(src_port) & 0xFFFF,
        int(dst_port) & 0xFFFF,
        int(seq) & 0xFFFFFFFF,
        int(ack) & 0xFFFFFFFF,
        0x50,
        int(flags) & 0xFF,
        0,
        tcp_csum,
        0,
    )
    ip_hdr_zero = struct.pack(
        "!BBHHHBBH4s4s",
        0x45,
        0,
        40,
        int(ip_id) & 0xFFFF,
        0,
        64,
        6,
        0,
        src_ip_b,
        dst_ip_b,
    )
    ip_csum = _inet_checksum(ip_hdr_zero)
    ip_hdr = struct.pack(
        "!BBHHHBBH4s4s",
        0x45,
        0,
        40,
        int(ip_id) & 0xFFFF,
        0,
        64,
        6,
        ip_csum,
        src_ip_b,
        dst_ip_b,
    )
    return ip_hdr + tcp_hdr


def find_ipv4_interface_index(target_ip: str = _HOTSPOT_GW_IP) -> int:
    """Return Windows interface index (IfIdx) owning target_ip via iphlpapi.GetIpAddrTable."""
    if not _is_windows():
        return 0
    try:
        want = socket.inet_aton(str(target_ip or "").strip())
    except OSError:
        return 0
    try:
        iphlpapi = ctypes.WinDLL("iphlpapi", use_last_error=True)
        size = ctypes.c_ulong(0)
        iphlpapi.GetIpAddrTable(None, ctypes.byref(size), False)
        if size.value <= 0:
            return 0
        buf = ctypes.create_string_buffer(size.value)
        rc = iphlpapi.GetIpAddrTable(buf, ctypes.byref(size), False)
        if rc != 0:
            return 0
        raw = buf.raw[: size.value]
        if len(raw) < 4:
            return 0
        count = struct.unpack_from("<I", raw, 0)[0]
        for i in range(count):
            off = 4 + i * 24
            if off + 24 > len(raw):
                break
            if raw[off : off + 4] == want:
                return int(struct.unpack_from("<I", raw, off + 4)[0])
    except Exception:
        return 0
    return 0


def _resolve_real_quasar_ipv4s(timeout: float = 2.0) -> list[str]:
    """Resolve public IPv4 addresses for Yandex Quasar hosts to block direct hotspot bypass."""
    result: set[str] = set()
    done = threading.Event()

    def _worker() -> None:
        try:
            for host in _QUASAR_HOSTS:
                try:
                    infos = socket.getaddrinfo(host, 443, socket.AF_INET, socket.SOCK_STREAM)
                except OSError:
                    continue
                for info in infos:
                    ip_str = info[4][0]
                    try:
                        addr = ipaddress.IPv4Address(ip_str)
                    except ipaddress.AddressValueError:
                        continue
                    if (
                        addr.is_private
                        or addr.is_loopback
                        or addr.is_link_local
                        or addr.is_multicast
                        or addr.is_unspecified
                    ):
                        continue
                    result.add(ip_str)
        finally:
            done.set()

    t = threading.Thread(target=_worker, daemon=True, name="zhora-wd-quasar-dns")
    t.start()
    done.wait(timeout=max(0.2, float(timeout)))
    return sorted(result)[:12]


def build_hotspot_fwd_filter(quasar_ips: Iterable[str] = ()) -> str:
    """Build WinDivert NETWORK_FORWARD filter for hotspot DNS spoof and anti-bypass guards."""
    doh_clause = " or ".join(f"ip.DstAddr == {ip}" for ip in _DOH_DNS_IPS)
    clauses = [
        "udp.DstPort == 53",
        "udp.DstPort == 123",
        "tcp.DstPort == 53",
        "tcp.DstPort == 853",
        f"((tcp.DstPort == 443 or udp.DstPort == 443) and ({doh_clause}))",
    ]
    clean_q: list[str] = []
    for raw in quasar_ips:
        s = str(raw or "").strip()
        if not s:
            continue
        try:
            addr = ipaddress.IPv4Address(s)
        except ipaddress.AddressValueError:
            continue
        if addr.is_private or addr.is_loopback or addr.is_link_local:
            continue
        if s not in clean_q:
            clean_q.append(s)
    if clean_q:
        q_clause = " or ".join(f"ip.DstAddr == {ip}" for ip in clean_q[:12])
        clauses.append(f"((tcp.DstPort == 80 or tcp.DstPort == 443) and ({q_clause}))")
    body = " or ".join(clauses)
    return (
        "ip and ip.SrcAddr >= 192.168.137.2 and ip.SrcAddr <= 192.168.137.254 "
        f"and ({body})"
    )


def _run_netsh(args: list[str], timeout: float = 5.0) -> tuple[int, str]:
    try:
        kwargs: dict = {
            "capture_output": True,
            "text": True,
            "timeout": timeout,
            "check": False,
        }
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(["netsh", *args], **kwargs)
        return proc.returncode, (proc.stdout or proc.stderr or "").strip()
    except Exception as exc:
        return 1, str(exc)


def _ensure_hotspot_firewall_rule(log_fn=print) -> bool:
    """Allow inbound TCP 80,443 strictly from 192.168.137.0/24 while hotspot stand runs."""
    if not _is_windows():
        return False
    _run_netsh(["advfirewall", "firewall", "delete", "rule", f"name={_HOTSPOT_FW_RULE_NAME}"])
    rc, out = _run_netsh(
        [
            "advfirewall",
            "firewall",
            "add",
            "rule",
            f"name={_HOTSPOT_FW_RULE_NAME}",
            "dir=in",
            "action=allow",
            "protocol=TCP",
            "localport=80,443",
            "remoteip=192.168.137.0/24",
            "profile=any",
            "enable=yes",
        ]
    )
    if rc != 0 and callable(log_fn):
        log_fn(f"[!] [windivert-dns] firewall rule add failed: {out[:160]}")
    return rc == 0


def _remove_hotspot_firewall_rule(log_fn=print) -> None:
    if not _is_windows():
        return
    rc, out = _run_netsh(
        ["advfirewall", "firewall", "delete", "rule", f"name={_HOTSPOT_FW_RULE_NAME}"]
    )
    if rc != 0 and out and "no rules match" not in out.lower() and callable(log_fn):
        log_fn(f"[!] [windivert-dns] firewall rule delete warning: {out[:160]}")


def _is_valid_handle(handle) -> bool:
    return bool(handle) and handle != _INVALID_HANDLE_VALUE


class WinDivertHotspotDnsInterceptor:
    """Intercepts UDP:53 DNS from Windows Mobile Hotspot clients via WinDivert."""

    def __init__(self, dns_handler, log_fn=print, on_ip_learned_fn=None):
        self._dns_handler = dns_handler
        self._log = log_fn
        self._on_ip_learned = on_ip_learned_fn

        self._dll = None
        self._h_net = None
        self._h_fwd = None
        self._threads: list[threading.Thread] = []
        self._pool: ThreadPoolExecutor | None = None
        self._stop_event = threading.Event()
        self._state_lock = threading.Lock()
        self._send_lock = threading.Lock()
        self._started = False
        self._stopped = False
        self._fw_added = False
        self._ip_id = 1
        self._intercept_count = 0
        self._hotspot_if_idx = 0
        self._hotspot_sub_if_idx = 0
        self._logged_fwd_reply = False
        self._logged_ntp_reply = False
        self._guard_block_count = 0
        self._guard_doq_count = 0

    def _ts(self) -> str:
        return datetime.now().strftime("%H:%M:%S.%f")[:-3]

    def _next_ip_id(self) -> int:
        with self._state_lock:
            val = self._ip_id
            self._ip_id = (self._ip_id + 1) & 0xFFFF
            return val

    def _resolve_hotspot_if_idx(self, fallback_if_idx: int = 0) -> tuple[int, int]:
        with self._state_lock:
            cached_if = self._hotspot_if_idx
            cached_sub = self._hotspot_sub_if_idx
        if cached_if > 0:
            return cached_if, cached_sub
        found = find_ipv4_interface_index(_HOTSPOT_GW_IP)
        if found > 0:
            with self._state_lock:
                self._hotspot_if_idx = found
                self._hotspot_sub_if_idx = 0
            return found, 0
        return (int(fallback_if_idx), 0) if fallback_if_idx > 0 else (0, 0)

    def _send_tcp_rst_guard(
        self,
        parsed_tcp: tuple[str, str, int, int, int, int, int, int],
        orig_if_idx: int,
    ) -> None:
        src_ip, dst_ip, src_port, dst_port, seq, ack, flags, payload_len = parsed_tcp
        if flags & 0x04:  # already RST
            return
        tx_if_idx, tx_sub_if_idx = self._resolve_hotspot_if_idx(fallback_if_idx=orig_if_idx)
        if tx_if_idx == orig_if_idx:
            refreshed = find_ipv4_interface_index(_HOTSPOT_GW_IP)
            if refreshed > 0:
                with self._state_lock:
                    self._hotspot_if_idx = refreshed
                    self._hotspot_sub_if_idx = 0
                tx_if_idx, tx_sub_if_idx = refreshed, 0

        rst_seq = ack if (flags & 0x10) else 0
        seg_len = payload_len + (1 if (flags & 0x02) else 0) + (1 if (flags & 0x01) else 0)
        rst_ack = (seq + seg_len) & 0xFFFFFFFF
        pkt = build_ipv4_tcp_rst_packet(
            src_ip=dst_ip,
            dst_ip=src_ip,
            src_port=dst_port,
            dst_port=src_port,
            seq=rst_seq,
            ack=rst_ack,
            flags=0x14,
            ip_id=self._next_ip_id(),
        )
        pkt_buf = ctypes.create_string_buffer(pkt, len(pkt))
        rst_addr = WinDivertAddress()
        rst_addr.Layer = WINDIVERT_LAYER_NETWORK_FORWARD
        rst_addr.Outbound = 1
        rst_addr.Impostor = 1
        rst_addr.Data.Network.IfIdx = tx_if_idx
        rst_addr.Data.Network.SubIfIdx = tx_sub_if_idx

        dll = self._dll
        if dll is None:
            return
        dll.WinDivertHelperCalcChecksums(pkt_buf, len(pkt), ctypes.byref(rst_addr), 0)
        sent_len = ctypes.c_uint(0)
        with self._send_lock:
            if _is_valid_handle(self._h_fwd):
                ok = bool(
                    dll.WinDivertSend(
                        self._h_fwd,
                        pkt_buf,
                        len(pkt),
                        ctypes.byref(sent_len),
                        ctypes.byref(rst_addr),
                    )
                )
                if not ok and _is_valid_handle(self._h_net):
                    fb_addr = WinDivertAddress()
                    fb_addr.Layer = WINDIVERT_LAYER_NETWORK
                    fb_addr.Outbound = 1
                    fb_addr.Impostor = 1
                    fb_addr.Data.Network.IfIdx = tx_if_idx
                    fb_addr.Data.Network.SubIfIdx = tx_sub_if_idx
                    dll.WinDivertHelperCalcChecksums(pkt_buf, len(pkt), ctypes.byref(fb_addr), 0)
                    dll.WinDivertSend(
                        self._h_net,
                        pkt_buf,
                        len(pkt),
                        ctypes.byref(sent_len),
                        ctypes.byref(fb_addr),
                    )
        with self._state_lock:
            self._guard_block_count += 1
            cnt = self._guard_block_count
        if cnt <= 5 or cnt % 20 == 0:
            self._log(
                f"[windivert-dns] {self._ts()} blocked direct hotspot TCP "
                f"{src_ip}:{src_port} -> {dst_ip}:{dst_port} (sent RST)"
            )

    def _send_ntp_reply(
        self,
        if_idx: int,
        src_ip: str,
        dst_ip: str,
        src_port: int,
        ntp_payload: bytes,
    ) -> None:
        try:
            resp = build_ntp_reply(ntp_payload)
            if not resp:
                return
            tx_if_idx, tx_sub_if_idx = self._resolve_hotspot_if_idx(fallback_if_idx=if_idx)
            if tx_if_idx == if_idx:
                refreshed = find_ipv4_interface_index(_HOTSPOT_GW_IP)
                if refreshed > 0:
                    with self._state_lock:
                        self._hotspot_if_idx = refreshed
                        self._hotspot_sub_if_idx = 0
                    tx_if_idx, tx_sub_if_idx = refreshed, 0
            pkt = build_ipv4_udp_packet(
                src_ip=dst_ip,
                dst_ip=src_ip,
                src_port=123,
                dst_port=src_port,
                payload=resp,
                ip_id=self._next_ip_id(),
            )
            pkt_buf = ctypes.create_string_buffer(pkt, len(pkt))
            reply_addr = WinDivertAddress()
            reply_addr.Layer = WINDIVERT_LAYER_NETWORK_FORWARD
            reply_addr.Outbound = 1
            reply_addr.Impostor = 1
            reply_addr.Data.Network.IfIdx = tx_if_idx
            reply_addr.Data.Network.SubIfIdx = tx_sub_if_idx

            dll = self._dll
            if dll is None:
                return
            dll.WinDivertHelperCalcChecksums(pkt_buf, len(pkt), ctypes.byref(reply_addr), 0)
            sent_len = ctypes.c_uint(0)
            ok = False
            with self._send_lock:
                if _is_valid_handle(self._h_fwd):
                    ok = bool(
                        dll.WinDivertSend(
                            self._h_fwd,
                            pkt_buf,
                            len(pkt),
                            ctypes.byref(sent_len),
                            ctypes.byref(reply_addr),
                        )
                    )
                if not ok and _is_valid_handle(self._h_net):
                    fb_addr = WinDivertAddress()
                    fb_addr.Layer = WINDIVERT_LAYER_NETWORK
                    fb_addr.Outbound = 1
                    fb_addr.Impostor = 1
                    fb_addr.Data.Network.IfIdx = tx_if_idx
                    fb_addr.Data.Network.SubIfIdx = tx_sub_if_idx
                    dll.WinDivertHelperCalcChecksums(pkt_buf, len(pkt), ctypes.byref(fb_addr), 0)
                    ok = bool(
                        dll.WinDivertSend(
                            self._h_net,
                            pkt_buf,
                            len(pkt),
                            ctypes.byref(sent_len),
                            ctypes.byref(fb_addr),
                        )
                    )
            if ok:
                should_log = False
                with self._state_lock:
                    if not self._logged_ntp_reply:
                        self._logged_ntp_reply = True
                        should_log = True
                if should_log:
                    self._log(
                        f"[windivert-dns] {self._ts()} served local NTP time to {src_ip} (for {dst_ip}:123)"
                    )
        except Exception as exc:
            self._log(f"[!] [windivert-dns] NTP reply error ({src_ip} -> {dst_ip}:123): {exc}")

    def _reply_worker(
        self,
        layer: int,
        if_idx: int,
        sub_if_idx: int,
        src_ip: str,
        dst_ip: str,
        src_port: int,
        dns_query: bytes,
    ) -> None:
        try:
            if callable(self._on_ip_learned):
                try:
                    self._on_ip_learned(src_ip)
                except Exception:
                    pass

            resp = self._dns_handler(dns_query, src_ip, dst_ip)
            if not resp:
                return

            if layer == WINDIVERT_LAYER_NETWORK:
                tx_if_idx, tx_sub_if_idx = if_idx, sub_if_idx
            else:
                tx_if_idx, tx_sub_if_idx = self._resolve_hotspot_if_idx(fallback_if_idx=if_idx)
                if tx_if_idx == if_idx:
                    refreshed = find_ipv4_interface_index(_HOTSPOT_GW_IP)
                    if refreshed > 0:
                        with self._state_lock:
                            self._hotspot_if_idx = refreshed
                            self._hotspot_sub_if_idx = 0
                        tx_if_idx, tx_sub_if_idx = refreshed, 0

            pkt = build_ipv4_udp_packet(
                src_ip=dst_ip,
                dst_ip=src_ip,
                src_port=53,
                dst_port=src_port,
                payload=resp,
                ip_id=self._next_ip_id(),
            )
            pkt_buf = ctypes.create_string_buffer(pkt, len(pkt))
            reply_addr = WinDivertAddress()
            reply_addr.Layer = layer
            reply_addr.Outbound = 1
            reply_addr.Impostor = 0 if layer == WINDIVERT_LAYER_NETWORK else 1
            reply_addr.Data.Network.IfIdx = tx_if_idx
            reply_addr.Data.Network.SubIfIdx = tx_sub_if_idx

            dll = self._dll
            if dll is None:
                return
            dll.WinDivertHelperCalcChecksums(pkt_buf, len(pkt), ctypes.byref(reply_addr), 0)

            sent_len = ctypes.c_uint(0)
            ok = False
            with self._send_lock:
                primary = self._h_net if layer == WINDIVERT_LAYER_NETWORK else self._h_fwd
                if not _is_valid_handle(primary):
                    return
                ok = bool(
                    dll.WinDivertSend(
                        primary,
                        pkt_buf,
                        len(pkt),
                        ctypes.byref(sent_len),
                        ctypes.byref(reply_addr),
                    )
                )
                if not ok and layer == WINDIVERT_LAYER_NETWORK_FORWARD and _is_valid_handle(self._h_net):
                    fb_addr = WinDivertAddress()
                    fb_addr.Layer = WINDIVERT_LAYER_NETWORK
                    fb_addr.Outbound = 1
                    fb_addr.Impostor = 1
                    fb_addr.Data.Network.IfIdx = tx_if_idx
                    fb_addr.Data.Network.SubIfIdx = tx_sub_if_idx
                    dll.WinDivertHelperCalcChecksums(pkt_buf, len(pkt), ctypes.byref(fb_addr), 0)
                    ok = bool(
                        dll.WinDivertSend(
                            self._h_net,
                            pkt_buf,
                            len(pkt),
                            ctypes.byref(sent_len),
                            ctypes.byref(fb_addr),
                        )
                    )
            if layer == WINDIVERT_LAYER_NETWORK_FORWARD:
                should_log = False
                with self._state_lock:
                    if not self._logged_fwd_reply:
                        self._logged_fwd_reply = True
                        should_log = True
                if should_log:
                    self._log(
                        f"[windivert-dns] {self._ts()} fwd-reply {dst_ip}:53 -> {src_ip}:{src_port} "
                        f"(rx_if={if_idx} -> tx_if={tx_if_idx}, ok={ok})"
                    )
        except Exception as exc:
            self._log(f"[!] [windivert-dns] DNS reply error ({src_ip} -> {dst_ip}:53): {exc}")

    def _recv_loop(self, layer: int, layer_name: str) -> None:
        buf = ctypes.create_string_buffer(65535)
        recv_len = ctypes.c_uint(0)
        addr = WinDivertAddress()
        while not self._stop_event.is_set():
            dll = self._dll
            handle = self._h_net if layer == WINDIVERT_LAYER_NETWORK else self._h_fwd
            if dll is None or not _is_valid_handle(handle):
                break
            recv_len.value = 0
            try:
                ok = dll.WinDivertRecv(
                    handle,
                    buf,
                    len(buf),
                    ctypes.byref(recv_len),
                    ctypes.byref(addr),
                )
            except Exception as exc:
                if self._stop_event.is_set():
                    break
                self._log(f"[!] [windivert-dns] WinDivertRecv({layer_name}) error: {exc}")
                break
            if not ok:
                if self._stop_event.is_set():
                    break
                err = ctypes.get_last_error()
                if err in (995, 6):  # ERROR_OPERATION_ABORTED / ERROR_INVALID_HANDLE
                    break
                continue
            n = int(recv_len.value)
            if n <= 0:
                continue
            raw_pkt = buf.raw[:n]
            if_idx = int(addr.Data.Network.IfIdx)
            sub_if_idx = int(addr.Data.Network.SubIfIdx)
            if layer == WINDIVERT_LAYER_NETWORK and if_idx > 0:
                with self._state_lock:
                    self._hotspot_if_idx = if_idx
                    self._hotspot_sub_if_idx = sub_if_idx

            parsed = parse_ipv4_udp_dns(raw_pkt)
            if not parsed:
                if layer == WINDIVERT_LAYER_NETWORK_FORWARD:
                    parsed_ntp = parse_ipv4_udp_ntp(raw_pkt)
                    if parsed_ntp is not None:
                        ntp_src_ip, ntp_dst_ip, ntp_src_port, _ntp_dst_port, ntp_payload = parsed_ntp
                        pool = self._pool
                        if pool is not None:
                            pool.submit(
                                self._send_ntp_reply,
                                if_idx,
                                ntp_src_ip,
                                ntp_dst_ip,
                                ntp_src_port,
                                ntp_payload,
                            )
                        else:
                            self._send_ntp_reply(
                                if_idx,
                                ntp_src_ip,
                                ntp_dst_ip,
                                ntp_src_port,
                                ntp_payload,
                            )
                        continue
                    parsed_tcp = parse_ipv4_tcp(raw_pkt)
                    if parsed_tcp is not None:
                        pool = self._pool
                        if pool is not None:
                            pool.submit(self._send_tcp_rst_guard, parsed_tcp, if_idx)
                        else:
                            self._send_tcp_rst_guard(parsed_tcp, if_idx)
                    else:
                        with self._state_lock:
                            self._guard_doq_count += 1
                            doq_cnt = self._guard_doq_count
                        if doq_cnt <= 3:
                            self._log(f"[windivert-dns] {self._ts()} dropped hotspot DoQ UDP:443 packet")
                continue

            src_ip, dst_ip, src_port, _dst_port, dns_query = parsed
            with self._state_lock:
                self._intercept_count += 1
                cnt = self._intercept_count
            if cnt == 1:
                self._log(
                    f"[windivert-dns] {self._ts()} intercepted UDP:53 "
                    f"{src_ip} -> {dst_ip}:53 (layer={layer_name})"
                )
            pool = self._pool
            if pool is not None:
                pool.submit(
                    self._reply_worker,
                    layer,
                    if_idx,
                    sub_if_idx,
                    src_ip,
                    dst_ip,
                    src_port,
                    dns_query,
                )
            else:
                self._reply_worker(layer, if_idx, sub_if_idx, src_ip, dst_ip, src_port, dns_query)

    def start(self) -> bool:
        if not _is_windows():
            return False
        with self._state_lock:
            if self._started:
                return True

        dll = load_windivert()
        if dll is None:
            self._log("[!] [windivert-dns] WinDivert.dll/WinDivert64.sys не найдены")
            return False

        hotspot_if_idx = find_ipv4_interface_index(_HOTSPOT_GW_IP)
        quasar_ips = _resolve_real_quasar_ipv4s()
        fwd_filter = build_hotspot_fwd_filter(quasar_ips)

        h_net = dll.WinDivertOpen(
            _HOTSPOT_DNS_NET_FILTER.encode("ascii"),
            WINDIVERT_LAYER_NETWORK,
            100,
            0,
        )
        if not _is_valid_handle(h_net):
            err = ctypes.get_last_error()
            self._log(f"[!] [windivert-dns] WinDivertOpen(NETWORK) failed (err={err})")
            return False

        h_fwd = dll.WinDivertOpen(
            fwd_filter.encode("ascii"),
            WINDIVERT_LAYER_NETWORK_FORWARD,
            100,
            0,
        )
        guard_count = len(quasar_ips)
        if not _is_valid_handle(h_fwd):
            err = ctypes.get_last_error()
            self._log(
                f"[!] [windivert-dns] WinDivertOpen(NETWORK_FORWARD extended) failed (err={err}), "
                "falling back to UDP:53 filter"
            )
            guard_count = 0
            h_fwd = dll.WinDivertOpen(
                _HOTSPOT_DNS_FWD_FILTER.encode("ascii"),
                WINDIVERT_LAYER_NETWORK_FORWARD,
                100,
                0,
            )
        if not _is_valid_handle(h_fwd):
            err = ctypes.get_last_error()
            try:
                dll.WinDivertClose(h_net)
            except Exception:
                pass
            self._log(f"[!] [windivert-dns] WinDivertOpen(NETWORK_FORWARD) failed (err={err})")
            return False

        fw_ok = _ensure_hotspot_firewall_rule(self._log)
        pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="wd-dns-fwd")
        with self._state_lock:
            self._dll = dll
            self._h_net = h_net
            self._h_fwd = h_fwd
            self._hotspot_if_idx = hotspot_if_idx
            self._hotspot_sub_if_idx = 0
            self._logged_fwd_reply = False
            self._logged_ntp_reply = False
            self._guard_block_count = 0
            self._guard_doq_count = 0
            self._fw_added = fw_ok
            self._pool = pool
            self._stop_event.clear()
            self._stopped = False
            self._started = True
            t_net = threading.Thread(
                target=self._recv_loop,
                args=(WINDIVERT_LAYER_NETWORK, "NETWORK"),
                daemon=True,
                name="zhora-wd-dns-net",
            )
            t_fwd = threading.Thread(
                target=self._recv_loop,
                args=(WINDIVERT_LAYER_NETWORK_FORWARD, "NETWORK_FORWARD"),
                daemon=True,
                name="zhora-wd-dns-fwd",
            )
            self._threads = [t_net, t_fwd]
            t_net.start()
            t_fwd.start()

        self._log(
            "[windivert-dns] активен для хот-спота 192.168.137.0/24 "
            f"(NETWORK + NETWORK_FORWARD, hotspot_if={hotspot_if_idx}, quasar_guard={guard_count})"
        )
        return True

    def stop(self, keep_firewall_rule: bool = False) -> None:
        with self._state_lock:
            if self._stopped or not self._started:
                return
            self._stopped = True
            self._stop_event.set()
            dll = self._dll
            h_net = self._h_net
            h_fwd = self._h_fwd
            threads = list(self._threads)
            pool = self._pool
            fw_added = self._fw_added
            self._threads = []
            self._pool = None
            self._fw_added = False

        if dll is not None:
            for h in (h_net, h_fwd):
                if _is_valid_handle(h):
                    try:
                        dll.WinDivertShutdown(h, WINDIVERT_SHUTDOWN_BOTH)
                    except Exception:
                        pass

        for t in threads:
            t.join(timeout=1.5)

        with self._send_lock:
            self._h_net = None
            self._h_fwd = None
            self._dll = None

        if dll is not None:
            for h in (h_net, h_fwd):
                if _is_valid_handle(h):
                    try:
                        dll.WinDivertClose(h)
                    except Exception:
                        pass

        if fw_added and not keep_firewall_rule:
            _remove_hotspot_firewall_rule(self._log)

        if pool is not None:
            try:
                pool.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass

        self._log("[windivert-dns] остановлен")
