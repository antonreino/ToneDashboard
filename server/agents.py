"""In-memory agent run state and local-only registry for Tone Dashboard."""
from __future__ import annotations

import json
import os
import re
import threading
import time
import unicodedata
import uuid
from pathlib import Path
from typing import Any

import opencode_bridge

REGISTRY_PATH = Path.home() / "Library" / "Application Support" / "ToneDashboard" / "agents.json"
DEFAULT_AGENTS = [{
    "id": "tonetti",
    "name": "Tonetti",
    "role": "Agente de código",
    "provider_id": "local",
    "model_id": "Qwen3.8-27B-oQ4e-mtp",
}]
_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,39}\Z")
_RUNS: dict[str, dict[str, Any]] = {}
_RUN_LOCK = threading.RLock()
_AGENT_LOCK = threading.RLock()
_MAX_RUN_AGE = 15 * 60


def _registry() -> list[dict[str, str]]:
    with _AGENT_LOCK:
        try:
            if not REGISTRY_PATH.exists():
                return [dict(row) for row in DEFAULT_AGENTS]
            data = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return [row for row in data if isinstance(row, dict) and _valid_agent(row)]
        except (OSError, json.JSONDecodeError):
            pass
        return [dict(row) for row in DEFAULT_AGENTS]


def _valid_agent(row: dict) -> bool:
    return (
        isinstance(row.get("id"), str) and bool(_ID.fullmatch(row["id"]))
        and isinstance(row.get("name"), str) and 1 <= len(row["name"]) <= 48
        and row.get("provider_id") == "local"
        and isinstance(row.get("model_id"), str) and len(row["model_id"]) <= 160
    )


def _save_registry(rows: list[dict[str, str]]) -> None:
    REGISTRY_PATH.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temp = REGISTRY_PATH.with_suffix(".tmp")
    temp.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(temp, 0o600)
    os.replace(temp, REGISTRY_PATH)


def _slug(name: str) -> str:
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    slug = re.sub(r"[^a-z0-9]+", "-", plain).strip("-")[:32]
    return slug or "agente"


def add_agent(body: Any) -> tuple[dict, int]:
    if not isinstance(body, dict) or set(body) != {"name", "model_id"}:
        return {"error": "Datos de agente no válidos"}, 400
    name = body.get("name")
    model_id = body.get("model_id")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 48 or not isinstance(model_id, str):
        return {"error": "Indica un nombre y un modelo local"}, 400
    name = name.strip()
    available = {model["id"] for model in opencode_bridge.models()}
    if model_id not in available:
        return {"error": "El modelo no está disponible en el proveedor local"}, 400
    with _AGENT_LOCK:
        rows = _registry()
        base = _slug(name)
        identifier = base
        suffix = 2
        ids = {row["id"] for row in rows}
        while identifier in ids:
            identifier = f"{base[:35]}-{suffix}"
            suffix += 1
        item = {"id": identifier, "name": name, "role": "Agente de código", "provider_id": "local", "model_id": model_id}
        rows.append(item)
        _save_registry(rows)
    return {"agent": item}, 201


def list_agents(available_models: list[dict[str, str]] | None = None) -> list[dict]:
    model_rows = opencode_bridge.models() if available_models is None else available_models
    available = {model["id"]: model["name"] for model in model_rows}
    with _RUN_LOCK:
        now = time.time()
        for run_id, run in list(_RUNS.items()):
            if now - run.get("updated", now) > _MAX_RUN_AGE:
                _RUNS.pop(run_id, None)
        return [
            {
                "id": agent["id"],
                "name": agent["name"],
                "role": agent.get("role", "Agente de código"),
                "model_name": available.get(agent["model_id"], agent["model_id"]),
                "state": "working" if any(run["agent_id"] == agent["id"] and run["status"] in {"running", "approval"} for run in _RUNS.values()) else ("ready" if agent["model_id"] in available else "error"),
                "state_label": "Trabajando" if any(run["agent_id"] == agent["id"] and run["status"] in {"running", "approval"} for run in _RUNS.values()) else ("Disponible" if agent["model_id"] in available else "Modelo no disponible"),
            }
            for agent in _registry()
        ]


def _prompt_text(agent: dict[str, str], messages: list[dict[str, str]]) -> str:
    transcript = []
    for message in messages[-12:]:
        role = "Usuario" if message["role"] == "user" else agent["name"]
        transcript.append(f"{role}: {message['content'][:4000]}")
    return (
        "Eres el agente de código que aparece dentro de Tone Dashboard. "
        "Responde en español, de forma clara. Estás trabajando en el repositorio local de Tone Dashboard. "
        "Puedes leer y editar el proyecto según las reglas de OpenCode; cualquier acción de sistema pendiente debe esperar aprobación humana. "
        "No reveles credenciales ni datos de otros archivos. Mantén esta conversación efímera.\n\n"
        + "\n\n".join(transcript)
    )


def start_chat(agent_id: str, body: Any) -> tuple[dict, int]:
    if not isinstance(body, dict) or set(body) - {"message", "history"}:
        return {"error": "Solicitud no válida"}, 400
    message = body.get("message")
    history = body.get("history", [])
    if not isinstance(message, str) or not message.strip() or len(message) > 4000:
        return {"error": "Escribe un mensaje (máximo 4.000 caracteres)"}, 400
    if not isinstance(history, list) or len(history) > 12:
        return {"error": "Historial temporal no válido"}, 400
    safe_history = []
    for item in history:
        if not isinstance(item, dict) or item.get("role") not in {"user", "assistant"} or not isinstance(item.get("content"), str):
            return {"error": "Historial temporal no válido"}, 400
        safe_history.append({"role": item["role"], "content": item["content"][:4000]})
    safe_history.append({"role": "user", "content": message.strip()})
    agent = next((row for row in _registry() if row["id"] == agent_id), None)
    if not agent:
        return {"error": "Agente no encontrado"}, 404
    if agent["model_id"] not in {model["id"] for model in opencode_bridge.models()}:
        return {"error": "El modelo local no está disponible"}, 503
    if not opencode_bridge.health():
        return {"error": "OpenCode no está disponible en este Mac"}, 503
    run_id = uuid.uuid4().hex
    with _RUN_LOCK:
        if any(run["agent_id"] == agent_id and run["status"] == "running" for run in _RUNS.values()):
            return {"error": "Este agente ya está atendiendo una solicitud"}, 409
        _RUNS[run_id] = {"id": run_id, "agent_id": agent_id, "status": "running", "reply": "", "permission": None, "updated": time.time()}
    thread = threading.Thread(target=_run, args=(run_id, agent, safe_history), name=f"tone-agent-{agent_id}", daemon=True)
    thread.start()
    return {"run_id": run_id, "status": "running"}, 202


def _set_run(run_id: str, **values: Any) -> None:
    with _RUN_LOCK:
        if run_id in _RUNS:
            _RUNS[run_id].update(values, updated=time.time())


def _run(run_id: str, agent: dict[str, str], messages: list[dict[str, str]]) -> None:
    session_id = ""
    try:
        session_id = opencode_bridge.session_create(f"Tone Dashboard · {agent['name']} · temporal", agent)
        _set_run(run_id, session_id=session_id)
        opencode_bridge.send_prompt(session_id, agent, _prompt_text(agent, messages))
        deadline = time.monotonic() + 300
        while time.monotonic() < deadline:
            active = opencode_bridge.active_sessions()
            permissions = opencode_bridge.pending_permissions(session_id)
            current = None
            with _RUN_LOCK:
                current = _RUNS.get(run_id)
            if current is None:
                return
            decisions = current.get("decisions", {})
            visible = [item for item in permissions if item["id"] not in decisions]
            if visible:
                _set_run(run_id, permission=visible[0], status="approval")
            elif session_id in active:
                _set_run(run_id, status="running", permission=None)
            else:
                reply = opencode_bridge.final_text(session_id)
                if reply:
                    _set_run(run_id, status="complete", reply=reply, permission=None)
                else:
                    _set_run(run_id, status="error", error="El agente terminó sin respuesta visible.")
                return
            time.sleep(0.75)
        _set_run(run_id, status="error", error="La solicitud superó el límite de cinco minutos.")
    except Exception:
        _set_run(run_id, status="error", error="OpenCode no pudo completar la solicitud. Revisa los registros del servicio.")
    finally:
        if session_id:
            try:
                opencode_bridge.delete_session(session_id)
            except Exception:
                pass
            with _RUN_LOCK:
                run = _RUNS.get(run_id)
                if run:
                    run.pop("session_id", None)


def run_status(run_id: str) -> dict | None:
    if not re.fullmatch(r"[a-f0-9]{32}", run_id):
        return None
    with _RUN_LOCK:
        row = _RUNS.get(run_id)
        if not row:
            return None
        return {key: value for key, value in row.items() if key not in {"session_id", "decisions"}}


def decide_permission(run_id: str, body: Any) -> tuple[dict, int]:
    if not re.fullmatch(r"[a-f0-9]{32}", run_id) or not isinstance(body, dict) or set(body) != {"permission_id", "decision"}:
        return {"error": "Solicitud de permiso no válida"}, 400
    permission_id, decision = body.get("permission_id"), body.get("decision")
    if not isinstance(permission_id, str) or decision not in {"once", "reject"}:
        return {"error": "Decisión no válida"}, 400
    with _RUN_LOCK:
        run = _RUNS.get(run_id)
        if not run or run["status"] != "approval" or not run.get("session_id"):
            return {"error": "La solicitud ya no está pendiente"}, 409
        permission = run.get("permission") or {}
        if permission.get("id") != permission_id:
            return {"error": "La solicitud no coincide"}, 404
        session_id = run["session_id"]
    try:
        opencode_bridge.reply_permission(session_id, permission_id, decision)
    except opencode_bridge.OpenCodeError:
        return {"error": "OpenCode no pudo registrar la decisión"}, 503
    with _RUN_LOCK:
        run = _RUNS.get(run_id)
        if run:
            run.setdefault("decisions", {})[permission_id] = decision
            run.update(status="running", permission=None, updated=time.time())
    return {"ok": True}, 200
