"""Media player platform for Android TV HA Bridge."""

from __future__ import annotations

import hashlib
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
        self._cached_image_hash: str | None = None
        self._cached_image: tuple[bytes | None, str | None] = (None, None)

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

    def _has_active_artwork(self) -> bool:
        if not self.coordinator.data.connected:
            return False
        resolved, _ = self._resolve_state_and_source()
        if resolved not in (
            MediaPlayerState.PLAYING,
            MediaPlayerState.PAUSED,
            MediaPlayerState.BUFFERING,
        ):
            return False
        media = self.coordinator.data.state.media
        return bool(media.artwork_url or media.artwork_hash)

    @property
    def media_image_url(self) -> str | None:
        """Return external artwork URL for the currently playing media."""
        if not self._has_active_artwork():
            return None
        return self.coordinator.data.state.media.artwork_url

    @property
    def media_image_hash(self) -> str | None:
        """Return a stable cache-busting hash for the active media artwork."""
        if not self._has_active_artwork():
            return None
        media = self.coordinator.data.state.media
        if media.artwork_url and media.artwork_hash:
            return hashlib.sha256(
                f"{media.artwork_url}|{media.artwork_hash}".encode()
            ).hexdigest()[:16]
        if media.artwork_hash:
            return media.artwork_hash
        if media.artwork_url:
            return hashlib.sha256(media.artwork_url.encode()).hexdigest()[:16]
        return None

    async def async_get_media_image(self) -> tuple[bytes | None, str | None]:
        """Fetch artwork from remote URL, falling back to authenticated TV endpoint."""
        if not self._has_active_artwork():
            return None, None

        cache_key = self.media_image_hash
        if cache_key and cache_key == self._cached_image_hash:
            return self._cached_image

        media = self.coordinator.data.state.media
        image: bytes | None = None
        content_type: str | None = None
        if media.artwork_url:
            image, content_type = await super().async_get_media_image()
            if image is not None and not is_valid_image_bytes(image, content_type):
                _LOGGER.debug(
                    "Rejected invalid or truncated remote artwork from %s "
                    "(%d bytes, content_type=%s, tail=%s)",
                    media.artwork_url,
                    len(image),
                    content_type,
                    image[-4:].hex(),
                )
                image, content_type = None, None
        if image is None and media.artwork_hash:
            image, content_type = await self.coordinator.async_fetch_artwork()
            if image is not None and not is_valid_image_bytes(image, content_type):
                _LOGGER.debug(
                    "Rejected invalid or truncated local artwork "
                    "(hash=%s, %d bytes, content_type=%s, tail=%s)",
                    media.artwork_hash,
                    len(image),
                    content_type,
                    image[-4:].hex(),
                )
                image, content_type = None, None

        if image is not None and cache_key:
            self._cached_image_hash = cache_key
            self._cached_image = (image, content_type)

        return image, content_type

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
