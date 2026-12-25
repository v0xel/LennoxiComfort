"""Validate accounts and bind legacy selections before enabling control."""

import logging
from asyncio import sleep
from collections.abc import Mapping
from typing import Any

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from . import ComfortEntry, claimed, client_for, conflict, mapping_issue
from ._client.client import Client
from ._client.exceptions import (
    ClientError,
    InvalidCredentials,
    Malformed,
    MissingPayload,
    SelectionError,
    Unavailable,
)
from ._client.models import Snapshot
from .const import DOMAIN, PROVIDERS, UNITS, account, identity, limits, vol

_LOGGER = logging.getLogger(__name__)
PASSWORD_KEY = getattr(vol, "Secret", str)("password")
PASSWORD = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))


def login_fields(defaults: Mapping[str, Any]) -> dict[Any, Any]:
    return {
        vol.Required("cloud_svc", default=defaults.get("cloud_svc", "lennox")): vol.In(
            PROVIDERS
        ),
        vol.Required("username", default=defaults.get("username", "")): str,
        vol.Required(PASSWORD_KEY): PASSWORD,
    }


async def validate(
    hass: HomeAssistant,
    data: dict[str, Any],
    client: Client,
    owner: str | None = None,
    *,
    legacy: bool = False,
    positions: set[int] | None = None,
) -> dict[str, Snapshot]:
    try:
        serials = await client.discover(strict=positions is not None)
        if client.incomplete_inventory:
            _LOGGER.warning(
                "iComfort setup skipped a gateway. Gateway_SN missing or invalid"
            )
        if not serials:
            raise MissingPayload("Systems empty")
    except ClientError as exc:
        _LOGGER.warning(
            "iComfort setup check failed. %s during gateway discovery",
            str(exc) or type(exc).__name__,
        )
        raise
    snapshots = {}
    failure: ClientError = Unavailable()
    for index, serial in enumerate(serials):
        # Keep the full inventory in wire order for the YAML system indexes.
        if positions is not None and index not in positions:
            continue
        try:
            snapshot = await client.snapshot(serial)
        except ClientError as exc:
            _LOGGER.warning(
                "iComfort setup check failed. %s during thermostat status",
                str(exc) or type(exc).__name__,
            )
            if isinstance(exc, InvalidCredentials) or positions is not None:
                raise
            failure = exc
            continue
        if snapshot.ambiguous and positions is not None:
            raise SelectionError
        if any(zone.temperature is None for zone in snapshot.zones):
            _LOGGER.warning("iComfort setup check. Indoor_Temp missing or invalid")
        if any(zone.state is None for zone in snapshot.zones):
            _LOGGER.warning(
                "iComfort setup check. System_Status missing or unsupported code"
            )
        for issue in snapshot.issues:
            _LOGGER.warning("iComfort setup skipped a zone. %s", issue)
        for z in snapshot.zones:
            if conflict(hass, identity(serial, z.number), owner, legacy=legacy):
                _LOGGER.warning(
                    "iComfort setup check failed. Zone_Number conflicts with a registered entity"
                )
                raise SelectionError
        snapshots[serial] = snapshot
    if positions is not None and any(i >= len(serials) for i in positions):
        raise SelectionError
    if not snapshots:
        raise failure
    if any(claimed(hass, serial, owner) for serial in serials):
        _LOGGER.warning("iComfort setup check failed. Gateway_SN already configured")
        raise SelectionError
    data["gateways"] = list(serials)
    return snapshots


class ComfortFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlowWithReload:
        return Preferences()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return await self._login("user", user_input)

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return await self._login("reauth_confirm", user_input, self._get_reauth_entry())

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return await self._login(
            "reconfigure", user_input, self._get_reconfigure_entry()
        )

    async def _login(
        self,
        step: str,
        user_input: dict[str, Any] | None,
        entry: ConfigEntry | None = None,
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            data = {**user_input, "username": user_input["username"].strip()}
            if not data["username"] or ":" in data["username"] or not data["password"]:
                errors["base"] = "invalid_auth"
            elif entry and account(data) != entry.unique_id:
                errors["base"] = "wrong_account"
            else:
                if not entry:
                    await self.async_set_unique_id(account(data))
                    self._abort_if_unique_id_configured()
                try:
                    await validate(
                        self.hass,
                        data,
                        client_for(self.hass, data),
                        entry.entry_id if entry else None,
                        legacy=bool(entry and "selection" in entry.data),
                    )
                except InvalidCredentials:
                    errors["base"] = "invalid_auth"
                except SelectionError:
                    errors["base"] = "mapping"
                except Malformed:
                    errors["base"] = "no_devices"
                except ClientError:
                    errors["base"] = "cannot_connect"
                else:
                    if entry:
                        if not set(data["gateways"]).intersection(
                            entry.data["gateways"]
                        ):
                            errors["base"] = "wrong_account"
                        else:
                            return self.async_update_reload_and_abort(
                                entry,
                                data_updates={
                                    "username": data["username"],
                                    "password": data["password"],
                                },
                            )
                    else:
                        self._abort_if_unique_id_configured()
                        return self.async_create_entry(
                            title=PROVIDERS[data["cloud_svc"]] + " iComfort", data=data
                        )
        return self.async_show_form(
            step_id=step,
            data_schema=vol.Schema(
                login_fields(user_input or (entry.data if entry else {}))
            ),
            errors=errors,
        )

    async def async_step_import(self, user_input: dict[str, Any]) -> ConfigFlowResult:
        rows = user_input["rows"]
        first = rows[0]
        self._key = "migration_" + str(user_input.get("group", 0))
        self._data = {key: first[key] for key in ("cloud_svc", "username", "password")}
        existing = await self.async_set_unique_id(account(first))
        if existing:
            mapping_issue(
                self.hass,
                self._key,
                existing.data.get("positions") != self._positions(rows)
                or existing.data["password"] != first["password"],
                existing.entry_id,
            )
            return self.async_abort(reason="already_configured")
        if any(
            account(row) != account(first) or row["password"] != first["password"]
            for row in rows
        ):
            mapping_issue(self.hass, self._key, True)
            return self.async_abort(reason="mapping")
        self._rows = rows
        self._import_client: Client | None = None
        return await self._start_import()

    async def _start_import(self) -> ConfigFlowResult:
        try:
            return await self._prepare_import()
        except Unavailable:
            self._retry_task = self.hass.async_create_background_task(
                self._retry_import(), "Retry iComfort import"
            )
            return await self.async_step_import_retry()

    async def _retry_import(self) -> ConfigFlowResult:
        delay = 60
        while True:
            await sleep(delay)
            try:
                return await self._prepare_import()
            except Unavailable:
                delay = min(delay * 2, 900)

    async def async_step_import_retry(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if self._retry_task.done():
            return self.async_show_progress_done(next_step_id="import_result")
        return self.async_show_progress(
            step_id="import_retry",
            progress_action="retry_import",
            progress_task=self._retry_task,
        )

    async def async_step_import_result(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        # Recovery can only return the preview, password prompt or an abort.
        return self._retry_task.result()

    async def async_step_import_auth(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            self._data["password"] = user_input["password"]
            self._import_client = None
            return await self._start_import()
        return self.async_show_form(
            step_id="import_auth",
            data_schema=vol.Schema({vol.Required(PASSWORD_KEY): PASSWORD}),
            errors={"base": "invalid_auth"},
        )

    async def _prepare_import(self) -> ConfigFlowResult:
        rows = self._rows
        try:
            if self._import_client is None:
                self._import_client = client_for(self.hass, self._data)
            snapshots = await validate(
                self.hass,
                self._data,
                self._import_client,
                legacy=True,
                positions={row["system"] for row in rows},
            )
            self._zones: dict[str, dict[str, Any]] = {}
            selection: dict[str, list[int]] = {}
            registry = er.async_get(self.hass)
            for row in rows:
                index, n = row["system"], row["zone"]
                serial = self._data["gateways"][index]
                zone = snapshots[serial].get(n)
                uid = identity(serial, n)
                if zone is None or uid in self._zones:
                    raise SelectionError
                if (
                    (old_id := registry.async_get_entity_id("climate", DOMAIN, uid))
                    and (old := registry.async_get(old_id))
                    and old.original_name
                    and old.original_name != row["name"]
                ):
                    raise SelectionError
                prefs = {
                    k: row[k] for k in ("name", "min_temp", "max_temp") if k in row
                }
                prefs["unit"] = zone.settings.unit
                limits(prefs, zone.settings.unit)
                self._zones[uid] = prefs
                selection.setdefault(serial, []).append(n)
            self._data.update(
                selection=selection,
                positions=self._positions(rows),
                gateways=list(selection),
            )
        except InvalidCredentials:
            return await self.async_step_import_auth()
        except MissingPayload as exc:
            # Keep the same group and confirmation step through an empty cloud response.
            raise Unavailable from exc
        except Unavailable:
            raise
        except (ClientError, vol.Invalid):
            mapping_issue(self.hass, self._key, True)
            return self.async_abort(reason="mapping")
        return await self.async_step_confirm()

    @staticmethod
    def _positions(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            {
                k: row[k]
                for k in ("system", "zone", "name", "min_temp", "max_temp")
                if k in row
            }
            for row in rows
        ]

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            self._abort_if_unique_id_configured()
            if any(claimed(self.hass, s) for s in self._data["gateways"]) or any(
                conflict(self.hass, uid, legacy=True) for uid in self._zones
            ):
                mapping_issue(self.hass, self._key, True)
                return self.async_abort(reason="mapping")
            mapping_issue(self.hass, self._key, False)
            return self.async_create_entry(
                title=PROVIDERS[self._data["cloud_svc"]] + " iComfort",
                data=self._data,
                options={"zones": self._zones},
            )
        return self.async_show_form(
            step_id="confirm",
            data_schema=vol.Schema({}),
            description_placeholders={
                "zones": "\n".join(
                    f"{prefs['name']} → {uid}" for uid, prefs in self._zones.items()
                )
            },
        )


class Preferences(OptionsFlowWithReload):
    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry: ComfortEntry = self.config_entry
        if user_input is not None:
            self.uid = user_input["zone"]
            return await self.async_step_limits()
        if entry.state != ConfigEntryState.LOADED:
            return self.async_abort(reason="unavailable")
        selection = entry.data.get("selection")
        self.units = {
            identity(s, z.number): z.settings.unit
            for s, g in entry.runtime_data.gateways.items()
            if g.data and g.last_update_success
            for z in g.data.zones
            if selection is None or z.number in selection.get(s, [])
        }
        if not self.units:
            return self.async_abort(reason="unavailable")
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema({vol.Required("zone"): vol.In(list(self.units))}),
        )

    async def async_step_limits(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        options = dict(self.config_entry.options)
        zones = dict(options.get("zones", {}))
        prefs = zones.get(self.uid, {})
        unit = self.units[self.uid]
        excluded = set(options.get("excluded", []))
        errors = {}
        if user_input is not None:
            updated = {k: v for k, v in user_input.items() if k != "enabled"}
            updated["unit"] = unit
            try:
                limits(updated, unit)
            except vol.Invalid:
                errors["base"] = "limits"
            else:
                if user_input["enabled"]:
                    excluded.discard(self.uid)
                else:
                    excluded.add(self.uid)
                if set(self.units) <= excluded:
                    errors["base"] = "last_zone"
                else:
                    zones[self.uid] = updated
                    return self.async_create_entry(
                        data={"zones": zones, "excluded": sorted(excluded)}
                    )
        low, high = limits(prefs, unit)
        return self.async_show_form(
            step_id="limits",
            data_schema=vol.Schema(
                {
                    vol.Required("enabled", default=self.uid not in excluded): bool,
                    vol.Optional(
                        "name", description={"suggested_value": prefs.get("name", "")}
                    ): str,
                    vol.Optional(
                        "min_temp", description={"suggested_value": low}
                    ): vol.Coerce(float),
                    vol.Optional(
                        "max_temp", description={"suggested_value": high}
                    ): vol.Coerce(float),
                }
            ),
            description_placeholders={"unit": str(UNITS[unit])},
            errors=errors,
        )
