import importlib.util
import json
from pathlib import Path
import threading
import time
import unittest
from unittest.mock import patch

import jarvis_music_jobs as jobs
import jarvis_review as review
import jarvis_journal as journal

spec = importlib.util.spec_from_file_location("jobs_proxy", Path(__file__).resolve().parents[1] / "gemini-proxy.py")
proxy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(proxy)


class MusicJobTests(unittest.TestCase):
    def setUp(self):
        self.handler = object.__new__(proxy.GeminiProxyHandler)
        self.handler.client_address = (proxy.JT.STATION_IP, 0)
        self.handler.path = "/v1/chat/completions"
        for item in (patch.object(jobs, "station", jobs.StationJobs()), patch.object(journal, "record")):
            item.start()
            self.addCleanup(item.stop)

    def chat(self, user, age=0):
        trace = {"upstream": [], "steps": []}
        body = {"messages": [{"role": "user", "content": user}]}
        status, _, data = self.handler._run_chat_with_tools(body, {}, time.monotonic()-age, trace)
        self.assertEqual(status, 200)
        return json.loads(data)["choices"][0]["message"]["content"], trace

    def test_independent_clock_ack_and_final_report(self):
        release = threading.Event()
        times = []
        def select(text, scenario, ask, models, deadline, trace, **kwargs):
            times.append(deadline)
            release.wait(2)
            return [("uri", "title", "artist")]
        def play(tracks, deadline, trace, **kwargs):
            times.append(deadline-time.monotonic())
            trace["outcome"] = "confirmed"
        with (patch.object(proxy.music, "select", side_effect=select),
              patch.object(proxy.spotify_mix, "play_tracks", side_effect=play)):
            reply, trace = self.chat("Включи музыку для вечернего расслабления", age=9.5)
            self.assertIn("Подбираю", reply)
            job = jobs.station.recent()
            self.assertFalse(job.done.is_set())
            self.assertEqual(trace["steps"][0]["outcome"], "pending")
            release.set()
            self.assertTrue(job.done.wait(2))
            self.assertGreater(times[0] - time.monotonic(), 50)
            self.assertGreater(times[1], 50)
            trace.update(ms=2, status=200)
            rows = [journal.row("station", "chat", trace)]
            summary, _, actions, _, _ = review.analyze(rows)
            self.assertEqual(actions[0]["outcome"], "pending")
            rows.append(journal.row("station", "music_result", journal.record.call_args.kwargs))
            summary, _, actions, _, _ = review.analyze(rows)
            self.assertEqual(actions[0]["outcome"], "confirmed")
            self.assertEqual(summary["tool_outcomes"], {"spotify_play_mix.confirmed": 1})

    def test_pause_cancels_pending_and_retry_does_not_spawn_another_play(self):
        release = threading.Event()
        started = threading.Event()
        def select(*args, **kwargs):
            started.set()
            release.wait(2)
            return [("uri", "title", "artist")]
        with (patch.object(proxy.music, "select", side_effect=select) as selector,
              patch.object(proxy.spotify_mix, "play_tracks") as play,
              patch.object(proxy.JT, "spotify_control", return_value={"outcome":"confirmed","action":"pause"})):
            self.chat("Включи музыку для спорта")
            self.assertTrue(started.wait(1))
            job = jobs.station.recent()
            self.assertIn("Ещё подбираю", self.chat("Попробуй еще раз")[0])
            self.chat("Пауза")
            release.set()
            self.assertTrue(job.done.wait(2))
            self.assertTrue(job.cancelled.is_set())
            selector.assert_called_once()
            play.assert_not_called()

    def test_new_request_supersedes_older_one_even_if_router_was_slow(self):
        with patch.object(proxy.music, "select", return_value=[]):
            self.chat("Включи музыку для спорта")
            job = jobs.station.recent()
            job.done.wait(1)
            self.assertIn("Отменил", self.chat("Включи музыку для романтики", age=5)[0])
            self.assertIs(jobs.station.recent(), job)

    def test_station_play_search_runs_in_background_and_cancels_on_pause(self):
        call = {"function": {"name": "spotify_play_search", "arguments": '{"query":"Adamant","kind":"track"}'}}
        raw = json.dumps({"choices": [{"message": {"tool_calls": [call]}}]}).encode()
        released = threading.Event()
        started = threading.Event()

        def lookup(*args, **kwargs):
            started.set()
            released.wait(2)
            return {"kind": "track", "name": "Adamant", "creators": ["Band"], "uri": "spotify:track:" + "A" * 22}

        with (patch.object(proxy, "upstream_request", return_value=(200, "application/json", raw, False)),
              patch.object(proxy.JT, "_spotify_lookup", side_effect=lookup),
              patch.object(proxy.JT, "_spotify_play_uri") as play,
              patch.object(proxy.JT, "_verify_spotify_target", return_value="confirmed"),
              patch.object(proxy.JT, "spotify_control", return_value={"outcome": "confirmed", "action": "pause"})):
            reply, trace = self.chat("Включи трек Adamant")
            self.assertEqual(reply, '<speaker voice="zahar">Включаю.')
            self.assertEqual(trace["steps"][0]["outcome"], "pending")
            self.assertTrue(started.wait(1))
            job = jobs.station.recent()
            self.chat("Пауза")
            released.set()
            self.assertTrue(job.done.wait(2))
            self.assertTrue(job.cancelled.is_set())
            play.assert_not_called()

        with (patch.object(proxy, "upstream_request", return_value=(200, "application/json", raw, False)),
              patch.object(proxy.JT, "_spotify_lookup", return_value={
                  "kind": "track", "name": "Adamant", "creators": ["Band"], "uri": "spotify:track:" + "A" * 22}),
              patch.object(proxy.JT, "_spotify_play_uri") as play,
              patch.object(proxy.JT, "_verify_spotify_target", return_value="confirmed")):
            reply, trace = self.chat("Включи трек Adamant")
            self.assertEqual(trace["steps"][0]["outcome"], "pending")
            job = jobs.station.recent()
            self.assertTrue(job.done.wait(2))
            play.assert_called_once()
            logged = journal.record.call_args.kwargs
            self.assertEqual(logged["step"]["name"], "spotify_play_search")
            self.assertEqual(logged["step"]["outcome"], "confirmed")

    def test_not_logged_in_issue_short_circuits_and_recovers_after_login(self):
        proxy.JT.set_spotify_issue("not_logged_in", device_name="Станция Лайт")
        try:
            with (patch.object(proxy.JT, "check_station_spotify_auth", return_value={
                    "ok": True, "logged_in": False,
                    "issue": {"code": "not_logged_in", "device_name": "Станция Лайт"},
                  }) as check,
                  patch.object(proxy.music, "select") as select):
                reply, trace = self.chat("Включи музыку для вечернего расслабления")
            self.assertIn("Spotify", reply)
            self.assertIn("Станция Лайт", reply)
            self.assertEqual(trace["steps"][0]["outcome"], "not_logged_in")
            check.assert_called_once()
            select.assert_not_called()

            def _logged_in(*_a, **_kw):
                proxy.JT.clear_spotify_issue()
                return {"ok": True, "logged_in": True, "issue": None}

            with (patch.object(proxy.JT, "check_station_spotify_auth", side_effect=_logged_in),
                  patch.object(proxy.music, "select", return_value=[])):
                reply2, trace2 = self.chat("Включи музыку для вечернего расслабления")
            self.assertIn("Подбираю", reply2)
            self.assertEqual(trace2["steps"][0]["outcome"], "pending")
            job = jobs.station.recent()
            self.assertTrue(job.done.wait(2))
        finally:
            proxy.JT.clear_spotify_issue()

    def test_live_preflight_blocks_first_request_for_all_music_paths_and_caches_ready(self):
        cfg_ok = {
            "station": {"ip": "192.0.2.10"},
            "spotify": {"enabled": True, "client_id": "cid", "client_secret": "csec"},
        }
        proxy.JT.clear_spotify_issue()
        proxy.JT.enable_live_spotify_preflight(True)
        try:
            # 1) First "Включи что нибудь спокойное" (goes through LLM -> spotify_play_mix) with not_logged_in immediately instructs user
            call_mix = {"function": {"name": "spotify_play_mix", "arguments": '{"mode":"similar","mood":"calm"}'}}
            raw_mix = json.dumps({"choices": [{"message": {"tool_calls": [call_mix]}}]}).encode()
            with (patch.object(proxy.JT.ZC, "config_exists", return_value=True),
                  patch.object(proxy.JT, "_cfg", return_value=cfg_ok),
                  patch.object(proxy, "upstream_request", return_value=(200, "application/json", raw_mix, False)),
                  patch.object(proxy.JT, "check_station_spotify_auth", return_value={
                      "ok": True, "logged_in": False,
                      "issue": {"code": "not_logged_in", "device_name": "Станция Лайт",
                                "message": proxy.JT.spotify_issue_message("not_logged_in", "Станция Лайт")},
                  }) as check,
                  patch.object(proxy.music, "select") as select):
                reply, trace = self.chat("Включи что нибудь спокойное")
            self.assertIn("Станция Лайт", reply)
            self.assertNotIn("Подбираю", reply)
            self.assertEqual(trace["steps"][0]["outcome"], "not_logged_in")
            check.assert_called_once()
            select.assert_not_called()

            # 2) First station_play_search with soloist_not_running
            proxy.JT.clear_spotify_issue()
            call_search = {"function": {"name": "spotify_play_search", "arguments": '{"query":"Adamant","kind":"track"}'}}
            raw_search = json.dumps({"choices": [{"message": {"tool_calls": [call_search]}}]}).encode()
            with (patch.object(proxy.JT.ZC, "config_exists", return_value=True),
                  patch.object(proxy.JT, "_cfg", return_value=cfg_ok),
                  patch.object(proxy, "upstream_request", return_value=(200, "application/json", raw_search, False)),
                  patch.object(proxy.JT, "check_station_spotify_auth", return_value={
                      "ok": True, "logged_in": False,
                      "issue": {"code": "soloist_not_running",
                                "message": proxy.JT.spotify_issue_message("soloist_not_running")},
                  }),
                  patch.object(proxy.JT, "_spotify_lookup") as lookup):
                reply_s, trace_s = self.chat("Включи трек Adamant")
            self.assertIn("запускается", reply_s)
            self.assertNotIn("Включаю", reply_s)
            self.assertEqual(trace_s["steps"][0]["outcome"], "soloist_not_running")
            lookup.assert_not_called()

            # 3) spotify_play_mix(mode="top") with soloist_not_installed
            proxy.JT.clear_spotify_issue()
            call_top = {"function": {"name": "spotify_play_mix", "arguments": '{"mode":"top","top_year":2025}'}}
            raw_top = json.dumps({"choices": [{"message": {"tool_calls": [call_top]}}]}).encode()
            with (patch.object(proxy.JT.ZC, "config_exists", return_value=True),
                  patch.object(proxy.JT, "_cfg", return_value=cfg_ok),
                  patch.object(proxy, "upstream_request", return_value=(200, "application/json", raw_top, False)),
                  patch.object(proxy.JT, "check_station_spotify_auth", return_value={
                      "ok": True, "logged_in": False,
                      "issue": {"code": "soloist_not_installed",
                                "message": proxy.JT.spotify_issue_message("soloist_not_installed")},
                  }),
                  patch.object(proxy.spotify_mix, "play_mix") as play_mix):
                reply_t, trace_t = self.chat("Включи мой топ за 2025")
            self.assertIn("не установлен", reply_t)
            self.assertNotIn("Подбираю", reply_t)
            self.assertEqual(trace_t["steps"][0]["outcome"], "soloist_not_installed")
            play_mix.assert_not_called()

            # 4) Once ready, no extra SSH auth probe is made within TTL
            proxy.JT.clear_spotify_issue(mark_ready=True)
            with (patch.object(proxy.JT.ZC, "config_exists", return_value=True),
                  patch.object(proxy.JT, "_cfg", return_value=cfg_ok),
                  patch.object(proxy, "upstream_request", return_value=(200, "application/json", raw_mix, False)),
                  patch.object(proxy.JT, "check_station_spotify_auth") as check_ready,
                  patch.object(proxy.music, "select", return_value=[])):
                reply_ok, trace_ok = self.chat("Включи что нибудь спокойное")
            self.assertIn("Подбираю", reply_ok)
            self.assertEqual(trace_ok["steps"][0]["outcome"], "pending")
            check_ready.assert_not_called()
            job = jobs.station.recent()
            self.assertTrue(job.done.wait(2))

            # 5) Config issues: spotify_disabled and not_configured (no legacy spotify_api.json hint)
            proxy.JT.clear_spotify_issue()
            with (patch.object(proxy.JT.ZC, "config_exists", return_value=True),
                  patch.object(proxy.JT, "_cfg", return_value={"station": {"ip": "192.0.2.10"}, "spotify": {"enabled": False}})):
                res_dis = proxy.JT.spotify_preflight(need_catalog=True, check_config=True)
            self.assertEqual(res_dis["outcome"], "spotify_disabled")
            self.assertIn("выключен", res_dis["error"])

            with (patch.object(proxy.JT.ZC, "config_exists", return_value=True),
                  patch.object(proxy.JT, "_cfg", return_value={"station": {"ip": "192.0.2.10"}, "spotify": {"enabled": True, "client_id": "", "client_secret": ""}}),
                  patch.object(proxy.JT.SPOTIFY_API_FILE.__class__, "exists", return_value=False)):
                res_nc = proxy.JT.spotify_preflight(need_catalog=True, check_config=True)
            self.assertEqual(res_nc["outcome"], "not_configured")
            self.assertIn("Spotify API", res_nc["error"])
            self.assertNotIn("spotify_api.json", res_nc["error"])
        finally:
            proxy.JT.enable_live_spotify_preflight(False)
            proxy.JT.clear_spotify_issue()
