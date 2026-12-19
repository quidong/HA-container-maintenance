"""ESPHome-Firmware pflegen: neue Firmware aus dem ESPHome Device Builder auf die Geräte bringen.

Home Assistant legt für jedes ESPHome-Gerät, das der Device Builder kennt, eine Update-Entität an
(ab Werk deaktiviert). Diese Klasse sammelt sie, prüft, ob ein Gerät gerade arbeitet, und spielt die
Firmware nacheinander ein: auf Knopfdruck oder automatisch nach der nächtlichen Wartung des Dienstes.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
import logging
import time

from homeassistant.components import persistent_notification
from homeassistant.const import STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

_LOGGER = logging.getLogger(__name__)

MODES = ["manual", "auto"]
INSTALL_TIMEOUT = 30 * 60          # Kompilieren und Flashen eines Geräts
RETRY_EVERY = 15 * 60              # belegte Geräte später noch einmal versuchen ...
RETRY_FOR = 4 * 3600               # ... höchstens so lange nach dem Start
BUSY_WORDS = ("läuft", "aktiv", "running")


@dataclass
class Device:
    entity_id: str
    uid: str
    name: str
    device_id: str | None
    installed: str | None
    latest: str | None
    available: bool
    enabled: bool

    @property
    def pending(self) -> bool:
        return self.enabled and self.available and bool(self.latest) and self.installed != self.latest


def is_firmware_entity(entry: er.RegistryEntry) -> bool:
    """Update-Entität des Device Builders (nicht die eines Firmware-Update-Bausteins auf dem Gerät)."""
    return entry.platform == "esphome" and entry.domain == "update" and "/update/" not in entry.unique_id


def device_busy(hass: HomeAssistant, device_id: str | None) -> str | None:
    """Grund, warum ein Gerät gerade nicht neu starten sollte (Programm läuft, Restzeit), sonst None."""
    if not device_id:
        return None
    for ent in er.async_entries_for_device(er.async_get(hass), device_id):
        state = hass.states.get(ent.entity_id)
        if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            continue
        name = (ent.name or ent.original_name or "").lower()
        if ent.domain == "binary_sensor" and state.state == STATE_ON and (
                state.attributes.get("device_class") == "running" or any(w in name for w in BUSY_WORDS)):
            return f"{ent.name or ent.original_name} ist an"
        if ent.domain == "sensor" and "restzeit" in name:
            try:
                if float(state.state) > 0:
                    return f"{ent.name or ent.original_name}: {state.state}"
            except ValueError:
                pass
    return None


class ESPHomeCare:
    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self.hass = hass
        self.store = Store(hass, 1, f"systempflege.{entry_id}.esphome")
        self.mode = "manual"
        self.last_auto = ""          # Datum der letzten automatischen Runde
        self.results: dict[str, dict] = {}   # entity_id -> {t, ok, text}
        self.auto: set[str] = set()          # unique_ids der Geräte, die nachts automatisch aktualisiert werden
        self.running: str | None = None      # Gerät, das gerade geflasht wird
        self.task: asyncio.Task | None = None
        self._listeners: list[Callable[[], None]] = []
        self._night_seen: str | None = None

    async def load(self) -> None:
        data = await self.store.async_load() or {}
        self.mode = data.get("mode", "manual") if data.get("mode") in MODES else "manual"
        self.last_auto = data.get("last_auto", "")
        self.results = data.get("results", {})
        self.auto = set(data.get("auto", []))

    def _save(self) -> None:
        self.store.async_delay_save(lambda: {"mode": self.mode, "last_auto": self.last_auto,
                                             "results": self.results, "auto": sorted(self.auto)}, 1)

    @callback
    def listen(self, cb: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(cb)
        return lambda: self._listeners.remove(cb)

    @callback
    def _changed(self) -> None:
        for cb in list(self._listeners):
            cb()

    # --- Zustand -------------------------------------------------------------------------------

    def devices(self) -> list[Device]:
        ents = er.async_get(self.hass)
        devs = dr.async_get(self.hass)
        out = []
        for ent in ents.entities.values():
            if not is_firmware_entity(ent):
                continue
            dev = devs.async_get(ent.device_id) if ent.device_id else None
            state = self.hass.states.get(ent.entity_id)
            out.append(Device(
                entity_id=ent.entity_id,
                uid=ent.unique_id,
                name=(dev.name_by_user or dev.name) if dev else ent.entity_id,
                device_id=ent.device_id,
                installed=state.attributes.get("installed_version") if state else None,
                latest=state.attributes.get("latest_version") if state else None,
                available=bool(state) and state.state != STATE_UNAVAILABLE,
                enabled=ent.disabled_by is None))
        return sorted(out, key=lambda d: d.name.lower())

    def summary(self) -> dict:
        devices = self.devices()
        return {
            "modus": self.mode,
            "laeuft": self.running,
            "geraete": [{"name": d.name, "entity_id": d.entity_id, "installiert": d.installed, "verfuegbar": d.latest,
                         "update": d.pending, "erreichbar": d.available, "aktiviert": d.enabled,
                         "automatisch": d.uid in self.auto,
                         "belegt": device_busy(self.hass, d.device_id),
                         "letzter_versuch": self.results.get(d.entity_id)} for d in devices],
            "deaktiviert": [d.entity_id for d in devices if not d.enabled],
        }

    # --- Steuerung -----------------------------------------------------------------------------

    async def set_mode(self, mode: str) -> None:
        if mode not in MODES:
            raise ValueError(mode)
        self.mode = mode
        self._save()
        self._changed()

    def set_auto(self, uid: str, on: bool) -> None:
        """Gerät in die nächtliche Runde aufnehmen oder herausnehmen (z. B. nur dauerhaft erreichbare Geräte)."""
        (self.auto.add if on else self.auto.discard)(uid)
        self._save()
        self._changed()

    @callback
    def start(self, reason: str, only_auto: bool = False) -> bool:
        """Eine Runde starten; False, wenn schon eine läuft. only_auto: nur Geräte mit „automatisch“."""
        if self.task and not self.task.done():
            return False
        self.task = self.hass.async_create_background_task(self._run(reason, only_auto), "systempflege_esphome")
        return True

    @callback
    def on_service_state(self, data: dict | None) -> None:
        """Nach der nächtlichen Wartung des Dienstes automatisch eine Runde starten."""
        night = (data or {}).get("night_done") or ""
        previous, self._night_seen = self._night_seen, night
        today = dt_util.now().strftime("%Y-%m-%d")
        if (self.mode == "auto" and previous is not None and night != previous and night == today
                and self.last_auto != today):
            self.last_auto = today
            self._save()
            self.start("nach der nächtlichen Wartung", only_auto=True)

    async def _run(self, reason: str, only_auto: bool = False) -> None:
        _LOGGER.info("ESPHome-Firmware: Runde %s", reason)
        started = time.monotonic()
        failed: list[str] = []
        try:
            while True:
                waiting = []
                for d in [d for d in self.devices() if d.pending and (not only_auto or d.uid in self.auto)]:
                    busy = device_busy(self.hass, d.device_id)
                    if busy:
                        waiting.append(d.name)
                        self._result(d, None, f"übersprungen, {busy}")
                        continue
                    if not await self._install(d):
                        failed.append(d.name)
                if not waiting or time.monotonic() - started + RETRY_EVERY > RETRY_FOR:
                    break
                await asyncio.sleep(RETRY_EVERY)
        finally:
            self.running = None
            self._changed()
        if failed:
            persistent_notification.async_create(
                self.hass, f"Firmware konnte nicht eingespielt werden: {', '.join(failed)}. Protokoll im ESPHome Device Builder.",
                title="Systempflege: ESPHome", notification_id="systempflege_esphome")

    async def _install(self, d: Device) -> bool:
        self.running = d.name
        self._changed()
        try:
            async with asyncio.timeout(INSTALL_TIMEOUT):
                await self.hass.services.async_call("update", "install", {"entity_id": d.entity_id}, blocking=True)
        except Exception as err:  # noqa: BLE001 - jeder Fehler gehört ins Ergebnis, die Runde läuft weiter
            _LOGGER.warning("ESPHome-Firmware %s fehlgeschlagen: %s", d.name, err)
            self._result(d, False, str(err) or type(err).__name__)
            return False
        state = self.hass.states.get(d.entity_id)
        now = state.attributes.get("installed_version") if state else None
        ok = bool(now) and now == (state.attributes.get("latest_version") if state else None)
        self._result(d, ok, f"{d.installed} → {now}" if ok else f"danach noch {now}, erwartet {d.latest}")
        return ok

    def _result(self, d: Device, ok: bool | None, text: str) -> None:
        self.results[d.entity_id] = {"t": int(time.time()), "ok": ok, "text": text}
        self._save()
        self._changed()
