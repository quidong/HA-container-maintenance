"""Aktualisiert Container über einen kurzlebigen Helfer auf dem Zielhost.

Portainer und der Agent können sich nicht selbst ersetzen: Beim Stoppen reißt
die Verbindung ab, über die der Nachfolger angelegt würde. Der Helfer spricht
direkt mit dem Docker-Socket und arbeitet weiter, auch wenn beide kurz weg sind.
"""
import time

from .portainer import ApiError
from .scan import HELPER

HELPER_REPO = "nickfedor/watchtower"
HELPER_TAG = "1.25.1"


class UpdateFailed(Exception):
    pass


# Anteile am Fortschritt eines Container-Updates (Prozent)
PULL_START, PULL_END, HELPER_DONE, VERIFIED = 2, 80, 88, 100


class PullProgress:
    """Rechnet Dockers Meldungen beim Pull in einen Anteil 0…1 um (Laden 70 %, Entpacken 30 %)."""

    def __init__(self):
        self.layers = {}
        self.best = 0.0

    def feed(self, event):
        lid, status = event.get("id"), event.get("status", "")
        if not lid or status.startswith("Pulling from") or status.startswith("Digest") or status.startswith("Status"):
            return self.best
        layer = self.layers.setdefault(lid, {"total": 0, "dl": 0, "ex": 0, "skip": False})
        detail = event.get("progressDetail") or {}
        if status == "Already exists":
            layer["skip"] = True
        elif status == "Downloading" and detail.get("total"):
            layer["total"], layer["dl"] = detail["total"], detail.get("current", 0)
        elif status in ("Verifying Checksum", "Download complete"):
            layer["dl"] = layer["total"]
        elif status == "Extracting" and detail.get("total"):
            layer["total"] = layer["total"] or detail["total"]
            layer["dl"] = layer["total"]
            layer["ex"] = layer["total"] * detail.get("current", 0) / detail["total"]
        elif status == "Pull complete":
            layer["total"] = layer["total"] or 1
            layer["dl"] = layer["ex"] = layer["total"]
        active = [x for x in self.layers.values() if not x["skip"]]
        total = sum(x["total"] for x in active)
        if total:
            done = sum(0.7 * min(x["dl"], x["total"]) + 0.3 * min(x["ex"], x["total"]) for x in active)
            # Neue Schichten mit unbekannter Größe dürfen die Anzeige nicht zurückspringen lassen
            self.best = max(self.best, min(done / total, 1.0))
        return self.best


class Updater:
    def __init__(self, portainer, log, save_backup, sleep=time.sleep, clock=time.monotonic, progress=None):
        self.p = portainer
        self.progress = progress or (lambda pct: None)
        self.log = log
        self.save_backup = save_backup
        self.sleep = sleep
        self.clock = clock

    def update(self, ep, name, kind):
        """True = ersetzt, False = war schon aktuell. Sonst UpdateFailed."""
        try:
            before = self.p.inspect(ep, name)
            if not before["State"].get("Running"):
                raise UpdateFailed("Container läuft nicht")
            self.progress(1)
            if kind == "portainer":
                self.log("Sichere die Portainer-Daten")
                self.save_backup(self.p.backup())
            self._pull(ep, before["Config"]["Image"])
            self.progress(PULL_END)
            self._start_helper(ep, name)
        except ApiError as err:
            raise UpdateFailed(str(err)) from None
        try:
            output = self._wait_helper(ep)
        finally:
            self._remove_helper(ep)
        self.progress(HELPER_DONE)
        replaced = self._verify(ep, name, before, output)
        self.progress(VERIFIED)
        return replaced

    def _pull(self, ep, ref):
        """Neues Image vorab laden, mit Fortschritt; der Helfer tauscht danach nur noch den Container."""
        if "@" in ref:
            return  # feste Version, nichts zu laden
        meter = PullProgress()
        self.log("Lade das neue Image")
        self.progress(PULL_START)
        try:
            self.p.pull_progress(ep, ref, lambda e: self.progress(
                PULL_START + round((PULL_END - PULL_START) * meter.feed(e))))
        except ApiError as err:
            # Der Helfer versucht es selbst noch einmal (z. B. mit eigener Anmeldung an der Registry)
            self.log(f"Image vorab laden fehlgeschlagen ({err}), der Helfer übernimmt")

    def _start_helper(self, ep, name):
        image = f"{HELPER_REPO}:{HELPER_TAG}"
        try:
            self.p.image(ep, image)
        except ApiError as err:
            if err.status != 404:
                raise
            self.log("Lade den Update-Helfer")
            self.p.pull(ep, HELPER_REPO, HELPER_TAG)
        try:
            old = self.p.inspect(ep, HELPER)
        except ApiError as err:
            if err.status != 404:
                raise
        else:
            if old["State"].get("Running"):
                raise UpdateFailed("Auf diesem Host läuft bereits ein Update")
            self.p.docker(ep, "DELETE", f"/containers/{HELPER}?force=1")
        self.p.docker(ep, "POST", f"/containers/create?name={HELPER}", {
            "Image": image,
            "Cmd": ["--run-once", "--no-startup-message", name],
            "HostConfig": {"Binds": ["/var/run/docker.sock:/var/run/docker.sock"]},
        })
        self.p.docker(ep, "POST", f"/containers/{HELPER}/start")
        self.log("Helfer gestartet, ersetzt den Container")

    def _wait_helper(self, ep, limit=1200):
        end, offline = self.clock() + limit, False
        while self.clock() < end:
            try:
                state = self.p.inspect(ep, HELPER)["State"]
                if offline:
                    self.log("Verbindung ist wieder da")
                    offline = False
                if state.get("Status") == "exited":
                    return self.p.logs(ep, HELPER)
            except ApiError as err:
                if err.status == 404 and "no such container" in str(err).lower():
                    raise UpdateFailed("Der Helfer wurde von außen entfernt") from None
                if not offline:
                    self.log("Verbindung kurz getrennt (bei Portainer und Agenten normal)")
                    offline = True
            self.sleep(3)
        raise UpdateFailed("Zeit überschritten, bitte auf dem Host nachsehen")

    def _remove_helper(self, ep):
        for _ in range(10):
            try:
                self.p.docker(ep, "DELETE", f"/containers/{HELPER}?force=1")
                return
            except ApiError as err:
                if err.status == 404:
                    return
            self.sleep(3)
        self.log("Helfer konnte nicht entfernt werden")

    def _verify(self, ep, name, before, output):
        """Läuft der neue Container stabil? Mit Healthcheck zählt dessen Urteil."""
        end, good, last = self.clock() + 180, 0, "keine Antwort"
        while self.clock() < end:
            try:
                now = self.p.inspect(ep, name)
                state = now["State"]
                health = (state.get("Health") or {}).get("Status")
                last = health or state.get("Status", "?")
                fine = state.get("Running") and not state.get("Restarting") and not now.get("RestartCount")
                good = good + 1 if fine and health in (None, "healthy", "none") else 0
                self.progress(HELPER_DONE + (VERIFIED - HELPER_DONE - 1) * min(good, 4) // 4)
                if good >= 4:
                    if now["Id"] != before["Id"]:
                        return True
                    problems = [line for line in output.splitlines() if "level=error" in line or "level=warn" in line]
                    if problems:
                        raise UpdateFailed("nicht ersetzt, läuft unverändert weiter: " + problems[-1][-300:])
                    return False
            except ApiError as err:
                last, good = str(err), 0
            self.sleep(3)
        raise UpdateFailed(f"Nach dem Update nicht in Ordnung ({last}). Vorheriges Image: {before['Image'][:19]}")
