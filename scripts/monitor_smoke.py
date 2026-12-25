"""Exercise the exact ZIP in a disposable HA configuration."""

from pathlib import Path

import pytest
from conftest import LOGIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er

from custom_components import myicomfort
from custom_components.myicomfort._client.exceptions import Rejected
from custom_components.myicomfort.diagnostics import async_get_config_entry_diagnostics


async def test_archive(hass, cloud):
    assert Path(myicomfort.__file__).resolve().is_relative_to(Path.cwd())
    form = await hass.config_entries.flow.async_init(
        "myicomfort", context={"source": "user"}
    )
    assert form["step_id"] == "user"
    result = await hass.config_entries.flow.async_configure(form["flow_id"], LOGIN)
    await hass.async_block_till_done()
    entry = result["result"]
    assert entry.state == ConfigEntryState.LOADED
    gateway = entry.runtime_data.gateways["gw"]
    zone = er.async_get(hass).async_get_entity_id("climate", "myicomfort", "gwz0")
    assert hass.states.get(zone).state == "heat"
    assert hass.states.get(zone).attributes["temperature"] == 67
    cloud.rows["gw"][0]["Indoor_Temp"] = 72
    await gateway.async_refresh()
    assert hass.states.get(zone).attributes["current_temperature"] == 72
    cloud.failed["gw"] = 503
    await gateway.async_refresh()
    assert hass.states.get(zone).attributes["cloud_stale"]
    stale = await async_get_config_entry_diagnostics(hass, entry)
    assert stale["gateways"][0]["stale_zones"] == 2 and stale["read_retries"] == 1
    cloud.failed.clear()
    await gateway.async_refresh()
    assert not hass.states.get(zone).attributes["cloud_stale"]
    before = len(cloud.calls)
    for action, data in (
        ("set_hvac_mode", {"hvac_mode": "cool"}),
        ("set_temperature", {"temperature": 69}),
        ("set_fan_mode", {"fan_mode": "on"}),
        ("set_preset_mode", {"preset_mode": "away"}),
    ):
        with pytest.raises(ServiceValidationError) as err:
            await hass.services.async_call(
                "climate", action, {"entity_id": zone, **data}, blocking=True
            )
        assert err.value.translation_key == "read_only"
    with pytest.raises(Rejected):
        await gateway.client.update(gateway.data, 0, gateway.data.get(0).settings)
    await gateway.async_refresh()
    with pytest.raises(Rejected):
        await gateway.client.set_away(gateway.data, True)
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert diagnostics["read_only"] and diagnostics["gateways"][0]["writes"] == 0
    assert len(cloud.calls) == before + 1 and not cloud.puts
    cloud.rows["gw"][0].update(
        Operation_Mode=3,
        Pref_Temp_Units=1,
        Indoor_Temp=20,
        Heat_Set_Point=20,
        Cool_Set_Point=25,
    )
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    refreshed = hass.states.get(zone)
    assert refreshed.state == "heat_cool"
    assert refreshed.attributes["current_temperature"] == 68
    assert refreshed.attributes["target_temp_low"] == 68
    assert refreshed.attributes["target_temp_high"] == 77
    assert not cloud.puts


async def test_setup_warning_before_entry(hass, cloud, caplog):
    for row in cloud.rows["gw"]:
        row["Away_Mode"] = "secret-value"
    result = await hass.config_entries.flow.async_init(
        "myicomfort", context={"source": "user"}, data=LOGIN
    )
    assert result["errors"] == {"base": "no_devices"}
    assert "Away_Mode missing or unsupported code" in caplog.text
    assert "secret-value" not in caplog.text and not cloud.puts


@pytest.mark.parametrize(
    "endpoint,status,stage",
    [("GetSystemsInfo", 302, "gateway discovery"), ("gw", 500, "thermostat status")],
)
async def test_http_warning_before_entry(hass, cloud, caplog, endpoint, status, stage):
    cloud.failed[endpoint] = status
    result = await hass.config_entries.flow.async_init(
        "myicomfort", context={"source": "user"}, data=LOGIN
    )
    assert result["errors"] == {"base": "cannot_connect"}
    warnings = [
        r.getMessage() for r in caplog.records if "iComfort setup" in r.getMessage()
    ]
    assert warnings == [f"iComfort setup check failed. HTTP {status} during {stage}"]
    assert not cloud.puts
