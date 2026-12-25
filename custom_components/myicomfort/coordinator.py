"""One shared snapshot and ordered command stream per gateway."""

import asyncio
import logging
from dataclasses import dataclass, replace
from datetime import timedelta
from math import isfinite
from time import monotonic

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    HomeAssistantError,
    ServiceValidationError,
)
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from . import _client
from ._client.client import Client
from ._client.exceptions import (
    ClientError,
    InvalidCredentials,
    Malformed,
    RateLimited,
    Rejected,
    Unavailable,
    Uncertain,
)
from ._client.models import Settings, Snapshot, Zone
from .const import DOMAIN, UNITS, identity, limits

_LOGGER = logging.getLogger(__name__)
VERIFY_DELAYS = (0.0, 2.0, 10.0)
VERIFY_SECONDS = 15
MAX_SAMPLE_AGE = 120


def invalid(reason: str) -> ServiceValidationError:
    return ServiceValidationError(translation_domain=DOMAIN, translation_key=reason)


@dataclass(frozen=True)
class Command:
    mode: int | None = None
    fan: int | None = None
    temperature: float | None = None
    low: float | None = None
    high: float | None = None
    away: bool | None = None

    def validate(self, bounds: tuple[float, float]) -> None:
        """Reject intrinsically invalid requests before a network call."""
        if (self.low is None) != (self.high is None):
            raise invalid("shape")
        if any(
            not isfinite(t) or not bounds[0] <= t <= bounds[1]
            for t in (self.temperature, self.low, self.high)
            if t is not None
        ) or (self.low is not None and self.high is not None and self.low >= self.high):
            raise invalid("range")
        if self.mode is not None:
            self._check_shape(self.mode)

    def _check_shape(self, mode: int) -> None:
        if self.temperature is None and self.low is None:
            return
        if (
            mode == 0
            or (mode == 3 and self.low is None)
            or (mode != 3 and self.temperature is None)
        ):
            raise invalid("shape")

    def merge(
        self, z: Zone, bounds: tuple[float, float], *, converted: bool
    ) -> Settings:
        old = z.settings
        if self.away is not None:
            return old
        if z.away:
            raise invalid("away")
        mode = self.mode if self.mode is not None else old.mode
        self._check_shape(mode)
        if mode == 1 and old.mode == 4 and self.temperature is not None:
            # Temperature actions may echo the displayed heat mode.
            mode = 4

        def target(value: float) -> float:
            if not converted:
                return value
            # Limit conversion artefacts to half a degree C or one degree F.
            scale = 2 if old.unit == 1 else 1
            rounded = round(value * scale) / scale
            if not bounds[0] <= rounded <= bounds[1]:
                raise invalid("range")
            return rounded

        heat, cool = old.heat, old.cool
        if mode == 3:
            if self.low is not None and self.high is not None:
                heat, cool = target(self.low), target(self.high)
            if heat >= cool:
                raise invalid("range")
        elif self.temperature is not None:
            if mode == 2:
                cool = target(self.temperature)
            else:
                heat = target(self.temperature)
        return replace(
            old,
            mode=mode,
            fan=old.fan if self.fan is None else self.fan,
            heat=heat,
            cool=cool,
        )


@dataclass(frozen=True)
class Pending:
    number: int
    settings: Settings
    away: bool | None
    deadline: float
    siblings: frozenset[int]
    previous: Settings
    bounds: tuple[float, float]

    def _target_matches(self, before: float, requested: float, actual: float) -> bool:
        if requested == actual:
            return True
        if (
            requested == before
            or actual == before
            or not self.bounds[0] <= actual <= self.bounds[1]
        ):
            return False
        # Allow either nearest grid point on a tie. A small arbitrary drift
        # or an unchanged pre-write reading cannot confirm a rounded request.
        step = 0.5 if self.settings.unit == 1 else 1.0
        return actual % step == 0 and abs(requested - actual) <= step / 2

    def matches(self, snapshot: Snapshot) -> bool:
        if snapshot.ambiguous:
            return False
        if self.away is not None:
            return (
                self.siblings.issubset(z.number for z in snapshot.zones)
                and (not self.away or not snapshot.invalid)
                and all(z.away == self.away for z in snapshot.zones)
            )
        z = snapshot.get(self.number)
        if z is None or z.away:
            return False
        actual = z.settings
        expected = self.settings
        return (
            (actual.unit, actual.mode, actual.fan)
            == (expected.unit, expected.mode, expected.fan)
            and (actual.mode != 3 or actual.heat < actual.cool)
            and self._target_matches(self.previous.heat, expected.heat, actual.heat)
            and self._target_matches(self.previous.cool, expected.cool, actual.cool)
        )


class Gateway(DataUpdateCoordinator[Snapshot]):
    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, client: Client, serial: str
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name="iComfort gateway",
            config_entry=entry,
            update_interval=timedelta(minutes=1),
            always_update=False,
        )
        self.serial = serial
        self.client = client
        self.entry = entry
        self._io = asyncio.Lock()
        self._commands = asyncio.Lock()
        self.pending: Pending | None = None
        self.last_success: float | None = None
        self.failure: str | None = None
        self.reads = 0
        self.writes = 0
        self.active = True

    async def _read(self) -> Snapshot:
        self.reads += 1
        try:
            result = await self.client.snapshot(self.serial)
        except ClientError as exc:
            self.failure = type(exc).__name__
            if isinstance(exc, InvalidCredentials):
                raise ConfigEntryAuthFailed(
                    translation_domain=DOMAIN, translation_key="auth"
                ) from exc
            raise UpdateFailed(
                translation_domain=DOMAIN, translation_key="unavailable"
            ) from exc
        self.failure = None
        self.last_success = monotonic()
        if self.pending and self.pending.matches(result):
            self.pending = None
        return result

    async def _async_update_data(self) -> Snapshot:
        async with self._io:
            previous = self.data
            last = self.last_success
            # Never reuse a grace sample, mask auth or selection errors, or
            # let cached values participate in preflight or write verification.
            grace = (
                self.active
                and self.last_update_success
                and previous is not None
                and self.pending is None
                and not previous.ambiguous
            )
            try:
                result = await self._read()
            except UpdateFailed as exc:
                if (
                    not grace
                    or not previous.zones
                    or not isinstance(exc.__cause__, (Malformed, Unavailable))
                ):
                    raise
                if last is None or monotonic() - last > MAX_SAMPLE_AGE:
                    raise
                return Snapshot(self.serial, (), stale=previous.zones)
            if (
                grace
                and not result.ambiguous
                and last is not None
                and monotonic() - last <= MAX_SAMPLE_AGE
            ):
                stale = tuple(z for z in previous.zones if result.get(z.number) is None)
                if stale:
                    return replace(result, stale=stale)
            return result

    def _zone(
        self, snapshot: Snapshot | None, n: int, *, display: bool = False
    ) -> Zone:
        if not self.active or snapshot is None or snapshot.ambiguous:
            raise invalid("missing")
        zone = snapshot.display(n) if display else snapshot.get(n)
        if zone is None:
            raise invalid("missing")
        return zone

    async def execute(self, n: int, command: Command) -> None:
        """Keep commands ordered even while the coordinator performs readback."""
        if _client.READ_ONLY:
            raise invalid("read_only")
        async with self._commands:
            if not self.last_update_success:
                raise invalid("missing")
            z = self._zone(self.data, n, display=True)
            options = self.entry.options.get("zones", {}).get(
                identity(self.serial, n), {}
            )
            bounds = limits(options, z.settings.unit)
            command.validate(bounds)
            sent = False
            async with self._io:
                try:
                    if not await self.client.recheck_listing(self.serial):
                        raise invalid("unlisted")
                    previous = self.data
                    snapshot = await self._read()
                    self.async_set_updated_data(snapshot)
                    fresh = self._zone(snapshot, n)
                    if self.pending and monotonic() < self.pending.deadline:
                        raise invalid("pending")
                    # A fresh sample after the settling window permits a new merge.
                    self.pending = None
                    if fresh.settings.unit != z.settings.unit:
                        raise invalid("unit_changed")
                    if not self.client.listed(self.serial):
                        raise invalid("missing")
                    desired = command.merge(
                        fresh,
                        bounds,
                        converted=self.hass.config.units.temperature_unit
                        != UNITS[fresh.settings.unit],
                    )
                    if command.away is None:
                        if desired == fresh.settings:
                            return
                    elif command.away and (
                        snapshot.invalid
                        or snapshot.issues
                        or any(
                            snapshot.get(zone.number) is None
                            for zone in (*previous.zones, *previous.stale)
                        )
                    ):
                        raise invalid("missing")
                    elif all(zone.away == command.away for zone in snapshot.zones):
                        return
                    self.pending = Pending(
                        n,
                        desired,
                        command.away,
                        monotonic() + VERIFY_SECONDS,
                        frozenset(zone.number for zone in snapshot.zones),
                        fresh.settings,
                        bounds,
                    )
                    sent = True
                    self.writes += 1
                    if command.away is None:
                        await self.client.update(snapshot, n, desired)
                    else:
                        await self.client.set_away(snapshot, command.away)
                except (ConfigEntryAuthFailed, InvalidCredentials) as exc:
                    self.pending = None
                    self.async_set_update_error(exc)
                    self.entry.async_start_reauth_if_available(self.hass)
                    raise HomeAssistantError(
                        translation_domain=DOMAIN, translation_key="auth"
                    ) from exc
                except UpdateFailed as exc:
                    self.async_set_update_error(exc)
                    raise HomeAssistantError(
                        translation_domain=DOMAIN, translation_key="unavailable"
                    ) from exc
                except Uncertain:
                    # A lost or unfamiliar acknowledgement may hide an applied
                    # change. Verify with the same GET budget, never another PUT.
                    self.failure = "Uncertain"
                except ClientError as exc:
                    if sent:
                        self.pending = None
                    self.failure = type(exc).__name__
                    raise HomeAssistantError(
                        translation_domain=DOMAIN,
                        translation_key="rejected"
                        if isinstance(exc, Rejected)
                        else "unavailable",
                    ) from exc
                finally:
                    if sent and self.pending:
                        self.pending = replace(
                            self.pending, deadline=monotonic() + VERIFY_SECONDS
                        )
            # Coordinator refresh takes its own lock. Never await it under _io.
            try:
                async with asyncio.timeout(VERIFY_SECONDS):
                    for delay in VERIFY_DELAYS:
                        await asyncio.sleep(delay)
                        if self.pending is not None:
                            await self.async_refresh()
                        if self.pending is None:
                            return
                        if not self.last_update_success:
                            error = self.last_exception
                            if (
                                not isinstance(error, UpdateFailed)
                                or not isinstance(
                                    error.__cause__, (Unavailable, Malformed)
                                )
                                or isinstance(error.__cause__, RateLimited)
                            ):
                                break
            except TimeoutError:
                self.failure = "TimeoutError"
                # Cancellation inside HA's refresh marks failure before it can
                # notify listeners. async_set_update_error only notifies on change.
                if self.last_update_success:
                    self.async_set_update_error(UpdateFailed("Readback timed out"))
                else:
                    self.async_update_listeners()
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="uncertain"
            )
