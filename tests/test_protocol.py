import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock, Mock

import aiohttp
import pytest

from custom_components.myicomfort._client.client import Client, _cooldown
from custom_components.myicomfort._client.exceptions import (
    InvalidCredentials,
    Malformed,
    RateLimited,
    Rejected,
    SelectionError,
    Unavailable,
    Uncertain,
)

SYSTEMS = {"Systems": [{"Gateway_SN": "gw"}, {"Gateway_SN": "other"}]}
ROW = {
    "Zone_Number": "0",
    "Pref_Temp_Units": 0,
    "Operation_Mode": 1,
    "Fan_Mode": 0,
    "System_Status": 0,
    "Away_Mode": 0,
    "Indoor_Temp": "71",
    "Indoor_Humidity": 42,
    "Heat_Set_Point": 67,
    "Cool_Set_Point": 77,
}
STATUS = {"tStatInfo": [ROW]}


def response(body, status=200, **headers):
    request = AsyncMock()
    request.__aenter__.return_value = Mock(
        status=status,
        headers=headers,
        json=AsyncMock(
            return_value=body, side_effect=body if isinstance(body, Exception) else None
        ),
    )
    return request


def setup(*responses, provider="lennox"):
    session = Mock(headers={})
    session.request.side_effect = responses
    return Client(session, provider, "user&name", "test")


@pytest.mark.parametrize(
    "provider,host",
    [("lennox", "services.myicomfort.com"), ("airease", "services.mycomfortsync.com")],
)
async def test_protocol(provider, host):
    client = setup(
        response(SYSTEMS),
        response(STATUS),
        response({"Success": True}),
        response(STATUS),
        response(True),
        provider=provider,
    )
    assert await client.discover() == ("gw", "other")
    snap = await client.snapshot("gw")
    assert snap.get(0).temperature == 71
    await client.update(snap, 0, replace(snap.get(0).settings, fan=2))
    with pytest.raises(SelectionError):
        await client.set_away(snap, True)
    await client.set_away(await client.snapshot("gw"), True)
    calls = client.session.request.call_args_list
    assert calls[0].args[1] == f"https://{host}/DBAcessService.svc/GetSystemsInfo"
    assert calls[0].kwargs["params"] == {"UserId": "user&name"}
    assert calls[2].kwargs["json"]["Fan_Mode"] == 2
    assert calls[4].kwargs["params"] == {"gatewaysn": "gw", "awaymode": "1"}
    assert all(
        call.kwargs["headers"]["Authorization"].startswith("Basic ")
        and not call.kwargs["allow_redirects"]
        for call in calls
    )
    assert not client.session.headers and not client.session.close.called


@pytest.mark.parametrize(
    "status,body,error",
    [
        (401, None, InvalidCredentials),
        (400, None, Rejected),
        (503, {}, Unavailable),
        (200, ValueError(), Malformed),
        (200, {"Error": "failed"}, Rejected),
        (200, {"Systems": [{}, {}]}, Malformed),
        (200, {"Systems": [{"Gateway_SN": "gw"}] * 2}, SelectionError),
        (200, None, Malformed),
    ],
)
async def test_discovery_failures(status, body, error, monkeypatch):
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    client = setup(response(body, status), response(body, status))
    with pytest.raises(error):
        await client.discover()
    assert client.session.request.call_count == (
        2 if error in (Malformed, Unavailable) else 1
    )


async def test_cooldown(monkeypatch):
    monkeypatch.setattr(
        "custom_components.myicomfort._client.client.monotonic", lambda: 1
    )
    client = setup(
        response(SYSTEMS), response({}, 429, **{"Retry-After": "10"}), response(STATUS)
    )
    await client.discover()
    for serial in ("gw", "other"):
        with pytest.raises(RateLimited):
            await client.snapshot(serial)
    assert client.session.request.call_count == 2
    monkeypatch.setattr(
        "custom_components.myicomfort._client.client.monotonic", lambda: 12
    )
    assert (await client.snapshot("gw")).zones
    assert _cooldown("1e12") == _cooldown("86400") == 86400
    assert _cooldown("bad") == 60 and _cooldown("Wed, 21 Oct 2015 07:28:00 GMT") == 0


@pytest.mark.parametrize(
    "result,error",
    [
        (TimeoutError(), Uncertain),
        (response(None, 503), Uncertain),
        (response(ValueError()), Uncertain),
        (response({"Success": False}), Rejected),
        (response({"Success": 1}), Uncertain),
        (response(None, 401), InvalidCredentials),
        (response({}, 503, **{"Retry-After": "60"}), Uncertain),
        (response({}, 429), RateLimited),
    ],
)
async def test_no_write_replay(result, error):
    client = setup(response(SYSTEMS), response(STATUS), result)
    await client.discover()
    with pytest.raises(error):
        await client.set_away(await client.snapshot("gw"), True)
    assert client.session.request.call_count == 3


async def test_disconnect_and_cancellation():
    client = setup(
        TimeoutError(),
        response(SYSTEMS),
        response(STATUS),
        response(True),
        asyncio.CancelledError(),
    )
    await client.discover()
    await client.set_away(await client.snapshot("gw"), True)
    (guard,) = client.session.request.call_args.kwargs["middlewares"]
    handler = AsyncMock(side_effect=aiohttp.ServerDisconnectedError())
    with pytest.raises(Uncertain):
        await guard(Mock(), handler)
    handler.assert_awaited_once()
    with pytest.raises(asyncio.CancelledError):
        await client.snapshot("gw")


@pytest.mark.parametrize(
    "rows,error",
    [
        ([ROW, ROW], SelectionError),
        ([{}], SelectionError),
        ([dict(ROW, GatewaySN="wrong")], SelectionError),
        ([dict(ROW, Operation_Mode=-1)], Malformed),
        ([dict(ROW, Heat_Set_Point="nan")], Malformed),
        ([dict(ROW, Fan_Mode=9)], Malformed),
        ([dict(ROW, Pref_Temp_Units=3)], Malformed),
        ([], Malformed),
    ],
)
async def test_no_fallback(rows, error):
    client = setup(
        response(SYSTEMS), response({"tStatInfo": rows}), response({"tStatInfo": rows})
    )
    await client.discover()
    with pytest.raises(SelectionError):
        await client.snapshot("missing")
    with pytest.raises(error):
        await client.snapshot("gw")
    assert client.session.request.call_count == (2 if rows else 3)


async def test_unit_negotiation_and_invalid_target():
    celsius = dict(ROW, Zone_Number=1, Pref_Temp_Units=1, Indoor_Humidity=None)
    client = setup(
        response(SYSTEMS),
        response({"tStatInfo": [celsius, ROW]}),
        response(
            {
                "tStatInfo": [
                    ROW,
                    dict(celsius, Indoor_Temp=21, Heat_Set_Point=19, Cool_Set_Point=25),
                ]
            }
        ),
    )
    await client.discover()
    snap = await client.snapshot("gw")
    assert snap.get(1).temperature == 21 and snap.get(1).humidity is None
    assert snap.get(0).temperature == 71
    assert client.session.request.call_args.kwargs["params"]["TempUnit"] == "1"
    with pytest.raises(SelectionError):
        await client.update(snap, 9, snap.get(0).settings)
    with pytest.raises(Malformed):
        await client.update(snap, 0, replace(snap.get(0).settings, cool=65))
    assert client.session.request.call_count == 3
    with pytest.raises(SelectionError):
        setup(provider="invalid")


async def test_legacy_envelopes_and_numeric_variants():
    import json

    raw = {key.lower().replace("_", ""): value for key, value in ROW.items()}
    raw.update(
        zonenumber=" 00.0 ",
        operationmode=1.0,
        fanmode=" 2 ",
        awaymode=" False ",
        indoorsensor="unused",
        indoortemp="not reported",
    )
    client = setup(
        response({"d": json.dumps({"systems": {"gatewaySN": "gw"}})}),
        response({"GetTStatInfoListResult": {"TStatInfo": raw, "Error": "0"}}, 201),
        response([dict(ROW, Away_Mode=True)]),
    )
    assert await client.discover() == ("gw",)
    zone = (await client.snapshot("gw")).get(0)
    assert zone.settings.mode == 1 and zone.settings.fan == 2 and not zone.away
    assert zone.temperature is None and zone.humidity == 42
    assert (await client.snapshot("gw")).get(0).away


@pytest.mark.parametrize(
    "bad",
    [
        response(ValueError()),
        response({"tStatInfo": []}),
        response(None, 204),
        response({"d": "{bad"}),
        response({}, 401),
        response(None, 502),
    ],
)
async def test_bad_sample_retries_once(bad, monkeypatch):
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    client = setup(response(SYSTEMS), bad, response(STATUS))
    await client.discover()
    snap = await client.snapshot("gw")
    assert snap.get(0).settings.heat == 67 and client.retries == 1
    assert client.session.request.call_count == 3


@pytest.mark.parametrize(
    "damaged",
    [
        None,
        dict(ROW, Zone_Number=1.4),
        dict(ROW, Zone_Number=True),
        dict(ROW, zoneNumber=8),
        dict(ROW, GatewaySN="elsewhere"),
    ],
)
async def test_identity_conflicts_prevent_control(damaged):
    client = setup(response(SYSTEMS), response([dict(ROW, Zone_Number=7), damaged]))
    await client.discover()
    snap = await client.snapshot("gw")
    assert snap.ambiguous and snap.get(7).temperature == 71
    with pytest.raises(SelectionError):
        await client.update(snap, 7, replace(snap.get(7).settings, fan=1))
    with pytest.raises(SelectionError):
        await client.set_away(snap, False)
    assert client.session.request.call_count == 2


async def test_secondary_unit_outage_isolated(monkeypatch):
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    mixed = [
        ROW,
        dict(ROW, Zone_Number=1, Pref_Temp_Units=1),
        dict(ROW, Zone_Number=2, Pref_Temp_Units=1),
    ]
    celsius = [
        dict(z, Indoor_Temp=21, Heat_Set_Point=19, Cool_Set_Point=24) for z in mixed[1:]
    ]
    client = setup(
        response(SYSTEMS),
        response(mixed),
        response({}, 503),
        response({}, 503),
        response(mixed),
        response(celsius),
    )
    await client.discover()
    partial = await client.snapshot("gw")
    assert partial.invalid == (1, 2) and partial.get(0).temperature == 71
    assert client.requests["GetTStatInfoList"] == 3
    recovered = await client.snapshot("gw")
    assert not recovered.invalid and recovered.get(1).temperature == 21
    assert recovered.get(0).temperature == 71


async def test_only_alternate_failure_preserves_outage_type(monkeypatch):
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    client = setup(
        response(SYSTEMS),
        response([dict(ROW, Pref_Temp_Units=1)]),
        response({}, 503),
        response({}, 503),
    )
    await client.discover()
    with pytest.raises(Unavailable):
        await client.snapshot("gw")


async def test_partial_inventory_does_not_prove_removal():
    partial = {"Systems": [None, {"GatewaySN": "other"}]}
    other = {"Systems": [{"GatewaySN": "other"}]}
    client = setup(
        response(SYSTEMS),
        response(partial),
        response(partial),
        response(other),
        response(other),
    )
    await client.discover()
    for _ in range(2):
        assert await client.discover() == ("other",)
        assert (
            client.incomplete_inventory
            and not client.listed("gw")
            and "gw" in client.readable
        )
    await client.discover()
    assert not client.incomplete_inventory and "gw" in client.readable
    await client.discover()
    assert "gw" not in client.readable


async def test_primary_unit_outage_on_known_mixed_gateway(monkeypatch):
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    mixed = [ROW, dict(ROW, Zone_Number=1, Pref_Temp_Units=1)]
    celsius = [
        ROW,
        dict(mixed[1], Indoor_Temp=21, Heat_Set_Point=19, Cool_Set_Point=24),
    ]
    client = setup(
        response(SYSTEMS),
        response(mixed),
        response(celsius),
        response({}, 503),
        response({}, 503),
        response(celsius),
        response(mixed),
        response(celsius),
    )
    await client.discover()
    assert len((await client.snapshot("gw")).zones) == 2
    partial = await client.snapshot("gw")
    assert partial.get(0) is None and partial.get(1).temperature == 21
    assert client.requests["GetTStatInfoList"] == 5
    with pytest.raises(SelectionError):
        await client.set_away(partial, True)
    recovered = await client.snapshot("gw")
    assert len(recovered.zones) == 2 and not recovered.issues


async def test_empty_inventory_retry_is_bounded(monkeypatch):
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    client = setup(
        response({"Systems": []}),
        response(SYSTEMS),
        response({"Systems": []}),
        response({"Systems": []}),
    )
    assert await client.discover() == ("gw", "other")
    assert await client.discover() == ()
    assert client.requests["GetSystemsInfo"] == 4 and client.retries == 2
    assert "gw" in client.readable and not client.listed("gw")
