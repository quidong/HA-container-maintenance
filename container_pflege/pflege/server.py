"""Weboberfläche für Home Assistant Ingress."""
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

INGRESS = "172.30.32.2"  # feste Adresse des Supervisors
PAGE = Path(__file__).parent / "web" / "index.html"


def make_server(core, port=8099, allowed=None):
    allowed = allowed or {INGRESS, *filter(None, [os.environ.get("ERLAUBTE_IP")])}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, code, body, ctype="application/json"):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _allowed(self):
            if self.client_address[0] in allowed:
                return True
            self._send(403, {"error": "nur über Home Assistant erreichbar"})
            return False

        def do_GET(self):
            path = self.path.split("?")[0]
            if path == "/health":
                return self._send(200, {"ok": True})
            if not self._allowed():
                return None
            if path == "/":
                return self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
            if path == "/api/state":
                return self._send(200, core.snapshot())
            return self._send(404, {"error": "unbekannt"})

        def do_POST(self):
            if not self._allowed():
                return None
            # Eigener Header: fremde Seiten können so keine Aktion auslösen
            if self.headers.get("X-Container-Pflege") != "1":
                return self._send(403, {"error": "Anfrage abgelehnt"})
            try:
                size = min(int(self.headers.get("Content-Length") or 0), 100_000)
                body = json.loads(self.rfile.read(size) or b"{}")
                if self.path == "/api/scan":
                    ok = core.start("Prüfe auf Updates", core.scan)
                elif self.path == "/api/maintenance":
                    ok = core.start("Pflege-Check läuft", core.check_maintenance)
                elif self.path == "/api/update":
                    todo = core.select(body["targets"])
                    if not todo:
                        return self._send(400, {"error": "kein Update ausgewählt"})
                    ok = core.start("Update beginnt", core.update, todo)
                else:
                    return self._send(404, {"error": "unbekannt"})
            except (ValueError, KeyError, TypeError):
                return self._send(400, {"error": "ungültige Anfrage"})
            if not ok:
                return self._send(409, {"error": "Es läuft schon eine Aufgabe, oder die App ist nicht eingerichtet"})
            return self._send(202, {"ok": True})

    return ThreadingHTTPServer(("", port), Handler)
