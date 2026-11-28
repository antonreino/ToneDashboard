"""Private home agenda: Nextcloud ICS events and verified team fixtures."""

from __future__ import annotations

import json
import os
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import requests
from dateutil.rrule import rrulestr
from icalendar import Calendar

try:
    from .football_schedule import proximo_partido_por_equipo
except ImportError:
    from football_schedule import proximo_partido_por_equipo

MADRID = ZoneInfo("Europe/Madrid")
APP_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_FIXTURES = APP_ROOT.parent / "DeportivoQwen27" / "data" / "partidos.json"
LALIGA_LOGO = "https://assets.laliga.com/assets/logos/LALIGA_RGB_h_color/LALIGA_RGB_h_color.png"
DEP_FCB_ID = "dep-fcb-20261129"
DEP_FCB_SOURCE = "https://www.rcdeportivo.es/es/noticias/el-depor-recibe-al-fc-barcelona-en-abanca-riazor-el-domingo-29-de-noviembre-a-las-16-15"


def _event_occurrences(event, now: datetime, until: datetime) -> list[tuple[datetime, bool]]:
    start_value = event.get("DTSTART")
    if start_value is None:
        return []
    start = start_value.dt
    all_day = isinstance(start, date) and not isinstance(start, datetime)
    if all_day:
        start = datetime.combine(start, time.min, MADRID)
    elif start.tzinfo is None:
        start = start.replace(tzinfo=MADRID)
    else:
        start = start.astimezone(MADRID)

    rule = event.get("RRULE")
    if rule is None:
        candidates = [start]
    else:
        serialized_rule = rule.to_ical()
        if len(serialized_rule) > 1024:
            return []
        candidates = []
        for candidate in rrulestr(serialized_rule.decode("utf-8"), dtstart=start).xafter(now, count=32, inc=True):
            if candidate > until:
                break
            candidates.append(candidate)
    for value in ([event.get("RDATE")] if event.get("RDATE") is not None else []):
        for period in value.dts:
            candidate = period.dt
            if isinstance(candidate, date) and not isinstance(candidate, datetime):
                candidate = datetime.combine(candidate, time.min, MADRID)
            elif candidate.tzinfo is None:
                candidate = candidate.replace(tzinfo=MADRID)
            else:
                candidate = candidate.astimezone(MADRID)
            candidates.append(candidate)

    excluded: set[datetime] = set()
    for value in ([event.get("EXDATE")] if event.get("EXDATE") is not None else []):
        for period in value.dts:
            candidate = period.dt
            if isinstance(candidate, date) and not isinstance(candidate, datetime):
                candidate = datetime.combine(candidate, time.min, MADRID)
            elif candidate.tzinfo is None:
                candidate = candidate.replace(tzinfo=MADRID)
            else:
                candidate = candidate.astimezone(MADRID)
            excluded.add(candidate)

    unique = sorted({candidate for candidate in candidates if now <= candidate <= until and candidate not in excluded})
    return [(candidate, all_day) for candidate in unique]


def _calendar_snapshot(url: str, now: datetime, fetch=requests.get) -> dict[str, Any]:
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        return {"configured": False, "events": [], "message": "El enlace del calendario debe usar HTTPS."}
    try:
        response = fetch(url, timeout=(3, 5), allow_redirects=False, headers={"Accept": "text/calendar"}, stream=True)
        if response.status_code != 200:
            return {"configured": True, "events": [], "message": "No se pudo consultar el calendario de Nextcloud."}
        chunks, total = [], 0
        for chunk in response.iter_content(chunk_size=65536):
            if not chunk:
                continue
            total += len(chunk)
            if total > 1_000_000:
                return {"configured": True, "events": [], "message": "El calendario supera el tamaño permitido."}
            chunks.append(chunk)
        content = b"".join(chunks)
        calendar = Calendar.from_ical(content)
        until = now + timedelta(days=14)
        events: list[dict[str, Any]] = []
        for event_index, component in enumerate(calendar.walk("VEVENT")):
            if event_index >= 500:
                break
            summary = str(component.get("SUMMARY", "Evento"))[:180]
            for occurrence, all_day in _event_occurrences(component, now, until):
                events.append({"title": summary, "start": occurrence.isoformat(), "all_day": all_day})
        events.sort(key=lambda event: event["start"])
        return {"configured": True, "events": events[:8], "message": ""}
    except Exception:
        return {"configured": True, "events": [], "message": "No se pudo leer el calendario de Nextcloud."}


def _football_snapshot(path: Path, now: datetime) -> dict[str, Any]:
    if not path.is_file():
        return {"configured": False, "matches": [], "message": "Calendario deportivo no configurado."}
    try:
        if path.stat().st_size > 2_000_000:
            raise ValueError("schedule too large")
        payload = json.loads(path.read_text(encoding="utf-8"))
        fixtures = payload.get("partidos", [])
        if not isinstance(fixtures, list):
            raise ValueError("invalid fixtures")
        selected = proximo_partido_por_equipo(fixtures, ["RC Deportivo", "FC Barcelona"], now)
        seen: set[tuple] = set()
        matches = []
        for team in ("RC Deportivo", "FC Barcelona"):
            result = selected[team]
            if not result["tiene_proximo"]:
                continue
            fixture = result["proximo_partido"]
            key = (fixture.get("id"), fixture.get("fecha"), fixture.get("hora"), tuple(sorted((fixture.get("local", ""), fixture.get("visitante", "")))))
            if key in seen:
                continue
            seen.add(key)
            entry = dict(fixture)
            entry["kickoff"] = datetime.combine(
                date.fromisoformat(entry["fecha"]),
                time.fromisoformat(entry["hora"]),
                MADRID,
            ).isoformat()
            if entry.get("id") == DEP_FCB_ID:
                entry.update({
                    "competition": "LaLiga EA Sports",
                    "competition_logo": LALIGA_LOGO,
                    "broadcaster": "DAZN (también en DAZN LALIGA de Movistar Plus+)",
                    "fuente": DEP_FCB_SOURCE,
                })
            matches.append(entry)
        matches.sort(key=lambda item: (item.get("fecha", ""), item.get("hora", "")))
        return {"configured": True, "matches": matches[:2], "message": ""}
    except Exception:
        return {"configured": True, "matches": [], "message": "No se pudo leer el calendario deportivo."}


def snapshot(*, now: datetime | None = None, fixtures_path: str | Path | None = None, calendar_url: str | None = None, fetch=requests.get) -> dict[str, Any]:
    """Return a bounded agenda snapshot. Calendar data is private and never cached on disk."""
    current = now or datetime.now(MADRID)
    if current.tzinfo is None:
        current = current.replace(tzinfo=MADRID)
    else:
        current = current.astimezone(MADRID)
    fixtures = Path(fixtures_path or os.getenv("FOOTBALL_FIXTURES_FILE") or DEFAULT_FIXTURES).expanduser()
    feed = calendar_url if calendar_url is not None else os.getenv("NEXTCLOUD_CALENDAR_ICS_URL", "")
    if feed:
        calendar = _calendar_snapshot(feed, current, fetch)
    else:
        calendar = {"configured": False, "events": [], "message": "Añade el enlace ICS de solo lectura de Nextcloud en NEXTCLOUD_CALENDAR_ICS_URL."}
    return {"calendar": calendar, "football": _football_snapshot(fixtures, current)}
