package dev.atvbridge.tv.server

import android.content.Context
import android.net.nsd.NsdManager
import android.net.nsd.NsdServiceInfo
import android.net.wifi.WifiManager
import android.util.Log
import dev.atvbridge.tv.BridgeConstants

/**
 * Publishes the bridge over mDNS / DNS-SD (`_ha-atv-bridge._tcp.`) using Android's
 * [NsdManager] so Home Assistant discovers the TV automatically on the LAN.
 *
 * TXT records follow `protocol/SPEC.md` §2 exactly:
 * `id`, `model`, `app_ver`, `proto`, `fp`, `paired`.
 */
class NsdAdvertiser(
    context: Context,
    private val deviceId: String,
    private val sanitizedModel: String,
    private val certFingerprintHex: String,
    private val port: Int = BridgeConstants.DEFAULT_PORT,
) {
    private val nsdManager = context.applicationContext.getSystemService(NsdManager::class.java)
    private val wifiManager = context.applicationContext.getSystemService(WifiManager::class.java)

    private var multicastLock: WifiManager.MulticastLock? = null
    private var activeListener: NsdManager.RegistrationListener? = null
    private var currentPaired: Boolean? = null

    @Synchronized
    fun start(paired: Boolean) {
        if (activeListener != null && currentPaired == paired) {
            return
        }
        stop()
        currentPaired = paired

        acquireMulticastLock()

        val serviceInfo = NsdServiceInfo().apply {
            serviceName = "${BridgeConstants.MDNS_SERVICE_NAME_PREFIX}-${deviceId.take(8)}"
            serviceType = BridgeConstants.MDNS_SERVICE_TYPE_ANDROID
            this.port = this@NsdAdvertiser.port
            setAttribute("id", deviceId)
            setAttribute("model", sanitizedModel)
            setAttribute("app_ver", BridgeConstants.APP_VERSION)
            setAttribute("proto", BridgeConstants.PROTO_VERSION.toString())
            setAttribute("fp", certFingerprintHex)
            setAttribute("paired", if (paired) "1" else "0")
        }

        val listener = object : NsdManager.RegistrationListener {
            override fun onServiceRegistered(info: NsdServiceInfo) {
                Log.i(TAG, "mDNS registered as '${info.serviceName}' (paired=$paired)")
            }

            override fun onRegistrationFailed(info: NsdServiceInfo, errorCode: Int) {
                Log.w(TAG, "mDNS registration failed (errorCode=$errorCode)")
            }

            override fun onServiceUnregistered(info: NsdServiceInfo) {
                Log.i(TAG, "mDNS unregistered '${info.serviceName}'")
            }

            override fun onUnregistrationFailed(info: NsdServiceInfo, errorCode: Int) {
                Log.w(TAG, "mDNS unregistration failed (errorCode=$errorCode)")
            }
        }

        try {
            nsdManager?.registerService(serviceInfo, NsdManager.PROTOCOL_DNS_SD, listener)
            activeListener = listener
        } catch (t: Throwable) {
            Log.w(TAG, "Failed to register mDNS service", t)
            releaseMulticastLock()
        }
    }

    /** Re-registers the mDNS record whenever paired state flips (`0` <-> `1`). */
    @Synchronized
    fun updatePaired(paired: Boolean) {
        if (currentPaired == paired && activeListener != null) return
        start(paired)
    }

    @Synchronized
    fun stop() {
        val listener = activeListener
        activeListener = null
        currentPaired = null
        if (listener != null) {
            try {
                nsdManager?.unregisterService(listener)
            } catch (t: Throwable) {
                Log.w(TAG, "Error unregistering mDNS service", t)
            }
        }
        releaseMulticastLock()
    }

    private fun acquireMulticastLock() {
        try {
            if (multicastLock == null) {
                multicastLock = wifiManager?.createMulticastLock("ha-atv-bridge-mdns")?.apply {
                    setReferenceCounted(false)
                }
            }
            if (multicastLock?.isHeld == false) {
                multicastLock?.acquire()
            }
        } catch (t: Throwable) {
            Log.w(TAG, "Could not acquire MulticastLock", t)
        }
    }

    private fun releaseMulticastLock() {
        try {
            if (multicastLock?.isHeld == true) {
                multicastLock?.release()
            }
        } catch (t: Throwable) {
            Log.w(TAG, "Could not release MulticastLock", t)
        }
    }

    companion object {
        private const val TAG = "NsdAdvertiser"
    }
}
