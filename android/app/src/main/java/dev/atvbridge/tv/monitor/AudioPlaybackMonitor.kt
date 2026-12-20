package dev.atvbridge.tv.monitor

import android.content.Context
import android.media.AudioAttributes
import android.media.AudioManager
import android.media.AudioPlaybackConfiguration
import android.os.Handler
import android.os.Looper
import android.util.Log
import dev.atvbridge.tv.model.AudioMonitorHealth
import dev.atvbridge.tv.model.AudioUsage
import dev.atvbridge.tv.state.BridgeStateStore

/**
 * Monitors active audio playback across all apps via [AudioManager.AudioPlaybackCallback].
 *
 * Why do we need this alongside `MediaNotificationListener`?
 * Some Android TV apps (games, certain streaming players, web wrappers) output audio without
 * publishing a `MediaSession`. This callback gives Home Assistant a reliable fallback signal
 * (`audio_active` + `audio_usage`: `"media"`, `"game"`, `"other"`, or `null`).
 */
class AudioPlaybackMonitor(
    context: Context,
    private val stateStore: BridgeStateStore,
    private val onAudioActiveChanged: ((Boolean) -> Unit)? = null,
) {
    private val audioManager = context.applicationContext.getSystemService(AudioManager::class.java)
    private val handler = Handler(Looper.getMainLooper())
    private var registered = false
    private var lastAudioActive: Boolean? = null

    private val callback = object : AudioManager.AudioPlaybackCallback() {
        override fun onPlaybackConfigChanged(configs: MutableList<AudioPlaybackConfiguration>?) {
            applyConfigs(configs.orEmpty())
        }
    }

    fun start() {
        if (registered) return
        val manager = audioManager
        if (manager == null) {
            stateStore.updateAudioMonitorHealth(
                status = AudioMonitorHealth.ERROR,
                error = "AudioManager unavailable",
            )
            return
        }
        try {
            manager.registerAudioPlaybackCallback(callback, handler)
            registered = true
            stateStore.updateAudioMonitorHealth(AudioMonitorHealth.ACTIVE, clearError = true)
            applyConfigs(manager.activePlaybackConfigurations)
            Log.i(TAG, "AudioPlaybackMonitor started")
        } catch (t: Throwable) {
            Log.w(TAG, "Failed to start AudioPlaybackMonitor", t)
            stateStore.updateAudioMonitorHealth(
                status = AudioMonitorHealth.ERROR,
                error = "AudioPlaybackCallback registration failed: ${t.message}",
            )
        }
    }

    fun stop() {
        if (!registered) return
        try {
            audioManager?.unregisterAudioPlaybackCallback(callback)
        } catch (t: Throwable) {
            Log.w(TAG, "Error unregistering AudioPlaybackCallback", t)
        } finally {
            registered = false
            lastAudioActive = null
        }
        Log.i(TAG, "AudioPlaybackMonitor stopped")
    }

    private fun applyConfigs(configs: List<AudioPlaybackConfiguration>) {
        var hasMedia = false
        var hasGame = false
        var hasOther = false

        for (config in configs) {
            val usage = config.audioAttributes?.usage ?: continue
            when (usage) {
                AudioAttributes.USAGE_MEDIA -> hasMedia = true
                AudioAttributes.USAGE_GAME -> hasGame = true
                else -> hasOther = true
            }
        }

        val resolvedUsage = when {
            hasMedia -> AudioUsage.MEDIA
            hasGame -> AudioUsage.GAME
            hasOther -> AudioUsage.OTHER
            else -> null
        }
        val active = resolvedUsage != null

        stateStore.updateAudio(audioActive = active, audioUsage = resolvedUsage)
        stateStore.updateAudioMonitorHealth(AudioMonitorHealth.ACTIVE)

        if (lastAudioActive != active) {
            lastAudioActive = active
            onAudioActiveChanged?.invoke(active)
        }
    }

    companion object {
        private const val TAG = "AudioPlaybackMonitor"
    }
}
