import datetime as dt
import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import jarvis_checks as checks
import jarvis_journal as journal
import jarvis_review as review


def stamp(seconds):
    return review.utc(dt.datetime(2026, 12, 15, 19, tzinfo=dt.timezone.utc) + dt.timedelta(seconds=seconds))


def voice():
    station = dict(kind="station_request", source="quasar", id="q", proxy_id="p",
                   delivered=True, ts=stamp(1), ms=9100, user="Включи музыку для пробуждения")
    chat = dict(kind="chat", source="station", id="p", station_id="q", status=200,
                sent=True, ts=stamp(3), user=station["user"])
    action = dict(id="p", service="spotify", outcome="confirmed", observed=["play"], repeat_signal=False)
    return station, chat, action


class FixChecksTest(unittest.TestCase):
    def test_real_voice_requires_delivery_and_confirmed_target(self):
        station, chat, action = voice()
        def outcome():
            return list(checks.samples([station, chat], [action]))[0][2]
        self.assertEqual(outcome(), "confirmed")
        action["repeat_signal"] = True
        self.assertEqual(outcome(), "check_repeat")
        action.update(repeat_signal=False, outcome="accepted_unverified")
        self.assertEqual(outcome(), "unverified")
        action.update(outcome="confirmed")
        station["delivered"] = False
        self.assertEqual(outcome(), "unverified")
        station.update(delivered=True, ms=15000)
        self.assertEqual(outcome(), "failed")
        station["ms"] = 9000
        skip = dict(action, id="next", skip_after_play_id="p")
        self.assertEqual(list(checks.samples([station, chat], [action, skip]))[0][2], "check_skip")

    def test_probes_never_prove_success_and_missing_link_is_uncertain(self):
        station, chat, _ = voice()
        markers = {"wake_music": stamp(0)}
        local = [dict(chat, source=source) for source in ("local", "probe", "telegram")]
        self.assertEqual(checks.compare(markers, local, [])["wake_music"]["state"], "awaiting_data")
        del station["proxy_id"]
        result = checks.compare(markers, [station], [])["wake_music"]
        self.assertEqual(result["after"]["outcomes"], {"unverified": 1})
        self.assertNotIn(station["user"], json.dumps(result, ensure_ascii=False))

    def test_markers_survive_midnight_and_do_not_leak_into_older_reports(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(journal, "STATE", Path(folder)):
            with closing(journal.connect()) as db, db:
                def add(source, kind, seconds, **data):
                    journal.insert(db, [journal.row(source, kind, data, ts=stamp(seconds))])
                add("station", "chat", -90000, user="Доброе утро", status=502, ms=1, steps=[])
                for sec in (-90000, -20):
                    add("quasar", "request", sec, text="Доброе утро", request=str(sec), route="llm")
                add("station", "chat", -20, user="Доброе утро", status=502, ms=1, steps=[])
                add("review", "fix", -10, scenario="morning")
                add("review", "fix", -10, scenario="calendar_retry")
                add("calendar_watcher", "poll_error", -2, error="URLError")
                add("calendar_watcher", "poll_recovered", 3)
                add("calendar_watcher", "poll_error", 4, error="TimeoutError")
                add("review", "fix", 10, scenario="morning")
                def at(second):
                    return review.fix_checks(db, dt.datetime.fromisoformat(stamp(second)))
                self.assertEqual(at(-15), {})
                self.assertEqual(at(0)["morning"]["before"]["outcomes"], {"failed": 1})
                self.assertEqual(at(0)["calendar_retry"]["state"], "review")
                self.assertEqual(at(4)["calendar_retry"]["after"]["median_ms"], 5000)
                self.assertEqual(at(5)["calendar_retry"]["after"]["outcomes"], {"under_20s": 1, "unverified": 1})
                self.assertEqual(at(11)["morning"]["since"], stamp(10))

    def test_station_budget_is_not_proxy_latency(self):
        station, chat, _ = voice()
        issues = checks.attention([dict(station, ms=13600), dict(chat, status=502, ms=500)], [])
        self.assertEqual(issues["near_budget"]["recent_ids"], ["q"])
        self.assertEqual(issues["proxy_error"]["recent_ids"], ["p"])

    def test_old_502_without_hints_counts_for_morning_and_genre(self):
        for text, scenario in (("Включи какую нибудь утреннюю музыку", "wake_music"),
                               ("Включи что нибудь для утра", "wake_music"),
                               ("Включи инди фолк", "indie_folk")):
            station, chat, _ = voice()
            station.update(user=text)
            chat.update(user=text, status=502, intent_hints=[], steps=[])
            _, actions = review.action_report([station, chat], [])
            self.assertEqual(actions[0]["outcome"], "proxy_error")
            result = checks.compare({scenario: stamp(0)}, [station, chat], actions)
            self.assertEqual(result[scenario]["after"]["outcomes"], {"failed": 1})
