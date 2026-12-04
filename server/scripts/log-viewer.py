#!/usr/bin/env python3
import argparse
import base64
import hashlib
import hmac
import json
import os
import re
import shutil
import sqlite3
import ssl
import subprocess
import sys
import threading
import time
from collections import deque
from html import unescape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from dotenv import load_dotenv

APP_DIR = Path(__file__).resolve().parent.parent
VERSION = (APP_DIR.parent / "VERSION").read_text(encoding="utf-8").strip()
sys.path.insert(0, str(APP_DIR))
sys.path.insert(0, str(APP_DIR.parent / 'workers' / 'price_tracker'))
from state_db import (
    DB_PATH,
    download_page, history_page,
    dashboard_statistics,
    dashboard_summary,
    add_history,
    init_db,
    queue_download_request,
    recent_downloads,
    recent_history,
)
from runtime_support import snapshots, BoundedHTTPServer
from system_metrics import mac_system_snapshot
from torrent_utils import save_torrent_bytes
from download_security import validate_url, UnsafeDownload
from request_security import allowed_mutation
from web_assets import dashboard_html

load_dotenv(APP_DIR / ".env")

GAME_DOWNLOAD_DIR = Path(os.getenv("GAME_DOWNLOAD_DIR") or "/Volumes/Datos/Descargas").expanduser()
TORRENT_DROP_DIR = Path(os.getenv("TORRENT_DROP_DIR") or str(Path.home() / "Downloads")).expanduser()
TORRENT_UPLOAD_MAX_BYTES = int(os.getenv("TORRENT_UPLOAD_MAX_BYTES", str(10 * 1024 * 1024)))
DASHBOARD_BIND = (os.getenv("DASHBOARD_BIND") or "127.0.0.1").strip()
DASHBOARD_USER = (os.getenv("DASHBOARD_USER") or "").strip()
DASHBOARD_PASSWORD = (os.getenv("DASHBOARD_PASSWORD") or "").strip()
PRICE_BOT_DIR = Path(os.getenv("PRICE_BOT_DIR") or str(APP_DIR.parent / "workers" / "price_tracker")).expanduser()
PRICE_BOT_DB = PRICE_BOT_DIR / "data" / "prices.sqlite3"
PRICE_BOT_CONFIG = PRICE_BOT_DIR / "config.json"
TELEGRAM_CHAT_ID = (os.getenv("TELEGRAM_CHAT_ID") or "").strip()
HTML = dashboard_html()
_DOWNLOAD_SPEED_SAMPLES = {}
_DOWNLOAD_SPEED_LOCK = threading.Lock()
SERVICES = {
    "organizer": "com.tone.emby-organizer",
    "telegram": "com.tone.telegram-download-bot",
    "viewer": "com.tone.emby-log-viewer",
    "alerts": "com.tone.emby-log-alerts",
}

def service_state(label: str) -> dict:
    if sys.platform != "darwin":
        return {"running": False, "state": "no disponible"}
    try:
        proc = subprocess.run(
            ["launchctl", "print", f"gui/{os.getuid()}/{label}"],
            capture_output=True, text=True, timeout=3,
        )
        if proc.returncode != 0:
            return {"running": False, "state": "no cargado"}
        output = proc.stdout
        running = any(line.strip() in {"state = running", "job state = running"} for line in output.splitlines())
        if running:
            return {"running": True, "state": "running"}
        state = "cargado"
        for line in output.splitlines():
            stripped = line.strip()
            if stripped.startswith("state = ") or stripped.startswith("job state = "):
                state = stripped.split("=", 1)[1].strip()
                break
        return {"running": False, "state": state}
    except Exception as exc:
        return {"running": False, "state": f"error: {exc}"}


def download_progress(rows: list[dict]) -> list[dict]:
    result = []
    now = time.monotonic()
    active_ids = set()
    for row in rows:
        item = dict(row)
        total = item.get("size_bytes")
        target = Path(item.get("target") or "")
        try:
            downloaded = target.stat().st_size if target.is_file() else 0
        except OSError:
            downloaded = 0

        status = str(item.get("status") or "").lower()
        if status == "completed" and total:
            downloaded = max(downloaded, int(total))

        speed_bps = None
        job_id = item.get("id")
        if status == "active" and job_id is not None:
            active_ids.add(job_id)
            with _DOWNLOAD_SPEED_LOCK:
                previous = _DOWNLOAD_SPEED_SAMPLES.get(job_id)
                if previous is not None:
                    previous_bytes, previous_at = previous
                    elapsed = now - previous_at
                    delta = downloaded - previous_bytes
                    if elapsed >= 0.5 and delta >= 0:
                        speed_bps = delta / elapsed
                _DOWNLOAD_SPEED_SAMPLES[job_id] = (downloaded, now)
        elif job_id is not None:
            with _DOWNLOAD_SPEED_LOCK:
                _DOWNLOAD_SPEED_SAMPLES.pop(job_id, None)

        item["downloaded_bytes"] = downloaded
        item["speed_bps"] = round(speed_bps, 1) if speed_bps is not None else None
        item["progress_percent"] = round(min(100.0, downloaded * 100.0 / int(total)), 1) if total and int(total) > 0 else None
        item["eta_seconds"] = (
            round(max(0, int(total) - downloaded) / speed_bps)
            if total and speed_bps is not None and speed_bps > 1 and downloaded < int(total)
            else None
        )
        result.append(item)

    with _DOWNLOAD_SPEED_LOCK:
        for job_id in list(_DOWNLOAD_SPEED_SAMPLES):
            if job_id not in active_ids:
                _DOWNLOAD_SPEED_SAMPLES.pop(job_id, None)
    return result




def _plain_telegram_html(value: str) -> str:
    return unescape(re.sub(r"<[^>]+>", "", value or "")).strip()

def _epoch_iso(value) -> str | None:
    try:
        stamp = float(value)
    except (TypeError, ValueError):
        return None
    if stamp <= 0:
        return None
    from datetime import datetime, timezone
    return datetime.fromtimestamp(stamp, timezone.utc).isoformat(timespec="seconds")

def _tracked_products_module():
    from ps5bot import products
    return products


def tracked_products():
    return _tracked_products_module().list_tracking(PRICE_BOT_DB)


def inactive_tracking():
    try:
        return _tracked_products_module().list_tracking(PRICE_BOT_DB, enabled=False)
    except (OSError, ImportError):
        return []


def _price_bot_policy() -> tuple[set[str] | None, float | None]:
    try:
        cfg = json.loads(PRICE_BOT_CONFIG.read_text(encoding="utf-8"))
        enabled = {
            str(source.get("name"))
            for source in _tracked_products_module().configured_sources(PRICE_BOT_DB, cfg.get("sources", []))
        }
        module = _tracked_products_module()
        enabled.update(s["name"] for s in module.product_sources(module.list_products(PRICE_BOT_DB), cfg.get("sources", []), cfg.get("product_urls", {})))
        stale = float(cfg.get("stale_after_seconds", 0) or 0)
        return enabled, stale if stale > 0 else None
    except Exception:
        return None, None


def price_bot_snapshot() -> dict:
    if not PRICE_BOT_DB.is_file():
        return {"available": False, "error": f"No se encuentra la base de datos: {PRICE_BOT_DB}", "active_offers": [], "history": [], "events": []}
    conn = None
    try:
        conn = sqlite3.connect(PRICE_BOT_DB, timeout=2)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        rows = conn.execute("SELECT o.source,o.payload,o.seen FROM offers o JOIN sources s ON s.name=o.source WHERE o.active=1 AND s.ok=1 ORDER BY o.price ASC").fetchall()
        enabled_sources, stale_after = _price_bot_policy()
        cutoff = time.time() - stale_after if stale_after else None
        active = []
        for row in rows:
            if enabled_sources is not None and row["source"] not in enabled_sources:
                continue
            if cutoff is not None and float(row["seen"] or 0) < cutoff:
                continue
            try:
                payload = json.loads(row["payload"])
            except (TypeError, json.JSONDecodeError):
                continue
            model = str(payload.get("model") or "")
            payload["family"] = "ean" if model.startswith("ean:") else ("switch2" if model.startswith("switch2") else "ps5")
            if model.startswith("ean:"):
                payload["ean"] = model[4:]
            payload["seen_iso"] = _epoch_iso(row["seen"])
            active.append(payload)
        active.sort(key=lambda o: (o.get('price') if isinstance(o.get('price'), int) else float('inf'), str(o.get('source', '')), str(o.get('url', ''))))
        products = tracked_products()
        for product in products:
            match = next((o for o in active if product.get('family', 'ean') == 'ean' and o.get('ean') == product['ean']), None)
            if match:
                product['name'] = match.get('title') or product['name']
        history = [{"body": _plain_telegram_html(r["body"]), "created_iso": _epoch_iso(r["created"])} for r in conn.execute("SELECT body,created FROM published_notifications ORDER BY created DESC LIMIT 120")]
        events = [{"name": r["name"], "level": r["level"], "detail": r["detail"], "created_iso": _epoch_iso(r["created"])} for r in conn.execute("SELECT name,level,detail,created FROM source_events ORDER BY id DESC LIMIT 100")]
        return {"available": True, "products": products, "inactive_products": inactive_tracking(), "active_offers": active, "history": history, "events": events}
    except sqlite3.Error as exc:
        return {"available": False, "error": f"No se pudo leer SQLite del bot de precios: {exc}", "active_offers": [], "history": [], "events": []}
    finally:
        if conn is not None:
            conn.close()

def disk_info(path: Path) -> dict:
    probe = path if path.exists() else path.parent
    try:
        usage = shutil.disk_usage(probe)
        return {"path": str(path), "exists": path.exists(), "total": usage.total, "used": usage.used, "free": usage.free}
    except OSError:
        return {"path": str(path), "exists": False, "total": 0, "used": 0, "free": 0}


PWA_MANIFEST = json.dumps({
    "name": "Tone Dashboard",
    "short_name": "Tone Dashboard",
    "start_url": "/",
    "scope": "/",
    "display": "standalone",
    "background_color": "#f5f2e9",
    "theme_color": "#f5f2e9",
    "description": "Panel privado ToneDashboard",
    "icons": [
        {"src": "/app-icon.png", "sizes": "180x180", "type": "image/png"},
        {"src": "/app-icon.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"}
    ]
}, ensure_ascii=False)

class Handler(BaseHTTPRequestHandler):
    _session_cookie_name = "tone_dashboard_session"

    @staticmethod
    def _session_token() -> str:
        message = ("ToneDashboard session v1:" + DASHBOARD_USER).encode()
        return hmac.new(DASHBOARD_PASSWORD.encode(), message, hashlib.sha256).hexdigest()

    def _authorized(self) -> bool:
        if not DASHBOARD_USER and not DASHBOARD_PASSWORD:
            return True
        cookies = {}
        for part in self.headers.get("Cookie", "").split(";"):
            name, separator, value = part.strip().partition("=")
            if separator:
                cookies[name] = value
        session = cookies.get(self._session_cookie_name, "")
        if session and hmac.compare_digest(session, self._session_token()):
            return True
        raw = self.headers.get("Authorization", "")
        if not raw.startswith("Basic "):
            return False
        try:
            decoded = base64.b64decode(raw[6:], validate=True).decode("utf-8")
            user, password = decoded.split(":", 1)
        except Exception:
            return False
        authorized = hmac.compare_digest(user.encode(), DASHBOARD_USER.encode()) and hmac.compare_digest(password.encode(), DASHBOARD_PASSWORD.encode())
        if authorized:
            self._set_session_cookie = True
        return authorized

    def _require_auth(self) -> bool:
        if self._authorized():
            return True
        body = b"Authentication required"
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="ToneDashboard", charset="UTF-8"')
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        return False

    def send_bytes(self, body: bytes, content_type: str, status: int = 200, disposition=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        if getattr(self, "_set_session_cookie", False):
            self.send_header("Set-Cookie", f"{self._session_cookie_name}={self._session_token()}; Path=/; Secure; HttpOnly; SameSite=Strict")
        if disposition:self.send_header('Content-Disposition',disposition)
        if content_type.startswith('text/html'):
            from proxmenux import frame_origin
            self.send_header('Content-Security-Policy',f"frame-src 'self' {frame_origin()}; object-src 'none'; base-uri 'self'; frame-ancestors 'self'")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if urlparse(self.path).path.startswith('/calendar/anime/'):
            import anime_calendar
            token=urlparse(self.path).path.removeprefix('/calendar/anime/').removesuffix('.ics')
            if not anime_calendar.authorized(token):
                self.send_bytes(b'Not found','text/plain',404)
            else:
                self.send_bytes(anime_calendar.calendar(),'text/calendar; charset=utf-8')
            return
        if not self._require_auth():
            return
        parsed = urlparse(self.path)
        if parsed.path == '/api/agents':
            import agent_processes, agents, bot_observer, opencode_bridge
            try:
                models = opencode_bridge.models()
                opencode_ok = opencode_bridge.health()
            except opencode_bridge.OpenCodeError:
                models, opencode_ok = [], False
            agent_rows = agents.list_agents(models)
            if not opencode_ok:
                for item in agent_rows:
                    item.update(state='error', state_label='OpenCode no disponible')
            observer_status = bot_observer.snapshot()
            process_rows = agent_processes.snapshot()
            process_rows.insert(0, bot_observer.process_card())
            data = {'agents': agent_rows, 'processes': process_rows, 'observer': observer_status, 'models': models, 'opencode': {'available': opencode_ok}}
            self.send_bytes(json.dumps(data, ensure_ascii=False).encode(), 'application/json; charset=utf-8')
            return
        match = re.fullmatch(r'/api/agents/runs/([a-f0-9]{32})', parsed.path)
        if match:
            import agents
            data = agents.run_status(match.group(1))
            self.send_bytes(json.dumps(data or {'error': 'Solicitud no encontrada'}, ensure_ascii=False).encode(), 'application/json; charset=utf-8', 200 if data else 404)
            return
        match = re.fullmatch(r'/api/agents/processes/([a-z0-9-]{1,48})', parsed.path)
        if match:
            import agent_processes
            try:
                lines = int(parse_qs(parsed.query).get('lines', ['200'])[0])
            except (ValueError, OverflowError):
                lines = 200
            if match.group(1) == 'bot-observer':
                import bot_observer
                data = bot_observer.logs_for(lines)
            else:
                data = agent_processes.logs_for(match.group(1), lines)
            self.send_bytes(json.dumps(data or {'error': 'Proceso no encontrado'}, ensure_ascii=False).encode(), 'application/json; charset=utf-8', 200 if data else 404)
            return
        if parsed.path == '/api/scheduled-tasks':
            from scheduled_tasks import snapshot
            try:
                data = snapshots.get('scheduled_tasks', 20, lambda: snapshot(database=DB_PATH))
                code = 200
            except Exception:
                data, code = {'error': 'No se pudieron consultar las tareas programadas'}, 503
            self.send_bytes(json.dumps(data, ensure_ascii=False).encode(), 'application/json; charset=utf-8', code)
            return
        if parsed.path == '/api/pokemon/round':
            from pokemon_game import new_round
            try:
                data, code = snapshots.get('pokemon_round', 2, new_round), 200
            except Exception:
                data, code = {'error': 'No se pudo preparar la ronda. Inténtalo de nuevo.'}, 503
            self.send_bytes(json.dumps(data, ensure_ascii=False).encode(), 'application/json; charset=utf-8', code)
            return
        if parsed.path in ('/api/organizer/reviews','/api/activity','/api/organizer/rules','/api/diagnostics','/api/deals/preferences'):
            from operations import get
            try:
                data,code=get(parsed.path,parse_qs(parsed.query),snapshots.get('services',10,lambda:{name:service_state(label) for name,label in SERVICES.items()}),PRICE_BOT_DB)
            except (ValueError,OverflowError):data,code={'error':'Parámetros no válidos'},400
            except Exception:data,code={'error':'No se pudo completar la consulta'},503
            self.send_bytes(json.dumps(data,ensure_ascii=False).encode(),'application/json; charset=utf-8',code)
            return
        if parsed.path.startswith('/api/anime-calendar/covers/'):
            import anime_calendar
            name=parsed.path.removeprefix('/api/anime-calendar/covers/')
            if not re.fullmatch(r'[a-z0-9-]{1,50}\.jpg',name):self.send_error(404);return
            path=anime_calendar.ROOT/'covers'/name
            try:self.send_bytes(path.read_bytes(),'image/jpeg')
            except FileNotFoundError:self.send_error(404)
            return
        if parsed.path == '/api/anime-calendar':
            import anime_calendar
            self.send_bytes(json.dumps(anime_calendar.snapshot(),ensure_ascii=False).encode(),'application/json; charset=utf-8')
            return
        if parsed.path == '/api/amule':
            from amule_dashboard import handle
            result,code=handle('GET',parsed.path)
            self.send_bytes(json.dumps(result,ensure_ascii=False).encode(), 'application/json; charset=utf-8',code)
            return
        if parsed.path == '/api/version':
            self.send_bytes(json.dumps({'name': 'Tone Dashboard', 'version': VERSION}).encode(), 'application/json')
            return
        if parsed.path == "/":
            self.send_bytes(HTML.encode("utf-8"), "text/html; charset=utf-8")
            return
        if parsed.path == "/manifest.webmanifest":
            self.send_bytes(PWA_MANIFEST.encode("utf-8"), "application/manifest+json; charset=utf-8")
            return
        if parsed.path == "/app-icon.png":
            icon_path = APP_DIR / "static" / "app-icon.png"
            if icon_path.is_file():
                self.send_bytes(icon_path.read_bytes(), "image/png")
            else:
                self.send_error(404)
            return
        if parsed.path == "/health":
            self.send_bytes(b"ok", "text/plain")
            return
        if parsed.path == "/api/proxmenux/status":
            from proxmenux import snapshot as proxmenux_snapshot
            data = snapshots.get("proxmenux_status", 10, proxmenux_snapshot)
            self.send_bytes(json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if parsed.path == "/api/deals":
            data = price_bot_snapshot()
            self.send_bytes(json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if parsed.path in ('/api/downloads','/api/history'):
            try:
                q=parse_qs(parsed.query)
                page=(download_page if parsed.path=='/api/downloads' else history_page)(int(q.get('limit',['40'])[0]),q.get('before',[None])[0])
                if 'active' in page:page['active']=download_progress(page['active']);page['history']=download_progress(page['history'])
                self.send_bytes(json.dumps(page,ensure_ascii=False).encode(),'application/json; charset=utf-8')
            except (ValueError,OverflowError):self.send_bytes(b'{"error":"Paginacion no valida"}','application/json',400)
            return
        if parsed.path == "/api/dashboard":
            section=parse_qs(parsed.query).get('section',['all'])[0]
            import home_agenda
            page=download_page()
            data = {
                "services": snapshots.get("services", 10, lambda: {name: service_state(label) for name, label in SERVICES.items()}),
                "summary": dashboard_summary(),
                "statistics": snapshots.get("statistics", 60, dashboard_statistics) if section in ("all","estadisticas") else {},
                "downloads": download_progress(page["active"] + page["history"]),
                "history": recent_history(40),
                "disk": disk_info(GAME_DOWNLOAD_DIR),
                "internal_disk": disk_info(Path("/")),
                "system": snapshots.get("system", 10, mac_system_snapshot) if section in ("all","equipos") else {},
                "agenda": snapshots.get("home_agenda", 600, home_agenda.snapshot),
            }
            self.send_bytes(json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        self.send_error(404)

    def do_POST(self):
        if not self._require_auth():
            return
        if not allowed_mutation(self.headers):
            self.send_bytes(b'{"error":"Origen no autorizado"}', 'application/json', 403)
            return
        parsed = urlparse(self.path)
        if parsed.path == '/api/agents':
            import agents
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 4096: raise ValueError('Solicitud no válida')
                data, code = agents.add_agent(json.loads(self.rfile.read(length)))
            except (ValueError, TypeError, UnicodeError) as exc:
                data, code = {'error': str(exc)[:200]}, 400
            except Exception:
                data, code = {'error': 'No se pudo añadir el agente local'}, 503
            self.send_bytes(json.dumps(data, ensure_ascii=False).encode(), 'application/json; charset=utf-8', code)
            return
        match = re.fullmatch(r'/api/agents/([a-z0-9-]{1,40})/chat', parsed.path)
        if match:
            import agents
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 55000: raise ValueError('Solicitud demasiado grande')
                data, code = agents.start_chat(match.group(1), json.loads(self.rfile.read(length)))
            except (ValueError, TypeError, UnicodeError) as exc:
                data, code = {'error': str(exc)[:200]}, 400
            except Exception:
                data, code = {'error': 'No se pudo iniciar el agente local'}, 503
            self.send_bytes(json.dumps(data, ensure_ascii=False).encode(), 'application/json; charset=utf-8', code)
            return
        match = re.fullmatch(r'/api/agents/runs/([a-f0-9]{32})/permission', parsed.path)
        if match:
            import agents
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 2048: raise ValueError('Solicitud no válida')
                data, code = agents.decide_permission(match.group(1), json.loads(self.rfile.read(length)))
            except (ValueError, TypeError, UnicodeError) as exc:
                data, code = {'error': str(exc)[:200]}, 400
            except Exception:
                data, code = {'error': 'No se pudo responder al permiso'}, 503
            self.send_bytes(json.dumps(data, ensure_ascii=False).encode(), 'application/json; charset=utf-8', code)
            return
        if parsed.path == '/api/scheduled-tasks/run':
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 256: raise ValueError('Solicitud no válida')
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict) or set(body) != {'id'} or not isinstance(body['id'], str): raise ValueError('Solicitud no válida')
                from task_runner import start
                data, code = start(body['id'], PRICE_BOT_DB)
                snapshots.values.pop('scheduled_tasks', None)
            except (ValueError, TypeError, UnicodeError) as exc:
                data, code = {'error': str(exc)[:240] if isinstance(exc, ValueError) else 'Solicitud no válida'}, 400
            except Exception:
                data, code = {'error':'No se pudo iniciar la tarea; consulta el estado antes de repetir.'}, 503
            self.send_bytes(json.dumps(data, ensure_ascii=False).encode(), 'application/json; charset=utf-8', code)
            return
        if parsed.path == '/api/anime-calendar/series':
            import anime_calendar
            try:
                length=int(self.headers.get('Content-Length','0'))
                if not 0<length<=2048:raise ValueError('Solicitud no válida')
                body=json.loads(self.rfile.read(length))
                if not isinstance(body,dict):raise ValueError('Solicitud no válida')
                data=anime_calendar.manage_series(body.get('action'),body.get('title'),body.get('id'));code=200
            except (ValueError,TypeError,AttributeError) as exc:data,code={'error':str(exc) if isinstance(exc,ValueError) else 'Solicitud no válida'},400
            self.send_bytes(json.dumps(data).encode(),'application/json',code)
            return
        if parsed.path == '/api/anime-calendar/status':
            import anime_calendar
            try:
                length=int(self.headers.get('Content-Length','0'))
                if not 0<length<=1024:raise ValueError('Solicitud no válida')
                body=json.loads(self.rfile.read(length))
                data=anime_calendar.set_status(body.get('id'),body.get('status'),body.get('confirmed',False));code=200
            except (ValueError,TypeError,AttributeError):data,code={'error':'Estado no válido o final sin confirmar'},400
            self.send_bytes(json.dumps(data).encode(),'application/json',code)
            return
        if parsed.path == '/api/anime-calendar/subscribe':
            import anime_calendar
            self.send_bytes(json.dumps({'path':anime_calendar.subscription(rotate=parse_qs(parsed.query).get('rotate')==['1'])}).encode(),'application/json')
            return
        if parsed.path in ('/api/downloads/control','/api/organizer/review','/api/organizer/rules/remove','/api/deals/preferences'):
            from operations import post
            try:
                length=int(self.headers.get('Content-Length','0'))
                if not 0<length<=4096:raise ValueError('Solicitud demasiado grande')
                body=json.loads(self.rfile.read(length))
                if not isinstance(body,dict):raise ValueError('Solicitud no válida')
                data,code=post(parsed.path,body,PRICE_BOT_DB)
            except (ValueError,TypeError,UnicodeError) as exc:data,code={'error':'Solicitud JSON no válida' if isinstance(exc,(json.JSONDecodeError,TypeError,UnicodeError)) else str(exc)[:240]},400
            except Exception:data,code={'error':'No se pudo completar la operación'},503
            self.send_bytes(json.dumps(data,ensure_ascii=False).encode(),'application/json; charset=utf-8',code)
            return
        if parsed.path in ('/api/amule/search','/api/amule/download','/api/amule/control'):
            try:
                length=int(self.headers.get('Content-Length','0'))
                if not 0 < length <= 2048: raise ValueError()
                body=json.loads(self.rfile.read(length))
                if not isinstance(body,dict): raise ValueError()
            except (ValueError,UnicodeError):
                self.send_bytes(b'{"error":"Solicitud aMule no valida"}', 'application/json',400)
                return
            from amule_dashboard import handle
            result,code=handle('POST',parsed.path,body)
            self.send_bytes(json.dumps(result,ensure_ascii=False).encode(), 'application/json; charset=utf-8',code)
            return
        if parsed.path in ('/api/deals/products', '/api/deals/products/remove', '/api/deals/products/restore'):
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 1024:
                    raise ValueError('Solicitud vacía o demasiado grande')
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict):
                    raise ValueError('Solicitud no válida')
                module = _tracked_products_module()
                if parsed.path.endswith('/remove'):
                    removed = module.remove_tracking(PRICE_BOT_DB, body['id']) if 'id' in body else module.remove_product(PRICE_BOT_DB, body.get('ean'))
                    result = {'ok': True, 'removed': removed}
                elif parsed.path.endswith('/restore'):
                    result = {'ok': True, 'restored': module.restore_tracking(PRICE_BOT_DB, body.get('id'))}
                else:
                    result = {'ok': True, 'product': module.add_product(PRICE_BOT_DB, body.get('ean'))}
                self.send_bytes(json.dumps(result).encode(), 'application/json', 200)
            except (ValueError, UnicodeError) as exc:
                self.send_bytes(json.dumps({'error': str(exc)}).encode(), 'application/json', 400)
            except (OSError, sqlite3.Error):
                self.send_bytes(b'{"error":"No se pudo guardar el producto"}', 'application/json', 503)
            return
        if parsed.path == "/api/torrent":
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = 0
            if length <= 0 or length > TORRENT_UPLOAD_MAX_BYTES:
                self.send_bytes(
                    json.dumps({"error": f"Torrent vacío o demasiado grande; máximo {TORRENT_UPLOAD_MAX_BYTES // (1024*1024)} MB"}, ensure_ascii=False).encode("utf-8"),
                    "application/json; charset=utf-8", 413 if length > TORRENT_UPLOAD_MAX_BYTES else 400,
                )
                return
            filename = unquote(self.headers.get("X-Torrent-Filename", "")).strip()
            if not filename.lower().endswith(".torrent"):
                self.send_bytes(
                    json.dumps({"error": "Selecciona un archivo con extensión .torrent"}, ensure_ascii=False).encode("utf-8"),
                    "application/json; charset=utf-8", 400,
                )
                return
            try:
                data = self.rfile.read(length)
                target = save_torrent_bytes(data, filename, TORRENT_DROP_DIR, prefix="dashboard")
                add_history(
                    "torrent", "success", title=target.name, source_path="dashboard",
                    destination=str(target.parent), details="Torrent añadido desde el Dashboard", size_bytes=len(data),
                )
            except ValueError as exc:
                self.send_bytes(
                    json.dumps({"error": str(exc)}, ensure_ascii=False).encode("utf-8"),
                    "application/json; charset=utf-8", 400,
                )
                return
            except OSError as exc:
                self.send_bytes(
                    json.dumps({"error": f"No se pudo guardar el torrent: {exc}"}, ensure_ascii=False).encode("utf-8"),
                    "application/json; charset=utf-8", 500,
                )
                return
            self.send_bytes(
                json.dumps({"ok": True, "name": target.name}, ensure_ascii=False).encode("utf-8"),
                "application/json; charset=utf-8", 201,
            )
            return

        if parsed.path == "/api/download":
            if not TELEGRAM_CHAT_ID:
                self.send_bytes(
                    json.dumps({"error": "TELEGRAM_CHAT_ID no configurado"}, ensure_ascii=False).encode("utf-8"),
                    "application/json; charset=utf-8", 503,
                )
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = 0
            if length <= 0 or length > 65536:
                self.send_bytes(
                    json.dumps({"error": "Petición inválida"}, ensure_ascii=False).encode("utf-8"),
                    "application/json; charset=utf-8", 400,
                )
                return
            try:
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                url = str(payload.get("url") or "").strip()
            except Exception:
                url = ""
            parsed_url = urlparse(url)
            if len(url) > 8192 or parsed_url.scheme not in ("http", "https") or not parsed_url.netloc:
                self.send_bytes(
                    json.dumps({"error": "URL no válida"}, ensure_ascii=False).encode("utf-8"),
                    "application/json; charset=utf-8", 400,
                )
                return
            try:
                validate_url(url)
            except UnsafeDownload as exc:
                self.send_bytes(json.dumps({'error': str(exc)}).encode(), 'application/json', 400)
                return
            request_id = queue_download_request(chat_id=TELEGRAM_CHAT_ID, url=url)
            self.send_bytes(
                json.dumps({"ok": True, "request_id": request_id}, ensure_ascii=False).encode("utf-8"),
                "application/json; charset=utf-8", 202,
            )
            return

        self.send_error(404)

    def log_message(self, fmt, *args):
        pass


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default=DASHBOARD_BIND)
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    host = str(args.host or "127.0.0.1").strip()
    if host not in ("127.0.0.1", "localhost", "::1") and (not DASHBOARD_USER or not DASHBOARD_PASSWORD):
        raise SystemExit("Para exponer el Dashboard fuera de localhost configura DASHBOARD_USER y DASHBOARD_PASSWORD en .env")
    tls_cert = (os.getenv("DASHBOARD_TLS_CERT") or "").strip()
    tls_key = (os.getenv("DASHBOARD_TLS_KEY") or "").strip()
    if bool(tls_cert) != bool(tls_key):
        raise SystemExit("Configura juntos DASHBOARD_TLS_CERT y DASHBOARD_TLS_KEY")
    init_db()
    TORRENT_DROP_DIR.mkdir(parents=True, exist_ok=True)
    server = BoundedHTTPServer((host, args.port), Handler)
    if tls_cert:
        tls_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls_context.load_cert_chain(tls_cert, tls_key)
        server.socket = tls_context.wrap_socket(server.socket, server_side=True)
    shown_host = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    from operations import maintenance_loop
    maintenance_stop=threading.Event()
    threading.Thread(target=maintenance_loop,args=(PRICE_BOT_DB,maintenance_stop),daemon=True).start()
    scheme = "https" if tls_cert else "http"
    print(f"Dashboard: {scheme}://{shown_host}:{args.port} (bind {host})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        maintenance_stop.set()
        server.server_close()


if __name__ == "__main__":
    main()
