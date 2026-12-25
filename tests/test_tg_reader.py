from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import patch

import jarvis_tools
import tg_reader


class TgReaderHelpersTest(unittest.TestCase):
    def test_transliteration_matches_cyrillic_and_latin(self):
        self.assertGreaterEqual(tg_reader.match_dialog_query("саша", "Sasha Petrov"), 2)
        self.assertGreaterEqual(tg_reader.match_dialog_query("sasha", "Саша Петров"), 2)
        self.assertGreaterEqual(tg_reader.match_dialog_query("иван", "Ivan Petrov"), 2)
        self.assertEqual(tg_reader.match_dialog_query("дима", "Антон Иванов"), 0)

    def test_classify_dialog_summary_detects_awaiting_reply_even_when_read(self):
        now = datetime(2026, 12, 15, 16, 0, tzinfo=tg_reader.EKAT_TZ)
        dm_read = tg_reader.classify_dialog_summary(
            name="Иван",
            is_user=True,
            is_group=False,
            is_channel=False,
            is_bot=False,
            entity_id=12345,
            unread_count=0,
            unread_mentions=0,
            last_out=False,
            last_dt=now - timedelta(hours=2),
            last_text="Когда созвонимся?",
            now=now,
        )
        self.assertTrue(dm_read["awaiting_reply"])
        self.assertEqual(dm_read["awaiting_reason"], "прочитано, без ответа")
        self.assertFalse(dm_read["is_unread"])

        bot_dm = tg_reader.classify_dialog_summary(
            name="BotFather",
            is_user=True,
            is_group=False,
            is_channel=False,
            is_bot=True,
            entity_id=999,
            unread_count=0,
            unread_mentions=0,
            last_out=False,
            last_dt=now - timedelta(minutes=10),
            last_text="Done",
            now=now,
        )
        self.assertFalse(bot_dm["awaiting_reply"])

        group_mention = tg_reader.classify_dialog_summary(
            name="Проект",
            is_user=False,
            is_group=True,
            is_channel=False,
            is_bot=False,
            entity_id=555,
            unread_count=4,
            unread_mentions=1,
            last_out=False,
            last_dt=now - timedelta(minutes=5),
            last_text="@user посмотри MR",
            now=now,
        )
        self.assertTrue(group_mention["awaiting_reply"])
        self.assertEqual(group_mention["awaiting_reason"], "упоминание в группе")

        my_last = tg_reader.classify_dialog_summary(
            name="Марина",
            is_user=True,
            is_group=False,
            is_channel=False,
            is_bot=False,
            entity_id=777,
            unread_count=0,
            unread_mentions=0,
            last_out=True,
            last_dt=now - timedelta(minutes=20),
            last_text="Хорошо, договорились",
            now=now,
        )
        self.assertFalse(my_last["awaiting_reply"])
        self.assertTrue(my_last["is_my_recent"])


class TelegramRoutingTest(unittest.TestCase):
    def test_select_tools_and_preload_routes_telegram_read_modes(self):
        with patch.object(jarvis_tools, "telegram_unread", return_value={"ok": True}) as mock_tg:
            preloads, tools = jarvis_tools.select_tools_and_preload("В каких чатиках от меня ждут ответа?")
            mock_tg.assert_called_once_with("", "awaiting_reply")
            self.assertTrue(any(t["function"]["name"] == "telegram_unread" for t in tools))
            self.assertIn("ждут ответа", preloads)

        with patch.object(jarvis_tools, "telegram_unread", return_value={"ok": True}) as mock_tg:
            jarvis_tools.select_tools_and_preload("Мои сообщения в телеграме")
            mock_tg.assert_called_once_with("", "my_recent")

        with patch.object(jarvis_tools, "telegram_unread", return_value={"ok": True}) as mock_tg:
            jarvis_tools.select_tools_and_preload("Кто мне писал в телегу?")
            mock_tg.assert_called_once_with("", "overview")

        with patch.object(jarvis_tools, "telegram_unread", return_value={"ok": True}) as mock_tg:
            _, tools = jarvis_tools.select_tools_and_preload("Что там Саша писал в телеге?")
            mock_tg.assert_not_called()
            self.assertTrue(any(t["function"]["name"] == "telegram_unread" for t in tools))


if __name__ == "__main__":
    unittest.main()
