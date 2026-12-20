package dev.atvbridge.tv.listener

import android.app.Notification
import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Canvas
import android.graphics.drawable.BitmapDrawable
import android.net.Uri
import android.os.Build
import android.util.Log
import java.io.ByteArrayOutputStream
import java.io.IOException
import java.net.URI

/**
 * Pure-JVM URI and YouTube thumbnail extraction rules (no Android framework types)
 * so unit tests can verify them directly without Robolectric.
 */
object ArtworkUriRules {
    private val YOUTUBE_ID_REGEX = Regex("^[A-Za-z0-9_-]{11}$")
    private val YOUTUBE_URI_PATTERNS = listOf(
        Regex("[?&]v=([A-Za-z0-9_-]{11})(?:[&#]|$)"),
        Regex("youtu\\.be/([A-Za-z0-9_-]{11})(?:[?&#/]|$)"),
        Regex("/shorts/([A-Za-z0-9_-]{11})(?:[?&#/]|$)"),
        Regex("/embed/([A-Za-z0-9_-]{11})(?:[?&#/]|$)"),
        Regex("/live/([A-Za-z0-9_-]{11})(?:[?&#/]|$)"),
        Regex("^vnd\\.youtube:(?://)?([A-Za-z0-9_-]{11})(?:[?&#/]|$)", RegexOption.IGNORE_CASE),
    )

    fun sanitizeRemoteArtworkUrl(raw: String?): String? {
        val trimmed = raw?.trim()?.takeIf { it.isNotEmpty() } ?: return null
        val uri = try {
            URI(trimmed)
        } catch (_: Exception) {
            return null
        }
        val scheme = uri.scheme?.lowercase() ?: return null
        if (scheme != "http" && scheme != "https") return null
        val host = uri.host?.trim()?.lowercase()?.takeIf { it.isNotEmpty() } ?: return null
        if (
            host == "localhost" ||
            host == "0.0.0.0" ||
            host == "::1" ||
            host == "[::1]" ||
            host == "127.0.0.1" ||
            host.startsWith("127.")
        ) {
            return null
        }
        return trimmed
    }

    fun isContentOrResourceUri(raw: String?): Boolean {
        val trimmed = raw?.trim()?.takeIf { it.isNotEmpty() } ?: return false
        val lower = trimmed.lowercase()
        return lower.startsWith("content://") || lower.startsWith("android.resource://")
    }

    fun extractYouTubeThumbnailUrl(
        packageName: String?,
        mediaId: String?,
        mediaUri: String?,
    ): String? {
        val pkg = packageName?.trim()?.lowercase() ?: return null
        val isYouTubePackage = pkg.contains("youtube") ||
            pkg.contains("smarttube") ||
            pkg == "com.teamsmart.videomanager.tv"
        if (!isYouTubePackage) return null

        val candidateUri = mediaUri?.trim()?.takeIf { it.isNotEmpty() }
        if (candidateUri != null) {
            for (pattern in YOUTUBE_URI_PATTERNS) {
                val match = pattern.find(candidateUri)
                if (match != null) {
                    val videoId = match.groupValues[1]
                    return "https://i.ytimg.com/vi/$videoId/hqdefault.jpg"
                }
            }
        }

        val candidateId = mediaId?.trim()?.takeIf { it.isNotEmpty() }
        if (candidateId != null && YOUTUBE_ID_REGEX.matches(candidateId)) {
            return "https://i.ytimg.com/vi/$candidateId/hqdefault.jpg"
        }

        return null
    }
}

/**
 * Pure-JVM image framing/end-marker validation and retry rules (no Android framework types)
 * so unit tests can verify them directly without Robolectric.
 */
object ArtworkValidator {
    private val JPEG_SOI = byteArrayOf(0xFF.toByte(), 0xD8.toByte())
    private val JPEG_EOI = byteArrayOf(0xFF.toByte(), 0xD9.toByte())
    private val PNG_SIG = byteArrayOf(
        0x89.toByte(),
        0x50.toByte(),
        0x4E.toByte(),
        0x47.toByte(),
        0x0D.toByte(),
        0x0A.toByte(),
        0x1A.toByte(),
        0x0A.toByte(),
    )
    private val PNG_IEND = byteArrayOf(
        0x00.toByte(),
        0x00.toByte(),
        0x00.toByte(),
        0x00.toByte(),
        0x49.toByte(),
        0x45.toByte(),
        0x4E.toByte(),
        0x44.toByte(),
        0xAE.toByte(),
        0x42.toByte(),
        0x60.toByte(),
        0x82.toByte(),
    )

    private const val HEX_CHARS = "0123456789abcdef"

    fun isValidJpeg(bytes: ByteArray): Boolean {
        if (bytes.size < 4) return false
        return startsWith(bytes, JPEG_SOI) && endsWith(bytes, JPEG_EOI)
    }

    fun isValidPng(bytes: ByteArray): Boolean {
        if (bytes.size < 20) return false
        return startsWith(bytes, PNG_SIG) && endsWith(bytes, PNG_IEND)
    }

    fun isValidImageBytes(bytes: ByteArray, contentType: String = "image/jpeg"): Boolean {
        if (bytes.isEmpty()) return false
        val normalized = contentType.substringBefore(';').trim().lowercase()
        return when (normalized) {
            "image/jpeg", "image/jpg" -> isValidJpeg(bytes)
            "image/png" -> isValidPng(bytes)
            else -> normalized.startsWith("image/")
        }
    }

    fun tailHex(bytes: ByteArray, count: Int = 4): String {
        val len = minOf(count, bytes.size)
        if (len <= 0) return ""
        val sb = StringBuilder(len * 2)
        for (i in (bytes.size - len) until bytes.size) {
            val v = bytes[i].toInt() and 0xFF
            sb.append(HEX_CHARS[v ushr 4])
            sb.append(HEX_CHARS[v and 0x0F])
        }
        return sb.toString()
    }

    fun encodeAndValidateJpeg(
        quality: Int,
        fallbackQuality: Int,
        maxBytes: Int,
        encode: (Int) -> ByteArray?,
    ): ByteArray? {
        val primary = encode(quality)
        if (primary != null && primary.size <= maxBytes && isValidJpeg(primary)) {
            return primary
        }
        val retry = encode(fallbackQuality) ?: return null
        return if (retry.size <= maxBytes && isValidJpeg(retry)) retry else null
    }

    private fun startsWith(bytes: ByteArray, prefix: ByteArray): Boolean {
        if (bytes.size < prefix.size) return false
        for (i in prefix.indices) {
            if (bytes[i] != prefix[i]) return false
        }
        return true
    }

    private fun endsWith(bytes: ByteArray, suffix: ByteArray): Boolean {
        if (bytes.size < suffix.size) return false
        val offset = bytes.size - suffix.size
        for (i in suffix.indices) {
            if (bytes[offset + i] != suffix[i]) return false
        }
        return true
    }
}

/**
 * Android bitmap/URI artwork extraction and bounded JPEG encoding helpers.
 */
object ArtworkExtractor {
    private const val TAG = "ArtworkExtractor"
    private const val MAX_JPEG_BYTES = 1 * 1024 * 1024
    private const val MAX_CONTENT_READ_BYTES = 4 * 1024 * 1024
    private const val FALLBACK_QUALITY = 65
    private const val MAX_DRAWABLE_DIMENSION = 512

    fun sanitizeRemoteArtworkUrl(raw: String?): String? =
        ArtworkUriRules.sanitizeRemoteArtworkUrl(raw)

    fun isContentOrResourceUri(raw: String?): Boolean =
        ArtworkUriRules.isContentOrResourceUri(raw)

    fun extractYouTubeThumbnailUrl(
        packageName: String?,
        mediaId: String?,
        mediaUri: String?,
    ): String? = ArtworkUriRules.extractYouTubeThumbnailUrl(packageName, mediaId, mediaUri)

    /**
     * Downscales and compresses [bitmap] to JPEG. Never recycles the caller's [bitmap].
     */
    fun encodeBitmapToJpeg(
        bitmap: Bitmap,
        maxDimension: Int = 1024,
        quality: Int = 85,
    ): ByteArray? {
        return try {
            if (bitmap.isRecycled || bitmap.width <= 0 || bitmap.height <= 0) {
                return null
            }

            val maxSide = maxOf(bitmap.width, bitmap.height)
            var scaled: Bitmap? = null
            val target = if (maxSide > maxDimension) {
                val ratio = maxDimension.toFloat() / maxSide.toFloat()
                val newW = (bitmap.width * ratio).toInt().coerceAtLeast(1)
                val newH = (bitmap.height * ratio).toInt().coerceAtLeast(1)
                scaled = Bitmap.createScaledBitmap(bitmap, newW, newH, true)
                scaled
            } else {
                bitmap
            }

            try {
                ArtworkValidator.encodeAndValidateJpeg(
                    quality = quality,
                    fallbackQuality = FALLBACK_QUALITY,
                    maxBytes = MAX_JPEG_BYTES,
                ) { q ->
                    compressJpeg(target, q)
                }
            } finally {
                if (scaled != null && scaled !== bitmap && !scaled.isRecycled) {
                    scaled.recycle()
                }
            }
        } catch (_: Throwable) {
            null
        }
    }

    /**
     * Opens a `content://` or `android.resource://` URI, reads bounded bytes, decodes with
     * downsampling, and encodes to JPEG.
     */
    fun loadContentUriAsJpeg(
        context: Context,
        uriString: String,
        maxDimension: Int = 1024,
        quality: Int = 85,
    ): ByteArray? {
        var decoded: Bitmap? = null
        return try {
            val uri = Uri.parse(uriString)
            val rawBytes = context.contentResolver.openInputStream(uri)?.use { stream ->
                readBoundedBytes(stream, MAX_CONTENT_READ_BYTES)
            } ?: return null

            val boundsOpts = BitmapFactory.Options().apply {
                inJustDecodeBounds = true
            }
            BitmapFactory.decodeByteArray(rawBytes, 0, rawBytes.size, boundsOpts)
            if (boundsOpts.outWidth <= 0 || boundsOpts.outHeight <= 0) {
                return null
            }

            var inSampleSize = 1
            while (
                (boundsOpts.outWidth / inSampleSize) > maxDimension * 2 ||
                (boundsOpts.outHeight / inSampleSize) > maxDimension * 2
            ) {
                inSampleSize *= 2
            }

            val decodeOpts = BitmapFactory.Options().apply {
                this.inSampleSize = inSampleSize
            }
            decoded = BitmapFactory.decodeByteArray(rawBytes, 0, rawBytes.size, decodeOpts)
                ?: return null
            encodeBitmapToJpeg(decoded, maxDimension = maxDimension, quality = quality)
        } catch (_: SecurityException) {
            null
        } catch (_: IOException) {
            null
        } catch (_: Throwable) {
            null
        } finally {
            if (decoded != null && !decoded.isRecycled) {
                decoded.recycle()
            }
        }
    }

    /**
     * Extracts a bitmap from a [Notification]'s large icon or `EXTRA_PICTURE`.
     * Caller should copy the returned bitmap before recycling or crossing threads.
     */
    @Suppress("DEPRECATION")
    fun extractNotificationBitmap(context: Context, notification: Notification): Bitmap? {
        return try {
            val largeIcon = notification.getLargeIcon()
            if (largeIcon != null) {
                val drawable = largeIcon.loadDrawable(context)
                if (drawable is BitmapDrawable) {
                    val bmp = drawable.bitmap
                    if (bmp != null && !bmp.isRecycled && bmp.width > 0 && bmp.height > 0) {
                        return bmp
                    }
                } else if (drawable != null) {
                    val w = drawable.intrinsicWidth.takeIf { it > 0 } ?: MAX_DRAWABLE_DIMENSION
                    val h = drawable.intrinsicHeight.takeIf { it > 0 } ?: MAX_DRAWABLE_DIMENSION
                    val maxSide = maxOf(w, h)
                    val ratio = if (maxSide > MAX_DRAWABLE_DIMENSION) {
                        MAX_DRAWABLE_DIMENSION.toFloat() / maxSide.toFloat()
                    } else {
                        1f
                    }
                    val targetW = (w * ratio).toInt().coerceAtLeast(1)
                    val targetH = (h * ratio).toInt().coerceAtLeast(1)
                    val bmp = Bitmap.createBitmap(targetW, targetH, Bitmap.Config.ARGB_8888)
                    val canvas = Canvas(bmp)
                    drawable.setBounds(0, 0, targetW, targetH)
                    drawable.draw(canvas)
                    return bmp
                }
            }

            val extras = notification.extras ?: return null
            val picture: Bitmap? = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                extras.getParcelable(Notification.EXTRA_PICTURE, Bitmap::class.java)
            } else {
                extras.getParcelable(Notification.EXTRA_PICTURE)
            }
            picture?.takeIf { !it.isRecycled && it.width > 0 && it.height > 0 }
        } catch (_: Throwable) {
            null
        }
    }

    private fun compressJpeg(bitmap: Bitmap, quality: Int): ByteArray? {
        val primary = compressBitmapOnce(bitmap, quality)
        if (primary != null && ArtworkValidator.isValidJpeg(primary)) {
            return primary
        }
        if (primary != null) {
            Log.w(
                TAG,
                "Compressed JPEG missing SOI/EOI (size=${primary.size}, tail=${ArtworkValidator.tailHex(primary)}); retrying from software ARGB_8888 copy",
            )
        }
        val softwareCopy = try {
            bitmap.copy(Bitmap.Config.ARGB_8888, false)
        } catch (_: Throwable) {
            null
        } ?: return null
        return try {
            val retried = compressBitmapOnce(softwareCopy, quality) ?: return null
            if (ArtworkValidator.isValidJpeg(retried)) {
                retried
            } else {
                Log.w(
                    TAG,
                    "Re-encoded JPEG still invalid (size=${retried.size}, tail=${ArtworkValidator.tailHex(retried)}); dropping",
                )
                null
            }
        } finally {
            if (!softwareCopy.isRecycled) {
                softwareCopy.recycle()
            }
        }
    }

    private fun compressBitmapOnce(bitmap: Bitmap, quality: Int): ByteArray? {
        return ByteArrayOutputStream().use { out ->
            if (bitmap.compress(Bitmap.CompressFormat.JPEG, quality, out)) {
                out.flush()
                out.toByteArray()
            } else {
                null
            }
        }
    }

    private fun readBoundedBytes(stream: java.io.InputStream, maxBytes: Int): ByteArray? {
        val out = ByteArrayOutputStream()
        val buffer = ByteArray(8192)
        var total = 0
        while (true) {
            val read = stream.read(buffer)
            if (read == -1) break
            total += read
            if (total > maxBytes) return null
            out.write(buffer, 0, read)
        }
        return out.toByteArray().takeIf { it.isNotEmpty() }
    }
}
