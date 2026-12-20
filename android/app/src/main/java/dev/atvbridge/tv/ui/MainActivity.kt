package dev.atvbridge.tv.ui

import android.graphics.Color
import android.os.Bundle
import android.widget.Button
import android.widget.TextView
import android.widget.Toast
import androidx.appcompat.app.AppCompatActivity
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.lifecycleScope
import androidx.lifecycle.repeatOnLifecycle
import dev.atvbridge.tv.BridgeApplication
import dev.atvbridge.tv.BridgeConstants
import dev.atvbridge.tv.R
import dev.atvbridge.tv.model.AudioMonitorHealth
import dev.atvbridge.tv.model.ListenerHealth
import dev.atvbridge.tv.model.OverallHealth
import dev.atvbridge.tv.model.UsageStatsHealth
import dev.atvbridge.tv.security.PairingUiState
import dev.atvbridge.tv.service.BridgeServerService
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.net.Inet4Address
import java.net.NetworkInterface

/**
 * Simple D-pad navigable Android TV status and pairing screen.
 *
 * Observes `BridgeStateStore` and `PairingManager` using `repeatOnLifecycle(STARTED)` so UI
 * collection automatically pauses when the screen goes into the background.
 */
class MainActivity : AppCompatActivity() {

    private val bridgeApp: BridgeApplication
        get() = application as BridgeApplication

    private lateinit var badgeOverall: TextView
    private lateinit var txtEndpoint: TextView
    private lateinit var txtFingerprint: TextView
    private lateinit var txtPairedCount: TextView
    private lateinit var badgeServer: TextView
    private lateinit var badgeListener: TextView
    private lateinit var badgeAudio: TextView
    private lateinit var badgeUsage: TextView
    private lateinit var txtMediaSummary: TextView
    private lateinit var txtPairingStatus: TextView
    private lateinit var btnStartPairing: Button
    private lateinit var btnRevokeTokens: Button

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)

        badgeOverall = findViewById(R.id.badgeOverall)
        txtEndpoint = findViewById(R.id.txtEndpoint)
        txtFingerprint = findViewById(R.id.txtFingerprint)
        txtPairedCount = findViewById(R.id.txtPairedCount)
        badgeServer = findViewById(R.id.badgeServer)
        badgeListener = findViewById(R.id.badgeListener)
        badgeAudio = findViewById(R.id.badgeAudio)
        badgeUsage = findViewById(R.id.badgeUsage)
        txtMediaSummary = findViewById(R.id.txtMediaSummary)
        txtPairingStatus = findViewById(R.id.txtPairingStatus)
        btnStartPairing = findViewById(R.id.btnStartPairing)
        btnRevokeTokens = findViewById(R.id.btnRevokeTokens)

        btnStartPairing.setOnClickListener {
            bridgeApp.pairingManager.startPairing()
        }

        btnRevokeTokens.setOnClickListener {
            bridgeApp.pairingManager.revokeAllTokens()
            Toast.makeText(this, R.string.tokens_revoked_toast, Toast.LENGTH_SHORT).show()
        }

        // Start foreground service whenever user opens the app.
        BridgeServerService.startSafely(this)

        // Focus primary action for immediate D-pad navigation.
        btnStartPairing.requestFocus()

        loadStaticInfo()
        observeBridgeState()
    }

    private fun loadStaticInfo() {
        val ip = findLocalIpv4Address() ?: "0.0.0.0"
        txtEndpoint.text = "https://$ip:${BridgeConstants.DEFAULT_PORT}"

        lifecycleScope.launch {
            val shortFp = withContext(Dispatchers.IO) {
                try {
                    bridgeApp.tlsCertManager.loadOrCreate().shortFingerprint
                } catch (t: Throwable) {
                    "error"
                }
            }
            txtFingerprint.text = shortFp
        }
    }

    private fun observeBridgeState() {
        lifecycleScope.launch {
            repeatOnLifecycle(Lifecycle.State.STARTED) {
                launch {
                    bridgeApp.stateStore.serverRunning.collect { running ->
                        badgeServer.text = if (running) {
                            "${getString(R.string.label_server)}: running"
                        } else {
                            "${getString(R.string.label_server)}: stopped"
                        }
                        badgeServer.setTextColor(if (running) COLOR_OK else COLOR_ERR)
                    }
                }

                launch {
                    bridgeApp.stateStore.healthFlow.collect { health ->
                        val isHealthy = health.overall == OverallHealth.HEALTHY
                        badgeOverall.text = health.overall.uppercase()
                        badgeOverall.setTextColor(if (isHealthy) COLOR_OK else COLOR_WARN)

                        val nls = health.subsystems.notificationListener
                        badgeListener.text = "${getString(R.string.label_listener)}: $nls"
                        badgeListener.setTextColor(
                            when (nls) {
                                ListenerHealth.BOUND -> COLOR_OK
                                ListenerHealth.ENABLED_UNBOUND -> COLOR_WARN
                                else -> COLOR_ERR
                            },
                        )

                        val audio = health.subsystems.audioMonitor
                        badgeAudio.text = "${getString(R.string.label_audio)}: $audio"
                        badgeAudio.setTextColor(
                            if (audio == AudioMonitorHealth.ACTIVE) COLOR_OK else COLOR_ERR,
                        )

                        val usage = health.subsystems.usageStats
                        badgeUsage.text = "${getString(R.string.label_usage)}: $usage"
                        badgeUsage.setTextColor(
                            if (usage == UsageStatsHealth.GRANTED) COLOR_OK else COLOR_WARN,
                        )
                    }
                }

                launch {
                    bridgeApp.stateStore.stateFlow.collect { state ->
                        val media = state.media
                        val details = buildString {
                            append(media.state)
                            if (!media.appName.isNullOrBlank()) append(" • ${media.appName}")
                            if (!media.title.isNullOrBlank()) append(" — ${media.title}")
                            if (state.audioActive) {
                                append(" [audio: ${state.audioUsage ?: "active"}]")
                            }
                            if (!state.screenOn) append(" [screen off]")
                        }
                        txtMediaSummary.text = details
                    }
                }

                launch {
                    bridgeApp.pairingManager.uiState.collect { pairing ->
                        renderPairingState(pairing)
                    }
                }

                // 1-second ticker so the PIN TTL and lockout countdowns stay live on screen.
                launch {
                    while (isActive) {
                        bridgeApp.pairingManager.expireIfNeeded()
                        renderPairingState(bridgeApp.pairingManager.uiState.value)
                        delay(1_000L)
                    }
                }
            }
        }
    }

    private fun renderPairingState(pairing: PairingUiState) {
        txtPairedCount.text = pairing.pairedCount.toString()
        val now = System.currentTimeMillis()
        val lockoutRemaining = pairing.remainingLockoutSeconds(now)
        val pin = pairing.activePin
        val pinRemaining = pairing.remainingPinSeconds(now)

        when {
            lockoutRemaining > 0L -> {
                txtPairingStatus.text = getString(R.string.pin_locked_format, lockoutRemaining)
                txtPairingStatus.setTextColor(COLOR_ERR)
            }

            pin != null && pinRemaining > 0L -> {
                txtPairingStatus.text = getString(R.string.pin_active_format, pin, pinRemaining)
                txtPairingStatus.setTextColor(COLOR_ACCENT)
            }

            else -> {
                txtPairingStatus.text = getString(R.string.pin_idle_hint)
                txtPairingStatus.setTextColor(COLOR_MUTED)
            }
        }
    }

    private fun findLocalIpv4Address(): String? {
        return try {
            val interfaces = NetworkInterface.getNetworkInterfaces() ?: return null
            for (iface in interfaces) {
                if (!iface.isUp || iface.isLoopback) continue
                for (addr in iface.inetAddresses) {
                    if (addr is Inet4Address && !addr.isLoopbackAddress && !addr.isLinkLocalAddress) {
                        return addr.hostAddress
                    }
                }
            }
            null
        } catch (_: Throwable) {
            null
        }
    }

    companion object {
        private val COLOR_OK = Color.parseColor("#4ADE80")
        private val COLOR_WARN = Color.parseColor("#FBBF24")
        private val COLOR_ERR = Color.parseColor("#F87171")
        private val COLOR_ACCENT = Color.parseColor("#38BDF8")
        private val COLOR_MUTED = Color.parseColor("#94A3B8")
    }
}
