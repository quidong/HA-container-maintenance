"""Legt Entitäten für neu auftauchende Hosts und Container nachträglich an."""
from collections.abc import Callable, Iterable

from homeassistant.core import callback
from homeassistant.helpers.entity import Entity


def container_gone(hosts: dict, host: str, name: str) -> bool:
    """Sicher weg: Der Host ist erreichbar, seine Container sind gelesen, und der Container fehlt.

    Ist der Host gerade offline oder fehlt seine Containerliste, gilt nichts als gelöscht.
    """
    h = hosts.get(host)
    if not h or not h.get("online") or "containers" not in h:
        return False
    return name not in {c["name"] for c in h["containers"]}


def vm_gone(hosts: dict, host: str, vmid: int) -> bool:
    """Die Proxmox-Liste ist gelesen und die VM fehlt darin (gelöscht)."""
    h = hosts.get(host)
    if not h or "vms" not in h or h.get("pve_error"):
        return False
    return vmid not in {v["vmid"] for v in h["vms"]}


def setup_dynamic(entry, add_entities, service: Callable[[], Iterable[Entity]] | None,
                  host: Callable[[str, dict], Iterable[Entity]] | None = None,
                  container: Callable[[str, dict], Iterable[Entity]] | None = None,
                  vm: Callable[[str, dict], Iterable[Entity]] | None = None,
                  storage: Callable[[str, dict], Iterable[Entity]] | None = None) -> None:
    coordinator = entry.runtime_data
    known: set = set()

    @callback
    def add() -> None:
        new = []
        if service and "dienst" not in known:
            known.add("dienst")
            new += list(service())
        hosts = (coordinator.data or {}).get("hosts", {})
        # Gelöschte Container vergessen, damit sie bei Rückkehr wieder angelegt werden
        for key in [k for k in known if (k[0] == "c" and container_gone(hosts, k[1], k[2]))
                    or (k[0] == "v" and vm_gone(hosts, k[1], k[2]))]:
            known.discard(key)
        for name, h in hosts.items():
            if host and ("h", name) not in known and ("ep" in h or "system" in h):
                known.add(("h", name))
                new += list(host(name, h))
            for c in h.get("containers", []) if container else []:
                if ("c", name, c["name"]) not in known:
                    known.add(("c", name, c["name"]))
                    new += list(container(name, c))
            for v in h.get("vms", []) if vm else []:
                if ("v", name, v["vmid"]) not in known:
                    known.add(("v", name, v["vmid"]))
                    new += list(vm(name, v))
            for st in h.get("storage", []) if storage else []:
                if ("s", name, st["name"]) not in known:
                    known.add(("s", name, st["name"]))
                    new += list(storage(name, st))
        if new:
            add_entities(new)

    add()
    entry.async_on_unload(coordinator.async_add_listener(add))
