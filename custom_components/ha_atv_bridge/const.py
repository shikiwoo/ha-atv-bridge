"""Constants for the Android TV HA Bridge integration."""

from __future__ import annotations

DOMAIN = "ha_atv_bridge"
DEFAULT_PORT = 8765
PROTO_VERSION = 1

MDNS_SERVICE_TYPE = "_ha-atv-bridge._tcp.local."

ANDROID_PACKAGE = "dev.atvbridge.tv"
FGS_COMPONENT = "dev.atvbridge.tv/.service.BridgeServerService"
TRAMPOLINE_COMPONENT = "dev.atvbridge.tv/.ui.StartBridgeActivity"
NLS_COMPONENT = "dev.atvbridge.tv/dev.atvbridge.tv.listener.MediaNotificationListener"
PAIR_ACTION = "dev.atvbridge.tv.ACTION_START_PAIRING"

ADB_CMD_START_FGS = f"am start-foreground-service -n {FGS_COMPONENT}"
ADB_CMD_START_TRAMPOLINE = f"am start -n {TRAMPOLINE_COMPONENT}"
ADB_CMD_REBIND_LISTENER = (
    f"cmd notification disallow_listener {NLS_COMPONENT} && sleep 1 && "
    f"cmd notification allow_listener {NLS_COMPONENT}"
)

# API endpoints
API_INFO_PATH = "/api/v1/info"
API_PAIR_PATH = "/api/v1/pair"
API_WS_PATH = "/api/v1/ws"
API_ARTWORK_PATH = "/api/v1/artwork"

# Config / option keys
CONF_HOST = "host"
CONF_PORT = "port"
CONF_DEVICE_ID = "device_id"
CONF_MODEL = "model"
CONF_APP_VERSION = "app_version"
CONF_CERT_FP = "cert_fp"
CONF_TOKEN = "token"
CONF_ADB_ENTITY_ID = "adb_entity_id"
CONF_AUTO_RECOVERY_ENABLED = "auto_recovery_enabled"
CONF_RECOVERY_GRACE_SECONDS = "recovery_grace_seconds"
CONF_USE_AUDIO_FALLBACK = "use_audio_fallback"
CONF_TREAT_BUFFERING_AS_PLAYING = "treat_buffering_as_playing"
CONF_STANDBY_STATE = "standby_state"

# Defaults
DEFAULT_AUTO_RECOVERY_ENABLED = True
DEFAULT_RECOVERY_GRACE_SECONDS = 30
DEFAULT_LISTENER_GRACE_SECONDS = 15
DEFAULT_USE_AUDIO_FALLBACK = True
DEFAULT_TREAT_BUFFERING_AS_PLAYING = True
DEFAULT_STANDBY_STATE = "off"

# Health enum values
HEALTH_HEALTHY = "healthy"
HEALTH_DEGRADED_LISTENER_UNBOUND = "degraded_listener_unbound"
HEALTH_DEGRADED_LISTENER_DISABLED = "degraded_listener_disabled"
HEALTH_DISCONNECTED = "disconnected"
HEALTH_RECOVERING = "recovering"
HEALTH_AUTH_FAILED = "auth_failed"

HEALTH_OPTIONS: tuple[str, ...] = (
    HEALTH_HEALTHY,
    HEALTH_DEGRADED_LISTENER_UNBOUND,
    HEALTH_DEGRADED_LISTENER_DISABLED,
    HEALTH_DISCONNECTED,
    HEALTH_RECOVERING,
    HEALTH_AUTH_FAILED,
)

# WebSocket close codes
WS_CLOSE_TOKEN_REVOKED = 4001

# WebSocket envelope message types
MSG_HELLO = "hello"
MSG_STATE_UPDATE = "state_update"
MSG_HEALTH_UPDATE = "health_update"
MSG_PING = "ping"
MSG_PONG = "pong"
MSG_COMMAND = "command"
MSG_ACK = "ack"
MSG_ERROR = "error"

# Supported transport & control commands
CMD_PLAY = "play"
CMD_PAUSE = "pause"
CMD_PLAY_PAUSE = "play_pause"
CMD_STOP = "stop"
CMD_NEXT = "next"
CMD_PREVIOUS = "previous"
CMD_REQUEST_SNAPSHOT = "request_snapshot"
CMD_REQUEST_LISTENER_REBIND = "request_listener_rebind"
