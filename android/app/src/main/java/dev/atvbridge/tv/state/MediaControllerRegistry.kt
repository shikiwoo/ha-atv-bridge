package dev.atvbridge.tv.state

import android.media.session.MediaController
import android.media.session.PlaybackState
import android.util.Log
import dev.atvbridge.tv.model.CommandAction
import java.util.concurrent.atomic.AtomicReference

/** Result of dispatching a media transport control command to the active `MediaController`. */
data class TransportCommandResult(
    val ok: Boolean,
    val errorCode: String? = null,
    val message: String? = null,
)

/**
 * Holds a reference to the currently selected active [MediaController].
 *
 * Why separate this from `MediaNotificationListener`?
 * The listener service can be unbound/rebound by Android at any time, and the Ktor server
 * runs independently in `BridgeServerService`. Storing the reference atomically here lets
 * WebSocket command handlers safely dispatch transport controls without holding a reference
 * to the service itself or crashing when no session exists.
 */
class MediaControllerRegistry {

    private val activeController = AtomicReference<MediaController?>(null)

    fun setActiveController(controller: MediaController?) {
        activeController.set(controller)
    }

    fun clear() {
        activeController.set(null)
    }

    fun hasActiveController(): Boolean = activeController.get() != null

    /**
     * Executes one of `play`, `pause`, `play_pause`, `stop`, `next`, `previous`.
     * Always fails gracefully with a protocol error code instead of throwing.
     */
    fun execute(action: String): TransportCommandResult {
        val controller = activeController.get()
            ?: return TransportCommandResult(
                ok = false,
                errorCode = "no_active_session",
                message = "No active MediaController available",
            )

        return try {
            val controls = controller.transportControls
            when (action) {
                CommandAction.PLAY -> controls.play()
                CommandAction.PAUSE -> controls.pause()
                CommandAction.PLAY_PAUSE -> {
                    val state = controller.playbackState?.state
                    if (state == PlaybackState.STATE_PLAYING || state == PlaybackState.STATE_BUFFERING) {
                        controls.pause()
                    } else {
                        controls.play()
                    }
                }
                CommandAction.STOP -> controls.stop()
                CommandAction.NEXT -> controls.skipToNext()
                CommandAction.PREVIOUS -> controls.skipToPrevious()
                else -> return TransportCommandResult(
                    ok = false,
                    errorCode = "unsupported_command",
                    message = "Unsupported transport action: $action",
                )
            }
            TransportCommandResult(ok = true)
        } catch (t: Throwable) {
            Log.w(TAG, "Transport command '$action' failed for ${controller.packageName}", t)
            TransportCommandResult(
                ok = false,
                errorCode = "command_failed",
                message = t.message ?: "Transport command execution failed",
            )
        }
    }

    companion object {
        private const val TAG = "MediaControllerReg"
    }
}
