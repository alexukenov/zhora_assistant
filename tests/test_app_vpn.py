from __future__ import annotations

import http.client
import io
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

import zhora_app_vpn as ZAPPVPN
import zhora_daemon as ZD
from provisioner import zhora_provisioner as ZPROV


class _FakeResp:
    def __init__(self, body: bytes = b"ok", status: int = 200):
        self._body = body
        self.status = status

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class _FakeOpener:
    def __init__(self, handler):
        self._handler = handler

    def open(self, req, timeout=15.0):
        return self._handler(req, timeout)


class _FakeProc:
    def __init__(self, stdout_line: str):
        self.stdin = io.StringIO()
        self.stdout = io.StringIO(stdout_line)
        self.stderr = io.StringIO("")
        self._rc: int | None = None

    def poll(self):
        return self._rc

    def wait(self, timeout=None):
        self._rc = 0
        return 0

    def terminate(self):
        self._rc = -15

    def kill(self):
        self._rc = -9


class TestAppVpnRouting(unittest.TestCase):
    def test_host_classification(self):
        for h in ("127.0.0.1", "localhost", "::1", "192.168.0.115", "10.0.0.1", "api.music.yandex.net", "quasar.yandex.ru", "ya.ru"):
            self.assertTrue(ZAPPVPN._is_never_proxy_host(h), f"expected never-proxy for {h}")
        for h in ("generativelanguage.googleapis.com", "api.spotify.com", "raw.githubusercontent.com", "github.com", "api.telegram.org", "deb.debian.org"):
            self.assertFalse(ZAPPVPN._is_never_proxy_host(h), f"unexpected never-proxy for {h}")
            self.assertTrue(ZAPPVPN._is_prefer_proxy_host(h), f"expected prefer-proxy for {h}")
        self.assertFalse(ZAPPVPN._is_prefer_proxy_host("gitlab.example.org"))

    def test_open_url_prefers_proxy_for_blocked_host_and_falls_back_direct(self):
        calls: list[str] = []

        def fake_build_opener(*handlers):
            is_proxy = any(
                isinstance(h, urllib.request.ProxyHandler) and bool(getattr(h, "proxies", {}))
                for h in handlers
            )
            name = "proxy" if is_proxy else "direct"

            def _handle(_req, _timeout):
                calls.append(name)
                if name == "proxy":
                    raise urllib.error.URLError("proxy blip")
                return _FakeResp(b"direct-ok")

            return _FakeOpener(_handle)

        with mock.patch.object(ZAPPVPN.APP_VPN, "get_proxy_url", return_value="http://127.0.0.1:19999"), \
             mock.patch.object(urllib.request, "build_opener", side_effect=fake_build_opener):
            with ZAPPVPN.open_url("https://api.spotify.com/v1/me", timeout=5.0) as resp:
                self.assertEqual(resp.read(), b"direct-ok")
        self.assertEqual(calls, ["proxy", "direct"])

    def test_open_url_tries_direct_first_for_arbitrary_host_then_proxy(self):
        calls: list[str] = []

        def fake_build_opener(*handlers):
            is_proxy = any(
                isinstance(h, urllib.request.ProxyHandler) and bool(getattr(h, "proxies", {}))
                for h in handlers
            )
            name = "proxy" if is_proxy else "direct"

            def _handle(_req, _timeout):
                calls.append(name)
                if name == "direct":
                    raise urllib.error.URLError("blocked")
                return _FakeResp(b"proxy-ok")

            return _FakeOpener(_handle)

        with mock.patch.object(ZAPPVPN.APP_VPN, "get_proxy_url", return_value="http://127.0.0.1:19999"), \
             mock.patch.object(urllib.request, "build_opener", side_effect=fake_build_opener):
            with ZAPPVPN.open_url("https://gitlab.example.org/api/v4/user", timeout=5.0) as resp:
                self.assertEqual(resp.read(), b"proxy-ok")
        self.assertEqual(calls, ["direct", "proxy"])

    def test_open_url_reraises_http_error_without_retry(self):
        calls: list[str] = []

        def fake_build_opener(*handlers):
            is_proxy = any(
                isinstance(h, urllib.request.ProxyHandler) and bool(getattr(h, "proxies", {}))
                for h in handlers
            )
            name = "proxy" if is_proxy else "direct"

            def _handle(req, _timeout):
                calls.append(name)
                raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, None)

            return _FakeOpener(_handle)

        with mock.patch.object(ZAPPVPN.APP_VPN, "get_proxy_url", return_value="http://127.0.0.1:19999"), \
             mock.patch.object(urllib.request, "build_opener", side_effect=fake_build_opener):
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                ZAPPVPN.open_url("https://generativelanguage.googleapis.com/v1beta/openai/chat/completions", timeout=5.0)
            self.assertEqual(ctx.exception.code, 401)
        self.assertEqual(calls, ["proxy"])

    def test_open_url_never_proxies_localhost_or_yandex(self):
        proxy_used = []

        def fake_build_opener(*handlers):
            is_proxy = any(
                isinstance(h, urllib.request.ProxyHandler) and bool(getattr(h, "proxies", {}))
                for h in handlers
            )
            if is_proxy:
                proxy_used.append(True)
            return _FakeOpener(lambda _r, _t: _FakeResp(b"ok"))

        with mock.patch.object(ZAPPVPN.APP_VPN, "get_proxy_url", return_value="http://127.0.0.1:19999"), \
             mock.patch.object(urllib.request, "build_opener", side_effect=fake_build_opener), \
             mock.patch.object(urllib.request, "urlopen", return_value=_FakeResp(b"ok")):
            for url in ("http://127.0.0.1:8787/v1/models", "https://api.music.yandex.net/account/status"):
                with ZAPPVPN.open_url(url, timeout=3.0) as resp:
                    self.assertEqual(resp.read(), b"ok")
        self.assertEqual(proxy_used, [])

    def test_download_bytes_uses_app_vpn(self):
        with mock.patch.object(ZAPPVPN, "open_url", return_value=_FakeResp(b"binary-data")) as m_open:
            data = ZPROV._download_bytes("https://raw.githubusercontent.com/example/repo/main/file.bin", timeout=5.0)
        self.assertEqual(data, b"binary-data")
        m_open.assert_called_once()

    def test_download_bytes_retries_incomplete_read_and_friendly_error(self):
        class _TruncatedResp:
            def __init__(self):
                pass

            def read(self):
                raise http.client.IncompleteRead(b"part", 100)

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        # Recovers automatically on retry
        with mock.patch.object(ZAPPVPN, "open_url", side_effect=[_TruncatedResp(), _FakeResp(b"full-ok")]) as m_open, \
             mock.patch.object(ZPROV.time, "sleep"):
            data = ZPROV._download_bytes("https://github.com/example/release.tar.gz", timeout=5.0)
        self.assertEqual(data, b"full-ok")
        self.assertEqual(m_open.call_count, 2)

        # After 3 failed attempts raises friendly Russian RuntimeError (not IncompleteRead)
        with mock.patch.object(ZAPPVPN, "open_url", side_effect=[_TruncatedResp(), _TruncatedResp(), _TruncatedResp()]) as m_open2, \
             mock.patch.object(ZPROV.time, "sleep"):
            with self.assertRaises(RuntimeError) as ctx:
                ZPROV._download_bytes("https://github.com/example/release.tar.gz", timeout=5.0)
        self.assertEqual(m_open2.call_count, 3)
        self.assertNotIn("IncompleteRead", str(ctx.exception))
        self.assertIn("Не удалось скачать", str(ctx.exception))


class TestAppVpnManager(unittest.TestCase):
    def test_disabled_spawns_nothing(self):
        mgr = ZAPPVPN.AppVpnProxyManager()
        with mock.patch("subprocess.Popen") as m_popen:
            mgr.sync({"station": {"vpn_enabled": False, "vpn_config": "vless://example"}}, blocking=True)
        m_popen.assert_not_called()
        st = mgr.status()
        self.assertFalse(st["active"])
        self.assertFalse(st["enabled"])

    def test_lifecycle_start_noop_stop(self):
        mgr = ZAPPVPN.AppVpnProxyManager()
        ready = json.dumps({
            "ok": True,
            "proxy_listen": "127.0.0.1:15555",
            "vpn": {"protocol": "vless", "server": "vpn.example.com", "node_count": 2},
        }) + "\n"
        fake_proc = _FakeProc(ready)
        tmp_dirs: list[str] = []

        orig_mkdtemp = tempfile.mkdtemp

        def track_mkdtemp(*args, **kwargs):
            d = orig_mkdtemp(*args, **kwargs)
            tmp_dirs.append(d)
            return d

        with mock.patch.object(ZAPPVPN, "_locate_host_binary", return_value=Path("/fake/zhora-standalone-host")), \
             mock.patch.object(ZAPPVPN.ZC, "detect_lan_ip", return_value="192.0.2.10"), \
             mock.patch.object(tempfile, "mkdtemp", side_effect=track_mkdtemp), \
             mock.patch("subprocess.Popen", return_value=fake_proc) as m_popen:
            cfg = {"station": {"vpn_enabled": True, "vpn_config": "vless://secret-uuid@vpn.example.com:443#Test"}}
            mgr.sync(cfg, blocking=True)
            self.assertEqual(m_popen.call_count, 1)
            args = m_popen.call_args[0][0]
            self.assertIn("--vpn-proxy-only", args)
            self.assertIn("--watch-stdin", args)
            st = mgr.status()
            self.assertTrue(st["active"])
            self.assertEqual(st["proxy_url"], "http://127.0.0.1:15555")
            self.assertEqual(st["protocol"], "vless")
            self.assertEqual(st["node_count"], 2)
            # Raw config must never appear in status()
            self.assertNotIn("secret-uuid", json.dumps(st))

            # Duplicate sync with same config is a no-op
            mgr.sync(cfg, blocking=True)
            self.assertEqual(m_popen.call_count, 1)

            mgr.stop()
            self.assertFalse(mgr.status()["active"])
            self.assertTrue(fake_proc.stdin.closed)
            for td in tmp_dirs:
                self.assertFalse(os.path.exists(td))

    def test_daemon_status_endpoints_include_app_vpn(self):
        class _DummyMgr:
            def status_snapshot(self):
                return {}

        srv = ZD.ThreadingControlServer(("127.0.0.1", 0), ZD.make_handler(_DummyMgr(), "tok123"))
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            for ep in ("/api/app-vpn/status", "/api/status"):
                req = urllib.request.Request(f"http://127.0.0.1:{port}{ep}", headers={"X-Zhora-Token": "tok123"})
                with urllib.request.urlopen(req, timeout=5.0) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(data.get("ok"))
                if ep == "/api/app-vpn/status":
                    self.assertIn("active", data)
                    self.assertIn("proxy_url", data)
                else:
                    self.assertIn("app_vpn", data)
                    self.assertIn("active", data["app_vpn"])
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
