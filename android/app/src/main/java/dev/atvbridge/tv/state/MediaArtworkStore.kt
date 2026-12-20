package dev.atvbridge.tv.state

import dev.atvbridge.tv.listener.ArtworkValidator
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import java.security.MessageDigest
import java.util.concurrent.atomic.AtomicLong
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

/**
 * Coordinates atomic two-phase artwork publishing so `state_update` metadata
 * (`artwork_hash`, `artwork_size`, `artwork_mime`) is only emitted *after*
 * complete, validated image bytes have been stored in [artworkStore].
 */
class ArtworkPublishPipeline(
    private val artworkStore: MediaArtworkStore,
    private val stateStore: BridgeStateStore,
    private val scope: CoroutineScope,
    private val onPublished: ((ArtworkData) -> Unit)? = null,
    private val onRejected: ((ByteArray) -> Unit)? = null,
) {
    private val generation = AtomicLong(0L)

    @Volatile
    private var activeJob: Job? = null

    @Volatile
    private var lastSourceKey: String? = null

    @Volatile
    private var lastIdentity: String? = null

    @Volatile
    private var lastHash: String? = null

    @Volatile
    private var pendingSourceKey: String? = null

    fun hasPendingWork(): Boolean = pendingSourceKey != null && activeJob?.isActive == true

    fun clear() {
        generation.incrementAndGet()
        activeJob?.cancel()
        activeJob = null
        lastSourceKey = null
        lastIdentity = null
        lastHash = null
        pendingSourceKey = null
        artworkStore.clear()
    }

    fun resolveOrSchedule(
        sourceKey: String?,
        identity: String,
        contentType: String = "image/jpeg",
        encode: suspend () -> ByteArray?,
    ): ArtworkData? {
        if (sourceKey == null) {
            clear()
            return null
        }

        val current = artworkStore.current()
        val cachedHash = lastHash
        val sameIdentity = identity == lastIdentity &&
            cachedHash != null &&
            current != null &&
            current.hash == cachedHash

        if (sourceKey == lastSourceKey && sameIdentity) {
            return current
        }

        if (sourceKey == pendingSourceKey && activeJob?.isActive == true) {
            return if (sameIdentity) current else null
        }

        if (!sameIdentity) {
            artworkStore.clear()
            lastSourceKey = null
            lastIdentity = null
            lastHash = null
        }

        pendingSourceKey = sourceKey
        val gen = generation.incrementAndGet()
        activeJob?.cancel()
        activeJob = scope.launch {
            val encoded = encode()

            if (generation.get() != gen) {
                return@launch
            }

            if (encoded == null) {
                pendingSourceKey = null
                return@launch
            }

            val entry = artworkStore.update(encoded, contentType)
            if (entry != null) {
                if (generation.get() != gen) {
                    return@launch
                }
                lastSourceKey = sourceKey
                lastIdentity = identity
                lastHash = entry.hash
                pendingSourceKey = null
                stateStore.updateMediaArtwork(
                    artworkHash = entry.hash,
                    artworkSize = entry.bytes.size,
                    artworkMime = entry.contentType,
                )
                onPublished?.invoke(entry)
            } else {
                pendingSourceKey = null
                onRejected?.invoke(encoded)
            }
        }

        return if (sameIdentity) current else null
    }
}
