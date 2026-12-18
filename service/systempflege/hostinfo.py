"""Betriebssystem, Pakete und Kennzahlen eines Hosts über einen Helfer-Container."""
import re
import threading
import time

from .portainer import ApiError
from .scan import HOST_HELPER

# Bits von vcgencmd get_throttled (Raspberry Pi)
THROTTLE_NOW = {0: "Unterspannung", 1: "Takt begrenzt", 2: "gedrosselt", 3: "Temperaturgrenze"}
THROTTLE_SINCE = {16: "Unterspannung", 17: "Takt begrenzt", 18: "gedrosselt", 19: "Temperaturgrenze"}


class HostError(Exception):
    pass


def parse(text):
    """schlüssel=wert-Zeilen; mehrfache Schlüssel werden zu Listen."""
    out, multi = {}, ("disk", "temp", "upd", "raid", "log")
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if not sep or not re.fullmatch(r"[a-z_]+", key):
            continue
        if key in multi:
            out.setdefault(key, []).append(value)
        else:
            out[key] = value
    return out


def _vkey(text):
    return [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", text)]


def flavor(kernel):
    return re.sub(r"^[\d.]+(?:-\d+)?[-+.]?", "", kernel)


def restart_needed(info):
    if info.get("reboot_flag"):
        return True
    running = info.get("kernel", "")
    same = [m for m in info.get("modules", "").split() if flavor(m) == flavor(running)]
    return bool(same) and max(same, key=_vkey) != running


def throttle(value):
    try:
        bits = int(value, 16)
    except (TypeError, ValueError):
        return None
    return {
        "now": [t for b, t in THROTTLE_NOW.items() if bits >> b & 1],
        "since_boot": [t for b, t in THROTTLE_SINCE.items() if bits >> b & 1],
        "undervoltage": bool(bits & 0x10001),
    }


def summarize(info):
    """Rohwerte in das Format für Zustand und API."""
    host = {
        "os": info.get("os"), "os_id": info.get("os_id"), "os_version": info.get("os_version"),
        "kernel": info.get("kernel"), "boot_id": info.get("boot_id"),
        "uptime_s": int(float(info.get("uptime") or 0)),
    }
    if "cpus" in info:
        cpus = int(info["cpus"])
        load = [float(x) for x in info.get("load", "0 0 0").split()]
        total, avail = (int(x) for x in info.get("mem", "0 0").split())
        temps = [int(t) / 1000 for t in info.get("temp", []) if t.lstrip("-").isdigit()]
        host["metrics"] = {
            "cpus": cpus, "load": load, "cpu_pct": round(min(100.0, load[0] / cpus * 100), 1),
            "mem_total_mb": total // 1024, "mem_pct": round((1 - avail / total) * 100, 1) if total else None,
            "temp_c": round(max(temps), 1) if temps else None,
            "disks": [{"mount": d.split()[0], "size_gb": round(int(d.split()[1]) / 1048576, 1),
                       "pct": round(int(d.split()[2]) / int(d.split()[1]) * 100, 1)}
                      for d in info.get("disk", []) if len(d.split()) == 3],
            "raid": [{"device": r.split()[0], "ok": "_" not in r.split()[1], "status": r.split()[1]}
                     for r in info.get("raid", []) if len(r.split()) == 2],
            "throttle": throttle(info.get("throttled")),
        }
    if info.get("pkg") == "apt":
        updates = [u.split() for u in info.get("upd", [])]
        host["packages"] = {
            "count": len(updates), "security": sum(1 for u in updates if u[1:] == ["1"]),
            "names": [u[0] for u in updates][:200], "lists_time": int(info.get("lists_time") or 0),
            "restart_needed": restart_needed(info),
        }
    elif info.get("pkg") == "none":
        host["packages"] = None
    if "apt_running" in info or "apt_rc" in info:
        host["job"] = {"running": "apt_running" in info, "rc": info.get("apt_rc"),
                       "time": int(info.get("apt_time") or 0), "log": info.get("log", [])}
    return host


class HostHelper:
    """Startet einen kurzlebigen, privilegierten Container auf dem Host und liest seine Ausgabe."""

    def __init__(self, portainer, image, sleep=time.sleep, clock=time.monotonic):
        self.p = portainer
        self.image = image
        self.sleep = sleep
        self.clock = clock
        self.locks = {}
        self.guard = threading.Lock()

    def run(self, ep, mode, arg="", timeout=300):
        # Fester Name: Werkzeuge, die Container zählen (z. B. Portainer in HA), sehen keine neuen Einträge
        with self.guard:
            lock = self.locks.setdefault(ep, threading.Lock())
        with lock:
            return self._run(ep, mode, arg, timeout)

    def _run(self, ep, mode, arg, timeout):
        name = HOST_HELPER
        try:
            self.p.docker(ep, "DELETE", f"/containers/{name}?force=1")
        except ApiError:
            pass
        try:
            self._ensure_image(ep)
            self.p.docker(ep, "POST", f"/containers/create?name={name}", {
                "Image": self.image, "Entrypoint": ["sh", "/opt/systempflege/host.sh"],
                "Cmd": [mode] + ([arg] if arg else []),
                "Labels": {"com.centurylinklabs.watchtower.enable": "false"},
                "HostConfig": {"Privileged": True, "PidMode": "host", "NetworkMode": "none"},
            })
        except ApiError as err:
            raise HostError(str(err)) from None
        try:
            self.p.docker(ep, "POST", f"/containers/{name}/start")
            end = self.clock() + timeout
            while self.clock() < end:
                if self.p.inspect(ep, name)["State"].get("Status") == "exited":
                    return parse(self.p.logs(ep, name, tail=2000))
                self.sleep(2)
            raise HostError("Zeit überschritten")
        except ApiError as err:
            raise HostError(str(err)) from None
        finally:
            try:
                self.p.docker(ep, "DELETE", f"/containers/{name}?force=1")
            except ApiError:
                pass

    def _ensure_image(self, ep):
        try:
            self.p.image(ep, self.image)
        except ApiError as err:
            if err.status != 404:
                raise
            repo, _, tag = self.image.rpartition(":")
            self.p.pull(ep, repo, tag)
