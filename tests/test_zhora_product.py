import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import zhora_config as ZC
import zhora_discovery as ZDISC
import zhora_platform as ZP
import zhora_daemon as ZD
import jarvis_gitlab as JG
import morning_digest as MD


class ZhoraConfigTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_env = os.environ.get("ZHORA_DATA_DIR")
        os.environ["ZHORA_DATA_DIR"] = self._tmp.name
        ZC.invalidate_cache()

    def tearDown(self):
        if self._orig_env is None:
            os.environ.pop("ZHORA_DATA_DIR", None)
        else:
            os.environ["ZHORA_DATA_DIR"] = self._orig_env
        ZC.invalidate_cache()
        self._tmp.cleanup()

    def test_save_load_and_deep_merge(self):
        cfg = ZC.load_config()
        cfg["assistant"]["user_name"] = "Макс"
        cfg["llm"]["api_key"] = "AIzaTESTKEY123456789"
        ZC.save_config(cfg)

        loaded = ZC.load_config(force_reload=True)
        self.assertEqual(loaded["assistant"]["user_name"], "Макс")
        self.assertEqual(loaded["llm"]["api_key"], "AIzaTESTKEY123456789")
        self.assertFalse(loaded["tracker"]["enabled"])
        self.assertFalse(loaded["gitlab"]["enabled"])
        self.assertEqual(loaded["gitlab"]["host"], "")

    def test_secret_redaction_masks_tokens_and_ics_param(self):
        cfg = ZC.load_config()
        cfg["llm"]["api_key"] = "AIzaSECRETKEY987654"
        cfg["spotify"]["soloist_key"] = "spak_TESTSOLOISTKEY123456"
        cfg["calendar"]["ics_url"] = "https://cal.example/export?private_token=SUPERSECRETTOKEN&tz=UTC"
        ZC.save_config(cfg)

        line = "error calling with AIzaSECRETKEY987654, spak_TESTSOLOISTKEY123456 and token=SUPERSECRETTOKEN"
        clean = ZC.redact_secrets(line)
        self.assertNotIn("AIzaSECRETKEY987654", clean)
        self.assertNotIn("spak_TESTSOLOISTKEY123456", clean)
        self.assertNotIn("SUPERSECRETTOKEN", clean)
        self.assertIn("***", clean)

    def test_quasar_bridge_config_uses_configured_model_and_llm_default_route(self):
        cfg = ZC.load_config()
        cfg["station"]["mode"] = "pc_bridge"
        cfg["llm"]["model"] = "gemini-test-model"
        cfg["station"]["proxy_port"] = 18787
        ZC.save_config(cfg)

        qb = ZC.generate_quasar_bridge_config(cfg)
        self.assertEqual(qb["llm_model"], "gemini-test-model")
        self.assertTrue(qb["llm_base_url"].endswith(":18787/v1"))
        self.assertEqual(qb["routing"]["default_route"], "llm")
        self.assertTrue(qb["dialogue_context"]["enabled"])

    def test_ssh_cmd_omits_control_master_on_windows(self):
        cfg = ZC.load_config()
        cfg["station"]["ip"] = "192.168.1.50"
        cfg["station"]["ssh_port"] = 2222
        with mock.patch("zhora_config.os.name", "nt"):
            cmd = ZC.build_ssh_cmd("echo OK", cfg=cfg, use_control_master=True)
        joined = " ".join(cmd)
        self.assertNotIn("ControlMaster", joined)
        self.assertIn("root@192.168.1.50", cmd)

    def test_kids_mode_config_and_prompt(self):
        import importlib.util
        import socket

        self.assertFalse(ZC.DEFAULT_CONFIG["assistant"]["kids_mode"])

        cfg = ZC.load_config()
        cfg["assistant"]["kids_mode"] = True
        cfg["assistant"]["allow_profanity_mirror"] = True
        cfg["assistant"]["custom_prompt"] = "Говори короче."
        ZC.save_config(cfg)

        sa = ZC.generate_standalone_config(cfg)
        self.assertTrue(sa["assistant"]["kids_mode"])
        self.assertFalse(sa["assistant"]["allow_profanity_mirror"])

        proxy_path = Path(__file__).resolve().parent.parent / "gemini-proxy.py"
        orig_getaddrinfo = socket.getaddrinfo
        try:
            spec = importlib.util.spec_from_file_location("gemini_proxy_kids_test", proxy_path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
        finally:
            socket.getaddrinfo = orig_getaddrinfo

        p_kids = mod.build_system_prompt(cfg)
        self.assertIn("ДЕТСКИЙ РЕЖИМ", p_kids)
        self.assertNotIn("можешь зеркалить тон", p_kids)
        self.assertIn("приоритет над любыми дополнительными указаниями", p_kids)

        cfg_off = ZC.load_config()
        cfg_off["assistant"]["kids_mode"] = False
        cfg_off["assistant"]["allow_profanity_mirror"] = True
        p_off = mod.build_system_prompt(cfg_off)
        self.assertNotIn("ДЕТСКИЙ РЕЖИМ", p_off)
        self.assertIn("можешь зеркалить тон", p_off)

    def test_station_voice_normalization_maps_unsupported_voices(self):
        expected_male = (
            "ermil", "zahar", "valtz", "anton_samokhvalov",
            "kostya", "zahar:pitch_down", "ermil:pitch_down", "zahar:fast",
        )
        self.assertEqual(ZC.DEFAULT_CONFIG["assistant"]["voice"], "ermil")
        for alias in ("filipp", "dude", "smoky", "robot", "zombie"):
            self.assertEqual(ZC.normalize_station_voice(alias), "ermil", alias)
        for alias in ("kolya", "krosh"):
            self.assertEqual(ZC.normalize_station_voice(alias), "kostya", alias)
        for legacy in ("alena", "oksana", "jane", "omazh", "shitova.us", "unknown_voice"):
            self.assertEqual(ZC.normalize_station_voice(legacy), "ermil", legacy)
        for voice in expected_male:
            self.assertEqual(ZC.normalize_station_voice(voice), voice, voice)

        self.assertEqual(ZC.format_speaker_tag("ermil"), '<speaker voice="ermil">')
        self.assertEqual(ZC.format_speaker_tag("zahar"), '<speaker voice="zahar">')
        self.assertEqual(ZC.format_speaker_tag("zahar:pitch_down"), '<speaker voice="zahar" effect="pitch_down">')
        self.assertEqual(ZC.format_speaker_tag("ermil:pitch_down"), '<speaker voice="ermil" effect="pitch_down">')
        self.assertEqual(ZC.format_speaker_tag("zahar:fast"), '<speaker voice="zahar" speed="1.15">')
        self.assertEqual(ZC.format_speaker_tag("dude"), '<speaker voice="ermil">')

        cfg = ZC.load_config()
        cfg["assistant"]["voice"] = "filipp"
        ZC.save_config(cfg)
        loaded = ZC.load_config(force_reload=True)
        self.assertEqual(loaded["assistant"]["voice"], "ermil")
        sa = ZC.generate_standalone_config(cfg)
        self.assertEqual(sa["assistant"]["voice"], "ermil")

        for legacy in ("alena", "oksana", "jane", "omazh", "shitova.us"):
            cfg["assistant"]["voice"] = legacy
            self.assertEqual(ZC.generate_standalone_config(cfg)["assistant"]["voice"], "ermil", legacy)

        for voice in expected_male:
            cfg["assistant"]["voice"] = voice
            self.assertEqual(ZC.generate_standalone_config(cfg)["assistant"]["voice"], voice, voice)


class ZhoraPlatformAndModulesTest(unittest.TestCase):
    def test_open_url_rejects_non_http_scheme(self):
        res = ZP.open_url("file:///etc/passwd")
        self.assertIn("error", res)

    def test_pc_status_returns_disk_info(self):
        info = ZP.pc_status()
        self.assertIn("platform", info)
        self.assertIn("disk_free", info)

    def test_short_project_name_is_generic(self):
        self.assertEqual(MD.short_project_name("Alpha // Beta"), "📁 Alpha")
        self.assertEqual(MD.short_project_name(""), "Без проекта")

    def test_gitlab_uses_config_host_without_hardcoded_corp_projects(self):
        with mock.patch.dict(os.environ, {"ZHORA_DATA_DIR": tempfile.mkdtemp()}):
            ZC.invalidate_cache()
            self.assertEqual(JG._get_host(), "")
            self.assertEqual(JG._get_token(), "")

    def test_log_buffer_redacts_secrets(self):
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {"ZHORA_DATA_DIR": td}):
            ZC.invalidate_cache()
            cfg = ZC.load_config()
            cfg["telegram_bot"]["bot_token"] = "123456:VERYSECRETTOKEN"
            ZC.save_config(cfg)
            buf = ZD.LogBuffer()
            buf.append("bot call 123456:VERYSECRETTOKEN failed")
            entries = buf.get()
            self.assertEqual(len(entries), 1)
            self.assertNotIn("VERYSECRETTOKEN", entries[0]["text"])
            self.assertIn("***", entries[0]["text"])

    def test_geo_search_open_meteo_and_offline_fallback(self):
        import io
        import urllib.error
        import urllib.parse

        captured_urls = []

        class _FakeResp:
            def __init__(self, payload: dict):
                self._buf = json.dumps(payload).encode("utf-8")

            def read(self):
                return self._buf

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def _fake_open_ekb(req, timeout=4.0):
            captured_urls.append(req.full_url)
            return _FakeResp({
                "results": [
                    {
                        "name": "Екатеринбург",
                        "admin1": "Свердловская область",
                        "country": "Россия",
                        "country_code": "ru",
                        "timezone": "Asia/Yekaterinburg",
                        "latitude": 56.85,
                        "longitude": 60.61,
                    },
                    {
                        # duplicate with same key should be deduped
                        "name": "Екатеринбург",
                        "admin1": "Свердловская область",
                        "country": "Россия",
                        "country_code": "RU",
                        "timezone": "Asia/Yekaterinburg",
                    },
                ]
            })

        with mock.patch("zhora_daemon.ZAPPVPN.open_url", side_effect=_fake_open_ekb):
            res = ZD.search_cities("Екб")
        self.assertTrue(res["ok"])
        self.assertFalse(res["offline"])
        self.assertEqual(len(res["results"]), 1)
        self.assertEqual(res["results"][0]["name"], "Екатеринбург")
        self.assertEqual(res["results"][0]["country_code"], "RU")
        self.assertEqual(res["results"][0]["timezone"], "Asia/Yekaterinburg")
        self.assertIn(urllib.parse.quote("Екатеринбург"), captured_urls[0])

        with mock.patch("zhora_daemon.ZAPPVPN.open_url", return_value=_FakeResp({})):
            res_bad = ZD.search_cities("Жопа")
        self.assertTrue(res_bad["ok"])
        self.assertFalse(res_bad["offline"])
        self.assertEqual(res_bad["results"], [])

        with mock.patch("zhora_daemon.ZAPPVPN.open_url", side_effect=urllib.error.URLError("offline")):
            res_off = ZD.search_cities("Казан")
            res_off_bad = ZD.search_cities("Жопа")
        self.assertTrue(res_off["offline"])
        self.assertTrue(any(c["name"] == "Казань" for c in res_off["results"]))
        self.assertTrue(res_off_bad["offline"])
        self.assertEqual(res_off_bad["results"], [])

    def test_tracker_auto_detects_org_vs_cloud(self):
        seen_headers = []

        def _fake_http(url, headers=None, timeout=8.0):
            seen_headers.append(dict(headers or {}))
            if "X-Cloud-Org-ID" in (headers or {}):
                return 200, {"display": "Егор"}
            return 403, {"error": "forbidden"}

        with mock.patch("zhora_daemon._http_json", side_effect=_fake_http):
            res_cloud = ZD.test_tracker({"oauth_token": "y0_tok", "org_id": "bpf123abc"})
        self.assertTrue(res_cloud["ok"])
        self.assertEqual(res_cloud["org_type"], "cloud")
        self.assertEqual(res_cloud["display"], "Егор")
        self.assertIn("X-Cloud-Org-ID", seen_headers[0])

        seen_headers.clear()
        with mock.patch("zhora_daemon._http_json", side_effect=_fake_http):
            res_fallback = ZD.test_tracker({"oauth_token": "y0_tok", "org_id": "123456"})
        self.assertTrue(res_fallback["ok"])
        self.assertEqual(res_fallback["org_type"], "cloud")
        self.assertIn("X-Org-ID", seen_headers[0])
        self.assertIn("X-Cloud-Org-ID", seen_headers[1])

        def _fake_org_ok(url, headers=None, timeout=8.0):
            if "X-Org-ID" in (headers or {}):
                return 200, {"login": "egor"}
            return 403, {}

        with mock.patch("zhora_daemon._http_json", side_effect=_fake_org_ok):
            res_org = ZD.test_tracker({"oauth_token": "y0_tok", "org_id": "987654"})
        self.assertTrue(res_org["ok"])
        self.assertEqual(res_org["org_type"], "org")
        self.assertEqual(res_org["display"], "egor")

    def test_gitlab_direct_lan_fallback_and_friendly_errors(self):
        import urllib.error

        # 1. Direct LAN succeeds on first try
        with mock.patch("zhora_daemon._http_json_direct_lan", return_value=(200, {"username": "dev"})) as m_dir, \
                mock.patch("zhora_daemon._http_json") as m_px:
            res = ZD.test_gitlab({"host": "gitlab.example.com", "token": "glpat-TEST123"})
        self.assertTrue(res["ok"])
        self.assertEqual(res["username"], "dev")
        m_dir.assert_called_once()
        m_px.assert_not_called()

        # 2. Direct LAN times out -> falls back to default/proxy
        with mock.patch("zhora_daemon._http_json_direct_lan", side_effect=TimeoutError("timed out")), \
                mock.patch("zhora_daemon._http_json", return_value=(200, {"username": "proxyuser"})):
            res2 = ZD.test_gitlab({"host": "gitlab.example.com", "token": "glpat-TEST123"})
        self.assertTrue(res2["ok"])
        self.assertEqual(res2["username"], "proxyuser")

        # 3. Both time out -> friendly Russian error, no URLError jargon, timeout=True
        with mock.patch("zhora_daemon._http_json_direct_lan", side_effect=urllib.error.URLError(TimeoutError("handshake timed out"))), \
                mock.patch("zhora_daemon._http_json", side_effect=urllib.error.URLError(TimeoutError("handshake timed out"))):
            res3 = ZD.test_gitlab({"host": "gitlab.example.com", "token": "glpat-TEST123"})
        self.assertFalse(res3["ok"])
        self.assertTrue(res3.get("timeout"))
        self.assertNotIn("URLError", res3["error"])


class ZhoraDiscoveryTest(unittest.TestCase):
    def test_mdns_parser_handles_compression_txt_and_a_record(self):
        import socket, struct
        # Build synthetic response: PTR _yandexio._tcp.local -> mini._yandexio._tcp.local, TXT platform=yandexmini_2, A 192.168.1.50
        hdr = struct.pack(">HHHHHH", 0, 0x8400, 0, 3, 0, 0)
        svc_name = ZDISC.encode_dns_name("_yandexio._tcp.local")
        svc_off = len(hdr)
        ptr_rdata = b"\x04mini" + struct.pack(">H", 0xC000 | svc_off)
        rr_ptr = svc_name + struct.pack(">HHIH", 12, 1, 120, len(ptr_rdata)) + ptr_rdata
        txt_item = b"platform=yandexmini_2"
        txt_rdata = bytes([len(txt_item)]) + txt_item
        rr_txt = struct.pack(">H", 0xC000 | svc_off) + struct.pack(">HHIH", 16, 1, 120, len(txt_rdata)) + txt_rdata
        rr_a = struct.pack(">H", 0xC000 | svc_off) + struct.pack(">HHIH", 1, 1, 120, 4) + socket.inet_aton("192.168.1.50")
        parsed = ZDISC.parse_mdns_packet(hdr + rr_ptr + rr_txt + rr_a)
        self.assertIn("_yandexio._tcp.local", parsed["services"])
        self.assertEqual(parsed["txt"].get("platform"), "yandexmini_2")
        self.assertIn("192.168.1.50", parsed["ips"])

    def test_arp_parser_filters_multicast_broadcast_incomplete_and_own_ip(self):
        sample = "\n".join([
            "router.local (192.168.1.1) at aa:bb:cc:dd:ee:01 on en0",
            "? (192.168.1.2) at (incomplete) on en1 ifscope [ethernet]",
            "? (192.168.1.50) at aa:bb:cc:dd:ee:02 on en0",
            "? (192.168.1.100) at aa:bb:cc:dd:ee:03 on en0",
            "? (192.168.1.255) at ff:ff:ff:ff:ff:ff on en0",
            "? (224.0.0.251) at 01:00:5e:00:00:fb on en0",
            "  192.168.1.77          00-11-22-33-44-55     dynamic",
            "  192.168.1.88          00-00-00-00-00-00     invalid",
        ])
        res = ZDISC.parse_arp_output(sample, own_ip="192.168.1.100")
        self.assertEqual(res["192.168.1.1"], "router")
        self.assertEqual(res["192.168.1.50"], "")
        self.assertEqual(res["192.168.1.77"], "")
        self.assertNotIn("192.168.1.2", res)
        self.assertNotIn("192.168.1.88", res)
        self.assertNotIn("192.168.1.100", res)
        self.assertNotIn("192.168.1.255", res)
        self.assertNotIn("224.0.0.251", res)

    def test_arp_parser_skips_windows_vpn_interface_and_blank_mac(self):
        sample = "\n".join([
            "Interface: 192.168.0.50 --- 0xa",
            "  Internet Address      Physical Address      Type",
            "  192.168.0.1           04-ba-d6-4b-e6-fe     dynamic",
            "  192.168.0.115         3c-0b-4f-dd-51-f2     dynamic",
            "  192.168.0.200                               dynamic",
            "Interface: 172.19.0.1 --- 0x2d",
            "  Internet Address      Physical Address      Type",
            "  192.168.0.2                                 dynamic",
            "  192.168.0.3                                 dynamic",
            "  8.8.8.8                                     dynamic",
        ])
        hosts, macs = ZDISC.parse_arp_output_with_mac(sample, own_ip="192.168.0.50")
        self.assertEqual(set(hosts.keys()), {"192.168.0.1", "192.168.0.115"})
        self.assertEqual(macs["192.168.0.115"], "3c:0b:4f:dd:51:f2")
        self.assertNotIn("192.168.0.2", hosts)
        self.assertNotIn("192.168.0.200", hosts)

    def test_discover_devices_filters_vpn_phantom_port_scan_flood(self):
        from unittest import mock

        phantom_scan = {f"192.168.0.{i}": [1961, 2222] for i in range(2, 202)}
        phantom_scan["192.168.0.115"] = [1961]
        real_mdns = {
            "192.168.0.115": {
                "ip": "192.168.0.115",
                "platform": "yandexmini_2",
                "services": {"_yandexio._tcp.local"},
                "hosts": set(),
                "sources": {"mdns"},
            }
        }
        with (
            mock.patch.object(ZDISC.os, "name", "nt"),
            mock.patch.object(ZDISC.ZC, "detect_lan_ip", return_value="192.168.0.50"),
            mock.patch.object(ZDISC, "_discover_mdns", return_value=real_mdns),
            mock.patch.object(ZDISC, "_discover_macos_dnssd", return_value={}),
            mock.patch.object(ZDISC, "_scan_subnet", return_value=(phantom_scan, 0, 600)),
            mock.patch.object(
                ZDISC,
                "_read_arp_table_with_mac",
                return_value=({"192.168.0.115": "", "192.168.0.1": ""}, {"192.168.0.115": "3c:0b:4f:dd:51:f2", "192.168.0.1": "04:ba:d6:4b:e6:fe"}),
            ),
            mock.patch.object(ZDISC, "_check_port", return_value=False),
        ):
            res = ZDISC.discover_devices(timeout=0.1, scan_subnet=True)
        self.assertEqual(len(res["stations"]), 1)
        self.assertEqual(res["stations"][0]["ip"], "192.168.0.115")
        self.assertEqual(res["stations"][0]["platform"], "yandexmini_2")
        self.assertEqual(len(res["others"]), 1)

    def test_dnssd_lookup_parser_extracts_host_port_and_platform(self):
        sample = "\n".join([
            "Lookup YandexIOReceiver-TEST._yandexio._tcp.local.",
            "18:33:13.507  YandexIOReceiver-TEST._yandexio._tcp.local. can be reached at yandexmini-2-test.local.:1961 (interface 15)",
            " deviceId=TEST platform=yandexmini_2 cluster=yes",
        ])
        info = ZDISC.parse_dnssd_lookup(sample)
        self.assertEqual(info["hostname"], "yandexmini-2-test.local")
        self.assertEqual(info["port"], 1961)
        self.assertEqual(info["txt"]["platform"], "yandexmini_2")

    def test_friendly_service_error_explains_port_conflict(self):
        err = OSError(48, "Address already in use")
        msg = ZD._friendly_service_error("llm_proxy", err, 8787)
        self.assertIn("8787", msg)
        self.assertIn("уже занят", msg)

    def test_discover_devices_sorts_stations_first_and_ssh_ready_top(self):
        with mock.patch.object(ZDISC.ZC, "detect_lan_ip", return_value="192.168.1.100"), \
             mock.patch.object(ZDISC, "_discover_mdns", return_value={
                 "192.168.1.50": {"ip": "192.168.1.50", "platform": "yandexmini_2", "services": {"_yandexio._tcp.local"}, "hosts": set(), "sources": {"mdns"}},
             }), \
             mock.patch.object(ZDISC, "_discover_macos_dnssd", return_value={}), \
             mock.patch.object(ZDISC, "_scan_subnet", return_value=({
                 "192.168.1.50": [1961, 2222],
                 "192.168.1.60": [1961],
             }, 0, 100)), \
             mock.patch.object(ZDISC, "_read_arp_table_with_mac", return_value=({"192.168.1.1": "router"}, {"192.168.1.50": "3c:0b:4f:dd:51:f2"})), \
             mock.patch.object(ZDISC, "_check_port", return_value=False):
            out = ZDISC.discover_devices(timeout=0.1, scan_subnet=True)
        self.assertTrue(out["ok"])
        self.assertFalse(out["permission_blocked"])
        self.assertEqual([s["ip"] for s in out["stations"]], ["192.168.1.50", "192.168.1.60"])
        self.assertEqual(out["stations"][0]["name"], "Яндекс Станция Мини 2")
        self.assertTrue(out["stations"][0]["ssh_ready"])
        self.assertFalse(out["stations"][1]["ssh_ready"])
        self.assertEqual([o["ip"] for o in out["others"]], ["192.168.1.1"])

    def test_station_name_maps_all_supported_platforms(self):
        expected = {
            "yandexmicro": "Яндекс Станция Лайт",
            "plum": "Яндекс Станция Лайт 2",
            "yandexmicro_2": "Яндекс Станция Лайт 2",
            "yandexmini": "Яндекс Станция Мини",
            "yandexmini_2": "Яндекс Станция Мини 2",
            "bergamot": "Яндекс Станция Мини 3",
            "yandexmini_3": "Яндекс Станция Мини 3",
            "pickle": "Яндекс Станция Мини 3 Про",
            "yandexmidi": "Яндекс Станция 2",
            "cucumber": "Яндекс Станция Миди",
            "orion": "Яндекс Станция 3",
            "yandexstation": "Яндекс Станция (1-е поколение)",
            "yandexstation_2": "Яндекс Станция Макс",
            "chiron": "Яндекс Станция Дуо Макс",
            "mango": "Яндекс Станция Стрит",
        }
        for platform, label in expected.items():
            with self.subTest(platform=platform):
                self.assertEqual(ZDISC._station_name(platform, ""), label)


class StandaloneConfigTest(unittest.TestCase):
    def test_quasar_bridge_config_uses_loopback_for_standalone(self):
        cfg = json.loads(json.dumps(ZC.DEFAULT_CONFIG))
        cfg["station"]["ip"] = "192.0.2.50"
        cfg["station"]["mode"] = "standalone"
        qb = ZC.generate_quasar_bridge_config(cfg)
        self.assertEqual(qb["llm_base_url"], "http://127.0.0.1:8787/v1")

        cfg["station"]["mode"] = "pc_bridge"
        qb_pc = ZC.generate_quasar_bridge_config(cfg)
        self.assertIn("/v1", qb_pc["llm_base_url"])
        self.assertNotEqual(qb_pc["llm_base_url"], "http://127.0.0.1:8787/v1")

    def test_generate_standalone_config_and_redact_vpn(self):
        cfg = json.loads(json.dumps(ZC.DEFAULT_CONFIG))
        vpn_uri = "vless://11111111-2222-3333-4444-555555555555@example.com:443?security=reality&pbk=ABC#MyNode"
        cfg["station"]["mode"] = "standalone"
        cfg["station"]["vpn_enabled"] = True
        cfg["station"]["vpn_config"] = vpn_uri
        cfg["llm"]["api_key"] = "AIzaTESTKEY123456789"
        cfg["tracker"] = {"enabled": True, "oauth_token": "tr-secret", "org_id": "12345", "org_type": "org", "default_queue": "PROJ"}
        cfg["gitlab"] = {"enabled": True, "host": "gitlab.example.com", "token": "gl-secret", "projects": [{"id": 7, "name": "Demo", "path": "grp/demo", "aliases": ["демо"]}]}
        cfg["calendar"] = {"enabled": True, "ics_url": "https://cal.example.com/feed.ics", "user_email_hint": "me@example.com"}
        cfg["llm"]["fallback_models"] = ["gemini-2.5-flash-lite", "gemini-3.5-flash-lite", "gemini-3.5-flash"]
        sa = ZC.generate_standalone_config(cfg)
        self.assertEqual(sa["listen"], "127.0.0.1:8787")
        self.assertTrue(sa["vpn"]["enabled"])
        self.assertEqual(sa["vpn"]["config"], vpn_uri)
        self.assertEqual(sa["vpn"]["proxy_listen"], "127.0.0.1:10808")
        self.assertTrue(sa["tracker"]["enabled"])
        self.assertEqual(sa["tracker"]["default_queue"], "PROJ")
        self.assertEqual(sa["tracker"]["daily_hours"], 8)
        self.assertTrue(sa["gitlab"]["enabled"])
        self.assertEqual(sa["gitlab"]["projects"][0]["id"], 7)
        self.assertTrue(sa["calendar"]["enabled"])
        fbs = sa["llm"]["fallback_models"]
        self.assertIn("gemini-flash-lite-latest", fbs)
        self.assertIn("gemini-3.1-flash-lite-preview", fbs)
        self.assertNotIn("gemini-2.5-flash-lite", fbs)
        self.assertNotIn("gemini-2.5-flash", fbs)
        self.assertLess(fbs.index("gemini-flash-lite-latest"), fbs.index("gemini-3.5-flash-lite"))
        self.assertLess(fbs.index("gemini-3.1-flash-lite-preview"), fbs.index("gemini-3.5-flash-lite"))
        self.assertLess(fbs.index("gemini-3.1-flash-lite-preview"), fbs.index("gemini-3.5-flash"))

        redacted = ZC.redact_secrets(f"err={vpn_uri} PrivateKey = SECRETPRIVKEY==", cfg)
        self.assertNotIn("11111111-2222-3333-4444-555555555555", redacted)
        self.assertNotIn("SECRETPRIVKEY==", redacted)

    def test_daemon_disables_pc_tg_bot_in_standalone_mode(self):
        import zhora_daemon as ZD

        mgr = ZD.ServiceManager()
        cfg = json.loads(json.dumps(ZC.DEFAULT_CONFIG))
        cfg["telegram_bot"] = {"enabled": True, "bot_token": "123:abc", "chat_id": "42"}
        cfg["station"]["mode"] = "standalone"
        self.assertFalse(mgr.should_run("tg_voice_bot", cfg))
        cfg["station"]["mode"] = "pc_bridge"
        self.assertTrue(mgr.should_run("tg_voice_bot", cfg))

    def test_spotify_oauth_secret_redaction_and_pkce_url(self):
        import urllib.parse
        import zhora_daemon as ZD

        cfg = json.loads(json.dumps(ZC.DEFAULT_CONFIG))
        cfg["spotify"]["enabled"] = True
        cfg["spotify"]["client_id"] = "cid-123"
        cfg["spotify"]["client_secret"] = "csec-123"
        cfg["spotify"]["refresh_token"] = "rt-SUPERSECRET-TOKEN-999"
        cfg["spotify"]["account_name"] = "Alex"

        self.assertIn(("spotify", "refresh_token"), ZC._SECRET_PATHS)
        redacted = ZC.redact_secrets("tok=rt-SUPERSECRET-TOKEN-999", cfg)
        self.assertNotIn("rt-SUPERSECRET-TOKEN-999", redacted)

        sa = ZC.generate_standalone_config(cfg)
        self.assertEqual(sa["spotify"]["refresh_token"], "rt-SUPERSECRET-TOKEN-999")

        auth_url = ZD.build_spotify_auth_url("cid-123", "st-abc", "chal-xyz")
        parsed = urllib.parse.urlparse(auth_url)
        qs = urllib.parse.parse_qs(parsed.query)
        self.assertEqual(parsed.netloc, "accounts.spotify.com")
        self.assertEqual(qs["redirect_uri"], ["http://127.0.0.1:8888/callback"])
        self.assertEqual(qs["code_challenge_method"], ["S256"])
        self.assertEqual(qs["code_challenge"], ["chal-xyz"])
        self.assertEqual(qs["state"], ["st-abc"])
        self.assertIn("user-library-read", qs["scope"][0])
        self.assertIn("user-top-read", qs["scope"][0])

    def test_update_config_and_oauth_disconnect_preserve_other_sections(self):
        import zhora_daemon as ZD

        with tempfile.TemporaryDirectory() as tmp:
            old_dir = os.environ.get("ZHORA_DATA_DIR")
            os.environ["ZHORA_DATA_DIR"] = tmp
            ZC.invalidate_cache()
            try:
                base = json.loads(json.dumps(ZC.DEFAULT_CONFIG))
                base["station"]["ip"] = "192.0.2.77"
                base["station"]["mode"] = "standalone"
                base["llm"]["api_key"] = "AIzaKEEPME123456"
                base["spotify"]["enabled"] = True
                base["spotify"]["client_id"] = "cid-keep"
                base["spotify"]["client_secret"] = "csec-keep"
                base["spotify"]["soloist_key"] = "solo-keep"
                ZC.save_config(base)

                ZC.update_config({"spotify": {"refresh_token": "rt-new-123", "account_name": "Tester"}})
                after_login = ZC.load_config(force_reload=True)
                self.assertEqual(after_login["station"]["ip"], "192.0.2.77")
                self.assertEqual(after_login["station"]["mode"], "standalone")
                self.assertEqual(after_login["llm"]["api_key"], "AIzaKEEPME123456")
                self.assertEqual(after_login["spotify"]["soloist_key"], "solo-keep")
                self.assertEqual(after_login["spotify"]["refresh_token"], "rt-new-123")
                self.assertEqual(after_login["spotify"]["account_name"], "Tester")

                flow = ZD._SpotifyOAuthFlow()
                flow.disconnect()
                after_disc = ZC.load_config(force_reload=True)
                self.assertEqual(after_disc["station"]["ip"], "192.0.2.77")
                self.assertEqual(after_disc["station"]["mode"], "standalone")
                self.assertEqual(after_disc["llm"]["api_key"], "AIzaKEEPME123456")
                self.assertEqual(after_disc["spotify"]["soloist_key"], "solo-keep")
                self.assertEqual(after_disc["spotify"]["client_id"], "cid-keep")
                self.assertEqual(after_disc["spotify"]["refresh_token"], "")
                self.assertEqual(after_disc["spotify"]["account_name"], "")
            finally:
                if old_dir is None:
                    os.environ.pop("ZHORA_DATA_DIR", None)
                else:
                    os.environ["ZHORA_DATA_DIR"] = old_dir
                ZC.invalidate_cache()

    def test_merge_standalone_config_into_local_preserves_local_pc_fields_and_updates_station_settings(self):
        local_cfg = json.loads(json.dumps(ZC.DEFAULT_CONFIG))
        local_cfg["assistant"]["voice"] = "zahar:fast"
        local_cfg["assistant"]["kids_mode"] = False
        local_cfg["station"]["ip"] = "192.0.2.115"
        local_cfg["station"]["ssh_port"] = 2222
        local_cfg["station"]["ssh_user"] = "root"
        local_cfg["station"]["ssh_key_path"] = "/local/mac/id_ed25519"
        local_cfg["station"]["proxy_port"] = 8787
        local_cfg["station"]["vpn_enabled"] = False
        local_cfg["station"]["vpn_config"] = ""
        local_cfg["pc_control"]["bridge_port"] = 19999
        local_cfg["pc_control"]["bridge_token"] = "local-pc-secret"
        local_cfg["pc_control"]["bookmarks"] = [{"name": "Home", "url": "https://example.com"}]
        local_cfg["spotify"]["refresh_token"] = "old-rt"
        local_cfg["spotify"]["account_name"] = "OldUser"
        local_cfg["telegram_bot"]["voice_bot_enabled"] = False

        sa_cfg = {
            "assistant": {
                "name": "Жора",
                "user_name": "Алекс",
                "city": "Екатеринбург",
                "timezone": "Asia/Yekaterinburg",
                "voice": "ermil",
                "persona_style": "witty",
                "kids_mode": True,
                "allow_profanity_mirror": True,
                "custom_prompt": "Короче отвечай",
            },
            "llm": {
                "provider": "gemini",
                "api_key": "AIzaSTATIONKEY123456",
                "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
                "model": "gemini-3.1-flash-lite",
                "fallback_models": ["gemini-3-flash-preview"],
                "force_ipv4": True,
            },
            "spotify": {
                "enabled": True,
                "client_id": "sp-cid",
                "client_secret": "sp-sec",
                "refresh_token": "new-rt",
            },
            "calendar": {
                "enabled": True,
                "ics_url": "https://cal.example.com/a.ics",
                "ics_urls": [{"name": "Работа", "url": "https://cal.example.com/a.ics"}],
                "remind_leads": [15, 5],
                "quiet_start": "23:00",
                "quiet_end": "08:00",
                "speak_reminders": False,
            },
            "reminders": {
                "default_lead_minutes": 15,
                "speak_reminders": False,
            },
            "telegram_bot": {
                "enabled": True,
                "bot_token": "123:abc",
                "chat_id": "999",
            },
            "vpn": {
                "enabled": True,
                "config": "vless://11111111-2222-3333-4444-555555555555@vpn.example.com:443#N",
                "fallback_configs": ["vless://aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee@vpn2.example.com:443#N2"],
            },
            "pc_control": {
                "enabled": True,
                "host": "192.0.2.99",
                "port": 18791,
                "token": "windows-pc-token",
            },
        }
        merged, changed = ZC.merge_standalone_config_into_local(local_cfg, sa_cfg, soloist_key="sol-live-key")
        self.assertEqual(merged["assistant"]["voice"], "ermil")
        self.assertEqual(merged["assistant"]["city"], "Екатеринбург")
        self.assertTrue(merged["assistant"]["kids_mode"])
        self.assertFalse(merged["assistant"]["allow_profanity_mirror"])
        self.assertEqual(merged["llm"]["api_key"], "AIzaSTATIONKEY123456")
        self.assertEqual(merged["spotify"]["soloist_key"], "sol-live-key")
        self.assertEqual(merged["spotify"]["refresh_token"], "new-rt")
        self.assertEqual(merged["spotify"]["account_name"], "")
        self.assertEqual(merged["calendar"]["ics_urls"], [{"name": "Работа", "url": "https://cal.example.com/a.ics"}])
        self.assertEqual(merged["reminders"]["default_lead_minutes"], 15)
        self.assertFalse(merged["reminders"]["speak_reminders"])
        self.assertFalse(merged["telegram_bot"]["voice_bot_enabled"])
        self.assertTrue(merged["station"]["vpn_enabled"])
        self.assertTrue(merged["station"]["vpn_config"].startswith("vless://11111111"))
        # PC-local fields must remain untouched.
        self.assertEqual(merged["station"]["ip"], "192.0.2.115")
        self.assertEqual(merged["station"]["ssh_key_path"], "/local/mac/id_ed25519")
        self.assertEqual(merged["pc_control"]["bridge_port"], 19999)
        self.assertEqual(merged["pc_control"]["bridge_token"], "local-pc-secret")
        self.assertEqual(merged["pc_control"]["bookmarks"], [{"name": "Home", "url": "https://example.com"}])
        self.assertTrue(merged["pc_control"]["enabled"])
        for sec in ("assistant", "llm", "spotify", "calendar", "reminders", "telegram_bot", "station"):
            self.assertIn(sec, changed)

    def test_wakeword_sensitivity_and_duck_volume_pct_config_helpers(self):
        # Threshold mapping: 60 -> balanced 0.45 / 0.29, 30 -> 0.69 / 0.45, 10 -> 0.85, 100 -> 0.32
        self.assertEqual(ZC.wakeword_thresholds_for_sensitivity(60, "zhora_only"), ("0.99:0.45", "0.99:0.29"))
        self.assertEqual(ZC.wakeword_thresholds_for_sensitivity(60, "zhora_and_alisa"), ("0.65:0.45", "0.42:0.29"))
        self.assertEqual(ZC.wakeword_thresholds_for_sensitivity(30, "zhora_only"), ("0.99:0.69", "0.99:0.45"))
        self.assertEqual(ZC.wakeword_thresholds_for_sensitivity(10, "zhora_only")[0], "0.99:0.85")
        self.assertEqual(ZC.wakeword_thresholds_for_sensitivity(100, "zhora_only")[0], "0.99:0.32")

        # Inverse mapping round-trip
        self.assertEqual(ZC.sensitivity_from_wakeword_thresholds("0.99:0.45"), 60)
        self.assertEqual(ZC.sensitivity_from_wakeword_thresholds("0.99:0.69"), 30)
        self.assertEqual(ZC.sensitivity_from_wakeword_thresholds("0.99:0.85"), 10)
        self.assertEqual(ZC.sensitivity_from_wakeword_thresholds("0.99:0.32"), 100)
        self.assertIsNone(ZC.sensitivity_from_wakeword_thresholds("invalid"))

        # generate_standalone_config + generate_quasar_bridge_config + merge_standalone_config_into_local
        cfg = json.loads(json.dumps(ZC.DEFAULT_CONFIG))
        self.assertEqual(cfg["assistant"]["wakeword_sensitivity"], 60)
        self.assertTrue(cfg["assistant"]["listen_after_reply"])
        self.assertEqual(cfg["spotify"]["duck_volume_pct"], 50)
        cfg["assistant"]["wakeword_sensitivity"] = 80
        cfg["assistant"]["listen_after_reply"] = False
        cfg["spotify"]["duck_volume_pct"] = 65
        sa = ZC.generate_standalone_config(cfg)
        self.assertEqual(sa["assistant"]["wakeword_sensitivity"], 80)
        self.assertFalse(sa["assistant"]["listen_after_reply"])
        self.assertEqual(sa["spotify"]["duck_volume_pct"], 65)

        qb = ZC.generate_quasar_bridge_config(cfg)
        self.assertFalse(qb["listen_after_reply"])
        self.assertEqual(qb["conversation_log"]["max_size_mb"], 1)

        local = json.loads(json.dumps(ZC.DEFAULT_CONFIG))
        merged, changed = ZC.merge_standalone_config_into_local(local, sa, wakeword_sensitivity=90)
        # Live flags.txt value (90) takes precedence over config.json (80)
        self.assertEqual(merged["assistant"]["wakeword_sensitivity"], 90)
        self.assertFalse(merged["assistant"]["listen_after_reply"])
        self.assertEqual(merged["spotify"]["duck_volume_pct"], 65)
        self.assertIn("assistant", changed)
        self.assertIn("spotify", changed)

        # Clamping
        self.assertEqual(ZC.normalize_duck_volume_pct(5), 15)
        self.assertEqual(ZC.normalize_duck_volume_pct(150), 100)
        self.assertEqual(ZC.normalize_wakeword_sensitivity(1), 10)
        self.assertEqual(ZC.normalize_wakeword_sensitivity(200), 100)

    def test_yandex_music_routing_redaction_and_auth_save(self):
        import zhora_daemon as ZD

        # 1. Neither Spotify nor Smart Yandex Music -> native_yandex_music rule added
        cfg_plain = json.loads(json.dumps(ZC.DEFAULT_CONFIG))
        qb_plain = ZC.generate_quasar_bridge_config(cfg_plain)
        rule_names_plain = [r["name"] for r in qb_plain["routing"]["rules"]]
        self.assertIn("native_yandex_music", rule_names_plain)

        # 2. Spotify enabled -> no native_yandex_music intercept
        cfg_sp = json.loads(json.dumps(ZC.DEFAULT_CONFIG))
        cfg_sp["spotify"]["enabled"] = True
        qb_sp = ZC.generate_quasar_bridge_config(cfg_sp)
        self.assertNotIn("native_yandex_music", [r["name"] for r in qb_sp["routing"]["rules"]])

        # 3. Smart Yandex Music enabled with oauth_token -> no native_yandex_music intercept
        cfg_ym = json.loads(json.dumps(ZC.DEFAULT_CONFIG))
        cfg_ym["yandex_music"] = {
            "enabled": True,
            "oauth_token": "ym-SUPERSECRET-TOKEN-123",
            "session_cookie": "Session_id=SECRETCOOKIE999",
            "user_id": "77",
            "account_name": "Tester",
            "device_id": "dev-1",
            "device_platform": "yandexmini_2",
        }
        qb_ym = ZC.generate_quasar_bridge_config(cfg_ym)
        self.assertNotIn("native_yandex_music", [r["name"] for r in qb_ym["routing"]["rules"]])

        # 4. Secrets redacted and standalone config propagated
        clean = ZC.redact_secrets("tok=ym-SUPERSECRET-TOKEN-123 cookie=Session_id=SECRETCOOKIE999", cfg_ym)
        self.assertNotIn("ym-SUPERSECRET-TOKEN-123", clean)
        self.assertNotIn("SECRETCOOKIE999", clean)
        sa = ZC.generate_standalone_config(cfg_ym)
        self.assertTrue(sa["yandex_music"]["enabled"])
        self.assertEqual(sa["yandex_music"]["oauth_token"], "ym-SUPERSECRET-TOKEN-123")
        self.assertEqual(sa["yandex_music"]["device_id"], "dev-1")

        # 5. verify_and_save_yandex_music_auth persists config & disables spotify
        class _FakeResp:
            def __init__(self, payload: dict):
                self._buf = json.dumps(payload).encode("utf-8")

            def read(self):
                return self._buf

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def _fake_urlopen(req, timeout=6.0):
            if "api.music.yandex.net/account/status" in req.full_url:
                return _FakeResp({
                    "result": {
                        "account": {"uid": 77, "displayName": "Иван"},
                        "plus": {"hasPlus": True},
                    }
                })
            if "quasar.yandex.net/glagol/device_list" in req.full_url:
                return _FakeResp({
                    "devices": [
                        {"id": "dev-mini-2", "platform": "yandexmini_2", "name": "Станция Мини 2"},
                    ]
                })
            raise AssertionError(f"unexpected URL: {req.full_url}")

        with tempfile.TemporaryDirectory() as tmp:
            old_dir = os.environ.get("ZHORA_DATA_DIR")
            os.environ["ZHORA_DATA_DIR"] = tmp
            ZC.invalidate_cache()
            try:
                base = json.loads(json.dumps(ZC.DEFAULT_CONFIG))
                base["spotify"]["enabled"] = True
                base["station"]["platform"] = "yandexmini_2"
                base["llm"]["api_key"] = "AIzaKEEP999"
                ZC.save_config(base)

                with mock.patch("zhora_daemon.urllib.request.urlopen", side_effect=_fake_urlopen):
                    res = ZD.verify_and_save_yandex_music_auth("ym-NEW-TOKEN-555", "Session_id=ABC123")
                self.assertTrue(res["ok"])
                self.assertEqual(res["account_name"], "Иван")
                self.assertEqual(res["device_id"], "dev-mini-2")
                self.assertTrue(res["has_plus"])

                loaded = ZC.load_config(force_reload=True)
                self.assertFalse(loaded["spotify"]["enabled"])
                self.assertEqual(loaded["llm"]["api_key"], "AIzaKEEP999")
                self.assertTrue(loaded["yandex_music"]["enabled"])
                self.assertEqual(loaded["yandex_music"]["oauth_token"], "ym-NEW-TOKEN-555")
                self.assertEqual(loaded["yandex_music"]["user_id"], "77")
                self.assertEqual(loaded["yandex_music"]["device_id"], "dev-mini-2")
            finally:
                if old_dir is None:
                    os.environ.pop("ZHORA_DATA_DIR", None)
                else:
                    os.environ["ZHORA_DATA_DIR"] = old_dir
                ZC.invalidate_cache()

    def test_pc_bridge_auth_and_standalone_config(self):
        import urllib.error
        import urllib.request
        import zhora_daemon as ZD

        cfg = json.loads(json.dumps(ZC.DEFAULT_CONFIG))
        cfg["pc_control"] = {
            "enabled": True,
            "bookmarks": [],
            "bridge_port": 0,
            "bridge_token": "pc-BRIDGE-SECRET-XYZ-123",
        }
        redacted = ZC.redact_secrets("Authorization: Bearer pc-BRIDGE-SECRET-XYZ-123", cfg)
        self.assertNotIn("pc-BRIDGE-SECRET-XYZ-123", redacted)

        with mock.patch("zhora_config.detect_lan_ip", return_value="192.0.2.10"):
            sa = ZC.generate_standalone_config(cfg)
        self.assertTrue(sa["pc_control"]["enabled"])
        self.assertEqual(sa["pc_control"]["host"], "192.0.2.10")
        self.assertEqual(sa["pc_control"]["token"], "pc-BRIDGE-SECRET-XYZ-123")

        mgr = ZD.PCBridgeManager()
        self.assertTrue(mgr.sync(cfg))
        try:
            port = mgr._port
            self.assertGreater(port, 0)

            # 1. Unauthorized without token -> 401
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/pc/health", timeout=3)
            self.assertEqual(ctx.exception.code, 401)

            # 2. Authorized /pc/health -> 200
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/pc/health",
                headers={"Authorization": "Bearer pc-BRIDGE-SECRET-XYZ-123"},
            )
            with urllib.request.urlopen(req, timeout=3) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(data["ok"])

            # 3. Authorized /pc/exec -> dispatches action
            with mock.patch("zhora_daemon.dispatch_pc_bridge_action", return_value={"ok": True, "volume": 40}) as m_disp:
                exec_req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/pc/exec",
                    data=json.dumps({"action": "volume", "args": {"action": "set", "level": 40}}).encode("utf-8"),
                    headers={
                        "Authorization": "Bearer pc-BRIDGE-SECRET-XYZ-123",
                        "Content-Type": "application/json",
                    },
                    method="POST",
                )
                with urllib.request.urlopen(exec_req, timeout=3) as resp:
                    exec_data = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(exec_data["ok"])
            self.assertEqual(exec_data["volume"], 40)
            m_disp.assert_called_once_with("volume", {"action": "set", "level": 40})
        finally:
            mgr.stop()

    def test_multi_calendar_feeds_redaction_and_merge(self):
        import datetime
        import io
        import jarvis_calendar as JC

        old_dir = os.environ.get("ZHORA_DATA_DIR")
        with tempfile.TemporaryDirectory() as tmpdir:
            try:
                os.environ["ZHORA_DATA_DIR"] = tmpdir
                ZC.invalidate_cache()

                # 1. Legacy single URL fallback + webcal normalization + name inference
                cfg_legacy = ZC.load_config()
                cfg_legacy["calendar"]["ics_url"] = "webcal://p123-caldav.icloud.com/published/2/TOKENICLOUD123"
                cfg_legacy["calendar"]["ics_urls"] = []
                feeds_legacy = ZC.get_calendar_feeds(cfg_legacy)
                self.assertEqual(len(feeds_legacy), 1)
                self.assertEqual(feeds_legacy[0]["name"], "Apple iCloud")
                self.assertTrue(feeds_legacy[0]["url"].startswith("https://"))

                # 2. Multiple feeds with dedupe, normalization, redaction, and standalone config
                url_g = "https://calendar.google.com/calendar/ical/SECRETGOOGLE999/basic.ics"
                url_y = "https://calendar.yandex.ru/export/ics.xml?private_token=SECRETYANDEX888&tz=UTC"
                url_i = "webcal://p123-caldav.icloud.com/published/2/SECRETICLOUD777"
                cfg = ZC.load_config()
                cfg["calendar"]["enabled"] = True
                cfg["calendar"]["ics_urls"] = [
                    {"name": "", "url": url_g},
                    {"name": "Яндекс Работа", "url": url_y},
                    {"name": "", "url": url_i},
                    {"name": "Дубль", "url": url_g},
                ]
                ZC.save_config(cfg)

                feeds = ZC.get_calendar_feeds(cfg)
                self.assertEqual([f["name"] for f in feeds], ["Google", "Яндекс Работа", "Apple iCloud"])
                self.assertTrue(feeds[2]["url"].startswith("https://"))

                url_i_https = "https://p123-caldav.icloud.com/published/2/SECRETICLOUD777"
                red = ZC.redact_secrets(f"{url_g} | SECRETYANDEX888 | {url_i_https}", cfg)
                self.assertNotIn("SECRETGOOGLE999", red)
                self.assertNotIn("SECRETYANDEX888", red)
                self.assertNotIn("SECRETICLOUD777", red)

                sa = ZC.generate_standalone_config(cfg)
                self.assertEqual(sa["calendar"]["ics_url"], url_g)
                self.assertEqual(len(sa["calendar"]["ics_urls"]), 3)

                # 3. Merge + dedupe + resilience when 1 feed fails
                now = datetime.datetime.now(datetime.timezone.utc).replace(second=0, microsecond=0)
                t1 = now + datetime.timedelta(hours=1)
                t2 = now + datetime.timedelta(hours=2)
                t3 = now + datetime.timedelta(hours=3)
                fmt = lambda d: d.strftime("%Y%m%dT%H%M%SZ")

                ics_g = (
                    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\n"
                    f"BEGIN:VEVENT\r\nUID:g1\r\nSUMMARY:Синк\r\nDTSTART:{fmt(t2)}\r\nDTEND:{fmt(t2 + datetime.timedelta(minutes=30))}\r\nEND:VEVENT\r\n"
                    f"BEGIN:VEVENT\r\nUID:g2\r\nSUMMARY:Гугл встреча\r\nDTSTART:{fmt(t3)}\r\nDTEND:{fmt(t3 + datetime.timedelta(minutes=30))}\r\nEND:VEVENT\r\n"
                    "END:VCALENDAR\r\n"
                ).encode("utf-8")
                ics_y = (
                    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\n"
                    f"BEGIN:VEVENT\r\nUID:y1\r\nSUMMARY:Планёрка\r\nDTSTART:{fmt(t1)}\r\nDTEND:{fmt(t1 + datetime.timedelta(minutes=30))}\r\nEND:VEVENT\r\n"
                    f"BEGIN:VEVENT\r\nUID:y2\r\nSUMMARY:Синк\r\nDTSTART:{fmt(t2)}\r\nDTEND:{fmt(t2 + datetime.timedelta(minutes=30))}\r\nDESCRIPTION:https://meet.google.com/aaa-bbbb-ccc\r\nEND:VEVENT\r\n"
                    "END:VCALENDAR\r\n"
                ).encode("utf-8")

                class _FakeResp:
                    def __init__(self, data):
                        self._data = data

                    def read(self):
                        return self._data

                    def __enter__(self):
                        return self

                    def __exit__(self, *args):
                        return False

                def _fake_open(req, timeout=8.0):
                    u = req.full_url if hasattr(req, "full_url") else str(req)
                    if "google.com" in u:
                        return _FakeResp(ics_g)
                    if "yandex.ru" in u:
                        return _FakeResp(ics_y)
                    raise OSError("icloud timeout")

                JC._ICS_CACHE.clear()
                with mock.patch("jarvis_calendar.urllib.request.urlopen", side_effect=_fake_open):
                    evs = JC.fetch_events(now, now + datetime.timedelta(hours=5), max_age_sec=0)
                self.assertEqual([e["summary"] for e in evs], ["Планёрка", "Синк", "Гугл встреча"])
                self.assertEqual(evs[0]["calendar"], "Яндекс Работа")
                self.assertEqual(evs[1]["link"], "https://meet.google.com/aaa-bbbb-ccc")
                self.assertEqual(evs[2]["calendar"], "Google")
            finally:
                JC._ICS_CACHE.clear()
                if old_dir is None:
                    os.environ.pop("ZHORA_DATA_DIR", None)
                else:
                    os.environ["ZHORA_DATA_DIR"] = old_dir
                ZC.invalidate_cache()

    def test_quasar_bridge_volume_and_pc_routing_and_vpn_fallbacks(self):
        cfg = json.loads(json.dumps(ZC.DEFAULT_CONFIG))
        cfg["pc_control"]["enabled"] = True
        cfg["station"]["vpn_enabled"] = True
        cfg["station"]["vpn_config"] = "vless://primary-secret-111@p.example.com:443#Primary"
        cfg["station"]["vpn_fallback_configs"] = [
            "trojan://fb-secret-222@f1.example.com:443#F1",
            "ss://fb-secret-333@f2.example.com:8388#F2",
        ]

        qb = ZC.generate_quasar_bridge_config(cfg)
        rules = qb["routing"]["rules"]
        names = [r["name"] for r in rules]
        self.assertNotIn("yandex_music_stop", names)
        self.assertIn("pc_explicit", names)
        self.assertIn("speaker_hardware", names)
        self.assertLess(names.index("pc_explicit"), names.index("speaker_hardware"))

        cfg_sp = json.loads(json.dumps(cfg))
        cfg_sp["spotify"]["enabled"] = True
        qb_sp = ZC.generate_quasar_bridge_config(cfg_sp)
        sp_rules = qb_sp["routing"]["rules"]
        sp_names = [r["name"] for r in sp_rules]
        self.assertIn("yandex_music_stop", sp_names)
        ym_stop = sp_rules[sp_names.index("yandex_music_stop")]
        self.assertEqual(ym_stop["route"], "yandex")
        self.assertIn("выключи яндекс музык", ym_stop["match"]["contains_any"])
        hw_terms = rules[names.index("speaker_hardware")]["match"]["contains_any"]
        for term in ("громче", "тише", "прибавь звук", "убавь звук"):
            self.assertIn(term, hw_terms)

        sa = ZC.generate_standalone_config(cfg)
        self.assertEqual(len(sa["vpn"]["fallback_configs"]), 2)
        red = ZC.redact_secrets(
            "p=vless://primary-secret-111@p.example.com:443 "
            "f1=trojan://fb-secret-222@f1.example.com:443 "
            "f2=ss://fb-secret-333@f2.example.com:8388",
            cfg,
        )
        self.assertNotIn("primary-secret-111", red)
        self.assertNotIn("fb-secret-222", red)
        self.assertNotIn("fb-secret-333", red)

    def test_reminders_and_calendar_leads_in_standalone_config_and_daemon(self):
        cfg = json.loads(json.dumps(ZC.DEFAULT_CONFIG))
        cfg["reminders"]["default_lead_minutes"] = 45
        cfg["reminders"]["speak_reminders"] = False
        cfg["calendar"]["remind_leads"] = [30, 10, 2]
        cfg["calendar"]["quiet_start"] = "23:00"
        cfg["calendar"]["quiet_end"] = "07:30"
        cfg["calendar"]["speak_reminders"] = True

        sa = ZC.generate_standalone_config(cfg)
        self.assertEqual(sa["reminders"]["default_lead_minutes"], 45)
        self.assertFalse(sa["reminders"]["speak_reminders"])
        self.assertEqual(sa["calendar"]["remind_leads"], [30, 10, 2])
        self.assertEqual(sa["calendar"]["quiet_start"], "23:00")
        self.assertEqual(sa["calendar"]["quiet_end"], "07:30")
        self.assertTrue(sa["calendar"]["speak_reminders"])

        import datetime
        import zhora_daemon as ZD
        tomorrow = (datetime.date.today() + datetime.timedelta(days=1)).isoformat()
        times = ZD._compute_reminder_times(f"{tomorrow}T16:00", 30, "Europe/Moscow")
        self.assertTrue(times["ok"])
        self.assertEqual(times["lead_minutes"], 30)
        self.assertIn("13:00:00Z", times["event_at"])
        self.assertIn("12:30:00Z", times["remind_at"])

        past = ZD._compute_reminder_times("2020-01-01T10:00", 30, "Europe/Moscow")
        self.assertFalse(past["ok"])

    def test_donate_links_resolution_remote_and_fallback(self):
        from unittest import mock
        import zhora_daemon as ZD

        # Legacy placeholder and empty value auto-upgrade to zhora.pro/donate
        self.assertEqual(ZC.DEFAULT_DONATE_URL, "https://zhora.pro/donate")
        self.assertEqual(ZC.resolve_donate_url({}), "https://zhora.pro/donate")
        self.assertEqual(
            ZC.resolve_donate_url({"system": {"donate_url": "https://boosty.to/your-handle"}}),
            "https://zhora.pro/donate",
        )
        self.assertEqual(
            ZC.resolve_donate_url({"system": {"donate_url": "https://boosty.to/real-author"}}),
            "https://boosty.to/real-author",
        )

        class _FakeResp:
            status = 200

            def __init__(self, body: bytes):
                self._body = body

            def read(self, _n=-1):
                return self._body

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        remote_payload = json.dumps({
            "ok": True,
            "page_url": "https://zhora.pro/donate",
            "ru": {"provider": "cloudtips", "url": "https://pay.cloudtips.ru/p/12345678", "configured": True},
            "world": {"provider": "tribute", "url": "", "configured": False},
        }).encode("utf-8")

        ZD._DONATE_LINKS_CACHE = None
        with mock.patch("zhora_daemon.urllib.request.urlopen", return_value=_FakeResp(remote_payload)):
            res = ZD.get_donate_links(force_refresh=True)
        self.assertTrue(res["ok"])
        self.assertEqual(res["source"], "remote")
        self.assertTrue(res["ru"]["configured"])
        self.assertEqual(res["ru"]["url"], "https://pay.cloudtips.ru/p/12345678")
        self.assertFalse(res["world"]["configured"])
        self.assertEqual(res["world"]["url"], ZC.DEFAULT_DONATE_WORLD_URL)

        # Offline fallback returns safe zhora.pro redirects
        ZD._DONATE_LINKS_CACHE = None
        with (
            mock.patch("zhora_daemon.urllib.request.urlopen", side_effect=OSError("offline")),
            mock.patch("zhora_daemon.ZAPPVPN.open_url", side_effect=OSError("offline")),
        ):
            fb = ZD.get_donate_links(force_refresh=True)
        self.assertTrue(fb["ok"])
        self.assertEqual(fb["source"], "fallback")
        self.assertEqual(fb["ru"]["url"], ZC.DEFAULT_DONATE_RU_URL)
        self.assertEqual(fb["world"]["url"], ZC.DEFAULT_DONATE_WORLD_URL)
        ZD._DONATE_LINKS_CACHE = None

    def test_safe_restore_router_and_stop_stand_handles_orphan_and_terminal_states(self):
        import zhora_daemon as ZD

        with (
            mock.patch.object(ZD.ROUTER_DNS_MGR, "status", return_value={"has_backup": False}),
            mock.patch.object(ZD.ROOT_STAND, "status", return_value={"running": False}),
            mock.patch.object(ZD.ROOT_STAND, "_own_equasar_running", return_value=True),
            mock.patch.object(ZD.ROOT_STAND, "stop", return_value={"ok": True}) as m_stop,
        ):
            for reason in ("ui_leave", "provision_error", "daemon_startup", "provision_cancelled"):
                m_stop.reset_mock()
                res = ZD._safe_restore_router_and_stop_stand(reason)
                self.assertTrue(res["ok"])
                self.assertTrue(res["stand_stopped"])
                m_stop.assert_called_once()

        with mock.patch.object(ZD, "_safe_restore_router_and_stop_stand", return_value={"ok": True}) as m_safe:
            ZD.PROVISION_MGR._on_finish("done")
            ZD.PROVISION_MGR._on_finish("cancelled")
            ZD.PROVISION_MGR._on_finish("error")
            ZD.PROVISION_MGR._on_finish("idle")
            ZD.PROVISION_MGR._on_finish("running")
            self.assertEqual(
                [c.args[0] for c in m_safe.call_args_list],
                ["provision_done", "provision_cancelled", "provision_error"],
            )

    def test_version_metadata_diagnostics_and_jsonl_logger(self):
        import zhora_diagnostics as ZDIAG

        self.assertTrue(ZC.APP_VERSION)
        self.assertGreater(ZC.APP_VERSION_CODE, 0)
        self.assertEqual(ZC.APP_VERSION_LABEL, f"{ZC.APP_VERSION}+{ZC.APP_VERSION_CODE}")

        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "events.jsonl"
            logger = ZDIAG.RotatingJsonlLogger(log_path)
            logger.append("test", "info", "hello version")
            line = json.loads(log_path.read_text(encoding="utf-8").strip())
            self.assertEqual(line["v"], ZC.APP_VERSION_LABEL)

        bundle = ZDIAG.build_diagnostic_bundle(
            json.loads(json.dumps(ZC.DEFAULT_CONFIG)),
            trigger="manual",
            include_station_diag=False,
        )
        self.assertEqual(bundle["app"]["version"], ZC.APP_VERSION)
        self.assertEqual(bundle["app"]["version_code"], ZC.APP_VERSION_CODE)
        self.assertEqual(bundle["app"]["version_label"], ZC.APP_VERSION_LABEL)
        self.assertEqual(bundle["app"]["channel"], ZC.APP_CHANNEL)

    def test_check_for_updates_and_downloader_sha256(self):
        import hashlib
        import http.server
        import threading
        import time
        import zhora_daemon as ZD

        payload_bytes = b"zhora-installer-test-bytes" * 16
        good_sha = hashlib.sha256(payload_bytes).hexdigest()
        bad_sha = "0" * 64

        class _Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path.startswith("/api/release"):
                    body = json.dumps({
                        "ok": True,
                        "available": True,
                        "public": False,
                        "version": "1.0.0-beta.2",
                        "version_code": ZC.APP_VERSION_CODE + 1,
                        "channel": "beta",
                        "released_at": "2026-12-28",
                        "notes": ["Fix A", "Feature B"],
                        "downloads": {
                            "mac_arm64": {"url": f"http://127.0.0.1:{self.server.server_port}/zhora.dmg", "filename": "StationZhora-1.0.0-beta.2.dmg", "size_mb": 12.3, "sha256": good_sha, "configured": True},
                            "mac_x64": {"url": f"http://127.0.0.1:{self.server.server_port}/zhora.dmg", "filename": "StationZhora-1.0.0-beta.2.dmg", "size_mb": 12.3, "sha256": good_sha, "configured": True},
                            "win_x64": {"url": f"http://127.0.0.1:{self.server.server_port}/zhora.exe", "filename": "StationZhora-1.0.0-beta.2.exe", "size_mb": 12.3, "sha256": good_sha, "configured": True},
                            "linux_appimage": {"url": f"http://127.0.0.1:{self.server.server_port}/zhora.AppImage", "filename": "StationZhora-1.0.0-beta.2.AppImage", "size_mb": 12.3, "sha256": good_sha, "configured": True},
                            "linux_deb": {"url": "", "filename": "", "size_mb": 0, "sha256": "", "configured": False},
                        },
                    }).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if self.path.startswith("/api/same"):
                    body = json.dumps({
                        "ok": True,
                        "available": True,
                        "version": ZC.APP_VERSION,
                        "version_code": ZC.APP_VERSION_CODE,
                        "downloads": {
                            "mac_arm64": {"url": f"http://127.0.0.1:{self.server.server_port}/zhora.dmg", "filename": "same.dmg", "size_mb": 1.0, "sha256": good_sha, "configured": True},
                        },
                    }).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload_bytes)))
                self.end_headers()
                self.wfile.write(payload_bytes)

            def log_message(self, format, *args):
                return

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        port = srv.server_port
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        old_env = os.environ.get("ZHORA_UPDATE_URL")
        try:
            os.environ["ZHORA_UPDATE_URL"] = f"http://127.0.0.1:{port}/api/release"
            ZD._UPDATE_CACHE = None
            res = ZD.check_for_updates(force_refresh=True)
            self.assertTrue(res["ok"])
            self.assertTrue(res["update_available"])
            self.assertEqual(res["latest_version_code"], ZC.APP_VERSION_CODE + 1)
            self.assertTrue(res["download"]["configured"])

            # Cached call returns same result even when URL switches
            os.environ["ZHORA_UPDATE_URL"] = f"http://127.0.0.1:{port}/api/same"
            cached = ZD.check_for_updates(force_refresh=False)
            self.assertTrue(cached["update_available"])

            # Force refresh sees no newer version
            same = ZD.check_for_updates(force_refresh=True)
            self.assertTrue(same["ok"])
            self.assertFalse(same["update_available"])

            # Downloader success with valid sha256
            with tempfile.TemporaryDirectory() as tmp:
                dl_mgr = ZD.UpdateDownloadManager(downloads_dir=Path(tmp))
                dl_url = f"http://127.0.0.1:{port}/zhora.dmg"
                self.assertTrue(dl_mgr.start(dl_url, "test.dmg", good_sha)["ok"])
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline and dl_mgr.status()["state"] == "downloading":
                    time.sleep(0.05)
                st_ok = dl_mgr.status()
                self.assertEqual(st_ok["state"], "ready")
                self.assertEqual(Path(st_ok["file_path"]).read_bytes(), payload_bytes)

                # Downloader fails cleanly on sha256 mismatch
                self.assertTrue(dl_mgr.start(dl_url, "bad.dmg", bad_sha)["ok"])
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline and dl_mgr.status()["state"] == "downloading":
                    time.sleep(0.05)
                st_bad = dl_mgr.status()
                self.assertEqual(st_bad["state"], "error")
                self.assertFalse((Path(tmp) / "bad.dmg").exists())
        finally:
            ZD._UPDATE_CACHE = None
            if old_env is None:
                os.environ.pop("ZHORA_UPDATE_URL", None)
            else:
                os.environ["ZHORA_UPDATE_URL"] = old_env
            srv.shutdown()
            srv.server_close()

    def test_release_artifact_collection_and_manifest_generation(self):
        import importlib.util

        spec_col = importlib.util.spec_from_file_location("collect_release_artifacts", "packaging/collect_release_artifacts.py")
        col = importlib.util.module_from_spec(spec_col)
        spec_col.loader.exec_module(col)

        spec_gen = importlib.util.spec_from_file_location("generate_release_manifest", "packaging/generate_release_manifest.py")
        gen = importlib.util.module_from_spec(spec_gen)
        spec_gen.loader.exec_module(gen)

        vm = {"version": "1.0.0-beta.2", "version_code": 10003, "channel": "beta"}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mac_dist = root / "mac-dist"
            win_dist = root / "win-dist"
            lin_dist = root / "lin-dist"
            out = root / "out"
            manifest_dir = root / "manifest"
            for d in (mac_dist, win_dist, lin_dist):
                d.mkdir(parents=True)

            (mac_dist / "Станция Жора-1.0.0-beta.2-arm64.dmg").write_bytes(b"dmg-data" * 100)
            (win_dist / "Станция Жора Setup 1.0.0-beta.2.exe").write_bytes(b"exe-data" * 100)
            (win_dist / "Uninstall Станция Жора.exe").write_bytes(b"uninst")
            (lin_dist / "StationZhora-1.0.0-beta.2.AppImage").write_bytes(b"appimg" * 100)
            (lin_dist / "station-zhora_1.0.0-beta.2_amd64.deb").write_bytes(b"deb" * 100)

            col.collect_artifacts("mac_arm64", mac_dist, out / "mac", meta=vm)
            col.collect_artifacts("win_x64", win_dist, out / "win", meta=vm)
            col.collect_artifacts("linux", lin_dist, out / "linux", meta=vm)

            manifest = gen.generate_manifest(
                out,
                "https://zhora.pro/downloads/testdir",
                manifest_dir,
                notes_raw="Пункт 1; Пункт 2",
                meta=vm,
                released_at="2026-12-28",
            )
            self.assertEqual(manifest["version"], "1.0.0-beta.2")
            self.assertEqual(manifest["version_code"], 10003)
            self.assertEqual(manifest["notes"], ["Пункт 1", "Пункт 2"])
            self.assertEqual(
                manifest["downloads"]["mac_arm64"]["url"],
                "https://zhora.pro/downloads/testdir/StationZhora-1.0.0-beta.2-b10003-arm64.dmg",
            )
            self.assertEqual(
                manifest["downloads"]["win_x64"]["filename"],
                "StationZhora-Setup-1.0.0-beta.2-b10003-x64.exe",
            )
            self.assertEqual(len(manifest["downloads"]["win_x64"]["sha256"]), 64)
            self.assertTrue(manifest["downloads"]["linux_appimage"]["filename"].endswith(".AppImage"))
            self.assertTrue(manifest["downloads"]["linux_deb"]["filename"].endswith(".deb"))
            self.assertTrue((manifest_dir / "release.local.json").is_file())
            sums = (manifest_dir / "SHA256SUMS.txt").read_text(encoding="utf-8")
            self.assertEqual(len([ln for ln in sums.splitlines() if ln.strip()]), 4)

    def test_alarms_routing_config_and_daemon_helpers(self):
        cfg = json.loads(json.dumps(ZC.DEFAULT_CONFIG))
        qb = ZC.generate_quasar_bridge_config(cfg)
        rule_list = qb["routing"]["rules"]
        names = [r["name"] for r in rule_list]
        rules = {r["name"]: r for r in rule_list}
        # Explicit zhora_alarms rule MUST precede speaker_hardware and route to llm.
        self.assertIn("zhora_alarms", names)
        self.assertLess(names.index("zhora_alarms"), names.index("speaker_hardware"))
        self.assertEqual(rules["zhora_alarms"]["route"], "llm")
        self.assertIn("будильник", rules["zhora_alarms"]["match"]["contains_any"])
        self.assertIn("разбуд", rules["zhora_alarms"]["match"]["contains_any"])
        hw_terms = rules["speaker_hardware"]["match"]["contains_any"]
        # Alarms MUST route to Zhora (llm), NOT native Yandex hardware rule.
        self.assertNotIn("будильник", hw_terms)
        self.assertNotIn("разбуди", hw_terms)
        # Timers & volume remain native Yandex.
        for term in ("таймер", "засеки", "отсчитай", "громче", "тише"):
            self.assertIn(term, hw_terms)

        sa = ZC.generate_standalone_config(cfg)
        self.assertIn("alarms", sa)
        self.assertEqual(sa["alarms"]["engine"], "zhora")
        self.assertEqual(sa["alarms"]["default_sound_type"], "music")
        self.assertEqual(sa["alarms"]["snooze_minutes"], 10)
        self.assertEqual(sa["alarms"]["fade_in_seconds"], 25)
        self.assertTrue(sa["alarms"]["notify_telegram"])

        # Switching to Alice routes alarm phrases straight to yandex and drops zhora_alarms
        cfg_alice = json.loads(json.dumps(cfg))
        cfg_alice["alarms"]["engine"] = "alice"
        qb_alice = ZC.generate_quasar_bridge_config(cfg_alice)
        a_names = [r["name"] for r in qb_alice["routing"]["rules"]]
        a_rules = {r["name"]: r for r in qb_alice["routing"]["rules"]}
        self.assertNotIn("zhora_alarms", a_names)
        a_hw = a_rules["speaker_hardware"]["match"]["contains_any"]
        for term in ("будильник", "разбуд", "побудк", "таймер", "засеки", "громче"):
            self.assertIn(term, a_hw)
        sa_alice = ZC.generate_standalone_config(cfg_alice)
        self.assertEqual(sa_alice["alarms"]["engine"], "alice")

        merged, changed = ZC.merge_standalone_config_into_local(
            cfg,
            {
                "alarms": {
                    "engine": "alice",
                    "default_sound_type": "chime",
                    "default_music_query": "Ассаи",
                    "snooze_minutes": 15,
                    "fade_in_seconds": 30,
                    "notify_telegram": False,
                }
            },
        )
        self.assertIn("alarms", changed)
        self.assertEqual(merged["alarms"]["engine"], "alice")
        self.assertEqual(merged["alarms"]["default_sound_type"], "chime")
        self.assertEqual(merged["alarms"]["default_music_query"], "Ассаи")
        self.assertEqual(merged["alarms"]["snooze_minutes"], 15)
        self.assertFalse(merged["alarms"]["notify_telegram"])

        # Verify local alarms helpers (save / load / format)
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(ZC, "get_data_dir", return_value=Path(tmp)):
                local_cfg = json.loads(json.dumps(ZC.DEFAULT_CONFIG))
                local_cfg["station"]["mode"] = "copilot"
                saved = ZD._alarms_save(
                    local_cfg,
                    [
                        {
                            "id": "1",
                            "time": "08:00",
                            "repeat_days": [5, 1, 3, 1],
                            "label": "Утро",
                            "sound_type": "music",
                            "music_query": "Ассаи",
                            "enabled": True,
                        },
                        {
                            "id": "2",
                            "time": "07:00",
                            "repeat_days": [],
                            "label": "Выключенный",
                            "enabled": False,
                        },
                    ],
                )
                self.assertTrue(saved["ok"])
                loaded = ZD._alarms_load(local_cfg)
                self.assertTrue(loaded["ok"])
                formatted = ZD._format_alarms(loaded["alarms"], "Europe/Moscow")
                self.assertEqual(formatted[0]["id"], "1")
                self.assertEqual(formatted[0]["repeat_days"], [1, 3, 5])
                self.assertEqual(formatted[1]["id"], "2")

    def test_windows_hotspot_windivert_rdnss_and_clash_yaml_fixes(self):
        import io
        import socket
        import subprocess
        from unittest import mock

        from provisioner import zhora_provisioner as ZP
        from provisioner.equasar import targeted_rdnss as TR
        from provisioner.equasar import windivert_dns as WD

        # 1. detect_windows_network_capabilities: WIFI=0 MUST force hotspot_supported=False
        old_cache = ZP._WIN_CAPS_CACHE
        try:
            ZP._WIN_CAPS_CACHE = None
            fake_proc = subprocess.CompletedProcess(
                args=[], returncode=0, stdout="WIFI=0|HOTSPOT=1\n", stderr=""
            )
            with (
                mock.patch.object(ZP, "_is_windows_platform", return_value=True),
                mock.patch.object(ZP, "is_windows_npcap_installed", return_value=False),
                mock.patch.object(ZP, "is_windows_windivert_available", return_value=True),
                mock.patch.object(ZP.subprocess, "run", return_value=fake_proc) as m_run,
            ):
                caps = ZP.detect_windows_network_capabilities(force_refresh=True)
                self.assertFalse(caps["wifi_available"])
                self.assertFalse(caps["hotspot_supported"])
                cmd_str = " ".join(m_run.call_args.args[0])
                self.assertIn("UTF8Encoding", cmd_str)
                self.assertIn("CreateFromConnectionProfile", cmd_str)
        finally:
            ZP._WIN_CAPS_CACHE = old_cache

        # 2. windivert_dns._resolve_real_quasar_ipv4s MUST work with positional-only getaddrinfo lambda
        pos_only_gai = lambda host, port, *args: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.158.134.158", 443))
        ]
        with mock.patch.object(WD.socket, "getaddrinfo", pos_only_gai):
            ips = WD._resolve_real_quasar_ipv4s(timeout=2.0)
            self.assertIn("93.158.134.158", ips)

        # 3. targeted_rdnss._run_cmd injects UTF-8 encoding for PowerShell on Windows
        with (
            mock.patch.object(TR.os, "name", "nt"),
            mock.patch.object(TR.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "Беспроводная сеть\n", "")) as m_ps,
        ):
            rc, out = TR._run_cmd(["powershell", "-NoProfile", "-Command", "Write-Output ok"])
            self.assertEqual(rc, 0)
            self.assertEqual(out.strip(), "Беспроводная сеть")
            called_cmd = m_ps.call_args.args[0]
            self.assertIn("UTF8Encoding", called_cmd[-1])
            self.assertEqual(m_ps.call_args.kwargs.get("encoding"), "utf-8")

        # 4. Clash / Mihomo YAML (block-style + flow-style)
        block_yaml = """
proxies:
  - name: "DE Reality"
    type: vless
    server: de.example.com
    port: 443
    uuid: 11111111-2222-3333-4444-555555555555
    network: tcp
    tls: true
    servername: www.microsoft.com
    client-fingerprint: chrome
    flow: xtls-rprx-vision
    reality-opts:
      public-key: TESTPUBLICKEY123
      short-id: abcd1234
  - name: "NL VMess WS"
    type: vmess
    server: nl.example.com
    port: 443
    uuid: aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee
    alterId: 0
    cipher: auto
    tls: true
    servername: ws.example.com
    network: ws
    ws-opts:
      path: /ws
      headers:
        Host: ws.example.com
  - name: "FI Trojan"
    type: trojan
    server: fi.example.com
    port: 443
    password: secret-trojan-pass
    sni: fi.example.com
  - {name: "PL SS", type: ss, server: pl.example.com, port: 8388, cipher: chacha20-ietf-poly1305, password: secret-ss-pass}
proxy-groups:
  - name: Auto
    type: select
"""
        self.assertTrue(ZP._looks_like_clash_yaml(block_yaml))
        uris = ZP.parse_clash_yaml_proxies(block_yaml)
        self.assertEqual(len(uris), 4)
        self.assertTrue(uris[0].startswith("vless://11111111-2222-3333-4444-555555555555@de.example.com:443?"))
        self.assertIn("security=reality", uris[0])
        self.assertIn("pbk=TESTPUBLICKEY123", uris[0])
        self.assertIn("sid=abcd1234", uris[0])
        self.assertTrue(uris[1].startswith("vmess://"))
        self.assertTrue(uris[2].startswith("trojan://secret-trojan-pass@fi.example.com:443?"))
        self.assertTrue(uris[3].startswith("ss://"))

        preview = ZP.parse_vpn_config_preview(block_yaml)
        self.assertTrue(preview["ok"])
        self.assertEqual(preview["protocol"], "clash_yaml")
        self.assertEqual(preview["node_count"], 4)
        self.assertIn("Clash YAML", preview["protocol_label"])

        # resolve_vpn_subscription decodes Clash YAML response seamlessly
        class _FakeResp(io.BytesIO):
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        with mock.patch.object(ZP.urllib.request, "urlopen", return_value=_FakeResp(block_yaml.encode("utf-8"))):
            sub = ZP.resolve_vpn_subscription("https://sub.example.com/clash.yaml")
            self.assertTrue(sub["ok"])
            self.assertEqual(sub["count"], 4)
            self.assertEqual(sub["best"]["server"], "de.example.com")


class MacOsProvisioningHardeningTest(unittest.TestCase):
    def test_darwin_lan_and_gateway_skip_rfc1918_utun_vpn(self):
        ifconfig_out = (
            "lo0: flags=8049<UP,LOOPBACK,RUNNING,MULTICAST> mtu 16384\n"
            "\tinet 127.0.0.1 netmask 0xff000000\n"
            "utun4: flags=8051<UP,POINTOPOINT,RUNNING,MULTICAST> mtu 1420\n"
            "\tinet 10.8.0.5 --> 10.8.0.1 netmask 0xffffffff\n"
            "en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500\n"
            "\tstatus: inactive\n"
            "en7: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500\n"
            "\tinet 192.168.1.42 netmask 0xffffff00 broadcast 192.168.1.255\n"
            "\tstatus: active\n"
        )
        netstat_out = (
            "Routing tables\n"
            "Internet:\n"
            "Destination        Gateway            Flags               Netif Expire\n"
            "default            10.8.0.1           UGScg               utun4\n"
            "default            192.168.1.254      UGScIg                en7\n"
        )
        route_default_vpn = (
            "   route to: default\n"
            "destination: default\n"
            "    gateway: 10.8.0.1\n"
            "  interface: utun4\n"
        )

        def _fake_run(cmd, **_kw):
            if cmd == ["ifconfig"]:
                return mock.Mock(returncode=0, stdout=ifconfig_out)
            if cmd == ["netstat", "-rn", "-f", "inet"]:
                return mock.Mock(returncode=0, stdout=netstat_out)
            if cmd == ["route", "-n", "get", "default"]:
                return mock.Mock(returncode=0, stdout=route_default_vpn)
            return mock.Mock(returncode=1, stdout="")

        with (
            mock.patch.object(ZC.sys, "platform", "darwin"),
            mock.patch.object(ZC.subprocess, "run", side_effect=_fake_run),
        ):
            self.assertEqual(ZC.detect_lan_ip(), "192.168.1.42")
            self.assertEqual(ZC.detect_gateway_ip(), "192.168.1.254")

    def test_darwin_interface_ipv4s_skips_utun_keeps_en_and_bridge(self):
        import importlib.util

        eq_path = Path(__file__).resolve().parent.parent / "provisioner" / "equasar" / "equasar_server.py"
        spec = importlib.util.spec_from_file_location("test_eq_darwin_ifaces", str(eq_path))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        ifconfig_out = (
            "lo0: flags=8049<UP,LOOPBACK,RUNNING,MULTICAST> mtu 16384\n"
            "\tinet 127.0.0.1 netmask 0xff000000\n"
            "utun4: flags=8051<UP,POINTOPOINT,RUNNING,MULTICAST> mtu 1420\n"
            "\tinet 10.8.0.5 --> 10.8.0.1 netmask 0xffffffff\n"
            "en1: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500\n"
            "\tinet 192.168.0.160 netmask 0xffffff00 broadcast 192.168.0.255\n"
            "bridge100: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500\n"
            "\tinet 192.168.2.1 netmask 0xffffff00 broadcast 192.168.2.255\n"
        )

        def _fake_check_output(cmd, **_kw):
            if cmd[0] == "ip":
                raise FileNotFoundError("ip not found on macOS")
            if cmd[0] == "ifconfig":
                return ifconfig_out.encode("utf-8")
            raise AssertionError(f"unexpected cmd: {cmd}")

        with (
            mock.patch.object(mod.os, "name", "posix"),
            mock.patch("subprocess.check_output", side_effect=_fake_check_output),
        ):
            ips = mod._interface_ipv4s()
        self.assertNotIn("10.8.0.5", ips)
        self.assertIn("192.168.0.160", ips)
        self.assertIn("192.168.2.1", ips)

    def test_darwin_dns_forward_gateway_and_getaddrinfo_fallback(self):
        import importlib.util
        import socket
        import struct

        eq_path = Path(__file__).resolve().parent.parent / "provisioner" / "equasar" / "equasar_server.py"
        spec = importlib.util.spec_from_file_location("test_eq_darwin_gw_fb", str(eq_path))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        def _query(txid: bytes, name: str, qtype: int = 1) -> bytes:
            labels = b"".join(bytes([len(p)]) + p.encode("ascii") for p in name.split(".")) + b"\x00"
            return txid + b"\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00" + labels + struct.pack("!HH", qtype, 1)

        sent_to: list[tuple[str, int]] = []

        class GatewayOnlySock:
            def __init__(self, *_a, **_kw):
                self._last_tx = b"\x00\x00"
                self._last_host = ""

            def setsockopt(self, *_a):
                pass

            def settimeout(self, _t):
                pass

            def sendto(self, data, addr):
                sent_to.append(addr)
                self._last_tx = data[:2]
                self._last_host = addr[0]

            def recvfrom(self, _n):
                if self._last_host != "192.168.0.1":
                    raise OSError("timeout")
                return self._last_tx + b"\x81\x80\x00\x01\x00\x01\x00\x00\x00\x00gw", ("192.168.0.1", 53)

            def close(self):
                pass

        class AlwaysFailSock:
            def __init__(self, *_a, **_kw):
                sent_to.append(("attempted", 53))

            def setsockopt(self, *_a):
                pass

            def settimeout(self, _t):
                pass

            def sendto(self, _data, _addr):
                raise OSError("network unreachable")

            def recvfrom(self, _n):
                raise OSError("network unreachable")

            def close(self):
                pass

        old_platform = mod.sys.platform
        old_gw = mod._ACTIVE_GATEWAY_IP
        try:
            mod.sys.platform = "darwin"
            mod._ACTIVE_GATEWAY_IP = "192.168.0.1"
            mod._DARWIN_DNS_CACHE.clear()
            with (
                mock.patch.object(mod, "_darwin_lan_ifindex", return_value=15),
                mock.patch.object(mod, "local_ips", return_value=["192.168.0.160"]),
                mock.patch.object(mod.socket, "socket", GatewayOnlySock),
            ):
                r_gw = mod._dns_forward(_query(b"\x12\x34", "gw-check.example", 1))
                self.assertIsNotNone(r_gw)
                self.assertEqual(r_gw[:2], b"\x12\x34")
                self.assertIn(("192.168.0.1", 53), sent_to)

            sent_to.clear()
            mod._DARWIN_DNS_CACHE.clear()
            gai_infos = [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("198.18.0.5", 0)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.0.160", 0)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0)),
            ]
            with (
                mock.patch.object(mod, "_darwin_lan_ifindex", return_value=0),
                mock.patch.object(mod, "local_ips", return_value=["192.168.0.160"]),
                mock.patch.object(mod, "LOCAL_IP", "192.168.0.160"),
                mock.patch.object(mod.socket, "socket", AlwaysFailSock),
                mock.patch.object(mod.socket, "getaddrinfo", return_value=gai_infos) as m_gai,
            ):
                r1 = mod._dns_forward(_query(b"\xaa\x11", "fallback.example", 1))
                self.assertIsNotNone(r1)
                self.assertEqual(r1[:2], b"\xaa\x11")
                self.assertEqual(r1[-4:], socket.inet_aton("93.184.216.34"))
                self.assertEqual(m_gai.call_count, 1)
                attempts_before = len(sent_to)

                r2 = mod._dns_forward(_query(b"\xbb\x22", "fallback.example", 1))
                self.assertIsNotNone(r2)
                self.assertEqual(r2[:2], b"\xbb\x22")
                self.assertEqual(r2[2:], r1[2:])
                self.assertEqual(len(sent_to), attempts_before)
        finally:
            mod._DARWIN_DNS_CACHE.clear()
            mod._ACTIVE_GATEWAY_IP = old_gw
            mod.sys.platform = old_platform

    def test_posix_stop_waits_for_stop_flag_before_terminate(self):
        from provisioner import zhora_provisioner as ZPROV

        # Case 1: process exits cleanly after stop.flag -> terminate() must NOT be called
        with tempfile.TemporaryDirectory() as td:
            ctrl = ZPROV.RootStandController()
            ctrl._work_dir = Path(td)
            polls = {"n": 0}

            class CleanProc:
                def poll(self):
                    polls["n"] += 1
                    return None if polls["n"] < 2 else 0

                def terminate(self):
                    raise AssertionError("terminate() must not be called when process exits cleanly")

            ctrl._proc = CleanProc()
            own_checks = {"n": 0}

            def _own_running():
                own_checks["n"] += 1
                return own_checks["n"] < 2

            now_val = [0.0]

            def _fake_mono():
                now_val[0] += 0.2
                return now_val[0]

            with (
                mock.patch.object(ZPROV.os, "name", "posix"),
                mock.patch.object(ctrl, "_own_equasar_running", side_effect=_own_running),
                mock.patch.object(ZPROV.time, "monotonic", side_effect=_fake_mono),
                mock.patch.object(ZPROV.time, "sleep"),
            ):
                res = ctrl.stop()
            self.assertTrue(res["ok"])
            self.assertTrue((Path(td) / "stop.flag").is_file())

        # Case 2: hung process -> after timeout terminate() IS called
        with tempfile.TemporaryDirectory() as td:
            ctrl = ZPROV.RootStandController()
            ctrl._work_dir = Path(td)
            terminated = []

            class HungProc:
                def poll(self):
                    return None

                def terminate(self):
                    terminated.append(True)

            ctrl._proc = HungProc()
            now_val = [0.0]

            def _fake_mono():
                now_val[0] += 1.0
                return now_val[0]

            with (
                mock.patch.object(ZPROV.os, "name", "posix"),
                mock.patch.object(ctrl, "_own_equasar_running", return_value=False),
                mock.patch.object(ZPROV.time, "monotonic", side_effect=_fake_mono),
                mock.patch.object(ZPROV.time, "sleep"),
            ):
                res = ctrl.stop()
            self.assertTrue(res["ok"])
            self.assertEqual(terminated, [True])


class WindowsPackagingHardeningTest(unittest.TestCase):
    def test_ensure_windivert_installed_verifies_sha256_and_caches(self):
        import hashlib
        import io
        import zipfile
        from provisioner.equasar import windivert_dns as wd

        dll_bytes = b"MZ-fake-windivert-dll"
        sys_bytes = b"MZ-fake-windivert-sys"
        dll_hash = hashlib.sha256(dll_bytes).hexdigest()
        sys_hash = hashlib.sha256(sys_bytes).hexdigest()

        def _make_zip(dll_payload: bytes, sys_payload: bytes) -> bytes:
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as zf:
                zf.writestr("WinDivert-2.2.2-A/x64/WinDivert.dll", dll_payload)
                zf.writestr("WinDivert-2.2.2-A/x64/WinDivert64.sys", sys_payload)
                zf.writestr("WinDivert-2.2.2-A/LICENSE", "LGPLv3 test license")
            return buf.getvalue()

        with tempfile.TemporaryDirectory() as td:
            dest = Path(td) / "windivert"
            bad_zip = _make_zip(b"MZ-tampered-dll", sys_bytes)
            with (
                mock.patch.object(wd, "WINDIVERT_DLL_SHA256", dll_hash),
                mock.patch.object(wd, "WINDIVERT_SYS_SHA256", sys_hash),
                self.assertRaises(RuntimeError),
            ):
                wd.ensure_windivert_installed(
                    dest,
                    log_fn=lambda _m: None,
                    download_fn=lambda _url, timeout=60.0: bad_zip,
                )
            self.assertFalse((dest / "WinDivert.dll").exists())

            good_zip = _make_zip(dll_bytes, sys_bytes)
            dl_calls = {"n": 0}

            def _dl(_url, timeout=60.0):
                dl_calls["n"] += 1
                return good_zip

            with (
                mock.patch.object(wd, "WINDIVERT_DLL_SHA256", dll_hash),
                mock.patch.object(wd, "WINDIVERT_SYS_SHA256", sys_hash),
            ):
                out1 = wd.ensure_windivert_installed(dest, log_fn=lambda _m: None, download_fn=_dl)
                self.assertEqual(out1, dest)
                self.assertEqual(dl_calls["n"], 1)
                self.assertTrue((dest / "WinDivert.dll").is_file())
                self.assertTrue((dest / "WinDivert64.sys").is_file())
                self.assertTrue((dest / "LICENSE.txt").is_file())

                # Second call hits SHA-256 verified cache and does not download again
                out2 = wd.ensure_windivert_installed(dest, log_fn=lambda _m: None, download_fn=_dl)
                self.assertEqual(out2, dest)
                self.assertEqual(dl_calls["n"], 1)

    def test_find_windivert_dir_uses_equasar_work_dir(self):
        from provisioner.equasar import windivert_dns as wd

        with tempfile.TemporaryDirectory() as td:
            work = Path(td) / "equasar_work"
            wd_dir = work / "windivert"
            wd_dir.mkdir(parents=True)
            (wd_dir / "WinDivert.dll").write_bytes(b"MZ")
            (wd_dir / "WinDivert64.sys").write_bytes(b"MZ")
            with mock.patch.dict(
                os.environ,
                {"EQUASAR_WINDIVERT_DIR": "", "EQUASAR_WORK_DIR": str(work), "ZHORA_DATA_DIR": ""},
                clear=False,
            ):
                self.assertEqual(wd.find_windivert_dir(), wd_dir)

    def test_write_windows_version_file_generates_vs_version_info(self):
        import importlib.util

        be_path = Path(__file__).resolve().parent.parent / "packaging" / "build_engine.py"
        spec = importlib.util.spec_from_file_location("zhora_build_engine_mod", str(be_path))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        with tempfile.TemporaryDirectory() as td:
            ver_json = Path(td) / "version.json"
            ver_json.write_text(
                json.dumps({"version": "1.2.3-beta.4", "version_code": 10042, "channel": "beta"}),
                encoding="utf-8",
            )
            out_file = Path(td) / "zhora-engine-version.txt"
            res = mod.write_windows_version_file(out_file, version_json=ver_json)
            self.assertEqual(res, out_file)
            txt = out_file.read_text(encoding="utf-8")
            self.assertIn("VSVersionInfo(", txt)
            self.assertIn("Station Zhora Community", txt)
            self.assertIn("1.2.3-beta.4", txt)
            self.assertIn("(1, 2, 3, 10042)", txt)
            self.assertIn("zhora-engine.exe", txt)


class ReportZHC74QTHardeningTest(unittest.TestCase):
    def test_resolve_ips_from_arp_by_mac_and_relocate_checks_all_candidates(self):
        from provisioner.equasar import targeted_dhcp as TD
        from provisioner import zhora_provisioner as ZPROV

        fake_arp = "\n".join([
            "  192.168.30.150        ac-ba-c0-11-22-33     dynamic",
            "  192.168.137.64        ac-ba-c0-11-22-33     dynamic",
            "  192.168.137.64        ac-ba-c0-11-22-33     dynamic",
            "  192.168.30.200        00-11-22-33-44-55     dynamic",
            "  192.168.30.199        ac-ba-c0-11-22-33     incomplete",
        ])
        with mock.patch.object(TD, "_read_arp_table_raw", return_value=fake_arp):
            ips = TD.resolve_ips_from_arp_by_mac("ac:ba:c0:11:22:33")
            self.assertEqual(ips, ["192.168.30.150", "192.168.137.64"])
            self.assertEqual(TD.resolve_ip_from_arp_by_mac("ac:ba:c0:11:22:33"), "192.168.30.150")

            with mock.patch.object(ZPROV, "_tcp_open", side_effect=lambda ip, port, timeout=0.8: ip == "192.168.137.64" and port == 2222):
                res = ZPROV.relocate_station_ip(
                    "192.168.30.150",
                    cfg={"station": {"mac": "ac:ba:c0:11:22:33", "platform": "cucumber", "ssh_port": 2222}},
                )
        self.assertIsNotNone(res)
        self.assertEqual(res["ip"], "192.168.137.64")
        self.assertTrue(res["ssh_ready"])
        self.assertEqual(res["source"], "arp_mac")

    def test_control_handler_ignores_client_disconnect_without_logging(self):
        import io
        import zhora_daemon as ZD

        handler_cls = ZD.make_handler(manager=None, control_token="")
        h = handler_cls.__new__(handler_cls)
        h._body_consumed = True
        h.headers = {}
        h.close_connection = False
        h.send_response = mock.MagicMock()
        h.send_header = mock.MagicMock()
        h.end_headers = mock.MagicMock()
        h.wfile = mock.MagicMock()
        h.wfile.write.side_effect = ConnectionAbortedError(10053, "aborted")

        before = list(ZD.LOG_BUFFER._lines)
        h._send(200, {"ok": True})
        after = list(ZD.LOG_BUFFER._lines)

        self.assertTrue(h.close_connection)
        self.assertEqual(after, before)

    def test_sync_heals_duplicate_quasar_launchers_and_dead_quasar_bridge(self):
        from provisioner import zhora_provisioner as ZPROV
        import zhora_config as ZC

        cmds: list[str] = []
        want_thr, want_sub = ZC.wakeword_thresholds_for_sensitivity(60, "zhora_only")

        class FakeT:
            kind = "ssh"
            def run(self, cmd, timeout=10.0):
                cmds.append(cmd)
                if "WW_FOUND=1" in cmd:
                    return 0, (
                        "WW_QL_CNT=5\n"
                        "WW_FOUND=1\n"
                        "WW_VER=ru-RU-custom-zhora-only-v1-int8-io\n"
                        f"WW_THR={want_thr}\n"
                        f"WW_SUB={want_sub}\n"
                    )
                if "control.sh status" in cmd:
                    return 1, ""
                return 0, ""
            def push_bytes(self, data, remote_path, mode=0o644):
                pass
            def close(self):
                pass

        cfg = {
            "station": {"ip": "192.0.2.50", "ssh_port": 2222, "mode": "standalone", "vpn_enabled": False, "vpn_config": ""},
            "assistant": {"name": "Жора", "wakeword_sensitivity": 60},
            "llm": {"api_key": "k"},
            "spotify": {"enabled": False},
        }
        with mock.patch.object(ZPROV.time, "sleep", return_value=None):
            res = ZPROV.sync_standalone_config_to_station("192.0.2.50", cfg=cfg, transport=FakeT())

        self.assertTrue(res["ok"])
        self.assertFalse(res["wakeword_updated"])
        self.assertTrue(res["qb_restarted"])
        self.assertTrue(
            any(
                "pidof quasar_launcher2" in c
                and "killall quasar_launcher2 quasar_launcher" in c
                and "pkill" not in c
                and "/system/vendor/quasar/run.sh" in c
                for c in cmds
            )
        )
        self.assertTrue(any("control.sh restart" in c for c in cmds))


if __name__ == "__main__":
    unittest.main()
