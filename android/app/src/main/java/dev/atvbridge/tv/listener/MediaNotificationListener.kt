package dev.atvbridge.tv.listener

import android.content.ComponentName
import android.content.pm.ApplicationInfo
import android.content.pm.PackageManager
import android.media.MediaMetadata
import android.media.session.MediaController
import android.media.session.MediaSession
import android.media.session.MediaSessionManager
import android.media.session.PlaybackState
import android.service.notification.NotificationListenerService
import android.util.Log
import dev.atvbridge.tv.BridgeApplication
import dev.atvbridge.tv.model.ContentTypeValue
import dev.atvbridge.tv.model.ListenerHealth
import dev.atvbridge.tv.model.MediaSnapshot
import dev.atvbridge.tv.model.MediaState
import dev.atvbridge.tv.model.UsageStatsHealth

/**
 * Thin passive producer that observes active Android TV [MediaController] sessions and
 * writes normalized snapshots into [BridgeStateStore] + [MediaControllerRegistry].
 *
 * Crucial architecture rule:
 * This service NEVER owns the Ktor server, TLS cert, or mDNS advertiser. Android may
 * bind/unbind a `NotificationListenerService` independently of our foreground service,
 * so keeping all networking inside `BridgeServerService` ensures Home Assistant always
 * stays connected and immediately learns when the listener becomes `enabled_unbound`.
 */
class MediaNotificationListener : NotificationListenerService() {

    private val trackedControllers =
        LinkedHashMap<MediaSession.Token, Pair<MediaController, MediaController.Callback>>()

    private var mediaSessionManager: MediaSessionManager? = null
    private lateinit var componentName: ComponentName

    private val bridgeApp: BridgeApplication
        get() = application as BridgeApplication

    private val sessionsChangedListener =
        MediaSessionManager.OnActiveSessionsChangedListener { controllers ->
            syncControllers(controllers.orEmpty())
        }

    override fun onCreate() {
        super.onCreate()
        componentName = ComponentName(this, MediaNotificationListener::class.java)
        mediaSessionManager = getSystemService(MediaSessionManager::class.java)
    }

    override fun onListenerConnected() {
        super.onListenerConnected()
        val bindTs = System.currentTimeMillis()
        Log.i(TAG, "NotificationListenerService connected")
        bridgeApp.stateStore.updateNotificationListenerHealth(
            status = ListenerHealth.BOUND,
            bindTimestampMs = bindTs,
            clearError = true,
        )

        try {
            mediaSessionManager?.addOnActiveSessionsChangedListener(
                sessionsChangedListener,
                componentName,
            )
            val initial = mediaSessionManager?.getActiveSessions(componentName).orEmpty()
            syncControllers(initial)
        } catch (se: SecurityException) {
            Log.w(TAG, "SecurityException reading active media sessions", se)
            bridgeApp.stateStore.updateNotificationListenerHealth(
                status = ListenerHealth.DISABLED,
                error = "Missing notification listener permission: ${se.message}",
            )
        } catch (t: Throwable) {
            Log.w(TAG, "Failed to attach media session listener", t)
            bridgeApp.stateStore.recordError("MediaSessionManager error: ${t.message}")
        }
    }

    override fun onListenerDisconnected() {
        Log.w(TAG, "NotificationListenerService disconnected by system")
        cleanupListeners()
        bridgeApp.controllerRegistry.clear()
        bridgeApp.stateStore.clearMedia(activeSessionCount = 0)
        bridgeApp.stateStore.updateNotificationListenerHealth(
            status = ListenerHealth.ENABLED_UNBOUND,
            error = "NotificationListenerService unbound by system",
        )
        super.onListenerDisconnected()
    }

    override fun onDestroy() {
        cleanupListeners()
        super.onDestroy()
    }

    private fun cleanupListeners() {
        try {
            mediaSessionManager?.removeOnActiveSessionsChangedListener(sessionsChangedListener)
        } catch (t: Throwable) {
            Log.w(TAG, "Error removing active sessions listener", t)
        }
        for ((_, pair) in trackedControllers) {
            try {
                pair.first.unregisterCallback(pair.second)
            } catch (t: Throwable) {
                Log.w(TAG, "Error unregistering MediaController callback", t)
            }
        }
        trackedControllers.clear()
    }

    private fun syncControllers(controllers: List<MediaController>) {
        val currentTokens = controllers.map { it.sessionToken }.toSet()

        // Unregister callbacks for sessions that disappeared.
        val iterator = trackedControllers.entries.iterator()
        while (iterator.hasNext()) {
            val entry = iterator.next()
            if (entry.key !in currentTokens) {
                try {
                    entry.value.first.unregisterCallback(entry.value.second)
                } catch (_: Throwable) {
                }
                iterator.remove()
            }
        }

        // Register callbacks for newly appeared sessions.
        for (controller in controllers) {
            val token = controller.sessionToken
            if (token in trackedControllers) continue

            val callback = object : MediaController.Callback() {
                override fun onPlaybackStateChanged(state: PlaybackState?) {
                    publishPrimarySession()
                }

                override fun onMetadataChanged(metadata: MediaMetadata?) {
                    publishPrimarySession()
                }

                override fun onSessionDestroyed() {
                    trackedControllers.remove(token)
                    publishPrimarySession()
                }
            }
            try {
                controller.registerCallback(callback)
                trackedControllers[token] = controller to callback
            } catch (t: Throwable) {
                Log.w(TAG, "Failed registering callback for ${controller.packageName}", t)
            }
        }

        publishPrimarySession()
    }

    private fun publishPrimarySession() {
        val controllers = trackedControllers.values.map { it.first }
        if (controllers.isEmpty()) {
            bridgeApp.controllerRegistry.clear()
            bridgeApp.stateStore.clearMedia(activeSessionCount = 0)
            return
        }

        // Pick the most relevant session: playing > buffering > paused > stopped > idle.
        val primary = controllers.maxByOrNull { controllerPriority(it) } ?: controllers.first()
        bridgeApp.controllerRegistry.setActiveController(primary)

        val snapshot = mapControllerToSnapshot(primary)
        bridgeApp.stateStore.updateMedia(
            media = snapshot,
            activeSessionCount = controllers.size,
        )

        // Only use media app_id as foreground_app fallback when UsageStats is unavailable.
        val usageStatus = bridgeApp.stateStore.currentHealth().subsystems.usageStats
        if (usageStatus != UsageStatsHealth.GRANTED &&
            snapshot.state in setOf(MediaState.PLAYING, MediaState.BUFFERING)
        ) {
            bridgeApp.stateStore.updateForegroundApp(snapshot.appId)
        }
    }

    private fun controllerPriority(controller: MediaController): Int {
        val state = mapPlaybackState(controller.playbackState?.state)
        return when (state) {
            MediaState.PLAYING -> 4
            MediaState.BUFFERING -> 3
            MediaState.PAUSED -> 2
            MediaState.STOPPED -> 1
            else -> 0
        }
    }

    private fun mapControllerToSnapshot(controller: MediaController): MediaSnapshot {
        val playbackState = controller.playbackState
        val metadata = controller.metadata
        val packageName = controller.packageName

        val stateStr = mapPlaybackState(playbackState?.state)
        val duration = metadata?.getLong(MediaMetadata.METADATA_KEY_DURATION)
            ?.takeIf { it > 0L }

        val positionMs = playbackState?.position?.takeIf { it >= 0L }
        val positionTs = if (positionMs != null) System.currentTimeMillis() else null
        val speed = playbackState?.playbackSpeed?.toDouble()
            ?: if (stateStr == MediaState.PLAYING) 1.0 else 0.0

        val title = metadata?.getString(MediaMetadata.METADATA_KEY_TITLE)
            ?: metadata?.getString(MediaMetadata.METADATA_KEY_DISPLAY_TITLE)
        val subtitle = metadata?.getString(MediaMetadata.METADATA_KEY_DISPLAY_SUBTITLE)
        val artist = metadata?.getString(MediaMetadata.METADATA_KEY_ARTIST)
            ?: metadata?.getString(MediaMetadata.METADATA_KEY_ALBUM_ARTIST)
        val album = metadata?.getString(MediaMetadata.METADATA_KEY_ALBUM)

        return MediaSnapshot(
            state = stateStr,
            appId = packageName,
            appName = resolveAppLabel(packageName),
            title = title?.takeIf { it.isNotBlank() },
            subtitle = subtitle?.takeIf { it.isNotBlank() },
            artist = artist?.takeIf { it.isNotBlank() },
            album = album?.takeIf { it.isNotBlank() },
            contentType = inferContentType(packageName, album),
            durationMs = duration,
            positionMs = positionMs,
            positionTs = positionTs,
            playbackSpeed = speed,
            supportedActions = mapSupportedActions(playbackState?.actions ?: 0L),
        )
    }

    private fun mapPlaybackState(rawState: Int?): String = when (rawState) {
        PlaybackState.STATE_PLAYING -> MediaState.PLAYING
        PlaybackState.STATE_BUFFERING,
        PlaybackState.STATE_CONNECTING,
        PlaybackState.STATE_FAST_FORWARDING,
        PlaybackState.STATE_REWINDING,
        -> MediaState.BUFFERING
        PlaybackState.STATE_PAUSED -> MediaState.PAUSED
        PlaybackState.STATE_STOPPED,
        PlaybackState.STATE_ERROR,
        -> MediaState.STOPPED
        else -> MediaState.IDLE
    }

    private fun mapSupportedActions(actions: Long): List<String> {
        val supported = LinkedHashSet<String>()
        if (actions and PlaybackState.ACTION_PLAY != 0L) supported.add("play")
        if (actions and PlaybackState.ACTION_PAUSE != 0L) supported.add("pause")
        if (actions and PlaybackState.ACTION_PLAY_PAUSE != 0L) {
            supported.add("play")
            supported.add("pause")
        }
        if (actions and PlaybackState.ACTION_STOP != 0L) supported.add("stop")
        if (actions and PlaybackState.ACTION_SKIP_TO_NEXT != 0L) supported.add("next")
        if (actions and PlaybackState.ACTION_SKIP_TO_PREVIOUS != 0L) supported.add("previous")
        return supported.toList()
    }

    private fun resolveAppLabel(packageName: String?): String? {
        if (packageName.isNullOrBlank()) return null
        return try {
            val appInfo = packageManager.getApplicationInfo(packageName, 0)
            packageManager.getApplicationLabel(appInfo).toString()
        } catch (_: PackageManager.NameNotFoundException) {
            packageName
        }
    }

    private fun inferContentType(packageName: String?, album: String?): String {
        if (packageName.isNullOrBlank()) return ContentTypeValue.UNKNOWN
        val lower = packageName.lowercase()

        if (KNOWN_MUSIC_PACKAGES.any { lower.contains(it) } || !album.isNullOrBlank()) {
            return ContentTypeValue.MUSIC
        }
        if (KNOWN_VIDEO_PACKAGES.any { lower.contains(it) }) {
            return ContentTypeValue.VIDEO
        }
        try {
            val info = packageManager.getApplicationInfo(packageName, 0)
            when (info.category) {
                ApplicationInfo.CATEGORY_GAME -> return ContentTypeValue.GAME
                ApplicationInfo.CATEGORY_VIDEO -> return ContentTypeValue.VIDEO
                ApplicationInfo.CATEGORY_AUDIO -> return ContentTypeValue.MUSIC
            }
        } catch (_: PackageManager.NameNotFoundException) {
        }
        return ContentTypeValue.UNKNOWN
    }

    companion object {
        private const val TAG = "MediaNotifListener"

        private val KNOWN_VIDEO_PACKAGES = listOf(
            "youtube",
            "netflix",
            "disney",
            "primevideo",
            "amazonvideo",
            "hbo",
            "wbd",
            "plex",
            "jellyfin",
            "kodi",
            "twitch",
            "vlc",
            "crunchyroll",
            "hulu",
            "apple.atve",
        )

        private val KNOWN_MUSIC_PACKAGES = listOf(
            "spotify",
            "music",
            "tidal",
            "deezer",
            "pandora",
            "soundcloud",
        )
    }
}
