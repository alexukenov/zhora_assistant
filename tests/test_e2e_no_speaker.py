"""Real Electron + live zhora_daemon E2E tests for unconnected-speaker scenarios."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import zhora_config as ZC
import zhora_daemon as ZD

FORBIDDEN_LEAKS = (
    "traceback",
    "winerror",
    "calledprocesserror",
    "attributeerror",
    "keyerror",
    "typeerror",
    "referenceerror",
    "вкладку «колонка»",
)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _electron_bin() -> Path:
    name = "electron.cmd" if os.name == "nt" else "electron"
    return ROOT / "desktop" / "node_modules" / ".bin" / name


class NoSpeakerE2ETests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_data_dir = os.environ.get("ZHORA_DATA_DIR")
        os.environ["ZHORA_DATA_DIR"] = self._tmp.name
        ZC.load_config(force_reload=True)
        cfg = ZC.load_config()
        cfg["station"]["ip"] = ""
        cfg["station"]["mac"] = ""
        cfg["station"]["platform"] = ""
        cfg["llm"]["api_key"] = ""
        ZC.save_config(cfg)

        self.port = _free_port()
        self.token = "e2e-test-token"
        self.manager = ZD.ServiceManager()
        self._orig_pc_bridge_sync = ZD.PC_BRIDGE.sync
        ZD.PC_BRIDGE.sync = lambda _cfg: False
        self._orig_mgr_sync = self.manager.sync_all
        self.manager.sync_all = lambda *_a, **_kw: None
        self.srv = ZD.ThreadingControlServer(
            ("127.0.0.1", self.port),
            ZD.make_handler(self.manager, self.token),
        )
        self._thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self._thread.start()
        self.base_url = f"http://127.0.0.1:{self.port}"

    def tearDown(self):
        try:
            self.srv.shutdown()
            self.srv.server_close()
            self._thread.join(timeout=2)
        except Exception:
            pass
        ZD.PC_BRIDGE.sync = self._orig_pc_bridge_sync
        self.manager.sync_all = self._orig_mgr_sync
        try:
            self.manager.stop_all()
        except Exception:
            pass
        try:
            ZD.PC_BRIDGE.stop()
        except Exception:
            pass
        if self._orig_data_dir is None:
            os.environ.pop("ZHORA_DATA_DIR", None)
        else:
            os.environ["ZHORA_DATA_DIR"] = self._orig_data_dir
        ZC.load_config(force_reload=True)
        self._tmp.cleanup()

    def _req(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(
            self.base_url + path,
            data=data,
            method=method,
            headers={
                "X-Zhora-Token": self.token,
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return resp.status, json.loads(raw)
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", errors="replace")
            try:
                return e.code, json.loads(raw)
            except Exception:
                return e.code, {"ok": False, "error": raw}

    def _assert_clean_response(self, label: str, code: int, payload: dict):
        self.assertLess(code, 500, f"{label} returned HTTP {code}: {payload}")
        serialized = json.dumps(payload, ensure_ascii=False).lower()
        for bad in FORBIDDEN_LEAKS:
            self.assertNotIn(bad, serialized, f"{label} leaked '{bad}': {payload}")

    def test_backend_api_no_speaker_edge_cases(self):
        checks = [
            ("POST", "/api/station/sync-standalone-config", {"ip": ""}),
            ("POST", "/api/provision/inspect", {"ip": ""}),
            ("POST", "/api/provision/rollback", {"ip": ""}),
            ("POST", "/api/provision/start", {"ip": ""}),
            ("POST", "/api/spotify/check-station", {}),
            ("POST", "/api/provision/vpn/test", {"config": "", "ip": ""}),
            ("POST", "/api/provision/vpn/parse", {"config": "not-a-valid-key"}),
            ("GET", "/api/provision/router/status", None),
            ("POST", "/api/provision/router/restore", {"user": "admin", "password": ""}),
            ("GET", "/api/diagnostics/preview?trigger=manual&station_diag=1", None),
            ("POST", "/api/test/llm", {"provider": "gemini", "api_key": ""}),
            ("POST", "/api/test/spotify", {"client_id": "", "client_secret": ""}),
            ("POST", "/api/test/telegram", {"bot_token": ""}),
            ("POST", "/api/test/calendar", {"ics_urls": []}),
            ("POST", "/api/test/tracker", {"org_id": "", "oauth_token": ""}),
            ("POST", "/api/test/gitlab", {"host": "", "token": ""}),
        ]
        empty_disc = {
            "ok": True,
            "devices": [],
            "stations": [],
            "lan_ip": "127.0.0.1",
            "subnet": "127.0.0.0/24",
            "elapsed_ms": 1,
        }
        with patch.object(ZD.ZDISC, "discover_devices", return_value=empty_disc):
            for method, path, body in checks:
                with self.subTest(endpoint=f"{method} {path}"):
                    code, payload = self._req(method, path, body)
                    self._assert_clean_response(f"{method} {path}", code, payload)

    def test_electron_ui_e2e_no_speaker(self):
        ebin = _electron_bin()
        if not ebin.exists():
            self.skipTest(f"Electron binary not found at {ebin}")

        user_data = Path(self._tmp.name) / "electron-userdata"
        env = dict(os.environ)
        env["ZHORA_E2E_URL"] = self.base_url
        env["ZHORA_E2E_TOKEN"] = self.token
        env["ZHORA_E2E_USER_DATA"] = str(user_data)
        env.pop("ELECTRON_RUN_AS_NODE", None)

        empty_disc = {
            "ok": True,
            "devices": [],
            "stations": [],
            "lan_ip": "127.0.0.1",
            "subnet": "127.0.0.0/24",
            "elapsed_ms": 1,
        }
        with patch.object(ZD.ZDISC, "discover_devices", return_value=empty_disc):
            proc = subprocess.run(
                [str(ebin), str(ROOT / "tests" / "e2e" / "e2e_runner.js")],
                cwd=str(ROOT / "desktop"),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=90,
            )
        if proc.returncode != 0:
            self.fail(
                f"Electron E2E failed (rc={proc.returncode})\n"
                f"STDOUT:\n{proc.stdout}\n"
                f"STDERR:\n{proc.stderr}"
            )
        self.assertIn("[E2E] ALL SCENARIOS PASSED", proc.stdout)


if __name__ == "__main__":
    unittest.main()
