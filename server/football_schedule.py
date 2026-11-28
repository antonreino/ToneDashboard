"""Select the next fixture for each tracked team without external lookups."""

from __future__ import annotations

import re
from datetime import date, datetime, time
from typing import Any, Iterable
from zoneinfo import ZoneInfo

MADRID = ZoneInfo("Europe/Madrid")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}\Z")
_TIME = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d\Z")


def _parse_reference(value: str | date | datetime) -> datetime:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=MADRID)
        return value.astimezone(MADRID)
    if isinstance(value, date):
        return datetime.combine(value, time.min, MADRID)
    if not isinstance(value, str) or not _DATE.fullmatch(value):
        raise ValueError("La fecha de referencia debe ser YYYY-MM-DD o datetime")
    try:
        return datetime.combine(date.fromisoformat(value), time.min, MADRID)
    except ValueError as exc:
        raise ValueError(f"Fecha inválida: {value}") from exc


def _parse_fixture_datetime(fixture: dict[str, Any]) -> datetime:
    day, hour = fixture.get("fecha"), fixture.get("hora")
    if not isinstance(day, str) or not _DATE.fullmatch(day):
        raise ValueError(f"Fecha inválida: {day}")
    if not isinstance(hour, str) or not _TIME.fullmatch(hour):
        raise ValueError(f"Hora inválida: {hour}")
    try:
        return datetime.combine(date.fromisoformat(day), time.fromisoformat(hour), MADRID)
    except ValueError as exc:
        raise ValueError(f"Fecha u hora inválida: {day} {hour}") from exc


def _duplicate_key(fixture: dict[str, Any]) -> tuple[str, str, str, str]:
    home, away = fixture.get("local", ""), fixture.get("visitante", "")
    if not isinstance(home, str) or not isinstance(away, str):
        raise ValueError("Los nombres de local y visitante deben ser texto")
    return (*sorted((home.strip().casefold(), away.strip().casefold())), fixture["fecha"], fixture["hora"])


def proximo_partido_por_equipo(
    partidos: Iterable[dict[str, Any]],
    equipos_siguientes: Iterable[str],
    fecha_referencia: str | date | datetime,
) -> dict[str, dict[str, Any]]:
    """Return the nearest future fixture for each team.

    Duplicate source rows for one meeting (including reversed home/away rows)
    are collapsed by team pair, date and time. Separate meetings between the
    same teams on different dates remain separate. The input match fields are
    preserved and missing competition, logo and broadcaster fields stay absent.
    """
    reference = _parse_reference(fecha_referencia)
    deduped: dict[tuple[str, str, str, str], tuple[datetime, dict[str, Any]]] = {}
    for fixture in partidos:
        if not isinstance(fixture, dict):
            raise ValueError("Cada partido debe ser un objeto")
        match_time = _parse_fixture_datetime(fixture)
        if match_time < reference:
            continue
        key = _duplicate_key(fixture)
        deduped.setdefault(key, (match_time, fixture))

    matches = [item for _, item in sorted(deduped.items(), key=lambda pair: pair[1][0])]
    result: dict[str, dict[str, Any]] = {}
    for team in equipos_siguientes:
        next_fixture = next(
            (fixture for _, fixture in matches if team in (fixture.get("local"), fixture.get("visitante"))),
            None,
        )
        result[team] = {
            "equipo": team,
            "proximo_partido": ({**next_fixture, "equipo": team} if next_fixture else {}),
            "tiene_proximo": next_fixture is not None,
        }
    return result
