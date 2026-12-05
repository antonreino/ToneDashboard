"""Independent heartbeat watchdog for the Centinela LaunchAgent."""
from __future__ import annotations

import json
import logging
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from dotenv import dotenv_values

import agent_processes


APP_DIR = Path(__file__).resolve().parent
ENV_FILE = APP_DIR / ".env"
STATE_PATH = Path.home() / "Library" / "Application Support" / "ToneDashboard" / "bot-observer-watchdog.json"
HEARTBEAT_PATH = Path.home() / "Library" / "Application Support" / "ToneDashboard" / "bot-observer.json"
OBSERVER_LABEL = "com.tone.bot-observer"
STALE_AFTER_SECONDS = 180
logger = logging.getLogger("tone.bot_observer_watchdog")


def _load_state() -> dict[str, Any]:
    try:
        if STATE_PATH.is_symlink() or not STATE_PATH.is_file() or STATE_PATH.stat().st_size > 64_000:
            return {"observed": None, "pending": []}
        data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {"observed": None, "pending": []}
        pending = data.get("pending") if isinstance(data.get("pending"), list) else []
        return {
            "observed": data.get("observed") if data.get("observed") in {"healthy", "down"} else None,
            "pending": [
                item for item in pending[-10:]
                if isinstance(item, dict)
                and item.get("state") in {"healthy", "down"}
                and isinstance(item.get("message"), str)
                and isinstance(item.get("next_attempt_at", 0), (int, float))
            ],
        }
    except (OSError, json.JSONDecodeError):
        return {"observed": None, "pending": []}


def _persist(state: dict[str, Any]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(STATE_PATH.parent, 0o700)
    if STATE_PATH.is_symlink():
        raise OSError("Watchdog state path may not be a symlink")
    temporary = STATE_PATH.with_suffix(".tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(temporary, flags, 0o600)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            fd = -1
            stream.write(json.dumps(state, ensure_ascii=False, separators=(",", ":")) + "\n")
    finally:
        if fd >= 0:
            os.close(fd)
    os.replace(temporary, STATE_PATH)


def _health(now: float | None = None) -> tuple[str, str, str | None]:
    now = time.time() if now is None else now
    launchd = agent_processes._state(OBSERVER_LABEL)
    checked_at = None
    try:
        if HEARTBEAT_PATH.is_symlink() or not HEARTBEAT_PATH.is_file() or HEARTBEAT_PATH.stat().st_size > 1_000_000:
            raise ValueError("Estado de pulso no disponible")
        data = json.loads(HEARTBEAT_PATH.read_text(encoding="utf-8"))
        value = data.get("checked_at") if isinstance(data, dict) else None
        has_error = bool(data.get("last_error")) if isinstance(data, dict) else False
        if not isinstance(value, str):
            raise ValueError("Falta marca de pulso")
        checked = datetime.fromisoformat(value)
        if checked.tzinfo is None:
            raise ValueError("Marca de pulso sin zona horaria")
        checked_at = checked.isoformat(timespec="seconds")
        age = now - checked.timestamp()
        if has_error:
            return "down", "Centinela informa de un error interno en su última revisión", checked_at
        if age > STALE_AFTER_SECONDS:
            launchd_state = "launchd indica que está detenido" if not launchd.get("running") else "launchd lo mantiene activo"
            return "down", f"sin pulso hace {max(0, int(age // 60))} min; {launchd_state}", checked_at
        return "healthy", "pulso actualizado", checked_at
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        if not launchd.get("running"):
            return "down", "launchd indica que Centinela está detenido", checked_at
        return "down", "no se pudo leer un pulso válido", checked_at


def _notify(message: str) -> str:
    config = dotenv_values(ENV_FILE)
    token = str(config.get("TELEGRAM_BOT_TOKEN") or os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    chat_id = str(config.get("TELEGRAM_CHAT_ID") or os.getenv("TELEGRAM_CHAT_ID") or "").strip()
    if not token or not chat_id:
        return "not_configured"
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=urllib.parse.urlencode({"chat_id": chat_id, "text": message, "disable_web_page_preview": "true"}).encode(),
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    try:
        with urllib.request.urlopen(request, timeout=8) as response:
            payload = json.loads(response.read(64_000))
            return "sent" if response.status == 200 and payload.get("ok") is True else "rejected"
    except urllib.error.HTTPError as exc:
        return f"http_{exc.code}"
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
        return "network_error"


def run_once() -> dict[str, Any]:
    observed, reason, checked_at = _health()
    state = _load_state()
    previous = state.get("observed")
    if previous != observed and (previous is not None or observed == "down"):
        if observed == "down":
            message = f"🚨 Centinela está caído o sin pulso: {reason}. Último pulso: {checked_at or 'no disponible'}."
        else:
            message = f"✅ Centinela vuelve a responder. Último pulso: {checked_at or 'actualizado'}."
        state.setdefault("pending", []).append({
            "id": uuid.uuid4().hex,
            "state": observed,
            "message": message[:700],
            "attempts": 0,
            "next_attempt_at": 0,
        })
        state["pending"] = state["pending"][-10:]
    state["observed"] = observed

    pending = state.get("pending", [])
    now = time.time()
    if pending and pending[0].get("next_attempt_at", 0) <= now:
        item = pending[0]
        outcome = _notify(item["message"])
        if outcome == "sent":
            state["pending"] = pending[1:]
            logger.info("Aviso de %s enviado por Telegram.", item["state"])
        else:
            attempts = min(20, int(item.get("attempts", 0)) + 1)
            item["attempts"] = attempts
            item["next_attempt_at"] = now + min(900, 60 * (2 ** min(attempts - 1, 4)))
            logger.warning("Aviso pendiente de Centinela (%s); se reintentará.", outcome)
    _persist(state)
    logger.info("Comprobación de pulso: %s (%s).", observed, reason)
    return {"state": observed, "reason": reason, "checked_at": checked_at, "pending": len(state.get("pending", []))}


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if "--watch" in sys.argv:
        while True:
            try:
                run_once()
            except Exception as exc:
                logger.error("No se pudo completar la comprobación (%s).", type(exc).__name__)
            time.sleep(60)
    else:
        run_once()
