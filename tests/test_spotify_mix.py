import importlib.util
import json
from pathlib import Path
import time
import unittest
from unittest.mock import patch

import jarvis_spotify_mix as mix


FAVORITE = "spotify:track:AAAAAAAAAAAAAAAAAAAAAA"
SKIPPED = "spotify:track:BBBBBBBBBBBBBBBBBBBBBB"


class SpotifyMixTest(unittest.TestCase):
    def test_model_gets_spotify_tools_and_context_for_implicit_followup(self):
        path = Path(__file__).resolve().parents[1] / "gemini-proxy.py"
        spec = importlib.util.spec_from_file_location("jarvis_proxy_test", path)
        proxy = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(proxy)
        handler = object.__new__(proxy.GeminiProxyHandler)
        handler.path = "/v1/chat/completions"
        handler.client_address = ("127.0.0.1", 0)
        history = [
            {"role": "assistant", "content": "Поставить то, что ты чаще всего слушал в прошлом году?"},
            {"role": "user", "content": "Да, это самое."},
        ]
        intent = {"mode": "top", "top_year": 2025}

        def model(method, path, body, headers, timeout):
            request = json.loads(body)
            self.assertEqual(request["messages"][-2:], history)
            names = {tool["function"]["name"] for tool in request["tools"]}
            self.assertTrue({"spotify_play_mix", "spotify_play_search", "spotify_control", "spotify_now_playing"} <= names)
            call = {"function": {"name": "spotify_play_mix", "arguments": json.dumps(intent)}}
            response = {"choices": [{"message": {"tool_calls": [call]}}]}
            return 200, "application/json", json.dumps(response).encode(), False

        with (patch.object(proxy, "upstream_request", side_effect=model) as upstream,
              patch.object(mix, "play_mix", return_value="Включил твой топ.") as run_mix):
            _, _, body = handler._run_chat_with_tools({"messages": history.copy()}, {}, time.monotonic())
        upstream.assert_called_once()
        run_mix.assert_called_once()
        self.assertEqual(run_mix.call_args.args[0], intent)
        self.assertIn("Включил твой топ.", json.loads(body)["choices"][0]["message"]["content"])

    def test_early_skip_and_seek_do_not_become_listening_history(self):
        lines = [
            f'2026-12-15 06:05:00.000: playing {SKIPPED} "Skipped" by "Artist" [0:00 / 3:00]',
            f'2026-12-15 06:05:10.000: playing {SKIPPED} "Skipped" by "Artist" [2:30 / 3:00]',
        ]
        lines += [
            f'2026-12-15 06:{6 + i // 6:02}:{i % 6 * 10:02}.000: playing '
            f'{FAVORITE} "Favorite" by "Artist" [{i // 6}:{i % 6 * 10:02} / 3:00]'
            for i in range(10)
        ]
        plays, seen = mix.parse_plays("\n".join(lines))
        self.assertEqual([(row[0], row[-1]) for row in plays], [(FAVORITE, 90)])
        self.assertIn(("skipped", "artist"), seen)

    def test_spotify_match_checks_artist_and_title(self):
        matches = [
            {"uri": SKIPPED, "name": "Favorite", "artists": [{"name": "Wrong artist"}]},
            {"uri": FAVORITE, "name": "Favorite", "artists": [{"name": "Artist"}]},
        ]
        with patch.object(mix.jt, "_spotify_search", return_value=matches):
            result = mix._match_spotify({"title": "Favorite", "artist": {"name": "Artist"}}, "", "token", time.monotonic() + 2)
        self.assertEqual(result, (FAVORITE, "Favorite", "Artist"))

    def test_market_relink_requires_matching_recording_in_requested_context(self):
        state = {"is_active": True, "status": "playing", "context": {"uri": FAVORITE}, "item": {
            "uri": SKIPPED,
            "decorations": {
                "identity": {"name": "Favorite"},
                "creators": [{"entity": {"decorations": {"identity": {"name": "Artist"}}}}],
            },
        }}
        self.assertTrue(mix._playing_track(state, FAVORITE, "Favorite", "Artist"))
        self.assertFalse(mix._playing_track(state, FAVORITE, "Favorite", "Wrong artist"))
        state["status"] = "buffering"
        self.assertFalse(mix._playing_track(state, FAVORITE, "Favorite", "Artist"))

    def test_mix_schedules_locally_only_after_playback_confirmation(self):
        history = [(FAVORITE, "Favorite", "Artist")]
        recommendations = [(SKIPPED, "Similar", "Another artist"), (FAVORITE, "Favorite", "Artist")]
        current = json.dumps({"is_active": True, "status": "playing", "item": {"uri": SKIPPED}})
        with (patch.object(mix, "_history", return_value=(history, set())) as read_history,
              patch.object(mix, "_recommend", return_value=recommendations) as recommend,
              patch.object(mix.jt, "_station_soloist", side_effect=[current, "", current]) as station,
              patch.object(mix, "_schedule") as schedule,
              patch.object(mix.jt, "_CACHE", {})):
            reply = mix.play_mix({"mood": "any"}, time.monotonic() + 10)
        read_history.assert_called_once_with(None)
        self.assertEqual(recommend.call_args.args[0], history)
        self.assertEqual([call.args[0] for call in station.call_args_list], [
            "now --json", f"play {SKIPPED}", "now --json",
        ])
        schedule.assert_called_once()
        self.assertEqual(schedule.call_args.args[:2], (recommendations[0], recommendations[1:]))
        self.assertIn("Включил «Similar»", reply)

    def test_no_match_leaves_playback_alone(self):
        with (patch.object(mix, "_history", return_value=([(FAVORITE, "Favorite", "Artist")], set())),
              patch.object(mix, "_recommend", return_value=[]),
              patch.object(mix.jt, "_station_soloist") as station):
            self.assertIn("Не нашёл", mix.play_mix({"mood": "any"}, time.monotonic() + 10))
        station.assert_not_called()

    def test_personal_top_uses_the_supplied_year(self):
        with patch.object(mix, "_history", return_value=([], set())) as history:
            reply = mix.play_mix({"mode": "top", "top_year": 2025}, time.monotonic() + 10)
        history.assert_called_once_with(2025)
        self.assertIn("за 2025 год", reply)

    def test_upbeat_mix_does_not_fall_back_to_tempo_alone(self):
        ballad = {"id": 1, "title": "Ballad", "artist": {"name": "Another artist"}}
        with (patch.object(mix, "_artist_radio", return_value=[ballad]),
              patch.object(mix, "_tempo", return_value=122),
              patch.object(mix.jt, "_spotify_web_token", return_value="token"),
              patch.object(mix, "_match_spotify", return_value=None) as match):
            tracks = mix._recommend([(FAVORITE, "Favorite", "Artist")], set(), {"mood": "upbeat"}, time.monotonic() + 5)
        self.assertEqual(tracks, [])
        self.assertEqual([call.args[1] for call in match.call_args_list], ["dance", "rock", "electronic"])

    def test_direct_search_obeys_artist_seen_and_playability(self):
        hits = [
            {"uri": FAVORITE, "name": "Favorite", "artists": [{"name": "Artist"}]},
            {"uri": FAVORITE, "name": "Wrong", "artists": [{"name": "Other"}]},
            {"uri": FAVORITE, "name": "Locked", "artists": [{"name": "Artist"}], "is_playable": False},
            {"uri": SKIPPED, "name": "New", "artists": [{"name": "Artist"}]},
        ]
        with (patch.object(mix.jt, "_CACHE", {}),
              patch.object(mix.jt, "_spotify_web_token", side_effect=[TimeoutError(), "token"]),
              patch.object(mix.jt, "_spotify_search", return_value=hits) as search,
              patch.object(mix, "_artist_radio", return_value=[])):
            tracks = mix._recommend([(FAVORITE, "Favorite", "Artist")], {("favorite", "artist")},
                                    {"genre": "rock"}, time.monotonic() + 5)
        self.assertEqual(tracks, [(SKIPPED, "New", "Artist")])
        self.assertIn('genre:"rock"', search.call_args.args[0])

    def test_history_fallback_skips_latest_and_recent_and_checks_confirmation(self):
        third = "spotify:track:" + "C" * 22
        history = [(FAVORITE, "Latest", "Artist"), (SKIPPED, "Recent", "Other"), (third, "Older", "Third")]
        current = json.dumps({"is_active": True, "status": "playing", "item": {"uri": third}})
        trace = {}
        with (patch.object(mix.jt, "_CACHE", {}),
              patch.object(mix, "_history", return_value=(history, set())),
              patch.object(mix, "_recommend", side_effect=TimeoutError()),
              patch.object(mix.jt, "_station_soloist", side_effect=[current, "", current]) as station):
            mix.jt._cache_set("spotify_mix_recent_choices", [("recent", "other")])
            reply = mix.play_mix({"mode": "similar"}, time.monotonic() + 8, trace)
        self.assertEqual(trace, {"fallback": "history_catalog_error", "outcome": "confirmed", "planned_next": 0})
        self.assertIn("По истории колонки", reply)
        self.assertEqual(station.call_args_list[1].args[0], "play " + third)

    def test_history_does_not_override_constraints(self):
        rows = [(FAVORITE, "One", "Artist"), (SKIPPED, "Two", "Other")]
        with (patch.object(mix, "_history", return_value=(rows, set())),
              patch.object(mix, "_recommend", return_value=[]),
              patch.object(mix.jt, "_station_soloist") as station):
            for intent in ({"genre": "rock"}, {"reference_artist": "Artist"}, {"mood": "calm"},
                           {"mood": "upbeat"}, {"new_only": True}):
                self.assertIn("Не нашёл", mix.play_mix(intent, time.monotonic() + 8))
            station.assert_not_called()

    def test_delayed_playlist_confirmation_never_replays(self):
        uri = "spotify:playlist:" + "A" * 22
        clock = [0.0]

        def wait(seconds):
            clock[0] += seconds

        def station(command, timeout):
            if command == "now --json":
                wait(0.65)
                return json.dumps({"is_active": True, "status": "playing" if clock[0] > 2 else "buffering",
                                   "context": {"uri": uri}, "item": {"uri": FAVORITE}})
            return ""

        with (patch.object(mix.jt, "_station_soloist", side_effect=station) as ctl,
              patch.object(mix.jt, "_spotify_web_token", return_value="token"),
              patch.object(mix.jt, "_spotify_search", return_value=[{"uri": uri, "name": "Focus"}]),
              patch.object(time, "monotonic", side_effect=lambda: clock[0]),
              patch.object(time, "sleep", side_effect=wait)):
            result = mix.jt.spotify_play_search("Focus", "playlist", deadline=5)
        self.assertEqual(result["outcome"], "confirmed")
        self.assertEqual(sum(c.args[0].startswith("play ") for c in ctl.call_args_list), 1)

    def test_stale_track_in_target_context_does_not_replay_or_queue(self):
        rows = [(FAVORITE, "One", "Artist"), (SKIPPED, "Two", "Other")]
        stale = json.dumps({"is_active": True, "status": "playing",
                            "context": {"uri": FAVORITE}, "item": {"uri": SKIPPED}})
        trace = {}
        clock = [0.0]
        with (patch.object(mix, "_history", return_value=(rows, set())),
              patch.object(mix.jt, "_station_soloist", return_value=stale) as ctl,
              patch.object(time, "monotonic", side_effect=lambda: clock[0]),
              patch.object(time, "sleep", side_effect=lambda seconds: clock.__setitem__(0, clock[0] + seconds))):
            mix.play_mix({"mode": "top"}, 3, trace)
        self.assertEqual(trace["outcome"], "state_unconfirmed")
        self.assertEqual([c.args[0] for c in ctl.call_args_list if c.args[0] != "now --json"], ["play " + FAVORITE])
        self.assertLessEqual(clock[0], 3)

    def test_calm_fallback_requires_a_quiet_version(self):
        items = [{"uri": FAVORITE, "name": "Song", "artists": [{"name": "Artist"}]},
                 {"uri": SKIPPED, "name": "Song (Acoustic)", "artists": [{"name": "Artist"}]}]
        with patch.object(mix.jt, "_spotify_search", return_value=items):
            tracks = mix._artist_tracks("Artist", "", "token", time.monotonic() + 2, quiet=True)
        self.assertEqual(tracks, [(SKIPPED, "Song (Acoustic)", "Artist")])
        with patch.object(mix.jt, "_CACHE", {}):
            self.assertEqual(mix._history_mix([(FAVORITE, "First", "Artist"),
                                               (FAVORITE, "Loud", "Artist"), *tracks], quiet=True), tracks)

    def test_genre_search_and_multi_artist_reference_fallback(self):
        rows = [(FAVORITE, "Pyro", "Chester Young")]
        genre_items = [
            {"uri": FAVORITE, "name": "Holocene", "artists": [{"name": "Bon Iver"}]},
            {"uri": SKIPPED, "name": "Anchor", "artists": [{"name": "Novo Amor"}]},
        ]
        with (patch.object(mix.jt, "_spotify_web_token", return_value="token"),
              patch.object(mix, "_artist_radio", return_value=[]),
              patch.object(mix.jt, "_spotify_search", return_value=genre_items)):
            tracks = mix._recommend(rows, set(), {"mode": "similar", "mood": "calm", "genre": "indie folk"}, time.monotonic() + 5)
        self.assertEqual([t[1] for t in tracks], ["Holocene", "Anchor"])

        radio_calls = []
        def fake_radio(seed, deadline):
            radio_calls.append(seed[1])
            return [{"id": 1, "title": "State Lines", "artist": {"name": "Novo Amor"}}]
        with (patch.object(mix.jt, "_spotify_web_token", return_value="token"),
              patch.object(mix.jt, "_CACHE", {}),
              patch.object(mix, "_artist_radio", side_effect=fake_radio),
              patch.object(mix, "_tempo", return_value=80.0),
              patch.object(mix, "_match_spotify", side_effect=lambda t, g, tok, dl: (FAVORITE, "State Lines", "Novo Amor") if not g else None)):
            tracks = mix._recommend(rows, set(), {"mode": "similar", "mood": "calm", "genre": "indie folk",
                                                  "reference_artist": "Novo Amor, Bon Iver"}, time.monotonic() + 5)
        self.assertEqual(radio_calls, ["Novo Amor", "Bon Iver"])
        self.assertEqual(tracks, [(FAVORITE, "State Lines", "Novo Amor")])

class SlowStationTest(unittest.TestCase):
    def test_missing_status_does_not_block_play_or_force_activation(self):
        current = json.dumps({"is_active": True, "status": "playing", "item": {"uri": FAVORITE}})
        with (patch.object(mix.jt, "_station_soloist", side_effect=[TimeoutError(), "", current]) as ctl,
              patch.object(mix.jt, "_CACHE", {})):
            step = {}
            mix.play_tracks([(FAVORITE, "Song", "Artist")], time.monotonic()+15, step)
            self.assertEqual(step["outcome"], "confirmed")
            self.assertEqual([c.args[0] for c in ctl.call_args_list], ["now --json", "play "+FAVORITE, "now --json"])

    def test_lost_activation_and_play_receipts_use_readback(self):
        inactive = json.dumps({"is_active": False})
        playing = json.dumps({"is_active": True, "status": "playing", "item": {"uri": FAVORITE}})
        with (patch.object(mix.jt, "_station_soloist", side_effect=[inactive, TimeoutError(), TimeoutError(), playing]) as ctl,
              patch.object(mix.jt, "_CACHE", {})):
            step = {}
            mix.play_tracks([(FAVORITE, "Song", "Artist")], time.monotonic()+15, step)
            self.assertEqual(step["outcome"], "confirmed")
            self.assertEqual(step["play_error"], "TimeoutError")
            self.assertEqual(step["activation_error"], "TimeoutError")
            self.assertEqual(sum(c.args[0].startswith("play ") for c in ctl.call_args_list), 1)

class ContinuationTests(unittest.TestCase):
    def run_continuation(self, queue, changed=False, stopped=False):
        import threading
        stop = threading.Event()
        if stopped:
            stop.set()
        state = {"is_active": True, "status": "playing", "position": {"position_ms": 99900},
                 "item": {"uri": FAVORITE, "decorations": {"playback": {"duration_ms": 100000}}}}
        final = {**state, "item": {"uri": SKIPPED}} if changed else state
        with (patch.object(mix.jt, "_spotify_state", side_effect=[state, final]),
              patch.object(mix.jt, "_station_soloist", side_effect=[queue, ""]) as station,
              patch.object(mix.jt, "_verify_spotify_target", return_value="confirmed"),
              patch.object(mix.jt, "_CACHE", {})):
            mix._continue_mix((FAVORITE, "A", "Band"), [(SKIPPED, "B", "Other")], stop, lambda: False)
            return [c.args[0] for c in station.call_args_list]

    def test_automatic_continuation_respects_manual_changes(self):
        self.assertEqual(self.run_continuation("1. [queue] Song"), ["queue 1"])
        self.assertEqual(self.run_continuation("", changed=True), ["queue 1"])
        self.assertEqual(self.run_continuation("", stopped=True), [])
        self.assertEqual(self.run_continuation("1. [autoplay] Song"), ["queue 1", "play " + SKIPPED])

    def test_automatic_continuation_plays_all_remaining_tracks(self):
        import threading
        third = "spotify:track:" + "C" * 22
        stop = threading.Event()
        s1 = {"is_active": True, "status": "playing", "position": {"position_ms": 99900},
              "item": {"uri": FAVORITE, "decorations": {"playback": {"duration_ms": 100000}}}}
        s2 = {"is_active": True, "status": "playing", "position": {"position_ms": 99900},
              "item": {"uri": SKIPPED, "decorations": {"playback": {"duration_ms": 100000}}}}
        with (patch.object(mix.jt, "_spotify_state", side_effect=[s1, s1, s2, s2]),
              patch.object(mix.jt, "_station_soloist", side_effect=["", "", "", ""]) as station,
              patch.object(mix.jt, "_verify_spotify_target", return_value="confirmed"),
              patch.object(mix.jt, "_CACHE", {})):
            mix._continue_mix((FAVORITE, "A", "Band"), [(SKIPPED, "B", "Other"), (third, "C", "Third")], stop, lambda: False)
            recent = mix.jt._cache_get("spotify_mix_recent_choices", 60)
        self.assertEqual([c.args[0] for c in station.call_args_list],
                         ["queue 1", "play " + SKIPPED, "queue 1", "play " + third])
        self.assertEqual(recent, [("b", "other"), ("c", "third")])

    def test_artist_context_requires_the_right_performer(self):
        uri = "spotify:artist:" + "A"*22
        state = {"is_active": True, "status": "playing", "item": {},
                 "context": {"uri": "spotify:list:popular-release-segments-main-roles:artist_" + "A"*22}}
        with patch.object(mix.jt, "_spotify_item_identity", return_value=("Title", ["Band"])):
            self.assertTrue(mix.jt._spotify_target_playing(state, uri, "artist", "Band", []))
            self.assertFalse(mix.jt._spotify_target_playing(state, uri, "artist", "Other", []))
            state["context"]["uri"] = "spotify:artist:" + "B"*22
            self.assertFalse(mix.jt._spotify_target_playing(state, uri, "artist", "Band", []))

    def test_soloist_not_logged_in_fails_fast_and_sets_clear_issue(self):
        import subprocess
        mix.jt.clear_spotify_issue()
        err = subprocess.CalledProcessError(3, "ssh", output="error: not logged in\n")
        try:
            trace = {}
            with (patch.object(mix.jt, "_spotify_state", return_value={}),
                  patch.object(mix.jt, "_station_soloist", side_effect=err),
                  patch.object(mix.jt, "_verify_spotify_target") as verify):
                reply = mix.play_tracks([(FAVORITE, "A", "Band")], time.monotonic() + 30, trace)
            self.assertEqual(trace["outcome"], "not_logged_in")
            self.assertEqual(trace["play_error"], "not_logged_in")
            self.assertIn("Spotify", reply)
            verify.assert_not_called()
            self.assertEqual(mix.jt.get_spotify_issue()["code"], "not_logged_in")

            mix.jt.clear_spotify_issue()
            target = dict(uri=FAVORITE, name="A", creators=["Band"], kind="track")
            with (patch.object(mix.jt, "_spotify_lookup", return_value=target),
                  patch.object(mix.jt, "_station_soloist", side_effect=err),
                  patch.object(mix.jt, "_verify_spotify_target") as verify):
                res = mix.jt.spotify_play_search("A", deadline=time.monotonic() + 30)
            self.assertEqual(res["outcome"], "not_logged_in")
            self.assertIn("Spotify", res["error"])
            verify.assert_not_called()

            mix.jt.clear_spotify_issue()
            with patch.object(mix.jt, "_station_soloist", side_effect=err):
                ctrl = mix.jt.spotify_control("play", deadline=time.monotonic() + 30)
                now = mix.jt.spotify_now_playing()
            self.assertEqual(ctrl["outcome"], "not_logged_in")
            self.assertEqual(now["outcome"], "not_logged_in")

            with patch.object(mix.jt, "_station_soloist", return_value='{"is_active": false}'):
                state = mix.jt._spotify_state(time.monotonic() + 10)
            self.assertEqual(state, {"is_active": False})
            self.assertIsNone(mix.jt.get_spotify_issue())
        finally:
            mix.jt.clear_spotify_issue()

    def test_station_ssh_unlinks_stale_control_socket_on_255(self):
        import subprocess
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            ctl = Path(td) / "ctl-test"
            ctl.write_text("stale", encoding="utf-8")
            err = subprocess.CalledProcessError(255, "ssh", output="connection closed")
            with (patch.object(mix.jt, "_cfg", return_value={"station": {"ip": "192.0.2.55", "ssh_port": 2222}}),
                  patch.object(mix.jt.ZC, "get_ssh_control_path", return_value=ctl),
                  patch.object(mix.jt.subprocess, "check_output", side_effect=err)):
                with self.assertRaises(subprocess.CalledProcessError):
                    mix.jt._station_ssh("echo OK", timeout=5.0)
            self.assertFalse(ctl.exists())

    def test_soloist_not_running_and_not_installed_return_friendly_instructions(self):
        import subprocess
        mix.jt.clear_spotify_issue()
        cases = (
            (subprocess.CalledProcessError(2, "ssh", output="error: cannot determine websocket port\n"), "soloist_not_running", "запускается"),
            (subprocess.CalledProcessError(127, "ssh", output="sh: /bkupgrade/data/local/opt/soloist/bin/soloist: No such file or directory\n"), "soloist_not_installed", "не установлен"),
            (subprocess.CalledProcessError(3, "ssh", output="error: not logged in\n"), "not_logged_in", "привязан"),
        )
        try:
            target = dict(uri=FAVORITE, name="A", creators=["Band"], kind="track")
            for err, expected_code, expected_word in cases:
                mix.jt.clear_spotify_issue()
                trace = {}
                with (patch.object(mix.jt, "_spotify_state", return_value={}),
                      patch.object(mix.jt, "_station_soloist", side_effect=err),
                      patch.object(mix.jt, "_verify_spotify_target") as verify):
                    reply = mix.play_tracks([(FAVORITE, "A", "Band")], time.monotonic() + 30, trace)
                self.assertEqual(trace["outcome"], expected_code)
                self.assertEqual(trace["play_error"], expected_code)
                self.assertIn(expected_word, reply)
                verify.assert_not_called()
                self.assertEqual(mix.jt.get_spotify_issue()["code"], expected_code)

                mix.jt.clear_spotify_issue()
                with (patch.object(mix.jt, "_spotify_lookup", return_value=target),
                      patch.object(mix.jt, "_station_soloist", side_effect=err),
                      patch.object(mix.jt, "_verify_spotify_target") as verify):
                    res = mix.jt.spotify_play_search("A", deadline=time.monotonic() + 30)
                self.assertEqual(res["outcome"], expected_code)
                self.assertIn(expected_word, res["error"])
                verify.assert_not_called()

                mix.jt.clear_spotify_issue()
                with patch.object(mix.jt, "_station_soloist", side_effect=err):
                    ctrl = mix.jt.spotify_control("play", deadline=time.monotonic() + 30)
                    now = mix.jt.spotify_now_playing()
                self.assertEqual(ctrl["outcome"], expected_code)
                self.assertIn(expected_word, ctrl["error"])
                self.assertEqual(now["outcome"], expected_code)
                self.assertIn(expected_word, now["error"])
        finally:
            mix.jt.clear_spotify_issue()
