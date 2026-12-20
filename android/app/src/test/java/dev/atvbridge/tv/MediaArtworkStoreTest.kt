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
        val input = byteArrayOf(0xFF.toByte(), 0xD8.toByte(), 0x01, 0x02, 0x03)
        val expectedHash = MediaArtworkStore.computeShortSha256Hex(input)

        val stored = store.update(input, contentType = "image/jpeg")
        // Mutating caller array must not affect stored bytes.
        input[0] = 0x00

        assertEquals(16, expectedHash.length)
        assertEquals(expectedHash, stored.hash)
        assertEquals("image/jpeg", stored.contentType)
        assertEquals(stored, store.current())
        assertArrayEquals(
            byteArrayOf(0xFF.toByte(), 0xD8.toByte(), 0x01, 0x02, 0x03),
            store.current()!!.bytes,
        )

        val updated = store.update(byteArrayOf(9, 8, 7), contentType = "image/png")
        assertNotEquals(stored.hash, updated.hash)
        assertEquals("image/png", store.current()!!.contentType)
    }

    @Test
    fun `clear removes cached artwork`() {
        val store = MediaArtworkStore()
        store.update(byteArrayOf(1, 2, 3))
        assertNotNull(store.current())

        store.clear()
        assertNull(store.current())
    }
}
