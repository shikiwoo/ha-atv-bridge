"""Diagnostic button platform for Android TV HA Bridge."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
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
    """Set up diagnostic recovery buttons for Android TV HA Bridge."""
    coordinator: BridgeCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        [
            RecoverBridgeButton(coordinator),
            RebindListenerButton(coordinator),
        ]
    )


class RecoverBridgeButton(BridgeEntity, ButtonEntity):
    """Manually trigger ADB foreground service start + notification listener rebind."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "recover_bridge"

    def __init__(self, coordinator: BridgeCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{self._device_id}_recover_bridge"

    @property
    def available(self) -> bool:
        """Always available so recovery can be triggered while disconnected."""
        return True

    async def async_press(self) -> None:
        """Trigger manual ADB recovery."""
        await self.coordinator.async_trigger_manual_recovery()


class RebindListenerButton(BridgeEntity, ButtonEntity):
    """Ask the TV bridge over WebSocket to soft-rebind NotificationListenerService."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "rebind_listener"

    def __init__(self, coordinator: BridgeCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{self._device_id}_rebind_listener"

    @property
    def available(self) -> bool:
        """Available only while WebSocket is connected."""
        return bool(self.coordinator.data.connected)

    async def async_press(self) -> None:
        """Send request_listener_rebind command."""
        await self.coordinator.async_request_listener_rebind()
