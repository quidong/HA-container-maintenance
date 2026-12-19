"""Je ESPHome-Gerät ein Schalter: nachts automatisch neue Firmware einspielen oder nicht.

Sinnvoll für Geräte, die dauerhaft erreichbar sind (z. B. Spülmaschine); ein Gerät, das nur mit Strom
versorgt ist, solange die Maschine läuft (z. B. Trockner), bleibt besser beim Knopf.
"""
from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo

from .const import DOMAIN
from .entity import SERVICE_ID, ESPHomeEntity


async def async_setup_entry(hass, entry, async_add_entities):
    c = entry.runtime_data
    known: set[str] = set()

    @callback
    def add(*_):
        new = []
        for d in c.esphome.devices():
            if d.uid not in known:
                known.add(d.uid)
                new.append(AutoFirmware(c, d.uid))
        if new:
            async_add_entities(new)

    add()
    entry.async_on_unload(c.async_add_listener(add))
    entry.async_on_unload(hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, add))


class AutoFirmware(ESPHomeEntity, SwitchEntity):
    _attr_entity_category = EntityCategory.CONFIG
    _attr_icon = "mdi:chip"
    _attr_translation_key = "esphome_automatisch"

    def __init__(self, c, uid: str) -> None:
        super().__init__(c, f"esphome_auto_{uid}")
        self.uid = uid
        self._attr_translation_key = "esphome_automatisch"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, "esphome")}, name="ESPHome-Firmware",
                                            manufacturer="Systempflege", model="ESPHome",
                                            via_device=(DOMAIN, SERVICE_ID))

    @property
    def device(self):
        return next((d for d in self.care.devices() if d.uid == self.uid), None)

    @property
    def translation_placeholders(self):
        d = self.device
        return {"name": d.name if d else self.uid}

    @property
    def available(self) -> bool:
        return self.device is not None

    @property
    def is_on(self) -> bool:
        return self.uid in self.care.auto

    @property
    def extra_state_attributes(self):
        d = self.device
        return {"firmware_entitaet": d.entity_id, "installiert": d.installed, "verfuegbar": d.latest,
                "erreichbar": d.available} if d else {}

    async def async_turn_on(self, **kwargs) -> None:
        self.care.set_auto(self.uid, True)

    async def async_turn_off(self, **kwargs) -> None:
        self.care.set_auto(self.uid, False)
