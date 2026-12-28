#!/usr/bin/env python3
"""Cross-platform surgical L2 ARP + UDP:53 DNS interceptor.

Backends:
  - macOS:   built-in /dev/bpf (zero external dependencies)
  - Linux:   built-in AF_PACKET SOCK_RAW (zero external dependencies)
  - Windows: Npcap wpcap.dll via ctypes when installed (zero pip/bundled deps)

Targets strictly one Yandex Station MAC address:
  - Sends unicast ARP replies telling ONLY the speaker that the home gateway
    IP maps to this computer's MAC address (router and other LAN devices untouched).
  - Intercepts every UDP:53 packet sent by the speaker toward the gateway
    (whether addressed to the router IP, 77.88.8.8, 8.8.8.8, etc.) and replies
    at L2 spoofing the original destination IP:53.
  - Asymmetrically L2-forwards all non-DNS IPv4 traffic (NTP, HTTPS CDN, etc.)
    straight to the real gateway MAC without modifying the IPv4 packet or
    touching pf / nftables / ip.forwarding / VPN tunnels.
  - Restores the speaker's ARP cache with 3 real-gateway ARP replies on stop().
"""
from __future__ import annotations

import ctypes
import errno
import os
import re
import select
import socket
import struct
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

try:
    from . import targeted_dhcp as _TD
    from . import targeted_rdnss as _TR
except ImportError:  # pragma: no cover - script-dir import fallback
    import targeted_dhcp as _TD  # type: ignore[no-redef]
    import targeted_rdnss as _TR  # type: ignore[no-redef]

# Verified Darwin net/bpf.h ioctl values (64-bit macOS)
BIOCGBLEN = 0x40044266
BIOCSETF = 0x80104267
BIOCSETIF = 0x8020426C
BIOCIMMEDIATE = 0x80044270
BIOCSHDRCMPLT = 0x80044275
BIOCSSEESENT = 0x80044277
BPF_ALIGNMENT = 4

# Linux AF_PACKET / classic BPF constants
ETH_P_ALL = 0x0003
SO_ATTACH_FILTER = 26
PACKET_OUTGOING = 4

ETHERTYPE_IPV4 = 0x0800
ETHERTYPE_ARP = 0x0806
_BROADCAST_MAC = b"\xff\xff\xff\xff\xff\xff"
_ZERO_IP_BYTES = b"\x00\x00\x00\x00"
_DARWIN_REDACTED_MAC = b"\x02\x00\x00\x00\x00\x00"
_MAC_TEXT_RE = re.compile(r"\b([0-9a-fA-F]{2}(?:[:-][0-9a-fA-F]{2}){5})\b")
_PCAP_ERRBUF_SIZE = 256
_WIN_NAT_PORT_MIN = 40000
_WIN_NAT_PORT_MAX = 47999
_WIN_NAT_ICMP_ID_MIN = 0xA000
_WIN_NAT_ICMP_ID_MAX = 0xAFFF
_WIN_NAT_IDLE_TIMEOUT = 120.0
_WIN_NAT_MAX_ENTRIES = 256
_WIN_NAT_FILTER = (
    "inbound and ip and "
    "((tcp and tcp.DstPort >= 40000 and tcp.DstPort <= 47999) or "
    "(udp and udp.DstPort >= 40000 and udp.DstPort <= 47999) or "
    "(icmp and icmp.Type == 0))"
).encode("ascii")


class _LinuxSockFprog(ctypes.Structure):
    _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.c_void_p)]


class _WinPcapPkthdr(ctypes.Structure):
    # Windows LLP64 struct timeval uses two 32-bit longs.
    _fields_ = [
        ("tv_sec", ctypes.c_long),
        ("tv_usec", ctypes.c_long),
        ("caplen", ctypes.c_uint32),
        ("len", ctypes.c_uint32),
    ]


class _WinBpfProgram(ctypes.Structure):
    _fields_ = [
        ("bf_len", ctypes.c_uint),
        ("bf_insns", ctypes.c_void_p),
    ]


def _is_windows() -> bool:
    return sys.platform == "win32" or os.name == "nt"


def bpf_wordalign(n: int) -> int:
    """Align BPF record length to 4-byte Darwin BPF_ALIGNMENT."""
    return (int(n) + (BPF_ALIGNMENT - 1)) & ~(BPF_ALIGNMENT - 1)


def _inet_checksum(data: bytes) -> int:
    """Compute RFC 1071 16-bit ones' complement checksum."""
    if len(data) % 2:
        data = data + b"\x00"
    total = 0
    for i in range(0, len(data), 2):
        total += (data[i] << 8) | data[i + 1]
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return (~total) & 0xFFFF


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


def clamp_ipv4_tcp_syn_mss(ip_pkt: bytes, max_mss: int = 1400) -> bytes:
    """Clamp TCP SYN MSS option to <= max_mss and recompute TCP checksum."""
    if not ip_pkt or len(ip_pkt) < 40:
        return ip_pkt
    if (ip_pkt[0] >> 4) != 4 or ip_pkt[9] != 6:
        return ip_pkt
    ihl = (ip_pkt[0] & 0x0F) * 4
    if ihl < 20 or len(ip_pkt) < ihl + 20:
        return ip_pkt
    total_len = struct.unpack("!H", ip_pkt[2:4])[0]
    if total_len < ihl + 20 or total_len > len(ip_pkt):
        return ip_pkt
    if (struct.unpack("!H", ip_pkt[6:8])[0] & 0x1FFF) != 0:
        return ip_pkt
    tcp_hdr_len = ((ip_pkt[ihl + 12] >> 4) & 0x0F) * 4
    tcp_flags = ip_pkt[ihl + 13]
    if tcp_hdr_len <= 20 or (tcp_flags & 0x02) == 0 or ihl + tcp_hdr_len > total_len:
        return ip_pkt

    buf = bytearray(ip_pkt[:total_len])
    opt_pos = ihl + 20
    opt_end = ihl + tcp_hdr_len
    changed = False
    while opt_pos < opt_end:
        kind = buf[opt_pos]
        if kind == 0:
            break
        if kind == 1:
            opt_pos += 1
            continue
        if opt_pos + 1 >= opt_end:
            break
        opt_len = buf[opt_pos + 1]
        if opt_len < 2 or opt_pos + opt_len > opt_end:
            break
        if kind == 2 and opt_len == 4:
            cur_mss = struct.unpack_from("!H", buf, opt_pos + 2)[0]
            if cur_mss > max_mss:
                struct.pack_into("!H", buf, opt_pos + 2, int(max_mss) & 0xFFFF)
                changed = True
            break
        opt_pos += opt_len

    if not changed:
        return ip_pkt
    struct.pack_into("!H", buf, ihl + 16, 0)
    l4_len = total_len - ihl
    pseudo = bytes(buf[12:16]) + bytes(buf[16:20]) + struct.pack("!BBH", 0, 6, l4_len)
    tcp_csum = _inet_checksum(pseudo + bytes(buf[ihl:total_len]))
    struct.pack_into("!H", buf, ihl + 16, tcp_csum)
    return bytes(buf)


def segment_ipv4_tcp_for_mtu(ip_pkt: bytes, max_ip_len: int = 1500) -> list[bytes]:
    """Segment RSC/LRO-coalesced IPv4 TCP packets larger than max_ip_len into MTU-safe frames."""
    if not ip_pkt or len(ip_pkt) <= max_ip_len:
        return [ip_pkt]
    if len(ip_pkt) < 40 or (ip_pkt[0] >> 4) != 4 or ip_pkt[9] != 6:
        return [ip_pkt]
    ihl = (ip_pkt[0] & 0x0F) * 4
    if ihl < 20 or len(ip_pkt) < ihl + 20:
        return [ip_pkt]
    total_len = struct.unpack("!H", ip_pkt[2:4])[0]
    if total_len < ihl + 20 or total_len > len(ip_pkt):
        return [ip_pkt]
    if (struct.unpack("!H", ip_pkt[6:8])[0] & 0x1FFF) != 0:
        return [ip_pkt]
    if total_len <= max_ip_len:
        return [ip_pkt[:total_len]]
    tcp_hdr_len = ((ip_pkt[ihl + 12] >> 4) & 0x0F) * 4
    if tcp_hdr_len < 20 or ihl + tcp_hdr_len >= total_len:
        return [ip_pkt]

    hdr_len = ihl + tcp_hdr_len
    payload = ip_pkt[hdr_len:total_len]
    if not payload:
        return [ip_pkt]
    max_chunk = max(64, (max_ip_len - hdr_len) & ~7)
    orig_ip_id = struct.unpack_from("!H", ip_pkt, 4)[0]
    orig_seq = struct.unpack_from("!I", ip_pkt, ihl + 4)[0]
    orig_flags = ip_pkt[ihl + 13]

    segments: list[bytes] = []
    off = 0
    idx = 0
    total_payload = len(payload)
    while off < total_payload:
        chunk = payload[off : off + max_chunk]
        is_last = (off + len(chunk)) >= total_payload
        seg = bytearray(ip_pkt[:hdr_len]) + bytearray(chunk)
        seg_total = len(seg)
        struct.pack_into("!H", seg, 2, seg_total)
        struct.pack_into("!H", seg, 4, (orig_ip_id + idx) & 0xFFFF)
        struct.pack_into("!I", seg, ihl + 4, (orig_seq + off) & 0xFFFFFFFF)
        if not is_last:
            seg[ihl + 13] = orig_flags & ~(0x01 | 0x08)  # clear FIN & PSH until final segment
        struct.pack_into("!H", seg, 10, 0)
        struct.pack_into("!H", seg, 10, _inet_checksum(bytes(seg[:ihl])))
        struct.pack_into("!H", seg, ihl + 16, 0)
        l4_len = seg_total - ihl
        pseudo = bytes(seg[12:16]) + bytes(seg[16:20]) + struct.pack("!BBH", 0, 6, l4_len)
        struct.pack_into("!H", seg, ihl + 16, _inet_checksum(pseudo + bytes(seg[ihl:seg_total])))
        segments.append(bytes(seg))
        off += len(chunk)
        idx += 1
    return segments


def build_arp_request(
    dst_mac: bytes,
    src_mac: bytes,
    sender_mac: bytes,
    sender_ip: str,
    target_ip: str,
) -> bytes:
    """Build a 42-byte Ethernet + ARP Request (oper=1) frame (populates Linux neighbor even with arp_accept=0)."""
    if len(dst_mac) != 6 or len(src_mac) != 6 or len(sender_mac) != 6:
        raise ValueError("MAC addresses must be 6 bytes")
    eth = dst_mac + src_mac + struct.pack("!H", ETHERTYPE_ARP)
    arp = struct.pack(
        "!HHBBH",
        1,  # htype: Ethernet
        ETHERTYPE_IPV4,  # ptype: IPv4
        6,  # hlen
        4,  # plen
        1,  # oper: request
    )
    arp += sender_mac + socket.inet_aton(sender_ip) + (b"\x00" * 6) + socket.inet_aton(target_ip)
    return eth + arp


def build_arp_reply(
    dst_mac: bytes,
    src_mac: bytes,
    sender_mac: bytes,
    sender_ip: str,
    target_mac: bytes,
    target_ip: str,
) -> bytes:
    """Build a 42-byte Ethernet + ARP Reply (oper=2) frame."""
    if len(dst_mac) != 6 or len(src_mac) != 6 or len(sender_mac) != 6 or len(target_mac) != 6:
        raise ValueError("MAC addresses must be 6 bytes")
    eth = dst_mac + src_mac + struct.pack("!H", ETHERTYPE_ARP)
    arp = struct.pack(
        "!HHBBH",
        1,  # htype: Ethernet
        ETHERTYPE_IPV4,  # ptype: IPv4
        6,  # hlen
        4,  # plen
        2,  # oper: reply
    )
    arp += sender_mac + socket.inet_aton(sender_ip) + target_mac + socket.inet_aton(target_ip)
    return eth + arp


def build_l2_tcp_rst(
    dst_mac: bytes,
    src_mac: bytes,
    src_ip_b: bytes,
    dst_ip_b: bytes,
    src_port: int,
    dst_port: int,
    seq: int,
    ack: int,
    ack_flag: bool = True,
    ip_id: int = 0,
) -> bytes:
    """Build a 54-byte Ethernet + IPv4 + TCP RST(|ACK) frame with valid checksums."""
    if len(dst_mac) != 6 or len(src_mac) != 6 or len(src_ip_b) != 4 or len(dst_ip_b) != 4:
        raise ValueError("Invalid MAC or IPv4 byte length")
    flags = 0x14 if ack_flag else 0x04  # RST|ACK or RST
    tcp_hdr_zero = struct.pack(
        "!HHIIBBHHH",
        int(src_port) & 0xFFFF,
        int(dst_port) & 0xFFFF,
        int(seq) & 0xFFFFFFFF,
        int(ack) & 0xFFFFFFFF,
        0x50,  # data offset = 5 (20 bytes)
        flags,
        0,
        0,
        0,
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
        flags,
        0,
        tcp_csum,
        0,
    )
    ip_total = 40
    ip_hdr_zero = struct.pack(
        "!BBHHHBBH4s4s",
        0x45,
        0,
        ip_total,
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
        ip_total,
        int(ip_id) & 0xFFFF,
        0,
        64,
        6,
        ip_csum,
        src_ip_b,
        dst_ip_b,
    )
    eth = dst_mac + src_mac + struct.pack("!H", ETHERTYPE_IPV4)
    return eth + ip_hdr + tcp_hdr


def _is_public_ipv4_for_block(ip_str: str, local_ip: str = "") -> bool:
    s = str(ip_str or "").strip()
    if not s or s == str(local_ip or "").strip() or not _TD._is_ipv4(s):
        return False
    if s.startswith(("127.", "10.", "192.168.", "169.254.")):
        return False
    if s.startswith("172."):
        try:
            second = int(s.split(".", 2)[1])
            if 16 <= second <= 31:
                return False
        except ValueError:
            return False
    return True


def _resolve_quasar_public_ipv4_bytes(local_ip: str = "") -> set[bytes]:
    """Resolve real public IPv4 addresses for quasar/scbh endpoints (never includes local/private IPs)."""
    ips: set[str] = {"213.180.193.230", "213.180.193.9"}
    for host in ("quasar.yandex.net", "quasar.yandex.ru", "scbh.yandex.net"):
        try:
            infos = socket.getaddrinfo(host, 443, socket.AF_INET, socket.SOCK_STREAM)
            for info in infos:
                cand = info[4][0]
                if cand:
                    ips.add(cand)
        except OSError:
            continue
    packed: set[bytes] = set()
    for ip_s in ips:
        if _is_public_ipv4_for_block(ip_s, local_ip=local_ip):
            try:
                packed.add(socket.inet_aton(ip_s))
            except OSError:
                continue
    return packed


def build_l2_udp_reply(
    dst_mac: bytes,
    src_mac: bytes,
    src_ip: str,
    dst_ip: str,
    src_port: int,
    dst_port: int,
    payload: bytes,
    ip_id: int = 0,
) -> bytes:
    """Build an Ethernet + IPv4 + UDP reply frame with valid IPv4 & UDP checksums."""
    if len(dst_mac) != 6 or len(src_mac) != 6:
        raise ValueError("MAC addresses must be 6 bytes")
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
        0x45,  # version=4, ihl=5 (20 bytes)
        0,  # TOS
        ip_total,
        int(ip_id) & 0xFFFF,
        0,  # flags/fragment offset
        64,  # TTL
        17,  # UDP
        0,  # checksum placeholder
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
    eth = dst_mac + src_mac + struct.pack("!H", ETHERTYPE_IPV4)
    return eth + ip_hdr + udp_hdr + payload


def parse_bpf_packets(buf: bytes) -> list[bytes]:
    """Parse one or more Darwin bpf_hdr-prefixed Ethernet frames from a /dev/bpf read."""
    frames: list[bytes] = []
    off = 0
    total = len(buf)
    while off + 18 <= total:
        _tv_sec, _tv_usec, caplen, _datalen, hdrlen = struct.unpack_from("=IIIIH", buf, off)
        if hdrlen < 18 or off + hdrlen + caplen > total:
            break
        if caplen > 0:
            frames.append(buf[off + hdrlen : off + hdrlen + caplen])
        step = bpf_wordalign(hdrlen + caplen)
        if step <= 0:
            break
        off += step
    return frames


def build_bpf_src_mac_filter(mac: bytes) -> bytes:
    """Build 6-insn classic BPF program matching Ethernet source MAC == mac."""
    if not mac or len(mac) != 6:
        raise ValueError("MAC address must be 6 bytes")
    hi4 = struct.unpack("!I", mac[0:4])[0]
    lo2 = struct.unpack("!H", mac[4:6])[0]
    insns = (
        (0x20, 0, 0, 6),      # ld [6]       (src_mac[0:4])
        (0x15, 0, 3, hi4),    # jeq hi4, +0, +3 -> reject
        (0x28, 0, 0, 10),     # ldh [10]     (src_mac[4:6])
        (0x15, 0, 1, lo2),    # jeq lo2, +0, +1 -> reject
        (0x06, 0, 0, 65535),  # ret #65535   (accept)
        (0x06, 0, 0, 0),      # ret #0       (reject)
    )
    return b"".join(struct.pack("HBBI", code, jt, jf, k) for code, jt, jf, k in insns)


def _find_lan_iface_and_mac(local_ipv4: str) -> tuple[str, bytes, str]:
    """Resolve (iface_name, pc_mac_bytes, npf_device_or_empty) without requiring IPv6."""
    target_ip = str(local_ipv4 or "").strip()
    if not target_ip:
        return "", b"", ""

    if sys.platform == "darwin":
        iface, _ll6, pc_mac, _ifidx = _TR.find_iface_ipv6_and_mac(target_ip)
        if iface and len(pc_mac) == 6 and pc_mac != _DARWIN_REDACTED_MAC:
            return iface, pc_mac, ""
        iface = _TD.find_lan_iface_for_ip(target_ip)
        if not iface:
            return "", b"", ""
        rc, out = _TR._run_cmd(["ifconfig", iface])
        if rc == 0:
            for line in out.splitlines():
                s = line.strip()
                if s.startswith("ether "):
                    m = _MAC_TEXT_RE.search(s)
                    if m:
                        try:
                            mac_b = _TD.parse_mac(m.group(1))
                            if len(mac_b) == 6 and mac_b != _DARWIN_REDACTED_MAC:
                                return iface, mac_b, ""
                        except ValueError:
                            pass
        return "", b"", ""

    if sys.platform.startswith("linux"):
        iface = _TD.find_lan_iface_for_ip(target_ip)
        if not iface:
            return "", b"", ""
        sys_addr_path = f"/sys/class/net/{iface}/address"
        try:
            with open(sys_addr_path, "r", encoding="utf-8") as fh:
                mac_s = fh.read().strip()
            mac_b = _TD.parse_mac(mac_s)
            if len(mac_b) == 6:
                return iface, mac_b, ""
        except (OSError, ValueError):
            pass
        rc, out = _TR._run_cmd(["ip", "-o", "link", "show", "dev", iface])
        if rc == 0:
            m = re.search(r"\blink/ether\s+([0-9a-fA-F:]{17})\b", out)
            if m:
                try:
                    mac_b = _TD.parse_mac(m.group(1))
                    if len(mac_b) == 6:
                        return iface, mac_b, ""
                except ValueError:
                    pass
        return "", b"", ""

    if _is_windows():
        escaped_ip = target_ip.replace("'", "''")
        ps = (
            f"$ip4 = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue | "
            f"Where-Object {{ $_.IPAddress -eq '{escaped_ip}' }} | Select-Object -First 1; "
            f"if (-not $ip4) {{ exit 1 }}; "
            f"$ad = Get-NetAdapter -InterfaceIndex $ip4.InterfaceIndex -ErrorAction SilentlyContinue; "
            f"if (-not $ad) {{ exit 1 }}; "
            f"Write-Output ($ad.Name + '|' + $ad.MacAddress + '|' + $ad.InterfaceGuid)"
        )
        rc, out = _TR._run_cmd(["powershell", "-NoProfile", "-Command", ps], timeout=5.0)
        if rc != 0 or not out.strip():
            return "", b"", ""
        parts = out.strip().splitlines()[-1].strip().split("|")
        if len(parts) != 3:
            return "", b"", ""
        alias, mac_s, guid = (p.strip() for p in parts)
        try:
            mac_b = _TD.parse_mac(mac_s)
        except ValueError:
            return "", b"", ""
        if not alias or len(mac_b) != 6 or not guid:
            return "", b"", ""
        return alias, mac_b, f"\\Device\\NPF_{guid}"

    return "", b"", ""


def _open_bpf_device(iface: str) -> tuple[int, int]:
    """Open first free /dev/bpfN, attach iface, and configure immediate/no-echo/hdrcmplt."""
    import fcntl

    fd = -1
    last_err: OSError | None = None
    for idx in range(256):
        path = f"/dev/bpf{idx}"
        try:
            fd = os.open(path, os.O_RDWR)
            break
        except OSError as exc:
            last_err = exc
            if exc.errno == errno.ENOENT:
                break
            if exc.errno == errno.EBUSY:
                continue
            raise
    if fd < 0:
        raise OSError(f"Не удалось открыть /dev/bpf*: {last_err}")

    try:
        ifreq = struct.pack("16s16x", iface.encode("ascii")[:15])
        fcntl.ioctl(fd, BIOCSETIF, ifreq)
        fcntl.ioctl(fd, BIOCIMMEDIATE, struct.pack("I", 1))
        fcntl.ioctl(fd, BIOCSSEESENT, struct.pack("I", 0))
        fcntl.ioctl(fd, BIOCSHDRCMPLT, struct.pack("I", 1))
        blen_raw = fcntl.ioctl(fd, BIOCGBLEN, struct.pack("I", 0))
        buflen = struct.unpack("I", blen_raw)[0]
        return fd, max(4096, buflen)
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        raise


def _install_bpf_filter(fd: int, prog_bytes: bytes) -> None:
    """Install a classic BPF filter program via BIOCSETF."""
    import fcntl

    count = len(prog_bytes) // 8
    c_buf = ctypes.create_string_buffer(prog_bytes, len(prog_bytes))
    bpf_prog = struct.pack("I4xP", count, ctypes.addressof(c_buf))
    fcntl.ioctl(fd, BIOCSETF, bpf_prog)


def _open_linux_packet_socket(iface: str) -> socket.socket:
    """Open and bind a Linux AF_PACKET SOCK_RAW socket on iface."""
    sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(ETH_P_ALL))
    try:
        sock.bind((iface, 0))
        return sock
    except Exception:
        try:
            sock.close()
        except OSError:
            pass
        raise


def _install_linux_bpf_filter(sock: socket.socket, prog_bytes: bytes) -> None:
    """Attach a classic BPF filter to a Linux AF_PACKET socket via SO_ATTACH_FILTER."""
    count = len(prog_bytes) // 8
    c_buf = ctypes.create_string_buffer(prog_bytes, len(prog_bytes))
    fprog = _LinuxSockFprog(count, ctypes.addressof(c_buf))
    sock.setsockopt(socket.SOL_SOCKET, SO_ATTACH_FILTER, bytes(fprog))


def _configure_wpcap(lib):
    """Set 64-bit-safe ctypes prototypes on a loaded Npcap wpcap.dll library."""
    lib.pcap_open_live.argtypes = [
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_char_p,
    ]
    lib.pcap_open_live.restype = ctypes.c_void_p

    for fn_name, argtypes, restype in (
        ("pcap_create", [ctypes.c_char_p, ctypes.c_char_p], ctypes.c_void_p),
        ("pcap_set_snaplen", [ctypes.c_void_p, ctypes.c_int], ctypes.c_int),
        ("pcap_set_promisc", [ctypes.c_void_p, ctypes.c_int], ctypes.c_int),
        ("pcap_set_timeout", [ctypes.c_void_p, ctypes.c_int], ctypes.c_int),
        ("pcap_set_immediate_mode", [ctypes.c_void_p, ctypes.c_int], ctypes.c_int),
        ("pcap_activate", [ctypes.c_void_p], ctypes.c_int),
        ("pcap_geterr", [ctypes.c_void_p], ctypes.c_char_p),
    ):
        fn = getattr(lib, fn_name, None)
        if fn is not None:
            fn.argtypes = argtypes
            fn.restype = restype

    lib.pcap_compile.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(_WinBpfProgram),
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_uint32,
    ]
    lib.pcap_compile.restype = ctypes.c_int

    lib.pcap_setfilter.argtypes = [ctypes.c_void_p, ctypes.POINTER(_WinBpfProgram)]
    lib.pcap_setfilter.restype = ctypes.c_int

    lib.pcap_freecode.argtypes = [ctypes.POINTER(_WinBpfProgram)]
    lib.pcap_freecode.restype = None

    lib.pcap_next_ex.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.POINTER(_WinPcapPkthdr)),
        ctypes.POINTER(ctypes.POINTER(ctypes.c_ubyte)),
    ]
    lib.pcap_next_ex.restype = ctypes.c_int

    lib.pcap_sendpacket.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
    lib.pcap_sendpacket.restype = ctypes.c_int

    lib.pcap_close.argtypes = [ctypes.c_void_p]
    lib.pcap_close.restype = None
    return lib


def _load_wpcap():
    """Load Windows Npcap wpcap.dll via ctypes, or return None if Npcap is not installed."""
    if not _is_windows():
        return None
    sys_root = os.environ.get("SystemRoot") or r"C:\Windows"
    npcap_dir = os.path.join(sys_root, "System32", "Npcap")
    if os.path.isdir(npcap_dir) and hasattr(os, "add_dll_directory"):
        try:
            os.add_dll_directory(npcap_dir)
        except OSError:
            pass
    for candidate in (os.path.join(npcap_dir, "wpcap.dll"), "wpcap.dll"):
        try:
            return _configure_wpcap(ctypes.CDLL(candidate))
        except (OSError, AttributeError):
            continue
    return None


def _open_windows_pcap(wpcap, npf_dev: str, log_fn=None):
    """Open an Npcap capture handle in promiscuous + immediate mode."""
    dev_b = str(npf_dev).encode("ascii")
    errbuf = ctypes.create_string_buffer(_PCAP_ERRBUF_SIZE)
    pcap_create = getattr(wpcap, "pcap_create", None)
    pcap_activate = getattr(wpcap, "pcap_activate", None)
    if pcap_create is not None and pcap_activate is not None:
        handle = pcap_create(dev_b, errbuf)
        if handle:
            try:
                wpcap.pcap_set_snaplen(handle, 65535)
                wpcap.pcap_set_promisc(handle, 1)
                wpcap.pcap_set_timeout(handle, 10)
                set_imm = getattr(wpcap, "pcap_set_immediate_mode", None)
                if set_imm is not None:
                    set_imm(handle, 1)
                rc = pcap_activate(handle)
                if rc >= 0:
                    return handle
                if callable(log_fn):
                    detail = ""
                    geterr = getattr(wpcap, "pcap_geterr", None)
                    if geterr is not None:
                        try:
                            raw_err = geterr(handle)
                            if raw_err:
                                detail = raw_err.decode("utf-8", "replace").strip()
                        except Exception:
                            detail = ""
                    log_fn(
                        f"[!] [l2-dns] pcap_activate({npf_dev}) returned {rc}"
                        + (f": {detail}" if detail else "")
                        + " — trying pcap_open_live"
                    )
            except Exception:
                pass
            try:
                wpcap.pcap_close(handle)
            except Exception:
                pass

    handle = wpcap.pcap_open_live(dev_b, 65535, 1, 10, errbuf)
    if not handle:
        detail = errbuf.value.decode("utf-8", "replace").strip()
        raise OSError(f"pcap_open_live({npf_dev}) failed: {detail or 'unknown error'}")
    return handle


def rewrite_ipv4_l4_nat(
    ip_pkt: bytes,
    new_src_ip: bytes | None = None,
    new_dst_ip: bytes | None = None,
    new_src_port: int | None = None,
    new_dst_port: int | None = None,
    new_icmp_id: int | None = None,
) -> bytes | None:
    """Rewrite IPv4 src/dst and TCP/UDP port or ICMP echo ID with valid checksums."""
    if not ip_pkt or len(ip_pkt) < 20:
        return None
    ver_ihl = ip_pkt[0]
    if (ver_ihl >> 4) != 4:
        return None
    ihl = (ver_ihl & 0x0F) * 4
    if ihl < 20 or len(ip_pkt) < ihl:
        return None
    total_len = struct.unpack("!H", ip_pkt[2:4])[0]
    if total_len < ihl or total_len > len(ip_pkt):
        return None
    frag_off = struct.unpack("!H", ip_pkt[6:8])[0]
    if (frag_off & 0x1FFF) != 0:
        return None

    buf = bytearray(ip_pkt[:total_len])
    proto = buf[9]
    if new_src_ip is not None:
        if len(new_src_ip) != 4:
            return None
        buf[12:16] = new_src_ip
    if new_dst_ip is not None:
        if len(new_dst_ip) != 4:
            return None
        buf[16:20] = new_dst_ip

    src_ip_b = bytes(buf[12:16])
    dst_ip_b = bytes(buf[16:20])

    if proto == 6:  # TCP
        if total_len < ihl + 20:
            return None
        if new_src_port is not None:
            struct.pack_into("!H", buf, ihl, int(new_src_port) & 0xFFFF)
        if new_dst_port is not None:
            struct.pack_into("!H", buf, ihl + 2, int(new_dst_port) & 0xFFFF)
        struct.pack_into("!H", buf, ihl + 16, 0)
        l4_len = total_len - ihl
        pseudo = src_ip_b + dst_ip_b + struct.pack("!BBH", 0, 6, l4_len)
        csum = _inet_checksum(pseudo + bytes(buf[ihl:total_len]))
        struct.pack_into("!H", buf, ihl + 16, csum)
    elif proto == 17:  # UDP
        if total_len < ihl + 8:
            return None
        if new_src_port is not None:
            struct.pack_into("!H", buf, ihl, int(new_src_port) & 0xFFFF)
        if new_dst_port is not None:
            struct.pack_into("!H", buf, ihl + 2, int(new_dst_port) & 0xFFFF)
        udp_len = struct.unpack_from("!H", buf, ihl + 4)[0]
        if udp_len < 8 or ihl + udp_len > total_len:
            udp_len = total_len - ihl
        struct.pack_into("!H", buf, ihl + 6, 0)
        pseudo = src_ip_b + dst_ip_b + struct.pack("!BBH", 0, 17, udp_len)
        csum = _inet_checksum(pseudo + bytes(buf[ihl : ihl + udp_len]))
        if csum == 0:
            csum = 0xFFFF
        struct.pack_into("!H", buf, ihl + 6, csum)
    elif proto == 1:  # ICMP (Echo Request=8 / Echo Reply=0)
        if total_len < ihl + 8:
            return None
        icmp_type = buf[ihl]
        if icmp_type not in (0, 8):
            return None
        if new_icmp_id is not None:
            struct.pack_into("!H", buf, ihl + 4, int(new_icmp_id) & 0xFFFF)
        struct.pack_into("!H", buf, ihl + 2, 0)
        csum = _inet_checksum(bytes(buf[ihl:total_len]))
        struct.pack_into("!H", buf, ihl + 2, csum)
    else:
        return None

    # Recompute IPv4 header checksum
    struct.pack_into("!H", buf, 10, 0)
    ip_csum = _inet_checksum(bytes(buf[:ihl]))
    struct.pack_into("!H", buf, 10, ip_csum)
    return bytes(buf)


def _install_windows_pcap_filter(
    wpcap,
    handle,
    mac_b: bytes,
    pc_mac: bytes = b"",
    gw_mac: bytes = b"",
) -> bool:
    """Compile and install an Npcap BPF filter matching speaker MAC (plus gateway-rewritten IPv4)."""
    if not wpcap or not handle or not mac_b or len(mac_b) != 6:
        return False
    src_expr = f"ether src {_TD.format_mac(mac_b)}"
    if len(pc_mac) == 6 and len(gw_mac) == 6:
        expr_s = (
            f"{src_expr} or "
            f"(ether dst {_TD.format_mac(pc_mac)} and ether src {_TD.format_mac(gw_mac)} and ip)"
        )
    else:
        expr_s = src_expr
    expr = expr_s.encode("ascii")
    fp = _WinBpfProgram()
    rc = wpcap.pcap_compile(handle, ctypes.byref(fp), expr, 1, 0xFFFFFFFF)
    if rc != 0:
        if expr_s != src_expr:
            rc = wpcap.pcap_compile(handle, ctypes.byref(fp), src_expr.encode("ascii"), 1, 0xFFFFFFFF)
            if rc != 0:
                return False
        else:
            return False
    try:
        return wpcap.pcap_setfilter(handle, ctypes.byref(fp)) == 0
    finally:
        wpcap.pcap_freecode(ctypes.byref(fp))


class _WindowsSpeakerNat:
    """Single-speaker IPv4 Mini-NAT for Windows L2 mode using Npcap TX + WinDivert inbound."""

    def __init__(
        self,
        pc_ip_bytes: bytes,
        pc_mac: bytes,
        gw_mac: bytes,
        get_target_mac_fn,
        write_frame_fn,
        log_fn=print,
        wd_module=None,
        wd_dll=None,
    ):
        self._pc_ip_bytes = bytes(pc_ip_bytes)
        self._pc_mac = bytes(pc_mac)
        self._gw_mac = bytes(gw_mac)
        self._get_target_mac = get_target_mac_fn
        self._write_frame = write_frame_fn
        self._log = log_fn
        self._wd_mod = wd_module
        self._dll = wd_dll
        self._handle = None
        self._send_lock = threading.Lock()
        self._map_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._inbound_thread: threading.Thread | None = None
        # out_map: (proto, speaker_ip_b, orig_src_port_or_icmp_id, dst_ip_b, dst_port_or_0) -> (mapped_id, last_ts)
        # in_map:  (proto, remote_ip_b, remote_port_or_0, mapped_id) -> (speaker_ip_b, orig_id, last_ts)
        self._out_map: dict[tuple[int, bytes, int, bytes, int], tuple[int, float]] = {}
        self._in_map: dict[tuple[int, bytes, int, int], tuple[bytes, int, float]] = {}
        self._next_port = _WIN_NAT_PORT_MIN
        self._next_icmp_id = _WIN_NAT_ICMP_ID_MIN
        self._logged_outbound = False
        self._logged_inbound = False
        self._logged_rsc_segment = False
        self._started = False
        self._stopped = False

    def _ts(self) -> str:
        return datetime.now().strftime("%H:%M:%S.%f")[:-3]

    def _prune_locked(self, now: float) -> None:
        cutoff = now - _WIN_NAT_IDLE_TIMEOUT
        expired_in = [k for k, v in self._in_map.items() if v[2] < cutoff]
        for k in expired_in:
            self._in_map.pop(k, None)
        expired_out = [k for k, v in self._out_map.items() if v[1] < cutoff]
        for k in expired_out:
            self._out_map.pop(k, None)
        if len(self._in_map) > _WIN_NAT_MAX_ENTRIES:
            oldest = sorted(self._in_map.items(), key=lambda item: item[1][2])[: len(self._in_map) - _WIN_NAT_MAX_ENTRIES]
            for k, _ in oldest:
                self._in_map.pop(k, None)
        if len(self._out_map) > _WIN_NAT_MAX_ENTRIES:
            oldest_o = sorted(self._out_map.items(), key=lambda item: item[1][1])[: len(self._out_map) - _WIN_NAT_MAX_ENTRIES]
            for k, _ in oldest_o:
                self._out_map.pop(k, None)

    def _alloc_id_locked(self, proto: int, remote_ip_b: bytes, remote_port: int) -> int:
        if proto == 1:
            span = _WIN_NAT_ICMP_ID_MAX - _WIN_NAT_ICMP_ID_MIN + 1
            for _ in range(span):
                cand = self._next_icmp_id
                self._next_icmp_id = (
                    _WIN_NAT_ICMP_ID_MIN if cand >= _WIN_NAT_ICMP_ID_MAX else cand + 1
                )
                if (1, remote_ip_b, 0, cand) not in self._in_map:
                    return cand
            return _WIN_NAT_ICMP_ID_MIN
        span = _WIN_NAT_PORT_MAX - _WIN_NAT_PORT_MIN + 1
        for _ in range(span):
            cand = self._next_port
            self._next_port = _WIN_NAT_PORT_MIN if cand >= _WIN_NAT_PORT_MAX else cand + 1
            if (proto, remote_ip_b, remote_port, cand) not in self._in_map:
                return cand
        return _WIN_NAT_PORT_MIN

    def _translate_outbound(self, ip_pkt: bytes, now: float | None = None) -> bytes | None:
        if not ip_pkt or len(ip_pkt) < 20:
            return None
        if (ip_pkt[0] >> 4) != 4:
            return None
        ihl = (ip_pkt[0] & 0x0F) * 4
        if ihl < 20 or len(ip_pkt) < ihl:
            return None
        total_len = struct.unpack("!H", ip_pkt[2:4])[0]
        if total_len < ihl or total_len > len(ip_pkt):
            return None
        if (struct.unpack("!H", ip_pkt[6:8])[0] & 0x1FFF) != 0:
            return None
        proto = ip_pkt[9]
        speaker_ip_b = ip_pkt[12:16]
        remote_ip_b = ip_pkt[16:20]
        ts = time.monotonic() if now is None else now

        if proto in (6, 17):
            min_l4 = 20 if proto == 6 else 8
            if total_len < ihl + min_l4:
                return None
            orig_src_port, remote_port = struct.unpack_from("!HH", ip_pkt, ihl)
            out_key = (proto, speaker_ip_b, orig_src_port, remote_ip_b, remote_port)
            with self._map_lock:
                self._prune_locked(ts)
                entry = self._out_map.get(out_key)
                if entry is not None:
                    mapped_port = entry[0]
                else:
                    mapped_port = self._alloc_id_locked(proto, remote_ip_b, remote_port)
                self._out_map[out_key] = (mapped_port, ts)
                self._in_map[(proto, remote_ip_b, remote_port, mapped_port)] = (
                    speaker_ip_b,
                    orig_src_port,
                    ts,
                )
            rewritten = rewrite_ipv4_l4_nat(
                ip_pkt,
                new_src_ip=self._pc_ip_bytes,
                new_src_port=mapped_port,
            )
            if rewritten is not None and proto == 6:
                rewritten = clamp_ipv4_tcp_syn_mss(rewritten, max_mss=1400)
            return rewritten

        if proto == 1:
            if total_len < ihl + 8 or ip_pkt[ihl] != 8:
                return None
            orig_id = struct.unpack_from("!H", ip_pkt, ihl + 4)[0]
            out_key = (1, speaker_ip_b, orig_id, remote_ip_b, 0)
            with self._map_lock:
                self._prune_locked(ts)
                entry = self._out_map.get(out_key)
                if entry is not None:
                    mapped_id = entry[0]
                else:
                    mapped_id = self._alloc_id_locked(1, remote_ip_b, 0)
                self._out_map[out_key] = (mapped_id, ts)
                self._in_map[(1, remote_ip_b, 0, mapped_id)] = (speaker_ip_b, orig_id, ts)
            return rewrite_ipv4_l4_nat(
                ip_pkt,
                new_src_ip=self._pc_ip_bytes,
                new_icmp_id=mapped_id,
            )
        return None

    def _translate_inbound(self, ip_pkt: bytes, now: float | None = None) -> bytes | None:
        if not ip_pkt or len(ip_pkt) < 20:
            return None
        if (ip_pkt[0] >> 4) != 4:
            return None
        ihl = (ip_pkt[0] & 0x0F) * 4
        if ihl < 20 or len(ip_pkt) < ihl:
            return None
        total_len = struct.unpack("!H", ip_pkt[2:4])[0]
        if total_len < ihl or total_len > len(ip_pkt):
            return None
        if (struct.unpack("!H", ip_pkt[6:8])[0] & 0x1FFF) != 0:
            return None
        proto = ip_pkt[9]
        remote_ip_b = ip_pkt[12:16]
        dst_ip_b = ip_pkt[16:20]
        if dst_ip_b != self._pc_ip_bytes:
            return None
        ts = time.monotonic() if now is None else now

        if proto in (6, 17):
            min_l4 = 20 if proto == 6 else 8
            if total_len < ihl + min_l4:
                return None
            remote_port, mapped_port = struct.unpack_from("!HH", ip_pkt, ihl)
            in_key = (proto, remote_ip_b, remote_port, mapped_port)
            with self._map_lock:
                entry = self._in_map.get(in_key)
                if entry is None:
                    return None
                speaker_ip_b, orig_port, _ = entry
                self._in_map[in_key] = (speaker_ip_b, orig_port, ts)
                out_key = (proto, speaker_ip_b, orig_port, remote_ip_b, remote_port)
                if out_key in self._out_map:
                    self._out_map[out_key] = (mapped_port, ts)
            return rewrite_ipv4_l4_nat(
                ip_pkt,
                new_dst_ip=speaker_ip_b,
                new_dst_port=orig_port,
            )

        if proto == 1:
            if total_len < ihl + 8 or ip_pkt[ihl] != 0:
                return None
            mapped_id = struct.unpack_from("!H", ip_pkt, ihl + 4)[0]
            in_key = (1, remote_ip_b, 0, mapped_id)
            with self._map_lock:
                entry = self._in_map.get(in_key)
                if entry is None:
                    return None
                speaker_ip_b, orig_id, _ = entry
                self._in_map[in_key] = (speaker_ip_b, orig_id, ts)
                out_key = (1, speaker_ip_b, orig_id, remote_ip_b, 0)
                if out_key in self._out_map:
                    self._out_map[out_key] = (mapped_id, ts)
            return rewrite_ipv4_l4_nat(
                ip_pkt,
                new_dst_ip=speaker_ip_b,
                new_icmp_id=orig_id,
            )
        return None

    def forward_outbound(self, ip_pkt: bytes) -> bool:
        rewritten = self._translate_outbound(ip_pkt)
        if rewritten is None:
            return False
        eth_frame = self._gw_mac + self._pc_mac + struct.pack("!H", ETHERTYPE_IPV4) + rewritten
        ok = bool(self._write_frame(eth_frame))
        if ok and not self._logged_outbound:
            self._logged_outbound = True
            try:
                proto = ip_pkt[9]
                sip = socket.inet_ntoa(ip_pkt[12:16])
                dip = socket.inet_ntoa(ip_pkt[16:20])
                self._log(
                    f"[l2-dns] {self._ts()} NAT outbound active: {sip} -> {dip} (proto={proto})"
                )
            except Exception:
                pass
        return ok

    def _inbound_loop(self) -> None:
        wd = self._wd_mod
        dll = self._dll
        handle = self._handle
        if wd is None or dll is None or not handle:
            return
        buf = ctypes.create_string_buffer(65535)
        recv_len = ctypes.c_uint(0)
        addr = wd.WinDivertAddress()
        sent_len = ctypes.c_uint(0)

        while not self._stop_event.is_set():
            try:
                ok = dll.WinDivertRecv(
                    handle,
                    buf,
                    len(buf),
                    ctypes.byref(recv_len),
                    ctypes.byref(addr),
                )
            except Exception as exc:
                if not self._stop_event.is_set():
                    self._log(f"[!] [l2-dns] NAT WinDivertRecv error: {exc}")
                break
            if not ok:
                if self._stop_event.is_set():
                    break
                err = ctypes.get_last_error()
                if err in (232, 995, 6):  # NO_DATA / OPERATION_ABORTED / INVALID_HANDLE
                    break
                continue
            n = int(recv_len.value)
            if n <= 0:
                continue
            raw_pkt = buf.raw[:n]
            rewritten = self._translate_inbound(raw_pkt)
            if rewritten is None:
                # Not one of our NATed speaker flows — re-inject untouched immediately
                with self._send_lock:
                    if not self._stop_event.is_set() and self._handle:
                        dll.WinDivertSend(
                            self._handle,
                            buf,
                            n,
                            ctypes.byref(sent_len),
                            ctypes.byref(addr),
                        )
                continue
            tmac = self._get_target_mac()
            if not tmac or len(tmac) != 6:
                continue
            segments = segment_ipv4_tcp_for_mtu(rewritten, max_ip_len=1500)
            if len(segments) > 1 and not self._logged_rsc_segment:
                self._logged_rsc_segment = True
                self._log(
                    f"[l2-dns] {self._ts()} NAT RSC-segmented inbound TCP "
                    f"({len(rewritten)}B -> {len(segments)} frames)"
                )
            tx_ok = True
            for seg in segments:
                eth_frame = tmac + self._pc_mac + struct.pack("!H", ETHERTYPE_IPV4) + seg
                if not self._write_frame(eth_frame):
                    tx_ok = False
            if tx_ok and not self._logged_inbound:
                self._logged_inbound = True
                try:
                    proto = raw_pkt[9]
                    sip = socket.inet_ntoa(raw_pkt[12:16])
                    dip = socket.inet_ntoa(rewritten[16:20])
                    self._log(
                        f"[l2-dns] {self._ts()} NAT verified: first inbound reply {sip} -> {dip} (proto={proto})"
                    )
                except Exception:
                    pass

    def start(self) -> bool:
        if self._started:
            return True
        wd = self._wd_mod
        if wd is None:
            try:
                from . import windivert_dns as wd  # type: ignore[no-redef]
            except ImportError:  # pragma: no cover - script-dir import fallback
                import windivert_dns as wd  # type: ignore[no-redef]
            self._wd_mod = wd
        dll = self._dll
        if dll is None:
            dll = wd.load_windivert()
            self._dll = dll
        if dll is None:
            self._log("[!] [l2-dns] WinDivert недоступен — NAT для Windows не запущен (фолбэк на L2 forward)")
            return False
        handle = dll.WinDivertOpen(_WIN_NAT_FILTER, wd.WINDIVERT_LAYER_NETWORK, 10, 0)
        if not wd._is_valid_handle(handle):
            err = ctypes.get_last_error()
            self._log(
                f"[!] [l2-dns] WinDivertOpen (NAT priority=10) не удался (err={err}) — фолбэк на L2 forward"
            )
            return False
        self._handle = handle
        self._stop_event.clear()
        self._stopped = False
        self._started = True
        self._inbound_thread = threading.Thread(
            target=self._inbound_loop,
            daemon=True,
            name="zhora-l2-win-nat-rx",
        )
        self._inbound_thread.start()
        self._log(
            f"[l2-dns] Windows single-speaker Mini-NAT активен (порты {_WIN_NAT_PORT_MIN}..{_WIN_NAT_PORT_MAX}, "
            f"ICMP 0x{_WIN_NAT_ICMP_ID_MIN:x}..0x{_WIN_NAT_ICMP_ID_MAX:x}, priority=10)"
        )
        return True

    def stop(self) -> None:
        if self._stopped or not self._started:
            return
        self._stopped = True
        self._stop_event.set()
        wd = self._wd_mod
        dll = self._dll
        handle = self._handle
        if wd is not None and dll is not None and handle:
            try:
                dll.WinDivertShutdown(handle, wd.WINDIVERT_SHUTDOWN_BOTH)
            except Exception:
                pass
        thr = self._inbound_thread
        self._inbound_thread = None
        if thr is not None:
            thr.join(timeout=1.5)
        with self._send_lock:
            h = self._handle
            self._handle = None
        if dll is not None and h:
            try:
                dll.WinDivertClose(h)
            except Exception:
                pass
        self._log("[l2-dns] Windows Mini-NAT остановлен")


class TargetedL2DnsInterceptor:
    """Surgical L2 ARP + UDP:53 DNS interceptor for one speaker MAC (macOS/Linux/Windows)."""

    def __init__(
        self,
        target_ip: str,
        local_ip: str,
        gateway_ip: str,
        dns_handler,
        target_mac: str = "",
        arp_interval: float = 1.0,
        log_fn=print,
        on_ip_learned_fn=None,
    ):
        self.target_ip = str(target_ip or "").strip()
        self.local_ip = str(local_ip or "").strip()
        self.gateway_ip = str(gateway_ip or "").strip()
        self._dns_handler = dns_handler
        self.arp_interval = max(0.3, float(arp_interval or 1.0))
        self._log = log_fn
        self._on_ip_learned = on_ip_learned_fn

        self.target_mac: bytes | None = None
        if target_mac:
            try:
                self.target_mac = _TD.parse_mac(target_mac)
            except ValueError:
                self.target_mac = None

        self._backend = ""
        self._iface = ""
        self._pc_mac = b""
        self._gateway_mac = b""
        self._pc_ip_bytes = b""
        self._gateway_ip_bytes = b""
        self._bpf_fd = -1
        self._linux_sock: socket.socket | None = None
        self._wpcap = None
        self._pcap_handle = None
        self._buflen = 32768
        self._write_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._burst_lock = threading.Lock()
        self._burst_times: list[float] = []
        self._stop_event = threading.Event()
        self._read_thread: threading.Thread | None = None
        self._arp_thread: threading.Thread | None = None
        self._dns_pool: ThreadPoolExecutor | None = None
        self._ip_id = 1
        self._intercept_count = 0
        self._recent_target_ips: list[str] = []
        self._speaker_ip_bytes: set[bytes] = set()
        if self.target_ip and _TD._is_ipv4(self.target_ip):
            try:
                self._speaker_ip_bytes.add(socket.inet_aton(self.target_ip))
                self._recent_target_ips.append(self.target_ip)
            except OSError:
                pass
        self._last_ip_log_ts: dict[str, float] = {}
        self._last_tx_err_ts = 0.0
        self._last_quasar_rst_log_ts = 0.0
        self._logged_ntp_reply = False
        self._blocked_quasar_ip_bytes: set[bytes] = set()
        self._win_nat: _WindowsSpeakerNat | None = None
        self._started = False
        self._stopped = False

    def _ts(self) -> str:
        return datetime.now().strftime("%H:%M:%S.%f")[:-3]

    def _next_ip_id(self) -> int:
        with self._state_lock:
            val = self._ip_id
            self._ip_id = (self._ip_id + 1) & 0xFFFF
            return val

    def _write_frame(self, frame: bytes) -> bool:
        backend = self._backend
        with self._write_lock:
            try:
                if backend == "darwin":
                    if self._bpf_fd < 0:
                        return False
                    os.write(self._bpf_fd, frame)
                    return True
                if backend == "linux":
                    if self._linux_sock is None:
                        return False
                    self._linux_sock.send(frame)
                    return True
                if backend == "windows":
                    if self._wpcap is None or not self._pcap_handle:
                        return False
                    tx_frame = frame if len(frame) >= 60 else (frame + b"\x00" * (60 - len(frame)))
                    rc = self._wpcap.pcap_sendpacket(self._pcap_handle, tx_frame, len(tx_frame))
                    if rc != 0:
                        now = time.monotonic()
                        if (now - self._last_tx_err_ts) >= 5.0:
                            self._last_tx_err_ts = now
                            detail = ""
                            geterr = getattr(self._wpcap, "pcap_geterr", None)
                            if geterr is not None:
                                try:
                                    raw_err = geterr(self._pcap_handle)
                                    if raw_err:
                                        detail = raw_err.decode("utf-8", "replace").strip()
                                except Exception:
                                    detail = ""
                            self._log(
                                f"[!] [l2-dns] pcap_sendpacket failed (rc={rc}, len={len(tx_frame)})"
                                + (f": {detail}" if detail else "")
                            )
                        return False
                    return True
                return False
            except OSError:
                return False

    def _update_target_ip(self, ip_str: str) -> None:
        if not ip_str or ip_str == "0.0.0.0":
            return
        changed = False
        should_log = False
        now = time.monotonic()
        with self._state_lock:
            if ip_str not in self._recent_target_ips:
                self._recent_target_ips.append(ip_str)
                if len(self._recent_target_ips) > 2:
                    self._recent_target_ips = self._recent_target_ips[-2:]
            try:
                packed_set = {socket.inet_aton(ip) for ip in self._recent_target_ips if _TD._is_ipv4(ip)}
                if _TD._is_ipv4(ip_str):
                    packed_set.add(socket.inet_aton(ip_str))
                self._speaker_ip_bytes = packed_set
            except OSError:
                pass
            if ip_str != self.target_ip:
                self.target_ip = ip_str
                changed = True
                last_ts = self._last_ip_log_ts.get(ip_str, 0.0)
                if (now - last_ts) >= 30.0:
                    self._last_ip_log_ts[ip_str] = now
                    should_log = True
        if should_log:
            self._log(f"[l2-dns] {self._ts()} target_ip updated -> {ip_str}")
        if changed and callable(self._on_ip_learned):
            try:
                self._on_ip_learned(ip_str)
            except Exception:
                pass

    def set_target_ip(self, ip_str: str) -> bool:
        """Bind or update speaker IP immediately (e.g. from DHCP_REQUEST) and fire spoof ARP burst."""
        tip = str(ip_str or "").strip()
        if not tip or not _TD._is_ipv4(tip):
            return False
        self._update_target_ip(tip)
        with self._state_lock:
            active = self._started and not self._stop_event.is_set()
        if active:
            self._send_spoof_arp()
            self._schedule_arp_burst(
                (0.08, 0.25, 0.55, 0.95, 1.45, 2.00, 2.60, 3.25, 4.00, 4.80, 5.60, 6.50)
            )
        return True

    def _send_spoof_arp(self) -> bool:
        mac = self.target_mac
        if not mac or len(mac) != 6:
            return False
        if len(self._pc_mac) != 6 or not self.gateway_ip:
            return False
        with self._state_lock:
            ips = list(self._recent_target_ips)
            if self.target_ip and self.target_ip not in ips:
                ips.append(self.target_ip)
            ips = ips[-2:]
        valid_ips = [tip for tip in ips if tip and _TD._is_ipv4(tip)]
        if not valid_ips:
            return False
        ok = False
        for tip in valid_ips:
            req_frame = build_arp_request(
                dst_mac=mac,
                src_mac=self._pc_mac,
                sender_mac=self._pc_mac,
                sender_ip=self.gateway_ip,
                target_ip=tip,
            )
            rep_frame = build_arp_reply(
                dst_mac=mac,
                src_mac=self._pc_mac,
                sender_mac=self._pc_mac,
                sender_ip=self.gateway_ip,
                target_mac=mac,
                target_ip=tip,
            )
            if self._write_frame(req_frame):
                ok = True
            if self._write_frame(rep_frame):
                ok = True
        return ok

    def _send_restore_arp(self) -> None:
        mac = self.target_mac
        if not mac or len(mac) != 6:
            return
        if len(self._gateway_mac) != 6 or not self.gateway_ip:
            return
        with self._state_lock:
            ips = list(self._recent_target_ips)
            if self.target_ip and self.target_ip not in ips:
                ips.append(self.target_ip)
        valid_ips = [tip for tip in ips if tip and _TD._is_ipv4(tip)]
        if not valid_ips:
            return
        eth_src = self._pc_mac if self._backend == "windows" else self._gateway_mac
        frames = [
            build_arp_reply(
                dst_mac=mac,
                src_mac=eth_src,
                sender_mac=self._gateway_mac,
                sender_ip=self.gateway_ip,
                target_mac=mac,
                target_ip=tip,
            )
            for tip in valid_ips
        ]
        for i in range(3):
            for frame in frames:
                self._write_frame(frame)
            if i < 2:
                time.sleep(0.03)

    def _schedule_arp_burst(
        self, delays: tuple[float, ...] = (0.05, 0.25, 0.60, 1.08, 1.30, 1.65)
    ) -> None:
        now = time.monotonic()
        with self._burst_lock:
            merged = sorted(self._burst_times + [now + d for d in delays])
            self._burst_times = merged[-24:]

    def _reply_dns_worker(
        self,
        query: bytes,
        src_mac: bytes,
        src_ip: str,
        dst_ip: str,
        src_port: int,
    ) -> None:
        try:
            resp = self._dns_handler(query, src_ip, dst_ip)
            if not resp:
                return
            frame = build_l2_udp_reply(
                dst_mac=src_mac,
                src_mac=self._pc_mac,
                src_ip=dst_ip,
                dst_ip=src_ip,
                src_port=53,
                dst_port=src_port,
                payload=resp,
                ip_id=self._next_ip_id(),
            )
            self._write_frame(frame)
        except Exception as exc:
            self._log(f"[!] [l2-dns] DNS reply error ({src_ip} -> {dst_ip}:53): {exc}")

    def _handle_frame(self, frame: bytes) -> None:
        if len(frame) < 14:
            return
        tmac = self.target_mac
        if not tmac:
            return
        dst_mac = frame[0:6]
        src_mac = frame[6:12]
        ethertype = struct.unpack("!H", frame[12:14])[0]

        if ethertype == ETHERTYPE_ARP:
            if src_mac != tmac:
                return
            if len(frame) < 42:
                return
            oper = struct.unpack("!H", frame[20:22])[0]
            spa = frame[28:32]
            tpa = frame[38:42]
            if spa != _ZERO_IP_BYTES:
                self._update_target_ip(socket.inet_ntoa(spa))
            elif oper == 1 and tpa != _ZERO_IP_BYTES and tpa != self._gateway_ip_bytes:
                probe_ip = socket.inet_ntoa(tpa)
                self._update_target_ip(probe_ip)
                self._send_spoof_arp()
                self._schedule_arp_burst((0.05, 0.15, 0.40, 0.80))
            if oper == 1 and tpa == self._gateway_ip_bytes:
                self._send_spoof_arp()
                self._schedule_arp_burst()
            return

        if ethertype != ETHERTYPE_IPV4 or dst_mac != self._pc_mac:
            return
        from_target_mac = src_mac == tmac
        from_gw_mac = (
            self._backend == "windows"
            and len(self._gateway_mac) == 6
            and src_mac == self._gateway_mac
        )
        if not from_target_mac and not from_gw_mac:
            return
        if len(frame) < 34:
            return
        ver_ihl = frame[14]
        if (ver_ihl >> 4) != 4:
            return
        ihl = (ver_ihl & 0x0F) * 4
        if ihl < 20 or len(frame) < 14 + ihl:
            return
        total_len = struct.unpack("!H", frame[16:18])[0]
        if total_len < ihl or len(frame) < 14 + total_len:
            total_len = len(frame) - 14
        proto = frame[23]
        src_ip_b = frame[26:30]
        dst_ip_b = frame[30:34]
        if from_gw_mac and src_ip_b not in self._speaker_ip_bytes:
            return
        if from_target_mac and src_ip_b != _ZERO_IP_BYTES:
            self._update_target_ip(socket.inet_ntoa(src_ip_b))
        # Traffic addressed to our own IP is handled normally by the OS network stack
        if dst_ip_b == self._pc_ip_bytes:
            return

        if proto == 17 and len(frame) >= 14 + ihl + 8:
            udp_off = 14 + ihl
            src_port, dst_port, udp_len = struct.unpack("!HHH", frame[udp_off : udp_off + 6])
            if dst_port == 53 and udp_len >= 8:
                dns_end = min(len(frame), udp_off + udp_len)
                dns_query = frame[udp_off + 8 : dns_end]
                if dns_query:
                    src_ip = socket.inet_ntoa(src_ip_b)
                    dst_ip = socket.inet_ntoa(dst_ip_b)
                    with self._state_lock:
                        self._intercept_count += 1
                        cnt = self._intercept_count
                    if cnt == 1:
                        self._log(
                            f"[l2-dns] {self._ts()} intercepted UDP:53 {src_ip} -> {dst_ip}:53 (total={cnt})"
                        )
                    pool = self._dns_pool
                    if pool is not None:
                        pool.submit(self._reply_dns_worker, dns_query, tmac, src_ip, dst_ip, src_port)
                    else:
                        self._reply_dns_worker(dns_query, tmac, src_ip, dst_ip, src_port)
                    return
            if dst_port == 123 and udp_len >= 56:
                ntp_end = min(len(frame), udp_off + udp_len)
                ntp_req = frame[udp_off + 8 : ntp_end]
                ntp_resp = build_ntp_reply(ntp_req)
                if ntp_resp:
                    src_ip = socket.inet_ntoa(src_ip_b)
                    dst_ip = socket.inet_ntoa(dst_ip_b)
                    ntp_frame = build_l2_udp_reply(
                        dst_mac=tmac,
                        src_mac=self._pc_mac,
                        src_ip=dst_ip,
                        dst_ip=src_ip,
                        src_port=123,
                        dst_port=src_port,
                        payload=ntp_resp,
                        ip_id=self._next_ip_id(),
                    )
                    if self._write_frame(ntp_frame) and not self._logged_ntp_reply:
                        self._logged_ntp_reply = True
                        self._log(
                            f"[l2-dns] {self._ts()} served local NTP time to {src_ip} (for {dst_ip}:123)"
                        )
                    return

        # Block direct speaker TCP:80/443 to real quasar/scbh IPs so cached DNS cannot bypass eQuasar
        if (
            proto == 6
            and dst_ip_b in self._blocked_quasar_ip_bytes
            and len(frame) >= 14 + ihl + 20
        ):
            tcp_off = 14 + ihl
            tcp_sp, tcp_dp, tcp_seq, tcp_ack, _data_off, tcp_fl = struct.unpack_from(
                "!HHIIBB", frame, tcp_off
            )
            if tcp_dp in (80, 443):
                if (tcp_fl & 0x04) == 0:
                    if tcp_fl & 0x02:
                        rst_frame = build_l2_tcp_rst(
                            dst_mac=tmac,
                            src_mac=self._pc_mac,
                            src_ip_b=dst_ip_b,
                            dst_ip_b=src_ip_b,
                            src_port=tcp_dp,
                            dst_port=tcp_sp,
                            seq=0,
                            ack=(tcp_seq + 1) & 0xFFFFFFFF,
                            ack_flag=True,
                            ip_id=self._next_ip_id(),
                        )
                    else:
                        rst_frame = build_l2_tcp_rst(
                            dst_mac=tmac,
                            src_mac=self._pc_mac,
                            src_ip_b=dst_ip_b,
                            dst_ip_b=src_ip_b,
                            src_port=tcp_dp,
                            dst_port=tcp_sp,
                            seq=tcp_ack,
                            ack=0,
                            ack_flag=False,
                            ip_id=self._next_ip_id(),
                        )
                    self._write_frame(rst_frame)
                now = time.monotonic()
                if (now - self._last_quasar_rst_log_ts) >= 10.0:
                    self._last_quasar_rst_log_ts = now
                    self._log(
                        f"[l2-dns] {self._ts()} blocked direct speaker TCP to real quasar "
                        f"{socket.inet_ntoa(dst_ip_b)}:{tcp_dp} (sent RST -> forcing eQuasar)"
                    )
                return

        # Windows single-speaker Mini-NAT when active; otherwise asymmetric L2 forward (macOS/Linux)
        if self._backend == "windows" and self._win_nat is not None:
            self._win_nat.forward_outbound(frame[14 : 14 + total_len])
            return
        if len(self._gateway_mac) == 6 and dst_mac != _BROADCAST_MAC:
            fwd = self._gateway_mac + self._pc_mac + frame[12 : 14 + total_len]
            self._write_frame(fwd)

    def _read_loop_darwin(self) -> None:
        while not self._stop_event.is_set():
            fd = self._bpf_fd
            if fd < 0:
                break
            try:
                ready, _, _ = select.select([fd], [], [], 0.2)
            except (OSError, ValueError):
                if self._stop_event.is_set():
                    break
                continue
            if not ready:
                continue
            try:
                buf = os.read(fd, self._buflen)
            except OSError as exc:
                if exc.errno in (errno.EAGAIN, errno.EINTR):
                    continue
                if self._stop_event.is_set() or exc.errno == errno.EBADF:
                    break
                continue
            if not buf:
                continue
            for frame in parse_bpf_packets(buf):
                try:
                    self._handle_frame(frame)
                except Exception as exc:
                    self._log(f"[!] [l2-dns] frame error: {exc}")

    def _read_loop_linux(self) -> None:
        while not self._stop_event.is_set():
            sock = self._linux_sock
            if sock is None:
                break
            try:
                ready, _, _ = select.select([sock], [], [], 0.2)
            except (OSError, ValueError):
                if self._stop_event.is_set():
                    break
                continue
            if not ready:
                continue
            try:
                frame, addr = sock.recvfrom(65535)
            except OSError as exc:
                if exc.errno in (errno.EAGAIN, errno.EINTR):
                    continue
                if self._stop_event.is_set() or exc.errno == errno.EBADF:
                    break
                continue
            if not frame:
                continue
            # Skip outgoing frames echoed by AF_PACKET (equivalent to Darwin BIOCSSEESENT=0)
            if isinstance(addr, tuple) and len(addr) >= 3 and addr[2] == PACKET_OUTGOING:
                continue
            try:
                self._handle_frame(frame)
            except Exception as exc:
                self._log(f"[!] [l2-dns] frame error: {exc}")

    def _read_loop_windows(self) -> None:
        hdr_ptr = ctypes.POINTER(_WinPcapPkthdr)()
        data_ptr = ctypes.POINTER(ctypes.c_ubyte)()
        while not self._stop_event.is_set():
            wpcap = self._wpcap
            handle = self._pcap_handle
            if wpcap is None or not handle:
                break
            try:
                rc = wpcap.pcap_next_ex(handle, ctypes.byref(hdr_ptr), ctypes.byref(data_ptr))
            except Exception as exc:
                if self._stop_event.is_set():
                    break
                self._log(f"[!] [l2-dns] pcap_next_ex error: {exc}")
                break
            if rc == 0:
                continue
            if rc < 0:
                if not self._stop_event.is_set():
                    detail = ""
                    geterr = getattr(wpcap, "pcap_geterr", None)
                    if geterr is not None:
                        try:
                            raw_err = geterr(handle)
                            if raw_err:
                                detail = raw_err.decode("utf-8", "replace").strip()
                        except Exception:
                            detail = ""
                    self._log(
                        f"[!] [l2-dns] pcap_next_ex returned {rc}"
                        + (f": {detail}" if detail else "")
                    )
                break
            if not hdr_ptr or not data_ptr:
                continue
            caplen = int(hdr_ptr.contents.caplen)
            if caplen <= 0:
                continue
            frame = ctypes.string_at(data_ptr, caplen)
            try:
                self._handle_frame(frame)
            except Exception as exc:
                self._log(f"[!] [l2-dns] frame error: {exc}")

    def _read_loop(self) -> None:
        try:
            if self._backend == "darwin":
                self._read_loop_darwin()
            elif self._backend == "linux":
                self._read_loop_linux()
            elif self._backend == "windows":
                self._read_loop_windows()
        finally:
            if not self._stop_event.is_set():
                self._log(f"[!] [l2-dns] read loop exited unexpectedly ({self._backend}) — stopping ARP & restoring speaker")
                self._stop_event.set()
                nat = self._win_nat
                self._win_nat = None
                if nat is not None:
                    try:
                        nat.stop()
                    except Exception:
                        pass
                try:
                    self._send_restore_arp()
                except Exception:
                    pass

    def _arp_loop(self) -> None:
        next_send = time.monotonic() + self.arp_interval
        while not self._stop_event.wait(0.05):
            now = time.monotonic()
            due_burst = False
            with self._burst_lock:
                if self._burst_times and self._burst_times[0] <= now:
                    due_burst = True
                    self._burst_times = [t for t in self._burst_times if t > now]
            if due_burst:
                self._send_spoof_arp()
            if now >= next_send:
                self._send_spoof_arp()
                next_send = now + self.arp_interval

    def set_target_mac(self, mac: bytes | str) -> bool:
        """Bind or update target speaker MAC dynamically, installing OS packet filter."""
        try:
            mac_b = bytes(mac) if isinstance(mac, (bytes, bytearray)) else _TD.parse_mac(str(mac))
        except ValueError:
            return False
        if len(mac_b) != 6:
            return False
        with self._state_lock:
            changed = self.target_mac != mac_b
            self.target_mac = mac_b
            backend = self._backend
            fd = self._bpf_fd
            sock = self._linux_sock
            wpcap = self._wpcap
            handle = self._pcap_handle
            started = self._started and not self._stop_event.is_set()

        if changed:
            if backend == "darwin" and fd >= 0:
                try:
                    _install_bpf_filter(fd, build_bpf_src_mac_filter(mac_b))
                except OSError as exc:
                    self._log(f"[!] [l2-dns] BIOCSETF failed: {exc}")
                    return False
            elif backend == "linux" and sock is not None:
                try:
                    _install_linux_bpf_filter(sock, build_bpf_src_mac_filter(mac_b))
                except OSError as exc:
                    self._log(f"[!] [l2-dns] SO_ATTACH_FILTER failed (fallback to userspace filter): {exc}")
            elif backend == "windows" and wpcap is not None and handle:
                if not _install_windows_pcap_filter(
                    wpcap,
                    handle,
                    mac_b,
                    pc_mac=self._pc_mac,
                    gw_mac=self._gateway_mac,
                ):
                    self._log("[!] [l2-dns] Npcap filter update failed (fallback to userspace filter)")
            if started:
                self._log(f"[l2-dns] {self._ts()} target MAC bound -> {_TD.format_mac(mac_b)}")

        if started:
            self._send_spoof_arp()
            self._schedule_arp_burst()
        return True

    def start(self) -> bool:
        if sys.platform == "darwin":
            backend = "darwin"
        elif sys.platform.startswith("linux"):
            backend = "linux"
        elif _is_windows():
            backend = "windows"
        else:
            return False

        with self._state_lock:
            if self._started:
                return True

        if not _TD._is_ipv4(self.local_ip) or not _TD._is_ipv4(self.gateway_ip):
            self._log("[!] [l2-dns] некорректный local_ip/gateway_ip")
            return False
        if not _TD._same_slash24(self.local_ip, self.gateway_ip) or self.gateway_ip == self.local_ip:
            fallback_gw = self.local_ip.rsplit(".", 1)[0] + ".1"
            self._log(
                f"[!] [l2-dns] шлюз {self.gateway_ip} не в подсети local_ip {self.local_ip} -> использую {fallback_gw}"
            )
            self.gateway_ip = fallback_gw

        wpcap = None
        if backend == "windows":
            wpcap = _load_wpcap()
            if wpcap is None:
                self._log(
                    "[l2-dns] Npcap не установлен — работаю через DHCP/RDNSS "
                    "(для автоперехвата старых прошивок установи Npcap или используй «Через Wi-Fi компьютера»)"
                )
                return False

        iface, pc_mac, npf_dev = _find_lan_iface_and_mac(self.local_ip)
        if not iface or len(pc_mac) != 6 or (backend == "darwin" and pc_mac == _DARWIN_REDACTED_MAC):
            self._log(f"[!] [l2-dns] не найден реальный MAC LAN-интерфейса (нужен для {backend} L2)")
            return False
        if backend == "windows" and not npf_dev:
            self._log("[!] [l2-dns] не найден NPF-идентификатор сетевого адаптера Windows")
            return False

        gw_mac = _TD.resolve_mac_from_arp(self.gateway_ip, ping_first=True)
        if not gw_mac or len(gw_mac) != 6:
            self._log(f"[!] [l2-dns] не найден MAC шлюза {self.gateway_ip}")
            return False

        if self.target_mac is None and self.target_ip:
            self.target_mac = _TD.resolve_mac_from_arp(self.target_ip, ping_first=True)
        if self.target_mac is None:
            found = _TD.find_yandex_neighbor_in_arp()
            if found:
                self.target_mac = found[1]

        fd = -1
        buflen = 32768
        linux_sock: socket.socket | None = None
        pcap_handle = None

        if backend == "darwin":
            try:
                fd, buflen = _open_bpf_device(iface)
            except OSError as exc:
                self._log(f"[!] [l2-dns] {exc}")
                return False
            if self.target_mac is not None:
                try:
                    _install_bpf_filter(fd, build_bpf_src_mac_filter(self.target_mac))
                except OSError as exc:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                    self._log(f"[!] [l2-dns] BIOCSETF: {exc}")
                    return False
        elif backend == "linux":
            try:
                linux_sock = _open_linux_packet_socket(iface)
            except OSError as exc:
                self._log(f"[!] [l2-dns] AF_PACKET ({iface}): {exc}")
                return False
            if self.target_mac is not None:
                try:
                    _install_linux_bpf_filter(linux_sock, build_bpf_src_mac_filter(self.target_mac))
                except OSError as exc:
                    self._log(f"[!] [l2-dns] SO_ATTACH_FILTER: {exc} (работаю с фильтром в Python)")
        elif backend == "windows":
            try:
                pcap_handle = _open_windows_pcap(wpcap, npf_dev, log_fn=self._log)
            except OSError as exc:
                self._log(f"[!] [l2-dns] Npcap: {exc}")
                return False
            if self.target_mac is not None:
                if not _install_windows_pcap_filter(
                    wpcap,
                    pcap_handle,
                    self.target_mac,
                    pc_mac=pc_mac,
                    gw_mac=gw_mac,
                ):
                    self._log("[!] [l2-dns] Npcap BPF filter недоступен (работаю с фильтром в Python)")

        blocked_quasar_ips = _resolve_quasar_public_ipv4_bytes(self.local_ip)

        with self._state_lock:
            self._backend = backend
            self._iface = iface
            self._pc_mac = pc_mac
            self._gateway_mac = gw_mac
            self._pc_ip_bytes = socket.inet_aton(self.local_ip)
            self._gateway_ip_bytes = socket.inet_aton(self.gateway_ip)
            self._blocked_quasar_ip_bytes = blocked_quasar_ips
            self._bpf_fd = fd
            self._linux_sock = linux_sock
            self._wpcap = wpcap
            self._pcap_handle = pcap_handle
            self._win_nat = None
            self._buflen = buflen
            self._stop_event.clear()
            self._stopped = False
            self._started = True

        if backend == "windows":
            win_nat = _WindowsSpeakerNat(
                pc_ip_bytes=socket.inet_aton(self.local_ip),
                pc_mac=pc_mac,
                gw_mac=gw_mac,
                get_target_mac_fn=lambda: self.target_mac,
                write_frame_fn=self._write_frame,
                log_fn=self._log,
            )
            if win_nat.start():
                with self._state_lock:
                    self._win_nat = win_nat

        with self._state_lock:
            self._dns_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="l2-dns-fwd")
            self._read_thread = threading.Thread(target=self._read_loop, daemon=True, name="zhora-l2-dns-rx")
            self._arp_thread = threading.Thread(target=self._arp_loop, daemon=True, name="zhora-l2-dns-arp")
            self._read_thread.start()
            self._arp_thread.start()

        if self.target_mac is not None and self.target_ip:
            self._send_spoof_arp()
            mac_label = _TD.format_mac(self.target_mac)
        else:
            mac_label = "ожидаю MAC"
        self._log(
            f"[l2-dns] активен для {mac_label} ({self.target_ip or '-'}) на {iface} "
            f"[{backend}] (шлюз {self.gateway_ip} [{_TD.format_mac(gw_mac)}] -> {_TD.format_mac(pc_mac)})"
        )
        return True

    def stop(self, restore_arp: bool = True) -> None:
        with self._state_lock:
            if self._stopped or not self._started:
                return
            self._stopped = True
            self._stop_event.set()
            r_thr = self._read_thread
            a_thr = self._arp_thread
            pool = self._dns_pool
            win_nat = self._win_nat
            self._read_thread = None
            self._arp_thread = None
            self._dns_pool = None
            self._win_nat = None

        if win_nat is not None:
            try:
                win_nat.stop()
            except Exception:
                pass
        if r_thr is not None:
            r_thr.join(timeout=1.5)
        if a_thr is not None:
            a_thr.join(timeout=1.5)

        if restore_arp:
            self._send_restore_arp()

        with self._write_lock:
            fd = self._bpf_fd
            self._bpf_fd = -1
            sock = self._linux_sock
            self._linux_sock = None
            wpcap = self._wpcap
            handle = self._pcap_handle
            self._pcap_handle = None
            self._wpcap = None
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        if wpcap is not None and handle:
            try:
                wpcap.pcap_close(handle)
            except Exception:
                pass
        if pool is not None:
            try:
                pool.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass
        if restore_arp:
            self._log("[l2-dns] остановлен (ARP колонки восстановлен)")
        else:
            self._log("[l2-dns] остановлен (superseded — ARP/ресурсы сохранены)")
