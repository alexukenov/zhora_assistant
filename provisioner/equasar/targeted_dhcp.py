#!/usr/bin/env python3
"""Pure-userspace targeted DHCP responder (UDP :67) for a single Yandex Station.

100% safe across macOS, Windows, and Linux: uses only standard UDP sockets —
no pf, no iptables, no sysctl, no BPF, no ARP spoofing, no raw sockets.
Responds strictly to the selected speaker's MAC address (or requested_ip if
MAC is not yet cached) with a short 2-minute lease pointing DNS to this PC.
"""
from __future__ import annotations

import os
import re
import socket
import struct
import subprocess
import sys
import threading
import time as _time
from datetime import datetime

_MAGIC_COOKIE = b"\x63\x82\x53\x63"
_IPV4_RE = re.compile(r"^\d{1,3}(?:\.\d{1,3}){3}$")
_MAC_RE = re.compile(r"\b([0-9a-fA-F]{1,2}(?:[:-][0-9a-fA-F]{1,2}){5})\b")

# Platform socket constants
_DARWIN_IP_BOUND_IF = 25
_LINUX_SO_BINDTODEVICE = 25

DHCP_DISCOVER = 1
DHCP_OFFER = 2
DHCP_REQUEST = 3
DHCP_ACK = 5


def parse_mac(text: str) -> bytes:
    """Parse standard, hyphenated, or macOS short-octet MAC address into 6 bytes."""
    m = _MAC_RE.search(str(text or ""))
    if not m:
        raise ValueError(f"Invalid MAC address: {text!r}")
    parts = re.split(r"[:-]", m.group(1))
    if len(parts) != 6:
        raise ValueError(f"Invalid MAC address: {text!r}")
    vals = [int(p, 16) for p in parts]
    if any(v < 0 or v > 255 for v in vals):
        raise ValueError(f"Invalid MAC octet in: {text!r}")
    return bytes(vals)


def format_mac(mac: bytes) -> str:
    return ":".join(f"{b:02x}" for b in mac[:6])


def _is_ipv4(ip: str) -> bool:
    s = str(ip or "").strip()
    if not _IPV4_RE.match(s):
        return False
    try:
        socket.inet_aton(s)
        return not s.startswith(("127.", "0."))
    except OSError:
        return False


def _same_slash24(ip_a: str, ip_b: str) -> bool:
    if not (_is_ipv4(ip_a) and _is_ipv4(ip_b)):
        return False
    return ip_a.strip().rsplit(".", 1)[0] == ip_b.strip().rsplit(".", 1)[0]


def parse_dhcp_packet(data: bytes) -> dict | None:
    """Parse a DHCPv4 client request packet (BOOTREQUEST). Returns None if invalid."""
    if not data or len(data) < 240:
        return None
    op, htype, hlen, _hops = struct.unpack("!BBBB", data[0:4])
    if op != 1 or htype != 1 or hlen != 6:
        return None
    if data[236:240] != _MAGIC_COOKIE:
        return None

    xid = struct.unpack("!I", data[4:8])[0]
    flags = struct.unpack("!H", data[10:12])[0]
    ciaddr = socket.inet_ntoa(data[12:16])
    chaddr = bytes(data[28:34])

    msg_type = 0
    requested_ip = ""
    server_id = ""
    hostname = ""

    i = 240
    n = len(data)
    while i < n:
        opt = data[i]
        if opt == 0:  # pad
            i += 1
            continue
        if opt == 255:  # end
            break
        if i + 1 >= n:
            break
        length = data[i + 1]
        val_start = i + 2
        val_end = val_start + length
        if val_end > n:
            break
        val = data[val_start:val_end]
        if opt == 53 and length == 1:
            msg_type = val[0]
        elif opt == 50 and length == 4:
            requested_ip = socket.inet_ntoa(val)
        elif opt == 54 and length == 4:
            server_id = socket.inet_ntoa(val)
        elif opt == 12 and length > 0:
            hostname = val.decode("utf-8", errors="ignore").strip()
        i = val_end

    if not msg_type:
        return None

    return {
        "xid": xid,
        "flags": flags,
        "ciaddr": ciaddr,
        "chaddr": chaddr,
        "msg_type": msg_type,
        "requested_ip": requested_ip,
        "server_id": server_id,
        "hostname": hostname,
    }


def _calc_broadcast(ip: str, subnet_mask: str) -> str:
    try:
        ip_i = struct.unpack("!I", socket.inet_aton(ip))[0]
        mask_i = struct.unpack("!I", socket.inet_aton(subnet_mask))[0]
        bcast_i = (ip_i & mask_i) | (~mask_i & 0xFFFFFFFF)
        return socket.inet_ntoa(struct.pack("!I", bcast_i))
    except OSError:
        return ""


def build_dhcp_reply(
    req: dict,
    reply_type: int,
    offer_ip: str,
    server_ip: str,
    gateway_ip: str,
    dns_ip: str,
    subnet_mask: str = "255.255.255.0",
    lease_seconds: int = 120,
) -> bytes:
    """Build an RFC 2131 DHCPOFFER or DHCPACK packet."""
    chaddr = req["chaddr"]
    if len(chaddr) != 6:
        raise ValueError("chaddr must be 6 bytes")

    lease = max(60, int(lease_seconds))
    t1 = max(30, lease // 2)
    t2 = max(t1 + 10, int(lease * 7 // 8))
    flags = (int(req.get("flags") or 0) | 0x8000) & 0xFFFF

    header = bytearray(236)
    struct.pack_into(
        "!BBBBIHH",
        header,
        0,
        2,  # op: BOOTREPLY
        1,  # htype: Ethernet
        6,  # hlen
        0,  # hops
        int(req["xid"]) & 0xFFFFFFFF,
        0,  # secs
        flags,
    )
    ciaddr_req = str(req.get("ciaddr") or "").strip()
    if reply_type == DHCP_ACK and _is_ipv4(ciaddr_req):
        header[12:16] = socket.inet_aton(ciaddr_req)
    header[16:20] = socket.inet_aton(offer_ip)  # yiaddr
    header[20:24] = socket.inet_aton(server_ip)  # siaddr
    header[28:34] = chaddr

    opts = bytearray(_MAGIC_COOKIE)
    opts.extend(bytes([53, 1, int(reply_type) & 0xFF]))  # DHCP message type
    opts.extend(bytes([54, 4]) + socket.inet_aton(server_ip))  # Server identifier
    opts.extend(bytes([51, 4]) + struct.pack("!I", lease))  # Lease time
    opts.extend(bytes([58, 4]) + struct.pack("!I", t1))  # T1 Renewal time
    opts.extend(bytes([59, 4]) + struct.pack("!I", t2))  # T2 Rebinding time
    opts.extend(bytes([1, 4]) + socket.inet_aton(subnet_mask))  # Subnet mask
    bcast = _calc_broadcast(offer_ip, subnet_mask)
    if bcast:
        opts.extend(bytes([28, 4]) + socket.inet_aton(bcast))  # Broadcast address
    if _is_ipv4(gateway_ip):
        opts.extend(bytes([3, 4]) + socket.inet_aton(gateway_ip))  # Router
    if _is_ipv4(dns_ip):
        opts.extend(bytes([6, 4]) + socket.inet_aton(dns_ip))  # DNS server
    opts.append(255)  # End

    pkt = bytes(header) + bytes(opts)
    if len(pkt) < 300:
        pkt += b"\x00" * (300 - len(pkt))
    return pkt


def _run_cmd(cmd: list[str], timeout: float = 3.0) -> tuple[int, str]:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        return proc.returncode, proc.stdout or ""
    except Exception:
        return 1, ""


def resolve_mac_from_arp(ip: str, ping_first: bool = False) -> bytes | None:
    """Read an IPv4 neighbor's MAC address from the OS ARP cache (non-privileged)."""
    target = str(ip or "").strip()
    if not _is_ipv4(target):
        return None

    def _lookup() -> bytes | None:
        if sys.platform == "darwin":
            rc, out = _run_cmd(["arp", "-n", target])
            if rc == 0 and "incomplete" not in out.lower() and "no entry" not in out.lower():
                m = _MAC_RE.search(out)
                if m:
                    try:
                        return parse_mac(m.group(1))
                    except ValueError:
                        return None
        elif sys.platform.startswith("linux"):
            rc, out = _run_cmd(["ip", "neigh", "show", target])
            if rc == 0 and "FAILED" not in out and "INCOMPLETE" not in out:
                m = _MAC_RE.search(out)
                if m:
                    try:
                        return parse_mac(m.group(1))
                    except ValueError:
                        return None
        elif os.name == "nt":
            rc, out = _run_cmd(["arp", "-a", target])
            if rc == 0:
                for line in out.splitlines():
                    if target in line:
                        m = _MAC_RE.search(line)
                        if m:
                            try:
                                return parse_mac(m.group(1))
                            except ValueError:
                                return None
        return None

    if not ping_first:
        mac = _lookup()
        if mac:
            return mac

    if sys.platform == "darwin":
        _run_cmd(["ping", "-c", "1", "-W", "500", target], timeout=2.0)
    elif sys.platform.startswith("linux"):
        _run_cmd(["ping", "-c", "1", "-W", "1", target], timeout=2.0)
    elif os.name == "nt":
        _run_cmd(["ping", "-n", "1", "-w", "500", target], timeout=2.0)
    mac = _lookup()
    if mac:
        return mac

    # Fallback: brief TCP probes populate kernel ARP cache even when ICMP is dropped
    for probe_port in (1961, 5555, 2222):
        try:
            with socket.create_connection((target, probe_port), timeout=0.4):
                pass
            break
        except OSError:
            continue
    return _lookup()


YANDEX_MAC_OUIS: tuple[bytes, ...] = (
    b"\x3c\x0b\x4f",
    b"\xb8\x87\x6e",
    b"\xac\xba\xc0",
)


def is_yandex_mac(mac: bytes | str) -> bool:
    """Return True if MAC belongs to a known Yandex Station OUI prefix."""
    if not mac:
        return False
    try:
        raw = bytes(mac) if isinstance(mac, (bytes, bytearray)) else parse_mac(str(mac))
    except ValueError:
        return False
    return len(raw) == 6 and raw[:3] in YANDEX_MAC_OUIS


def _read_arp_table_raw() -> str:
    if sys.platform == "darwin":
        rc, out = _run_cmd(["arp", "-an"])
    elif sys.platform.startswith("linux"):
        rc, out = _run_cmd(["ip", "neigh", "show"])
    elif os.name == "nt":
        rc, out = _run_cmd(["arp", "-a"])
    else:
        return ""
    return out if rc == 0 else ""


def find_yandex_neighbor_in_arp() -> tuple[str, bytes] | None:
    """Return the first (ip, mac_bytes) neighbor matching a Yandex Station OUI in OS ARP cache."""
    out = _read_arp_table_raw()
    if not out:
        return None
    for raw in out.splitlines():
        low = raw.lower()
        if "incomplete" in low or "failed" in low:
            continue
        m_mac = _MAC_RE.search(raw)
        if not m_mac:
            continue
        try:
            entry_mac = parse_mac(m_mac.group(1))
        except ValueError:
            continue
        if not is_yandex_mac(entry_mac):
            continue
        m_ip = re.search(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b", raw)
        if m_ip and _is_ipv4(m_ip.group(1)):
            return (m_ip.group(1), entry_mac)
    return None


def resolve_ips_from_arp_by_mac(mac: bytes | str) -> list[str]:
    """Reverse-lookup all unique IPv4 neighbors matching MAC from the OS ARP cache."""
    if not mac:
        return []
    try:
        target_mac = bytes(mac) if isinstance(mac, (bytes, bytearray)) else parse_mac(str(mac))
    except ValueError:
        return []
    if len(target_mac) != 6:
        return []

    out = _read_arp_table_raw()
    if not out:
        return []

    found: list[str] = []
    seen: set[str] = set()
    for raw in out.splitlines():
        low = raw.lower()
        if "incomplete" in low or "failed" in low:
            continue
        m_mac = _MAC_RE.search(raw)
        if not m_mac:
            continue
        try:
            entry_mac = parse_mac(m_mac.group(1))
        except ValueError:
            continue
        if entry_mac != target_mac:
            continue
        m_ip = re.search(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b", raw)
        if m_ip and _is_ipv4(m_ip.group(1)):
            ip = m_ip.group(1)
            if ip not in seen:
                seen.add(ip)
                found.append(ip)
    return found


def resolve_ip_from_arp_by_mac(mac: bytes | str) -> str:
    """Reverse-lookup an IPv4 neighbor matching MAC from the OS ARP cache."""
    ips = resolve_ips_from_arp_by_mac(mac)
    return ips[0] if ips else ""


def find_lan_iface_for_ip(local_ip: str) -> str:
    """Return the LAN interface name owning local_ip (macOS/Linux), or '' on Windows."""
    target = str(local_ip or "").strip()
    if not _is_ipv4(target):
        return ""

    if sys.platform == "darwin":
        rc, out = _run_cmd(["ifconfig"])
        if rc != 0:
            return ""
        cur_iface = ""
        for line in out.splitlines():
            if line and not line[0].isspace() and ":" in line:
                cur_iface = line.split(":", 1)[0].strip()
            elif cur_iface and line.strip().startswith(f"inet {target} "):
                return cur_iface
        return ""

    if sys.platform.startswith("linux"):
        rc, out = _run_cmd(["ip", "-o", "-4", "addr", "show"])
        if rc == 0:
            for line in out.splitlines():
                if f" {target}/" in line:
                    parts = line.split()
                    if len(parts) >= 2:
                        return parts[1]
    return ""


class TargetedDhcpServer:
    """Pure-userspace DHCP responder scoped strictly to one target speaker."""

    def __init__(
        self,
        target_ip: str,
        local_ip: str,
        gateway_ip: str,
        target_mac: str = "",
        lease_seconds: int = 300,
        log_fn=print,
        on_activity_fn=None,
        on_mac_learned_fn=None,
        on_ip_learned_fn=None,
    ):
        self.target_ip = str(target_ip or "").strip()
        self.local_ip = str(local_ip or "").strip()
        self.gateway_ip = str(gateway_ip or "").strip()
        self.lease_seconds = max(60, int(lease_seconds or 300))
        self._log = log_fn
        self._on_activity = on_activity_fn
        self._on_mac_learned = on_mac_learned_fn
        self._on_ip_learned = on_ip_learned_fn

        self.target_mac: bytes | None = None
        if target_mac:
            try:
                self.target_mac = parse_mac(target_mac)
            except ValueError:
                self.target_mac = None

        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._recv_sock: socket.socket | None = None
        self._send_sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._started = False
        self._stopped = False
        self._last_dhcp_ip_update: float = 0.0
        self._hotspot_active_until: float = 0.0

    def _learn_mac(self, mac: bytes, reason: str = "") -> None:
        self.target_mac = mac
        self._log(f"[dhcp] {self._ts()} MAC learned -> {format_mac(mac)}" + (f" ({reason})" if reason else ""))
        if callable(self._on_mac_learned):
            try:
                self._on_mac_learned(mac)
            except Exception:
                pass

    def _matches_target(self, pkt: dict) -> bool:
        if self.target_mac is not None:
            return pkt["chaddr"] == self.target_mac
        req_ip = pkt.get("requested_ip") or ""
        ciaddr = pkt.get("ciaddr") or ""
        if self.target_ip and (req_ip == self.target_ip or ciaddr == self.target_ip):
            self._learn_mac(pkt["chaddr"], f"ip={self.target_ip}")
            return True
        host = (pkt.get("hostname") or "").strip().lower()
        if host and any(tag in host for tag in ("yandex", "quasar", "station")):
            self._learn_mac(pkt["chaddr"], f"hostname={host}")
            return True
        if is_yandex_mac(pkt["chaddr"]):
            self._learn_mac(pkt["chaddr"], "yandex-oui")
            return True
        return False

    def _ts(self) -> str:
        return datetime.now().strftime("%H:%M:%S.%f")[:-3]

    def _handle_packet(self, data: bytes, src_addr: tuple[str, int] | None = None) -> None:
        pkt = parse_dhcp_packet(data)
        if not pkt or not self._matches_target(pkt):
            return

        msg_type = pkt["msg_type"]
        type_names = {1: "DISCOVER", 3: "REQUEST", 4: "DECLINE", 7: "RELEASE", 8: "INFORM"}
        tname = type_names.get(msg_type, f"TYPE{msg_type}")
        src_str = f"{src_addr[0]}:{src_addr[1]}" if src_addr else "-"
        ts = self._ts()
        if sys.platform == "darwin" and msg_type in (DHCP_DISCOVER, DHCP_REQUEST):
            if msg_type == DHCP_DISCOVER:
                reply = build_dhcp_reply(
                    pkt,
                    DHCP_OFFER,
                    offer_ip=self.target_ip,
                    server_ip=self.local_ip,
                    gateway_ip=self.gateway_ip,
                    dns_ip=self.local_ip,
                    lease_seconds=self.lease_seconds,
                )
                sent, errs = self._send_reply(reply, pkt)
                self._log(
                    f"[dhcp] {ts} IN {tname} src={src_str} xid={pkt['xid']:#x} "
                    f"req={pkt.get('requested_ip') or '-'} srv={pkt.get('server_id') or '-'} "
                    f"ciaddr={pkt.get('ciaddr') or '-'}"
                )
                self._log_send_result(ts, f"OFFER -> {self.target_ip} (DNS={self.local_ip})", sent, errs)
                if callable(self._on_activity):
                    try:
                        self._on_activity(tname)
                    except Exception:
                        pass
                return

            req_ip = str(pkt.get("requested_ip") or "").strip()
            ciaddr = str(pkt.get("ciaddr") or "").strip()
            seen_ip = req_ip if _is_ipv4(req_ip) else (ciaddr if _is_ipv4(ciaddr) else "")
            if seen_ip:
                self._last_dhcp_ip_update = _time.monotonic()
            ip_changed = bool(seen_ip and seen_ip != self.target_ip)
            if ip_changed:
                self.target_ip = seen_ip
            sid = pkt.get("server_id") or ""
            is_hotspot_req = sid == "192.168.137.1" or (
                bool(seen_ip) and seen_ip.startswith("192.168.137.")
            )
            if seen_ip and not is_hotspot_req and callable(self._on_ip_learned):
                try:
                    self._on_ip_learned(seen_ip)
                except Exception:
                    pass
            if is_hotspot_req:
                self._log(
                    f"[dhcp] {ts} IN {tname} src={src_str} xid={pkt['xid']:#x} "
                    f"req={pkt.get('requested_ip') or '-'} srv={pkt.get('server_id') or '-'} "
                    f"ciaddr={pkt.get('ciaddr') or '-'}"
                )
                if ip_changed:
                    self._log(f"[dhcp] {ts} target_ip updated -> {seen_ip}")
                self._log(
                    f"[dhcp] {ts} колонка в подсети хот-спота ({seen_ip or sid}) — перехват идёт через WinDivert"
                )
                if callable(self._on_activity):
                    try:
                        self._on_activity(tname)
                    except Exception:
                        pass
                return
            if sid and sid != self.local_ip:
                self._log(
                    f"[dhcp] {ts} IN {tname} src={src_str} xid={pkt['xid']:#x} "
                    f"req={pkt.get('requested_ip') or '-'} srv={pkt.get('server_id') or '-'} "
                    f"ciaddr={pkt.get('ciaddr') or '-'}"
                )
                if ip_changed:
                    self._log(f"[dhcp] {ts} target_ip updated -> {seen_ip}")
                self._log(
                    f"[dhcp] {ts} роутер {sid} ответил быстрее — попробуй перезагрузить колонку ещё раз "
                    "или используй «Через роутер (DNS)»"
                )
                if callable(self._on_activity):
                    try:
                        self._on_activity(tname)
                    except Exception:
                        pass
                return
            reply = build_dhcp_reply(
                pkt,
                DHCP_ACK,
                offer_ip=self.target_ip,
                server_ip=self.local_ip,
                gateway_ip=self.gateway_ip,
                dns_ip=self.local_ip,
                lease_seconds=self.lease_seconds,
            )
            sent, errs = self._send_reply(reply, pkt)
            self._log(
                f"[dhcp] {ts} IN {tname} src={src_str} xid={pkt['xid']:#x} "
                f"req={pkt.get('requested_ip') or '-'} srv={pkt.get('server_id') or '-'} "
                f"ciaddr={pkt.get('ciaddr') or '-'}"
            )
            if ip_changed:
                self._log(f"[dhcp] {ts} target_ip updated -> {seen_ip}")
            self._log_send_result(
                ts,
                f"ACK -> {self.target_ip} (DNS={self.local_ip}, lease={self.lease_seconds}s)",
                sent,
                errs,
            )
            if callable(self._on_activity):
                try:
                    self._on_activity(tname)
                except Exception:
                    pass
            return

        self._log(
            f"[dhcp] {ts} IN {tname} src={src_str} xid={pkt['xid']:#x} "
            f"req={pkt.get('requested_ip') or '-'} srv={pkt.get('server_id') or '-'} "
            f"ciaddr={pkt.get('ciaddr') or '-'}"
        )
        if msg_type in (DHCP_DISCOVER, DHCP_REQUEST) and callable(self._on_activity):
            try:
                self._on_activity(tname)
            except Exception:
                pass
        if msg_type == DHCP_DISCOVER:
            if _time.monotonic() < self._hotspot_active_until or not _same_slash24(self.target_ip, self.local_ip):
                self._log(
                    f"[dhcp] {ts} пропускаю OFFER для {self.target_ip} — колонка работает через хот-спот/другую подсеть"
                )
                return
            reply = build_dhcp_reply(
                pkt,
                DHCP_OFFER,
                offer_ip=self.target_ip,
                server_ip=self.local_ip,
                gateway_ip=self.gateway_ip,
                dns_ip=self.local_ip,
                lease_seconds=self.lease_seconds,
            )
            sent, errs = self._send_reply(reply, pkt)
            self._log_send_result(ts, f"OFFER -> {self.target_ip} (DNS={self.local_ip})", sent, errs)
            return

        if msg_type == DHCP_REQUEST:
            req_ip = str(pkt.get("requested_ip") or "").strip()
            ciaddr = str(pkt.get("ciaddr") or "").strip()
            seen_ip = req_ip if _is_ipv4(req_ip) else (ciaddr if _is_ipv4(ciaddr) else "")
            sid = pkt.get("server_id") or ""
            is_hotspot_req = sid == "192.168.137.1" or (
                bool(seen_ip) and seen_ip.startswith("192.168.137.")
            )
            if is_hotspot_req:
                self._hotspot_active_until = _time.monotonic() + 180.0
                self._log(
                    f"[dhcp] {ts} колонка в подсети хот-спота ({seen_ip or sid}) — перехват идёт через WinDivert"
                )
                return
            if seen_ip:
                self._last_dhcp_ip_update = _time.monotonic()
            if seen_ip and seen_ip != self.target_ip:
                self.target_ip = seen_ip
                self._log(f"[dhcp] {ts} target_ip updated -> {seen_ip}")
            if seen_ip and callable(self._on_ip_learned):
                try:
                    self._on_ip_learned(seen_ip)
                except Exception:
                    pass
            if sid and sid != self.local_ip:
                self._log(
                    f"[dhcp] {ts} роутер {sid} ответил быстрее — попробуй перезагрузить колонку ещё раз "
                    "или используй «Через роутер (DNS)»"
                )
                return
            reply = build_dhcp_reply(
                pkt,
                DHCP_ACK,
                offer_ip=self.target_ip,
                server_ip=self.local_ip,
                gateway_ip=self.gateway_ip,
                dns_ip=self.local_ip,
                lease_seconds=self.lease_seconds,
            )
            sent, errs = self._send_reply(reply, pkt)
            self._log_send_result(
                ts,
                f"ACK -> {self.target_ip} (DNS={self.local_ip}, lease={self.lease_seconds}s)",
                sent,
                errs,
            )

    def _log_send_result(self, ts: str, label: str, sent: list[str], errs: list[str]) -> None:
        via = ",".join(sent) if sent else "none"
        self._log(f"[dhcp] {ts} {label} via={via}")
        if errs:
            if sent:
                self._log(f"[dhcp] {ts} sendto partial: {'; '.join(errs)}")
            else:
                self._log(f"[!] Локальный DHCP: sendto errors: {'; '.join(errs)}")

    def _send_reply(self, payload: bytes, req: dict) -> tuple[list[str], list[str]]:
        sock = self._send_sock
        if sock is None:
            return [], ["socket not ready"]

        targets: list[str] = []
        ciaddr = str(req.get("ciaddr") or "").strip()
        if _is_ipv4(ciaddr):
            targets.append(ciaddr)
        targets.append("255.255.255.255")
        subnet_bcast = _calc_broadcast(self.target_ip, "255.255.255.0")
        if _is_ipv4(subnet_bcast):
            targets.append(subnet_bcast)

        seen: set[str] = set()
        sent: list[str] = []
        errs: list[str] = []
        for dst in targets:
            if dst in seen:
                continue
            seen.add(dst)
            try:
                sock.sendto(payload, (dst, 68))
                sent.append(dst)
            except OSError as exc:
                errs.append(f"{dst}: {exc}")
        return sent, errs

    def _loop(self) -> None:
        import time as _time
        sock = self._recv_sock
        if sock is None:
            return
        sock.settimeout(0.5)
        next_arp_check = _time.monotonic() + 2.0
        while not self._stop_event.is_set():
            try:
                data, addr = sock.recvfrom(2048)
            except socket.timeout:
                now = _time.monotonic()
                if self.target_mac is None and now >= next_arp_check:
                    next_arp_check = now + 2.0
                    try:
                        mac = resolve_mac_from_arp(self.target_ip, ping_first=True) if self.target_ip else None
                        if mac:
                            self._learn_mac(mac, f"arp-ip={self.target_ip}")
                        else:
                            found = find_yandex_neighbor_in_arp()
                            if found:
                                found_ip, found_mac = found
                                if found_ip and found_ip != self.target_ip:
                                    self.target_ip = found_ip
                                    self._log(f"[dhcp] {self._ts()} target_ip updated -> {found_ip}")
                                self._learn_mac(found_mac, "arp-yandex-oui")
                    except Exception:
                        pass
                elif self.target_mac is not None and now >= next_arp_check:
                    next_arp_check = now + 5.0
                    if (now - self._last_dhcp_ip_update) < 15.0:
                        continue
                    try:
                        cur_ip = resolve_ip_from_arp_by_mac(self.target_mac)
                        if cur_ip and cur_ip != self.target_ip:
                            self.target_ip = cur_ip
                            self._log(f"[dhcp] {self._ts()} target_ip updated -> {cur_ip}")
                    except Exception:
                        pass
                continue
            except OSError:
                if self._stop_event.is_set():
                    break
                continue
            try:
                self._handle_packet(data, addr)
            except Exception as exc:
                self._log(f"[!] Локальный DHCP: {exc}")

    def start(self) -> bool:
        with self._lock:
            if self._started:
                return True
            if not _is_ipv4(self.target_ip):
                raise RuntimeError(f"Некорректный IP колонки: {self.target_ip!r}")
            if not _is_ipv4(self.local_ip):
                raise RuntimeError(f"Некорректный IP ПК: {self.local_ip!r}")

            if self.target_mac is None:
                self.target_mac = resolve_mac_from_arp(self.target_ip, ping_first=True)

            recv_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            recv_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if hasattr(socket, "SO_REUSEPORT"):
                try:
                    recv_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
                except OSError:
                    pass
            recv_sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)

            iface = find_lan_iface_for_ip(self.local_ip)
            send_sock = recv_sock
            if sys.platform == "darwin" or sys.platform.startswith("linux"):
                # Bind single socket to LAN interface + :67 so replies always exit with sport=67 -> dport=68
                try:
                    if sys.platform == "darwin" and iface:
                        idx = socket.if_nametoindex(iface)
                        recv_sock.setsockopt(socket.IPPROTO_IP, _DARWIN_IP_BOUND_IF, struct.pack("I", idx))
                    elif sys.platform.startswith("linux") and iface:
                        recv_sock.setsockopt(socket.SOL_SOCKET, _LINUX_SO_BINDTODEVICE, iface.encode("ascii") + b"\x00")
                except OSError as exc:
                    self._log(f"[!] Локальный DHCP bind ({iface or self.local_ip}): {exc}")
                recv_sock.bind(("", 67))
            else:
                # Windows: receive broadcasts on ("", 67) and reply from (local_ip, 67)
                recv_sock.bind(("", 67))
                try:
                    wsock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                    wsock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    wsock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                    wsock.bind((self.local_ip, 67))
                    send_sock = wsock
                except OSError as exc:
                    self._log(f"[!] Локальный DHCP send bind ({self.local_ip}:67): {exc}")
                    send_sock = recv_sock

            self._recv_sock = recv_sock
            self._send_sock = send_sock
            self._stop_event.clear()
            self._stopped = False
            self._started = True
            self._thread = threading.Thread(target=self._loop, daemon=True, name="zhora-targeted-dhcp")
            self._thread.start()

        mac_label = format_mac(self.target_mac) if self.target_mac else "по IP"
        self._log(
            f"[*] Локальный DHCP :67 активен для {self.target_ip} "
            f"(MAC {mac_label}, DNS -> {self.local_ip}, шлюз {self.gateway_ip})"
        )
        return True

    def stop(self) -> None:
        with self._lock:
            if self._stopped or not self._started:
                return
            self._stopped = True
            self._stop_event.set()
            thread = self._thread
            self._thread = None
            recv_sock = self._recv_sock
            send_sock = self._send_sock
            self._recv_sock = None
            self._send_sock = None

        if thread is not None:
            thread.join(timeout=1.5)
        for s in ({recv_sock, send_sock}):
            if s is not None:
                try:
                    s.close()
                except OSError:
                    pass
        self._log("[*] Локальный DHCP :67 остановлен")
