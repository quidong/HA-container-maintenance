from datetime import datetime, timedelta, timezone

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfInformation, UnitOfTemperature
from homeassistant.util import dt as dt_util

from .const import pending_update
from .entity import ESPHomeEntity, ContainerEntity, HostEntity, ServiceEntity, VmEntity, slug
from .platform import setup_dynamic


async def async_setup_entry(hass, entry, async_add_entities):
    c = entry.runtime_data

    def host(name, h):
        out = [HostValue(c, name, k) for k in HostValue.KEYS] + [LogsCaches(c, name)]
        for d in ((h.get("system") or {}).get("metrics") or {}).get("disks", []):
            out.append(Disk(c, name, d["mount"]))
        return out
    setup_dynamic(entry, async_add_entities,
                  lambda: [Issues(c), Status(c), Updates(c), LastScan(c), UnusedImages(c), ESPHomeFirmware(c), Progress(c)], host,
                  container=lambda host, x: [Health(c, host, x["name"])] if x.get("health") else [],
                  vm=lambda host, v: [VmValue(c, host, v, k) for k in VmValue.KEYS],
                  storage=lambda host, st: [Storage(c, host, st["name"])])


class Issues(ServiceEntity, SensorEntity):
    _attr_icon = "mdi:clipboard-alert-outline"

    def __init__(self, c):
        super().__init__(c, "hinweise")

    @property
    def native_value(self):
        return len(self.coordinator.data.get("issues", []))

    @property
    def extra_state_attributes(self):
        return {"liste": [{"stufe": i["level"], "text": i["text"], "host": i["host"]}
                          for i in self.coordinator.data.get("issues", [])],
                "fehler": [f["text"] for f in self.coordinator.data.get("failures", [])[-5:]]}


class Status(ServiceEntity, SensorEntity):
    _attr_icon = "mdi:progress-wrench"

    def __init__(self, c):
        super().__init__(c, "status")

    @property
    def native_value(self):
        d = self.coordinator.data
        if not d.get("configured"):
            return "nicht eingerichtet"
        return (d.get("busy") or "bereit")[:250]

    @property
    def extra_state_attributes(self):
        return {"protokoll": [f"{datetime.fromtimestamp(x['t']).strftime('%d.%m. %H:%M')} {x['text']}"
                              for x in self.coordinator.data.get("log", [])[-15:]][::-1],
                "fehler": self.coordinator.data.get("error")}


class Updates(ServiceEntity, SensorEntity):
    _attr_icon = "mdi:package-up"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, c):
        super().__init__(c, "container_updates")

    @property
    def native_value(self):
        return sum(1 for h in self.coordinator.data.get("hosts", {}).values()
                   for x in h.get("containers", []) if pending_update(x))


class LastScan(ServiceEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, c):
        super().__init__(c, "letzte_pruefung")

    @property
    def native_value(self):
        t = self.coordinator.data.get("scanned")
        return datetime.fromtimestamp(t, timezone.utc) if t else None


class HostValue(HostEntity, SensorEntity):
    KEYS = ("cpu", "ram", "temperatur", "laufzeit", "updates", "sicherheitsupdates", "betriebssystem",
            "updates_bis", "container_updates", "neustarts_ok")
    UNITS = {"cpu": PERCENTAGE, "ram": PERCENTAGE, "temperatur": UnitOfTemperature.CELSIUS}

    def __init__(self, c, host, key):
        super().__init__(c, host, key)
        self.key = key
        self._attr_native_unit_of_measurement = self.UNITS.get(key)
        if key in ("cpu", "ram", "temperatur", "updates", "sicherheitsupdates", "container_updates"):
            self._attr_state_class = SensorStateClass.MEASUREMENT
        if key == "temperatur":
            self._attr_device_class = SensorDeviceClass.TEMPERATURE
        if key in ("laufzeit",):
            self._attr_device_class = SensorDeviceClass.TIMESTAMP
        if key == "updates_bis":
            self._attr_device_class = SensorDeviceClass.DATE
        if key in ("betriebssystem", "laufzeit", "updates_bis", "neustarts_ok"):
            self._attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self):
        s, m = self.system, self.system.get("metrics") or {}
        p = s.get("packages") or {}
        match self.key:
            case "cpu":
                return m.get("cpu_pct")
            case "ram":
                return m.get("mem_pct")
            case "temperatur":
                return m.get("temp_c")
            case "laufzeit":
                if not s.get("uptime_s") or not self.data.get("system_time"):
                    return None
                boot = datetime.fromtimestamp(self.data["system_time"], timezone.utc) - timedelta(seconds=s["uptime_s"])
                return boot.replace(second=0, microsecond=0)
            case "updates":
                return p.get("count")
            case "sicherheitsupdates":
                return p.get("security")
            case "betriebssystem":
                return s.get("os")
            case "updates_bis":
                eol = (self.data.get("os_support") or {}).get("eol")
                return dt_util.parse_date(eol) if eol else None
            case "container_updates":
                return sum(1 for x in self.data.get("containers", []) if pending_update(x))
            case "neustarts_ok":
                return (self.data.get("restarts") or {}).get("ok", 0)

    @property
    def extra_state_attributes(self):
        if self.key == "updates":
            p = self.system.get("packages") or {}
            return {"pakete": p.get("names", [])[:50],
                    "paketlisten_vom": datetime.fromtimestamp(p["lists_time"]).isoformat() if p.get("lists_time") else None}
        if self.key == "neustarts_ok":
            r = self.data.get("restarts") or {}
            return {"fehlgeschlagen": r.get("failed", 0), "zuletzt": (r.get("last") or {}).get("text")}
        if self.key == "betriebssystem":
            return {"kernel": self.system.get("kernel")}
        return None


class Disk(HostEntity, SensorEntity):
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:harddisk"

    def __init__(self, c, host, mount):
        super().__init__(c, host, f"platte_{slug(mount)}")
        self.mount = mount
        self._attr_translation_key = "platte"
        self._attr_translation_placeholders = {"mount": mount}

    def _disk(self):
        return next((d for d in ((self.system.get("metrics") or {}).get("disks", [])) if d["mount"] == self.mount), None)

    @property
    def native_value(self):
        d = self._disk()
        return d["pct"] if d else None

    @property
    def extra_state_attributes(self):
        d = self._disk()
        return {"groesse_gb": d["size_gb"]} if d else None


class LogsCaches(HostEntity, SensorEntity):
    """Was Logs und Caches auf dem Host belegen; der Host räumt das täglich selbst auf."""
    _attr_native_unit_of_measurement = UnitOfInformation.MEGABYTES
    _attr_device_class = SensorDeviceClass.DATA_SIZE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 0
    _attr_icon = "mdi:broom"

    def __init__(self, c, host):
        super().__init__(c, host, "logs_caches")
        self._attr_translation_key = "logs_caches"

    @property
    def _u(self):
        return self.system.get("usage") or {}

    @property
    def native_value(self):
        u = self._u
        parts = [u.get(k) for k in ("journal", "varlog", "apt", "dockerlogs")]
        if not any(p is not None for p in parts):
            return None
        return round(sum(p or 0 for p in parts) / 1048576, 1)

    @property
    def extra_state_attributes(self):
        u = self._u
        if not u:
            return None
        mb = lambda v: None if v is None else round(v / 1048576, 1)  # noqa: E731
        when = u.get("cleaned_time")
        return {
            "journal_mb": mb(u.get("journal")), "logs_mb": mb(u.get("varlog")), "apt_cache_mb": mb(u.get("apt")),
            "docker_logs_mb": mb(u.get("dockerlogs")),
            "groesste_verzeichnisse": [f"{t['path']}: {t['bytes'] / 1073741824:.1f} GB".replace(".", ",")
                                       for t in u.get("top", [])],
            "letzte_bereinigung": datetime.fromtimestamp(when, timezone.utc).isoformat() if when else None,
            "zuletzt_frei_mb": mb(u.get("cleaned_freed")),
        }


class VmValue(VmEntity, SensorEntity):
    KEYS = ("cpu", "ram", "laufzeit")

    def __init__(self, c, host, vm, key):
        super().__init__(c, host, vm, key)
        self.key = key
        if key in ("cpu", "ram"):
            self._attr_native_unit_of_measurement = PERCENTAGE
            self._attr_state_class = SensorStateClass.MEASUREMENT
        else:
            self._attr_device_class = SensorDeviceClass.TIMESTAMP
            self._attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self):
        v = self.vm
        match self.key:
            case "cpu":
                return v.get("cpu_pct")
            case "ram":
                return v.get("mem_pct")
            case "laufzeit":
                host = (self.coordinator.data or {}).get("hosts", {}).get(self.host) or {}
                if not v.get("uptime_s") or not host.get("pve_time"):
                    return None
                start = datetime.fromtimestamp(host["pve_time"], timezone.utc) - timedelta(seconds=v["uptime_s"])
                return start.replace(second=0, microsecond=0)


class Storage(HostEntity, SensorEntity):
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:database"

    def __init__(self, c, host, name):
        super().__init__(c, host, f"speicher_{slug(name)}")
        self.storage = name
        self._attr_translation_key = "speicher"
        self._attr_translation_placeholders = {"name": name}

    def _st(self):
        return next((s for s in self.data.get("storage", []) if s["name"] == self.storage), None)

    @property
    def native_value(self):
        st = self._st()
        return st["pct"] if st else None

    @property
    def extra_state_attributes(self):
        st = self._st()
        return {"groesse_gb": st["size_gb"], "status": st["status"]} if st else None


class Health(ContainerEntity, SensorEntity):
    """Ergebnis des Docker-Healthchecks (nur für Container, die einen haben)."""
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["healthy", "unhealthy", "starting"]
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, c, host, name):
        super().__init__(c, host, name, "systemzustand")

    @property
    def native_value(self):
        value = self.container.get("health")
        return value if value in self._attr_options else None


class UnusedImages(ServiceEntity, SensorEntity):
    """Images ohne Container auf allen Hosts (was „Alte Images entfernen“ löscht)."""
    _attr_icon = "mdi:layers-remove"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = "Images"

    def __init__(self, c):
        super().__init__(c, "alte_images")

    def _hosts(self):
        return {n: h["images_unused"] for n, h in self.coordinator.data.get("hosts", {}).items()
                if h.get("images_unused")}

    @property
    def native_value(self):
        hosts = self._hosts()
        return sum(x["count"] for x in hosts.values()) if hosts else None

    @property
    def extra_state_attributes(self):
        hosts = self._hosts()
        gb = lambda b: round(b / 1024 ** 3, 1)
        total = gb(sum(x["bytes"] for x in hosts.values()))
        return {"groesse_gb": total, "groesse": f"{total:.1f} GB".replace(".", ","),
                "aelter_24h": sum(x.get("old", 0) for x in hosts.values()),
                "je_host": {n: f"{x['count']} ({gb(x['bytes'])} GB)" for n, x in sorted(hosts.items()) if x["count"]}}


class ESPHomeFirmware(ESPHomeEntity, SensorEntity):
    """Anzahl der ESPHome-Geräte, für die neue Firmware bereitliegt; Details je Gerät in den Attributen."""
    _attr_icon = "mdi:chip"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, c):
        super().__init__(c, "esphome_updates")

    @property
    def native_value(self):
        return sum(1 for d in self.care.devices() if d.pending)

    @property
    def extra_state_attributes(self):
        return self.care.summary()


class Progress(ServiceEntity, SensorEntity):
    """Gesamtfortschritt der laufenden Container-Updates (leer, wenn keine laufen)."""
    _attr_icon = "mdi:progress-download"
    _attr_native_unit_of_measurement = PERCENTAGE

    def __init__(self, c):
        super().__init__(c, "fortschritt")

    @property
    def native_value(self):
        return self.coordinator.data.get("progress_total")

    @property
    def extra_state_attributes(self):
        return {"container": self.coordinator.data.get("progress") or {}}
