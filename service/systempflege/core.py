"""Ablaufsteuerung: Zustand, Zeitplan, Aufgaben und Nachkontrollen."""
import copy
import json
import os
import re
import threading
import time
import urllib.parse
from datetime import datetime, timedelta
from pathlib import Path

from .checks import check, target_address
from .hostinfo import HostError, summarize
from .remote import SshRunner, script_sha
from .maintenance import Checker, os_support
from .proxmox import Proxmox
from .portainer import PRUNE_TIMEOUT, ApiError, Portainer
from .scan import DOCKER_TYPES, HELPER, Scanner
from .updater import UpdateFailed, Updater

# DNS-Container zuletzt: während sie neu starten, können andere Hosts keine Namen auflösen
DNS_IMAGE = re.compile(r"pihole|unbound|adguard|dnsmasq|coredns|bind9|technitium", re.I)

OS_POLICIES = ("manual", "security", "all")
RESTART_POLICIES = ("notify", "auto")
WATCH_POLICIES = ("always", "unless-stopped", "on-failure")
CHECK_FAILS = 3  # Fehlversuche in Folge, bevor ein Prüfziel als Störung gilt
CHECK_GONE_AFTER = 3600  # so lange muss der Container fehlen, bevor seine Prüfung entfällt
STARTUP_GRACE = 600  # Sekunden nach einem Host-Neustart, in denen Prüfziele noch hochfahren dürfen
LOG_DAYS = 14       # Protokoll
FAILURE_DAYS = 7    # Fehlerliste
DAY, WEEK = 86400, 7 * 86400


class Core:
    def __init__(self, options, data_dir="/data", sleep=time.sleep, clock=time.time, now=datetime.now):
        self.opt = options
        self.data = Path(data_dir)
        self.sleep, self.clock, self.now = sleep, clock, now
        # Auch der Dienst selbst startet oft gerade nach einem Neustart seines Hosts
        self.quiet_until = clock() + STARTUP_GRACE
        self.save_lock = threading.Lock()
        self.install_lock = threading.Lock()
        self.lock = threading.RLock()
        self.work = threading.Lock()
        self.state = {"hosts": {}, "policies": {}, "checks": {}, "maintenance": {}, "maintained": 0,
                      "scanned": 0, "pruned": 0, "night_done": "", "job": None, "busy": None, "log": [],
                      "watchdog": {}, "error": None}
        try:
            saved = json.loads((self.data / "state.json").read_text())
            self.state.update(saved, busy=None)
        except (OSError, ValueError):
            pass
        self.p = Portainer(options.get("portainer_url", ""), options.get("portainer_token", ""),
                           options.get("verify_ssl", True))
        # Betriebssystem-Zugang je Host nur per SSH (config "hosts": {"Name": {"ssh": "adresse"}})
        key = options.get("ssh_key", str(self.data / "ssh" / "id_ed25519"))
        self.ssh = options.get("ssh_runner") or (SshRunner(key, self.data / "ssh" / "known_hosts")
                                                 if Path(key).exists() else None)
        for name in self.ssh_hosts():
            self.state["hosts"].setdefault(name, {"name": name})
        # Proxmox-API (nur lesen): config "proxmox": {"host": "Proxmox", "url": "https://…:8006"}, Token aus PROXMOX_TOKEN
        pve = self.opt.get("proxmox") or {}
        self.pve_host = pve.get("host")
        url = pve.get("url") or (f"https://{self.ssh_hosts()[self.pve_host]}:8006" if self.pve_host in self.ssh_hosts() else None)
        self.pve = options.get("proxmox_api") or (Proxmox(url, options["proxmox_token"], pve.get("verify_ssl", False))
                                                  if url and options.get("proxmox_token") else None)

    # --- Grundlagen ----------------------------------------------------
    @property
    def configured(self):
        return bool(self.opt.get("portainer_url") and self.opt.get("portainer_token"))

    def log(self, text):
        print(self.now().strftime("%H:%M:%S"), text, flush=True)
        with self.lock:
            self.state["log"] = (self.state["log"] + [{"t": self.clock(), "text": text}])[-300:]

    def save(self):
        # Eigene Sperre: mehrere Anfragen gleichzeitig dürfen sich die temporäre Datei nicht teilen
        with self.save_lock:
            with self.lock:
                text = json.dumps(self.state)
            tmp = self.data / "state.tmp"
            tmp.write_text(text)
            os.replace(tmp, self.data / "state.json")

    def host(self, name):
        with self.lock:
            return self.state["hosts"].setdefault(name, {"name": name})

    def policy(self, name):
        with self.lock:
            pol = self.state["policies"].setdefault(name, {})
            pol.setdefault("os_updates", "manual")
            pol.setdefault("restart", "notify")
            return dict(pol)

    def set_policy(self, name, os_updates=None, restart=None):
        if os_updates is not None and os_updates not in OS_POLICIES:
            raise ValueError("os_updates")
        if restart is not None and restart not in RESTART_POLICIES:
            raise ValueError("restart")
        with self.lock:
            if name not in self.state["hosts"]:
                raise KeyError(name)
            pol = self.state["policies"].setdefault(name, {})
            if os_updates is not None:
                pol["os_updates"] = os_updates
            if restart is not None:
                pol["restart"] = restart
        self.log(f"{name}: Regeln geändert ({self.policy(name)})")
        self.save()

    def start(self, label, func, *args):
        """Hintergrundaufgabe; False, wenn schon eine läuft."""
        if not self.configured or not self.work.acquire(blocking=False):
            return False
        with self.lock:
            self.state["busy"] = label

        def run():
            try:
                func(*args)
            except Exception as err:  # eine Aufgabe darf den Dienst nie beenden
                self.log(f"Fehler in „{label}“: {err}")
            finally:
                with self.lock:
                    self.state["busy"] = None
                self.save()
                self.work.release()
        threading.Thread(target=run, daemon=True).start()
        return True

    def endpoints(self):
        return {e["Name"]: e["Id"] for e in self.p.endpoints() if e.get("Type") in DOCKER_TYPES}

    # --- Zugang zum Host: nur per SSH ---------------------------------------
    def ssh_hosts(self):
        return {n: c["ssh"] for n, c in (self.opt.get("hosts") or {}).items() if isinstance(c, dict) and c.get("ssh")}

    def reachable(self, name):
        """Kann der Dienst diesen Host gerade erreichen (für Betriebssystem-Aufgaben)?"""
        if not (self.ssh and name in self.ssh_hosts()):
            return False
        return self.host(name).get("online", True)

    def host_run(self, name, mode, arg="", timeout=300):
        address = self.ssh_hosts().get(name) if self.ssh else None
        if address:
            h = self.host(name)
            with self.install_lock:  # Messung und Zyklus laufen parallel: nur einmal einspielen
                if h.get("script_sha") != script_sha():
                    self.ssh.install_script(address)
                    with self.lock:
                        h["script_sha"] = script_sha()
                    self.log(f"{name}: Host-Skript aktualisiert")
            return self.ssh.run(address, mode, arg, timeout=timeout)
        raise HostError("kein SSH-Zugang eingerichtet")

    # --- Container -----------------------------------------------------
    def scan_containers(self):
        try:
            hosts = Scanner(self.p, self.opt.get("exclude") or []).run()
        except ApiError as err:
            with self.lock:
                self.state["error"] = f"Portainer: {err}"
            self.log(f"Portainer nicht abfragbar: {err}")
            return
        with self.lock:
            self.state["error"] = None
            self.state["scanned"] = self.clock()
            for h in hosts:
                entry = self.state["hosts"].setdefault(h["name"], {"name": h["name"]})
                entry.update(ep=h["id"], online=h["online"], error=h["error"])
                if h["online"]:
                    entry["containers"] = h["containers"]
                    entry["images_unused"] = h.get("images_unused")
        self.log(f"Container geprüft: {len(self._containers('update'))} Updates")

    def _containers(self, status=None):
        with self.lock:
            return [dict(c, host=n) for n, h in self.state["hosts"].items() for c in h.get("containers", [])
                    if status is None or c["status"] == status]

    def select(self, targets):
        wanted = {(str(h), str(n)) for h, n in targets}
        order = {"portainer": 0, "agent": 1}
        found = [c for c in self._containers("update")
                 if (c["host"], c["name"]) in wanted and c["running"] and not c["excluded"]]
        return sorted(found, key=lambda c: (order.get(c["kind"], 2), c["host"], c["name"]))

    def update_containers(self, containers):
        """Container aktualisieren: Portainer und Agenten zuerst und einzeln, danach alle Hosts parallel
        (auf einem Host nacheinander), DNS-Container zum Schluss, damit die anderen beim Laden Namen auflösen."""
        with self.lock:
            self.state["progress"] = {f"{c['host']}/{c['name']}": 0 for c in containers}
        self._progress_text()
        try:
            first = [c for c in containers if c["kind"] in ("portainer", "agent")]
            dns = [c for c in containers if c not in first and DNS_IMAGE.search(c.get("image") or "")]
            rest = [c for c in containers if c not in first and c not in dns]
            for c in first:
                if not self._update_one(c):
                    self.log("Abbruch der restlichen Updates")
                    return
            by_host = {}
            for c in rest:
                by_host.setdefault(c["host"], []).append(c)
            threads = [threading.Thread(target=lambda items=items: [self._update_one(c) for c in items], daemon=True)
                       for items in by_host.values()]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            for c in dns:
                self._update_one(c)
        finally:
            with self.lock:
                self.state["progress"], self.state["progress_total"] = {}, None
            self.scan_containers()

    def _update_one(self, c):
        label, key = f"{c['name']} ({c['host']})", f"{c['host']}/{c['name']}"

        def progress(pct):
            with self.lock:
                if self.state.get("progress", {}).get(key, 0) < pct:
                    self.state["progress"][key] = pct
            self._progress_text()
        updater = Updater(self.p, lambda t: self.log(f"{label}: {t}"), self._portainer_backup, sleep=self.sleep,
                          progress=progress)
        try:
            replaced = updater.update(c["ep"], c["name"], c["kind"])
            self.log(f"{label}: " + ("aktualisiert und läuft" if replaced else "war schon aktuell"))
            self._resolve(f"update:{c['host']}/{c['name']}")
            return True
        except UpdateFailed as err:
            self._fail(f"{label}: Update fehlgeschlagen – {err}", f"update:{c['host']}/{c['name']}")
            return False
        finally:
            progress(100)

    def _progress_text(self):
        """Gesamtfortschritt und laufende Container in „busy“ (fertige und fehlgeschlagene zählen voll)."""
        with self.lock:
            prog = self.state.get("progress") or {}
            if not prog:
                return
            total = round(sum(prog.values()) / len(prog))
            running = [k.split("/", 1)[1] + f" ({k.split('/', 1)[0]})" for k, v in prog.items() if 0 < v < 100]
            done = sum(1 for v in prog.values() if v >= 100)
            self.state["progress_total"] = total
            self.state["busy"] = (f"Container-Updates {total} %, {done} von {len(prog)} fertig"
                                  + (": " + ", ".join(f"Aktualisiere {r}" for r in running) if running else ""))

    def _portainer_backup(self, content):
        if not content:
            raise UpdateFailed("Portainer-Sicherung ist leer")
        folder = self.data / "portainer-sicherung"
        folder.mkdir(mode=0o700, exist_ok=True)
        path = folder / f"portainer-{self.now():%Y%m%d-%H%M%S}.tar.gz"
        path.touch(mode=0o600)
        path.write_bytes(content)
        for old in sorted(folder.glob("portainer-*.tar.gz"))[:-3]:
            old.unlink()

    def _fail(self, text, key=None):
        """Fehler merken. key: wofür (z. B. "os:<host>"), damit ein späterer Erfolg ihn wieder entfernt."""
        self.log(text)
        with self.lock:
            entry = {"t": self.clock(), "text": text}
            if key:
                entry["key"] = key
            self.state["failures"] = (self.state.get("failures", []) + [entry])[-20:]

    def _resolve(self, key):
        """Die Aufgabe hat inzwischen geklappt: frühere Fehler dazu sind erledigt."""
        with self.lock:
            self.state["failures"] = [f for f in self.state.get("failures", []) if f.get("key") != key]

    def prune_log(self):
        """Alte Protokolleinträge (14 Tage) und Fehler (7 Tage) entfernen."""
        now = self.clock()
        with self.lock:
            self.state["log"] = [x for x in self.state["log"] if now - x["t"] < LOG_DAYS * DAY]
            self.state["failures"] = [f for f in self.state.get("failures", []) if now - f["t"] < FAILURE_DAYS * DAY]

    def clear_log(self):
        with self.lock:
            self.state["log"], self.state["failures"] = [], []
        self.log("Protokoll geleert")
        self.save()

    # --- Watchdog ------------------------------------------------------
    def _mark_oom(self, host, cname):
        with self.lock:
            for c in self.state["hosts"].get(host, {}).get("containers", []):
                if c["name"] == cname and not c.get("oom"):
                    c["oom"] = True
                    self.log(f"{cname} ({host}) wurde wegen Speichermangel beendet")

    def watchdog(self):
        """Startet Container neu, die laufen sollten. Nicht während Updates oder Neustarts."""
        if self.work.locked():
            return
        try:
            eps = self.endpoints()
        except ApiError as err:
            self.log(f"Watchdog: Portainer nicht erreichbar: {err}")
            return
        found = {}
        for name, ep in eps.items():
            try:
                items = self.p.containers(ep)
            except ApiError:
                continue
            for item in items:
                cname = item["Names"][0].lstrip("/")
                if item.get("State") == "running" or cname.startswith(HELPER):
                    continue
                try:
                    info = self.p.inspect(ep, item["Id"])
                except ApiError:
                    continue
                if info["State"].get("OOMKilled"):
                    self._mark_oom(name, cname)
                policy = info["HostConfig"]["RestartPolicy"]["Name"]
                if policy not in WATCH_POLICIES or cname in (self.opt.get("exclude") or []):
                    continue
                if policy == "on-failure" and info["State"].get("ExitCode") == 0:
                    continue
                found[f"{name}/{cname}"] = (ep, item["Id"], name, cname)
        for key, (ep, cid, host, cname) in found.items():
            try:
                self.p.docker(ep, "POST", f"/containers/{cid}/start")
                self.log(f"Watchdog: {cname} ({host}) neu gestartet")
            except ApiError as err:
                self.log(f"Watchdog: {cname} ({host}) startet nicht: {err}")
        if found:
            self.sleep(60)
        still = {}
        for key, (ep, cid, host, cname) in found.items():
            try:
                state = self.p.inspect(ep, cid)["State"]
                ok = state.get("Running") and not state.get("Restarting")
            except ApiError:
                ok = False
            if not ok:
                still[key] = {"host": host, "name": cname, "since": self.state["watchdog"].get(key, {}).get("since", self.clock())}
        with self.lock:
            self.state["watchdog"] = still
        for key in still:
            self.log(f"Watchdog: {key} bleibt gestört")

    # --- Betriebssystem ------------------------------------------------
    def collect(self, name, mode="collect", refresh=False):
        h = self.host(name)
        if not (self.ssh and name in self.ssh_hosts()):
            return None
        try:
            info = summarize(self.host_run(name, mode, "refresh" if refresh else "", timeout=600))
        except HostError as err:
            with self.lock:
                h["system_error"] = str(err)
                if "ep" not in h:
                    h["online"] = False
            return None
        if info.get("grown_bytes"):
            self.log(f"{name}: / um {info['grown_bytes'] / 1073741824:.1f} GB vergrößert (freier Platz der Volume-Gruppe)")
        if info.get("grow_error"):
            self.log(f"{name}: / vergrößern fehlgeschlagen: {info['grow_error']}")
        with self.lock:
            h.pop("system_error", None)
            h["access"] = "ssh"
            if "ep" not in h:
                h["online"] = True
            if mode == "metrics":
                h.setdefault("system", {}).update({k: v for k, v in info.items() if k != "packages"})
            else:
                h["system"] = info
            h["system_time"] = self.clock()
            if refresh:
                h["refreshed"] = self.clock()
        return info

    def collect_all(self, mode="collect"):
        with self.lock:
            names = [n for n in self.state["hosts"] if self.ssh and n in self.ssh_hosts()]
        for name in names:
            h = self.host(name)
            refresh = mode == "collect" and self.clock() - h.get("refreshed", 0) > 20 * 3600
            self.collect(name, mode, refresh)

    def collect_proxmox(self):
        """VMs und Speicher des Proxmox-Hosts über die API."""
        if not (self.pve and self.pve_host):
            return
        h = self.host(self.pve_host)
        try:
            data = self.pve.overview()
        except ApiError as err:
            with self.lock:
                h["pve_error"] = str(err)
            return
        with self.lock:
            h.pop("pve_error", None)
            h["vms"], h["storage"], h["pve_time"] = data["vms"], data["storage"], self.clock()

    def os_update(self, name, kind):
        """kind: security oder all. Wartet, bis apt fertig ist."""
        self.log(f"{name}: Betriebssystem-Update ({'Sicherheit' if kind == 'security' else 'alle Pakete'}) beginnt")
        try:
            res = self.host_run(name, "apply", kind, timeout=600)
        except HostError as err:
            return self._os_result(name, False, f"nicht gestartet – {err}")
        if res.get("nothing"):
            return self._os_result(name, True, "keine passenden Updates")
        if not res.get("started"):
            return self._os_result(name, False, f"nicht gestartet – {res.get('error', 'unbekannt')}")
        with self.lock:
            self.state["job"] = {"type": "os", "host": name, "kind": kind, "started": self.clock()}
        self.save()
        return self._wait_os(name)

    def _wait_os(self, name, limit=3600):
        job = self.state["job"]
        end = job["started"] + limit
        while self.clock() < end:
            self.sleep(15)
            try:
                info = self.host_run(name, "status", timeout=120)
            except HostError:
                continue  # Docker oder Agent starten gerade neu
            # apply löscht apt.rc vor dem Start: liegt es wieder da, ist dieser Lauf fertig
            if "apt_running" not in info and info.get("apt_rc"):
                rc = info["apt_rc"]
                with self.lock:
                    self.state["job"] = None
                self.collect(name)
                if rc == "0":
                    return self._os_result(name, True, "fertig")
                return self._os_result(name, False, f"Fehler {rc}: " + " | ".join(info.get("log", [])[-3:]))
        with self.lock:
            self.state["job"] = None
        return self._os_result(name, False, f"nach {limit // 60} Minuten nicht fertig")

    def _os_result(self, name, ok, text):
        with self.lock:
            self.host(name)["os_update"] = {"t": self.clock(), "ok": ok, "text": text}
        if ok:
            self.log(f"{name}: Betriebssystem-Update {text}")
            self._resolve(f"os:{name}")
        else:
            self._fail(f"{name}: Betriebssystem-Update {text}", f"os:{name}")
        return ok

    def restart_host(self, name):
        h = self.host(name)
        before = self.collect(name, "metrics")
        if not before:
            self._fail(f"{name}: vor dem Neustart nicht erreichbar", f"restart:{name}")
            return False
        expected = sorted({c["name"] for c in h.get("containers", [])
                           if c["running"] and c.get("restart_policy") in WATCH_POLICIES})
        # Alles, was vor dem Neustart lief, auch Container ohne Neustart-Regel: die startet Docker nicht von selbst
        try:
            running = sorted(self._running(h["ep"])) if "ep" in h else []
        except ApiError:
            running = sorted({c["name"] for c in h.get("containers", []) if c["running"]})
        with self.lock:
            self.state["job"] = {"type": "restart", "host": name, "started": self.clock(),
                                 "boot_id": before["boot_id"], "expected": expected, "running": running}
        self.save()
        try:
            res = self.host_run(name, "restart", timeout=120)
        except HostError as err:
            # Der Host kann schon herunterfahren, bevor die Antwort gelesen ist: die Nachkontrolle entscheidet
            self.log(f"{name}: Antwort beim Auslösen verloren ({err}), prüfe trotzdem")
            res = {"started": "?"}
        if not res.get("started"):
            with self.lock:
                self.state["job"] = None
            self._fail(f"{name}: Neustart nicht ausgelöst – {res.get('error', '')}", f"restart:{name}")
            return False
        self.log(f"{name}: Neustart ausgelöst, warte auf Rückkehr")
        return self._verify_restart(name)

    def _verify_restart(self, name, limit=900):
        job = self.state["job"]
        h = self.host(name)
        end, back = job["started"] + limit, None
        while self.clock() < end and back is None:
            self.sleep(20)
            try:
                if "ep" in h:  # Docker-Host: Endpoint-Id kann sich nach dem Neustart nicht ändern, aber prüfen
                    ep = self.endpoints().get(name)
                    if ep is not None:
                        with self.lock:
                            h["ep"] = ep
                info = summarize(self.host_run(name, "metrics", timeout=120))
                if info.get("boot_id") and info["boot_id"] != job["boot_id"]:
                    back = self.clock()
            except (ApiError, HostError):
                continue
        if back is None:
            return self._restart_result(name, False, "nach 15 Minuten nicht neu gestartet zurück")
        self.log(f"{name}: wieder erreichbar nach {int(back - job['started'])} s, prüfe Container")
        has_docker = "ep" in h
        missing = job["expected"] if has_docker else []
        end = self.clock() + 300
        while self.clock() < end and missing:
            try:
                listed = self.p.containers(h["ep"])
                running = {c["Names"][0].lstrip("/") for c in listed if c.get("State") == "running"}
                # Ein inzwischen gelöschter Container kann nicht fehlen
                exists = {c["Names"][0].lstrip("/") for c in listed}
                missing = [c for c in job["expected"] if c in exists and c not in running]
            except ApiError:
                pass
            if missing:
                self.sleep(15)
        took = int(self.clock() - job["started"])
        # Container ohne Neustart-Regel, die vorher liefen, wieder starten
        started, failed = [], []
        try:
            now = self._running(h["ep"]) if has_docker else set(job.get("running", []))
            for cname in [c for c in job.get("running", []) if c not in now and c not in job["expected"]]:
                try:
                    self.p.docker(h["ep"], "POST", f"/containers/{urllib.parse.quote(cname)}/start")
                    started.append(cname)
                except ApiError as err:
                    failed.append(cname)
                    self.log(f"{name}: {cname} startet nicht: {err}")
            if started:
                self.sleep(10)
                now = self._running(h["ep"])
                failed += [c for c in started if c not in now]
                started = [c for c in started if c in now]
        except ApiError as err:
            self.log(f"{name}: Container ohne Neustart-Regel nicht geprüft: {err}")
        missing = missing + failed
        if missing:
            return self._restart_result(name, False, "nicht wieder gestartet: " + ", ".join(missing))
        text = f"sauber zurück nach {took} s"
        if started:
            text += "; ohne Neustart-Regel, von der Systempflege gestartet: " + ", ".join(started)
        return self._restart_result(name, True, text)

    def _running(self, ep):
        return {c["Names"][0].lstrip("/") for c in self.p.containers(ep)
                if c.get("State") == "running" and not c["Names"][0].lstrip("/").startswith(HELPER)}

    def _restart_result(self, name, ok, text):
        h = self.host(name)
        with self.lock:
            self.state["job"] = None
            self.quiet_until = max(self.quiet_until, self.clock() + STARTUP_GRACE)
            stats = h.setdefault("restarts", {"ok": 0, "failed": 0})
            stats["ok" if ok else "failed"] += 1
            stats["last"] = {"t": self.clock(), "ok": ok, "text": text}
        if ok:
            self.log(f"{name}: Neustart erfolgreich – {text}")
            self._resolve(f"restart:{name}")
        else:
            self._fail(f"{name}: Neustart PROBLEM – {text}", f"restart:{name}")
        self.collect(name)
        self.scan_containers()
        return ok

    def resume(self):
        """Nach eigenem Neustart eine unterbrochene Aufgabe fortsetzen."""
        job = self.state.get("job")
        if not job:
            return
        self.log(f"Setze unterbrochene Aufgabe fort: {job['type']} auf {job['host']}")
        if job["type"] == "os":
            self.start("Warte auf OS-Update", self._wait_os, job["host"])
        elif job["type"] == "restart":
            self.start("Prüfe Neustart", self._verify_restart, job["host"])

    # --- Nacht, Pflege, Aufräumen ----------------------------------------
    def night(self):
        """Automatische Updates und Neustarts laut Regeln je Host."""
        with self.lock:
            names = sorted(self.state["hosts"])
        names = [n for n in names if self.reachable(n)]
        for name in names:
            pol, pkgs = self.policy(name), (self.host(name).get("system") or {}).get("packages") or {}
            if pol["os_updates"] == "all" and pkgs.get("count"):
                self.os_update(name, "all")
            elif pol["os_updates"] == "security" and pkgs.get("security"):
                self.os_update(name, "security")
        for name in names:
            pkgs = (self.host(name).get("system") or {}).get("packages") or {}
            if self.policy(name)["restart"] == "auto" and pkgs.get("restart_needed"):
                if not self.restart_host(name):
                    self.log("Weitere automatische Neustarts heute abgebrochen")
                    break

    def check_maintenance(self):
        checker = Checker(self.opt.get("max_age_months", 12), self.opt.get("github_token"))
        images, result = {}, {}
        for c in self._containers():
            if c["key"] and c["status"] != "eigen":
                images.setdefault((c["key"], c["tag"]), c["source"])
        with self.lock:
            old = dict(self.state["maintenance"])
        for (key, tag), source in sorted(images.items()):
            found = checker.check(key, tag, source)
            if not found["complete"] and found["level"] != "ungepflegt" and found["image"] in old:
                found = old[found["image"]]
            result[found["image"]] = found
        with self.lock:
            hosts = list(self.state["hosts"].values())
        for h in hosts:
            sysinfo = h.get("system") or {}
            support = os_support(sysinfo.get("os_id"), sysinfo.get("os_version"))
            if support is not None:
                with self.lock:
                    h["os_support"] = support
        with self.lock:
            self.state["maintenance"], self.state["maintained"] = result, self.clock()
        bad = sum(1 for v in result.values() if v["level"] == "ungepflegt")
        self.log(f"Pflege-Check fertig: {bad} von {len(result)} Images ungepflegt")

    def prune(self, everything=False):
        """Ungenutzte Images entfernen. Nachts nur ältere als 24 h, von Hand (everything) alle."""
        wanted = {"dangling": ["false"]} if everything else {"dangling": ["false"], "until": ["24h"]}
        filters = urllib.parse.quote(json.dumps(wanted))
        with self.lock:
            eps = [(n, h["ep"]) for n, h in self.state["hosts"].items() if h.get("online") and "ep" in h]
        for name, ep in eps:
            try:
                res = self.p.docker(ep, "POST", f"/images/prune?filters={filters}", timeout=PRUNE_TIMEOUT) or {}
                freed = (res.get("SpaceReclaimed") or 0) // 1048576
                self.log(f"{name}: ungenutzte Images entfernt, {freed} MB frei")
            except ApiError as err:
                self.log(f"{name}: Aufräumen fehlgeschlagen: {err}")
        with self.lock:
            self.state["pruned"] = self.clock()
        self.scan_containers()  # Anzahl alter Images neu zählen

    def run_checks(self):
        result = {}
        before = self.state.get("checks") or {}
        for item in self.opt.get("checks") or []:
            r = dict(check(item), type=item.get("type", "http"), target=item["target"])
            r["fails"] = 0 if r["ok"] else (before.get(item["name"]) or {}).get("fails", 0) + 1
            owner = self._check_owner(item)
            if owner:
                r["stack"] = owner["stack"]
                r["paused"] = not r["ok"] and self._stack_stopped(owner)
            result[item["name"]] = r
        with self.lock:
            self.state["checks"] = result
        self._drop_deleted_checks(result)

    def _drop_deleted_checks(self, result):
        """Prüfungen von Diensten, deren Container gelöscht wurde (Stack existiert auch nicht mehr), entfernen.
        Erst nach einer Stunde ohne Container, damit ein Neuaufbau des Stacks nichts löscht."""
        now, gone = self.clock(), []
        with self.lock:
            since = self.state.setdefault("check_gone", {})
        owners = {i["name"]: self._check_owner(i) for i in self.opt.get("checks") or []}
        for name, r in result.items():
            owner = owners.get(name)
            if r["ok"] or not owner or not owner.get("host") or self.work.locked() \
                    or not self._containers_deleted(owner):
                since.pop(name, None)
                continue
            since.setdefault(name, now)
            if now - since[name] >= CHECK_GONE_AFTER:
                gone.append(name)
        if not gone:
            return
        try:
            stacks = {s.get("Name") for s in self.p.stacks() or []}
        except ApiError:
            return  # ohne Stack-Liste nichts löschen
        gone = [n for n in gone if owners[n]["stack"] not in stacks]
        if not gone:
            return
        cfg = self.data / "config.json"
        try:
            data = json.loads(cfg.read_text())
        except (OSError, ValueError):
            data = None
        for name in gone:
            self.opt["checks"] = [i for i in self.opt.get("checks") or [] if i["name"] != name]
            if data is not None:
                data["checks"] = [i for i in data.get("checks") or [] if i["name"] != name]
            with self.lock:
                self.state["checks"].pop(name, None)
                self.state.get("check_owner", {}).pop(name, None)
                since.pop(name, None)
            self.log(f"Prüfung {name} entfernt: {owners[name]['stack']} ({owners[name]['host']}) wurde gelöscht")
        if data is not None:
            tmp = cfg.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False))
            tmp.replace(cfg)
        self.save()

    def _containers_deleted(self, owner):
        with self.lock:
            h = self.state["hosts"].get(owner["host"]) or {}
            if not h.get("online") or "containers" not in h:
                return False
            return not any(owner["stack"] in (c.get("stack"), c["name"]) for c in h["containers"])

    def _check_owner(self, item):
        """Zu welchem Stack (oder Container) gehört der geprüfte Dienst? Fest eingetragen oder gelernt."""
        with self.lock:
            hosts = self.state["hosts"]
            learned = self.state.setdefault("check_owner", {})
            if item.get("stack"):
                return {"host": item.get("host"), "stack": item["stack"]}
            ip, port = target_address(item)
            host = next((n for n, a in self.ssh_hosts().items() if a.rpartition("@")[2] == ip), None)
            if host and port:
                for c in (hosts.get(host) or {}).get("containers", []):
                    if port in (c.get("ports") or []):
                        learned[item["name"]] = {"host": host, "stack": c.get("stack") or c["name"]}
            return learned.get(item["name"])

    def _stack_stopped(self, owner):
        """Absichtlich gestoppt: kein Container des Stacks läuft, und keiner ist abgestürzt
        (Stack in Portainer gestoppt, Container entfernt oder per docker stop beendet)."""
        with self.lock:
            hosts = [h for n, h in self.state["hosts"].items() if owner.get("host") in (None, n)]
            if not hosts or not all(h.get("online") for h in hosts):
                return False
            mine = [c for h in hosts for c in h.get("containers", []) if owner["stack"] in (c.get("stack"), c["name"])]
        return not any(c.get("running") for c in mine) and \
            all(c.get("state") in ("exited", "created") and c.get("exit_code") in (0, 137, 143, None) for c in mine)

    # --- Zeitplan ------------------------------------------------------
    def due(self, key, every):
        with self.lock:
            last = self.state.setdefault("timers", {}).get(key, 0)
            if self.clock() - last >= every:
                self.state["timers"][key] = self.clock()
                return True
        return False

    def tick(self):
        """Wird jede Minute aufgerufen."""
        if not self.configured:
            return
        self.run_checks()
        if self.due("prune_log", DAY):
            self.prune_log()
        if self.due("watchdog", 300):
            self.watchdog()
        if self.due("metrics", self.opt.get("metrics_minutes", 10) * 60):
            threading.Thread(target=self.collect_all, args=("metrics",), daemon=True).start()
            threading.Thread(target=self.collect_proxmox, daemon=True).start()
        now = self.now()
        start = datetime.strptime(self.opt.get("night", "03:00"), "%H:%M").time()
        in_night = start <= now.time() < (datetime.combine(now.date(), start) + timedelta(hours=2)).time()
        today = now.strftime("%Y-%m-%d")
        if in_night and self.state.get("night_done") != today:
            if self.start("Nächtliche Wartung", self._nightly):
                with self.lock:
                    self.state["night_done"] = today
            return
        if self.due("scan", self.opt.get("scan_hours", 6) * 3600):
            self.start("Prüfe Container und Systeme", self._cycle)

    def _cycle(self):
        self.scan_containers()
        self.collect_all("collect")
        self.collect_proxmox()
        if self.clock() - self.state.get("maintained", 0) >= WEEK:
            self.check_maintenance()

    def _nightly(self):
        self._cycle()
        self.night()
        if self.clock() - self.state.get("pruned", 0) > DAY / 2:  # jede Nacht
            self.prune()

    def loop(self):
        self.resume()
        while True:
            try:
                self.tick()
            except Exception as err:
                self.log(f"Zeitplan-Fehler: {err}")
            self.sleep(60)

    # --- Zustand für API -------------------------------------------------
    def snapshot(self):
        with self.lock:
            snap = copy.deepcopy(self.state)
        snap.pop("timers", None)
        snap["configured"] = self.configured
        for name, h in snap["hosts"].items():
            h["policy"] = self.policy(name)
        snap["issues"] = self.issues(snap)
        return snap

    def issues(self, snap):
        out = []

        def add(key, level, text, host=None):
            out.append({"key": key, "level": level, "text": text, "host": host})
        names = self.opt.get("names") or {}
        for name, h in snap["hosts"].items():
            label = names.get(name, name)
            if not h.get("online", True):
                add(f"offline:{name}", "error", f"{label} ist nicht erreichbar", name)
            sysinfo = h.get("system") or {}
            pkgs = sysinfo.get("packages") or {}
            if pkgs.get("restart_needed"):
                add(f"restart:{name}", "warning", f"{label} braucht einen Neustart", name)
            if pkgs.get("security"):
                add(f"security:{name}", "warning", f"{label}: {pkgs['security']} Sicherheitsupdates offen", name)
            m = sysinfo.get("metrics") or {}
            for d in m.get("disks", []):
                if d["pct"] >= 90:
                    add(f"disk:{name}:{d['mount']}", "error", f"{label}: {d['mount']} zu {d['pct']:.0f} % voll", name)
            for r in m.get("raid", []):
                if not r["ok"]:
                    add(f"raid:{name}:{r['device']}", "error", f"{label}: RAID {r['device']} beschädigt ({r['status']})", name)
            th = m.get("throttle") or {}
            if th.get("undervoltage"):
                add(f"voltage:{name}", "error", f"{label}: Unterspannung erkannt", name)
            if m.get("temp_c") and m["temp_c"] >= 80:
                add(f"temp:{name}", "warning", f"{label}: {m['temp_c']:.0f} °C", name)
            sup = h.get("os_support") or {}
            if sup.get("days_left") is not None and sup["days_left"] < 180:
                add(f"eol:{name}", "error" if sup["days_left"] < 0 else "warning",
                    f"{label}: {sysinfo.get('os')} bekommt ab {sup['eol']} keine Sicherheitsupdates mehr", name)
            if h.get("pve_error"):
                add(f"pve:{name}", "warning", f"{label}: {h['pve_error']}", name)
            for st in h.get("storage", []):
                if st.get("pct") is not None and st["pct"] >= 90:
                    add(f"storage:{name}:{st['name']}", "error", f"{label}: Speicher {st['name']} zu {st['pct']:.0f} % voll", name)
            # VMs mit Autostart sollen laufen; während eines Neustarts und kurz danach starten sie noch
            host_starting = (snap.get("job") or {}).get("host") == name or self.clock() < self.quiet_until
            for vm in h.get("vms", []) if not host_starting and h.get("online", True) else []:
                if vm.get("onboot") and not vm["running"]:
                    add(f"vm:{name}:{vm['vmid']}", "error", f"VM {vm['name']} ({label}) läuft nicht", name)
            for c in h.get("containers", []):
                if c.get("oom"):
                    add(f"oom:{name}:{c['name']}", "error",
                        f"{c['name']} ({label}) wurde wegen Speichermangel beendet", name)
            for c in h.get("containers", []):
                if c.get("running") and c.get("restart_policy") in ("no", "", None) \
                        and c["name"] not in (self.opt.get("exclude") or []):
                    add(f"nopolicy:{name}:{c['name']}", "warning",
                        f"{c['name']} ({label}) hat keine Neustart-Regel und startet nach einem Neustart nicht von selbst", name)
            osu = h.get("os_update") or {}
            if osu and not osu.get("ok"):
                add(f"osfail:{name}", "error", f"{label}: Betriebssystem-Update fehlgeschlagen – {osu.get('text', '')}", name)
            last = (h.get("restarts") or {}).get("last") or {}
            if last and not last.get("ok"):
                add(f"restartfail:{name}", "error", f"{label}: letzter Neustart – {last['text']}", name)
        for key, w in snap.get("watchdog", {}).items():
            add(f"watchdog:{key}", "error", f"{w['name']} ({names.get(w['host'], w['host'])}) läuft nicht und startet nicht", w["host"])
        in_use = {f"{c['key']}:{c['tag']}" for h in snap["hosts"].values() for c in h.get("containers", []) if c.get("key")}
        for image, m in snap.get("maintenance", {}).items():
            if m["level"] == "ungepflegt" and image in in_use:
                text = f"{image.removeprefix('docker.io/').removeprefix('library/')}: {m['reason']}"
                if m.get("successor"):
                    text += f". Alternative: {m['successor']}"
                add(f"unmaintained:{image}", "warning", text)
        # Während eines Host-Neustarts und kurz danach fahren Dienste noch hoch: dann keine Störung melden
        starting = (snap.get("job") or {}).get("type") == "restart" or self.clock() < self.quiet_until
        for name, c in snap.get("checks", {}).items():
            # Erst nach mehreren Fehlversuchen in Folge melden, damit kurze Aussetzer keine Störung auslösen.
            if not c["ok"] and not c.get("paused") and c.get("fails", CHECK_FAILS) >= CHECK_FAILS and not starting:
                add(f"check:{name}", "error", f"{name} antwortet nicht ({c['detail']})")
        return out
