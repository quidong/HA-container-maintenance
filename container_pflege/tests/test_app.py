import json
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from threading import Thread
from unittest import mock

from pflege import updater as updater_mod
from pflege.core import Core
from pflege.images import kind, parse
from pflege.maintenance import Checker, LookupFailed, rate
from pflege.portainer import demux
from pflege.scan import HELPER
from pflege.server import make_server

from .fake import NEW, OLD, FakePortainer

NOW = datetime(2026, 12, 17, tzinfo=timezone.utc)


class Images(unittest.TestCase):
    def test_parse(self):
        for text, key, tag in [
            ("nginx:alpine", "docker.io/library/nginx", "alpine"),
            ("docker.io/library/redis:7", "docker.io/library/redis", "7"),
            ("portainer/agent", "docker.io/portainer/agent", "latest"),
            ("docker.n8n.io/n8nio/n8n:latest", "docker.n8n.io/n8nio/n8n", "latest"),
            ("localhost:5000/a/b:1", "localhost:5000/a/b", "1"),
            ("localhost:5000/a", "localhost:5000/a", "latest"),
        ]:
            ref = parse(text)
            self.assertEqual((ref.key, ref.tag, ref.pinned), (key, tag, False), text)
        self.assertTrue(parse("nginx:1@sha256:" + "a" * 64).pinned)
        self.assertIsNone(parse("sha256:" + "a" * 64))

    def test_kind(self):
        for text, want in [("portainer/agent:lts", "agent"), ("portainer/portainer-ce:lts", "portainer"),
                           ("postgres:16", "db"), ("timescale/timescaledb:latest-pg17", "db"),
                           ("phpmyadmin:latest", "app"), ("nginx", "app")]:
            self.assertEqual(kind(parse(text)), want, text)

    def test_demux(self):
        self.assertEqual(demux(b"\x01\0\0\0\0\0\0\x03abc\x02\0\0\0\0\0\0\x01d"), "abcd")
        self.assertEqual(demux(b"ohne Rahmen"), "ohne Rahmen")


class Maintenance(unittest.TestCase):
    def test_rate(self):
        self.assertEqual(rate("x", 12, True, 1, None, 1)[0], "ungepflegt")
        self.assertEqual(rate("x", 12, False, 13, 13, None)[0], "ungepflegt")
        self.assertIn("andere Tags", rate("x", 12, False, 13, 1, 1)[1])
        self.assertEqual(rate("x", 12, False, 1, None, 20)[0], "beobachten")
        self.assertEqual(rate("x", 12, False, 1, None, 1)[0], "ok")
        self.assertEqual(rate("x", 12, False, None, None, None)[0], "unbekannt")

    def test_checker(self):
        seen = []

        def fetcher(url, token=None):
            seen.append(url)
            if "github" in url:
                return {"archived": True, "pushed_at": "2025-12-17T00:00:00Z"}
            return {"last_updated": "2023-11-11T18:52:13.086154Z"}
        got = Checker(12, fetcher=fetcher, now=NOW).check("docker.io/containrrr/watchtower", "latest")
        self.assertEqual((got["level"], got["reason"]), ("ungepflegt", "Projekt ist archiviert"))
        self.assertIn("nickfedor", got["successor"])
        self.assertIn("https://api.github.com/repos/containrrr/watchtower", seen)

    def test_lookup_failure_is_not_unmaintained(self):
        def fetcher(url, token=None):
            raise LookupFailed("HTTP 403")
        got = Checker(12, fetcher=fetcher, now=NOW).check("docker.io/a/b", "latest", "https://github.com/a/b.git")
        self.assertEqual((got["level"], got["complete"], got["project"]), ("unbekannt", False, "a/b"))


class AppTest(unittest.TestCase):
    def setUp(self):
        self.f = f = FakePortainer()
        self.addCleanup(f.close)
        f.host(3, "pi", type=1)
        f.host(5, "eins")
        f.host(6, "zwei")
        f.host(9, "aus", online=False)
        f.add(3, "portainer", "portainer/portainer-ce:lts")
        f.add(3, "db", "postgres:16")
        f.add(3, "web", "nginx:alpine", digest=NEW)
        f.add(3, "eigen", "mein-image:latest")
        f.add(3, "tika", "apache/tika:1", labels={"com.centurylinklabs.watchtower.enable": "false"})
        f.add(3, "alt", "nginx:alpine", running=False)
        f.add(5, "portainer_agent", "portainer/agent:lts")
        f.add(5, "app", "a/app:latest", source="https://github.com/a/app")
        f.add(6, "portainer-agent", "portainer/agent:lts")
        for ref in ("portainer/portainer-ce:lts", "library/postgres:16", "library/nginx:alpine",
                    "apache/tika:1", "portainer/agent:lts", "a/app:latest"):
            f.remote["docker.io/" + ref] = NEW
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.core = self.make()
        self.sent = []
        self.core.ha.notify = lambda title, text: self.sent.append((title, text)) or True
        patch = mock.patch.object(updater_mod.Updater, "__init__", self.fast_init(updater_mod.Updater.__init__))
        patch.start()
        self.addCleanup(patch.stop)

    @staticmethod
    def fast_init(original):
        def init(obj, *args, **kw):
            original(obj, *args, sleep=lambda s: time.sleep(0.02), clock=lambda: time.monotonic() * 60, **kw)
        return init

    def make(self, **opt):
        return Core({"portainer_url": self.f.url, "portainer_token": "geheim", **opt}, self.tmp.name)

    def status(self):
        return {(c["host"], c["name"]): c["status"] for c in self.core._containers()}

    def logs(self):
        return "\n".join(line["text"] for line in self.core.state["log"])

    def run_update(self, *names):
        self.core.scan()
        targets = [(c["ep"], c["name"]) for c in self.core._containers() if c["name"] in names]
        self.core.update(self.core.select(targets))

    def test_scan(self):
        self.core.scan()
        s = self.status()
        self.assertEqual(s[("pi", "portainer")], "update")
        self.assertEqual(s[("pi", "web")], "aktuell")
        self.assertEqual(s[("pi", "eigen")], "eigen")
        self.assertFalse(next(h for h in self.core.state["hosts"] if h["name"] == "aus")["online"])
        asked = [p for _, p in self.f.calls if "/distribution/" in p and "agent" in p]
        self.assertEqual(len(asked), 1, "gleiches Image nur einmal abfragen")

    def test_rate_limit_is_no_update(self):
        self.f.remote["docker.io/a/app:latest"] = (500, {"message": "toomanyrequests: limit"})
        self.core.scan()
        self.assertEqual(self.status()[("eins", "app")], "fehler")

    def test_wrong_token(self):
        self.core.p.token = "falsch"
        self.core.scan()
        self.assertIn("Invalid API key", self.core.state["error"])

    def test_portainer_and_agents(self):
        self.run_update("portainer", "portainer_agent", "portainer-agent")
        self.assertEqual(self.f.updated, ["portainer", "portainer_agent", "portainer-agent"])
        self.assertIn("Verbindung kurz getrennt", self.logs())
        self.assertEqual(self.status()[("eins", "portainer_agent")], "aktuell")
        self.assertEqual(self.sent, [])
        for host in self.f.hosts.values():
            self.assertNotIn(HELPER, host["containers"])
        saved = list(Path(self.tmp.name, "portainer-sicherung").iterdir())
        self.assertEqual([p.read_bytes() for p in saved], [b"sicherung"])
        self.assertEqual(saved[0].stat().st_mode & 0o777, 0o600)

    def test_no_backup_no_update(self):
        self.f.backup = b""
        self.run_update("portainer", "portainer_agent")
        self.assertEqual(self.f.updated, [])
        self.assertIn("Sicherung ist leer", self.sent[0][1])

    def test_crash_stops_the_chain(self):
        self.f.mode["portainer_agent"] = "absturz"
        self.run_update("portainer_agent", "portainer-agent")
        self.assertEqual(self.f.updated, ["portainer_agent"])
        self.assertIn("1 weitere Updates nicht ausgeführt", self.logs())
        self.assertIn("Nicht in Ordnung".lower(), self.sent[0][1].lower())

    def test_failed_app_does_not_stop_others(self):
        self.f.mode["app"] = "hält"
        self.run_update("app", "db")
        self.assertEqual(self.f.updated, ["db"])
        self.assertIn("pull failed", self.sent[0][1])

    def test_already_current(self):
        self.f.mode["app"] = "aktuell"
        self.run_update("app")
        self.assertIn("war schon aktuell", self.logs())
        self.assertEqual(self.sent, [])

    def test_select_protects(self):
        self.core = self.make(exclude=["db"])
        self.core.scan()
        every = [(c["ep"], c["name"]) for c in self.core._containers()] + [(99, "gibtsnicht")]
        self.assertEqual([c["name"] for c in self.core.select(every)],
                         ["portainer", "portainer_agent", "portainer-agent", "app"])

    def test_helper_already_running(self):
        self.f.add(5, HELPER, "x:1")
        self.run_update("app")
        self.assertEqual(self.f.updated, [])
        self.assertIn("läuft bereits ein Update", self.sent[0][1])
        self.assertIn(HELPER, self.f.hosts[5]["containers"], "fremder Lauf bleibt unangetastet")

    def test_maintenance_reports_once(self):
        levels = {"a/app": "ungepflegt"}

        def check(_self, key, tag, source=""):
            level = levels.get(key.partition("/")[2], "ok")
            return {"image": f"{key}:{tag}", "level": level, "reason": "Projekt ist archiviert",
                    "project": None, "successor": "b/app", "complete": True}
        with mock.patch.object(Checker, "check", check):
            self.core.scan()
            self.core.check_maintenance()
            self.core.check_maintenance()
            self.assertEqual(len(self.sent), 1)
            self.assertIn("a/app:latest: Projekt ist archiviert. Alternative: b/app", self.sent[0][1])
            self.assertNotIn("docker.io/library/mein-image:latest", self.core.state["maintenance"])
            self.core._save()
            again = self.make()
            again.ha.notify = lambda *a: self.fail("nach Neustart nicht erneut melden")
            again.check_maintenance()

    def test_one_task_at_a_time(self):
        self.assertTrue(self.core.start("a", time.sleep, 0.3))
        self.assertFalse(self.core.start("b", time.sleep, 0))
        time.sleep(0.5)
        self.assertTrue(self.core.start("c", time.sleep, 0))
        with self.core.work:  # Ende der letzten Aufgabe abwarten
            pass

    def test_web(self):
        server = make_server(self.core, 0, {"127.0.0.1"})
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}"

        def call(path, body=None, header=True):
            req = urllib.request.Request(base + path, None if body is None else json.dumps(body).encode())
            if header:
                req.add_header("X-Container-Pflege", "1")
            try:
                with urllib.request.urlopen(req) as resp:
                    return resp.status, resp.read()
            except urllib.error.HTTPError as err:
                return err.code, err.read()
        self.core.scan()
        code, text = call("/api/state")
        self.assertEqual(code, 200)
        self.assertNotIn(b"geheim", text, "Token darf nie in der Oberfläche landen")
        self.assertEqual(call("/")[0], 200)
        self.assertEqual(call("/api/scan", {}, header=False)[0], 403)
        self.assertEqual(call("/api/update", {"targets": []})[0], 400)
        self.assertEqual(call("/api/update", {"x": 1})[0], 400)
        self.assertEqual(call("/api/update", {"targets": [[5, "app"]]})[0], 202)
        for _ in range(200):
            if not self.core.snapshot()["busy"]:
                break
            time.sleep(0.05)
        self.assertEqual(self.f.updated, ["app"])

    def test_web_rejects_strangers(self):
        server = make_server(self.core, 0, {"172.30.32.2"})
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(f"http://127.0.0.1:{server.server_port}/api/state")
        self.assertEqual(ctx.exception.code, 403)
        ctx.exception.close()


if __name__ == "__main__":
    unittest.main()
