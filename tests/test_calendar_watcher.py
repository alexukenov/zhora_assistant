import unittest
import urllib.error
from unittest.mock import patch

import calendar_watcher as watcher


class CalendarPollingTest(unittest.TestCase):
    def test_only_first_network_failure_retries_early_and_success_resets_it(self):
        failure = urllib.error.URLError(TimeoutError())
        with (patch.object(watcher, "load_notified", return_value={}),
              patch.object(watcher, "check_once", side_effect=[failure, failure, None, failure]),
              patch.object(watcher.journal, "record") as record,
              patch.object(watcher.time, "sleep", side_effect=[None, None, None, KeyboardInterrupt]) as sleep,
              patch("sys.argv", ["calendar_watcher.py"]),
              self.assertRaises(KeyboardInterrupt)):
            watcher.main()
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [2, 20, 20, 2])
        record.assert_any_call("calendar_watcher", "poll_recovered", attempts=2)

    def test_no_fast_retry_on_rate_limit_or_invalid_calendar(self):
        for error in (urllib.error.HTTPError("", 429, "", {}, None), ValueError()):
            self.assertEqual(watcher._poll_delay(error, 1), 20)
