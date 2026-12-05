"""Independent, state-change observer for ToneDashboard's local workers."""
from __future__ import annotations

import json
import logging
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from dotenv import dotenv_values

import agent_processes
import supervisor_agent


APP_DIR = Path(__file__).resolve().parent
ENV_FILE = APP_DIR / ".env"
STATE_PATH = Path.home() / "Library" / "Application Support" / "ToneDashboard" / "bot-observer.json"
OBSERVER_LABEL = "com.tone.bot-observer"
POLL_SECONDS = 60
STALE_AFTER_SECONDS = 180
AUTO_RESTART_COOLDOWN_SECONDS = 30 * 60
MAX_EVENTS = 100
logger = logging.getLogger("tone.bot_observer")


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _load_state(path: Path) -> dict[str, Any]:
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 1_000_000:
            return {"processes": {}, "events": []}
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict):
            return {"processes": {}, "events": []}
        processes = value.get("processes") if isinstance(value.get("processes"), dict) else {}
        events = value.get("events") if isinstance(value.get("events"), list) else []
        return {
            "checked_at": value.get("checked_at") if isinstance(value.get("checked_at"), str) else None,
            "processes": processes,
            "events": [event for event in events[-MAX_EVENTS:] if isinstance(event, dict)],
            "pending_notifications": [
                item for item in value.get("pending_notifications", [])[-MAX_EVENTS:]
                if isinstance(item, dict)
                and item.get("kind") in {"failure", "recovery"}
                and item.get("process_id") in agent_processes.PROCESSES
                and isinstance(item.get("message"), str)
            ] if isinstance(value.get("pending_notifications", []), list) else [],
            "restart_history": {
                process_id: timestamp for process_id, timestamp in (value.get("restart_history") or {}).items()
                if process_id in supervisor_agent.RESTARTABLE and isinstance(timestamp, (int, float)) and timestamp > 0
            } if isinstance(value.get("restart_history", {}), dict) else {},
        }
    except (OSError, json.JSONDecodeError):
        return {"processes": {}, "events": []}


def _persist(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path.parent, 0o700)
    if path.is_symlink():
        raise OSError("Observer state path may not be a symlink")
    temp = path.with_suffix(".tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(temp, flags, 0o600)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            descriptor = -1
            stream.write(json.dumps(state, ensure_ascii=False, separators=(",", ":")) + "\n")
    finally:
        if descriptor >= 0:
            os.close(descriptor)
    os.replace(temp, path)


def _telegram_alert(message: str) -> str:
    """Send a state transition once; read credentials afresh after token rotation."""
    config = dotenv_values(ENV_FILE)
    token = str(config.get("TELEGRAM_BOT_TOKEN") or os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    chat_id = str(config.get("TELEGRAM_CHAT_ID") or os.getenv("TELEGRAM_CHAT_ID") or "").strip()
    if not token or not chat_id:
        return "not_configured"
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    body = urllib.parse.urlencode({"chat_id": chat_id, "text": message, "disable_web_page_preview": "true"}).encode()
    request = urllib.request.Request(url, data=body, method="POST", headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(request, timeout=8) as response:
            result = json.loads(response.read(64_000))
            return "sent" if response.status == 200 and result.get("ok") is True else "rejected"
    except urllib.error.HTTPError as exc:
        return f"http_{exc.code}"
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
        return "network_error"


def _safe_process_state(row: dict[str, Any]) -> dict[str, Any]:
    process_id = str(row.get("id") or "")
    spec = agent_processes.PROCESSES.get(process_id)
    if spec is None:
        raise ValueError("Unknown observed process")
    state = row.get("state") if row.get("state") in {"running", "warning", "error"} else "error"
    service_state = str(row.get("service_state") or "desconocido")[:80]
    return {
        "id": process_id,
        "name": spec["name"],
        "state": state,
        "state_label": str(row.get("state_label") or "Revisar")[:100],
        "service_state": service_state,
        "service_running": bool(row.get("service_running")),
        "has_recent_error": bool(row.get("has_recent_error")),
        "has_recent_warning": bool(row.get("has_recent_warning")),
    }


class BotObserver:
    """Poll allowlisted services, persist transitions and notify only on changes."""

    def __init__(
        self,
        state_path: Path = STATE_PATH,
        process_snapshot: Callable[[], list[dict[str, Any]]] | None = None,
        notifier: Callable[[str], str] = _telegram_alert,
    ):
        self.state_path = state_path
        self.process_snapshot = process_snapshot or agent_processes.snapshot
        self.notifier = notifier
        self._lock = threading.RLock()
        self._state = _load_state(state_path)
        self._state.setdefault("pending_notifications", [])

    def _record(self, state: dict[str, Any], event: dict[str, Any]) -> None:
        state.setdefault("events", []).append({"at": _now(), **event})
        state["events"] = state["events"][-MAX_EVENTS:]

    def _persist(self) -> None:
        _persist(self.state_path, self._state)

    def run_once(self) -> dict[str, Any]:
        rows = self.process_snapshot()
        current = {row["id"]: _safe_process_state(row) for row in rows if isinstance(row, dict) and row.get("id") in agent_processes.PROCESSES}
        for process_id in set(agent_processes.PROCESSES) - set(current):
            spec = agent_processes.PROCESSES[process_id]
            current[process_id] = {
                "id": process_id,
                "name": spec["name"],
                "state": "error",
                "state_label": "Sin datos",
                "service_state": "sin respuesta",
                "service_running": False,
                "has_recent_error": True,
            }
        now = _now()
        with self._lock:
            previous_snapshot = dict(self._state.get("processes") or {})
            restart_history = dict(self._state.get("restart_history") or {})
        first_check = not previous_snapshot
        for process_id, row in current.items():
            previous_row = previous_snapshot.get(process_id)
            previous_state = previous_row.get("state") if isinstance(previous_row, dict) else None
            if first_check:
                continue
            if row["state"] == "warning" and previous_state != "warning":
                try:
                    review = supervisor_agent.diagnose(process_id, row)
                except Exception:
                    review = {"diagnosis": "Centinela no pudo consultar OpenClaw; el aviso queda registrado sin reinicio.", "confidence": 0.0}
                row["diagnosis"] = review.get("diagnosis", "Centinela no obtuvo un diagnóstico.")
                row["diagnosis_confidence"] = review.get("confidence", 0.0)
                continue
            if row["state"] != "error" or previous_state == "error":
                continue
            last_restart = float(restart_history.get(process_id, 0))
            allow_restart = time.time() - last_restart >= AUTO_RESTART_COOLDOWN_SECONDS
            try:
                review = supervisor_agent.review_and_repair(process_id, row, allow_restart=allow_restart)
            except Exception:
                review = {
                    "diagnosis": "Centinela no pudo completar el diagnóstico; no se ejecutó ninguna acción automática.",
                    "confidence": 0.0,
                    "restart": {"attempted": False, "ok": False, "message": "Requiere revisión manual."},
                }
            row["diagnosis"] = review.get("diagnosis", "Centinela no obtuvo un diagnóstico.")
            row["diagnosis_confidence"] = review.get("confidence", 0.0)
            row["remediation"] = review.get("restart", {})
            if row["remediation"].get("attempted"):
                restart_history[process_id] = time.time()
            if row["remediation"].get("ok") and row["remediation"].get("service_running"):
                row["state"] = "warning" if row["has_recent_warning"] else "running"
                row["state_label"] = "Avisos de tiendas" if row["state"] == "warning" else "Reparado por Centinela"
                row["service_state"] = "en marcha"
                row["service_running"] = True

        with self._lock:
            previous = self._state.get("processes") or {}
            first_check = not previous
            if first_check:
                issues = [row for row in current.values() if row["state"] == "error"]
                self._record(self._state, {
                    "kind": "baseline",
                    "process_id": "bot-observer",
                    "message": f"Vigilancia iniciada: {len(current)} procesos; {len(issues)} requieren revisión. No se envió aviso por el estado previo.",
                })
            else:
                for process_id, row in current.items():
                    old = previous.get(process_id)
                    remediation = row.get("remediation") or {}
                    remediation_notification_queued = False
                    if remediation.get("attempted"):
                        diagnosis = str(row.get("diagnosis") or "")[:400]
                        message = f"Centinela (OpenClaw): {diagnosis} Acción: {remediation.get('message', 'reinicio revisado')}"
                        self._record(self._state, {
                            "kind": "remediation" if remediation.get("ok") else "remediation-failed",
                            "process_id": process_id,
                            "process_name": row["name"],
                            "message": message,
                        })
                        is_recovery = bool(remediation.get("ok") and row["state"] != "error")
                        self._state.setdefault("pending_notifications", []).append({
                            "id": uuid.uuid4().hex,
                            "kind": "recovery" if is_recovery else "failure",
                            "process_id": process_id,
                            "message": (
                                f"✅ Centinela (OpenClaw): {row['name']} quedó reparado. {diagnosis} {remediation.get('message', '')}"
                                if is_recovery else
                                f"⚠️ Centinela (OpenClaw): no pudo confirmar la reparación de {row['name']}. {diagnosis} {remediation.get('message', '')}"
                            )[:900],
                            "attempts": 0,
                            "next_attempt_at": 0,
                        })
                        remediation_notification_queued = True
                    if not isinstance(old, dict) or old.get("state") == row["state"]:
                        continue
                    if row["state"] == "error":
                        kind = "failure"
                    elif row["state"] == "warning":
                        kind = "warning"
                    else:
                        kind = "recovery"
                    self._record(self._state, {
                        "kind": kind,
                        "process_id": process_id,
                        "process_name": row["name"],
                        "message": (
                            f"{row['name']}: {row['state_label']} (launchd: {row['service_state']}). "
                            f"Centinela (OpenClaw): {row.get('diagnosis', '')} "
                            f"{(row.get('remediation') or {}).get('message', '')}"
                        )[:900],
                    })
                    should_notify = (kind == "failure" or (kind == "recovery" and old.get("state") == "error")) and not remediation_notification_queued
                    if should_notify:
                        self._state.setdefault("pending_notifications", []).append({
                            "id": uuid.uuid4().hex,
                            "kind": kind,
                            "process_id": process_id,
                            "message": (
                                (
                                    f"⚠️ Centinela (OpenClaw): {row['name']} requiere revisión. "
                                    f"{row.get('diagnosis', '')} "
                                    f"{(row.get('remediation') or {}).get('message', '')}"
                                )[:900]
                                if kind == "failure"
                                else (
                                    f"✅ Centinela (OpenClaw): {row['name']} se ha recuperado. "
                                    f"{row.get('diagnosis', '')} "
                                    f"{(row.get('remediation') or {}).get('message', 'El servicio volvió a estar en marcha.')}"
                                )[:900]
                            ),
                            "attempts": 0,
                            "next_attempt_at": 0,
                        })
            self._state.update({"checked_at": now, "processes": current, "restart_history": restart_history, "last_error": ""})
            self._persist()

        now_epoch = time.time()
        with self._lock:
            due = [dict(item) for item in self._state.get("pending_notifications", []) if item.get("next_attempt_at", 0) <= now_epoch]
        for item in due:
            try:
                outcome = self.notifier(item["message"])
            except Exception:
                outcome = "send_error"
            with self._lock:
                pending = self._state.get("pending_notifications", [])
                active = next((queued for queued in pending if queued.get("id") == item.get("id")), None)
                if active is None:
                    continue
                if outcome == "sent":
                    self._state["pending_notifications"] = [queued for queued in pending if queued.get("id") != item.get("id")]
                    self._record(self._state, {"kind": "notified", "process_id": item["process_id"], "message": f"Aviso enviado para {agent_processes.PROCESSES[item['process_id']]['name']}."})
                else:
                    attempts = min(20, int(active.get("attempts", 0)) + 1)
                    active["attempts"] = attempts
                    active["next_attempt_at"] = now_epoch + min(900, 60 * (2 ** min(attempts - 1, 4)))
                    safe_outcome = outcome if isinstance(outcome, str) and outcome in {"not_configured", "rejected", "network_error", "send_error"} else (outcome if isinstance(outcome, str) and outcome.startswith("http_") and outcome[5:].isdigit() else "unknown_error")
                    self._record(self._state, {
                        "kind": "notification",
                        "process_id": item["process_id"],
                        "message": f"Aviso pendiente de {agent_processes.PROCESSES[item['process_id']]['name']} ({safe_outcome}); se reintentará.",
                    })
                self._persist()
        return self.snapshot()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            disk = _load_state(self.state_path)
            if disk.get("checked_at"):
                self._state.update(disk)
            state = json.loads(json.dumps(self._state))
        launchd = agent_processes._state(OBSERVER_LABEL)
        checked_at = state.get("checked_at")
        stale = True
        if isinstance(checked_at, str):
            try:
                checked = datetime.fromisoformat(checked_at)
                stale = (datetime.now(checked.tzinfo) - checked).total_seconds() > STALE_AFTER_SECONDS
            except ValueError:
                stale = True
        processes = state.get("processes", {})
        issues = [item for item in processes.values() if isinstance(item, dict) and item.get("state") == "error"]
        running = bool(launchd.get("running")) and not stale and not state.get("last_error")
        return {
            "running": running,
            "state": "running" if running else "error",
            "state_label": (f"Vigilando · {len(issues)} por revisar" if issues else "Vigilando") if running else "Sin pulso",
            "service_state": launchd.get("state", "desconocido"),
            "checked_at": checked_at,
            "issue_count": len(issues),
            "issues": [item.get("id") for item in issues],
            "last_error": str(state.get("last_error") or "")[:160],
        }

    def process_card(self) -> dict[str, Any]:
        status = self.snapshot()
        return {
            "id": "bot-observer",
            "name": "Centinela",
            "description": f"Observa {len(agent_processes.PROCESSES)} bots y avisa por Telegram cuando cambia su estado.",
            "state": "running" if status["running"] else "error",
            "state_label": status["state_label"],
            "service_state": status["service_state"],
            "has_recent_error": not status["running"],
        }

    def logs_for(self, lines: int = 100) -> dict[str, Any]:
        limit = max(10, min(int(lines), 300))
        state = _load_state(self.state_path)
        events = state.get("events", [])[-limit:]
        text = "\n".join(f"{event.get('at', '')} · {event.get('message', 'Cambio observado')}" for event in events)
        if not text:
            text = "(Centinela todavía no ha completado su primera revisión.)"
        return {"id": "bot-observer", "name": "Centinela", "logs": [{"label": "Cambios observados", "text": text}]}


def run_forever(interval: int = POLL_SECONDS) -> None:
    observer = BotObserver()
    logger.info("Centinela iniciado; comprobación cada %s segundos.", max(15, interval))
    while True:
        try:
            status = observer.run_once()
            logger.info("Revisión completada: %s bots, %s por revisar.", len(agent_processes.PROCESSES), status["issue_count"])
        except Exception as exc:
            logger.error("No se pudo completar la revisión (%s).", type(exc).__name__)
            with observer._lock:
                observer._state["checked_at"] = _now()
                observer._state["last_error"] = "No se pudo consultar el estado de los servicios."
                observer._record(observer._state, {"kind": "observer-error", "process_id": "bot-observer", "message": observer._state["last_error"]})
                try:
                    observer._persist()
                except OSError:
                    logger.error("No se pudo guardar el estado del Centinela.")
        time.sleep(max(15, interval))


_DEFAULT_OBSERVER = BotObserver()


def snapshot() -> dict[str, Any]:
    return _DEFAULT_OBSERVER.snapshot()


def process_card() -> dict[str, Any]:
    return _DEFAULT_OBSERVER.process_card()


def logs_for(lines: int = 100) -> dict[str, Any]:
    return _DEFAULT_OBSERVER.logs_for(lines)
