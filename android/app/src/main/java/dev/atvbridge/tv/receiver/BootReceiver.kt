package dev.atvbridge.tv.receiver

import android.app.ForegroundServiceStartNotAllowedException
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.os.Build
import android.util.Log
import androidx.core.content.ContextCompat
import dev.atvbridge.tv.service.BridgeServerService

/**
 * Automatically starts [BridgeServerService] after TV reboot or APK update.
 *
 * On Android 12+ (API 31+), some OEM builds may restrict starting certain foreground
 * service types from background broadcasts, so we guard against
 * [ForegroundServiceStartNotAllowedException], [SecurityException], and [IllegalStateException].
 */
class BootReceiver : BroadcastReceiver() {

    override fun onReceive(context: Context, intent: Intent?) {
        val action = intent?.action ?: return
        if (action != Intent.ACTION_BOOT_COMPLETED &&
            action != Intent.ACTION_MY_PACKAGE_REPLACED
        ) {
            return
        }

        Log.i(TAG, "Received $action — starting BridgeServerService")
        val serviceIntent = Intent(context, BridgeServerService::class.java)
        try {
            ContextCompat.startForegroundService(context, serviceIntent)
        } catch (e: Exception) {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S &&
                e is ForegroundServiceStartNotAllowedException
            ) {
                Log.w(TAG, "ForegroundServiceStartNotAllowedException on $action", e)
            } else if (e is SecurityException || e is IllegalStateException) {
                Log.w(TAG, "Blocked starting BridgeServerService on $action: ${e.message}", e)
            } else {
                Log.w(TAG, "Unexpected error starting BridgeServerService on $action", e)
            }
        }
    }

    companion object {
        private const val TAG = "BootReceiver"
    }
}
