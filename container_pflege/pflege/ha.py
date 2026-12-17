"""Meldungen und Sensoren in Home Assistant (über den Supervisor-Proxy)."""
import json
import os
import urllib.request


class HomeAssistant:
    def __init__(self, services, log):
        self.services = services
        self.log = log
        self.token = os.environ.get("SUPERVISOR_TOKEN")
        self.base = os.environ.get("HA_API", "http://supervisor/core/api")

    def _post(self, path, body):
        if not self.token:
            return False
        req = urllib.request.Request(self.base + path, json.dumps(body).encode(), {
            "Authorization": f"Bearer {self.token}", "Content-Type": "application/json"})
        try:
            urllib.request.urlopen(req, timeout=15).close()
            return True
        except OSError as err:
            self.log(f"Home Assistant nicht erreicht ({path}): {err}")
            return False

    def notify(self, title, message):
        sent = False
        for service in self.services:
            name = service.removeprefix("notify.")
            sent = self._post(f"/services/notify/{name}", {"title": title, "message": message}) or sent
        if not sent:
            sent = self._post("/services/persistent_notification/create",
                              {"title": title, "message": message, "notification_id": "container_pflege"})
        return sent

    def sensor(self, name, label, icon, items):
        self._post(f"/states/sensor.container_pflege_{name}", {
            "state": len(items),
            "attributes": {"friendly_name": label, "icon": icon, "unit_of_measurement": "Container", "liste": items}})
