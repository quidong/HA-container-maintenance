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


class Updater:
    def __init__(self, portainer, log, save_backup, sleep=time.sleep, clock=time.monotonic):
        self.p = portainer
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
            if kind == "portainer":
                self.log("Sichere die Portainer-Daten")
                self.save_backup(self.p.backup())
            self._start_helper(ep, name)
        except ApiError as err:
            raise UpdateFailed(str(err)) from None
        try:
            output = self._wait_helper(ep)
        finally:
            self._remove_helper(ep)
        return self._verify(ep, name, before, output)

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
        self.log("Helfer gestartet, lädt das neue Image")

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
