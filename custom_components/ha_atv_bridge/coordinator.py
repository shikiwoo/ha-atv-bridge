"""DataUpdateCoordinator owning the WebSocket client and ADB recovery manager."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .client import (
    BridgeCertMismatchError,
    BridgeWsClient,
    async_fetch_remote_artwork,
    compute_artwork_hash,
    is_valid_image_bytes,
    verify_image_with_pillow,
)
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
    MediaSnapshot,
    ReadyArtwork,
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
        self._ready_artwork: ReadyArtwork | None = None
        self._artwork_task: asyncio.Task[None] | None = None
        self._artwork_generation: int = 0
        self._in_flight_source_key: str | None = None
        self._failed_source_key: str | None = None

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

    @property
    def ready_artwork(self) -> ReadyArtwork | None:
        """Return the currently validated, complete artwork bytes if ready."""
        return self._ready_artwork

    async def async_start(self) -> None:
        """Start the persistent WebSocket client."""
        self.ws_client.start()

    async def async_shutdown(self) -> None:
        """Stop WebSocket client, recovery manager, and artwork loader cleanly."""
        await self._async_cancel_artwork_task()
        self._ready_artwork = None
        self._failed_source_key = None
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

    async def async_fetch_artwork(
        self,
        *,
        expected_hash: str | None = None,
        expected_size: int | None = None,
        expected_mime: str | None = None,
    ) -> tuple[bytes | None, str | None]:
        """Fetch active media artwork bytes from the TV bridge."""
        return await self.ws_client.async_fetch_artwork(
            expected_hash=expected_hash,
            expected_size=expected_size,
            expected_mime=expected_mime,
        )

    async def async_fetch_remote_artwork(self, url: str) -> tuple[bytes | None, str | None]:
        """Fetch remote artwork bytes using HA's shared aiohttp session when available."""
        session = None
        try:
            from homeassistant.helpers.aiohttp_client import async_get_clientsession

            session = async_get_clientsession(self.hass)
        except Exception:  # pragma: no cover - fallback outside full HA runtime
            session = None
        return await async_fetch_remote_artwork(url, session=session)

    async def _async_verify_artwork_bytes(
        self,
        data: bytes,
        content_type: str | None,
        *,
        expected_size: int | None = None,
        expected_hash: str | None = None,
    ) -> bool:
        if not is_valid_image_bytes(
            data,
            content_type,
            expected_size=expected_size,
            expected_hash=expected_hash,
        ):
            return False
        if hasattr(self.hass, "async_add_executor_job"):
            return bool(await self.hass.async_add_executor_job(verify_image_with_pillow, data))
        return verify_image_with_pillow(data)

    def _cancel_artwork_task(self) -> None:
        self._artwork_generation += 1
        self._in_flight_source_key = None
        if self._artwork_task is not None:
            self._artwork_task.cancel()
            self._artwork_task = None

    async def _async_cancel_artwork_task(self) -> None:
        self._artwork_generation += 1
        self._in_flight_source_key = None
        task = self._artwork_task
        self._artwork_task = None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    def _sync_artwork_for_state(self, state: StateSnapshot) -> None:
        media = state.media
        if state.screen_on is False or media.state not in ("playing", "paused", "buffering"):
            self._cancel_artwork_task()
            self._ready_artwork = None
            self._failed_source_key = None
            return

        if not media.artwork_url and not media.artwork_hash:
            self._cancel_artwork_task()
            self._ready_artwork = None
            self._failed_source_key = None
            return

        source_key = (
            f"{media.artwork_url or ''}|{media.artwork_hash or ''}|"
            f"{media.artwork_size or ''}|{media.artwork_mime or ''}"
        )
        if self._ready_artwork is not None and self._ready_artwork.source_key == source_key:
            return
        if (
            self._in_flight_source_key == source_key
            and self._artwork_task is not None
            and not self._artwork_task.done()
        ):
            return
        if self._failed_source_key == source_key:
            return

        self._cancel_artwork_task()
        generation = self._artwork_generation
        self._in_flight_source_key = source_key
        self._artwork_task = asyncio.create_task(
            self._async_load_artwork(generation, source_key, media),
            name="ha_atv_bridge_artwork_load",
        )

    async def _async_load_artwork(
        self,
        generation: int,
        source_key: str,
        media: MediaSnapshot,
    ) -> None:
        try:
            image: bytes | None = None
            content_type: str | None = None
            used_url: str | None = None

            if media.artwork_url:
                cand_data, cand_ct = await self.async_fetch_remote_artwork(media.artwork_url)
                if cand_data is not None and await self._async_verify_artwork_bytes(
                    cand_data, cand_ct
                ):
                    image, content_type, used_url = cand_data, cand_ct, media.artwork_url
                elif cand_data is not None:
                    _LOGGER.debug(
                        "Rejected remote artwork from %s after full validation (%d bytes)",
                        media.artwork_url,
                        len(cand_data),
                    )

            if image is None and media.artwork_hash:
                cand_data, cand_ct = await self.async_fetch_artwork(
                    expected_hash=media.artwork_hash,
                    expected_size=media.artwork_size,
                    expected_mime=media.artwork_mime,
                )
                if cand_data is not None and await self._async_verify_artwork_bytes(
                    cand_data,
                    cand_ct,
                    expected_size=media.artwork_size,
                    expected_hash=media.artwork_hash,
                ):
                    image, content_type, used_url = cand_data, cand_ct, None
                elif cand_data is not None:
                    _LOGGER.debug(
                        "Rejected local artwork hash=%s after full validation (%d bytes)",
                        media.artwork_hash,
                        len(cand_data),
                    )

            if generation != self._artwork_generation:
                return

            if image is not None:
                resolved_ct = content_type or media.artwork_mime or "image/jpeg"
                content_hash = compute_artwork_hash(image)
                self._failed_source_key = None
                self._ready_artwork = ReadyArtwork(
                    data=image,
                    content_type=resolved_ct,
                    content_hash=content_hash,
                    source_key=source_key,
                    source_url=used_url,
                )
                _LOGGER.debug(
                    "Published validated artwork hash=%s bytes=%d mime=%s source=%s",
                    content_hash,
                    len(image),
                    resolved_ct,
                    used_url or "tv",
                )
                self.async_set_updated_data(self.data)
            else:
                self._failed_source_key = source_key
                if self._ready_artwork is not None:
                    self._ready_artwork = None
                    self.async_set_updated_data(self.data)
        except asyncio.CancelledError:
            raise
        except Exception as err:  # pragma: no cover - defensive guard
            _LOGGER.debug("Unexpected error loading artwork for %s: %s", source_key, err)
            if generation == self._artwork_generation:
                self._failed_source_key = source_key
                if self._ready_artwork is not None:
                    self._ready_artwork = None
                    self.async_set_updated_data(self.data)
        finally:
            if generation == self._artwork_generation:
                self._in_flight_source_key = None
                self._artwork_task = None

    async def async_request_listener_rebind(self) -> dict[str, Any] | None:
        """Ask the TV app to soft-rebind its NotificationListenerService."""
        return await self.ws_client.async_send_command(CMD_REQUEST_LISTENER_REBIND)

    async def async_trigger_manual_recovery(self) -> bool:
        """Manually trigger ADB recovery (start FGS + rebind listener)."""
        return await self.recovery.async_trigger_manual_recovery()

    async def _handle_hello(self, hello: HelloPayload) -> None:
        self.auth_failed = False
        self.cert_mismatch = False
        self._failed_source_key = None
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
        self.data = new_state
        self._sync_artwork_for_state(hello.state)
        self.async_set_updated_data(new_state)
        await self.recovery.async_on_state(
            connected=True,
            notification_listener_status=hello.health.subsystems.notification_listener,
        )

    async def _handle_state(self, state: StateSnapshot) -> None:
        self.data.state = state
        self.data.connected = True
        self.data.last_update_ts = int(time.time() * 1000)
        self._sync_artwork_for_state(state)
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
        self._cancel_artwork_task()
        self._ready_artwork = None
        self._failed_source_key = None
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
