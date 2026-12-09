"""API HTTP locale et service des fichiers de l'interface.

Le même code de routage sert au serveur de développement (accès direct au
CM4) et au tunnel UART de l'ESP32 n°1 (`tunnel.py`) : le navigateur voit la
même API dans les deux cas, conformément à `docs/api.md`.
"""

from __future__ import annotations

import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from .service import ServiceError, TelescopeService

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".json": "application/json; charset=utf-8",
}

WEB_ROOT = Path(__file__).resolve().parents[2] / "web"


def _json_bytes(payload: dict) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def handle_api(
    service: TelescopeService, method: str, path: str, body: dict | None
) -> tuple[int, dict]:
    """Route l'API ; retourne (statut HTTP, objet JSON).

    Ne lève jamais : toute exception devient une réponse d'erreur structurée.
    """
    parsed = urlparse(path)
    route = parsed.path.rstrip("/") or "/"
    query = {key: values[0] for key, values in parse_qs(parsed.query).items()}
    body = body or {}

    try:
        if route == "/api/state" and method == "GET":
            return 200, service.state()

        if route == "/api/health" and method == "GET":
            status = service.motor.status
            return 200, {
                "ok": service.motor.linked or status is not None,
                "mode": "sim" if service.sim else "hardware",
                "uptime_s": round(time.monotonic() - service._started_at, 1),
            }

        if route == "/api/catalog/categories" and method == "GET":
            return 200, {"categories": service.catalog.categories}

        if route == "/api/catalog" and method == "GET":
            entries = service.catalog.search(
                query.get("q", ""),
                query.get("category") or None,
                int(query.get("limit", 50) or 50),
            )
            return 200, {
                "count": len(entries),
                "objects": [entry.to_dict() for entry in entries],
            }

        if route.startswith("/api/objects/") and method == "GET":
            object_id = unquote(route.rsplit("/", 1)[-1])
            entry = service.catalog.get(object_id)
            if entry is None:
                raise ServiceError("NOT_FOUND", f"Objet inconnu : {object_id}", 404)
            service.select_target(entry.id)
            payload = service._target_payload(entry)
            return 200, {"object": payload}

        if route == "/api/target" and method == "POST":
            object_id = body.get("id")
            if not object_id:
                raise ServiceError("BAD_REQUEST", "Identifiant d'objet manquant.")
            return 200, {"ok": True, "target": service.select_target(object_id)}

        if route == "/api/goto" and method == "POST":
            object_id = body.get("id")
            if not object_id:
                raise ServiceError("BAD_REQUEST", "Identifiant d'objet manquant.")
            return 202, service.goto(object_id)

        if route == "/api/abort" and method == "POST":
            service.abort()
            return 200, {"ok": True}

        if route == "/api/homing" and method == "POST":
            service.home()
            return 202, {"ok": True, "accepted": True, "state": service.state_name}

        if route == "/api/site" and method == "POST":
            return 200, {"ok": True, "system": service.set_site(body)}

        if route == "/api/align" and method == "POST":
            return 200, service.align_action(
                body.get("action", ""),
                int(body.get("stars", 2) or 2),
                body.get("id"),
            )

        if route == "/api/session" and method == "POST":
            return 200, service.session_action(
                body.get("action", ""),
                body.get("id"),
                body.get("exposure_s"),
                body.get("zone"),
            )

        if route == "/api/images" and method == "GET":
            return 200, {"frames": service.list_frames(int(query.get("limit", 20) or 20))}

        if route == "/api/safety/estop" and method == "POST":
            service.estop(body.get("action", "engage"))
            return 200, {"ok": True}

    except ServiceError as exc:
        return exc.status, {
            "ok": False,
            "error": {"code": exc.code, "message": exc.message},
        }
    except Exception as exc:  # noqa: BLE001 - l'API ne doit jamais tomber
        return 500, {
            "ok": False,
            "error": {"code": "INTERNAL", "message": str(exc)},
        }

    return 404, {
        "ok": False,
        "error": {"code": "NOT_FOUND", "message": f"Route inconnue : {method} {route}"},
    }


class TelescopeRequestHandler(BaseHTTPRequestHandler):
    server_version = "TelescopeCM4/1.0"
    protocol_version = "HTTP/1.1"
    # En-têtes et corps partent en deux écritures : sur une connexion
    # persistante, Nagle + accusé différé ajoutaient jusqu'à 40 ms par requête
    # dans le navigateur (50 ms mesurés contre 8 ms côté serveur).
    disable_nagle_algorithm = True

    # -- helpers -------------------------------------------------------
    def _send(self, status: int, payload: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)

    def _send_json(self, status: int, payload: dict) -> None:
        self._send(status, _json_bytes(payload), "application/json; charset=utf-8")

    def _read_body(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            return {}
        raw = self.rfile.read(min(length, 1 << 20))
        try:
            data = json.loads(raw.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    @property
    def service(self) -> TelescopeService:
        return self.server.service  # type: ignore[attr-defined]

    # -- verbes --------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802 - API BaseHTTPRequestHandler
        route = urlparse(self.path).path
        if route.startswith("/api/"):
            status, payload = handle_api(self.service, "GET", self.path, None)
            self._send_json(status, payload)
            return
        self._serve_static(route)

    def do_POST(self) -> None:  # noqa: N802
        body = self._read_body()
        status, payload = handle_api(self.service, "POST", self.path, body)
        self._send_json(status, payload)

    def do_HEAD(self) -> None:  # noqa: N802
        self.do_GET()

    # -- fichiers ------------------------------------------------------
    def _serve_static(self, route: str) -> None:
        if route in ("", "/"):
            route = "/index.html"
        candidate = (WEB_ROOT / route.lstrip("/")).resolve()
        try:
            candidate.relative_to(WEB_ROOT.resolve())
        except ValueError:
            self._send(403, b"Interdit", "text/plain; charset=utf-8")
            return
        if not candidate.is_file():
            self._send(404, b"Page inconnue", "text/plain; charset=utf-8")
            return
        content_type = CONTENT_TYPES.get(candidate.suffix, "application/octet-stream")
        payload = candidate.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        if candidate.suffix in (".js", ".css"):
            self.send_header("Cache-Control", "no-cache")
        else:
            self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)

    def log_message(self, fmt: str, *args) -> None:  # silence par défaut
        if getattr(self.server, "verbose", False):  # type: ignore[attr-defined]
            super().log_message(fmt, *args)


class TelescopeHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, service: TelescopeService, verbose: bool = False):
        self.service = service
        self.verbose = verbose
        super().__init__(address, TelescopeRequestHandler)


def serve(service: TelescopeService, host: str = "127.0.0.1", port: int = 8080,
          verbose: bool = False) -> TelescopeHTTPServer:
    server = TelescopeHTTPServer((host, port), service, verbose=verbose)
    return server
