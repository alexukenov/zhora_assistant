#!/usr/bin/env python3
"""Pure-Python ADB-over-TCP client for Yandex Station provisioning.

Supports CNXN/OPEN/WRTE/OKAY/CLSE, shell execution with exit code extraction,
and sync SEND/RECV file transfers without requiring external adb binaries.
"""
from __future__ import annotations

import os
import re
import select
import socket
import stat
import struct
import time
from pathlib import Path
from typing import Callable

A_SYNC = 0x434E5953
A_CNXN = 0x4E584E43
A_AUTH = 0x48545541
A_OPEN = 0x4E45504F
A_OKAY = 0x59414B4F
A_CLSE = 0x45534C43
A_WRTE = 0x45545257

A_VERSION = 0x01000000
MAX_DATA = 256 * 1024
SYNC_MAX_CHUNK = 64 * 1024
HEADER_FMT = "<6I"
HEADER_SIZE = 24

_RC_SENTINEL = "__ZHORA_RC="
_RC_RE = re.compile(r"\r?\n?__ZHORA_RC=(\d+)__\r?\n?$")
_RC_DONE_RE = re.compile(r"(?:^|\r?\n)__ZHORA_RC=(\d+)__\r?\n$")


class AdbError(RuntimeError):
    """Base ADB protocol or connection error."""


class AdbAuthError(AdbError):
    """Raised when the device demands ADB RSA authentication."""


def _checksum(data: bytes) -> int:
    return sum(data) & 0xFFFFFFFF


def _pack_msg(cmd: int, arg0: int, arg1: int, payload: bytes = b"") -> bytes:
    header = struct.pack(
        HEADER_FMT,
        cmd,
        arg0,
        arg1,
        len(payload),
        _checksum(payload),
        cmd ^ 0xFFFFFFFF,
    )
    return header + payload if payload else header


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise AdbError("ADB connection closed unexpectedly")
        buf.extend(chunk)
    return bytes(buf)


class _Stream:
    """Single multiplexed ADB stream with buffered reads for sync protocol."""

    def __init__(self, client: "AdbTcpClient", local_id: int, remote_id: int, timeout: float):
        self.client = client
        self.local_id = local_id
        self.remote_id = remote_id
        self.timeout = timeout
        self.closed = False
        self._buf = bytearray()
        self._awaiting_okay = False

    def _remaining(self, deadline: float | None = None) -> float:
        if deadline is None:
            return self.timeout
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise AdbError("ADB stream timed out")
        return remaining

    def write(self, data: bytes, deadline: float | None = None) -> None:
        if self.closed:
            raise AdbError("ADB stream is closed")
        mv = memoryview(data)
        offset = 0
        max_pkt = max(4096, min(self.client.max_data, MAX_DATA))
        while offset < len(mv):
            chunk = bytes(mv[offset : offset + max_pkt])
            self.client._send(A_WRTE, self.local_id, self.remote_id, chunk)
            self._awaiting_okay = True
            self._wait_for_okay(deadline=deadline)
            offset += len(chunk)

    def _wait_for_okay(self, deadline: float | None = None) -> None:
        while self._awaiting_okay and not self.closed:
            cmd, arg0, arg1, payload = self.client._recv_msg(self._remaining(deadline))
            if arg1 != self.local_id:
                continue
            if cmd == A_OKAY:
                self._awaiting_okay = False
                if arg0:
                    self.remote_id = arg0
            elif cmd == A_WRTE:
                self._buf.extend(payload)
                self.client._send(A_OKAY, self.local_id, self.remote_id)
            elif cmd == A_CLSE:
                self.closed = True
                self.client._send(A_CLSE, self.local_id, self.remote_id)
                self._awaiting_okay = False

    def _read_wire(self, deadline: float | None = None) -> bytes:
        while not self.closed:
            cmd, _arg0, arg1, payload = self.client._recv_msg(self._remaining(deadline))
            if arg1 != self.local_id:
                continue
            if cmd == A_WRTE:
                self.client._send(A_OKAY, self.local_id, self.remote_id)
                if payload:
                    return payload
            elif cmd == A_OKAY:
                self._awaiting_okay = False
            elif cmd == A_CLSE:
                self.closed = True
                self.client._send(A_CLSE, self.local_id, self.remote_id)
                return b""
        return b""

    def read_some(self, deadline: float | None = None) -> bytes:
        if self._buf:
            out = bytes(self._buf)
            self._buf.clear()
            return out
        return self._read_wire(deadline=deadline)

    def read_exact(self, n: int, deadline: float | None = None) -> bytes:
        while len(self._buf) < n:
            if self.closed:
                raise AdbError(f"ADB stream closed early (wanted {n} bytes, got {len(self._buf)})")
            chunk = self._read_wire(deadline=deadline)
            if not chunk:
                raise AdbError(f"ADB stream closed early (wanted {n} bytes, got {len(self._buf)})")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def read_all(self, deadline: float | None = None) -> bytes:
        out = bytearray(self._buf)
        self._buf.clear()
        while not self.closed:
            chunk = self._read_wire(deadline=deadline)
            if not chunk:
                break
            out.extend(chunk)
        return bytes(out)

    def close(self) -> None:
        if not self.closed:
            try:
                self.client._send(A_CLSE, self.local_id, self.remote_id)
            except (OSError, AdbError):
                pass
            self.closed = True


class AdbTcpClient:
    """Minimal pure-Python ADB-over-TCP client."""

    def __init__(self, host: str, port: int = 5555, timeout: float = 15.0):
        self.host = host.strip()
        self.port = int(port)
        self.timeout = float(timeout)
        self._sock: socket.socket | None = None
        self._next_local_id = 1
        self.max_data = MAX_DATA
        self.banner = ""
        self.version = A_VERSION

    def __enter__(self) -> "AdbTcpClient":
        self.connect()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def connect(self) -> str:
        if self._sock is not None:
            return self.banner
        kwargs: dict = {"timeout": self.timeout}
        if os.name == "nt" and self.host and not self.host.startswith("127.") and self.host != "localhost":
            try:
                import zhora_config as _zc
                if _zc._is_rfc1918_ipv4(self.host):
                    lan_ip = _zc.detect_lan_ip(self.host)
                    if lan_ip and lan_ip != self.host:
                        kwargs["source_address"] = (lan_ip, 0)
            except Exception:
                pass
        try:
            sock = socket.create_connection((self.host, self.port), **kwargs)
        except OSError as exc:
            raise AdbError(f"Cannot connect to ADB {self.host}:{self.port}: {exc}") from exc
        sock.settimeout(self.timeout)
        self._sock = sock
        try:
            self._send(A_CNXN, A_VERSION, MAX_DATA, b"host::\x00")
            cmd, arg0, arg1, payload = self._recv_msg(self.timeout)
            if cmd == A_AUTH:
                raise AdbAuthError(
                    "Колонка запросила RSA-авторизацию ADB. "
                    "Убедись, что на колонке включён root ADB (через стенд eQuasar)."
                )
            if cmd != A_CNXN:
                raise AdbError(f"Unexpected ADB handshake response: 0x{cmd:08x}")
            self.version = arg0
            self.max_data = max(4096, min(arg1 or MAX_DATA, MAX_DATA))
            self.banner = payload.rstrip(b"\x00").decode("utf-8", errors="replace")
            return self.banner
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    def _send(self, cmd: int, arg0: int, arg1: int, payload: bytes = b"") -> None:
        if self._sock is None:
            raise AdbError("ADB socket is not connected")
        self._sock.sendall(_pack_msg(cmd, arg0, arg1, payload))

    def _recv_msg(self, timeout: float | None = None) -> tuple[int, int, int, bytes]:
        if self._sock is None:
            raise AdbError("ADB socket is not connected")
        eff_timeout = timeout if timeout is not None else self.timeout
        self._sock.settimeout(eff_timeout)
        try:
            raw_hdr = _recv_exact(self._sock, HEADER_SIZE)
            cmd, arg0, arg1, length, _crc, magic = struct.unpack(HEADER_FMT, raw_hdr)
            if (cmd ^ 0xFFFFFFFF) != magic:
                raise AdbError(f"Invalid ADB packet magic for cmd 0x{cmd:08x}")
            if length > 4 * 1024 * 1024:
                raise AdbError(f"ADB packet payload too large: {length}")
            payload = _recv_exact(self._sock, length) if length else b""
            return cmd, arg0, arg1, payload
        except socket.timeout as exc:
            self.close()
            raise AdbError(f"ADB timed out after {eff_timeout:.2f}s") from exc
        except AdbError:
            self.close()
            raise
        except OSError as exc:
            self.close()
            raise AdbError(f"ADB I/O error: {exc}") from exc

    def _open_stream(self, destination: str, timeout: float) -> _Stream:
        if self._sock is None:
            self.connect()
        local_id = self._next_local_id
        self._next_local_id += 1
        dest_bytes = destination.encode("utf-8") + b"\x00"
        self._send(A_OPEN, local_id, 0, dest_bytes)
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self.close()
                raise AdbError(f"ADB timed out opening stream '{destination}'")
            cmd, arg0, arg1, _payload = self._recv_msg(remaining)
            if arg1 != local_id:
                continue
            if cmd == A_OKAY:
                return _Stream(self, local_id, arg0, timeout)
            if cmd == A_CLSE:
                raise AdbError(f"ADB refused stream '{destination}'")

    def _send_sync_quit(self, stream: _Stream) -> None:
        if not stream.closed and self._sock is not None:
            try:
                self._send(A_WRTE, stream.local_id, stream.remote_id, b"QUIT\x00\x00\x00\x00")
            except Exception:
                pass

    def shell(self, command: str, timeout: float = 30.0) -> tuple[int, str]:
        """Run a shell command on the device and return (exit_code, output)."""
        if self._sock is None:
            self.connect()
        wrapped = f"({command}); printf '\\n{_RC_SENTINEL}%d__\\n' $?"
        dest = f"shell:{wrapped}"
        safe_limit = max(1024, min(int(self.max_data or 4096), 4096) - 64)
        if len(dest.encode("utf-8")) + 1 > safe_limit:
            tmp_script = (
                f"/tmp/.zhora_cmd_{os.getpid()}_{self._next_local_id}_{int(time.monotonic() * 1000) % 100000}.sh"
            )
            self.push_bytes(
                command.encode("utf-8"),
                tmp_script,
                mode=0o700,
                timeout=min(timeout, 30.0),
            )
            short_cmd = f"sh {tmp_script}; __zrc=$?; rm -f {tmp_script}; exit $__zrc"
            wrapped = f"({short_cmd}); printf '\\n{_RC_SENTINEL}%d__\\n' $?"
            dest = f"shell:{wrapped}"
        deadline = time.monotonic() + timeout
        stream = self._open_stream(dest, timeout=timeout)
        raw = bytearray(stream._buf)
        stream._buf.clear()
        try:
            while not stream.closed:
                if raw and _RC_DONE_RE.search(raw.decode("utf-8", errors="replace")):
                    # Give adbd a brief moment to send normal A_CLSE without blocking
                    # forever when a background daemon inherits the shell PTY.
                    while not stream.closed and self._sock is not None:
                        try:
                            ready, _, _ = select.select([self._sock], [], [], 0.05)
                        except (OSError, ValueError):
                            break
                        if not ready:
                            break
                        cmd, _a0, arg1, payload = self._recv_msg(0.05)
                        if arg1 != stream.local_id:
                            continue
                        if cmd == A_CLSE:
                            stream.closed = True
                            self._send(A_CLSE, stream.local_id, stream.remote_id)
                            break
                        if cmd == A_WRTE:
                            self._send(A_OKAY, stream.local_id, stream.remote_id)
                            if payload:
                                raw.extend(payload)
                    break
                chunk = stream._read_wire(deadline=deadline)
                if not chunk:
                    break
                raw.extend(chunk)
        finally:
            stream.close()
        text = raw.decode("utf-8", errors="replace").replace("\r\n", "\n")
        m = _RC_RE.search(text)
        if m:
            rc = int(m.group(1))
            out = text[: m.start()]
            return rc, out
        return 0, text

    def push_bytes(
        self,
        data: bytes,
        remote_path: str,
        mode: int = 0o644,
        on_progress: Callable[[int, int], None] | None = None,
        timeout: float = 180.0,
        chunk_timeout: float = 30.0,
    ) -> None:
        """Upload bytes to remote_path via ADB sync SEND protocol with per-chunk idle timeout."""
        idle_s = max(0.2, float(chunk_timeout))
        eff_open_timeout = min(idle_s, float(timeout)) if timeout else idle_s
        stream = self._open_stream("sync:", timeout=eff_open_timeout)
        try:
            remote_mode = stat.S_IFREG | (mode & 0o7777)
            path_spec = f"{remote_path},{remote_mode}".encode("utf-8")
            stream.write(
                b"SEND" + struct.pack("<I", len(path_spec)) + path_spec,
                deadline=time.monotonic() + idle_s,
            )

            total = len(data)
            sent = 0
            chunk_limit = min(SYNC_MAX_CHUNK, max(1024, self.max_data - 8))
            if total == 0:
                if on_progress:
                    on_progress(0, 0)
            else:
                mv = memoryview(data)
                while sent < total:
                    chunk = bytes(mv[sent : sent + chunk_limit])
                    chunk_deadline = time.monotonic() + idle_s
                    stream.write(
                        b"DATA" + struct.pack("<I", len(chunk)) + chunk,
                        deadline=chunk_deadline,
                    )
                    sent += len(chunk)
                    if on_progress:
                        on_progress(sent, total)

            done_deadline = time.monotonic() + max(60.0, idle_s)
            stream.write(b"DONE" + struct.pack("<I", int(time.time())), deadline=done_deadline)

            reply_id = stream.read_exact(4, deadline=done_deadline)
            reply_len = struct.unpack("<I", stream.read_exact(4, deadline=done_deadline))[0]
            if reply_id == b"FAIL":
                msg = (
                    stream.read_exact(reply_len, deadline=done_deadline).decode("utf-8", errors="replace")
                    if reply_len
                    else "unknown error"
                )
                raise AdbError(f"ADB push failed for {remote_path}: {msg}")
            if reply_id != b"OKAY":
                raise AdbError(f"Unexpected ADB sync SEND reply: {reply_id!r}")
            if reply_len:
                stream.read_exact(reply_len, deadline=done_deadline)
        finally:
            self._send_sync_quit(stream)
            stream.close()

    def push_file(
        self,
        local_path: str | Path,
        remote_path: str,
        mode: int = 0o644,
        on_progress: Callable[[int, int], None] | None = None,
        timeout: float = 120.0,
    ) -> None:
        data = Path(local_path).read_bytes()
        self.push_bytes(data, remote_path, mode=mode, on_progress=on_progress, timeout=timeout)

    def pull_bytes(self, remote_path: str, timeout: float = 30.0) -> bytes:
        """Download remote_path bytes via ADB sync RECV protocol."""
        deadline = time.monotonic() + timeout
        stream = self._open_stream("sync:", timeout=timeout)
        try:
            path_b = remote_path.encode("utf-8")
            stream.write(b"RECV" + struct.pack("<I", len(path_b)) + path_b, deadline=deadline)
            out = bytearray()
            while True:
                pkt_id = stream.read_exact(4, deadline=deadline)
                pkt_len = struct.unpack("<I", stream.read_exact(4, deadline=deadline))[0]
                if pkt_id == b"DATA":
                    if pkt_len:
                        out.extend(stream.read_exact(pkt_len, deadline=deadline))
                elif pkt_id == b"DONE":
                    break
                elif pkt_id == b"FAIL":
                    msg = (
                        stream.read_exact(pkt_len, deadline=deadline).decode("utf-8", errors="replace")
                        if pkt_len
                        else "unknown error"
                    )
                    raise AdbError(f"ADB pull failed for {remote_path}: {msg}")
                else:
                    raise AdbError(f"Unexpected ADB sync RECV reply: {pkt_id!r}")
            return bytes(out)
        finally:
            self._send_sync_quit(stream)
            stream.close()
