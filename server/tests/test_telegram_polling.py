import unittest
from unittest.mock import Mock

from telegram_polling import retry_after_seconds


class TelegramPollingTests(unittest.TestCase):
    def test_generic_network_errors_use_capped_backoff(self):
        self.assertEqual(retry_after_seconds(ConnectionResetError(), 10), 10)
        self.assertEqual(retry_after_seconds(ConnectionResetError(), 600), 300)
        self.assertEqual(retry_after_seconds(ConnectionResetError(), 1), 5)

    def test_http_429_respects_retry_after_from_telegram(self):
        error = RuntimeError("too many requests")
        error.response = Mock(status_code=429, json=lambda: {"parameters": {"retry_after": 75}})
        self.assertEqual(retry_after_seconds(error, 10), 75)

    def test_http_429_wait_is_bounded_and_malformed_payload_falls_back(self):
        error = RuntimeError("too many requests")
        error.response = Mock(status_code=429, json=lambda: {"parameters": {"retry_after": 100000}})
        self.assertEqual(retry_after_seconds(error, 10), 3600)
        error.response = Mock(status_code=429, json=Mock(side_effect=ValueError("bad payload")))
        self.assertEqual(retry_after_seconds(error, 20), 20)


if __name__ == "__main__":
    unittest.main()
