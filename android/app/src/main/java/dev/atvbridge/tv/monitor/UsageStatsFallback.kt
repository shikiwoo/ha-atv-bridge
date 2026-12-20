package dev.atvbridge.tv.monitor

import android.app.AppOpsManager
import android.app.usage.UsageEvents
import android.app.usage.UsageStatsManager
import android.content.Context
import android.os.Build
import android.os.Process
import android.util.Log
import dev.atvbridge.tv.model.UsageStatsHealth
import dev.atvbridge.tv.state.BridgeStateStore

/**
 * Optional foreground-app fallback powered by [UsageStatsManager].
 *
 * Requires the one-time ADB grant:
 * `appops set dev.atvbridge.tv GET_USAGE_STATS allow`
 *
 * We query events *on demand* (e.g., when audio playback toggles or no active media session
 * exists) rather than polling aggressively in a tight loop, keeping CPU usage near zero.
 */
class UsageStatsFallback(
    context: Context,
    private val stateStore: BridgeStateStore,
) {
    private val appContext = context.applicationContext
    private val appOpsManager = appContext.getSystemService(AppOpsManager::class.java)
    private val usageStatsManager = appContext.getSystemService(UsageStatsManager::class.java)

    fun isGranted(): Boolean {
        val manager = appOpsManager ?: return false
        return try {
            val mode = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                manager.unsafeCheckOpNoThrow(
                    AppOpsManager.OPSTR_GET_USAGE_STATS,
                    Process.myUid(),
                    appContext.packageName,
                )
            } else {
                @Suppress("DEPRECATION")
                manager.checkOpNoThrow(
                    AppOpsManager.OPSTR_GET_USAGE_STATS,
                    Process.myUid(),
                    appContext.packageName,
                )
            }
            mode == AppOpsManager.MODE_ALLOWED
        } catch (t: Throwable) {
            Log.w(TAG, "Unable to check GET_USAGE_STATS AppOp", t)
            false
        }
    }

    /** Refreshes `health.subsystems.usage_stats` and queries latest resumed app if granted. */
    fun refresh(lookbackWindowMs: Long = DEFAULT_LOOKBACK_MS) {
        val granted = isGranted()
        stateStore.updateUsageStatsHealth(
            if (granted) UsageStatsHealth.GRANTED else UsageStatsHealth.DENIED,
        )
        if (!granted) return

        val manager = usageStatsManager ?: return
        try {
            val endTime = System.currentTimeMillis()
            val startTime = endTime - lookbackWindowMs
            val events = manager.queryEvents(startTime, endTime)
            val event = UsageEvents.Event()
            var lastResumedPkg: String? = null
            var lastTimestamp = 0L

            while (events.hasNextEvent()) {
                events.getNextEvent(event)
                // Event type 1 is ACTIVITY_RESUMED (API 29+) / MOVE_TO_FOREGROUND (API 26-28).
                @Suppress("DEPRECATION")
                val isResumed = event.eventType == UsageEvents.Event.ACTIVITY_RESUMED ||
                    event.eventType == UsageEvents.Event.MOVE_TO_FOREGROUND
                if (isResumed && event.timeStamp >= lastTimestamp && !event.packageName.isNullOrBlank()) {
                    lastTimestamp = event.timeStamp
                    lastResumedPkg = event.packageName
                }
            }

            if (lastResumedPkg != null) {
                stateStore.updateForegroundApp(lastResumedPkg)
            }
        } catch (t: Throwable) {
            Log.w(TAG, "UsageStats queryEvents failed", t)
        }
    }

    companion object {
        private const val TAG = "UsageStatsFallback"
        private const val DEFAULT_LOOKBACK_MS = 120_000L
    }
}
