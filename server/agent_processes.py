"""Allowlisted launchd workers and their bounded, redacted logs."""
from __future__ import annotations

import os
import re
import subprocess
import time
from pathlib import Path

HOME = Path.home()
PROJECT = Path(__file__).resolve().parents[1]
PRICE_DIR = Path(os.getenv("PRICE_BOT_DIR") or PROJECT / "workers" / "price_tracker").expanduser()

PROCESSES = {
    "emby-organizer": {
        "name": "Organizador Emby",
        "description": "Clasifica y mueve las descargas a las bibliotecas.",
        "label": "com.tone.emby-organizer",
        "logs": [("Salida", HOME / "Library/Logs/emby-organizer.out.log"), ("Errores", HOME / "Library/Logs/emby-organizer.err.log")],
    },
    "price-tracker": {
        "name": "Price Tracker",
        "description": "Busca ofertas y mantiene el seguimiento de productos.",
        "label": "com.tone.ps5-price-bot",
        "logs": [("Actividad", PRICE_DIR / "logs/bot.log"), ("Salida launchd", HOME / "Library/Logs/price-tracker.launchd.out.log"), ("Errores launchd", HOME / "Library/Logs/price-tracker.launchd.err.log")],
    },
    "telegram-downloads": {
        "name": "Bot de descargas",
        "description": "Recibe enlaces y archivos enviados por Telegram.",
        "label": "com.tone.telegram-download-bot",
        "logs": [("Salida", HOME / "Library/Logs/telegram-download-bot.out.log"), ("Errores", HOME / "Library/Logs/telegram-download-bot.err.log")],
    },
    "emby-alerts": {
        "name": "Avisos Emby",
        "description": "Vigila los registros de Emby y envía alertas.",
        "label": "com.tone.emby-log-alerts",
        "logs": [("Actividad", HOME / "Library/Logs/emby-log-alerts.out.log"), ("Errores", HOME / "Library/Logs/emby-log-alerts.err.log")],
    },
    "entradas-madrid": {
        "name": "Entradas Madrid",
        "description": "Vigila las entradas y avisa cuando hay cambios.",
        "label": "com.tone.entradas-madrid",
        "logs": [("Actividad y errores", HOME / "Library/Logs/EntradasMadrid.log")],
    },
}

_SECRET_LINE = re.compile(r"(?i)(?:api[_ -]?key|token|password|passwd|secret|authorization|cookie|chat[_ -]?id)\s*[:=]")
_BEARER = re.compile(r"(?i)\bBearer\s+\S+")
_TG_TOKEN = re.compile(r"\b\d{5,}:[A-Za-z0-9_-]{20,}\b")
_ERROR = re.compile(r"(?i)(traceback|\bexception\b|\bcritical\b|\berror\b|fatal|crash|fall[oó]|[A-Za-z]+(?:Error|Exception))")
_PRICE_RUNTIME_ERROR = re.compile(
    r"(?i)^(?:20\d{2}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:,\d+)?\s+(?:CRITICAL|ERROR)\b|"
    r"Traceback \(most recent call last\):|.*\bUnhandled exception\b|.*\bprocess crashed\b)"
)
_PRICE_SOURCE_WARNING = re.compile(
    r"(?i)^20\d{2}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:,\d+)?\s+WARNING\s+[^:]+:\s+"
    r"(?:lectura parcial;|todas las URLs fallaron:)"
)
_ENTRADAS_UPSTREAM_WARNING = re.compile(
    r"(?i)^20\d{2}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\s+WARNING\s+"
    r"No se pudo consultar o abrir la página:.*(?:HTTP Error 5\d\d|timed? out|timeout|temporarily unavailable|connection reset)"
)
_ENTRADAS_SUCCESS = re.compile(
    r"(?i)^20\d{2}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\s+INFO\s+"
    r"(?:RC DEPORTIVO\b|Venta normal abierta\b)"
)
_TIMESTAMP = re.compile(r"\b(20\d{2}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2})")
ERROR_WINDOW_SECONDS = 15 * 60


def _redact(line: str) -> str:
    if _SECRET_LINE.search(line):
        return "[línea con credencial omitida]"
    line = _BEARER.sub("Bearer [omitido]", line)
    return _TG_TOKEN.sub("[token omitido]", line)[:1000]


def _tail(path: Path, lines: int) -> str:
    try:
        if not path.is_file() or path.is_symlink():
            return "(sin registro disponible)"
        with path.open("rb") as stream:
            stream.seek(0, os.SEEK_END)
            size = stream.tell()
            stream.seek(max(0, size - 512_000))
            raw = stream.read().decode("utf-8", "replace").splitlines()[-lines:]
        return "\n".join(_redact(line) for line in raw) or "(registro vacío)"
    except OSError:
        return "(no se pudo leer el registro)"


def _has_recent_error(path: Path, text: str, now: float | None = None) -> bool:
    now = time.time() if now is None else now
    # Store-level 403/404s and partial reads are expected scraper warnings;
    # they do not mean the long-running worker itself has failed. Keep them in
    # its logs, but only mark the service unhealthy for a runtime-level error.
    if path.name in {"bot.log", "price-tracker.launchd.err.log"}:
        runtime_errors = [line for line in text.splitlines() if _PRICE_RUNTIME_ERROR.search(line)]
        return _has_recent_error_by_timestamp(path, runtime_errors, now) if runtime_errors else False
    error_lines = [line for line in text.splitlines() if _ERROR.search(line)]
    if path.name == "EntradasMadrid.log":
        # A ticketing-site 5xx/network timeout is an upstream incident, not a
        # crashed monitor. Keep it visible as a warning and let the next poll
        # establish whether the site recovered before asking Sentinel to edit
        # or restart a healthy worker.
        error_lines = [line for line in error_lines if not _ENTRADAS_UPSTREAM_WARNING.search(line)]
    if not error_lines:
        return False
    if path.name == "telegram-download-bot.out.log":
        # A failed long-poll is handled by the bot's retry loop. Treat it as a
        # service failure only until a later successful poll is recorded.
        poll_errors = [line for line in error_lines if "Error loop Telegram:" in line]
        other_errors = [line for line in error_lines if "Error loop Telegram:" not in line]
        if other_errors and _has_recent_error_by_timestamp(path, other_errors, now):
            return True
        if poll_errors:
            successful = [
                line for line in text.splitlines()
                if "Conexión Telegram estable." in line or "Conexión Telegram restablecida." in line
            ]
            latest_poll_error = _line_timestamp(poll_errors[-1])
            latest_success = _line_timestamp(successful[-1]) if successful else None
            if latest_success is not None and (latest_poll_error is None or latest_success >= latest_poll_error):
                return False
            if latest_poll_error is not None:
                return -300 <= now - latest_poll_error <= ERROR_WINDOW_SECONDS
            try:
                return now - path.stat().st_mtime <= ERROR_WINDOW_SECONDS
            except OSError:
                return True
        return False
    return _has_recent_error_by_timestamp(path, error_lines, now)


def _has_recent_source_warning(path: Path, text: str, now: float | None = None) -> bool:
    now = time.time() if now is None else now
    if path.name == "EntradasMadrid.log":
        lines = text.splitlines()
        warnings = [line for line in lines if _ENTRADAS_UPSTREAM_WARNING.search(line)]
        if not warnings or not _has_recent_error_by_timestamp(path, warnings, now):
            return False
        successes = [line for line in lines if _ENTRADAS_SUCCESS.search(line)]
        latest_warning = _line_timestamp(warnings[-1])
        latest_success = _line_timestamp(successes[-1]) if successes else None
        return latest_warning is not None and (latest_success is None or latest_warning > latest_success)
    if path.name not in {"bot.log", "price-tracker.launchd.err.log"}:
        return False
    warnings = [line for line in text.splitlines() if _PRICE_SOURCE_WARNING.search(line)]
    return _has_recent_error_by_timestamp(path, warnings, now) if warnings else False


def _line_timestamp(line: str) -> float | None:
    match = _TIMESTAMP.search(line)
    if not match:
        return None
    from datetime import datetime
    try:
        return datetime.fromisoformat(match.group(1)).timestamp()
    except ValueError:
        return None


def _has_recent_error_by_timestamp(path: Path, error_lines: list[str], now: float) -> bool:
    try:
        if now - path.stat().st_mtime > ERROR_WINDOW_SECONDS:
            return False
    except OSError:
        return True
    from datetime import datetime
    for line in error_lines:
        stamp = _line_timestamp(line)
        if stamp is None:
            return True
        if -300 <= now - stamp <= ERROR_WINDOW_SECONDS:
            return True
    return False


def _state(label: str) -> dict:
    if sys_platform() != "darwin":
        return {"running": False, "state": "no disponible"}
    try:
        result = subprocess.run(["launchctl", "print", f"gui/{os.getuid()}/{label}"], capture_output=True, text=True, timeout=3)
        if result.returncode:
            return {"running": False, "state": "no cargado"}
        for line in result.stdout.splitlines():
            stripped = line.strip()
            if stripped in {"state = running", "job state = running"}:
                return {"running": True, "state": "en marcha"}
        state = "detenido"
        for line in result.stdout.splitlines():
            stripped = line.strip()
            if stripped.startswith("state = ") or stripped.startswith("job state = "):
                state = stripped.split("=", 1)[1].strip()
                break
        return {"running": False, "state": state}
    except (OSError, subprocess.TimeoutExpired):
        return {"running": False, "state": "error al consultar launchd"}


def sys_platform() -> str:
    import sys
    return sys.platform


def snapshot(lines: int = 100) -> list[dict]:
    result = []
    for process_id, spec in PROCESSES.items():
        state = _state(spec["label"])
        logs = [{"label": label, "path": path, "text": _tail(path, max(10, min(lines, 300)))} for label, path in spec["logs"]]
        error = any(_has_recent_error(item["path"], item["text"]) for item in logs)
        warning = process_id == "price-tracker" and any(
            _has_recent_source_warning(item["path"], item["text"]) for item in logs
        )
        warning = warning or process_id == "entradas-madrid" and any(
            _has_recent_source_warning(item["path"], item["text"]) for item in logs
        )
        status = "error" if not state["running"] or error else "warning" if warning else "running"
        warning_label = "Avisos de tiendas" if process_id == "price-tracker" else "Aviso temporal de la web"
        result.append({
            "id": process_id,
            "name": spec["name"],
            "description": spec["description"],
            "state": status,
            "state_label": {"error": "Revisar", "warning": warning_label, "running": "En marcha"}[status],
            "service_state": state["state"],
            "service_running": state["running"],
            "has_recent_error": error,
            "has_recent_warning": warning,
        })
    return result


def logs_for(process_id: str, lines: int = 200) -> dict | None:
    spec = PROCESSES.get(process_id)
    if not spec:
        return None
    limit = max(10, min(int(lines), 300))
    return {"id": process_id, "name": spec["name"], "logs": [{"label": label, "text": _tail(path, limit)} for label, path in spec["logs"]]}
