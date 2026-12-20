package dev.atvbridge.tv

import dev.atvbridge.tv.listener.ArtworkUriRules
import dev.atvbridge.tv.listener.ArtworkValidator
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.ByteArrayOutputStream
import java.io.OutputStream

class ArtworkExtractorTest {

    @Test
    fun `sanitizeRemoteArtworkUrl accepts http and https and rejects local or non-http schemes`() {
        assertEquals(
            "https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg",
            ArtworkUriRules.sanitizeRemoteArtworkUrl("  https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg  "),
        )
        assertEquals(
            "http://cdn.example.com/art.png",
            ArtworkUriRules.sanitizeRemoteArtworkUrl("http://cdn.example.com/art.png"),
        )

        assertNull(ArtworkUriRules.sanitizeRemoteArtworkUrl(null))
        assertNull(ArtworkUriRules.sanitizeRemoteArtworkUrl("   "))
        assertNull(ArtworkUriRules.sanitizeRemoteArtworkUrl("content://com.example.provider/art/1"))
        assertNull(ArtworkUriRules.sanitizeRemoteArtworkUrl("file:///sdcard/art.jpg"))
        assertNull(ArtworkUriRules.sanitizeRemoteArtworkUrl("android.resource://dev.atvbridge.tv/1"))
        assertNull(ArtworkUriRules.sanitizeRemoteArtworkUrl("http://localhost:8080/art.jpg"))
        assertNull(ArtworkUriRules.sanitizeRemoteArtworkUrl("http://127.0.0.1/art.jpg"))
        assertNull(ArtworkUriRules.sanitizeRemoteArtworkUrl("http://127.1.2.3/art.jpg"))
        assertNull(ArtworkUriRules.sanitizeRemoteArtworkUrl("http://0.0.0.0/art.jpg"))
        assertNull(ArtworkUriRules.sanitizeRemoteArtworkUrl("http://[::1]:8080/art.jpg"))
        assertNull(ArtworkUriRules.sanitizeRemoteArtworkUrl("https://"))
    }

    @Test
    fun `isContentOrResourceUri detects content and android resource schemes`() {
        assertTrue(ArtworkUriRules.isContentOrResourceUri("content://media/external/images/1"))
        assertTrue(ArtworkUriRules.isContentOrResourceUri("  CONTENT://provider/item"))
        assertTrue(ArtworkUriRules.isContentOrResourceUri("android.resource://pkg/drawable/art"))

        assertFalse(ArtworkUriRules.isContentOrResourceUri(null))
        assertFalse(ArtworkUriRules.isContentOrResourceUri(""))
        assertFalse(ArtworkUriRules.isContentOrResourceUri("https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg"))
        assertFalse(ArtworkUriRules.isContentOrResourceUri("file:///tmp/art.jpg"))
    }

    @Test
    fun `extractYouTubeThumbnailUrl handles YouTube and SmartTube packages and URI formats`() {
        val expected = "https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg"

        assertEquals(
            expected,
            ArtworkUriRules.extractYouTubeThumbnailUrl(
                "com.google.android.youtube.tv",
                null,
                "https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=42s",
            ),
        )
        assertEquals(
            expected,
            ArtworkUriRules.extractYouTubeThumbnailUrl(
                "com.google.android.youtube.tv",
                null,
                "https://youtu.be/dQw4w9WgXcQ?si=abc",
            ),
        )
        assertEquals(
            expected,
            ArtworkUriRules.extractYouTubeThumbnailUrl(
                "com.google.android.youtube.tv",
                null,
                "https://www.youtube.com/shorts/dQw4w9WgXcQ",
            ),
        )
        assertEquals(
            expected,
            ArtworkUriRules.extractYouTubeThumbnailUrl(
                "com.google.android.youtube.tv",
                null,
                "vnd.youtube:dQw4w9WgXcQ",
            ),
        )
        assertEquals(
            expected,
            ArtworkUriRules.extractYouTubeThumbnailUrl(
                "com.teamsmart.videomanager.tv",
                "dQw4w9WgXcQ",
                null,
            ),
        )
        assertEquals(
            expected,
            ArtworkUriRules.extractYouTubeThumbnailUrl(
                "org.smarttube.stable",
                "dQw4w9WgXcQ",
                null,
            ),
        )

        // Non-YouTube package ignored
        assertNull(
            ArtworkUriRules.extractYouTubeThumbnailUrl(
                "com.netflix.ninja",
                "dQw4w9WgXcQ",
                "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            ),
        )
        // Malformed IDs ignored
        assertNull(
            ArtworkUriRules.extractYouTubeThumbnailUrl(
                "com.google.android.youtube.tv",
                "too_short",
                null,
            ),
        )
        assertNull(
            ArtworkUriRules.extractYouTubeThumbnailUrl(
                "com.google.android.youtube.tv",
                "way_too_long_video_id_123",
                null,
            ),
        )
        assertNull(
            ArtworkUriRules.extractYouTubeThumbnailUrl(
                "com.google.android.youtube.tv",
                "bad!char$12",
                null,
            ),
        )
    }

    @Test
    fun `encoding a test bitmap produces valid JPEG ending in FF D9`() {
        // Android's compile-time android.jar omits java.awt/javax.imageio even though
        // the host JDK running pure-JVM unit tests includes them.
        val bufferedImageClass = Class.forName("java.awt.image.BufferedImage")
        val typeIntRgb = bufferedImageClass.getField("TYPE_INT_RGB").getInt(null)
        val image = bufferedImageClass
            .getConstructor(
                Int::class.javaPrimitiveType,
                Int::class.javaPrimitiveType,
                Int::class.javaPrimitiveType,
            )
            .newInstance(64, 64, typeIntRgb)
        val setRgb = bufferedImageClass.getMethod(
            "setRGB",
            Int::class.javaPrimitiveType,
            Int::class.javaPrimitiveType,
            Int::class.javaPrimitiveType,
        )
        for (y in 0 until 64) {
            for (x in 0 until 64) {
                val rgb = if ((x + y) % 8 < 4) 0x1478DC else 0xFFC828
                setRgb.invoke(image, x, y, rgb)
            }
        }

        val renderedImageClass = Class.forName("java.awt.image.RenderedImage")
        val writeMethod = Class.forName("javax.imageio.ImageIO").getMethod(
            "write",
            renderedImageClass,
            String::class.java,
            OutputStream::class.java,
        )

        val encoded = ArtworkValidator.encodeAndValidateJpeg(
            quality = 85,
            fallbackQuality = 65,
            maxBytes = 1 * 1024 * 1024,
        ) {
            ByteArrayOutputStream().use { out ->
                assertTrue(writeMethod.invoke(null, image, "jpg", out) as Boolean)
                out.flush()
                out.toByteArray()
            }
        }

        assertNotNull(encoded)
        val bytes = encoded!!
        assertTrue(bytes.size >= 4)
        assertEquals(0xFF.toByte(), bytes[0])
        assertEquals(0xD8.toByte(), bytes[1])
        assertEquals(0xFF.toByte(), bytes[bytes.size - 2])
        assertEquals(0xD9.toByte(), bytes[bytes.size - 1])
        assertTrue(ArtworkValidator.isValidJpeg(bytes))
        assertTrue(ArtworkValidator.isValidImageBytes(bytes, "image/jpeg"))
        assertTrue(ArtworkValidator.tailHex(bytes).endsWith("ffd9"))

        // 6-bytes-short truncated fixture must fail validation.
        val truncated = bytes.copyOf(bytes.size - 6)
        assertFalse(ArtworkValidator.isValidJpeg(truncated))
        assertFalse(ArtworkValidator.isValidImageBytes(truncated, "image/jpeg"))
    }

    @Test
    fun `validator checks PNG IEND and encodeAndValidateJpeg retries or rejects truncated output`() {
        val png = byteArrayOf(
            0x89.toByte(), 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A,
            0x01, 0x02, 0x03, 0x04,
            0x00, 0x00, 0x00, 0x00, 0x49, 0x45, 0x4E, 0x44,
            0xAE.toByte(), 0x42, 0x60, 0x82.toByte(),
        )
        assertTrue(ArtworkValidator.isValidPng(png))
        assertTrue(ArtworkValidator.isValidImageBytes(png, "image/png; charset=binary"))
        assertFalse(ArtworkValidator.isValidPng(png.copyOf(png.size - 6)))
        assertFalse(ArtworkValidator.isValidImageBytes(png, "text/html"))

        val validJpeg = byteArrayOf(0xFF.toByte(), 0xD8.toByte(), 0x01, 0x02, 0xFF.toByte(), 0xD9.toByte())
        val truncatedJpeg = byteArrayOf(0xFF.toByte(), 0xD8.toByte(), 0x01, 0x02, 0x03, 0x04)

        val retried = ArtworkValidator.encodeAndValidateJpeg(85, 65, 1024) { q ->
            if (q == 85) truncatedJpeg else validJpeg
        }
        assertNotNull(retried)
        assertTrue(ArtworkValidator.isValidJpeg(retried!!))

        val rejected = ArtworkValidator.encodeAndValidateJpeg(85, 65, 1024) {
            truncatedJpeg
        }
        assertNull(rejected)
    }
}
