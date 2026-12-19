from homeassistant.components.button import ButtonDeviceClass, ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.exceptions import HomeAssistantError

from .entity import ESPHomeEntity, ContainerEntity, HostEntity, ServiceEntity
from .platform import setup_dynamic

SERVICE = {"jetzt_pruefen": "/api/scan", "pflege_check": "/api/maintenance", "images_aufraeumen": "/api/prune",
           "protokoll_leeren": "/api/log/clear"}


async def async_setup_entry(hass, entry, async_add_entities):
    c = entry.runtime_data

    def host(name, h):
        out = [HostRestart(c, name)]
        if (h.get("system") or {}).get("packages") is not None:
            out += [OsUpdate(c, name, "security"), OsUpdate(c, name, "all")]
        return out
    setup_dynamic(entry, async_add_entities, lambda: [ServiceButton(c, k) for k in SERVICE] + [ESPHomeInstall(c)], host,
                  lambda host, x: [ContainerRestart(c, host, x["name"])])


class ServiceButton(ServiceEntity, ButtonEntity):
    def __init__(self, c, key):
        super().__init__(c, key)
        self.key = key
        if key == "protokoll_leeren":
            self._attr_entity_category = EntityCategory.CONFIG
            self._attr_icon = "mdi:notification-clear-all"

    async def async_press(self):
        await self.coordinator.action(SERVICE[self.key])


class OsUpdate(HostEntity, ButtonEntity):
    def __init__(self, c, host, kind):
        super().__init__(c, host, "sicherheitsupdates_einspielen" if kind == "security" else "alle_updates_einspielen")
        self.kind = kind

    async def async_press(self):
        await self.coordinator.action("/api/os/update", {"host": self.host, "kind": self.kind})


class HostRestart(HostEntity, ButtonEntity):
    _attr_device_class = ButtonDeviceClass.RESTART

    def __init__(self, c, host):
        super().__init__(c, host, "host_neustarten")

    async def async_press(self):
        await self.coordinator.action("/api/host/restart", {"host": self.host})


class ContainerRestart(ContainerEntity, ButtonEntity):
    _attr_device_class = ButtonDeviceClass.RESTART
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, c, host, name):
        super().__init__(c, host, name, "container_neustarten")

    async def async_press(self):
        await self.coordinator.action("/api/containers/restart", {"host": self.host, "name": self.cname})


class ESPHomeInstall(ESPHomeEntity, ButtonEntity):
    """Firmware jetzt auf alle ESPHome-Geräte mit Update bringen (belegte Geräte werden später versucht)."""
    _attr_icon = "mdi:chip"

    def __init__(self, c):
        super().__init__(c, "esphome_aktualisieren")

    async def async_press(self):
        if not self.care.start("per Knopf"):
            raise HomeAssistantError("Es läuft schon eine ESPHome-Runde")
