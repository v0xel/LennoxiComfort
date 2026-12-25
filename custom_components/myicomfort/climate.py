"""Climate controls for Lennox iComfort WiFi and AirEase Comfort Sync."""

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from homeassistant.components.climate import PLATFORM_SCHEMA as BASE_SCHEMA
from homeassistant.components.climate import ClimateEntity
from homeassistant.components.climate.const import (
    FAN_AUTO,
    FAN_ON,
    PRESET_AWAY,
    PRESET_NONE,
    HVACAction,
    HVACMode,
)
from homeassistant.components.climate.const import ClimateEntityFeature as Feature
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
    AddEntitiesCallback,
)
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType

from . import ComfortEntry
from .const import UNITS, finite, limits, position, provider, vol
from .coordinator import Command, Gateway, invalid
from .entity import ZoneEntity

PARALLEL_UPDATES = 1
FANS = {0: FAN_AUTO, 1: FAN_ON, 2: "Circulate"}
MODES = {0: HVACMode.OFF, 1: HVACMode.HEAT, 2: HVACMode.COOL, 3: HVACMode.HEAT_COOL}
ACTIONS = {
    0: HVACAction.IDLE,
    1: HVACAction.HEATING,
    2: HVACAction.COOLING,
    3: HVACAction.IDLE,
}
PLATFORM_SCHEMA = BASE_SCHEMA.extend(
    {
        vol.Required("name"): cv.string,
        vol.Required("username"): cv.string,
        vol.Required("password"): cv.string,
        vol.Optional("system", default=0): position,
        vol.Optional("zone", default=0): position,
        vol.Optional("cloud_svc", default="lennox"): provider,
        vol.Optional("min_temp"): finite,
        vol.Optional("max_temp"): finite,
    }
)


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Import is staged by integration setup across all platforms."""


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ComfortEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    runtime = entry.runtime_data
    runtime.add_zone = lambda g, n: async_add_entities([ComfortClimate(g, n)])
    runtime.reconcile()


def _index(mapping: Mapping[int, str], value: str) -> int:
    for key, item in mapping.items():
        if item == value:
            return key
    raise invalid("unsupported")


class ComfortClimate(ZoneEntity, ClimateEntity):
    # HA checks both feature flags before passing a requested new mode.
    _attr_supported_features = (
        Feature.TARGET_TEMPERATURE
        | Feature.TARGET_TEMPERATURE_RANGE
        | Feature.FAN_MODE
        | Feature.PRESET_MODE
    )

    def __init__(self, gateway: Gateway, number: int) -> None:
        super().__init__(gateway, number)
        self._attr_hvac_modes = list(MODES.values())
        self._attr_fan_modes = list(FANS.values())
        self._attr_preset_modes = [PRESET_NONE, PRESET_AWAY]

    @property
    def native_temperature_unit(self) -> str:
        return UNITS[
            self.zone.settings.unit if self.zone else self.preferences.get("unit", 0)
        ]

    @property
    def min_temp(self) -> float:
        return limits(self.preferences, UNITS.index(self.native_temperature_unit))[0]

    @property
    def max_temp(self) -> float:
        return limits(self.preferences, UNITS.index(self.native_temperature_unit))[1]

    @property
    def native_current_temperature(self) -> float | None:
        return self.zone.temperature if self.zone else None

    @property
    def current_humidity(self) -> float | None:
        return self.zone.humidity if self.zone else None

    @property
    def hvac_mode(self) -> HVACMode | None:
        if not self.zone:
            return None
        return (
            HVACMode.HEAT
            if self.zone.settings.mode == 4
            else MODES[self.zone.settings.mode]
        )

    @property
    def native_target_temperature(self) -> float | None:
        if self.zone and self.hvac_mode == HVACMode.HEAT:
            return self.zone.settings.heat
        if self.zone and self.hvac_mode == HVACMode.COOL:
            return self.zone.settings.cool
        return None

    @property
    def native_target_temperature_high(self) -> float | None:
        return (
            self.zone.settings.cool
            if self.zone and self.hvac_mode == HVACMode.HEAT_COOL
            else None
        )

    @property
    def native_target_temperature_low(self) -> float | None:
        return (
            self.zone.settings.heat
            if self.zone and self.hvac_mode == HVACMode.HEAT_COOL
            else None
        )

    # Older Core reads the same thermostat-unit values under the original names.
    if not TYPE_CHECKING and not hasattr(ClimateEntity, "native_temperature_unit"):
        temperature_unit = native_temperature_unit
        current_temperature = native_current_temperature
        target_temperature = native_target_temperature
        target_temperature_high = native_target_temperature_high
        target_temperature_low = native_target_temperature_low

    @property
    def hvac_action(self) -> HVACAction | None:
        if not self.zone or self.zone.state is None:
            return None
        if self.zone.state == 0 and self.hvac_mode == HVACMode.OFF:
            return HVACAction.OFF
        return ACTIONS[self.zone.state]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "gateway_listed": self.coordinator.client.listed(self.coordinator.serial),
            "cloud_stale": self.coordinator.data.get(self.number) is None,
            "system_waiting": self.zone.state == 3
            if self.zone and self.zone.state is not None
            else None,
        }

    @property
    def preset_mode(self) -> str | None:
        return (PRESET_AWAY if self.zone.away else PRESET_NONE) if self.zone else None

    @property
    def fan_mode(self) -> str | None:
        return FANS[self.zone.settings.fan] if self.zone else None

    async def async_set_temperature(self, **kwargs: Any) -> None:
        mode = kwargs.get("hvac_mode")
        if all(
            kwargs.get(k) is None
            for k in ("temperature", "target_temp_low", "target_temp_high")
        ):
            raise invalid("shape")
        await self.coordinator.execute(
            self.number,
            Command(
                mode=_index(MODES, mode) if mode is not None else None,
                temperature=kwargs.get("temperature"),
                low=kwargs.get("target_temp_low"),
                high=kwargs.get("target_temp_high"),
            ),
        )

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        await self.coordinator.execute(self.number, Command(fan=_index(FANS, fan_mode)))

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        await self.coordinator.execute(
            self.number, Command(mode=_index(MODES, hvac_mode))
        )

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        if preset_mode not in (PRESET_AWAY, PRESET_NONE):
            raise invalid("unsupported")
        await self.coordinator.execute(
            self.number, Command(away=preset_mode == PRESET_AWAY)
        )
