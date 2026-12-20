"""Protocol vector validation and models.py unit tests."""

from __future__ import annotations

import copy
import re
from typing import Any

import pytest
from custom_components.ha_atv_bridge.const import (
    ADB_CMD_REBIND_LISTENER,
    ADB_CMD_START_FGS,
    ADB_CMD_START_TRAMPOLINE,
    ANDROID_PACKAGE,
    DEFAULT_PORT,
    DOMAIN,
    FGS_COMPONENT,
    HEALTH_AUTH_FAILED,
    HEALTH_DEGRADED_LISTENER_DISABLED,
    HEALTH_DEGRADED_LISTENER_UNBOUND,
    HEALTH_DISCONNECTED,
    HEALTH_HEALTHY,
    HEALTH_RECOVERING,
    NLS_COMPONENT,
    TRAMPOLINE_COMPONENT,
)
from custom_components.ha_atv_bridge.models import (
    BridgeState,
    HealthSnapshot,
    SubsystemStatus,
    parse_health_payload,
    parse_hello_payload,
    parse_info,
    parse_pair_response,
    parse_state_payload,
)

HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
PIN6_RE = re.compile(r"^[0-9]{6}$")

MEDIA_STATES = {"playing", "paused", "buffering", "stopped", "idle"}
CONTENT_TYPES = {"video", "music", "game", "unknown"}
AUDIO_USAGES = {"media", "game", "other", None}
HEALTH_OVERALL = {"healthy", "degraded"}
NLS_STATES = {"bound", "enabled_unbound", "disabled"}
USAGE_STATES = {"granted", "denied"}
AUDIO_MON_STATES = {"active", "error"}
COMMAND_ACTIONS = {
    "play",
    "pause",
    "play_pause",
    "stop",
    "next",
    "previous",
    "request_snapshot",
    "request_listener_rebind",
}
TRANSPORT_ACTIONS = {"play", "pause", "play_pause", "stop", "next", "previous"}

EXPECTED_VECTOR_KEYS = {
    "info",
    "pair_request",
    "pair_response",
    "hello",
    "state_update_playing",
    "state_update_playing_local_artwork",
    "state_update_degraded_audio_fallback",
    "state_update_standby",
    "health_update_healthy",
    "health_update_degraded_unbound",
    "ping",
    "pong",
    "command_play_pause",
    "ack",
}


def _assert_envelope(msg: dict[str, Any], expected_type: str) -> dict[str, Any]:
    assert msg["v"] == 1
    assert msg["type"] == expected_type
    assert isinstance(msg["seq"], int) and not isinstance(msg["seq"], bool) and msg["seq"] >= 1
    assert isinstance(msg["ts"], int) and not isinstance(msg["ts"], bool) and msg["ts"] > 0
    assert isinstance(msg["payload"], dict)
    return msg["payload"]


def _assert_state_schema(payload: dict[str, Any]) -> None:
    assert isinstance(payload["screen_on"], bool)
    assert isinstance(payload["audio_active"], bool)
    assert payload["audio_usage"] in AUDIO_USAGES
    assert payload["foreground_app"] is None or isinstance(payload["foreground_app"], str)

    media = payload["media"]
    assert isinstance(media, dict)
    assert media["state"] in MEDIA_STATES
    assert media["content_type"] in CONTENT_TYPES
    assert isinstance(media["playback_speed"], (int, float))
    assert isinstance(media["supported_actions"], list)
    assert set(media["supported_actions"]).issubset(TRANSPORT_ACTIONS)
    for opt_str in (
        "app_id",
        "app_name",
        "title",
        "subtitle",
        "artist",
        "album",
        "artwork_url",
        "artwork_hash",
    ):
        assert media[opt_str] is None or isinstance(media[opt_str], str)
    for opt_int in ("duration_ms", "position_ms", "position_ts", "artwork_size"):
        val = media[opt_int]
        assert val is None or (isinstance(val, int) and not isinstance(val, bool))
    assert media["artwork_mime"] is None or isinstance(media["artwork_mime"], str)


def _assert_health_schema(payload: dict[str, Any]) -> None:
    assert payload["overall"] in HEALTH_OVERALL
    assert isinstance(payload["uptime_s"], int) and payload["uptime_s"] >= 0
    assert isinstance(payload["active_sessions"], int) and payload["active_sessions"] >= 0
    assert payload["last_listener_bind_ts"] is None or isinstance(
        payload["last_listener_bind_ts"], int
    )
    assert payload["last_error"] is None or isinstance(payload["last_error"], str)

    subs = payload["subsystems"]
    assert subs["notification_listener"] in NLS_STATES
    assert subs["usage_stats"] in USAGE_STATES
    assert subs["audio_monitor"] in AUDIO_MON_STATES

    expected_overall = (
        "healthy"
        if subs["notification_listener"] == "bound" and subs["audio_monitor"] == "active"
        else "degraded"
    )
    assert payload["overall"] == expected_overall


def test_const_matches_spec() -> None:
    assert DOMAIN == "ha_atv_bridge"
    assert DEFAULT_PORT == 8765
    assert ANDROID_PACKAGE == "dev.atvbridge.tv"
    assert FGS_COMPONENT == "dev.atvbridge.tv/.service.BridgeServerService"
    assert TRAMPOLINE_COMPONENT == "dev.atvbridge.tv/.ui.StartBridgeActivity"
    assert NLS_COMPONENT == (
        "dev.atvbridge.tv/dev.atvbridge.tv.listener.MediaNotificationListener"
    )
    assert ADB_CMD_START_FGS == (
        "am start-foreground-service -n dev.atvbridge.tv/.service.BridgeServerService"
    )
    assert ADB_CMD_START_TRAMPOLINE == (
        "am start -n dev.atvbridge.tv/.ui.StartBridgeActivity"
    )
    assert ADB_CMD_REBIND_LISTENER == (
        "cmd notification disallow_listener "
        "dev.atvbridge.tv/dev.atvbridge.tv.listener.MediaNotificationListener "
        "&& sleep 1 && cmd notification allow_listener "
        "dev.atvbridge.tv/dev.atvbridge.tv.listener.MediaNotificationListener"
    )


def test_all_vector_keys_present_and_valid(v1_vectors: dict[str, Any]) -> None:
    assert EXPECTED_VECTOR_KEYS.issubset(v1_vectors.keys())

    info = v1_vectors["info"]
    assert isinstance(info["device_id"], str) and info["device_id"]
    assert isinstance(info["model"], str) and info["model"]
    assert isinstance(info["app_version"], str) and info["app_version"]
    assert info["proto_min"] <= 1 <= info["proto_max"]
    assert isinstance(info["paired"], bool)
    assert HEX64_RE.match(info["cert_fp"])

    pair_req = v1_vectors["pair_request"]
    assert PIN6_RE.match(pair_req["pin"])
    assert isinstance(pair_req["ha_instance_id"], str) and pair_req["ha_instance_id"]
    assert isinstance(pair_req["client_name"], str) and pair_req["client_name"]

    pair_resp = v1_vectors["pair_response"]
    assert isinstance(pair_resp["token"], str) and pair_resp["token"]
    assert pair_resp["proto_version"] == 1
    assert HEX64_RE.match(pair_resp["cert_fp"])

    hello = _assert_envelope(v1_vectors["hello"], "hello")
    assert hello["proto_version"] == 1
    assert hello["proto_min"] <= 1 <= hello["proto_max"]
    assert isinstance(hello["android_sdk"], int)
    assert isinstance(hello["capabilities"], list)
    _assert_state_schema(hello["state"])
    _assert_health_schema(hello["health"])

    for key in (
        "state_update_playing",
        "state_update_playing_local_artwork",
        "state_update_degraded_audio_fallback",
        "state_update_standby",
    ):
        _assert_state_schema(_assert_envelope(v1_vectors[key], "state_update"))

    for key in ("health_update_healthy", "health_update_degraded_unbound"):
        _assert_health_schema(_assert_envelope(v1_vectors[key], "health_update"))

    ping = _assert_envelope(v1_vectors["ping"], "ping")
    pong = _assert_envelope(v1_vectors["pong"], "pong")
    assert isinstance(ping["id"], str) and ping["id"] == pong["id"]

    cmd = _assert_envelope(v1_vectors["command_play_pause"], "command")
    assert isinstance(cmd["cmd_id"], str) and cmd["cmd_id"]
    assert cmd["action"] in COMMAND_ACTIONS

    ack = _assert_envelope(v1_vectors["ack"], "ack")
    assert ack["cmd_id"] == cmd["cmd_id"]
    assert isinstance(ack["ok"], bool)


def test_models_parse_vectors(v1_vectors: dict[str, Any]) -> None:
    info = parse_info(v1_vectors["info"])
    assert info.device_id == "c8f1a2b3-4d5e-6f70-8192-a3b4c5d6e7f8"
    assert info.proto_min == 1
    assert info.proto_max == 1
    assert info.paired is False
    assert HEX64_RE.match(info.cert_fp)

    pair = parse_pair_response(v1_vectors["pair_response"])
    assert pair.token == v1_vectors["pair_response"]["token"]
    assert pair.proto_version == 1
    assert pair.cert_fp == info.cert_fp

    hello = parse_hello_payload(v1_vectors["hello"]["payload"])
    assert hello.android_sdk == 34
    assert "media_session" in hello.capabilities
    assert hello.state.screen_on is True
    assert hello.state.media.state == "idle"
    assert hello.health.overall == "healthy"
    assert hello.health.subsystems.notification_listener == "bound"

    playing = parse_state_payload(v1_vectors["state_update_playing"]["payload"])
    assert playing.audio_active is True
    assert playing.audio_usage == "media"
    assert playing.media.state == "playing"
    assert playing.media.title == "Sample Video Title"
    assert playing.media.duration_ms == 600000
    assert playing.media.position_ms == 42000
    assert "pause" in playing.media.supported_actions
    assert playing.media.artwork_url == "https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg"
    assert playing.media.artwork_hash == "0123456789abcdef"
    assert playing.media.artwork_size == 60218
    assert playing.media.artwork_mime == "image/jpeg"

    local_art = parse_state_payload(
        v1_vectors["state_update_playing_local_artwork"]["payload"]
    )
    assert local_art.media.state == "playing"
    assert local_art.media.artwork_url is None
    assert local_art.media.artwork_hash == "a1b2c3d4e5f60718"
    assert local_art.media.artwork_size == 48120
    assert local_art.media.artwork_mime == "image/jpeg"

    fallback = parse_state_payload(
        v1_vectors["state_update_degraded_audio_fallback"]["payload"]
    )
    assert fallback.audio_active is True
    assert fallback.foreground_app == "com.netflix.ninja"
    assert fallback.media.state == "idle"

    standby = parse_state_payload(v1_vectors["state_update_standby"]["payload"])
    assert standby.screen_on is False
    assert standby.media.state == "stopped"

    healthy = parse_health_payload(v1_vectors["health_update_healthy"]["payload"])
    assert healthy.overall == "healthy"
    assert healthy.active_sessions == 1

    degraded = parse_health_payload(
        v1_vectors["health_update_degraded_unbound"]["payload"]
    )
    assert degraded.overall == "degraded"
    assert degraded.subsystems.notification_listener == "enabled_unbound"
    assert degraded.last_error == "NotificationListenerService unbound by system"


def test_models_ignore_unknown_extra_fields(v1_vectors: dict[str, Any]) -> None:
    info_data = copy.deepcopy(v1_vectors["info"])
    info_data["future_field"] = {"nested": True}
    assert parse_info(info_data).device_id == info_data["device_id"]

    pair_data = copy.deepcopy(v1_vectors["pair_response"])
    pair_data["extra_token_meta"] = 123
    assert parse_pair_response(pair_data).token == pair_data["token"]

    state_data = copy.deepcopy(v1_vectors["state_update_playing"]["payload"])
    state_data["hdr_mode"] = "dolby_vision"
    state_data["media"]["future_media_field"] = "ignored"
    parsed_state = parse_state_payload(state_data)
    assert parsed_state.media.title == "Sample Video Title"
    assert parsed_state.media.artwork_url == "https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg"
    assert parsed_state.media.artwork_hash == "0123456789abcdef"

    health_data = copy.deepcopy(v1_vectors["health_update_healthy"]["payload"])
    health_data["memory_mb"] = 42
    health_data["subsystems"]["bluetooth_monitor"] = "active"
    parsed_health = parse_health_payload(health_data)
    assert parsed_health.subsystems.notification_listener == "bound"

    hello_data = copy.deepcopy(v1_vectors["hello"]["payload"])
    hello_data["manufacturer"] = "TCL"
    hello_data["state"]["new_flag"] = True
    hello_data["health"]["new_metric"] = 99
    parsed_hello = parse_hello_payload(hello_data)
    assert parsed_hello.model == "TCL 55C6K"


def test_models_backward_compat_without_artwork_fields(v1_vectors: dict[str, Any]) -> None:
    state_data = copy.deepcopy(v1_vectors["state_update_playing"]["payload"])
    state_data["media"].pop("artwork_url", None)
    state_data["media"].pop("artwork_hash", None)
    state_data["media"].pop("artwork_size", None)
    state_data["media"].pop("artwork_mime", None)
    parsed = parse_state_payload(state_data)
    assert parsed.media.artwork_url is None
    assert parsed.media.artwork_hash is None
    assert parsed.media.artwork_size is None
    assert parsed.media.artwork_mime is None


@pytest.mark.parametrize(
    ("connected", "nls_status", "recovering", "auth_failed", "expected"),
    [
        (True, "bound", False, False, HEALTH_HEALTHY),
        (True, "enabled_unbound", False, False, HEALTH_DEGRADED_LISTENER_UNBOUND),
        (True, "disabled", False, False, HEALTH_DEGRADED_LISTENER_DISABLED),
        (False, "bound", False, False, HEALTH_DISCONNECTED),
        (False, None, True, False, HEALTH_RECOVERING),
        (True, "enabled_unbound", True, False, HEALTH_RECOVERING),
        (False, "bound", False, True, HEALTH_AUTH_FAILED),
        (True, "bound", True, True, HEALTH_AUTH_FAILED),
    ],
)
def test_bridge_state_derived_health(
    connected: bool,
    nls_status: str | None,
    recovering: bool,
    auth_failed: bool,
    expected: str,
) -> None:
    health = (
        HealthSnapshot(
            overall="healthy" if nls_status == "bound" else "degraded",
            subsystems=SubsystemStatus(
                notification_listener=nls_status,
                usage_stats="granted",
                audio_monitor="active",
            ),
        )
        if nls_status is not None
        else None
    )
    bs = BridgeState(connected=connected, health=health)
    assert bs.derived_health(recovering=recovering, auth_failed=auth_failed) == expected
