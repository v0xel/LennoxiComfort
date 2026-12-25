"""Standalone probe for the old checkout with myicomfort 0.7.0 installed."""

import asyncio
import json
import subprocess
import sys
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from homeassistant import bootstrap, config_entries, loader
from homeassistant.components.climate import SCAN_INTERVAL
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.setup import async_setup_component
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM
from myicomfort.api import Tstat
from pytest_socket import disable_socket

disable_socket(allow_unix_socket=True)
checkout = TemporaryDirectory()
root = Path(checkout.name)
component = root / "custom_components/myicomfort"
component.mkdir(parents=True)
for filename in ("climate.py", "manifest.json", "__init__.py"):
    source = subprocess.check_output(
        [
            "git",
            "show",
            f"84c15247f3d87d8866d55db7c483317f006fb0fc:custom_components/myicomfort/{filename}",
        ]
    )
    (component / filename).write_bytes(source)
sys.path.insert(0, str(root))
old = import_module("custom_components.myicomfort.climate")
assert Path(old.__file__).parent == component
fixtures = Path(__file__).parent / "fixtures"
systems = json.loads((fixtures / "systems.json").read_text())
row = json.loads((fixtures / "status.json").read_text())["tStatInfo"][0]
status = {"tStatInfo": [row.copy() for _ in range(3)]}


def get(url, **kwargs):
    return Mock(
        status_code=200, json=lambda: systems if "GetSystems" in url else status
    )


with (
    patch("requests.get", side_effect=get) as reads,
    patch("requests.put", return_value=Mock(status_code=200)) as writes,
):

    def add(entities, update):
        assert update
        entities[0].update()

    for zone in range(3):
        old.setup_platform(
            None,
            {
                "username": "demo",
                "password": "demo",
                "zone": zone,
                "system": 0,
                "cloud_svc": "lennox",
            },
            add,
        )
    assert reads.call_count == 12 and SCAN_INTERVAL.total_seconds() == 60
    api = Tstat("demo", "demo", 7, 9)
    thermostat = old.LennoxClimate("demo", None, None, api)
    assert thermostat.unique_id == "gwz0"
    thermostat.set_temperature(hvac_mode="cool", temperature=72)
    payload = writes.call_args.kwargs["json"]
    assert (
        payload["Operation_Mode"],
        payload["Heat_Set_Point"],
        payload["Cool_Set_Point"],
    ) == (1, 72, 77)
    status["tStatInfo"][0].update(Operation_Mode=2, Cool_Set_Point=76)
    thermostat.set_fan_mode("on")
    assert writes.call_args.kwargs["json"]["Cool_Set_Point"] == 77
    writes.return_value.status_code = 503
    thermostat.set_temperature(temperature=70)
    assert api.set_points[0] == 70
    print(
        "Reproduced 12 startup reads, 60s cadence, wrong target, wrong mode, stale merge and speculative heat."
    )


async def test_legacy_platform():
    status["tStatInfo"] = [dict(row, Zone_Number=n) for n in range(3)]
    config = {
        "climate": [
            {
                "platform": "myicomfort",
                "username": "demo",
                "password": "demo",
                "name": f"room_{n}",
                "zone": n,
            }
            for n in range(3)
        ]
    }
    hass = HomeAssistant(str(root))
    hass.config.units = US_CUSTOMARY_SYSTEM
    hass.config.skip_pip = True
    hass.config_entries = config_entries.ConfigEntries(hass, config)
    loader.async_setup(hass)
    await bootstrap.async_load_base_functionality(hass)
    hass.set_state(CoreState.running)
    try:
        with (
            patch("requests.get", side_effect=get) as calls,
            patch("requests.put", return_value=Mock(status_code=200)) as puts,
        ):
            assert await async_setup_component(hass, "climate", config)
            await hass.async_block_till_done()
            assert (
                len(hass.states.async_entity_ids("climate")) == 3
                and calls.call_count == 12
            )
            await hass.services.async_call(
                "climate",
                "set_temperature",
                {"entity_id": "climate.room_0", "hvac_mode": "cool", "temperature": 72},
                blocking=True,
            )
            await hass.async_block_till_done()
            assert puts.call_count == 1 and calls.call_count == 13
            assert puts.call_args.kwargs["json"]["Operation_Mode"] == 1
            print(
                "Legacy HA setup made 12 GETs. One forced refresh after the incorrect PUT brought the total to 13."
            )
    finally:
        await hass.async_stop(force=True)


asyncio.run(test_legacy_platform())
checkout.cleanup()
