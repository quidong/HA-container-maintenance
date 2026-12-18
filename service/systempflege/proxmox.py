"""Proxmox VE: VMs, Container (LXC) und Speicher über die API, nur lesend (API-Token mit Rolle PVEAuditor)."""
import json
import ssl
import urllib.error
import urllib.request

from .portainer import ApiError


class Proxmox:
    """token: "benutzer@realm!tokenid=geheimnis" wie in Proxmox angezeigt."""

    def __init__(self, url, token, verify_ssl=False):
        self.url = url.rstrip("/")
        self.token = token
        self.ctx = ssl.create_default_context()
        if not verify_ssl:  # Proxmox nutzt standardmäßig ein selbst signiertes Zertifikat
            self.ctx.check_hostname = False
            self.ctx.verify_mode = ssl.CERT_NONE

    def get(self, path, timeout=15):
        req = urllib.request.Request(self.url + "/api2/json" + path)
        req.add_header("Authorization", f"PVEAPIToken={self.token}")
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=self.ctx) as resp:
                return json.loads(resp.read())["data"]
        except urllib.error.HTTPError as err:
            raise ApiError(err.code, f"Proxmox HTTP {err.code}") from None
        except (urllib.error.URLError, OSError, ValueError, KeyError) as err:
            raise ApiError(0, f"Proxmox nicht erreichbar: {err}") from None

    def overview(self):
        """VMs und Speicher (cluster/resources), dazu je VM, ob sie mit dem Host startet."""
        vms, storage = [], []
        for r in self.get("/cluster/resources"):
            if r.get("type") in ("qemu", "lxc") and not r.get("template"):
                vm = vm_entry(r)
                try:
                    cfg = self.get(f"/nodes/{r['node']}/{r['type']}/{r['vmid']}/config")
                    vm["onboot"] = str(cfg.get("onboot", "0")) == "1"
                except ApiError:
                    vm["onboot"] = None
                vms.append(vm)
            elif r.get("type") == "storage" and r.get("maxdisk"):
                storage.append({"name": r["storage"], "node": r.get("node"), "status": r.get("status"),
                                "size_gb": gb(r["maxdisk"]), "pct": pct(r.get("disk"), r["maxdisk"])})
        return {"vms": sorted(vms, key=lambda v: v["vmid"]), "storage": sorted(storage, key=lambda s: s["name"])}


def gb(value):
    return round((value or 0) / 1024 ** 3, 1)


def pct(used, total):
    return round(100 * (used or 0) / total, 1) if total else None


def vm_entry(r):
    running = r.get("status") == "running"
    return {
        "vmid": r["vmid"], "name": r.get("name") or f"{r['type']} {r['vmid']}", "type": r["type"],
        "node": r.get("node"), "status": r.get("status"), "running": running,
        # cpu ist der Anteil an den zugewiesenen Kernen (0..1)
        "cpu_pct": round(100 * (r.get("cpu") or 0), 1) if running else None,
        "cpus": r.get("maxcpu"),
        "mem_pct": pct(r.get("mem"), r.get("maxmem")) if running else None,
        "mem_gb": gb(r.get("maxmem")),
        "disk_gb": gb(r.get("maxdisk")),
        "uptime_s": r.get("uptime") if running else None,
    }
