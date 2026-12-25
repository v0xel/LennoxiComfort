"""Account setup, inventory and shared gateway ownership."""

import asyncio
from collections import defaultdict
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from inspect import signature
from typing import Any

from homeassistant.config import config_per_platform
from homeassistant.config_entries import SOURCE_IMPORT, ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.typing import ConfigType

from ._client.client import Client
from ._client.exceptions import ClientError, InvalidCredentials
from .const import DOMAIN, account, identity, vol
from .coordinator import Gateway

PLATFORMS = [Platform.CLIMATE]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
type ComfortEntry = ConfigEntry[Runtime]


def client_for(hass: HomeAssistant, data: Mapping[str, Any]) -> Client:
    return Client(
        async_get_clientsession(hass),
        data["cloud_svc"],
        data["username"],
        data["password"],
    )


def claimed(hass: HomeAssistant, serial: str, owner: str | None = None) -> bool:
    return any(
        entry.entry_id != owner and serial in entry.data["gateways"]
        for entry in hass.config_entries.async_entries(DOMAIN)
    )


def conflict(
    hass: HomeAssistant, uid: str, owner: str | None = None, *, legacy: bool = False
) -> bool:
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id("climate", DOMAIN, uid)
    if not entity_id or not (entity := registry.async_get(entity_id)):
        return False
    if entity.config_entry_id is None:
        return not legacy
    return entity.config_entry_id != owner


@callback
def mapping_issue(
    hass: HomeAssistant, key: str, problem: bool, entry_id: str | None = None
) -> None:
    if not problem:
        ir.async_delete_issue(hass, DOMAIN, key)
        return
    # Older Core releases only support integration-level repair issues.
    context: dict[str, Any] = {}
    if "config_entry_id" in signature(ir.async_create_issue).parameters:
        context["config_entry_id"] = entry_id
    ir.async_create_issue(
        hass,
        DOMAIN,
        key,
        is_fixable=False,
        severity=ir.IssueSeverity.ERROR,
        translation_key="mapping",
        **context,
    )


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Stage all legacy rows together. The YAML platform never adds entities."""
    from .climate import PLATFORM_SCHEMA

    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for platform, row in config_per_platform(config, "climate"):
        if platform == DOMAIN:
            try:
                parsed = PLATFORM_SCHEMA(row)
            except vol.Invalid:
                # Avoid importing only part of a grouped YAML configuration.
                mapping_issue(hass, "invalid_yaml", True)
                return True
            groups[account(parsed)].append(parsed)
    mapping_issue(hass, "invalid_yaml", False)
    for group, rows in enumerate(groups.values()):
        hass.async_create_task(
            hass.config_entries.flow.async_init(
                DOMAIN,
                context={"source": SOURCE_IMPORT},
                data={"rows": rows, "group": group},
            )
        )
    return True


class Runtime:
    def __init__(self, hass: HomeAssistant, entry: ComfortEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.client = client_for(hass, entry.data)
        self.gateways: dict[str, Gateway] = {}
        self.present: set[str] = set()
        self.add_zone: Callable[[Gateway, int], None] | None = None
        self.added: set[str] = set()
        self._watching: set[str] = set()
        self._inventory = asyncio.Lock()
        self.closed = False

    def selected(self, serial: str, n: int) -> bool:
        selection = self.entry.data.get("selection")
        return (selection is None or n in selection.get(serial, [])) and identity(
            serial, n
        ) not in self.entry.options.get("excluded", [])

    @callback
    def reconcile(self) -> None:
        if self.closed or self.add_zone is None:
            return
        problem = False
        for gateway in self.gateways.values():
            if (
                not gateway.active
                or not gateway.last_update_success
                or gateway.data is None
            ):
                continue
            for zone in gateway.data.zones:
                uid = identity(gateway.serial, zone.number)
                if not self.selected(gateway.serial, zone.number) or uid in self.added:
                    continue
                if conflict(
                    self.hass,
                    uid,
                    self.entry.entry_id,
                    legacy="selection" in self.entry.data,
                ):
                    problem = True
                    continue
                self.added.add(uid)
                self.add_zone(gateway, zone.number)
        mapping_issue(
            self.hass, "collision_" + self.entry.entry_id, problem, self.entry.entry_id
        )

    async def inventory(self, now: datetime | None = None) -> None:
        if self._inventory.locked() or self.closed:
            return
        async with self._inventory:
            previously_listed = {s for s in self.gateways if self.client.listed(s)}
            try:
                serials = await self.client.discover()
            except InvalidCredentials as exc:
                if now is None:
                    raise ConfigEntryAuthFailed(
                        translation_domain=DOMAIN, translation_key="auth"
                    ) from exc
                self.entry.async_start_reauth_if_available(self.hass)
                return
            except ClientError as exc:
                if now is None:
                    raise ConfigEntryNotReady(
                        translation_domain=DOMAIN, translation_key="unavailable"
                    ) from exc
                return
            if self.closed:
                return
            self.present = set(self.client.readable)
            selection = self.entry.data.get("selection")
            new: list[Gateway] = []
            collision = False
            for serial, gateway in self.gateways.items():
                if gateway.active != (serial in self.present):
                    gateway.active = not gateway.active
                    if gateway.active:
                        new.append(gateway)
                    else:
                        gateway.async_set_update_error(
                            ClientError("Gateway missing from inventory")
                        )
                elif gateway.active and (
                    serial in previously_listed
                ) != self.client.listed(serial):
                    gateway.async_update_listeners()
            for serial in serials:
                if serial in self.gateways or (
                    selection is not None and serial not in selection
                ):
                    continue
                if claimed(self.hass, serial, self.entry.entry_id):
                    collision = True
                    continue
                self.gateways[serial] = gateway = Gateway(
                    self.hass, self.entry, self.client, serial
                )
                new.append(gateway)
            mapping_issue(
                self.hass,
                "inventory_" + self.entry.entry_id,
                collision,
                self.entry.entry_id,
            )
            if not self.gateways.keys() <= set(self.entry.data["gateways"]):
                self.hass.config_entries.async_update_entry(
                    self.entry,
                    data={
                        **self.entry.data,
                        "gateways": sorted(
                            set(self.entry.data["gateways"]) | self.gateways.keys()
                        ),
                    },
                )
            if now is None:
                results = await asyncio.gather(
                    *(g.async_config_entry_first_refresh() for g in new),
                    return_exceptions=True,
                )
                for result in results:
                    if isinstance(result, BaseException) and not isinstance(
                        result, ConfigEntryNotReady
                    ):
                        raise result
                if not any(
                    g.last_update_success
                    and any(self.selected(g.serial, z.number) for z in g.data.zones)
                    for g in new
                ):
                    raise ConfigEntryNotReady(
                        translation_domain=DOMAIN, translation_key="unavailable"
                    )
            else:
                await asyncio.gather(*(g.async_refresh() for g in new))
            if self.closed:
                return
            for gateway in new:
                if now is None or gateway.serial not in self._watching:
                    self.entry.async_on_unload(
                        gateway.async_add_listener(self.reconcile)
                    )
                    self._watching.add(gateway.serial)
            self.reconcile()

    def close(self) -> None:
        self.closed = True
        self.add_zone = None
        for gateway in self.gateways.values():
            gateway.active = False


async def async_setup_entry(hass: HomeAssistant, entry: ComfortEntry) -> bool | None:
    runtime = entry.runtime_data = Runtime(hass, entry)
    entry.async_on_unload(runtime.close)
    await runtime.inventory()
    entry.async_on_unload(
        async_track_time_interval(hass, runtime.inventory, timedelta(minutes=15))
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # Before Core 2026.11 both entry methods required boolean results.
    return (
        None
        if hasattr(hass.config_entries, "async_unload_platforms_or_raise")
        else True
    )


async def async_unload_entry(hass: HomeAssistant, entry: ComfortEntry) -> bool | None:
    if hasattr(hass.config_entries, "async_unload_platforms_or_raise"):
        await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
        return None
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: ComfortEntry, device: dr.DeviceEntry
) -> bool:
    return all(
        serial not in entry.runtime_data.present
        for domain, serial in device.identifiers
        if domain == DOMAIN
    )
