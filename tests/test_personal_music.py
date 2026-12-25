import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
import jarvis_music as m

ROWS = [("spotify:track:" + c*22, title, artist, 2, 2)
        for c, title, artist in (("A", "Song", "Example"), ("B", "Утро", "Группа"), ("C", "Day", "Other"))]


class MusicTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        for mock in (patch.object(m.journal, "STATE", Path(temp.name)),
                     patch.object(m, "candidates", return_value=(ROWS, set())),
                     patch.object(m, "_catalog_discover", return_value=[]),
                     patch.object(m.mix, "recent_recommended", return_value=(set(), []))):
            mock.start()
            self.addCleanup(mock.stop)

    def select(self, response, scenario="wake_music", **kwargs):
        self.trace = {}
        def model(body, timeout, model):
            data = json.loads(body)
            self.assertNotIn("tools", data)
            self.assertNotIn("spotify:track:", str(data))
            self.assertEqual(json.loads(data["messages"][1]["content"])["tracks"][0], [1, "Example", "Song", 2, 2])
            if response is None:
                raise TimeoutError()
            raw = json.dumps({"choices": [{"message": {"content": json.dumps(response)}}]})
            return 200, "", raw, False
        return m.select("Утренняя русская музыка" if scenario.endswith("_ru") else "Утренняя музыка",
                        scenario, model, ["test"], time.monotonic()+6, self.trace, **kwargs)

    def test_follows_ranked_ids_and_rejects_arbitrary_uris(self):
        result = self.select({"picks": [3, 3, False, "spotify:track:bad", 0, 20, 1]})
        self.assertEqual(result, [ROWS[2][:3], ROWS[0][:3]])

    def test_similar_artist_requires_exact_match(self):
        plan = {"picks": [2], "similar": [2, "New", "Example Title"]}
        match = ("spotify:track:" + "D"*22, "Example Title", "New")
        with patch.object(m, "_find", return_value=match):
            self.assertEqual(self.select(plan), [match, ROWS[1][:3]])
        with patch.object(m, "_find", side_effect=TimeoutError()):
            self.assertEqual(self.select(plan), [ROWS[1][:3]])
            self.assertEqual(self.select(plan, new_only=True), [])

    def test_cache_is_scoped_and_respects_language(self):
        self.select({"picks":[1,3]})
        self.assertEqual(self.select(None, "wake_music_ru"), [])
        self.assertEqual(self.select({"picks":[1,2]}, "wake_music_ru"), [ROWS[1][:3]])
        self.assertEqual(self.select(None), [ROWS[0][:3], ROWS[2][:3]])
        self.assertEqual(self.trace["selection"], "gemini_cached")
        self.assertEqual(self.select(None, new_only=True), [])

    def test_multiple_discoveries_are_collected_and_prioritize_new_artists(self):
        plan = {
            "picks": [2, 3, 1],
            "similar": [[1, "New", "Missing"], [2, "Second", "Found"], [3, "Third", "OtherTrack"]],
        }
        m1 = ("spotify:track:" + "D"*22, "Found", "Second")
        m2 = ("spotify:track:" + "E"*22, "OtherTrack", "Third")
        with patch.object(m, "_find", side_effect=[None, m1, m2]) as search:
            result = self.select(plan)
            self.assertEqual(result, [m1, m2, ROWS[1][:3], ROWS[2][:3]])
            self.assertEqual(search.call_count, 3)
            self.assertTrue(self.trace["new_artist"])
            self.assertEqual(self.trace["discoveries_count"], 2)

    def test_model_uses_full_deadline_without_artificial_sublimit(self):
        timeouts = []
        plan = {"picks": [1, 2]}
        def model(body, timeout, model_name):
            timeouts.append((model_name, timeout))
            if model_name == "primary":
                return 503, "", b"{}", False
            raw = json.dumps({"choices": [{"message": {"content": json.dumps(plan)}}]})
            return 200, "", raw, False
        trace = {}
        result = m.select("Включи что нибудь для пробуждения", "wake_music", model,
                          ["primary", "fallback"], time.monotonic() + 60, trace)
        self.assertEqual(result, [ROWS[0][:3], ROWS[1][:3]])
        self.assertEqual([name for name, _ in timeouts], ["primary", "fallback"])
        self.assertGreater(timeouts[0][1], 50.0)
        self.assertGreater(timeouts[1][1], 50.0)

    def test_freshness_rejects_old_tracks_and_uses_verified_catalog_releases(self):
        plan = {"picks": [1, 2], "similar": [[1, "SYML", "Where's My Love"]], "seed_artists": ["Example"], "genres": ["electronic"]}
        old_track = ("spotify:track:" + "D"*22, "Where's My Love", "SYML", "2016-05-01")
        fresh_1 = ("spotify:track:" + "E"*22, "Fresh Drop", "NewAct", "2026-12-18")
        fresh_2 = ("spotify:track:" + "F"*22, "Winter Beat", "OtherNew", "2026-12-10")
        trace = {}
        def model(body, timeout, model_name):
            raw = json.dumps({"choices": [{"message": {"content": json.dumps(plan)}}]})
            return 200, "", raw, False
        with (patch.object(m, "_find_with_date", return_value=old_track),
              patch.object(m, "_catalog_discover", return_value=[fresh_1, fresh_2]) as cat):
            result = m.select("Включи новинки за этот месяц", None, model, ["test"], time.monotonic() + 20, trace)
        self.assertEqual(result, [fresh_1[:3], fresh_2[:3]])
        self.assertEqual(trace["freshness"], "month")
        self.assertTrue(trace["new_only"])
        self.assertEqual(trace["newest_release"], "2026-12-18")
        cat.assert_called_once()

    def test_new_only_enriches_from_catalog_when_gemini_misses(self):
        plan = {"picks": [1, 2], "similar": [[1, "Ghost", "Missing"]], "seed_artists": ["Example"]}
        cat_tracks = [
            ("spotify:track:" + "D"*22, "Brand New 1", "FreshArtist1", ""),
            ("spotify:track:" + "E"*22, "Brand New 2", "FreshArtist2", ""),
        ]
        trace = {}
        def model(body, timeout, model_name):
            raw = json.dumps({"choices": [{"message": {"content": json.dumps(plan)}}]})
            return 200, "", raw, False
        with (patch.object(m, "_find", return_value=None),
              patch.object(m, "_catalog_discover", return_value=cat_tracks)):
            result = m.select("Включи что нибудь новенькое что я не слушал", None, model, ["test"], time.monotonic() + 20, trace)
        self.assertEqual(result, [t[:3] for t in cat_tracks])
        self.assertEqual(trace["selection"], "gemini_plus_catalog")
        self.assertTrue(trace["new_artist"])

    def test_catalog_fallback_runs_when_all_models_fail(self):
        cat_tracks = [("spotify:track:" + "D"*22, "Wake Up", "FreshArtist", "")]
        trace = {}
        def failing_model(body, timeout, model_name):
            raise TimeoutError()
        with patch.object(m, "_catalog_discover", return_value=cat_tracks):
            result = m.select("Включи что нибудь для пробуждения", "wake_music",
                              failing_model, ["m1", "m2"], time.monotonic() + 20, trace)
        self.assertEqual(result, [cat_tracks[0][:3]])
        self.assertEqual(trace["selection"], "catalog_fallback")

    def test_base_title_matching_handles_feat_and_remaster_without_wrong_artist(self):
        hits = [
            {"uri": "spotify:track:" + "X"*22, "name": "People Ain't Dancing (feat. Kah-Lo)",
             "artists": [{"name": "Wrong Band"}], "album": {"release_date": "2025-01-01"}},
            {"uri": "spotify:track:" + "Y"*22, "name": "People Ain't Dancing (feat. Kah-Lo)",
             "artists": [{"name": "Billen Ted"}, {"name": "Kah-Lo"}], "album": {"release_date": "2024-06-15"}},
        ]
        with (patch.object(m.jt, "_CACHE", {}),
              patch.object(m.jt, "_spotify_search", return_value=hits)):
            info = m.mix._match_spotify_info(
                {"title": "People Ain't Dancing", "artist": {"name": "Billen Ted"}}, "", "tok", time.monotonic() + 5,
            )
        self.assertEqual(info, ("spotify:track:" + "Y"*22, "People Ain't Dancing (feat. Kah-Lo)", "Billen Ted", "2024-06-15"))

    def test_new_song_by_a_known_artist_is_allowed(self):
        plan = {"picks": [1, 2, 3], "similar": [[1, "Example", "Another"]]}
        match = ("spotify:track:" + "D"*22, "Another", "Example")
        with patch.object(m, "_find", return_value=match):
            self.assertEqual(self.select(plan), [match, ROWS[1][:3], ROWS[2][:3]])

class ProfileTest(unittest.TestCase):
    def test_repeated_days_outrank_a_single_session_and_ignored_plays_are_excluded(self):
        import sqlite3
        from contextlib import closing
        with (tempfile.TemporaryDirectory() as folder,
              patch.object(m.journal, "STATE", Path(folder)),
              patch.object(m.mix, "HISTORY_FILE", Path(folder)/"history.db"),
              patch.object(m.jt, "_station_ssh", return_value=""),
              patch.object(m.jt, "_CACHE", {})):
            m.mix._history(None)
            now = int(time.time())
            with closing(sqlite3.connect(m.mix.HISTORY_FILE)) as db, db:
                for i, ages in enumerate(((4000, 4200, 4400), (9000, 95000), (6000,))):
                    uri, title, artist = ROWS[i][:3]
                    for age in ages:
                        db.execute("INSERT INTO plays VALUES (?,?,?,?,?)", (uri, now-age, title, artist, 100))
            m.journal.record("review", "ignore_music_interval", start=now-6500, end=now-5500)
            candidates, seen = m.candidates()
            self.assertEqual([r[0] for r in candidates], [ROWS[1][0], ROWS[0][0]])
            self.assertIn(("day", "other"), seen)

    def test_select_works_on_cold_start_empty_history(self):
        seen_payloads = []

        def fake_ask(body, _timeout, _model):
            req = json.loads(body)
            seen_payloads.append(json.loads(req["messages"][1]["content"]))
            return 200, {}, json.dumps({
                "choices": [{
                    "message": {
                        "content": json.dumps({
                            "picks": [],
                            "similar": [[1, "Bonobo", "Kerala"]],
                            "seed_artists": [],
                            "genres": ["electronic"],
                        })
                    }
                }]
            }).encode(), {}

        trace = {}
        with (tempfile.TemporaryDirectory() as folder,
              patch.object(m.journal, "STATE", Path(folder)),
              patch.object(m, "candidates", return_value=([], set())),
              patch.object(m, "_find", return_value=("spotify:track:4444444444444444444444", "Kerala", "Bonobo")),
              patch.object(m, "_catalog_discover", return_value=[])):
            tracks = m.select(
                "включи что-нибудь спокойное", "evening_music", fake_ask, ["gemini-3.1-flash-lite"],
                time.monotonic() + 20, trace,
            )
        self.assertEqual(seen_payloads[0]["tracks"], [])
        self.assertTrue(trace.get("cold_start"))
        self.assertEqual(tracks, [("spotify:track:4444444444444444444444", "Kerala", "Bonobo")])

    def test_select_cold_start_catalog_fallback_when_model_fails(self):
        captured_genres = []

        def fake_catalog(_rows, _seen, _known, _seeds, genres, *_args, **_kwargs):
            captured_genres.extend(genres)
            return [("spotify:track:5555555555555555555555", "Daydream", "Tycho", "2020-01-01")]

        def failing_ask(_body, _timeout, _model):
            return 503, {}, b"{}", {}

        trace = {}
        with (tempfile.TemporaryDirectory() as folder,
              patch.object(m.journal, "STATE", Path(folder)),
              patch.object(m, "candidates", return_value=([], set())),
              patch.object(m, "_catalog_discover", side_effect=fake_catalog)):
            tracks = m.select(
                "подбери музыку", None, failing_ask, ["gemini-3.1-flash-lite"],
                time.monotonic() + 20, trace,
            )
        self.assertTrue(captured_genres)
        self.assertEqual(trace.get("selection"), "catalog_fallback")
        self.assertEqual(tracks, [("spotify:track:5555555555555555555555", "Daydream", "Tycho")])

    def test_history_and_journal_paths_live_in_data_dir(self):
        data_dir = m.jt.ZC.get_data_dir().resolve()
        self.assertIn(data_dir, m.mix.HISTORY_FILE.resolve().parents)
        self.assertIn(data_dir, m.journal.STATE.resolve().parents)
        self.assertNotEqual(m.mix.HISTORY_FILE.resolve().parent, m.jt.BASE_DIR.resolve())
