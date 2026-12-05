"""Private, loopback-only bridge from ToneDashboard to OpenClaw Gateway."""
from __future__ import annotations

import json
import re
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


CONFIG_PATH = Path.home() / ".openclaw" / "openclaw.json"
OPENCLAW_BIN = Path.home() / ".openclaw" / "bin" / "openclaw"
WORKSPACES = Path.home() / "Library" / "Application Support" / "ToneDashboard" / "openclaw-agents"
PROJECT_ROOT = Path(__file__).resolve().parents[1]
_AGENT_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}\Z")
_CONVERSATION_ID = re.compile(r"[a-f0-9]{32}\Z")
_FILE_TOOLS = ["read", "write", "edit", "apply_patch"]


class OpenClawError(RuntimeError):
    """Safe-to-display error that never includes request bodies or credentials."""


def _config() -> tuple[str, str, dict[str, Any]]:
    try:
        value = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        gateway = value.get("gateway") if isinstance(value, dict) else None
        if not isinstance(gateway, dict):
            raise ValueError("gateway config missing")
        bind = gateway.get("bind", "loopback")
        if bind != "loopback":
            raise ValueError("gateway must remain loopback-only")
        port = int(gateway.get("port", 18789))
        if not 1 <= port <= 65535:
            raise ValueError("invalid gateway port")
        auth = gateway.get("auth") if isinstance(gateway.get("auth"), dict) else {}
        token = auth.get("token")
        if auth.get("mode", "token") != "token" or not isinstance(token, str) or not token:
            raise ValueError("gateway token auth is required")
        return f"http://127.0.0.1:{port}", token, value
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
        raise OpenClawError("OpenClaw no está configurado como Gateway local autenticado") from exc


def _request(method: str, path: str, body: dict[str, Any] | None = None, timeout: float = 10) -> Any:
    if not path.startswith("/") or ".." in path.split("/"):
        raise OpenClawError("Ruta de OpenClaw no válida")
    base, token, _ = _config()
    raw = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        base + path,
        data=raw,
        method=method,
        headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/json",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = response.read(2_000_000)
            return json.loads(data) if data else None
    except urllib.error.HTTPError as exc:
        # Gateway bodies can include conversation or filesystem content.
        raise OpenClawError(f"OpenClaw respondió con HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        raise OpenClawError("No se pudo consultar el Gateway local de OpenClaw") from exc


def health() -> bool:
    try:
        base, _, _ = _config()
        request = urllib.request.Request(base + "/healthz", headers={"Accept": "application/json"})
        with urllib.request.urlopen(request, timeout=4) as response:
            return response.status == 200
    except (OpenClawError, urllib.error.URLError, TimeoutError, OSError):
        return False


def _workspace(row: dict[str, Any]) -> Path | None:
    raw = row.get("workspace")
    if not isinstance(raw, str) or not raw:
        return None
    path = Path(raw).expanduser()
    if path.is_symlink():
        return None
    return path.resolve(strict=False)


def _safe_dashboard_agent(identifier: str, row: dict[str, Any]) -> bool:
    tools = row.get("tools") if isinstance(row.get("tools"), dict) else {}
    if identifier == "main":
        return (
            _workspace(row) == PROJECT_ROOT.resolve()
            and tools.get("profile") == "coding"
            and tools.get("allow") == _FILE_TOOLS
            and tools.get("fs") == {"workspaceOnly": True}
        )
    if identifier == "centinela":
        return tools.get("profile") == "minimal" and not tools.get("allow") and not tools.get("fs")
    workspace = _workspace(row)
    if WORKSPACES.is_symlink() or WORKSPACES.parent.is_symlink():
        return False
    try:
        relative = workspace.relative_to(WORKSPACES.resolve()) if workspace else None
    except ValueError:
        return False
    return bool(
        relative
        and len(relative.parts) == 1
        and relative.name == identifier
        and Path(row.get("workspace", "")).expanduser() == WORKSPACES / identifier
        and tools.get("profile") == "coding"
        and tools.get("allow") == _FILE_TOOLS
        and tools.get("fs") == {"workspaceOnly": True}
    )


def _safe_repair_agent(row: dict[str, Any]) -> bool:
    tools = row.get("tools") if isinstance(row.get("tools"), dict) else {}
    return (
        not WORKSPACES.is_symlink()
        and not WORKSPACES.parent.is_symlink()
        and _workspace(row) == (WORKSPACES / "centinela").resolve()
        and tools.get("profile") == "coding"
        and tools.get("allow") == _FILE_TOOLS
        and tools.get("fs") == {"workspaceOnly": True}
    )


def agents() -> list[dict[str, str]]:
    _, _, config = _config()
    root = config.get("agents") if isinstance(config.get("agents"), dict) else {}
    entries = root.get("entries") if isinstance(root.get("entries"), dict) else {}
    result = []
    for identifier, row in entries.items():
        if not isinstance(identifier, str) or not _AGENT_ID.fullmatch(identifier) or not isinstance(row, dict):
            continue
        if identifier == "centinela-repair" or not _safe_dashboard_agent(identifier, row):
            continue
        name = str(row.get("name") or identifier)[:48]
        role = "Supervisor de servicios" if identifier == "centinela" else "Agente de código" if identifier == "main" else "Agente OpenClaw"
        result.append({"id": identifier, "name": name, "role": role, "model_name": "ChatGPT · OpenClaw"})
    return sorted(result, key=lambda row: (row["id"] != "main", row["id"]))


def chat(agent_id: str, conversation_id: str, system_prompt: str, message: str, *, new_session: bool, timeout: float = 240) -> str:
    if not _AGENT_ID.fullmatch(agent_id) or not _CONVERSATION_ID.fullmatch(conversation_id):
        raise OpenClawError("Agente o conversación no válidos")
    _, _, config = _config()
    entries = config.get("agents", {}).get("entries", {})
    row = entries.get(agent_id) if isinstance(entries, dict) else None
    safe = isinstance(row, dict) and (
        _safe_repair_agent(row) if agent_id == "centinela-repair" else _safe_dashboard_agent(agent_id, row)
    )
    if not safe:
        raise OpenClawError("El agente no existe en OpenClaw")
    messages = []
    if new_session and system_prompt:
        messages.append({"role": "system", "content": system_prompt[:12000]})
    messages.append({"role": "user", "content": message[:40000]})
    body = {
        "model": f"openclaw/{agent_id}",
        "user": f"tone-dashboard:{agent_id}:{conversation_id}",
        "messages": messages,
    }
    data = _request("POST", "/v1/chat/completions", body, timeout=timeout)
    choices = data.get("choices") if isinstance(data, dict) else None
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise OpenClawError("OpenClaw devolvió una respuesta vacía")
    message_data = choices[0].get("message")
    content = message_data.get("content") if isinstance(message_data, dict) else None
    if isinstance(content, str):
        result = content.strip()
    elif isinstance(content, list):
        result = "\n".join(str(item.get("text", "")) for item in content if isinstance(item, dict) and item.get("type") == "text").strip()
    else:
        result = ""
    if not result:
        raise OpenClawError("OpenClaw terminó sin texto de respuesta")
    return result[:20000]


def add_agent(name: str) -> dict[str, str]:
    name = name.strip()
    if not 1 <= len(name) <= 48:
        raise OpenClawError("El nombre del agente debe tener entre 1 y 48 caracteres")
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:32] or "agente"
    _, _, config = _config()
    entries = config.get("agents", {}).get("entries", {})
    existing = set(entries) if isinstance(entries, dict) else set()
    identifier = slug
    suffix = 2
    while identifier in existing:
        identifier = f"{slug[:35]}-{suffix}"
        suffix += 1
    workspace = WORKSPACES / identifier
    WORKSPACES.mkdir(parents=True, exist_ok=True, mode=0o700)
    WORKSPACES.chmod(0o700)
    workspace.mkdir(parents=True, exist_ok=True, mode=0o700)
    workspace.chmod(0o700)
    patch = {
        "agents": {
            "entries": {
                identifier: {
                    "name": name,
                    "description": "Agente de ToneDashboard con acceso de archivos limitado a su workspace privado.",
                    "model": "openai/gpt-6-astra",
                    "models": {"openai/gpt-6-astra": {"agentRuntime": {"id": "openclaw"}}},
                    "workspace": str(workspace),
                    "cwd": str(workspace),
                    "tools": {
                        "profile": "coding",
                    "allow": _FILE_TOOLS,
                        "deny": ["exec", "process", "group:web", "group:sessions", "group:github", "group:memory", "group:ui", "group:messaging", "group:nodes", "group:automation", "group:agents", "group:media", "group:plugins", "gateway"],
                        "fs": {"workspaceOnly": True},
                    },
                }
            }
        }
    }
    try:
        completed = subprocess.run(
            [str(OPENCLAW_BIN), "config", "patch", "--stdin"],
            input=json.dumps(patch, ensure_ascii=False), capture_output=True, text=True, timeout=30, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise OpenClawError("No se pudo registrar el agente en OpenClaw") from exc
    if completed.returncode:
        raise OpenClawError("OpenClaw rechazó la configuración del nuevo agente")
    return {"id": identifier, "name": name, "role": "Agente OpenClaw", "model_name": "ChatGPT · OpenClaw"}


def model_name(agent_id: str) -> str:
    if agent_id not in {row["id"] for row in agents()}:
        return "OpenClaw no disponible"
    return "ChatGPT · OpenClaw"
