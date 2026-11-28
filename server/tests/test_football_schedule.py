import unittest
from datetime import datetime
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from football_schedule import proximo_partido_por_equipo


def match(home, away, day, hour="16:15", **fields):
    return {"local": home, "visitante": away, "fecha": day, "hora": hour, **fields}


class FootballScheduleTests(unittest.TestCase):
    def test_shared_match_is_returned_for_both_teams_with_metadata(self):
        fixture = match("RC Deportivo", "FC Barcelona", "2026-12-20", jornada="15", competition="Liga", competition_logo="liga.svg", broadcaster="DAZN")
        result = proximo_partido_por_equipo([fixture], ["RC Deportivo", "FC Barcelona"], "2026-12-01")
        for team in ("RC Deportivo", "FC Barcelona"):
            self.assertEqual(result[team]["proximo_partido"]["local"], "RC Deportivo")
            self.assertEqual(result[team]["proximo_partido"]["equipo"], team)
            self.assertEqual(result[team]["proximo_partido"]["competition"], "Liga")
            self.assertEqual(result[team]["proximo_partido"]["broadcaster"], "DAZN")

    def test_each_team_gets_its_own_next_opponent(self):
        fixtures = [match("A", "B", "2026-12-20"), match("C", "D", "2026-12-21"), match("A", "C", "2026-12-22")]
        result = proximo_partido_por_equipo(fixtures, ["A", "C"], "2026-12-01")
        self.assertEqual(result["A"]["proximo_partido"]["visitante"], "B")
        self.assertEqual(result["C"]["proximo_partido"]["visitante"], "D")

    def test_past_events_are_ignored(self):
        result = proximo_partido_por_equipo([match("A", "B", "2026-11-30")], ["A"], "2026-12-01")
        self.assertFalse(result["A"]["tiene_proximo"])

    def test_reversed_duplicate_same_event_collapses_but_later_meeting_remains(self):
        fixtures = [
            match("A", "B", "2026-12-20", competition="Liga"),
            match("B", "A", "2026-12-20", competition="Liga", source="duplicate"),
            match("B", "A", "2027-01-20", competition="Copa"),
        ]
        result = proximo_partido_por_equipo(fixtures, ["A", "B"], "2026-12-01")
        self.assertEqual(result["A"]["proximo_partido"]["competition"], "Liga")
        self.assertEqual(result["B"]["proximo_partido"]["fecha"], "2026-12-20")

    def test_reference_datetime_respects_madrid_timezone(self):
        fixture = match("A", "B", "2026-12-20", "16:15")
        reference = datetime(2026, 12, 20, 16, 15, tzinfo=ZoneInfo("Europe/Madrid"))
        self.assertTrue(proximo_partido_por_equipo([fixture], ["A"], reference)["A"]["tiene_proximo"])
        after = reference.replace(minute=16)
        self.assertFalse(proximo_partido_por_equipo([fixture], ["A"], after)["A"]["tiene_proximo"])

    def test_invalid_date_and_time_are_rejected(self):
        with self.assertRaises(ValueError):
            proximo_partido_por_equipo([], ["A"], "2026-02-30")
        with self.assertRaises(ValueError):
            proximo_partido_por_equipo([match("A", "B", "2026-12-20", "25:00")], ["A"], "2026-12-01")

    def test_missing_broadcaster_competition_and_logo_are_not_invented(self):
        result = proximo_partido_por_equipo([match("A", "B", "2026-12-20", jornada="1")], ["A"], "2026-12-01")
        fixture = result["A"]["proximo_partido"]
        self.assertNotIn("broadcaster", fixture)
        self.assertNotIn("competition", fixture)
        self.assertNotIn("competition_logo", fixture)
        self.assertEqual(fixture["jornada"], "1")


if __name__ == "__main__":
    unittest.main()
