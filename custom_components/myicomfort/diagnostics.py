"""Allowlist only non-identifying counters and health indicators."""

from time import monotonic
from typing import Any

from homeassistant.core import HomeAssistant

from . import ComfortEntry, _client


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ComfortEntry
) -> dict[str, Any]:
    runtime = entry.runtime_data
    return {
        "read_only": _client.READ_ONLY,
        "read_retries": runtime.client.retries,
        "incomplete_inventory": runtime.client.incomplete_inventory,
        "requests": dict(runtime.client.requests),
        "gateways": [
            {
                "available": g.last_update_success and g.active,
                "failure": g.failure,
                "age_seconds": int(monotonic() - g.last_success)
                if g.last_success is not None
                else None,
                "reads": g.reads,
                "writes": g.writes,
                "unconfirmed": g.pending is not None,
                "zones": len(g.data.zones) if g.data else 0,
                "stale_zones": len(g.data.stale) if g.data else 0,
                "ambiguous_identity": bool(g.data and g.data.ambiguous),
                "listed": runtime.client.listed(g.serial),
                "invalid_zones": len(g.data.invalid) if g.data else 0,
            }
            for g in runtime.gateways.values()
        ],
    }
