import json
import os
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from threading import Thread
from unittest import mock

from systempflege import core as core_mod
from systempflege import updater as updater_mod
from systempflege.core import Core
from systempflege.hostinfo import flavor, parse, restart_needed, summarize, throttle
from systempflege.images import kind, parse as parse_image
from systempflege.maintenance import Checker, LookupFailed, os_support, rate
from systempflege.server import make_server

from .fake import NEW, FakeHostSsh, FakePortainer

NOW = datetime(2026, 12, 18, tzinfo=timezone.utc)
TOKEN = "t" * 32


class FakeTime:
    def __init__(self):
        self.t = 1_800_000_000.0

    def time(self):
        return self.t

    def sleep(self, s):
        self.t += s


class Pure(unittest.TestCase):
    def test_images(self):
        ref = parse_image("nginx:alpine")
        self.assertEqual((ref.key, ref.tag), ("docker.io/library/nginx", "alpine"))
        self.assertEqual(kind(parse_image("portainer/agent:lts")), "agent")
        self.assertEqual(kind(parse_image("postgres:16")), "db")

    def test_kernel(self):
        self.assertEqual(flavor("6.12.93+rpt-rpi-v8"), "rpt-rpi-v8")
        self.assertEqual(flavor("7.0.0-42-generic"), "generic")
        pi = {"kernel": "6.12.93+rpt-rpi-v8", "modules": "6.12.87+rpt-rpi-v8 6.12.93+rpt-rpi-2712 6.12.93+rpt-rpi-v8"}
        self.assertFalse(restart_needed(pi))
        pi["modules"] += " 6.12.100+rpt-rpi-v8"
        self.assertTrue(restart_needed(pi), "numerisch, nicht alphabetisch vergleichen")
        self.assertTrue(restart_needed({"kernel": "x", "reboot_flag": "1"}))

    def test_throttle(self):
        self.assertEqual(throttle("0xe0000")["since_boot"], ["Takt begrenzt", "gedrosselt", "Temperaturgrenze"])
        self.assertFalse(throttle("0xe0000")["undervoltage"])
        self.assertTrue(throttle("0x50005")["undervoltage"])
        self.assertIsNone(throttle("kaputt"))

    def test_parse_real_pi_output(self):
        text = Path(__file__).with_name("pi_collect.txt").read_text()
        s = summarize(parse(text))
        self.assertEqual(s["os_version"], "12")
        self.assertEqual(s["metrics"]["temp_c"], 70.6)
        self.assertEqual(s["metrics"]["disks"][1]["mount"], "/mnt/raid")
        self.assertTrue(s["metrics"]["raid"][0]["ok"])
        self.assertEqual((s["packages"]["count"], s["packages"]["security"]), (3, 2))
        self.assertFalse(s["packages"]["restart_needed"])

    def test_maintenance(self):
        self.assertEqual(rate("x", 12, True, 1, None, 1)[0], "ungepflegt")
        self.assertEqual(rate("x", 12, False, 1, None, 1)[0], "ok")

        def fetcher(url, token=None):
            if "github" in url:
                return {"archived": True, "pushed_at": "2025-12-17T00:00:00Z"}
            return {"last_updated": "2023-11-11T00:00:00Z"}
        got = Checker(12, fetcher=fetcher, now=NOW).check("docker.io/containrrr/watchtower", "latest")
        self.assertEqual(got["level"], "ungepflegt")

    def test_os_support(self):
        # Werte wie bei endoflife.date: extendedSupport ist bezahlter Support und zählt nicht
        cycles = [{"cycle": "13", "eol": "2030-06-30", "extendedSupport": "2035-06-30"},
                  {"cycle": "12", "eol": "2028-06-30", "extendedSupport": "2033-06-30"}]
        got = os_support("debian", "12", NOW, lambda url, token=None: cycles)
        self.assertEqual(got["eol"], "2028-06-30")
        ubuntu = [{"cycle": "26.04", "eol": "2031-05-29", "extendedSupport": "2036-04-01"}]
        self.assertEqual(os_support("ubuntu", "26.04", NOW, lambda u, token=None: ubuntu)["eol"], "2031-05-29")

        def broken(url, token=None):
            raise LookupFailed("x")
        self.assertIsNone(os_support("debian", "12", NOW, broken))


class ServiceTest(unittest.TestCase):
    def setUp(self):
        self.f = f = FakePortainer()
        self.addCleanup(f.close)
        f.host(3, "pi", type=1)
        f.host(5, "vm")
        f.add(3, "portainer", "portainer/portainer-ce:lts")
        f.add(3, "web", "nginx:alpine", digest=NEW)
        f.add(3, "einmal", "alpine:3", running=False, policy="no")
        f.add(5, "portainer_agent", "portainer/agent:lts")
        f.add(5, "app", "a/app:latest")
        for ref in ("portainer/portainer-ce:lts", "library/nginx:alpine", "portainer/agent:lts", "a/app:latest"):
            f.remote["docker.io/" + ref] = NEW
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ft = FakeTime()
        self.core = self.make()
        patch = mock.patch.object(updater_mod.Updater, "__init__", self.fast(updater_mod.Updater.__init__))
        patch.start()
        self.addCleanup(patch.stop)

    @staticmethod
    def fast(original):
        def init(obj, *args, **kw):
            kw.update(sleep=lambda s: time.sleep(0.01), clock=lambda: time.monotonic() * 60)
            original(obj, *args, **kw)
        return init

    def make(self, **opt):
        options = {"portainer_url": self.f.url, "portainer_token": "geheim",
                   "hosts": {"pi": {"ssh": "pi.lan"}, "vm": {"ssh": "vm.lan"}},
                   "ssh_runner": FakeHostSsh(self.f, {"pi.lan": 3, "vm.lan": 5}), **opt}
        return Core(options, self.tmp.name, sleep=self.ft.sleep, clock=self.ft.time)

    def logs(self):
        return "\n".join(line["text"] for line in self.core.state["log"])

    def ready(self):
        self.core.scan_containers()
        self.core.collect_all("collect")

    def test_scan_and_collect(self):
        self.ready()
        pi = self.core.state["hosts"]["pi"]
        self.assertEqual({c["name"]: c["status"] for c in pi["containers"]}["portainer"], "update")
        self.assertEqual(pi["system"]["packages"]["security"], 1)
        modes = [cmd for _, cmd in self.f.host_calls]
        self.assertIn(["collect", "refresh"], modes, "Paketlisten beim ersten Mal auffrischen")
        self.assertEqual(pi["access"], "ssh")
        for host in self.f.hosts.values():
            self.assertFalse([n for n in host["containers"] if n.startswith("systempflege-host")], "kein Helfer-Container")
        self.core.collect_all("collect")
        self.assertEqual(self.f.host_calls[-1][1], ["collect"], "innerhalb von 20 h nicht erneut auffrischen")

    def test_issues(self):
        self.ready()
        keys = {i["key"] for i in self.core.snapshot()["issues"]}
        self.assertIn("disk:pi:/", keys)
        self.assertIn("raid:pi:md0", keys)
        self.assertIn("voltage:pi", keys)
        self.assertIn("security:pi", keys)
        self.assertNotIn("temp:pi", keys)

    def test_security_update_then_restart(self):
        self.ready()
        self.assertTrue(self.core.os_update("pi", "security"))
        pkgs = self.core.state["hosts"]["pi"]["system"]["packages"]
        self.assertEqual((pkgs["security"], pkgs["count"]), (0, 1))
        self.assertTrue(pkgs["restart_needed"], "neuer Kernel installiert")
        self.assertIsNone(self.core.state["job"])
        self.assertTrue(self.core.restart_host("pi"))
        h = self.core.state["hosts"]["pi"]
        self.assertEqual(h["system"]["boot_id"], "boot-2")
        self.assertEqual(h["restarts"]["ok"], 1)
        self.assertFalse(h["system"]["packages"]["restart_needed"])

    def test_failed_update(self):
        self.ready()
        self.f.hosts[5]["sys"]["apt_fails"] = "100"
        self.assertFalse(self.core.os_update("vm", "all"))
        self.assertIn("Fehler 100", self.logs())
        issues = {i["key"]: i for i in self.core.snapshot()["issues"]}
        self.assertEqual(issues["osfail:vm"]["level"], "error", "fehlgeschlagenes Update ist eine Störung")
        # Ein späterer erfolgreicher Lauf nimmt die Störung zurück
        self.f.hosts[5]["sys"]["apt_fails"] = "0"
        self.assertTrue(self.core.os_update("vm", "all"))
        self.assertNotIn("osfail:vm", {i["key"] for i in self.core.snapshot()["issues"]})

    def test_nothing_to_update_clears_failure(self):
        """Nach neu aufgesetztem Host gibt es nichts zu tun: auch das nimmt die alte Störung zurück."""
        self.ready()
        self.f.hosts[5]["sys"]["apt_fails"] = "100"
        self.assertFalse(self.core.os_update("vm", "all"))
        self.assertIn("osfail:vm", {i["key"] for i in self.core.snapshot()["issues"]})
        self.f.hosts[5]["sys"]["upd"] = []
        self.assertTrue(self.core.os_update("vm", "all"))
        self.assertNotIn("osfail:vm", {i["key"] for i in self.core.snapshot()["issues"]})

    def test_restart_container_missing(self):
        self.ready()
        self.f.hosts[5]["containers"]["app"]["stays_down"] = True
        self.f.hosts[5]["containers"]["app"]["State"] = {"Running": False, "Status": "exited"}
        self.f.hosts[5]["containers"]["portainer_agent"]["State"] = {"Running": False, "Status": "exited"}
        self.core.state["hosts"]["vm"]["containers"][1]["running"] = True
        self.assertFalse(self.core.restart_host("vm"))
        last = self.core.state["hosts"]["vm"]["restarts"]["last"]
        self.assertIn("app", last["text"])
        self.assertIn("restartfail:vm", {i["key"] for i in self.core.snapshot()["issues"]})

    def test_restart_starts_containers_without_policy(self):
        self.ready()
        self.f.hosts[3]["containers"]["einmal"]["State"] = {"Running": True, "Status": "running"}
        self.core.scan_containers()
        keys = {i["key"] for i in self.core.snapshot()["issues"]}
        self.assertIn("nopolicy:pi:einmal", keys, "Hinweis auf fehlende Neustart-Regel")
        self.assertNotIn("nopolicy:pi:web", keys)
        self.assertTrue(self.core.restart_host("pi"))
        last = self.core.state["hosts"]["pi"]["restarts"]["last"]
        self.assertIn("von der Systempflege gestartet: einmal", last["text"])
        self.assertIn("einmal", self.f.started)
        self.assertTrue(self.f.hosts[3]["containers"]["einmal"]["State"]["Running"])

    def test_restart_ignores_deleted_container(self):
        self.ready()
        del self.f.hosts[5]["containers"]["app"]  # nach dem letzten Scan entfernt
        self.assertTrue(self.core.restart_host("vm"))
        self.assertIn("sauber zurück", self.core.state["hosts"]["vm"]["restarts"]["last"]["text"])

    def test_restart_never_back(self):
        self.ready()
        self.f.hosts[5]["sys"]["comes_back"] = False
        self.assertFalse(self.core.restart_host("vm"))
        self.assertIn("nicht neu gestartet zurück", self.core.state["hosts"]["vm"]["restarts"]["last"]["text"])

    def test_resume_after_own_restart(self):
        self.ready()
        self.core.restart_host  # noqa
        self.f.host_output(self.f.hosts[3], "restart", "")
        self.core.state["job"] = {"type": "restart", "host": "pi", "started": self.ft.time(), "boot_id": "boot-1",
                                  "expected": ["portainer"]}
        self.core.save()
        again = self.make()
        self.assertTrue(again._verify_restart("pi"))

    def test_night_policies(self):
        self.ready()
        self.core.set_policy("pi", os_updates="security", restart="auto")
        self.core.set_policy("vm", os_updates="manual")
        self.core.night()
        modes = [(eid, cmd[0]) for eid, cmd in self.f.host_calls]
        self.assertIn((3, "apply"), modes)
        self.assertNotIn((5, "apply"), modes)
        self.assertIn((3, "restart"), modes)
        with self.assertRaises(ValueError):
            self.core.set_policy("pi", os_updates="alles")

    def test_out_of_memory(self):
        self.core.scan_containers()
        self.core.quiet_until = 0
        app = self.f.hosts[5]["containers"]["app"]
        app["State"] = {"Running": False, "Status": "exited", "ExitCode": 137, "OOMKilled": True}
        self.core.watchdog()
        issue = {i["key"]: i for i in self.core.snapshot()["issues"]}.get("oom:vm:app")
        self.assertIsNotNone(issue, "Speichermangel wird gemeldet")
        self.assertEqual(issue["level"], "error")
        self.assertIn("app", self.f.started, "und der Watchdog startet den Container wieder")
        app["State"] = {"Running": True, "Status": "running", "OOMKilled": False}
        self.core.scan_containers()
        self.assertNotIn("oom:vm:app", {i["key"] for i in self.core.snapshot()["issues"]}, "nach dem Neustart erledigt")

    def test_failure_resolved_by_later_success(self):
        self.ready()
        self.core._os_result("pi", False, "Fehler 100: dpkg")
        self.core._os_result("vm", False, "Fehler 100: dpkg")
        self.assertEqual(len(self.core.state["failures"]), 2)
        self.core._os_result("pi", True, "fertig")
        texts = [f["text"] for f in self.core.state["failures"]]
        self.assertEqual(texts, ["vm: Betriebssystem-Update Fehler 100: dpkg"], "nur der Fehler von pi ist erledigt")
        self.core._restart_result("vm", False, "kam nicht zurück")
        self.core._restart_result("vm", True, "zurück nach 50 s")
        self.assertFalse([f for f in self.core.state["failures"] if f.get("key") == "restart:vm"])

    def test_prune_and_clear_log(self):
        self.core._fail("alter Fehler")
        self.core.log("alter Eintrag")
        self.ft.t += 8 * 86400
        self.core._fail("neuer Fehler")
        self.core.prune_log()
        self.assertEqual([f["text"] for f in self.core.state["failures"]], ["neuer Fehler"], "Fehler nach 7 Tagen weg")
        self.assertIn("alter Eintrag", self.logs(), "Protokoll hält 14 Tage")
        self.ft.t += 7 * 86400
        self.core.prune_log()
        self.assertNotIn("alter Eintrag", self.logs())
        self.core.clear_log()
        self.assertEqual(self.core.state["failures"], [])
        self.assertEqual([x["text"] for x in self.core.state["log"]], ["Protokoll geleert"])

    def test_unused_images_counted(self):
        old, new = time.time() - 3 * 86400, time.time() - 3600
        self.f.hosts[3]["extra_images"] = [{"Id": "sha256:alt1", "Size": 300 * 1048576, "Created": old},
                                           {"Id": "sha256:alt2", "Size": 200 * 1048576, "Created": old},
                                           {"Id": "sha256:frisch", "Size": 50 * 1048576, "Created": new}]
        self.core.scan_containers()
        pi = self.core.state["hosts"]["pi"]["images_unused"]
        self.assertEqual(pi, {"count": 3, "bytes": 550 * 1048576, "old": 2}, "benutzte Images zählen nicht")
        self.assertEqual(self.core.state["hosts"]["vm"]["images_unused"], {"count": 0, "bytes": 0, "old": 0})
        self.f.hosts[5]["images_fail"] = True
        self.core.scan_containers()
        vm = self.core.state["hosts"]["vm"]
        self.assertTrue(vm["online"], "ohne Image-Liste bleibt der Host erreichbar")
        self.assertIsNone(vm["images_unused"])
        self.f.hosts[3]["extra_images"] = []
        self.core.prune(everything=True)
        filters = [p for m, p in self.f.calls if "/images/prune" in p][-1]
        self.assertNotIn("until", filters, "von Hand: alle ungenutzten")
        self.core.prune()
        filters = [p for m, p in self.f.calls if "/images/prune" in p][-1]
        self.assertIn("until", filters, "nachts: nur älter als 24 h")
        self.assertEqual(self.core.state["hosts"]["pi"]["images_unused"]["count"], 0, "nach dem Aufräumen neu gezählt")

    def test_prune_slow_host(self):
        """Löschen dauert auf großen Hosts länger als normale Anfragen: nicht abbrechen."""
        from systempflege import portainer
        old = portainer.TIMEOUT
        portainer.TIMEOUT = 0.3
        try:
            self.f.hosts[5]["prune_delay"] = 1
            self.core.scan_containers()
            self.core.prune(everything=True)
        finally:
            portainer.TIMEOUT = old
        texts = [x["text"] for x in self.core.state["log"]]
        self.assertIn("vm: ungenutzte Images entfernt, 5 MB frei", texts)
        self.assertFalse([t for t in texts if "fehlgeschlagen" in t])

    def test_prune_every_night(self):
        count = lambda: len([p for m, p in self.f.calls if "/images/prune" in p])
        self.core._nightly()
        first = count()
        self.assertGreater(first, 0, "erste Nacht: aufgeräumt")
        self.core._nightly()
        self.assertEqual(count(), first, "nicht zweimal in derselben Nacht")
        self.ft.t += 86400
        self.core._nightly()
        self.assertGreater(count(), first, "nächste Nacht wieder")

    def test_watchdog(self):
        self.core.scan_containers()
        self.f.hosts[5]["containers"]["app"]["State"] = {"Running": False, "Status": "exited", "ExitCode": 1}
        self.core.watchdog()
        self.assertIn("app", self.f.started)
        self.assertNotIn("einmal", self.f.started, "Container ohne Neustart-Regel nicht anfassen")
        self.assertEqual(self.core.state["watchdog"], {})
        self.f.hosts[5]["containers"]["app"].update(stays_down=True, State={"Running": False, "Status": "exited"})
        self.core.watchdog()
        self.assertIn("vm/app", self.core.state["watchdog"])
        with self.core.work:
            self.core.watchdog()  # während einer Aufgabe passiert nichts

    def test_container_update(self):
        self.core.scan_containers()
        todo = self.core.select([["pi", "portainer"], ["vm", "portainer_agent"], ["vm", "gibtsnicht"]])
        self.assertEqual([c["name"] for c in todo], ["portainer", "portainer_agent"])
        self.core.update_containers(todo)
        self.assertEqual(self.f.updated, ["portainer", "portainer_agent"])

    def test_updates_run_in_parallel_per_host_dns_last(self):
        """Hosts parallel, auf einem Host nacheinander; DNS-Container erst, wenn alle anderen fertig sind."""
        self.f.add(3, "unbound", "mvance/unbound-rpi:latest")
        self.f.add(3, "cache", "redis:7")
        for ref in ("mvance/unbound-rpi:latest", "library/redis:7"):
            self.f.remote["docker.io/" + ref] = NEW
        self.f.hosts[3]["helper_delay"], self.f.hosts[5]["helper_delay"] = 0.2, 0.8   # vm braucht länger
        self.core.scan_containers()
        todo = self.core.select([["pi", "unbound"], ["pi", "cache"], ["vm", "app"]])
        self.core.update_containers(todo)
        self.assertEqual(sorted(self.f.updated), ["app", "cache", "unbound"])
        runs = {name: (start, end) for _, name, start, end in self.f.helper_runs}
        self.assertLess(runs["app"][0], runs["cache"][1], "vm und pi laufen gleichzeitig")
        self.assertLess(runs["cache"][0], runs["app"][1])
        self.assertGreaterEqual(runs["unbound"][0], max(runs["app"][1], runs["cache"][1]), "DNS erst zum Schluss")
        self.assertEqual(self.core.state["progress"], {})
        self.assertIsNone(self.core.state["progress_total"])

    def test_update_progress_in_percent(self):
        """Fortschritt je Container (Pull nach Bytes) und gesamt, sichtbar in „busy“."""
        self.core.scan_containers()
        seen, busy = [], []
        original = self.core._progress_text

        def record():
            original()
            seen.append(dict(self.core.state.get("progress") or {}))
            busy.append(self.core.state.get("busy"))
        self.core._progress_text = record
        self.core.update_containers(self.core.select([["vm", "app"]]))
        values = [p["vm/app"] for p in seen if "vm/app" in p]
        self.assertEqual(values, sorted(values), "Fortschritt läuft nie zurück")
        self.assertTrue(any(2 < v < 80 for v in values), f"Zwischenstände beim Laden fehlen: {values}")
        self.assertEqual(values[-1], 100)
        self.assertTrue(any(b and "%" in b and "Aktualisiere app (vm)" in b for b in busy), busy)
        self.assertIn((5, "a/app:latest"), self.f.pulls)

    def test_pull_error_leaves_it_to_the_helper(self):
        self.f.hosts[5]["pull_error"] = "toomanyrequests"
        self.core.scan_containers()
        self.core.update_containers(self.core.select([["vm", "app"]]))
        self.assertIn("app", self.f.updated)
        self.assertIn("Image vorab laden fehlgeschlagen", self.logs())

    def test_prune(self):
        self.core.scan_containers()
        self.core.prune()
        self.assertIn("5 MB frei", self.logs())

    def test_schedule(self):
        clock = {"now": datetime(2026, 12, 18, 3, 5)}
        self.core.now = lambda: clock["now"]
        with mock.patch.object(self.core, "start", return_value=True) as start:
            self.core.tick()
            self.assertEqual(start.call_args[0][0], "Nächtliche Wartung")
            start.reset_mock()
            self.core.tick()
            self.assertNotEqual(start.call_args[0][0] if start.called else "", "Nächtliche Wartung")

    def test_checks(self):
        server = make_server(self.core, TOKEN, 0)
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.core.opt["checks"] = [{"name": "dienst", "type": "http", "target": f"http://127.0.0.1:{server.server_port}/health"},
                                   {"name": "tot", "type": "tcp", "target": "127.0.0.1:1"}]
        self.core.run_checks()
        self.assertTrue(self.core.state["checks"]["dienst"]["ok"])
        self.assertFalse(self.core.state["checks"]["tot"]["ok"])

        def check_issues():
            return [i for i in self.core.issues(self.core.snapshot()) if i["key"].startswith("check:")]
        self.core.quiet_until = 0  # Anlaufzeit nach dem Start des Dienstes ist vorbei
        # Ein einzelner Aussetzer ist noch keine Störung, erst der dritte Fehlversuch in Folge.
        self.assertEqual(check_issues(), [])
        self.core.run_checks()
        self.assertEqual(check_issues(), [])
        self.core.run_checks()
        self.assertEqual([i["key"] for i in check_issues()], ["check:tot"])
        self.assertEqual(self.core.state["checks"]["tot"]["fails"], 3)
        self.assertEqual(self.core.state["checks"]["dienst"]["fails"], 0)

    def _eos(self, **kw):
        self.f.add(5, "eos", "eos:latest", labels={"com.docker.compose.project": "eos"}, ports=(8503,), **kw)
        self.core.opt["checks"] = [{"name": "EOS", "type": "tcp", "target": "vm.lan:8503"}]
        self.core.quiet_until = 0

    def check_issues(self):
        return [i["key"] for i in self.core.issues(self.core.snapshot()) if i["key"].startswith("check:")]

    def test_check_paused_when_stack_stopped(self):
        self._eos()
        self.core.scan_containers()
        self.core.run_checks()
        self.assertEqual(self.core.state["check_owner"]["EOS"], {"host": "vm", "stack": "eos"})
        # Container absichtlich gestoppt (docker stop): Prüfung pausiert, keine Störung
        self.f.hosts[5]["containers"]["eos"]["State"] = {"Running": False, "Status": "exited", "ExitCode": 143}
        self.core.scan_containers()
        for _ in range(4):
            self.core.run_checks()
        self.assertTrue(self.core.state["checks"]["EOS"]["paused"])
        self.assertEqual(self.check_issues(), [])
        # Abgestürzt: das ist eine Störung
        self.f.hosts[5]["containers"]["eos"]["State"] = {"Running": False, "Status": "exited", "ExitCode": 1}
        self.core.scan_containers()
        self.core.run_checks()
        self.assertFalse(self.core.state["checks"]["EOS"]["paused"])
        self.assertEqual(self.check_issues(), ["check:EOS"])

    def test_check_removed_when_container_deleted(self):
        cfg = Path(self.tmp.name) / "config.json"
        cfg.write_text(json.dumps({"checks": [{"name": "EOS", "type": "tcp", "target": "vm.lan:8503"},
                                              {"name": "andere", "type": "tcp", "target": "127.0.0.1:1"}]}))
        self._eos()
        self.core.opt["checks"].append({"name": "andere", "type": "tcp", "target": "127.0.0.1:1"})
        self.core.scan_containers()
        self.core.run_checks()
        del self.f.hosts[5]["containers"]["eos"]
        self.f.stacks = ["eos"]  # Stack in Portainer nur gestoppt: Container weg, Stack noch da
        self.core.scan_containers()
        self.core.run_checks()
        self.ft.t += 3700
        self.core.run_checks()
        self.assertIn("EOS", self.core.state["checks"], "gestoppter Stack: Prüfung bleibt")
        self.assertTrue(self.core.state["checks"]["EOS"]["paused"])
        self.assertNotIn("check:EOS", self.check_issues())
        self.f.stacks = []  # Stack gelöscht
        self.core.run_checks()
        self.assertNotIn("EOS", self.core.state["checks"])
        self.assertEqual([i["name"] for i in self.core.opt["checks"]], ["andere"])
        self.assertEqual([i["name"] for i in json.loads(cfg.read_text())["checks"]], ["andere"])
        self.assertIn("Prüfung EOS entfernt", self.logs())

    def test_check_kept_while_rebuilt(self):
        """Kurz fehlender Container (Neuaufbau) löscht die Prüfung nicht."""
        self._eos()
        self.core.scan_containers()
        self.core.run_checks()
        saved = self.f.hosts[5]["containers"].pop("eos")
        self.core.scan_containers()
        self.core.run_checks()
        self.ft.t += 600
        self.f.hosts[5]["containers"]["eos"] = saved
        self.core.scan_containers()
        self.ft.t += 3600
        self.core.run_checks()
        self.assertIn("EOS", self.core.state["checks"])

    def test_checks_quiet_after_restart(self):
        self.ready()
        self.core.opt["checks"] = [{"name": "tot", "type": "tcp", "target": "127.0.0.1:1"}]
        for _ in range(3):
            self.core.run_checks()

        def keys():
            return {i["key"] for i in self.core.issues(self.core.snapshot())}
        self.assertNotIn("check:tot", keys(), "Anlaufzeit nach dem Start des Dienstes")
        self.ft.t += core_mod.STARTUP_GRACE + 1
        self.assertIn("check:tot", keys())
        self.assertTrue(self.core.restart_host("pi"))
        self.assertNotIn("check:tot", keys(), "Anlaufzeit nach einem Host-Neustart")
        self.ft.t += core_mod.STARTUP_GRACE + 1
        self.assertIn("check:tot", keys())

    def test_parallel_policy_changes(self):
        """HA ändert die Regeln aller Hosts gleichzeitig: jeder Aufruf muss gespeichert werden."""
        self.ready()
        errors = []

        def change(name, value):
            try:
                for _ in range(20):
                    self.core.set_policy(name, os_updates=value, restart="notify")
            except Exception as err:  # noqa: BLE001
                errors.append(err)
        threads = [Thread(target=change, args=(n, v)) for n, v in (("pi", "all"), ("vm", "security"))] * 1
        threads += [Thread(target=change, args=("pi", "all")) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        saved = json.loads((Path(self.tmp.name) / "state.json").read_text())
        self.assertEqual(saved["policies"]["vm"]["os_updates"], "security")

    def test_unmaintained_only_for_images_in_use(self):
        self.core.scan_containers()
        c = next(c for h in self.core.state["hosts"].values() for c in h.get("containers", []) if c.get("key"))
        bad = {"level": "ungepflegt", "reason": "alt"}
        self.core.state["maintenance"] = {f"{c['key']}:{c['tag']}": bad, "docker.io/weg/entfernt:latest": bad}
        keys = {i["key"] for i in self.core.issues(self.core.snapshot())}
        self.assertIn(f"unmaintained:{c['key']}:{c['tag']}", keys)
        self.assertNotIn("unmaintained:docker.io/weg/entfernt:latest", keys)

    def test_display_names(self):
        self.core.opt["names"] = {"pi": "Raspberry Pi (Server)"}
        snap = {"hosts": {"pi": {"online": False}, "vm": {"online": False}}}
        texts = [i["text"] for i in self.core.issues(snap)]
        self.assertIn("Raspberry Pi (Server) ist nicht erreichbar", texts)
        self.assertIn("vm ist nicht erreichbar", texts)

    def test_api(self):
        server = make_server(self.core, TOKEN, 0)
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}"

        def call(path, body=None, token=TOKEN):
            req = urllib.request.Request(base + path, None if body is None else json.dumps(body).encode())
            if token:
                req.add_header("Authorization", f"Bearer {token}")
            try:
                with urllib.request.urlopen(req) as resp:
                    return resp.status, json.loads(resp.read())
            except urllib.error.HTTPError as err:
                return err.code, json.loads(err.read())
        self.core.scan_containers()
        self.assertEqual(call("/health", token=None)[0], 200)
        self.assertEqual(call("/api/state", token=None)[0], 401)
        self.assertEqual(call("/api/state", token="falsch" * 6)[0], 401)
        code, state = call("/api/state")
        self.assertEqual(code, 200)
        self.assertNotIn("geheim", json.dumps(state))
        self.assertEqual(call("/api/host/policy", {"host": "pi", "os_updates": "all"})[0], 202)
        self.assertEqual(call("/api/state")[1]["hosts"]["pi"]["policy"]["os_updates"], "all")
        self.assertEqual(call("/api/host/policy", {"host": "pi", "restart": "jetzt"})[0], 400)
        self.assertEqual(call("/api/host/restart", {"host": "unbekannt"})[0], 400)
        self.assertEqual(call("/api/os/update", {"host": "pi", "kind": "alles"})[0], 400)
        self.assertEqual(call("/api/containers/update", {"targets": []})[0], 400)
        self.core._fail("irgendwas")
        self.assertEqual(call("/api/log/clear", {})[0], 202)
        self.assertEqual(call("/api/state")[1]["failures"], [])
        with self.assertRaises(SystemExit):
            make_server(self.core, "kurz", 0)


class StopTest(unittest.TestCase):
    def test_sigterm_stops_quickly(self):
        """Docker beendet mit SIGTERM; der Dienst muss sofort aufhören und den Port freigeben."""
        import signal, socket, subprocess, sys, tempfile, time
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, DATA_DIR=tmp, API_TOKEN="x" * 24, PORT=str(port), SECRETS_FILE=tmp + "/none")
            env.pop("PORTAINER_URL", None)
            proc = subprocess.Popen([sys.executable, "-m", "systempflege"], cwd=Path(__file__).parent.parent,
                                    env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            try:
                for _ in range(50):
                    try:
                        urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1)
                        break
                    except OSError:
                        time.sleep(0.1)
                start = time.monotonic()
                proc.send_signal(signal.SIGTERM)
                out, _ = proc.communicate(timeout=8)
            finally:
                proc.kill()
            self.assertLess(time.monotonic() - start, 5)
            self.assertIn("Systempflege beendet", out)


if __name__ == "__main__":
    unittest.main()


class SummarizeExtrasTest(unittest.TestCase):
    def test_packages_and_growth(self):
        s = summarize(parse("pkg=apt\npkg_count=902\npkg_removable=3\ngrown=18253611008\n"))
        self.assertEqual((s["packages"]["installed"], s["packages"]["removable"]), (902, 3))
        self.assertEqual(s["grown_bytes"], 18253611008)
