package dev.atvbridge.tv

import dev.atvbridge.tv.state.MediaArtworkStore
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Test

class MediaArtworkStoreTest {

    @Test
    fun `initial state is null`() {
        val store = MediaArtworkStore()
        assertNull(store.current())
    }

    @Test
    fun `update stores defensive copy with deterministic 16-hex sha256 hash`() {
        val store = MediaArtworkStore()
        val input = byteArrayOf(
            0xFF.toByte(),
            0xD8.toByte(),
            0x01,
            0x02,
            0x03,
            0xFF.toByte(),
            0xD9.toByte(),
        )
        val expectedHash = MediaArtworkStore.computeShortSha256Hex(input)

        val stored = store.update(input, contentType = "image/jpeg")
        assertNotNull(stored)
        // Mutating caller array must not affect stored bytes.
        input[0] = 0x00

        assertEquals(16, expectedHash.length)
        assertEquals(expectedHash, stored!!.hash)
        assertEquals("image/jpeg", stored.contentType)
        assertEquals(stored, store.current())
        assertArrayEquals(
            byteArrayOf(
                0xFF.toByte(),
                0xD8.toByte(),
                0x01,
                0x02,
                0x03,
                0xFF.toByte(),
                0xD9.toByte(),
            ),
            store.current()!!.bytes,
        )

        val validPng = byteArrayOf(
            0x89.toByte(), 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A,
            0x09, 0x08, 0x07, 0x06,
            0x00, 0x00, 0x00, 0x00, 0x49, 0x45, 0x4E, 0x44,
            0xAE.toByte(), 0x42, 0x60, 0x82.toByte(),
        )
        val updated = store.update(validPng, contentType = "image/png")
        assertNotNull(updated)
        assertNotEquals(stored.hash, updated!!.hash)
        assertEquals("image/png", store.current()!!.contentType)
    }

    @Test
    fun `update rejects truncated jpeg without replacing cached artwork`() {
        val store = MediaArtworkStore()
        val valid = byteArrayOf(
            0xFF.toByte(),
            0xD8.toByte(),
            0x01,
            0x02,
            0x03,
            0x04,
            0x05,
            0x06,
            0xFF.toByte(),
            0xD9.toByte(),
        )
        val stored = store.update(valid, contentType = "image/jpeg")
        assertNotNull(stored)

        val truncatedSixShort = valid.copyOf(valid.size - 6)
        assertNull(store.update(truncatedSixShort, contentType = "image/jpeg"))
        assertEquals(stored, store.current())
    }

    @Test
    fun `clear removes cached artwork`() {
        val store = MediaArtworkStore()
        val valid = byteArrayOf(0xFF.toByte(), 0xD8.toByte(), 0x01, 0xFF.toByte(), 0xD9.toByte())
        assertNotNull(store.update(valid))
        assertNotNull(store.current())

        store.clear()
        assertNull(store.current())
    }
}
