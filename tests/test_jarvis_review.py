import json
import os
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import jarvis_journal as journal
import jarvis_review as review


class JarvisReviewTest(unittest.TestCase):
    def test_station_import_masks_private_turns_and_deduplicates_replay(self):
        request = "a" * 32
        raw = "\n".join(json.dumps({
            "request": request, "time": f"2026-12-15T07:00:0{index}.123456789Z",
            "event": event, "text": speech, "delivered": index == 2,
        }) for index, (event, speech) in enumerate((
            ("request", ""), ("transcript", "Прочти заметки"),
            ("response", "Их содержание без ключевых слов"),
        )))
        entries = list(review.station_rows(raw))
        with tempfile.TemporaryDirectory() as work, patch.object(journal, "STATE", Path(work) / "state"):
            with closing(journal.connect()) as db, db:
                journal.insert(db, entries)
                journal.insert(db, entries)
                rows = db.execute("SELECT data FROM events ORDER BY ts").fetchall()
            if os.name != "nt":
                self.assertEqual((journal.STATE.stat().st_mode & 0o777), 0o700)
                self.assertEqual(((journal.STATE / "events.sqlite3").stat().st_mode & 0o777), 0o600)
        self.assertEqual(len(rows), 3)
        self.assertEqual(json.loads(rows[-1][0])["text"], "[личный или рабочий контекст скрыт]")

    def test_redaction_and_profile_require_reviewed_setting_with_evidence(self):
        with patch.object(journal, "_known_secrets", return_value=("sample-secret",)):
            self.assertEqual(journal.redact("Разговор sample-secret https://local.example/file"),
                             "Разговор [скрыто] [скрыто]")
        with tempfile.TemporaryDirectory() as work, patch.object(journal, "STATE", Path(work)):
            profile = journal.STATE / "profile.json"
            profile.write_text(json.dumps({"preferences": [
                {"instruction": "Отвечай короче на быстрые команды", "evidence": ["abc"]},
                {"instruction": "Эта настройка пока без источника", "evidence": []},
            ]}), encoding="utf-8")
            self.assertEqual(journal.profile_context(), "Отвечай короче на быстрые команды")

    def test_feedback_keeps_retries_and_self_report_distinct(self):
        timeline = [
            {"id": str(index), "ts": f"2026-12-15T07:0{index}:00+00:00", "source": "station",
             "kind": "chat", "user": text, "reply": "Слушаю."}
            for index, text in enumerate((
                "Поставь музыку для спокойного утра",
                "Поставь пожалуйста музыку для спокойного утра",
                "Я сегодня устал",
            ))
        ]
        result = review.feedback(timeline)
        self.assertEqual(result[0]["tags"], ["possible_retry"])
        self.assertEqual(result[0]["previous_id"], "0")
        self.assertEqual(result[1]["tags"], ["mood_self_report"])

    def test_station_feedback_uses_proxy_when_attribution_is_unique(self):
        chat = {"id": "proxy", "ts": "2026-12-15T07:00:02+00:00", "source": "station",
                "kind": "chat", "user": "Мне не нравится такой тон.", "reply": ""}
        request = {**chat, "id": "speaker", "ts": "2026-12-15T07:00:00+00:00",
                   "kind": "station_request", "route": "llm", "events": [chat]}
        review.link_station_chats([request], [chat])
        self.assertEqual(request["proxy_id"], "proxy")
        self.assertEqual([e["id"] for e in review.feedback([request, chat])], ["proxy"])


if __name__ == "__main__":
    unittest.main()
