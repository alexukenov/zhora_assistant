#!/usr/bin/env python3
"""Zero-dependency local network discovery for Yandex Station speakers.

Combines three cross-platform signals (macOS / Windows / Linux):
1. mDNS / Zeroconf queries for `_yandexio._tcp.local.` and `_spotify-connect._tcp.local.`
2. Fast parallel TCP probe of the local /24 subnet for ports 1961 (Glagol), 2222 (SSH), 5555 (ADB)
3. ARP table (`arp -a`) fallback listing other devices in the LAN
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import errno as errno_mod
import ipaddress
import os
import re
import select
import socket
import struct
import subprocess
import sys
import time

if os.name != "nt":
    import pty
else:
    pty = None

import zhora_config as ZC

MDNS_ADDR = ("224.0.0.251", 5353)
MDNS_SERVICES = ("_yandexio._tcp.local", "_spotify-connect._tcp.local")
PROBE_PORTS = (1961, 2222, 5555, 22)
SCAN_PORTS = (1961, 2222, 5555)

PLATFORM_LABELS = {
    "yandexmini_2": "Яндекс Станция Мини 2",
    "yandexmini_3": "Яндекс Станция Мини 3",
    "bergamot": "Яндекс Станция Мини 3",
    "pickle": "Яндекс Станция Мини 3 Про",
    "yandexmini": "Яндекс Станция Мини",
    "yandexmicro_2": "Яндекс Станция Лайт 2",
    "plum": "Яндекс Станция Лайт 2",
    "yandexmicro": "Яндекс Станция Лайт",
    "yandexmidi": "Яндекс Станция 2",
    "cucumber": "Яндекс Станция Миди",
    "orion": "Яндекс Станция 3",
    "mango": "Яндекс Станция Стрит",
    "chiron": "Яндекс Станция Дуо Макс",
    "yandexstation_2": "Яндекс Станция Макс",
    "yandexstation_max": "Яндекс Станция Макс",
    "yandexmax": "Яндекс Станция Макс",
    "yandexstation": "Яндекс Станция (1-е поколение)",
    "yandexmodule_2": "Яндекс Модуль 2",
    "yandexmodule": "Яндекс Модуль",
    "quasar": "Яндекс Станция",
}

_IPV4_RE = re.compile(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b")
_MAC_RE = re.compile(r"\b([0-9a-fA-F]{1,2}(?:[:-][0-9a-fA-F]{1,2}){5})\b")


def _norm_mac(text: str) -> str:
    m = _MAC_RE.search(text or "")
    if not m:
        return ""
    parts = re.split(r"[:-]", m.group(1))
    if len(parts) != 6:
        return ""
    try:
        vals = [int(p, 16) for p in parts]
    except ValueError:
        return ""
    if any(v < 0 or v > 255 for v in vals):
        return ""
    return ":".join(f"{v:02x}" for v in vals)
_ARP_HOST_RE = re.compile(r"^([^\s(]+)\s+\((\d{1,3}(?:\.\d{1,3}){3})\)")
_DNSSD_ADD_RE = re.compile(r"\bAdd\s+\d+\s+\d+\s+\S+\s+(\S+)\s+(.+)$")
_DNSSD_REACH_RE = re.compile(r"can be reached at\s+([^\s:]+):(\d+)")
_BLOCKED_ERRNOS = {
    errno_mod.EPERM,
    errno_mod.EACCES,
    getattr(errno_mod, "EHOSTUNREACH", 65),
    getattr(errno_mod, "ENETUNREACH", 51),
    65,
    113,
    51,
    101,
}


# ---------------- DNS / mDNS minimal codec ----------------

def encode_dns_name(name: str) -> bytes:
    out = bytearray()
    for part in name.strip(".").split("."):
        if not part:
            continue
        raw = part.encode("utf-8")
        out.append(len(raw))
        out.extend(raw)
    out.append(0)
    return bytes(out)


def build_ptr_query(service: str, unicast: bool = True) -> bytes:
    header = struct.pack(">HHHHHH", 0, 0, 1, 0, 0, 0)
    qclass = 0x8001 if unicast else 0x0001
    return header + encode_dns_name(service) + struct.pack(">HH", 12, qclass)


def decode_dns_name(packet: bytes, offset: int) -> tuple[str, int]:
    labels: list[str] = []
    jumped = False
    end_offset = offset
    seen: set[int] = set()
    limit = len(packet)

    while offset < limit:
        if offset in seen:
            break
        seen.add(offset)
        length = packet[offset]
        if length == 0:
            if not jumped:
                end_offset = offset + 1
            break
        if (length & 0xC0) == 0xC0:
            if offset + 1 >= limit:
                break
            ptr = ((length & 0x3F) << 8) | packet[offset + 1]
            if not jumped:
                end_offset = offset + 2
                jumped = True
            offset = ptr
            continue
        offset += 1
        if offset + length > limit:
            break
        labels.append(packet[offset:offset + length].decode("utf-8", errors="replace"))
        offset += length
        if not jumped:
            end_offset = offset

    return ".".join(labels), end_offset


def parse_mdns_packet(packet: bytes) -> dict:
    """Parse PTR / SRV / TXT / A records from an mDNS response packet."""
    result: dict = {"services": set(), "ptrs": [], "txt": {}, "ips": set(), "hosts": set()}
    if len(packet) < 12:
        return result

    _tid, _flags, qdcount, ancount, nscount, arcount = struct.unpack(">HHHHHH", packet[:12])
    offset = 12

    for _ in range(qdcount):
        if offset >= len(packet):
            return result
        _qname, offset = decode_dns_name(packet, offset)
        offset += 4

    total_rr = ancount + nscount + arcount
    for _ in range(total_rr):
        if offset >= len(packet):
            break
        rname, offset = decode_dns_name(packet, offset)
        if offset + 10 > len(packet):
            break
        rtype, _rclass, _ttl, rdlen = struct.unpack(">HHIH", packet[offset:offset + 10])
        offset += 10
        rdata_end = offset + rdlen
        if rdata_end > len(packet):
            break

        rlow = rname.lower()
        for svc in MDNS_SERVICES:
            if svc in rlow:
                result["services"].add(svc)

        if rtype == 12:  # PTR
            target, _ = decode_dns_name(packet, offset)
            if target:
                result["ptrs"].append(target)
                tlow = target.lower()
                for svc in MDNS_SERVICES:
                    if svc in tlow:
                        result["services"].add(svc)
        elif rtype == 16:  # TXT
            pos = offset
            while pos < rdata_end:
                ln = packet[pos]
                pos += 1
                if pos + ln > rdata_end:
                    break
                item = packet[pos:pos + ln].decode("utf-8", errors="replace")
                pos += ln
                if "=" in item:
                    k, v = item.split("=", 1)
                    result["txt"][k.strip().lower()] = v.strip()
        elif rtype == 33 and rdlen >= 6:  # SRV
            host, _ = decode_dns_name(packet, offset + 6)
            if host:
                result["hosts"].add(host)
        elif rtype == 1 and rdlen == 4:  # A
            ip = socket.inet_ntoa(packet[offset:offset + 4])
            result["ips"].add(ip)

        offset = rdata_end
    return result


def _discover_mdns(timeout: float = 1.4, lan_ip: str = "") -> dict[str, dict]:
    found: dict[str, dict] = {}
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            except OSError:
                pass
        if os.name == "nt" and lan_ip:
            try:
                sock.bind((lan_ip, 0))
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(lan_ip))
            except OSError:
                pass
        sock.settimeout(0.25)
        for svc in MDNS_SERVICES:
            for unicast in (True, False):
                try:
                    sock.sendto(build_ptr_query(svc, unicast=unicast), MDNS_ADDR)
                except OSError:
                    pass

        deadline = time.monotonic() + max(0.3, timeout)
        while time.monotonic() < deadline:
            try:
                data, addr = sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            parsed = parse_mdns_packet(data)
            ips = parsed["ips"] or {addr[0]}
            for ip in ips:
                if not _is_usable_lan_ip(ip):
                    continue
                entry = found.setdefault(ip, {
                    "ip": ip,
                    "platform": "",
                    "device_id": "",
                    "services": set(),
                    "hosts": set(),
                    "sources": set(),
                })
                entry["sources"].add("mdns")
                entry["services"].update(parsed["services"])
                entry["hosts"].update(parsed["hosts"])
                txt = parsed["txt"]
                if txt.get("platform") and not entry["platform"]:
                    entry["platform"] = txt["platform"].lower()
                if (txt.get("device_id") or txt.get("id")) and not entry["device_id"]:
                    entry["device_id"] = txt.get("device_id") or txt.get("id") or ""
    except OSError:
        pass
    finally:
        sock.close()
    return found


# ---------------- Subnet TCP probing & ARP ----------------

def _is_usable_lan_ip(ip: str, own_ip: str = "") -> bool:
    try:
        obj = ipaddress.IPv4Address(ip)
    except ValueError:
        return False
    if obj.is_loopback or obj.is_multicast or obj.is_link_local or obj.is_unspecified:
        return False
    if not obj.is_private:
        return False
    if ip.endswith(".0") or ip.endswith(".255"):
        return False
    if own_ip and ip == own_ip:
        return False
    return True


def _run_brief_cmd(cmd: list[str], wait_sec: float = 0.8, stop_when=None) -> str:
    """Run a streaming CLI command (like dns-sd) via PTY on POSIX so stdout is unbuffered."""
    if pty is not None and os.name != "nt":
        try:
            master, slave = pty.openpty()
            proc = subprocess.Popen(cmd, stdout=slave, stderr=slave, stdin=slave, close_fds=True)
            os.close(slave)
            chunks: list[bytes] = []
            deadline = time.monotonic() + wait_sec
            try:
                while time.monotonic() < deadline:
                    rem = max(0.01, min(0.06, deadline - time.monotonic()))
                    r, _, _ = select.select([master], [], [], rem)
                    if r:
                        try:
                            data = os.read(master, 4096)
                            if not data:
                                break
                            chunks.append(data)
                            if stop_when is not None:
                                text = b"".join(chunks).decode("utf-8", errors="replace").replace("\r", "")
                                if stop_when(text):
                                    break
                        except OSError:
                            break
                    elif proc.poll() is not None:
                        break
            finally:
                try:
                    proc.terminate()
                    proc.wait(timeout=0.4)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                try:
                    os.close(master)
                except OSError:
                    pass
            return b"".join(chunks).decode("utf-8", errors="replace").replace("\r", "")
        except OSError:
            pass

    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError:
        return ""
    try:
        out, _ = proc.communicate(timeout=wait_sec)
    except subprocess.TimeoutExpired:
        proc.terminate()
        try:
            out, _ = proc.communicate(timeout=0.5)
        except Exception:
            proc.kill()
            out = b""
    return (out or b"").decode("utf-8", errors="replace").replace("\r", "")


def parse_dnssd_lookup(output: str) -> dict:
    """Parse `dns-sd -L` output into hostname, port, and TXT key/value dict."""
    info: dict = {"hostname": "", "port": None, "txt": {}}
    for raw_line in (output or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        m_reach = _DNSSD_REACH_RE.search(line)
        if m_reach:
            info["hostname"] = m_reach.group(1).rstrip(".")
            info["port"] = int(m_reach.group(2))
            continue
        if "=" in line and not line.startswith(("Lookup ", "DATE:", "Timestamp")):
            for token in line.split():
                if "=" in token:
                    k, v = token.split("=", 1)
                    info["txt"][k.strip().lower()] = v.strip()
    return info


def _resolve_mdns_hostname(hostname: str, dnssd_bin: str) -> str:
    if not hostname:
        return ""
    for cand in (hostname, hostname.rstrip(".") + "."):
        try:
            infos = socket.getaddrinfo(cand, None, socket.AF_INET)
            if infos:
                ip = infos[0][4][0]
                if _is_usable_lan_ip(ip):
                    return ip
        except OSError:
            pass
    out = _run_brief_cmd(
        [dnssd_bin, "-G", "v4", hostname],
        wait_sec=1.5,
        stop_when=lambda t: bool(_IPV4_RE.search(t)),
    )
    for line in out.splitlines():
        m = _IPV4_RE.search(line)
        if m and _is_usable_lan_ip(m.group(1)):
            return m.group(1)
    return ""


def _discover_macos_dnssd(timeout: float = 1.4) -> dict[str, dict]:
    """Use macOS native mDNSResponder via /usr/bin/dns-sd (respects Bonjour permissions)."""
    if sys.platform != "darwin":
        return {}
    dnssd_bin = ZC.find_binary("dns-sd")
    if not dnssd_bin or not os.path.isfile(dnssd_bin):
        return {}

    browse_wait = max(0.5, min(0.9, timeout * 0.6))
    instances: list[tuple[str, str]] = []
    seen_inst: set[tuple[str, str]] = set()
    with ThreadPoolExecutor(max_workers=len(MDNS_SERVICES)) as pool:
        futs = {
            pool.submit(_run_brief_cmd, [dnssd_bin, "-B", svc.removesuffix(".local"), "local."], browse_wait): svc
            for svc in MDNS_SERVICES
        }
        for fut in as_completed(futs):
            out = fut.result()
            for line in out.splitlines():
                m = _DNSSD_ADD_RE.search(line)
                if m:
                    svc_type = m.group(1).rstrip(".")
                    inst_name = m.group(2).strip()
                    key = (svc_type, inst_name)
                    if key not in seen_inst:
                        seen_inst.add(key)
                        instances.append(key)

    def _lookup_one(pair: tuple[str, str]):
        svc_type, inst_name = pair
        lk_out = _run_brief_cmd(
            [dnssd_bin, "-L", inst_name, svc_type, "local."],
            wait_sec=2.2,
            stop_when=lambda t: "can be reached at" in t and ("=" in t.split("can be reached at", 1)[-1]),
        )
        info = parse_dnssd_lookup(lk_out)
        ip = _resolve_mdns_hostname(info["hostname"], dnssd_bin)
        return svc_type, info, ip

    found: dict[str, dict] = {}
    if instances:
        with ThreadPoolExecutor(max_workers=min(8, len(instances))) as pool:
            for svc_type, info, ip in pool.map(_lookup_one, instances[:12]):
                if not ip:
                    continue
                entry = found.setdefault(ip, {
                    "ip": ip,
                    "platform": "",
                    "device_id": "",
                    "services": set(),
                    "hosts": set(),
                    "sources": set(),
                    "hint_ports": set(),
                })
                entry["sources"].add("dns-sd")
                svc_norm = svc_type.lower().removesuffix(".")
                if not svc_norm.endswith(".local"):
                    svc_norm += ".local"
                entry["services"].add(svc_norm)
                if info["hostname"]:
                    entry["hosts"].add(info["hostname"])
                if info.get("port"):
                    entry["hint_ports"].add(int(info["port"]))
                txt = info["txt"]
                if txt.get("platform") and not entry["platform"]:
                    entry["platform"] = txt["platform"].lower()
                if (txt.get("deviceid") or txt.get("device_id") or txt.get("id")) and not entry["device_id"]:
                    entry["device_id"] = txt.get("deviceid") or txt.get("device_id") or txt.get("id") or ""
    return found


def _check_port_errno(ip: str, port: int, timeout: float = 0.28, local_ip: str = "") -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        if os.name == "nt" and local_ip:
            try:
                sock.bind((local_ip, 0))
            except OSError:
                pass
        return sock.connect_ex((ip, port))
    except OSError as e:
        return e.errno or -1
    finally:
        sock.close()


def _check_port(ip: str, port: int, timeout: float = 0.28, local_ip: str = "") -> bool:
    return _check_port_errno(ip, port, timeout=timeout, local_ip=local_ip) == 0


def _probe_host_ports(
    ip: str,
    ports: tuple[int, ...] = PROBE_PORTS,
    timeout: float = 0.28,
    local_ip: str = "",
) -> list[int]:
    return [p for p in ports if _check_port(ip, p, timeout=timeout, local_ip=local_ip)]


def _scan_subnet(lan_ip: str, timeout: float = 0.25) -> tuple[dict[str, list[int]], int, int]:
    if not lan_ip:
        return {}, 0, 0
    try:
        net = ipaddress.IPv4Network(f"{lan_ip}/24", strict=False)
    except ValueError:
        return {}, 0, 0
    targets = [str(host) for host in net.hosts() if str(host) != lan_ip]
    hits: dict[str, list[int]] = {}
    blocked = 0
    total = 0

    def _scan_one(ip: str) -> tuple[list[int], int, int]:
        open_p: list[int] = []
        b_cnt = 0
        t_cnt = 0
        for p in SCAN_PORTS:
            t_cnt += 1
            rc = _check_port_errno(ip, p, timeout=timeout, local_ip=lan_ip)
            if rc == 0:
                open_p.append(p)
            elif rc in _BLOCKED_ERRNOS:
                b_cnt += 1
        return open_p, b_cnt, t_cnt

    with ThreadPoolExecutor(max_workers=64) as ex:
        futs = {ex.submit(_scan_one, ip): ip for ip in targets}
        for fut in as_completed(futs):
            ip = futs[fut]
            try:
                open_ports, b_cnt, t_cnt = fut.result()
            except Exception:
                continue
            blocked += b_cnt
            total += t_cnt
            if open_ports:
                hits[ip] = open_ports
    return hits, blocked, total


def parse_arp_output_with_mac(output: str, own_ip: str = "") -> tuple[dict[str, str], dict[str, str]]:
    """Extract ({ip: hostname}, {ip: mac}) from cross-platform `arp -a` output."""
    hosts: dict[str, str] = {}
    macs: dict[str, str] = {}
    current_iface = ""
    iface_re = re.compile(r"^(?:Interface|Интерфейс)\s*:\s*(\d{1,3}(?:\.\d{1,3}){3})", re.I)
    for raw_line in (output or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        m_iface = iface_re.match(line)
        if m_iface:
            current_iface = m_iface.group(1)
            continue
        if current_iface and own_ip and current_iface != own_ip:
            continue
        low = line.lower()
        if "incomplete" in low or "00-00-00-00-00-00" in low or "ff-ff-ff-ff-ff-ff" in low or "ff:ff:ff:ff:ff:ff" in low:
            continue
        m_host = _ARP_HOST_RE.match(line)
        if m_host:
            hostname, ip = m_host.group(1), m_host.group(2)
            if hostname == "?":
                hostname = ""
            mac = _norm_mac(line)
            if current_iface and not mac:
                continue
            if _is_usable_lan_ip(ip, own_ip):
                hosts[ip] = hostname.removesuffix(".local").removesuffix(".")
                if mac:
                    macs[ip] = mac
            continue
        m_ip = _IPV4_RE.search(line)
        if m_ip:
            ip = m_ip.group(1)
            mac = _norm_mac(line)
            if current_iface and not mac:
                continue
            if _is_usable_lan_ip(ip, own_ip):
                hosts.setdefault(ip, "")
                if mac:
                    macs.setdefault(ip, mac)
    return hosts, macs


def parse_arp_output(output: str, own_ip: str = "") -> dict[str, str]:
    """Extract live {ip: hostname_or_empty} entries from cross-platform `arp -a` output."""
    hosts, _macs = parse_arp_output_with_mac(output, own_ip=own_ip)
    return hosts


def _read_arp_table_with_mac(own_ip: str = "") -> tuple[dict[str, str], dict[str, str]]:
    try:
        arp_bin = ZC.find_binary("arp")
        kwargs = {"capture_output": True, "timeout": 3.0}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            [arp_bin, "-a"],
            **kwargs,
        )
        text = proc.stdout.decode("utf-8", errors="replace")
        return parse_arp_output_with_mac(text, own_ip=own_ip)
    except Exception:
        return {}, {}


def _read_arp_table(own_ip: str = "") -> dict[str, str]:
    hosts, _macs = _read_arp_table_with_mac(own_ip=own_ip)
    return hosts


# ---------------- Combined discovery ----------------

def _station_name(platform: str, hostname: str) -> str:
    p = (platform or "").strip().lower()
    if p in PLATFORM_LABELS:
        return PLATFORM_LABELS[p]
    for key, label in PLATFORM_LABELS.items():
        if key in p:
            return label
    hlow = (hostname or "").lower()
    if "yandex" in hlow or "quasar" in hlow or "station" in hlow:
        return "Яндекс Станция"
    if hostname:
        return hostname
    return "Яндекс Станция"


def _build_hint(is_station: bool, ssh_ready: bool, adb_open: bool, yandex_api: bool, ssh_port_22: bool) -> str:
    if is_station and ssh_ready:
        return "Готова к подключению (SSH :2222 открыт)"
    if is_station and ssh_port_22:
        return "Колонка найдена (SSH :22 открыт — проверь порт)"
    if is_station and adb_open:
        return "Колонка найдена, открыт ADB (:5555) — SSH (:2222) ещё не настроен"
    if is_station and yandex_api:
        return "Колонка найдена, но SSH (:2222) пока не включён"
    if ssh_ready:
        return "Открыт SSH :2222 (возможно, это колонка)"
    return "Устройство в локальной сети"


def _ip_sort_key(ip: str) -> tuple[int, ...]:
    try:
        return tuple(int(part) for part in ip.split("."))
    except ValueError:
        return (999, 999, 999, 999)


def discover_devices(timeout: float = 1.4, scan_subnet: bool = True) -> dict:
    """Discover Yandex Stations and other LAN devices without external dependencies."""
    t0 = time.monotonic()
    lan_ip = ZC.detect_lan_ip()
    subnet = str(ipaddress.IPv4Network(f"{lan_ip}/24", strict=False)) if lan_ip else ""

    with ThreadPoolExecutor(max_workers=3) as pool:
        mdns_fut = pool.submit(_discover_mdns, timeout, lan_ip)
        dnssd_fut = pool.submit(_discover_macos_dnssd, timeout) if sys.platform == "darwin" else None
        scan_fut = pool.submit(_scan_subnet, lan_ip, 0.25) if (scan_subnet and lan_ip) else None
        mdns_hits = mdns_fut.result()
        dnssd_hits = dnssd_fut.result() if dnssd_fut else {}
        scan_res = scan_fut.result() if scan_fut else ({}, 0, 0)

    if isinstance(scan_res, tuple):
        scan_hits, blocked_cnt, total_probes = scan_res
    else:
        scan_hits, blocked_cnt, total_probes = scan_res, 0, 0

    for ip, d_entry in dnssd_hits.items():
        if ip not in mdns_hits:
            mdns_hits[ip] = d_entry
        else:
            mdns_hits[ip]["services"].update(d_entry.get("services") or set())
            mdns_hits[ip]["sources"].update(d_entry.get("sources") or set())
            mdns_hits[ip].setdefault("hint_ports", set()).update(d_entry.get("hint_ports") or set())
            if not mdns_hits[ip].get("platform") and d_entry.get("platform"):
                mdns_hits[ip]["platform"] = d_entry["platform"]

    arp_hosts, arp_macs = _read_arp_table_with_mac(own_ip=lan_ip)

    if os.name == "nt" and len(scan_hits) > 30:
        scan_hits = {
            ip: ports
            for ip, ports in scan_hits.items()
            if ip in mdns_hits or bool(arp_macs.get(ip))
        }

    merged: dict[str, dict] = {}
    all_ips = set(mdns_hits) | set(scan_hits) | set(arp_hosts)
    for ip in all_ips:
        if not _is_usable_lan_ip(ip, own_ip=lan_ip):
            continue
        m = mdns_hits.get(ip) or {}
        ports = set(scan_hits.get(ip) or []) | set(m.get("hint_ports") or [])
        sources = set(m.get("sources") or [])
        if ip in scan_hits:
            sources.add("port_scan")
        if ip in arp_hosts:
            sources.add("arp")
        merged[ip] = {
            "ip": ip,
            "mac": arp_macs.get(ip, ""),
            "platform": m.get("platform", ""),
            "services": set(m.get("services") or []),
            "hostname": arp_hosts.get(ip, ""),
            "ports": ports,
            "sources": sources,
        }

    # Probe exact ports for any mDNS hits so SSH/ADB badges are accurate
    mdns_only = [ip for ip in mdns_hits if ip in merged and ip not in scan_hits]
    if mdns_only:
        with ThreadPoolExecutor(max_workers=16) as ex:
            futs = {ex.submit(_probe_host_ports, ip, PROBE_PORTS, 0.3, lan_ip): ip for ip in mdns_only}
            for fut in as_completed(futs):
                ip = futs[fut]
                try:
                    merged[ip]["ports"].update(fut.result())
                except Exception:
                    pass
    # Also check port 22 on port-scan hits that don't have 2222
    need_22 = [ip for ip, item in merged.items() if ip in scan_hits and 2222 not in item["ports"]]
    if need_22:
        with ThreadPoolExecutor(max_workers=16) as ex:
            futs = {ex.submit(_check_port, ip, 22, 0.25, lan_ip): ip for ip in need_22}
            for fut in as_completed(futs):
                ip = futs[fut]
                try:
                    if fut.result():
                        merged[ip]["ports"].add(22)
                except Exception:
                    pass

    stations: list[dict] = []
    others: list[dict] = []
    for ip, item in merged.items():
        ports = sorted(item["ports"])
        svcs = item["services"]
        has_yio = "_yandexio._tcp.local" in svcs
        has_spotify = "_spotify-connect._tcp.local" in svcs
        yandex_api = 1961 in item["ports"]
        ssh_2222 = 2222 in item["ports"]
        ssh_22 = 22 in item["ports"]
        adb_open = 5555 in item["ports"]
        is_station = bool(has_yio or yandex_api or item["platform"])

        record = {
            "ip": ip,
            "mac": item.get("mac", ""),
            "name": _station_name(item["platform"], item["hostname"]) if is_station else (item["hostname"] or "Устройство в сети"),
            "platform": item["platform"],
            "is_station": is_station,
            "ports": ports,
            "ssh_port": 2222 if ssh_2222 else (22 if ssh_22 else 2222),
            "ssh_ready": ssh_2222,
            "adb_open": adb_open,
            "yandex_api": yandex_api,
            "spotify_connect": has_spotify,
            "sources": sorted(item["sources"]),
            "hint": _build_hint(is_station, ssh_2222, adb_open, yandex_api, ssh_22),
        }
        if is_station:
            stations.append(record)
        else:
            others.append(record)

    stations.sort(key=lambda r: (0 if r["ssh_ready"] else 1, 0 if r["yandex_api"] else 1, _ip_sort_key(r["ip"])))
    others.sort(key=lambda r: (0 if r["ssh_ready"] else 1, 0 if r["adb_open"] else 1, _ip_sort_key(r["ip"])))

    permission_blocked = bool(
        not stations
        and not others
        and lan_ip
        and total_probes >= 20
        and (blocked_cnt / max(1, total_probes)) >= 0.8
    )
    permission_hint = ""
    if permission_blocked:
        if sys.platform == "darwin":
            permission_hint = (
                "macOS заблокировала доступ приложения к локальной сети. "
                "Открой «Системные настройки → Конфиденциальность и безопасность → Локальная сеть», "
                "включи переключатель для «Станция Жора» и нажми «Повторить поиск»."
            )
        elif os.name == "nt":
            permission_hint = (
                "Брандмауэр Windows может блокировать поиск устройств. "
                "Разреши «Станция Жора» доступ к частным сетям и повтори поиск."
            )

    return {
        "ok": True,
        "lan_ip": lan_ip,
        "subnet": subnet,
        "elapsed_ms": int((time.monotonic() - t0) * 1000),
        "stations": stations,
        "others": others,
        "permission_blocked": permission_blocked,
        "permission_hint": permission_hint,
    }
