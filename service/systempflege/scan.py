"""Ermittelt für alle Container aller Hosts, ob es ein neueres Image gibt."""
import time
from concurrent.futures import ThreadPoolExecutor

from .images import kind, parse
from .portainer import ApiError

HELPER = "systempflege-helfer"
DOCKER_TYPES = (1, 2, 4)  # lokal, Agent, Edge-Agent
OPT_OUT = "com.centurylinklabs.watchtower.enable"


PRUNE_AGE = 24 * 3600  # wie der Filter until=24h beim nächtlichen Aufräumen

class Scanner:
    def __init__(self, portainer, exclude=()):
        self.p = portainer
        self.exclude = set(exclude)

    def run(self):
        hosts = []
        with ThreadPoolExecutor(4) as pool:
            eps = [e for e in self.p.endpoints() if e.get("Type") in DOCKER_TYPES]
            for host in pool.map(self._host, eps):
                hosts.append(host)
        hosts.sort(key=lambda h: h["name"].lower())
        self._digests(hosts)
        for host in hosts:
            for c in host["containers"]:
                c.pop("_local", None)
                c.pop("_image", None)
        return hosts

    def _host(self, ep):
        host = {"id": ep["Id"], "name": ep["Name"], "online": True, "error": None, "containers": []}
        used = set()
        try:
            for item in self.p.containers(ep["Id"]):
                try:
                    c = self._container(ep["Id"], item["Id"])
                except ApiError as err:
                    if err.status == 404:
                        continue  # inzwischen entfernt
                    raise
                if c["name"] != HELPER:
                    host["containers"].append(c)
                used.add(c["_image"])
            host["images_unused"] = self._unused_images(ep["Id"], used)
        except ApiError as err:
            host.update(online=False, error=str(err), containers=[])
        host["containers"].sort(key=lambda c: c["name"].lower())
        return host

    def _container(self, ep, cid):
        info = self.p.inspect(ep, cid)
        ref = parse(info["Config"]["Image"])
        labels = info["Config"].get("Labels") or {}
        try:
            img = self.p.image(ep, info["Image"])
        except ApiError as err:
            if err.status != 404:
                raise
            img = {}
        img_labels = (img.get("Config") or {}).get("Labels") or {}
        local = {info["Image"]} | {d.partition("@")[2] for d in img.get("RepoDigests") or []}
        name = info["Name"].lstrip("/")
        return {
            "ep": ep,
            "name": name,
            "image": info["Config"]["Image"],
            "key": ref.key if ref else None,
            "tag": ref.tag if ref else None,
            "kind": kind(ref),
            "running": bool(info["State"].get("Running")),
            "state": info["State"].get("Status", ""),
            "exit_code": info["State"].get("ExitCode"),
            # veröffentlichte Ports am Host, auch bei gestopptem Container (für die Zuordnung der Prüfungen)
            "ports": sorted({int(b["HostPort"]) for bs in ((info.get("HostConfig") or {}).get("PortBindings") or {}).values()
                             for b in bs or [] if str(b.get("HostPort") or "").isdigit()}),
            "health": (info["State"].get("Health") or {}).get("Status", ""),
            # Docker setzt das Kennzeichen, wenn der Kernel den Container wegen Speichermangel beendet hat
            "oom": bool(info["State"].get("OOMKilled")),
            "restart_policy": (info.get("HostConfig") or {}).get("RestartPolicy", {}).get("Name", ""),
            "stack": labels.get("com.docker.compose.project", ""),
            "excluded": name in self.exclude or str(labels.get(OPT_OUT, "")).lower() == "false",
            "version": img_labels.get("org.opencontainers.image.version") or "",
            "source": img_labels.get("org.opencontainers.image.source") or "",
            "created": (img.get("Created") or "")[:10],
            "status": "fixiert" if ref is None or ref.pinned else "offen",
            "note": "",
            "_local": local,
            "_image": info["Image"],
        }

    def _unused_images(self, ep, used):
        """Images ohne Container (was das Aufräumen von Hand entfernt); "old": davon älter als 24 h (nachts)."""
        cutoff = time.time() - PRUNE_AGE
        try:
            images = self.p.docker(ep, "GET", "/images/json") or []
        except ApiError:
            return None  # nur die Zählung fehlt, der Host bleibt erreichbar
        unused = [i for i in images if i["Id"] not in used]
        return {"count": len(unused), "bytes": sum(i.get("Size") or 0 for i in unused),
                "old": sum(1 for i in unused if (i.get("Created") or 0) < cutoff)}

    def _digests(self, hosts):
        """Fragt jedes Image nur einmal ab, auch wenn es auf vielen Hosts läuft."""
        wanted = {}
        for host in hosts:
            for c in host["containers"]:
                if c["status"] == "offen":
                    wanted.setdefault((c["key"], c["tag"]), []).append(c)

        def ask(item):
            (key, tag), containers = item
            try:
                return containers, self.p.remote_digest(containers[0]["ep"], f"{key}:{tag}"), None
            except ApiError as err:
                return containers, None, err

        with ThreadPoolExecutor(4) as pool:
            for containers, digest, err in pool.map(ask, wanted.items()):
                for c in containers:
                    c["status"], c["note"] = classify(c["_local"], digest, err)


def classify(local, digest, err):
    if err is None:
        return ("aktuell", "") if digest in local else ("update", "")
    text = str(err).lower()
    if "toomanyrequests" in text or "rate limit" in text:
        return "fehler", "Registry begrenzt Abfragen, später erneut prüfen"
    if err.status in (401, 403, 404) or any(w in text for w in ("denied", "unauthorized", "not found", "manifest unknown")):
        return "eigen", "eigenes oder privates Image"
    return "fehler", str(err)
