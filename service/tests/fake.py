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
        self.pulls = []
        self.helper_runs = []    # (Host, Container, Start, Ende) je Helferlauf
        self.started = []
        self.host_calls = []     # (Endpoint-Id, Befehl) aller Zugriffe auf das Betriebssystem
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
        self.hosts[eid] = {"name": name, "containers": {}, "images": set(), "online": True,
                           "sys": {"boot": "boot-1", "kernel": "6.1.0-1-arm64", "modules": "6.1.0-1-arm64",
                                   "upd": ["openssl 1", "bash 0"], "apt": None, "polls": 0, "down": 0,
                                   "comes_back": True, "eol_version": "12"}, **kw}

    def host_output(self, host, mode, arg):
        s = host["sys"]
        base = [f"os=Debian GNU/Linux {s['eol_version']}", "os_id=debian", f"os_version={s['eol_version']}",
                f"kernel={s['kernel']}", f"boot_id={s['boot']}", "uptime=1000.5"]
        metrics = ["cpus=4", "load=2.0 1.0 0.5", "mem=8000000 2000000", "disk=/ 1000000 950000",
                   "disk=/mnt/raid 2000000 1000000", "temp=71500", "throttled=0x50005", "raid=md0 [U_]"]
        if mode == "metrics":
            return base + metrics
        if mode == "collect":
            return base + metrics + ["pkg=apt", "lists_time=1700000000", f"modules={s['modules']}"] + \
                [f"upd={u}" for u in s["upd"]]
        if mode == "apply":
            todo = [u for u in s["upd"] if arg == "all" or u.endswith(" 1")]
            if not todo:
                return ["nothing=1"]
            s["apt"] = {"kind": arg, "polls": s.get("apt_polls", 2), "rc": s.get("apt_fails", "0"), "time": time.time()}
            return ["started=1"]
        if mode == "status":
            job = s["apt"]
            if job is None:
                return base
            if job["polls"] > 0:
                job["polls"] -= 1
                return base + ["apt_running=1"]
            if job["rc"] == "0":
                s["upd"] = [u for u in s["upd"] if not (job["kind"] == "all" or u.endswith(" 1"))]
                s["modules"] = s["modules"] + " 6.1.0-2-arm64"
            return base + [f"apt_rc={job['rc']}", f"apt_time={int(job['time']) + 1}", "log=fertig"]
        if mode == "restart":
            s["down"] = 3  # der Host fährt herunter: die nächsten drei Anfragen scheitern
            return base + ["started=1"]
        return ["error=unbekannt"]

    def add(self, eid, name, image, digest=OLD, running=True, labels=None, source="", health=None,
            policy="unless-stopped", exit_code=1, ports=()):
        state = {"Running": running, "Status": "running" if running else "exited"}
        if health:
            state["Health"] = {"Status": health}
        self.hosts[eid]["containers"][name] = {
            "Id": f"{name}-1", "Name": "/" + name, "Image": digest, "RestartCount": 0,
            "Config": {"Image": image, "Labels": labels or {}}, "State": dict(state, ExitCode=exit_code),
            "source": source, "policy": policy, "HostConfig": {"RestartPolicy": {"Name": policy},
                                               "PortBindings": {f"{p}/tcp": [{"HostIp": "", "HostPort": str(p)}] for p in ports}}}

    def is_down(self, host):
        """Host fährt gerade neu: jede Anfrage zählt einen Schritt herunter, danach ist er (meist) zurück."""
        s = host["sys"]
        if s["down"] <= 0:
            return False
        s["down"] -= 1
        if s["down"] == 0 and s["comes_back"]:
            s.update(boot="boot-2", kernel="6.1.0-2-arm64")
            for c in host["containers"].values():
                if c.get("policy") in ("always", "unless-stopped") and not c.get("stays_down"):
                    c["State"] = {"Running": True, "Status": "running"}
                else:
                    # Ohne Neustart-Regel bleibt ein Container nach dem Hochfahren aus
                    c["State"] = {"Running": False, "Status": "exited", "ExitCode": 0}
        elif s["down"] == 0:
            s["down"] = 10**6
        return True

    def answer(self, method, path, body, headers):
        self.calls.append((method, path))
        if headers.get("X-API-Key") != "geheim":
            return 401, {"message": "Invalid API key"}
        if time.time() < self.down_until.get("portainer", 0):
            return 502, b"<html>Bad Gateway</html>"
        url = urlparse(path)
        if url.path == "/api/endpoints":
            return 200, [{"Id": i, "Name": h["name"], "Type": h.get("type", 2)} for i, h in self.hosts.items()]
        if url.path == "/api/stacks":
            return 200, [{"Name": n, "Status": 2} for n in getattr(self, "stacks", [])]
        if url.path == "/api/backup":
            return 200, self.backup
        match = re.fullmatch(r"/api/endpoints/(\d+)/docker(/.*)", url.path)
        eid = int(match.group(1))
        host = self.hosts[eid]
        if self.is_down(host):
            return 502, {"message": "Unable to connect to the agent"}
        if not host["online"] or time.time() < self.down_until.get(eid, 0):
            return 502, {"message": "Unable to connect to the agent"}
        rest = (method, unquote(match.group(2)), parse_qs(url.query), body)
        return self.docker(eid, host, *rest)

    def docker(self, eid, host, method, path, query, body):
        cs = host["containers"]
        if path == "/containers/json":
            return 200, [{"Id": c["Id"], "Names": [c["Name"]], "State": c["State"]["Status"]} for c in cs.values()]
        if path == "/images/json":
            if host.get("images_fail"):
                return 500, {"message": "kaputt"}
            used = [{"Id": c["Image"], "Size": 10 * 1048576, "Created": 1_700_000_000} for c in cs.values()]
            return 200, used + host.get("extra_images", [])
        if path == "/images/prune":
            time.sleep(host.get("prune_delay", 0))  # großer Host: Docker braucht lange
            return 200, {"SpaceReclaimed": 5 * 1048576}
        if path == "/containers/create":
            cs[query["name"][0]] = {"Id": "h1", "Name": "/" + query["name"][0], "Image": NEW, "Cmd": body["Cmd"],
                                    "Config": {"Image": body["Image"], "Labels": {}}, "Host": body["HostConfig"],
                                    "State": {"Running": False, "Status": "created"}}
            return 201, {"Id": "h1"}
        if path == "/images/create":
            ref = f"{query['fromImage'][0]}:{query['tag'][0]}"
            host["images"].add(ref)
            self.pulls.append((eid, ref))
            events = [{"status": f"Pulling from {query['fromImage'][0]}", "id": query['tag'][0]},
                      {"status": "Already exists", "id": "l0"},
                      {"status": "Pulling fs layer", "id": "l1"}, {"status": "Pulling fs layer", "id": "l2"}]
            for cur in (25, 50, 100):
                events.append({"status": "Downloading", "id": "l1", "progressDetail": {"current": cur, "total": 100}})
            events += [{"status": "Download complete", "id": "l1"},
                       {"status": "Downloading", "id": "l2", "progressDetail": {"current": 100, "total": 300}},
                       {"status": "Download complete", "id": "l2"},
                       {"status": "Extracting", "id": "l1", "progressDetail": {"current": 50, "total": 100}},
                       {"status": "Pull complete", "id": "l1"}, {"status": "Pull complete", "id": "l2"},
                       {"status": "Status: Downloaded newer image"}]
            if host.get("pull_error") and "watchtower" not in ref:
                events.append({"error": host["pull_error"]})
            return 200, b"".join(json.dumps(e).encode() + b"\r\n" for e in events)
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
        m = re.fullmatch(r"/containers/([^/]+)(/json|/start|/logs|/restart)?", path)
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
        if m.group(2) == "/restart" or (m.group(2) == "/start" and not cs[key].get("Cmd")):
            if cs[key].get("stays_down"):
                return 500, {"message": "exec failed"}
            cs[key]["State"] = {"Running": True, "Status": "running"}
            self.started.append(key)
            return 204, b""
        self.run_helper(eid, cs, cs[key])
        return 204, b""

    def run_helper(self, eid, cs, helper):
        name = helper["Cmd"][-1]
        t0 = time.monotonic()
        time.sleep(self.hosts[eid].get("helper_delay", 0))
        self.helper_runs.append((eid, name, t0, time.monotonic()))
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


class FakeHostSsh:
    """SSH-Zugang zu den Hosts des FakePortainer: dieselben Hosts, Container und Neustarts."""

    def __init__(self, fake, addresses):
        self.f, self.addresses, self.installs = fake, addresses, []

    def install_script(self, address, timeout=60):
        self.installs.append(address)
        return True

    def run(self, address, mode, arg="", timeout=300):
        from systempflege.hostinfo import HostError, parse
        eid = self.addresses[address]
        host = self.f.hosts[eid]
        self.f.host_calls.append((eid, [mode] + ([arg] if arg else [])))
        if self.f.is_down(host) or not host["online"]:
            raise HostError("SSH: Connection refused")
        return parse("\n".join(self.f.host_output(host, mode, arg)))
