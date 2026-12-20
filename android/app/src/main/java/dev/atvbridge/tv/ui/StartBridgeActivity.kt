package dev.atvbridge.tv.ui

import android.app.Activity
import android.os.Bundle
import android.util.Log
import dev.atvbridge.tv.service.BridgeServerService

/**
 * Transparent no-display trampoline activity.
 *
 * If an aggressive OEM TV firmware blocks direct background
 * `am start-foreground-service -n dev.atvbridge.tv/.service.BridgeServerService`,
 * ADB can escalate to:
 * `am start -n dev.atvbridge.tv/.ui.StartBridgeActivity`
 *
 * Launching this invisible activity briefly grants the process foreground privilege,
 * letting it start `BridgeServerService` reliably before immediately calling `finish()`.
 */
class StartBridgeActivity : Activity() {

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val started = BridgeServerService.startSafely(this)
        Log.i(TAG, "Trampoline start BridgeServerService -> started=$started")
        finish()
    }

    companion object {
        private const val TAG = "StartBridgeActivity"
    }
}
