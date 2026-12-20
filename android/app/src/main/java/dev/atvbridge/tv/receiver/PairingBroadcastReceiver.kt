package dev.atvbridge.tv.receiver

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.util.Log
import dev.atvbridge.tv.BridgeApplication
import dev.atvbridge.tv.BridgeConstants

/**
 * Headless pairing trigger invoked via ADB:
 * `am broadcast -a dev.atvbridge.tv.ACTION_START_PAIRING -n dev.atvbridge.tv/.receiver.PairingBroadcastReceiver`
 *
 * Generates a fresh 6-digit single-use PIN (3-minute TTL) and logs it clearly under
 * tag `AtvBridgePairing` so headless/automated pairing works without touching the TV remote.
 */
class PairingBroadcastReceiver : BroadcastReceiver() {

    override fun onReceive(context: Context, intent: Intent?) {
        if (intent?.action != BridgeConstants.PAIR_ACTION) return
        val app = context.applicationContext as? BridgeApplication ?: return
        val pin = app.pairingManager.startPairing()
        Log.i(BridgeConstants.LOG_TAG_PAIRING, "Pairing PIN generated: $pin (valid for 180s)")
    }
}
