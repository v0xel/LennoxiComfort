"""Real HA registries, entries, platforms and services in disposable storage."""

import json
from contextlib import asynccontextmanager
from copy import deepcopy
from pathlib import Path
from types import MappingProxyType
from unittest.mock import AsyncMock, Mock

import pytest
from homeassistant import bootstrap, config_entries, loader
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

FIXTURES = Path(__file__).parent / "fixtures"
LOGIN = {"cloud_svc": "lennox", "username": "demo", "password": "fake"}


class Cloud:
    def __init__(self):
        self.systems = json.loads((FIXTURES / "systems.json").read_text())["Systems"]
        self.rows = {
            "gw": json.loads((FIXTURES / "status.json").read_text())["tStatInfo"]
        }
        self.calls = []
        self.failed = {}
        self.ack = True
        self.apply = True
        self.hook = None

    @property
    def puts(self):
        return [args for method, path, args in self.calls if method == "PUT"]

    @asynccontextmanager
    async def request(self, method, url, **kwargs):
        path = url.split("/")[-1]
        self.calls.append((method, path, kwargs))
        if self.hook:
            await self.hook(path)
        args = kwargs["params"]
        serial = args.get("gatewaysn")
        status = self.failed.get(serial, self.failed.get(path, 200))
        data = self.ack
        if status == 200:
            if path == "GetSystemsInfo":
                data = {"Systems": self.systems}
            elif path == "GetTStatInfoList":
                data = {"tStatInfo": self.rows[serial]}
            elif self.apply and path == "SetTStatInfo":
                payload = kwargs["json"]
                target = next(
                    z
                    for z in self.rows[payload["GatewaySN"]]
                    if z["Zone_Number"] == payload["Zone_Number"]
                )
                target.update(payload)
            elif self.apply and path == "SetAwayModeNew":
                for z in self.rows[serial]:
                    z["Away_Mode"] = int(args["awaymode"])
        yield Mock(
            status=status, headers={}, json=AsyncMock(return_value=deepcopy(data))
        )


@asynccontextmanager
async def boot(tmp_path):
    hass = HomeAssistant(str(tmp_path))
    hass.config.units = US_CUSTOMARY_SYSTEM
    hass.config.skip_pip = True
    hass.config_entries = config_entries.ConfigEntries(hass, {"_": True})
    loader.async_setup(hass)
    await bootstrap.async_load_base_functionality(hass)
    hass.set_state(CoreState.running)
    try:
        yield hass
    finally:
        # A successful reauthentication schedules an asynchronous entry reload.
        await hass.async_block_till_done()
        for item in hass.config_entries.async_entries("myicomfort"):
            await hass.config_entries.async_unload(item.entry_id)
        await hass.async_block_till_done()
        await hass.async_stop(force=True)


@pytest.fixture
async def hass(tmp_path):
    async with boot(tmp_path) as instance:
        yield instance


@pytest.fixture
async def cloud(hass, monkeypatch):
    return connect(hass, monkeypatch)


def connect(hass, monkeypatch):
    server = Cloud()

    monkeypatch.setattr(
        "homeassistant.helpers.aiohttp_client._async_make_resolver",
        lambda hass: AsyncMock(),
    )
    monkeypatch.setattr(async_get_clientsession(hass), "request", server.request)
    return server


@pytest.fixture
async def entry(hass, cloud):
    item = config_entries.ConfigEntry(
        domain="myicomfort",
        data={**LOGIN, "gateways": ["gw"]},
        title="Test",
        unique_id="lennox:demo",
        version=1,
        minor_version=1,
        options={},
        source="user",
        discovery_keys=MappingProxyType({}),
        subentries_data=None,
    )
    await hass.config_entries.async_add(item)
    await hass.async_block_till_done()
    assert item.state == config_entries.ConfigEntryState.LOADED
    return item
