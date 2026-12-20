package dev.atvbridge.tv.state

import dev.atvbridge.tv.listener.ArtworkValidator
import java.security.MessageDigest
import java.util.concurrent.atomic.AtomicReference

/**
 * Immutable cached artwork image served by `GET /api/v1/artwork`.
 */
data class ArtworkData(
    val bytes: ByteArray,
    val contentType: String,
    val hash: String,
) {
    override fun equals(other: Any?): Boolean {
        if (this === other) return true
        if (other !is ArtworkData) return false
        return contentType == other.contentType &&
            hash == other.hash &&
            bytes.contentEquals(other.bytes)
    }

    override fun hashCode(): Int {
        var result = bytes.contentHashCode()
        result = 31 * result + contentType.hashCode()
        result = 31 * result + hash.hashCode()
        return result
    }
}

/**
 * Thread-safe, pure-JVM in-memory holder for the active media session's artwork bytes.
 */
class MediaArtworkStore {
    private val current = AtomicReference<ArtworkData?>(null)

    fun current(): ArtworkData? = current.get()

    fun update(bytes: ByteArray, contentType: String = "image/jpeg"): ArtworkData? {
        val copy = bytes.copyOf()
        if (!ArtworkValidator.isValidImageBytes(copy, contentType)) {
            return null
        }
        val data = ArtworkData(
            bytes = copy,
            contentType = contentType,
            hash = computeShortSha256Hex(copy),
        )
        current.set(data)
        return data
    }

    fun clear() {
        current.set(null)
    }

    companion object {
        const val HASH_HEX_LENGTH = 16

        fun computeShortSha256Hex(bytes: ByteArray): String {
            val digest = MessageDigest.getInstance("SHA-256").digest(bytes)
            val sb = StringBuilder(digest.size * 2)
            for (b in digest) {
                val v = b.toInt() and 0xFF
                sb.append(HEX_CHARS[v ushr 4])
                sb.append(HEX_CHARS[v and 0x0F])
            }
            return sb.substring(0, HASH_HEX_LENGTH)
        }

        private const val HEX_CHARS = "0123456789abcdef"
    }
}
