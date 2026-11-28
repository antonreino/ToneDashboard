import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock
from zoneinfo import ZoneInfo
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from home_agenda import snapshot

MADRID = ZoneInfo("Europe/Madrid")


class HomeAgendaTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 11, 28, 12, 0, tzinfo=MADRID)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.fixtures = Path(self.temp.name) / "fixtures.json"

    def write_fixtures(self, fixtures):
        self.fixtures.write_text(json.dumps({"partidos": fixtures}), encoding="utf-8")

    def test_head_to_head_is_displayed_once_with_verified_metadata(self):
        self.write_fixtures([{
            "id": "dep-fcb-20261129", "local": "RC Deportivo", "visitante": "FC Barcelona",
            "fecha": "2026-11-29", "hora": "16:15", "jornada": "Jornada 14",
        }])
        result = snapshot(now=self.now, fixtures_path=self.fixtures, calendar_url="")
        matches = result["football"]["matches"]
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["competition"], "LaLiga EA Sports")
        self.assertEqual(matches[0]["broadcaster"], "DAZN (también en DAZN LALIGA de Movistar Plus+)")
        self.assertEqual(matches[0]["fecha"], "2026-11-29")

    def test_separate_next_fixtures_remain_separate(self):
        self.write_fixtures([
            {"local": "RC Deportivo", "visitante": "Rival", "fecha": "2026-11-29", "hora": "16:15"},
            {"local": "FC Barcelona", "visitante": "Celta", "fecha": "2026-12-05", "hora": "21:00"},
        ])
        result = snapshot(now=self.now, fixtures_path=self.fixtures, calendar_url="")
        self.assertEqual([m["fecha"] for m in result["football"]["matches"]], ["2026-11-29", "2026-12-05"])

    def test_calendar_feed_expands_weekly_events_and_applies_exdates(self):
        feed = """BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:test
DTSTART;TZID=Europe/Madrid:20261129T100000
SUMMARY:Calendario Antón
RRULE:FREQ=DAILY;COUNT=3
EXDATE;TZID=Europe/Madrid:20261130T100000
END:VEVENT
END:VCALENDAR
""".encode("utf-8")
        response = Mock(status_code=200)
        response.iter_content.return_value = [feed]
        fetch = Mock(return_value=response)
        result = snapshot(now=self.now, fixtures_path=self.fixtures, calendar_url="https://nextcloud.example/calendar.ics?token=private", fetch=fetch)
        events = result["calendar"]["events"]
        self.assertEqual([event["start"][:10] for event in events], ["2026-11-29", "2026-12-01"])
        self.assertEqual(events[0]["title"], "Calendario Antón")
        fetch.assert_called_once()
        self.assertEqual(fetch.call_args.kwargs["allow_redirects"], False)

    def test_calendar_feed_size_is_bounded_while_streaming(self):
        response = Mock(status_code=200)
        response.iter_content.return_value = [b"x" * 600_000, b"x" * 500_000]
        fetch = Mock(return_value=response)
        result = snapshot(now=self.now, fixtures_path=self.fixtures, calendar_url="https://nextcloud.example/calendar.ics", fetch=fetch)
        self.assertEqual(result["calendar"]["events"], [])
        self.assertIn("supera el tamaño", result["calendar"]["message"])

    def test_unconfigured_calendar_does_not_make_a_request(self):
        fetch = Mock()
        result = snapshot(now=self.now, fixtures_path=self.fixtures, calendar_url="", fetch=fetch)
        self.assertFalse(result["calendar"]["configured"])
        fetch.assert_not_called()

    def test_invalid_url_is_not_requested(self):
        fetch = Mock()
        result = snapshot(now=self.now, fixtures_path=self.fixtures, calendar_url="http://127.0.0.1/calendar.ics", fetch=fetch)
        self.assertFalse(result["calendar"]["configured"])
        fetch.assert_not_called()

    def test_invalid_fixtures_fail_closed(self):
        self.fixtures.write_text("not-json", encoding="utf-8")
        result = snapshot(now=self.now, fixtures_path=self.fixtures, calendar_url="")
        self.assertEqual(result["football"]["matches"], [])
        self.assertIn("No se pudo", result["football"]["message"])


if __name__ == "__main__":
    unittest.main()
