"""Unit tests for Home Assistant entities in ha_atv_bridge."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("homeassistant")

from custom_components.ha_atv_bridge.binary_sensor import (  # noqa: E402
    NotificationListenerBinarySensor,
)
from custom_components.ha_atv_bridge.const import (  # noqa: E402
    CONF_DEVICE_ID,
    CONF_MODEL,
    HEALTH_DEGRADED_LISTENER_UNBOUND,
    HEALTH_DISCONNECTED,
    HEALTH_HEALTHY,
)
from custom_components.ha_atv_bridge.media_player import BridgeMediaPlayer  # noqa: E402
from custom_components.ha_atv_bridge.models import (  # noqa: E402
    BridgeState,
    HealthSnapshot,
    MediaSnapshot,
    StateSnapshot,
    SubsystemStatus,
)
from custom_components.ha_atv_bridge.sensor import BridgeHealthSensor  # noqa: E402
from homeassistant.components.media_player import (  # noqa: E402
    MediaPlayerEntityFeature,
    MediaPlayerState,
)


class FakeRecovery:
    def diagnostic_dict(self) -> dict[str, Any]:
        return {"state": "idle", "consecutive_failures": 0}


class FakeCoordinator:
    """Minimal coordinator double exposing the attributes used by entities."""

    def __init__(
        self,
        data: BridgeState,
        *,
        use_audio_fallback: bool = True,
        treat_buffering_as_playing: bool = True,
        standby_state: str = "off",
    ) -> None:
        self.data = data
        self.entry = SimpleNamespace(
            entry_id="entry-1",
            data={CONF_DEVICE_ID: "dev-123", CONF_MODEL: "TCL 55C6K"},
        )
        self.use_audio_fallback = use_audio_fallback
        self.treat_buffering_as_playing = treat_buffering_as_playing
        self.standby_state = standby_state
        self.recovery = FakeRecovery()
        self.sent_commands: list[str] = []
        self.last_update_success = True
        self.artwork_response: tuple[bytes | None, str | None] = (None, None)
        self.artwork_fetch_calls = 0

    @property
    def derived_health(self) -> str:
        return self.data.derived_health()

    async def async_send_command(self, action: str) -> None:
        self.sent_commands.append(action)

    async def async_fetch_artwork(self) -> tuple[bytes | None, str | None]:
        self.artwork_fetch_calls += 1
        return self.artwork_response


def _healthy_health() -> HealthSnapshot:
    return HealthSnapshot(
        overall="healthy",
        uptime_s=120,
        subsystems=SubsystemStatus(
            notification_listener="bound",
            usage_stats="granted",
            audio_monitor="active",
        ),
        active_sessions=1,
        last_listener_bind_ts=1766216225000,
    )


def _unbound_health() -> HealthSnapshot:
    return HealthSnapshot(
        overall="degraded",
        uptime_s=120,
        subsystems=SubsystemStatus(
            notification_listener="enabled_unbound",
            usage_stats="granted",
            audio_monitor="active",
        ),
        active_sessions=0,
        last_listener_bind_ts=1766216225000,
    )


def test_media_player_unavailable_strictly_when_disconnected() -> None:
    connected_state = BridgeState(
        connected=True,
        device_id="dev-123",
        model="TCL 55C6K",
        state=StateSnapshot(screen_on=True, media=MediaSnapshot(state="playing")),
        health=_healthy_health(),
    )
    mp = BridgeMediaPlayer(FakeCoordinator(connected_state))
    assert mp.available is True
    assert mp.state == MediaPlayerState.PLAYING

    disconnected_state = BridgeState(
        connected=False,
        device_id="dev-123",
        model="TCL 55C6K",
        state=StateSnapshot(screen_on=True, media=MediaSnapshot(state="playing")),
        health=_healthy_health(),
    )
    mp_off = BridgeMediaPlayer(FakeCoordinator(disconnected_state))
    assert mp_off.available is False
    assert mp_off.state is None


def test_media_player_buffering_mapping() -> None:
    data = BridgeState(
        connected=True,
        device_id="dev-123",
        state=StateSnapshot(screen_on=True, media=MediaSnapshot(state="buffering")),
        health=_healthy_health(),
    )
    mp_as_playing = BridgeMediaPlayer(
        FakeCoordinator(data, treat_buffering_as_playing=True)
    )
    assert mp_as_playing.state == MediaPlayerState.PLAYING

    mp_as_buffering = BridgeMediaPlayer(
        FakeCoordinator(data, treat_buffering_as_playing=False)
    )
    assert mp_as_buffering.state == MediaPlayerState.BUFFERING


def test_media_player_screen_off_standby_vs_off() -> None:
    data = BridgeState(
        connected=True,
        device_id="dev-123",
        state=StateSnapshot(screen_on=False, media=MediaSnapshot(state="stopped")),
        health=_healthy_health(),
    )
    mp_off = BridgeMediaPlayer(FakeCoordinator(data, standby_state="off"))
    assert mp_off.state == MediaPlayerState.OFF
    assert mp_off.extra_state_attributes["state_source"] == "power"

    mp_idle = BridgeMediaPlayer(FakeCoordinator(data, standby_state="idle"))
    assert mp_idle.state == MediaPlayerState.IDLE

    # Legacy option value "standby" falls back cleanly to OFF (STANDBY removed in HA 2026.8).
    mp_legacy_standby = BridgeMediaPlayer(FakeCoordinator(data, standby_state="standby"))
    assert mp_legacy_standby.state == MediaPlayerState.OFF


def test_media_player_audio_fallback_when_listener_unbound() -> None:
    data = BridgeState(
        connected=True,
        device_id="dev-123",
        state=StateSnapshot(
            screen_on=True,
            audio_active=True,
            audio_usage="media",
            foreground_app="com.netflix.ninja",
            media=MediaSnapshot(state="idle"),
        ),
        health=_unbound_health(),
    )
    mp_fallback = BridgeMediaPlayer(FakeCoordinator(data, use_audio_fallback=True))
    assert mp_fallback.state == MediaPlayerState.PLAYING
    assert mp_fallback.extra_state_attributes["state_source"] == "audio_fallback"
    assert mp_fallback.app_id == "com.netflix.ninja"

    mp_no_fallback = BridgeMediaPlayer(FakeCoordinator(data, use_audio_fallback=False))
    assert mp_no_fallback.state == MediaPlayerState.IDLE
    assert mp_no_fallback.extra_state_attributes["state_source"] == "media_session"


async def test_media_player_supported_features_and_commands() -> None:
    data = BridgeState(
        connected=True,
        device_id="dev-123",
        state=StateSnapshot(
            screen_on=True,
            media=MediaSnapshot(
                state="playing",
                supported_actions=["play", "pause", "next"],
            ),
        ),
        health=_healthy_health(),
    )
    coord = FakeCoordinator(data)
    mp = BridgeMediaPlayer(coord)
    features = mp.supported_features
    assert features & MediaPlayerEntityFeature.PLAY
    assert features & MediaPlayerEntityFeature.PAUSE
    assert features & MediaPlayerEntityFeature.NEXT_TRACK
    assert not (features & MediaPlayerEntityFeature.PREVIOUS_TRACK)

    await mp.async_media_pause()
    await mp.async_media_next_track()
    assert coord.sent_commands == ["pause", "next"]


def test_health_sensor_stays_available_when_disconnected() -> None:
    disconnected = BridgeState(connected=False, device_id="dev-123", health=None)
    sensor = BridgeHealthSensor(FakeCoordinator(disconnected))
    assert sensor.available is True
    assert sensor.native_value == HEALTH_DISCONNECTED
    assert sensor.extra_state_attributes["connected"] is False

    unbound = BridgeState(
        connected=True, device_id="dev-123", health=_unbound_health()
    )
    sensor_unbound = BridgeHealthSensor(FakeCoordinator(unbound))
    assert sensor_unbound.available is True
    assert sensor_unbound.native_value == HEALTH_DEGRADED_LISTENER_UNBOUND

    healthy = BridgeState(
        connected=True, device_id="dev-123", health=_healthy_health()
    )
    sensor_healthy = BridgeHealthSensor(FakeCoordinator(healthy))
    assert sensor_healthy.available is True
    assert sensor_healthy.native_value == HEALTH_HEALTHY


def test_notification_listener_binary_sensor() -> None:
    bound = BridgeState(connected=True, device_id="dev-123", health=_healthy_health())
    bs_bound = NotificationListenerBinarySensor(FakeCoordinator(bound))
    assert bs_bound.available is True
    assert bs_bound.is_on is True
    assert bs_bound.extra_state_attributes["status"] == "bound"

    unbound = BridgeState(
        connected=True, device_id="dev-123", health=_unbound_health()
    )
    bs_unbound = NotificationListenerBinarySensor(FakeCoordinator(unbound))
    assert bs_unbound.available is True
    assert bs_unbound.is_on is False
    assert bs_unbound.extra_state_attributes["status"] == "enabled_unbound"

    disconnected = BridgeState(
        connected=False, device_id="dev-123", health=_healthy_health()
    )
    bs_off = NotificationListenerBinarySensor(FakeCoordinator(disconnected))
    assert bs_off.available is False


async def test_media_player_artwork_properties_fallback_and_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from homeassistant.components.media_player import MediaPlayerEntity

    url_calls: list[str] = []

    async def fake_super_get_media_image(
        self: BridgeMediaPlayer,
    ) -> tuple[bytes | None, str | None]:
        url_calls.append(self.media_image_url or "")
        return (None, None)

    monkeypatch.setattr(MediaPlayerEntity, "async_get_media_image", fake_super_get_media_image)

    # Local artwork only
    local_jpeg = b"\xff\xd8\xff\xe0LOCALJPEG\xff\xd9"
    local_state = BridgeState(
        connected=True,
        device_id="dev-123",
        state=StateSnapshot(
            screen_on=True,
            media=MediaSnapshot(state="playing", artwork_hash="abcd1234abcd1234"),
        ),
        health=_healthy_health(),
    )
    coord = FakeCoordinator(local_state)
    coord.artwork_response = (local_jpeg, "image/jpeg")
    mp = BridgeMediaPlayer(coord)
    assert mp.media_image_remotely_accessible is False
    assert mp.media_image_url is None
    assert mp.media_image_hash == "abcd1234abcd1234"
    assert await mp.async_get_media_image() == (local_jpeg, "image/jpeg")
    # Cached hit avoids refetch
    assert await mp.async_get_media_image() == (local_jpeg, "image/jpeg")
    assert coord.artwork_fetch_calls == 1

    # Remote URL failing falls back to local TV artwork
    fallback_jpeg = b"\xff\xd8\xff\xe0FALLBACKJPEG\xff\xd9"
    both_state = BridgeState(
        connected=True,
        device_id="dev-123",
        state=StateSnapshot(
            screen_on=True,
            media=MediaSnapshot(
                state="playing",
                artwork_url="https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg",
                artwork_hash="1111222233334444",
            ),
        ),
        health=_healthy_health(),
    )
    coord.data = both_state
    coord.artwork_response = (fallback_jpeg, "image/jpeg")
    assert mp.media_image_url == "https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg"
    assert mp.media_image_hash is not None
    assert mp.media_image_hash != "abcd1234abcd1234"
    assert await mp.async_get_media_image() == (fallback_jpeg, "image/jpeg")
    assert url_calls == ["https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg"]
    assert coord.artwork_fetch_calls == 2

    # Cleared when idle, screen off, or disconnected
    for inactive in (
        BridgeState(
            connected=True,
            device_id="dev-123",
            state=StateSnapshot(
                screen_on=True,
                media=MediaSnapshot(
                    state="idle",
                    artwork_url="https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg",
                    artwork_hash="1111222233334444",
                ),
            ),
            health=_healthy_health(),
        ),
        BridgeState(
            connected=True,
            device_id="dev-123",
            state=StateSnapshot(
                screen_on=False,
                media=MediaSnapshot(state="playing", artwork_hash="1111222233334444"),
            ),
            health=_healthy_health(),
        ),
        BridgeState(
            connected=False,
            device_id="dev-123",
            state=StateSnapshot(
                screen_on=True,
                media=MediaSnapshot(state="playing", artwork_hash="1111222233334444"),
            ),
            health=_healthy_health(),
        ),
    ):
        coord.data = inactive
        assert mp.media_image_url is None
        assert mp.media_image_hash is None
        assert await mp.async_get_media_image() == (None, None)


async def test_media_player_rejects_truncated_artwork_and_falls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from homeassistant.components.media_player import MediaPlayerEntity

    valid_local = b"\xff\xd8\xff\xe0VALIDLOCAL\xff\xd9"
    truncated_remote = (b"\xff\xd8\xff\xe0" + b"\x11" * 100 + b"\xff\xd9")[:-6]

    async def fake_truncated_remote(
        self: BridgeMediaPlayer,
    ) -> tuple[bytes | None, str | None]:
        return (truncated_remote, "image/jpeg")

    monkeypatch.setattr(MediaPlayerEntity, "async_get_media_image", fake_truncated_remote)

    state = BridgeState(
        connected=True,
        device_id="dev-123",
        state=StateSnapshot(
            screen_on=True,
            media=MediaSnapshot(
                state="playing",
                artwork_url="https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg",
                artwork_hash="deadbeef01234567",
            ),
        ),
        health=_healthy_health(),
    )
    coord = FakeCoordinator(state)
    coord.artwork_response = (valid_local, "image/jpeg")
    mp = BridgeMediaPlayer(coord)
    assert await mp.async_get_media_image() == (valid_local, "image/jpeg")
    assert coord.artwork_fetch_calls == 1

    # Local truncated artwork is rejected and not cached.
    local_only = BridgeState(
        connected=True,
        device_id="dev-123",
        state=StateSnapshot(
            screen_on=True,
            media=MediaSnapshot(state="playing", artwork_hash="bad0bad0bad0bad0"),
        ),
        health=_healthy_health(),
    )
    coord.data = local_only
    coord.artwork_response = (truncated_remote, "image/jpeg")
    assert await mp.async_get_media_image() == (None, None)
    assert await mp.async_get_media_image() == (None, None)
    assert coord.artwork_fetch_calls == 3
