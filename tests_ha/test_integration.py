"""Tests der Integration gegen einen nachgebildeten Systempflege-Dienst."""
import copy

import pytest
from homeassistant import config_entries
from homeassistant.const import CONF_TOKEN, CONF_URL
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed
from homeassistant.util import dt as dt_util
from datetime import timedelta

from custom_components.systempflege.const import DOMAIN

URL = "http://dienst:8100"
STATE = {
    "configured": True, "busy": None, "error": None, "scanned": 1797588316, "log": [{"t": 1797588316, "text": "Start"}],
    "checks": {"Web": {"ok": True, "detail": "HTTP 200", "ms": 5, "type": "http", "target": "http://x"}},
    "issues": [
        {"key": "security:pi", "level": "warning", "text": "pi: 3 Sicherheitsupdates offen", "host": "pi"},
        {"key": "unmaintained:docker.io/a/b:latest", "level": "warning", "text": "a/b: Projekt ist archiviert", "host": None},
    ],
    "failures": [],
    "hosts": {
        "pi": {"name": "pi", "ep": 3, "online": True, "system_time": 1797588316,
               "policy": {"os_updates": "manual", "restart": "notify"},
               "os_support": {"eol": "2028-06-30", "days_left": 559},
               "system": {"os": "Debian GNU/Linux 12", "kernel": "6.12", "uptime_s": 3600,
                          "metrics": {"cpu_pct": 11.2, "mem_pct": 43.7, "temp_c": 70.6,
                                      "disks": [{"mount": "/", "size_gb": 28.7, "pct": 39.0},
                                                {"mount": "/mnt/raid", "size_gb": 116.7, "pct": 29.9}],
                                      "raid": [{"device": "md0", "ok": True, "status": "[UU]"}],
                                      "throttle": {"now": [], "since_boot": ["gedrosselt"], "undervoltage": False}},
                          "packages": {"count": 5, "security": 3, "names": ["a"], "lists_time": 1797588316,
                                       "restart_needed": False}},
               "containers": [
                   {"name": "web", "status": "update", "running": True, "kind": "app", "image": "nginx:alpine",
                    "version": "1.27", "created": "2026-01-02", "tag": "alpine", "excluded": False, "state": "running"},
                   {"name": "db", "status": "aktuell", "running": True, "kind": "db", "image": "postgres:16",
                    "version": "", "created": "2026-11-01", "tag": "16", "excluded": False, "state": "running"}]},
        "vm": {"name": "vm", "ep": 5, "online": False, "policy": {"os_updates": "security", "restart": "auto"},
               "containers": []},
    },
}


def mock_api(aioclient_mock, state=STATE):
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{URL}/api/state", json=state)
    for path in ("/api/scan", "/api/os/update", "/api/host/policy", "/api/containers/update", "/api/host/restart"):
        aioclient_mock.post(f"{URL}{path}", json={"ok": True}, status=202)


async def setup(hass, aioclient_mock, state=STATE):
    mock_api(aioclient_mock, state)
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_URL: URL, CONF_TOKEN: "x" * 32}, unique_id=URL)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def eid(hass, platform, unique_suffix):
    reg = er.async_get(hass)
    found = [e.entity_id for e in reg.entities.values() if e.platform == DOMAIN and e.domain == platform
             and e.unique_id.endswith(unique_suffix)]
    assert len(found) == 1, (platform, unique_suffix, found)
    return found[0]


async def test_config_flow(hass: HomeAssistant, aioclient_mock):
    aioclient_mock.get(f"{URL}/api/state", status=401, json={"error": "x"})
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_URL: URL + "/", CONF_TOKEN: "falsch"})
    assert result["errors"] == {"base": "invalid_auth"}
    mock_api(aioclient_mock)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_URL: URL, CONF_TOKEN: "x" * 32})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_URL] == URL


async def test_entities(hass: HomeAssistant, aioclient_mock):
    await setup(hass, aioclient_mock)
    assert hass.states.get(eid(hass, "sensor", "_pi_cpu")).state == "11.2"
    assert hass.states.get(eid(hass, "sensor", "_pi_sicherheitsupdates")).state == "3"
    assert hass.states.get(eid(hass, "sensor", "_pi_platte__mnt_raid")).state == "29.9"
    assert hass.states.get(eid(hass, "sensor", "_pi_updates_bis")).state == "2028-06-30"
    assert hass.states.get(eid(hass, "sensor", "_hinweise")).state == "2"
    assert hass.states.get(eid(hass, "binary_sensor", "_pi_raid")).state == "off"
    assert hass.states.get(eid(hass, "binary_sensor", "_pi_unterspannung")).state == "off"
    assert hass.states.get(eid(hass, "binary_sensor", "_vm_erreichbar")).state == "off"
    assert hass.states.get(eid(hass, "sensor", "_vm_cpu")).state == "unavailable"
    assert hass.states.get(eid(hass, "select", "_pi_regel_os_updates")).state == "manual"
    upd = hass.states.get(eid(hass, "update", "_pi_web_image"))
    assert upd.state == "on" and upd.attributes["installed_version"] == "1.27"
    assert hass.states.get(eid(hass, "update", "_pi_db_image")).state == "off"
    assert hass.states.get(eid(hass, "binary_sensor", "_stoerung")).state == "off"


async def test_actions(hass: HomeAssistant, aioclient_mock):
    await setup(hass, aioclient_mock)
    await hass.services.async_call("update", "install", {"entity_id": eid(hass, "update", "_pi_web_image")}, blocking=True)
    await hass.services.async_call("select", "select_option",
                                   {"entity_id": eid(hass, "select", "_pi_regel_restart"), "option": "auto"}, blocking=True)
    await hass.services.async_call("button", "press",
                                   {"entity_id": eid(hass, "button", "_pi_sicherheitsupdates_einspielen")}, blocking=True)
    posts = [(str(url), body) for method, url, body, _ in aioclient_mock.mock_calls if method == "POST"]
    assert (f"{URL}/api/containers/update", {"targets": [["pi", "web"]]}) in posts
    assert (f"{URL}/api/host/policy", {"host": "pi", "restart": "auto"}) in posts
    assert (f"{URL}/api/os/update", {"host": "pi", "kind": "security"}) in posts


async def test_repairs_and_new_container(hass: HomeAssistant, aioclient_mock):
    await setup(hass, aioclient_mock)
    issues = [i for i in ir.async_get(hass).issues.values() if i.domain == DOMAIN]
    assert len(issues) == 1, "nur der Pflege-Hinweis wird zur Reparatur"
    state = copy.deepcopy(STATE)
    state["issues"] = []
    state["hosts"]["pi"]["containers"].append(dict(state["hosts"]["pi"]["containers"][1], name="neu"))
    mock_api(aioclient_mock, state)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=60))
    await hass.async_block_till_done()
    assert not [i for i in ir.async_get(hass).issues.values() if i.domain == DOMAIN]
    assert hass.states.get(eid(hass, "update", "_pi_neu_image")) is not None


async def test_service_down(hass: HomeAssistant, aioclient_mock):
    aioclient_mock.get(f"{URL}/api/state", status=500, json={"error": "kaputt"})
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_URL: URL, CONF_TOKEN: "x" * 32}, unique_id=URL)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is config_entries.ConfigEntryState.SETUP_RETRY


async def test_host_without_portainer(hass: HomeAssistant, aioclient_mock):
    """Hosts, die nur per SSH angebunden sind (kein Portainer), bekommen trotzdem ihre Entitäten."""
    state = copy.deepcopy(STATE)
    state["hosts"]["kalender"] = {
        "name": "kalender", "online": True, "access": "ssh", "system_time": 1797588316,
        "policy": {"os_updates": "all", "restart": "notify"},
        "system": copy.deepcopy(STATE["hosts"]["pi"]["system"])}
    await setup(hass, aioclient_mock, state)
    assert hass.states.get(eid(hass, "sensor", "_kalender_cpu")) is not None
    assert hass.states.get(eid(hass, "button", "_kalender_host_neustarten")) is not None
    assert not [e for e in er.async_get(hass).entities.values()
                if e.platform == DOMAIN and e.domain == "update" and "_kalender_" in e.unique_id]
