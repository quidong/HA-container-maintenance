"""ESPHome-Firmware: Erkennen der Geräte, Schutz laufender Geräte, Knopf und Nachtlauf."""
import copy
from unittest.mock import patch

from homeassistant.const import STATE_ON
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.systempflege import esphome
from custom_components.systempflege.esphome import is_firmware_entity

from .test_integration import STATE, eid, mock_api, setup

LATEST = "2026.12.1"


def add_esphome_device(hass, name, mac, installed, busy=None, enabled=True):
    """Ein ESPHome-Gerät mit Firmware-Entität des Device Builders (und optional Laufzustand) anlegen."""
    src = MockConfigEntry(domain="esphome", title=name)
    src.add_to_hass(hass)
    dev = dr.async_get(hass).async_get_or_create(config_entry_id=src.entry_id, name=name,
                                                 connections={(dr.CONNECTION_NETWORK_MAC, mac)})
    reg = er.async_get(hass)
    ent = reg.async_get_or_create("update", "esphome", mac, config_entry=src, device_id=dev.id,
                                  suggested_object_id=f"{name.lower()}_firmware",
                                  disabled_by=None if enabled else er.RegistryEntryDisabler.INTEGRATION)
    if enabled:
        hass.states.async_set(ent.entity_id, "on" if installed != LATEST else "off",
                              {"installed_version": installed, "latest_version": LATEST})
    if busy is not None:
        b = reg.async_get_or_create("binary_sensor", "esphome", f"{mac}-laeuft", config_entry=src, device_id=dev.id,
                                    original_name="Läuft", suggested_object_id=f"{name.lower()}_lauft")
        hass.states.async_set(b.entity_id, STATE_ON if busy else "off")
    return ent.entity_id


def fake_install(hass, calls, fail=()):
    """Ersetzt update.install (erst nach dem Einrichten, sonst überschreibt die Update-Komponente es)."""
    async def install(call: ServiceCall):
        for e in call.data["entity_id"] if isinstance(call.data["entity_id"], list) else [call.data["entity_id"]]:
            calls.append(e)
            if e in fail:
                raise RuntimeError("Kompilieren fehlgeschlagen")
            st = hass.states.get(e)
            hass.states.async_set(e, "off", {**st.attributes, "installed_version": LATEST})
    hass.services.async_register("update", "install", install)


async def test_firmware_entity_filter(hass: HomeAssistant):
    reg = er.async_get(hass)
    builder = reg.async_get_or_create("update", "esphome", "AA:BB")
    onboard = reg.async_get_or_create("update", "esphome", "AA:BB/0/update/")
    other = reg.async_get_or_create("update", "hassio", "x")
    assert is_firmware_entity(builder)
    assert not is_firmware_entity(onboard)
    assert not is_firmware_entity(other)


async def test_sensor_and_button_skip_busy(hass: HomeAssistant, aioclient_mock):
    dryer = add_esphome_device(hass, "Trockner", "aa:00", "2026.11.1", busy=False)
    washer = add_esphome_device(hass, "Spuele", "aa:01", "2026.11.0", busy=True)
    current = add_esphome_device(hass, "Aktuell", "aa:02", LATEST)
    add_esphome_device(hass, "Aus", "aa:03", "2026.1.0", enabled=False)
    calls = []
    await setup(hass, aioclient_mock)
    fake_install(hass, calls)

    sensor = eid(hass, "sensor", "_esphome_updates")
    assert hass.states.get(sensor).state == "2"
    attrs = hass.states.get(sensor).attributes
    assert [g["name"] for g in attrs["geraete"] if g["update"]] == ["Spuele", "Trockner"]
    assert attrs["deaktiviert"] == ["update.aus_firmware"]
    assert next(g for g in attrs["geraete"] if g["name"] == "Spuele")["belegt"] == "Läuft ist an"

    with patch.object(esphome, "RETRY_FOR", 0):
        await hass.services.async_call("button", "press", {"entity_id": eid(hass, "button", "_esphome_aktualisieren")},
                                       blocking=True)
        care = hass.config_entries.async_entries("systempflege")[0].runtime_data.esphome
        await care.task
        await hass.async_block_till_done()
    assert calls == [dryer]                      # laufendes Gerät nicht angefasst, aktuelles nicht
    assert care.results[dryer]["ok"] is True
    assert care.results[washer]["ok"] is None and "Läuft" in care.results[washer]["text"]
    assert current not in care.results
    assert hass.states.get(sensor).state == "1"


async def test_busy_device_is_retried(hass: HomeAssistant, aioclient_mock):
    washer = add_esphome_device(hass, "Spuele", "aa:01", "2026.11.0", busy=True)
    calls = []
    await setup(hass, aioclient_mock)
    fake_install(hass, calls)
    care = hass.config_entries.async_entries("systempflege")[0].runtime_data.esphome

    sleeps = []

    async def sleep(seconds):
        sleeps.append(seconds)
        hass.states.async_set("binary_sensor.spuele_lauft", "off")   # Programm ist inzwischen fertig

    with patch.object(esphome.asyncio, "sleep", sleep):
        assert care.start("Test")
        await care.task
    assert sleeps == [esphome.RETRY_EVERY]
    assert calls == [washer]


async def test_failure_creates_notification(hass: HomeAssistant, aioclient_mock):
    dryer = add_esphome_device(hass, "Trockner", "aa:00", "2026.11.1")
    calls = []
    await setup(hass, aioclient_mock)
    fake_install(hass, calls, fail={dryer})
    care = hass.config_entries.async_entries("systempflege")[0].runtime_data.esphome
    assert care.start("Test")
    await care.task
    await hass.async_block_till_done()
    assert care.results[dryer]["ok"] is False
    assert "Kompilieren" in care.results[dryer]["text"]
    assert hass.states.get("persistent_notification.systempflege_esphome") is not None or \
        "systempflege_esphome" in hass.data.get("persistent_notification", {})


async def test_nightly_run_only_in_auto_mode_and_once(hass: HomeAssistant, aioclient_mock):
    dryer = add_esphome_device(hass, "Trockner", "aa:00", "2026.11.1")
    washer = add_esphome_device(hass, "Spuele", "aa:01", "2026.11.0")
    calls = []
    state = copy.deepcopy(STATE)
    state["night_done"] = "2000-01-01"
    entry = await setup(hass, aioclient_mock, state)
    fake_install(hass, calls)
    coordinator = entry.runtime_data
    care = coordinator.esphome
    select = eid(hass, "select", "_esphome_modus")
    assert hass.states.get(select).state == "manual"
    # Nur das dauerhaft erreichbare Gerät nachts automatisch
    switch = eid(hass, "switch", "_esphome_auto_aa:01")
    assert hass.states.get(switch).state == "off"
    await hass.services.async_call("switch", "turn_on", {"entity_id": switch}, blocking=True)
    assert hass.states.get(switch).state == "on"

    today = dt_util.now().strftime("%Y-%m-%d")

    async def night_finished():
        s = copy.deepcopy(state)
        s["night_done"] = today
        mock_api(aioclient_mock, s)
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        if care.task:
            await care.task

    await night_finished()
    assert calls == []                               # manuell: nachts nichts

    # Auf automatisch stellen; die Nacht ist schon als gesehen vermerkt, also erst die nächste
    await hass.services.async_call("select", "select_option", {"entity_id": select, "option": "auto"}, blocking=True)
    assert care.mode == "auto"
    care._night_seen = "2000-01-01"
    await night_finished()
    assert calls == [washer]                         # Trockner steht nicht auf automatisch

    hass.states.async_set(washer, "on", {"installed_version": "2026.11.0", "latest_version": LATEST})
    care._night_seen = "2000-01-01"
    await night_finished()
    assert calls == [washer]                         # am selben Tag nicht noch einmal
    assert care.results[washer]["ok"] is True and dryer not in care.results


async def test_first_state_after_start_does_not_trigger(hass: HomeAssistant, aioclient_mock):
    """Startet HA tagsüber neu, darf die schon erledigte Nacht keine Runde auslösen."""
    add_esphome_device(hass, "Trockner", "aa:00", "2026.11.1")
    calls = []
    state = copy.deepcopy(STATE)
    state["night_done"] = dt_util.now().strftime("%Y-%m-%d")
    with patch.object(esphome.Store, "async_load", return_value={"mode": "auto"}):
        entry = await setup(hass, aioclient_mock, state)
        fake_install(hass, calls)
    await hass.async_block_till_done()
    care = entry.runtime_data.esphome
    assert care.mode == "auto"
    assert care.task is None
    assert calls == []
