"""Ablaufsteuerung: Prüfungen, Update-Warteschlange und gespeicherter Stand."""
import copy
import json
import os
import threading
import time
from datetime import datetime
from pathlib import Path

from .ha import HomeAssistant
from .maintenance import Checker
from .portainer import ApiError, Portainer
from .scan import Scanner
from .updater import UpdateFailed, Updater

WEEK = 7 * 86400


class Core:
    def __init__(self, options, data_dir="/data"):
        self.opt = options
        self.data = Path(data_dir)
        self.lock = threading.Lock()   # schützt den Stand
        self.work = threading.Lock()   # nur eine Prüfung oder ein Update gleichzeitig
        self.state = {"hosts": [], "scanned": 0, "maintenance": {}, "maintained": 0,
                      "reported": [], "log": [], "busy": None, "error": None}
        try:
            saved = json.loads((self.data / "state.json").read_text())
            self.state.update(saved, busy=None)
        except (OSError, ValueError):
            pass
        self.ha = HomeAssistant(options.get("notify_services") or [], self.log)
        self.p = Portainer(options.get("portainer_url") or "", options.get("portainer_token") or "",
                           options.get("verify_ssl", True))

    @property
    def configured(self):
        return bool(self.opt.get("portainer_url") and self.opt.get("portainer_token"))

    def log(self, text):
        print(datetime.now().strftime("%H:%M:%S"), text, flush=True)
        with self.lock:
            self.state["log"] = (self.state["log"] + [{"t": time.time(), "text": text}])[-200:]

    def snapshot(self):
        with self.lock:
            snap = copy.deepcopy(self.state)
        snap["configured"] = self.configured
        return snap

    def _set(self, **values):
        with self.lock:
            self.state.update(values)

    def _save(self):
        with self.lock:
            text = json.dumps(self.state)
        tmp = self.data / "state.tmp"
        tmp.write_text(text)
        os.replace(tmp, self.data / "state.json")

    def start(self, label, func, *args):
        """Startet eine Aufgabe im Hintergrund. False, wenn schon eine läuft."""
        if not self.configured or not self.work.acquire(blocking=False):
            return False
        self._set(busy=label)

        def run():
            try:
                func(*args)
            except Exception as err:  # Hintergrundaufgabe darf die App nicht beenden
                self.log(f"Fehler: {err}")
            finally:
                try:
                    self._save()
                finally:
                    self._set(busy=None)
                    self.work.release()
        threading.Thread(target=run, daemon=True).start()
        return True

    # --- Prüfungen -----------------------------------------------------
    def scan(self):
        try:
            hosts = Scanner(self.p, self.opt.get("exclude") or []).run()
        except ApiError as err:
            self._set(error=f"Portainer: {err}")
            self.log(f"Portainer nicht abfragbar: {err}")
            return
        self._set(hosts=hosts, scanned=time.time(), error=None)
        updates = self._containers("update")
        self.log(f"Prüfung fertig: {len(updates)} Updates")
        self._sensors()

    def _containers(self, status=None):
        with self.lock:
            return [dict(c, host=h["name"]) for h in self.state["hosts"] for c in h["containers"]
                    if status is None or c["status"] == status]

    def _sensors(self):
        self.ha.sensor("updates", "Container-Updates", "mdi:docker",
                       [f"{c['name']} ({c['host']})" for c in self._containers("update")])
        bad = self._unmaintained()
        self.ha.sensor("ungepflegt", "Ungepflegte Container", "mdi:package-variant-remove",
                       [f"{c['name']} ({c['host']})" for c in self._containers()
                        if f"{c['key']}:{c['tag']}" in bad])

    def _unmaintained(self):
        with self.lock:
            return {k for k, v in self.state["maintenance"].items() if v["level"] == "ungepflegt"}

    def check_maintenance(self):
        checker = Checker(self.opt.get("max_age_months", 12), self.opt.get("github_token"))
        images = {}
        for c in self._containers():
            if c["key"] and c["status"] != "eigen":
                images.setdefault((c["key"], c["tag"]), c["source"])
        if not images:
            return
        with self.lock:
            old = dict(self.state["maintenance"])
        result = {}
        for (key, tag), source in sorted(images.items()):
            found = checker.check(key, tag, source)
            # Bei einer gestörten Abfrage zählt das letzte vollständige Ergebnis
            if not found["complete"] and found["level"] != "ungepflegt" and found["image"] in old:
                found = old[found["image"]]
            result[found["image"]] = found
        self._set(maintenance=result, maintained=time.time())
        bad = self._unmaintained()
        self.log(f"Pflege-Check fertig: {len(bad)} von {len(result)} Images ungepflegt")
        self._report(bad, result)
        self._sensors()

    def _report(self, bad, result):
        """Meldet jedes Image nur einmal, bis es wieder gepflegt oder ersetzt ist."""
        with self.lock:
            reported = set(self.state["reported"]) & bad
        new = sorted(bad - reported)
        if new:
            lines = []
            for image in new:
                item = result[image]
                line = f"• {image.removeprefix('docker.io/').removeprefix('library/')}: {item['reason']}"
                if item["successor"]:
                    line += f". Alternative: {item['successor']}"
                lines.append(line)
            if self.ha.notify("Container nicht mehr gepflegt", "\n".join(lines)):
                reported |= set(new)
        self._set(reported=sorted(reported))

    # --- Updates -------------------------------------------------------
    def select(self, targets):
        """Nur bekannte, laufende Container mit Update; Portainer zuerst, dann Agenten."""
        wanted = {(int(ep), str(name)) for ep, name in targets}
        order = {"portainer": 0, "agent": 1}
        found = [c for c in self._containers("update")
                 if (c["ep"], c["name"]) in wanted and c["running"] and not c["excluded"]]
        return sorted(found, key=lambda c: (order.get(c["kind"], 2), c["host"], c["name"]))

    def update(self, containers):
        failed = []
        for i, c in enumerate(containers):
            label = f"{c['name']} ({c['host']})"
            self._set(busy=f"Aktualisiere {label}, {i + 1} von {len(containers)}")
            self.log(f"{label}: Update beginnt")
            updater = Updater(self.p, lambda text, label=label: self.log(f"{label}: {text}"), self._backup)
            try:
                replaced = updater.update(c["ep"], c["name"], c["kind"])
                self.log(f"{label}: " + ("aktualisiert und läuft" if replaced else "war schon aktuell"))
            except UpdateFailed as err:
                failed.append(f"{label}: {err}")
                self.log(f"{label}: FEHLGESCHLAGEN – {err}")
                if c["kind"] in ("portainer", "agent"):
                    rest = len(containers) - i - 1
                    if rest:
                        self.log(f"Abbruch: {rest} weitere Updates nicht ausgeführt")
                    break
        self._set(busy="Prüfe das Ergebnis")
        self.scan()
        if failed:
            self.ha.notify("Container-Update fehlgeschlagen", "\n".join(failed))

    def _backup(self, content):
        if not content:
            raise UpdateFailed("Portainer-Sicherung ist leer")
        folder = self.data / "portainer-sicherung"
        folder.mkdir(mode=0o700, exist_ok=True)
        path = folder / f"portainer-{datetime.now():%Y%m%d-%H%M%S}.tar.gz"
        path.touch(mode=0o600)
        path.write_bytes(content)
        for old in sorted(folder.glob("portainer-*.tar.gz"))[:-3]:
            old.unlink()

    # --- Zeitplan ------------------------------------------------------
    def cycle(self):
        self.scan()
        with self.lock:
            due = time.time() - self.state["maintained"] >= WEEK and not self.state["error"]
        if due:
            self._set(busy="Pflege-Check läuft")
            self.check_maintenance()

    def schedule(self):
        wait = self.opt.get("scan_hours", 6) * 3600
        while True:
            started = self.start("Prüfe auf Updates", self.cycle)
            time.sleep(wait if started or not self.configured else 300)
