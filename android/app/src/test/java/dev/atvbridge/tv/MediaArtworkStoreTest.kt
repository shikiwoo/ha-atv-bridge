package dev.atvbridge.tv

import dev.atvbridge.tv.model.MediaSnapshot
import dev.atvbridge.tv.model.MediaState
import dev.atvbridge.tv.state.ArtworkPublishPipeline
import dev.atvbridge.tv.state.BridgeStateStore
import dev.atvbridge.tv.state.MediaArtworkStore
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.runTest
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

    @OptIn(ExperimentalCoroutinesApi::class)
    @Test
    fun `pipeline publishes metadata only after valid bytes are stored`() = runTest {
        val artworkStore = MediaArtworkStore()
        val stateStore = BridgeStateStore()
        var publishedCount = 0
        var rejectedCount = 0
        val pipeline = ArtworkPublishPipeline(
            artworkStore = artworkStore,
            stateStore = stateStore,
            scope = this,
            onPublished = { publishedCount += 1 },
            onRejected = { rejectedCount += 1 },
        )

        val deferred = CompletableDeferred<ByteArray?>()
        val initial = pipeline.resolveOrSchedule(
            sourceKey = "track-1",
            identity = "id-1",
            contentType = "image/jpeg",
        ) {
            deferred.await()
        }
        assertNull(initial)
        stateStore.updateMedia(
            MediaSnapshot(
                state = MediaState.PLAYING,
                title = "Video 1",
                artworkHash = initial?.hash,
                artworkSize = initial?.bytes?.size,
                artworkMime = initial?.contentType,
            ),
            activeSessionCount = 1,
        )
        advanceUntilIdle()

        // While encoding is still in flight, playing/title is set with no artwork metadata.
        assertEquals(MediaState.PLAYING, stateStore.currentState().media.state)
        assertEquals("Video 1", stateStore.currentState().media.title)
        assertNull(stateStore.currentState().media.artworkHash)
        assertNull(stateStore.currentState().media.artworkSize)
        assertNull(stateStore.currentState().media.artworkMime)
        assertNull(artworkStore.current())

        // Complete encoding with valid JPEG bytes -> store updated BEFORE metadata emitted.
        val validJpeg = ByteArray(128) { idx ->
            when (idx) {
                0 -> 0xFF.toByte()
                1 -> 0xD8.toByte()
                126 -> 0xFF.toByte()
                127 -> 0xD9.toByte()
                else -> (idx and 0x7F).toByte()
            }
        }
        val expectedHash = MediaArtworkStore.computeShortSha256Hex(validJpeg)
        deferred.complete(validJpeg)
        advanceUntilIdle()

        assertEquals(1, publishedCount)
        assertEquals(0, rejectedCount)
        assertNotNull(artworkStore.current())
        assertEquals(expectedHash, artworkStore.current()!!.hash)
        assertEquals(expectedHash, stateStore.currentState().media.artworkHash)
        assertEquals(validJpeg.size, stateStore.currentState().media.artworkSize)
        assertEquals("image/jpeg", stateStore.currentState().media.artworkMime)

        // Truncated 68-bytes-short output on new track is rejected and never published.
        val truncDeferred = CompletableDeferred<ByteArray?>()
        assertNull(
            pipeline.resolveOrSchedule(
                sourceKey = "track-2",
                identity = "id-2",
                contentType = "image/jpeg",
            ) {
                truncDeferred.await()
            },
        )
        stateStore.updateMedia(
            MediaSnapshot(state = MediaState.PLAYING, title = "Video 2"),
            activeSessionCount = 1,
        )
        truncDeferred.complete(validJpeg.copyOf(validJpeg.size - 68))
        advanceUntilIdle()

        assertEquals(1, publishedCount)
        assertEquals(1, rejectedCount)
        assertNull(artworkStore.current())
        assertNull(stateStore.currentState().media.artworkHash)
        assertNull(stateStore.currentState().media.artworkSize)
        assertNull(stateStore.currentState().media.artworkMime)

        // Superseded encode for track-A is dropped once track-B is scheduled.
        val deferredA = CompletableDeferred<ByteArray?>()
        val deferredB = CompletableDeferred<ByteArray?>()
        pipeline.resolveOrSchedule("track-A", "id-A") { deferredA.await() }
        stateStore.updateMedia(
            MediaSnapshot(state = MediaState.PLAYING, title = "Video A"),
            activeSessionCount = 1,
        )
        pipeline.resolveOrSchedule("track-B", "id-B") { deferredB.await() }
        stateStore.updateMedia(
            MediaSnapshot(state = MediaState.PLAYING, title = "Video B"),
            activeSessionCount = 1,
        )
        val jpegB = ByteArray(96) { idx ->
            when (idx) {
                0 -> 0xFF.toByte()
                1 -> 0xD8.toByte()
                94 -> 0xFF.toByte()
                95 -> 0xD9.toByte()
                else -> ((idx + 17) and 0x7F).toByte()
            }
        }
        val hashB = MediaArtworkStore.computeShortSha256Hex(jpegB)
        deferredA.complete(validJpeg)
        deferredB.complete(jpegB)
        advanceUntilIdle()

        assertEquals(2, publishedCount)
        assertEquals(hashB, artworkStore.current()!!.hash)
        assertEquals(hashB, stateStore.currentState().media.artworkHash)
        assertEquals(jpegB.size, stateStore.currentState().media.artworkSize)
        assertEquals("image/jpeg", stateStore.currentState().media.artworkMime)
    }
}
