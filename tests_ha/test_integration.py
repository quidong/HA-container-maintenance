"""Tests der Integration gegen einen nachgebildeten Systempflege-Dienst."""
import copy

import pytest
from homeassistant import config_entries
from homeassistant.const import CONF_TOKEN, CONF_URL
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr, entity_registry as er, issue_registry as ir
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
               "images_unused": {"count": 3, "bytes": 3 * 1024 ** 3, "old": 2},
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
                    "version": "", "created": "2026-11-01", "tag": "16", "excluded": False, "state": "running",
                    "health": "unhealthy"}]},
        "vm": {"name": "vm", "ep": 5, "online": False, "policy": {"os_updates": "security", "restart": "auto"},
               "containers": []},
    },
}


def mock_api(aioclient_mock, state=STATE):
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{URL}/api/state", json=state)
    for path in ("/api/scan", "/api/os/update", "/api/host/policy", "/api/containers/update", "/api/host/restart",
                 "/api/log/clear"):
        aioclient_mock.post(f"{URL}{path}", json={"ok": True}, status=202)


async def setup(hass, aioclient_mock, state=STATE):
    mock_api(aioclient_mock, state)
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_URL: URL, CONF_TOKEN: "x" * 32}, unique_id=URL)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def device(hass, ident):
    """Gerät der Integration zu einer Kennung (ohne das in neueren HA-Versionen gesperrte async_get_device)."""
    reg = dr.async_get(hass)
    found = [d for entry in hass.config_entries.async_entries(DOMAIN)
             for d in dr.async_entries_for_config_entry(reg, entry.entry_id) if (DOMAIN, ident) in d.identifiers]
    return found[0] if found else None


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
    assert hass.states.get(eid(hass, "sensor", "_pi_db_systemzustand")).state == "unhealthy"
    alt = hass.states.get(eid(hass, "sensor", "_alte_images"))
    assert alt.state == "3" and alt.attributes["unit_of_measurement"] == "Images" and alt.attributes["groesse"] == "3,0 GB"
    assert alt.attributes["groesse_gb"] == 3.0 and alt.attributes["je_host"] == {"pi": "3 (3.0 GB)"}
    reg = er.async_get(hass)
    assert not [e for e in reg.entities.values() if e.unique_id.endswith("_pi_web_systemzustand")], \
        "ohne Healthcheck kein Zustandssensor"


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
    await hass.services.async_call("button", "press", {"entity_id": eid(hass, "button", "_protokoll_leeren")}, blocking=True)
    assert f"{URL}/api/log/clear" in [str(url) for method, url, _, _ in aioclient_mock.mock_calls if method == "POST"]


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


async def test_excluded_container_is_no_update(hass: HomeAssistant, aioclient_mock):
    """Ein ausgenommener Container mit neuem Image erscheint nicht unter den Updates."""
    state = copy.deepcopy(STATE)
    state["hosts"]["pi"]["containers"][0]["excluded"] = True
    await setup(hass, aioclient_mock, state)
    upd = hass.states.get(eid(hass, "update", "_pi_web_image"))
    assert upd.state == "off"
    assert "ausgenommen" in upd.attributes["release_summary"]
    assert hass.states.get("sensor.systempflege_container_updates").state == "0"
    assert hass.states.get(eid(hass, "sensor", "_pi_container_updates")).state == "0"


async def test_removed_container_is_cleaned_up(hass: HomeAssistant, aioclient_mock):
    """Gelöschte Container verschwinden samt Gerät, solange der Host erreichbar ist; kommen sie zurück, wieder da."""
    await setup(hass, aioclient_mock)
    web = eid(hass, "update", "_pi_web_image")
    assert device(hass, "c_pi_web")

    # Host offline: nichts löschen, auch wenn die Liste leer ist
    offline = copy.deepcopy(STATE)
    offline["hosts"]["pi"].update(online=False, containers=[])
    mock_api(aioclient_mock, offline)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=60))
    await hass.async_block_till_done()
    assert device(hass, "c_pi_web")

    # Host erreichbar, web fehlt: Gerät und Entitäten weg, db bleibt
    gone = copy.deepcopy(STATE)
    gone["hosts"]["pi"]["containers"] = [c for c in gone["hosts"]["pi"]["containers"] if c["name"] != "web"]
    mock_api(aioclient_mock, gone)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=120))
    await hass.async_block_till_done()
    assert device(hass, "c_pi_web") is None
    assert er.async_get(hass).async_get(web) is None
    assert device(hass, "c_pi_db")

    # Container kommt zurück: wieder angelegt
    mock_api(aioclient_mock)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=180))
    await hass.async_block_till_done()
    assert hass.states.get(eid(hass, "update", "_pi_web_image")) is not None


def proxmox_state():
    state = copy.deepcopy(STATE)
    state["hosts"]["pve"] = {
        "name": "pve", "online": True, "access": "ssh", "system_time": 1797588316, "pve_time": 1797588316,
        "system": {"os": "Debian GNU/Linux 13", "metrics": {"cpu_pct": 5.0}, "packages": {"count": 0}},
        "vms": [{"vmid": 100, "name": "homeassistant", "type": "qemu", "status": "running", "running": True,
                 "cpu_pct": 12.5, "mem_pct": 75.0, "mem_gb": 4.0, "disk_gb": 32.0, "cpus": 2, "uptime_s": 7200,
                 "onboot": True},
                {"vmid": 101, "name": "n8n", "type": "qemu", "status": "stopped", "running": False,
                 "cpu_pct": None, "mem_pct": None, "mem_gb": 4.0, "disk_gb": 20.0, "cpus": 2, "uptime_s": None,
                 "onboot": True}],
        "storage": [{"name": "local-lvm", "status": "available", "size_gb": 100.0, "pct": 92.0}],
    }
    return state


async def test_proxmox_vms(hass: HomeAssistant, aioclient_mock):
    """VMs werden eigene Geräte unter dem Proxmox-Host, Speicher ein Sensor am Host; gelöschte VMs verschwinden."""
    await setup(hass, aioclient_mock, proxmox_state())
    vm = device(hass, "vm_pve_100")
    host = device(hass, "host_pve")
    assert vm.name == "homeassistant" and vm.model == "VM" and vm.via_device_id == host.id
    running = hass.states.get(eid(hass, "binary_sensor", "_pve_vm100_vm_laeuft"))
    assert running.state == "on" and running.attributes["autostart"] is True
    assert hass.states.get(eid(hass, "binary_sensor", "_pve_vm101_vm_laeuft")).state == "off"
    assert hass.states.get(eid(hass, "sensor", "_pve_vm100_cpu")).state == "12.5"
    assert hass.states.get(eid(hass, "sensor", "_pve_vm100_ram")).state == "75.0"
    assert hass.states.get(eid(hass, "sensor", "_pve_vm101_cpu")).state == "unknown"
    assert hass.states.get(eid(hass, "sensor", "_pve_speicher_local_lvm")).state == "92.0"

    # API-Fehler: nichts löschen
    broken = proxmox_state()
    broken["hosts"]["pve"].update(vms=[], pve_error="Proxmox HTTP 401")
    mock_api(aioclient_mock, broken)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=60))
    await hass.async_block_till_done()
    assert device(hass, "vm_pve_101")

    # VM gelöscht: Gerät weg
    gone = proxmox_state()
    gone["hosts"]["pve"]["vms"] = gone["hosts"]["pve"]["vms"][:1]
    mock_api(aioclient_mock, gone)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=120))
    await hass.async_block_till_done()
    assert device(hass, "vm_pve_101") is None
    assert device(hass, "vm_pve_100")


async def test_check_paused_and_removed(hass: HomeAssistant, aioclient_mock):
    """Pausierte Prüfung (Stack gestoppt) zeigt es an; vom Dienst entfernte Prüfung verschwindet aus HA."""
    state = copy.deepcopy(STATE)
    state["checks"]["EOS"] = {"ok": False, "detail": "[Errno 111] Connection refused", "ms": None, "type": "tcp",
                              "target": "10.0.0.5:8503", "stack": "eos", "paused": True}
    await setup(hass, aioclient_mock, state)
    eos = eid(hass, "binary_sensor", "_pruefung:eos")
    st = hass.states.get(eos)
    assert st.state == "off" and st.attributes["pausiert"] is True and st.attributes["stack"] == "eos"
    assert st.attributes["icon"] == "mdi:pause-circle-outline"
    web = eid(hass, "binary_sensor", "_pruefung:web")

    mock_api(aioclient_mock, STATE)  # Dienst hat die Prüfung EOS entfernt
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=60))
    await hass.async_block_till_done()
    assert er.async_get(hass).async_get(eos) is None
    assert er.async_get(hass).async_get(web) is not None


async def test_logs_caches_sensor(hass: HomeAssistant, aioclient_mock):
    state = copy.deepcopy(STATE)
    state["hosts"]["pi"]["system"]["usage"] = {
        "journal": 200 * 1048576, "varlog": 50 * 1048576, "apt": None, "dockerlogs": 10 * 1048576,
        "top": [{"path": "/var", "bytes": 3 * 1073741824}], "cleaned_time": 1797588316, "cleaned_freed": 5 * 1048576}
    await setup(hass, aioclient_mock, state)
    st = hass.states.get(eid(hass, "sensor", "_pi_logs_caches"))
    assert float(st.state) == 260.0
    assert st.attributes["journal_mb"] == 200.0 and st.attributes["apt_cache_mb"] is None
    assert st.attributes["groesste_verzeichnisse"] == ["/var: 3,0 GB"]
    assert st.attributes["zuletzt_frei_mb"] == 5.0 and st.attributes["letzte_bereinigung"].startswith("2026-12-")


async def test_logs_caches_sensor_without_data(hass: HomeAssistant, aioclient_mock):
    await setup(hass, aioclient_mock)
    assert hass.states.get(eid(hass, "sensor", "_pi_logs_caches")).state == "unknown"


async def test_update_all_is_sent_as_one_job_and_waits_while_busy(hass: HomeAssistant, aioclient_mock):
    """„Alle aktualisieren“ startet alle Installationen gleichzeitig; der Dienst nimmt nur eine Aufgabe an."""
    import asyncio
    from unittest.mock import patch

    from custom_components.systempflege import coordinator as coord_mod
    from custom_components.systempflege.api import BusyError

    state = copy.deepcopy(STATE)
    state["hosts"]["pi"]["containers"].append(
        {"name": "cache", "status": "update", "running": True, "kind": "app", "image": "redis:7",
         "version": "", "created": "2026-01-02", "tag": "7", "excluded": False, "state": "running"})
    entry = await setup(hass, aioclient_mock, state)
    coordinator = entry.runtime_data
    sent, answers = [], [BusyError("beschäftigt", 409), None]

    async def post(path, body=None):
        if path != "/api/containers/update":
            return {"ok": True}
        sent.append(body["targets"])
        answer = answers.pop(0) if answers else None
        if answer:
            raise answer
        return {"ok": True}

    web, cache = eid(hass, "update", "_pi_web_image"), eid(hass, "update", "_pi_cache_image")
    with patch.object(coordinator.client, "post", post), patch.object(coord_mod, "QUEUE_GATHER", 0.01), \
            patch.object(coord_mod, "QUEUE_RETRY", 0.5):
        # Wie die Update-Karte: beide Installationen gleichzeitig, keine darf scheitern
        await asyncio.gather(*(hass.services.async_call("update", "install", {"entity_id": e}, blocking=True)
                               for e in (web, cache)))
        await hass.async_block_till_done()
        assert coordinator.is_queued("pi", "web")
        assert hass.states.get(web).attributes["in_progress"] is True, hass.states.get(web).attributes
        await coordinator._sender
    assert sent == [[["pi", "web"], ["pi", "cache"]], [["pi", "web"], ["pi", "cache"]]]
    assert coordinator.queued == []


async def test_update_error_is_reported(hass: HomeAssistant, aioclient_mock):
    from unittest.mock import patch

    import pytest
    from homeassistant.exceptions import HomeAssistantError

    from custom_components.systempflege import coordinator as coord_mod
    from custom_components.systempflege.api import ApiError

    entry = await setup(hass, aioclient_mock)

    async def post(path, body=None):
        raise ApiError("kein Update ausgewählt", 400)

    with patch.object(entry.runtime_data.client, "post", post), patch.object(coord_mod, "QUEUE_GATHER", 0.01):
        with pytest.raises(HomeAssistantError, match="kein Update"):
            await hass.services.async_call("update", "install", {"entity_id": eid(hass, "update", "_pi_web_image")},
                                           blocking=True)
    assert entry.runtime_data.queued == []


async def test_progress_in_percent(hass: HomeAssistant, aioclient_mock):
    state = copy.deepcopy(STATE)
    state["busy"] = "Container-Updates 40 %, 0 von 1 fertig: Aktualisiere web (pi)"
    state["progress"], state["progress_total"] = {"pi/web": 40}, 40
    await setup(hass, aioclient_mock, state)
    upd = hass.states.get(eid(hass, "update", "_pi_web_image"))
    assert upd.attributes["in_progress"] is True
    assert upd.attributes["update_percentage"] == 40
    assert hass.states.get(eid(hass, "sensor", "_fortschritt")).state == "40"
    assert hass.states.get(eid(hass, "update", "_pi_db_image")).attributes["update_percentage"] is None
