"""Immutable snapshots, indexed by explicit wire identity."""

import json
import math
import re
from dataclasses import dataclass
from typing import Any, Self

from .exceptions import Malformed, MissingPayload, Rejected, SelectionError


@dataclass(frozen=True, slots=True)
class Settings:
    unit: int
    mode: int
    fan: int
    heat: float
    cool: float

    def validate(self) -> None:
        if (
            any(type(v) is not int for v in (self.unit, self.mode, self.fan))
            or any(type(v) not in (int, float) for v in (self.heat, self.cool))
            or self.unit not in (0, 1)
            or self.mode not in range(5)
            or self.fan not in range(3)
            or not math.isfinite(self.heat)
            or not math.isfinite(self.cool)
        ):
            raise Malformed("Settings contain invalid values")

    def validate_update(self, previous: Self) -> None:
        self.validate()
        if self.heat < self.cool:
            return
        # The inactive target can overlap the active one in a single mode.
        # Never enter dual mode or change its range with an unordered pair.
        if (
            self.mode == 3
            or (self.heat != previous.heat and self.mode not in (1, 4))
            or (self.cool != previous.cool and self.mode != 2)
        ):
            raise Malformed("Heat_Set_Point must precede Cool_Set_Point")


@dataclass(frozen=True, slots=True)
class Zone:
    number: int
    settings: Settings
    away: bool
    state: int | None
    temperature: float | None
    humidity: float | None


@dataclass(frozen=True, slots=True)
class Snapshot:
    serial: str
    zones: tuple[Zone, ...]
    invalid: tuple[int, ...] = ()
    issues: tuple[str, ...] = ()
    ambiguous: bool = False
    # Display-only grace samples, never returned by get() or used for control.
    stale: tuple[Zone, ...] = ()

    def display(self, number: int) -> Zone | None:
        return self.get(number) or next(
            (z for z in self.stale if z.number == number), None
        )

    def get(self, number: int) -> Zone | None:
        return next((z for z in self.zones if z.number == number), None)


def number(value: object, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise Malformed(f"{field} missing or wrong type")
    try:
        result = float(value)
    except (ValueError, OverflowError):
        raise Malformed(f"{field} invalid number") from None
    if not math.isfinite(result):
        raise Malformed(f"{field} nonfinite number")
    return result


def code(value: object, stop: int, field: str = "Zone_Number") -> int:
    if isinstance(value, str):
        value = value.strip()
        if field == "Away_Mode" and value.lower() in ("true", "false"):
            value = value.lower() == "true"
        elif re.fullmatch(r"[0-9]{1,10}(?:[.]0+)?", value):
            value = int(value.split(".")[0])
    if isinstance(value, bool) and field == "Away_Mode":
        value = int(value)
    if isinstance(value, float) and value.is_integer() and 0 <= value < stop:
        value = int(value)
    if type(value) is not int or not 0 <= value < stop:
        raise Malformed(f"{field} missing or unsupported code")
    return value


_FIELDS = {
    field.replace("_", "").lower(): field
    for field in (
        "Systems",
        "tStatInfo",
        "Gateway_SN",
        "Zone_Number",
        "Operation_Mode",
        "Pref_Temp_Units",
        "Fan_Mode",
        "Away_Mode",
        "System_Status",
        "Indoor_Temp",
        "Indoor_Humidity",
        "Heat_Set_Point",
        "Cool_Set_Point",
        "Success",
        "Error",
    )
}


def normalize(data: dict[str, Any]) -> dict[str, Any]:
    """Accept spelling variants without guessing between conflicting fields."""
    result: dict[str, Any] = {}
    for key, value in data.items():
        if not isinstance(key, str) or not key.isascii():
            continue
        name = _FIELDS.get(key.strip().replace("_", "").lower())
        if name is None:
            continue
        if name in result and (
            type(value) is not type(result[name]) or value != result[name]
        ):
            raise SelectionError(f"{name} has conflicting aliases")
        result[name] = value
    return result


def envelope(data: object, endpoint: str) -> object:
    """Unwrap bounded JSON-string and legacy service result envelopes."""
    for _ in range(4):
        if isinstance(data, str) and data.lstrip().startswith(("{", "[")):
            data = json.loads(data)
            continue
        if not isinstance(data, dict):
            break
        fields = normalize(data)
        error = fields.get("Error")
        if fields.get("Success") is False or (
            error and error not in ("0", "false", "False")
        ):
            raise Rejected
        if len(data) == 1 and next(iter(data)) in ("d", endpoint + "Result"):
            data = next(iter(data.values()))
            continue
        return fields
    return data


def rows(data: object, key: str) -> list[Any]:
    items = data.get(key) if isinstance(data, dict) else data
    if isinstance(items, dict):
        items = [items]
    if not isinstance(items, list):
        raise MissingPayload(f"{key} missing or invalid list")
    return items


def parse_systems(data: object, *, strict: bool) -> tuple[tuple[str, ...], bool]:
    result: list[str] = []
    incomplete = False
    for raw in rows(data, "Systems"):
        serial = normalize(raw).get("Gateway_SN") if isinstance(raw, dict) else None
        if (
            not isinstance(serial, str)
            or not serial.strip()
            or serial != serial.strip()
        ):
            if strict:
                raise Malformed("Gateway_SN missing or invalid")
            incomplete = True
            continue
        if serial in result:
            raise SelectionError("Gateway_SN duplicated")
        result.append(serial)
    if incomplete and not result:
        raise Malformed("Gateway_SN missing or invalid")
    return tuple(result), incomplete


type ZoneRows = dict[int, dict[str, Any]]


def index_rows(data: object, serial: str) -> tuple[ZoneRows, set[str]]:
    result: ZoneRows = {}
    seen: set[int] = set()
    issues: set[str] = set()
    for raw in rows(data, "tStatInfo"):
        try:
            row = normalize(raw) if isinstance(raw, dict) else {}
            zone = code(row.get("Zone_Number"), 2**31)
            if zone in seen:
                result.pop(zone, None)
                raise SelectionError("Zone_Number duplicated")
            seen.add(zone)
            if row.get("Gateway_SN", serial) != serial:
                raise SelectionError("Gateway_SN mismatch")
        except (Malformed, SelectionError) as exc:
            issues.add(str(exc))
            continue
        result[zone] = row
    if not result:
        if issues:
            raise SelectionError(", ".join(sorted(issues)))
        raise MissingPayload("tStatInfo empty")
    return result, issues


def parse_zone(n: int, row: dict[str, Any]) -> Zone:
    settings = Settings(
        code(row.get("Pref_Temp_Units"), 2, "Pref_Temp_Units"),
        code(row.get("Operation_Mode"), 5, "Operation_Mode"),
        code(row.get("Fan_Mode"), 3, "Fan_Mode"),
        number(row.get("Heat_Set_Point"), "Heat_Set_Point"),
        number(row.get("Cool_Set_Point"), "Cool_Set_Point"),
    )
    settings.validate()
    try:
        temperature = number(row.get("Indoor_Temp"), "Indoor_Temp")
    except Malformed:
        temperature = None
    try:
        humidity = number(row.get("Indoor_Humidity"), "Indoor_Humidity")
    except Malformed:
        humidity = None
    try:
        state = code(row.get("System_Status"), 4, "System_Status")
    except Malformed:
        state = None
    return Zone(
        n,
        settings,
        bool(code(row.get("Away_Mode"), 2, "Away_Mode")),
        state,
        temperature,
        humidity if humidity is not None and 0 <= humidity <= 100 else None,
    )
