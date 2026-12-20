package dev.atvbridge.tv

import dev.atvbridge.tv.listener.ArtworkUriRules
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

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
}
