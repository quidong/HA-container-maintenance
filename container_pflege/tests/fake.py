"""Nachgebautes Portainer mit mehreren Docker-Hosts."""
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

NEW = "sha256:" + "b" * 64
OLD = "sha256:" + "a" * 64


class FakePortainer:
    def __init__(self):
        self.hosts, self.remote, self.calls = {}, {}, []
        self.mode = {}           # Containername -> Verhalten des Helfers
        self.down_until = {}     # Host oder "portainer" -> Zeitpunkt
        self.backup = b"sicherung"
        self.updated = []
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def handle_any(self):
                size = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(size)) if size else None
                code, out = fake.answer(self.command, self.path, body, self.headers)
                data = out if isinstance(out, bytes) else json.dumps(out).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            do_GET = do_POST = do_DELETE = handle_any

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def host(self, eid, name, **kw):
        self.hosts[eid] = {"name": name, "containers": {}, "images": set(), "online": True, **kw}

    def add(self, eid, name, image, digest=OLD, running=True, labels=None, source="", health=None):
        state = {"Running": running, "Status": "running" if running else "exited"}
        if health:
            state["Health"] = {"Status": health}
        self.hosts[eid]["containers"][name] = {
            "Id": f"{name}-1", "Name": "/" + name, "Image": digest, "RestartCount": 0,
            "Config": {"Image": image, "Labels": labels or {}}, "State": state, "source": source}

    def answer(self, method, path, body, headers):
        self.calls.append((method, path))
        if headers.get("X-API-Key") != "geheim":
            return 401, {"message": "Invalid API key"}
        if time.time() < self.down_until.get("portainer", 0):
            return 502, b"<html>Bad Gateway</html>"
        url = urlparse(path)
        if url.path == "/api/endpoints":
            return 200, [{"Id": i, "Name": h["name"], "Type": h.get("type", 2)} for i, h in self.hosts.items()]
        if url.path == "/api/backup":
            return 200, self.backup
        match = re.fullmatch(r"/api/endpoints/(\d+)/docker(/.*)", url.path)
        eid = int(match.group(1))
        host = self.hosts[eid]
        if not host["online"] or time.time() < self.down_until.get(eid, 0):
            return 502, {"message": "Unable to connect to the agent"}
        return self.docker(eid, host, method, unquote(match.group(2)), parse_qs(url.query), body)

    def docker(self, eid, host, method, path, query, body):
        cs = host["containers"]
        if path == "/containers/json":
            return 200, [{"Id": c["Id"]} for c in cs.values()]
        if path == "/containers/create":
            cs[query["name"][0]] = {"Id": "h1", "Name": "/" + query["name"][0], "Image": NEW, "Cmd": body["Cmd"],
                                    "Config": {"Image": body["Image"], "Labels": {}}, "Host": body["HostConfig"],
                                    "State": {"Running": False, "Status": "created"}}
            return 201, {"Id": "h1"}
        if path == "/images/create":
            host["images"].add(f"{query['fromImage'][0]}:{query['tag'][0]}")
            return 200, b'{"status":"ok"}\n'
        m = re.fullmatch(r"/images/(.+)/json", path)
        if m:
            ref = m.group(1)
            if ref.startswith("sha256:"):
                src = next((c.get("source") for c in cs.values() if c["Image"] == ref and c.get("source")), "")
                return 200, {"Created": "2026-01-02T00:00:00Z", "RepoDigests": [f"x@{ref}"],
                             "Config": {"Labels": {"org.opencontainers.image.source": src}}}
            return (200, {}) if ref in host["images"] else (404, {"message": "No such image"})
        m = re.fullmatch(r"/distribution/(.+)/json", path)
        if m:
            digest = self.remote.get(m.group(1))
            if isinstance(digest, tuple):
                return digest
            return (200, {"Descriptor": {"digest": digest}}) if digest else (403, {"message": "denied"})
        m = re.fullmatch(r"/containers/([^/]+)(/json|/start|/logs)?", path)
        key = next((n for n, c in cs.items() if m.group(1) in (n, c["Id"])), None)
        if key is None:
            return 404, {"message": f"No such container: {m.group(1)}"}
        if method == "DELETE":
            del cs[key]
            return 204, b""
        if m.group(2) == "/json":
            return 200, cs[key]
        if m.group(2) == "/logs":
            text = cs[key].get("log", "level=info msg=ok\n").encode()
            return 200, b"\x01\0\0\0" + len(text).to_bytes(4, "big") + text
        self.run_helper(eid, cs, cs[key])
        return 204, b""

    def run_helper(self, eid, cs, helper):
        name = helper["Cmd"][-1]
        helper["State"] = {"Running": False, "Status": "exited"}
        mode, target = self.mode.get(name, "ok"), cs[name]
        if mode == "hält":
            helper["log"] = 'level=error msg="pull failed"\n'
            return
        if mode == "aktuell":
            return
        target.update(Id=f"{name}-2", Image=NEW)
        self.updated.append(name)
        if mode == "absturz":
            target["State"] = {"Running": True, "Status": "running", "Restarting": True}
            target["RestartCount"] = 3
        if "agent" in name:
            self.down_until[eid] = time.time() + 0.3
        if name == "portainer":
            self.down_until["portainer"] = time.time() + 0.3
