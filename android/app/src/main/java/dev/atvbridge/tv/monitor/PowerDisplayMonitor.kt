package dev.atvbridge.tv.monitor

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.hardware.display.DisplayManager
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.util.Log
import android.view.Display
import androidx.core.content.ContextCompat
import dev.atvbridge.tv.state.BridgeStateStore

/**
 * Tracks TV screen/standby state (`screen_on`) using both [DisplayManager.DisplayListener]
 * and `ACTION_SCREEN_ON` / `ACTION_SCREEN_OFF` broadcasts.
 *
 * Why use both?
 * On some Android TV OEM builds (TCL, Sony, Xiaomi), entering low-power standby triggers
 * display state transitions slightly before or instead of one of the two signals. Combining
 * them ensures fast and accurate `screen_on` reporting in Home Assistant.
 */
class PowerDisplayMonitor(
    context: Context,
    private val stateStore: BridgeStateStore,
) {
    private val appContext = context.applicationContext
    private val displayManager = appContext.getSystemService(DisplayManager::class.java)
    private val powerManager = appContext.getSystemService(PowerManager::class.java)
    private val handler = Handler(Looper.getMainLooper())

    private var registered = false

    private val displayListener = object : DisplayManager.DisplayListener {
        override fun onDisplayAdded(displayId: Int) = updateScreenState()
        override fun onDisplayRemoved(displayId: Int) = updateScreenState()
        override fun onDisplayChanged(displayId: Int) {
            if (displayId == Display.DEFAULT_DISPLAY) {
                updateScreenState()
            }
        }
    }

    private val screenReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context?, intent: Intent?) {
            when (intent?.action) {
                Intent.ACTION_SCREEN_ON -> stateStore.updatePower(true)
                Intent.ACTION_SCREEN_OFF -> stateStore.updatePower(false)
            }
        }
    }

    fun start() {
        if (registered) return
        registered = true

        try {
            displayManager?.registerDisplayListener(displayListener, handler)
        } catch (t: Throwable) {
            Log.w(TAG, "Failed to register DisplayListener", t)
        }

        try {
            val filter = IntentFilter().apply {
                addAction(Intent.ACTION_SCREEN_ON)
                addAction(Intent.ACTION_SCREEN_OFF)
            }
            ContextCompat.registerReceiver(
                appContext,
                screenReceiver,
                filter,
                ContextCompat.RECEIVER_NOT_EXPORTED,
            )
        } catch (t: Throwable) {
            Log.w(TAG, "Failed to register screen state receiver", t)
        }

        updateScreenState()
        Log.i(TAG, "PowerDisplayMonitor started")
    }

    fun stop() {
        if (!registered) return
        registered = false
        try {
            displayManager?.unregisterDisplayListener(displayListener)
        } catch (t: Throwable) {
            Log.w(TAG, "Error unregistering DisplayListener", t)
        }
        try {
            appContext.unregisterReceiver(screenReceiver)
        } catch (t: Throwable) {
            Log.w(TAG, "Error unregistering screen state receiver", t)
        }
        Log.i(TAG, "PowerDisplayMonitor stopped")
    }

    fun updateScreenState() {
        val defaultDisplay = displayManager?.getDisplay(Display.DEFAULT_DISPLAY)
        val displayOn = defaultDisplay?.state == Display.STATE_ON
        val interactive = powerManager?.isInteractive ?: displayOn
        stateStore.updatePower(displayOn || interactive)
    }

    companion object {
        private const val TAG = "PowerDisplayMonitor"
    }
}
