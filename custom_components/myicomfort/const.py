"""Integration constants and common validation."""

import math
from collections.abc import Mapping
from importlib import import_module
from typing import Any

from homeassistant.components.climate import PLATFORM_SCHEMA
from homeassistant.components.climate.const import DEFAULT_MAX_TEMP, DEFAULT_MIN_TEMP
from homeassistant.const import UnitOfTemperature as Unit
from homeassistant.helpers import config_validation as cv
from homeassistant.util.unit_conversion import TemperatureConverter

# Match Core's schema engine even if both packages exist in the container.
vol = import_module(
    "probatio"
    if type(PLATFORM_SCHEMA).__module__.startswith("probatio.")
    else "voluptuous"
)
DOMAIN = "myicomfort"
PROVIDERS = {"lennox": "Lennox", "airease": "AirEase"}
UNITS = (Unit.FAHRENHEIT, Unit.CELSIUS)


def provider(value: str) -> str:
    key = cv.string(value).lower().strip()
    if key not in PROVIDERS:
        raise vol.Invalid("Invalid provider")
    return key


def position(value: object) -> int:
    """Avoid silently truncating a fractional or boolean selection to zone zero."""
    if (
        isinstance(value, str)
        and value.isascii()
        and value.isdecimal()
        and len(value) < 10
    ):
        value = int(value)
    if type(value) is not int or value < 0:
        raise vol.Invalid("Expected a non-negative integer")
    return value


def finite(value: Any) -> float:
    try:
        result = float(value)
    except (ValueError, OverflowError, TypeError):
        raise vol.Invalid("Invalid temperature") from None
    if isinstance(value, bool) or not math.isfinite(result):
        raise vol.Invalid("Invalid temperature")
    return result


def account(data: Mapping[str, Any]) -> str:
    return f"{data['cloud_svc']}:{data['username'].strip().casefold()}"


def identity(serial: str, number: int) -> str:
    return f"{serial}z{number}"


def limits(options: Mapping[str, Any], unit: int) -> tuple[float, float]:
    def bound(key: str, default: float) -> float:
        if key in options:
            return TemperatureConverter.convert(
                finite(options[key]), UNITS[options["unit"]], UNITS[unit]
            )
        return TemperatureConverter.convert(default, Unit.CELSIUS, UNITS[unit])

    low = bound("min_temp", DEFAULT_MIN_TEMP)
    high = bound("max_temp", DEFAULT_MAX_TEMP)
    if low >= high:
        raise vol.Invalid("Invalid limits")
    return low, high
