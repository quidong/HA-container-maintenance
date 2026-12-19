"""SSH-Zugang zu den Hosts: Kernlogik mit nachgebautem SSH, Läufe der echten Host-Skripte."""
import json
import os
import subprocess
import threading
import urllib.error
import urllib.request
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from systempflege import remote
from systempflege.core import Core
from systempflege.hostinfo import HostError, parse, summarize
from systempflege.server import make_server

from .fake import FakePortainer
from .test_service import TOKEN, FakeTime

HOST_DIR = Path(remote.__file__).parent / "host"


class FakeSsh:
    """Hosts hinter SSH, Ausgabe wie das echte Host-Skript (über FakePortainer.host_output)."""

    def __init__(self, fake):
        self.f = fake
        self.hosts, self.calls, self.installs = {}, [], []

    def add(self, address, name):
        self.f.host(900 + len(self.hosts), name)
        self.hosts[address] = self.f.hosts.pop(900 + len(self.hosts))
        return self.hosts[address]

    def install_script(self, address, timeout=60):
        if self.hosts[address].get("unreachable"):
            raise HostError("SSH: Connection refused")
        self.installs.append(address)
        return True

    def run(self, address, mode, arg="", timeout=300):
        self.calls.append((address, mode, arg))
        host = self.hosts[address]
        s = host["sys"]
        if host.get("unreachable"):
            raise HostError("SSH: Connection timed out")
        if s.get("ssh_down"):
            s["ssh_down"] -= 1
            if s["ssh_down"] == 0 and s["comes_back"]:
                s.update(boot="boot-2", kernel="6.1.0-2-arm64")
            elif s["ssh_down"] == 0:
                s["ssh_down"] = 10**6
            raise HostError("SSH: Connection refused")
        out = self.f.host_output(host, mode, arg)
        if mode == "restart":
            s.pop("pending_down", None)
            s["ssh_down"] = 3
        return parse("\n".join(out))


class SshCoreTest(unittest.TestCase):
    def setUp(self):
        self.f = FakePortainer()
        self.addCleanup(self.f.close)
        self.f.host(5, "vm")
        self.f.add(5, "app", "a/app:latest")
        self.ssh = FakeSsh(self.f)
        self.kal = self.ssh.add("10.0.0.9", "kalender")
        self.vmssh = self.ssh.add("10.0.0.5", "vm")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ft = FakeTime()
        self.core = Core({"portainer_url": self.f.url, "portainer_token": "geheim", "ssh_runner": self.ssh,
                          "helper_image": "ghcr.io/test/systempflege:1",
                          "hosts": {"kalender": {"ssh": "10.0.0.9"}, "vm": {"ssh": "10.0.0.5"}}},
                         self.tmp.name, sleep=self.ft.sleep, clock=self.ft.time)

    def test_host_without_portainer(self):
        self.assertIn("kalender", self.core.state["hosts"], "Host aus der Konfiguration ist von Anfang an da")
        self.core.scan_containers()
        self.core.collect_all("collect")
        h = self.core.state["hosts"]["kalender"]
        self.assertEqual(h["access"], "ssh")
        self.assertTrue(h["online"])
        self.assertEqual(h["system"]["packages"]["security"], 1)
        self.assertEqual(self.ssh.installs.count("10.0.0.9"), 1, "Skript einmal je Version einspielen")
        self.core.collect("kalender")
        self.assertEqual(self.ssh.installs.count("10.0.0.9"), 1)

    def test_api_accepts_host_without_portainer(self):
        server = make_server(self.core, TOKEN, 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def call(path, body):
            req = urllib.request.Request(f"http://127.0.0.1:{server.server_port}{path}", json.dumps(body).encode())
            req.add_header("Authorization", f"Bearer {TOKEN}")
            try:
                with urllib.request.urlopen(req) as resp:
                    return resp.status
            except urllib.error.HTTPError as err:
                return err.code
        self.core.scan_containers()
        self.assertEqual(call("/api/host/policy", {"host": "kalender", "os_updates": "all"}), 202)
        self.assertEqual(self.core.policy("kalender")["os_updates"], "all")
        self.assertEqual(call("/api/host/policy", {"host": "gibtsnicht", "os_updates": "all"}), 400)

    def test_script_installed_once_when_parallel(self):
        orig = self.ssh.install_script

        def slow(address, timeout=60):
            self.ft.sleep(0)
            import time
            time.sleep(0.05)
            return orig(address, timeout)
        self.ssh.install_script = slow
        threads = [threading.Thread(target=self.core.collect, args=("kalender", "metrics")) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(self.ssh.installs.count("10.0.0.9"), 1)

    def test_docker_host_uses_ssh_for_os(self):
        self.core.scan_containers()
        self.core.collect_all("collect")
        self.assertEqual(self.core.state["hosts"]["vm"]["access"], "ssh")
        self.assertIn("ep", self.core.state["hosts"]["vm"], "Container laufen weiter über Portainer")

    def test_host_without_ssh_gets_no_os_access(self):
        self.f.host(7, "ohne-ssh")
        self.core.scan_containers()
        self.core.collect_all("collect")
        h = self.core.state["hosts"]["ohne-ssh"]
        self.assertNotIn("system", h, "ohne SSH-Eintrag keine Betriebssystem-Daten")
        self.assertFalse(self.core.reachable("ohne-ssh"))
        self.core.os_update("ohne-ssh", "all")
        self.assertIn("kein SSH-Zugang", h["os_update"]["text"])
        self.assertFalse([c for c in self.f.calls if "/containers/create" in c[1]], "nie ein Helfer-Container")

    def test_update_and_restart_via_ssh(self):
        self.core.scan_containers()
        self.core.collect_all("collect")
        self.assertTrue(self.core.os_update("kalender", "security"))
        self.assertTrue(self.core.state["hosts"]["kalender"]["system"]["packages"]["restart_needed"])
        self.assertTrue(self.core.restart_host("kalender"))
        h = self.core.state["hosts"]["kalender"]
        self.assertEqual(h["system"]["boot_id"], "boot-2")
        self.assertEqual(h["restarts"]["ok"], 1)
        self.assertIn("sauber zurück", h["restarts"]["last"]["text"])

    def test_restart_vm_with_containers_via_ssh(self):
        self.core.scan_containers()
        self.core.collect_all("collect")
        self.assertTrue(self.core.restart_host("vm"))
        self.assertEqual(self.core.state["hosts"]["vm"]["restarts"]["ok"], 1)

    def test_unreachable_host_is_reported(self):
        self.kal["unreachable"] = True
        self.core.collect_all("collect")
        h = self.core.state["hosts"]["kalender"]
        self.assertFalse(h["online"])
        self.assertIn("offline:kalender", {i["key"] for i in self.core.snapshot()["issues"]})
        self.kal["unreachable"] = False
        self.core.collect_all("collect")
        self.assertNotIn("offline:kalender", {i["key"] for i in self.core.snapshot()["issues"]})

    def test_night_updates_ssh_host(self):
        self.core.scan_containers()
        self.core.collect_all("collect")
        self.core.set_policy("kalender", os_updates="all", restart="notify")
        self.core.night()
        self.assertIn(("10.0.0.9", "apply", "all"), self.ssh.calls)


class SshRunnerTest(unittest.TestCase):
    def runner(self, result):
        calls = []

        def run(argv, **kw):
            calls.append((argv, kw))
            if isinstance(result, Exception):
                raise result
            return result
        return remote.SshRunner("/k", "/kh", run=run), calls

    def test_command_line(self):
        ok = subprocess.CompletedProcess([], 0, b"os_id=debian\nupd=a 1\nupd=b 0\n", b"")
        r, calls = self.runner(ok)
        info = r.run("10.0.0.9", "collect", "refresh")
        self.assertEqual(info["upd"], ["a 1", "b 0"])
        argv = calls[0][0]
        self.assertEqual(argv[-3:], ["systempflege@10.0.0.9", "collect", "refresh"])
        self.assertIn("BatchMode=yes", argv)
        self.assertIn("StrictHostKeyChecking=accept-new", argv)
        with self.assertRaises(ValueError):
            r.run("10.0.0.9", "rm")

    def test_connection_errors(self):
        r, _ = self.runner(subprocess.CompletedProcess([], 255, b"", b"ssh: connect to host x port 22: No route\n"))
        with self.assertRaisesRegex(HostError, "No route"):
            r.run("x", "metrics")
        r, _ = self.runner(subprocess.TimeoutExpired("ssh", 5))
        with self.assertRaisesRegex(HostError, "Zeit"):
            r.run("x", "metrics")

    def test_install_checks_hash(self):
        good = subprocess.CompletedProcess([], 0, f"installed={remote.script_sha()}\n".encode(), b"")
        r, calls = self.runner(good)
        self.assertTrue(r.install_script("x"))
        self.assertEqual(calls[0][1]["input"], remote.HOST_SCRIPT.read_bytes())
        r, _ = self.runner(subprocess.CompletedProcess([], 0, b"installed=falsch\n", b""))
        with self.assertRaises(HostError):
            r.install_script("x")


class HostScriptTest(unittest.TestCase):
    """Die echten Skripte, wie sie auf dem Host laufen (sudo durch einen Platzhalter ersetzt)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.tmp)])
        self.lib = self.tmp / "lib"
        self.lib.mkdir()
        for f in ("entry.sh", "update-script.sh", "host-inner.sh"):
            (self.lib / f).write_bytes((HOST_DIR / f).read_bytes())
            (self.lib / f).chmod(0o755)
        bindir = self.tmp / "bin"
        bindir.mkdir()
        # sudo-Platzhalter: -n entfernen und den Befehl direkt ausführen
        (bindir / "sudo").write_text('#!/bin/sh\n[ "$1" = -n ] && shift\nexec "$@"\n')
        (bindir / "sudo").chmod(0o755)
        self.env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", SYSTEMPFLEGE_LIB=str(self.lib))

    def entry(self, command, stdin=b""):
        env = dict(self.env, SSH_ORIGINAL_COMMAND=command)
        res = subprocess.run(["sh", str(self.lib / "entry.sh")], env=env, input=stdin, capture_output=True)
        return res.returncode, res.stdout.decode()

    def test_entry_allows_only_known_modes(self):
        rc, out = self.entry("metrics")
        self.assertEqual(rc, 0, out)
        self.assertIn("boot_id=", out)
        self.assertIn("script_sha=", out, "Skript meldet seinen Stand")
        for bad in ("bash", "metrics; id", "collect $(id)", "apply rm", "collect refresh extra", "install x"):
            rc, out = self.entry(bad)
            self.assertNotEqual(rc, 0, bad)
            self.assertIn("error=", out, bad)

    def test_update_script(self):
        new = (HOST_DIR / "host-inner.sh").read_bytes() + b"\n# neu\n"
        rc, out = self.entry("install", new)
        self.assertEqual(rc, 0, out)
        import hashlib
        self.assertEqual(parse(out)["installed"], hashlib.sha256(new).hexdigest())
        rc, out = self.entry("install", b"#!/bin/sh\nrm -rf /\n")
        self.assertNotEqual(rc, 0)
        self.assertIn("kein Systempflege-Skript", out)
        broken = (HOST_DIR / "host-inner.sh").read_bytes() + b"\nif then fi (\n"
        rc, out = self.entry("install", broken)
        self.assertNotEqual(rc, 0)
        self.assertEqual((self.lib / "host-inner.sh").read_bytes(), new, "kaputtes Skript ersetzt nichts")

    def test_install(self):
        root = self.tmp / "root"
        env = dict(self.env, SYSTEMPFLEGE_ROOT=str(root))
        key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExample systempflege"
        res = subprocess.run(["sh", str(HOST_DIR / "install.sh"), key, "192.168.0.2"], env=env,
                             capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        auth = (root / "home/systempflege/.ssh/authorized_keys").read_text()
        self.assertEqual(auth.strip(), 'restrict,command="/usr/local/lib/systempflege/entry.sh",from="192.168.0.2" '
                         + key)
        self.assertEqual(oct((root / "home/systempflege/.ssh/authorized_keys").stat().st_mode)[-3:], "600")
        sudoers = (root / "etc/sudoers.d/systempflege").read_text()
        self.assertIn("NOPASSWD: /usr/local/lib/systempflege/host-inner.sh, "
                      "/usr/local/lib/systempflege/update-script.sh", sudoers)
        for f in ("entry.sh", "update-script.sh", "host-inner.sh"):
            self.assertEqual((root / "usr/local/lib/systempflege" / f).read_bytes(), (HOST_DIR / f).read_bytes())
        for args in (["kein-schluessel"], [key, "1.2.3.4; rm"]):
            res = subprocess.run(["sh", str(HOST_DIR / "install.sh"), *args], env=env, capture_output=True, text=True)
            self.assertNotEqual(res.returncode, 0, args)

    def test_docker_restart_after_containerd_update(self):
        """apply schreibt ein apt-Skript, das nach neuem containerd Docker neu startet, auch bei Fehler."""
        text = (HOST_DIR / "host-inner.sh").read_text()
        self.assertIn("systemctl restart containerd docker", text)
        start = text.index('cat > "$D/apt.sh" <<EOS')
        body = text[start:text.index("\nEOS", start)]
        self.assertLess(body.index("systemctl restart containerd docker"), body.index("> $D/apt.rc"),
                        "apt.rc erst nach dem Neustart von Docker, sonst prüft der Dienst zu früh")


if __name__ == "__main__":
    unittest.main()


class CleanupScriptTest(unittest.TestCase):
    """Bereinigung: der Host richtet Journal-Grenze und täglichen Timer selbst ein und meldet die Belegung."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "root"
        self.bin = Path(self.tmp.name) / "bin"
        self.bin.mkdir()
        self.calls = Path(self.tmp.name) / "calls.txt"
        fakes = {
            "systemctl": f'echo "systemctl $*" >> {self.calls}',
            "journalctl": "exit 0",
            "docker": f'echo "{self.root}/docker"',
            "du": 'case "$*" in *-d*) printf "9000 /\\n5000 /var\\n3000 /var/lib\\n";; '
                  '*exclude*) printf "4567\\t/var/log\\n";; *) printf "123456 /var/log/journal\\n";; esac',
            "nice": 'shift 2; "$@"',
        }
        for name, body in fakes.items():
            f = self.bin / name
            f.write_text("#!/bin/sh\n" + body + "\n")
            f.chmod(0o755)
        (self.root / "docker/containers/abc").mkdir(parents=True)
        (self.root / "docker/containers/abc/abc-json.log").write_bytes(b"x" * 2048)

    def run_collect(self):
        env = {"PATH": f"{self.bin}:/usr/bin:/bin", "SYSTEMPFLEGE_ROOT": str(self.root)}
        res = subprocess.run(["sh", str(HOST_DIR / "host-inner.sh"), "collect"], env=env,
                             capture_output=True, text=True, timeout=30)
        return parse(res.stdout)

    def test_setup_and_usage(self):
        info = self.run_collect()
        jconf = (self.root / "etc/systemd/journald.conf.d/50-systempflege.conf").read_text()
        self.assertIn("SystemMaxUse=200M", jconf)
        self.assertIn("MaxRetentionSec=1month", jconf)
        timer = (self.root / "etc/systemd/system/systempflege-aufraeumen.timer").read_text()
        self.assertIn("OnCalendar=*-*-* 04:30", timer)
        service = (self.root / "etc/systemd/system/systempflege-aufraeumen.service").read_text()
        self.assertIn("ExecStart=/usr/local/lib/systempflege/aufraeumen.sh", service, "Pfad ohne Testwurzel")
        script = self.root / "usr/local/lib/systempflege/aufraeumen.sh"
        text = script.read_text()
        for part in ("journalctl --vacuum-size=200M", "apt-get clean", "-mtime +30 -delete", "-size +100M", "truncate -s 0"):
            self.assertIn(part, text)
        self.assertEqual(subprocess.run(["sh", "-n", str(script)]).returncode, 0, "erzeugtes Skript ist gültig")
        calls = self.calls.read_text()
        self.assertIn("systemctl restart systemd-journald", calls)
        self.assertIn("systemctl enable --now systempflege-aufraeumen.timer", calls)
        # Belegung
        self.assertEqual(info["use_dockerlogs"], "2048")
        self.assertEqual(info["use_varlog"], "4567")
        self.assertEqual(info["use_top"], ["5000 /var", "3000 /var/lib"])
        s = summarize(info)
        self.assertEqual(s["usage"]["dockerlogs"], 2048)
        self.assertEqual(s["usage"]["top"][0], {"path": "/var", "bytes": 5000})

    def run_cleanup(self, weekday):
        """Erzeugtes Aufräumskript mit Nachbauten ausführen (Ergebnis in die Testwurzel umgelenkt)."""
        self.run_collect()
        script = (self.root / "usr/local/lib/systempflege/aufraeumen.sh").read_text()
        out = self.root / "var/lib/systempflege"
        script = script.replace("/var/lib/systempflege", str(out)).replace("/var/log", str(self.root / "log"))
        test = Path(self.tmp.name) / "aufr.sh"
        test.write_text(script)
        fakes = {
            "date": f'case "$1" in +%u) echo {weekday};; *) echo 1797600000;; esac',
            "fstrim": f'echo "fstrim $*" >> {self.calls}; '
                      'echo "/boot: 0 B (0 bytes) trimmed on /dev/sda1"; echo "/: 2.1 GiB (2254598144 bytes) trimmed on /dev/sda2"',
            "df": 'printf "Filesystem 1024-blocks Used\n/dev/sda2 100 50 50 50%% /\n"',
            "apt-get": "exit 0",
        }
        for name, body in fakes.items():
            f = self.bin / name
            f.write_text("#!/bin/sh\n" + body + "\n")
            f.chmod(0o755)
        subprocess.run(["sh", str(test)], env={"PATH": f"{self.bin}:/usr/bin:/bin"}, check=True, timeout=30)
        return (out / "aufraeumen.txt").read_text()

    def test_fstrim_on_sunday(self):
        res = self.run_cleanup(7)
        self.assertIn("fstrim -a", self.calls.read_text())
        self.assertIn("trimmed=2254598144", res)

    def test_no_fstrim_on_weekdays(self):
        res = self.run_cleanup(3)
        self.assertNotIn("fstrim", self.calls.read_text())
        self.assertNotIn("trimmed", res)

    def test_setup_only_once(self):
        self.run_collect()
        self.calls.write_text("")
        self.run_collect()
        changes = [c for c in self.calls.read_text().splitlines() if "is-active" not in c]
        self.assertEqual(changes, [], "unverändert: kein Neustart von journald, kein daemon-reload")


class PackagesAndDiskTest(CleanupScriptTest):
    """Geschütztes autoremove nach dem Update und automatische Vergrößerung von / auf LVM."""

    def setUp(self):
        super().setUp()
        self.fake("systemctl", f'echo "systemctl $*" >> {self.calls}; case "$1" in is-active) exit 3;; esac')

    def fake(self, name, body):
        f = self.bin / name
        f.write_text("#!/bin/sh\n" + body + "\n")
        f.chmod(0o755)

    def env(self):
        return {"PATH": f"{self.bin}:/usr/bin:/bin", "SYSTEMPFLEGE_ROOT": str(self.root)}

    def run_apply(self, removable, after_mark=None):
        log = Path(self.tmp.name) / "apt-calls.txt"
        log.write_text("")
        (self.root / "var/lib/systempflege").mkdir(parents=True, exist_ok=True)
        (self.root / "var/lib/systempflege/apt.log").write_text("")
        # Nach "apt-mark manual" meldet autoremove nur noch die ungeschützten Pakete
        rest = after_mark if after_mark is not None else "libfoo1"
        marked = Path(self.tmp.name) / "marked"
        if marked.exists():
            marked.unlink()
        self.fake("apt-mark", f'echo "apt-mark $*" >> {log}; touch {marked}')
        self.fake("apt-get", f'echo "apt-get $*" >> {log}\n'
                  f'case "$*" in *"-s autoremove"*) if [ -e {marked} ]; then L="{rest}"; else L="{removable}"; fi; '
                  f'for p in $L; do echo "Remv $p [1]"; done;; esac')
        self.fake("systemd-run", 'shift $(($# - 2)); sh "$2"')  # Einheit sofort im Vordergrund ausführen
        self.fake("uname", 'echo 6.12.119+rpt-rpi-v8')
        res = subprocess.run(["sh", str(HOST_DIR / "host-inner.sh"), "apply", "all"], env=self.env(),
                             capture_output=True, text=True, timeout=30)
        self.assertIn("started=1", res.stdout, res.stderr)
        return log.read_text(), (self.root / "var/lib/systempflege/apt.log").read_text()

    def test_autoremove_runs_for_harmless_packages(self):
        calls, log = self.run_apply("libfoo1 linux-image-6.12.87+rpt-rpi-v8")
        self.assertIn("apt-get -y autoremove --purge", calls)
        self.assertIn("entferne überflüssige Pakete: libfoo1 linux-image-6.12.87+rpt-rpi-v8", log)
        self.assertIn("apt-get clean", calls)

    def test_protected_kept_rest_removed(self):
        for protected in ("raspi-config", "linux-image-6.12.119+rpt-rpi-v8", "docker-ce", "pve-manager", "chromium-sandbox"):
            with self.subTest(protected):
                calls, log = self.run_apply(f"libfoo1 {protected}")
                self.assertIn(f"apt-mark manual {protected}", calls)
                self.assertIn(f"behalte {protected}", log)
                # Danach ist das geschützte Paket nicht mehr entfernbar: der Nachbau meldet nur noch libfoo1
                self.assertIn("apt-get -y autoremove --purge", calls)

    def test_only_protected_nothing_removed(self):
        calls, log = self.run_apply("raspi-config", after_mark="")
        self.assertIn("apt-mark manual raspi-config", calls)
        self.assertNotIn("autoremove --purge", calls)

    def test_root_lv_grown(self):
        log = Path(self.tmp.name) / "lvm.txt"
        self.fake("findmnt", 'echo /dev/mapper/ubuntu--vg-ubuntu--lv')
        self.fake("lvs", 'echo "  ubuntu-vg"')
        self.fake("vgs", 'echo "  18253611008"')
        self.fake("lvextend", f'echo "lvextend $*" >> {log}')
        info = self.run_collect_env()
        self.assertEqual(log.read_text().strip(), "lvextend -r -l +100%FREE /dev/mapper/ubuntu--vg-ubuntu--lv")
        self.assertEqual(info["grown"], "18253611008")

    def test_root_not_lvm_or_full(self):
        log = Path(self.tmp.name) / "lvm.txt"
        self.fake("lvextend", f'echo "lvextend $*" >> {log}')
        self.fake("findmnt", 'echo /dev/mmcblk0p2')
        self.run_collect_env()
        self.fake("findmnt", 'echo /dev/mapper/vg-root')
        self.fake("lvs", 'echo vg')
        self.fake("vgs", 'echo 4194304')  # 4 MB frei: nichts tun
        self.run_collect_env()
        self.assertFalse(log.exists())

    def test_thin_pool_vg_untouched(self):
        log = Path(self.tmp.name) / "lvm.txt"
        self.fake("findmnt", 'echo /dev/mapper/pve-root')
        self.fake("lvs", 'case "$*" in *lv_attr*) echo "  twi-aotz--"; echo "  -wi-ao----";; *) echo pve;; esac')
        self.fake("vgs", 'echo 18253611008')
        self.fake("lvextend", f'echo "lvextend $*" >> {log}')
        self.run_collect_env()
        self.assertFalse(log.exists(), "Proxmox-Reserve bleibt frei")

    def run_collect_env(self):
        res = subprocess.run(["sh", str(HOST_DIR / "host-inner.sh"), "collect"], env=self.env(),
                             capture_output=True, text=True, timeout=30)
        return parse(res.stdout)
