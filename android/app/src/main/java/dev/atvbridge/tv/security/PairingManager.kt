package dev.atvbridge.tv.security

import android.content.Context
import android.content.SharedPreferences
import android.util.Log
import androidx.security.crypto.EncryptedSharedPreferences
import androidx.security.crypto.MasterKey
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.serialization.Serializable
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import java.nio.charset.StandardCharsets
import java.security.MessageDigest
import java.security.SecureRandom

/**
 * Abstraction over paired token hash persistence so [PairingManager] can be unit tested
 * purely on the JVM without Android `Context` or `EncryptedSharedPreferences`.
 */
interface TokenStorage {
    fun loadTokenHashes(): Set<String>
    fun saveTokenHashes(hashes: Set<String>)
}

/**
 * Android storage backed by [EncryptedSharedPreferences] (with safe fallback to app-private
 * SharedPreferences if AndroidKeyStore is broken on the TV firmware).
 * Only SHA-256 hashes of bearer tokens are persisted — never raw secrets.
 */
class AndroidTokenStorage(context: Context) : TokenStorage {
    private val prefs: SharedPreferences = openSecurePrefs(context.applicationContext)

    override fun loadTokenHashes(): Set<String> {
        val raw = prefs.getString(KEY_TOKEN_HASHES, null) ?: return emptySet()
        return try {
            val parsed = storageJson.decodeFromString<StoredTokens>(raw)
            parsed.hashes.toSet()
        } catch (t: Throwable) {
            Log.w(TAG, "Failed to parse stored token hashes; treating as empty", t)
            emptySet()
        }
    }

    override fun saveTokenHashes(hashes: Set<String>) {
        val encoded = storageJson.encodeToString(StoredTokens(hashes.toList()))
        prefs.edit().putString(KEY_TOKEN_HASHES, encoded).apply()
    }

    private fun openSecurePrefs(context: Context): SharedPreferences {
        return try {
            val masterKey = MasterKey.Builder(context)
                .setKeyScheme(MasterKey.KeyScheme.AES256_GCM)
                .build()
            EncryptedSharedPreferences.create(
                context,
                PREFS_NAME,
                masterKey,
                EncryptedSharedPreferences.PrefKeyEncryptionScheme.AES256_SIV,
                EncryptedSharedPreferences.PrefValueEncryptionScheme.AES256_GCM,
            )
        } catch (t: Throwable) {
            Log.w(TAG, "EncryptedSharedPreferences unavailable; falling back to private prefs", t)
            context.getSharedPreferences(PREFS_NAME_FALLBACK, Context.MODE_PRIVATE)
        }
    }

    @Serializable
    private data class StoredTokens(val hashes: List<String>)

    companion object {
        private const val TAG = "AndroidTokenStorage"
        private const val PREFS_NAME = "atv_bridge_tokens_secure"
        private const val PREFS_NAME_FALLBACK = "atv_bridge_tokens_private"
        private const val KEY_TOKEN_HASHES = "token_hashes_json"
        private val storageJson = Json { ignoreUnknownKeys = true }
    }
}

/** UI-facing pairing snapshot observed by `MainActivity`. */
data class PairingUiState(
    val activePin: String? = null,
    val expiresAtMs: Long? = null,
    val lockoutUntilMs: Long? = null,
    val failedAttempts: Int = 0,
    val pairedCount: Int = 0,
) {
    fun remainingPinSeconds(nowMs: Long): Long {
        val exp = expiresAtMs ?: return 0L
        return ((exp - nowMs) / 1000L).coerceAtLeast(0L)
    }

    fun remainingLockoutSeconds(nowMs: Long): Long {
        val lock = lockoutUntilMs ?: return 0L
        return ((lock - nowMs) / 1000L).coerceAtLeast(0L)
    }
}

/** Outcome of `POST /api/v1/pair`. */
sealed class PairAttemptResult {
    data class Success(val token: String) : PairAttemptResult()
    data class BadRequest(val message: String) : PairAttemptResult()
    data class InvalidPin(val message: String) : PairAttemptResult()
    data class RateLimited(val retryAfterSeconds: Long, val message: String) : PairAttemptResult()
}

/**
 * Manages single-use 6-digit pairing PINs, brute-force lockout, and SHA-256 hashed
 * 256-bit bearer tokens matching `protocol/SPEC.md` §3.2.
 *
 * Security invariants:
 * - PIN: 6 decimal digits via [SecureRandom], 3-minute TTL, single-use.
 * - Lockout: 5 consecutive failed attempts lock pairing for 60 seconds (`429 rate_limited`).
 * - Tokens: 256-bit random lowercase hex; only SHA-256 hashes are stored on disk.
 * - Comparisons use constant-time [MessageDigest.isEqual].
 */
class PairingManager(
    private val storage: TokenStorage,
    private val clockMs: () -> Long = { System.currentTimeMillis() },
    private val secureRandom: SecureRandom = SecureRandom(),
) {
    private val lock = Any()
    private val tokenHashes: MutableSet<String> = storage.loadTokenHashes().toMutableSet()

    private var activePin: String? = null
    private var pinExpiresAtMs: Long? = null
    private var failedAttempts: Int = 0
    private var lockoutUntilMs: Long? = null

    private val _uiState = MutableStateFlow(
        PairingUiState(pairedCount = tokenHashes.size),
    )
    val uiState: StateFlow<PairingUiState> = _uiState.asStateFlow()

    private val _hasPairedClients = MutableStateFlow(tokenHashes.isNotEmpty())
    val hasPairedClientsFlow: StateFlow<Boolean> = _hasPairedClients.asStateFlow()

    /** Emitted whenever all tokens are revoked so active WebSockets can be closed with 4001. */
    private val _tokensRevoked = MutableSharedFlow<Unit>(extraBufferCapacity = 4)
    val tokensRevokedFlow: SharedFlow<Unit> = _tokensRevoked.asSharedFlow()

    fun hasPairedClients(): Boolean = synchronized(lock) { tokenHashes.isNotEmpty() }

    fun pairedClientCount(): Int = synchronized(lock) { tokenHashes.size }

    /**
     * Generates a fresh 6-digit single-use pairing PIN valid for 3 minutes.
     * Clears any previous PIN (and resets expired lockout state if elapsed).
     */
    fun startPairing(): String = synchronized(lock) {
        val now = clockMs()
        val lockedUntil = lockoutUntilMs
        if (lockedUntil != null && now >= lockedUntil) {
            lockoutUntilMs = null
            failedAttempts = 0
        }

        val pinInt = secureRandom.nextInt(1_000_000)
        val pin = pinInt.toString().padStart(PIN_LENGTH, '0')
        activePin = pin
        pinExpiresAtMs = now + PIN_TTL_MS
        publishStateLocked()
        return pin
    }

    /** Clears the current active PIN without changing stored tokens. */
    fun cancelPairing() = synchronized(lock) {
        activePin = null
        pinExpiresAtMs = null
        publishStateLocked()
    }

    /**
     * Attempts to exchange a submitted PIN for a new persistent 256-bit bearer token.
     */
    fun attemptPair(
        submittedPin: String,
        @Suppress("UNUSED_PARAMETER") haInstanceId: String,
        @Suppress("UNUSED_PARAMETER") clientName: String,
    ): PairAttemptResult = synchronized(lock) {
        val now = clockMs()

        // 1. Check active rate-limit lockout first.
        val lockedUntil = lockoutUntilMs
        if (lockedUntil != null) {
            if (now < lockedUntil) {
                val retryAfter = ((lockedUntil - now) + 999L) / 1000L
                return PairAttemptResult.RateLimited(
                    retryAfterSeconds = retryAfter,
                    message = "Too many failed pairing attempts; retry in ${retryAfter}s",
                )
            } else {
                lockoutUntilMs = null
                failedAttempts = 0
            }
        }

        // 2. Validate PIN format (strictly 6 ASCII digits).
        if (!PIN_REGEX.matches(submittedPin)) {
            return PairAttemptResult.BadRequest("PIN must be exactly 6 digits")
        }

        // 3. Check whether an unexpired PIN exists.
        val currentPin = activePin
        val expiresAt = pinExpiresAtMs
        if (currentPin == null || expiresAt == null || now > expiresAt) {
            activePin = null
            pinExpiresAtMs = null
            recordFailureLocked(now)
            return PairAttemptResult.InvalidPin("No active pairing PIN or PIN expired")
        }

        // 4. Constant-time PIN comparison.
        val expectedBytes = currentPin.toByteArray(StandardCharsets.UTF_8)
        val actualBytes = submittedPin.toByteArray(StandardCharsets.UTF_8)
        if (!MessageDigest.isEqual(expectedBytes, actualBytes)) {
            val lockedNow = recordFailureLocked(now)
            return if (lockedNow) {
                PairAttemptResult.RateLimited(
                    retryAfterSeconds = LOCKOUT_DURATION_MS / 1000L,
                    message = "Too many failed pairing attempts; locked for 60s",
                )
            } else {
                PairAttemptResult.InvalidPin("Invalid pairing PIN")
            }
        }

        // 5. Success: consume PIN (single-use), reset failure counter, issue 256-bit token.
        activePin = null
        pinExpiresAtMs = null
        failedAttempts = 0
        lockoutUntilMs = null

        val rawTokenBytes = ByteArray(TOKEN_BYTES).also { secureRandom.nextBytes(it) }
        val rawToken = rawTokenBytes.toHexString()
        val tokenHash = sha256Hex(rawToken)
        tokenHashes.add(tokenHash)
        storage.saveTokenHashes(tokenHashes.toSet())

        publishStateLocked()
        return PairAttemptResult.Success(rawToken)
    }

    /** Verifies a raw bearer token against stored SHA-256 hashes in constant time. */
    fun verifyToken(rawToken: String): Boolean {
        if (rawToken.isBlank()) return false
        val candidateBytes = sha256Hex(rawToken).toByteArray(StandardCharsets.UTF_8)
        return synchronized(lock) {
            var matched = false
            // Iterate through all hashes to avoid short-circuit timing leaks.
            for (stored in tokenHashes) {
                val storedBytes = stored.toByteArray(StandardCharsets.UTF_8)
                if (MessageDigest.isEqual(candidateBytes, storedBytes)) {
                    matched = true
                }
            }
            matched
        }
    }

    /** Revokes all paired client tokens and triggers active WebSocket disconnects. */
    fun revokeAllTokens() {
        synchronized(lock) {
            tokenHashes.clear()
            storage.saveTokenHashes(emptySet())
            publishStateLocked()
        }
        _tokensRevoked.tryEmit(Unit)
    }

    /** Refreshes `uiState` (e.g. if a PIN or lockout expired while UI stayed open). */
    fun expireIfNeeded() = synchronized(lock) {
        val now = clockMs()
        var changed = false
        val exp = pinExpiresAtMs
        if (activePin != null && exp != null && now > exp) {
            activePin = null
            pinExpiresAtMs = null
            changed = true
        }
        val lockUntil = lockoutUntilMs
        if (lockUntil != null && now >= lockUntil) {
            lockoutUntilMs = null
            failedAttempts = 0
            changed = true
        }
        if (changed) {
            publishStateLocked()
        }
    }

    private fun recordFailureLocked(nowMs: Long): Boolean {
        failedAttempts += 1
        val lockedNow = if (failedAttempts >= MAX_FAILED_ATTEMPTS) {
            lockoutUntilMs = nowMs + LOCKOUT_DURATION_MS
            true
        } else {
            false
        }
        publishStateLocked()
        return lockedNow
    }

    private fun publishStateLocked() {
        _uiState.value = PairingUiState(
            activePin = activePin,
            expiresAtMs = pinExpiresAtMs,
            lockoutUntilMs = lockoutUntilMs,
            failedAttempts = failedAttempts,
            pairedCount = tokenHashes.size,
        )
        _hasPairedClients.value = tokenHashes.isNotEmpty()
    }

    companion object {
        const val PIN_LENGTH = 6
        const val PIN_TTL_MS = 3L * 60L * 1000L // 3 minutes
        const val MAX_FAILED_ATTEMPTS = 5
        const val LOCKOUT_DURATION_MS = 60L * 1000L // 60 seconds
        private const val TOKEN_BYTES = 32 // 256 bits
        private val PIN_REGEX = Regex("^\\d{6}$")
        private const val HEX_CHARS = "0123456789abcdef"

        fun sha256Hex(value: String): String {
            val digest = MessageDigest.getInstance("SHA-256")
                .digest(value.toByteArray(StandardCharsets.UTF_8))
            return digest.toHexString()
        }

        private fun ByteArray.toHexString(): String = buildString(size * 2) {
            for (b in this@toHexString) {
                val i = b.toInt() and 0xFF
                append(HEX_CHARS[i ushr 4])
                append(HEX_CHARS[i and 0x0F])
            }
        }
    }
}
