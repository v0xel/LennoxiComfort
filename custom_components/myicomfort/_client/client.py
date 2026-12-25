"""Async gateway protocol. Callers own the session and serialize gateway writes."""

import asyncio
import math
import random
from collections import Counter
from collections.abc import Awaitable, Callable
from email.utils import parsedate_to_datetime
from time import monotonic, time
from typing import Any

import aiohttp

from .. import _client
from .exceptions import (
    InvalidCredentials,
    Malformed,
    MissingPayload,
    RateLimited,
    Rejected,
    SelectionError,
    Unavailable,
    Uncertain,
)
from .models import (
    Settings,
    Snapshot,
    Zone,
    ZoneRows,
    code,
    envelope,
    index_rows,
    parse_systems,
    parse_zone,
)

HOSTS = {"lennox": "services.myicomfort.com", "airease": "services.mycomfortsync.com"}
TIMEOUT = aiohttp.ClientTimeout(total=20, connect=5, sock_read=15)


async def _once(
    req: aiohttp.ClientRequest,
    handler: Callable[[aiohttp.ClientRequest], Awaitable[aiohttp.ClientResponse]],
) -> aiohttp.ClientResponse:
    """Intercept disconnects before aiohttp's built-in idempotent PUT retry."""
    try:
        return await handler(req)
    except (aiohttp.ClientOSError, aiohttp.ServerDisconnectedError):
        raise Uncertain from None


def _cooldown(header: str | None) -> float:
    if header:
        try:
            seconds = float(header)
            if math.isfinite(seconds) and seconds >= 0:
                return min(86400, seconds)
        except ValueError:
            try:
                return min(
                    86400, max(0, parsedate_to_datetime(header).timestamp() - time())
                )
            except (TypeError, ValueError, OverflowError, OSError):
                pass
    return 60


class Client:
    """One instance per account, sharing rate limits across gateways."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        provider: str,
        username: str,
        password: str,
    ) -> None:
        if provider not in HOSTS:
            raise SelectionError
        if not username.strip() or ":" in username or not password:
            raise InvalidCredentials
        self.session = session
        self._url = f"https://{HOSTS[provider]}/DBAcessService.svc/"
        self._user = username
        self._auth = aiohttp.encode_basic_auth(username, password)
        self._blocked_until = 0.0
        self._inventory_lock = asyncio.Lock()
        self._units: dict[str, frozenset[int]] = {}
        self._systems: tuple[str, ...] = ()
        self.incomplete_inventory = False
        self.retries = 0
        self.readable: frozenset[str] = frozenset()
        self._last_inventory: frozenset[str] = frozenset()
        self._known: dict[str, Snapshot] = {}
        self.requests: Counter[str] = Counter()

    async def _request(
        self,
        endpoint: str,
        params: dict[str, str],
        *,
        write: bool = False,
        payload: dict[str, Any] | None = None,
    ) -> object:
        if write and _client.READ_ONLY:
            raise Rejected
        headers = {"Authorization": self._auth}
        if payload is not None:
            headers.update(
                contentType="application/x-www-form-urlencoded",
                requestContentType="application/json; charset=utf-8",
            )
        if monotonic() < self._blocked_until:
            raise RateLimited
        self.requests[endpoint] += 1
        try:
            async with self.session.request(
                "PUT" if write else "GET",
                self._url + endpoint,
                headers=headers,
                params=params,
                json=payload,
                allow_redirects=False,
                timeout=TIMEOUT,
                middlewares=(_once,) if write else None,
            ) as response:
                status = response.status
                if status == 401:
                    raise InvalidCredentials("HTTP 401")
                retry = response.headers.get("Retry-After")
                if status == 429 or (status == 503 and retry):
                    self._blocked_until = max(
                        self._blocked_until, monotonic() + _cooldown(retry)
                    )
                    if write and status == 503:
                        raise Uncertain
                    raise RateLimited(f"HTTP {status}")
                if 400 <= status < 500 and status != 408:
                    raise Rejected(f"HTTP {status}")
                if not 200 <= status < 300:
                    raise Unavailable(f"HTTP {status}")
                data = envelope(await response.json(content_type=None), endpoint)
                if data is False:
                    raise Rejected
                if (
                    write
                    and data is not True
                    and not (isinstance(data, dict) and data.get("Success") is True)
                ):
                    raise Uncertain
                return data
        except (ValueError, RecursionError):
            if write:
                raise Uncertain from None
            raise MissingPayload("Response contains invalid JSON") from None
        except (RateLimited, SelectionError) as exc:
            if write and isinstance(exc, SelectionError):
                raise Uncertain from None
            raise
        except Unavailable:
            if write:
                raise Uncertain from None
            raise
        except (TimeoutError, aiohttp.ClientError) as exc:
            if write:
                raise Uncertain from None
            reason = (
                "request timed out"
                if isinstance(exc, TimeoutError)
                else "network request failed"
            )
            raise Unavailable(reason) from None

    async def _get[T](
        self,
        endpoint: str,
        params: dict[str, str],
        parse: Callable[[object], T],
        *,
        retry_if: Callable[[T], bool] | None = None,
    ) -> T:
        """One shared retry budget for transport, decoding and response shape."""
        try:
            result = parse(await self._request(endpoint, params))
            if retry_if is None or not retry_if(result):
                return result
        except RateLimited:
            raise
        except InvalidCredentials:
            # Confirm a surprising 401 on an established session once.
            if not self._systems:
                raise
        except (Malformed, Unavailable):
            pass
        self.retries += 1
        await asyncio.sleep(random.uniform(0.1, 0.4))
        return parse(await self._request(endpoint, params))

    async def _inventory(self, *, strict: bool) -> tuple[tuple[str, ...], bool]:
        return await self._get(
            "GetSystemsInfo",
            {"UserId": self._user},
            lambda data: parse_systems(data, strict=strict),
            retry_if=lambda inventory: not inventory[0],
        )

    async def discover(self, *, strict: bool = False) -> tuple[str, ...]:
        async with self._inventory_lock:
            self._systems, self.incomplete_inventory = await self._inventory(
                strict=strict
            )
            # A damaged list cannot confirm that a previously seen device is gone.
            listed = frozenset(self._systems)
            if self.incomplete_inventory:
                self.readable |= listed
                self._last_inventory |= listed
            else:
                self.readable = self._last_inventory | listed
                self._last_inventory = listed
            return self._systems

    def listed(self, serial: str) -> bool:
        return serial in self._systems

    async def recheck_listing(self, serial: str) -> bool:
        """Reconfirm an omitted gateway without counting another scheduled miss."""
        async with self._inventory_lock:
            if self.listed(serial):
                return True
            if serial not in self.readable:
                return False
            serials, _ = await self._inventory(strict=True)
            if serial not in serials:
                return False
            # Only restore this existing binding. Runtime owns new discoveries.
            self._systems += (serial,)
            self._last_inventory |= {serial}
            return True

    async def snapshot(self, serial: str) -> Snapshot:
        if serial not in self.readable:
            raise SelectionError

        async def fetch(unit: int) -> tuple[ZoneRows, set[str]]:
            return await self._get(
                "GetTStatInfoList",
                {"gatewaysn": serial, "TempUnit": str(unit)},
                lambda data: index_rows(data, serial),
            )

        self._known.pop(serial, None)
        known_units = self._units.get(serial, frozenset({0}))
        unit = min(known_units)
        other: ZoneRows | None = None
        alternate_failure: (
            Unavailable | Rejected | Malformed | SelectionError | None
        ) = None
        try:
            rows, issues = await fetch(unit)
            ambiguous = bool(issues)
        except (Unavailable, Malformed, Rejected) as exc:
            if isinstance(exc, RateLimited) or len(known_units) < 2:
                raise
            # Only query a second unit previously observed on this gateway.
            # The failed unit has spent its entire budget for this poll.
            alternate_failure = exc
            other = {}
            unit = 1 - unit
            rows, issues = await fetch(unit)
            ambiguous = bool(issues)
            issues.add("Pref_Temp_Units primary read unavailable")
        zones: list[Zone] = []
        invalid: list[int] = []
        for n, row in sorted(rows.items()):
            try:
                preferred = code(row.get("Pref_Temp_Units"), 2, "Pref_Temp_Units")
                if preferred != unit:
                    if other is None:
                        try:
                            other, errors = await fetch(preferred)
                            issues.update(errors)
                            ambiguous |= bool(errors)
                        except (
                            Unavailable,
                            Rejected,
                            Malformed,
                            SelectionError,
                        ) as exc:
                            # Do not lose the first unit's zones or retry once per sibling.
                            alternate_failure = exc
                            other = {}
                            ambiguous |= isinstance(exc, SelectionError)
                            issues.add(
                                str(exc) or "Pref_Temp_Units alternate read unavailable"
                            )
                    row = other.get(n, {})
                    if (
                        code(row.get("Pref_Temp_Units"), 2, "Pref_Temp_Units")
                        != preferred
                    ):
                        raise Malformed("Pref_Temp_Units changed during read")
                zones.append(parse_zone(n, row))
            except Malformed as exc:
                invalid.append(n)
                issues.add(str(exc))
        if not zones:
            if alternate_failure:
                raise alternate_failure
            raise Malformed(", ".join(sorted(issues)) or "tStatInfo empty")
        observed = frozenset(z.settings.unit for z in zones)
        self._units[serial] = observed | known_units if alternate_failure else observed
        result = Snapshot(
            serial, tuple(zones), tuple(invalid), tuple(sorted(issues)), ambiguous
        )
        self._known[serial] = result
        return result

    def _check(self, snapshot: Snapshot) -> None:
        if (
            snapshot.ambiguous
            or snapshot.serial not in self._systems
            or self._known.get(snapshot.serial) is not snapshot
        ):
            raise SelectionError

    async def update(self, snapshot: Snapshot, zone: int, settings: Settings) -> None:
        self._check(snapshot)
        if type(zone) is not int:
            raise SelectionError
        code(zone, 2**31)
        current = snapshot.get(zone)
        if current is None or current.settings.unit != settings.unit or current.away:
            raise SelectionError
        settings.validate_update(current.settings)
        del self._known[snapshot.serial]
        await self._request(
            "SetTStatInfo",
            {},
            write=True,
            payload={
                "Cool_Set_Point": settings.cool,
                "Heat_Set_Point": settings.heat,
                "Fan_Mode": settings.fan,
                "Operation_Mode": settings.mode,
                "Pref_Temp_Units": settings.unit,
                "Zone_Number": zone,
                "GatewaySN": snapshot.serial,
            },
        )

    async def set_away(self, snapshot: Snapshot, away: bool) -> None:
        self._check(snapshot)
        if not isinstance(away, bool) or (
            away and (snapshot.invalid or snapshot.issues)
        ):
            raise SelectionError
        del self._known[snapshot.serial]
        await self._request(
            "SetAwayModeNew",
            {"gatewaysn": snapshot.serial, "awaymode": str(int(away))},
            write=True,
        )
