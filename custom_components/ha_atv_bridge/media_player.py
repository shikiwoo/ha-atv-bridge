"""Media player platform for Android TV HA Bridge."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from homeassistant.components.media_player import (
    MediaPlayerDeviceClass,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
    MediaType,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .client import is_valid_image_bytes
from .const import (
    CMD_NEXT,
    CMD_PAUSE,
    CMD_PLAY,
    CMD_PLAY_PAUSE,
    CMD_PREVIOUS,
    CMD_STOP,
    DOMAIN,
)
from .coordinator import BridgeCoordinator
from .entity import BridgeEntity
from .models import ReadyArtwork

_LOGGER = logging.getLogger(__name__)

_ACTION_FEATURE_MAP: dict[str, MediaPlayerEntityFeature] = {
    CMD_PLAY: MediaPlayerEntityFeature.PLAY,
    CMD_PAUSE: MediaPlayerEntityFeature.PAUSE,
    CMD_PLAY_PAUSE: MediaPlayerEntityFeature.PLAY | MediaPlayerEntityFeature.PAUSE,
    CMD_STOP: MediaPlayerEntityFeature.STOP,
    CMD_NEXT: MediaPlayerEntityFeature.NEXT_TRACK,
    CMD_PREVIOUS: MediaPlayerEntityFeature.PREVIOUS_TRACK,
}

_CONTENT_TYPE_MAP: dict[str, MediaType | str] = {
    "video": MediaType.VIDEO,
    "music": MediaType.MUSIC,
    "game": MediaType.GAME,
}

_STANDBY_STATE_MAP: dict[str, MediaPlayerState] = {
    "off": MediaPlayerState.OFF,
    "idle": MediaPlayerState.IDLE,
    "standby": MediaPlayerState.OFF,  # Legacy option fallback (STANDBY removed in HA 2026.8)
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the Android TV HA Bridge media player entity."""
    coordinator: BridgeCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([BridgeMediaPlayer(coordinator)])


class BridgeMediaPlayer(BridgeEntity, MediaPlayerEntity):
    """Real-time push media player backed by Android MediaSession."""

    _attr_device_class = MediaPlayerDeviceClass.TV
    _attr_name = None
    _attr_media_image_remotely_accessible = False

    def __init__(self, coordinator: BridgeCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{self._device_id}_media_player"

    @property
    def available(self) -> bool:
        """Strictly reflects live WebSocket connectivity."""
        return bool(self.coordinator.data.connected)

    def _resolve_state_and_source(self) -> tuple[MediaPlayerState | None, str]:
        data = self.coordinator.data
        if not data.connected:
            return None, "disconnected"

        st = data.state
        if st.screen_on is False:
            standby_opt = self.coordinator.standby_state
            return _STANDBY_STATE_MAP.get(standby_opt, MediaPlayerState.OFF), "power"

        media_state = st.media.state
        if media_state == "playing":
            return MediaPlayerState.PLAYING, "media_session"
        if media_state == "paused":
            return MediaPlayerState.PAUSED, "media_session"
        if media_state == "buffering":
            if self.coordinator.treat_buffering_as_playing:
                return MediaPlayerState.PLAYING, "media_session"
            return MediaPlayerState.BUFFERING, "media_session"

        nls = (
            data.health.subsystems.notification_listener
            if data.health is not None
            else None
        )
        if (
            nls != "bound"
            and self.coordinator.use_audio_fallback
            and st.audio_active
            and st.audio_usage in ("media", "game")
        ):
            return MediaPlayerState.PLAYING, "audio_fallback"

        return MediaPlayerState.IDLE, "media_session"

    @property
    def state(self) -> MediaPlayerState | None:
        """Return mapped Home Assistant media player state."""
        resolved, _ = self._resolve_state_and_source()
        return resolved

    @property
    def supported_features(self) -> MediaPlayerEntityFeature:
        """Dynamically map active MediaController supported_actions."""
        features = MediaPlayerEntityFeature(0)
        for action in self.coordinator.data.state.media.supported_actions:
            mapped = _ACTION_FEATURE_MAP.get(action)
            if mapped is not None:
                features |= mapped
        return features

    @property
    def media_title(self) -> str | None:
        """Return title of current playing media."""
        return self.coordinator.data.state.media.title

    @property
    def media_artist(self) -> str | None:
        """Return artist/channel of current playing media."""
        return self.coordinator.data.state.media.artist

    @property
    def media_album_name(self) -> str | None:
        """Return album name of current playing media."""
        return self.coordinator.data.state.media.album

    @property
    def media_content_type(self) -> MediaType | str | None:
        """Return mapped media content type."""
        ctype = self.coordinator.data.state.media.content_type
        return _CONTENT_TYPE_MAP.get(ctype)

    @property
    def media_duration(self) -> int | None:
        """Return media duration in seconds."""
        duration_ms = self.coordinator.data.state.media.duration_ms
        if duration_ms is None:
            return None
        return int(round(duration_ms / 1000))

    @property
    def media_position(self) -> int | None:
        """Return media playback position in seconds."""
        position_ms = self.coordinator.data.state.media.position_ms
        if position_ms is None:
            return None
        return int(round(position_ms / 1000))

    @property
    def media_position_updated_at(self) -> datetime | None:
        """Return UTC timestamp of the last reported media position."""
        position_ts = self.coordinator.data.state.media.position_ts
        if position_ts is None:
            return None
        return datetime.fromtimestamp(position_ts / 1000.0, tz=UTC)

    @property
    def app_id(self) -> str | None:
        """Return active media app package id or foreground app."""
        st = self.coordinator.data.state
        return st.media.app_id or st.foreground_app

    @property
    def app_name(self) -> str | None:
        """Return active media app display name."""
        return self.coordinator.data.state.media.app_name

    def _active_ready_artwork(self) -> ReadyArtwork | None:
        if not self.coordinator.data.connected:
            return None
        resolved, _ = self._resolve_state_and_source()
        if resolved not in (
            MediaPlayerState.PLAYING,
            MediaPlayerState.PAUSED,
            MediaPlayerState.BUFFERING,
        ):
            return None
        artwork = self.coordinator.ready_artwork
        if artwork is None:
            return None
        if not is_valid_image_bytes(
            artwork.data,
            artwork.content_type,
            expected_hash=artwork.content_hash,
        ):
            _LOGGER.debug(
                "Refusing to expose invalid ready artwork (hash=%s, bytes=%d, content_type=%s)",
                artwork.content_hash,
                len(artwork.data),
                artwork.content_type,
            )
            return None
        return artwork

    @property
    def media_image_url(self) -> str | None:
        """Return validated external artwork URL for the currently playing media."""
        artwork = self._active_ready_artwork()
        return artwork.source_url if artwork is not None else None

    @property
    def media_image_hash(self) -> str | None:
        """Return content SHA-256 hash only once artwork bytes are complete and validated."""
        artwork = self._active_ready_artwork()
        return artwork.content_hash if artwork is not None else None

    async def async_get_media_image(self) -> tuple[bytes | None, str | None]:
        """Serve only complete, validated, in-memory artwork bytes for the current hash."""
        artwork = self._active_ready_artwork()
        if artwork is None:
            return None, None
        return artwork.data, artwork.content_type

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return diagnostic state attributes including state_source."""
        st = self.coordinator.data.state
        _, source = self._resolve_state_and_source()
        return {
            "state_source": source,
            "screen_on": st.screen_on,
            "audio_active": st.audio_active,
            "audio_usage": st.audio_usage,
            "foreground_app": st.foreground_app,
            "content_type": st.media.content_type,
            "subtitle": st.media.subtitle,
            "playback_speed": st.media.playback_speed,
        }

    async def async_media_play(self) -> None:
        """Send play transport command."""
        await self.coordinator.async_send_command(CMD_PLAY)

    async def async_media_pause(self) -> None:
        """Send pause transport command."""
        await self.coordinator.async_send_command(CMD_PAUSE)

    async def async_media_play_pause(self) -> None:
        """Send play_pause transport command."""
        await self.coordinator.async_send_command(CMD_PLAY_PAUSE)

    async def async_media_stop(self) -> None:
        """Send stop transport command."""
        await self.coordinator.async_send_command(CMD_STOP)

    async def async_media_next_track(self) -> None:
        """Send next transport command."""
        await self.coordinator.async_send_command(CMD_NEXT)

    async def async_media_previous_track(self) -> None:
        """Send previous transport command."""
        await self.coordinator.async_send_command(CMD_PREVIOUS)
