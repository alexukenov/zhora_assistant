"""Unit tests for Gemini Audio voice transcription and Telegram bot checks."""
from __future__ import annotations

import base64
import json
import math
import struct
import tempfile
import unittest
import urllib.error
import wave
from pathlib import Path
from unittest import mock

import zhora_config as ZC
import tg_voice_bot as TVB


def _write_test_wav(path: Path, duration_s: float = 0.25, rate: int = 16000) -> None:
    n = int(duration_s * rate)
    samples = [int(8000 * math.sin(2.0 * math.pi * 440.0 * i / rate)) for i in range(n)]
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(struct.pack(f"<{n}h", *samples))


class TestGeminiVoiceTranscribe(unittest.TestCase):
    def test_guess_audio_mime(self):
        self.assertEqual(TVB._guess_audio_mime("voice.oga"), "audio/ogg")
        self.assertEqual(TVB._guess_audio_mime("sample.wav"), "audio/wav")
        self.assertEqual(TVB._guess_audio_mime("clip.mp3"), "audio/mpeg")
        self.assertEqual(TVB._guess_audio_mime("file.bin", "audio/ogg"), "audio/ogg")

    def test_transcribe_audio_calls_gemini_and_cleans_wakeword(self):
        captured = {}

        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps(
                    {"candidates": [{"content": {"parts": [{"text": "Жора, какая погода сегодня?"}]}}]},
                    ensure_ascii=False,
                ).encode("utf-8")

        def fake_urlopen(req, timeout=25.0):
            captured["url"] = req.full_url
            captured["body"] = json.loads(req.data.decode("utf-8"))
            return FakeResp()

        with tempfile.TemporaryDirectory() as td:
            wav_path = Path(td) / "sample.wav"
            _write_test_wav(wav_path)
            raw_b64 = base64.b64encode(wav_path.read_bytes()).decode("ascii")
            with (
                mock.patch.object(ZC, "load_config", return_value={"llm": {"api_key": "test-key", "model": "gemini-3.1-flash-lite"}}),
                mock.patch.object(TVB.urllib.request, "urlopen", side_effect=fake_urlopen),
            ):
                text = TVB.transcribe_audio(str(wav_path))

        self.assertEqual(text, "какая погода сегодня?")
        self.assertIn("gemini-3.1-flash-lite:generateContent", captured["url"])
        inline = captured["body"]["contents"][0]["parts"][1]["inline_data"]
        self.assertEqual(inline["mime_type"], "audio/wav")
        self.assertEqual(inline["data"], raw_b64)

    def test_transcribe_audio_falls_back_on_404(self):
        calls = []

        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps({"candidates": [{"content": {"parts": [{"text": "Привет"}]}}]}).encode("utf-8")

        def fake_urlopen(req, timeout=25.0):
            calls.append(req.full_url)
            if len(calls) == 1:
                raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)
            return FakeResp()

        with tempfile.TemporaryDirectory() as td:
            oga_path = Path(td) / "v.oga"
            oga_path.write_bytes(b"fake-ogg")
            with (
                mock.patch.object(
                    ZC,
                    "load_config",
                    return_value={"llm": {"api_key": "test-key", "model": "bad-model", "fallback_models": ["gemini-2.5-flash-lite"]}},
                ),
                mock.patch.object(TVB.urllib.request, "urlopen", side_effect=fake_urlopen),
            ):
                text = TVB.transcribe_audio(str(oga_path))

        self.assertEqual(text, "Привет")
        self.assertEqual(len(calls), 2)
        self.assertIn("gemini-2.5-flash-lite:generateContent", calls[1])

    def test_transcribe_audio_requires_api_key(self):
        with tempfile.TemporaryDirectory() as td:
            oga_path = Path(td) / "v.oga"
            oga_path.write_bytes(b"fake-ogg")
            with mock.patch.object(ZC, "load_config", return_value={"llm": {"api_key": ""}}):
                with self.assertRaises(RuntimeError) as ctx:
                    TVB.transcribe_audio(str(oga_path))
        self.assertIn("API-ключ Gemini", str(ctx.exception))

    def test_default_voice_bot_enabled(self):
        self.assertTrue(ZC.DEFAULT_CONFIG["telegram_bot"]["voice_bot_enabled"])


class TestTelegramConnectionCheck(unittest.TestCase):
    def _run(self, responses, params):
        import zhora_daemon as ZD

        with mock.patch.object(ZC, "load_config", return_value={"telegram_bot": {}}), mock.patch.object(
            ZD, "_http_json", side_effect=responses
        ):
            return ZD.test_telegram(params)

    def test_409_polling_conflict_reports_hint_and_blocks_send_test(self):
        res = self._run(
            [
                (200, {"ok": True, "result": {"username": "my_bot"}}),
                (409, {"ok": False, "description": "Conflict: terminated by other getUpdates request"}),
            ],
            {"bot_token": "tok", "send_test": False},
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["conflict"], "polling")
        self.assertEqual(res["chat_id"], "")
        self.assertIn("уже запущен в другом месте", res["hint"])

        res_send = self._run(
            [
                (200, {"ok": True, "result": {"username": "my_bot"}}),
                (409, {"ok": False, "description": "Conflict: terminated by other getUpdates request"}),
            ],
            {"bot_token": "tok", "send_test": True},
        )
        self.assertFalse(res_send["ok"])
        self.assertEqual(res_send["conflict"], "polling")
        self.assertIn("@userinfobot", res_send["error"])

    def test_409_webhook_conflict_reports_webhook_hint(self):
        res = self._run(
            [
                (200, {"ok": True, "result": {"username": "my_bot"}}),
                (409, {"ok": False, "description": "Conflict: can't use getUpdates method while webhook is active"}),
            ],
            {"bot_token": "tok", "send_test": False},
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["conflict"], "webhook")
        self.assertIn("webhook", res["hint"].lower())

    def test_send_test_without_chat_id_fails(self):
        res = self._run(
            [
                (200, {"ok": True, "result": {"username": "my_bot"}}),
                (200, {"ok": True, "result": []}),
            ],
            {"bot_token": "tok", "send_test": True},
        )
        self.assertFalse(res["ok"])
        self.assertIn("Chat ID", res["error"])

    def test_send_test_handles_send_message_error(self):
        res = self._run(
            [
                (200, {"ok": True, "result": {"username": "my_bot"}}),
                (403, {"ok": False, "description": "Forbidden: bot was blocked by the user"}),
            ],
            {"bot_token": "tok", "chat_id": "42", "send_test": True},
        )
        self.assertFalse(res["ok"])
        self.assertIn("42", res["error"])
        self.assertIn("bot was blocked", res["error"])

    def test_get_updates_extracts_my_chat_member_chat_id(self):
        res = self._run(
            [
                (200, {"ok": True, "result": {"username": "my_bot"}}),
                (200, {"ok": True, "result": [{"my_chat_member": {"chat": {"id": 987654321}}}]}),
            ],
            {"bot_token": "tok", "send_test": False},
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["chat_id"], "987654321")
        self.assertEqual(res["conflict"], "")

    def test_send_test_if_found_waits_when_empty_and_sends_when_found(self):
        res_wait = self._run(
            [
                (200, {"ok": True, "result": {"username": "my_bot"}}),
                (200, {"ok": True, "result": []}),
            ],
            {"bot_token": "tok", "send_test_if_found": True},
        )
        self.assertTrue(res_wait["ok"])
        self.assertEqual(res_wait["chat_id"], "")
        self.assertFalse(res_wait["sent_test"])

        res_ok = self._run(
            [
                (200, {"ok": True, "result": {"username": "my_bot"}}),
                (200, {"ok": True, "result": [{"message": {"chat": {"id": 555}}}]}),
                (200, {"ok": True, "result": {"message_id": 1}}),
            ],
            {"bot_token": "tok", "send_test_if_found": True},
        )
        self.assertTrue(res_ok["ok"])
        self.assertEqual(res_ok["chat_id"], "555")
        self.assertTrue(res_ok["sent_test"])


class TestTelegramTextHandling(unittest.TestCase):
    def test_handle_text_start_replies_without_llm(self):
        trace = {}
        with (
            mock.patch.object(TVB, "ask_jarvis", side_effect=AssertionError("must not call LLM on /start")),
            mock.patch.object(TVB, "tg_api", return_value={"ok": True, "result": {"message_id": 10}}) as api_mock,
        ):
            TVB.handle_text("tok", 77, {"message_id": 5, "text": "/start zhora"}, [], "ref1", trace)
        self.assertTrue(trace["delivered"])
        self.assertEqual(trace["reply_outcome"], "confirmed")
        send_calls = [c for c in api_mock.call_args_list if c.args[1] == "sendMessage"]
        self.assertEqual(len(send_calls), 1)
        self.assertIn("Жора на связи", send_calls[0].args[2]["text"])

    def test_handle_text_forwards_message_to_jarvis_and_replies(self):
        trace = {}
        history = []
        with (
            mock.patch.object(TVB, "ask_jarvis", return_value="Сейчас в Москве +5.") as ask_mock,
            mock.patch.object(TVB, "tg_api", return_value={"ok": True, "result": {"message_id": 11}}) as api_mock,
        ):
            TVB.handle_text("tok", 77, {"message_id": 6, "text": "Жора, какая погода?"}, history, "ref2", trace)
        ask_mock.assert_called_once_with("какая погода?", history, "ref2")
        self.assertTrue(trace["delivered"])
        send_calls = [c for c in api_mock.call_args_list if c.args[1] == "sendMessage"]
        self.assertEqual(send_calls[0].args[2]["text"], "Сейчас в Москве +5.")

    def test_should_run_tg_bot_even_when_voice_disabled(self):
        import zhora_daemon as ZD

        mgr = ZD.ServiceManager()
        cfg = {"telegram_bot": {"enabled": True, "voice_bot_enabled": False, "bot_token": "tok", "chat_id": "123"}}
        self.assertTrue(mgr.should_run("tg_voice_bot", cfg))


if __name__ == "__main__":
    unittest.main()
