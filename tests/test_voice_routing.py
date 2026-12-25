import importlib.util
import json
from pathlib import Path
import time
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("voice_proxy", Path(__file__).resolve().parents[1] / "gemini-proxy.py")
proxy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(proxy)


class VoiceRoutingTest(unittest.TestCase):
    def chat(self, text, previous=""):
        handler = object.__new__(proxy.GeminiProxyHandler)
        handler.path = "/v1/chat/completions"
        handler.client_address = ("127.0.0.1", 0)
        messages = [{"role": "assistant", "content": previous}] if previous else []
        messages.append({"role": "user", "content": text})
        self.trace = {"steps": [], "upstream": []}
        _, _, data = handler._run_chat_with_tools({"messages": messages}, {}, time.monotonic(), self.trace)
        return json.loads(data)["choices"][0]["message"]["content"]

    def test_local_replies_do_not_start_another_dialogue(self):
        with patch.object(proxy.JT, "select_tools_and_preload") as router:
            for text in ("Ложное срабатывание", "Не подслушивай, я не звал тебя!"):
                self.assertIn("Молчу.", self.chat(text))
            self.assertIn("Пожалуйста.", self.chat("Спасибо!"))
            router.assert_not_called()

    def test_short_greetings_stay_local_but_requests_continue(self):
        with (patch.object(proxy, "upstream_request") as model,
              patch.object(proxy.JT, "select_tools_and_preload", side_effect=RuntimeError("routed"))):
            for text, expected in (("Доброе утро!", "Доброе утро"), ("Я говорю доброе утро", "Доброе утро"),
                                   ("Спокойной ночи, Джарвис", "Сладких снов")):
                self.assertIn(expected, self.chat(text))
                self.assertEqual(self.trace["finish"], "local_greeting")
                self.assertFalse(self.trace["steps"])
            with self.assertRaisesRegex(RuntimeError, "routed"):
                self.chat("Доброе утро, что в календаре?")
            model.assert_not_called()

    def test_wake_music_uses_gemini_selection_and_never_playlist_search(self):
        first = "Нормально, включи что-нибудь для пробуждения"
        second = "Музыку для пробуждения включи мне"
        self.assertTrue(proxy.outcomes.possible_repeat(second, first))
        self.assertFalse(proxy.outcomes.possible_repeat("Включи музыку для работы", first))
        with (patch.object(proxy.music, "select", return_value=[("uri", "title", "artist")]) as select,
              patch.object(proxy.spotify_mix, "play_tracks", return_value="Включил") as play,
              patch.object(proxy.JT, "spotify_play_search", side_effect=AssertionError)):
            for text in (first, second, "Поставь мне музыку, чтобы проснуться",
                         "Включи какую-нибудь утреннюю музыку", "Включи что нибудь для утра",
                         "Включи утреннюю для пробуждения", "Включи утреннюю музыку для пробуждения",
                         "Утреннюю музыку включи мне", "Джарвис, поставь утренний плейлист"):
                self.assertIn("Включил", self.chat(text))
                self.assertEqual(select.call_args.args[:2], (text, "wake_music"))
                self.assertEqual(self.trace["intent_hints"], ["spotify.play"])
                play.assert_called_once()
                play.reset_mock()
            self.chat("Включи утреннюю русскую музыку")
            self.assertEqual(select.call_args.args[1], "wake_music_ru")
        for text in ("не включи музыку для пробуждения", "включи что нибудь для пробуждения на ютуб",
                     "музыка для пробуждения", "включи свет для пробуждения", "не включи утреннюю музыку",
                     "включи утреннюю музыку на youtube", "включи инди фолк в яндекс музыке",
                     "включи утреннюю музыку завтра", "включи инди фолк bon iver"):
            self.assertIsNone(proxy.outcomes.playlist_scenario(text))

    def test_unprompted_word_cannot_launch_music(self):
        call = {"function": {"name": "spotify_play_search", "arguments": '{"query":"Muse"}'}}
        response = {"choices": [{"message": {"tool_calls": [call]}}]}
        with (patch.object(proxy, "upstream_request", return_value=(200, "application/json", json.dumps(response).encode(), False)),
              patch.object(proxy.JT, "spotify_play_search", return_value={"outcome": "no_match"}) as play):
            self.assertIn("Что включить?", self.chat("Стахановша"))
            play.assert_not_called()
            self.chat("Muse", "Какого исполнителя включить?")
            play.assert_called_once()

    def test_short_confirmation_accepts_music_proposal_without_question_mark(self):
        call = {"function": {"name": "spotify_play_mix", "arguments": '{"mode":"similar","reference_artist":"Bon Iver"}'}}
        response = {"choices": [{"message": {"tool_calls": [call]}}]}
        with (patch.object(proxy, "upstream_request", return_value=(200, "application/json", json.dumps(response).encode(), False)),
              patch.object(proxy.spotify_mix, "play_mix", return_value="Включил «Holocene» — Bon Iver.") as play):
            reply = self.chat("Давай", "Давай попробую ещё раз пробиться, сейчас прямо через Bon Iver зайду.")
            self.assertIn("Bon Iver", reply)
            play.assert_called_once()

    def test_activity_music_does_not_substitute_public_playlist(self):
        with (patch.object(proxy.music, "select", return_value=[]) as select,
              patch.object(proxy.JT, "spotify_play_search", side_effect=AssertionError)):
            for text, scenario in (("Включи музыку для чайной церемонии", "tea_music"),
                                   ("Музыка для чайной церемонии, включи", "tea_music"),
                                   ("Включи какую-нибудь фоновую музыку для работы", "focus_music"),
                                   ("Поставь инди-фолк", "indie_folk")):
                self.assertIn("ориентир", self.chat(text))
                self.assertEqual(select.call_args.args[1], scenario)
                self.assertEqual(self.trace["steps"][0]["outcome"], "no_tracks")

    def test_empty_playlist_search_does_not_play_a_track(self):
        with (patch.object(proxy.JT, "_spotify_web_token", return_value="fake"),
              patch.object(proxy.JT, "_spotify_search", return_value=[]) as search,
              patch.object(proxy.JT, "_spotify_play_uri") as play):
            self.assertEqual(proxy.JT.spotify_play_search("deep focus", "playlist")["outcome"], "no_match")
            search.assert_called_once()
            play.assert_not_called()

    def test_spotify_search_retries_transient_network_error(self):
        hit = [{"uri": "spotify:track:" + "A" * 22, "name": "Adamant", "artists": [{"name": "Artist"}]}]
        with (patch.object(proxy.JT, "_spotify_web_token", return_value="fake"),
              patch.object(proxy.JT, "_spotify_search", side_effect=[OSError("timeout"), hit]) as search,
              patch.object(proxy.JT, "_spotify_play_uri"),
              patch.object(proxy.JT, "_verify_spotify_target", return_value="confirmed")):
            result = proxy.JT.spotify_play_search("adamant", "track", deadline=time.monotonic() + 5)
        self.assertEqual(result["outcome"], "confirmed")
        self.assertEqual(search.call_count, 2)

    def test_pick_spotify_item_prefers_exact_artist_and_query_words(self):
        artist_hits = [
            {"uri": "spotify:artist:" + "A" * 22, "name": "Themis Adamantidis"},
            {"uri": "spotify:artist:" + "B" * 22, "name": "Adamant"},
        ]
        self.assertEqual(proxy.JT._pick_spotify_item(artist_hits, "adamant", "artist")["name"], "Adamant")

        track_hits = [
            {"uri": "spotify:track:" + "A" * 22, "name": "Любовь", "artists": [{"name": "Pornofilmy"}]},
            {"uri": "spotify:track:" + "B" * 22, "name": "Гроза", "artists": [{"name": "Adamant"}]},
        ]
        self.assertEqual(proxy.JT._pick_spotify_item(track_hits, "adamant танцуем под дождем", "track")["name"], "Гроза")

    def test_retry_uses_only_remaining_time(self):
        with (patch.object(proxy, "_shared_conn", None),
              patch.object(proxy.time, "monotonic", side_effect=[0, 0, 4]),
              patch.object(proxy.http.client, "HTTPSConnection") as connect):
            connect.return_value.request.side_effect = OSError()
            with self.assertRaises(OSError):
                proxy.upstream_request("POST", "/", b"", {}, timeout=5)
            self.assertEqual([c.kwargs["timeout"] for c in connect.call_args_list], [5, 1])

    def test_missing_mode_from_gemini_still_gets_personal_selection(self):
        call = {"function": {"name": "spotify_play_mix", "arguments": '{"mood":"calm"}'}}
        raw = json.dumps({"choices": [{"message": {"tool_calls": [call]}}]}).encode()
        with (patch.object(proxy, "upstream_request", return_value=(200, "", raw, False)),
              patch.object(proxy.music, "select", return_value=[]) as select):
            self.chat("Подбери неспешную музыку")
            select.assert_called_once()
            self.assertEqual(self.trace["finish"], "personal_mix")

    def test_model_plans_second_spelling_and_timeout_falls_back(self):
        args = {"query": "Бон Айвер Холоссин", "kind": "track", "fallback_query": "Bon Iver Holocene"}
        call = {"function": {"name": "spotify_play_search", "arguments": json.dumps(args)}}
        raw = json.dumps({"choices": [{"message": {"tool_calls": [call]}}]}).encode()
        with (patch.object(proxy, "upstream_request", side_effect=[
                TimeoutError(), (200, "application/json", raw, False)]) as model,
              patch.object(proxy.JT, "spotify_play_search", side_effect=[
                {"outcome": "no_match"}, {"outcome": "confirmed", "name": "Holocene"}]) as search):
            self.assertIn("Holocene", self.chat("Включи Бон Айвер Холоссин"))
            self.assertEqual(search.call_args.args[:3], ("Bon Iver Holocene", "track", False))
            self.assertEqual(model.call_count, 2)
            self.assertEqual(model.call_args_list[0].kwargs["timeout"], proxy.ACTION_TIMEOUT)
            fallback = json.loads(model.call_args.args[2])
            self.assertEqual(fallback["model"], proxy.FALLBACK_MODELS[0])
            self.assertNotIn("reasoning_effort", fallback)
            self.assertEqual(self.trace["steps"][0]["recovery"], "gemini_plan")

    def test_rewrite_waits_for_model_and_cannot_select_a_tool(self):
        def rewrite(body, timeout, model):
            payload = json.loads(body)
            self.assertNotIn("tools", payload)
            self.assertNotIn("reasoning_effort", payload)
            self.assertGreater(timeout, 0)
            content = json.dumps({"query": "Bon Iver", "tool": "telegram_send_message"})
            return 200, "", json.dumps({"choices": [{"message": {"content": content}}]}), False
        fn = proxy._alternative_query
        self.assertEqual(fn("Бон Айвер", "artist", rewrite, time.monotonic()+9), ("Bon Iver", "gemini_rewrite"))
        self.assertEqual(fn("Bon Iver", "artist", rewrite, time.monotonic()+9), (None, None))
        self.assertEqual(fn("Бон Айвер", "artist", None, time.monotonic()+3), (None, None))

    def test_no_replay_when_dispatch_timed_out(self):
        target = dict(uri="spotify:track:"+"D"*22, name="Track", creators=[], kind="track")
        with (patch.object(proxy.JT, "_spotify_lookup", return_value=target),
              patch.object(proxy.JT, "_station_soloist", side_effect=TimeoutError()) as station,
              patch.object(proxy.JT, "_verify_spotify_target", return_value="confirmed") as verify):
            result = proxy.JT.spotify_play_search("Track", deadline=time.monotonic()+6)
            self.assertEqual(result["outcome"], "confirmed")
            self.assertTrue(result["dispatch_uncertain"])
            station.assert_called_once()
            verify.assert_called_once()

    def test_catalog_outage_uses_only_confirmed_exact_cache(self):
        target = dict(uri="spotify:playlist:"+"F"*22, name="Morning", creators=[], kind="playlist")
        failure = {"outcome": "catalog_error"}
        with (patch.object(proxy.JT, "_CACHE", {}),
              patch.object(proxy.JT, "_spotify_lookup", side_effect=[target, failure, failure, failure]),
              patch.object(proxy.JT, "_spotify_play_uri") as play,
              patch.object(proxy.JT, "_verify_spotify_target", return_value="confirmed")):
            def search(query):
                return proxy.JT.spotify_play_search(query, "playlist", deadline=time.monotonic()+6)
            self.assertEqual(search("Morning")["outcome"], "confirmed")
            self.assertEqual(search("Morning")["recovery"], "verified_cache")
            self.assertEqual(search("Night"), failure)
            self.assertEqual(proxy.JT.spotify_play_search("Morning", "track"), failure)
            self.assertEqual(play.call_count, 2)


    def test_catalog_wall_clock_deadline_cannot_trigger_a_late_play(self):
        import threading
        released, done = threading.Event(), threading.Event()
        def stuck(*args):
            released.wait(2)
            done.set()
            return {"uri": "spotify:track:" + "C"*22, "kind": "track", "name": "Late", "creators": []}
        with (patch.object(proxy.JT, "_spotify_lookup", side_effect=stuck),
              patch.object(proxy.JT, "_station_soloist") as ctl):
            start = time.monotonic()
            try:
                result = proxy.JT.spotify_play_search("Late", deadline=start + 0.12)
                self.assertLess(time.monotonic()-start, 0.6)
                self.assertEqual(result["outcome"], "budget_exhausted")
            finally:
                released.set()
            self.assertTrue(done.wait(1))
            ctl.assert_not_called()

    def test_expired_spotify_token_is_refreshed(self):
        import urllib.error
        hit = {"uri": "spotify:track:" + "A"*22, "name": "Track"}
        with (patch.object(proxy.JT, "_CACHE", {}),
              patch.object(proxy.JT, "_spotify_web_token", side_effect=["expired", "fresh"]),
              patch.object(proxy.JT, "_spotify_search", side_effect=[
                  urllib.error.HTTPError("", 401, "", {}, None), [hit]]) as search):
            proxy.JT._cache_set("spotify_web_token", "expired")
            self.assertEqual(proxy.JT._spotify_lookup("Track", "track", time.monotonic()+3)["uri"], hit["uri"])
            self.assertEqual(search.call_args.args[2], "fresh")
            self.assertNotIn("spotify_web_token", proxy.JT._CACHE)

    def test_pause_checks_uncertain_dispatch_before_retry(self):
        paused = json.dumps({"is_active": True, "status": "paused"})
        for replies, commands in (
                ([TimeoutError(), paused], ["pause", "now --json"]),
                ([TimeoutError(), "{}", "", paused], ["pause", "now --json", "pause", "now --json"])):
            with (patch.object(proxy.JT, "_station_soloist", side_effect=replies) as ctl,
                  patch.object(proxy, "upstream_request", side_effect=AssertionError)):
                self.assertIn("Пауза.", self.chat("Поставь музыку на паузу"))
                self.assertEqual([c.args[0] for c in ctl.call_args_list], commands)
                self.assertTrue(self.trace["steps"][0]["dispatch_uncertain"])

    def test_named_playlist_rejects_unrequested_variant_and_finds_artist_collection(self):
        wrong = {"name": "Sample Band for sleep", "uri": "spotify:playlist:"+"W"*22}
        official = {"name": "Sample Band: Complete Discography", "owner": {"display_name": "Sample Band"},
                    "uri": "spotify:playlist:"+"B"*22}
        exact = {"name": "Sample Band", "uri": "spotify:playlist:"+"E"*22}
        with (patch.object(proxy.JT, "_spotify_web_token", return_value="fake"),
              patch.object(proxy.JT, "_spotify_search", side_effect=[[wrong], [exact, official]]) as search):
            target = proxy.JT._spotify_lookup("Sample Band", "playlist", time.monotonic()+5)
            self.assertEqual(target["uri"], official["uri"])
            self.assertEqual(target["creators"], ["Sample Band"])
            self.assertEqual(search.call_args.kwargs["offset"], 10)
        with (patch.object(proxy.JT, "_spotify_web_token", return_value="fake"),
              patch.object(proxy.JT, "_spotify_search", return_value=[wrong]),
              patch.object(proxy.JT, "_spotify_play_uri") as play):
            result = proxy.JT.spotify_play_search("Sample Band", "playlist")
            self.assertEqual(result["outcome"], "no_match")
            play.assert_not_called()

    def test_artist_playlist_cannot_confirm_an_unrelated_queued_track(self):
        uri = "spotify:playlist:"+"B"*22
        state = {"is_active": True, "status": "playing", "context": {"uri": uri}, "item": {}}
        with patch.object(proxy.JT, "_spotify_item_identity", return_value=("Other", ["Other Band"])):
            self.assertFalse(proxy.JT._spotify_target_playing(state, uri, "playlist", "Discography", ["Sample Band"]))
        with patch.object(proxy.JT, "_spotify_item_identity", return_value=("Song", ["Sample Band"])):
            self.assertTrue(proxy.JT._spotify_target_playing(state, uri, "playlist", "Discography", ["Sample Band"]))

    def test_chosen_artist_and_correction_do_not_go_through_gemini(self):
        with (patch.object(proxy.JT, "preferred_artist", return_value={"kind": "artist"}),
              patch.object(proxy.JT, "spotify_play_search", return_value={"outcome": "confirmed", "name": "Группа"}) as play,
              patch.object(proxy, "upstream_request", side_effect=AssertionError)):
            for text in ("Включи гости гаррисона", "Не то гости гаррисона я просил"):
                self.assertIn("Включил", self.chat(text))
                self.assertEqual(play.call_args.args[:2], ("гости гаррисона", "artist"))
                play.assert_called_once()
                play.reset_mock()

    def test_discovery_and_freshness_requests_route_locally_to_personal_mix(self):
        with (patch.object(proxy.music, "select", return_value=[("uri", "Fresh", "Artist")]) as select,
              patch.object(proxy.spotify_mix, "play_tracks", return_value="Включил «Fresh» — Artist."),
              patch.object(proxy, "upstream_request", side_effect=AssertionError)):
            self.assertIn("Fresh", self.chat("Включи что нибудь новенькое"))
            self.assertTrue(select.call_args.kwargs["new_only"])
            self.assertIsNone(select.call_args.kwargs["freshness"])

            self.assertIn("Fresh", self.chat("Включи что нибудь новенькое что я не слушал"))
            self.assertTrue(select.call_args.kwargs["new_only"])
            self.assertIsNone(select.call_args.kwargs["freshness"])

            self.assertIn("Fresh", self.chat("Включи новинки за этот месяц"))
            self.assertTrue(select.call_args.kwargs["new_only"])
            self.assertEqual(select.call_args.kwargs["freshness"], "month")

            self.assertIn("Fresh", self.chat("Поставь свежие релизы этого года"))
            self.assertTrue(select.call_args.kwargs["new_only"])
            self.assertEqual(select.call_args.kwargs["freshness"], "year")

        with (patch.object(proxy.JT, "select_tools_and_preload", side_effect=RuntimeError("routed")),
              patch.object(proxy.music, "select", side_effect=AssertionError)):
            for blocked in ("Не включай новинки", "Включи новинки на ютубе", "Включи новости за этот месяц"):
                with self.assertRaisesRegex(RuntimeError, "routed"):
                    self.chat(blocked)

    def test_local_spotify_control_matches_explicit_and_active_playback_only(self):
        with (patch.object(proxy.JT, "spotify_control", return_value={"outcome": "confirmed", "action": "next"}) as ctrl,
              patch.object(proxy, "upstream_request", side_effect=AssertionError)):
            for phrase in ("Я просил переключить песню", "Переключи песню", "Следующий трек", "Пропусти трек"):
                self.assertIn("Переключил", self.chat(phrase))
                self.assertEqual(ctrl.call_args.args[0], "next")
                self.assertEqual(self.trace["finish"], "local_next")
                ctrl.reset_mock()

        with (patch.object(proxy.JT, "spotify_control", return_value={"outcome": "confirmed", "action": "prev"}) as ctrl,
              patch.object(proxy, "upstream_request", side_effect=AssertionError)):
            self.assertIn("предыдущий", self.chat("Предыдущий трек"))
            self.assertEqual(ctrl.call_args.args[0], "prev")
            self.assertEqual(self.trace["finish"], "local_prev")

        with (patch.object(proxy.JT, "spotify_control", return_value={"outcome": "confirmed", "action": "play"}) as ctrl,
              patch.object(proxy, "upstream_request", side_effect=AssertionError)):
            self.assertIn("Воспроизведение", self.chat("Продолжи музыку"))
            self.assertEqual(ctrl.call_args.args[0], "play")
            self.assertEqual(self.trace["finish"], "local_play")

        # Short contextual phrases trigger locally only when Spotify is active
        with (patch.object(proxy.JT, "spotify_playback_status", return_value="playing"),
              patch.object(proxy.JT, "spotify_control", return_value={"outcome": "confirmed", "action": "next"}) as ctrl,
              patch.object(proxy, "upstream_request", side_effect=AssertionError)):
            for phrase in ("Дальше", "Б**** дальше говорю"):
                self.assertIn("Переключил", self.chat(phrase, "Давай учить английский, выбирай тему."))
                self.assertEqual(ctrl.call_args.args[0], "next")
                self.assertEqual(self.trace["finish"], "local_next")
                ctrl.reset_mock()

        with (patch.object(proxy.JT, "spotify_playback_status", return_value=""),
              patch.object(proxy.JT, "select_tools_and_preload", side_effect=RuntimeError("to_llm")),
              patch.object(proxy.JT, "spotify_control", side_effect=AssertionError)):
            with self.assertRaisesRegex(RuntimeError, "to_llm"):
                self.chat("Дальше", "Давай учить английский, выбирай тему.")
            with self.assertRaisesRegex(RuntimeError, "to_llm"):
                self.chat("Продолжи", "Продолжим урок?")

        with (patch.object(proxy.JT, "spotify_playback_status", return_value="paused"),
              patch.object(proxy.JT, "spotify_control", return_value={"outcome": "confirmed", "action": "play"}) as ctrl,
              patch.object(proxy, "upstream_request", side_effect=AssertionError)):
            self.assertIn("Воспроизведение", self.chat("Продолжи"))
            self.assertEqual(ctrl.call_args.args[0], "play")

        # "Включи что-нибудь другое" must stay on personal mix / LLM, not local_next
        self.assertIsNone(proxy._match_local_spotify_control("включи что нибудь другое"))
        self.assertIsNone(proxy._match_local_spotify_control("поставь другую музыку"))
        self.assertIsNone(proxy._match_local_spotify_control("не переключай песню"))

    def test_station_primary_llm_fails_over_fast_and_still_runs_late_tool_calls(self):
        handler = object.__new__(proxy.GeminiProxyHandler)
        handler.client_address = (proxy.JT.STATION_IP, 0)
        handler.path = "/v1/chat/completions"
        ok_resp = (200, "application/json", json.dumps({"choices": [{"message": {"content": "Ок"}}]}).encode(), False)
        with (patch.object(proxy, "upstream_request", side_effect=[TimeoutError(), ok_resp]) as model,
              patch.object(proxy.JT, "select_tools_and_preload", return_value=("", []))):
            trace = {"upstream": [], "steps": []}
            body = {"messages": [{"role": "user", "content": "Расскажи факт"}]}
            st, _, _ = handler._run_chat_with_tools(body, {}, time.monotonic(), trace)
        self.assertEqual(st, 200)
        self.assertEqual(model.call_count, 2)
        self.assertEqual(model.call_args_list[0].kwargs["timeout"], proxy.STATION_PRIMARY_LLM_TIMEOUT)

        # Even if the model responds late, tool calls must still execute (never aborted with an error)
        call_next = {"function": {"name": "spotify_control", "arguments": '{"action":"next"}'}}
        late_raw = json.dumps({"choices": [{"message": {"tool_calls": [call_next]}}]}).encode()
        with (patch.object(proxy, "upstream_request", return_value=(200, "application/json", late_raw, False)),
              patch.object(proxy.JT, "select_tools_and_preload", return_value=("", [])),
              patch.object(proxy.JT, "spotify_control", return_value={"outcome": "confirmed", "action": "next"}) as ctrl):
            trace = {"upstream": [], "steps": []}
            body = {"messages": [{"role": "user", "content": "Сделай красиво"}]}
            st, _, data = handler._run_chat_with_tools(
                body, {}, time.monotonic() - 25.0, trace
            )
        self.assertEqual(st, 200)
        ctrl.assert_called_once()
        self.assertEqual(ctrl.call_args.args[0], "next")
        self.assertIn("Переключил", json.loads(data)["choices"][0]["message"]["content"])
