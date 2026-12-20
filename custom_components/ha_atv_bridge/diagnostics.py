"""Diagnostics support for Android TV HA Bridge."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import CONF_TOKEN, DOMAIN
from .coordinator import BridgeCoordinator

TO_REDACT = {CONF_TOKEN}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant,
    entry: ConfigEntry,
) -> dict[str, Any]:
    """Return redacted diagnostics for a config entry."""
    coordinator: BridgeCoordinator | None = hass.data.get(DOMAIN, {}).get(entry.entry_id)

    payload: dict[str, Any] = {
        "entry": {
            "entry_id": entry.entry_id,
            "title": entry.title,
            "data": async_redact_data(dict(entry.data), TO_REDACT),
            "options": dict(entry.options),
        },
    }

    if coordinator is not None:
        payload["derived_health"] = coordinator.derived_health
        payload["auth_failed"] = coordinator.auth_failed
        payload["cert_mismatch"] = coordinator.cert_mismatch
        payload["state"] = asdict(coordinator.data)
        payload["recovery"] = coordinator.recovery.diagnostic_dict()

    return payload
