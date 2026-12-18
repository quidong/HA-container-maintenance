"""Legt Entitäten für neu auftauchende Hosts und Container nachträglich an."""
from collections.abc import Callable, Iterable

from homeassistant.core import callback
from homeassistant.helpers.entity import Entity


def setup_dynamic(entry, add_entities, service: Callable[[], Iterable[Entity]] | None,
                  host: Callable[[str, dict], Iterable[Entity]] | None = None,
                  container: Callable[[str, dict], Iterable[Entity]] | None = None) -> None:
    coordinator = entry.runtime_data
    known: set = set()

    @callback
    def add() -> None:
        new = []
        if service and "dienst" not in known:
            known.add("dienst")
            new += list(service())
        for name, h in (coordinator.data or {}).get("hosts", {}).items():
            if host and ("h", name) not in known and ("ep" in h or "system" in h):
                known.add(("h", name))
                new += list(host(name, h))
            for c in h.get("containers", []) if container else []:
                if ("c", name, c["name"]) not in known:
                    known.add(("c", name, c["name"]))
                    new += list(container(name, c))
        if new:
            add_entities(new)

    add()
    entry.async_on_unload(coordinator.async_add_listener(add))
