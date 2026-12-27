#!/usr/bin/env python3
"""Unit tests for zhora_diagnostics sanitization, rotation, bundling, submission, and Loki collector."""
from __future__ import annotations

import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import zhora_diagnostics as ZDIAG


def _load_collector():
    path = ROOT / "ops" / "grafana" / "collector.py"
    spec = importlib.util.spec_from_file_location("zhora_grafana_collector", str(path))
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


class DiagnosticsTests(unittest.TestCase):
    def test_sanitize_text_strips_secrets_and_pii_keeps_lan_ip_and_oui(self):
        raw = (
            "key=AIzaSyDummyKeyValue1234567890ABCDEF "
            "oai=sk-proj-abcdefghijklmnopqrstuvwxyz1234 "
            "tg=123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw "
            "vpn=vless://uuid@example.org:443?security=reality#home "
            "path=/Users/john_doe/file.txt win=C:\\Users\\Ivan\\app.log "
            "mail=alice@example.com mac=3c:0b:4f:dd:51:f2 "
            "lan=192.168.0.115 pub=8.8.4.4"
        )
        out = ZDIAG.sanitize_text(raw)
        self.assertNotIn("AIzaSy", out)
        self.assertNotIn("sk-proj-", out)
        self.assertNotIn("AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw", out)
        self.assertNotIn("uuid@example.org", out)
        self.assertIn("vless://***", out)
        self.assertNotIn("john_doe", out)
        self.assertIn("/Users/***", out)
        self.assertNotIn("Ivan", out)
        self.assertIn("C:\\Users\\***", out)
        self.assertNotIn("alice@example.com", out)
        self.assertIn("<email>", out)
        self.assertIn("3c:0b:4f:xx:xx:xx", out)
        self.assertNotIn("dd:51:f2", out)
        self.assertIn("192.168.0.115", out)
        self.assertNotIn("8.8.4.4", out)
        self.assertIn("<public-ip>", out)

    def test_sanitize_payload_masks_secret_keys(self):
        data = {
            "llm": {"api_key": "super-secret-value"},
            "station": {"vpn_config": "vless://abc@host:443"},
            "note": "hello",
        }
        cleaned = ZDIAG.sanitize_payload(data)
        self.assertEqual(cleaned["llm"]["api_key"], "***")
        self.assertEqual(cleaned["station"]["vpn_config"], "***")
        self.assertEqual(cleaned["note"], "hello")

    def test_rotating_jsonl_logger_bounds_disk_usage(self):
        with tempfile.TemporaryDirectory() as td:
            log_path = Path(td) / "events.jsonl"
            logger = ZDIAG.RotatingJsonlLogger(log_path, max_bytes=1024)
            for i in range(40):
                logger.append("provision", "error", f"event #{i} " + ("x" * 120))
            bak = log_path.with_name(log_path.name + ".1")
            self.assertTrue(log_path.is_file())
            self.assertTrue(bak.is_file())
            self.assertLessEqual(log_path.stat().st_size, 1024)
            self.assertLessEqual(bak.stat().st_size, 1024)

    def test_build_diagnostic_bundle_includes_rdnss_steps_and_scrubs(self):
        cfg = {
            "llm": {"api_key": "AIzaSySecretKey1234567890ABCDEFGHIJK"},
            "station": {
                "ip": "192.168.0.115",
                "mac": "3c:0b:4f:dd:51:f2",
                "platform": "yandexmini_2",
                "mode": "standalone",
                "vpn_enabled": True,
                "vpn_config": "vless://secret-id@vpn.example:443?pbk=xyz",
            },
        }
        stand = {
            "mode": "activate",
            "running": True,
            "server_ready": True,
            "dhcp_auto": True,
            "dhcp_active": True,
            "dhcp_discover_seen": True,
            "dhcp_ack_seen": False,
            "rdnss_active": True,
            "rdnss_rs_seen": True,
            "rdnss_ra_sent": 5,
            "rdnss_ipv6_dns_seen": True,
            "tls_cert_rejected": True,
            "tls_cert_reason": "unknown_ca",
            "router_info": {"brand": "keenetic", "auto_dns_supported": False},
            "log_tail": ["[rdnss] RA burst sent", "failed key=AIzaSySecretKey1234567890ABCDEFGHIJK"],
        }
        prov = {
            "state": "error",
            "percent": 35,
            "current_step": "connect",
            "error": "timeout connecting to 192.168.0.115",
            "started_at": 1000,
            "finished_at": 1042,
            "firmware_before": "0.18.1.23.FACTORY",
            "firmware_after": "",
            "steps": [
                {"id": "connect", "status": "error", "detail": "timeout", "duration_ms": 42000},
            ],
            "warnings": [],
            "logs": ["[12:00:00] connecting..."],
        }
        bundle = ZDIAG.build_diagnostic_bundle(
            cfg,
            trigger="provision_error",
            stand_status=stand,
            provision_status=prov,
            inspect_info={"platform": "yandexmini_2", "version_full": "0.18.1.23.FACTORY"},
            recent_logs=[
                {"time": "12:00:01", "level": "info", "text": "private chat text must not leak"},
                {"time": "12:00:02", "level": "error", "text": "llm timeout"},
            ],
            app_version="1.2.3",
            include_station_diag=False,
        )
        dumped = json.dumps(bundle, ensure_ascii=False)
        self.assertEqual(bundle["schema_version"], 1)
        self.assertEqual(bundle["speaker"]["platform"], "yandexmini_2")
        self.assertEqual(bundle["speaker"]["mac_oui"], "3c:0b:4f:xx:xx:xx")
        self.assertEqual(bundle["network"]["station_vpn_protocol"], "vless")
        self.assertEqual(bundle["network"]["router_brand"], "keenetic")
        self.assertTrue(bundle["stand"]["rdnss_rs_seen"])
        self.assertEqual(bundle["stand"]["rdnss_ra_sent"], 5)
        self.assertTrue(bundle["stand"]["rdnss_ipv6_dns_seen"])
        self.assertTrue(bundle["stand"]["tls_cert_rejected"])
        self.assertEqual(bundle["provisioning"]["failed_step"], "connect")
        self.assertEqual(bundle["provisioning"]["firmware_before"], "0.18.1.23.FACTORY")
        self.assertEqual(bundle["provisioning"]["steps"][0]["duration_ms"], 42000)
        self.assertEqual(bundle["runtime"]["error_count"], 1)
        self.assertNotIn("private chat text", dumped)
        self.assertNotIn("AIzaSySecretKey", dumped)
        self.assertNotIn("secret-id", dumped)

    def test_submit_diagnostic_report_success_and_error(self):
        bundle = {"schema_version": 1, "trigger": "manual"}
        with mock.patch.object(ZDIAG, "_post_json", return_value=b'{"ok":true,"report_id":"ZH-AB123"}'):
            res = ZDIAG.submit_diagnostic_report(bundle, user_note="не видит RS", endpoint="https://zhora.pro/api/report")
        self.assertTrue(res["ok"])
        self.assertEqual(res["report_id"], "ZH-AB123")

        with mock.patch.object(ZDIAG, "_post_json", side_effect=OSError("network down")):
            res2 = ZDIAG.submit_diagnostic_report(bundle, endpoint="https://zhora.pro/api/report")
        self.assertFalse(res2["ok"])
        self.assertIn("Не удалось отправить", res2["error"])

    def test_grafana_collector_builds_loki_streams_and_cursor(self):
        col = _load_collector()
        reports = [
            {
                "id": 7,
                "report_id": "ZH-TEST7",
                "created_at": 1766700000,
                "trigger": "provision_error",
                "os": "darwin",
                "speaker_platform": "yandexmini_2",
                "router_brand": "keenetic",
                "provision_state": "error",
                "failed_step": "connect",
                "tls_rejected": True,
                "firmware": "0.18.1.23.FACTORY",
                "app_version": "1.0.0",
                "payload": {"schema_version": 1, "report_id": "ZH-TEST7"},
            }
        ]
        body = col.build_loki_streams(reports)
        self.assertEqual(len(body["streams"]), 1)
        labels = body["streams"][0]["stream"]
        self.assertEqual(labels["app"], "station-zhora")
        self.assertEqual(labels["speaker_platform"], "yandexmini_2")
        self.assertEqual(labels["failed_step"], "connect")
        self.assertEqual(labels["tls_rejected"], "true")
        ts_ns, line, meta = body["streams"][0]["values"][0]
        self.assertEqual(ts_ns, "1766700000000000000")
        self.assertEqual(meta["report_id"], "ZH-TEST7")
        self.assertIn("ZH-TEST7", line)

        with tempfile.TemporaryDirectory() as td:
            cur = Path(td) / "cursor.json"
            self.assertEqual(col.load_cursor(cur), 0)
            col.save_cursor(cur, 42)
            self.assertEqual(col.load_cursor(cur), 42)

        # Verify extended structured metadata fields
        reports_ext = [
            {
                "id": 8,
                "report_id": "ZH-TEST8",
                "created_at": 1766700001,
                "payload": {
                    "schema_version": 1,
                    "report_id": "ZH-TEST8",
                    "includes_conversations": True,
                    "speaker": {
                        "platform": "yandexstation_2",
                        "firmware_before": "0.100.1.0",
                        "post_reset_firmware": "0.18.1.23.factory",
                        "target_ota_version": "0.369.1.46",
                    },
                },
            }
        ]
        _, _, meta_ext = col.build_loki_streams(reports_ext)["streams"][0]["values"][0]
        self.assertEqual(meta_ext["post_reset_firmware"], "0.18.1.23.factory")
        self.assertEqual(meta_ext["ota_target"], "0.369.1.46")
        self.assertEqual(meta_ext["has_conversations"], "true")

    def test_post_json_retries_and_falls_back_to_direct(self):
        import urllib.error

        class _FakeResp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

        calls: list[str] = []

        class _FailOpener:
            def open(self, _req, timeout=15.0):
                calls.append("default")
                raise urllib.error.URLError("proxy broken")

        class _OkOpener:
            def open(self, _req, timeout=15.0):
                calls.append("direct")
                return _FakeResp(b'{"ok":true,"report_id":"ZH-OK999"}')

        with (
            mock.patch.object(ZDIAG.urllib.request, "build_opener", side_effect=[_FailOpener(), _OkOpener()]),
            mock.patch.object(ZDIAG.time, "sleep"),
            mock.patch.object(ZDIAG, "record_event"),
        ):
            raw = ZDIAG._post_json("https://zhora.pro/api/report", b"{}", timeout=5.0)
        self.assertEqual(calls, ["default", "direct"])
        self.assertIn(b"ZH-OK999", raw)

    def test_fit_bundle_to_budget_preserves_firmware_timeline(self):
        timeline = {
            "observed_uas": [{"platform": "yandexmini_2", "version": "0.18.1.23.factory", "is_factory": True, "path": "/generate_204"}],
            "post_reset_firmware": "0.18.1.23.factory",
            "ota_requests": [{"action": "factory_offer", "platform": "yandexmini_2", "current_version": "0.18.1.23.factory", "target_version": "0.369.1.46", "reason": ""}],
            "served_ota_version": "0.369.1.46",
            "upstream_ota_version": "",
            "ota_domains_queried": ["quasar.yandex.net"],
        }
        payload = {
            "schema_version": 1,
            "speaker": {"platform": "yandexmini_2", "firmware_timeline": timeline},
            "network": {"router_brand": "keenetic"},
            "provisioning": {"steps": [{"id": "connect", "status": "ok"}], "log_tail": ["p" * 200] * 80},
            "stand": {
                "log_tail": ["s" * 250] * 150,
                "dns_log_tail": ["d" * 250] * 120,
                "local_log_tail": ["l" * 250] * 80,
            },
            "runtime": {"errors": [{"text": "e" * 200}] * 40, "events_tail": [{"msg": "v" * 250}] * 60},
            "station_log_tail": ["z" * 250] * 60,
            "conversations": [{"user": "u" * 300, "assistant": "a" * 300}] * 25,
        }
        trimmed = ZDIAG._fit_bundle_to_budget(payload, max_bytes=30 * 1024)
        self.assertEqual(trimmed["speaker"]["firmware_timeline"], timeline)
        self.assertEqual(trimmed["provisioning"]["steps"], [{"id": "connect", "status": "ok"}])
        self.assertLessEqual(len(trimmed["conversations"]), 10)
        self.assertLessEqual(len(trimmed["stand"]["dns_log_tail"]), 60)

    def test_build_diagnostic_bundle_opt_in_conversations(self):
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            logs_dir = data_dir / "logs"
            logs_dir.mkdir(parents=True, exist_ok=True)
            (logs_dir / "dialogs.jsonl").write_text(
                json.dumps({"ts": "2026-12-27T12:00:00+00:00", "source": "copilot_station", "user": "мой ключ AIzaSySecretKey1234567890ABCDEF", "assistant": "привет"}) + "\n",
                encoding="utf-8",
            )
            fake_station = {
                "version": "1.0.0",
                "recent_dialogs": [{"ts": "2026-12-27T12:01:00+00:00", "source": "voice", "user": "который час", "assistant": "полдень"}],
                "_station_log_tail": ["[zhora] started"],
            }
            with (
                mock.patch.object(ZDIAG.ZC, "get_data_dir", return_value=data_dir),
                mock.patch.object(ZDIAG, "fetch_station_diag", return_value=dict(fake_station)),
            ):
                b_off = ZDIAG.build_diagnostic_bundle({"station": {}}, include_conversations=False)
            self.assertFalse(b_off["includes_conversations"])
            self.assertNotIn("conversations", b_off)
            self.assertNotIn("recent_dialogs", b_off.get("station_diag") or {})
            self.assertEqual(b_off["station_log_tail"], ["[zhora] started"])

            with (
                mock.patch.object(ZDIAG.ZC, "get_data_dir", return_value=data_dir),
                mock.patch.object(ZDIAG, "fetch_station_diag", return_value=dict(fake_station)),
            ):
                b_on = ZDIAG.build_diagnostic_bundle({"station": {}}, include_conversations=True)
            self.assertTrue(b_on["includes_conversations"])
            self.assertEqual(len(b_on["conversations"]), 2)
            dumped = json.dumps(b_on["conversations"], ensure_ascii=False)
            self.assertIn("который час", dumped)
            self.assertNotIn("AIzaSySecretKey", dumped)


if __name__ == "__main__":
    unittest.main()
