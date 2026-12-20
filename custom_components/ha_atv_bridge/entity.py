"""Base entity class for Android TV HA Bridge."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_DEVICE_ID, CONF_MODEL, DOMAIN
from .coordinator import BridgeCoordinator


class BridgeEntity(CoordinatorEntity[BridgeCoordinator]):
    """Common base entity tied to the TV bridge device."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: BridgeCoordinator) -> None:
        super().__init__(coordinator)
        self._device_id = str(
            coordinator.data.device_id
            or coordinator.entry.data.get(CONF_DEVICE_ID)
            or coordinator.entry.entry_id
        )

    @property
    def device_info(self) -> DeviceInfo:
        """Return device registry metadata for this Android TV."""
        model = (
            self.coordinator.data.model
            or self.coordinator.entry.data.get(CONF_MODEL)
            or "Android TV"
        )
        return DeviceInfo(
            identifiers={(DOMAIN, self._device_id)},
            name=model,
            manufacturer="Android TV",
            model=model,
            sw_version=self.coordinator.data.app_version,
        )
