from copy import deepcopy

import pytest
from conftest import LOGIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component

from custom_components.myicomfort.climate import PLATFORM_SCHEMA
from custom_components.myicomfort.const import DOMAIN, finite, position, provider, vol

if hasattr(vol, "to_field_list"):
    form_fields = vol.to_field_list
else:
    from voluptuous_serialize import convert as form_fields

ROW = {
    **LOGIN,
    "system": 0,
    "zone": 0,
    "name": "Main",
    "min_temp": 55,
    "platform": DOMAIN,
}


async def begin(hass, source="user", data=None, **context):
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": source, **context}, data=data
    )


async def submit(hass, form, data):
    result = await hass.config_entries.flow.async_configure(form["flow_id"], data)
    await hass.async_block_till_done()
    return result


def assert_password_field(form):
    fields = form_fields(form["data_schema"], custom_serializer=cv.custom_serializer)
    password = next(field for field in fields if field["name"] == "password")
    assert password["selector"]["text"]["type"] == "password"
    assert password["required"] and "default" not in password
    assert LOGIN["password"] not in str(fields)
    if hasattr(vol, "Secret"):
        assert password["secret"] is True


async def test_login(hass, cloud):
    form = await begin(hass)
    assert form["step_id"] == "user"
    assert_password_field(form)
    for status, error in [(401, "invalid_auth"), (503, "cannot_connect")]:
        cloud.failed["GetSystemsInfo"] = status
        form = await submit(hass, form, LOGIN)
        assert form["errors"]["base"] == error
        assert_password_field(form)
    cloud.failed.clear()
    cloud.systems.clear()
    form = await submit(hass, form, LOGIN)
    assert form["errors"]["base"] == "no_devices"
    cloud.systems.append({"Gateway_SN": "gw"})
    cloud.failed["gw"] = 503
    form = await submit(hass, form, LOGIN)
    assert form["errors"]["base"] == "cannot_connect"
    cloud.failed.clear()
    result = await submit(hass, form, LOGIN)
    item = result["result"]
    assert item.unique_id == "lennox:demo" and item.state == ConfigEntryState.LOADED
    duplicate = await begin(hass, data={**LOGIN, "username": " DEMO "})
    assert duplicate["reason"] == "already_configured"
    other = await begin(hass, data={**LOGIN, "cloud_svc": "airease"})
    assert other["errors"]["base"] == "mapping"
    cloud.systems[0]["Gateway_SN"] = "other"
    cloud.rows["other"] = deepcopy(cloud.rows["gw"])
    other = await submit(hass, other, {**LOGIN, "cloud_svc": "airease"})
    assert other["result"].unique_id == "airease:demo"


@pytest.mark.parametrize("source", ["reauth", "reconfigure"])
async def test_update(hass, cloud, entry, source):
    form = await begin(
        hass,
        source,
        dict(entry.data) if source == "reauth" else None,
        entry_id=entry.entry_id,
    )
    assert_password_field(form)
    form = await submit(hass, form, {**LOGIN, "username": "different"})
    assert form["errors"]["base"] == "wrong_account"
    cloud.systems[0]["Gateway_SN"] = "other"
    cloud.rows["other"] = cloud.rows["gw"]
    form = await submit(hass, form, LOGIN)
    assert form["errors"]["base"] == "wrong_account"
    cloud.systems[0]["Gateway_SN"] = "gw"
    result = await submit(hass, form, {**LOGIN, "password": "rotated"})
    assert result["reason"] == source + "_successful"
    assert (
        entry.data["password"] == "rotated" and entry.state == ConfigEntryState.LOADED
    )


@pytest.mark.parametrize(
    "rows",
    [
        [dict(ROW, zone=9)],
        [dict(ROW, system=7)],
        [ROW, ROW],
        [ROW, dict(ROW, password="conflict")],
        [dict(ROW, min_temp=100)],
    ],
)
async def test_bad_mapping(hass, cloud, rows):
    result = await begin(hass, "import", {"rows": rows})
    assert result["reason"] == "mapping"
    assert ir.async_get(hass).async_get_issue(DOMAIN, "migration_0")
    assert not hass.config_entries.async_entries(DOMAIN) and not cloud.puts
    form = await begin(hass, "import", {"rows": [ROW]})
    result = await submit(hass, form, {})
    assert result["result"].unique_id == "lennox:demo"
    assert not ir.async_get(hass).async_get_issue(DOMAIN, "migration_0")


async def test_yaml_and_registry(hass, cloud):
    registry = er.async_get(hass)
    old = registry.async_get_or_create(
        "climate", DOMAIN, "gwz0", suggested_object_id="existing", original_name="Main"
    )
    registry.async_update_entity(old.entity_id, name="My room")
    disabled = registry.async_get_or_create(
        "climate", DOMAIN, "gwz1", disabled_by=er.RegistryEntryDisabler.USER
    )
    rows = [ROW, dict(ROW, name="Upstairs", zone=1, max_temp=85)]
    assert await async_setup_component(hass, DOMAIN, {"climate": rows})
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(flows) == 1
    confirm = await submit(hass, flows[0], None)
    assert "Main → gwz0" in confirm["description_placeholders"]["zones"]
    result = await submit(hass, confirm, {})
    entry = result["result"]
    assert entry.data["selection"] == {"gw": [0, 1]}
    for _ in range(2):
        repeat = await begin(hass, "import", {"rows": rows})
        assert repeat["reason"] == "already_configured"
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert registry.async_get(old.entity_id).config_entry_id == entry.entry_id
        assert registry.async_get(old.entity_id).name == "My room"
        assert hass.states.get(old.entity_id).attributes["min_temp"] == 55
        assert registry.async_get(disabled.entity_id).disabled
        assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    assert not cloud.puts


async def test_legacy_name_collision(hass, cloud):
    er.async_get(hass).async_get_or_create(
        "climate", DOMAIN, "gwz0", original_name="Other"
    )
    assert (await begin(hass, "import", {"rows": [ROW]}))["reason"] == "mapping"
    assert (await begin(hass, data=LOGIN))["errors"]["base"] == "mapping"


async def test_options(hass, cloud, entry):
    manager = hass.config_entries.options

    async def edit(uid):
        result = await manager.async_init(entry.entry_id)
        result = await manager.async_configure(result["flow_id"], {"zone": uid})
        assert result["step_id"] == "limits"
        assert form_fields(
            result["data_schema"], custom_serializer=cv.custom_serializer
        )
        return result["flow_id"]

    flow = await edit("gwz0")
    result = await manager.async_configure(flow, {"enabled": True, "min_temp": 96})
    assert result["errors"]["base"] == "limits"
    await manager.async_configure(
        flow, {"enabled": False, "name": "Main", "min_temp": 57}
    )
    await hass.async_block_till_done()
    assert entry.options["excluded"] == ["gwz0"]
    flow = await edit("gwz1")
    result = await manager.async_configure(flow, {"enabled": False})
    assert result["errors"]["base"] == "last_zone"
    await manager.async_configure(flow, {"enabled": True, "max_temp": 90})
    await hass.async_block_till_done()
    assert entry.options["zones"]["gwz1"]["max_temp"] == 90
    entry.runtime_data.gateways["gw"].last_update_success = False
    assert (await manager.async_init(entry.entry_id))["reason"] == "unavailable"


def test_schema():
    assert PLATFORM_SCHEMA(ROW)["cloud_svc"] == "lennox"
    assert provider(" AirEase ") == "airease"
    assert position("1") == 1
    for val in (True, 0.5, -1):
        with pytest.raises(vol.Invalid):
            position(val)
    with pytest.raises(vol.Invalid):
        provider("typo")
    for bad in [True, [], float("inf")]:
        with pytest.raises(vol.Invalid):
            finite(bad)


async def test_import_collision_during_confirmation(hass, cloud):
    preview = await begin(hass, "import", {"rows": [ROW]})
    assert preview["step_id"] == "confirm"
    result = await begin(hass, data={**LOGIN, "cloud_svc": "airease"})
    assert result["result"].state == ConfigEntryState.LOADED
    assert (await submit(hass, preview, {}))["reason"] == "mapping"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


async def test_concurrent_import(hass, cloud):
    preview = await begin(hass, "import", {"rows": [ROW]})
    assert preview["step_id"] == "confirm"
    assert (await begin(hass, data=LOGIN))["reason"] == "already_in_progress"
    assert (await begin(hass, "import", {"rows": [ROW]}))[
        "reason"
    ] == "already_in_progress"


async def test_partial_startup(hass, entry, cloud):
    cloud.systems.append({"Gateway_SN": "second"})
    cloud.rows["second"] = deepcopy(cloud.rows["gw"])
    cloud.failed["gw"] = 503
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    runtime = entry.runtime_data
    assert not runtime.gateways["gw"].last_update_success
    assert runtime.gateways["second"].last_update_success
    assert runtime.added == {"secondz0", "secondz1"}
    cloud.failed.clear()
    await runtime.gateways["gw"].async_refresh()
    await hass.async_block_till_done()
    assert runtime.added == {"gwz0", "gwz1", "secondz0", "secondz1"}
    assert len(runtime.gateways["gw"]._listeners) == 3


@pytest.mark.parametrize(
    "target,status,expected",
    [
        ("GetSystemsInfo", 503, ConfigEntryState.SETUP_RETRY),
        ("gw", 503, ConfigEntryState.SETUP_RETRY),
        ("GetSystemsInfo", 401, ConfigEntryState.SETUP_ERROR),
        ("gw", 401, ConfigEntryState.SETUP_ERROR),
    ],
)
async def test_offline_startup(hass, entry, cloud, target, status, expected):
    cloud.failed[target] = status
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state == expected
    assert (await hass.config_entries.options.async_init(entry.entry_id))[
        "reason"
    ] == "unavailable"
    if status == 401:
        assert len(hass.config_entries.flow.async_progress_by_handler(DOMAIN)) == 1


async def test_actual_climate_yaml(hass, cloud):
    assert await async_setup_component(hass, "climate", {"climate": [ROW]})
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(flows) == 1
    assert not hass.states.async_entity_ids("climate")
    result = await submit(hass, flows[0], {})
    assert result["result"].state == ConfigEntryState.LOADED
    assert len(hass.states.async_entity_ids("climate")) == 1


async def test_inventory_conflict_and_repair(hass, cloud, entry):
    from datetime import datetime

    runtime = entry.runtime_data
    registry = er.async_get(hass)
    legacy = registry.async_get_or_create("climate", DOMAIN, "gwz3")
    cloud.rows["gw"].append(dict(cloud.rows["gw"][0], Zone_Number=3))
    await runtime.gateways["gw"].async_refresh()
    assert ir.async_get(hass).async_get_issue(DOMAIN, "collision_" + entry.entry_id)
    assert "gwz3" not in runtime.added
    registry.async_remove(legacy.entity_id)
    runtime.reconcile()
    await hass.async_block_till_done()
    assert "gwz3" in runtime.added and not ir.async_get(hass).async_get_issue(
        DOMAIN, "collision_" + entry.entry_id
    )
    cloud.systems[0]["Gateway_SN"] = "other"
    cloud.rows["other"] = deepcopy(cloud.rows["gw"])
    other = await begin(hass, data={**LOGIN, "cloud_svc": "airease"})
    assert other["result"].state == ConfigEntryState.LOADED
    await runtime.inventory(datetime.now())
    assert ir.async_get(hass).async_get_issue(DOMAIN, "inventory_" + entry.entry_id)
    assert "other" not in runtime.gateways
    await hass.config_entries.async_unload(entry.entry_id)
    count = len(cloud.calls)
    await runtime.inventory(datetime.now())
    assert len(cloud.calls) == count


async def test_persisted_registry_restart_and_rollback(tmp_path, monkeypatch):
    """Restore a legacy registry from a disposable pre-import copy."""
    import shutil

    from conftest import boot, connect
    from homeassistant.helpers import area_registry as ar

    config = tmp_path / "config"
    config.mkdir()
    async with boot(config) as hass:
        area = ar.async_get(hass).async_get_or_create("Kitchen")
        registry = er.async_get(hass)
        previous = registry.async_get_or_create(
            "climate",
            DOMAIN,
            "gwz0",
            suggested_object_id="before",
            original_name="Main",
        )
        registry.async_update_entity(
            previous.entity_id, name="My room", area_id=area.id
        )
    shutil.copytree(config, tmp_path / "before")
    async with boot(config) as hass:
        connect(hass, monkeypatch)
        preview = await begin(hass, "import", {"rows": [ROW]})
        result = await submit(hass, preview, {})
        item = result["result"]
        assert item.state == ConfigEntryState.LOADED
    for _ in range(2):
        async with boot(config) as hass:
            cloud = connect(hass, monkeypatch)
            (saved,) = hass.config_entries.async_entries(DOMAIN)
            assert saved.entry_id == item.entry_id
            assert await hass.config_entries.async_setup(saved.entry_id)
            await hass.async_block_till_done()
            restored = er.async_get(hass).async_get(previous.entity_id)
            assert restored.name == "My room" and restored.area_id == area.id
            assert (
                restored.unique_id == "gwz0"
                and restored.config_entry_id == item.entry_id
            )
            assert hass.states.get(previous.entity_id).state == "heat"
            assert not cloud.puts
    async with boot(tmp_path / "before") as hass:
        assert not hass.config_entries.async_entries(DOMAIN)
        old = er.async_get(hass).async_get(previous.entity_id)
        assert old.config_entry_id is None and old.unique_id == "gwz0"
        assert old.area_id == area.id and old.name == "My room"


async def test_invalid_yaml(hass, cloud):
    from custom_components.myicomfort import async_setup

    assert await async_setup(hass, {"climate": [ROW, dict(ROW, zone=0.5)]})
    assert ir.async_get(hass).async_get_issue(DOMAIN, "invalid_yaml")
    assert not cloud.calls


async def test_removal(hass, entry, cloud):
    registry = er.async_get(hass)
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert not hass.config_entries.async_entries(DOMAIN)
    assert not registry.async_get_entity_id("climate", DOMAIN, "gwz0")
    assert not hass.states.async_entity_ids("climate")


async def test_same_gateway_disjoint_zones(hass, entry, cloud):
    cloud.rows["gw"] = [dict(cloud.rows["gw"][0], Zone_Number=2)]
    result = await begin(hass, data={**LOGIN, "cloud_svc": "airease"})
    assert result["errors"]["base"] == "mapping"


@pytest.mark.parametrize("stop_on", ["GetSystemsInfo", "GetTStatInfoList"])
async def test_inventory_unload_race(hass, entry, cloud, stop_on):
    import asyncio
    from datetime import datetime

    runtime = entry.runtime_data
    cloud.systems.append({"Gateway_SN": "second"})
    cloud.rows["second"] = deepcopy(cloud.rows["gw"])
    ready = asyncio.Event()
    release = asyncio.Event()

    async def delayed(path):
        if path == stop_on:
            ready.set()
            await release.wait()

    cloud.hook = delayed
    task = asyncio.create_task(runtime.inventory(datetime.now()))
    async with asyncio.timeout(2):
        await ready.wait()
        await hass.config_entries.async_unload(entry.entry_id)
        release.set()
        await task
    assert not any(g._listeners for g in runtime.gateways.values())


@pytest.mark.parametrize("username,password", [("", "x"), ("a:b", "x"), ("a", "")])
async def test_invalid_login_never_calls_cloud(hass, cloud, username, password):
    form = await begin(hass, data=dict(LOGIN, username=username, password=password))
    assert form["errors"] == {"base": "invalid_auth"} and not cloud.calls


@pytest.mark.parametrize(
    "field,error",
    [
        ("Zone_Number", "mapping"),
        ("Away_Mode", "no_devices"),
        ("Heat_Set_Point", "no_devices"),
        ("Operation_Mode", "no_devices"),
        ("Pref_Temp_Units", "no_devices"),
    ],
)
async def test_safe_setup_diagnostics(hass, cloud, caplog, field, error):
    for row in cloud.rows["gw"]:
        row[field] = "private-response"
    cloud.systems[0]["Gateway_SN"] = "private-gateway"
    cloud.rows["private-gateway"] = cloud.rows.pop("gw")
    result = await begin(
        hass, data=dict(LOGIN, username="private-user", password="private-password")
    )
    assert result["errors"] == {"base": error}
    assert f"iComfort setup check failed. {field}" in caplog.text
    assert "private-" not in caplog.text and "UserId" not in caplog.text
    assert not hass.config_entries.async_entries(DOMAIN)


async def test_one_unusable_gateway(hass, cloud, caplog):
    cloud.systems.insert(0, {"Gateway_SN": "bad"})
    cloud.rows["bad"] = []
    cloud.rows["gw"][1]["Away_Mode"] = None
    cloud.rows["gw"][0]["System_Status"] = 5
    result = await begin(hass, data=LOGIN)
    await hass.async_block_till_done()
    item = result["result"]
    assert item.state == ConfigEntryState.LOADED
    assert "System_Status missing or unsupported code" in caplog.text
    assert (
        "tStatInfo empty" in caplog.text and "skipped a zone. Away_Mode" in caplog.text
    )
    form = await begin(hass, "reauth", dict(item.data), entry_id=item.entry_id)
    result = await submit(hass, form, dict(LOGIN, password="new"))
    assert (
        result["reason"] == "reauth_successful"
        and item.state == ConfigEntryState.LOADED
    )
    cloud.rows["bad"] = deepcopy(cloud.rows["gw"])
    await item.runtime_data.gateways["bad"].async_refresh()
    await hass.async_block_till_done()
    assert "badz0" in item.runtime_data.added


@pytest.mark.parametrize("target", ["GetSystemsInfo", "gw"])
async def test_import_retry_timer_and_cancel(hass, cloud, monkeypatch, target):
    import asyncio
    from unittest.mock import AsyncMock

    delays = asyncio.Queue()
    release = asyncio.Queue()

    async def wait(seconds):
        delays.put_nowait(seconds)
        await release.get()

    timer = AsyncMock(side_effect=wait)
    monkeypatch.setattr("custom_components.myicomfort.config_flow.sleep", timer)
    cloud.failed[target] = 503
    async with asyncio.timeout(5):
        form = await begin(hass, "import", {"rows": [ROW]})
        assert form["progress_action"] == "retry_import"
        assert await delays.get() == 60
        assert (await submit(hass, form, None))["step_id"] == "import_retry"
        release.put_nowait(True)
        assert await delays.get() == 120
        hass.config_entries.flow.async_abort(form["flow_id"])
        await asyncio.sleep(0)
        assert release.empty()
        form = await begin(hass, "import", {"rows": [ROW]})
        assert await delays.get() == 60
        cloud.failed.clear()
        release.put_nowait(True)
        await asyncio.sleep(0)
        await hass.async_block_till_done()
        preview = await submit(hass, form, None)
    assert preview["step_id"] == "confirm" and not hass.config_entries.async_entries(
        DOMAIN
    )
    assert (await submit(hass, preview, {}))["result"].data["selection"] == {"gw": [0]}
    assert not cloud.puts


async def test_import_auth_preserves_positions_and_names(hass, cloud):
    cloud.systems.insert(0, {"Gateway_SN": "bad"})
    cloud.rows["bad"] = []
    cloud.failed["GetSystemsInfo"] = 401
    old = er.async_get(hass).async_get_or_create(
        "climate",
        DOMAIN,
        "gwz0",
        suggested_object_id="first_floor",
        original_name="First floor",
    )
    row = dict(ROW, system=1, name="First floor")
    form = await begin(hass, "import", {"rows": [row]})
    assert (
        form["errors"] == {"base": "invalid_auth"} and form["step_id"] == "import_auth"
    )
    assert not ir.async_get(hass).async_get_issue(DOMAIN, "migration_0")
    assert_password_field(form)
    cloud.failed.clear()
    preview = await submit(hass, form, {"password": "corrected"})
    assert preview["description_placeholders"]["zones"] == "First floor → gwz0"
    item = (await submit(hass, preview, {}))["result"]
    assert item.data["password"] == "corrected" and item.data["selection"] == {
        "gw": [0]
    }
    entity_id = er.async_get(hass).async_get_entity_id("climate", DOMAIN, "gwz0")
    assert entity_id == old.entity_id == "climate.first_floor"
    assert er.async_get(hass).async_get(entity_id).original_name == "First floor"
    assert (
        hass.states.get(entity_id).attributes["friendly_name"]
        == "Lennox gw First floor"
    )
    assert not cloud.puts


async def test_gateway_http_rejection_isolated_but_auth_is_account_wide(hass, cloud):
    cloud.systems.append({"Gateway_SN": "bad"})
    cloud.failed["bad"] = 401
    form = await begin(hass, data=LOGIN)
    assert form["errors"] == {"base": "invalid_auth"}
    cloud.failed["bad"] = 404
    item = (await submit(hass, form, LOGIN))["result"]
    assert item.state == ConfigEntryState.LOADED
    assert item.runtime_data.gateways["gw"].last_update_success
    assert not item.runtime_data.gateways["bad"].last_update_success


async def test_partial_inventory_setup_explains_missing_reading(hass, cloud, caplog):
    cloud.systems.insert(0, None)
    cloud.rows["gw"][0]["Indoor_Temp"] = "unreported-private"
    entry = (await begin(hass, data=LOGIN))["result"]
    await hass.async_block_till_done()
    assert entry.state == ConfigEntryState.LOADED
    assert "Gateway_SN missing or invalid" in caplog.text
    assert "Indoor_Temp missing or invalid" in caplog.text
    assert "unreported-private" not in caplog.text
    entity = er.async_get(hass).async_get_entity_id("climate", DOMAIN, "gwz0")
    state = hass.states.get(entity)
    assert state.state == "heat" and state.attributes.get("current_temperature") is None
    assert state.attributes["temperature"] == 67


@pytest.mark.parametrize("bad", ["inventory", "zones"])
async def test_damaged_identity_never_shifts_import(hass, cloud, bad):
    if bad == "inventory":
        cloud.systems.insert(0, None)
    else:
        cloud.rows["gw"].append({"Zone_Number": 0})
    result = await begin(hass, "import", {"rows": [dict(ROW, zone=1)]})
    assert result["reason"] == "mapping" and not hass.config_entries.async_entries(
        DOMAIN
    )
    assert not cloud.puts


async def test_empty_cloud_document_during_import_recovers(hass, cloud, monkeypatch):
    import asyncio

    resume = asyncio.Event()

    async def wait(seconds):
        await resume.wait()

    monkeypatch.setattr("custom_components.myicomfort.config_flow.sleep", wait)
    cloud.rows["gw"] = []
    form = await begin(hass, "import", {"rows": [ROW]})
    assert form["progress_action"] == "retry_import"
    assert not ir.async_get(hass).async_get_issue(DOMAIN, "migration_0")
    from conftest import Cloud

    cloud.rows = Cloud().rows
    resume.set()
    await asyncio.sleep(0)
    await hass.async_block_till_done()
    preview = await submit(hass, form, None)
    assert preview["step_id"] == "confirm" and not hass.config_entries.async_entries(
        DOMAIN
    )


@pytest.mark.parametrize("status", [302, 403, 404, 429, 500])
@pytest.mark.parametrize("discovery", [True, False])
async def test_http_setup_error_is_safe_and_specific(
    hass, cloud, caplog, status, discovery
):
    serial = "private-gateway"
    cloud.systems = [{"Gateway_SN": serial}]
    cloud.rows[serial] = cloud.rows.pop("gw")
    cloud.failed["GetSystemsInfo" if discovery else serial] = status
    result = await begin(
        hass, data=dict(LOGIN, username="private-user", password="private-password")
    )
    assert result["errors"] == {"base": "cannot_connect"}
    stage = "gateway discovery" if discovery else "thermostat status"
    warnings = [
        r.getMessage() for r in caplog.records if "iComfort setup" in r.getMessage()
    ]
    assert warnings == [f"iComfort setup check failed. HTTP {status} during {stage}"]
    assert "private-" not in caplog.text
    assert all(not args["allow_redirects"] for _, _, args in cloud.calls)
    assert not hass.config_entries.async_entries(DOMAIN)


@pytest.mark.parametrize("timeout", [True, False])
async def test_setup_transport_errors_exclude_exception_content(
    hass, cloud, caplog, timeout
):
    import aiohttp

    async def fail(path):
        error = TimeoutError if timeout else aiohttp.ClientConnectionError
        raise error("private-body https://private-host/")

    cloud.hook = fail
    result = await begin(hass, data=LOGIN)
    assert result["errors"] == {"base": "cannot_connect"}
    reason = "request timed out" if timeout else "network request failed"
    assert f"{reason} during gateway discovery" in caplog.text
    assert "private-" not in caplog.text
