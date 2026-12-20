"""DataUpdateCoordinator owning the WebSocket client and ADB recovery manager."""

from __future__ import annotations

import logging
import time
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .client import BridgeCertMismatchError, BridgeWsClient
from .const import (
    CMD_REQUEST_LISTENER_REBIND,
    CONF_ADB_ENTITY_ID,
    CONF_APP_VERSION,
    CONF_AUTO_RECOVERY_ENABLED,
    CONF_CERT_FP,
    CONF_DEVICE_ID,
    CONF_HOST,
    CONF_MODEL,
    CONF_PORT,
    CONF_RECOVERY_GRACE_SECONDS,
    CONF_STANDBY_STATE,
    CONF_TOKEN,
    CONF_TREAT_BUFFERING_AS_PLAYING,
    CONF_USE_AUDIO_FALLBACK,
    DEFAULT_AUTO_RECOVERY_ENABLED,
    DEFAULT_LISTENER_GRACE_SECONDS,
    DEFAULT_PORT,
    DEFAULT_RECOVERY_GRACE_SECONDS,
    DEFAULT_STANDBY_STATE,
    DEFAULT_TREAT_BUFFERING_AS_PLAYING,
    DEFAULT_USE_AUDIO_FALLBACK,
    DOMAIN,
)
from .models import (
    BridgeState,
    HealthSnapshot,
    HelloPayload,
    StateSnapshot,
)
from .recovery import AdbRecoveryManager

_LOGGER = logging.getLogger(__name__)


class BridgeCoordinator(DataUpdateCoordinator[BridgeState]):
    """Push-based coordinator for a single Android TV HA Bridge device."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_{entry.data.get(CONF_DEVICE_ID, entry.entry_id)}",
            update_interval=None,
        )
        self.entry = entry
        self.data = BridgeState(
            connected=False,
            device_id=entry.data.get(CONF_DEVICE_ID),
            model=entry.data.get(CONF_MODEL),
            app_version=entry.data.get(CONF_APP_VERSION),
        )
        self.auth_failed: bool = False
        self.cert_mismatch: bool = False

        self.ws_client = BridgeWsClient(
            host=entry.data[CONF_HOST],
            port=int(entry.data.get(CONF_PORT, DEFAULT_PORT)),
            token=entry.data[CONF_TOKEN],
            cert_fp=entry.data[CONF_CERT_FP],
            on_hello=self._handle_hello,
            on_state=self._handle_state,
            on_health=self._handle_health,
            on_disconnect=self._handle_disconnect,
            on_auth_error=self._handle_auth_error,
            on_cert_mismatch=self._handle_cert_mismatch,
        )

        self.recovery = AdbRecoveryManager(
            hass=hass,
            adb_entity_id=entry.options.get(CONF_ADB_ENTITY_ID),
            enabled=bool(
                entry.options.get(
                    CONF_AUTO_RECOVERY_ENABLED, DEFAULT_AUTO_RECOVERY_ENABLED
                )
            ),
            server_grace_s=float(
                entry.options.get(
                    CONF_RECOVERY_GRACE_SECONDS, DEFAULT_RECOVERY_GRACE_SECONDS
                )
            ),
            listener_grace_s=DEFAULT_LISTENER_GRACE_SECONDS,
            send_rebind_command=self.async_request_listener_rebind,
            on_status_change=self._handle_recovery_status_change,
        )

    @property
    def use_audio_fallback(self) -> bool:
        """Return whether audio fallback is enabled in options."""
        return bool(
            self.entry.options.get(CONF_USE_AUDIO_FALLBACK, DEFAULT_USE_AUDIO_FALLBACK)
        )

    @property
    def treat_buffering_as_playing(self) -> bool:
        """Return whether buffering state should map to playing."""
        return bool(
            self.entry.options.get(
                CONF_TREAT_BUFFERING_AS_PLAYING, DEFAULT_TREAT_BUFFERING_AS_PLAYING
            )
        )

    @property
    def standby_state(self) -> str:
        """Return configured HA media_player state when TV screen is off."""
        return str(self.entry.options.get(CONF_STANDBY_STATE, DEFAULT_STANDBY_STATE))

    @property
    def derived_health(self) -> str:
        """Return the derived HEALTH_* enum string."""
        return self.data.derived_health(
            recovering=self.recovery.is_recovering,
            auth_failed=self.auth_failed or self.cert_mismatch,
        )

    async def async_start(self) -> None:
        """Start the persistent WebSocket client."""
        self.ws_client.start()

    async def async_shutdown(self) -> None:
        """Stop WebSocket client and recovery manager cleanly."""
        await self.recovery.async_shutdown()
        await self.ws_client.async_stop()

    def handle_options_updated(self) -> None:
        """Apply updated config entry options immediately."""
        self.recovery.update_config(
            adb_entity_id=self.entry.options.get(CONF_ADB_ENTITY_ID),
            enabled=bool(
                self.entry.options.get(
                    CONF_AUTO_RECOVERY_ENABLED, DEFAULT_AUTO_RECOVERY_ENABLED
                )
            ),
            server_grace_s=float(
                self.entry.options.get(
                    CONF_RECOVERY_GRACE_SECONDS, DEFAULT_RECOVERY_GRACE_SECONDS
                )
            ),
        )
        self.async_set_updated_data(self.data)

    async def async_send_command(self, action: str) -> dict[str, Any] | None:
        """Send a command action to the TV bridge."""
        return await self.ws_client.async_send_command(action)

    async def async_fetch_artwork(self) -> tuple[bytes | None, str | None]:
        """Fetch active media artwork bytes from the TV bridge."""
        return await self.ws_client.async_fetch_artwork()

    async def async_request_listener_rebind(self) -> dict[str, Any] | None:
        """Ask the TV app to soft-rebind its NotificationListenerService."""
        return await self.ws_client.async_send_command(CMD_REQUEST_LISTENER_REBIND)

    async def async_trigger_manual_recovery(self) -> bool:
        """Manually trigger ADB recovery (start FGS + rebind listener)."""
        return await self.recovery.async_trigger_manual_recovery()

    async def _handle_hello(self, hello: HelloPayload) -> None:
        self.auth_failed = False
        self.cert_mismatch = False
        new_state = BridgeState(
            connected=True,
            device_id=hello.device_id,
            model=hello.model or self.data.model,
            app_version=hello.app_version or self.data.app_version,
            android_sdk=hello.android_sdk,
            capabilities=list(hello.capabilities),
            state=hello.state,
            health=hello.health,
            last_update_ts=int(time.time() * 1000),
            last_error=None,
        )
        self.async_set_updated_data(new_state)
        await self.recovery.async_on_state(
            connected=True,
            notification_listener_status=hello.health.subsystems.notification_listener,
        )

    async def _handle_state(self, state: StateSnapshot) -> None:
        self.data.state = state
        self.data.connected = True
        self.data.last_update_ts = int(time.time() * 1000)
        self.async_set_updated_data(self.data)

    async def _handle_health(self, health: HealthSnapshot) -> None:
        self.data.health = health
        self.data.connected = True
        self.data.last_update_ts = int(time.time() * 1000)
        self.async_set_updated_data(self.data)
        await self.recovery.async_on_state(
            connected=True,
            notification_listener_status=health.subsystems.notification_listener,
        )

    async def _handle_disconnect(self, reason: str) -> None:
        self._mark_disconnected(reason)
        await self.recovery.async_on_state(
            connected=False,
            notification_listener_status=None,
        )

    async def _handle_auth_error(self, reason: str) -> None:
        _LOGGER.warning("Bridge authentication failed (%s); starting reauth", reason)
        self.auth_failed = True
        self._mark_disconnected(reason)
        self.entry.async_start_reauth(self.hass)

    async def _handle_cert_mismatch(self, err: BridgeCertMismatchError) -> None:
        _LOGGER.warning("Bridge certificate mismatch (%s); starting reauth", err)
        self.cert_mismatch = True
        self._mark_disconnected(str(err))
        self.entry.async_start_reauth(self.hass)

    def _mark_disconnected(self, reason: str) -> None:
        """Immediately mark disconnected and clear transient media snapshot."""
        new_state = BridgeState(
            connected=False,
            device_id=self.data.device_id,
            model=self.data.model,
            app_version=self.data.app_version,
            android_sdk=self.data.android_sdk,
            capabilities=list(self.data.capabilities),
            state=StateSnapshot(),
            health=self.data.health,
            last_update_ts=int(time.time() * 1000),
            last_error=reason,
        )
        self.async_set_updated_data(new_state)

    def _handle_recovery_status_change(self, _new_state: str) -> None:
        self.async_set_updated_data(self.data)
