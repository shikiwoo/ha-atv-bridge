package dev.atvbridge.tv.model

import dev.atvbridge.tv.BridgeConstants
import kotlinx.serialization.ExperimentalSerializationApi
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.encodeToJsonElement
import kotlinx.serialization.json.jsonObject

/**
 * Shared kotlinx.serialization configuration matching `protocol/SPEC.md`:
 * - ignoreUnknownKeys = true  -> forward-compatible with future additive fields
 * - encodeDefaults = true     -> always emit fields like `"v": 1` and `"state": "idle"`
 * - explicitNulls = true      -> explicitly serialize `null` values (e.g. `"album": null`)
 */
@OptIn(ExperimentalSerializationApi::class)
val ProtocolJson: Json = Json {
    ignoreUnknownKeys = true
    encodeDefaults = true
    explicitNulls = true
}

/** Allowed values for `media.state` (`SPEC.md` §4.1). */
object MediaState {
    const val PLAYING = "playing"
    const val PAUSED = "paused"
    const val BUFFERING = "buffering"
    const val STOPPED = "stopped"
    const val IDLE = "idle"
}

/** Allowed values for `media.content_type` (`SPEC.md` §4.1). */
object ContentTypeValue {
    const val VIDEO = "video"
    const val MUSIC = "music"
    const val GAME = "game"
    const val UNKNOWN = "unknown"
}

/** Allowed non-null values for `audio_usage` (`SPEC.md` §4.1). */
object AudioUsage {
    const val MEDIA = "media"
    const val GAME = "game"
    const val OTHER = "other"
}

/** Allowed values for `health.overall` (`SPEC.md` §4.1). */
object OverallHealth {
    const val HEALTHY = "healthy"
    const val DEGRADED = "degraded"
}

/** Allowed values for `health.subsystems.notification_listener` (`SPEC.md` §4.1). */
object ListenerHealth {
    const val BOUND = "bound"
    const val ENABLED_UNBOUND = "enabled_unbound"
    const val DISABLED = "disabled"
}

/** Allowed values for `health.subsystems.usage_stats` (`SPEC.md` §4.1). */
object UsageStatsHealth {
    const val GRANTED = "granted"
    const val DENIED = "denied"
}

/** Allowed values for `health.subsystems.audio_monitor` (`SPEC.md` §4.1). */
object AudioMonitorHealth {
    const val ACTIVE = "active"
    const val ERROR = "error"
}

/** WebSocket envelope message types (`SPEC.md` §4.2 & §4.3). */
object MessageType {
    const val HELLO = "hello"
    const val STATE_UPDATE = "state_update"
    const val HEALTH_UPDATE = "health_update"
    const val PING = "ping"
    const val PONG = "pong"
    const val COMMAND = "command"
    const val ACK = "ack"
    const val ERROR = "error"
}

/** Allowed values for `command.action` (`SPEC.md` §4.1). */
object CommandAction {
    const val PLAY = "play"
    const val PAUSE = "pause"
    const val PLAY_PAUSE = "play_pause"
    const val STOP = "stop"
    const val NEXT = "next"
    const val PREVIOUS = "previous"
    const val REQUEST_SNAPSHOT = "request_snapshot"
    const val REQUEST_LISTENER_REBIND = "request_listener_rebind"
}

// --- HTTP DTOs ---

@Serializable
data class InfoResponse(
    @SerialName("device_id") val deviceId: String,
    val model: String,
    @SerialName("app_version") val appVersion: String,
    @SerialName("proto_min") val protoMin: Int = BridgeConstants.PROTO_MIN,
    @SerialName("proto_max") val protoMax: Int = BridgeConstants.PROTO_MAX,
    val paired: Boolean,
    @SerialName("cert_fp") val certFp: String,
)

@Serializable
data class PairRequest(
    val pin: String,
    @SerialName("ha_instance_id") val haInstanceId: String,
    @SerialName("client_name") val clientName: String,
)

@Serializable
data class PairResponse(
    val token: String,
    @SerialName("device_id") val deviceId: String,
    val model: String,
    @SerialName("app_version") val appVersion: String,
    @SerialName("proto_version") val protoVersion: Int = BridgeConstants.PROTO_VERSION,
    @SerialName("cert_fp") val certFp: String,
)

@Serializable
data class ErrorResponse(
    val error: String,
    val message: String,
)

// --- WebSocket Envelope & Payloads ---

@Serializable
data class Envelope(
    val v: Int = BridgeConstants.PROTO_VERSION,
    val type: String,
    val seq: Long,
    val ts: Long,
    val payload: JsonObject,
) {
    companion object {
        inline fun <reified T> create(
            type: String,
            seq: Long,
            ts: Long,
            payload: T,
        ): Envelope = Envelope(
            v = BridgeConstants.PROTO_VERSION,
            type = type,
            seq = seq,
            ts = ts,
            payload = ProtocolJson.encodeToJsonElement(payload).jsonObject,
        )

        inline fun <reified T> encode(
            type: String,
            seq: Long,
            ts: Long,
            payload: T,
        ): String = ProtocolJson.encodeToString(create(type, seq, ts, payload))
    }
}

@Serializable
data class MediaSnapshot(
    val state: String = MediaState.IDLE,
    @SerialName("app_id") val appId: String? = null,
    @SerialName("app_name") val appName: String? = null,
    val title: String? = null,
    val subtitle: String? = null,
    val artist: String? = null,
    val album: String? = null,
    @SerialName("content_type") val contentType: String = ContentTypeValue.UNKNOWN,
    @SerialName("duration_ms") val durationMs: Long? = null,
    @SerialName("position_ms") val positionMs: Long? = null,
    @SerialName("position_ts") val positionTs: Long? = null,
    @SerialName("playback_speed") val playbackSpeed: Double = 0.0,
    @SerialName("supported_actions") val supportedActions: List<String> = emptyList(),
    @SerialName("artwork_url") val artworkUrl: String? = null,
    @SerialName("artwork_hash") val artworkHash: String? = null,
    @SerialName("artwork_size") val artworkSize: Int? = null,
    @SerialName("artwork_mime") val artworkMime: String? = null,
) {
    companion object {
        val IDLE = MediaSnapshot()
    }
}

@Serializable
data class StateUpdatePayload(
    @SerialName("screen_on") val screenOn: Boolean = true,
    @SerialName("audio_active") val audioActive: Boolean = false,
    @SerialName("audio_usage") val audioUsage: String? = null,
    @SerialName("foreground_app") val foregroundApp: String? = null,
    val media: MediaSnapshot = MediaSnapshot.IDLE,
)

@Serializable
data class SubsystemsHealth(
    @SerialName("notification_listener") val notificationListener: String = ListenerHealth.DISABLED,
    @SerialName("usage_stats") val usageStats: String = UsageStatsHealth.DENIED,
    @SerialName("audio_monitor") val audioMonitor: String = AudioMonitorHealth.ERROR,
)

@Serializable
data class HealthUpdatePayload(
    val overall: String,
    @SerialName("uptime_s") val uptimeS: Long,
    val subsystems: SubsystemsHealth,
    @SerialName("active_sessions") val activeSessions: Int,
    @SerialName("last_listener_bind_ts") val lastListenerBindTs: Long?,
    @SerialName("last_error") val lastError: String?,
)

@Serializable
data class HelloPayload(
    @SerialName("proto_version") val protoVersion: Int = BridgeConstants.PROTO_VERSION,
    @SerialName("proto_min") val protoMin: Int = BridgeConstants.PROTO_MIN,
    @SerialName("proto_max") val protoMax: Int = BridgeConstants.PROTO_MAX,
    @SerialName("app_version") val appVersion: String,
    @SerialName("device_id") val deviceId: String,
    val model: String,
    @SerialName("android_sdk") val androidSdk: Int,
    val capabilities: List<String> = BridgeConstants.CAPABILITIES,
    val state: StateUpdatePayload,
    val health: HealthUpdatePayload,
)

@Serializable
data class PingPongPayload(
    val id: String,
)

@Serializable
data class CommandPayload(
    @SerialName("cmd_id") val cmdId: String,
    val action: String,
)

@Serializable
data class CommandResultPayload(
    @SerialName("cmd_id") val cmdId: String,
    val ok: Boolean,
    @SerialName("error_code") val errorCode: String? = null,
    val message: String? = null,
)
