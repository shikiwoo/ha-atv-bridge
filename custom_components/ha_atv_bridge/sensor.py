"""Diagnostic sensor platform for Android TV HA Bridge."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, HEALTH_OPTIONS
from .coordinator import BridgeCoordinator
from .entity import BridgeEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up diagnostic sensors for Android TV HA Bridge."""
    coordinator: BridgeCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([BridgeHealthSensor(coordinator)])


class BridgeHealthSensor(BridgeEntity, SensorEntity):
    """Diagnostic health enum sensor (always available)."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = list(HEALTH_OPTIONS)
    _attr_translation_key = "bridge_health"

    def __init__(self, coordinator: BridgeCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{self._device_id}_health"

    @property
    def available(self) -> bool:
        """Always available so dashboards/automations observe disconnected/auth_failed."""
        return True

    @property
    def native_value(self) -> str:
        """Return derived bridge health enum value."""
        return self.coordinator.derived_health

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return subsystem and recovery diagnostics."""
        health = self.coordinator.data.health
        attrs: dict[str, Any] = {
            "connected": self.coordinator.data.connected,
            "last_update_ts": self.coordinator.data.last_update_ts,
            "last_error": self.coordinator.data.last_error,
            "recovery": self.coordinator.recovery.diagnostic_dict(),
        }
        if health is not None:
            attrs.update(
                {
                    "overall": health.overall,
                    "uptime_s": health.uptime_s,
                    "active_sessions": health.active_sessions,
                    "last_listener_bind_ts": health.last_listener_bind_ts,
                    "device_last_error": health.last_error,
                    "notification_listener": health.subsystems.notification_listener,
                    "usage_stats": health.subsystems.usage_stats,
                    "audio_monitor": health.subsystems.audio_monitor,
                }
            )
        return attrs
