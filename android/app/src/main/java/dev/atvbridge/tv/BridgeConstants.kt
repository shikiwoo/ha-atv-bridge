package dev.atvbridge.tv

/**
 * Shared protocol and Android component constants matching `protocol/SPEC.md` section 1.
 * Keeping them in one place prevents drift between the server, mDNS advertiser,
 * foreground service, and ADB recovery commands.
 */
object BridgeConstants {
    const val PACKAGE_NAME = "dev.atvbridge.tv"
    const val APP_VERSION = "0.1.0"

    const val PROTO_VERSION = 1
    const val PROTO_MIN = 1
    const val PROTO_MAX = 1

    const val DEFAULT_PORT = 8765
    const val MDNS_SERVICE_TYPE_ANDROID = "_ha-atv-bridge._tcp."
    const val MDNS_SERVICE_NAME_PREFIX = "ha-atv-bridge"

    const val PAIR_ACTION = "dev.atvbridge.tv.ACTION_START_PAIRING"
    const val LOG_TAG_PAIRING = "AtvBridgePairing"

    const val WS_CLOSE_CODE_TOKEN_REVOKED: Short = 4001
    const val WS_CLOSE_REASON_TOKEN_REVOKED = "token_revoked"

    val CAPABILITIES = listOf(
        "media_session",
        "audio_monitor",
        "power_monitor",
        "transport_controls",
        "media_artwork",
    )

    const val HEALTH_HEARTBEAT_INTERVAL_MS = 60_000L
    const val NLS_REBIND_CHECK_INTERVAL_MS = 10_000L
    const val NLS_UNBOUND_REBIND_THRESHOLD_MS = 10_000L
}
