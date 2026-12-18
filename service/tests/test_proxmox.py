"""Proxmox-API: VMs und Speicher lesen, Meldungen für gestoppte Autostart-VMs und volle Speicher."""
import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from systempflege.core import Core
from systempflege.portainer import ApiError
from systempflege.proxmox import Proxmox

from .fake import FakePortainer
from .test_service import FakeTime

TOKEN = "systempflege@pve!ha=00000000-1111-2222-3333-444444444444"
GiB = 1024 ** 3


class FakePve:
    def __init__(self):
        self.calls, self.down = [], False
        self.resources = [
            {"type": "node", "node": "pve", "status": "online"},
            {"type": "qemu", "vmid": 100, "name": "homeassistant", "node": "pve", "status": "running", "cpu": 0.125,
             "maxcpu": 2, "mem": 3 * GiB, "maxmem": 4 * GiB, "maxdisk": 32 * GiB, "uptime": 7200, "template": 0},
            {"type": "qemu", "vmid": 101, "name": "n8n", "node": "pve", "status": "stopped", "cpu": 0,
             "maxcpu": 2, "mem": 0, "maxmem": 4 * GiB, "maxdisk": 20 * GiB, "uptime": 0},
            {"type": "qemu", "vmid": 102, "name": "test", "node": "pve", "status": "stopped", "maxmem": GiB},
            {"type": "qemu", "vmid": 9000, "name": "vorlage", "node": "pve", "status": "stopped", "template": 1},
            {"type": "lxc", "vmid": 200, "name": "dns", "node": "pve", "status": "running", "cpu": 0.01,
             "maxcpu": 1, "mem": GiB // 4, "maxmem": GiB, "maxdisk": 8 * GiB, "uptime": 60},
            {"type": "storage", "storage": "local-lvm", "node": "pve", "status": "available",
             "disk": 92 * GiB, "maxdisk": 100 * GiB},
            {"type": "storage", "storage": "local", "node": "pve", "status": "available",
             "disk": 10 * GiB, "maxdisk": 100 * GiB},
        ]
        self.onboot = {100: 1, 101: 1, 200: 1}
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                fake.calls.append((self.path, self.headers.get("Authorization")))
                code, out = fake.answer(self.path, self.headers.get("Authorization"))
                data = json.dumps(out).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def answer(self, path, auth):
        if self.down:
            return 503, {"data": None}
        if auth != f"PVEAPIToken={TOKEN}":
            return 401, {"data": None}
        if path == "/api2/json/cluster/resources":
            return 200, {"data": self.resources}
        parts = path.split("/")  # /api2/json/nodes/pve/qemu/100/config
        if len(parts) == 8 and parts[3] == "nodes" and parts[7] == "config":
            vmid = int(parts[6])
            return 200, {"data": {"onboot": self.onboot[vmid]} if vmid in self.onboot else {}}
        return 404, {"data": None}


class ProxmoxTest(unittest.TestCase):
    def setUp(self):
        self.pve = FakePve()
        self.addCleanup(self.pve.close)

    def test_overview(self):
        data = Proxmox(self.pve.url, TOKEN).overview()
        vms = {v["vmid"]: v for v in data["vms"]}
        self.assertEqual(sorted(vms), [100, 101, 102, 200], "Vorlagen gehören nicht dazu")
        ha = vms[100]
        self.assertEqual((ha["name"], ha["type"], ha["running"]), ("homeassistant", "qemu", True))
        self.assertEqual((ha["cpu_pct"], ha["mem_pct"], ha["mem_gb"], ha["uptime_s"]), (12.5, 75.0, 4.0, 7200))
        self.assertTrue(ha["onboot"])
        self.assertEqual((vms[101]["cpu_pct"], vms[101]["mem_pct"]), (None, None), "gestoppt: keine Messwerte")
        self.assertFalse(vms[102]["onboot"], "ohne Eintrag startet die VM nicht mit")
        self.assertEqual(vms[200]["type"], "lxc")
        self.assertEqual([(s["name"], s["pct"]) for s in data["storage"]], [("local", 10.0), ("local-lvm", 92.0)])

    def test_wrong_token_and_down(self):
        with self.assertRaises(ApiError) as err:
            Proxmox(self.pve.url, "falsch").overview()
        self.assertEqual(err.exception.status, 401)
        self.pve.down = True
        with self.assertRaises(ApiError):
            Proxmox(self.pve.url, TOKEN).overview()


class ProxmoxCoreTest(unittest.TestCase):
    def setUp(self):
        self.pve = FakePve()
        self.addCleanup(self.pve.close)
        self.f = FakePortainer()
        self.addCleanup(self.f.close)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ft = FakeTime()
        self.core = Core({"portainer_url": self.f.url, "portainer_token": "geheim", "proxmox_token": TOKEN,
                          "proxmox": {"host": "Proxmox", "url": self.pve.url}},
                         self.tmp.name, sleep=self.ft.sleep, clock=self.ft.time)
        self.core.quiet_until = 0

    def keys(self):
        return {i["key"]: i for i in self.core.snapshot()["issues"]}

    def test_vms_and_issues(self):
        self.core.collect_proxmox()
        h = self.core.state["hosts"]["Proxmox"]
        self.assertEqual(len(h["vms"]), 4)
        keys = self.keys()
        self.assertEqual(keys["vm:Proxmox:101"]["level"], "error", "Autostart-VM gestoppt ist eine Störung")
        self.assertIn("n8n", keys["vm:Proxmox:101"]["text"])
        self.assertNotIn("vm:Proxmox:102", keys, "VM ohne Autostart darf aus sein")
        self.assertEqual(keys["storage:Proxmox:local-lvm"]["level"], "error")
        self.assertNotIn("storage:Proxmox:local", keys)
        self.assertNotIn(TOKEN.split("=")[1], json.dumps(self.core.snapshot()), "Token nie im Zustand")

    def test_quiet_while_host_restarts(self):
        self.core.collect_proxmox()
        self.core.state["job"] = {"type": "restart", "host": "Proxmox"}
        self.assertNotIn("vm:Proxmox:101", self.keys())
        self.core.state["job"] = None
        self.core.quiet_until = self.ft.time() + 100
        self.assertNotIn("vm:Proxmox:101", self.keys(), "kurz nach einem Neustart starten VMs noch")

    def test_api_error_keeps_last_values(self):
        self.core.collect_proxmox()
        self.pve.down = True
        self.core.collect_proxmox()
        h = self.core.state["hosts"]["Proxmox"]
        self.assertEqual(len(h["vms"]), 4, "letzte Werte bleiben stehen")
        self.assertEqual(self.keys()["pve:Proxmox"]["level"], "warning")
        self.pve.down = False
        self.core.collect_proxmox()
        self.assertNotIn("pve:Proxmox", self.keys())

    def test_without_token_nothing_happens(self):
        core = Core({"portainer_url": self.f.url, "portainer_token": "geheim",
                     "proxmox": {"host": "Proxmox", "url": self.pve.url}},
                    self.tmp.name, sleep=self.ft.sleep, clock=self.ft.time)
        core.collect_proxmox()
        self.assertEqual(self.pve.calls, [])
