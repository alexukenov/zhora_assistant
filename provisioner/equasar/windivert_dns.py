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
import os
import socket
import struct
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

WINDIVERT_LAYER_NETWORK = 0
WINDIVERT_LAYER_NETWORK_FORWARD = 1
WINDIVERT_SHUTDOWN_BOTH = 3
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
_HOTSPOT_FW_RULE_NAME = "StationZhora-Equasar-Hotspot"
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


def find_windivert_dir() -> Path | None:
    """Locate bundled WinDivert directory in dev checkout or PyInstaller bundle."""
    candidates: list[Path] = []
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        candidates.append(Path(sys._MEIPASS) / "provisioner" / "equasar" / "windivert")
    candidates.append(Path(__file__).resolve().parent / "windivert")
    for cand in candidates:
        if (cand / "WinDivert.dll").is_file() and (cand / "WinDivert64.sys").is_file():
            return cand
    return None


def is_windivert_available() -> bool:
    """Return True if bundled WinDivert.dll and WinDivert64.sys are present."""
    return find_windivert_dir() is not None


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

    def _ts(self) -> str:
        return datetime.now().strftime("%H:%M:%S.%f")[:-3]

    def _next_ip_id(self) -> int:
        with self._state_lock:
            val = self._ip_id
            self._ip_id = (self._ip_id + 1) & 0xFFFF
            return val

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
            reply_addr.Data.Network.IfIdx = if_idx
            reply_addr.Data.Network.SubIfIdx = sub_if_idx

            dll = self._dll
            if dll is None:
                return
            dll.WinDivertHelperCalcChecksums(pkt_buf, len(pkt), ctypes.byref(reply_addr), 0)

            sent_len = ctypes.c_uint(0)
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
                    fb_addr.Data.Network.IfIdx = if_idx
                    fb_addr.Data.Network.SubIfIdx = sub_if_idx
                    dll.WinDivertHelperCalcChecksums(pkt_buf, len(pkt), ctypes.byref(fb_addr), 0)
                    dll.WinDivertSend(
                        self._h_net,
                        pkt_buf,
                        len(pkt),
                        ctypes.byref(sent_len),
                        ctypes.byref(fb_addr),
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
            parsed = parse_ipv4_udp_dns(buf.raw[:n])
            if not parsed:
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
            if_idx = int(addr.Data.Network.IfIdx)
            sub_if_idx = int(addr.Data.Network.SubIfIdx)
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

        self._log("[windivert-dns] активен для хот-спота 192.168.137.0/24 (NETWORK + NETWORK_FORWARD)")
        return True

    def stop(self) -> None:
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

        if fw_added:
            _remove_hotspot_firewall_rule(self._log)

        if pool is not None:
            try:
                pool.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass

        self._log("[windivert-dns] остановлен")
