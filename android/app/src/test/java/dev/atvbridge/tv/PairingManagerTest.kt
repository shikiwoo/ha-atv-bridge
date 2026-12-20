package dev.atvbridge.tv

import dev.atvbridge.tv.security.PairAttemptResult
import dev.atvbridge.tv.security.PairingManager
import dev.atvbridge.tv.security.TokenStorage
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class PairingManagerTest {

    private class InMemoryTokenStorage : TokenStorage {
        var hashes: Set<String> = emptySet()

        override fun loadTokenHashes(): Set<String> = hashes

        override fun saveTokenHashes(hashes: Set<String>) {
            this.hashes = hashes
        }
    }

    @Test
    fun `successful pairing issues 256-bit hex token and stores only its sha256 hash`() {
        val storage = InMemoryTokenStorage()
        var now = 1_000_000L
        val manager = PairingManager(storage = storage, clockMs = { now })

        val pin = manager.startPairing()
        assertTrue(pin.matches(Regex("^\\d{6}$")))

        val result = manager.attemptPair(pin, "ha-main-01", "Home Assistant")
        assertTrue(result is PairAttemptResult.Success)
        val token = (result as PairAttemptResult.Success).token

        // 256-bit random token -> 64 lowercase hex chars
        assertTrue(token.matches(Regex("^[0-9a-f]{64}$")))
        assertTrue(manager.verifyToken(token))
        assertTrue(manager.hasPairedClients())

        // Raw token must NEVER be persisted; only SHA-256 hash is stored
        assertFalse(token in storage.hashes)
        assertTrue(PairingManager.sha256Hex(token) in storage.hashes)
    }

    @Test
    fun `pin is single-use and cannot be replayed`() {
        val storage = InMemoryTokenStorage()
        val manager = PairingManager(storage = storage, clockMs = { 10_000L })
        val pin = manager.startPairing()

        val first = manager.attemptPair(pin, "ha-1", "HA")
        assertTrue(first is PairAttemptResult.Success)

        val second = manager.attemptPair(pin, "ha-2", "HA")
        assertTrue(second is PairAttemptResult.InvalidPin)
    }

    @Test
    fun `pin expires after 3 minutes`() {
        val storage = InMemoryTokenStorage()
        var now = 0L
        val manager = PairingManager(storage = storage, clockMs = { now })
        val pin = manager.startPairing()

        now = PairingManager.PIN_TTL_MS + 1L
        val result = manager.attemptPair(pin, "ha-1", "HA")
        assertTrue(result is PairAttemptResult.InvalidPin)
    }

    @Test
    fun `five failed attempts trigger 60 second lockout`() {
        val storage = InMemoryTokenStorage()
        var now = 5_000L
        val manager = PairingManager(storage = storage, clockMs = { now })
        val pin = manager.startPairing()
        val wrongPin = if (pin == "000000") "999999" else "000000"

        repeat(4) {
            val res = manager.attemptPair(wrongPin, "ha-1", "HA")
            assertTrue("Expected InvalidPin on attempt ${it + 1}", res is PairAttemptResult.InvalidPin)
        }

        // 5th failure locks out
        val fifth = manager.attemptPair(wrongPin, "ha-1", "HA")
        assertTrue(fifth is PairAttemptResult.RateLimited)

        // Even the correct PIN is rejected while locked out
        val duringLockout = manager.attemptPair(pin, "ha-1", "HA")
        assertTrue(duringLockout is PairAttemptResult.RateLimited)

        // After 60 seconds, lockout expires and pairing works again
        now += PairingManager.LOCKOUT_DURATION_MS
        val afterLockout = manager.attemptPair(pin, "ha-1", "HA")
        assertTrue(afterLockout is PairAttemptResult.Success)
    }

    @Test
    fun `malformed pin returns BadRequest`() {
        val manager = PairingManager(storage = InMemoryTokenStorage(), clockMs = { 0L })
        manager.startPairing()

        assertTrue(manager.attemptPair("12345", "ha-1", "HA") is PairAttemptResult.BadRequest)
        assertTrue(manager.attemptPair("abcdef", "ha-1", "HA") is PairAttemptResult.BadRequest)
        assertTrue(manager.attemptPair("", "ha-1", "HA") is PairAttemptResult.BadRequest)
    }

    @Test
    fun `revokeAllTokens invalidates stored tokens and clears storage`() {
        val storage = InMemoryTokenStorage()
        val manager = PairingManager(storage = storage, clockMs = { 0L })
        val pin = manager.startPairing()
        val token = (manager.attemptPair(pin, "ha-1", "HA") as PairAttemptResult.Success).token

        assertTrue(manager.verifyToken(token))
        assertEquals(1, manager.pairedClientCount())

        manager.revokeAllTokens()

        assertFalse(manager.verifyToken(token))
        assertFalse(manager.hasPairedClients())
        assertEquals(0, manager.pairedClientCount())
        assertTrue(storage.hashes.isEmpty())
    }
}
