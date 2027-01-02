#!/usr/bin/env python3
"""Unit tests for pure-Python ADB client and Station Zhora provisioner."""
from __future__ import annotations

import importlib.util
import os
import socket
import struct
import tempfile
import threading
import time
import unittest
from pathlib import Path

from provisioner import zhora_adb as ZA
from provisioner import zhora_provisioner as ZPROV


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise EOFError("closed")
        buf.extend(chunk)
    return bytes(buf)


def _read_msg(sock: socket.socket) -> tuple[int, int, int, bytes]:
    hdr = _recv_exact(sock, ZA.HEADER_SIZE)
    cmd, arg0, arg1, length, _crc, magic = struct.unpack(ZA.HEADER_FMT, hdr)
    assert (cmd ^ 0xFFFFFFFF) == magic
    payload = _recv_exact(sock, length) if length else b""
    return cmd, arg0, arg1, payload


def _send_msg(sock: socket.socket, cmd: int, arg0: int, arg1: int, payload: bytes = b"") -> None:
    sock.sendall(ZA._pack_msg(cmd, arg0, arg1, payload))


class MockAdbServer:
    """Tiny loopback ADB server supporting CNXN, shell, sync SEND/RECV, or AUTH."""

    def __init__(
        self,
        require_auth: bool = False,
        max_data: int = ZA.MAX_DATA,
        send_stale_clse_before_sync: bool = False,
        hang_on_open: bool = False,
        hold_shell_pty: bool = False,
    ):
        self.require_auth = require_auth
        self.max_data = max_data
        self.send_stale_clse_before_sync = send_stale_clse_before_sync
        self.hang_on_open = hang_on_open
        self.hold_shell_pty = hold_shell_pty
        self.files: dict[str, bytes] = {"/etc/sample.txt": b"hello-from-station"}
        self.last_shell_cmd = ""
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(4)
        self.port = self._sock.getsockname()[1]
        self._stop = False
        self._t = threading.Thread(target=self._serve, daemon=True)
        self._t.start()

    def close(self) -> None:
        self._stop = True
        try:
            self._sock.close()
        except OSError:
            pass

    def _serve(self) -> None:
        while not self._stop:
            try:
                conn, _ = self._sock.accept()
            except OSError:
                break
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn: socket.socket) -> None:
        try:
            cmd, _a0, _a1, _pl = _read_msg(conn)
            if cmd != ZA.A_CNXN:
                return
            if self.require_auth:
                _send_msg(conn, ZA.A_AUTH, 1, 0, b"token1234")
                return
            _send_msg(conn, ZA.A_CNXN, ZA.A_VERSION, self.max_data, b"device::ro.product.name=mock\x00")
            next_rid = 100
            while not self._stop:
                try:
                    cmd, a0, _a1, pl = _read_msg(conn)
                except EOFError:
                    break
                if cmd != ZA.A_OPEN:
                    continue
                if self.hang_on_open:
                    time.sleep(5.0)
                    break
                lid = a0
                rid = next_rid
                next_rid += 1
                dest = pl.rstrip(b"\x00").decode("utf-8", errors="replace")
                if self.send_stale_clse_before_sync and dest == "sync:":
                    # Send a stale CLSE for a different local_id before replying OKAY.
                    _send_msg(conn, ZA.A_CLSE, rid - 1, max(0, lid - 1))
                _send_msg(conn, ZA.A_OKAY, rid, lid)
                if dest.startswith("shell:"):
                    self.last_shell_cmd = dest[6:]
                    if self.hold_shell_pty and "restart-daemon" in self.last_shell_cmd:
                        _send_msg(conn, ZA.A_WRTE, rid, lid, b"started\n__ZHORA_RC=0__\n")
                        _read_msg(conn)  # OKAY
                        # Simulate a background daemon holding the PTY open (no A_CLSE from adbd).
                        continue
                    out = b"mock-ok\n__ZHORA_RC=0__\n"
                    if "fail-me" in self.last_shell_cmd:
                        out = b"boom\n__ZHORA_RC=42__\n"
                    _send_msg(conn, ZA.A_WRTE, rid, lid, out)
                    _read_msg(conn)  # OKAY
                    _send_msg(conn, ZA.A_CLSE, rid, lid)
                elif dest == "sync:":
                    self._handle_sync(conn, rid, lid)
        except Exception:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def _handle_sync(self, conn: socket.socket, rid: int, lid: int) -> None:
        sbuf = bytearray()
        def read_sync(n: int) -> bytes:
            while len(sbuf) < n:
                c, _a0, _a1, p = _read_msg(conn)
                if c == ZA.A_WRTE:
                    if self.send_stale_clse_before_sync:
                        _send_msg(conn, ZA.A_CLSE, rid - 1, max(0, lid - 1))
                    sbuf.extend(p)
                    _send_msg(conn, ZA.A_OKAY, rid, lid)
                elif c == ZA.A_CLSE:
                    raise EOFError()
            res = bytes(sbuf[:n])
            del sbuf[:n]
            return res

        while True:
            try:
                req_id = read_sync(4)
                req_len = struct.unpack("<I", read_sync(4))[0]
            except EOFError:
                break
            if req_id == b"SEND":
                spec = read_sync(req_len).decode("utf-8")
                path = spec.split(",", 1)[0]
                data = bytearray()
                while True:
                    cid = read_sync(4)
                    clen = struct.unpack("<I", read_sync(4))[0]
                    if cid == b"DATA":
                        data.extend(read_sync(clen))
                    elif cid == b"DONE":
                        break
                self.files[path] = bytes(data)
                _send_msg(conn, ZA.A_WRTE, rid, lid, b"OKAY\x00\x00\x00\x00")
                _read_msg(conn)  # OKAY
            elif req_id == b"RECV":
                path = read_sync(req_len).decode("utf-8")
                if path not in self.files:
                    msg = b"No such file"
                    pkt = b"FAIL" + struct.pack("<I", len(msg)) + msg
                    _send_msg(conn, ZA.A_WRTE, rid, lid, pkt)
                    _read_msg(conn)
                else:
                    raw = self.files[path]
                    pkt = b"DATA" + struct.pack("<I", len(raw)) + raw + b"DONE\x00\x00\x00\x00"
                    if len(pkt) <= self.max_data:
                        _send_msg(conn, ZA.A_WRTE, rid, lid, pkt)
                        _read_msg(conn)
                    else:
                        for off in range(0, len(pkt), self.max_data):
                            _send_msg(conn, ZA.A_WRTE, rid, lid, pkt[off : off + self.max_data])
                            _read_msg(conn)
            elif req_id == b"QUIT":
                _send_msg(conn, ZA.A_CLSE, rid, lid)
                break


class FakeTransport(ZPROV.StationTransport):
    kind = "adb"

    def __init__(self, marker_style: str = "dir", ww_supported: bool = True):
        self.marker_style = marker_style
        self.ww_supported = ww_supported
        self.commands: list[str] = []
        self.pushed: dict[str, bytes] = {}
        self.files: dict[str, bytes] = {
            "/system/vendor/quasar/launch.json": b"{}",
            "/system/vendor/quasar/ota_script.pub": b"PUB",
            "/system/vendor/quasar/device_ota_update.sh": b"#!/bin/sh",
            "/system/vendor/quasar/quasar.cfg": b"{}",
        }

    def run(self, cmd: str, timeout: float = 30.0) -> tuple[int, str]:
        self.commands.append(cmd)
        if "UID=$(id -u" in cmd:
            return 0, "\n".join([
                "UID=0",
                "ARCH=armv7l",
                "VER=0.369.1.46",
                "FREE_KB=204800",
                f"MARKER_STYLE={self.marker_style}",
                "OTA_STUB=1",
                "UPDATESD=0",
                "SSH_INIT=1",
                "SSH_RUN=1",
                "QB_INST=1",
                "QB_HEALTHY=1",
                "SOL_INST=1",
                "SOL_RUN=0",
                "SOL_KEY=1",
                f"WW_SUP={'1' if self.ww_supported else '0'}",
                "WW_INST=1",
                "WW_VER=ru-RU-custom-zhora-only-v1-int8-io",
                "WW_NOVAL=1",
            ])
        if "yandex-noupdate.sh status" in cmd:
            return 0, "ota key: подменён\napplier: заглушён"
        return 0, "ok"

    def push_bytes(self, data: bytes, remote_path: str, mode: int = 0o644, on_progress=None) -> None:
        self.pushed[remote_path] = data
        if on_progress:
            on_progress(len(data), len(data))

    def pull_bytes(self, remote_path: str) -> bytes:
        return self.files[remote_path]


class TestAdbAndProvisioner(unittest.TestCase):
    def test_targeted_dhcp_parse_and_build(self):
        import struct
        from provisioner.equasar import targeted_dhcp as TD

        self.assertEqual(TD.parse_mac("4:ba:d6:4b:e6:fe"), bytes.fromhex("04bad64be6fe"))
        self.assertEqual(TD.parse_mac("3c:0b:4f:dd:51:f2"), bytes.fromhex("3c0b4fdd51f2"))
        self.assertEqual(TD.parse_mac("aa-bb-cc-dd-ee-ff"), bytes.fromhex("aabbccddeeff"))

        # Construct a synthetic DHCPREQUEST (INIT-REBOOT)
        hdr = bytearray(236)
        struct.pack_into("!BBBBIHH", hdr, 0, 1, 1, 6, 0, 0x12345678, 0, 0x8000)
        hdr[28:34] = bytes.fromhex("3c0b4fdd51f2")
        opts = b"\x63\x82\x53\x63" + bytes([53, 1, 3]) + bytes([50, 4]) + socket.inet_aton("192.168.0.115") + bytes([255])
        pkt = TD.parse_dhcp_packet(bytes(hdr) + opts)
        self.assertIsNotNone(pkt)
        assert pkt is not None
        self.assertEqual(pkt["msg_type"], TD.DHCP_REQUEST)
        self.assertEqual(pkt["requested_ip"], "192.168.0.115")
        self.assertEqual(pkt["chaddr"], bytes.fromhex("3c0b4fdd51f2"))

        ack = TD.build_dhcp_reply(
            pkt,
            TD.DHCP_ACK,
            offer_ip="192.168.0.115",
            server_ip="192.168.0.160",
            gateway_ip="192.168.0.1",
            dns_ip="192.168.0.160",
            lease_seconds=120,
        )
        self.assertGreaterEqual(len(ack), 300)
        op, ht, hl, hops, xid, secs, flags = struct.unpack("!BBBBIHH", ack[:12])
        self.assertEqual(op, 2)  # BOOTREPLY
        self.assertEqual((ht, hl, hops), (1, 6, 0))
        self.assertEqual(xid, 0x12345678)
        self.assertEqual(secs, 0)
        self.assertEqual(flags & 0x8000, 0x8000)  # broadcast flag
        self.assertEqual(socket.inet_ntoa(ack[12:16]), "0.0.0.0")  # ciaddr for INIT-REBOOT
        self.assertEqual(socket.inet_ntoa(ack[16:20]), "192.168.0.115")  # yiaddr
        self.assertEqual(socket.inet_ntoa(ack[20:24]), "192.168.0.160")  # siaddr
        self.assertIn(bytes([53, 1, 5]), ack[240:])  # DHCPACK
        self.assertIn(bytes([54, 4]) + socket.inet_aton("192.168.0.160"), ack[240:])  # Server ID
        self.assertIn(bytes([51, 4]) + struct.pack("!I", 120), ack[240:])  # Lease
        self.assertIn(bytes([58, 4]) + struct.pack("!I", 60), ack[240:])  # T1
        self.assertIn(bytes([59, 4]) + struct.pack("!I", 105), ack[240:])  # T2
        self.assertIn(bytes([1, 4]) + socket.inet_aton("255.255.255.0"), ack[240:])  # Subnet mask
        self.assertIn(bytes([28, 4]) + socket.inet_aton("192.168.0.255"), ack[240:])  # Broadcast
        self.assertIn(bytes([6, 4]) + socket.inet_aton("192.168.0.160"), ack[240:])  # DNS -> PC
        self.assertIn(bytes([3, 4]) + socket.inet_aton("192.168.0.1"), ack[240:])  # Router

        # RENEW DHCPACK echoes ciaddr; DHCPOFFER keeps ciaddr 0.0.0.0
        renew_req = dict(pkt, ciaddr="192.168.0.115", flags=0)
        renew_ack = TD.build_dhcp_reply(
            renew_req,
            TD.DHCP_ACK,
            offer_ip="192.168.0.115",
            server_ip="192.168.0.160",
            gateway_ip="192.168.0.1",
            dns_ip="192.168.0.160",
            lease_seconds=120,
        )
        self.assertEqual(struct.unpack("!H", renew_ack[10:12])[0] & 0x8000, 0x8000)
        self.assertEqual(socket.inet_ntoa(renew_ack[12:16]), "192.168.0.115")

        offer = TD.build_dhcp_reply(
            renew_req,
            TD.DHCP_OFFER,
            offer_ip="192.168.0.115",
            server_ip="192.168.0.160",
            gateway_ip="192.168.0.1",
            dns_ip="192.168.0.160",
            lease_seconds=120,
        )
        self.assertEqual(socket.inet_ntoa(offer[12:16]), "0.0.0.0")

        # Verify _send_reply sends broadcast first for DISCOVER/INIT-REBOOT (no ciaddr)
        # and unicast ciaddr first for RENEW, while logging errors properly
        sent_to = []
        logs = []

        class _FakeSock:
            def sendto(self, data, addr):
                if addr[0] == "192.168.0.255":
                    raise OSError("bcast blocked")
                sent_to.append(addr)

        srv = TD.TargetedDhcpServer(
            target_ip="192.168.0.115",
            local_ip="192.168.0.160",
            gateway_ip="192.168.0.1",
            target_mac="3c:0b:4f:dd:51:f2",
            log_fn=logs.append,
        )
        srv._send_sock = _FakeSock()  # type: ignore[assignment]
        sent, errs = srv._send_reply(ack, pkt)
        self.assertEqual(sent_to, [("255.255.255.255", 68)])
        self.assertEqual(sent, ["255.255.255.255"])
        self.assertEqual(len(errs), 1)
        self.assertIn("192.168.0.255", errs[0])

        sent_to.clear()
        sent_r, errs_r = srv._send_reply(renew_ack, renew_req)
        self.assertEqual(sent_to, [("192.168.0.115", 68), ("255.255.255.255", 68)])
        self.assertEqual(sent_r, ["192.168.0.115", "255.255.255.255"])
        self.assertEqual(len(errs_r), 1)
        self.assertIn("192.168.0.255", errs_r[0])
        srv._log_send_result("03:30:00.123", "ACK -> 192.168.0.115", sent, errs)
        self.assertTrue(any("sendto partial" in ln for ln in logs))
        self.assertFalse(any("[!] Локальный DHCP:" in ln for ln in logs))

        logs.clear()
        srv._log_send_result("03:30:00.456", "OFFER -> 192.168.0.115", [], errs)
        self.assertTrue(any("[!] Локальный DHCP: sendto errors" in ln for ln in logs))

        # DHCP_REQUEST from matched target MAC with a new requested_ip updates target_ip even if router won
        req_opts = (
            b"\x63\x82\x53\x63"
            + bytes([53, 1, 3])
            + bytes([50, 4]) + socket.inet_aton("192.168.0.114")
            + bytes([54, 4]) + socket.inet_aton("192.168.0.1")
            + bytes([255])
        )
        srv._handle_packet(bytes(hdr) + req_opts, ("0.0.0.0", 68))
        self.assertEqual(srv.target_ip, "192.168.0.114")

        # Verify on_activity_fn fires for DISCOVER and REQUEST from matched target MAC
        events = []
        srv_ev = TD.TargetedDhcpServer(
            target_ip="192.168.0.114",
            local_ip="192.168.0.160",
            gateway_ip="192.168.0.1",
            target_mac="3c:0b:4f:dd:51:f2",
            log_fn=lambda _m: None,
            on_activity_fn=events.append,
        )
        srv_ev._send_sock = _FakeSock()  # type: ignore[assignment]
        disc_opts = b"\x63\x82\x53\x63" + bytes([53, 1, 1]) + bytes([255])
        srv_ev._handle_packet(bytes(hdr) + disc_opts, ("0.0.0.0", 68))
        srv_ev._handle_packet(bytes(hdr) + req_opts, ("0.0.0.0", 68))
        self.assertEqual(events, ["DISCOVER", "REQUEST"])

        # Verify TargetedRdnssAdvertiser.trigger_burst schedules timestamps and logs
        from provisioner.equasar import targeted_rdnss as TR
        r_logs = []
        adv = TR.TargetedRdnssAdvertiser("192.168.0.114", "192.168.0.160", log_fn=r_logs.append)
        adv._started = True
        adv.trigger_burst("dhcp-request")
        self.assertEqual(len(adv._burst_times), 5)
        self.assertTrue(any("burst scheduled (dhcp-request" in ln for ln in r_logs))

        ctrl = ZPROV.RootStandController()
        cmd = ctrl._equasar_cmd(
            "activate",
            dhcp_target_ip="192.168.0.115",
            dhcp_target_mac="3c:0b:4f:dd:51:f2",
            gateway_ip="192.168.0.1",
        )
        self.assertIn("--dhcp-target-ip", cmd)
        self.assertIn("192.168.0.115", cmd)
        self.assertIn("--dhcp-target-mac", cmd)
        self.assertIn("3c:0b:4f:dd:51:f2", cmd)
        self.assertIn("--gateway-ip", cmd)

    def test_targeted_rdnss_eui64_and_packet(self):
        import struct
        from provisioner.equasar import targeted_rdnss as TR

        mac = bytes.fromhex("3c0b4fdd51f2")
        self.assertEqual(TR.mac_to_eui64_link_local(mac), "fe80::3e0b:4fff:fedd:51f2")

        src_mac = bytes.fromhex("2237719bddda")
        dns_v6 = "fe80::4e5:128c:9644:5fa6"
        ra = TR.build_router_advertisement(src_mac, dns_v6, router_lifetime=120, rdnss_lifetime=120)
        self.assertEqual(len(ra), 48)
        icmp_type, code, checksum, hop_limit, flags, router_lt, reach_t, retrans_t = struct.unpack("!BBHBBHII", ra[:16])
        # router_lifetime > 0 uses Low Preference (0x18) so PC doesn't hijack default IPv6 route
        self.assertEqual((icmp_type, code, checksum, hop_limit, flags, router_lt, reach_t, retrans_t), (134, 0, 0, 64, 0x18, 120, 0, 0))
        # Option 1: Source Link-Layer Address (8 bytes)
        self.assertEqual(ra[16:24], b"\x01\x01" + src_mac)
        # Option 25: RDNSS (24 bytes)
        opt_t, opt_len, opt_res, rdnss_lt = struct.unpack("!BBHI", ra[24:32])
        self.assertEqual((opt_t, opt_len, opt_res, rdnss_lt), (25, 3, 0, 120))
        self.assertEqual(ra[32:48], socket.inet_pton(socket.AF_INET6, dns_v6))

        # Verify RFC 4443 ICMPv6 checksum helper (used on Windows raw sockets when IPV6_CHECKSUM is unavailable)
        src_ll = "fe80::1:2:3:4"
        dst_ll = "fe80::3e0b:4fff:fedd:51f2"
        csum = TR._icmpv6_checksum(src_ll, dst_ll, ra)
        self.assertGreater(csum, 0)
        self.assertLessEqual(csum, 0xFFFF)
        ra_filled = ra[:2] + struct.pack("!H", csum) + ra[4:]
        pseudo = (
            socket.inet_pton(socket.AF_INET6, src_ll)
            + socket.inet_pton(socket.AF_INET6, dst_ll)
            + struct.pack("!II", len(ra_filled), 58)
            + ra_filled
        )
        acc = sum((pseudo[i] << 8) | pseudo[i + 1] for i in range(0, len(pseudo), 2))
        while acc >> 16:
            acc = (acc & 0xFFFF) + (acc >> 16)
        self.assertEqual((~acc) & 0xFFFF, 0)

        # Verify ULA RA packet with Option 3 (PIO, L=1, A=1) and High Router Preference (0x08)
        ula_ra = TR.build_router_advertisement(
            src_mac,
            TR.ULA_SERVER_IP,
            router_lifetime=120,
            rdnss_lifetime=120,
            prefix=TR.ULA_PREFIX,
            prefix_len=TR.ULA_PREFIX_LEN,
            valid_lifetime=120,
            preferred_lifetime=60,
        )
        self.assertEqual(len(ula_ra), 80)
        self.assertEqual(ula_ra[5], 0x18)  # Prf=11 (Low)
        pio_t, pio_len, pio_plen, pio_flags, pio_vlt, pio_plt, pio_res = struct.unpack("!BBBBIII", ula_ra[24:40])
        self.assertEqual((pio_t, pio_len, pio_plen, pio_flags, pio_vlt, pio_plt, pio_res), (3, 4, 64, 0xC0, 120, 60, 0))
        self.assertEqual(ula_ra[40:56], socket.inet_pton(socket.AF_INET6, TR.ULA_PREFIX))
        self.assertEqual(ula_ra[64:80], socket.inet_pton(socket.AF_INET6, TR.ULA_SERVER_IP))

        # Verify multi-RDNSS ULA RA packet with 80 DNS addresses (16+8+32+8+1280 = 1344 bytes)
        multi_ra = TR.build_router_advertisement(
            src_mac,
            TR.ULA_SERVER_IPS,
            router_lifetime=0,
            rdnss_lifetime=120,
            prefix=TR.ULA_PREFIX,
            prefix_len=TR.ULA_PREFIX_LEN,
            valid_lifetime=120,
            preferred_lifetime=60,
        )
        self.assertEqual(len(TR.ULA_SERVER_IPS), 80)
        self.assertEqual(multi_ra[5], 0x00)
        self.assertEqual(struct.unpack("!H", multi_ra[6:8])[0], 0)
        self.assertEqual(len(multi_ra), 16 + 8 + 32 + 8 + 16 * 80)
        m_opt_t, m_opt_len, m_opt_res, m_rdnss_lt = struct.unpack("!BBHI", multi_ra[56:64])
        self.assertEqual((m_opt_t, m_opt_len, m_opt_res, m_rdnss_lt), (25, 1 + 2 * 80, 0, 120))
        for idx, ip6 in enumerate(TR.ULA_SERVER_IPS):
            off = 64 + idx * 16
            self.assertEqual(multi_ra[off : off + 16], socket.inet_pton(socket.AF_INET6, ip6))

        # Cleanup packet sets flags=0x00 and all lifetimes to 0
        cleanup = TR.build_router_advertisement(
            src_mac,
            TR.ULA_SERVER_IP,
            router_lifetime=0,
            rdnss_lifetime=0,
            prefix=TR.ULA_PREFIX,
            valid_lifetime=0,
            preferred_lifetime=0,
        )
        self.assertEqual(cleanup[5], 0x00)
        self.assertEqual(struct.unpack("!H", cleanup[6:8])[0], 0)
        self.assertEqual(struct.unpack("!I", cleanup[32:36])[0], 0)  # PIO valid lifetime
        self.assertEqual(struct.unpack("!I", cleanup[36:40])[0], 0)  # PIO preferred lifetime
        self.assertEqual(struct.unpack("!I", cleanup[60:64])[0], 0)  # RDNSS lifetime

        # Verify _send_ra and stop() send cleanup RA with lifetime=0 and remove all ULA aliases
        sent = []
        removed = []

        class _FakeSock6:
            def sendto(self, data, addr):
                sent.append((data, addr))

            def close(self):
                pass

        orig_remove = TR.remove_ula_aliases
        TR.remove_ula_aliases = lambda iface, ips=TR.ULA_SERVER_IPS, plen=TR.ULA_PREFIX_LEN: removed.append((iface, list(ips), plen))
        try:
            adv = TR.TargetedRdnssAdvertiser(
                target_ip="192.168.0.115",
                local_ip="192.168.0.160",
                target_mac="3c:0b:4f:dd:51:f2",
                lease_seconds=120,
                log_fn=lambda _msg: None,
            )
            adv._iface = "en1"
            adv._local_ipv6 = TR.ULA_SERVER_IP
            adv._dns_ipv6_list = list(TR.ULA_SERVER_IPS)
            adv._ula_ips = list(TR.ULA_SERVER_IPS)
            adv._prefix = TR.ULA_PREFIX
            adv._ula_added = True
            adv._src_mac = src_mac
            adv._ifindex = 17
            adv._target_addrs = ["fe80::3e0b:4fff:fedd:51f2"]
            adv._target_addr_set = set(adv._target_addrs)
            adv._sock = _FakeSock6()  # type: ignore[assignment]
            adv._started = True

            self.assertTrue(adv._send_ra("fe80::3e0b:4fff:fedd:51f2", 120, 120))
            adv.stop()
        finally:
            TR.remove_ula_aliases = orig_remove

        self.assertEqual(len(sent), 2)
        self.assertEqual(sent[0][1], ("fe80::3e0b:4fff:fedd:51f2", 0, 0, 17))
        self.assertEqual(len(sent[0][0]), 16 + 8 + 32 + 8 + 16 * 80)
        self.assertEqual(struct.unpack("!H", sent[0][0][6:8])[0], 120)
        self.assertEqual(struct.unpack("!H", sent[1][0][6:8])[0], 0)
        self.assertEqual(struct.unpack("!I", sent[1][0][32:36])[0], 0)
        self.assertEqual(struct.unpack("!I", sent[1][0][60:64])[0], 0)
        self.assertEqual(removed, [("en1", list(TR.ULA_SERVER_IPS), TR.ULA_PREFIX_LEN)])

    def test_targeted_rdnss_windows_neighbor_probe_and_recv_sock(self):
        import struct
        import time
        from unittest import mock
        from provisioner.equasar import targeted_rdnss as TR

        echo = TR._build_icmpv6_echo_request(seq=7)
        self.assertEqual(len(echo), 8)
        icmp_type, icmp_code, icmp_csum, _ident, seq = struct.unpack("!BBHHH", echo)
        self.assertEqual((icmp_type, icmp_code, icmp_csum, seq), (128, 0, 0, 7))

        sent = []
        closed = []
        logs = []

        class _FakeSock:
            def __init__(self, tag):
                self._tag = tag

            def sendto(self, data, addr):
                sent.append((self._tag, data, addr))

            def close(self):
                closed.append(self._tag)

        adv = TR.TargetedRdnssAdvertiser(
            target_ip="192.168.0.114",
            local_ip="192.168.0.50",
            target_mac="3c:0b:4f:dd:51:f2",
            lease_seconds=120,
            log_fn=logs.append,
        )
        adv._iface = "Wi-Fi"
        adv._local_ipv6 = TR.ULA_SERVER_IP
        adv._dns_ipv6_list = [TR.ULA_SERVER_IP]
        adv._src_mac = bytes.fromhex("2237719bddda")
        adv._src_link_local = "fe80::1:2:3:4"
        adv._manual_checksum = True
        adv._ifindex = 10
        adv._sock = _FakeSock("send")  # type: ignore[assignment]
        adv._recv_sock = _FakeSock("recv")  # type: ignore[assignment]
        adv._started = True

        new_ll = "fe80::abcd:1234:5678:9abc"
        orig_wait = adv._stop_event.wait
        adv._stop_event.wait = lambda _t=None: False  # type: ignore[method-assign]
        try:
            with (
                mock.patch.object(TR.os, "name", "nt"),
                mock.patch.object(
                    TR,
                    "discover_target_link_local_ipv6",
                    return_value=["fe80::3e0b:4fff:fedd:51f2", new_ll],
                ),
            ):
                adv._schedule_win_neighbor_probe("dhcp-discover")
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline and new_ll not in adv._target_addrs:
                    time.sleep(0.02)
        finally:
            adv._stop_event.wait = orig_wait  # type: ignore[method-assign]

        self.assertIn(new_ll, adv._target_addrs)
        self.assertTrue(any(addr == ("ff02::1", 0, 0, 10) for _t, _d, addr in sent))
        self.assertTrue(any(addr == (new_ll, 0, 0, 10) for _t, _d, addr in sent))
        self.assertTrue(any("learned link-local via Windows neighbor probe" in ln for ln in logs))

        adv.stop()
        self.assertIn("recv", closed)
        self.assertIn("send", closed)
        self.assertIsNone(adv._recv_sock)
        self.assertIsNone(adv._sock)

    def test_targeted_rdnss_windows_start_does_not_deadlock(self):
        import threading
        import time
        from unittest import mock
        from provisioner.equasar import targeted_rdnss as TR

        created = []

        class _FakeSock:
            def __init__(self, idx):
                self.idx = idx
                self.bound = None
                self.closed = False

            def setsockopt(self, *_args, **_kwargs):
                pass

            def settimeout(self, *_args):
                pass

            def bind(self, addr):
                self.bound = addr

            def sendto(self, _data, _addr):
                return 0

            def recvfrom(self, _bufsize):
                time.sleep(0.05)
                raise OSError("closed")

            def close(self):
                self.closed = True

        def _fake_socket(*_args, **_kwargs):
            s = _FakeSock(len(created))
            created.append(s)
            return s

        adv = TR.TargetedRdnssAdvertiser(
            target_ip="192.168.0.115",
            local_ip="192.168.0.50",
            target_mac="3c:0b:4f:dd:51:f2",
            lease_seconds=120,
            log_fn=lambda _msg: None,
        )
        result = []

        def _run_start():
            result.append(adv.start())

        with (
            mock.patch.object(TR.os, "name", "nt"),
            mock.patch.object(TR, "find_iface_ipv6_and_mac", return_value=("Wi-Fi", "fe80::1", bytes.fromhex("2237719bddda"), 10)),
            mock.patch.object(TR, "add_ula_aliases", return_value=[TR.ULA_SERVER_IP]),
            mock.patch.object(TR, "remove_ula_aliases"),
            mock.patch.object(TR, "discover_target_link_local_ipv6", return_value=["fe80::3e0b:4fff:fedd:51f2"]),
            mock.patch.object(TR.socket, "socket", side_effect=_fake_socket),
        ):
            t = threading.Thread(target=_run_start, daemon=True)
            t.start()
            t.join(timeout=2.0)
            self.assertFalse(t.is_alive(), "TargetedRdnssAdvertiser.start() deadlocked on Windows")
            self.assertEqual(result, [True])
            self.assertTrue(adv._ula_added)
            self.assertIsNotNone(adv._recv_sock)
            self.assertEqual(adv._recv_sock.bound, ("::", 0))
            adv.stop()
            self.assertIsNone(adv._recv_sock)
            self.assertIsNone(adv._sock)

    def test_equasar_ula_dns_ignores_windows_connreset(self):
        import threading
        from unittest import mock
        from provisioner.equasar import equasar_server as EQ

        done = threading.Event()
        recv_calls = [0]

        class _FakeUdp6Sock:
            def setsockopt(self, *_args, **_kwargs):
                pass

            def bind(self, _addr):
                pass

            def recvfrom(self, _bufsize):
                recv_calls[0] += 1
                if recv_calls[0] == 1:
                    raise ConnectionResetError(10054, "forcibly closed")
                done.set()
                raise OSError("stop loop")

            def close(self):
                pass

        with (
            mock.patch.object(EQ.os, "name", "nt"),
            mock.patch.object(EQ.socket, "socket", return_value=_FakeUdp6Sock()),
        ):
            bound = EQ.start_ula_dns_listeners(53, ["fd42:7a68:6f72:6100::1"])
            self.assertEqual(len(bound), 1)
            self.assertTrue(done.wait(timeout=2.0), "ULA DNS listener exited after ConnectionResetError on Windows")
            self.assertGreaterEqual(recv_calls[0], 2)

        # Also verify against a real loopback IPv6 UDP socket (catches invalid ioctl on Windows)
        if socket.has_ipv6:
            real_bound = EQ.start_ula_dns_listeners(0, ["::1"])
            try:
                self.assertEqual(len(real_bound), 1)
            finally:
                for rs in real_bound:
                    rs.close()

    def test_windows_normalizes_crlf_for_noupdate_and_wakeword_words(self):
        import tempfile
        from unittest import mock

        pushed: dict[str, bytes] = {}

        class _FakeTransport:
            kind = "adb"

            def run(self, cmd, timeout=30.0):
                if "id -u" in cmd:
                    return 0, "UID=0\nOS_TYPE=buildroot\nARCH=armv7l\nPLATFORM=yandexmini_2\n"
                if "cat /sys/class/net" in cmd:
                    return 0, "3c:0b:4f:dd:51:f2\n"
                if "spotter_models/activation/alisa" in cmd:
                    return 0, "OK\n"
                return 0, "OK\n"

            def push_bytes(self, data, remote_path, mode=0o644, on_progress=None):
                pushed[remote_path] = data

            def pull_bytes(self, remote_path):
                if remote_path.endswith("spotter.json"):
                    return b'{"models":[]}'
                if remote_path.endswith("quasar.cfg"):
                    return b'{"onlineSpotterValidationDisabledTypes": []}'
                return b""

            def close(self):
                pass

        with tempfile.TemporaryDirectory() as td:
            res_root = Path(td)
            (res_root / "provisioner" / "scripts").mkdir(parents=True)
            (res_root / "provisioner" / "wakeword").mkdir(parents=True)
            (res_root / "provisioner" / "scripts" / "yandex-noupdate.sh").write_bytes(
                b"#!/bin/sh\r\necho ok\r\n"
            )
            (res_root / "provisioner" / "wakeword" / "model.tflite").write_bytes(b"TFL3\x00\x01")
            (res_root / "provisioner" / "wakeword" / "words.txt").write_bytes(b"alisa\r\nzhora\r\n")
            (res_root / "provisioner" / "wakeword" / "flags.txt.template").write_text(
                "commands 1:2\n", encoding="utf-8"
            )
            (res_root / "provisioner" / "wakeword" / "model_info.json").write_text(
                '{"version":"test-v1"}', encoding="utf-8"
            )

            job = ZPROV.ProvisionJobManager(
                transport_factory=lambda _ip, _cfg: _FakeTransport(),
                persist_config=False,
            )
            fake_info = {
                "ok": True,
                "reachable": True,
                "connected_via": "adb",
                "is_root": True,
                "os_type": "buildroot",
                "provisioning_supported": True,
                "arch": "armv7l",
                "platform": "yandexmini_2",
                "mac": "3c:0b:4f:dd:51:f2",
                "wakeword_supported": True,
                "ssh_installed": True,
                "ssh_running": True,
                "free_data_mb": 200,
                "marker_style": "dir",
            }
            import time
            old_env = os.environ.get("ZHORA_DATA_DIR")
            os.environ["ZHORA_DATA_DIR"] = td
            try:
                with (
                    mock.patch.object(ZPROV.os, "name", "nt"),
                    mock.patch.object(ZPROV, "_resource_path", side_effect=lambda rel: res_root / rel),
                    mock.patch.object(ZPROV, "inspect_station", return_value=fake_info),
                    mock.patch.object(ZPROV, "_ensure_ssh_keypair", return_value=(res_root / "id_ed25519", "ssh-ed25519 AAA test")),
                ):
                    job.start({
                        "ip": "192.168.0.115",
                        "install_ssh_ota": True,
                        "install_quasar_bridge": False,
                        "install_soloist": False,
                        "install_wakeword": True,
                        "reboot_after": False,
                        "dry_run": False,
                        "station_mode": "copilot",
                    })
                    deadline = time.monotonic() + 8.0
                    while time.monotonic() < deadline and job.status()["state"] == "running":
                        time.sleep(0.05)
                    st = job.status()
            finally:
                if old_env is None:
                    os.environ.pop("ZHORA_DATA_DIR", None)
                else:
                    os.environ["ZHORA_DATA_DIR"] = old_env

        self.assertEqual(st["state"], "done", st)
        self.assertIn("/data/opt/yandex-noupdate.sh", pushed)
        self.assertNotIn(b"\r\n", pushed["/data/opt/yandex-noupdate.sh"])
        self.assertEqual(pushed["/data/opt/yandex-noupdate.sh"], b"#!/bin/sh\necho ok\n")
        self.assertIn("/data/opt/zhora-wakeword/words.txt", pushed)
        self.assertNotIn(b"\r\n", pushed["/data/opt/zhora-wakeword/words.txt"])
        self.assertEqual(pushed["/data/opt/zhora-wakeword/words.txt"], b"alisa\nzhora\n")

    def test_windows_mid_run_dns_blocked_detection(self):
        import tempfile
        import time
        from unittest import mock

        with tempfile.TemporaryDirectory() as td:
            ctrl = ZPROV.RootStandController()
            ctrl._work_dir = Path(td)
            ctrl._running = True
            ctrl._local_ip_override = "192.168.0.50"
            ctrl._target_ip = "192.168.0.115"
            ctrl._last_dns_line_count = 0
            ctrl._last_dns_activity_ts = time.monotonic()
            ctrl._last_dns_probe_ts = 0.0
            log_dir = Path(td) / "log"
            log_dir.mkdir(parents=True, exist_ok=True)
            (log_dir / "stand.log").write_text("[*] DNS сервер слушает UDP 53\n", encoding="utf-8")
            dns_log = log_dir / "dns.log"
            dns_log.write_text(
                "2026-12-23 23:51:53 fd42:7a68:6f72:6100:d5cc:8e3a:ecfe:a67e A quasar.yandex.net -> 192.168.0.50\n",
                encoding="utf-8",
            )

            with (
                mock.patch.object(ZPROV.os, "name", "nt"),
                mock.patch.object(ctrl, "_probe_windows_local_dns_blocked", return_value=True) as probe,
            ):
                # New DNS line arrived -> not blocked and counter advances
                st1 = ctrl.status_unlocked()
                self.assertFalse(st1["dns_blocked_locally"])
                self.assertEqual(ctrl._last_dns_line_count, 1)
                probe.assert_not_called()

                # Simulate >=15s without new DNS queries -> probe fires and flags blocked
                ctrl._last_dns_activity_ts = time.monotonic() - 16.0
                ctrl._last_dns_probe_ts = 0.0
                st2 = ctrl.status_unlocked()
                self.assertTrue(st2["dns_blocked_locally"])
                probe.assert_called_once_with("192.168.0.50")

                # New DNS line arrives again -> clears blocked flag
                dns_log.write_text(
                    dns_log.read_text(encoding="utf-8")
                    + "2026-12-23 23:52:39 fd42:7a68:6f72:6100:d5cc:8e3a:ecfe:a67e A scbh.yandex.net -> 192.168.0.50\n",
                    encoding="utf-8",
                )
                st3 = ctrl.status_unlocked()
                self.assertFalse(st3["dns_blocked_locally"])
                self.assertEqual(ctrl._last_dns_line_count, 2)

    def test_extract_client_ips_filters_public_ptr_and_versions(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            ctrl = ZPROV.RootStandController()
            ctrl._work_dir = Path(td)
            ctrl._local_ip_override = "192.168.0.160"
            ctrl._target_ip = "192.168.0.115"
            log_dir = Path(td) / "log"
            log_dir.mkdir(parents=True, exist_ok=True)
            (log_dir / "dns.log").write_text(
                "\n".join([
                    "2026-12-22 04:04:42 fd42:7a68:6f72:6100:c27c:35c:da03:ba6d A quasar.yandex.ru -> 192.168.0.160",
                    "2026-12-22 04:04:52 fd42:7a68:6f72:6100:c27c:35c:da03:ba6d FORWARD 143.126.255.92.in-addr.arpa (type 12)",
                    "2026-12-22 04:04:53 192.168.0.115 A quasar.yandex.net -> 192.168.0.160",
                    "2026-12-22 04:04:54 198.18.0.1 A quasar.yandex.net -> 192.168.0.160",
                ]) + "\n",
                encoding="utf-8",
            )
            (log_dir / "local.log").write_text(
                "2026-12-22 04:04:53 OTA /check_updates?version=0.18.1.23.1873300118 -> hasUpdate:false\n"
                "2026-12-22 04:04:54 SYNC от 192.168.0.118\n",
                encoding="utf-8",
            )
            (log_dir / "stand.log").write_text(
                "[192.168.0.119] GET /get_sync_info UA=yandexmini_2/0.18.1.23 -> 200\n"
                "[dhcp] 04:23:35.548 IN REQUEST src=0.0.0.0:68 xid=0xb865c793 req=192.168.0.114 srv=192.168.0.1 ciaddr=0.0.0.0\n",
                encoding="utf-8",
            )
            ips = ctrl._extract_client_ips()
            self.assertNotIn("143.126.255.92", ips)
            self.assertNotIn("192.168.0.160", ips)
            self.assertNotIn("198.18.0.1", ips)
            self.assertNotIn("0.18.1.23", ips)
            self.assertEqual(ips, ["192.168.0.119", "192.168.0.115", "192.168.0.118", "192.168.0.114"])

    def test_equasar_dns_aaaa_reply_for_ipv6_client(self):
        import struct
        from provisioner.equasar import equasar_server as EQ

        # Build DNS query for quasar.yandex.net IN AAAA (type 28)
        qname = b"\x06quasar\x06yandex\x03net\x00"
        query = b"\x12\x34\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00" + qname + struct.pack("!HH", 28, 1)
        prev_ula = EQ.ACTIVE_ULA_IPV6
        orig_log = EQ.log_dns
        EQ.ACTIVE_ULA_IPV6 = "fd42:7a68:6f72:6100::1"
        EQ.log_dns = lambda _msg: None
        try:
            # IPv6 client gets 1 AAAA record pointing to ACTIVE_ULA_IPV6
            resp6 = EQ._dns_handle(query, client_ip="fd42:7a68:6f72:6100:c27c:35c:da03:ba6d")
            ancount6 = struct.unpack("!H", resp6[6:8])[0]
            self.assertEqual(ancount6, 1)
            ans_start = 12 + len(qname) + 4
            rtype, rclass, _ttl, rdlen = struct.unpack("!HHIH", resp6[ans_start + 2 : ans_start + 12])
            self.assertEqual((rtype, rclass, rdlen), (28, 1, 16))
            self.assertEqual(
                resp6[ans_start + 12 : ans_start + 28],
                socket.inet_pton(socket.AF_INET6, "fd42:7a68:6f72:6100::1"),
            )

            # IPv4 client still gets NODATA (ancount=0)
            resp4 = EQ._dns_handle(query, client_ip="192.168.0.115")
            ancount4 = struct.unpack("!H", resp4[6:8])[0]
            self.assertEqual(ancount4, 0)
        finally:
            EQ.ACTIVE_ULA_IPV6 = prev_ula
            EQ.log_dns = orig_log

    def test_classify_router_response_all_major_brands(self):
        cases = [
            ("dlink", "http://192.168.0.1/admin/index.html", {}, '<script src="/apps/admin/config.js"></script>', "/admin/index.html#/advanced/dns"),
            ("keenetic", "http://192.168.1.1/a/login", {"Server": "Keenetic"}, "", "/controlPanel/wired"),
            ("tplink", "http://192.168.0.1/webpages/index.html", {}, "TP-Link Archer", "/"),
            ("xiaomi", "http://192.168.31.1/cgi-bin/luci/web", {}, "MiWiFi xiaoqiang", "/cgi-bin/luci/web/setting/wan"),
            ("asus", "http://192.168.50.1/Main_Login.asp", {}, "ASUSWRT", "/Advanced_DHCP_Content.asp"),
            ("huawei", "http://192.168.3.1/", {}, "Huawei HiLink", "/"),
            ("mercusys", "http://192.168.1.1/", {}, "Mercusys", "/"),
            ("zte", "http://192.168.1.1/", {}, "RT-GM-3 Rostelecom", "/"),
            ("mikrotik", "http://192.168.88.1/", {}, "RouterOS WebFig", "/webfig/#IP:DNS"),
            ("other", "http://192.168.1.1/", {}, "Generic Router", "/"),
        ]
        for brand, url, hdrs, body, expected_path in cases:
            info = ZPROV.classify_router_response("192.168.0.1", url, hdrs, body)
            self.assertEqual(info["brand"], brand, msg=f"failed for {brand}")
            self.assertEqual(info["dns_url"], f"http://192.168.0.1{expected_path}")
            self.assertEqual(info["detected"], brand != "other")

    def test_inspect_script_detects_ld_linux_soloist(self):
        import shutil
        import subprocess

        self.assertIn("pidof soloist", ZPROV._INSPECT_SCRIPT)
        awk_expr = '!/awk|sh -c|SOL_INST|grep|dropbear|ssh/ && /(^|[[:space:]])[^[:space:]]*\\/soloist([[:space:]]|$)/ {f=1} END{exit !f}'
        self.assertIn(awk_expr, ZPROV._INSPECT_SCRIPT)
        awk_bin = shutil.which("awk")
        if not awk_bin and os.name == "nt":
            git_awk = Path(r"C:\Program Files\Git\usr\bin\awk.exe")
            if git_awk.is_file():
                awk_bin = str(git_awk)
        if not awk_bin:
            self.skipTest("awk not available")
        r_sh = subprocess.run(
            [awk_bin, awk_expr],
            input="123 root sh -c [ -x /bkupgrade/data/local/opt/soloist/bin/soloist ]\n",
            text=True,
            check=False,
        )
        self.assertNotEqual(r_sh.returncode, 0)
        r_ld = subprocess.run(
            [awk_bin, awk_expr],
            input="456 root /bkupgrade/data/local/opt/soloist/lib/ld-linux-armhf.so.3 /bkupgrade/data/local/opt/soloist/bin/soloist --flag\n",
            text=True,
            check=False,
        )
        self.assertEqual(r_ld.returncode, 0)

    def test_adb_shell_push_pull(self):
        srv = MockAdbServer()
        try:
            with ZA.AdbTcpClient("127.0.0.1", port=srv.port, timeout=5.0) as adb:
                self.assertIn("mock", adb.banner)
                rc, out = adb.shell("echo hi")
                self.assertEqual(rc, 0)
                self.assertEqual(out.strip(), "mock-ok")

                rc2, out2 = adb.shell("fail-me")
                self.assertEqual(rc2, 42)
                self.assertIn("boom", out2)

                payload = b"Z" * 150000
                progress = []
                adb.push_bytes(payload, "/tmp/big.bin", mode=0o755, on_progress=lambda s, t: progress.append((s, t)))
                self.assertEqual(srv.files["/tmp/big.bin"], payload)
                self.assertEqual(progress[-1], (len(payload), len(payload)))

                got = adb.pull_bytes("/etc/sample.txt")
                self.assertEqual(got, b"hello-from-station")
        finally:
            srv.close()

    def test_adb_auth_error(self):
        srv = MockAdbServer(require_auth=True)
        try:
            with self.assertRaises(ZA.AdbAuthError):
                ZA.AdbTcpClient("127.0.0.1", port=srv.port, timeout=5.0).connect()
        finally:
            srv.close()

    def test_inspect_station_parses_probe(self):
        ft = FakeTransport(marker_style="underscore")
        res = ZPROV.inspect_station("192.0.2.10", transport=ft)
        self.assertTrue(res["reachable"])
        self.assertTrue(res["is_root"])
        self.assertEqual(res["arch"], "armv7l")
        self.assertEqual(res["marker_style"], "underscore")
        self.assertTrue(res["ota_disabled"])
        self.assertTrue(res["quasar_bridge_healthy"])
        self.assertTrue(res["soloist_has_key"])
        self.assertEqual(res["free_data_mb"], 200.0)

    def test_provision_job_dry_run_and_secret_redaction(self):
        with tempfile.TemporaryDirectory() as tmp:
            old_env = os.environ.get("ZHORA_DATA_DIR")
            os.environ["ZHORA_DATA_DIR"] = tmp
            try:
                ft = FakeTransport(marker_style="dir")
                mgr = ZPROV.ProvisionJobManager(
                    transport_factory=lambda _ip, _cfg: ft,
                    persist_config=False,
                )
                secret_key = "SUPER_SECRET_SOLOIST_KEY_123456"
                res = mgr.start({
                    "ip": "192.0.2.20",
                    "install_ssh_ota": True,
                    "install_quasar_bridge": True,
                    "install_soloist": True,
                    "soloist_key": secret_key,
                    "reboot_after": True,
                    "dry_run": True,
                })
                self.assertTrue(res["ok"])
                deadline = time.monotonic() + 10.0
                while time.monotonic() < deadline:
                    st = mgr.status()
                    if st["state"] != "running":
                        break
                    time.sleep(0.05)
                st = mgr.status()
                self.assertEqual(st["state"], "done", st)
                self.assertEqual(st["percent"], 100)
                self.assertIn("/data/opt/yandex-noupdate.sh", ft.pushed)
                backups = list((Path(tmp) / "backups").glob("*/*"))
                self.assertEqual(len(backups), 4)
                # Ensure secret key never appears in logs
                joined_logs = "\n".join(st["logs"])
                self.assertNotIn(secret_key, joined_logs)
            finally:
                if old_env is None:
                    os.environ.pop("ZHORA_DATA_DIR", None)
                else:
                    os.environ["ZHORA_DATA_DIR"] = old_env

    def test_rollback_station(self):
        ft = FakeTransport()
        res = ZPROV.rollback_station("192.0.2.30", restore_ota=True, transport=ft)
        self.assertTrue(res["ok"])
        self.assertTrue(any("control.sh rollback" in c for c in ft.commands))
        self.assertTrue(any("yandex-noupdate.sh restore" in c for c in ft.commands))
        self.assertTrue(any("activate_adb.sh.orig" in c for c in ft.commands))

    def test_equasar_certs_and_soloist_device_dir(self):
        import hashlib
        from unittest import mock

        repo_root = Path(__file__).resolve().parent.parent
        certs_repo_dir = repo_root / "provisioner" / "equasar" / "certs"
        self.assertFalse((certs_repo_dir / "quasar-all.key").exists())
        self.assertFalse((certs_repo_dir / "fullchain.pem").exists())

        eq_path = repo_root / "provisioner" / "equasar" / "equasar_server.py"
        spec = importlib.util.spec_from_file_location("test_eq_mod", str(eq_path))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        with tempfile.TemporaryDirectory() as td:
            work_dir = Path(td)
            fake_cert = b"fake-fullchain-bytes"
            fake_key = b"fake-private-key-bytes"
            fake_hashes = {
                "fullchain.pem": hashlib.sha256(fake_cert).hexdigest(),
                "quasar-all.key": hashlib.sha256(fake_key).hexdigest(),
            }
            downloads: list[str] = []

            def _fake_download(url: str, timeout: float = 60.0) -> bytes:
                downloads.append(url)
                if url.endswith("/fullchain.pem"):
                    return fake_cert
                if url.endswith("/quasar-all.key"):
                    return fake_key
                raise AssertionError(f"Unexpected URL: {url}")

            with (
                mock.patch.object(ZPROV, "EQUASAR_CERT_SHA256", fake_hashes),
                mock.patch.object(ZPROV, "_download_bytes", side_effect=_fake_download),
            ):
                cert_p, key_p = ZPROV.ensure_equasar_certs(work_dir)
                self.assertEqual(len(downloads), 2)
                self.assertEqual(cert_p.read_bytes(), fake_cert)
                self.assertEqual(key_p.read_bytes(), fake_key)

                # Second call must reuse verified cached files without downloading.
                cert_p2, key_p2 = ZPROV.ensure_equasar_certs(work_dir)
                self.assertEqual(len(downloads), 2)
                self.assertEqual(cert_p2, cert_p)
                self.assertEqual(key_p2, key_p)

            with mock.patch.object(mod, "BASE_DIR", str(work_dir)):
                found_cert, found_key = mod.find_certificates()
            self.assertEqual(Path(found_cert), work_dir / "certs" / "fullchain.pem")
            self.assertEqual(Path(found_key), work_dir / "certs" / "quasar-all.key")

            # Mismatched checksum must fail and leave no corrupt file behind.
            bad_dir = work_dir / "bad"
            with (
                mock.patch.object(ZPROV, "EQUASAR_CERT_SHA256", fake_hashes),
                mock.patch.object(ZPROV, "_download_bytes", return_value=b"corrupt-data"),
            ):
                with self.assertRaises(RuntimeError):
                    ZPROV.ensure_equasar_certs(bad_dir)
            self.assertFalse((bad_dir / "certs" / "fullchain.pem").exists())

            ctrl = ZPROV.RootStandController()
            with mock.patch.object(ZPROV, "ensure_equasar_certs", side_effect=RuntimeError("offline")):
                res = ctrl.start(mode="activate")
            self.assertFalse(res["ok"])
            self.assertIn("offline", res["error"])
            self.assertFalse(ctrl._running)

        bk_path = repo_root / "provisioner" / "soloist" / "build-kit.py"
        text = bk_path.read_text(encoding="utf-8")
        self.assertIn('os.path.join(here, "device")', text)
        self.assertTrue((bk_path.parent / "device" / "install.sh").is_file())

    def test_wakeword_artifacts_and_info(self):
        import hashlib
        import json

        ww_dir = Path(__file__).resolve().parent.parent / "provisioner" / "wakeword"
        model_p = ww_dir / "model.tflite"
        words_p = ww_dir / "words.txt"
        flags_p = ww_dir / "flags.txt.template"
        info_p = ww_dir / "model_info.json"

        self.assertTrue(model_p.is_file())
        self.assertTrue(words_p.is_file())
        self.assertTrue(flags_p.is_file())
        self.assertTrue(info_p.is_file())

        raw = model_p.read_bytes()
        self.assertLess(len(raw), 500_000)
        self.assertIn(b"right_context", raw)
        info = json.loads(info_p.read_text(encoding="utf-8"))
        self.assertEqual(hashlib.sha256(raw).hexdigest(), info["sha256"])
        self.assertIn("жора 2", words_p.read_text(encoding="utf-8"))
        api_info = ZPROV.get_wakeword_model_info()
        self.assertTrue(api_info["ok"])
        self.assertTrue(api_info["available"])

    def test_wakeword_patch_helpers(self):
        import json

        base_flags = "sample-rate 16000\ncommands 1\nstring-representations алиса\nthresholds 0.5\nsubthresholds 0.3\nuse-tts-blocker true\nversion orig\n"
        only = ZPROV.patch_wakeword_flags(base_flags, mode="zhora_only")
        self.assertIn("string-representations алиса:жора", only)
        self.assertIn("commands 1:2", only)
        self.assertIn("thresholds 0.99:", only)
        self.assertIn("use-tts-blocker false", only)
        self.assertIn("spotter-npu-model-path model.tflite", only)

        both = ZPROV.patch_wakeword_flags(base_flags, mode="zhora_and_alisa")
        self.assertNotIn("thresholds 0.99:", both)
        self.assertIn("version ru-RU-custom-zhora-alisa", both)

        cfg = '{\n  "host": "${QUASAR_HOST}",\n  "onlineSpotterValidationDisabledTypes" : [ "noise-detection", "vad" ]\n}\n'
        disabled = ZPROV.patch_quasar_cfg_online_validation(cfg, disable_activation=True)
        self.assertIn("${QUASAR_HOST}", disabled)
        self.assertIn('"activation"', disabled)
        # Idempotent
        disabled2 = ZPROV.patch_quasar_cfg_online_validation(disabled, disable_activation=True)
        self.assertEqual(disabled2.count('"activation"'), 1)
        restored = ZPROV.patch_quasar_cfg_online_validation(disabled2, disable_activation=False)
        self.assertNotIn('"activation"', restored)
        self.assertIn('"vad"', restored)

        sp = json.dumps({"models": [{"type": "activation/alisa", "url": "x"}, {"type": "vad", "url": "y"}]})
        stripped = json.loads(ZPROV.strip_activation_from_spotter_json(sp))
        self.assertEqual(len(stripped["models"]), 1)
        self.assertEqual(stripped["models"][0]["type"], "vad")

    def test_inspect_wakeword_and_provision_skip_when_unsupported(self):
        ft = FakeTransport(marker_style="dir", ww_supported=True)
        info = ZPROV.inspect_station("192.0.2.40", transport=ft)
        self.assertTrue(info["wakeword_supported"])
        self.assertTrue(info["wakeword_installed"])
        self.assertIn("zhora", info["wakeword_version"])
        self.assertTrue(info["online_validation_disabled"])

        with tempfile.TemporaryDirectory() as tmp:
            old_env = os.environ.get("ZHORA_DATA_DIR")
            os.environ["ZHORA_DATA_DIR"] = tmp
            try:
                # Unsupported speaker skips wakeword cleanly with warning
                ft_no_ww = FakeTransport(ww_supported=False)
                mgr = ZPROV.ProvisionJobManager(transport_factory=lambda _ip, _cfg: ft_no_ww, persist_config=False)
                mgr.start({
                    "ip": "192.0.2.41",
                    "install_ssh_ota": False,
                    "install_quasar_bridge": False,
                    "install_soloist": False,
                    "install_wakeword": True,
                    "reboot_after": False,
                    "dry_run": True,
                })
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline and mgr.status()["state"] == "running":
                    time.sleep(0.05)
                st = mgr.status()
                self.assertEqual(st["state"], "done")
                ww_step = next(s for s in st["steps"] if s["id"] == "install_wakeword")
                self.assertEqual(ww_step["status"], "skipped")
                self.assertTrue(any("TFLite" in w for w in st["warnings"]))

                # Supported speaker runs wakeword step in dry-run
                ft_ww = FakeTransport(ww_supported=True)
                mgr2 = ZPROV.ProvisionJobManager(transport_factory=lambda _ip, _cfg: ft_ww, persist_config=False)
                mgr2.start({
                    "ip": "192.0.2.42",
                    "install_ssh_ota": False,
                    "install_quasar_bridge": False,
                    "install_soloist": False,
                    "install_wakeword": True,
                    "wakeword_mode": "zhora_and_alisa",
                    "reboot_after": False,
                    "dry_run": True,
                })
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline and mgr2.status()["state"] == "running":
                    time.sleep(0.05)
                st2 = mgr2.status()
                self.assertEqual(st2["state"], "done")
                ww_step2 = next(s for s in st2["steps"] if s["id"] == "install_wakeword")
                self.assertEqual(ww_step2["status"], "done")
            finally:
                if old_env is None:
                    os.environ.pop("ZHORA_DATA_DIR", None)
                else:
                    os.environ["ZHORA_DATA_DIR"] = old_env

    def test_rollback_station_restore_wakeword(self):
        ft = FakeTransport()
        ft.files["/system/vendor/quasar/quasar.cfg"] = b'{"onlineSpotterValidationDisabledTypes" : [ "vad", "activation" ]}'
        res = ZPROV.rollback_station("192.0.2.50", restore_wakeword=True, transport=ft)
        self.assertTrue(res["ok"])
        self.assertTrue(any("chattr -i" in c and "rm -f $D/model.tflite" in c for c in ft.commands))
        self.assertIn("/tmp/quasar.cfg.restored", ft.pushed)
        self.assertNotIn(b'"activation"', ft.pushed["/tmp/quasar.cfg.restored"])

    def test_ssh_push_atomic_and_idempotent_install(self):
        captured = []

        class _MockProc:
            returncode = 0
            stdout = b""
            stderr = b""

        ssh_t = ZPROV.SshTransport("192.0.2.60", cfg={"station": {"ip": "192.0.2.60", "ssh_port": 2222}})
        ssh_t._exec = lambda cmd, stdin_bytes=None, timeout=30.0: (captured.append(cmd), _MockProc())[1]
        ssh_t.push_bytes(b"binary", "/data/opt/bin/dropbear", mode=0o755)
        self.assertTrue(captured)
        self.assertIn(".zhora.tmp", captured[0])
        self.assertIn("mv -f", captured[0])

        # Active SSH session with already running Dropbear must NOT call restart or overwrite binary
        with tempfile.TemporaryDirectory() as tmp:
            old_env = os.environ.get("ZHORA_DATA_DIR")
            os.environ["ZHORA_DATA_DIR"] = tmp
            try:
                ft = FakeTransport(marker_style="dir")
                ft.kind = "ssh"
                mgr = ZPROV.ProvisionJobManager(transport_factory=lambda _ip, _cfg: ft, persist_config=False)
                mgr.start({
                    "ip": "192.0.2.61",
                    "install_ssh_ota": True,
                    "install_quasar_bridge": False,
                    "install_soloist": False,
                    "install_wakeword": False,
                    "reboot_after": False,
                    "dry_run": False,
                })
                deadline = time.monotonic() + 8.0
                while time.monotonic() < deadline and mgr.status()["state"] == "running":
                    time.sleep(0.05)
                st = mgr.status()
                self.assertEqual(st["state"], "done", st)
                self.assertTrue(any('[ -f "$f" ] || touch "$f"' in c and "lsattr" in c for c in ft.commands))
                self.assertTrue(any("zhora-adb-guard" in c and "activate_adb.sh.orig" in c for c in ft.commands))
                self.assertNotIn("/data/opt/bin/dropbear", ft.pushed)
                self.assertFalse(any("S99zdropbear restart" in c for c in ft.commands))
            finally:
                if old_env is None:
                    os.environ.pop("ZHORA_DATA_DIR", None)
                else:
                    os.environ["ZHORA_DATA_DIR"] = old_env

    def test_no_busybox_incompatible_tar_or_find(self):
        src = (Path(__file__).resolve().parent.parent / "provisioner" / "zhora_provisioner.py").read_text(encoding="utf-8")
        self.assertNotIn("tar -xzf", src)
        self.assertNotIn("-maxdepth", src)

    def test_quasar_bridge_config_compatible_with_082(self):
        import zhora_config as ZC

        qb = ZC.generate_quasar_bridge_config({"station": {"ip": "192.0.2.10", "proxy_port": 8787}})
        self.assertEqual(qb["llm_api"], "chat_completions")
        self.assertNotIn("llm_reasoning_effort", qb)
        self.assertEqual(qb["listen"], "127.0.0.1:8443")
        self.assertEqual(qb["tls_cert"], "")
        self.assertEqual(qb["tls_key"], "")
        self.assertEqual(qb["allowed_ips"], ["127.0.0.1", "::1"])
        self.assertEqual(qb["mode"], "hybrid")
        self.assertFalse(qb["assistant_tools"]["enabled"])

    def test_read_tar_version(self):
        import io
        import tarfile

        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            data = b"0.8.2\n"
            info = tarfile.TarInfo("quasar-bridge-linux-arm64/VERSION")
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
        self.assertEqual(ZPROV._read_tar_version(buf.getvalue()), "0.8.2")
        self.assertEqual(ZPROV._read_tar_version(b"not-a-tar"), "")

    def test_soloist_manifest_and_hardlinks(self):
        with tempfile.TemporaryDirectory() as tmp:
            kd = Path(tmp)
            h1 = "a" * 64
            h2 = "b" * 64
            (kd / "MANIFEST.sha256").write_text(f"{h1}  ./bin/soloist\n{h2}  ./lib/libc.so.6\n", encoding="utf-8")
            parsed = ZPROV._parse_soloist_manifest(kd)
            self.assertEqual(parsed, {"bin/soloist": h1, "lib/libc.so.6": h2})

        src = (Path(__file__).resolve().parent.parent / "provisioner" / "zhora_provisioner.py").read_text(encoding="utf-8")
        self.assertIn("ln -f ", src)
        self.assertIn("{live}.old", src)
        self.assertIn("{live}.failed", src)

    def test_cleanup_step_runs_safely_before_install(self):
        step_ids = [s[0] for s in ZPROV.PROVISION_STEP_DEFS]
        self.assertIn("cleanup", step_ids)
        self.assertLess(step_ids.index("backup"), step_ids.index("cleanup"))
        self.assertLess(step_ids.index("cleanup"), step_ids.index("lock_adb_ota"))
        self.assertLess(step_ids.index("lock_adb_ota"), step_ids.index("install_quasar_bridge"))

        with tempfile.TemporaryDirectory() as tmp:
            old_env = os.environ.get("ZHORA_DATA_DIR")
            old_builder = ZPROV._build_or_reuse_soloist_kit
            os.environ["ZHORA_DATA_DIR"] = tmp
            ZPROV._build_or_reuse_soloist_kit = lambda _log: (_ for _ in ()).throw(RuntimeError("stop-test"))
            try:
                ft = FakeTransport(marker_style="dir")
                mgr = ZPROV.ProvisionJobManager(transport_factory=lambda _ip, _cfg: ft, persist_config=False)
                mgr.start({
                    "ip": "192.0.2.70",
                    "install_ssh_ota": False,
                    "install_quasar_bridge": False,
                    "install_soloist": True,
                    "soloist_key": "dummy_key_value_123456",
                    "install_wakeword": False,
                    "reboot_after": False,
                    "dry_run": False,
                })
                deadline = time.monotonic() + 8.0
                while time.monotonic() < deadline and mgr.status()["state"] == "running":
                    time.sleep(0.05)
                joined = "\n".join(ft.commands)
                self.assertIn("/data/quasar/daemons_logs/*", joined)
                self.assertIn("/bkupgrade/update*", joined)
                self.assertIn("/bkupgrade/*.img", joined)
                self.assertIn("/bkupgrade/*.zip", joined)
                self.assertIn("kill -STOP", joined)
                self.assertIn(': > "$f"', joined)
                self.assertIn("--updatesd", joined)
                self.assertIn("/bkupgrade/data/local/opt/soloist.old", joined)
                self.assertNotIn("rm -rf /data/opt/backup", joined)
                self.assertNotIn("rm -rf /data/opt/bin", joined)
                self.assertNotIn("rm -rf /data/opt/etc/dropbear", joined)
                self.assertIn("killall -9 soloist pulseaudio", joined)
                cleanup_cmds = [c for c in ft.commands if "rm -rf" in c]
                self.assertTrue(cleanup_cmds)
                for c in cleanup_cmds:
                    self.assertNotIn("/data/quasar/data/spotter_model", c)
                self.assertIn("mini2-i8", ZPROV._INSPECT_SCRIPT)
                self.assertIn("/data/quasar/data/spotter.json", ZPROV._INSPECT_SCRIPT)
                self.assertIn("/system/vendor/quasar/spotter_models/activation/alisa/model.tflite", ZPROV._INSPECT_SCRIPT)
            finally:
                ZPROV._build_or_reuse_soloist_kit = old_builder
                if old_env is None:
                    os.environ.pop("ZHORA_DATA_DIR", None)
                else:
                    os.environ["ZHORA_DATA_DIR"] = old_env


    def test_adb_pull_multipart_maxdata_4096(self):
        srv = MockAdbServer(max_data=4096)
        payload = bytes(range(256)) * 80  # 20480 bytes (> 4 * 4096)
        srv.files["/system/vendor/quasar/quasar.cfg"] = payload
        try:
            with ZA.AdbTcpClient("127.0.0.1", port=srv.port, timeout=5.0) as client:
                got = client.pull_bytes("/system/vendor/quasar/quasar.cfg", timeout=5.0)
            self.assertEqual(got, payload)
        finally:
            srv.close()

    def test_adb_push_multipart_maxdata_4096(self):
        srv = MockAdbServer(max_data=4096)
        payload = (b"zhora-block-" + bytes(range(128))) * 150  # ~21 KB (> 5 * 4096)
        try:
            with ZA.AdbTcpClient("127.0.0.1", port=srv.port, timeout=5.0) as client:
                client.push_bytes(payload, "/tmp/big.bin", mode=0o644, timeout=5.0)
            self.assertEqual(srv.files["/tmp/big.bin"], payload)
        finally:
            srv.close()

    def test_adb_ignores_stale_clse_for_other_stream(self):
        srv = MockAdbServer(max_data=4096, send_stale_clse_before_sync=True)
        payload = b"stale-clse-check-" * 400
        srv.files["/etc/stale.txt"] = payload
        try:
            with ZA.AdbTcpClient("127.0.0.1", port=srv.port, timeout=5.0) as client:
                rc, _out = client.shell("echo first", timeout=5.0)
                self.assertEqual(rc, 0)
                got = client.pull_bytes("/etc/stale.txt", timeout=5.0)
            self.assertEqual(got, payload)
        finally:
            srv.close()

    def test_adb_strict_timeout_on_hung_open(self):
        srv = MockAdbServer(hang_on_open=True)
        try:
            with ZA.AdbTcpClient("127.0.0.1", port=srv.port, timeout=2.0) as client:
                t0 = time.monotonic()
                with self.assertRaises(ZA.AdbError):
                    client.pull_bytes("/etc/sample.txt", timeout=0.5)
                elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 2.0)
        finally:
            srv.close()

    def test_provision_cancel_closes_active_transport(self):
        closed = threading.Event()
        entered_pull = threading.Event()

        class BlockingTransport(FakeTransport):
            def pull_bytes(self, remote_path: str) -> bytes:
                entered_pull.set()
                closed.wait(timeout=5.0)
                raise ZA.AdbError("socket closed by cancel")

            def close(self) -> None:
                closed.set()

        with tempfile.TemporaryDirectory() as tmp:
            old_env = os.environ.get("ZHORA_DATA_DIR")
            os.environ["ZHORA_DATA_DIR"] = tmp
            try:
                mgr = ZPROV.ProvisionJobManager(
                    transport_factory=lambda _ip, _cfg: BlockingTransport(),
                    persist_config=False,
                )
                mgr.start({
                    "ip": "192.0.2.99",
                    "install_ssh_ota": False,
                    "install_quasar_bridge": False,
                    "install_soloist": False,
                    "install_wakeword": False,
                    "reboot_after": False,
                })
                self.assertTrue(entered_pull.wait(timeout=3.0))
                mgr.cancel()
                self.assertTrue(closed.is_set())
                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline and mgr.status()["state"] == "running":
                    time.sleep(0.05)
                self.assertEqual(mgr.status()["state"], "cancelled")
            finally:
                if old_env is None:
                    os.environ.pop("ZHORA_DATA_DIR", None)
                else:
                    os.environ["ZHORA_DATA_DIR"] = old_env


    def test_adb_shell_returns_immediately_when_daemon_holds_pty(self):
        srv = MockAdbServer(hold_shell_pty=True)
        try:
            with ZA.AdbTcpClient("127.0.0.1", port=srv.port, timeout=5.0) as client:
                t0 = time.monotonic()
                rc, out = client.shell("restart-daemon", timeout=10.0)
                elapsed = time.monotonic() - t0
                self.assertEqual(rc, 0)
                self.assertEqual(out, "started")
                self.assertLess(elapsed, 1.0)
                # Same TCP connection must stay healthy for the next command.
                rc2, out2 = client.shell("echo ok", timeout=5.0)
                self.assertEqual(rc2, 0)
                self.assertEqual(out2, "mock-ok")
        finally:
            srv.close()

    def test_dropbear_init_detaches_stdio(self):
        for key_only in (True, False):
            script = ZPROV._render_dropbear_init(key_only=key_only)
            self.assertIn("</dev/null >/dev/null", script)

    def test_detect_gateway_ip_and_stand_router_ip(self):
        import zhora_config as ZC

        gw = ZC.detect_gateway_ip()
        self.assertRegex(gw, r"^\d{1,3}(?:\.\d{1,3}){3}$")
        st = ZPROV.RootStandController().status()
        self.assertIn("router_ip", st)
        self.assertRegex(st["router_ip"], r"^\d{1,3}(?:\.\d{1,3}){3}$")

    def test_equasar_local_ips_filters_vpn_and_prefers_env_ip(self):
        from unittest import mock

        eq_path = Path(__file__).resolve().parent.parent / "provisioner" / "equasar" / "equasar_server.py"
        spec = importlib.util.spec_from_file_location("test_eq_ips_mod", str(eq_path))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        old_env = os.environ.get("EQUASAR_LOCAL_IP")
        os.environ["EQUASAR_LOCAL_IP"] = "192.168.0.160"
        try:
            with (
                mock.patch.object(mod.socket, "gethostbyname_ex", return_value=("h", [], ["198.18.0.1", "100.64.1.2", "192.168.0.160"])),
                mock.patch.object(mod, "_interface_ipv4s", return_value=["198.18.0.1", "192.168.2.1"]),
            ):
                ips = mod.local_ips()
            self.assertEqual(ips[0], "192.168.0.160")
            self.assertIn("192.168.2.1", ips)
            self.assertNotIn("198.18.0.1", ips)
            self.assertNotIn("100.64.1.2", ips)
        finally:
            if old_env is None:
                os.environ.pop("EQUASAR_LOCAL_IP", None)
            else:
                os.environ["EQUASAR_LOCAL_IP"] = old_env

    def test_stand_extract_client_ips_hotspot_priority(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctrl = ZPROV.RootStandController()
            ctrl._work_dir = Path(tmp)
            ctrl._local_ip_override = "192.168.0.160"
            log_dir = ctrl._work_dir / "log"
            log_dir.mkdir(parents=True, exist_ok=True)
            (log_dir / "dns.log").write_text(
                "2026-12-22 00:00:01 192.168.2.15 A quasar.yandex.net -> 192.168.2.1\n"
                "2026-12-22 00:00:02 192.168.0.160 A example.com -> 1.2.3.4\n"
                "2026-12-22 00:00:03 192.168.2.20 FORWARD ntp.org (type 1)\n",
                encoding="utf-8",
            )
            (log_dir / "local.log").write_text(
                "2026-12-22 00:00:04 GET /favicon.ico от 192.168.2.99 -> 404 (браузерный шум)\n"
                "2026-12-22 00:00:05 GET /generate_204 от 192.168.2.18 -> 204\n",
                encoding="utf-8",
            )
            cands = ctrl._extract_client_ips()
            self.assertEqual(cands, ["192.168.2.15", "192.168.2.18", "192.168.2.20"])

    def test_stand_extract_client_ips_from_stand_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctrl = ZPROV.RootStandController()
            ctrl._work_dir = Path(tmp)
            ctrl._local_ip_override = "192.168.0.160"
            log_dir = ctrl._work_dir / "log"
            log_dir.mkdir(parents=True, exist_ok=True)
            (log_dir / "dns.log").write_text(
                "2026-12-22 01:03:22 192.168.0.1 A quasar.yandex.net -> 192.168.0.160\n",
                encoding="utf-8",
            )
            (log_dir / "stand.log").write_text(
                "  <<< [SYNC←] GET /get_sync_info?platform=yandexmini_2 от 192.168.0.115\n"
                "[192.168.0.115] GET /glagol/family_device_list UA=- -> 200\n",
                encoding="utf-8",
            )
            cands = ctrl._extract_client_ips()
            self.assertEqual(cands[0], "192.168.0.115")

    def test_macos_stand_server_ready_with_tcp53_conflict(self):
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            ctrl = ZPROV.RootStandController()
            ctrl._work_dir = Path(tmp)
            ctrl._local_ip_override = "192.168.0.160"
            log_dir = ctrl._work_dir / "log"
            log_dir.mkdir(parents=True, exist_ok=True)
            stand_log = log_dir / "stand.log"

            stand_log.write_text(
                "[*] DNS сервер слушает UDP 53 (quasar.* -> 192.168.0.160)\n"
                "[!] IPv6 DNS :53 недоступен: [Errno 48] Address already in use\n"
                "[!] Ошибка запуска DNS на порту 53: [Errno 48] Address already in use\n"
                "[*] DNS6 ULA-сокеты слушают :53 на 80 адресах\n",
                encoding="utf-8",
            )
            with (
                mock.patch.object(ZPROV.sys, "platform", "darwin"),
                mock.patch.object(ZPROV.os, "name", "posix"),
            ):
                st = ctrl.status_unlocked()
            self.assertTrue(st["server_ready"])
            self.assertEqual(st["port_warnings"], [])

            stand_log.write_text(
                stand_log.read_text(encoding="utf-8")
                + "[!] Ошибка запуска HTTPS на порту 443: [Errno 48] Address already in use\n",
                encoding="utf-8",
            )
            with (
                mock.patch.object(ZPROV.sys, "platform", "darwin"),
                mock.patch.object(ZPROV.os, "name", "posix"),
            ):
                st2 = ctrl.status_unlocked()
            self.assertFalse(st2["server_ready"])
            self.assertTrue(any("443" in w for w in st2["port_warnings"]))

    def test_macos_dns_forward_fast_upstream_and_cache(self):
        import importlib.util
        import struct
        from unittest import mock

        eq_path = Path(__file__).resolve().parent.parent / "provisioner" / "equasar" / "equasar_server.py"
        spec = importlib.util.spec_from_file_location("test_eq_darwin_fwd", str(eq_path))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        def _query(txid: bytes, name: str, qtype: int = 1) -> bytes:
            labels = b"".join(bytes([len(p)]) + p.encode("ascii") for p in name.split(".")) + b"\x00"
            return txid + b"\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00" + labels + struct.pack("!HH", qtype, 1)

        sent_to: list[tuple[str, int]] = []
        sockopts: list[tuple] = []

        class FakeSock:
            def __init__(self, *_a, **_kw):
                self._last_tx = b"\x00\x00"

            def setsockopt(self, *args):
                sockopts.append(args)

            def settimeout(self, _t):
                pass

            def sendto(self, data, addr):
                sent_to.append(addr)
                self._last_tx = data[:2]

            def recvfrom(self, _n):
                return self._last_tx + b"\x81\x80\x00\x01\x00\x01\x00\x00\x00\x00ok", ("1.1.1.1", 53)

            def close(self):
                pass

        old_platform = mod.sys.platform
        try:
            mod.sys.platform = "darwin"
            mod._DARWIN_DNS_CACHE.clear()
            with (
                mock.patch.object(mod, "_darwin_lan_ifindex", return_value=15),
                mock.patch.object(mod.socket, "socket", FakeSock),
            ):
                r1 = mod._dns_forward(_query(b"\x11\x22", "3.ru.pool.ntp.org", 1))
                self.assertIsNotNone(r1)
                self.assertEqual(r1[:2], b"\x11\x22")
                self.assertEqual(sent_to, [("1.1.1.1", 53)])
                self.assertIn((mod.socket.IPPROTO_IP, 25, struct.pack("I", 15)), sockopts)

                # Cached hit returns immediately with new txid and no extra socket call
                r2 = mod._dns_forward(_query(b"\xaa\xbb", "3.ru.pool.ntp.org", 1))
                self.assertIsNotNone(r2)
                self.assertEqual(r2[:2], b"\xaa\xbb")
                self.assertEqual(r2[2:], r1[2:])
                self.assertEqual(sent_to, [("1.1.1.1", 53)])

            # If IP_BOUND_IF fails, fall back cleanly to unbound socket
            mod._DARWIN_DNS_CACHE.clear()
            fb_sent: list[tuple[tuple[str, int], bool]] = []

            class FallbackSock:
                def __init__(self, *_a, **_kw):
                    self._last_tx = b"\x00\x00"
                    self._bound = False

                def setsockopt(self, *args):
                    if args[1] == 25:
                        self._bound = True
                        raise OSError(22, "Invalid argument")

                def settimeout(self, _t):
                    pass

                def sendto(self, data, addr):
                    fb_sent.append((addr, self._bound))
                    self._last_tx = data[:2]

                def recvfrom(self, _n):
                    return self._last_tx + b"\x81\x80\x00\x01\x00\x01\x00\x00\x00\x00ok", ("1.1.1.1", 53)

                def close(self):
                    pass

            with (
                mock.patch.object(mod, "_darwin_lan_ifindex", return_value=15),
                mock.patch.object(mod.socket, "socket", FallbackSock),
            ):
                r3 = mod._dns_forward(_query(b"\x33\x44", "4.ru.pool.ntp.org", 1))
                self.assertIsNotNone(r3)
                self.assertEqual(r3[:2], b"\x33\x44")
                self.assertTrue(any(addr == ("1.1.1.1", 53) and not is_b for addr, is_b in fb_sent))
        finally:
            mod._DARWIN_DNS_CACHE.clear()
            mod.sys.platform = old_platform

    def test_macos_add_ula_aliases_uses_prefix128_for_secondary(self):
        from unittest import mock
        from provisioner.equasar import targeted_rdnss as TR

        cmds: list[list[str]] = []

        def fake_run(cmd, timeout=3.0):
            cmds.append(cmd)
            if cmd[0] == "ifconfig" and len(cmd) == 2:
                return 0, (
                    "en1: flags=8863<UP>\n"
                    "\tinet6 fd42:7a68:6f72:6100::1 prefixlen 64\n"
                    "\tinet6 fd42:7a68:6f72:6100::2 prefixlen 128\n"
                    "\tinet6 fd42:7a68:6f72:6100::3 prefixlen 128\n"
                )
            return 0, ""

        with (
            mock.patch.object(TR.sys, "platform", "darwin"),
            mock.patch.object(TR.os, "name", "posix"),
            mock.patch.object(TR, "_run_cmd", side_effect=fake_run),
        ):
            added = TR.add_ula_aliases(
                "en1",
                ("fd42:7a68:6f72:6100::1", "fd42:7a68:6f72:6100::2", "fd42:7a68:6f72:6100::3"),
                prefix_len=64,
            )
        self.assertEqual(
            added,
            ["fd42:7a68:6f72:6100::1", "fd42:7a68:6f72:6100::2", "fd42:7a68:6f72:6100::3"],
        )
        alias_cmds = [c for c in cmds if "alias" in c]
        self.assertEqual(alias_cmds[0][alias_cmds[0].index("prefixlen") + 1], "64")
        self.assertEqual(alias_cmds[1][alias_cmds[1].index("prefixlen") + 1], "128")
        self.assertEqual(alias_cmds[2][alias_cmds[2].index("prefixlen") + 1], "128")

    def test_macos_dhcp_sends_offer_before_on_activity(self):
        import struct
        from unittest import mock
        from provisioner.equasar import targeted_dhcp as TD

        order: list[str] = []
        srv = TD.TargetedDhcpServer(
            target_ip="192.168.0.114",
            local_ip="192.168.0.160",
            gateway_ip="192.168.0.1",
            target_mac="3c:0b:4f:dd:51:f2",
            log_fn=lambda _msg: None,
            on_activity_fn=lambda _ev: order.append("on_activity"),
        )
        mac_b = TD.parse_mac("3c:0b:4f:dd:51:f2")
        hdr = bytearray(236)
        struct.pack_into("!BBBBIHH", hdr, 0, 1, 1, 6, 0, 0x12345678, 0, 0x8000)
        hdr[28:34] = mac_b
        pkt = bytes(hdr) + b"\x63\x82\x53\x63\x35\x01\x01\xff"

        def fake_send(_reply, _pkt):
            order.append("send_reply")
            return ["255.255.255.255"], []

        with (
            mock.patch.object(TD.sys, "platform", "darwin"),
            mock.patch.object(srv, "_send_reply", side_effect=fake_send),
        ):
            srv._handle_packet(pkt, ("0.0.0.0", 68))

        self.assertEqual(order, ["send_reply", "on_activity"])

    def test_macos_ula_dns_listener_survives_sendto_oserror(self):
        import errno
        import importlib.util
        import threading
        from unittest import mock

        eq_path = Path(__file__).resolve().parent.parent / "provisioner" / "equasar" / "equasar_server.py"
        spec = importlib.util.spec_from_file_location("test_eq_darwin_ula", str(eq_path))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        handled: list[bytes] = []
        done = threading.Event()

        class FakeUlaSock:
            def __init__(self, *_a, **_kw):
                self._step = 0

            def setsockopt(self, *_a, **_kw):
                pass

            def bind(self, _addr):
                pass

            def recvfrom(self, _n):
                self._step += 1
                if self._step == 1:
                    return b"pkt1", ("fd42:7a68:6f72:6100::abcd", 55555)
                if self._step == 2:
                    return b"pkt2", ("fd42:7a68:6f72:6100::abcd", 55556)
                done.set()
                raise OSError(errno.EBADF, "Bad file descriptor")

            def close(self):
                pass

        def fake_dispatch(_sock, data, _addr, dst_ip=None):
            if data == b"pkt1":
                raise OSError(65, "No route to host")
            handled.append(data)

        old_platform = mod.sys.platform
        old_ula = mod.ACTIVE_ULA_IPV6
        try:
            mod.sys.platform = "darwin"
            mod.ACTIVE_ULA_IPV6 = "fd42:7a68:6f72:6100::1"
            with (
                mock.patch.object(mod.socket, "socket", FakeUlaSock),
                mock.patch.object(mod, "_dns_dispatch_udp", side_effect=fake_dispatch),
            ):
                bound = mod.start_ula_dns_listeners(53, ["fd42:7a68:6f72:6100::1"])
                self.assertEqual(len(bound), 1)
                self.assertTrue(done.wait(timeout=2.0))
                self.assertEqual(handled, [b"pkt2"])
        finally:
            mod.sys.platform = old_platform
            mod.ACTIVE_ULA_IPV6 = old_ula

    def test_macos_darwin_neighbor_probe_learns_link_local(self):
        import threading
        from unittest import mock
        from provisioner.equasar import targeted_rdnss as TR

        adv = TR.TargetedRdnssAdvertiser(
            target_ip="192.168.0.114",
            local_ip="192.168.0.160",
            target_mac="3c:0b:4f:dd:51:f2",
            log_fn=lambda _msg: None,
        )
        sent_to: list[tuple] = []
        ra_sent: list[str] = []
        ra_event = threading.Event()

        class FakeSock:
            def sendto(self, _pkt, addr):
                sent_to.append(addr)

        adv._started = True
        adv._sock = FakeSock()
        adv._ifindex = 15
        adv._iface = "en1"

        def fake_send_ra(target_ll, *_a, **_kw):
            ra_sent.append(target_ll)
            ra_event.set()
            return True

        with (
            mock.patch.object(TR.sys, "platform", "darwin"),
            mock.patch.object(TR, "discover_target_link_local_ipv6", return_value=["fe80::1234:5678:9abc:def0"]),
            mock.patch.object(adv, "_send_ra", side_effect=fake_send_ra),
        ):
            adv._schedule_darwin_neighbor_probe("factory-204")
            self.assertTrue(ra_event.wait(timeout=2.0))
        self.assertEqual(sent_to, [("ff02::1", 0, 0, 15)])
        self.assertIn("fe80::1234:5678:9abc:def0", adv._target_addrs)
        self.assertEqual(ra_sent, ["fe80::1234:5678:9abc:def0"])

    def test_macos_rdnss_omits_redacted_slla_mac(self):
        from unittest import mock
        from provisioner.equasar import targeted_rdnss as TR

        real_mac = bytes.fromhex("2237719bddda")
        redacted_mac = b"\x02\x00\x00\x00\x00\x00"

        ra_with = TR.build_router_advertisement(
            real_mac,
            TR.ULA_SERVER_IP,
            router_lifetime=0,
            rdnss_lifetime=120,
            prefix=TR.ULA_PREFIX,
            prefix_len=TR.ULA_PREFIX_LEN,
            include_slla=True,
        )
        ra_without = TR.build_router_advertisement(
            redacted_mac,
            TR.ULA_SERVER_IP,
            router_lifetime=0,
            rdnss_lifetime=120,
            prefix=TR.ULA_PREFIX,
            prefix_len=TR.ULA_PREFIX_LEN,
            include_slla=False,
        )
        self.assertEqual(len(ra_with) - len(ra_without), 8)
        self.assertEqual(ra_with[16], 1)  # Option 1 SLLA present
        self.assertEqual(ra_without[16], 3)  # Option 3 PIO immediately after 16-byte RA header

        sent: list[bytes] = []

        class FakeSock:
            def sendto(self, data, _addr):
                sent.append(data)

        adv = TR.TargetedRdnssAdvertiser(
            target_ip="192.168.0.115",
            local_ip="192.168.0.160",
            target_mac="3c:0b:4f:dd:51:f2",
            log_fn=lambda _msg: None,
        )
        adv._sock = FakeSock()
        adv._local_ipv6 = TR.ULA_SERVER_IP
        adv._dns_ipv6_list = [TR.ULA_SERVER_IP]
        adv._prefix = TR.ULA_PREFIX
        adv._ifindex = 15

        with mock.patch.object(TR.sys, "platform", "darwin"):
            adv._src_mac = redacted_mac
            self.assertTrue(adv._send_ra("fe80::3e0b:4fff:fedd:51f2", 0, 120, log_ok=False))
            adv._src_mac = real_mac
            self.assertTrue(adv._send_ra("fe80::3e0b:4fff:fedd:51f2", 0, 120, log_ok=False))

        self.assertEqual(len(sent), 2)
        self.assertEqual(sent[0][16], 3)  # redacted MAC -> SLLA omitted
        self.assertEqual(sent[1][16], 1)  # real MAC -> SLLA included
        self.assertEqual(sent[1][18:24], real_mac)

    def test_macos_real_ip_uses_direct_dns_and_filters_240_fake_ip(self):
        import importlib.util
        import struct
        from unittest import mock

        eq_path = Path(__file__).resolve().parent.parent / "provisioner" / "equasar" / "equasar_server.py"
        spec = importlib.util.spec_from_file_location("test_eq_real_ip_mod", str(eq_path))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        # Build a raw DNS response with compression pointer 0xc00c pointing to query qname -> 213.180.193.230
        qname = b"\x06quasar\x06yandex\x03net\x00"
        header = b"\x00\x01\x81\x80\x00\x01\x00\x01\x00\x00\x00\x00"
        question = qname + struct.pack("!HH", 1, 1)
        answer = b"\xc0\x0c" + struct.pack("!HHIH", 1, 1, 60, 4) + socket.inet_aton("213.180.193.230")
        raw_resp = header + question + answer

        with mock.patch.object(mod.sys, "platform", "darwin"):
            self.assertTrue(mod._is_vpn_or_virtual_ip("240.0.0.44"))
            self.assertEqual(mod._parse_dns_first_a(raw_resp, mine={"192.168.0.160"}), "213.180.193.230")

            # Fake-IP 240.0.0.44 inside DNS answer must be ignored
            answer_fake = b"\xc0\x0c" + struct.pack("!HHIH", 1, 1, 60, 4) + socket.inet_aton("240.0.0.44")
            self.assertIsNone(mod._parse_dns_first_a(header + question + answer_fake))

            with (
                mock.patch.object(mod, "_dns_forward", return_value=raw_resp) as m_fwd,
                mock.patch.object(mod.urllib.request, "urlopen", side_effect=AssertionError("dns.google should not be called")),
                mock.patch.object(mod.socket, "gethostbyname", return_value="240.0.0.44") as m_ghbn,
            ):
                ip = mod.real_ip("quasar.yandex.net")
            self.assertEqual(ip, "213.180.193.230")
            m_fwd.assert_called_once()
            m_ghbn.assert_not_called()

            # Fallback gethostbyname returning 240.0.0.44 is rejected on darwin
            with (
                mock.patch.object(mod, "_dns_forward", return_value=None),
                mock.patch.object(mod.urllib.request, "urlopen", side_effect=OSError("no doh")),
                mock.patch.object(mod.socket, "gethostbyname", return_value="240.0.0.44"),
            ):
                self.assertEqual(mod.real_ip("quasar.yandex.net"), "213.180.193.230")

    def test_macos_dns_log_includes_destination_tag(self):
        import importlib.util
        import struct
        from unittest import mock

        eq_path = Path(__file__).resolve().parent.parent / "provisioner" / "equasar" / "equasar_server.py"
        spec = importlib.util.spec_from_file_location("test_eq_dns_dst_mod", str(eq_path))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        qname = b"\x06quasar\x06yandex\x03net\x00"
        query = b"\x12\x34\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00" + qname + struct.pack("!HH", 1, 1)
        logs: list[str] = []
        client_ip = "fd42:7a68:6f72:6100:1c56:ba5a:5f68:82f4"

        with (
            mock.patch.object(mod.sys, "platform", "darwin"),
            mock.patch.object(mod, "log_dns", side_effect=logs.append),
            mock.patch.object(mod, "_best_ips", return_value=["192.168.0.160"]),
        ):
            mod._dns_handle(query, client_ip, dst_ip="fd42:7a68:6f72:6100::2a")

        self.assertEqual(len(logs), 1)
        self.assertTrue(logs[0].endswith("[@::2a]"), logs[0])
        self.assertEqual(logs[0].split()[0], client_ip)

    def test_stand_status_tls_cert_rejection_and_dhcp_warning_filter(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctrl = ZPROV.RootStandController()
            ctrl._work_dir = Path(tmp)
            ctrl._local_ip_override = "192.168.0.160"
            log_dir = ctrl._work_dir / "log"
            log_dir.mkdir(parents=True, exist_ok=True)
            stand_log = log_dir / "stand.log"

            # Transient sendto errors are ignored; real DHCP errors stay in port_warnings
            stand_log.write_text(
                "[*] DNS сервер слушает\n"
                "[*] Локальный DHCP :67 активен\n"
                "[!] Локальный DHCP: sendto errors: 192.168.0.115: [Errno 64] Host is down\n"
                "[TLS!] fd42:7a68:6f72:6100::123: SSLError(1, '[SSL: TLSV1_ALERT_UNKNOWN_CA] tlsv1 alert unknown ca')\n",
                encoding="utf-8",
            )
            st = ctrl.status_unlocked()
            self.assertEqual(st["port_warnings"], [])
            self.assertTrue(st["dhcp_active"])
            self.assertTrue(st["tls_cert_rejected"])
            self.assertEqual(st["tls_cert_reason"], "unknown_ca")

            # Real DHCP failure shows up in warnings; bad_certificate maps cleanly
            stand_log.write_text(
                "[*] DNS сервер слушает\n"
                "[!] Локальный DHCP: bind failed\n"
                "[TLS!] fd42:7a68:6f72:6100::123: SSLError(1, '[SSL: SSLV3_ALERT_BAD_CERTIFICATE] ssl/tls alert bad certificate')\n",
                encoding="utf-8",
            )
            st = ctrl.status_unlocked()
            self.assertTrue(any("bind failed" in w for w in st["port_warnings"]))
            self.assertFalse(st["dhcp_active"])
            self.assertTrue(st["tls_cert_rejected"])
            self.assertEqual(st["tls_cert_reason"], "bad_certificate")

            # Successful SYNC after TLS error clears tls_cert_rejected
            stand_log.write_text(
                "[*] DNS сервер слушает\n"
                "[TLS!] fd42:7a68:6f72:6100::123: SSLError(1, '[SSL: TLSV1_ALERT_UNKNOWN_CA] tlsv1 alert unknown ca')\n"
                "  >>> [SYNC-REAL] ответ Яндекса + adbd (12991b) <<<\n",
                encoding="utf-8",
            )
            st = ctrl.status_unlocked()
            self.assertFalse(st["tls_cert_rejected"])
            self.assertEqual(st["tls_cert_reason"], "")

            # Automatic factory OTA offer sets factory_ota_active and clears tls_cert_rejected
            stand_log.write_text(
                "[*] DNS сервер слушает\n"
                "[TLS!] 192.168.0.114: SSLError(1, '[SSL: TLSV1_ALERT_UNKNOWN_CA] tlsv1 alert unknown ca')\n"
                "  >>> [OTA-FACTORY] yandexmini_2 (0.18.1.23.factory) -> автоматически отдаю проверенную 0.369.1.46.4778262943.20261013.299 <<<\n",
                encoding="utf-8",
            )
            st = ctrl.status_unlocked()
            self.assertTrue(st["factory_ota_active"])
            self.assertEqual(st["factory_ota_platform"], "yandexmini_2")
            self.assertEqual(st["factory_ota_version"], "0.369.1.46.4778262943.20261013.299")
            self.assertFalse(st["tls_cert_rejected"])

            # Non-factory get_sync_info + SYNC-REAL clears factory_ota_active
            stand_log.write_text(
                "[*] DNS сервер слушает\n"
                "  >>> [OTA-FACTORY] yandexmini_2 (0.18.1.23.factory) -> автоматически отдаю проверенную 0.369.1.46.4778262943.20261013.299 <<<\n"
                "GET /get_sync_info?device_id=X&platform=yandexmini_2&version=0.369.1.46.4778262943.20261013.299\n"
                "  >>> [SYNC-REAL] ответ Яндекса + adbd (12991b) <<<\n",
                encoding="utf-8",
            )
            st = ctrl.status_unlocked()
            self.assertFalse(st["factory_ota_active"])
            self.assertFalse(st["tls_cert_rejected"])

    def test_factory_ota_clears_on_post_reboot_check_updates(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctrl = ZPROV.RootStandController()
            ctrl._work_dir = Path(tmp)
            log_dir = ctrl._work_dir / "log"
            log_dir.mkdir(parents=True, exist_ok=True)
            stand_log = log_dir / "stand.log"

            base = (
                "[*] DNS сервер слушает\n"
                "  >>> [OTA-FACTORY] yandexmini_2 (0.18.1.23.factory) -> автоматически отдаю проверенную 0.369.1.46.4778262943.20261013.299 <<<\n"
                "[192.168.0.114] GET /get_sync_info?device_id=X&platform=yandexmini_2 UA=yandexmini_2/0.18.1.23.factory -> 200\n"
                "  >>> [SYNC-REAL] ответ Яндекса + adbd (12247b) <<<\n"
            )
            stand_log.write_text(base, encoding="utf-8")
            self.assertTrue(ctrl._is_factory_ota_in_progress())
            self.assertTrue(ctrl.status_unlocked()["factory_ota_active"])

            for clear_line in (
                "[fd42:7a68:6f72:6100::1] GET /allow_update UA=yandexmini_2/0.369.1.46.4778262943.20261013.299 -> 200\n",
                "[fd42:7a68:6f72:6100::1] GET /check_updates?device_id=X&version=0.369.1.46.4778262943.20261013.299&platform=yandexmini_2 -> 200\n",
                "  >>> [OTA] прошивки нет для этой модели — hasUpdate:false <<<\n",
            ):
                stand_log.write_text(base + clear_line, encoding="utf-8")
                self.assertFalse(ctrl._is_factory_ota_in_progress(), clear_line)
                self.assertFalse(ctrl.status_unlocked()["factory_ota_active"], clear_line)

    def test_http_quasar_seen_ignores_noise_and_generate_204(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctrl = ZPROV.RootStandController()
            ctrl._work_dir = Path(tmp)
            log_dir = Path(tmp) / "log"
            log_dir.mkdir(parents=True, exist_ok=True)
            stand_log = log_dir / "stand.log"
            local_log = log_dir / "local.log"

            stand_log.write_text("[*] DNS сервер слушает\n", encoding="utf-8")
            local_log.write_text(
                "2026-12-26 02:23:25 GET / от 172.19.0.1 -> 404 (браузерный шум)\n"
                "[fd42:7a68:6f72:6100::abcd] HEAD /generate_204 UA=- -> 204\n",
                encoding="utf-8",
            )
            st = ctrl.status_unlocked()
            self.assertFalse(st["http_quasar_seen"])

            local_log.write_text(
                "2026-12-26 02:23:25 GET /get_sync_info?device_id=X -> 200\n",
                encoding="utf-8",
            )
            st2 = ctrl.status_unlocked()
            self.assertTrue(st2["http_quasar_seen"])

    def test_equasar_ota_download_shield(self):
        import importlib.util
        import struct
        from unittest import mock

        eq_path = Path(__file__).resolve().parent.parent / "provisioner" / "equasar" / "equasar_server.py"
        spec = importlib.util.spec_from_file_location("test_eq_ota_shield_mod", str(eq_path))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        def _query(name: str, qtype: int = 1) -> bytes:
            labels = b"".join(bytes([len(p)]) + p.encode("ascii") for p in name.split(".")) + b"\x00"
            return b"\x12\x34\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00" + labels + struct.pack("!HH", qtype, 1)

        self.assertNotIn(b"quasar.yandex.ru", mod.DNS_NAMES)
        self.assertIn(b"quasar.yandex.net", mod.DNS_NAMES)
        self.assertIn(b"scbh.yandex.net", mod.DNS_NAMES)

        for plat in ("yandexmini_2", "yandexmicro", "yandexmidi", "cucumber", "yandexmini"):
            self.assertIn(plat, mod.OFFICIAL_OTA_OFFERS)
        mini2_offer = mod._official_ota_offer(
            "yandexmini_2", "0.18.1.23.1873300118.20230810.factory-4.FACTORY.factory"
        )
        self.assertIsNotNone(mini2_offer)
        self.assertTrue(mini2_offer["hasUpdate"])
        self.assertEqual(mini2_offer["version"], "0.369.1.46.4778262943.20261013.299")
        self.assertIsNone(mod._official_ota_offer("yandexmini_2", "0.369.1.46.4778262943.20261013.299"))
        micro_offer = mod._official_ota_offer("yandexmicro", "0.5.1.20.1624028365.20230208.factory-4")
        self.assertIsNotNone(micro_offer)
        self.assertEqual(micro_offer["version"], "0.369.1.48.4790768027.20261019.297")

        old_dg = mod.MODE_DOWNGRADE
        old_ota = mod.MODE_OTA_ONLY
        old_pt = mod.MODE_PASSTHROUGH
        old_block = mod.BLOCK_OTA_CDN
        try:
            mod.MODE_DOWNGRADE = False
            mod.MODE_OTA_ONLY = False
            mod.MODE_PASSTHROUGH = False
            fake_fwd = b"\x12\x34\x81\x80\x00\x01\x00\x00\x00\x00\x00\x00"

            # By default BLOCK_OTA_CDN is False so factory speakers can download official .46 from CDN/S3
            mod.BLOCK_OTA_CDN = False
            with mock.patch.object(mod, "_dns_forward", return_value=fake_fwd) as m_fwd:
                for host in ("quasar.s3.yandex.net", "cdnriqbxswemmatxzibl.svc.cdn.yandex.net"):
                    resp = mod._dns_handle(_query(host, 1), "192.168.0.114")
                    self.assertEqual(resp, fake_fwd, f"expected forward for {host}")
                self.assertEqual(m_fwd.call_count, 2)

            # When BLOCK_OTA_CDN is explicitly enabled, OTA domains return NXDOMAIN
            mod.BLOCK_OTA_CDN = True
            for host in ("quasar.s3.yandex.net", "storage.mds.yandex.net", "ext-cloudcdn-ektert-01.cdn.yandex.net"):
                resp = mod._dns_handle(_query(host, 1), "fd42:7a68:6f72:6100::abcd")
                self.assertEqual(resp[3] & 0x0F, 3, f"expected NXDOMAIN for {host}")

            mod.MODE_DOWNGRADE = True
            with mock.patch.object(mod, "_dns_forward", return_value=fake_fwd) as m_fwd:
                resp = mod._dns_handle(_query("quasar.s3.yandex.net", 1), "192.168.0.114")
                self.assertEqual(resp, fake_fwd)
                m_fwd.assert_called_once()

            # When IPv6 RDNSS ULA is active, external AAAA returns NODATA (prevents IPv6 blackhole),
            # external A still forwards, and DNS_NAMES AAAA still returns our on-link ULA address.
            old_ula = mod.ACTIVE_ULA_IPV6
            mod.ACTIVE_ULA_IPV6 = "fd42:7a68:6f72:6100::1"
            try:
                with mock.patch.object(mod, "_dns_forward", return_value=fake_fwd) as m_fwd:
                    resp_aaaa = mod._dns_handle(_query("oauth.yandex.ru", 28), "fd42:7a68:6f72:6100::abcd")
                    self.assertEqual(resp_aaaa[3] & 0x0F, 0)  # NOERROR
                    self.assertEqual(struct.unpack("!H", resp_aaaa[6:8])[0], 0)  # ANCOUNT=0
                    m_fwd.assert_not_called()

                    resp_a = mod._dns_handle(_query("oauth.yandex.ru", 1), "fd42:7a68:6f72:6100::abcd")
                    self.assertEqual(resp_a, fake_fwd)
                    m_fwd.assert_called_once()

                resp_q = mod._dns_handle(_query("quasar.yandex.net", 28), "fd42:7a68:6f72:6100::abcd")
                self.assertEqual(struct.unpack("!H", resp_q[6:8])[0], 1)  # ANCOUNT=1
                self.assertEqual(resp_q[-16:], socket.inet_pton(socket.AF_INET6, "fd42:7a68:6f72:6100::1"))
            finally:
                mod.ACTIVE_ULA_IPV6 = old_ula
        finally:
            mod.MODE_DOWNGRADE = old_dg
            mod.MODE_OTA_ONLY = old_ota
            mod.MODE_PASSTHROUGH = old_pt
            mod.BLOCK_OTA_CDN = old_block

    def test_equasar_quasar_ru_spoofed_only_for_speaker(self):
        import importlib.util
        import struct
        from unittest import mock

        eq_path = Path(__file__).resolve().parent.parent / "provisioner" / "equasar" / "equasar_server.py"
        spec = importlib.util.spec_from_file_location("test_eq_quasar_ru_mod", str(eq_path))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        def _query(name: str, qtype: int = 1) -> bytes:
            labels = b"".join(bytes([len(p)]) + p.encode("ascii") for p in name.split(".")) + b"\x00"
            return b"\x12\x34\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00" + labels + struct.pack("!HH", qtype, 1)

        fake_fwd = b"\x12\x34\x81\x80\x00\x01\x00\x00\x00\x00\x00\x00"
        old_targets = set(mod.TARGET_SPEAKER_IPS)
        old_ula = mod.ACTIVE_ULA_IPV6
        try:
            mod.TARGET_SPEAKER_IPS.clear()
            mod.TARGET_SPEAKER_IPS.add("192.168.0.114")
            mod.ACTIVE_ULA_IPV6 = "fd42:7a68:6f72:6100::1"

            # Global DNS_NAMES stays clean (phones on Router DNS mode must still reach real Yandex)
            self.assertNotIn(b"quasar.yandex.ru", mod.DNS_NAMES)
            with mock.patch.object(mod, "_dns_forward", return_value=fake_fwd) as m_fwd, \
                 mock.patch.object(mod, "_best_ips", return_value=["192.168.0.133"]):
                # Unknown IPv4 (e.g. user's phone) -> forwarded
                resp_phone = mod._dns_handle(_query("quasar.yandex.ru", 1), "192.168.0.50")
                self.assertEqual(resp_phone, fake_fwd)
                m_fwd.assert_called_once()

                # Speaker IPv6 link-local & ULA -> spoofed (both A and AAAA)
                for sp_ip in (
                    "fe80::3e0b:4fff:fedd:51f2",
                    "fd42:7a68:6f72:6100:51ed:8286:6b9c:7d9a",
                ):
                    r_a = mod._dns_handle(_query("quasar.yandex.ru", 1), sp_ip)
                    self.assertEqual(struct.unpack("!H", r_a[6:8])[0], 1)
                    self.assertEqual(r_a[-4:], socket.inet_aton("192.168.0.133"))
                    r_aaaa = mod._dns_handle(_query("quasar.yandex.ru", 28), sp_ip)
                    self.assertEqual(struct.unpack("!H", r_aaaa[6:8])[0], 1)
                    self.assertEqual(r_aaaa[-16:], socket.inet_pton(socket.AF_INET6, "fd42:7a68:6f72:6100::1"))

                # Known speaker IPv4 -> spoofed A
                r_v4 = mod._dns_handle(_query("quasar.yandex.ru", 1), "192.168.0.114")
                self.assertEqual(struct.unpack("!H", r_v4[6:8])[0], 1)
                self.assertEqual(r_v4[-4:], socket.inet_aton("192.168.0.133"))
                self.assertEqual(m_fwd.call_count, 1)
        finally:
            mod.TARGET_SPEAKER_IPS.clear()
            mod.TARGET_SPEAKER_IPS.update(old_targets)
            mod.ACTIVE_ULA_IPV6 = old_ula

    def test_router_auto_dns_supported_flag_and_drivers(self):
        import hashlib
        import json
        from unittest import mock
        from provisioner import router_dns as RDNS

        # classify_router_response sets auto_dns_supported accurately
        self.assertTrue(ZPROV.classify_router_response("192.168.0.1", "http://192.168.0.1/admin/index.html", {}, "D-Link DIR-842")["auto_dns_supported"])
        self.assertTrue(ZPROV.classify_router_response("192.168.1.1", "http://192.168.1.1/", {}, "Keenetic NDMS")["auto_dns_supported"])
        self.assertTrue(ZPROV.classify_router_response("192.168.31.1", "http://192.168.31.1/cgi-bin/luci/web", {}, "MiWiFi")["auto_dns_supported"])
        self.assertFalse(ZPROV.classify_router_response("192.168.1.1", "http://192.168.1.1/", {}, "ZTE F660")["auto_dns_supported"])
        self.assertFalse(ZPROV.classify_router_response("192.168.1.1", "http://192.168.1.1/", {}, "Unknown")["auto_dns_supported"])

        # D-Link JSON-RPC apply + restore (originally Default), using /cpe endpoint
        rpc_calls = []
        rpc_urls = []

        def fake_dlink_http(url, *, method="GET", payload=None, headers=None, timeout=6.0, opener=None):
            if url.endswith("/login?"):
                return 200, {}, {"result": {"AccessToken": "tok-123"}}
            self.assertEqual((headers or {}).get("Cookie"), "DMSD-Access-Token=tok-123")
            rpc_urls.append(url)
            rpc_calls.append(payload)
            if payload["method"] == "GetParameterValues":
                return 200, {}, {"result": {"ParameterList": [
                    {"Name": "Device.Network.Server.DHCP.1.DHCPv4.DNSMode", "Value": "Default"},
                    {"Name": "Device.Network.Server.DHCP.1.DHCPv4.DNSSource", "Value": ""},
                ]}}
            return 200, {}, {"result": {}}

        drv = RDNS.DLinkJsonRpcDriver()
        with mock.patch.object(RDNS, "_http_json_request", side_effect=fake_dlink_http):
            applied = drv.apply_dns("192.168.0.1", "admin", "secret", "192.168.0.160")
            self.assertTrue(applied["ok"])
            self.assertEqual(rpc_urls, ["http://192.168.0.1/cpe", "http://192.168.0.1/cpe"])
            diff = rpc_calls[-1]["params"]["ConfigDifference"]["Device"]["Network"]["Server"]["DHCP"]["1"]["DHCPv4"]
            self.assertEqual(diff["DNSMode"], "None")
            self.assertNotIn("DNSSource", diff)
            self.assertEqual(diff["DNSServers"], {"+1": {"IPAddress": "192.168.0.160"}})

        # D-Link restore when originally custom manual DNS
        rpc_calls.clear()
        rpc_urls.clear()

        def fake_dlink_restore_http(url, *, method="GET", payload=None, headers=None, timeout=6.0, opener=None):
            if url.endswith("/login?"):
                return 200, {}, {"result": {"AccessToken": "tok-456"}}
            rpc_urls.append(url)
            rpc_calls.append(payload)
            if payload["method"] == "GetParameterValues":
                return 200, {}, {"result": {"ParameterList": [
                    {"Name": "Device.Network.Server.DHCP.1.DHCPv4.DNSMode", "Value": "None"},
                    {"Name": "Device.Network.Server.DHCP.1.DHCPv4.DNSSource", "Value": ""},
                    {"Name": "Device.Network.Server.DHCP.1.DHCPv4.DNSServers.1.IPAddress", "Value": "192.168.0.160"},
                ]}}
            return 200, {}, {"result": {}}

        with mock.patch.object(RDNS, "_http_json_request", side_effect=fake_dlink_restore_http):
            rest = drv.restore_dns("192.168.0.1", "admin", "secret", {"dns_mode": "None", "dns_source": "", "servers": {"1": "77.88.8.8"}})
            self.assertTrue(rest["ok"])
            self.assertEqual(rpc_urls, ["http://192.168.0.1/cpe", "http://192.168.0.1/cpe"])
            diff = rpc_calls[-1]["params"]["ConfigDifference"]["Device"]["Network"]["Server"]["DHCP"]["1"]["DHCPv4"]
            self.assertNotIn("DNSMode", diff)
            self.assertNotIn("DNSSource", diff)
            self.assertEqual(diff["DNSServers"], {"-1": {}, "+1": {"IPAddress": "77.88.8.8"}})

        # D-Link fallback from /cpe (HTML 404 with HTTP 200) to /jsonrpc
        fb_urls = []

        def fake_dlink_fallback_http(url, *, method="GET", payload=None, headers=None, timeout=6.0, opener=None):
            if url.endswith("/login?"):
                return 200, {}, {"result": {"AccessToken": "tok-fb"}}
            fb_urls.append(url)
            if url.endswith("/cpe"):
                return 200, {"content-type": "text/html"}, "<html>404</html>"
            if payload["method"] == "GetParameterValues":
                return 200, {"content-type": "application/json"}, {"result": {"ParameterList": [
                    {"Name": "Device.Network.Server.DHCP.1.DHCPv4.DNSMode", "Value": "Default"},
                    {"Name": "Device.Network.Server.DHCP.1.DHCPv4.DNSSource", "Value": ""},
                ]}}
            return 200, {"content-type": "application/json"}, {"result": {}}

        fb_drv = RDNS.DLinkJsonRpcDriver()
        with mock.patch.object(RDNS, "_http_json_request", side_effect=fake_dlink_fallback_http):
            fb_res = fb_drv.apply_dns("192.168.0.1", "admin", "secret", "192.168.0.160")
            self.assertTrue(fb_res["ok"])
            self.assertEqual(
                fb_urls,
                ["http://192.168.0.1/cpe", "http://192.168.0.1/jsonrpc", "http://192.168.0.1/jsonrpc"],
            )

        # D-Link RPC error code 10003 (Access denied)
        def fake_dlink_denied_http(url, *, method="GET", payload=None, headers=None, timeout=6.0, opener=None):
            if url.endswith("/login?"):
                return 200, {}, {"result": {"AccessToken": "tok-bad"}}
            return 200, {"content-type": "application/json"}, {"error": {"code": 10003, "message": "Access denied"}}

        denied_drv = RDNS.DLinkJsonRpcDriver()
        with mock.patch.object(RDNS, "_http_json_request", side_effect=fake_dlink_denied_http):
            with self.assertRaises(RuntimeError) as ctx:
                denied_drv.apply_dns("192.168.0.1", "admin", "wrong", "192.168.0.160")
            self.assertIn("Access denied", str(ctx.exception))

        # Keenetic NDMS RCI auth challenge + apply + restore
        k_calls = []
        expected_md5 = hashlib.md5(b"admin:Keenetic:pw123").hexdigest()
        expected_sha = hashlib.sha256(f"chal42{expected_md5}".encode("utf-8")).hexdigest()

        def fake_keenetic_http(url, *, method="GET", payload=None, headers=None, timeout=6.0, opener=None):
            k_calls.append((method, url, payload))
            if url.endswith("/auth") and method == "GET":
                return 401, {"x-ndm-realm": "Keenetic", "x-ndm-challenge": "chal42"}, {}
            if url.endswith("/auth") and method == "POST":
                self.assertEqual(payload["password"], expected_sha)
                return 200, {}, {}
            if "/rci/ip/dhcp/pool/" in url:
                return 200, {}, {"dns": ["1.1.1.1"]}
            return 200, {}, [{"status": "ok"}]

        kdrv = RDNS.KeeneticRciDriver()
        with mock.patch.object(RDNS, "_http_json_request", side_effect=fake_keenetic_http):
            ka = kdrv.apply_dns("192.168.1.1", "admin", "pw123", "192.168.1.50")
            self.assertTrue(ka["ok"])
            self.assertEqual(ka["snapshot"], {"pool": "_WEBADMIN", "dns": ["1.1.1.1"]})
            kr = kdrv.restore_dns("192.168.1.1", "admin", "pw123", ka["snapshot"])
            self.assertTrue(kr["ok"])
            self.assertEqual(k_calls[-1][2][0]["ip"]["dhcp"]["pool"]["_WEBADMIN"]["dns"], ["1.1.1.1"])

        # RouterDnsManager never writes password to disk and preserves original snapshot on double-apply
        with tempfile.TemporaryDirectory() as tmp:
            fake_drv = mock.Mock()
            fake_drv.apply_dns.side_effect = [
                {"ok": True, "snapshot": {"dns_mode": "Default", "servers": {}}, "message": "ok1"},
                {"ok": True, "snapshot": {"dns_mode": "None", "servers": {"1": "192.168.0.160"}}, "message": "ok2"},
            ]
            fake_drv.restore_dns.return_value = {"ok": True, "message": "restored"}
            mgr = RDNS.RouterDnsManager(tmp, driver_factory=lambda _b: fake_drv)
            r1 = mgr.apply("192.168.0.1", "dlink", "admin", "SUPER_SECRET_PW", "192.168.0.160")
            self.assertTrue(r1["ok"])
            backup_file = Path(tmp) / "router_dns_backup.json"
            self.assertTrue(backup_file.is_file())
            self.assertNotIn("SUPER_SECRET_PW", backup_file.read_text(encoding="utf-8"))
            r2 = mgr.apply("192.168.0.1", "dlink", "admin", "SUPER_SECRET_PW", "192.168.0.161")
            self.assertTrue(r2["ok"])
            saved = json.loads(backup_file.read_text(encoding="utf-8"))
            self.assertEqual(saved["snapshot"]["dns_mode"], "Default")
            self.assertTrue(mgr.status()["can_auto_restore"])
            rr = mgr.restore("192.168.0.1")
            self.assertTrue(rr["ok"])
            self.assertFalse(backup_file.exists())
            self.assertFalse(mgr.status()["applied"])
            self.assertFalse(mgr.status()["can_auto_restore"])

    def test_provision_stand_not_stopped_before_router_restore(self):
        from unittest import mock

        wiz_js = (Path(__file__).resolve().parent.parent / "desktop" / "renderer" / "wizard.js").read_text(encoding="utf-8")

        # 1. Opening ADB must NOT stop the stand prematurely
        adb_branch = wiz_js.split("if (standRes?.adb_detected && (!jobRes || jobRes.state === \"idle\")) {", 1)[1].split("if (jobRes?.state === \"done\" && !flashCleanupDone) {", 1)[0]
        self.assertNotIn("/api/provision/stand/stop", adb_branch)

        # 2. When ProvisionJob finishes, router/restore must run BEFORE stand/stop
        done_branch = wiz_js.split('if (jobRes?.state === "done" && !flashCleanupDone) {', 1)[1].split("renderFlashUI(body);", 1)[0]
        self.assertIn("/api/provision/router/restore", done_branch)
        self.assertIn("/api/provision/stand/stop", done_branch)
        self.assertLess(done_branch.index("/api/provision/router/restore"), done_branch.index("/api/provision/stand/stop"))

        # 3. ADB drop during dropbear push reconnects once and succeeds
        ft1 = FakeTransport(marker_style="dir")
        ft1.kind = "adb"
        ft2 = FakeTransport(marker_style="dir")
        ft2.kind = "adb"
        orig_run = ft1.run

        def run_missing_db(cmd, timeout=30.0):
            if "[ -x /data/opt/bin/dropbear ]" in cmd:
                return 1, ""
            return orig_run(cmd, timeout=timeout)

        ft1.run = run_missing_db
        orig_push = ft1.push_bytes

        def flaky_push(data, remote_path, mode=0o644, on_progress=None):
            if remote_path == "/data/opt/bin/dropbear":
                raise ZPROV.AdbError("ADB connection closed unexpectedly")
            return orig_push(data, remote_path, mode=mode, on_progress=on_progress)

        ft1.push_bytes = flaky_push
        transports = [ft1, ft2]

        with tempfile.TemporaryDirectory() as tmp:
            old_env = os.environ.get("ZHORA_DATA_DIR")
            os.environ["ZHORA_DATA_DIR"] = tmp
            try:
                mgr = ZPROV.ProvisionJobManager(
                    transport_factory=lambda _ip, _cfg: transports.pop(0),
                    persist_config=False,
                )
                orig_sleep = time.sleep
                with mock.patch.object(ZPROV, "_locate_dropbear_bins", return_value=(b"db", b"dbk")), mock.patch.object(ZPROV.time, "sleep"):
                    mgr.start({
                        "ip": "192.0.2.77",
                        "install_ssh_ota": True,
                        "install_quasar_bridge": False,
                        "install_soloist": False,
                        "install_wakeword": False,
                        "reboot_after": False,
                        "dry_run": False,
                    })
                    deadline = time.monotonic() + 8.0
                    while time.monotonic() < deadline and mgr.status()["state"] == "running":
                        orig_sleep(0.05)
                st = mgr.status()
                self.assertEqual(st["state"], "done", st)
                self.assertIn("/data/opt/bin/dropbear", ft2.pushed)
                self.assertIn("/data/opt/bin/dropbearkey", ft2.pushed)
                self.assertTrue(any("переподключаюсь" in ln for ln in st["logs"]))
            finally:
                if old_env is None:
                    os.environ.pop("ZHORA_DATA_DIR", None)
                else:
                    os.environ["ZHORA_DATA_DIR"] = old_env

    def test_build_ssh_cmd_ignore_host_key(self):
        from unittest import mock
        import zhora_config as ZC

        cfg = {"station": {"ip": "192.0.2.80", "ssh_port": 2222}}
        expected_null = "NUL" if os.name == "nt" else "/dev/null"
        cmd_default = ZC.build_ssh_cmd("id", cfg=cfg, use_control_master=False)
        self.assertIn("StrictHostKeyChecking=no", cmd_default)
        self.assertIn(f"UserKnownHostsFile={expected_null}", cmd_default)
        self.assertNotIn("StrictHostKeyChecking=accept-new", cmd_default)

        cmd_strict = ZC.build_ssh_cmd("id", cfg=cfg, use_control_master=False, ignore_host_key=False)
        self.assertIn("StrictHostKeyChecking=accept-new", cmd_strict)
        self.assertNotIn(f"UserKnownHostsFile={expected_null}", cmd_strict)

        with mock.patch("zhora_config.os.name", "nt"):
            cmd_win = ZC.build_ssh_cmd("id", cfg=cfg, use_control_master=True)
            self.assertIn("UserKnownHostsFile=NUL", cmd_win)
            self.assertIsNone(ZC.get_ssh_control_path(cfg))

        from pathlib import PurePosixPath
        with (
            mock.patch("zhora_config.os.name", "posix"),
            mock.patch("zhora_config.Path", PurePosixPath),
            mock.patch("zhora_config.tempfile.gettempdir", return_value="/tmp"),
        ):
            ctl_a = ZC.get_ssh_control_path({"station": {"ip": "192.0.2.80", "ssh_port": 2222}})
            ctl_b = ZC.get_ssh_control_path({"station": {"ip": "192.0.2.81", "ssh_port": 2222}})
            self.assertIsNotNone(ctl_a)
            self.assertNotEqual(ctl_a, ctl_b)
            self.assertLess(len(str(ctl_a)), 104)

    def test_detect_lan_ip_skips_vpn_ip_for_rfc1918(self):
        from unittest import mock
        import zhora_config as ZC

        class _FakeSock:
            def __init__(self, *_a, **_kw):
                pass
            def __enter__(self):
                return self
            def __exit__(self, *_a):
                return False
            def settimeout(self, _t):
                pass
            def connect(self, _addr):
                pass
            def getsockname(self):
                return ("198.18.0.1", 12345)

        class _FakeProc:
            returncode = 0
            stdout = "192.168.0.160\n"

        with (
            mock.patch.object(ZC.socket, "socket", _FakeSock),
            mock.patch.object(ZC.sys, "platform", "darwin"),
            mock.patch.object(ZC.subprocess, "run", return_value=_FakeProc()),
        ):
            self.assertEqual(ZC.detect_lan_ip("192.168.0.115"), "192.168.0.160")

    def test_detect_lan_ip_windows_skips_vpn_tun_adapter(self):
        from unittest import mock
        import zhora_config as ZC

        en_ipconfig = (
            "Windows IP Configuration\r\n\r\n"
            "Unknown adapter happ-xray:\r\n"
            "   IPv4 Address. . . . . . . . . . . : 172.19.0.1\r\n"
            "   Subnet Mask . . . . . . . . . . . : 255.255.255.252\r\n"
            "   Default Gateway . . . . . . . . . : 0.0.0.0\r\n\r\n"
            "Wireless LAN adapter Wi-Fi:\r\n"
            "   IPv4 Address. . . . . . . . . . . : 192.168.0.50\r\n"
            "   Subnet Mask . . . . . . . . . . . : 255.255.255.0\r\n"
            "   Default Gateway . . . . . . . . . : 192.168.0.1\r\n"
        ).encode("utf-8")

        ru_ipconfig = (
            "Настройка протокола IP для Windows\r\n\r\n"
            "Неизвестный адаптер happ-xray:\r\n"
            "   IPv4-адрес. . . . . . . . . . . . : 172.19.0.1\r\n"
            "   Маска подсети . . . . . . . . . . : 255.255.255.252\r\n"
            "   Основной шлюз . . . . . . . . . : 0.0.0.0\r\n\r\n"
            "Адаптер беспроводной локальной сети Беспроводная сеть:\r\n"
            "   IPv4-адрес. . . . . . . . . . . . : 192.168.1.44\r\n"
            "   Маска подсети . . . . . . . . . . : 255.255.255.0\r\n"
            "   Основной шлюз . . . . . . . . . : 192.168.1.1\r\n"
        ).encode("utf-8")

        class _FakeProc:
            def __init__(self, out):
                self.returncode = 0
                self.stdout = out

        with (
            mock.patch.object(ZC.sys, "platform", "win32"),
            mock.patch.object(ZC.subprocess, "run", return_value=_FakeProc(en_ipconfig)),
        ):
            self.assertEqual(ZC.detect_lan_ip(), "192.168.0.50")

        with (
            mock.patch.object(ZC.sys, "platform", "win32"),
            mock.patch.object(ZC, "_decode_windows_oem", side_effect=lambda b: b.decode("utf-8")),
            mock.patch.object(ZC.subprocess, "run", return_value=_FakeProc(ru_ipconfig)),
        ):
            self.assertEqual(ZC.detect_lan_ip(), "192.168.1.44")

    def test_adb_push_per_chunk_idle_timeout(self):
        from unittest import mock

        srv = MockAdbServer(max_data=4096)
        payload = b"chunk-" * 4000  # ~24 KB across multiple chunks
        try:
            with ZA.AdbTcpClient("127.0.0.1", port=srv.port, timeout=5.0) as client:
                orig_write = ZA._Stream.write

                def slow_write(self_s, data, deadline=None):
                    if data.startswith(b"DATA"):
                        time.sleep(0.08)
                    return orig_write(self_s, data, deadline=deadline)

                with mock.patch.object(ZA._Stream, "write", slow_write):
                    client.push_bytes(payload, "/tmp/multi.bin", mode=0o644, timeout=0.2, chunk_timeout=1.5)
                self.assertEqual(srv.files["/tmp/multi.bin"], payload)
        finally:
            srv.close()

        # Verify single stalled chunk fails quickly on chunk_timeout
        srv_hang = MockAdbServer(hang_on_open=True)
        try:
            with ZA.AdbTcpClient("127.0.0.1", port=srv_hang.port, timeout=5.0) as client:
                t0 = time.monotonic()
                with self.assertRaises(ZA.AdbError):
                    client.push_bytes(b"hello", "/tmp/hang.bin", timeout=5.0, chunk_timeout=0.35)
                self.assertLess(time.monotonic() - t0, 1.5)
        finally:
            srv_hang.close()

    def test_provision_calls_on_access_secured_and_retries_soloist_push(self):
        from unittest import mock

        events: list[str] = []
        ft1 = FakeTransport(marker_style="dir")
        ft1.kind = "ssh"
        ft2 = FakeTransport(marker_style="dir")
        ft2.kind = "ssh"

        orig_push1 = ft1.push_bytes
        failed_once = {"v": False}

        def flaky_soloist_push(data, remote_path, mode=0o644, on_progress=None):
            if remote_path.endswith("/bin/soloist") and not failed_once["v"]:
                failed_once["v"] = True
                raise ZPROV.AdbError("ADB timed out after 177.00s")
            events.append(f"push:{Path(remote_path).name}")
            return orig_push1(data, remote_path, mode=mode, on_progress=on_progress)

        ft1.push_bytes = flaky_soloist_push
        transports = [ft1, ft2]

        with tempfile.TemporaryDirectory() as tmp:
            kit = Path(tmp) / "kit"
            (kit / "bin").mkdir(parents=True)
            (kit / "bin" / "soloist").write_bytes(b"soloist-bin-data")
            (kit / "install.sh").write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
            (kit / "MANIFEST.sha256").write_text(
                f"{ZPROV._sha256_bytes(b'soloist-bin-data')}  ./bin/soloist\n"
                f"{ZPROV._sha256_bytes(b'#!/bin/sh\\necho ok\\n')}  ./install.sh\n",
                encoding="utf-8",
            )
            old_env = os.environ.get("ZHORA_DATA_DIR")
            os.environ["ZHORA_DATA_DIR"] = tmp
            try:
                mgr = ZPROV.ProvisionJobManager(
                    transport_factory=lambda _ip, _cfg: transports.pop(0),
                    persist_config=False,
                    on_access_secured=lambda: events.append("access_secured"),
                )
                with (
                    mock.patch.object(ZPROV, "_build_or_reuse_soloist_kit", return_value=kit),
                    mock.patch.object(ZPROV.time, "sleep"),
                ):
                    mgr.start({
                        "ip": "192.0.2.88",
                        "install_ssh_ota": True,
                        "install_quasar_bridge": False,
                        "install_soloist": True,
                        "soloist_key": "dummy_key_value_123456",
                        "install_wakeword": False,
                        "reboot_after": False,
                        "dry_run": False,
                    })
                    deadline = time.monotonic() + 8.0
                    while time.monotonic() < deadline and mgr.status()["state"] == "running":
                        time.sleep(0.05)
                st = mgr.status()
                self.assertEqual(st["state"], "done", st)
                self.assertIn("access_secured", events)
                self.assertIn("/bkupgrade/data/local/opt/soloist.new/bin/soloist", ft2.pushed)
                self.assertTrue(any("soloist" in ln and "переподключаюсь" in ln for ln in st["logs"]))
            finally:
                if old_env is None:
                    os.environ.pop("ZHORA_DATA_DIR", None)
                else:
                    os.environ["ZHORA_DATA_DIR"] = old_env

    def test_inspect_soloist_not_running_when_not_installed(self):
        self.assertNotIn('grep -q "[/]bin/soloist"', ZPROV._INSPECT_SCRIPT)
        self.assertIn('echo "SOL_INST=0"', ZPROV._INSPECT_SCRIPT)
        self.assertIn('echo "SOL_RUN=0"', ZPROV._INSPECT_SCRIPT)

        class _MockSolTransport:
            kind = "ssh"

            def run(self, _cmd: str, timeout: float = 30.0):
                return 0, "UID=0\nARCH=aarch64\nSOL_INST=0\nSOL_RUN=1\n"

            def close(self):
                pass

        res = ZPROV.inspect_station("192.0.2.91", transport=_MockSolTransport())
        self.assertFalse(res["soloist_installed"])
        self.assertFalse(res["soloist_running"])
        self.assertIsNone(res["soloist_logged_in"])

    def test_inspect_soloist_auth_status_and_device_name(self):
        import jarvis_tools as JT

        class _LoggedOutTransport:
            kind = "ssh"

            def run(self, _cmd: str, timeout: float = 30.0):
                return 0, "UID=0\nARCH=armv7l\nSOL_INST=1\nSOL_RUN=1\nSOL_KEY=1\nSOL_AUTH=0\nSOL_NAME=Моя Лайт\n"

            def close(self):
                pass

        class _LoggedInTransport:
            kind = "ssh"

            def run(self, _cmd: str, timeout: float = 30.0):
                return 0, "UID=0\nARCH=armv7l\nSOL_INST=1\nSOL_RUN=1\nSOL_KEY=1\nSOL_AUTH=1\nSOL_NAME=Моя Лайт\n"

            def close(self):
                pass

        JT.clear_spotify_issue()
        try:
            res_out = ZPROV.inspect_station("192.0.2.92", transport=_LoggedOutTransport())
            self.assertTrue(res_out["soloist_running"])
            self.assertIs(res_out["soloist_logged_in"], False)
            self.assertEqual(res_out["soloist_device_name"], "Моя Лайт")
            issue = JT.get_spotify_issue()
            self.assertIsNotNone(issue)
            self.assertEqual(issue["code"], "not_logged_in")
            self.assertEqual(issue["device_name"], "Моя Лайт")

            res_in = ZPROV.inspect_station("192.0.2.92", transport=_LoggedInTransport())
            self.assertIs(res_in["soloist_logged_in"], True)
            self.assertIsNone(JT.get_spotify_issue())
        finally:
            JT.clear_spotify_issue()

    def test_render_soloist_conf_exports_proxy_and_safe_no_proxy(self):
        from pathlib import Path
        conf = ZPROV.render_soloist_conf(
            "192.0.2.10",
            18788,
            18789,
            vpn_enabled=True,
            device_name="Гостиная",
        )
        self.assertIn('export HTTP_PROXY="http://192.0.2.10:18788"', conf)
        self.assertIn('export HTTPS_PROXY="http://192.0.2.10:18788"', conf)
        self.assertIn('export ALL_PROXY="socks5h://192.0.2.10:18789"', conf)
        self.assertIn('export http_proxy="http://192.0.2.10:18788"', conf)
        self.assertIn('export https_proxy="http://192.0.2.10:18788"', conf)
        self.assertIn('export all_proxy="socks5h://192.0.2.10:18789"', conf)
        self.assertIn('export NO_PROXY="localhost,127.0.0.1,192.168.0.0/16,10.0.0.0/8,172.16.0.0/12"', conf)
        self.assertIn('NET_HOST="ya.ru"', conf)
        self.assertIn('DEVICE_NAME="Гостиная"', conf)
        self.assertIn("VOLUME_SYNC=0", conf)
        self.assertIn('SOLOIST_ARGS="-i 100"', conf)
        self.assertNotIn("VOLUME_SYNC=1", conf)

        conf_no_vpn = ZPROV.render_soloist_conf("192.0.2.10", 18788, 18789, vpn_enabled=False)
        self.assertNotIn("HTTPS_PROXY", conf_no_vpn)
        self.assertNotIn('NET_HOST="ya.ru"', conf_no_vpn)
        self.assertIn("VOLUME_SYNC=0", conf_no_vpn)
        self.assertIn('SOLOIST_ARGS="-i 100"', conf_no_vpn)
        self.assertNotIn("VOLUME_SYNC=1", conf_no_vpn)

        lib_sh = (Path(__file__).resolve().parents[1] / "provisioner" / "soloist" / "device" / "lib.sh").read_text(encoding="utf-8")
        self.assertIn("VOLUME_SYNC=0", lib_sh)
        self.assertIn('SOLOIST_ARGS="-i 100"', lib_sh)
        run_sh = (Path(__file__).resolve().parents[1] / "provisioner" / "soloist" / "device" / "run-soloist.sh").read_text(encoding="utf-8")
        self.assertIn('INITIAL="-i 100"', run_sh)
        self.assertIn('export HTTPS_PROXY https_proxy="$HTTPS_PROXY"', lib_sh)
        self.assertIn('export ALL_PROXY all_proxy="$ALL_PROXY"', lib_sh)
        self.assertIn('export HTTP_PROXY http_proxy="$HTTP_PROXY"', lib_sh)
        self.assertIn('export NO_PROXY no_proxy="$NO_PROXY"', lib_sh)

    def test_ensure_station_soloist_proxy_repairs_and_skips_when_ok(self):
        from unittest import mock
        import subprocess
        import jarvis_tools as JT

        fake_cfg = {
            "station": {"ip": "192.0.2.93", "ssh_port": 2222},
            "spotify": {"enabled": True},
            "vpn_proxy": {"enabled": True, "http_port": 18788, "socks_port": 18789},
        }
        JT.clear_spotify_issue()
        try:
            with (
                mock.patch.object(JT, "_cfg", return_value=fake_cfg),
                mock.patch.object(JT.ZC, "detect_lan_ip", return_value="192.0.2.10"),
                mock.patch.object(JT, "_station_ssh", return_value="REPAIRED") as ssh_mock,
            ):
                rep = JT.ensure_station_soloist_proxy()
            self.assertTrue(rep["ok"])
            self.assertTrue(rep["repaired"])
            script = ssh_mock.call_args.args[0]
            self.assertIn('export HTTPS_PROXY="http://192.0.2.10:18788"', script)
            self.assertIn('VOLUME_SYNC=0', script)
            self.assertIn('SOLOIST_ARGS="-i 100"', script)
            self.assertIn('[v]olume-sync.sh', script)
            self.assertIn('ctl volume 100', script)
            self.assertIn('tr \'\\0\' \'\\n\' < "/proc/$PID/environ"', script)
            self.assertIn("/etc/init.d/S97soloist restart", script)

            with (
                mock.patch.object(JT, "_cfg", return_value=fake_cfg),
                mock.patch.object(JT.ZC, "detect_lan_ip", return_value="192.0.2.10"),
                mock.patch.object(JT, "_station_ssh", return_value="OK"),
            ):
                rep_ok = JT.ensure_station_soloist_proxy()
            self.assertTrue(rep_ok["ok"])
            self.assertFalse(rep_ok["repaired"])

            err = subprocess.CalledProcessError(3, "ssh", output="error: not logged in\n")
            with (
                mock.patch.object(JT, "ensure_station_soloist_proxy", return_value={"ok": True, "repaired": True}),
                mock.patch.object(JT, "_station_soloist", side_effect=err),
                mock.patch.object(JT.time, "sleep") as sleep_mock,
            ):
                auth = JT.check_station_spotify_auth(auto_repair_proxy=True)
            self.assertTrue(auth["ok"])
            self.assertIs(auth["logged_in"], False)
            self.assertTrue(auth["proxy_repaired"])
            sleep_mock.assert_called_once()
        finally:
            JT.clear_spotify_issue()

    def test_soloist_key_loaded_from_and_persisted_to_config(self):
        import json
        from unittest import mock

        class DummyTransport:
            kind = "ssh"
            def run(self, _cmd, timeout=30.0):
                return 0, ""
            def push_bytes(self, _data, _path, mode=0o644):
                pass
            def pull_bytes(self, _path):
                return b""
            def close(self):
                pass

        saved_cfgs = []
        base_cfg = {"station": {"ip": "192.0.2.50"}, "spotify": {"soloist_key": "spak_SAVEDKEY999"}}
        mgr = ZPROV.ProvisionJobManager(transport_factory=lambda _ip, _cfg: DummyTransport(), persist_config=True)
        with (
            mock.patch.object(ZPROV, "inspect_station", return_value={"reachable": True, "is_root": True, "arch": "aarch64"}),
            mock.patch.object(ZPROV.ZC, "load_config", return_value=json.loads(json.dumps(base_cfg))),
            mock.patch.object(ZPROV.ZC, "save_config", side_effect=saved_cfgs.append),
        ):
            mgr._reset_state(ip="192.0.2.50", opts={"install_ssh_ota": False, "install_quasar_bridge": False, "install_soloist": False, "reboot_after": False})
            mgr._run(
                "192.0.2.50",
                {"dry_run": True, "install_ssh_ota": False, "install_quasar_bridge": False, "install_soloist": False, "soloist_key": "", "reboot_after": False},
                json.loads(json.dumps(base_cfg)),
            )
        self.assertEqual(len(saved_cfgs), 1)
        self.assertEqual(saved_cfgs[0]["spotify"]["soloist_key"], "spak_SAVEDKEY999")

        saved_cfgs.clear()
        with (
            mock.patch.object(ZPROV, "inspect_station", return_value={"reachable": True, "is_root": True, "arch": "aarch64"}),
            mock.patch.object(ZPROV.ZC, "load_config", return_value={"station": {"ip": "192.0.2.50"}, "spotify": {}}),
            mock.patch.object(ZPROV.ZC, "save_config", side_effect=saved_cfgs.append),
        ):
            mgr._reset_state(ip="192.0.2.50", opts={"install_ssh_ota": False, "install_quasar_bridge": False, "install_soloist": False, "reboot_after": False})
            mgr._run(
                "192.0.2.50",
                {"dry_run": True, "install_ssh_ota": False, "install_quasar_bridge": False, "install_soloist": False, "soloist_key": "spak_NEWKEY777", "reboot_after": False},
                {"station": {"ip": "192.0.2.50"}, "spotify": {}},
            )
        self.assertEqual(len(saved_cfgs), 1)
        self.assertEqual(saved_cfgs[0]["spotify"]["soloist_key"], "spak_NEWKEY777")


class StationRelocationAndLifecycleTests(unittest.TestCase):
    def test_relocate_station_ip_by_mac_and_single_station(self):
        from unittest import mock
        import zhora_discovery as ZD

        stations_multi = [
            {"ip": "192.0.2.10", "mac": "aa:bb:cc:dd:ee:01", "platform": "yandexmicro", "ssh_ready": True, "adb_open": False},
            {"ip": "192.0.2.20", "mac": "aa:bb:cc:dd:ee:02", "platform": "yandexmini_2", "ssh_ready": True, "adb_open": False},
        ]
        # 1. Exact MAC match wins even with multiple stations
        with (
            mock.patch.object(ZD, "discover_devices", return_value={"ok": True, "stations": stations_multi}),
            mock.patch("provisioner.equasar.targeted_dhcp.resolve_ip_from_arp_by_mac", return_value=""),
        ):
            r = ZPROV.relocate_station_ip("192.0.2.99", cfg={"station": {"mac": "AA:BB:CC:DD:EE:02", "ssh_port": 2222}})
        self.assertIsNotNone(r)
        self.assertEqual(r["ip"], "192.0.2.20")
        self.assertEqual(r["mac"], "aa:bb:cc:dd:ee:02")

        # 2. Unique platform match when MAC is empty
        with mock.patch.object(ZD, "discover_devices", return_value={"ok": True, "stations": stations_multi}):
            r = ZPROV.relocate_station_ip("192.0.2.99", cfg={"station": {"mac": "", "platform": "yandexmini_2"}})
        self.assertIsNotNone(r)
        self.assertEqual(r["ip"], "192.0.2.20")

        # 3. Single station fallback when neither MAC nor platform is saved
        with mock.patch.object(ZD, "discover_devices", return_value={"ok": True, "stations": [stations_multi[1]]}):
            r = ZPROV.relocate_station_ip("192.0.2.99", cfg={"station": {"mac": "", "platform": ""}})
        self.assertIsNotNone(r)
        self.assertEqual(r["ip"], "192.0.2.20")

        # 4. Ambiguous multi-station LAN without MAC/platform returns None
        with mock.patch.object(ZD, "discover_devices", return_value={"ok": True, "stations": stations_multi}):
            r = ZPROV.relocate_station_ip("192.0.2.99", cfg={"station": {"mac": "", "platform": ""}})
        self.assertIsNone(r)

    def test_inspect_parses_mac_and_platform(self):
        class FakeT:
            kind = "ssh"
            def run(self, _cmd, timeout=15.0):
                return 0, "\n".join([
                    "UID=0",
                    "ARCH=aarch64",
                    "OS_TYPE=buildroot",
                    "VER=0.369.1.46",
                    "FREE_KB=40960",
                    "QB_INST=1",
                    "QB_HEALTHY=1",
                    "MAC=3C:0B:4F:DD:51:F2",
                    "PLATFORM=yandexmini_2",
                ])
            def close(self):
                pass

        res = ZPROV.inspect_station("192.0.2.50", cfg={"station": {"ssh_port": 2222}}, transport=FakeT())
        self.assertTrue(res["reachable"])
        self.assertTrue(res["is_root"])
        self.assertEqual(res["mac"], "3c:0b:4f:dd:51:f2")
        self.assertEqual(res["platform"], "yandexmini_2")

    def test_reboot_verify_updates_state_ip_and_persists_relocated_ip(self):
        import json
        from unittest import mock

        class DummyT:
            kind = "ssh"
            def run(self, _cmd, timeout=30.0):
                return 0, "ok"
            def pull_bytes(self, _p):
                return b"data"
            def push_bytes(self, _d, _p, mode=0o644, on_progress=None):
                pass
            def close(self):
                pass

        saved = []
        base_cfg = {"station": {"ip": "192.0.2.114", "mac": "", "platform": ""}, "spotify": {}}
        mgr = ZPROV.ProvisionJobManager(transport_factory=lambda _ip, _cfg: DummyT(), persist_config=True)

        inspect_calls = []
        def fake_inspect(ip, cfg=None, transport=None):
            inspect_calls.append(ip)
            return {
                "reachable": True,
                "is_root": True,
                "arch": "aarch64",
                "os_type": "buildroot",
                "provisioning_supported": True,
                "quasar_bridge_healthy": True,
                "mac": "3c:0b:4f:dd:51:f2",
                "platform": "yandexmini_2",
            }

        reloc_result = {
            "ip": "192.0.2.115",
            "mac": "3c:0b:4f:dd:51:f2",
            "platform": "yandexmini_2",
            "ssh_ready": True,
            "adb_open": True,
            "source": "discovery",
        }
        mono_vals = iter([0.0, 0.0, 15.0, 15.0, 16.0])
        with (
            mock.patch.object(ZPROV, "inspect_station", side_effect=fake_inspect),
            mock.patch.object(ZPROV, "_tcp_open", return_value=False),
            mock.patch.object(ZPROV, "relocate_station_ip", return_value=reloc_result),
            mock.patch("provisioner.equasar.targeted_dhcp.resolve_ip_from_arp_by_mac", return_value=""),
            mock.patch.object(ZPROV.time, "sleep", return_value=None),
            mock.patch.object(ZPROV.time, "monotonic", side_effect=lambda: next(mono_vals, 20.0)),
            mock.patch.object(ZPROV.ZC, "load_config", side_effect=lambda **_kw: json.loads(json.dumps(base_cfg))),
            mock.patch.object(ZPROV.ZC, "save_config", side_effect=saved.append),
        ):
            mgr._reset_state(
                ip="192.0.2.114",
                opts={
                    "install_ssh_ota": False,
                    "install_quasar_bridge": False,
                    "install_soloist": False,
                    "install_wakeword": False,
                    "reboot_after": True,
                },
            )
            mgr._run(
                "192.0.2.114",
                {
                    "dry_run": False,
                    "install_ssh_ota": False,
                    "install_quasar_bridge": False,
                    "install_soloist": False,
                    "install_wakeword": False,
                    "reboot_after": True,
                },
                json.loads(json.dumps(base_cfg)),
            )

        st = mgr.status()
        self.assertEqual(st["state"], "done")
        self.assertEqual(st["ip"], "192.0.2.115")
        self.assertEqual(st["mac"], "3c:0b:4f:dd:51:f2")
        self.assertEqual(st["platform"], "yandexmini_2")
        self.assertIn("192.0.2.115", inspect_calls)
        self.assertTrue(saved)
        self.assertEqual(saved[-1]["station"]["ip"], "192.0.2.115")
        self.assertEqual(saved[-1]["station"]["mac"], "3c:0b:4f:dd:51:f2")
        self.assertEqual(saved[-1]["station"]["platform"], "yandexmini_2")

    def test_equasar_parent_pid_watcher_helper(self):
        from unittest import mock
        import subprocess
        from provisioner.equasar import equasar_server as EQ

        self.assertTrue(EQ._is_parent_alive(os.getpid()))
        self.assertTrue(EQ._is_parent_alive(0))
        if os.name == "nt":
            self.assertFalse(EQ._is_parent_alive(999999))
        with mock.patch.object(EQ.os, "name", "posix"):
            with mock.patch.object(EQ.os, "kill", side_effect=ProcessLookupError()):
                self.assertFalse(EQ._is_parent_alive(999999))
            with mock.patch.object(EQ.os, "kill", side_effect=PermissionError()):
                self.assertTrue(EQ._is_parent_alive(999999))

        with tempfile.TemporaryDirectory() as td:
            ctrl = ZPROV.RootStandController()
            ctrl._work_dir = Path(td)
            ctrl._local_ip_override = "192.0.2.1"
            ctrl._run_id = "test-run-1"
            captured = {}

            class DummyProc:
                returncode = 0
                def communicate(self):
                    return b"", b""
                def poll(self):
                    return 0

            def fake_popen(args, **kwargs):
                captured["args"] = args
                return DummyProc()

            with (
                mock.patch.object(ZPROV.subprocess, "Popen", side_effect=fake_popen),
                mock.patch.object(ctrl, "_own_equasar_running", return_value=False),
                mock.patch.object(ZPROV.subprocess, "run") as mock_run,
            ):
                ctrl._run_elevated(["/usr/bin/python3", "equasar_server.py", "--dns"])
                res = ctrl.stop()

            self.assertTrue(res["ok"])
            self.assertTrue((Path(td) / "stop.flag").is_file())
            cmd_str = " ".join(captured["args"])
            expected_pid_env = (
                f"EQUASAR_PARENT_PID='{os.getpid()}'"
                if os.name == "nt"
                else f"EQUASAR_PARENT_PID={os.getpid()}"
            )
            self.assertIn(expected_pid_env, cmd_str)
            if os.name == "nt":
                self.assertIn("-WindowStyle Hidden", cmd_str)
                self.assertIn("--work-dir", cmd_str)
                self.assertIn("--log-file", cmd_str)
                self.assertIn("--parent-pid", cmd_str)
                self.assertTrue(EQ._is_vpn_or_virtual_ip("172.19.0.1"))
                self.assertTrue(EQ._is_vpn_or_virtual_ip("172.18.0.1"))
                self.assertFalse(EQ._is_vpn_or_virtual_ip("192.168.0.50"))
            # Should NOT invoke pkill when own_equasar_running returns False
            pkill_calls = [c for c in mock_run.call_args_list if c.args and c.args[0] and c.args[0][0] == "pkill"]
            self.assertEqual(pkill_calls, [])

    def test_daemon_inspect_auto_relocates_dead_ip(self):
        import json
        import urllib.request
        from unittest import mock
        import zhora_daemon as ZD_MOD

        cfg_state = {"station": {"ip": "192.0.2.114", "mac": "", "platform": "", "ssh_port": 2222}}
        saved = []

        def fake_inspect(ip, cfg=None, transport=None):
            if ip == "192.0.2.114":
                return {"ok": True, "ip": ip, "reachable": False, "is_root": False}
            return {
                "ok": True,
                "ip": ip,
                "reachable": True,
                "is_root": True,
                "quasar_bridge_healthy": True,
                "mac": "3c:0b:4f:dd:51:f2",
                "platform": "yandexmini_2",
            }

        reloc = {
            "ip": "192.0.2.115",
            "mac": "3c:0b:4f:dd:51:f2",
            "platform": "yandexmini_2",
            "ssh_ready": True,
            "adb_open": True,
            "source": "discovery",
        }

        mgr = mock.MagicMock()
        srv = ZD_MOD.ThreadingControlServer(("127.0.0.1", 0), ZD_MOD.make_handler(mgr, "tok"))
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            with (
                mock.patch.object(ZD_MOD.ZC, "load_config", side_effect=lambda **_kw: json.loads(json.dumps(cfg_state))),
                mock.patch.object(ZD_MOD.ZC, "save_config", side_effect=lambda c: (saved.append(c), cfg_state.update(c), c)[2]),
                mock.patch.object(ZD_MOD.ZPROV, "inspect_station", side_effect=fake_inspect),
                mock.patch.object(ZD_MOD.ZPROV, "relocate_station_ip", return_value=reloc),
            ):
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/provision/inspect",
                    data=json.dumps({"ip": "192.0.2.114"}).encode("utf-8"),
                    headers={"Content-Type": "application/json", "X-Zhora-Token": "tok"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=5) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
        finally:
            srv.shutdown()
            srv.server_close()

        self.assertTrue(body["reachable"])
        self.assertEqual(body["ip"], "192.0.2.115")
        self.assertEqual(body["relocated_from"], "192.0.2.114")
        self.assertEqual(body["mac"], "3c:0b:4f:dd:51:f2")
        self.assertEqual(body["platform"], "yandexmini_2")
        self.assertTrue(saved)
        self.assertEqual(saved[-1]["station"]["ip"], "192.0.2.115")


class StandaloneModeProvisionerTests(unittest.TestCase):
    def test_parse_vpn_config_preview_all_formats(self):
        import base64, json

        r = ZPROV.parse_vpn_config_preview("vless://11111111-2222-3333-4444-555555555555@de.example.com:443?security=reality#Germany")
        self.assertTrue(r["ok"])
        self.assertEqual(r["protocol"], "vless")
        self.assertEqual(r["label"], "Germany")

        vm_json = base64.b64encode(json.dumps({"add": "nl.example.com", "port": 443, "id": "uid-1", "ps": "NL"}).encode()).decode()
        r = ZPROV.parse_vpn_config_preview("vmess://" + vm_json)
        self.assertTrue(r["ok"])
        self.assertEqual(r["protocol"], "vmess")
        self.assertEqual(r["label"], "NL")

        r = ZPROV.parse_vpn_config_preview("trojan://secret@tr.example.com:443#TR")
        self.assertTrue(r["ok"])
        self.assertEqual(r["protocol"], "trojan")

        creds = base64.urlsafe_b64encode(b"chacha20-ietf-poly1305:pw").decode().rstrip("=")
        r = ZPROV.parse_vpn_config_preview(f"ss://{creds}@ss.example.com:8388/?outline=1#Outline")
        self.assertTrue(r["ok"])
        self.assertEqual(r["protocol"], "shadowsocks")
        self.assertEqual(r["protocol_label"], "Outline (Shadowsocks)")

        wg = "[Interface]\nPrivateKey = A=\nAddress = 10.0.0.2/32\n[Peer]\nPublicKey = B=\nEndpoint = 198.51.100.1:51820\n"
        r = ZPROV.parse_vpn_config_preview(wg)
        self.assertTrue(r["ok"])
        self.assertEqual(r["protocol"], "wireguard")

        awg = wg.replace("Address = 10.0.0.2/32", "Address = 10.0.0.2/32\nJc = 4\nS1 = 12")
        r = ZPROV.parse_vpn_config_preview(awg)
        self.assertTrue(r["ok"])
        self.assertEqual(r["protocol"], "amneziawg")

        r_bad = ZPROV.parse_vpn_config_preview("not-a-vpn-key")
        self.assertFalse(r_bad["ok"])

    def test_inspect_parses_standalone_state(self):
        class FakeT:
            kind = "ssh"
            def run(self, _cmd, timeout=15.0):
                return 0, "UID=0\nARCH=aarch64\nOS_TYPE=buildroot\nQB_INST=1\nQB_HEALTHY=1\nSA_INST=1\nSA_RUN=1\nSA_ACTIVE=1\n"
            def close(self):
                pass

        res = ZPROV.inspect_station("192.0.2.50", cfg={"station": {"ssh_port": 2222}}, transport=FakeT())
        self.assertTrue(res["standalone_installed"])
        self.assertTrue(res["standalone_running"])
        self.assertTrue(res["standalone_mode"])

    def test_provision_job_standalone_dry_run_and_persist(self):
        import json
        from unittest import mock

        class DummyT:
            kind = "ssh"
            def run(self, _cmd, timeout=30.0):
                return 0, "ok"
            def pull_bytes(self, _p):
                return b"data"
            def push_bytes(self, _d, _p, mode=0o644, on_progress=None):
                pass
            def close(self):
                pass

        saved = []
        base_cfg = {"station": {"ip": "192.0.2.50", "mode": "pc_bridge", "vpn_enabled": False, "vpn_config": ""}, "spotify": {}}
        mgr = ZPROV.ProvisionJobManager(transport_factory=lambda _ip, _cfg: DummyT(), persist_config=True)
        with (
            mock.patch.object(ZPROV, "inspect_station", return_value={"reachable": True, "is_root": True, "arch": "aarch64", "os_type": "buildroot", "provisioning_supported": True}),
            mock.patch.object(ZPROV.ZC, "load_config", side_effect=lambda **_kw: json.loads(json.dumps(base_cfg))),
            mock.patch.object(ZPROV.ZC, "save_config", side_effect=saved.append),
        ):
            opts = {
                "dry_run": True,
                "install_ssh_ota": False,
                "install_quasar_bridge": False,
                "station_mode": "standalone",
                "vpn_enabled": True,
                "vpn_config": "vless://11111111-2222-3333-4444-555555555555@example.com:443#DE",
                "install_soloist": False,
                "install_wakeword": False,
                "reboot_after": False,
            }
            mgr._reset_state(ip="192.0.2.50", opts=opts)
            mgr._run("192.0.2.50", opts, json.loads(json.dumps(base_cfg)))

        st = mgr.status()
        self.assertEqual(st["state"], "done")
        sa_step = next(s for s in st["steps"] if s["id"] == "install_standalone")
        self.assertEqual(sa_step["status"], "done")
        self.assertTrue(saved)
        self.assertEqual(saved[-1]["station"]["mode"], "standalone")
        self.assertTrue(saved[-1]["station"]["vpn_enabled"])

    def test_friendly_vpn_test_error(self):
        raw_timeout = 'Get "https://api.ipify.org?format=text": context deadline exceeded (Client.Timeout exceeded while awaiting headers)'
        wg_msg = ZPROV._friendly_vpn_test_error(raw_timeout, protocol="wireguard")
        self.assertIn("AmneziaWG", wg_msg)
        self.assertIn("VLESS", wg_msg)
        self.assertIn("Outline", wg_msg)
        self.assertNotIn("http", wg_msg.lower())
        self.assertNotIn("ipify", wg_msg.lower())
        self.assertNotIn("deadline exceeded", wg_msg.lower())

        vless_msg = ZPROV._friendly_vpn_test_error(raw_timeout, protocol="vless")
        self.assertIn("не ответил вовремя", vless_msg)
        self.assertNotIn("WireGuard", vless_msg)
        self.assertNotIn("http", vless_msg.lower())

        self.assertIn(
            "Не удалось найти адрес",
            ZPROV._friendly_vpn_test_error("dial tcp: lookup bad.example: no such host", protocol="vless"),
        )
        self.assertIn(
            "отклонил подключение",
            ZPROV._friendly_vpn_test_error("dial tcp 1.2.3.4:443: connection refused", protocol="trojan"),
        )
        self.assertIn(
            "защищённого соединения",
            ZPROV._friendly_vpn_test_error("tls handshake timeout / x509: certificate signed by unknown authority", protocol="vless"),
        )
        self.assertEqual(
            ZPROV._friendly_vpn_test_error("Ключ не содержит адрес сервера", protocol="vless"),
            "Ключ не содержит адрес сервера",
        )
        fallback = ZPROV._friendly_vpn_test_error("unexpected status 502 from https://1.1.1.1/cdn-cgi/trace", protocol="vless")
        self.assertNotIn("http", fallback.lower())
        self.assertIn("Не удалось подключиться", fallback)

    def test_adb_shell_stages_oversized_command(self):
        from unittest import mock
        from provisioner.zhora_adb import AdbTcpClient

        client = AdbTcpClient("127.0.0.1", port=5555)
        client._sock = object()
        client.max_data = 4096

        opened = []
        pushed = []

        class FakeStream:
            def __init__(self):
                self._buf = bytearray(b"UID=0\n__ZHORA_RC=0__\n")
                self.closed = False
                self.local_id = 1
                self.remote_id = 2

            def _read_wire(self, deadline=None):
                return b""

            def close(self):
                self.closed = True

        def fake_push(data, remote_path, mode=0o644, timeout=30.0):
            pushed.append((remote_path, data, mode))

        def fake_open(dest, timeout=30.0):
            opened.append(dest)
            return FakeStream()

        with (
            mock.patch.object(client, "push_bytes", side_effect=fake_push),
            mock.patch.object(client, "_open_stream", side_effect=fake_open),
            mock.patch("provisioner.zhora_adb.select.select", return_value=([], [], [])),
        ):
            rc, out = client.shell(ZPROV._INSPECT_SCRIPT, timeout=15.0)

        self.assertEqual(rc, 0)
        self.assertIn("UID=0", out)
        self.assertEqual(len(pushed), 1)
        self.assertTrue(pushed[0][0].startswith("/tmp/.zhora_cmd_"))
        self.assertTrue(pushed[0][0].endswith(".sh"))
        self.assertEqual(pushed[0][1], ZPROV._INSPECT_SCRIPT.encode("utf-8"))
        self.assertEqual(len(opened), 1)
        self.assertLess(len(opened[0].encode("utf-8")), 4096)
        self.assertIn(pushed[0][0], opened[0])

    def test_provision_job_does_not_misreport_transport_error_as_non_root(self):
        from unittest import mock

        class DummyT:
            kind = "adb"
            def close(self):
                pass

        bad_info = {
            "reachable": True,
            "uid": None,
            "is_root": False,
            "error": "ADB I/O error: [Errno 54] Connection reset by peer",
        }
        mgr = ZPROV.ProvisionJobManager(transport_factory=lambda _ip, _cfg: DummyT(), persist_config=False)
        opts = {"dry_run": True, "install_ssh_ota": False, "install_quasar_bridge": False, "reboot_after": False}
        mgr._reset_state(ip="192.0.2.50", opts=opts)
        with mock.patch.object(ZPROV, "inspect_station", return_value=bad_info) as m_insp:
            mgr._run("192.0.2.50", opts, {"station": {"ip": "192.0.2.50"}})

        self.assertEqual(m_insp.call_count, 2)
        st = mgr.status()
        self.assertEqual(st["state"], "error")
        self.assertIn("Не удалось прочитать состояние колонки", st["error"])
        self.assertNotIn("uid != 0", st["error"])

    def test_looks_like_subscription_url(self):
        self.assertTrue(ZPROV._looks_like_subscription_url("https://sub.example.com/api/v1/client/subscribe?token=abc"))
        self.assertTrue(ZPROV._looks_like_subscription_url("https://sub.example.com/sub/123"))
        self.assertTrue(ZPROV._looks_like_subscription_url("ssconf://keys.example.com/outline.json"))
        self.assertFalse(ZPROV._looks_like_subscription_url("http://user:pass@proxy.example.com:8080"))
        self.assertFalse(ZPROV._looks_like_subscription_url("http://198.51.100.1:8080"))
        self.assertFalse(ZPROV._looks_like_subscription_url("vless://1111@example.com:443"))

        preview = ZPROV.parse_vpn_config_preview("https://sub.example.com/api/sub/token123")
        self.assertTrue(preview["ok"])
        self.assertEqual(preview["protocol"], "subscription")
        self.assertTrue(preview["is_subscription"])

    def test_resolve_vpn_subscription_filters_info_and_prioritizes_vless_reality(self):
        import base64
        import json
        from unittest import mock

        vm_json = base64.b64encode(json.dumps({"add": "nl.example.com", "port": 443, "id": "uid-1", "ps": "NL-VMess"}).encode()).decode()
        creds = base64.urlsafe_b64encode(b"chacha20-ietf-poly1305:pw").decode().rstrip("=")
        lines = [
            f"vless://info@127.0.0.1:443#Осталось%20трафика%2010%20ГБ",
            f"ss://{creds}@ss.example.com:8388/?outline=1#Outline-DE",
            f"vmess://{vm_json}",
            "vless://11111111-2222-3333-4444-555555555555@de.example.com:443?security=reality&pbk=PUBKEY#DE-Reality",
        ]
        b64_body = base64.b64encode("\n".join(lines).encode("utf-8"))

        class FakeResp:
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
            def read(self):
                return b64_body

        with mock.patch.object(ZPROV.urllib.request, "urlopen", return_value=FakeResp()):
            res = ZPROV.resolve_vpn_subscription("https://sub.example.com/u/abc")

        self.assertTrue(res["ok"])
        self.assertEqual(res["count"], 3)
        self.assertEqual(res["best"]["protocol"], "vless")
        self.assertEqual(res["best"]["label"], "DE-Reality")

    def test_resolve_vpn_subscription_falls_back_to_direct_when_proxy_fails(self):
        import base64
        from unittest import mock

        node = "vless://11111111-2222-3333-4444-555555555555@example.com:443?security=reality&pbk=PUBKEY#Test-Node"
        b64_body = base64.b64encode(node.encode("utf-8"))

        class FakeResp:
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
            def read(self):
                return b64_body

        class FakeOpener:
            def open(self, _req, timeout=None):
                return FakeResp()

        with (
            mock.patch.object(ZPROV.os, "name", "nt"),
            mock.patch.object(ZPROV.urllib.request, "urlopen", side_effect=OSError("proxy reset")),
            mock.patch.object(ZPROV.urllib.request, "build_opener", return_value=FakeOpener()),
        ):
            res = ZPROV.resolve_vpn_subscription("https://sub.example/test")

        self.assertTrue(res["ok"])
        self.assertEqual(res["count"], 1)
        self.assertEqual(res["best"]["label"], "Test-Node")

    def test_standalone_vpn_subscription_resolves_and_tests_nodes(self):
        from unittest import mock

        node1 = {
            "ok": True,
            "protocol": "vless",
            "protocol_label": "VLESS",
            "server": "n1.example.com",
            "port": 443,
            "label": "Node1",
            "uri": "vless://1111@n1.example.com:443?security=reality#Node1",
        }
        node2 = {
            "ok": True,
            "protocol": "vless",
            "protocol_label": "VLESS",
            "server": "n2.example.com",
            "port": 443,
            "label": "Node2",
            "uri": "vless://2222@n2.example.com:443?security=reality#Node2",
        }
        fake_sub = {"ok": True, "count": 2, "best": node1, "nodes": [node1, node2]}

        def fake_station_test(uri, _ip, cfg=None, timeout=25.0):
            if uri == node1["uri"]:
                return {"ok": False, "tested_on": "station", "error": "context deadline exceeded"}
            return {"ok": True, "tested_on": "station", "latency_ms": 180, "exit_ip": "1.2.3.4"}

        with (
            mock.patch.object(ZPROV, "resolve_vpn_subscription", return_value=fake_sub),
            mock.patch.object(ZPROV, "_test_vpn_on_station", side_effect=fake_station_test),
        ):
            res = ZPROV.test_standalone_vpn("https://sub.example.com/u/xyz", station_ip="192.0.2.50")

        self.assertTrue(res["ok"])
        self.assertEqual(res["resolved_config"], node2["uri"])
        self.assertTrue(res["from_subscription"])
        self.assertEqual(res["nodes_count"], 2)
        self.assertEqual(res["tested_on"], "station")
        self.assertEqual(res["latency_ms"], 180)
        self.assertEqual(res["fallback_configs"], [node1["uri"]])

    def test_sync_standalone_config_to_station(self):
        import json
        from unittest import mock

        pushed = {}
        cmds = []

        class FakeT:
            kind = "ssh"
            def run(self, cmd, timeout=10.0):
                cmds.append(cmd)
                return 0, ""
            def push_bytes(self, data, remote_path, mode=0o644):
                pushed[remote_path] = (data, mode)
            def close(self):
                pass

        cfg = {
            "station": {"ip": "192.0.2.50", "ssh_port": 2222, "mode": "standalone", "vpn_enabled": False, "vpn_config": ""},
            "calendar": {"enabled": True, "ics_url": "https://cal.example.com/feed.ics"},
            "tracker": {"enabled": True, "oauth_token": "tok", "org_id": "1"},
            "gitlab": {"enabled": False},
            "telegram_bot": {"enabled": True, "bot_token": "b:1", "chat_id": "9"},
            "spotify": {"enabled": False},
            "llm": {"api_key": "k"},
            "assistant": {"name": "Жора"},
        }
        with mock.patch.object(ZPROV.time, "sleep", return_value=None):
            res = ZPROV.sync_standalone_config_to_station("192.0.2.50", cfg=cfg, transport=FakeT())

        self.assertTrue(res["ok"])
        self.assertFalse(res["binary_updated"])
        self.assertIn("/data/opt/zhora-standalone/config.json", pushed)
        self.assertIn("/data/opt/quasar-bridge/config.json", pushed)
        sa_pushed = json.loads(pushed["/data/opt/zhora-standalone/config.json"][0].decode("utf-8"))
        self.assertTrue(sa_pushed["calendar"]["enabled"])
        self.assertTrue(sa_pushed["tracker"]["enabled"])
        self.assertIn("Календарь", res["modules"])
        self.assertIn("Трекер", res["modules"])
        self.assertIn("Telegram", res["modules"])
        self.assertTrue(any("S98zhora-standalone restart" in c for c in cmds))

        # With standalone VPN enabled, sync also rewrites soloist.conf to loopback 127.0.0.1:10808.
        cmds_vpn = []
        class FakeTVpn(FakeT):
            def run(self, cmd, timeout=10.0):
                cmds_vpn.append(cmd)
                return 0, ""
        cfg_vpn = json.loads(json.dumps(cfg))
        cfg_vpn["station"]["vpn_enabled"] = True
        cfg_vpn["station"]["vpn_config"] = "vless://11111111-2222-3333-4444-555555555555@example.com:443#N"
        cfg_vpn["spotify"]["enabled"] = True
        with mock.patch.object(ZPROV.time, "sleep", return_value=None):
            res_vpn = ZPROV.sync_standalone_config_to_station("192.0.2.50", cfg=cfg_vpn, transport=FakeTVpn())
        self.assertTrue(res_vpn["ok"])
        self.assertTrue(any('export HTTPS_PROXY="http://127.0.0.1:10808"' in c for c in cmds_vpn))
        self.assertTrue(any('VOLUME_SYNC=0' in c and 'SOLOIST_ARGS="-i 100"' in c and '[v]olume-sync.sh' in c and 'ctl volume 100' in c for c in cmds_vpn))
        self.assertTrue(any('VOLUME_SYNC=0' in c and 'SOLOIST_ARGS="-i 100"' in c and '[v]olume-sync.sh' in c and 'ctl volume 100' in c for c in cmds))

    def test_ensure_station_soloist_proxy_uses_loopback_in_standalone(self):
        from unittest import mock
        import jarvis_tools as JT

        standalone_cfg = {
            "station": {
                "ip": "192.0.2.93",
                "ssh_port": 2222,
                "mode": "standalone",
                "vpn_enabled": True,
                "vpn_config": "vless://11111111-2222-3333-4444-555555555555@example.com:443#N",
            },
            "spotify": {"enabled": True},
            "vpn_proxy": {"enabled": True, "http_port": 8788, "socks_port": 8789},
        }
        with (
            mock.patch.object(JT, "_cfg", return_value=standalone_cfg),
            mock.patch.object(JT.ZC, "detect_lan_ip") as lan_mock,
            mock.patch.object(JT, "_station_ssh", return_value="REPAIRED") as ssh_mock,
        ):
            rep = JT.ensure_station_soloist_proxy()
        self.assertTrue(rep["ok"])
        self.assertTrue(rep["repaired"])
        lan_mock.assert_not_called()
        script = ssh_mock.call_args.args[0]
        self.assertIn('export HTTPS_PROXY="http://127.0.0.1:10808"', script)
        self.assertIn('export ALL_PROXY="socks5h://127.0.0.1:10808"', script)
        self.assertNotIn(":8788", script)

        no_vpn_cfg = {
            "station": {"ip": "192.0.2.93", "ssh_port": 2222, "mode": "standalone", "vpn_enabled": False, "vpn_config": ""},
            "spotify": {"enabled": True},
            "vpn_proxy": {"enabled": True, "http_port": 8788, "socks_port": 8789},
        }
        with (
            mock.patch.object(JT, "_cfg", return_value=no_vpn_cfg),
            mock.patch.object(JT, "_station_ssh") as ssh_mock2,
        ):
            rep2 = JT.ensure_station_soloist_proxy()
        self.assertTrue(rep2["ok"])
        self.assertFalse(rep2["repaired"])
        ssh_mock2.assert_not_called()

    def test_pull_standalone_config_from_station_reads_config_reminders_notes_and_soloist_key(self):
        import json
        import os
        import tempfile
        import zhora_config as ZC

        sa_cfg = {
            "assistant": {"name": "Жора", "user_name": "Алекс", "voice": "ermil", "city": "Казань", "timezone": "Europe/Moscow"},
            "llm": {"provider": "gemini", "api_key": "AIzaPULLED999999"},
            "spotify": {"enabled": True, "client_id": "cid", "client_secret": "csec"},
            "reminders": {"default_lead_minutes": 10, "speak_reminders": True},
            "vpn": {"enabled": False, "config": ""},
        }
        reminders = [{"id": "r1", "text": "Позвонить", "remind_at": "2027-01-01T10:00:00Z", "fired": False}]
        notes = [{"text": "Купить молоко", "created_at": "2026-12-27T10:00:00Z"}]
        fake_out = (
            "===ZHORA_SA_CFG_BEGIN===\n" + json.dumps(sa_cfg, ensure_ascii=False) + "\n===ZHORA_SA_CFG_END===\n"
            "===ZHORA_REM_BEGIN===\n" + json.dumps(reminders, ensure_ascii=False) + "\n===ZHORA_REM_END===\n"
            "===ZHORA_NOTES_BEGIN===\n" + json.dumps(notes, ensure_ascii=False) + "\n===ZHORA_NOTES_END===\n"
            "===ZHORA_SOLKEY_BEGIN===\nsol-key-from-speaker\n===ZHORA_SOLKEY_END===\n"
        )

        class FakeAdbT:
            kind = "adb"
            def run(self, cmd, timeout=12.0):
                return 0, fake_out
            def close(self):
                pass

        with tempfile.TemporaryDirectory() as td:
            old_dir = os.environ.get("ZHORA_DATA_DIR")
            os.environ["ZHORA_DATA_DIR"] = td
            ZC.invalidate_cache()
            try:
                local = json.loads(json.dumps(ZC.DEFAULT_CONFIG))
                local["station"]["ip"] = "192.0.2.115"
                local["assistant"]["voice"] = "zahar:fast"
                ZC.save_config(local)
                res = ZPROV.pull_standalone_config_from_station("192.0.2.115", cfg=local, transport=FakeAdbT())
                self.assertTrue(res["ok"])
                self.assertTrue(res["has_standalone_config"])
                self.assertTrue(res["changed"])
                self.assertEqual(res["connected_via"], "adb")
                self.assertEqual(res["config"]["assistant"]["voice"], "ermil")
                self.assertEqual(res["config"]["spotify"]["soloist_key"], "sol-key-from-speaker")
                self.assertEqual(res["reminders"], reminders)
                self.assertEqual(res["notes"], notes)
                reloaded = ZC.load_config(force_reload=True)
                self.assertEqual(reloaded["assistant"]["voice"], "ermil")
                self.assertEqual(reloaded["llm"]["api_key"], "AIzaPULLED999999")
                self.assertEqual(reloaded["station"]["ip"], "192.0.2.115")
            finally:
                if old_dir is None:
                    os.environ.pop("ZHORA_DATA_DIR", None)
                else:
                    os.environ["ZHORA_DATA_DIR"] = old_dir
                ZC.invalidate_cache()

    def test_reminders_and_sync_use_open_transport_adb_fallback(self):
        import json
        from unittest import mock

        pushed = {}

        class FakeAdbT:
            kind = "adb"
            def run(self, cmd, timeout=10.0):
                if "reminders.json" in cmd:
                    return 0, json.dumps([{"id": "1", "text": "Тест", "fired": False}], ensure_ascii=False)
                if "notes.json" in cmd:
                    return 0, json.dumps([{"text": "Заметка", "created_at": "2026-12-27T00:00:00Z"}], ensure_ascii=False)
                return 0, "OK"
            def push_bytes(self, data, remote_path, mode=0o644):
                assert isinstance(mode, int), f"mode must be int, got {type(mode)}"
                pushed[remote_path] = (data, mode)
            def close(self):
                pass

        cfg = {"station": {"ip": "192.0.2.115", "ssh_port": 2222, "mode": "standalone"}}
        with (
            mock.patch.object(ZPROV, "_tcp_open", side_effect=lambda ip, port, timeout=1.0: port == 5555),
            mock.patch.object(ZPROV, "open_transport", return_value=FakeAdbT()) as open_mock,
            mock.patch.object(ZPROV, "_authorize_local_ssh_key_over_transport", return_value=True) as pair_mock,
        ):
            r_get = ZPROV.read_station_reminders("192.0.2.115", cfg=cfg)
            self.assertTrue(r_get["ok"])
            self.assertEqual(len(r_get["reminders"]), 1)
            r_put = ZPROV.write_station_reminders([{"id": "2", "text": "Ок"}], "192.0.2.115", cfg=cfg)
            self.assertTrue(r_put["ok"])
            self.assertEqual(pushed["/data/opt/zhora-standalone/reminders.json"][1], 0o600)
            n_get = ZPROV.read_station_notes("192.0.2.115", cfg=cfg)
            self.assertTrue(n_get["ok"])
            self.assertEqual(len(n_get["notes"]), 1)
            n_put = ZPROV.write_station_notes([{"text": "Н"}], "192.0.2.115", cfg=cfg)
            self.assertTrue(n_put["ok"])
            self.assertEqual(pushed["/data/opt/zhora-standalone/notes.json"][1], 0o600)
            self.assertGreaterEqual(open_mock.call_count, 4)
            self.assertGreaterEqual(pair_mock.call_count, 4)

    def test_sync_updates_wakeword_sensitivity_only_when_changed_and_pull_reads_thr(self):
        import json
        import os
        import tempfile
        from unittest import mock
        import zhora_config as ZC

        cmds = []

        class FakeT:
            kind = "ssh"
            def __init__(self, cur_thr, cur_sub):
                self.cur_thr = cur_thr
                self.cur_sub = cur_sub
            def run(self, cmd, timeout=10.0):
                cmds.append(cmd)
                if "WW_FOUND=1" in cmd:
                    return 0, f"WW_FOUND=1\nWW_VER=ru-RU-custom-zhora-only-v1-int8-io\nWW_THR={self.cur_thr}\nWW_SUB={self.cur_sub}\n"
                if "WW_UPDATED=1" in cmd:
                    return 0, "WW_UPDATED=1\n"
                return 0, ""
            def push_bytes(self, data, remote_path, mode=0o644):
                pass
            def close(self):
                pass

        cfg = {
            "station": {"ip": "192.0.2.50", "ssh_port": 2222, "mode": "standalone", "vpn_enabled": False, "vpn_config": ""},
            "assistant": {"name": "Жора", "wakeword_sensitivity": 80},
            "llm": {"api_key": "k"},
            "spotify": {"enabled": False, "duck_volume_pct": 65},
        }
        want_thr, want_sub = ZC.wakeword_thresholds_for_sensitivity(80, "zhora_only")

        # 1. Threshold differs -> updates flags.txt and soft-restarts quasar_launcher2.
        cmds.clear()
        with mock.patch.object(ZPROV.time, "sleep", return_value=None):
            res1 = ZPROV.sync_standalone_config_to_station("192.0.2.50", cfg=cfg, transport=FakeT("0.99:0.45", "0.99:0.29"))
        self.assertTrue(res1["ok"])
        self.assertTrue(res1["wakeword_updated"])
        self.assertIn("Отклик «Жора»", res1["modules"])
        self.assertTrue(
            any(
                f"thresholds {want_thr}" in c
                and "pidof quasar_launcher2" in c
                and "killall quasar_launcher2 quasar_launcher" in c
                and "pkill quasar_launcher2" not in c
                and "control.sh apply" not in c
                for c in cmds
            )
        )

        # 2. Threshold already matches -> does NOT restart quasar_launcher2.
        cmds.clear()
        with mock.patch.object(ZPROV.time, "sleep", return_value=None):
            res2 = ZPROV.sync_standalone_config_to_station("192.0.2.50", cfg=cfg, transport=FakeT(want_thr, want_sub))
        self.assertTrue(res2["ok"])
        self.assertFalse(res2["wakeword_updated"])
        self.assertNotIn("Отклик «Жора»", res2["modules"])
        self.assertFalse(any("killall quasar_launcher2" in c or "pkill quasar_launcher2" in c for c in cmds))

        # 3. pull_standalone_config_from_station reads ZHORA_WW_THR and maps it to UI sensitivity.
        sa_cfg = {"assistant": {"voice": "ermil"}, "spotify": {"enabled": True, "duck_volume_pct": 65}}
        fake_out = (
            "===ZHORA_SA_CFG_BEGIN===\n" + json.dumps(sa_cfg) + "\n===ZHORA_SA_CFG_END===\n"
            "===ZHORA_REM_BEGIN===\n[]\n===ZHORA_REM_END===\n"
            "===ZHORA_NOTES_BEGIN===\n[]\n===ZHORA_NOTES_END===\n"
            "===ZHORA_SOLKEY_BEGIN===\n\n===ZHORA_SOLKEY_END===\n"
            "===ZHORA_WW_THR_BEGIN===\n0.99:0.32\n===ZHORA_WW_THR_END===\n"
        )
        class FakePullT:
            kind = "ssh"
            def run(self, cmd, timeout=12.0):
                return 0, fake_out
            def close(self):
                pass
        with tempfile.TemporaryDirectory() as td:
            old_dir = os.environ.get("ZHORA_DATA_DIR")
            os.environ["ZHORA_DATA_DIR"] = td
            ZC.invalidate_cache()
            try:
                local = json.loads(json.dumps(ZC.DEFAULT_CONFIG))
                res3 = ZPROV.pull_standalone_config_from_station("192.0.2.50", cfg=local, transport=FakePullT())
                self.assertTrue(res3["ok"])
                self.assertEqual(res3["config"]["assistant"]["wakeword_sensitivity"], 100)
                self.assertEqual(res3["config"]["spotify"]["duck_volume_pct"], 65)
            finally:
                if old_dir is None:
                    os.environ.pop("ZHORA_DATA_DIR", None)
                else:
                    os.environ["ZHORA_DATA_DIR"] = old_dir
                ZC.invalidate_cache()

    def test_sync_standalone_config_updates_outdated_binary(self):
        import tempfile
        from pathlib import Path
        from unittest import mock

        pushed = {}
        events = []

        class FakeT:
            kind = "ssh"
            def run(self, cmd, timeout=10.0):
                events.append(("run", cmd))
                if cmd == "uname -m":
                    return 0, "aarch64\n"
                if "/bkupgrade/data" in cmd:
                    return 0, "/bkupgrade/data/local/opt/zhora-standalone\n"
                if "sha256sum" in cmd:
                    return 0, "deadbeef\n"
                return 0, ""
            def push_bytes(self, data, remote_path, mode=0o644):
                events.append(("push", remote_path, mode))
                pushed[remote_path] = (data, mode)
            def close(self):
                pass

        cfg = {
            "station": {"ip": "192.0.2.50", "ssh_port": 2222, "mode": "standalone", "vpn_enabled": False, "vpn_config": ""},
            "calendar": {"enabled": True, "ics_url": "https://cal.example.com/feed.ics"},
            "llm": {"api_key": "k"},
            "assistant": {"name": "Жора"},
        }
        with tempfile.TemporaryDirectory() as td:
            fake_bin = Path(td) / "zhora-standalone-linux-arm64"
            fake_bin.write_bytes(b"new-standalone-binary")
            with mock.patch.object(ZPROV, "_locate_standalone_bin", return_value=fake_bin), \
                 mock.patch.object(ZPROV.time, "sleep", return_value=None):
                res = ZPROV.sync_standalone_config_to_station("192.0.2.50", cfg=cfg, transport=FakeT())

        self.assertTrue(res["ok"])
        self.assertTrue(res["binary_updated"])
        bin_path = "/bkupgrade/data/local/opt/zhora-standalone/zhora-standalone"
        self.assertEqual(pushed[bin_path], (b"new-standalone-binary", 0o755))
        stop_idx = next(i for i, e in enumerate(events) if e[0] == "run" and "S98zhora-standalone stop" in e[1])
        push_idx = next(i for i, e in enumerate(events) if e[0] == "push" and e[1] == bin_path)
        restart_idx = next(i for i, e in enumerate(events) if e[0] == "run" and "S98zhora-standalone restart" in e[1])
        self.assertLess(stop_idx, push_idx)
        self.assertLess(push_idx, restart_idx)

    def test_download_bytes_falls_back_on_winerror_10061_and_hides_raw_error(self):
        import urllib.error
        from unittest import mock

        class _FakeResp:
            def __init__(self, data: bytes):
                self._data = data

            def read(self):
                return self._data

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        class _FakeOpener:
            def __init__(self, behavior):
                self._behavior = behavior

            def open(self, req, timeout=60.0):
                return self._behavior(req, timeout)

        refused = urllib.error.URLError(ConnectionRefusedError(10061, "No connection could be made because the target machine actively refused it"))

        # 1. Default urlopen fails with WinError 10061 -> direct opener succeeds
        with mock.patch.object(ZPROV.os, "name", "nt"), \
             mock.patch.object(ZPROV, "_is_local_proxy_closed", return_value=False), \
             mock.patch.object(ZPROV.urllib.request, "urlopen", side_effect=refused), \
             mock.patch.object(ZPROV.urllib.request, "build_opener", return_value=_FakeOpener(lambda _r, _t: _FakeResp(b"ok-bytes"))):
            got = ZPROV._download_bytes("https://example.com/archive.tar.gz", timeout=5.0)
        self.assertEqual(got, b"ok-bytes")

        # 2. All attempts fail -> raises friendly Russian RuntimeError without raw WinError / urlopen
        def _always_fail(_r, _t):
            raise refused

        with mock.patch.object(ZPROV.os, "name", "nt"), \
             mock.patch.object(ZPROV, "_is_local_proxy_closed", return_value=True), \
             mock.patch.object(ZPROV.urllib.request, "urlopen", side_effect=refused), \
             mock.patch.object(ZPROV.urllib.request, "build_opener", return_value=_FakeOpener(_always_fail)), \
             mock.patch.object(ZPROV.time, "sleep"):
            with self.assertRaises(RuntimeError) as ctx:
                ZPROV._download_bytes("https://example.com/archive.tar.gz", timeout=5.0)
        msg = str(ctx.exception)
        self.assertNotIn("10061", msg)
        self.assertNotIn("urlopen", msg.lower())
        self.assertIn("Не удалось скачать", msg)

    def test_pick_vpn_fallback_uris_distinct_hosts(self):
        best = "vless://11111111-2222-3333-4444-555555555555@a.example.com:443#A1"
        nodes = [
            {"uri": best, "server": "a.example.com", "port": 443},
            {"uri": "vless://11111111-2222-3333-4444-555555555555@a.example.com:8443#A2", "server": "a.example.com", "port": 8443},
            {"uri": "trojan://pw1@b.example.com:443#B", "server": "b.example.com", "port": 443},
            {"uri": "ss://creds@c.example.com:8388#C", "server": "c.example.com", "port": 8388},
            {"uri": "vmess://payload@d.example.com:443#D", "server": "d.example.com", "port": 443},
            {"uri": "socks5://u:p@e.example.com:1080#SocksSkip", "server": "e.example.com", "port": 1080},
        ]
        fbs = ZPROV._pick_vpn_fallback_uris(nodes, best, max_fallbacks=3)
        self.assertEqual(len(fbs), 3)
        self.assertTrue(fbs[0].startswith("trojan://"))
        self.assertTrue(fbs[1].startswith("ss://"))
        self.assertTrue(fbs[2].startswith("vmess://"))
        self.assertNotIn(best, fbs)

    def test_sync_standalone_manages_soloist_lifecycle(self):
        import json
        from unittest import mock
        import zhora_config as ZC
        class _FakeTransport:
            def __init__(self, probe_out: str):
                self.probe_out = probe_out
                self.cmds: list[str] = []
                self.pushed: list[str] = []

            def run(self, cmd: str, timeout: float = 10.0):
                self.cmds.append(cmd)
                if 'echo "LIVE=$LIVE"' in cmd:
                    return 0, self.probe_out
                if "uname -m" in cmd:
                    return 0, "aarch64\n"
                if "S98zhora-standalone" in cmd or "pidof zhora-standalone" in cmd:
                    return 0, ""
                return 0, ""

            def push_bytes(self, data: bytes, remote_path: str, mode: int = 0o644):
                self.pushed.append(remote_path)

            def close(self):
                pass

        # 1. Spotify enabled, Soloist missing, no api.key -> friendly error
        cfg_no_key = json.loads(json.dumps(ZC.DEFAULT_CONFIG))
        cfg_no_key["station"]["ip"] = "192.0.2.10"
        cfg_no_key["spotify"]["enabled"] = True
        cfg_no_key["spotify"]["soloist_key"] = ""
        tr1 = _FakeTransport("LIVE=/bkupgrade/data/local/opt/soloist\nINST=0\nKEY=0\n")
        with mock.patch.object(ZPROV, "_locate_standalone_bin", return_value=None):
            res1 = ZPROV.sync_standalone_config_to_station(ip="192.0.2.10", cfg=cfg_no_key, transport=tr1)
        self.assertFalse(res1["ok"])
        self.assertIn("Soloist", res1["error"])

        # 2. Spotify enabled, Soloist missing, api.key provided -> installs Soloist BEFORE S98 restart
        cfg_with_key = json.loads(json.dumps(ZC.DEFAULT_CONFIG))
        cfg_with_key["station"]["ip"] = "192.0.2.10"
        cfg_with_key["spotify"]["enabled"] = True
        cfg_with_key["spotify"]["soloist_key"] = "solo-key-secret"
        tr2 = _FakeTransport("LIVE=/bkupgrade/data/local/opt/soloist\nINST=0\nKEY=0\n")
        events: list[str] = []

        orig_run = tr2.run
        def _tracked_run(cmd: str, timeout: float = 10.0):
            if "S98zhora-standalone restart" in cmd:
                events.append("restart_sa")
            return orig_run(cmd, timeout=timeout)
        tr2.run = _tracked_run

        def _fake_install(t, live, key, conf_bytes, log_fn=None):
            events.append("install_soloist")
            self.assertEqual(key, "solo-key-secret")
            self.assertEqual(live, "/bkupgrade/data/local/opt/soloist")

        with mock.patch.object(ZPROV, "_locate_standalone_bin", return_value=None), \
             mock.patch.object(ZPROV, "_install_soloist_via_transport", side_effect=_fake_install):
            res2 = ZPROV.sync_standalone_config_to_station(ip="192.0.2.10", cfg=cfg_with_key, transport=tr2)
        self.assertTrue(res2["ok"], res2)
        self.assertTrue(res2["soloist_installed"])
        self.assertEqual(events, ["install_soloist", "restart_sa"])

        # 3. Spotify disabled -> uninstalls Soloist completely (stops S97soloist, remounts rootfs rw/ro, removes files)
        cfg_off = json.loads(json.dumps(ZC.DEFAULT_CONFIG))
        cfg_off["station"]["ip"] = "192.0.2.10"
        cfg_off["spotify"]["enabled"] = False
        tr3 = _FakeTransport("")
        orig_run3 = tr3.run
        def _uninstall_run(cmd: str, timeout: float = 10.0):
            tr3.cmds.append(cmd)
            if "NEED_RM=0" in cmd:
                return 0, "REMOVED=1\n"
            if "S98zhora-standalone" in cmd or "pidof zhora-standalone" in cmd:
                return 0, ""
            return orig_run3(cmd, timeout=timeout)
        tr3.run = _uninstall_run
        with mock.patch.object(ZPROV, "_locate_standalone_bin", return_value=None), \
             mock.patch.object(ZPROV, "_install_soloist_via_transport") as mock_inst:
            res3 = ZPROV.sync_standalone_config_to_station(ip="192.0.2.10", cfg=cfg_off, transport=tr3)
        self.assertTrue(res3["ok"], res3)
        self.assertFalse(res3["soloist_installed"])
        self.assertTrue(res3["soloist_removed"])
        mock_inst.assert_not_called()
        rm_cmd = next(c for c in tr3.cmds if "NEED_RM=0" in c)
        for token in (
            "/etc/init.d/S97soloist stop",
            "remount,rw /",
            "rm -f /etc/init.d/S97soloist",
            "remount,ro /",
            "/bkupgrade/data/local/opt/soloist",
            "/data/local/opt/soloist",
            "/tmp/soloist-run",
        ):
            self.assertIn(token, rm_cmd)

    def test_macos_rdnss_sends_consistent_80_without_delay_or_rotation(self):
        from unittest import mock
        from provisioner.equasar import targeted_rdnss as TR

        sent_pkts: list[bytes] = []

        class _FakeSock:
            def sendto(self, data: bytes, addr):
                sent_pkts.append(data)

        def _rdnss_info(pkt: bytes) -> tuple[int, str]:
            i = 16  # RA fixed header
            while i + 2 <= len(pkt):
                opt_type = pkt[i]
                opt_len = pkt[i + 1] * 8
                if opt_type == 25:
                    cnt = (opt_len - 8) // 16
                    first = socket.inet_ntop(socket.AF_INET6, pkt[i + 8 : i + 24]) if cnt else ""
                    return cnt, first
                i += opt_len
            return 0, ""

        head1 = TR.ULA_SERVER_IPS[0]
        adv = TR.TargetedRdnssAdvertiser("192.168.0.114", "192.168.0.160", log_fn=lambda _m: None)
        adv._sock = _FakeSock()
        adv._src_mac = b"\x22\x37\x71\x9b\xdd\xda"
        adv._ifindex = 15
        adv._prefix = TR.ULA_PREFIX
        adv._dns_ipv6_list = list(TR.ULA_SERVER_IPS)
        adv._local_ipv6 = head1
        adv._target_addrs = ["fe80::3e0b:4fff:fedd:51f2"]
        adv._target_addr_set = {"fe80::3e0b:4fff:fedd:51f2"}
        adv._started = True

        with mock.patch.object(TR.sys, "platform", "darwin"), \
             mock.patch.object(TR.os, "name", "posix"), \
             mock.patch.object(TR.time, "monotonic", return_value=100.0), \
             mock.patch.object(adv, "_ensure_darwin_ndp_pinned") as m_pin, \
             mock.patch.object(adv, "_schedule_darwin_neighbor_probe") as m_probe:
            # IN RS pins NDP and immediately sends full x80 RA (head=::1)
            self.assertTrue(adv._handle_rs_packet(b"\x85\x00\x00\x00\x00\x00\x00\x00", "fe80::3e0b:4fff:fedd:51f2"))
            m_pin.assert_called_once_with("fe80::3e0b:4fff:fedd:51f2", "rs")
            # dhcp-discover & dhcp-request send immediately without deferral
            adv.trigger_burst("dhcp-discover")
            adv.trigger_burst("dhcp-request")

        self.assertEqual([_rdnss_info(p) for p in sent_pkts], [(80, head1), (80, head1), (80, head1)])
        self.assertEqual(sent_pkts[0], sent_pkts[1])
        self.assertEqual(sent_pkts[1], sent_pkts[2])
        self.assertEqual(m_probe.call_count, 3)

    def test_dhcp_router_faster_detects_timestamped_line(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            ctrl = ZPROV.RootStandController()
            ctrl._work_dir = Path(td)
            ctrl._local_ip_override = "192.168.0.160"
            ctrl._target_ip = "192.168.0.114"
            log_dir = Path(td) / "log"
            log_dir.mkdir(parents=True, exist_ok=True)
            (log_dir / "stand.log").write_text(
                "[*] DNS сервер слушает UDP 53 (quasar.* -> 192.168.0.160)\n"
                "[dhcp] 14:09:21.858 роутер 192.168.0.1 ответил быстрее — попробуй перезагрузить колонку ещё раз\n",
                encoding="utf-8",
            )
            st = ctrl.status_unlocked()
            self.assertTrue(st["dhcp_router_faster"])

    def test_macos_ndp_pin_and_unpin_lifecycle(self):
        from unittest import mock
        from provisioner.equasar import targeted_rdnss as TR

        mac = bytes.fromhex("3c0b4fdd51f2")
        ll = "fe80::3e0b:4fff:fedd:51f2"

        # macOS: first ndp -s succeeds
        with mock.patch.object(TR.sys, "platform", "darwin"), \
             mock.patch.object(TR, "_run_cmd", return_value=(0, "")) as m_cmd:
            self.assertTrue(TR.pin_darwin_ndp_neighbor(ll, mac, "en1"))
        m_cmd.assert_called_once_with(["ndp", "-s", f"{ll}%en1", "3c:0b:4f:dd:51:f2"])

        # macOS: first ndp -s fails -> deletes stale entry and retries ndp -s
        with mock.patch.object(TR.sys, "platform", "darwin"), \
             mock.patch.object(TR, "_run_cmd", side_effect=[(1, ""), (0, ""), (0, "")]) as m_cmd:
            self.assertTrue(TR.pin_darwin_ndp_neighbor(ll, mac, "en1"))
        self.assertEqual(
            [c.args[0] for c in m_cmd.call_args_list],
            [
                ["ndp", "-s", f"{ll}%en1", "3c:0b:4f:dd:51:f2"],
                ["ndp", "-d", f"{ll}%en1"],
                ["ndp", "-s", f"{ll}%en1", "3c:0b:4f:dd:51:f2"],
            ],
        )

        # Windows: strict no-op
        with mock.patch.object(TR.sys, "platform", "win32"), \
             mock.patch.object(TR, "_run_cmd") as m_cmd:
            self.assertFalse(TR.pin_darwin_ndp_neighbor(ll, mac, "Wi-Fi"))
            TR.unpin_darwin_ndp_neighbor(ll, "Wi-Fi")
        m_cmd.assert_not_called()

        # macOS unpin helper
        with mock.patch.object(TR.sys, "platform", "darwin"), \
             mock.patch.object(TR, "_run_cmd", return_value=(0, "")) as m_cmd:
            TR.unpin_darwin_ndp_neighbor(ll, "en1")
        m_cmd.assert_called_once_with(["ndp", "-d", f"{ll}%en1"])

        # TargetedRdnssAdvertiser.stop() unpins all pinned entries on darwin
        adv = TR.TargetedRdnssAdvertiser("192.168.0.114", "192.168.0.160", log_fn=lambda _m: None)
        adv._started = True
        adv._iface = "en1"
        adv._darwin_pinned_ndp.add(ll)
        with mock.patch.object(TR.sys, "platform", "darwin"), \
             mock.patch.object(TR, "unpin_darwin_ndp_neighbor") as m_unpin:
            adv.stop()
        m_unpin.assert_called_once_with(ll, "en1")
        self.assertEqual(adv._darwin_pinned_ndp, set())

    def test_l2_dns_arp_and_udp_reply_packet_builders(self):
        import struct
        from provisioner.equasar import targeted_l2_dns as TL2

        pc_mac = bytes.fromhex("2237719bddda")
        sp_mac = bytes.fromhex("3c0b4fdd51f2")

        arp = TL2.build_arp_reply(sp_mac, pc_mac, pc_mac, "192.168.0.1", sp_mac, "192.168.0.114")
        self.assertEqual(len(arp), 42)
        self.assertEqual(arp[0:6], sp_mac)
        self.assertEqual(arp[6:12], pc_mac)
        self.assertEqual(struct.unpack("!H", arp[12:14])[0], 0x0806)
        htype, ptype, hlen, plen, oper = struct.unpack("!HHBBH", arp[14:22])
        self.assertEqual((htype, ptype, hlen, plen, oper), (1, 0x0800, 6, 4, 2))
        self.assertEqual(arp[22:28], pc_mac)
        self.assertEqual(socket.inet_ntoa(arp[28:32]), "192.168.0.1")
        self.assertEqual(arp[32:38], sp_mac)
        self.assertEqual(socket.inet_ntoa(arp[38:42]), "192.168.0.114")

        for spoof_src in ("192.168.0.1", "77.88.8.8"):
            payload = b"\xab\xcd\x81\x80\x00\x01\x00\x01\x00\x00\x00\x00quasar"
            frame = TL2.build_l2_udp_reply(sp_mac, pc_mac, spoof_src, "192.168.0.114", 53, 54321, payload, ip_id=42)
            self.assertEqual(frame[0:6], sp_mac)
            self.assertEqual(frame[6:12], pc_mac)
            self.assertEqual(struct.unpack("!H", frame[12:14])[0], 0x0800)
            ip_hdr = frame[14:34]
            self.assertEqual(TL2._inet_checksum(ip_hdr), 0)
            self.assertEqual(socket.inet_ntoa(ip_hdr[12:16]), spoof_src)
            self.assertEqual(socket.inet_ntoa(ip_hdr[16:20]), "192.168.0.114")
            udp_pkt = frame[34:]
            pseudo = ip_hdr[12:20] + struct.pack("!BBH", 0, 17, len(udp_pkt))
            self.assertEqual(TL2._inet_checksum(pseudo + udp_pkt), 0)
            self.assertEqual(udp_pkt[8:], payload)

        # parse_bpf_packets with 4-byte BPF_WORDALIGN padding
        f1 = b"A" * 42  # 18 + 42 = 60 (aligned to 4)
        f2 = b"B" * 43  # 18 + 43 = 61 -> pad 3 -> 64
        f3 = b"C" * 14
        buf = (
            struct.pack("=IIIIH", 1, 2, len(f1), len(f1), 18) + f1
            + struct.pack("=IIIIH", 3, 4, len(f2), len(f2), 18) + f2 + b"\x00\x00\x00"
            + struct.pack("=IIIIH", 5, 6, len(f3), len(f3), 18) + f3
        )
        self.assertEqual(TL2.parse_bpf_packets(buf), [f1, f2, f3])

        prog = TL2.build_bpf_src_mac_filter(sp_mac)
        self.assertEqual(len(prog), 48)  # 6 instructions * 8 bytes
        insns = [struct.unpack_from("HBBI", prog, i * 8) for i in range(6)]
        self.assertEqual(insns[0], (0x20, 0, 0, 6))
        self.assertEqual(insns[1][3], struct.unpack("!I", sp_mac[0:4])[0])
        self.assertEqual(insns[2], (0x28, 0, 0, 10))
        self.assertEqual(insns[3][3], struct.unpack("!H", sp_mac[4:6])[0])
        self.assertEqual(insns[4], (0x06, 0, 0, 65535))
        self.assertEqual(insns[5], (0x06, 0, 0, 0))

    def test_l2_dns_interceptor_frame_routing_and_restore(self):
        import struct
        from unittest import mock
        from provisioner.equasar import targeted_l2_dns as TL2

        pc_mac = bytes.fromhex("2237719bddda")
        sp_mac = bytes.fromhex("3c0b4fdd51f2")
        gw_mac = bytes.fromhex("04bad64be6fe")

        written: list[bytes] = []
        dns_calls: list[tuple[bytes, str, str]] = []
        learned_ips: list[str] = []

        def _dns_handler(q: bytes, cip: str, dip: str) -> bytes:
            dns_calls.append((q, cip, dip))
            return q[:2] + b"\x81\x80" + q[4:]

        srv = TL2.TargetedL2DnsInterceptor(
            target_ip="192.168.0.114",
            local_ip="192.168.0.160",
            gateway_ip="192.168.0.1",
            dns_handler=_dns_handler,
            target_mac="3c:0b:4f:dd:51:f2",
            log_fn=lambda _m: None,
            on_ip_learned_fn=learned_ips.append,
        )
        srv._pc_mac = pc_mac
        srv._gateway_mac = gw_mac
        srv._pc_ip_bytes = socket.inet_aton("192.168.0.160")
        srv._gateway_ip_bytes = socket.inet_aton("192.168.0.1")
        srv._started = True
        srv._write_frame = lambda f: (written.append(f) or True)

        def _make_ipv4_pkt(dst_mac: bytes, src_ip: str, dst_ip: str, proto: int, l4: bytes) -> bytes:
            total = 20 + len(l4)
            hdr = struct.pack(
                "!BBHHHBBH4s4s",
                0x45, 0, total, 1, 0, 64, proto, 0,
                socket.inet_aton(src_ip), socket.inet_aton(dst_ip),
            )
            return dst_mac + sp_mac + struct.pack("!H", 0x0800) + hdr + l4

        # 1. ARP Request for gateway_ip from speaker updates IP, replies spoofed ARP, schedules burst
        arp_req = (
            b"\xff\xff\xff\xff\xff\xff" + sp_mac + struct.pack("!H", 0x0806)
            + struct.pack("!HHBBH", 1, 0x0800, 6, 4, 1)
            + sp_mac + socket.inet_aton("192.168.0.115")
            + b"\x00" * 6 + socket.inet_aton("192.168.0.1")
        )
        srv._handle_frame(arp_req)
        self.assertEqual(srv.target_ip, "192.168.0.115")
        self.assertEqual(learned_ips, ["192.168.0.115"])
        self.assertEqual(len(written), 1)
        self.assertEqual(written[0][0:6], sp_mac)
        self.assertEqual(written[0][22:28], pc_mac)
        self.assertEqual(socket.inet_ntoa(written[0][28:32]), "192.168.0.1")
        self.assertEqual(len(srv._burst_times), 3)

        # 2. UDP:53 to gateway (192.168.0.1) and external DNS (77.88.8.8) intercepted & spoofed, NOT forwarded
        written.clear()
        for dst_dns in ("192.168.0.1", "77.88.8.8"):
            q = b"\x12\x34\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00\x06quasar\x06yandex\x03net\x00\x00\x01\x00\x01"
            udp = struct.pack("!HHHH", 40000, 53, 8 + len(q), 0) + q
            srv._handle_frame(_make_ipv4_pkt(pc_mac, "192.168.0.115", dst_dns, 17, udp))
        self.assertEqual([c[2] for c in dns_calls], ["192.168.0.1", "77.88.8.8"])
        self.assertEqual(len(written), 2)
        for frame, dst_dns in zip(written, ("192.168.0.1", "77.88.8.8")):
            self.assertEqual(frame[0:6], sp_mac)
            self.assertEqual(socket.inet_ntoa(frame[26:30]), dst_dns)
            self.assertEqual(socket.inet_ntoa(frame[30:34]), "192.168.0.115")
            self.assertEqual(struct.unpack("!HH", frame[34:38]), (53, 40000))

        # 3. Non-DNS IPv4 (TCP:443 CDN and UDP:123 NTP) forwarded to gateway_mac with untouched IPv4
        written.clear()
        cdn_pkt = _make_ipv4_pkt(pc_mac, "192.168.0.115", "93.158.134.32", 6, b"\xaa\xbb\x01\xbb" + b"\x00" * 16)
        ntp_pkt = _make_ipv4_pkt(pc_mac, "192.168.0.115", "195.210.189.106", 17, struct.pack("!HHHH", 12345, 123, 20, 0) + b"\x1b" * 12)
        srv._handle_frame(cdn_pkt)
        srv._handle_frame(ntp_pkt)
        self.assertEqual(len(written), 2)
        for orig, fwd in zip((cdn_pkt, ntp_pkt), written):
            self.assertEqual(fwd[0:6], gw_mac)
            self.assertEqual(fwd[6:12], pc_mac)
            self.assertEqual(fwd[12:], orig[12:])

        # 4. Packets addressed to PC IP or broadcast DHCP are NOT forwarded
        written.clear()
        srv._handle_frame(_make_ipv4_pkt(pc_mac, "192.168.0.115", "192.168.0.160", 6, b"\xaa\xbb\x01\xbb" + b"\x00" * 16))
        srv._handle_frame(_make_ipv4_pkt(b"\xff\xff\xff\xff\xff\xff", "0.0.0.0", "255.255.255.255", 17, struct.pack("!HHHH", 68, 67, 16, 0) + b"\x00" * 8))
        self.assertEqual(written, [])

        # 5. stop() sends 3 real-gateway ARP restore frames
        written.clear()
        with mock.patch.object(TL2.time, "sleep"):
            srv.stop()
        self.assertEqual(len(written), 3)
        for f in written:
            self.assertEqual(f[0:6], sp_mac)
            self.assertEqual(f[6:12], gw_mac)
            self.assertEqual(f[22:28], gw_mac)
            self.assertEqual(socket.inet_ntoa(f[28:32]), "192.168.0.1")

        # 6. Windows without Npcap: start() returns False gracefully
        win_srv = TL2.TargetedL2DnsInterceptor("192.168.0.114", "192.168.0.160", "192.168.0.1", _dns_handler, log_fn=lambda _m: None)
        with mock.patch.object(TL2.sys, "platform", "win32"), \
             mock.patch.object(TL2, "_load_wpcap", return_value=None):
            self.assertFalse(win_srv.start())

    def test_l2_dns_linux_af_packet_backend(self):
        import struct
        import threading
        from unittest import mock
        from provisioner.equasar import targeted_l2_dns as TL2

        pc_mac = bytes.fromhex("aa1122334455")
        sp_mac = bytes.fromhex("3c0b4fdd51f2")
        sp_mac2 = bytes.fromhex("3c0b4fdd51f3")
        gw_mac = bytes.fromhex("04bad64be6fe")

        q = b"\x12\x34\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00\x06quasar\x06yandex\x03net\x00\x00\x01\x00\x01"
        udp = struct.pack("!HHHH", 41234, 53, 8 + len(q), 0) + q
        ip_hdr = struct.pack(
            "!BBHHHBBH4s4s",
            0x45, 0, 20 + len(udp), 7, 0, 64, 17, 0,
            socket.inet_aton("192.168.0.114"), socket.inet_aton("77.88.8.8"),
        )
        dns_frame = pc_mac + sp_mac + struct.pack("!H", 0x0800) + ip_hdr + udp
        sent_frames: list[bytes] = []
        dns_reply_ev = threading.Event()

        class FakeLinuxSock:
            def __init__(self):
                self._idx = 0
                self.closed = False
                self.sockopts: list[tuple[int, int, bytes]] = []

            def setsockopt(self, level, opt, val):
                self.sockopts.append((level, opt, val))

            def recvfrom(self, _n):
                self._idx += 1
                if self._idx == 1:
                    # Outgoing frame must be skipped (PACKET_OUTGOING == 4)
                    return dns_frame, ("eth0", 0x0800, TL2.PACKET_OUTGOING, 0, b"")
                if self._idx == 2:
                    return dns_frame, ("eth0", 0x0800, 0, 0, sp_mac)
                return b"", ("eth0", 0, 0, 0, b"")

            def send(self, frame: bytes):
                sent_frames.append(frame)
                if len(frame) > 42 and frame[23] == 17:
                    dns_reply_ev.set()
                return len(frame)

            def close(self):
                self.closed = True

        fake_sock = FakeLinuxSock()
        srv = TL2.TargetedL2DnsInterceptor(
            target_ip="192.168.0.114",
            local_ip="192.168.0.160",
            gateway_ip="192.168.0.1",
            dns_handler=lambda query, _cip, _dip: query[:2] + b"\x81\x80" + query[4:],
            target_mac="3c:0b:4f:dd:51:f2",
            log_fn=lambda _m: None,
        )

        def _fake_select(fds, *_a):
            if fake_sock._idx < 2:
                return fds, [], []
            srv._stop_event.wait(0.05)
            return [], [], []

        with (
            mock.patch.object(TL2.sys, "platform", "linux"),
            mock.patch.object(TL2, "_find_lan_iface_and_mac", return_value=("eth0", pc_mac, "")),
            mock.patch.object(TL2._TD, "resolve_mac_from_arp", return_value=gw_mac),
            mock.patch.object(TL2, "_open_linux_packet_socket", return_value=fake_sock),
            mock.patch.object(TL2, "_install_linux_bpf_filter") as m_bpf,
            mock.patch.object(TL2.select, "select", side_effect=_fake_select),
            mock.patch.object(TL2.time, "sleep"),
        ):
            self.assertTrue(srv.start())
            self.assertTrue(dns_reply_ev.wait(timeout=2.0))
            m_bpf.assert_called_once()
            self.assertTrue(srv.set_target_mac(sp_mac2))
            self.assertEqual(m_bpf.call_count, 2)
            srv.stop()

        self.assertTrue(fake_sock.closed)
        # First frame: spoof ARP; at least one spoofed UDP:53 reply; last 3 frames: restore ARP
        udp_replies = [f for f in sent_frames if len(f) > 42 and f[23] == 17 and socket.inet_ntoa(f[26:30]) == "77.88.8.8"]
        self.assertEqual(len(udp_replies), 1)
        self.assertEqual(sent_frames[-1][0:6], sp_mac2)
        self.assertEqual(sent_frames[-1][22:28], gw_mac)

    def test_l2_dns_windows_wpcap_backend_and_missing_npcap_fallback(self):
        import ctypes
        import struct
        import threading
        import time
        from unittest import mock
        from provisioner.equasar import targeted_l2_dns as TL2

        logs: list[str] = []
        srv_missing = TL2.TargetedL2DnsInterceptor(
            target_ip="192.168.0.114",
            local_ip="192.168.0.160",
            gateway_ip="192.168.0.1",
            dns_handler=lambda q, _c, _d: q,
            log_fn=logs.append,
        )
        with (
            mock.patch.object(TL2.sys, "platform", "win32"),
            mock.patch.object(TL2, "_load_wpcap", return_value=None),
        ):
            self.assertFalse(srv_missing.start())
        self.assertTrue(any("Npcap не установлен" in ln for ln in logs), logs)

        pc_mac = bytes.fromhex("2237719bddda")
        sp_mac = bytes.fromhex("3c0b4fdd51f2")
        sp_mac2 = bytes.fromhex("3c0b4fdd51f3")
        gw_mac = bytes.fromhex("04bad64be6fe")
        npf_dev = r"\Device\NPF_{11111111-2222-3333-4444-555555555555}"

        q = b"\x56\x78\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00\x06quasar\x06yandex\x03net\x00\x00\x01\x00\x01"
        udp = struct.pack("!HHHH", 42000, 53, 8 + len(q), 0) + q
        ip_hdr = struct.pack(
            "!BBHHHBBH4s4s",
            0x45, 0, 20 + len(udp), 9, 0, 64, 17, 0,
            socket.inet_aton("192.168.0.114"), socket.inet_aton("192.168.0.1"),
        )
        pkt_bytes = pc_mac + sp_mac + struct.pack("!H", 0x0800) + ip_hdr + udp
        raw_buf = (ctypes.c_ubyte * len(pkt_bytes)).from_buffer_copy(pkt_bytes)
        hdr = TL2._WinPcapPkthdr(0, 0, len(pkt_bytes), len(pkt_bytes))

        sent_frames: list[bytes] = []
        opened_devs: list[str] = []
        filters: list[bytes] = []
        closed_handles: list[int] = []
        dns_reply_ev = threading.Event()
        next_calls = {"n": 0}

        class FakeWpcap:
            def pcap_open_live(self, dev_b, _snap, _promisc, _to_ms, _errbuf):
                opened_devs.append(dev_b.decode("ascii"))
                return 0x1234

            def pcap_compile(self, _handle, _fp, expr_b, _opt, _mask):
                filters.append(expr_b)
                return 0

            def pcap_setfilter(self, _handle, _fp):
                return 0

            def pcap_freecode(self, _fp):
                pass

            def pcap_next_ex(self, _handle, hdr_ptr_ref, data_ptr_ref):
                next_calls["n"] += 1
                if next_calls["n"] == 1:
                    ctypes.cast(hdr_ptr_ref, ctypes.POINTER(ctypes.c_void_p))[0] = ctypes.addressof(hdr)
                    ctypes.cast(data_ptr_ref, ctypes.POINTER(ctypes.c_void_p))[0] = ctypes.addressof(raw_buf)
                    return 1
                time.sleep(0.02)
                return 0

            def pcap_sendpacket(self, _handle, frame, _length):
                b = bytes(frame)
                sent_frames.append(b)
                if len(b) > 42 and b[23] == 17:
                    dns_reply_ev.set()
                return 0

            def pcap_close(self, handle):
                closed_handles.append(handle)

        fake_wpcap = FakeWpcap()
        srv = TL2.TargetedL2DnsInterceptor(
            target_ip="192.168.0.114",
            local_ip="192.168.0.160",
            gateway_ip="192.168.0.1",
            dns_handler=lambda query, _cip, _dip: query[:2] + b"\x81\x80" + query[4:],
            target_mac="3c:0b:4f:dd:51:f2",
            log_fn=lambda _m: None,
        )
        with (
            mock.patch.object(TL2.sys, "platform", "win32"),
            mock.patch.object(TL2, "_load_wpcap", return_value=fake_wpcap),
            mock.patch.object(TL2, "_find_lan_iface_and_mac", return_value=("Wi-Fi", pc_mac, npf_dev)),
            mock.patch.object(TL2._TD, "resolve_mac_from_arp", return_value=gw_mac),
            mock.patch.object(TL2.time, "sleep"),
        ):
            self.assertTrue(srv.start())
            self.assertTrue(dns_reply_ev.wait(timeout=2.0))
            self.assertTrue(srv.set_target_mac(sp_mac2))
            srv.stop()

        self.assertEqual(opened_devs, [npf_dev])
        self.assertEqual(filters, [b"ether src 3c:0b:4f:dd:51:f2", b"ether src 3c:0b:4f:dd:51:f3"])
        self.assertEqual(closed_handles, [0x1234])
        udp_replies = [f for f in sent_frames if len(f) > 42 and f[23] == 17 and socket.inet_ntoa(f[26:30]) == "192.168.0.1"]
        self.assertEqual(len(udp_replies), 1)
        self.assertEqual(sent_frames[-1][0:6], sp_mac2)
        self.assertEqual(sent_frames[-1][22:28], gw_mac)

    def test_stand_status_exposes_l2_dns_active(self):
        with tempfile.TemporaryDirectory() as td:
            ctrl = ZPROV.RootStandController()
            ctrl._work_dir = Path(td)
            ctrl._local_ip_override = "192.168.0.160"
            ctrl._target_ip = "192.168.0.114"
            log_dir = Path(td) / "log"
            log_dir.mkdir(parents=True, exist_ok=True)
            stand_log = log_dir / "stand.log"

            stand_log.write_text("[*] DNS сервер слушает UDP 53\n", encoding="utf-8")
            st = ctrl.status_unlocked()
            self.assertFalse(st["l2_dns_active"])
            self.assertIn("npcap_installed", st)
            self.assertIn("wifi_available", st)
            self.assertIn("hotspot_supported", st)

            stand_log.write_text(
                "[*] DNS сервер слушает UDP 53\n"
                "[l2-dns] активен для 3c:0b:4f:dd:51:f2 (192.168.0.114) на Wi-Fi [windows]\n",
                encoding="utf-8",
            )
            self.assertTrue(ctrl.status_unlocked()["l2_dns_active"])

    def test_windows_npcap_detection_and_installer_download_and_launch(self):
        import io
        from unittest import mock

        # 1. is_windows_npcap_installed checks System32\Npcap\wpcap.dll on win32
        with (
            mock.patch.object(ZPROV.sys, "platform", "win32"),
            mock.patch.object(ZPROV.os.path, "isfile", side_effect=lambda p: p.endswith("Npcap/wpcap.dll") or p.endswith(r"Npcap\wpcap.dll")),
        ):
            self.assertTrue(ZPROV.is_windows_npcap_installed())

        with (
            mock.patch.object(ZPROV.sys, "platform", "darwin"),
            mock.patch.object(ZPROV.os, "name", "posix"),
        ):
            self.assertFalse(ZPROV.is_windows_npcap_installed())

        # 2. fetch_latest_npcap_url parses npcap.com HTML and falls back on error
        class _FakeResp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

        html = b'<a href="/dist/npcap-1.95.exe">Npcap 1.95 installer</a>'
        with mock.patch.object(ZPROV.urllib.request, "urlopen", return_value=_FakeResp(html)):
            self.assertEqual(ZPROV.fetch_latest_npcap_url(), "https://npcap.com/dist/npcap-1.95.exe")

        with mock.patch.object(ZPROV.urllib.request, "urlopen", side_effect=OSError("offline")):
            self.assertEqual(ZPROV.fetch_latest_npcap_url(), ZPROV._NPCAP_FALLBACK_URLS[0])

        # 3. install_windows_npcap validates PE MZ header and launches interactive installer (no /S)
        fake_exe = b"MZ" + b"\x00" * 120_000
        started: list[str] = []
        with (
            tempfile.TemporaryDirectory() as td,
            mock.patch.object(ZPROV.sys, "platform", "win32"),
            mock.patch.object(ZPROV, "is_windows_npcap_installed", return_value=False),
            mock.patch.object(ZPROV, "fetch_latest_npcap_url", return_value="https://npcap.com/dist/npcap-1.95.exe"),
            mock.patch.object(ZPROV.tempfile, "gettempdir", return_value=td),
            mock.patch.object(ZPROV.urllib.request, "urlopen", return_value=_FakeResp(fake_exe)),
            mock.patch.object(ZPROV.os, "startfile", side_effect=started.append, create=True),
        ):
            res = ZPROV.install_windows_npcap()
        self.assertTrue(res["ok"])
        self.assertTrue(res["launched"])
        self.assertEqual(res["url"], "https://npcap.com/dist/npcap-1.95.exe")
        self.assertEqual(len(started), 1)
        self.assertTrue(started[0].endswith("zhora-npcap-setup.exe"))

        # 4. Download failure returns open_url fallback
        with (
            tempfile.TemporaryDirectory() as td,
            mock.patch.object(ZPROV.sys, "platform", "win32"),
            mock.patch.object(ZPROV, "is_windows_npcap_installed", return_value=False),
            mock.patch.object(ZPROV, "fetch_latest_npcap_url", return_value="https://npcap.com/dist/npcap-1.95.exe"),
            mock.patch.object(ZPROV.tempfile, "gettempdir", return_value=td),
            mock.patch.object(ZPROV.urllib.request, "urlopen", side_effect=OSError("blocked")),
        ):
            res_err = ZPROV.install_windows_npcap()
        self.assertFalse(res_err["ok"])
        self.assertEqual(res_err["open_url"], "https://npcap.com/#download")

    def test_windows_network_capabilities_wifi_present_and_absent(self):
        from unittest import mock

        old_cache = ZPROV._WIN_CAPS_CACHE
        try:
            ZPROV._WIN_CAPS_CACHE = None
            with (
                mock.patch.object(ZPROV.sys, "platform", "darwin"),
                mock.patch.object(ZPROV.os, "name", "posix"),
            ):
                self.assertEqual(
                    ZPROV.detect_windows_network_capabilities(force_refresh=True),
                    {"is_windows": False, "windivert_bundled": False, "npcap_installed": False, "wifi_available": False, "hotspot_supported": False},
                )

            fake_proc_no_wifi = mock.MagicMock(stdout="WIFI=0|HOTSPOT=0\n", returncode=0)
            with (
                mock.patch.object(ZPROV.sys, "platform", "win32"),
                mock.patch.object(ZPROV, "is_windows_npcap_installed", return_value=False),
                mock.patch.object(ZPROV, "is_windows_windivert_available", return_value=True),
                mock.patch.object(ZPROV.subprocess, "run", return_value=fake_proc_no_wifi),
            ):
                caps_eth = ZPROV.detect_windows_network_capabilities(force_refresh=True)
            self.assertEqual(
                caps_eth,
                {"is_windows": True, "windivert_bundled": True, "npcap_installed": False, "wifi_available": False, "hotspot_supported": False},
            )

            # npcap_installed is never cached even while Wi-Fi/hotspot stays cached
            fake_proc_wifi = mock.MagicMock(stdout="WIFI=1|HOTSPOT=1\n", returncode=0)
            with (
                mock.patch.object(ZPROV.sys, "platform", "win32"),
                mock.patch.object(ZPROV, "is_windows_npcap_installed", return_value=True),
                mock.patch.object(ZPROV, "is_windows_windivert_available", return_value=True),
                mock.patch.object(ZPROV.subprocess, "run", return_value=fake_proc_wifi) as m_run,
            ):
                caps_cached = ZPROV.detect_windows_network_capabilities(force_refresh=False)
                self.assertTrue(caps_cached["npcap_installed"])
                self.assertTrue(caps_cached["windivert_bundled"])
                self.assertFalse(caps_cached["wifi_available"])
                m_run.assert_not_called()

                caps_wifi = ZPROV.detect_windows_network_capabilities(force_refresh=True)
                self.assertEqual(
                    caps_wifi,
                    {"is_windows": True, "windivert_bundled": True, "npcap_installed": True, "wifi_available": True, "hotspot_supported": True},
                )
                m_run.assert_called_once()
        finally:
            ZPROV._WIN_CAPS_CACHE = old_cache

    def test_hotspot_subnet_client_spoofs_speaker_only_dns(self):
        import importlib.util

        eq_path = Path(__file__).resolve().parent.parent / "provisioner" / "equasar" / "equasar_server.py"
        spec = importlib.util.spec_from_file_location("test_eq_hotspot_dns_mod", str(eq_path))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        self.assertTrue(mod._is_speaker_dns_client("192.168.137.42"))
        self.assertFalse(mod._is_speaker_dns_client("192.168.137.1"))
        self.assertTrue(mod._should_spoof_dns(b"quasar.yandex.ru", "192.168.137.42"))
        self.assertFalse(mod._should_spoof_dns(b"quasar.yandex.ru", "192.168.137.1"))
        self.assertEqual(mod._best_ips("192.168.137.42"), ["192.168.137.1"])
        self.assertEqual(mod._dns_dst_tag("wd:77.88.8.8"), " [wd:77.88.8.8]")

    def test_parse_stand_firmware_timeline(self):
        stand_log = "\n".join([
            "[SPEAKER-UA] ip=192.168.0.114 platform=yandexmidi version=0.18.1.23.factory-4 is_factory=1 path=/generate_204",
            "[OTA-REQ] platform=yandexmidi current_ver=0.18.1.23.factory-4 path=/check_updates",
            "  >>> [OTA-FACTORY] yandexmidi (0.18.1.23.factory-4) -> автоматически отдаю проверенную 0.369.1.46 <<<",
            "  >>> [OTA-NONE] platform=yandexstation_2 current_ver=2.0.1 reason=unsupported_or_not_factory — hasUpdate:false <<<",
            "[OTA-UPSTREAM] platform=yandexstation_2 current_ver=2.0.1 has_update=1 target_ver=2.10.5 host=quasar.s3.yandex.net",
        ])
        dns_log = "\n".join([
            "192.168.0.114 A quasar.yandex.net -> 192.168.0.160 [l2:192.168.0.1]",
            "192.168.0.114 BLOCK-OTA quasar.s3.yandex.net (type 1) -> NXDOMAIN",
        ])
        tl = ZPROV.parse_stand_firmware_timeline(stand_log, dns_log)
        self.assertEqual(tl["post_reset_firmware"], "0.18.1.23.factory-4")
        self.assertEqual(tl["served_ota_version"], "0.369.1.46")
        self.assertEqual(tl["upstream_ota_version"], "2.10.5")
        self.assertEqual(tl["observed_uas"][0]["platform"], "yandexmidi")
        self.assertTrue(tl["observed_uas"][0]["is_factory"])
        self.assertEqual([r["action"] for r in tl["ota_requests"]], ["request", "factory_offer", "none", "upstream"])
        self.assertEqual(tl["ota_domains_queried"], ["quasar.yandex.net", "quasar.s3.yandex.net"])

    def test_windivert_struct_layout_and_packet_helpers(self):
        import ctypes
        import tempfile
        from unittest import mock
        from provisioner.equasar import windivert_dns as wd

        self.assertEqual(ctypes.sizeof(wd.WinDivertAddress), 80)
        self.assertEqual(wd.WinDivertAddress.Data.offset, 16)

        with tempfile.TemporaryDirectory() as td:
            wd_custom = Path(td) / "custom_wd"
            wd_custom.mkdir()
            (wd_custom / "WinDivert.dll").write_bytes(b"MZ")
            (wd_custom / "WinDivert64.sys").write_bytes(b"MZ")

            wd_work = Path(td) / "work"
            (wd_work / "windivert").mkdir(parents=True)
            (wd_work / "windivert" / "WinDivert.dll").write_bytes(b"MZ")
            (wd_work / "windivert" / "WinDivert64.sys").write_bytes(b"MZ")

            with mock.patch.dict(os.environ, {"EQUASAR_WINDIVERT_DIR": str(wd_custom), "EQUASAR_WORK_DIR": ""}, clear=False):
                self.assertEqual(wd.find_windivert_dir(), wd_custom)
            with mock.patch.dict(os.environ, {"EQUASAR_WINDIVERT_DIR": "", "EQUASAR_WORK_DIR": str(wd_work)}, clear=False):
                self.assertEqual(wd.find_windivert_dir(), wd_work / "windivert")

        dns_q = b"\x12\x34\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00\x06quasar\x06yandex\x03net\x00\x00\x01\x00\x01"
        pkt = wd.build_ipv4_udp_packet("192.168.137.42", "77.88.8.8", 54321, 53, dns_q, ip_id=7)
        parsed = wd.parse_ipv4_udp_dns(pkt)
        self.assertEqual(parsed, ("192.168.137.42", "77.88.8.8", 54321, 53, dns_q))

        non_dns = wd.build_ipv4_udp_packet("192.168.137.42", "77.88.8.8", 54321, 123, b"ntp")
        self.assertIsNone(wd.parse_ipv4_udp_dns(non_dns))

    def test_windivert_interceptor_network_and_forward_layers(self):
        import ctypes
        import threading
        import time
        from unittest import mock
        from provisioner.equasar import windivert_dns as wd

        dns_q = b"\xab\xcd\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00\x06quasar\x06yandex\x03net\x00\x00\x01\x00\x01"
        pkt_net = wd.build_ipv4_udp_packet("192.168.137.10", "192.168.137.1", 51000, 53, dns_q)
        pkt_fwd = wd.build_ipv4_udp_packet("192.168.137.11", "77.88.8.8", 52000, 53, dns_q)

        events = {"sent": [], "shutdown": [], "closed": [], "checksums": 0, "filters": []}
        queues = {1001: [pkt_net], 1002: [pkt_fwd]}
        done_event = threading.Event()
        sent_lock = threading.Lock()

        class FakeDll:
            def WinDivertOpen(self, filt, layer, priority, flags):
                events["filters"].append((layer, filt.decode("ascii")))
                return 1001 if layer == wd.WINDIVERT_LAYER_NETWORK else 1002

            def WinDivertRecv(self, handle, buf, buf_len, recv_len_ptr, addr_ptr):
                q = queues.get(handle)
                if q:
                    raw = q.pop(0)
                    ctypes.memmove(buf, raw, len(raw))
                    recv_len_ptr._obj.value = len(raw)
                    # Simulate real Windows: NETWORK arrives on hotspot IfIdx=20,
                    # NETWORK_FORWARD arrives with uplink IfIdx=10!
                    addr_ptr._obj.Data.Network.IfIdx = 20 if handle == 1001 else 10
                    addr_ptr._obj.Data.Network.SubIfIdx = 0
                    return 1
                time.sleep(0.05)
                return 0

            def WinDivertHelperCalcChecksums(self, buf, length, addr_ptr, flags):
                events["checksums"] += 1
                return 1

            def WinDivertSend(self, handle, buf, length, send_len_ptr, addr_ptr):
                raw = ctypes.string_at(buf, length)
                send_len_ptr._obj.value = length
                with sent_lock:
                    events["sent"].append(
                        (
                            handle,
                            addr_ptr._obj.Layer,
                            addr_ptr._obj.Outbound,
                            addr_ptr._obj.Impostor,
                            int(addr_ptr._obj.Data.Network.IfIdx),
                            raw,
                        )
                    )
                    if len(events["sent"]) >= 2:
                        done_event.set()
                return 1

            def WinDivertShutdown(self, handle, how):
                events["shutdown"].append((handle, how))
                return 1

            def WinDivertClose(self, handle):
                events["closed"].append(handle)
                return 1

        learned = []
        handled = []
        logs = []

        def fake_dns(q, cip, dip):
            handled.append((cip, dip))
            return b"\xab\xcd\x81\x80\x00\x01\x00\x01\x00\x00\x00\x00reply"

        interceptor = wd.WinDivertHotspotDnsInterceptor(
            dns_handler=fake_dns,
            log_fn=logs.append,
            on_ip_learned_fn=learned.append,
        )
        with (
            mock.patch.object(wd, "_is_windows", return_value=True),
            mock.patch.object(wd, "load_windivert", return_value=FakeDll()),
            mock.patch.object(wd, "find_ipv4_interface_index", return_value=20),
            mock.patch.object(wd, "_resolve_real_quasar_ipv4s", return_value=["213.180.193.230"]),
            mock.patch.object(wd, "_ensure_hotspot_firewall_rule", return_value=True) as m_fw_add,
            mock.patch.object(wd, "_remove_hotspot_firewall_rule") as m_fw_del,
        ):
            self.assertTrue(interceptor.start())
            self.assertTrue(done_event.wait(timeout=3.0))
            interceptor.stop()

        m_fw_add.assert_called_once()
        m_fw_del.assert_called_once()
        self.assertEqual(sorted(learned), ["192.168.137.10", "192.168.137.11"])
        self.assertEqual(sorted(handled), [("192.168.137.10", "192.168.137.1"), ("192.168.137.11", "77.88.8.8")])
        self.assertEqual(len(events["sent"]), 2)
        sent_by_handle = {h: (layer, outbound, impostor, if_idx, raw) for h, layer, outbound, impostor, if_idx, raw in events["sent"]}
        self.assertEqual(sent_by_handle[1001][:4], (0, 1, 0, 20))
        # Spoofed NETWORK_FORWARD DNS reply MUST go out hotspot IfIdx=20, NOT uplink IfIdx=10!
        self.assertEqual(sent_by_handle[1002][:4], (1, 1, 1, 20))
        self.assertEqual(sorted(events["closed"]), [1001, 1002])
        self.assertEqual(len(events["shutdown"]), 2)
        self.assertGreaterEqual(events["checksums"], 2)
        self.assertTrue(any("[windivert-dns] активен для" in ln for ln in logs))
        self.assertTrue(any("fwd-reply 77.88.8.8:53 -> 192.168.137.11:52000 (rx_if=10 -> tx_if=20, ok=True)" in ln for ln in logs))

    def test_windivert_forward_filter_guards_and_tcp_rst(self):
        import ctypes
        import struct
        import threading
        import time
        from unittest import mock
        from provisioner.equasar import windivert_dns as wd

        flt = wd.build_hotspot_fwd_filter(["213.180.193.230", "192.168.1.5"])
        self.assertIn("udp.DstPort == 53", flt)
        self.assertIn("tcp.DstPort == 53", flt)
        self.assertIn("tcp.DstPort == 853", flt)
        self.assertIn("77.88.8.2", flt)
        self.assertIn("213.180.193.230", flt)
        self.assertNotIn("192.168.1.5", flt)

        def make_syn(src_ip: str, dst_ip: str, sp: int, dp: int, seq: int = 100) -> bytes:
            import socket
            sip_b = socket.inet_aton(src_ip)
            dip_b = socket.inet_aton(dst_ip)
            ip_hdr = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 40, 1, 0, 64, 6, 0, sip_b, dip_b)
            tcp_hdr = struct.pack("!HHIIBBHHH", sp, dp, seq, 0, 0x50, 0x02, 64240, 0, 0)
            return ip_hdr + tcp_hdr

        pkt_fwd_dns = wd.build_ipv4_udp_packet(
            "192.168.137.11",
            "77.88.8.8",
            52000,
            53,
            b"\xab\xcd\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00\x06quasar\x06yandex\x03net\x00\x00\x01\x00\x01",
        )
        pkt_syn_quasar = make_syn("192.168.137.11", "213.180.193.230", 54000, 443, seq=42)
        queues = {1001: [], 1002: [pkt_fwd_dns, pkt_syn_quasar]}
        sent = []
        done = threading.Event()
        lock = threading.Lock()

        class FakeDll:
            def WinDivertOpen(self, filt, layer, priority, flags):
                return 1001 if layer == wd.WINDIVERT_LAYER_NETWORK else 1002

            def WinDivertRecv(self, handle, buf, buf_len, recv_len_ptr, addr_ptr):
                q = queues.get(handle)
                if q:
                    raw = q.pop(0)
                    ctypes.memmove(buf, raw, len(raw))
                    recv_len_ptr._obj.value = len(raw)
                    # Simulate uplink IfIdx=10 on NETWORK_FORWARD with NO NETWORK packet seen first!
                    addr_ptr._obj.Data.Network.IfIdx = 10
                    addr_ptr._obj.Data.Network.SubIfIdx = 0
                    return 1
                time.sleep(0.05)
                return 0

            def WinDivertHelperCalcChecksums(self, buf, length, addr_ptr, flags):
                return 1

            def WinDivertSend(self, handle, buf, length, send_len_ptr, addr_ptr):
                raw = ctypes.string_at(buf, length)
                send_len_ptr._obj.value = length
                with lock:
                    sent.append((handle, int(addr_ptr._obj.Data.Network.IfIdx), raw))
                    if len(sent) >= 2:
                        done.set()
                return 1

            def WinDivertShutdown(self, handle, how):
                return 1

            def WinDivertClose(self, handle):
                return 1

        logs = []
        interceptor = wd.WinDivertHotspotDnsInterceptor(
            dns_handler=lambda q, cip, dip: b"\xab\xcd\x81\x80\x00\x01\x00\x01\x00\x00\x00\x00reply",
            log_fn=logs.append,
        )
        with (
            mock.patch.object(wd, "_is_windows", return_value=True),
            mock.patch.object(wd, "load_windivert", return_value=FakeDll()),
            mock.patch.object(wd, "find_ipv4_interface_index", return_value=20),
            mock.patch.object(wd, "_resolve_real_quasar_ipv4s", return_value=["213.180.193.230"]),
            mock.patch.object(wd, "_ensure_hotspot_firewall_rule", return_value=True),
            mock.patch.object(wd, "_remove_hotspot_firewall_rule"),
        ):
            self.assertTrue(interceptor.start())
            self.assertTrue(done.wait(timeout=3.0))
            interceptor.stop()

        self.assertEqual(len(sent), 2)
        for _h, tx_if, _raw in sent:
            self.assertEqual(tx_if, 20)
        tcp_replies = [wd.parse_ipv4_tcp(raw) for _h, _if, raw in sent]
        tcp_replies = [p for p in tcp_replies if p is not None]
        self.assertEqual(len(tcp_replies), 1)
        src_ip, dst_ip, sp, dp, seq, ack, flags, _plen = tcp_replies[0]
        self.assertEqual((src_ip, dst_ip, sp, dp, seq, ack, flags), ("213.180.193.230", "192.168.137.11", 443, 54000, 0, 43, 0x14))
        self.assertTrue(any("blocked direct hotspot TCP 192.168.137.11:54000 -> 213.180.193.230:443" in ln for ln in logs))

    def test_targeted_dhcp_hotspot_does_not_overwrite_target_ip_or_offer(self):
        from provisioner.equasar import targeted_dhcp as td

        logs = []
        srv = td.TargetedDhcpServer(
            target_ip="192.168.0.115",
            local_ip="192.168.0.133",
            gateway_ip="192.168.0.1",
            target_mac="3c:0b:4f:dd:51:f2",
            log_fn=logs.append,
        )
        sent_offers = []
        srv._send_reply = lambda payload, req: (sent_offers.append(payload) or (["255.255.255.255"], []))

        def make_dhcp(msg_type: int, req_ip: str = "", server_id: str = "") -> bytes:
            import socket
            import struct
            hdr = bytearray(236)
            hdr[0] = 1
            hdr[1] = 1
            hdr[2] = 6
            hdr[4:8] = struct.pack("!I", 0x12345678)
            hdr[28:34] = td.parse_mac("3c:0b:4f:dd:51:f2")
            opts = bytearray(td._MAGIC_COOKIE)
            opts.extend(bytes([53, 1, msg_type]))
            if req_ip:
                opts.extend(bytes([50, 4]) + socket.inet_aton(req_ip))
            if server_id:
                opts.extend(bytes([54, 4]) + socket.inet_aton(server_id))
            opts.append(255)
            return bytes(hdr + opts)

        srv._handle_packet(make_dhcp(td.DHCP_REQUEST, req_ip="192.168.137.135", server_id="192.168.137.1"), ("0.0.0.0", 68))
        self.assertEqual(srv.target_ip, "192.168.0.115")
        self.assertTrue(any("перехват идёт через WinDivert" in ln for ln in logs))

        srv._handle_packet(make_dhcp(td.DHCP_DISCOVER), ("0.0.0.0", 68))
        self.assertEqual(sent_offers, [])

    def test_stand_status_windivert_and_hotspot_gateway_excluded(self):
        import tempfile
        from unittest import mock

        with tempfile.TemporaryDirectory() as td:
            work = Path(td)
            log_dir = work / "log"
            log_dir.mkdir(parents=True)
            (log_dir / "stand.log").write_text(
                "[windivert-dns] активен для хот-спота 192.168.137.0/24 (NETWORK + NETWORK_FORWARD)\n"
                "[192.168.137.1] GET /check_updates\n"
                "[192.168.137.42] GET /check_updates\n",
                encoding="utf-8",
            )
            (log_dir / "dns.log").write_text("", encoding="utf-8")
            (log_dir / "local.log").write_text("", encoding="utf-8")

            ctrl = ZPROV.RootStandController()
            ctrl._work_dir = work
            ctrl._running = True
            ctrl._stand_log_offset = 0
            ctrl._dns_log_offset = 0
            ctrl._local_log_offset = 0
            ctrl._local_ip_override = "192.0.2.10"
            with mock.patch.object(ZPROV, "detect_windows_network_capabilities", return_value={
                "is_windows": True,
                "windivert_bundled": True,
                "npcap_installed": False,
                "wifi_available": True,
                "hotspot_supported": True,
            }):
                st = ctrl.status()
            self.assertTrue(st["windivert_active"])
            self.assertTrue(st["windivert_bundled"])
            ips = ctrl._extract_client_ips()
            self.assertIn("192.168.137.42", ips)
            self.assertNotIn("192.168.137.1", ips)

        fake_stop = mock.MagicMock(stdout="STOPPED\n", stderr="", returncode=0)
        with (
            mock.patch.object(ZPROV.os, "name", "nt"),
            mock.patch.object(ZPROV.subprocess, "run", return_value=fake_stop) as m_run,
        ):
            res = ZPROV.stop_windows_hotspot()
        self.assertTrue(res["ok"])
        self.assertTrue(res["stopped"])
        m_run.assert_called_once()

    def test_l2_dns_read_loop_exit_restores_arp(self):
        from unittest import mock
        from provisioner.equasar import targeted_l2_dns as tl2

        logs = []
        interceptor = tl2.TargetedL2DnsInterceptor(
            target_ip="192.0.2.50",
            local_ip="192.0.2.10",
            gateway_ip="192.0.2.1",
            dns_handler=lambda q, cip, dip: None,
            target_mac="3c:0b:4f:00:00:01",
            log_fn=logs.append,
        )
        interceptor._backend = "windows"
        with (
            mock.patch.object(interceptor, "_read_loop_windows", return_value=None),
            mock.patch.object(interceptor, "_send_restore_arp") as m_restore,
        ):
            interceptor._read_loop()
        self.assertTrue(interceptor._stop_event.is_set())
        m_restore.assert_called_once()
        self.assertTrue(any("exited unexpectedly" in ln for ln in logs))

    def test_ethernet_only_windows_enables_win_l2_arp_flag_wifi_keeps_it_off(self):
        from unittest import mock

        ctrl = ZPROV.RootStandController()
        self.assertIn("--win-l2-arp", ctrl._equasar_cmd("activate", win_l2_arp=True))
        self.assertNotIn("--win-l2-arp", ctrl._equasar_cmd("activate", win_l2_arp=False))

        for has_wifi, expected_flag in ((False, True), (True, False)):
            captured_cmds = []
            with (
                tempfile.TemporaryDirectory() as td,
                mock.patch.object(ZPROV, "_is_windows_platform", return_value=True),
                mock.patch.object(ZPROV, "detect_windows_network_capabilities", return_value={
                    "is_windows": True,
                    "windivert_bundled": True,
                    "npcap_installed": True,
                    "wifi_available": has_wifi,
                    "hotspot_supported": has_wifi,
                }),
                mock.patch.object(ZPROV, "ensure_equasar_certs"),
                mock.patch.object(ZPROV.ZC, "get_data_dir", return_value=Path(td)),
                mock.patch.object(ZPROV.ZC, "detect_lan_ip", return_value="192.0.2.10"),
                mock.patch.object(ZPROV.ZC, "detect_gateway_ip", return_value="192.0.2.1"),
                mock.patch.object(ctrl, "_check_ports", return_value=[]),
                mock.patch.object(ctrl, "_run_elevated", side_effect=lambda cmd: captured_cmds.append(cmd)),
                mock.patch.object(ctrl, "_poll_adb", return_value=None),
            ):
                ctrl_run = ZPROV.RootStandController()
                with (
                    mock.patch.object(ctrl_run, "_check_ports", return_value=[]),
                    mock.patch.object(ctrl_run, "_run_elevated", side_effect=lambda cmd: captured_cmds.append(cmd)),
                    mock.patch.object(ctrl_run, "_poll_adb", return_value=None),
                ):
                    res = ctrl_run.start(mode="activate", ip="192.0.2.50", dhcp_auto=True, target_mac="3c:0b:4f:00:00:01")
                    self.assertTrue(res["ok"])
            self.assertEqual(len(captured_cmds), 1)
            self.assertEqual("--win-l2-arp" in captured_cmds[0], expected_flag)

    def test_l2_dns_windows_pads_short_arp_frame_to_60_bytes(self):
        import ctypes
        from provisioner.equasar import targeted_l2_dns as tl2

        sent = []

        class FakeWpcap:
            def pcap_sendpacket(self, handle, frame, length):
                sent.append((frame, length))
                return 0

        interceptor = tl2.TargetedL2DnsInterceptor(
            target_ip="192.0.2.50",
            local_ip="192.0.2.10",
            gateway_ip="192.0.2.1",
            dns_handler=lambda q, cip, dip: None,
            target_mac="3c:0b:4f:00:00:01",
        )
        interceptor._backend = "windows"
        interceptor._wpcap = FakeWpcap()
        interceptor._pcap_handle = ctypes.c_void_p(1234)
        short_arp = tl2.build_arp_reply(
            dst_mac=b"\x3c\x0b\x4f\x00\x00\x01",
            src_mac=b"\x02\x11\x22\x33\x44\x55",
            sender_mac=b"\x02\x11\x22\x33\x44\x55",
            sender_ip="192.0.2.1",
            target_mac=b"\x3c\x0b\x4f\x00\x00\x01",
            target_ip="192.0.2.50",
        )
        self.assertEqual(len(short_arp), 42)
        self.assertTrue(interceptor._write_frame(short_arp))
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][1], 60)
        self.assertEqual(len(sent[0][0]), 60)
        self.assertEqual(sent[0][0][:42], short_arp)
        self.assertEqual(sent[0][0][42:], b"\x00" * 18)

    def test_dhcp_notifies_l2_immediately_on_router_faster_new_ip(self):
        import socket
        import struct
        from unittest import mock
        from provisioner.equasar import targeted_dhcp as td
        from provisioner.equasar import targeted_l2_dns as tl2

        learned = []
        srv = td.TargetedDhcpServer(
            target_ip="192.0.2.50",
            local_ip="192.0.2.10",
            gateway_ip="192.0.2.1",
            target_mac="3c:0b:4f:00:00:01",
            on_ip_learned_fn=learned.append,
            log_fn=lambda _m: None,
        )
        # Build DHCPREQUEST where router (192.0.2.1) won with new IP 192.0.2.51
        pkt_hdr = bytearray(236)
        struct.pack_into("!BBBBIHH", pkt_hdr, 0, 1, 1, 6, 0, 0x12345678, 0, 0x8000)
        pkt_hdr[28:34] = b"\x3c\x0b\x4f\x00\x00\x01"
        opts = (
            b"\x63\x82\x53\x63"
            + bytes([53, 1, td.DHCP_REQUEST])
            + bytes([50, 4]) + socket.inet_aton("192.0.2.51")
            + bytes([54, 4]) + socket.inet_aton("192.0.2.1")
            + b"\xff"
        )
        raw_req = bytes(pkt_hdr) + opts
        srv._handle_packet(raw_req, ("0.0.0.0", 68))
        self.assertEqual(learned, ["192.0.2.51"])
        self.assertEqual(srv.target_ip, "192.0.2.51")

        # Verify L2 set_target_ip immediately spoofs both old and new IPs and restores both
        frames = []
        l2 = tl2.TargetedL2DnsInterceptor(
            target_ip="192.0.2.50",
            local_ip="192.0.2.10",
            gateway_ip="192.0.2.1",
            dns_handler=lambda q, cip, dip: None,
            target_mac="3c:0b:4f:00:00:01",
            log_fn=lambda _m: None,
        )
        l2._pc_mac = b"\x02\x11\x22\x33\x44\x55"
        l2._gateway_mac = b"\x02\xaa\xbb\xcc\xdd\xee"
        l2._gateway_ip_bytes = socket.inet_aton("192.0.2.1")
        l2._pc_ip_bytes = socket.inet_aton("192.0.2.10")
        l2._started = True
        l2._recent_target_ips = ["192.0.2.50"]
        with mock.patch.object(l2, "_write_frame", side_effect=lambda f: (frames.append(f), True)[1]):
            self.assertTrue(l2.set_target_ip("192.0.2.51"))
            spoof_targets = {socket.inet_ntoa(f[38:42]) for f in frames}
            self.assertEqual(spoof_targets, {"192.0.2.50", "192.0.2.51"})
            frames.clear()
            l2._send_restore_arp()
            restore_targets = {socket.inet_ntoa(f[38:42]) for f in frames}
            self.assertEqual(restore_targets, {"192.0.2.50", "192.0.2.51"})

    def test_l2_dns_learns_ip_from_rfc5227_arp_probe(self):
        import socket
        import struct
        from unittest import mock
        from provisioner.equasar import targeted_l2_dns as tl2

        l2 = tl2.TargetedL2DnsInterceptor(
            target_ip="192.0.2.50",
            local_ip="192.0.2.10",
            gateway_ip="192.0.2.1",
            dns_handler=lambda q, cip, dip: None,
            target_mac="3c:0b:4f:00:00:01",
            log_fn=lambda _m: None,
        )
        l2._pc_mac = b"\x02\x11\x22\x33\x44\x55"
        l2._gateway_mac = b"\x02\xaa\xbb\xcc\xdd\xee"
        l2._gateway_ip_bytes = socket.inet_aton("192.0.2.1")
        l2._pc_ip_bytes = socket.inet_aton("192.0.2.10")

        # Broadcast RFC 5227 ARP Probe from speaker: spa=0.0.0.0, tpa=192.0.2.52
        eth = b"\xff\xff\xff\xff\xff\xff" + b"\x3c\x0b\x4f\x00\x00\x01" + struct.pack("!H", tl2.ETHERTYPE_ARP)
        arp = struct.pack("!HHBBH", 1, tl2.ETHERTYPE_IPV4, 6, 4, 1)
        arp += b"\x3c\x0b\x4f\x00\x00\x01" + b"\x00\x00\x00\x00" + (b"\x00" * 6) + socket.inet_aton("192.0.2.52")
        probe_frame = eth + arp

        frames = []
        with mock.patch.object(l2, "_write_frame", side_effect=lambda f: (frames.append(f), True)[1]):
            l2._handle_frame(probe_frame)
        self.assertEqual(l2.target_ip, "192.0.2.52")
        self.assertIn("192.0.2.52", l2._recent_target_ips)
        self.assertTrue(any(socket.inet_ntoa(f[38:42]) == "192.0.2.52" for f in frames))

    def test_l2_dns_windows_accepts_gateway_mac_rewritten_speaker_ipv4(self):
        import socket
        import struct
        from unittest import mock
        from provisioner.equasar import targeted_l2_dns as tl2

        dns_queries = []

        def fake_dns(q, cip, dip):
            dns_queries.append((q, cip, dip))
            return b"\x12\x34\x81\x80\x00\x01\x00\x00\x00\x00\x00\x00"

        speaker_mac = b"\x3c\x0b\x4f\x00\x00\x01"
        pc_mac = b"\x02\x11\x22\x33\x44\x55"
        gw_mac = b"\x02\xaa\xbb\xcc\xdd\xee"

        l2 = tl2.TargetedL2DnsInterceptor(
            target_ip="192.0.2.50",
            local_ip="192.0.2.10",
            gateway_ip="192.0.2.1",
            dns_handler=fake_dns,
            target_mac="3c:0b:4f:00:00:01",
            log_fn=lambda _m: None,
        )
        l2._backend = "windows"
        l2._pc_mac = pc_mac
        l2._gateway_mac = gw_mac
        l2._pc_ip_bytes = socket.inet_aton("192.0.2.10")
        l2._gateway_ip_bytes = socket.inet_aton("192.0.2.1")

        def build_udp_frame(eth_src, eth_dst, src_ip, dst_ip, src_port, dst_port, payload):
            udp = struct.pack("!HHHH", src_port, dst_port, 8 + len(payload), 0) + payload
            ip = struct.pack(
                "!BBHHHBBH4s4s",
                0x45, 0, 20 + len(udp), 1, 0, 64, 17, 0,
                socket.inet_aton(src_ip), socket.inet_aton(dst_ip),
            )
            return eth_dst + eth_src + struct.pack("!H", tl2.ETHERTYPE_IPV4) + ip + udp

        sent = []
        with mock.patch.object(l2, "_write_frame", side_effect=lambda f: (sent.append(f), True)[1]):
            # Gateway-rewritten speaker DNS frame MUST be accepted; reply dst_mac MUST be speaker_mac
            f_speaker = build_udp_frame(gw_mac, pc_mac, "192.0.2.50", "192.0.2.1", 55000, 53, b"\x12\x34dns")
            l2._handle_frame(f_speaker)
            self.assertEqual(len(dns_queries), 1)
            self.assertEqual(dns_queries[0][1:], ("192.0.2.50", "192.0.2.1"))
            self.assertEqual(len(sent), 1)
            self.assertEqual(sent[0][0:6], speaker_mac)
            self.assertEqual(sent[0][6:12], pc_mac)

            # Gateway-rewritten frame from ANOTHER LAN host MUST be ignored
            f_other = build_udp_frame(gw_mac, pc_mac, "192.0.2.99", "192.0.2.1", 55001, 53, b"\x56\x78dns")
            l2._handle_frame(f_other)
            self.assertEqual(len(dns_queries), 1)
            self.assertEqual(len(sent), 1)
            self.assertEqual(l2.target_ip, "192.0.2.50")

    def test_l2_dns_windows_nat_rewrites_tcp_udp_icmp_roundtrip(self):
        import socket
        import struct
        from provisioner.equasar import targeted_l2_dns as tl2

        speaker_ip = socket.inet_aton("192.0.2.50")
        pc_ip = socket.inet_aton("192.0.2.10")
        remote_ip = socket.inet_aton("198.51.100.20")
        speaker_mac = b"\x3c\x0b\x4f\x00\x00\x01"
        pc_mac = b"\x02\x11\x22\x33\x44\x55"
        gw_mac = b"\x02\xaa\xbb\xcc\xdd\xee"

        sent = []
        nat = tl2._WindowsSpeakerNat(
            pc_ip_bytes=pc_ip,
            pc_mac=pc_mac,
            gw_mac=gw_mac,
            get_target_mac_fn=lambda: speaker_mac,
            write_frame_fn=lambda f: (sent.append(f), True)[1],
            log_fn=lambda _m: None,
        )

        # TCP outbound -> inbound roundtrip
        tcp_hdr = struct.pack("!HHIIBBHHH", 51234, 443, 100, 0, 0x50, 0x02, 65535, 0, 0)
        ip_tcp = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + len(tcp_hdr), 1, 0, 64, 6, 0, speaker_ip, remote_ip) + tcp_hdr
        out_tcp = nat._translate_outbound(ip_tcp, now=10.0)
        self.assertIsNotNone(out_tcp)
        self.assertEqual(out_tcp[12:16], pc_ip)
        self.assertEqual(out_tcp[16:20], remote_ip)
        self.assertEqual(tl2._inet_checksum(out_tcp[:20]), 0)
        mapped_tcp_port, out_dst_port = struct.unpack_from("!HH", out_tcp, 20)
        self.assertTrue(40000 <= mapped_tcp_port <= 47999)
        self.assertEqual(out_dst_port, 443)
        pseudo_out = out_tcp[12:16] + out_tcp[16:20] + struct.pack("!BBH", 0, 6, len(out_tcp) - 20)
        self.assertEqual(tl2._inet_checksum(pseudo_out + out_tcp[20:]), 0)

        # Inbound reply for mapped port
        tcp_rep = struct.pack("!HHIIBBHHH", 443, mapped_tcp_port, 200, 101, 0x50, 0x12, 65535, 0, 0)
        ip_tcp_rep = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + len(tcp_rep), 2, 0, 55, 6, 0, remote_ip, pc_ip) + tcp_rep
        in_tcp = nat._translate_inbound(ip_tcp_rep, now=11.0)
        self.assertIsNotNone(in_tcp)
        self.assertEqual(in_tcp[16:20], speaker_ip)
        self.assertEqual(struct.unpack_from("!HH", in_tcp, 20), (443, 51234))
        self.assertEqual(tl2._inet_checksum(in_tcp[:20]), 0)
        pseudo_in = in_tcp[12:16] + in_tcp[16:20] + struct.pack("!BBH", 0, 6, len(in_tcp) - 20)
        self.assertEqual(tl2._inet_checksum(pseudo_in + in_tcp[20:]), 0)

        # Non-NATed inbound packet MUST return None (passed through untouched)
        tcp_other = struct.pack("!HHIIBBHHH", 443, 47998, 1, 1, 0x50, 0x10, 65535, 0, 0)
        ip_tcp_other = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + len(tcp_other), 3, 0, 55, 6, 0, remote_ip, pc_ip) + tcp_other
        self.assertIsNone(nat._translate_inbound(ip_tcp_other, now=11.0))

        # UDP outbound -> inbound roundtrip (NTP 123)
        udp_payload = b"\x1b" + b"\x00" * 47
        udp_hdr = struct.pack("!HHHH", 40123, 123, 8 + len(udp_payload), 0) + udp_payload
        ip_udp = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + len(udp_hdr), 4, 0, 64, 17, 0, speaker_ip, remote_ip) + udp_hdr
        out_udp = nat._translate_outbound(ip_udp, now=12.0)
        self.assertIsNotNone(out_udp)
        mapped_udp_port = struct.unpack_from("!H", out_udp, 20)[0]
        self.assertTrue(40000 <= mapped_udp_port <= 47999)
        pseudo_u_out = out_udp[12:16] + out_udp[16:20] + struct.pack("!BBH", 0, 17, len(out_udp) - 20)
        self.assertEqual(tl2._inet_checksum(pseudo_u_out + out_udp[20:]), 0)

        udp_rep = struct.pack("!HHHH", 123, mapped_udp_port, 8 + len(udp_payload), 0) + udp_payload
        ip_udp_rep = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + len(udp_rep), 5, 0, 55, 17, 0, remote_ip, pc_ip) + udp_rep
        in_udp = nat._translate_inbound(ip_udp_rep, now=12.5)
        self.assertIsNotNone(in_udp)
        self.assertEqual(in_udp[16:20], speaker_ip)
        self.assertEqual(struct.unpack_from("!HH", in_udp, 20), (123, 40123))
        pseudo_u_in = in_udp[12:16] + in_udp[16:20] + struct.pack("!BBH", 0, 17, len(in_udp) - 20)
        self.assertEqual(tl2._inet_checksum(pseudo_u_in + in_udp[20:]), 0)

        # ICMP echo request -> echo reply roundtrip
        ic_req = struct.pack("!BBHHH", 8, 0, 0, 0x1234, 1) + b"ping"
        ip_ic = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + len(ic_req), 6, 0, 64, 1, 0, speaker_ip, remote_ip) + ic_req
        out_ic = nat._translate_outbound(ip_ic, now=13.0)
        self.assertIsNotNone(out_ic)
        mapped_ic_id = struct.unpack_from("!H", out_ic, 24)[0]
        self.assertTrue(0xA000 <= mapped_ic_id <= 0xAFFF)
        self.assertEqual(tl2._inet_checksum(out_ic[20:]), 0)

        ic_rep = struct.pack("!BBHHH", 0, 0, 0, mapped_ic_id, 1) + b"ping"
        ip_ic_rep = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + len(ic_rep), 7, 0, 55, 1, 0, remote_ip, pc_ip) + ic_rep
        in_ic = nat._translate_inbound(ip_ic_rep, now=13.5)
        self.assertIsNotNone(in_ic)
        self.assertEqual(in_ic[16:20], speaker_ip)
        self.assertEqual(struct.unpack_from("!H", in_ic, 24)[0], 0x1234)
        self.assertEqual(tl2._inet_checksum(in_ic[20:]), 0)
        self.assertEqual(tl2._inet_checksum(in_ic[:20]), 0)

    def test_l2_dns_spoof_sends_arp_request_and_blocks_real_quasar_tcp(self):
        import socket
        import struct
        from unittest import mock
        from provisioner.equasar import targeted_l2_dns as tl2

        speaker_mac = b"\x3c\x0b\x4f\x00\x00\x01"
        pc_mac = b"\x02\x11\x22\x33\x44\x55"
        gw_mac = b"\x02\xaa\xbb\xcc\xdd\xee"
        speaker_ip = "192.0.2.50"
        pc_ip = "192.0.2.10"
        gw_ip = "192.0.2.1"
        real_quasar_ip = "198.51.100.230"
        cdn_ip = "198.51.100.55"

        l2 = tl2.TargetedL2DnsInterceptor(
            target_ip=speaker_ip,
            local_ip=pc_ip,
            gateway_ip=gw_ip,
            dns_handler=lambda q, cip, dip: None,
            target_mac="3c:0b:4f:00:00:01",
            log_fn=lambda _m: None,
        )
        l2._backend = "windows"
        l2._pc_mac = pc_mac
        l2._gateway_mac = gw_mac
        l2._pc_ip_bytes = socket.inet_aton(pc_ip)
        l2._gateway_ip_bytes = socket.inet_aton(gw_ip)
        l2._blocked_quasar_ip_bytes = {socket.inet_aton(real_quasar_ip)}

        # 1. Spoof emits BOTH ARP Request (oper=1) and ARP Reply (oper=2)
        sent = []
        with mock.patch.object(l2, "_write_frame", side_effect=lambda f: (sent.append(f), True)[1]):
            self.assertTrue(l2._send_spoof_arp())
        self.assertEqual(len(sent), 2)
        ops = {struct.unpack_from("!H", f, 20)[0] for f in sent}
        self.assertEqual(ops, {1, 2})
        for f in sent:
            self.assertEqual(f[0:6], speaker_mac)
            self.assertEqual(f[6:12], pc_mac)
            self.assertEqual(f[22:28], pc_mac)
            self.assertEqual(socket.inet_ntoa(f[28:32]), gw_ip)
            self.assertEqual(socket.inet_ntoa(f[38:42]), speaker_ip)

        # 2. Restore ARP on Windows uses eth.src=pc_mac and arp.sha=gw_mac
        sent.clear()
        with mock.patch.object(l2, "_write_frame", side_effect=lambda f: (sent.append(f), True)[1]), mock.patch.object(
            tl2.time, "sleep"
        ):
            l2._send_restore_arp()
        self.assertEqual(len(sent), 3)
        for f in sent:
            self.assertEqual(f[0:6], speaker_mac)
            self.assertEqual(f[6:12], pc_mac)
            self.assertEqual(f[22:28], gw_mac)
            self.assertEqual(socket.inet_ntoa(f[28:32]), gw_ip)

        # 3. Direct TCP SYN to real quasar IP:443 is blocked with RST|ACK; CDN IP:443 is forwarded
        def build_tcp_syn(dst_ip_str, sport, dport, seq):
            tcp = struct.pack("!HHIIBBHHH", sport, dport, seq, 0, 0x50, 0x02, 65535, 0, 0)
            ip = struct.pack(
                "!BBHHHBBH4s4s",
                0x45, 0, 20 + len(tcp), 10, 0, 64, 6, 0,
                socket.inet_aton(speaker_ip), socket.inet_aton(dst_ip_str),
            )
            return pc_mac + speaker_mac + struct.pack("!H", tl2.ETHERTYPE_IPV4) + ip + tcp

        nat_forwarded = []
        fake_nat = mock.Mock()
        fake_nat.forward_outbound.side_effect = lambda p: (nat_forwarded.append(p), True)[1]
        l2._win_nat = fake_nat
        sent.clear()
        with mock.patch.object(l2, "_write_frame", side_effect=lambda f: (sent.append(f), True)[1]):
            l2._handle_frame(build_tcp_syn(real_quasar_ip, 50123, 443, 12345))
            l2._handle_frame(build_tcp_syn(cdn_ip, 50124, 443, 67890))

        self.assertEqual(len(sent), 1)
        rst = sent[0]
        self.assertEqual(rst[0:6], speaker_mac)
        self.assertEqual(rst[6:12], pc_mac)
        self.assertEqual(tl2._inet_checksum(rst[14:34]), 0)
        rst_sp, rst_dp, rst_seq, rst_ack, _off, rst_fl = struct.unpack_from("!HHIIBB", rst, 34)
        self.assertEqual((rst_sp, rst_dp, rst_seq, rst_ack, rst_fl), (443, 50123, 0, 12346, 0x14))
        pseudo_rst = rst[26:30] + rst[30:34] + struct.pack("!BBH", 0, 6, 20)
        self.assertEqual(tl2._inet_checksum(pseudo_rst + rst[34:54]), 0)

        self.assertEqual(len(nat_forwarded), 1)
        self.assertEqual(socket.inet_ntoa(nat_forwarded[0][16:20]), cdn_ip)

    def test_windows_ipconfig_gateway_ignores_vpn_and_matches_lan_subnet(self):
        import zhora_config as ZC

        ipconfig_ru = (
            "Настройка протокола IP для Windows\n"
            "\n"
            "Адаптер Ethernet Outline:\n"
            "   IPv4-адрес. . . . . . . . . . . . : 10.255.0.2\n"
            "   Маска подсети . . . . . . . . . . : 255.255.255.252\n"
            "   Основной шлюз. . . . . . . . . : 10.255.0.1\n"
            "\n"
            "Адаптер Ethernet VirtualBox:\n"
            "   IPv4-адрес. . . . . . . . . . . . : 192.168.56.1\n"
            "   Маска подсети . . . . . . . . . . : 255.255.255.0\n"
            "   Основной шлюз. . . . . . . . . : 203.0.113.1\n"
            "\n"
            "Адаптер беспроводной локальной сети Беспроводная сеть:\n"
            "   IPv4-адрес. . . . . . . . . . . . : 192.168.0.8\n"
            "   Маска подсети . . . . . . . . . . : 255.255.255.0\n"
            "   Основной шлюз. . . . . . . . . : 192.168.0.1\n"
        )
        gw = ZC._parse_windows_ipconfig_gateway(ipconfig_ru, target_ip="192.168.0.3", local_ip="192.168.0.8")
        self.assertEqual(gw, "192.168.0.1")

        # Also reject public gateway on a physical-looking adapter
        ipconfig_bad = (
            "Windows IP Configuration\n"
            "\n"
            "Ethernet adapter Ethernet 2:\n"
            "   IPv4 Address. . . . . . . . . . . : 192.168.99.2\n"
            "   Subnet Mask . . . . . . . . . . . : 255.255.255.0\n"
            "   Default Gateway . . . . . . . . . : 203.0.113.254\n"
            "\n"
            "Ethernet adapter Ethernet:\n"
            "   IPv4 Address. . . . . . . . . . . : 192.168.0.2\n"
            "   Subnet Mask . . . . . . . . . . . : 255.255.255.0\n"
            "   Default Gateway . . . . . . . . . : 192.168.0.1\n"
        )
        self.assertEqual(
            ZC._parse_windows_ipconfig_gateway(ipconfig_bad, target_ip="192.168.0.3", local_ip="192.168.0.2"),
            "192.168.0.1",
        )

    def test_l2_dns_windows_nat_segments_rsc_tcp_and_clamps_syn_mss(self):
        import socket
        import struct
        from provisioner.equasar import targeted_l2_dns as tl2

        # 1. MSS clamp: 1460 -> 1400 with valid TCP checksum
        syn_opts = struct.pack("!BBH", 2, 4, 1460) + b"\x01\x01\x04\x02"  # MSS=1460, NOP, NOP, SACK_OK
        tcp_syn = struct.pack("!HHIIBBHHH", 50000, 443, 1000, 0, ((20 + len(syn_opts)) // 4) << 4, 0x02, 65535, 0, 0) + syn_opts
        src_b = socket.inet_aton("192.168.0.2")
        dst_b = socket.inet_aton("93.184.216.34")
        ip_syn = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + len(tcp_syn), 1, 0, 64, 6, 0, src_b, dst_b) + tcp_syn
        clamped = tl2.clamp_ipv4_tcp_syn_mss(ip_syn, max_mss=1400)
        self.assertEqual(struct.unpack_from("!H", clamped, 42)[0], 1400)
        pseudo_syn = clamped[12:16] + clamped[16:20] + struct.pack("!BBH", 0, 6, len(clamped) - 20)
        self.assertEqual(tl2._inet_checksum(pseudo_syn + clamped[20:]), 0)

        # 2. RSC segmentation: 3000-byte payload -> <=1500-byte segments with advancing seq & FIN/PSH only on last
        payload = bytes(i % 251 for i in range(3000))
        tcp_big = struct.pack("!HHIIBBHHH", 443, 50000, 5000, 1001, 0x50, 0x19, 65535, 0, 0) + payload  # ACK|PSH|FIN
        ip_big = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 40 + len(payload), 77, 0, 64, 6, 0, dst_b, src_b) + tcp_big
        segs = tl2.segment_ipv4_tcp_for_mtu(ip_big, max_ip_len=1500)
        self.assertGreaterEqual(len(segs), 3)
        reassembled = b""
        expected_seq = 5000
        for idx, seg in enumerate(segs):
            self.assertLessEqual(len(seg), 1500)
            self.assertEqual(struct.unpack_from("!H", seg, 2)[0], len(seg))
            self.assertEqual(tl2._inet_checksum(seg[:20]), 0)
            pseudo = seg[12:16] + seg[16:20] + struct.pack("!BBH", 0, 6, len(seg) - 20)
            self.assertEqual(tl2._inet_checksum(pseudo + seg[20:]), 0)
            seg_seq = struct.unpack_from("!I", seg, 24)[0]
            seg_flags = seg[33]
            self.assertEqual(seg_seq, expected_seq)
            if idx < len(segs) - 1:
                self.assertEqual(seg_flags & (0x01 | 0x08), 0)  # no FIN/PSH before last
                self.assertTrue(seg_flags & 0x10)  # ACK preserved
            else:
                self.assertEqual(seg_flags & 0x19, 0x19)  # FIN|PSH|ACK on last
            chunk = seg[40:]
            reassembled += chunk
            expected_seq += len(chunk)
        self.assertEqual(reassembled, payload)

    def test_l2_dns_and_windivert_local_ntp_reply(self):
        import ctypes
        import socket
        import struct
        import threading
        import time
        from unittest import mock
        from provisioner.equasar import targeted_l2_dns as tl2
        from provisioner.equasar import windivert_dns as wd

        orig_ts = b"\xee\x01\x02\x03\x04\x05\x06\x07"
        ntp_req = bytes([0x23, 0, 6, 0xEC]) + b"\x00" * 36 + orig_ts  # LI=0, VN=4, Mode=3
        fixed_now = 1798477000.5
        reply = tl2.build_ntp_reply(ntp_req, now_unix=fixed_now)
        self.assertIsNotNone(reply)
        self.assertEqual(len(reply), 48)
        self.assertEqual(reply[0] & 0x07, 4)  # server mode
        self.assertEqual(reply[1], 2)  # stratum 2
        self.assertEqual(reply[12:16], b"LOCL")
        self.assertEqual(reply[24:32], orig_ts)
        tx_sec = struct.unpack_from("!I", reply, 40)[0] - 2208988800
        self.assertEqual(tx_sec, int(fixed_now))
        self.assertIsNone(tl2.build_ntp_reply(ntp_req, now_unix=100.0))  # refuse bogus 1970 clock
        self.assertIsNone(tl2.build_ntp_reply(b"\x24" + b"\x00" * 47, now_unix=fixed_now))  # ignore non-client

        # Verify WinDivert reply matches byte-for-byte
        self.assertEqual(wd.build_ntp_reply(ntp_req, now_unix=fixed_now), reply)

        # 1. TargetedL2DnsInterceptor answers UDP:123 locally
        pc_mac = bytes.fromhex("aabbccddeeff")
        speaker_mac = bytes.fromhex("3c0b4f908704")
        l2_logs = []
        l2 = tl2.TargetedL2DnsInterceptor(
            target_ip="192.168.0.3",
            local_ip="192.168.0.8",
            gateway_ip="192.168.0.1",
            dns_handler=lambda q, cip, dip: b"",
            target_mac="3c:0b:4f:90:87:04",
            log_fn=l2_logs.append,
        )
        l2._pc_mac = pc_mac
        l2._pc_ip_bytes = socket.inet_aton("192.168.0.8")
        l2._gateway_ip_bytes = socket.inet_aton("192.168.0.1")
        l2._gateway_mac = bytes.fromhex("74fece112233")
        raw_ntp_ip = wd.build_ipv4_udp_packet("192.168.0.3", "93.158.134.123", 40123, 123, ntp_req, ip_id=5)
        eth_ntp = pc_mac + speaker_mac + struct.pack("!H", tl2.ETHERTYPE_IPV4) + raw_ntp_ip
        sent_l2 = []
        with mock.patch.object(l2, "_write_frame", side_effect=lambda f: (sent_l2.append(f), True)[1]):
            l2._handle_frame(eth_ntp)
        self.assertEqual(len(sent_l2), 1)
        f = sent_l2[0]
        self.assertEqual(f[0:6], speaker_mac)
        self.assertEqual(socket.inet_ntoa(f[26:30]), "93.158.134.123")
        self.assertEqual(socket.inet_ntoa(f[30:34]), "192.168.0.3")
        sp, dp, ulen = struct.unpack_from("!HHH", f, 34)
        self.assertEqual((sp, dp, ulen), (123, 40123, 56))
        self.assertEqual(f[42 + 24 : 42 + 32], orig_ts)
        self.assertTrue(any("served local NTP time" in ln for ln in l2_logs))

        # 2. WinDivertHotspotDnsInterceptor answers UDP:123 locally on NETWORK_FORWARD
        flt = wd.build_hotspot_fwd_filter(["213.180.193.230"])
        self.assertIn("udp.DstPort == 123", flt)
        pkt_wd_ntp = wd.build_ipv4_udp_packet("192.168.137.11", "93.158.134.123", 41234, 123, ntp_req)
        queues = {2001: [], 2002: [pkt_wd_ntp]}
        sent_wd = []
        done = threading.Event()

        class FakeDll:
            def WinDivertOpen(self, filt, layer, priority, flags):
                return 2001 if layer == wd.WINDIVERT_LAYER_NETWORK else 2002

            def WinDivertRecv(self, handle, buf, buf_len, recv_len_ptr, addr_ptr):
                q = queues.get(handle)
                if q:
                    raw = q.pop(0)
                    ctypes.memmove(buf, raw, len(raw))
                    recv_len_ptr._obj.value = len(raw)
                    addr_ptr._obj.Data.Network.IfIdx = 10
                    return 1
                time.sleep(0.05)
                return 0

            def WinDivertHelperCalcChecksums(self, buf, length, addr_ptr, flags):
                return 1

            def WinDivertSend(self, handle, buf, length, send_len_ptr, addr_ptr):
                sent_wd.append((handle, int(addr_ptr._obj.Data.Network.IfIdx), ctypes.string_at(buf, length)))
                send_len_ptr._obj.value = length
                done.set()
                return 1

            def WinDivertShutdown(self, handle, how):
                return 1

            def WinDivertClose(self, handle):
                return 1

        wd_logs = []
        wdi = wd.WinDivertHotspotDnsInterceptor(dns_handler=lambda q, cip, dip: b"", log_fn=wd_logs.append)
        with (
            mock.patch.object(wd, "_is_windows", return_value=True),
            mock.patch.object(wd, "load_windivert", return_value=FakeDll()),
            mock.patch.object(wd, "find_ipv4_interface_index", return_value=20),
            mock.patch.object(wd, "_resolve_real_quasar_ipv4s", return_value=["213.180.193.230"]),
            mock.patch.object(wd, "_ensure_hotspot_firewall_rule", return_value=True),
            mock.patch.object(wd, "_remove_hotspot_firewall_rule"),
        ):
            self.assertTrue(wdi.start())
            self.assertTrue(done.wait(timeout=3.0))
            wdi.stop()
        self.assertEqual(len(sent_wd), 1)
        self.assertEqual(sent_wd[0][1], 20)
        raw_out = sent_wd[0][2]
        self.assertEqual(socket.inet_ntoa(raw_out[12:16]), "93.158.134.123")
        self.assertEqual(socket.inet_ntoa(raw_out[16:20]), "192.168.137.11")
        self.assertEqual(raw_out[28 + 24 : 28 + 32], orig_ts)
        self.assertTrue(any("served local NTP time" in ln for ln in wd_logs))

    def test_equasar_dns_forward_uses_gateway_cache_and_getaddrinfo_fallback(self):
        import socket
        from unittest import mock

        eq_path = Path(__file__).resolve().parent.parent / "provisioner" / "equasar" / "equasar_server.py"
        spec = importlib.util.spec_from_file_location("test_eq_dns_fwd_mod", str(eq_path))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        def make_query(txid, name):
            labels = b"".join(bytes([len(p)]) + p.encode("ascii") for p in name.split("."))
            return txid + b"\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00" + labels + b"\x00\x00\x01\x00\x01"

        q1 = make_query(b"\x11\x22", "oauth.yandex.ru")
        q2 = make_query(b"\x33\x44", "oauth.yandex.ru")
        fake_resp = q1[:2] + b"\x81\x80\x00\x01\x00\x01\x00\x00\x00\x00" + q1[12:] + b"\xc0\x0c\x00\x01\x00\x01\x00\x00\x00\x3c\x00\x04\x5d\x9e\x86\x01"
        sent_to = []

        class FakeUdpSock:
            def settimeout(self, _t):
                pass

            def sendto(self, _data, addr):
                sent_to.append(addr)

            def recvfrom(self, _n):
                return fake_resp, sent_to[-1]

            def close(self):
                pass

        with (
            mock.patch.object(mod.sys, "platform", "win32"),
            mock.patch.object(mod, "_ACTIVE_GATEWAY_IP", "192.168.0.1"),
            mock.patch.object(mod, "local_ips", return_value=["192.168.0.8"]),
            mock.patch.object(mod, "_DNS_FWD_CACHE", {}),
            mock.patch.object(mod.socket, "socket", return_value=FakeUdpSock()),
        ):
            r1 = mod._dns_forward(q1)
            r2 = mod._dns_forward(q2)
        self.assertEqual(sent_to, [("192.168.0.1", 53)])  # gateway tried first and cached!
        self.assertEqual(r1[:2], b"\x11\x22")
        self.assertEqual(r2[:2], b"\x33\x44")
        self.assertEqual(r2[2:], fake_resp[2:])

        # Fallback to socket.getaddrinfo when all UDP upstreams fail
        class DeadUdpSock:
            def settimeout(self, _t):
                pass

            def sendto(self, _data, _addr):
                raise OSError("network unreachable")

            def recvfrom(self, _n):
                raise OSError("timeout")

            def close(self):
                pass

        q3 = make_query(b"\x55\x66", "example.org")
        with (
            mock.patch.object(mod.sys, "platform", "win32"),
            mock.patch.object(mod, "_ACTIVE_GATEWAY_IP", "192.168.0.1"),
            mock.patch.object(mod, "local_ips", return_value=["192.168.0.8"]),
            mock.patch.object(mod, "_DNS_FWD_CACHE", {}),
            mock.patch.object(mod.socket, "socket", return_value=DeadUdpSock()),
            mock.patch.object(
                mod.socket,
                "getaddrinfo",
                return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))],
            ),
        ):
            r3 = mod._dns_forward(q3)
        self.assertIsNotNone(r3)
        self.assertEqual(r3[:2], b"\x55\x66")
        self.assertIn(socket.inet_aton("93.184.216.34"), r3)

    def test_equasar_superseded_stop_preserves_shared_resources(self):
        from unittest import mock
        from provisioner.equasar import targeted_l2_dns as tl2
        from provisioner.equasar import targeted_rdnss as tr
        from provisioner.equasar import windivert_dns as wd

        # 1. RDNSS keep_shared=True skips wipe RA and ULA removal
        rd_logs = []
        rd = tr.TargetedRdnssAdvertiser(target_ip="192.168.0.3", local_ip="192.168.0.8", log_fn=rd_logs.append)
        rd._started = True
        rd._sock = mock.Mock()
        rd._ula_added = True
        with (
            mock.patch.object(rd, "_broadcast_targets") as m_bcast,
            mock.patch.object(tr, "remove_ula_aliases") as m_rm_ula,
        ):
            rd.stop(keep_shared=True)
        m_bcast.assert_not_called()
        m_rm_ula.assert_not_called()
        self.assertTrue(any("superseded" in ln for ln in rd_logs))

        # 2. WinDivert keep_firewall_rule=True skips deleting firewall rule
        wdi = wd.WinDivertHotspotDnsInterceptor(dns_handler=lambda q, c, d: b"", log_fn=lambda _m: None)
        wdi._started = True
        wdi._fw_added = True
        with mock.patch.object(wd, "_remove_hotspot_firewall_rule") as m_rm_fw:
            wdi.stop(keep_firewall_rule=True)
        m_rm_fw.assert_not_called()

        # 3. L2-DNS restore_arp=False skips sending restore ARP frames
        l2_logs = []
        l2 = tl2.TargetedL2DnsInterceptor(
            target_ip="192.168.0.3",
            local_ip="192.168.0.8",
            gateway_ip="192.168.0.1",
            dns_handler=lambda q, c, d: b"",
            log_fn=l2_logs.append,
        )
        l2._started = True
        with mock.patch.object(l2, "_send_restore_arp") as m_restore:
            l2.stop(restore_arp=False)
        m_restore.assert_not_called()
        self.assertTrue(any("superseded" in ln for ln in l2_logs))

    def test_poll_adb_requires_real_adb_handshake(self):
        from unittest import mock

        ctrl = ZPROV.RootStandController()
        ctrl._running = True
        ctrl._adb_detected = False
        ctrl._stop_event.clear()

        class FakeAdbClient:
            attempts = 0

            def __init__(self, _ip, port=5555, timeout=3.0):
                self.port = port

            def connect(self):
                FakeAdbClient.attempts += 1
                if FakeAdbClient.attempts == 1:
                    raise RuntimeError("not adb")

            def close(self):
                pass

        wait_calls = []

        def fake_wait(secs):
            wait_calls.append(secs)
            if len(wait_calls) >= 2:
                ctrl._stop_event.set()
            return ctrl._stop_event.is_set()

        with (
            mock.patch.object(ctrl, "_is_factory_ota_in_progress", return_value=False),
            mock.patch.object(ctrl, "_extract_client_ips", return_value=[]),
            mock.patch.object(ZPROV, "_tcp_open", return_value=True),
            mock.patch.object(ZPROV, "AdbTcpClient", FakeAdbClient),
            mock.patch.object(ctrl._stop_event, "wait", side_effect=fake_wait),
        ):
            ctrl._poll_adb("192.168.0.3")
        self.assertEqual(FakeAdbClient.attempts, 2)
        self.assertTrue(ctrl._adb_detected)
        self.assertEqual(ctrl._detected_ip, "192.168.0.3")


if __name__ == "__main__":
    unittest.main()
