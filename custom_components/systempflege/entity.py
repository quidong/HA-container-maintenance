"""Gemeinsame Basis: Geräte für Dienst, Hosts und Container."""
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import Coordinator

SERVICE_ID = "dienst"


def slug(text: str) -> str:
    return "".join(ch if ch.isalnum() else "_" for ch in text.lower())


class ServiceEntity(CoordinatorEntity[Coordinator]):
    _attr_has_entity_name = True

    def __init__(self, coordinator: Coordinator, key: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_{key}"
        self._attr_translation_key = key.split(":")[0]
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, SERVICE_ID)}, name="Systempflege",
                                            manufacturer="Systempflege", model="Dienst")


class HostEntity(CoordinatorEntity[Coordinator]):
    _attr_has_entity_name = True

    def __init__(self, coordinator: Coordinator, host: str, key: str) -> None:
        super().__init__(coordinator)
        self.host = host
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_{slug(host)}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, f"host_{slug(host)}")}, name=host,
                                            manufacturer="Systempflege", model="Host",
                                            via_device=(DOMAIN, SERVICE_ID))

    @property
    def data(self) -> dict:
        return (self.coordinator.data or {}).get("hosts", {}).get(self.host) or {}

    @property
    def system(self) -> dict:
        return self.data.get("system") or {}

    @property
    def available(self) -> bool:
        return super().available and bool(self.data) and self.data.get("online", True)


class ContainerEntity(CoordinatorEntity[Coordinator]):
    _attr_has_entity_name = True

    def __init__(self, coordinator: Coordinator, host: str, name: str, key: str) -> None:
        super().__init__(coordinator)
        self.host, self.cname = host, name
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_{slug(host)}_{slug(name)}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, f"c_{slug(host)}_{slug(name)}")}, name=name,
                                            manufacturer="Systempflege", model="Container",
                                            via_device=(DOMAIN, f"host_{slug(host)}"))

    @property
    def container(self) -> dict:
        host = (self.coordinator.data or {}).get("hosts", {}).get(self.host) or {}
        return next((c for c in host.get("containers", []) if c["name"] == self.cname), {})

    @property
    def available(self) -> bool:
        return super().available and bool(self.container)


class VmEntity(CoordinatorEntity[Coordinator]):
    """Eine VM oder ein LXC-Container auf einem Proxmox-Host (Daten aus der Proxmox-API)."""
    _attr_has_entity_name = True

    def __init__(self, coordinator: Coordinator, host: str, vm: dict, key: str) -> None:
        super().__init__(coordinator)
        self.host, self.vmid = host, vm["vmid"]
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_{slug(host)}_vm{self.vmid}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, f"vm_{slug(host)}_{self.vmid}")}, name=vm["name"],
                                            manufacturer="Proxmox VE", model="LXC" if vm["type"] == "lxc" else "VM",
                                            via_device=(DOMAIN, f"host_{slug(host)}"))

    @property
    def vm(self) -> dict:
        host = (self.coordinator.data or {}).get("hosts", {}).get(self.host) or {}
        return next((v for v in host.get("vms", []) if v["vmid"] == self.vmid), {})

    @property
    def available(self) -> bool:
        return super().available and bool(self.vm)


def new_items(coordinator: Coordinator, known: set, make) -> list:
    """Erzeugt Entitäten für Hosts/Container, die neu im Zustand auftauchen."""
    out = []
    for host, h in (coordinator.data or {}).get("hosts", {}).items():
        out += make(host, h, known)
    return out


class ESPHomeEntity(ServiceEntity):
    """Steuerung der ESPHome-Firmware; gehört zum Dienst-Gerät, aktualisiert sich auch bei jedem Schritt."""

    @property
    def care(self):
        return self.coordinator.esphome

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self.care.listen(self.async_write_ha_state))

    @property
    def available(self) -> bool:
        return True
