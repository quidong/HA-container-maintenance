from homeassistant.components.update import UpdateEntity, UpdateEntityFeature

from .const import pending_update
from .entity import ContainerEntity
from .platform import setup_dynamic


async def async_setup_entry(hass, entry, async_add_entities):
    c = entry.runtime_data
    setup_dynamic(entry, async_add_entities, None, None,
                  lambda host, x: [ContainerUpdate(c, host, x["name"])])


class ContainerUpdate(ContainerEntity, UpdateEntity):
    # PROGRESS: sonst zeigt HA „wird installiert“ nur während des Aufrufs, nicht solange der Dienst arbeitet
    _attr_supported_features = UpdateEntityFeature.INSTALL | UpdateEntityFeature.PROGRESS

    def __init__(self, c, host, name):
        super().__init__(c, host, name, "image")

    @property
    def installed_version(self):
        x = self.container
        return x.get("version") or x.get("created") or x.get("tag") or "installiert"

    @property
    def latest_version(self):
        x = self.container
        # Ausgenommene Container nicht als Update anbieten (sonst stehen sie in Einstellungen → Updates)
        if pending_update(x):
            return "neues Image"
        return self.installed_version

    @property
    def _progress(self):
        return ((self.coordinator.data or {}).get("progress") or {}).get(f"{self.host}/{self.cname}")

    @property
    def in_progress(self):
        pct = self._progress
        if pct is not None:
            return pct < 100
        busy = (self.coordinator.data or {}).get("busy") or ""
        return f"{self.cname} ({self.host})" in busy or self.coordinator.is_queued(self.host, self.cname)

    @property
    def update_percentage(self):
        """Prozent vom Dienst (Laden des Images nach Bytes, dann Austausch und Prüfung)."""
        pct = self._progress
        return pct if pct is not None and pct < 100 else None

    @property
    def release_summary(self):
        x = self.container
        notes = {"eigen": "Eigenes oder privates Image, Updates nicht prüfbar.", "fixiert": "Feste Version (Digest).",
                 "fehler": f"Nicht prüfbar: {x.get('note', '')}"}
        if x.get("excluded") and x.get("status") == "update":
            return "Neues Image vorhanden, der Container ist aber von automatischen Updates ausgenommen."
        return notes.get(x.get("status"))

    @property
    def extra_state_attributes(self):
        x = self.container
        return {"image": x.get("image"), "art": x.get("kind"), "pruefstatus": x.get("status"),
                "ausgenommen": x.get("excluded")}

    async def async_install(self, version, backup, **kwargs):
        await self.coordinator.update_container(self.host, self.cname)
