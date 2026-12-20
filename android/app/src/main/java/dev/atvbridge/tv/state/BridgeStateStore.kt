package dev.atvbridge.tv.state

import dev.atvbridge.tv.model.AudioMonitorHealth
import dev.atvbridge.tv.model.HealthUpdatePayload
import dev.atvbridge.tv.model.ListenerHealth
import dev.atvbridge.tv.model.MediaSnapshot
import dev.atvbridge.tv.model.MediaState
import dev.atvbridge.tv.model.OverallHealth
import dev.atvbridge.tv.model.StateUpdatePayload
import dev.atvbridge.tv.model.SubsystemsHealth
import dev.atvbridge.tv.model.UsageStatsHealth
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.update

/**
 * Single thread-safe state hub shared across the entire TV process.
 *
 * Design notes:
 * - Android components (NotificationListenerService, AudioPlaybackCallback, DisplayListener,
 *   UsageStatsFallback) act as *thin producers* that push updates into this store.
 * - The Ktor WebSocket server and MainActivity act as *consumers* observing `stateFlow` and
 *   `healthFlow`.
 * - Because `MutableStateFlow.update {}` uses an atomic compare-and-set loop, producers can
 *   safely call update methods from any binder, main, or IO thread without locks.
 */
class BridgeStateStore(
    private val clockMs: () -> Long = { System.currentTimeMillis() },
    private val uptimeSecondsProvider: (() -> Long)? = null,
) {
    private val startTimeMs: Long = clockMs()

    /** Snapshot of health fields excluding `uptime_s` so ticks alone don't emit duplicates. */
    private data class HealthRecord(
        val notificationListener: String = ListenerHealth.DISABLED,
        val usageStats: String = UsageStatsHealth.DENIED,
        val audioMonitor: String = AudioMonitorHealth.ERROR,
        val activeSessions: Int = 0,
        val lastListenerBindTs: Long? = null,
        val lastError: String? = null,
    ) {
        fun computeOverall(): String {
            return if (
                notificationListener == ListenerHealth.BOUND &&
                audioMonitor == AudioMonitorHealth.ACTIVE
            ) {
                OverallHealth.HEALTHY
            } else {
                OverallHealth.DEGRADED
            }
        }

        fun toPayload(uptimeSeconds: Long): HealthUpdatePayload = HealthUpdatePayload(
            overall = computeOverall(),
            uptimeS = uptimeSeconds,
            subsystems = SubsystemsHealth(
                notificationListener = notificationListener,
                usageStats = usageStats,
                audioMonitor = audioMonitor,
            ),
            activeSessions = activeSessions,
            lastListenerBindTs = lastListenerBindTs,
            lastError = lastError,
        )
    }

    private val _state = MutableStateFlow(StateUpdatePayload())
    private val _health = MutableStateFlow(HealthRecord())

    /**
     * Tracks whether the Ktor HTTPS/WSS server itself is listening (for MainActivity UI).
     * Intentionally separate from the wire protocol `health_update` payload.
     */
    private val _serverRunning = MutableStateFlow(false)
    val serverRunning: StateFlow<Boolean> = _serverRunning.asStateFlow()

    /**
     * Deduplicated stream of state snapshots. `StateFlow` inherently drops consecutive equal
     * `StateUpdatePayload` values, preventing noisy WebSocket traffic.
     */
    val stateFlow: StateFlow<StateUpdatePayload> = _state.asStateFlow()

    /**
     * Deduplicated stream of health transitions. `uptime_s` is attached at emission time
     * and ignored for deduplication, so only real subsystem/session/error changes emit.
     */
    val healthFlow: Flow<HealthUpdatePayload> = _health
        .map { it.toPayload(currentUptimeSeconds()) }

    fun currentState(): StateUpdatePayload = _state.value

    fun currentHealth(): HealthUpdatePayload = _health.value.toPayload(currentUptimeSeconds())

    fun currentUptimeSeconds(): Long {
        uptimeSecondsProvider?.invoke()?.let { return it.coerceAtLeast(0L) }
        return ((clockMs() - startTimeMs) / 1000L).coerceAtLeast(0L)
    }

    fun setServerRunning(running: Boolean) {
        _serverRunning.value = running
    }

    fun updateMedia(media: MediaSnapshot, activeSessionCount: Int) {
        _state.update { it.copy(media = media) }
        _health.update { it.copy(activeSessions = activeSessionCount.coerceAtLeast(0)) }
    }

    fun clearMedia(activeSessionCount: Int = 0) {
        updateMedia(MediaSnapshot.IDLE, activeSessionCount)
    }

    fun updateMediaArtwork(
        artworkHash: String?,
        artworkSize: Int?,
        artworkMime: String?,
    ) {
        _state.update { current ->
            if (artworkHash != null &&
                current.media.state in setOf(MediaState.IDLE, MediaState.STOPPED)
            ) {
                return@update current
            }
            if (artworkHash == null) {
                current.copy(
                    media = current.media.copy(
                        artworkHash = null,
                        artworkSize = null,
                        artworkMime = null,
                    ),
                )
            } else {
                current.copy(
                    media = current.media.copy(
                        artworkHash = artworkHash,
                        artworkSize = artworkSize,
                        artworkMime = artworkMime,
                    ),
                )
            }
        }
    }

    fun updateMediaArtworkHash(artworkHash: String?) {
        updateMediaArtwork(artworkHash = artworkHash, artworkSize = null, artworkMime = null)
    }

    fun updatePower(screenOn: Boolean) {
        _state.update { it.copy(screenOn = screenOn) }
    }

    fun updateAudio(audioActive: Boolean, audioUsage: String?) {
        val normalizedUsage = if (audioActive) audioUsage else null
        _state.update {
            it.copy(
                audioActive = audioActive,
                audioUsage = normalizedUsage,
            )
        }
    }

    fun updateForegroundApp(packageName: String?) {
        _state.update { it.copy(foregroundApp = packageName) }
    }

    fun updateNotificationListenerHealth(
        status: String,
        bindTimestampMs: Long? = null,
        error: String? = null,
        clearError: Boolean = false,
    ) {
        _health.update { current ->
            current.copy(
                notificationListener = status,
                lastListenerBindTs = bindTimestampMs ?: current.lastListenerBindTs,
                lastError = when {
                    clearError -> null
                    error != null -> error
                    else -> current.lastError
                },
            )
        }
    }

    fun updateUsageStatsHealth(status: String) {
        _health.update { it.copy(usageStats = status) }
    }

    fun updateAudioMonitorHealth(
        status: String,
        error: String? = null,
        clearError: Boolean = false,
    ) {
        _health.update { current ->
            current.copy(
                audioMonitor = status,
                lastError = when {
                    clearError -> null
                    error != null -> error
                    else -> current.lastError
                },
            )
        }
    }

    fun updateActiveSessionCount(count: Int) {
        _health.update { it.copy(activeSessions = count.coerceAtLeast(0)) }
    }

    fun recordError(message: String?) {
        _health.update { it.copy(lastError = message) }
    }
}
