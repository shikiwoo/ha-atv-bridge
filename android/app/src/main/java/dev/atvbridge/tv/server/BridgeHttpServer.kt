package dev.atvbridge.tv.server

import android.os.Build
import android.util.Log
import dev.atvbridge.tv.BridgeConstants
import dev.atvbridge.tv.listener.ArtworkValidator
import dev.atvbridge.tv.model.CommandAction
import dev.atvbridge.tv.model.CommandPayload
import dev.atvbridge.tv.model.CommandResultPayload
import dev.atvbridge.tv.model.Envelope
import dev.atvbridge.tv.model.ErrorResponse
import dev.atvbridge.tv.model.HelloPayload
import dev.atvbridge.tv.model.InfoResponse
import dev.atvbridge.tv.model.MessageType
import dev.atvbridge.tv.model.PairRequest
import dev.atvbridge.tv.model.PairResponse
import dev.atvbridge.tv.model.PingPongPayload
import dev.atvbridge.tv.model.ProtocolJson
import dev.atvbridge.tv.security.PairAttemptResult
import dev.atvbridge.tv.security.PairingManager
import dev.atvbridge.tv.security.TlsCertManager
import dev.atvbridge.tv.state.BridgeStateStore
import dev.atvbridge.tv.state.MediaArtworkStore
import dev.atvbridge.tv.state.MediaControllerRegistry
import io.ktor.http.ContentType
import io.ktor.http.HttpHeaders
import io.ktor.http.HttpStatusCode
import io.ktor.serialization.kotlinx.json.json
import io.ktor.server.application.Application
import io.ktor.server.application.createRouteScopedPlugin
import io.ktor.server.application.install
import io.ktor.server.engine.EmbeddedServer
import io.ktor.server.engine.embeddedServer
import io.ktor.server.engine.sslConnector
import io.ktor.server.netty.Netty
import io.ktor.server.netty.NettyApplicationEngine
import io.ktor.server.plugins.contentnegotiation.ContentNegotiation
import io.ktor.server.request.receiveText
import io.ktor.server.response.header
import io.ktor.server.response.respond
import io.ktor.server.response.respondBytes
import io.ktor.server.response.respondText
import io.ktor.server.routing.get
import io.ktor.server.routing.post
import io.ktor.server.routing.route
import io.ktor.server.routing.routing
import io.ktor.server.websocket.DefaultWebSocketServerSession
import io.ktor.server.websocket.WebSockets
import io.ktor.server.websocket.pingPeriod
import io.ktor.server.websocket.timeout
import io.ktor.server.websocket.webSocket
import io.ktor.websocket.CloseReason
import io.ktor.websocket.Frame
import io.ktor.websocket.close
import io.ktor.websocket.readText
import io.netty.channel.ChannelHandlerContext
import io.netty.channel.ChannelInboundHandlerAdapter
import io.netty.channel.ChannelPipeline
import io.netty.handler.codec.DecoderException
import io.netty.handler.ssl.NotSslRecordException
import io.netty.handler.ssl.SslHandler
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.flow.drop
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.serialization.SerializationException
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.decodeFromJsonElement
import java.net.InetSocketAddress
import java.net.SocketAddress
import java.nio.channels.ClosedChannelException
import java.util.concurrent.CopyOnWriteArraySet
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicLong
import javax.net.ssl.SSLException
import kotlin.time.Duration.Companion.seconds

/**
 * Embedded Ktor HTTPS + WSS server running on port 8765 inside `BridgeServerService`.
 *
 * Implements `protocol/SPEC.md`:
 * - `GET  /api/v1/info`    (unauthenticated device & cert fingerprint info)
 * - `POST /api/v1/pair`    (PIN-protected, rate-limited pairing returning 256-bit bearer token)
 * - `GET  /api/v1/ws`      (strict `Authorization: Bearer <token>` verified BEFORE upgrade)
 * - `GET  /api/v1/artwork` (strict `Authorization: Bearer <token>`, returns cached image bytes)
 */
class BridgeHttpServer(
    private val deviceId: String,
    private val model: String,
    private val tlsMaterial: TlsCertManager.TlsMaterial,
    private val stateStore: BridgeStateStore,
    private val pairingManager: PairingManager,
    private val controllerRegistry: MediaControllerRegistry,
    private val onRequestListenerRebind: () -> Unit,
    private val port: Int = BridgeConstants.DEFAULT_PORT,
    private val onPipelineConfigured: ((ChannelPipeline) -> Unit)? = null,
    private val artworkStore: MediaArtworkStore = MediaArtworkStore(),
) {
    private val activeSessions = CopyOnWriteArraySet<DefaultWebSocketServerSession>()
    private var serverScope: CoroutineScope? = null
    private var revocationJob: Job? = null
    private var engine: EmbeddedServer<NettyApplicationEngine, NettyApplicationEngine.Configuration>? = null

    @Synchronized
    fun start() {
        if (engine != null) return

        val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
        serverScope = scope

        // Close all active WebSocket connections immediately if tokens are revoked.
        revocationJob = scope.launch {
            pairingManager.tokensRevokedFlow.collectLatest {
                closeAllSessionsForRevocation()
            }
        }

        val netty = embeddedServer(Netty, configure = { configureNettyEngine(this) }) {
            configureApplication()
        }
        netty.start(wait = false)
        engine = netty
        stateStore.setServerRunning(true)
        Log.i(TAG, "Bridge HTTPS/WSS server listening on 0.0.0.0:$port (HTTP/1.1 TLS, HTTP/2 disabled)")
    }

    internal fun configureNettyEngine(config: NettyApplicationEngine.Configuration) {
        // Disable HTTP/2 so Ktor's NettyChannelInitializer does not install ALPN
        // (ApplicationProtocolConfig / NegotiatedPipelineInitializer). Netty's
        // JdkAlpnSslEngine throws AssertionError against Android's Conscrypt TLS stack.
        config.enableHttp2 = false
        config.sslConnector(
            keyStore = tlsMaterial.keyStore,
            keyAlias = tlsMaterial.keyAlias,
            keyStorePassword = { tlsMaterial.password },
            privateKeyPassword = { tlsMaterial.password },
        ) {
            host = "0.0.0.0"
            port = this@BridgeHttpServer.port
            keyStorePath = tlsMaterial.keyStoreFile
        }
        config.channelPipelineConfig = {
            installTlsHandshakeObserver(this)
            onPipelineConfigured?.invoke(this)
        }
        // Startup self-check regression guard.
        check(!config.enableHttp2) {
            "HTTP/2 must remain disabled on Android (Netty JdkAlpnSslEngine fails on Conscrypt)"
        }
    }

    private fun installTlsHandshakeObserver(pipeline: ChannelPipeline) {
        val sslHandler = pipeline.get(SslHandler::class.java) ?: return
        val reported = AtomicBoolean(false)

        fun reportTlsFailure(remoteAddress: SocketAddress?, cause: Throwable?) {
            val root = unwrapDecoderException(cause)
            val remoteIp = formatRemoteIp(remoteAddress)
            if (root == null || root is ClosedChannelException) {
                Log.d(TAG, "TLS channel closed before handshake from $remoteIp")
                return
            }
            if (reported.compareAndSet(false, true)) {
                val causeSummary = "${root.javaClass.simpleName}: ${root.message ?: "no detail"}"
                Log.w(TAG, "TLS handshake failed from $remoteIp: $causeSummary")
                stateStore.recordError("TLS handshake failed ($remoteIp): $causeSummary")
            }
        }

        sslHandler.handshakeFuture().addListener { future ->
            if (!future.isSuccess) {
                reportTlsFailure(pipeline.channel().remoteAddress(), future.cause())
            }
        }

        if (pipeline.context(TLS_ERROR_HANDLER_NAME) == null && pipeline.context("ssl") != null) {
            pipeline.addAfter(
                "ssl",
                TLS_ERROR_HANDLER_NAME,
                object : ChannelInboundHandlerAdapter() {
                    override fun exceptionCaught(ctx: ChannelHandlerContext, cause: Throwable) {
                        if (isTlsHandshakeException(cause, sslHandler)) {
                            reportTlsFailure(ctx.channel().remoteAddress(), cause)
                            ctx.close()
                        } else {
                            ctx.fireExceptionCaught(cause)
                        }
                    }
                },
            )
        }
    }

    private fun Application.configureApplication() {
        install(ContentNegotiation) {
            json(ProtocolJson)
        }

        install(WebSockets) {
            pingPeriod = 15.seconds
            timeout = 30.seconds
            maxFrameSize = Long.MAX_VALUE
            masking = false
        }

        routing {
            get("/api/v1/info") {
                call.respond(
                    InfoResponse(
                        deviceId = deviceId,
                        model = model,
                        appVersion = BridgeConstants.APP_VERSION,
                        protoMin = BridgeConstants.PROTO_MIN,
                        protoMax = BridgeConstants.PROTO_MAX,
                        paired = pairingManager.hasPairedClients(),
                        certFp = tlsMaterial.fingerprintHex,
                    ),
                )
            }

            post("/api/v1/pair") {
                val rawBody = try {
                    call.receiveText()
                } catch (t: Throwable) {
                    call.respondError(
                        HttpStatusCode.BadRequest,
                        "bad_request",
                        "Unable to read request body",
                    )
                    return@post
                }

                val request = try {
                    ProtocolJson.decodeFromString<PairRequest>(rawBody)
                } catch (e: SerializationException) {
                    call.respondError(
                        HttpStatusCode.BadRequest,
                        "bad_request",
                        "Malformed pairing JSON: ${e.message}",
                    )
                    return@post
                } catch (e: IllegalArgumentException) {
                    call.respondError(
                        HttpStatusCode.BadRequest,
                        "bad_request",
                        "Invalid pairing request: ${e.message}",
                    )
                    return@post
                }

                when (val outcome = pairingManager.attemptPair(
                    submittedPin = request.pin,
                    haInstanceId = request.haInstanceId,
                    clientName = request.clientName,
                )) {
                    is PairAttemptResult.Success -> {
                        Log.i(
                            TAG,
                            "Paired client '${request.clientName}' (${request.haInstanceId})",
                        )
                        call.respond(
                            HttpStatusCode.OK,
                            PairResponse(
                                token = outcome.token,
                                deviceId = deviceId,
                                model = model,
                                appVersion = BridgeConstants.APP_VERSION,
                                protoVersion = BridgeConstants.PROTO_VERSION,
                                certFp = tlsMaterial.fingerprintHex,
                            ),
                        )
                    }

                    is PairAttemptResult.BadRequest -> {
                        call.respondError(
                            HttpStatusCode.BadRequest,
                            "bad_request",
                            outcome.message,
                        )
                    }

                    is PairAttemptResult.InvalidPin -> {
                        call.respondError(
                            HttpStatusCode.Unauthorized,
                            "invalid_pin",
                            outcome.message,
                        )
                    }

                    is PairAttemptResult.RateLimited -> {
                        call.response.header(
                            HttpHeaders.RetryAfter,
                            outcome.retryAfterSeconds.toString(),
                        )
                        call.respondError(
                            HttpStatusCode.TooManyRequests,
                            "rate_limited",
                            outcome.message,
                        )
                    }
                }
            }

            // Route-scoped plugin ensures missing/invalid Bearer tokens return HTTP 401
            // strictly on protected routes *before* WebSocket upgrade or artwork response.
            // (In Ktor 3, calling bare `intercept(ApplicationCallPipeline.Plugins)` inside
            // `route {}` resolves to the outer `Application.intercept`, protecting all routes!)
            val bearerAuthPlugin = createRouteScopedPlugin("BearerAuth") {
                onCall { call ->
                    val token = extractBearerToken(
                        call.request.headers[HttpHeaders.Authorization],
                    )
                    if (token == null || !pairingManager.verifyToken(token)) {
                        call.respondError(
                            HttpStatusCode.Unauthorized,
                            "unauthorized",
                            "Missing, invalid, or revoked bearer token",
                        )
                    }
                }
            }

            route("/api/v1/ws") {
                install(bearerAuthPlugin)

                webSocket {
                    handleWebSocketSession(this)
                }
            }

            route("/api/v1/artwork") {
                install(bearerAuthPlugin)

                get {
                    val artwork = artworkStore.current()
                    if (artwork == null) {
                        call.respondError(
                            HttpStatusCode.NotFound,
                            "no_artwork",
                            "No active media artwork available",
                        )
                        return@get
                    }
                    val requestedHash = call.request.queryParameters["hash"]
                        ?.trim()
                        ?.takeIf { it.isNotEmpty() }
                    if (requestedHash != null && artwork.hash != requestedHash) {
                        call.respondError(
                            HttpStatusCode.NotFound,
                            "artwork_hash_mismatch",
                            "Requested artwork hash is no longer active",
                        )
                        return@get
                    }
                    if (!ArtworkValidator.isValidImageBytes(artwork.bytes, artwork.contentType)) {
                        Log.w(
                            TAG,
                            "Refusing to serve invalid artwork hash=${artwork.hash} bytes=${artwork.bytes.size} tail=${ArtworkValidator.tailHex(artwork.bytes)} contentType=${artwork.contentType}",
                        )
                        call.respondError(
                            HttpStatusCode.NotFound,
                            "no_artwork",
                            "No valid media artwork available",
                        )
                        return@get
                    }
                    Log.d(
                        TAG,
                        "Serving artwork hash=${artwork.hash} bytes=${artwork.bytes.size} tail=${ArtworkValidator.tailHex(artwork.bytes)} contentType=${artwork.contentType}",
                    )
                    call.response.header(HttpHeaders.ETag, "\"${artwork.hash}\"")
                    call.response.header(HttpHeaders.CacheControl, "private, max-age=60")
                    call.respondBytes(
                        bytes = artwork.bytes,
                        contentType = ContentType.parse(artwork.contentType),
                        status = HttpStatusCode.OK,
                    )
                }
            }
        }
    }

    @Synchronized
    fun stop() {
        stateStore.setServerRunning(false)
        revocationJob?.cancel()
        revocationJob = null
        val oldScope = serverScope
        serverScope = null
        val oldEngine = engine
        engine = null

        try {
            oldEngine?.stop(gracePeriodMillis = 1_000L, timeoutMillis = 2_500L)
        } catch (t: Throwable) {
            Log.w(TAG, "Error stopping Netty server", t)
        }
        oldScope?.cancel()
        activeSessions.clear()
        Log.i(TAG, "Bridge HTTPS/WSS server stopped")
    }

    private suspend fun closeAllSessionsForRevocation() {
        val snapshot = activeSessions.toList()
        Log.i(TAG, "Closing ${snapshot.size} active WebSocket session(s) due to token revocation")
        val reason = CloseReason(
            code = BridgeConstants.WS_CLOSE_CODE_TOKEN_REVOKED,
            message = BridgeConstants.WS_CLOSE_REASON_TOKEN_REVOKED,
        )
        for (session in snapshot) {
            try {
                session.close(reason)
            } catch (t: Throwable) {
                Log.w(TAG, "Failed closing revoked session", t)
            }
        }
    }

    private suspend fun handleWebSocketSession(session: DefaultWebSocketServerSession) {
        activeSessions.add(session)
        val seq = AtomicLong(1L)
        val sendMutex = Mutex()

        suspend fun sendJson(text: String) {
            sendMutex.withLock {
                session.send(Frame.Text(text))
            }
        }

        suspend fun sendStateUpdate() {
            val state = stateStore.currentState()
            val text = Envelope.encode(
                type = MessageType.STATE_UPDATE,
                seq = seq.getAndIncrement(),
                ts = System.currentTimeMillis(),
                payload = state,
            )
            sendJson(text)
        }

        suspend fun sendHealthUpdate() {
            val health = stateStore.currentHealth()
            val text = Envelope.encode(
                type = MessageType.HEALTH_UPDATE,
                seq = seq.getAndIncrement(),
                ts = System.currentTimeMillis(),
                payload = health,
            )
            sendJson(text)
        }

        suspend fun sendCommandResult(
            cmdId: String,
            ok: Boolean,
            errorCode: String? = null,
            message: String? = null,
        ) {
            val type = if (ok) MessageType.ACK else MessageType.ERROR
            val text = Envelope.encode(
                type = type,
                seq = seq.getAndIncrement(),
                ts = System.currentTimeMillis(),
                payload = CommandResultPayload(
                    cmdId = cmdId,
                    ok = ok,
                    errorCode = errorCode,
                    message = message,
                ),
            )
            sendJson(text)
        }

        Log.i(TAG, "WebSocket client connected (active=${activeSessions.size})")

        try {
            // Send `hello` immediately upon upgrade with current state + health snapshots.
            val helloPayload = HelloPayload(
                protoVersion = BridgeConstants.PROTO_VERSION,
                protoMin = BridgeConstants.PROTO_MIN,
                protoMax = BridgeConstants.PROTO_MAX,
                appVersion = BridgeConstants.APP_VERSION,
                deviceId = deviceId,
                model = model,
                androidSdk = Build.VERSION.SDK_INT,
                capabilities = BridgeConstants.CAPABILITIES,
                state = stateStore.currentState(),
                health = stateStore.currentHealth(),
            )
            sendJson(
                Envelope.encode(
                    type = MessageType.HELLO,
                    seq = seq.getAndIncrement(),
                    ts = System.currentTimeMillis(),
                    payload = helloPayload,
                ),
            )

            // Child coroutines automatically cancel when the incoming frame loop exits.
            coroutineScope {
                val stateJob = launch {
                    // drop(1) skips the initial snapshot already delivered inside `hello`.
                    stateStore.stateFlow.drop(1).collect { snapshot ->
                        val text = Envelope.encode(
                            type = MessageType.STATE_UPDATE,
                            seq = seq.getAndIncrement(),
                            ts = System.currentTimeMillis(),
                            payload = snapshot,
                        )
                        sendJson(text)
                    }
                }

                val healthJob = launch {
                    stateStore.healthFlow.drop(1).collect { health ->
                        val text = Envelope.encode(
                            type = MessageType.HEALTH_UPDATE,
                            seq = seq.getAndIncrement(),
                            ts = System.currentTimeMillis(),
                            payload = health,
                        )
                        sendJson(text)
                    }
                }

                val heartbeatJob = launch {
                    while (isActive) {
                        delay(BridgeConstants.HEALTH_HEARTBEAT_INTERVAL_MS)
                        sendHealthUpdate()
                    }
                }

                try {
                    for (frame in session.incoming) {
                        if (frame !is Frame.Text) continue
                        val raw = frame.readText()
                        val envelope = try {
                            ProtocolJson.decodeFromString<Envelope>(raw)
                        } catch (t: Throwable) {
                            Log.w(TAG, "Ignoring malformed WS envelope: ${t.message}")
                            continue
                        }

                        when (envelope.type) {
                            MessageType.PING -> {
                                val ping = try {
                                    ProtocolJson.decodeFromJsonElement<PingPongPayload>(envelope.payload)
                                } catch (t: Throwable) {
                                    Log.w(TAG, "Invalid ping payload: ${t.message}")
                                    continue
                                }
                                val pongText = Envelope.encode(
                                    type = MessageType.PONG,
                                    seq = seq.getAndIncrement(),
                                    ts = System.currentTimeMillis(),
                                    payload = PingPongPayload(id = ping.id),
                                )
                                sendJson(pongText)
                            }

                            MessageType.COMMAND -> {
                                val cmd = try {
                                    ProtocolJson.decodeFromJsonElement<CommandPayload>(envelope.payload)
                                } catch (t: Throwable) {
                                    Log.w(TAG, "Invalid command payload: ${t.message}")
                                    continue
                                }
                                handleCommand(
                                    cmd = cmd,
                                    sendStateUpdate = { sendStateUpdate() },
                                    sendHealthUpdate = { sendHealthUpdate() },
                                    sendCommandResult = { id, ok, code, msg ->
                                        sendCommandResult(id, ok, code, msg)
                                    },
                                )
                            }

                            else -> {
                                Log.d(TAG, "Ignoring unsupported client message type '${envelope.type}'")
                            }
                        }
                    }
                } finally {
                    stateJob.cancel()
                    healthJob.cancel()
                    heartbeatJob.cancel()
                }
            }
        } catch (t: Throwable) {
            Log.d(TAG, "WebSocket session ended: ${t.message}")
        } finally {
            activeSessions.remove(session)
            Log.i(TAG, "WebSocket client disconnected (active=${activeSessions.size})")
        }
    }

    private suspend fun handleCommand(
        cmd: CommandPayload,
        sendStateUpdate: suspend () -> Unit,
        sendHealthUpdate: suspend () -> Unit,
        sendCommandResult: suspend (String, Boolean, String?, String?) -> Unit,
    ) {
        when (cmd.action) {
            CommandAction.REQUEST_SNAPSHOT -> {
                sendStateUpdate()
                sendHealthUpdate()
                sendCommandResult(cmd.cmdId, true, null, null)
            }

            CommandAction.REQUEST_LISTENER_REBIND -> {
                try {
                    onRequestListenerRebind()
                    sendCommandResult(cmd.cmdId, true, null, null)
                } catch (t: Throwable) {
                    sendCommandResult(
                        cmd.cmdId,
                        false,
                        "rebind_failed",
                        t.message ?: "Failed to request listener rebind",
                    )
                }
            }

            CommandAction.PLAY,
            CommandAction.PAUSE,
            CommandAction.PLAY_PAUSE,
            CommandAction.STOP,
            CommandAction.NEXT,
            CommandAction.PREVIOUS,
            -> {
                val result = controllerRegistry.execute(cmd.action)
                sendCommandResult(
                    cmd.cmdId,
                    result.ok,
                    result.errorCode,
                    result.message,
                )
            }

            else -> {
                sendCommandResult(
                    cmd.cmdId,
                    false,
                    "unsupported_command",
                    "Unknown command action: ${cmd.action}",
                )
            }
        }
    }

    private suspend fun io.ktor.server.application.ApplicationCall.respondError(
        status: HttpStatusCode,
        error: String,
        message: String,
    ) {
        respondText(
            text = ProtocolJson.encodeToString(ErrorResponse(error = error, message = message)),
            contentType = ContentType.Application.Json,
            status = status,
        )
    }

    companion object {
        private const val TAG = "BridgeHttpServer"
        private const val TLS_ERROR_HANDLER_NAME = "tlsHandshakeErrorHandler"

        private fun unwrapDecoderException(cause: Throwable?): Throwable? {
            var current = cause
            while (current is DecoderException && current.cause != null) {
                current = current.cause
            }
            return current
        }

        private fun isTlsHandshakeException(cause: Throwable, sslHandler: SslHandler): Boolean {
            val root = unwrapDecoderException(cause)
            return root is SSLException ||
                root is NotSslRecordException ||
                root is AssertionError ||
                !sslHandler.handshakeFuture().isDone
        }

        private fun formatRemoteIp(remoteAddress: SocketAddress?): String {
            return (remoteAddress as? InetSocketAddress)?.address?.hostAddress
                ?: remoteAddress?.toString()
                ?: "unknown"
        }

        fun extractBearerToken(authHeader: String?): String? {
            if (authHeader.isNullOrBlank()) return null
            val prefix = "Bearer "
            if (!authHeader.startsWith(prefix, ignoreCase = true)) return null
            val token = authHeader.substring(prefix.length).trim()
            return token.takeIf { it.isNotEmpty() }
        }
    }
}
