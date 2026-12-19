"""Systempflege: Updates, Neustarts und Zustand der Hosts im Heimnetz."""
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_TOKEN, CONF_URL
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import Client
from .const import DOMAIN, PLATFORMS
from .coordinator import Coordinator
from .entity import slug
from .esphome import ESPHomeCare
from .platform import container_gone, vm_gone
from .repairs import async_sync_issues

type SystempflegeConfigEntry = ConfigEntry[Coordinator]


async def async_setup_entry(hass: HomeAssistant, entry: SystempflegeConfigEntry) -> bool:
    client = Client(async_get_clientsession(hass), entry.data[CONF_URL], entry.data[CONF_TOKEN])
    coordinator = Coordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    coordinator.esphome = ESPHomeCare(hass, entry.entry_id)
    await coordinator.esphome.load()
    entry.async_on_unload(coordinator.async_add_listener(
        lambda: coordinator.esphome.on_service_state(coordinator.data)))
    coordinator.esphome.on_service_state(coordinator.data)
    entry.async_on_unload(coordinator.async_add_listener(lambda: async_sync_issues(hass, coordinator.data)))
    async_sync_issues(hass, coordinator.data)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(coordinator.async_add_listener(lambda: remove_gone_containers(hass, entry)))
    remove_gone_containers(hass, entry)
    return True


def _container_of(device, hosts: dict) -> tuple[str, str] | None:
    """(Host, Container) zu einem Container-Gerät, über die Kennung c_<host>_<name>."""
    ident = next((i for d, i in device.identifiers if d == DOMAIN and i.startswith("c_")), None)
    if ident is None:
        return None
    # Längster passender Hostname zuerst, falls ein Name Anfang eines anderen ist
    for host in sorted(hosts, key=lambda n: len(slug(n)), reverse=True):
        prefix = f"c_{slug(host)}_"
        if ident.startswith(prefix):
            rest = ident[len(prefix):]
            name = next((c["name"] for c in hosts[host].get("containers", []) if slug(c["name"]) == rest), rest)
            return host, name
    return None


@callback
def remove_gone_containers(hass: HomeAssistant, entry: SystempflegeConfigEntry) -> None:
    """Geräte gelöschter Container und VMs samt Entitäten entfernen (z. B. nach dem Abbau von Watchtower)."""
    hosts = (entry.runtime_data.data or {}).get("hosts", {})
    reg = dr.async_get(hass)
    for device in dr.async_entries_for_config_entry(reg, entry.entry_id):
        if _gone(device, hosts):
            reg.async_update_device(device.id, remove_config_entry_id=entry.entry_id)
    # Prüfungen, die der Dienst entfernt hat (Container gelöscht)
    checks = (entry.runtime_data.data or {}).get("checks")
    if checks is not None:
        ents = er.async_get(hass)
        prefix = f"{entry.entry_id}_pruefung:"
        wanted = {slug(n) for n in checks}
        for ent in er.async_entries_for_config_entry(ents, entry.entry_id):
            if ent.unique_id.startswith(prefix) and ent.unique_id[len(prefix):] not in wanted:
                ents.async_remove(ent.entity_id)


def _vm_of(device, hosts: dict) -> tuple[str, int] | None:
    ident = next((i for d, i in device.identifiers if d == DOMAIN and i.startswith("vm_")), None)
    if ident is None:
        return None
    host_slug, _, vmid = ident[3:].rpartition("_")
    host = next((h for h in hosts if slug(h) == host_slug), None)
    return (host, int(vmid)) if host and vmid.isdigit() else None


def _gone(device, hosts: dict) -> bool:
    found = _container_of(device, hosts)
    if found:
        return container_gone(hosts, *found)
    vm = _vm_of(device, hosts)
    return bool(vm and vm_gone(hosts, *vm))


async def async_remove_config_entry_device(hass: HomeAssistant, entry: SystempflegeConfigEntry, device) -> bool:
    """Ein Gerät lässt sich von Hand löschen, wenn der Container oder die VM nicht mehr existiert."""
    return _gone(device, (entry.runtime_data.data or {}).get("hosts", {}))


async def async_unload_entry(hass: HomeAssistant, entry: SystempflegeConfigEntry) -> bool:
    task = entry.runtime_data.esphome.task
    if task and not task.done():
        task.cancel()
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
