package dev.atvbridge.tv.service

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import android.provider.Settings
import android.service.notification.NotificationListenerService
import android.util.Log
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat
import dev.atvbridge.tv.BridgeApplication
import dev.atvbridge.tv.BridgeConstants
import dev.atvbridge.tv.R
import dev.atvbridge.tv.listener.MediaNotificationListener
import dev.atvbridge.tv.model.ListenerHealth
import dev.atvbridge.tv.monitor.AudioPlaybackMonitor
import dev.atvbridge.tv.monitor.PowerDisplayMonitor
import dev.atvbridge.tv.monitor.UsageStatsFallback
import dev.atvbridge.tv.server.BridgeHttpServer
import dev.atvbridge.tv.server.NsdAdvertiser
import dev.atvbridge.tv.ui.MainActivity
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Long-running `connectedDevice` Foreground Service that owns the bridge lifecycle:
 * - Ktor HTTPS/WSS server (`BridgeHttpServer`)
 * - mDNS advertisement (`NsdAdvertiser`)
 * - Power/display monitor (`PowerDisplayMonitor`)
 * - Audio playback monitor (`AudioPlaybackMonitor`)
 * - UsageStats fallback (`UsageStatsFallback`)
 * - NotificationListenerService rebind watchdog
 *
 * Notice we call `ServiceCompat.startForeground(...)` as the VERY FIRST step in `onCreate()`
 * to satisfy Android 8+/14+'s strict foreground-service startup deadline.
 */
class BridgeServerService : Service() {

    private val serviceScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    private lateinit var bridgeApp: BridgeApplication
    private lateinit var nlsComponent: ComponentName
    private lateinit var powerMonitor: PowerDisplayMonitor
    private lateinit var audioMonitor: AudioPlaybackMonitor
    private lateinit var usageStatsFallback: UsageStatsFallback

    @Volatile
    private var httpServer: BridgeHttpServer? = null

    @Volatile
    private var nsdAdvertiser: NsdAdvertiser? = null

    private var startedSubsystems = false
    private var unboundSinceMs: Long? = null
    private var rebindAttemptCount: Int = 0
    private var lastComponentToggleMs: Long = 0L
    private val rebindInFlight = AtomicBoolean(false)

    override fun onCreate() {
        super.onCreate()
        // MUST run first inside onCreate() to avoid ForegroundServiceDidNotStartInTimeException.
        ensureNotificationChannel()
        promoteToForeground()

        bridgeApp = application as BridgeApplication
        nlsComponent = ComponentName(this, MediaNotificationListener::class.java)
        powerMonitor = PowerDisplayMonitor(this, bridgeApp.stateStore)
        usageStatsFallback = UsageStatsFallback(this, bridgeApp.stateStore)
        audioMonitor = AudioPlaybackMonitor(
            context = this,
            stateStore = bridgeApp.stateStore,
            onAudioActiveChanged = {
                serviceScope.launch { usageStatsFallback.refresh() }
            },
        )

        startSubsystems()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        // Re-assert foreground status if the service receives another start command.
        promoteToForeground()
        if (!startedSubsystems) {
            startSubsystems()
        }
        // START_STICKY instructs Android to recreate the service if killed under memory pressure.
        return START_STICKY
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onDestroy() {
        Log.i(TAG, "BridgeServerService shutting down")
        startedSubsystems = false
        powerMonitor.stop()
        audioMonitor.stop()
        nsdAdvertiser?.stop()
        nsdAdvertiser = null
        httpServer?.stop()
        httpServer = null
        bridgeApp.stateStore.setServerRunning(false)
        serviceScope.cancel()
        super.onDestroy()
    }

    private fun startSubsystems() {
        if (startedSubsystems) return
        startedSubsystems = true

        // Monitors are lightweight and safe to start immediately on the main thread.
        powerMonitor.start()
        audioMonitor.start()

        // Generate/load ECDSA P-256 cert and launch Netty + NSD off the main thread to avoid ANR.
        serviceScope.launch {
            usageStatsFallback.refresh()
            ensureListenerComponentEnabled()
            refreshListenerHealthAndMaybeRebind()

            val tlsMaterial = try {
                bridgeApp.tlsCertManager.loadOrCreate()
            } catch (t: Throwable) {
                Log.e(TAG, "Fatal TLS certificate initialization failure", t)
                bridgeApp.stateStore.recordError("TLS cert error: ${t.message}")
                return@launch
            }

            try {
                val server = BridgeHttpServer(
                    deviceId = bridgeApp.deviceId,
                    model = bridgeApp.deviceModel,
                    tlsMaterial = tlsMaterial,
                    stateStore = bridgeApp.stateStore,
                    pairingManager = bridgeApp.pairingManager,
                    controllerRegistry = bridgeApp.controllerRegistry,
                    onRequestListenerRebind = { requestListenerRebind(allowComponentToggle = true) },
                    port = BridgeConstants.DEFAULT_PORT,
                    artworkStore = bridgeApp.artworkStore,
                )
                httpServer = server
                server.start()
            } catch (t: Throwable) {
                Log.e(TAG, "Failed to start Ktor HTTPS/WSS server", t)
                bridgeApp.stateStore.setServerRunning(false)
                bridgeApp.stateStore.recordError("Server start failed: ${t.message}")
            }

            val advertiser = NsdAdvertiser(
                context = this@BridgeServerService,
                deviceId = bridgeApp.deviceId,
                sanitizedModel = bridgeApp.sanitizedModel,
                certFingerprintHex = tlsMaterial.fingerprintHex,
                port = BridgeConstants.DEFAULT_PORT,
            )
            nsdAdvertiser = advertiser
            advertiser.start(paired = bridgeApp.pairingManager.hasPairedClients())

            // Keep mDNS `paired=0|1` TXT record synchronized with pairing / revocation events.
            launch {
                bridgeApp.pairingManager.hasPairedClientsFlow.collect { paired ->
                    nsdAdvertiser?.updatePaired(paired)
                }
            }

            // Watchdog: if NLS is enabled in Settings.Secure but unbound >= 10s, call requestRebind().
            launch {
                while (isActive) {
                    delay(BridgeConstants.NLS_REBIND_CHECK_INTERVAL_MS)
                    refreshListenerHealthAndMaybeRebind()
                    usageStatsFallback.refresh()
                }
            }
        }
    }

    private fun refreshListenerHealthAndMaybeRebind() {
        val enabled = isNotificationListenerEnabled()
        val currentStatus = bridgeApp.stateStore.currentHealth().subsystems.notificationListener

        if (!enabled) {
            unboundSinceMs = null
            rebindAttemptCount = 0
            if (currentStatus != ListenerHealth.DISABLED) {
                bridgeApp.stateStore.updateNotificationListenerHealth(
                    status = ListenerHealth.DISABLED,
                    error = "NotificationListenerService permission not granted",
                )
            }
            return
        }

        if (currentStatus == ListenerHealth.BOUND) {
            unboundSinceMs = null
            rebindAttemptCount = 0
            return
        }

        val now = System.currentTimeMillis()
        if (currentStatus == ListenerHealth.DISABLED) {
            bridgeApp.stateStore.updateNotificationListenerHealth(
                status = ListenerHealth.ENABLED_UNBOUND,
                error = "NotificationListenerService enabled but not yet bound",
            )
        }

        val since = unboundSinceMs
        if (since == null) {
            unboundSinceMs = now
        } else if (now - since >= BridgeConstants.NLS_UNBOUND_REBIND_THRESHOLD_MS) {
            unboundSinceMs = now
            val allowToggle = rebindAttemptCount >= 1
            rebindAttemptCount += 1
            requestListenerRebind(allowComponentToggle = allowToggle)
        }
    }

    private fun ensureListenerComponentEnabled() {
        try {
            val state = packageManager.getComponentEnabledSetting(nlsComponent)
            if (state == PackageManager.COMPONENT_ENABLED_STATE_DISABLED) {
                Log.w(TAG, "MediaNotificationListener was stuck DISABLED; re-enabling")
                packageManager.setComponentEnabledSetting(
                    nlsComponent,
                    PackageManager.COMPONENT_ENABLED_STATE_ENABLED,
                    PackageManager.DONT_KILL_APP,
                )
            }
        } catch (t: Throwable) {
            Log.w(TAG, "Failed checking/enabling listener component", t)
        }
    }

    private fun requestListenerRebind(allowComponentToggle: Boolean = true) {
        try {
            Log.i(TAG, "Calling NotificationListenerService.requestRebind($nlsComponent)")
            NotificationListenerService.requestRebind(nlsComponent)
        } catch (t: Throwable) {
            Log.w(TAG, "requestRebind failed", t)
            bridgeApp.stateStore.recordError("Listener rebind failed: ${t.message}")
        }

        if (!allowComponentToggle) return

        val now = System.currentTimeMillis()
        if (now - lastComponentToggleMs < COMPONENT_TOGGLE_COOLDOWN_MS) return
        if (!rebindInFlight.compareAndSet(false, true)) return

        lastComponentToggleMs = now
        serviceScope.launch {
            var toggleCompleted = false
            try {
                Log.i(TAG, "Escalating listener rebind via PackageManager component toggle")
                packageManager.setComponentEnabledSetting(
                    nlsComponent,
                    PackageManager.COMPONENT_ENABLED_STATE_DISABLED,
                    PackageManager.DONT_KILL_APP,
                )
                delay(500L)
                toggleCompleted = true
            } catch (t: Throwable) {
                Log.w(TAG, "Listener component toggle failed", t)
                bridgeApp.stateStore.recordError("Listener toggle failed: ${t.message}")
            } finally {
                withContext(NonCancellable) {
                    try {
                        packageManager.setComponentEnabledSetting(
                            nlsComponent,
                            PackageManager.COMPONENT_ENABLED_STATE_ENABLED,
                            PackageManager.DONT_KILL_APP,
                        )
                    } catch (t: Throwable) {
                        Log.e(TAG, "Failed to re-enable listener component", t)
                    } finally {
                        rebindInFlight.set(false)
                    }
                }
            }

            if (toggleCompleted && isActive) {
                delay(500L)
                try {
                    NotificationListenerService.requestRebind(nlsComponent)
                } catch (t: Throwable) {
                    Log.w(TAG, "Post-toggle requestRebind failed", t)
                }
            }
        }
    }

    private fun isNotificationListenerEnabled(): Boolean {
        return try {
            val flat = Settings.Secure.getString(contentResolver, "enabled_notification_listeners")
                ?: return false
            val fullName = nlsComponent.flattenToString()
            val shortName = nlsComponent.flattenToShortString()
            flat.split(':').any { entry ->
                entry.equals(fullName, ignoreCase = false) ||
                    entry.equals(shortName, ignoreCase = false)
            }
        } catch (t: Throwable) {
            Log.w(TAG, "Failed checking enabled_notification_listeners", t)
            false
        }
    }

    private fun ensureNotificationChannel() {
        val manager = getSystemService(NotificationManager::class.java) ?: return
        val existing = manager.getNotificationChannel(CHANNEL_ID)
        if (existing != null) return

        val channel = NotificationChannel(
            CHANNEL_ID,
            getString(R.string.notification_channel_name),
            NotificationManager.IMPORTANCE_LOW,
        ).apply {
            description = getString(R.string.notification_channel_description)
            setShowBadge(false)
        }
        manager.createNotificationChannel(channel)
    }

    private fun promoteToForeground() {
        val notification = buildNotification()
        val fgsType = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE
        } else {
            0
        }
        ServiceCompat.startForeground(this, NOTIFICATION_ID, notification, fgsType)
    }

    private fun buildNotification(): Notification {
        val openAppIntent = Intent(this, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
        }
        val pendingIntent = PendingIntent.getActivity(
            this,
            0,
            openAppIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )

        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_bridge_notification)
            .setContentTitle(getString(R.string.notification_title))
            .setContentText(getString(R.string.notification_text, BridgeConstants.DEFAULT_PORT))
            .setOngoing(true)
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .setCategory(NotificationCompat.CATEGORY_SERVICE)
            .setContentIntent(pendingIntent)
            .build()
    }

    companion object {
        private const val TAG = "BridgeServerService"
        private const val CHANNEL_ID = "ha_atv_bridge_service"
        private const val NOTIFICATION_ID = 1001
        private const val COMPONENT_TOGGLE_COOLDOWN_MS = 30_000L

        /**
         * Safely starts [BridgeServerService] as a foreground service, catching Android 12+
         * background-start restrictions so callers never crash.
         */
        fun startSafely(context: Context): Boolean {
            val intent = Intent(context, BridgeServerService::class.java)
            return try {
                ContextCompat.startForegroundService(context, intent)
                true
            } catch (t: Throwable) {
                Log.w(TAG, "Unable to start BridgeServerService: ${t.javaClass.simpleName}: ${t.message}")
                false
            }
        }
    }
}
