package dev.atvbridge.tv

import android.app.Application
import android.content.Context
import android.os.Build
import android.os.SystemClock
import dev.atvbridge.tv.security.AndroidTokenStorage
import dev.atvbridge.tv.security.PairingManager
import dev.atvbridge.tv.security.TlsCertManager
import dev.atvbridge.tv.state.BridgeStateStore
import dev.atvbridge.tv.state.MediaArtworkStore
import dev.atvbridge.tv.state.MediaControllerRegistry
import java.util.UUID

/**
 * Single-process dependency injection root for `ha-atv-bridge`.
 *
 * Why put all core singletons on [Application]?
 * Android can create, destroy, and recreate `MainActivity`, `StartBridgeActivity`,
 * `MediaNotificationListener`, and `BootReceiver` in arbitrary orders, but they all share
 * the same `Application` instance for the lifetime of the OS process. Owning `stateStore`,
 * `controllerRegistry`, `tlsCertManager`, and `pairingManager` here guarantees a single
 * source of truth with zero memory leaks to Activity contexts.
 */
class BridgeApplication : Application() {

    lateinit var deviceId: String
        private set

    lateinit var deviceModel: String
        private set

    lateinit var sanitizedModel: String
        private set

    lateinit var stateStore: BridgeStateStore
        private set

    lateinit var controllerRegistry: MediaControllerRegistry
        private set

    lateinit var artworkStore: MediaArtworkStore
        private set

    lateinit var tlsCertManager: TlsCertManager
        private set

    lateinit var pairingManager: PairingManager
        private set

    private val processStartElapsedMs: Long = SystemClock.elapsedRealtime()

    override fun onCreate() {
        super.onCreate()
        deviceId = loadOrCreateDeviceId()
        deviceModel = buildDisplayModel()
        sanitizedModel = deviceModel.replace(Regex("[^A-Za-z0-9_-]+"), "_").trim('_')
            .ifEmpty { "Android_TV" }
            .take(40)

        stateStore = BridgeStateStore(
            clockMs = { System.currentTimeMillis() },
            uptimeSecondsProvider = {
                ((SystemClock.elapsedRealtime() - processStartElapsedMs) / 1000L).coerceAtLeast(0L)
            },
        )
        controllerRegistry = MediaControllerRegistry()
        artworkStore = MediaArtworkStore()
        tlsCertManager = TlsCertManager(this, deviceId)
        pairingManager = PairingManager(AndroidTokenStorage(this))
    }

    private fun loadOrCreateDeviceId(): String {
        val prefs = getSharedPreferences(PREFS_IDENTITY, Context.MODE_PRIVATE)
        val existing = prefs.getString(KEY_DEVICE_ID, null)
        if (!existing.isNullOrBlank()) {
            return existing
        }
        val generated = UUID.randomUUID().toString()
        prefs.edit().putString(KEY_DEVICE_ID, generated).apply()
        return generated
    }

    private fun buildDisplayModel(): String {
        val manufacturer = Build.MANUFACTURER?.trim().orEmpty()
        val model = Build.MODEL?.trim().orEmpty()
        return when {
            model.isEmpty() && manufacturer.isEmpty() -> "Android TV"
            model.startsWith(manufacturer, ignoreCase = true) -> model
            manufacturer.isEmpty() -> model
            else -> "$manufacturer $model"
        }
    }

    companion object {
        private const val PREFS_IDENTITY = "atv_bridge_identity"
        private const val KEY_DEVICE_ID = "device_id"
    }
}
