#!/usr/bin/env python3
"""Lightweight LAN-only HTTP CONNECT (:8788) and SOCKS5 (:8789) proxy.
Allows local devices (e.g. Yandex Station) to route Spotify/external traffic
through this computer's active VPN tunnel.
Only accepts connections from loopback and RFC1918 private LAN subnets.
"""
import ipaddress
import select
import socket
import struct
import threading

HTTP_PORT = 8788
SOCKS_PORT = 8789


def allowed_peer(addr):
    try:
        ip = ipaddress.ip_address(addr[0])
        return ip.is_loopback or ip.is_private
    except ValueError:
        return False


def relay(a: socket.socket, b: socket.socket):
    try:
        while True:
            r, _, _ = select.select([a, b], [], [], 120)
            if not r:
                break
            for s in r:
                data = s.recv(65536)
                if not data:
                    return
                dst = b if s is a else a
                dst.sendall(data)
    except Exception:
        pass
    finally:
        for s in (a, b):
            try:
                s.close()
            except Exception:
                pass


def handle_http(client: socket.socket, addr):
    if not allowed_peer(addr):
        client.close()
        return
    try:
        buf = b""
        client.settimeout(15)
        while b"\r\n\r\n" not in buf and len(buf) < 16384:
            chunk = client.recv(4096)
            if not chunk:
                client.close()
                return
            buf += chunk
        header, rest = buf.split(b"\r\n\r\n", 1)
        first_line = header.split(b"\r\n", 1)[0].decode("latin1")
        parts = first_line.split()
        if len(parts) < 3:
            client.close()
            return
        method, target, _proto = parts[0], parts[1], parts[2]
        if method.upper() == "CONNECT":
            host, _, port_s = target.rpartition(":")
            host = host.strip("[]")
            port = int(port_s)
            print(f"[http] {addr[0]} -> {host}:{port}", flush=True)
            remote = socket.create_connection((host, port), timeout=15)
            remote.settimeout(None)
            client.settimeout(None)
            client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            if rest:
                remote.sendall(rest)
            relay(client, remote)
        else:
            # Plain HTTP proxy request
            if target.startswith("http://"):
                no_scheme = target[7:]
                hostport, _, path = no_scheme.partition("/")
                path = "/" + path
                if ":" in hostport:
                    host, port_s = hostport.rsplit(":", 1)
                    port = int(port_s)
                else:
                    host, port = hostport, 80
                remote = socket.create_connection((host, port), timeout=15)
                remote.settimeout(None)
                client.settimeout(None)
                lines = header.split(b"\r\n")
                lines[0] = f"{method} {path} HTTP/1.1".encode("latin1")
                remote.sendall(b"\r\n".join(lines) + b"\r\n\r\n" + rest)
                relay(client, remote)
            else:
                client.sendall(b"HTTP/1.1 400 Bad Request\r\n\r\n")
                client.close()
    except Exception as e:
        try:
            client.sendall(f"HTTP/1.1 502 Bad Gateway\r\n\r\n{e}".encode("utf-8"))
        except Exception:
            pass
        try:
            client.close()
        except Exception:
            pass


def recvall(sock: socket.socket, n: int) -> bytes:
    out = b""
    while len(out) < n:
        chunk = sock.recv(n - len(out))
        if not chunk:
            raise EOFError()
        out += chunk
    return out


def handle_socks5(client: socket.socket, addr):
    if not allowed_peer(addr):
        client.close()
        return
    try:
        client.settimeout(15)
        ver, nmethods = recvall(client, 2)
        if ver != 5:
            client.close()
            return
        recvall(client, nmethods)
        client.sendall(b"\x05\x00")  # no auth

        ver, cmd, _rsv, atyp = recvall(client, 4)
        if ver != 5 or cmd != 1:
            client.sendall(b"\x05\x07\x00\x01\x00\x00\x00\x00\x00\x00")
            client.close()
            return
        if atyp == 1:
            host = socket.inet_ntoa(recvall(client, 4))
        elif atyp == 3:
            ln = recvall(client, 1)[0]
            host = recvall(client, ln).decode("utf-8")
        elif atyp == 4:
            host = socket.inet_ntop(socket.AF_INET6, recvall(client, 16))
        else:
            client.close()
            return
        port = struct.unpack("!H", recvall(client, 2))[0]
        print(f"[socks5] {addr[0]} -> {host}:{port}", flush=True)
        remote = socket.create_connection((host, port), timeout=15)
        remote.settimeout(None)
        client.settimeout(None)
        client.sendall(b"\x05\x00\x00\x01\x00\x00\x00\x00\x00\x00")
        relay(client, remote)
    except Exception:
        try:
            client.sendall(b"\x05\x01\x00\x01\x00\x00\x00\x00\x00\x00")
        except Exception:
            pass
        try:
            client.close()
        except Exception:
            pass


def serve(port: int, handler, stop_event: threading.Event | None = None):
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", int(port)))
    srv.listen(128)
    srv.settimeout(1.0)
    print(f"[lan-vpn-proxy] listening on 0.0.0.0:{port}", flush=True)
    try:
        while stop_event is None or not stop_event.is_set():
            try:
                c, a = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=handler, args=(c, a), daemon=True).start()
    finally:
        try:
            srv.close()
        except OSError:
            pass


class VPNProxyService:
    """Managed HTTP + SOCKS5 proxy runner for zhora_daemon."""

    def __init__(self, http_port: int = HTTP_PORT, socks_port: int = SOCKS_PORT):
        self.http_port = int(http_port)
        self.socks_port = int(socks_port)
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    def start(self):
        self._stop.clear()
        self._threads = [
            threading.Thread(target=serve, args=(self.http_port, handle_http, self._stop), daemon=True),
            threading.Thread(target=serve, args=(self.socks_port, handle_socks5, self._stop), daemon=True),
        ]
        for t in self._threads:
            t.start()

    def stop(self, timeout: float = 3.0):
        self._stop.set()
        for t in self._threads:
            t.join(timeout=timeout)


if __name__ == "__main__":
    svc = VPNProxyService(HTTP_PORT, SOCKS_PORT)
    svc.start()
    try:
        while True:
            threading.Event().wait(3600)
    except KeyboardInterrupt:
        svc.stop()
