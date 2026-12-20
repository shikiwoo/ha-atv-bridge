package dev.atvbridge.tv.listener

import android.app.Notification
import android.content.ComponentName
import android.content.pm.ApplicationInfo
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.media.MediaMetadata
import android.media.session.MediaController
import android.media.session.MediaSession
import android.media.session.MediaSessionManager
import android.media.session.PlaybackState
import android.os.Build
import android.service.notification.NotificationListenerService
import android.service.notification.StatusBarNotification
import android.util.Log
import dev.atvbridge.tv.BridgeApplication
import dev.atvbridge.tv.model.ContentTypeValue
import dev.atvbridge.tv.model.ListenerHealth
import dev.atvbridge.tv.model.MediaSnapshot
import dev.atvbridge.tv.model.MediaState
import dev.atvbridge.tv.model.UsageStatsHealth
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import java.util.concurrent.atomic.AtomicLong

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

    private val listenerScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val artworkGeneration = AtomicLong(0L)
    private val metadataRevision = AtomicLong(0L)

    @Volatile
    private var artworkJob: Job? = null

    @Volatile
    private var lastArtworkSourceKey: String? = null

    @Volatile
    private var lastArtworkIdentity: String? = null

    @Volatile
    private var lastArtworkHash: String? = null

    @Volatile
    private var pendingArtworkSourceKey: String? = null

    @Volatile
    private var lastPrimarySessionToken: MediaSession.Token? = null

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
        clearArtworkState()
        bridgeApp.controllerRegistry.clear()
        bridgeApp.stateStore.clearMedia(activeSessionCount = 0)
        bridgeApp.stateStore.updateNotificationListenerHealth(
            status = ListenerHealth.ENABLED_UNBOUND,
            error = "NotificationListenerService unbound by system",
        )
        super.onListenerDisconnected()
    }

    override fun onNotificationPosted(sbn: StatusBarNotification?) {
        super.onNotificationPosted(sbn)
        if (sbn == null) return
        val currentMedia = bridgeApp.stateStore.currentState().media
        val isActive = currentMedia.state in ACTIVE_MEDIA_STATES
        if (isActive &&
            currentMedia.appId == sbn.packageName &&
            currentMedia.artworkUrl == null &&
            currentMedia.artworkHash == null &&
            pendingArtworkSourceKey == null
        ) {
            publishPrimarySession()
        }
    }

    override fun onDestroy() {
        cleanupListeners()
        clearArtworkState()
        listenerScope.cancel()
        super.onDestroy()
    }

    private fun clearArtworkState() {
        artworkGeneration.incrementAndGet()
        artworkJob?.cancel()
        artworkJob = null
        lastArtworkSourceKey = null
        lastArtworkIdentity = null
        lastArtworkHash = null
        pendingArtworkSourceKey = null
        lastPrimarySessionToken = null
        bridgeApp.artworkStore.clear()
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
                    metadataRevision.incrementAndGet()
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
            clearArtworkState()
            bridgeApp.controllerRegistry.clear()
            bridgeApp.stateStore.clearMedia(activeSessionCount = 0)
            return
        }

        // Pick the most relevant session: playing > buffering > paused > stopped > idle.
        val primary = controllers.maxByOrNull { controllerPriority(it) } ?: controllers.first()
        if (primary.sessionToken != lastPrimarySessionToken) {
            lastPrimarySessionToken = primary.sessionToken
            metadataRevision.incrementAndGet()
        }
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

        val (artworkUrl, artworkHash) = resolveArtwork(
            controller = controller,
            metadata = metadata,
            packageName = packageName,
            stateStr = stateStr,
            title = title,
            artist = artist,
            duration = duration,
        )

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
            artworkUrl = artworkUrl,
            artworkHash = artworkHash,
        )
    }

    private fun resolveArtwork(
        controller: MediaController,
        metadata: MediaMetadata?,
        packageName: String?,
        stateStr: String,
        title: String?,
        artist: String?,
        duration: Long?,
    ): Pair<String?, String?> {
        if (stateStr !in ACTIVE_MEDIA_STATES) {
            clearArtworkState()
            return null to null
        }

        val uriCandidates = listOfNotNull(
            metadata?.getString(MediaMetadata.METADATA_KEY_ART_URI),
            metadata?.getString(MediaMetadata.METADATA_KEY_ALBUM_ART_URI),
            metadata?.getString(MediaMetadata.METADATA_KEY_DISPLAY_ICON_URI),
            metadata?.description?.iconUri?.toString(),
        )

        val explicitArtworkUrl = uriCandidates.firstNotNullOfOrNull {
            ArtworkExtractor.sanitizeRemoteArtworkUrl(it)
        }
        val localContentUri = uriCandidates.firstOrNull {
            ArtworkExtractor.isContentOrResourceUri(it)
        }
        val metadataBitmap = extractMetadataBitmap(metadata)

        val mediaId = metadata?.getString(MediaMetadata.METADATA_KEY_MEDIA_ID)
        val mediaUri = metadata?.getString(MediaMetadata.METADATA_KEY_MEDIA_URI)
        val youtubeFallbackUrl = if (
            explicitArtworkUrl == null &&
            metadataBitmap == null &&
            localContentUri == null
        ) {
            ArtworkExtractor.extractYouTubeThumbnailUrl(packageName, mediaId, mediaUri)
        } else {
            null
        }
        val finalArtworkUrl = explicitArtworkUrl ?: youtubeFallbackUrl

        val notifSbn = if (
            explicitArtworkUrl == null &&
            metadataBitmap == null &&
            localContentUri == null
        ) {
            findMatchingMediaNotification(controller)
        } else {
            null
        }

        val baseIdentity = "$packageName|${title.orEmpty()}|${artist.orEmpty()}|${duration ?: -1L}|${mediaId.orEmpty()}"
        val sourceKey: String? = when {
            metadataBitmap != null -> {
                "bmp|$baseIdentity|${metadataBitmap.width}x${metadataBitmap.height}|rev=${metadataRevision.get()}"
            }
            localContentUri != null -> "uri|$baseIdentity|$localContentUri"
            notifSbn != null -> "notif|${notifSbn.key}|${notifSbn.postTime}|$baseIdentity"
            else -> null
        }

        if (sourceKey == null) {
            clearArtworkState()
            return finalArtworkUrl to null
        }

        val cachedHash = lastArtworkHash
        val sameIdentity = baseIdentity == lastArtworkIdentity &&
            cachedHash != null &&
            bridgeApp.artworkStore.current()?.hash == cachedHash
        if (sourceKey == lastArtworkSourceKey && sameIdentity) {
            return finalArtworkUrl to cachedHash
        }

        if (sourceKey == pendingArtworkSourceKey && artworkJob?.isActive == true) {
            return finalArtworkUrl to (if (sameIdentity) cachedHash else null)
        }

        val bitmapCopy = when {
            metadataBitmap != null -> safeCopyBitmap(metadataBitmap)
            notifSbn != null -> {
                val notifBmp = ArtworkExtractor.extractNotificationBitmap(this, notifSbn.notification)
                if (notifBmp != null) safeCopyBitmap(notifBmp) else null
            }
            else -> null
        }

        if (bitmapCopy == null && localContentUri == null) {
            clearArtworkState()
            return finalArtworkUrl to null
        }

        if (!sameIdentity) {
            bridgeApp.artworkStore.clear()
            lastArtworkSourceKey = null
            lastArtworkIdentity = null
            lastArtworkHash = null
        }
        pendingArtworkSourceKey = sourceKey
        val gen = artworkGeneration.incrementAndGet()
        artworkJob?.cancel()
        artworkJob = listenerScope.launch {
            val jpegBytes = try {
                if (bitmapCopy != null) {
                    ArtworkExtractor.encodeBitmapToJpeg(bitmapCopy)
                } else {
                    ArtworkExtractor.loadContentUriAsJpeg(this@MediaNotificationListener, localContentUri!!)
                }
            } finally {
                if (bitmapCopy != null && !bitmapCopy.isRecycled) {
                    bitmapCopy.recycle()
                }
            }

            if (artworkGeneration.get() != gen) {
                return@launch
            }

            if (jpegBytes != null) {
                val entry = bridgeApp.artworkStore.update(jpegBytes, "image/jpeg")
                if (entry != null) {
                    Log.d(
                        TAG,
                        "Cached artwork hash=${entry.hash} bytes=${entry.bytes.size} tail=${ArtworkValidator.tailHex(entry.bytes)}",
                    )
                    lastArtworkSourceKey = sourceKey
                    lastArtworkIdentity = baseIdentity
                    lastArtworkHash = entry.hash
                    pendingArtworkSourceKey = null
                    bridgeApp.stateStore.updateMediaArtworkHash(entry.hash)
                } else {
                    Log.w(
                        TAG,
                        "Rejected invalid encoded artwork (bytes=${jpegBytes.size}, tail=${ArtworkValidator.tailHex(jpegBytes)})",
                    )
                    pendingArtworkSourceKey = null
                }
            } else {
                pendingArtworkSourceKey = null
            }
        }

        return finalArtworkUrl to (if (sameIdentity) cachedHash else null)
    }

    private fun extractMetadataBitmap(metadata: MediaMetadata?): Bitmap? {
        if (metadata == null) return null
        val candidates = listOf(
            metadata.getBitmap(MediaMetadata.METADATA_KEY_ART),
            metadata.getBitmap(MediaMetadata.METADATA_KEY_ALBUM_ART),
            metadata.getBitmap(MediaMetadata.METADATA_KEY_DISPLAY_ICON),
            metadata.description?.iconBitmap,
        )
        return candidates.firstOrNull { bmp ->
            bmp != null && !bmp.isRecycled && bmp.width > 0 && bmp.height > 0
        }
    }

    private fun safeCopyBitmap(source: Bitmap): Bitmap? {
        return try {
            if (source.isRecycled || source.width <= 0 || source.height <= 0) {
                null
            } else {
                source.copy(Bitmap.Config.ARGB_8888, false)
            }
        } catch (_: Throwable) {
            null
        }
    }

    @Suppress("DEPRECATION")
    private fun findMatchingMediaNotification(controller: MediaController): StatusBarNotification? {
        val active = try {
            activeNotifications
        } catch (_: Throwable) {
            return null
        } ?: return null

        val targetToken = controller.sessionToken
        val targetPackage = controller.packageName
        var packageFallback: StatusBarNotification? = null

        for (sbn in active) {
            val notification = sbn.notification ?: continue
            val extras = notification.extras
            val sessionToken: MediaSession.Token? = try {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                    extras?.getParcelable(Notification.EXTRA_MEDIA_SESSION, MediaSession.Token::class.java)
                } else {
                    extras?.getParcelable(Notification.EXTRA_MEDIA_SESSION)
                }
            } catch (_: Throwable) {
                null
            }
            val hasImage = notification.getLargeIcon() != null ||
                extras?.containsKey(Notification.EXTRA_PICTURE) == true
            if (!hasImage) continue

            if (sessionToken != null && sessionToken == targetToken) {
                return sbn
            }
            if (packageFallback == null && sbn.packageName == targetPackage) {
                packageFallback = sbn
            }
        }
        return packageFallback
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

        private val ACTIVE_MEDIA_STATES = setOf(
            MediaState.PLAYING,
            MediaState.PAUSED,
            MediaState.BUFFERING,
        )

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
