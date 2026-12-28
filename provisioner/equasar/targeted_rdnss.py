#!/usr/bin/env python3
"""Pure-userspace unicast IPv6 RDNSS advertiser (RFC 8106) for a single Yandex Station.

Sends targeted unicast ICMPv6 Router Advertisement packets carrying Option 1
(Source Link-Layer Address), optional Option 3 (ULA Prefix Information, L=1/A=1),
and Option 25 (RDNSS) to the selected speaker's link-local IPv6 address (fe80::...).
Leaves home router, kernel pf/ip.forwarding/BPF/ARP, and other LAN devices untouched.
"""
from __future__ import annotations

import ipaddress
import os
import re
import socket
import struct
import subprocess
import sys
import threading
import time
from datetime import datetime

try:
    from . import targeted_dhcp as _TD
except ImportError:  # pragma: no cover - script-dir import fallback
    import targeted_dhcp as _TD  # type: ignore[no-redef]

ICMPV6_ROUTER_SOLICITATION = 133
ICMPV6_ROUTER_ADVERTISEMENT = 134
ICMPV6_NEIGHBOR_SOLICITATION = 135

ULA_PREFIX = "fd42:7a68:6f72:6100::"
ULA_SERVER_IPS: tuple[str, ...] = tuple(f"fd42:7a68:6f72:6100::{i:x}" for i in range(1, 81))
ULA_SERVER_IP = ULA_SERVER_IPS[0]
ULA_PREFIX_LEN = 64

_DARWIN_REDACTED_MAC = b"\x02\x00\x00\x00\x00\x00"
_DARWIN_IPV6_BOUND_IF = 125

_LINK_LOCAL_RE = re.compile(r"\b(fe80:[0-9a-fA-F:]+)(?:%[A-Za-z0-9_.-]+)?\b")
_MAC_RE = re.compile(r"\b([0-9a-fA-F]{1,2}(?:[:-][0-9a-fA-F]{1,2}){5})\b")


def _normalize_ipv6(addr: str) -> str:
    raw = str(addr or "").strip().split("%", 1)[0]
    if not raw:
        return ""
    try:
        return str(ipaddress.IPv6Address(raw))
    except ipaddress.AddressValueError:
        return ""


def _is_link_local_ipv6(addr: str) -> bool:
    norm = _normalize_ipv6(addr)
    if not norm:
        return False
    return ipaddress.IPv6Address(norm).is_link_local


def mac_to_eui64_link_local(mac: bytes) -> str:
    """Convert a 6-byte Ethernet MAC address into its EUI-64 fe80:: link-local IPv6."""
    if not mac or len(mac) != 6:
        raise ValueError("MAC address must be 6 bytes")
    b = bytearray(mac)
    b[0] ^= 0x02  # flip universal/local bit
    eui64 = bytes(b[0:3]) + b"\xff\xfe" + bytes(b[3:6])
    raw = b"\xfe\x80" + (b"\x00" * 6) + eui64
    return str(ipaddress.IPv6Address(raw))


def _run_cmd(cmd: list[str], timeout: float = 3.0) -> tuple[int, str]:
    try:
        run_cmd = list(cmd)
        kwargs: dict = {"capture_output": True, "text": True, "timeout": timeout, "check": False}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            kwargs["encoding"] = "utf-8"
            kwargs["errors"] = "replace"
            if run_cmd and str(run_cmd[0]).lower().startswith("powershell"):
                for idx in range(len(run_cmd) - 1):
                    if str(run_cmd[idx]).lower() == "-command":
                        run_cmd[idx + 1] = (
                            "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); "
                            + str(run_cmd[idx + 1])
                        )
                        break
        proc = subprocess.run(run_cmd, **kwargs)
        return proc.returncode, proc.stdout or ""
    except Exception:
        return 1, ""


def _icmpv6_checksum(src_ip6: str, dst_ip6: str, payload: bytes) -> int:
    """Compute RFC 4443 ICMPv6 checksum over IPv6 pseudo-header + payload."""
    body = bytearray(payload)
    if len(body) >= 4:
        body[2] = 0
        body[3] = 0
    pseudo = (
        socket.inet_pton(socket.AF_INET6, src_ip6)
        + socket.inet_pton(socket.AF_INET6, dst_ip6)
        + struct.pack("!II", len(body), 58)
    )
    buf = pseudo + bytes(body)
    if len(buf) % 2:
        buf += b"\x00"
    total = 0
    for i in range(0, len(buf), 2):
        total += (buf[i] << 8) | buf[i + 1]
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return (~total) & 0xFFFF


def _build_icmpv6_echo_request(seq: int = 1) -> bytes:
    """Build an 8-byte RFC 4443 ICMPv6 Echo Request (used for Windows neighbor discovery)."""
    return struct.pack("!BBHHH", 128, 0, 0, os.getpid() & 0xFFFF, seq & 0xFFFF)


def add_ula_aliases(
    iface: str,
    ula_ips: tuple[str, ...] | list[str] = ULA_SERVER_IPS,
    prefix_len: int = ULA_PREFIX_LEN,
) -> list[str]:
    """Add temporary ULA IPv6 aliases on iface so our PC fills resolv.conf/unbound slots."""
    if not iface:
        return []
    if os.name == "nt":
        escaped_alias = str(iface).replace("'", "''")
        norm_ips = [n for n in (_normalize_ipv6(r) for r in ula_ips) if n]
        if not norm_ips:
            return []
        ps_ips = ", ".join(f"'{ip}'" for ip in norm_ips)
        ps = (
            f"$alias = '{escaped_alias}'; "
            f"$ips = @({ps_ips}); "
            f"foreach ($ip in $ips) {{ "
            f"  try {{ New-NetIPAddress -InterfaceAlias $alias -IPAddress $ip -PrefixLength {int(prefix_len)} "
            f"    -PolicyStore ActiveStore -SkipAsSource $true -ErrorAction Stop | Out-Null }} catch {{}} "
            f"}}; "
            f"$deadline = (Get-Date).AddSeconds(2.5); "
            f"do {{ "
            f"  $rows = @(Get-NetIPAddress -InterfaceAlias $alias -AddressFamily IPv6 -ErrorAction SilentlyContinue | "
            f"    Where-Object {{ $_.IPAddress -like 'fd42:7a68:6f72:6100::*' }}); "
            f"  if ($rows.Count -gt 0 -and -not ($rows | Where-Object {{ $_.AddressState -eq 'Tentative' }})) {{ break }}; "
            f"  Start-Sleep -Milliseconds 200; "
            f"}} while ((Get-Date) -lt $deadline); "
            f"Get-NetIPAddress -InterfaceAlias $alias -AddressFamily IPv6 -ErrorAction SilentlyContinue | "
            f"  Where-Object {{ $_.IPAddress -like 'fd42:7a68:6f72:6100::*' -and $_.AddressState -ne 'Tentative' }} | "
            f"  Select-Object -ExpandProperty IPAddress"
        )
        rc, out = _run_cmd(["powershell", "-NoProfile", "-Command", ps], timeout=20.0)
        if rc != 0 and not out.strip():
            return []
        present = {n for ln in out.splitlines() if (n := _normalize_ipv6(ln))}
        return [ip for ip in norm_ips if ip in present]
    added: list[str] = []
    for raw_ip in ula_ips:
        norm = _normalize_ipv6(raw_ip)
        if not norm:
            continue
        if sys.platform == "darwin":
            pfx = int(prefix_len) if not added else 128
            rc, _ = _run_cmd(["ifconfig", iface, "inet6", norm, "prefixlen", str(pfx), "alias"])
            if rc == 0:
                added.append(norm)
        elif sys.platform.startswith("linux"):
            rc, _ = _run_cmd(["ip", "-6", "addr", "replace", f"{norm}/{int(prefix_len)}", "dev", iface, "nodad"])
            if rc != 0:
                rc, _ = _run_cmd(["ip", "-6", "addr", "replace", f"{norm}/{int(prefix_len)}", "dev", iface])
            if rc == 0:
                added.append(norm)

    if added and sys.platform == "darwin":
        # Wait for DAD (tentative flag) to clear on all added aliases (parallel on macOS)
        deadline = time.monotonic() + 2.5
        while time.monotonic() < deadline:
            rc_i, out_i = _run_cmd(["ifconfig", iface])
            if rc_i == 0:
                lines = out_i.splitlines()
                all_ready = True
                for ip6 in added:
                    matched = False
                    for line in lines:
                        if f"inet6 {ip6} " in line:
                            matched = True
                            if "tentative" in line.lower():
                                all_ready = False
                            break
                    if not matched:
                        all_ready = False
                if all_ready:
                    break
            time.sleep(0.2)
    return added


def add_ula_alias(iface: str, ula_ip: str = ULA_SERVER_IP, prefix_len: int = ULA_PREFIX_LEN) -> bool:
    """Add a single temporary ULA IPv6 alias on iface."""
    return bool(add_ula_aliases(iface, (ula_ip,), prefix_len=prefix_len))


def remove_ula_aliases(
    iface: str,
    ula_ips: list[str] | tuple[str, ...] = ULA_SERVER_IPS,
    prefix_len: int = ULA_PREFIX_LEN,
) -> None:
    """Remove temporary ULA IPv6 aliases from iface."""
    if not iface:
        return
    if os.name == "nt":
        escaped_alias = str(iface).replace("'", "''")
        ps = (
            f"Get-NetIPAddress -InterfaceAlias '{escaped_alias}' -AddressFamily IPv6 -ErrorAction SilentlyContinue | "
            f"Where-Object {{ $_.IPAddress -like 'fd42:7a68:6f72:6100::*' }} | "
            f"Remove-NetIPAddress -Confirm:$false -ErrorAction SilentlyContinue"
        )
        _run_cmd(["powershell", "-NoProfile", "-Command", ps], timeout=10.0)
        return
    for raw_ip in ula_ips:
        norm = _normalize_ipv6(raw_ip)
        if not norm:
            continue
        if sys.platform == "darwin":
            _run_cmd(["ifconfig", iface, "inet6", norm, "delete"])
        elif sys.platform.startswith("linux"):
            _run_cmd(["ip", "-6", "addr", "del", f"{norm}/{int(prefix_len)}", "dev", iface])


def remove_ula_alias(iface: str, ula_ip: str = ULA_SERVER_IP, prefix_len: int = ULA_PREFIX_LEN) -> None:
    """Remove a single temporary ULA IPv6 alias from iface."""
    remove_ula_aliases(iface, (ula_ip,), prefix_len=prefix_len)


def pin_darwin_ndp_neighbor(ipv6_addr: str, mac: bytes, iface: str) -> bool:
    """macOS-only: pin a static NDP entry so BSD nd6 never drops unicast RAs while the speaker resets."""
    if sys.platform != "darwin" or not iface or not mac or len(mac) != 6:
        return False
    norm = _normalize_ipv6(ipv6_addr)
    if not norm or not _is_link_local_ipv6(norm):
        return False
    target = f"{norm}%{iface}"
    mac_str = _TD.format_mac(mac)
    rc, _ = _run_cmd(["ndp", "-s", target, mac_str])
    if rc != 0:
        _run_cmd(["ndp", "-d", target])
        rc, _ = _run_cmd(["ndp", "-s", target, mac_str])
    return rc == 0


def unpin_darwin_ndp_neighbor(ipv6_addr: str, iface: str) -> None:
    """macOS-only: remove a previously pinned static NDP entry."""
    if sys.platform != "darwin" or not iface:
        return
    norm = _normalize_ipv6(ipv6_addr)
    if not norm:
        return
    _run_cmd(["ndp", "-d", f"{norm}%{iface}"])


def discover_target_link_local_ipv6(mac: bytes, iface: str = "") -> list[str]:
    """Return unique link-local IPv6 addresses for MAC (EUI-64 first, then neighbor cache)."""
    addrs: list[str] = []
    seen: set[str] = set()

    def _add(candidate: str) -> None:
        norm = _normalize_ipv6(candidate)
        if norm and _is_link_local_ipv6(norm) and norm not in seen:
            seen.add(norm)
            addrs.append(norm)

    if mac and len(mac) == 6:
        _add(mac_to_eui64_link_local(mac))

    if sys.platform == "darwin":
        rc, out = _run_cmd(["ndp", "-an"])
        if rc == 0:
            for line in out.splitlines():
                if "(incomplete)" in line:
                    continue
                if iface and iface not in line.split():
                    continue
                m_ip = _LINK_LOCAL_RE.search(line)
                m_mac = _MAC_RE.search(line)
                if not m_ip or not m_mac:
                    continue
                try:
                    entry_mac = _TD.parse_mac(m_mac.group(1))
                except ValueError:
                    continue
                if entry_mac == mac:
                    _add(m_ip.group(1))
    elif sys.platform.startswith("linux"):
        cmd = ["ip", "-6", "neigh", "show"]
        if iface:
            cmd.extend(["dev", iface])
        rc, out = _run_cmd(cmd)
        if rc == 0:
            for line in out.splitlines():
                if "FAILED" in line or "INCOMPLETE" in line:
                    continue
                m_ip = _LINK_LOCAL_RE.search(line)
                m_mac = _MAC_RE.search(line)
                if not m_ip or not m_mac:
                    continue
                try:
                    entry_mac = _TD.parse_mac(m_mac.group(1))
                except ValueError:
                    continue
                if entry_mac == mac:
                    _add(m_ip.group(1))
    elif os.name == "nt":
        iface_arg = f"-InterfaceAlias '{str(iface).replace(chr(39), chr(39)*2)}' " if iface else ""
        ps = (
            f"Get-NetNeighbor {iface_arg}-AddressFamily IPv6 -ErrorAction SilentlyContinue | "
            "Where-Object { $_.IPAddress -like 'fe80:*' -and $_.LinkLayerAddress "
            "-and $_.LinkLayerAddress -ne '00-00-00-00-00-00' -and $_.State -ne 'Incomplete' } | "
            "ForEach-Object { $_.IPAddress + ' ' + $_.LinkLayerAddress }"
        )
        rc, out = _run_cmd(["powershell", "-NoProfile", "-Command", ps], timeout=4.0)
        if rc == 0:
            for line in out.splitlines():
                m_ip = _LINK_LOCAL_RE.search(line)
                m_mac = _MAC_RE.search(line)
                if not m_ip or not m_mac:
                    continue
                try:
                    entry_mac = _TD.parse_mac(m_mac.group(1))
                except ValueError:
                    continue
                if entry_mac == mac:
                    _add(m_ip.group(1))

    return addrs


def find_iface_ipv6_and_mac(local_ipv4: str) -> tuple[str, str, bytes, int]:
    """Return (iface, link_local_ipv6, mac_bytes, ifindex) for local_ipv4, or empty tuple."""
    if os.name == "nt":
        target_ip4 = str(local_ipv4 or "").strip()
        if not target_ip4:
            return "", "", b"", 0
        escaped_ip = target_ip4.replace("'", "''")
        ps = (
            f"$ip4 = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue | "
            f"  Where-Object {{ $_.IPAddress -eq '{escaped_ip}' }} | Select-Object -First 1; "
            f"if (-not $ip4) {{ exit 1 }}; "
            f"$idx = $ip4.InterfaceIndex; "
            f"$ad = Get-NetAdapter -InterfaceIndex $idx -ErrorAction SilentlyContinue; "
            f"$ip6 = Get-NetIPAddress -InterfaceIndex $idx -AddressFamily IPv6 -ErrorAction SilentlyContinue | "
            f"  Where-Object {{ $_.IPAddress -like 'fe80:*' }} | Select-Object -First 1; "
            f"if (-not $ad -or -not $ip6) {{ exit 1 }}; "
            f"Write-Output ($ad.Name + '|' + $idx + '|' + $ad.MacAddress + '|' + $ip6.IPAddress)"
        )
        rc, out = _run_cmd(["powershell", "-NoProfile", "-Command", ps], timeout=5.0)
        if rc != 0 or not out.strip():
            return "", "", b"", 0
        line = out.strip().splitlines()[-1].strip()
        parts = line.split("|")
        if len(parts) != 4:
            return "", "", b"", 0
        alias, idx_s, mac_s, ll6_s = (p.strip() for p in parts)
        ll6 = _normalize_ipv6(ll6_s)
        try:
            idx = int(idx_s)
            mac_b = _TD.parse_mac(mac_s)
        except ValueError:
            return "", "", b"", 0
        if not alias or not ll6 or len(mac_b) != 6 or idx <= 0:
            return "", "", b"", 0
        return alias, ll6, mac_b, idx
    iface = _TD.find_lan_iface_for_ip(local_ipv4)
    if not iface:
        return "", "", b"", 0

    try:
        ifindex = socket.if_nametoindex(iface)
    except OSError:
        return "", "", b"", 0

    local_ipv6 = ""
    mac_bytes = b""

    if sys.platform == "darwin":
        rc, out = _run_cmd(["ifconfig", iface])
        if rc != 0:
            return "", "", b"", 0
        for line in out.splitlines():
            s = line.strip()
            if s.startswith("ether ") and not mac_bytes:
                m_mac = _MAC_RE.search(s)
                if m_mac:
                    try:
                        mac_bytes = _TD.parse_mac(m_mac.group(1))
                    except ValueError:
                        mac_bytes = b""
            elif s.startswith("inet6 fe80:") and not local_ipv6:
                m_ip = _LINK_LOCAL_RE.search(s)
                if m_ip:
                    local_ipv6 = _normalize_ipv6(m_ip.group(1))
    elif sys.platform.startswith("linux"):
        rc_l, out_l = _run_cmd(["ip", "-o", "link", "show", "dev", iface])
        if rc_l == 0:
            m_mac = re.search(r"\blink/ether\s+([0-9a-fA-F:]{17})\b", out_l)
            if m_mac:
                try:
                    mac_bytes = _TD.parse_mac(m_mac.group(1))
                except ValueError:
                    mac_bytes = b""
        rc_a, out_a = _run_cmd(["ip", "-o", "-6", "addr", "show", "dev", iface, "scope", "link"])
        if rc_a == 0:
            for line in out_a.splitlines():
                m_ip = _LINK_LOCAL_RE.search(line)
                if m_ip:
                    local_ipv6 = _normalize_ipv6(m_ip.group(1))
                    break

    if not local_ipv6 or len(mac_bytes) != 6 or ifindex <= 0:
        return "", "", b"", 0
    return iface, local_ipv6, mac_bytes, ifindex


def parse_rs_slla_mac(data: bytes) -> bytes | None:
    """Extract Option 1 (Source Link-Layer Address, 6-byte MAC) from an ICMPv6 RS packet."""
    if not data or len(data) < 8 or data[0] != ICMPV6_ROUTER_SOLICITATION:
        return None
    i = 8
    n = len(data)
    while i + 2 <= n:
        opt_type = data[i]
        opt_len = data[i + 1] * 8
        if opt_len <= 0 or i + opt_len > n:
            break
        if opt_type == 1 and opt_len == 8:
            return bytes(data[i + 2 : i + 8])
        i += opt_len
    return None


def build_router_advertisement(
    src_mac: bytes,
    dns_ipv6: str | list[str] | tuple[str, ...],
    router_lifetime: int = 0,
    rdnss_lifetime: int = 120,
    hop_limit: int = 64,
    prefix: str = "",
    prefix_len: int = ULA_PREFIX_LEN,
    valid_lifetime: int = 120,
    preferred_lifetime: int = 60,
    include_slla: bool = True,
) -> bytes:
    """Build ICMPv6 Router Advertisement with SLLA, optional ULA PIO (L=1, A=1), and RDNSS."""
    if include_slla and (not src_mac or len(src_mac) != 6):
        raise ValueError("src_mac must be 6 bytes")

    raw_list = [dns_ipv6] if isinstance(dns_ipv6, str) else list(dns_ipv6)
    dns_list: list[str] = []
    seen_dns: set[str] = set()
    for item in raw_list:
        norm_dns = _normalize_ipv6(item)
        if norm_dns and norm_dns not in seen_dns:
            seen_dns.add(norm_dns)
            dns_list.append(norm_dns)
    if not dns_list:
        raise ValueError(f"Invalid IPv6 DNS address: {dns_ipv6!r}")

    r_lt = max(0, min(65535, int(router_lifetime)))
    # router_lifetime=0 avoids blackholing the speaker's default IPv6 route through this PC;
    # if a non-zero lifetime is explicitly requested, mark Low preference (RFC 4191 Prf=11 -> 0x18).
    flags = 0x18 if r_lt > 0 else 0x00
    hdr = struct.pack(
        "!BBHBBHII",
        ICMPV6_ROUTER_ADVERTISEMENT,  # type = 134
        0,  # code = 0
        0,  # checksum (computed by kernel)
        max(0, min(255, int(hop_limit))),
        flags,
        r_lt,
        0,  # reachable time
        0,  # retrans timer
    )
    opt_slla = (b"\x01\x01" + src_mac) if include_slla else b""
    opt_pio = b""
    if prefix:
        norm_prefix = _normalize_ipv6(prefix)
        if not norm_prefix:
            raise ValueError(f"Invalid IPv6 prefix: {prefix!r}")
        opt_pio = (
            struct.pack(
                "!BBBBIII",
                3,  # Prefix Information
                4,  # length in 8-octet units (32 bytes)
                max(0, min(128, int(prefix_len))),
                0xC0,  # L=1 (on-link), A=1 (autonomous SLAAC)
                max(0, int(valid_lifetime)),
                max(0, int(preferred_lifetime)),
                0,
            )
            + socket.inet_pton(socket.AF_INET6, norm_prefix)
        )
    opt_len = 1 + 2 * len(dns_list)
    opt_rdnss = (
        struct.pack("!BBHI", 25, opt_len, 0, max(0, int(rdnss_lifetime)))
        + b"".join(socket.inet_pton(socket.AF_INET6, ip6) for ip6 in dns_list)
    )
    return hdr + opt_slla + opt_pio + opt_rdnss


class TargetedRdnssAdvertiser:
    """Sends unicast ICMPv6 RA (RDNSS + optional ULA PIO) strictly to one speaker's link-local IPv6."""

    def __init__(
        self,
        target_ip: str,
        local_ip: str,
        target_mac: str = "",
        lease_seconds: int = 120,
        router_lifetime: int = 0,
        repeat_seconds: float = 1.0,
        log_fn=print,
    ):
        self.target_ip = str(target_ip or "").strip()
        self.local_ip = str(local_ip or "").strip()
        self.lease_seconds = max(60, int(lease_seconds or 120))
        self.router_lifetime = max(0, int(router_lifetime or 0))
        self.repeat_seconds = max(1.0, float(repeat_seconds or 2.0))
        self._log = log_fn
        self._burst_lock = threading.Lock()
        self._burst_times: list[float] = []
        self._last_periodic_log: float = 0.0

        self.target_mac: bytes | None = None
        if target_mac:
            try:
                self.target_mac = _TD.parse_mac(target_mac)
            except ValueError:
                self.target_mac = None

        self._iface = ""
        self._local_ipv6 = ""
        self._dns_ipv6_list: list[str] = []
        self._ula_ips: list[str] = []
        self._prefix = ""
        self._ula_added = False
        self._src_mac = b""
        self._ifindex = 0
        self._src_link_local = ""
        self._manual_checksum = False
        self._target_addrs: list[str] = []
        self._target_addr_set: set[str] = set()

        self._sock: socket.socket | None = None
        self._recv_sock: socket.socket | None = None
        self._last_win_probe: float = 0.0
        self._last_darwin_probe: float = 0.0
        self._last_darwin_ndp_diag: str = ""
        self._darwin_pinned_ndp: set[str] = set()
        self._darwin_ns_seen: set[tuple[str, str]] = set()
        self._stop_event = threading.Event()
        self._lock = threading.RLock() if os.name == "nt" else threading.Lock()
        self._thread: threading.Thread | None = None
        self._started = False
        self._stopped = False

    def _ts(self) -> str:
        return datetime.now().strftime("%H:%M:%S.%f")[:-3]

    def _send_ra(
        self,
        target_ll: str,
        router_lifetime: int,
        rdnss_lifetime: int,
        valid_lifetime: int | None = None,
        preferred_lifetime: int | None = None,
        log_ok: bool = True,
    ) -> bool:
        sock = self._sock
        if sock is None or not self._local_ipv6 or len(self._src_mac) != 6 or self._ifindex <= 0:
            return False
        v_lt = router_lifetime if valid_lifetime is None else valid_lifetime
        p_lt = (router_lifetime // 2) if preferred_lifetime is None else preferred_lifetime
        dns_targets: list[str] | str = self._dns_ipv6_list or self._local_ipv6
        include_slla = not (sys.platform == "darwin" and self._src_mac == _DARWIN_REDACTED_MAC)
        pkt = build_router_advertisement(
            self._src_mac,
            dns_targets,
            router_lifetime=router_lifetime,
            rdnss_lifetime=rdnss_lifetime,
            prefix=self._prefix,
            prefix_len=ULA_PREFIX_LEN,
            valid_lifetime=v_lt,
            preferred_lifetime=p_lt,
            include_slla=include_slla,
        )
        if os.name == "nt" and self._manual_checksum and self._src_link_local:
            csum = _icmpv6_checksum(self._src_link_local, target_ll, pkt)
            pkt = pkt[:2] + struct.pack("!H", csum) + pkt[4:]
        try:
            sock.sendto(pkt, (target_ll, 0, 0, self._ifindex))
            if log_ok:
                ts = self._ts()
                count = len(dns_targets) if isinstance(dns_targets, (list, tuple)) else 1
                first_dns = (
                    dns_targets[0]
                    if isinstance(dns_targets, (list, tuple)) and dns_targets
                    else self._local_ipv6
                )
                cnt_tag = f" x{count}" if count > 1 else ""
                pio_tag = f", PIO={self._prefix}/{ULA_PREFIX_LEN}" if self._prefix else ""
                self._log(
                    f"[rdnss] {ts} RA -> {target_ll} "
                    f"(DNS={first_dns}{cnt_tag}{pio_tag}, ttl={rdnss_lifetime}s)"
                )
            return True
        except OSError as exc:
            self._log(f"[!] Локальный IPv6 RDNSS: sendto {target_ll}: {exc}")
            return False

    def _broadcast_targets(
        self,
        router_lifetime: int,
        rdnss_lifetime: int,
        valid_lifetime: int | None = None,
        preferred_lifetime: int | None = None,
        log_ok: bool = True,
    ) -> None:
        for addr in list(self._target_addrs):
            self._send_ra(
                addr,
                router_lifetime,
                rdnss_lifetime,
                valid_lifetime=valid_lifetime,
                preferred_lifetime=preferred_lifetime,
                log_ok=log_ok,
            )

    def trigger_burst(
        self,
        reason: str = "dhcp",
        delays: tuple[float, ...] = (0.08, 0.25, 0.65, 1.25, 2.2),
        immediate: bool = True,
    ) -> None:
        if not self._started or self._stop_event.is_set():
            return
        if immediate:
            self._broadcast_targets(
                self.router_lifetime,
                self.lease_seconds,
                valid_lifetime=self.lease_seconds,
                preferred_lifetime=self.lease_seconds // 2,
                log_ok=True,
            )
        now = time.monotonic()
        with self._burst_lock:
            merged = sorted(self._burst_times + [now + d for d in delays])
            self._burst_times = merged[-16:]
        delays_str = ",".join(f"{d:.2f}s" for d in delays)
        self._log(f"[rdnss] {self._ts()} burst scheduled ({reason}: +{delays_str})")
        if os.name == "nt":
            self._schedule_win_neighbor_probe(reason)
        elif sys.platform == "darwin":
            self._schedule_darwin_neighbor_probe(reason)

    def _schedule_win_neighbor_probe(self, reason: str = "dhcp") -> None:
        """Windows-only: send ff02::1 ICMPv6 Echo Request to refresh neighbor cache and learn private fe80::."""
        if os.name != "nt":
            return
        if not self._started or self._stop_event.is_set():
            return
        if self.target_mac is None or self._sock is None or self._ifindex <= 0:
            return
        now = time.monotonic()
        with self._lock:
            if (now - self._last_win_probe) < 2.5:
                return
            self._last_win_probe = now

        def _probe() -> None:
            sock = self._sock
            ifindex = self._ifindex
            mac = self.target_mac
            iface = self._iface
            if sock is None or mac is None or ifindex <= 0:
                return
            pkt = _build_icmpv6_echo_request(1)
            if self._manual_checksum and self._src_link_local:
                csum = _icmpv6_checksum(self._src_link_local, "ff02::1", pkt)
                pkt = pkt[:2] + struct.pack("!H", csum) + pkt[4:]
            try:
                sock.sendto(pkt, ("ff02::1", 0, 0, ifindex))
            except OSError:
                pass
            if self._stop_event.wait(0.35):
                return
            try:
                candidates = discover_target_link_local_ipv6(mac, iface)
            except Exception:
                return
            for cand in candidates:
                with self._lock:
                    if self._stop_event.is_set():
                        return
                    is_new = self._add_target_addr(cand)
                if is_new:
                    self._log(
                        f"[rdnss] {self._ts()} learned link-local via Windows neighbor probe ({reason}): {cand}"
                    )
                    self._send_ra(
                        cand,
                        self.router_lifetime,
                        self.lease_seconds,
                        valid_lifetime=self.lease_seconds,
                        preferred_lifetime=self.lease_seconds // 2,
                        log_ok=True,
                    )

        threading.Thread(target=_probe, daemon=True, name="zhora-rdnss-win-probe").start()

    def _ensure_darwin_ndp_pinned(self, addr: str, reason: str = "") -> None:
        if sys.platform != "darwin":
            return
        if not self._iface or not self.target_mac or len(self.target_mac) != 6:
            return
        norm = _normalize_ipv6(addr)
        if not norm or not _is_link_local_ipv6(norm):
            return
        if reason != "repin" and norm in self._darwin_pinned_ndp:
            return
        ok = pin_darwin_ndp_neighbor(norm, self.target_mac, self._iface)
        if ok:
            self._darwin_pinned_ndp.add(norm)
            self._log(
                f"[rdnss] {self._ts()} macOS static NDP pinned ({reason}): "
                f"{norm}%{self._iface} -> {_TD.format_mac(self.target_mac)}"
            )
        else:
            self._log(f"[rdnss] {self._ts()} macOS static NDP pin failed ({reason}): {norm}%{self._iface}")

    def _schedule_darwin_neighbor_probe(self, reason: str = "dhcp") -> None:
        """macOS-only: send ff02::1 ICMPv6 Echo Request to refresh ndp cache and learn private fe80::."""
        if sys.platform != "darwin":
            return
        if not self._started or self._stop_event.is_set():
            return
        if self.target_mac is None or self._sock is None or self._ifindex <= 0:
            return
        now = time.monotonic()
        with self._lock:
            if reason != "rs" and (now - self._last_darwin_probe) < 2.5:
                return
            self._last_darwin_probe = now

        def _probe() -> None:
            sock = self._sock
            ifindex = self._ifindex
            mac = self.target_mac
            iface = self._iface
            if sock is None or mac is None or ifindex <= 0:
                return
            pkt = _build_icmpv6_echo_request(1)
            try:
                sock.sendto(pkt, ("ff02::1", 0, 0, ifindex))
            except OSError:
                pass
            if self._stop_event.wait(0.35):
                return
            try:
                candidates = discover_target_link_local_ipv6(mac, iface)
            except Exception:
                return
            try:
                rc_n, out_n = _run_cmd(["ndp", "-an"])
                if rc_n == 0 and out_n:
                    mac_str = _TD.format_mac(mac)
                    fe80_hits: list[str] = []
                    fd42_hits: list[str] = []
                    for line in out_n.splitlines():
                        if iface and iface not in line.split():
                            continue
                        m_mac = _MAC_RE.search(line)
                        if not m_mac:
                            continue
                        try:
                            entry_mac = _TD.parse_mac(m_mac.group(1))
                        except ValueError:
                            continue
                        if entry_mac != mac:
                            continue
                        parts_n = line.split()
                        ip_tok = parts_n[0].split("%", 1)[0].lower() if parts_n else ""
                        state_tok = parts_n[4] if len(parts_n) >= 5 else "?"
                        if ip_tok.startswith("fe80:"):
                            fe80_hits.append(f"{ip_tok}({state_tok})")
                        elif ip_tok.startswith("fd42:7a68:6f72:6100:"):
                            fd42_hits.append(f"{ip_tok}({state_tok})")
                    summary = (
                        f"ndp({mac_str}): "
                        f"fe80={','.join(sorted(set(fe80_hits))) or '-'}; "
                        f"fd42={','.join(sorted(set(fd42_hits))) or '-'}"
                    )
                    if summary != self._last_darwin_ndp_diag:
                        self._last_darwin_ndp_diag = summary
                        self._log(f"[rdnss] {self._ts()} macOS ndp probe ({reason}): {summary}")
                    if not fe80_hits and self._target_addrs and self.target_mac is not None:
                        for a in list(self._target_addrs):
                            self._ensure_darwin_ndp_pinned(a, "repin")
            except Exception:
                pass
            for cand in candidates:
                with self._lock:
                    if self._stop_event.is_set():
                        return
                    is_new = self._add_target_addr(cand)
                if is_new:
                    self._log(
                        f"[rdnss] {self._ts()} learned link-local via macOS neighbor probe ({reason}): {cand}"
                    )
                    self._send_ra(
                        cand,
                        self.router_lifetime,
                        self.lease_seconds,
                        valid_lifetime=self.lease_seconds,
                        preferred_lifetime=self.lease_seconds // 2,
                        log_ok=True,
                    )

        threading.Thread(target=_probe, daemon=True, name="zhora-rdnss-darwin-probe").start()

    def _add_target_addr(self, candidate: str) -> bool:
        norm = _normalize_ipv6(candidate)
        if not norm or not _is_link_local_ipv6(norm):
            return False
        if norm in self._target_addr_set:
            return False
        self._target_addrs.append(norm)
        self._target_addr_set.add(norm)
        return True

    def set_target_mac(self, mac: bytes | str) -> bool:
        """Bind or update target speaker MAC dynamically (e.g. learned from DHCP/RS)."""
        try:
            mac_b = bytes(mac) if isinstance(mac, (bytes, bytearray)) else _TD.parse_mac(str(mac))
        except ValueError:
            return False
        if len(mac_b) != 6:
            return False
        added = False
        with self._lock:
            self.target_mac = mac_b
            iface = self._iface
            for cand in discover_target_link_local_ipv6(mac_b, iface):
                if self._add_target_addr(cand):
                    added = True
            started = self._started and not self._stop_event.is_set()
        if added or started:
            self._log(f"[rdnss] {self._ts()} target MAC bound -> {_TD.format_mac(mac_b)} ({','.join(self._target_addrs) or 'waiting RS'})")
            if sys.platform == "darwin" and self._iface:
                for addr in list(self._target_addrs):
                    self._ensure_darwin_ndp_pinned(addr, "mac-bound")
            if started:
                self._broadcast_targets(self.router_lifetime, self.lease_seconds, valid_lifetime=self.lease_seconds, preferred_lifetime=self.lease_seconds // 2, log_ok=True)
                self.trigger_burst("mac-bound", delays=(0.25, 0.75, 1.5, 2.5), immediate=False)
        return True

    def _handle_rs_packet(self, data: bytes, src_addr: str) -> bool:
        src = _normalize_ipv6(src_addr)
        if not src or not _is_link_local_ipv6(src):
            return False
        slla_mac = parse_rs_slla_mac(data)
        matched = src in self._target_addr_set
        if not matched and self.target_mac is not None and slla_mac == self.target_mac:
            if self._add_target_addr(src):
                self._log(f"[rdnss] {self._ts()} learned private link-local via RS SLLA: {src}")
            matched = True
        elif not matched and self.target_mac is None and slla_mac is not None and _TD.is_yandex_mac(slla_mac):
            self.target_mac = slla_mac
            eui64 = mac_to_eui64_link_local(slla_mac)
            if eui64:
                self._add_target_addr(eui64)
            self._add_target_addr(src)
            self._log(
                f"[rdnss] {self._ts()} learned Yandex speaker via RS SLLA OUI: "
                f"{_TD.format_mac(slla_mac)} ({src})"
            )
            matched = True
        if not matched:
            return False
        self._log(f"[rdnss] {self._ts()} IN RS src={src}")
        if sys.platform == "darwin":
            self._ensure_darwin_ndp_pinned(src, "rs")
        self._send_ra(
            src,
            self.router_lifetime,
            self.lease_seconds,
            valid_lifetime=self.lease_seconds,
            preferred_lifetime=self.lease_seconds // 2,
            log_ok=True,
        )
        self.trigger_burst("rs", delays=(0.35, 0.85, 1.5, 2.5), immediate=False)
        return True

    def _loop(self) -> None:
        recv_sock = self._recv_sock or self._sock
        if recv_sock is None:
            return
        recv_sock.settimeout(0.15)
        periodic_interval = self.repeat_seconds
        next_send = time.monotonic() + periodic_interval
        while not self._stop_event.is_set():
            try:
                data, addr = recv_sock.recvfrom(2048)
                if data and data[0] == ICMPV6_ROUTER_SOLICITATION and addr:
                    self._handle_rs_packet(data, addr[0])
                elif (
                    sys.platform == "darwin"
                    and data
                    and len(data) >= 24
                    and data[0] == ICMPV6_NEIGHBOR_SOLICITATION
                    and addr
                ):
                    try:
                        src = _normalize_ipv6(addr[0])
                        target = _normalize_ipv6(socket.inet_ntop(socket.AF_INET6, data[8:24]))
                        if target.startswith("fd42:7a68:6f72:6100:"):
                            pair = (src, target)
                            if pair not in self._darwin_ns_seen and len(self._darwin_ns_seen) < 12:
                                self._darwin_ns_seen.add(pair)
                                self._log(f"[rdnss] {self._ts()} IN NS src={src} target={target}")
                    except Exception:
                        pass
            except socket.timeout:
                pass
            except OSError:
                if self._stop_event.is_set():
                    break
            now = time.monotonic()
            due = False
            with self._burst_lock:
                if self._burst_times and self._burst_times[0] <= now:
                    due = True
                    self._burst_times = [t for t in self._burst_times if t > now]
            if due and not self._stop_event.is_set():
                self._broadcast_targets(
                    self.router_lifetime,
                    self.lease_seconds,
                    valid_lifetime=self.lease_seconds,
                    preferred_lifetime=self.lease_seconds // 2,
                    log_ok=True,
                )
            if now >= next_send and not self._stop_event.is_set():
                should_log = (now - self._last_periodic_log) >= 10.0
                self._broadcast_targets(
                    self.router_lifetime,
                    self.lease_seconds,
                    valid_lifetime=self.lease_seconds,
                    preferred_lifetime=self.lease_seconds // 2,
                    log_ok=should_log,
                )
                if should_log:
                    self._last_periodic_log = now
                next_send = now + periodic_interval

    def start(self) -> bool:
        with self._lock:
            if self._started:
                return True

            if self.target_mac is None and self.target_ip:
                self.target_mac = _TD.resolve_mac_from_arp(self.target_ip, ping_first=True)
            if self.target_mac is None:
                found = _TD.find_yandex_neighbor_in_arp()
                if found:
                    self.target_mac = found[1]

            iface, link_local_ipv6, src_mac, ifindex = find_iface_ipv6_and_mac(self.local_ip)
            if not iface or not link_local_ipv6 or len(src_mac) != 6 or ifindex <= 0:
                self._log("[!] Локальный IPv6 RDNSS: не найден link-local IPv6 на LAN-интерфейсе")
                return False

            target_addrs: list[str] = []
            if self.target_mac is not None:
                target_addrs = discover_target_link_local_ipv6(self.target_mac, iface)

            added_ulas = add_ula_aliases(iface, ULA_SERVER_IPS, ULA_PREFIX_LEN)
            ula_added = bool(added_ulas)
            dns_ipv6_list = added_ulas if ula_added else [link_local_ipv6]
            dns_ipv6 = dns_ipv6_list[0]
            prefix = ULA_PREFIX if ula_added else ""

            try:
                sock = socket.socket(socket.AF_INET6, socket.SOCK_RAW, socket.IPPROTO_ICMPV6)
                sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_UNICAST_HOPS, 255)
                sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_HOPS, 255)
                sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_IF, struct.pack("I", ifindex))
                if sys.platform == "darwin":
                    try:
                        sock.setsockopt(socket.IPPROTO_IPV6, _DARWIN_IPV6_BOUND_IF, struct.pack("I", ifindex))
                    except OSError:
                        pass
                if os.name == "nt":
                    self._src_link_local = link_local_ipv6
                    self._manual_checksum = False
                    sock.bind((link_local_ipv6, 0, 0, ifindex))
                    try:
                        sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_CHECKSUM, 2)
                    except OSError:
                        self._manual_checksum = True
                try:
                    mreq = socket.inet_pton(socket.AF_INET6, "ff02::2") + struct.pack("@I", ifindex)
                    sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_JOIN_GROUP, mreq)
                except OSError:
                    pass
            except OSError as exc:
                if ula_added:
                    remove_ula_aliases(iface, added_ulas, ULA_PREFIX_LEN)
                self._log(f"[!] Локальный IPv6 RDNSS: не удалось открыть ICMPv6-сокет: {exc}")
                return False

            recv_sock: socket.socket | None = None
            if os.name == "nt":
                try:
                    rs_sock = socket.socket(socket.AF_INET6, socket.SOCK_RAW, socket.IPPROTO_ICMPV6)
                    rs_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    rs_sock.bind(("::", 0))
                    mreq_rs = socket.inet_pton(socket.AF_INET6, "ff02::2") + struct.pack("@I", ifindex)
                    rs_sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_JOIN_GROUP, mreq_rs)
                    recv_sock = rs_sock
                except OSError as exc:
                    try:
                        rs_sock.close()
                    except Exception:
                        pass
                    self._log(f"[!] Локальный IPv6 RDNSS: RS listener (::): {exc}")
                    recv_sock = None

            self._iface = iface
            self._local_ipv6 = dns_ipv6
            self._dns_ipv6_list = dns_ipv6_list
            self._ula_ips = list(added_ulas)
            self._prefix = prefix
            self._ula_added = ula_added
            self._src_mac = src_mac
            self._ifindex = ifindex
            self._target_addrs = list(target_addrs)
            self._target_addr_set = set(target_addrs)
            self._sock = sock
            self._recv_sock = recv_sock
            self._stop_event.clear()
            self._stopped = False
            self._started = True

            targets_label = ",".join(target_addrs) if target_addrs else "ожидаю MAC колонки (автопривязка по DHCP/RS)"
            mode_label = (
                f"{dns_ipv6} x{len(dns_ipv6_list)} (ULA {prefix}/{ULA_PREFIX_LEN})"
                if ula_added
                else f"{dns_ipv6}%{iface}"
            )
            slla_tag = ""
            if sys.platform == "darwin":
                slla_tag = (
                    ", slla=omitted(redacted)"
                    if src_mac == _DARWIN_REDACTED_MAC
                    else f", slla={_TD.format_mac(src_mac)}"
                )
            self._log(
                f"[*] Локальный IPv6 RDNSS активен для {targets_label} "
                f"(DNS -> {mode_label}, rlt={self.router_lifetime}s, ttl={self.lease_seconds}s{slla_tag})"
            )
            if self._target_addrs:
                if sys.platform == "darwin":
                    for addr in list(self._target_addrs):
                        self._ensure_darwin_ndp_pinned(addr, "start")
                self._broadcast_targets(
                    self.router_lifetime,
                    self.lease_seconds,
                    valid_lifetime=self.lease_seconds,
                    preferred_lifetime=self.lease_seconds // 2,
                    log_ok=True,
                )
            self._thread = threading.Thread(target=self._loop, daemon=True, name="zhora-targeted-rdnss")
            self._thread.start()
        if os.name == "nt" and self.target_mac is not None:
            self._schedule_win_neighbor_probe("start")
        elif sys.platform == "darwin" and self.target_mac is not None:
            self._schedule_darwin_neighbor_probe("start")
        return True

    def stop(self, keep_shared: bool = False) -> None:
        with self._lock:
            if self._stopped or not self._started:
                return
            self._stopped = True
            self._stop_event.set()
            thread = self._thread
            self._thread = None

        if thread is not None:
            thread.join(timeout=1.5)

        if self._recv_sock is not None:
            try:
                self._recv_sock.close()
            except OSError:
                pass
            self._recv_sock = None
        if self._sock is not None:
            if not keep_shared:
                self._broadcast_targets(0, 0, valid_lifetime=0, preferred_lifetime=0, log_ok=False)
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        if keep_shared:
            self._log("[*] Локальный IPv6 RDNSS остановлен (superseded — ULA сохранён)")
            return
        if sys.platform == "darwin" and self._iface and self._darwin_pinned_ndp:
            for addr in list(self._darwin_pinned_ndp):
                unpin_darwin_ndp_neighbor(addr, self._iface)
            self._darwin_pinned_ndp.clear()
        if self._ula_added:
            remove_ula_aliases(self._iface, self._ula_ips or ULA_SERVER_IPS, ULA_PREFIX_LEN)
            self._ula_added = False
            self._ula_ips = []
            self._log("[*] Локальный IPv6 RDNSS остановлен (cleanup отправлен, ULA снят)")
        else:
            self._log("[*] Локальный IPv6 RDNSS остановлен (cleanup отправлен)")
