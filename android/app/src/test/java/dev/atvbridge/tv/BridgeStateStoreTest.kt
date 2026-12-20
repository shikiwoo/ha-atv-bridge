package dev.atvbridge.tv

import dev.atvbridge.tv.model.AudioMonitorHealth
import dev.atvbridge.tv.model.AudioUsage
import dev.atvbridge.tv.model.ListenerHealth
import dev.atvbridge.tv.model.MediaSnapshot
import dev.atvbridge.tv.model.MediaState
import dev.atvbridge.tv.model.OverallHealth
import dev.atvbridge.tv.model.UsageStatsHealth
import dev.atvbridge.tv.state.BridgeStateStore
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.take
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

@OptIn(ExperimentalCoroutinesApi::class)
class BridgeStateStoreTest {

    @Test
    fun `initial health is degraded and media is idle`() {
        val store = BridgeStateStore(clockMs = { 1_000L })

        val state = store.currentState()
        assertEquals(true, state.screenOn)
        assertEquals(false, state.audioActive)
        assertNull(state.audioUsage)
        assertNull(state.foregroundApp)
        assertEquals(MediaState.IDLE, state.media.state)
        assertEquals(0.0, state.media.playbackSpeed, 0.0)
        assertEquals(emptyList<String>(), state.media.supportedActions)

        val health = store.currentHealth()
        assertEquals(OverallHealth.DEGRADED, health.overall)
        assertEquals(ListenerHealth.DISABLED, health.subsystems.notificationListener)
        assertEquals(UsageStatsHealth.DENIED, health.subsystems.usageStats)
        assertEquals(AudioMonitorHealth.ERROR, health.subsystems.audioMonitor)
        assertEquals(0, health.activeSessions)
    }

    @Test
    fun `overall health is healthy iff listener is bound and audio monitor is active`() {
        val store = BridgeStateStore(clockMs = { 10_000L })

        // Only listener bound -> still degraded
        store.updateNotificationListenerHealth(
            status = ListenerHealth.BOUND,
            bindTimestampMs = 10_000L,
        )
        assertEquals(OverallHealth.DEGRADED, store.currentHealth().overall)

        // Both listener bound AND audio active -> healthy (even if usage_stats is denied!)
        store.updateAudioMonitorHealth(AudioMonitorHealth.ACTIVE)
        assertEquals(OverallHealth.HEALTHY, store.currentHealth().overall)
        assertEquals(UsageStatsHealth.DENIED, store.currentHealth().subsystems.usageStats)

        // Listener unbound -> back to degraded with error recorded
        store.updateNotificationListenerHealth(
            status = ListenerHealth.ENABLED_UNBOUND,
            error = "unbound by system",
        )
        val degraded = store.currentHealth()
        assertEquals(OverallHealth.DEGRADED, degraded.overall)
        assertEquals("unbound by system", degraded.lastError)
    }

    @Test
    fun `audio_usage is forced null when audio becomes inactive`() {
        val store = BridgeStateStore()
        store.updateAudio(audioActive = true, audioUsage = AudioUsage.MEDIA)
        assertEquals(true, store.currentState().audioActive)
        assertEquals(AudioUsage.MEDIA, store.currentState().audioUsage)

        store.updateAudio(audioActive = false, audioUsage = AudioUsage.MEDIA)
        assertEquals(false, store.currentState().audioActive)
        assertNull(store.currentState().audioUsage)
    }

    @Test
    fun `healthFlow deduplicates identical health transitions even as uptime advances`() = runTest {
        var nowMs = 1_000L
        val store = BridgeStateStore(clockMs = { nowMs })
        val emissions = mutableListOf<String>()

        val job = launch {
            store.healthFlow.take(2).toList().forEach {
                emissions.add("${it.overall}:${it.subsystems.notificationListener}:${it.subsystems.audioMonitor}")
            }
        }
        advanceUntilIdle()

        // Duplicate identical update after uptime ticks -> must NOT emit again
        nowMs = 61_000L
        store.updateNotificationListenerHealth(ListenerHealth.DISABLED)
        advanceUntilIdle()

        // Real transition -> emits second item
        store.updateNotificationListenerHealth(ListenerHealth.BOUND, bindTimestampMs = nowMs)
        store.updateAudioMonitorHealth(AudioMonitorHealth.ACTIVE)
        advanceUntilIdle()

        job.join()
        assertEquals(2, emissions.size)
        assertEquals("degraded:disabled:error", emissions[0])
    }

    @Test
    fun `updateMedia updates snapshot and active session count atomically`() {
        val store = BridgeStateStore()
        val media = MediaSnapshot(
            state = MediaState.PLAYING,
            appId = "com.google.android.youtube.tv",
            appName = "YouTube",
            title = "Demo",
            playbackSpeed = 1.0,
            supportedActions = listOf("play", "pause"),
        )
        store.updateMedia(media, activeSessionCount = 2)

        assertEquals(media, store.currentState().media)
        assertEquals(2, store.currentHealth().activeSessions)

        store.clearMedia(activeSessionCount = 0)
        assertEquals(MediaState.IDLE, store.currentState().media.state)
        assertEquals(0, store.currentHealth().activeSessions)
    }

    @Test
    fun `updateMediaArtworkHash updates active media and ignores idle or stopped`() {
        val store = BridgeStateStore()

        // Ignored when idle
        store.updateMediaArtworkHash("0123456789abcdef")
        assertNull(store.currentState().media.artworkHash)

        // Ignored when stopped
        store.updateMedia(
            MediaSnapshot(state = MediaState.STOPPED, title = "Stopped Video"),
            activeSessionCount = 1,
        )
        store.updateMediaArtworkHash("0123456789abcdef")
        assertNull(store.currentState().media.artworkHash)

        // Applied when playing
        store.updateMedia(
            MediaSnapshot(state = MediaState.PLAYING, title = "Live Video"),
            activeSessionCount = 1,
        )
        store.updateMediaArtworkHash("0123456789abcdef")
        assertEquals("0123456789abcdef", store.currentState().media.artworkHash)

        // Can clear back to null while active
        store.updateMediaArtworkHash(null)
        assertNull(store.currentState().media.artworkHash)
        assertNull(store.currentState().media.artworkSize)
        assertNull(store.currentState().media.artworkMime)
    }

    @Test
    fun `updateMediaArtwork updates hash size and mime atomically and clears all on null`() {
        val store = BridgeStateStore()
        store.updateMedia(
            MediaSnapshot(state = MediaState.PLAYING, title = "Atomic Video"),
            activeSessionCount = 1,
        )

        store.updateMediaArtwork(
            artworkHash = "0123456789abcdef",
            artworkSize = 60218,
            artworkMime = "image/jpeg",
        )
        val populated = store.currentState().media
        assertEquals("0123456789abcdef", populated.artworkHash)
        assertEquals(60218, populated.artworkSize)
        assertEquals("image/jpeg", populated.artworkMime)

        store.updateMediaArtwork(artworkHash = null, artworkSize = 123, artworkMime = "image/png")
        val cleared = store.currentState().media
        assertNull(cleared.artworkHash)
        assertNull(cleared.artworkSize)
        assertNull(cleared.artworkMime)
    }
}
