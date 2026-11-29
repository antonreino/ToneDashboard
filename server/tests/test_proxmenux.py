import unittest
from unittest.mock import Mock, patch

import proxmenux


class ProxmenuxStatusTests(unittest.TestCase):
    def test_default_url_is_dedicated_https_host(self):
        self.assertTrue(proxmenux.frame_origin().startswith("https://proxmenux."))

    def test_rejects_non_https_or_unexpected_hosts(self):
        for url in (
            "http://proxmenux.example.org/",
            "https://192.0.2.1:8008/",
            "https://evil.example/",
            "https://user:pass@proxmenux.example.org/",
            "https://proxmenux.example.org/api/",
        ):
            with self.subTest(url=url), patch.object(proxmenux, "URL", url):
                self.assertFalse(proxmenux.snapshot()["available"])

    def test_checks_only_the_configured_https_origin(self):
        response = Mock(status=200)
        opener = Mock()
        opener.open.return_value = response
        with patch.object(proxmenux, "URL", "https://proxmenux.example.org/"), \
                patch.object(proxmenux, "build_opener", return_value=opener):
            result = proxmenux.snapshot()
        self.assertTrue(result["available"])
        self.assertEqual(result["url"], "https://proxmenux.example.org/")
        request = opener.open.call_args.args[0]
        self.assertEqual(request.full_url, result["url"])
        self.assertEqual(request.method, "HEAD")
        self.assertEqual(opener.open.call_args.kwargs["timeout"], 3)
        response.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
