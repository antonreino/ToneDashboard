"""Local-only bridge to the OpenCode HTTP API.

Chat transcripts are submitted to a short-lived OpenCode session which is
deleted when the run finishes. Nothing in this module writes message content
to ToneDashboard storage or logs.
"""
from __future__ import annotations

import base64
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any


CONFIG_PATH = Path.home() / ".config" / "opencode" / "service.json"
PROJECT_ROOT = Path(__file__).resolve().parents[1]
_SAFE_ID = re.compile(r"[A-Za-z0-9._:-]{1,160}\Z")


class OpenCodeError(RuntimeError):
    pass


def _config() -> tuple[str, str]:
    try:
        value = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        base = str(value.get("base_url", "")).rstrip("/")
        parsed = urllib.parse.urlsplit(base)
        if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"} or parsed.port is None:
            raise ValueError("OpenCode debe escuchar solo en loopback")
        username = str(value.get("username") or "opencode")
        password = value.get("password")
        if not isinstance(password, str) or not password:
            raise ValueError("Falta la credencial local de OpenCode")
        return base, "Basic " + base64.b64encode(f"{username}:{password}".encode()).decode()
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
        raise OpenCodeError("OpenCode local no está configurado") from exc


def request(method: str, path: str, body: dict[str, Any] | None = None, timeout: float = 20) -> Any:
    if not path.startswith("/api/") or ".." in path.split("/"):
        raise OpenCodeError("Ruta de OpenCode no válida")
    base, authorization = _config()
    raw = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        base + path,
        data=raw,
        method=method,
        headers={"Authorization": authorization, "Accept": "application/json", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            if response.status == 204:
                return None
            data = response.read(2_000_000)
            if not data:
                return None
            parsed = json.loads(data)
            return parsed.get("data", parsed) if isinstance(parsed, dict) else parsed
    except urllib.error.HTTPError as exc:
        # Do not echo OpenCode's body: it may contain prompt or filesystem text.
        raise OpenCodeError(f"OpenCode respondió con HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        raise OpenCodeError("No se pudo consultar OpenCode local") from exc


def models() -> list[dict[str, str]]:
    rows = request("GET", "/api/model")
    if not isinstance(rows, list):
        return []
    result = []
    for row in rows:
        if not isinstance(row, dict) or row.get("providerID") != "local":
            continue
        model_id = str(row.get("id") or "")
        if not model_id or not _SAFE_ID.fullmatch(model_id):
            continue
        result.append({"provider_id": "local", "id": model_id, "name": str(row.get("name") or model_id)[:100]})
    return result


def session_create(title: str, agent: dict[str, str]) -> str:
    result = request("POST", "/api/session", {
        "title": title[:100],
        "agent": "build",
        "model": {"providerID": agent["provider_id"], "id": agent["model_id"], "variant": "fast"},
        "location": {"directory": str(PROJECT_ROOT)},
    }, timeout=15)
    if not isinstance(result, dict):
        raise OpenCodeError("OpenCode no devolvió una sesión válida")
    session_id = str(result.get("id") or "")
    if not session_id or not _SAFE_ID.fullmatch(session_id):
        raise OpenCodeError("OpenCode no devolvió una sesión válida")
    return session_id


def send_prompt(session_id: str, agent: dict[str, str], prompt: str) -> None:
    if not _SAFE_ID.fullmatch(session_id):
        raise OpenCodeError("Sesión no válida")
    request("POST", f"/api/session/{session_id}/prompt", {"text": prompt}, timeout=30)


def active_sessions() -> set[str]:
    rows = request("GET", "/api/session/active", timeout=10)
    if isinstance(rows, dict):
        nested = rows.get("data")
        if isinstance(nested, (dict, list)):
            rows = nested
        else:
            return {str(session_id) for session_id, value in rows.items() if isinstance(value, dict) and _SAFE_ID.fullmatch(str(session_id))}
    if isinstance(rows, dict):
        return {str(session_id) for session_id, value in rows.items() if isinstance(value, dict) and _SAFE_ID.fullmatch(str(session_id))}
    if not isinstance(rows, list):
        return set()
    return {str(row.get("id")) for row in rows if isinstance(row, dict) and row.get("id")}


def pending_permissions(session_id: str) -> list[dict[str, Any]]:
    if not _SAFE_ID.fullmatch(session_id):
        return []
    rows = request("GET", f"/api/session/{session_id}/permission", timeout=10)
    if not isinstance(rows, list):
        return []
    safe = []
    for row in rows[:8]:
        if not isinstance(row, dict) or not row.get("id"):
            continue
        metadata = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
        safe.append({
            "id": str(row["id"])[:160],
            "title": str(row.get("title") or row.get("permission") or "Acción del agente")[:160],
            "description": str(row.get("description") or "")[:500],
            "command": str(metadata.get("command") or metadata.get("description") or "")[:500],
            "patterns": [str(x)[:200] for x in row.get("patterns", [])[:12]] if isinstance(row.get("patterns"), list) else [],
        })
    return safe


def reply_permission(session_id: str, request_id: str, decision: str) -> None:
    if not _SAFE_ID.fullmatch(session_id) or not _SAFE_ID.fullmatch(request_id):
        raise OpenCodeError("Solicitud de permiso no válida")
    if decision not in {"once", "reject"}:
        raise OpenCodeError("Decisión no válida")
    request("POST", f"/api/session/{session_id}/permission/{request_id}/reply", {"decision": decision}, timeout=10)


def final_text(session_id: str) -> str:
    rows = request("GET", f"/api/session/{session_id}/message?limit=30", timeout=15)
    if isinstance(rows, dict):
        rows = rows.get("data", [])
    if not isinstance(rows, list):
        return ""
    for row in reversed(rows):
        info = row.get("info") if isinstance(row, dict) and isinstance(row.get("info"), dict) else row
        role = info.get("role") if isinstance(info, dict) else None
        if role is None and isinstance(info, dict):
            role = info.get("type")
        if role != "assistant":
            continue
        parts = row.get("parts", row.get("content")) if isinstance(row, dict) else None
        if not isinstance(parts, list):
            continue
        text = "\n".join(str(part.get("text", "")) for part in parts if isinstance(part, dict) and part.get("type") == "text")
        if text.strip():
            return text[:20000]
    return ""


def delete_session(session_id: str) -> None:
    if _SAFE_ID.fullmatch(session_id):
        request("DELETE", f"/api/session/{session_id}", timeout=10)


def health() -> bool:
    try:
        request("GET", "/api/info", timeout=4)
        return True
    except OpenCodeError:
        return False
