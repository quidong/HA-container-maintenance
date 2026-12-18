from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.const import EntityCategory

from .entity import ContainerEntity, HostEntity, ServiceEntity, VmEntity, slug
from .platform import setup_dynamic


async def async_setup_entry(hass, entry, async_add_entities):
    c = entry.runtime_data

    def service():
        return [Problem(c)] + [Check(c, name) for name in (c.data.get("checks") or {})]

    def host(name, h):
        out = [Online(c, name), RestartNeeded(c, name)]
        m = (h.get("system") or {}).get("metrics") or {}
        if m.get("throttle"):
            out.append(Power(c, name))
        if m.get("raid"):
            out.append(Raid(c, name))
        return out
    setup_dynamic(entry, async_add_entities, service, host, lambda host, x: [Running(c, host, x["name"])],
                  vm=lambda host, v: [VmRunning(c, host, v)])


class Problem(ServiceEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, c):
        super().__init__(c, "stoerung")

    @property
    def is_on(self):
        return any(i["level"] == "error" for i in self.coordinator.data.get("issues", []))

    @property
    def extra_state_attributes(self):
        return {"meldungen": [i["text"] for i in self.coordinator.data.get("issues", []) if i["level"] == "error"]}


class Check(ServiceEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY

    def __init__(self, c, name):
        super().__init__(c, f"pruefung:{slug(name)}")
        self.check = name
        self._attr_translation_key = "pruefung"
        self._attr_translation_placeholders = {"name": name}

    @property
    def _c(self):
        return (self.coordinator.data.get("checks") or {}).get(self.check)

    @property
    def available(self):
        return super().available and self._c is not None

    @property
    def is_on(self):
        return self._c["ok"]

    @property
    def extra_state_attributes(self):
        return {"ziel": self._c["target"], "art": self._c["type"], "antwort": self._c["detail"], "ms": self._c["ms"],
                "stack": self._c.get("stack"), "pausiert": bool(self._c.get("paused"))}

    @property
    def icon(self):
        return "mdi:pause-circle-outline" if self._c and self._c.get("paused") else None


class Online(HostEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY

    def __init__(self, c, host):
        super().__init__(c, host, "erreichbar")

    @property
    def available(self):
        return self.coordinator.last_update_success and bool(self.data)

    @property
    def is_on(self):
        return bool(self.data.get("online"))


class RestartNeeded(HostEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.UPDATE

    def __init__(self, c, host):
        super().__init__(c, host, "neustart_noetig")

    @property
    def is_on(self):
        return bool((self.system.get("packages") or {}).get("restart_needed"))


class Power(HostEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, c, host):
        super().__init__(c, host, "unterspannung")

    @property
    def _t(self):
        return (self.system.get("metrics") or {}).get("throttle") or {}

    @property
    def is_on(self):
        return bool(self._t.get("undervoltage"))

    @property
    def extra_state_attributes(self):
        return {"jetzt": self._t.get("now", []), "seit_start": self._t.get("since_boot", [])}


class Raid(HostEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, c, host):
        super().__init__(c, host, "raid")

    @property
    def is_on(self):
        return any(not r["ok"] for r in (self.system.get("metrics") or {}).get("raid", []))

    @property
    def extra_state_attributes(self):
        return {r["device"]: r["status"] for r in (self.system.get("metrics") or {}).get("raid", [])}


class Running(ContainerEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.RUNNING

    def __init__(self, c, host, name):
        super().__init__(c, host, name, "laeuft")

    @property
    def is_on(self):
        return bool(self.container.get("running"))

    @property
    def extra_state_attributes(self):
        x = self.container
        return {"zustand": x.get("state"), "health": x.get("health"), "stack": x.get("stack"), "image": x.get("image")}


class VmRunning(VmEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.RUNNING

    def __init__(self, c, host, vm):
        super().__init__(c, host, vm, "vm_laeuft")

    @property
    def is_on(self):
        return bool(self.vm.get("running"))

    @property
    def extra_state_attributes(self):
        v = self.vm
        return {"vmid": v.get("vmid"), "art": v.get("type"), "status": v.get("status"), "autostart": v.get("onboot"),
                "kerne": v.get("cpus"), "ram_gb": v.get("mem_gb"), "platte_gb": v.get("disk_gb")}
