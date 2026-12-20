"""Diagnostic binary sensor platform for Android TV HA Bridge."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import BridgeCoordinator
from .entity import BridgeEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up diagnostic binary sensors for Android TV HA Bridge."""
    coordinator: BridgeCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([NotificationListenerBinarySensor(coordinator)])


class NotificationListenerBinarySensor(BridgeEntity, BinarySensorEntity):
    """Reports whether the TV app's NotificationListenerService is currently bound."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_translation_key = "notification_listener"

    def __init__(self, coordinator: BridgeCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{self._device_id}_notification_listener"

    @property
    def available(self) -> bool:
        """Available only while connected to the TV bridge."""
        return bool(self.coordinator.data.connected)

    @property
    def is_on(self) -> bool:
        """True when notification_listener subsystem reports 'bound'."""
        health = self.coordinator.data.health
        if health is None:
            return False
        return health.subsystems.notification_listener == "bound"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return listener subsystem details."""
        health = self.coordinator.data.health
        return {
            "status": (
                health.subsystems.notification_listener if health is not None else None
            ),
            "last_listener_bind_ts": (
                health.last_listener_bind_ts if health is not None else None
            ),
        }
