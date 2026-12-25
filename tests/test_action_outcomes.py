import importlib.util
import json
import socket
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import jarvis_outcomes as outcomes
import jarvis_tools as tools
import morning_digest


TARGET = "spotify:track:" + "A" * 22
OTHER = "spotify:track:" + "B" * 22


def playing(uri, status="playing"):
    return json.dumps({"is_active": True, "status": status, "item": {"uri": uri}})


class SpotifyOutcomeTest(unittest.TestCase):
    def test_search_only_reports_playing_when_target_is_observed(self):
        item = {"uri": TARGET, "name": "Requested song"}
        for observed, expected in ((TARGET, "confirmed"), (OTHER, "state_unconfirmed")):
            with (
                self.subTest(observed=observed),
                patch.object(tools, "_spotify_web_token", return_value="fake"),
                patch.object(tools, "_spotify_search", return_value=[item]),
                patch.object(tools, "_station_soloist", return_value=playing(observed)) as station,
            ):
                result = tools.spotify_play_search("Requested song", deadline=time.monotonic() + 0.15)
            self.assertEqual(result["outcome"], expected)
            self.assertEqual(result["playing"], expected == "confirmed")
            self.assertEqual(sum(c.args[0] == f"play {TARGET}" for c in station.call_args_list), 1)

    def test_next_compares_item_before_and_after_the_command(self):
        with patch.object(tools, "_station_soloist", side_effect=[playing(OTHER), "", playing(TARGET)]) as station:
            result = tools.spotify_control("next", deadline=time.monotonic() + 2)
        self.assertEqual(result["outcome"], "confirmed")
        self.assertEqual([call.args[0] for call in station.call_args_list], ["now --json", "next", "now --json"])

    def test_queue_acknowledgement_does_not_claim_playback(self):
        item = {"uri": TARGET, "name": "Requested song"}
        with (patch.object(tools, "_spotify_web_token", return_value="fake"),
              patch.object(tools, "_spotify_search", return_value=[item]),
              patch.object(tools, "_station_soloist") as station):
            result = tools.spotify_play_search("Requested song", add_to_queue=True, deadline=time.monotonic() + 2)
        self.assertEqual(result["outcome"], "accepted_unverified")
        self.assertEqual(result["operation"], "queue")
        station.assert_called_once()


class TelegramOutcomeTest(unittest.TestCase):
    def test_acceptance_requires_a_message_receipt(self):
        self.assertEqual(outcomes.telegram_receipt({"ok": True, "result": {}}), "receipt_missing")
        self.assertEqual(outcomes.telegram_receipt({"ok": True, "result": {"message_id": 42}}), "confirmed")
        self.assertEqual(outcomes.telegram_receipt({"ok": False}), "rejected")

    def test_digest_tracks_partial_delivery_and_stops_after_failure(self):
        with (patch.object(morning_digest, "build_digest_bundle", return_value=(["a", "b", "c"], {})),
              patch.object(morning_digest, "send_telegram_html", side_effect=[
                  {"ok": True, "outcome": "confirmed", "message_id": 42},
                  {"ok": False, "outcome": "delivery_unknown"},
              ]) as send):
            result = morning_digest.send_full_digest()
        self.assertEqual(result["outcome"], "partial")
        self.assertEqual(result["remaining_outcome"], "delivery_unknown")
        self.assertEqual((result["messages_confirmed"], result["messages_expected"]), (1, 3))
        self.assertEqual(send.call_count, 2)

    def test_link_request_without_a_link_does_not_send_a_placeholder(self):
        with patch.object(morning_digest, "send_telegram_html") as send:
            result = tools._call_send_message("A link", "Try again later", require_link=True)
        self.assertEqual(result["outcome"], "no_content")
        send.assert_not_called()

    def test_proxy_does_not_repeat_an_ambiguous_send_or_claim_success(self):
        path = Path(__file__).resolve().parents[1] / "gemini-proxy.py"
        spec = importlib.util.spec_from_file_location("outcome_proxy_test", path)
        proxy = importlib.util.module_from_spec(spec)
        with patch.object(socket, "getaddrinfo", socket.getaddrinfo):
            spec.loader.exec_module(proxy)
        handler = object.__new__(proxy.GeminiProxyHandler)
        handler.path = "/v1/chat/completions"
        handler.client_address = ("127.0.0.1", 0)
        call = {"function": {"name": "telegram_send_message", "arguments": json.dumps(
            {"title": "Ссылка", "links": [{"url": "https://example.invalid/resource"}]}
        )}}

        def model_reply(message):
            return 200, "application/json", json.dumps({"choices": [{"message": message}]}).encode(), False

        trace = {"steps": [], "upstream": []}
        with (patch.object(proxy, "upstream_request", side_effect=[
            model_reply({"tool_calls": [call]}), model_reply({"tool_calls": [call]}),
            model_reply({"content": "Готово, отправил."}),
        ]), patch.object(morning_digest, "send_telegram_html",
                         return_value={"ok": False, "outcome": "delivery_unknown"}) as send):
            _, _, body = handler._run_chat_with_tools(
                {"messages": [{"role": "user", "content": "Скинь ссылку в Telegram"}]}, {},
                time.monotonic(), trace,
            )
        send.assert_called_once()
        self.assertEqual([step["outcome"] for step in trace["steps"]], ["delivery_unknown", "retry_suppressed"])
        self.assertIn("Telegram не подтвердил", json.loads(body)["choices"][0]["message"]["content"])


class ActionReportTest(unittest.TestCase):
    def test_keeps_wrong_route_legacy_and_confirmed_actions_distinct(self):
        def event(event_id, seconds, hints, steps):
            return {"id": event_id, "source": "station", "kind": "chat", "status": 200,
                    "ts": f"2026-12-15T10:00:{seconds:02}+00:00", "intent_hints": hints, "steps": steps}

        timeline = [
            event("missed", 0, ["telegram.send"], []),
            event("wrong", 1, ["spotify.next"], [{"name": "spotify_control", "action": "pause", "outcome": "confirmed"}]),
            event("song", 3, ["spotify.play"], [{"name": "spotify_play_search", "outcome": "confirmed"}]),
            event("skip", 10, [], [{"name": "spotify_control", "action": "next", "outcome": "confirmed"}]),
            event("old", 20, [], [{"name": "telegram_send_message", "outcome": "ok"}]),
        ]
        totals, details = outcomes.action_report(timeline, [])
        self.assertEqual([e["outcome"] for e in details],
                         ["no_action_observed", "possible_misroute", "confirmed", "confirmed", "legacy_unverified"])
        self.assertEqual(totals["spotify"]["confirmed_without_repeat_signal"], 2)
        self.assertEqual(details[3]["skip_after_play_id"], "song")


if __name__ == "__main__":
    unittest.main()
