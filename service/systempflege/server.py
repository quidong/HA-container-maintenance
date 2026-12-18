"""HTTP-API für die Home-Assistant-Integration (und Menschen mit curl)."""
import hmac
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def make_server(core, token, port=8100):
    if not token or len(token) < 20:
        raise SystemExit("API_TOKEN fehlt oder ist zu kurz (mindestens 20 Zeichen)")
    expected = f"Bearer {token}".encode()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, code, body):
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _auth(self):
            given = (self.headers.get("Authorization") or "").encode()
            if hmac.compare_digest(given, expected):
                return True
            self._send(401, {"error": "Token fehlt oder falsch"})
            return False

        def do_GET(self):
            if self.path == "/health":
                return self._send(200, {"ok": True})
            if not self._auth():
                return None
            if self.path == "/api/state":
                return self._send(200, core.snapshot())
            if self.path == "/api/ssh-key":
                return self._send(200, {"public_key": core.opt.get("ssh_public_key")})
            return self._send(404, {"error": "unbekannt"})

        def do_POST(self):
            if not self._auth():
                return None
            try:
                size = min(int(self.headers.get("Content-Length") or 0), 100_000)
                body = json.loads(self.rfile.read(size) or b"{}")
                ok = self._action(self.path, body)
            except (ValueError, KeyError, TypeError) as err:
                return self._send(400, {"error": f"ungültige Anfrage: {err}"})
            if ok is None:
                return self._send(404, {"error": "unbekannt"})
            if not ok:
                return self._send(409, {"error": "Es läuft schon eine Aufgabe oder der Dienst ist nicht eingerichtet"})
            return self._send(202, {"ok": True})

        def _action(self, path, body):
            hosts = core.snapshot()["hosts"]

            def host():
                name = body["host"]
                if name not in hosts or ("ep" not in hosts[name] and name not in core.ssh_hosts()):
                    raise KeyError(f"Host {name}")
                return name
            if path == "/api/scan":
                return core.start("Prüfe Container und Systeme", core._cycle)
            if path == "/api/maintenance":
                return core.start("Pflege-Check", core.check_maintenance)
            if path == "/api/prune":
                return core.start("Alle ungenutzten Images entfernen", core.prune, True)
            if path == "/api/containers/update":
                todo = core.select(body["targets"])
                if not todo:
                    raise ValueError("kein Update ausgewählt")
                return core.start("Container-Updates", core.update_containers, todo)
            if path == "/api/containers/restart":
                name = host()
                ep = hosts[name]["ep"]
                cname = str(body["name"])
                if not any(c["name"] == cname for c in hosts[name].get("containers", [])):
                    raise KeyError(f"Container {cname}")
                return core.start(f"Starte {cname} neu", core.p.docker, ep, "POST", f"/containers/{cname}/restart")
            if path == "/api/os/update":
                kind = body.get("kind", "security")
                if kind not in ("security", "all"):
                    raise ValueError("kind")
                return core.start(f"OS-Update {body['host']}", core.os_update, host(), kind)
            if path == "/api/host/restart":
                return core.start(f"Neustart {body['host']}", core.restart_host, host())
            if path == "/api/log/clear":
                core.clear_log()
                return True
            if path == "/api/host/policy":
                core.set_policy(host(), body.get("os_updates"), body.get("restart"))
                return True
            return None

    return ThreadingHTTPServer(("", port), Handler)
