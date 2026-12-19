from homeassistant.components.select import SelectEntity
from homeassistant.const import EntityCategory

from .entity import ESPHomeEntity, HostEntity
from .esphome import MODES
from .platform import setup_dynamic

OPTIONS = {"os_updates": ["manual", "security", "all"], "restart": ["notify", "auto"]}


async def async_setup_entry(hass, entry, async_add_entities):
    c = entry.runtime_data
    setup_dynamic(entry, async_add_entities, lambda: [ESPHomeMode(c)],
                  lambda name, h: [Policy(c, name, "os_updates"), Policy(c, name, "restart")])


class Policy(HostEntity, SelectEntity):
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, c, host, key):
        super().__init__(c, host, f"regel_{key}")
        self.key = key
        self._attr_options = OPTIONS[key]

    @property
    def available(self):
        return self.coordinator.last_update_success and bool(self.data)

    @property
    def current_option(self):
        return (self.data.get("policy") or {}).get(self.key)

    async def async_select_option(self, option: str) -> None:
        await self.coordinator.action("/api/host/policy", {"host": self.host, self.key: option})


class ESPHomeMode(ESPHomeEntity, SelectEntity):
    _attr_entity_category = EntityCategory.CONFIG
    _attr_options = MODES

    def __init__(self, c):
        super().__init__(c, "esphome_modus")

    @property
    def current_option(self):
        return self.care.mode

    async def async_select_option(self, option: str) -> None:
        await self.care.set_mode(option)
