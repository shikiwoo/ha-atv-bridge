"""Pure-Python data models and parsers for the Android TV HA Bridge wire protocol v1."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .const import (
    HEALTH_AUTH_FAILED,
    HEALTH_DEGRADED_LISTENER_DISABLED,
    HEALTH_DEGRADED_LISTENER_UNBOUND,
    HEALTH_DISCONNECTED,
    HEALTH_HEALTHY,
    HEALTH_RECOVERING,
)


@dataclass(slots=True)
class DeviceInfoPayload:
    """Response payload from GET /api/v1/info."""

    device_id: str
    model: str
    app_version: str
    proto_min: int
    proto_max: int
    paired: bool
    cert_fp: str


@dataclass(slots=True)
class PairResponse:
    """Response payload from POST /api/v1/pair."""

    token: str
    device_id: str
    model: str
    app_version: str
    proto_version: int
    cert_fp: str


@dataclass(slots=True)
class MediaSnapshot:
    """Active media session state inside StateSnapshot."""

    state: str = "idle"
    app_id: str | None = None
    app_name: str | None = None
    title: str | None = None
    subtitle: str | None = None
    artist: str | None = None
    album: str | None = None
    content_type: str = "unknown"
    duration_ms: int | None = None
    position_ms: int | None = None
    position_ts: int | None = None
    playback_speed: float = 0.0
    supported_actions: list[str] = field(default_factory=list)
    artwork_url: str | None = None
    artwork_hash: str | None = None
    artwork_size: int | None = None
    artwork_mime: str | None = None


@dataclass(frozen=True, slots=True)
class ReadyArtwork:
    """Validated, complete artwork bytes ready to be served by HA's proxy."""

    data: bytes
    content_type: str
    content_hash: str
    source_key: str
    source_url: str | None = None


@dataclass(slots=True)
class StateSnapshot:
    """Payload of state_update message."""

    screen_on: bool = True
    audio_active: bool = False
    audio_usage: str | None = None
    foreground_app: str | None = None
    media: MediaSnapshot = field(default_factory=MediaSnapshot)


@dataclass(slots=True)
class SubsystemStatus:
    """Subsystem health breakdown inside HealthSnapshot."""

    notification_listener: str = "disabled"
    usage_stats: str = "denied"
    audio_monitor: str = "error"


@dataclass(slots=True)
class HealthSnapshot:
    """Payload of health_update message."""

    overall: str = "degraded"
    uptime_s: int = 0
    subsystems: SubsystemStatus = field(default_factory=SubsystemStatus)
    active_sessions: int = 0
    last_listener_bind_ts: int | None = None
    last_error: str | None = None


@dataclass(slots=True)
class HelloPayload:
    """Payload of hello message sent immediately after WS upgrade."""

    proto_version: int
    proto_min: int
    proto_max: int
    app_version: str
    device_id: str
    model: str
    android_sdk: int
    capabilities: list[str]
    state: StateSnapshot
    health: HealthSnapshot


@dataclass(slots=True)
class BridgeState:
    """Aggregated runtime state tracked by the Home Assistant coordinator."""

    connected: bool = False
    device_id: str | None = None
    model: str | None = None
    app_version: str | None = None
    android_sdk: int | None = None
    capabilities: list[str] = field(default_factory=list)
    state: StateSnapshot = field(default_factory=StateSnapshot)
    health: HealthSnapshot | None = None
    last_update_ts: int | None = None
    last_error: str | None = None

    def derived_health(
        self,
        recovering: bool = False,
        auth_failed: bool = False,
    ) -> str:
        """Return one of the HEALTH_* enum constants."""
        if auth_failed:
            return HEALTH_AUTH_FAILED
        if recovering:
            return HEALTH_RECOVERING
        if not self.connected:
            return HEALTH_DISCONNECTED
        if self.health is not None:
            nls = self.health.subsystems.notification_listener
            if nls == "disabled":
                return HEALTH_DEGRADED_LISTENER_DISABLED
            if nls == "enabled_unbound":
                return HEALTH_DEGRADED_LISTENER_UNBOUND
        return HEALTH_HEALTHY


def _opt_str(value: Any) -> str | None:
    if value is None:
        return None
    return str(value)


def _opt_int(value: Any) -> int | None:
    if value is None:
        return None
    return int(value)


def parse_info(data: dict[str, Any]) -> DeviceInfoPayload:
    """Parse /api/v1/info JSON dictionary, ignoring unknown fields."""
    return DeviceInfoPayload(
        device_id=str(data["device_id"]),
        model=str(data.get("model", "")),
        app_version=str(data.get("app_version", "")),
        proto_min=int(data["proto_min"]),
        proto_max=int(data["proto_max"]),
        paired=bool(data.get("paired", False)),
        cert_fp=str(data.get("cert_fp", "")).replace(":", "").replace(" ", "").lower(),
    )


def parse_pair_response(data: dict[str, Any]) -> PairResponse:
    """Parse /api/v1/pair 200 OK JSON dictionary, ignoring unknown fields."""
    return PairResponse(
        token=str(data["token"]),
        device_id=str(data["device_id"]),
        model=str(data.get("model", "")),
        app_version=str(data.get("app_version", "")),
        proto_version=int(data.get("proto_version", 1)),
        cert_fp=str(data.get("cert_fp", "")).replace(":", "").replace(" ", "").lower(),
    )


def parse_media_snapshot(data: dict[str, Any] | None) -> MediaSnapshot:
    """Parse the nested media object inside a state_update payload."""
    if not data:
        return MediaSnapshot()
    raw_actions = data.get("supported_actions") or []
    return MediaSnapshot(
        state=str(data.get("state", "idle")),
        app_id=_opt_str(data.get("app_id")),
        app_name=_opt_str(data.get("app_name")),
        title=_opt_str(data.get("title")),
        subtitle=_opt_str(data.get("subtitle")),
        artist=_opt_str(data.get("artist")),
        album=_opt_str(data.get("album")),
        content_type=str(data.get("content_type", "unknown")),
        duration_ms=_opt_int(data.get("duration_ms")),
        position_ms=_opt_int(data.get("position_ms")),
        position_ts=_opt_int(data.get("position_ts")),
        playback_speed=float(data.get("playback_speed", 0.0)),
        supported_actions=[str(a) for a in raw_actions],
        artwork_url=_opt_str(data.get("artwork_url")),
        artwork_hash=_opt_str(data.get("artwork_hash")),
        artwork_size=_opt_int(data.get("artwork_size")),
        artwork_mime=_opt_str(data.get("artwork_mime")),
    )


def parse_state_payload(data: dict[str, Any]) -> StateSnapshot:
    """Parse a state_update payload dictionary, ignoring unknown fields."""
    return StateSnapshot(
        screen_on=bool(data.get("screen_on", True)),
        audio_active=bool(data.get("audio_active", False)),
        audio_usage=_opt_str(data.get("audio_usage")),
        foreground_app=_opt_str(data.get("foreground_app")),
        media=parse_media_snapshot(data.get("media")),
    )


def parse_health_payload(data: dict[str, Any]) -> HealthSnapshot:
    """Parse a health_update payload dictionary, ignoring unknown fields."""
    subs = data.get("subsystems") or {}
    subsystems = SubsystemStatus(
        notification_listener=str(subs.get("notification_listener", "disabled")),
        usage_stats=str(subs.get("usage_stats", "denied")),
        audio_monitor=str(subs.get("audio_monitor", "error")),
    )
    return HealthSnapshot(
        overall=str(data.get("overall", "degraded")),
        uptime_s=int(data.get("uptime_s", 0)),
        subsystems=subsystems,
        active_sessions=int(data.get("active_sessions", 0)),
        last_listener_bind_ts=_opt_int(data.get("last_listener_bind_ts")),
        last_error=_opt_str(data.get("last_error")),
    )


def parse_hello_payload(data: dict[str, Any]) -> HelloPayload:
    """Parse a hello payload dictionary, ignoring unknown fields."""
    raw_caps = data.get("capabilities") or []
    return HelloPayload(
        proto_version=int(data["proto_version"]),
        proto_min=int(data["proto_min"]),
        proto_max=int(data["proto_max"]),
        app_version=str(data.get("app_version", "")),
        device_id=str(data["device_id"]),
        model=str(data.get("model", "")),
        android_sdk=int(data.get("android_sdk", 0)),
        capabilities=[str(c) for c in raw_caps],
        state=parse_state_payload(data.get("state") or {}),
        health=parse_health_payload(data.get("health") or {}),
    )
