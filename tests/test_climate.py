import asyncio
import json
from copy import deepcopy
from datetime import datetime

import pytest
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from custom_components.myicomfort import async_remove_config_entry_device
from custom_components.myicomfort.coordinator import Command
from custom_components.myicomfort.diagnostics import async_get_config_entry_diagnostics


def eid(hass, uid="gwz0"):
    return er.async_get(hass).async_get_entity_id("climate", "myicomfort", uid)


async def service(hass, name, uid="gwz0", **kwargs):
    await hass.services.async_call(
        "climate", "set_" + name, {"entity_id": eid(hass, uid), **kwargs}, blocking=True
    )


async def test_combined(hass, entry, cloud):
    assert len(cloud.calls) == 2
    assert hass.states.get(eid(hass)).state == "heat"
    await service(hass, "temperature", hvac_mode="cool", temperature=72)
    assert len(cloud.puts) == 1
    assert cloud.puts[0]["json"] == {
        "Operation_Mode": 2,
        "Heat_Set_Point": 67,
        "Cool_Set_Point": 72,
        "GatewaySN": "gw",
        "Zone_Number": 0,
        "Pref_Temp_Units": 0,
        "Fan_Mode": 0,
    }
    state = hass.states.get(eid(hass))
    assert state.state == "cool" and state.attributes["temperature"] == 72
    assert len(cloud.calls) == 5


def gateway(entry):
    return entry.runtime_data.gateways["gw"]


async def test_shapes_and_transitions(hass, entry, cloud):
    await service(
        hass,
        "temperature",
        hvac_mode="heat_cool",
        target_temp_low=65,
        target_temp_high=78,
    )
    state = hass.states.get(eid(hass))
    assert (
        state.attributes["target_temp_low"] == 65
        and state.attributes["target_temp_high"] == 78
    )
    for mode in ("heat_cool", "off"):
        await service(hass, "hvac_mode", hvac_mode=mode)
        before = len(cloud.calls)
        with pytest.raises(ServiceValidationError):
            await service(hass, "temperature", temperature=70)
        # Only a fresh status read establishes whether the wall mode changed.
        assert len(cloud.calls) == before + 1 and cloud.calls[-1][0] == "GET"
    assert hass.states.get(eid(hass)).attributes["hvac_action"] == "off"
    await service(hass, "temperature", temperature=70, hvac_mode="heat")
    for args in (
        {"temperature": float("nan")},
        {"temperature": 100},
        {"hvac_mode": "heat", "target_temp_low": 60, "target_temp_high": 77},
        {"hvac_mode": "heat_cool", "target_temp_low": 78, "target_temp_high": 78},
        {"hvac_mode": "auto", "temperature": 75},
    ):
        before = len(cloud.calls)
        with pytest.raises(ServiceValidationError):
            await service(hass, "temperature", **args)
        assert len(cloud.calls) == before


async def test_fresh_merge_and_raw_modes(hass, entry, cloud):
    z = cloud.rows["gw"][0]
    z.update(Operation_Mode=2, Cool_Set_Point=76)
    cloud.rows["gw"].reverse()
    await service(hass, "fan_mode", fan_mode="on")
    payload = cloud.puts[0]["json"]
    assert (
        payload["Operation_Mode"] == 2
        and payload["Cool_Set_Point"] == 76
        and payload["Zone_Number"] == 0
    )
    state = hass.states.get(eid(hass, "gwz1"))
    assert (
        state.state == "heat"
        and state.attributes["system_waiting"]
        and state.attributes["hvac_action"] == "idle"
    )
    assert state.attributes["fan_mode"] == "Circulate"
    await service(hass, "temperature", "gwz1", hvac_mode="heat", temperature=68)
    assert cloud.puts[-1]["json"]["Operation_Mode"] == 4
    assert cloud.puts[-1]["json"]["Heat_Set_Point"] == 68


async def test_away(hass, entry, cloud):
    await service(hass, "preset_mode", preset_mode="away")
    assert cloud.puts[0]["params"] == {"gatewaysn": "gw", "awaymode": "1"}
    assert hass.states.get(eid(hass, "gwz1")).attributes["preset_mode"] == "away"
    for name, args in [
        ("fan_mode", {"fan_mode": "on"}),
        ("temperature", {"temperature": 70}),
        ("hvac_mode", {"hvac_mode": "off"}),
    ]:
        with pytest.raises(ServiceValidationError):
            await service(hass, name, **args)
    assert len(cloud.puts) == 1
    await service(hass, "preset_mode", preset_mode="none")
    assert hass.states.get(eid(hass, "gwz1")).attributes["preset_mode"] == "none"
    await service(hass, "fan_mode", fan_mode="Circulate")
    assert cloud.puts[-1]["json"]["Fan_Mode"] == 2


async def test_rejected_and_ambiguous(hass, entry, cloud, monkeypatch):
    g = gateway(entry)
    cloud.apply = False
    monkeypatch.setattr(
        "custom_components.myicomfort.coordinator.VERIFY_DELAYS", (0, 0, 0)
    )
    cloud.ack = False
    with pytest.raises(HomeAssistantError, match=".*") as err:
        await service(hass, "temperature", temperature=70)
    assert err.value.translation_key == "rejected" and g.pending is None
    cloud.failed["SetTStatInfo"] = 503
    with pytest.raises(HomeAssistantError) as err:
        await service(hass, "temperature", temperature=70)
    assert err.value.translation_key == "uncertain" and len(cloud.puts) == 2
    assert g.data.get(0).settings.heat == 67 and g.reads == 6
    cloud.failed.clear()
    with pytest.raises(ServiceValidationError):
        await g.execute(0, Command(fan=1))
    assert len(cloud.puts) == 2
    cloud.apply = cloud.ack = True
    monkeypatch.setattr(
        "custom_components.myicomfort.coordinator.monotonic",
        lambda: g.pending.deadline + 1 if g.pending else 1,
    )
    await g.execute(0, Command(fan=1))
    assert cloud.puts[-1]["json"]["Heat_Set_Point"] == 67


async def test_lag_and_timeout(hass, entry, cloud, monkeypatch):
    g = gateway(entry)
    cloud.apply = False
    monkeypatch.setattr(
        "custom_components.myicomfort.coordinator.VERIFY_DELAYS", (0, 0, 0)
    )
    with pytest.raises(HomeAssistantError):
        await g.execute(0, Command(fan=1))
    assert len(cloud.puts) == 1 and g.pending and g.reads == 5
    cloud.rows["gw"][0]["Fan_Mode"] = 1
    await g.async_refresh()
    assert not g.pending
    monkeypatch.setattr("custom_components.myicomfort.coordinator.VERIFY_SECONDS", 0)
    with pytest.raises(HomeAssistantError):
        await g.execute(0, Command(fan=0))
    assert not g.last_update_success


async def test_concurrency_and_cancel(hass, entry, cloud):
    g = gateway(entry)
    started = asyncio.Event()
    release = asyncio.Event()

    async def wait(path):
        if path == "SetTStatInfo":
            started.set()
            await release.wait()

    cloud.hook = wait
    first = asyncio.create_task(g.execute(0, Command(temperature=70)))
    await started.wait()
    second = asyncio.create_task(g.execute(0, Command(fan=1)))
    poll = asyncio.create_task(g.async_refresh())
    release.set()
    async with asyncio.timeout(3):
        await asyncio.gather(first, second, poll)
    assert len(cloud.puts) == 2 and cloud.puts[-1]["json"]["Heat_Set_Point"] == 70
    release.clear()
    started.clear()
    task = asyncio.create_task(g.execute(0, Command(temperature=71)))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    with pytest.raises(ServiceValidationError):
        await g.execute(0, Command(fan=2))
    assert g.pending and g.data.get(0).settings.heat == 70


async def test_snapshot_recovery(hass, entry, cloud, caplog):
    g = gateway(entry)
    z = cloud.rows["gw"][0]
    for key, value in (
        ("Operation_Mode", -1),
        ("Fan_Mode", 9),
        ("Pref_Temp_Units", 8),
        ("Heat_Set_Point", None),
    ):
        old = z[key]
        z[key] = value
        await g.async_refresh()
        if key == "Operation_Mode":
            assert hass.states.get(eid(hass)).attributes["cloud_stale"]
            await g.async_refresh()
        assert hass.states.get(eid(hass)).state == "unavailable"
        assert hass.states.get(eid(hass, "gwz1")).state == "heat"
        z[key] = old
    assert caplog.text.count("zone 0 missing") == 1
    z.update(Indoor_Humidity=None, Indoor_Temp=73)
    await g.async_refresh()
    attrs = hass.states.get(eid(hass)).attributes
    assert attrs["current_temperature"] == 73 and "current_humidity" not in attrs
    cloud.failed["gw"] = 503
    await g.async_refresh()
    assert hass.states.get(eid(hass)).attributes["cloud_stale"]
    await g.async_refresh()
    assert (
        not g.last_update_success and hass.states.get(eid(hass)).state == "unavailable"
    )
    with pytest.raises(ServiceValidationError):
        await g.execute(0, Command(fan=1))
    cloud.failed.clear()
    await g.async_refresh()
    assert hass.states.get(eid(hass)).state == "heat"


async def test_new_zone_and_gateway(hass, entry, cloud):
    runtime = entry.runtime_data
    g = gateway(entry)
    cloud.rows["gw"].append(dict(cloud.rows["gw"][0], Zone_Number=7))
    await g.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(eid(hass, "gwz7")).state == "heat"
    cloud.systems.append({"Gateway_SN": "second"})
    cloud.rows["second"] = deepcopy(cloud.rows["gw"])
    await runtime.inventory(datetime.now())
    await hass.async_block_till_done()
    assert hass.states.get(eid(hass, "secondz7")).state == "heat"
    device = dr.async_get(hass).async_get(
        er.async_get(hass).async_get(eid(hass, "secondz7")).device_id
    )
    assert not await async_remove_config_entry_device(hass, entry, device)
    cloud.systems.pop()
    await runtime.inventory(datetime.now())
    assert not await async_remove_config_entry_device(hass, entry, device)
    assert hass.states.get(eid(hass, "secondz7")).state == "heat"
    await runtime.inventory(datetime.now())
    assert await async_remove_config_entry_device(hass, entry, device)
    assert hass.states.get(eid(hass, "secondz7")).state == "unavailable"
    cloud.systems.append({"Gateway_SN": "second"})
    await runtime.inventory(datetime.now())
    assert hass.states.get(eid(hass, "secondz7")).state == "heat"
    assert len(runtime.added) == 6


async def test_units(hass, entry, cloud):
    z = cloud.rows["gw"][0]
    z.update(Pref_Temp_Units=1, Indoor_Temp=20, Heat_Set_Point=19, Cool_Set_Point=25)
    with pytest.raises(ServiceValidationError):
        await service(hass, "temperature", temperature=68)
    assert (
        not cloud.puts
        and hass.states.get(eid(hass)).attributes["current_temperature"] == 68
    )
    await service(hass, "temperature", temperature=68)
    assert cloud.puts[-1]["json"]["Heat_Set_Point"] == 20
    assert cloud.puts[-1]["json"]["Pref_Temp_Units"] == 1
    assert hass.states.get(eid(hass, "gwz1")).attributes["temperature"] == 67


async def test_session_and_diagnostics(hass, entry, cloud):
    runtime = entry.runtime_data
    session = async_get_clientsession(hass)
    assert runtime.client.session is session
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert diagnostics["gateways"][0]["reads"] == 1
    for secret in ("demo", "fake", "gw", "authorization", "lennox", entry.entry_id):
        assert secret not in json.dumps(diagnostics).lower()
    await hass.config_entries.async_unload(entry.entry_id)
    assert (
        runtime.closed and not session.closed and not runtime.gateways["gw"]._listeners
    )


async def test_command_errors(hass, entry, cloud):
    g = gateway(entry)
    with pytest.raises(ServiceValidationError):
        await g.execute(99, Command(fan=1))
    with pytest.raises(ServiceValidationError):
        await g.execute(0, Command(temperature=70, high=78))
    await g.execute(0, Command(away=False))
    cloud.rows["gw"][1]["Fan_Mode"] = 9
    with pytest.raises(ServiceValidationError):
        await g.execute(0, Command(away=True))
    cloud.failed["gw"] = 503
    with pytest.raises(HomeAssistantError):
        await g.execute(0, Command(fan=1))
    assert not g.last_update_success and not cloud.puts


async def test_failed_verification(hass, entry, cloud, monkeypatch):
    monkeypatch.setattr(
        "custom_components.myicomfort.coordinator.VERIFY_DELAYS", (0, 0, 0)
    )
    g = gateway(entry)

    async def fail_after_put(path):
        if path == "SetTStatInfo":
            cloud.failed["GetTStatInfoList"] = 503

    cloud.hook = fail_after_put
    with pytest.raises(HomeAssistantError):
        await g.execute(0, Command(temperature=70))
    assert not g.last_update_success and g.data.get(0).settings.heat == 67
    assert g.pending and len(cloud.puts) == 1
    cloud.failed.clear()
    await g.async_refresh()
    assert g.pending is None and g.data.get(0).settings.heat == 70


async def test_auth_and_inventory(hass, entry, cloud):
    runtime = entry.runtime_data
    cloud.failed["GetSystemsInfo"] = 503
    await runtime.inventory(datetime.now())
    assert runtime.present == {"gw"}
    cloud.failed["GetSystemsInfo"] = 401
    await runtime.inventory(datetime.now())
    cloud.failed["SetTStatInfo"] = 401
    with pytest.raises(HomeAssistantError):
        await gateway(entry).execute(0, Command(fan=1))
    await hass.async_block_till_done()
    assert len(hass.config_entries.flow.async_progress_by_handler("myicomfort")) == 1


@pytest.mark.parametrize("count", [1, 2, 3, 4, 8])
async def test_poll_counts(hass, cloud, entry, count):
    cloud.rows["gw"] = [dict(cloud.rows["gw"][0], Zone_Number=i) for i in range(count)]
    cloud.calls.clear()
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    g = gateway(entry)
    assert len(entry.runtime_data.added) == count
    assert len(cloud.calls) == 2 and g.update_interval.total_seconds() == 60
    await g.async_refresh()
    assert len(cloud.calls) == 3
    for n in range(count):
        assert (
            hass.states.get(eid(hass, f"gwz{n}")).attributes["current_temperature"]
            == 71
        )
    assert len(cloud.calls) == 3


async def test_guard_missing_zone_and_bad_service_shape(entry):
    from custom_components.myicomfort.climate import ComfortClimate

    entity = ComfortClimate(gateway(entry), 99)
    assert not entity.available and entity.hvac_mode is entity.hvac_action is None
    with pytest.raises(ServiceValidationError):
        await entity.async_set_temperature()
    with pytest.raises(ServiceValidationError):
        await entity.async_set_preset_mode("unknown")


def readme_examples():
    import re
    from pathlib import Path

    import yaml

    blocks = re.findall(
        r"```yaml\n(.*?)```",
        (Path(__file__).parents[1] / "README.md").read_text(),
        re.DOTALL,
    )
    return [yaml.safe_load(block) for block in blocks]


async def test_documented_thermostat_card(hass, entry):
    (card,) = [item for item in readme_examples() if "action" not in item]
    assert card["type"] == "thermostat"
    assert card["entity"] == "climate.downstairs"
    attrs = hass.states.get(eid(hass)).attributes
    features = {feature["type"]: feature for feature in card["features"]}
    assert len(features) == len(card["features"]) == 3
    for key in ("hvac_modes", "fan_modes", "preset_modes"):
        feature = features["climate-" + key.replace("_", "-")]
        assert set(feature[key]) == set(attrs[key])


async def test_documented_actions(hass, entry, cloud):
    actions = [item for item in readme_examples() if "action" in item]
    assert len(actions) == 3
    for action in actions:
        if action["action"] == "climate.set_preset_mode":
            await service(hass, "preset_mode", preset_mode="away")
        await hass.services.async_call(
            "climate",
            action["action"].split(".")[1],
            {**action["data"], "entity_id": eid(hass)},
            blocking=True,
        )
    assert len(cloud.puts) == 4
    assert hass.states.get(eid(hass)).attributes["preset_mode"] == "none"


async def test_readback_timeout_mid_request(hass, entry, cloud, monkeypatch):
    g = gateway(entry)

    async def stall(path):
        if path == "GetTStatInfoList" and cloud.puts:
            await asyncio.Event().wait()

    cloud.hook = stall
    monkeypatch.setattr("custom_components.myicomfort.coordinator.VERIFY_SECONDS", 0.05)
    with pytest.raises(HomeAssistantError):
        await g.execute(0, Command(fan=1))
    assert hass.states.get(eid(hass)).state == "unavailable"
    assert g.pending and len(cloud.puts) == 1
    cloud.hook = None
    await g.async_refresh()
    assert hass.states.get(eid(hass)).attributes["fan_mode"] == "on"


async def test_monitor_guard(hass, entry, cloud, monkeypatch):
    from custom_components.myicomfort import _client
    from custom_components.myicomfort._client.exceptions import Rejected

    monkeypatch.setattr(_client, "READ_ONLY", True)
    g = gateway(entry)
    await g.async_refresh()
    assert (await async_get_config_entry_diagnostics(hass, entry))["read_only"]
    before = len(cloud.calls)
    for name, kwargs in (
        ("temperature", {"temperature": 69}),
        ("hvac_mode", {"hvac_mode": "cool"}),
        ("fan_mode", {"fan_mode": "on"}),
        ("preset_mode", {"preset_mode": "away"}),
    ):
        with pytest.raises(ServiceValidationError) as error:
            await service(hass, name, **kwargs)
        assert error.value.translation_key == "read_only"
    with pytest.raises(Rejected):
        await g.client.set_away(g.data, True)
    assert len(cloud.calls) == before and not cloud.puts


@pytest.mark.parametrize(
    "ack", [{"ReturnStatus": "SUCCESS"}, 0, None, "", {"Success": True, "Message": ""}]
)
async def test_unknown_ack_requires_matching_readback(hass, entry, cloud, ack):
    cloud.ack = ack
    await service(hass, "temperature", temperature=70)
    assert [p for _, p, _ in cloud.calls[2:]] == [
        "GetTStatInfoList",
        "SetTStatInfo",
        "GetTStatInfoList",
    ]
    assert hass.states.get(eid(hass)).attributes["temperature"] == 70
    assert not gateway(entry).pending
    await service(hass, "fan_mode", fan_mode="on")
    assert len(cloud.puts) == 2 and cloud.puts[-1]["json"]["Heat_Set_Point"] == 70


async def test_delayed_confirmation(hass, entry, cloud, monkeypatch):
    from unittest.mock import AsyncMock, Mock

    from custom_components.myicomfort import coordinator

    cloud.ack = None
    cloud.apply = False

    async def delay(seconds):
        if seconds == 10:
            cloud.rows["gw"][0]["Fan_Mode"] = 1

    timer = AsyncMock(side_effect=delay)
    monkeypatch.setattr(
        coordinator, "asyncio", Mock(sleep=timer, timeout=asyncio.timeout)
    )
    await service(hass, "fan_mode", fan_mode="on")
    assert [call.args[0] for call in timer.await_args_list] == [0, 2, 10]
    assert len(cloud.puts) == 1 and not gateway(entry).pending


@pytest.mark.parametrize("heat", [77, 78])
async def test_single_mode_overlap(hass, entry, cloud, heat):
    await service(hass, "temperature", temperature=heat)
    assert cloud.puts[-1]["json"]["Cool_Set_Point"] == 77
    await gateway(entry).async_refresh()
    assert hass.states.get(eid(hass)).attributes["temperature"] == heat
    await service(hass, "fan_mode", fan_mode="on")
    with pytest.raises(ServiceValidationError) as exc:
        await service(hass, "hvac_mode", hvac_mode="heat_cool")
    assert exc.value.translation_key == "range" and len(cloud.puts) == 2
    await service(hass, "preset_mode", "gwz1", preset_mode="away")
    assert hass.states.get(eid(hass)).attributes["preset_mode"] == "away"


async def test_unknown_action(hass, entry, cloud):
    cloud.rows["gw"][0]["System_Status"] = 4
    await gateway(entry).async_refresh()
    state = hass.states.get(eid(hass))
    assert state.state == "heat" and state.attributes.get("hvac_action") is None
    assert state.attributes.get("system_waiting") is None


async def test_away_exit_with_bad_sibling(hass, entry, cloud):
    await service(hass, "preset_mode", preset_mode="away")
    cloud.rows["gw"][1]["Fan_Mode"] = None
    cloud.ack = None
    await service(hass, "preset_mode", preset_mode="none")
    assert cloud.puts[-1]["params"]["awaymode"] == "0"
    assert hass.states.get(eid(hass)).attributes["preset_mode"] == "none"
    assert hass.states.get(eid(hass, "gwz1")).state == "unavailable"
    assert not gateway(entry).pending


async def test_emergency_heat_explicit_exit(hass, entry, cloud):
    await service(hass, "hvac_mode", "gwz1", hvac_mode="heat")
    assert len(cloud.puts) == 1 and cloud.puts[-1]["json"]["Operation_Mode"] == 1
    assert gateway(entry).data.get(1).settings.mode == 1


@pytest.mark.parametrize(
    "mode,expected", [("heat_cool", (66, 78)), ("heat", (70, 77)), ("cool", (67, 70))]
)
async def test_homekit_shape(hass, entry, cloud, mode, expected):
    await service(
        hass,
        "temperature",
        hvac_mode=mode,
        temperature=70,
        target_temp_low=66,
        target_temp_high=78,
    )
    payload = cloud.puts[-1]["json"]
    assert (payload["Heat_Set_Point"], payload["Cool_Set_Point"]) == expected


async def test_fresh_wall_mode_and_away(hass, entry, cloud):
    await service(hass, "preset_mode", preset_mode="away")
    for z in cloud.rows["gw"]:
        z.update(Away_Mode=0, Operation_Mode=3)
    await service(hass, "temperature", target_temp_low=66, target_temp_high=78)
    assert cloud.puts[-1]["json"]["Operation_Mode"] == 3
    cloud.rows["gw"][0]["Away_Mode"] = 1
    with pytest.raises(ServiceValidationError) as exc:
        await service(hass, "fan_mode", fan_mode="on")
    assert exc.value.translation_key == "away" and len(cloud.puts) == 2


async def test_inventory_grace_rechecks_before_control(hass, entry, cloud):
    runtime = entry.runtime_data
    cloud.systems.clear()
    await runtime.inventory(datetime.now())
    assert not hass.states.get(eid(hass)).attributes["gateway_listed"]
    for temp in (72, 73):
        cloud.rows["gw"][0]["Indoor_Temp"] = temp
        await gateway(entry).async_refresh()
        assert hass.states.get(eid(hass)).attributes["current_temperature"] == temp
    with pytest.raises(ServiceValidationError) as exc:
        await service(hass, "fan_mode", fan_mode="on")
    assert exc.value.translation_key == "unlisted"
    assert not cloud.puts and gateway(entry).active
    cloud.systems.append({"Gateway_SN": "gw"})
    cloud.rows["gw"][0]["Heat_Set_Point"] = 69
    cloud.calls.clear()
    await service(hass, "fan_mode", fan_mode="on")
    assert [name for _, name, _ in cloud.calls] == [
        "GetSystemsInfo",
        "GetTStatInfoList",
        "SetTStatInfo",
        "GetTStatInfoList",
    ]
    assert cloud.puts[0]["json"]["Heat_Set_Point"] == 69
    assert hass.states.get(eid(hass)).attributes["gateway_listed"]


async def test_converted_targets_round_only_requested_values(
    hass, entry, cloud, monkeypatch
):
    g = gateway(entry)
    z = cloud.rows["gw"][0]
    z.update(Pref_Temp_Units=1, Indoor_Temp=20, Heat_Set_Point=19, Cool_Set_Point=25.2)
    await g.async_refresh()
    await service(hass, "temperature", temperature=70)
    assert cloud.puts[-1]["json"]["Heat_Set_Point"] == 21.0
    assert cloud.puts[-1]["json"]["Cool_Set_Point"] == 25.2
    await service(hass, "fan_mode", fan_mode="on")
    assert not g.pending
    monkeypatch.setattr(
        "custom_components.myicomfort.coordinator.VERIFY_DELAYS", (0, 0, 0)
    )

    async def mismatch(path):
        if path == "GetTStatInfoList" and len(cloud.puts) == 3:
            z["Fan_Mode"] = 0

    cloud.hook = mismatch
    with pytest.raises(HomeAssistantError) as exc:
        await service(hass, "temperature", temperature=71)
    assert exc.value.translation_key == "uncertain" and g.pending


def test_conversion_cannot_escape_bounds_or_collapse_range():
    from custom_components.myicomfort._client.models import Settings, Zone

    z = Zone(0, Settings(1, 1, 0, 20, 25), False, 0, 21, None)
    for cmd in (Command(temperature=20.15), Command(mode=3, low=21.05, high=21.2)):
        with pytest.raises(ServiceValidationError) as exc:
            cmd.merge(z, (20.1, 25), converted=True)
        assert exc.value.translation_key == "range"


async def test_one_cloud_miss_and_recovery(hass, entry, cloud):
    g = gateway(entry)
    last = g.last_success
    cloud.failed["gw"] = 502
    await g.async_refresh()
    assert g.last_success == last and g.data.get(0) is None
    state = hass.states.get(eid(hass))
    assert state.state == "heat" and state.attributes["cloud_stale"]
    diag = await async_get_config_entry_diagnostics(hass, entry)
    assert diag["read_retries"] == 1 and diag["gateways"][0]["stale_zones"] == 2
    cloud.failed.clear()
    await g.async_refresh()
    assert g.last_success > last
    assert hass.states.get(eid(hass)).attributes["cloud_stale"] is False


async def test_expired_reading_never_gets_grace(hass, entry, cloud):
    g = gateway(entry)
    g.last_success -= 121
    cloud.failed["gw"] = 503
    await g.async_refresh()
    assert hass.states.get(eid(hass)).state == "unavailable"


async def test_partial_poll_recovery_never_merges_stale_fields(hass, entry, cloud):
    g = gateway(entry)
    zone = cloud.rows["gw"].pop(0)
    cloud.rows["gw"][0]["Indoor_Temp"] = 76
    await g.async_refresh()
    assert g.data.get(0) is None and g.data.display(0).temperature == 71
    assert hass.states.get(eid(hass)).attributes["cloud_stale"]
    other = hass.states.get(eid(hass, "gwz1"))
    assert (
        other.attributes["current_temperature"] == 76
        and not other.attributes["cloud_stale"]
    )
    zone.update(Heat_Set_Point=68, Operation_Mode=2)
    cloud.rows["gw"].append(zone)
    await service(hass, "fan_mode", fan_mode="on")
    payload = cloud.puts[0]["json"]
    assert payload["Heat_Set_Point"] == 68 and payload["Operation_Mode"] == 2
    assert not hass.states.get(eid(hass)).attributes["cloud_stale"]


async def test_cached_data_never_authorizes_write(hass, entry, cloud):
    g = gateway(entry)
    cloud.rows["gw"].pop(0)
    await g.async_refresh()
    with pytest.raises(ServiceValidationError) as err:
        await service(hass, "temperature", temperature=72)
    assert err.value.translation_key == "missing" and not cloud.puts
    assert hass.states.get(eid(hass)).state == "unavailable"


async def test_duplicate_sibling_blocks_writes_preserves_readings(hass, entry, cloud):
    g = gateway(entry)
    cloud.rows["gw"].append(dict(cloud.rows["gw"][1]))
    await g.async_refresh()
    assert hass.states.get(eid(hass)).state == "heat"
    assert hass.states.get(eid(hass, "gwz1")).state == "unavailable"
    assert (await async_get_config_entry_diagnostics(hass, entry))["gateways"][0][
        "ambiguous_identity"
    ]
    with pytest.raises(ServiceValidationError):
        await service(hass, "fan_mode", fan_mode="on")
    assert not cloud.puts


async def test_readback_survives_transient_gateway_outage(
    hass, entry, cloud, monkeypatch
):
    monkeypatch.setattr(
        "custom_components.myicomfort.coordinator.VERIFY_DELAYS", (0, 0, 0)
    )
    attempts = 0

    async def outage(path):
        nonlocal attempts
        if path == "GetTStatInfoList" and cloud.puts:
            attempts += 1
            if attempts < 3:
                cloud.failed["gw"] = 503
            else:
                cloud.failed.clear()

    cloud.hook = outage
    cloud.ack = None
    await service(hass, "temperature", temperature=69)
    assert attempts == 3 and len(cloud.puts) == 1
    assert not gateway(entry).pending
    assert hass.states.get(eid(hass)).attributes["temperature"] == 69


async def test_away_entry_requires_all_recent_siblings(hass, entry, cloud):
    cloud.rows["gw"].pop()
    await gateway(entry).async_refresh()
    with pytest.raises(ServiceValidationError):
        await service(hass, "preset_mode", preset_mode="away")
    assert not cloud.puts


async def test_identity_lost_during_readback_never_replays(
    hass, entry, cloud, monkeypatch
):
    monkeypatch.setattr(
        "custom_components.myicomfort.coordinator.VERIFY_DELAYS", (0, 0, 0)
    )

    async def corrupt(path):
        if path == "GetTStatInfoList" and cloud.puts:
            cloud.rows["gw"] = [{}]

    cloud.hook = corrupt
    with pytest.raises(HomeAssistantError) as exc:
        await service(hass, "temperature", temperature=69)
    assert exc.value.translation_key == "uncertain" and len(cloud.puts) == 1
    assert gateway(entry).pending and not gateway(entry).last_update_success
    assert hass.states.get(eid(hass)).state == "unavailable"


async def test_recheck_listing_cannot_redirect_or_activate_unknown_gateway(
    hass, entry, cloud
):
    runtime = entry.runtime_data
    cloud.systems.clear()
    await runtime.inventory(datetime.now())
    cloud.systems.append({"Gateway_SN": "different"})
    with pytest.raises(ServiceValidationError) as err:
        await service(hass, "fan_mode", fan_mode="on")
    assert err.value.translation_key == "unlisted"
    assert not await runtime.client.recheck_listing("different")
    assert not runtime.client.listed("different")
    assert not cloud.puts
    cloud.failed["GetSystemsInfo"] = 503
    with pytest.raises(HomeAssistantError) as err:
        await service(hass, "fan_mode", fan_mode="on")
    assert err.value.translation_key == "unavailable"
    assert not cloud.puts and not runtime.client.listed("gw")
    cloud.failed.clear()
    cloud.systems = [{"Gateway_SN": "gw"}]
    await runtime.inventory(datetime.now())
    assert hass.states.get(eid(hass)).attributes["gateway_listed"]


@pytest.mark.parametrize(
    "unit,request_temp,stored",
    [(1, 20.3, 20.5), (0, 70.5, 70), (0, 70.5, 71), (1, 20.3, 20.3)],
)
async def test_same_unit_precision_and_rounding(
    hass, entry, cloud, unit, request_temp, stored, monkeypatch
):
    from homeassistant.util.unit_system import METRIC_SYSTEM

    monkeypatch.setattr(
        "custom_components.myicomfort.coordinator.VERIFY_DELAYS", (0, 0, 0)
    )
    g = gateway(entry)
    z = cloud.rows["gw"][0]
    if unit:
        hass.config.units = METRIC_SYSTEM
        for row in cloud.rows["gw"]:
            row.update(
                Pref_Temp_Units=1, Indoor_Temp=20, Heat_Set_Point=19, Cool_Set_Point=25
            )
        await g.async_refresh()

    async def round_temperature(path):
        if path == "GetTStatInfoList" and cloud.puts:
            z["Heat_Set_Point"] = stored

    cloud.hook = round_temperature
    await service(hass, "temperature", temperature=request_temp)
    assert (
        len(cloud.puts) == 1 and cloud.puts[0]["json"]["Heat_Set_Point"] == request_temp
    )
    assert g.data.get(0).settings.heat == stored and not g.pending
    await service(hass, "fan_mode", fan_mode="on")
    assert cloud.puts[-1]["json"]["Heat_Set_Point"] == stored


@pytest.mark.parametrize(
    "requested,reported,other",
    [(67.2, 67, 77), (70.4, 70.3, 77), (70.4, 71, 77), (70.4, 70, 76)],
)
async def test_same_unit_mismatch_stays_uncertain(
    hass, entry, cloud, requested, reported, other, monkeypatch
):
    monkeypatch.setattr(
        "custom_components.myicomfort.coordinator.VERIFY_DELAYS", (0, 0, 0)
    )

    async def change(path):
        if path == "GetTStatInfoList" and cloud.puts:
            cloud.rows["gw"][0].update(Heat_Set_Point=reported, Cool_Set_Point=other)

    cloud.hook = change
    with pytest.raises(HomeAssistantError) as err:
        await service(hass, "temperature", temperature=requested)
    assert err.value.translation_key == "uncertain"
    assert gateway(entry).pending and len(cloud.puts) == 1


def test_rounded_range_must_stay_ordered_and_inside_limits():
    from dataclasses import replace

    from custom_components.myicomfort._client.models import Settings, Snapshot, Zone
    from custom_components.myicomfort.coordinator import Pending

    previous = Settings(1, 3, 0, 19, 25)
    requested = replace(previous, heat=20.2, cool=20.7)
    pending = Pending(0, requested, None, 1, frozenset({0}), previous, (18, 26))
    confirmed = replace(previous, heat=20, cool=20.5)
    snapshot = Snapshot("gw", (Zone(0, confirmed, False, 0, 21, None),))
    assert pending.matches(snapshot)
    assert not replace(pending, bounds=(20.1, 26)).matches(snapshot)
    collapsed = replace(pending, settings=replace(requested, heat=20.3))
    assert not collapsed.matches(
        Snapshot("gw", (Zone(0, replace(confirmed, heat=20.5), False, 0, 21, None),))
    )
