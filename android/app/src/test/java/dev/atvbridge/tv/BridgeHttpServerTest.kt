package dev.atvbridge.tv

import dev.atvbridge.tv.model.InfoResponse
import dev.atvbridge.tv.model.ProtocolJson
import dev.atvbridge.tv.security.PairingManager
import dev.atvbridge.tv.security.TlsCertManager
import dev.atvbridge.tv.security.TokenStorage
import dev.atvbridge.tv.server.BridgeHttpServer
import dev.atvbridge.tv.state.BridgeStateStore
import dev.atvbridge.tv.state.MediaArtworkStore
import dev.atvbridge.tv.state.MediaControllerRegistry
import io.ktor.server.engine.EngineSSLConnectorConfig
import io.ktor.server.netty.NettyApplicationEngine
import io.netty.channel.ChannelPipeline
import io.netty.handler.ssl.ApplicationProtocolNegotiationHandler
import io.netty.handler.ssl.SslHandler
import org.bouncycastle.asn1.x500.X500Name
import org.bouncycastle.asn1.x509.BasicConstraints
import org.bouncycastle.asn1.x509.ExtendedKeyUsage
import org.bouncycastle.asn1.x509.Extension
import org.bouncycastle.asn1.x509.GeneralName
import org.bouncycastle.asn1.x509.GeneralNames
import org.bouncycastle.asn1.x509.KeyPurposeId
import org.bouncycastle.asn1.x509.KeyUsage
import org.bouncycastle.cert.jcajce.JcaX509v3CertificateBuilder
import org.bouncycastle.operator.jcajce.JcaContentSignerBuilder
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.ByteArrayInputStream
import java.io.File
import java.io.FileOutputStream
import java.math.BigInteger
import java.net.ServerSocket
import java.net.Socket
import java.net.URL
import java.security.KeyPairGenerator
import java.security.KeyStore
import java.security.SecureRandom
import java.security.cert.CertificateFactory
import java.security.cert.X509Certificate
import java.security.spec.ECGenParameterSpec
import java.util.Date
import java.util.concurrent.CopyOnWriteArrayList
import javax.net.ssl.HostnameVerifier
import javax.net.ssl.HttpsURLConnection
import javax.net.ssl.SSLContext
import javax.net.ssl.TrustManager
import javax.net.ssl.X509TrustManager

class BridgeHttpServerTest {

    private class InMemoryTokenStorage : TokenStorage {
        private var hashes: Set<String> = emptySet()
        override fun loadTokenHashes(): Set<String> = hashes
        override fun saveTokenHashes(hashes: Set<String>) {
            this.hashes = hashes
        }
    }

    private fun createTestTlsMaterial(tempFile: File): TlsCertManager.TlsMaterial {
        val random = SecureRandom()
        val password = "testpassword".toCharArray()
        val keyAlias = "atv-bridge"

        val kpg = KeyPairGenerator.getInstance("EC")
        kpg.initialize(ECGenParameterSpec("secp256r1"), random)
        val keyPair = kpg.generateKeyPair()

        val now = System.currentTimeMillis()
        val subject = X500Name("CN=ha-atv-bridge-test,O=ha-atv-bridge")
        val builder = JcaX509v3CertificateBuilder(
            subject,
            BigInteger(128, random).abs().add(BigInteger.ONE),
            Date(now - 60_000L),
            Date(now + 86_400_000L),
            subject,
            keyPair.public,
        )
        builder.addExtension(Extension.basicConstraints, true, BasicConstraints(false))
        builder.addExtension(Extension.keyUsage, true, KeyUsage(KeyUsage.digitalSignature))
        builder.addExtension(
            Extension.extendedKeyUsage,
            false,
            ExtendedKeyUsage(KeyPurposeId.id_kp_serverAuth),
        )
        builder.addExtension(
            Extension.subjectAlternativeName,
            false,
            GeneralNames(
                arrayOf(
                    GeneralName(GeneralName.dNSName, "localhost"),
                    GeneralName(GeneralName.iPAddress, "127.0.0.1"),
                ),
            ),
        )

        val signer = JcaContentSignerBuilder("SHA256withECDSA").build(keyPair.private)
        val certHolder = builder.build(signer)
        val certFactory = CertificateFactory.getInstance("X.509")
        val x509Cert = certFactory.generateCertificate(
            ByteArrayInputStream(certHolder.encoded),
        ) as X509Certificate

        val keyStore = KeyStore.getInstance("PKCS12").apply {
            load(null, null)
            setKeyEntry(keyAlias, keyPair.private, password, arrayOf(x509Cert))
        }
        FileOutputStream(tempFile).use { keyStore.store(it, password) }

        return TlsCertManager.TlsMaterial(
            keyStore = keyStore,
            keyStoreFile = tempFile,
            keyAlias = keyAlias,
            password = password,
            fingerprintHex = TlsCertManager.computeSha256Hex(x509Cert.encoded),
        )
    }

    private fun pickFreePort(): Int = ServerSocket(0).use { it.localPort }

    private fun trustAllSslContext(): SSLContext {
        val trustAll = arrayOf<TrustManager>(
            object : X509TrustManager {
                override fun checkClientTrusted(chain: Array<X509Certificate>, authType: String) = Unit
                override fun checkServerTrusted(chain: Array<X509Certificate>, authType: String) = Unit
                override fun getAcceptedIssuers(): Array<X509Certificate> = emptyArray()
            },
        )
        return SSLContext.getInstance("TLS").apply {
            init(null, trustAll, SecureRandom())
        }
    }

    private fun newServer(
        port: Int,
        tlsMaterial: TlsCertManager.TlsMaterial,
        stateStore: BridgeStateStore = BridgeStateStore(),
        pairingManager: PairingManager = PairingManager(InMemoryTokenStorage()),
        artworkStore: MediaArtworkStore = MediaArtworkStore(),
        onPipelineConfigured: ((ChannelPipeline) -> Unit)? = null,
    ): BridgeHttpServer = BridgeHttpServer(
        deviceId = "test-device-id",
        model = "TCL 55C6K",
        tlsMaterial = tlsMaterial,
        stateStore = stateStore,
        pairingManager = pairingManager,
        controllerRegistry = MediaControllerRegistry(),
        onRequestListenerRebind = {},
        port = port,
        onPipelineConfigured = onPipelineConfigured,
        artworkStore = artworkStore,
    )

    @Test
    fun `netty engine configuration disables HTTP2 and preserves TLS connector`() {
        val tempP12 = File.createTempFile("bridge_tls_cfg_", ".p12").apply { deleteOnExit() }
        val tlsMaterial = createTestTlsMaterial(tempP12)
        val server = newServer(port = 8765, tlsMaterial = tlsMaterial)

        val config = NettyApplicationEngine.Configuration()
        server.configureNettyEngine(config)

        assertFalse(
            "enableHttp2 must be false to prevent Netty JdkAlpnSslEngine crash on Android Conscrypt",
            config.enableHttp2,
        )
        assertEquals(1, config.connectors.size)
        val connector = config.connectors.single()
        assertTrue(connector is EngineSSLConnectorConfig)
        assertEquals(8765, connector.port)
    }

    @Test
    fun `tls handshake succeeds over HTTP1_1 without ALPN and serves api v1 info`() {
        val tempP12 = File.createTempFile("bridge_tls_info_", ".p12").apply { deleteOnExit() }
        val tlsMaterial = createTestTlsMaterial(tempP12)
        val port = pickFreePort()
        val handlerClasses = CopyOnWriteArrayList<Class<*>>()

        val server = newServer(
            port = port,
            tlsMaterial = tlsMaterial,
            onPipelineConfigured = { pipeline ->
                pipeline.forEach { entry ->
                    handlerClasses.add(entry.value.javaClass)
                }
            },
        )
        server.start()
        try {
            val conn = (URL("https://127.0.0.1:$port/api/v1/info").openConnection() as HttpsURLConnection).apply {
                sslSocketFactory = trustAllSslContext().socketFactory
                hostnameVerifier = HostnameVerifier { _, _ -> true }
                connectTimeout = 3_000
                readTimeout = 3_000
            }

            val status = conn.responseCode
            val errorBody = conn.errorStream?.bufferedReader()?.use { it.readText() }
            assertEquals("Expected 200 OK from /api/v1/info, got $status (body=$errorBody)", 200, status)
            val body = conn.inputStream.bufferedReader().use { it.readText() }
            conn.disconnect()

            val info = ProtocolJson.decodeFromString<InfoResponse>(body)
            assertEquals("test-device-id", info.deviceId)
            assertEquals(tlsMaterial.fingerprintHex, info.certFp)

            assertTrue(
                "Pipeline must contain Netty SslHandler",
                handlerClasses.any { SslHandler::class.java.isAssignableFrom(it) },
            )
            assertFalse(
                "Pipeline must NOT install ALPN ApplicationProtocolNegotiationHandler when HTTP/2 is disabled",
                handlerClasses.any { ApplicationProtocolNegotiationHandler::class.java.isAssignableFrom(it) },
            )

            // Verify unauthenticated WebSocket upgrade is still rejected with HTTP 401
            // using a raw SSLSocket (HttpsURLConnection strips restricted Connection: Upgrade).
            trustAllSslContext().socketFactory.createSocket("127.0.0.1", port).use { wsSocket ->
                wsSocket.soTimeout = 3_000
                val upgradeReq = buildString {
                    append("GET /api/v1/ws HTTP/1.1\r\n")
                    append("Host: 127.0.0.1:$port\r\n")
                    append("Connection: Upgrade\r\n")
                    append("Upgrade: websocket\r\n")
                    append("Sec-WebSocket-Version: 13\r\n")
                    append("Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n")
                    append("\r\n")
                }
                wsSocket.getOutputStream().write(upgradeReq.toByteArray(Charsets.US_ASCII))
                wsSocket.getOutputStream().flush()
                val statusLine = wsSocket.getInputStream().bufferedReader().readLine()
                assertTrue("Expected HTTP 401 for unauthenticated WS upgrade, got: $statusLine", statusLine.contains("401"))
            }
        } finally {
            server.stop()
        }
    }

    @Test
    fun `tls handshake failure is caught cleanly and exposed in health_update last_error`() {
        val tempP12 = File.createTempFile("bridge_tls_fail_", ".p12").apply { deleteOnExit() }
        val tlsMaterial = createTestTlsMaterial(tempP12)
        val port = pickFreePort()
        val stateStore = BridgeStateStore()
        val server = newServer(port = port, tlsMaterial = tlsMaterial, stateStore = stateStore)

        server.start()
        try {
            Socket("127.0.0.1", port).use { sock ->
                sock.soTimeout = 2_000
                sock.getOutputStream().write("GET /api/v1/info HTTP/1.1\r\nHost: localhost\r\n\r\n".toByteArray())
                sock.getOutputStream().flush()
                // Wait briefly for server to reject the non-TLS record and close.
                runCatching { sock.getInputStream().read() }
            }

            val deadline = System.currentTimeMillis() + 2_000L
            var lastError = stateStore.currentHealth().lastError
            while (lastError == null && System.currentTimeMillis() < deadline) {
                Thread.sleep(25L)
                lastError = stateStore.currentHealth().lastError
            }

            assertNotNull("Expected TLS handshake failure to be recorded in health lastError", lastError)
            assertTrue(
                "Unexpected lastError format: $lastError",
                lastError!!.startsWith("TLS handshake failed ("),
            )
            assertTrue(
                "Expected SSL/NotSslRecordException detail in lastError: $lastError",
                lastError.contains("NotSslRecordException") || lastError.contains("SSL"),
            )
        } finally {
            server.stop()
        }
    }

    @Test
    fun `artwork endpoint requires bearer auth returns 404 when empty and serves image bytes when cached`() {
        val tempP12 = File.createTempFile("bridge_tls_art_", ".p12").apply { deleteOnExit() }
        val tlsMaterial = createTestTlsMaterial(tempP12)
        val port = pickFreePort()
        val pairingManager = PairingManager(InMemoryTokenStorage())
        val artworkStore = MediaArtworkStore()

        val pin = pairingManager.startPairing()
        val pairResult = pairingManager.attemptPair(pin, "ha-test", "Test HA")
        assertTrue(pairResult is dev.atvbridge.tv.security.PairAttemptResult.Success)
        val token = (pairResult as dev.atvbridge.tv.security.PairAttemptResult.Success).token

        val server = newServer(
            port = port,
            tlsMaterial = tlsMaterial,
            pairingManager = pairingManager,
            artworkStore = artworkStore,
        )
        server.start()
        try {
            fun openConn(path: String, authToken: String? = null): HttpsURLConnection {
                return (URL("https://127.0.0.1:$port$path").openConnection() as HttpsURLConnection).apply {
                    sslSocketFactory = trustAllSslContext().socketFactory
                    hostnameVerifier = HostnameVerifier { _, _ -> true }
                    connectTimeout = 3_000
                    readTimeout = 3_000
                    if (authToken != null) {
                        setRequestProperty("Authorization", "Bearer $authToken")
                    }
                }
            }

            // /api/v1/info remains unauthenticated
            val infoConn = openConn("/api/v1/info")
            assertEquals(200, infoConn.responseCode)
            infoConn.disconnect()

            // /api/v1/artwork rejects missing bearer token
            val unauthConn = openConn("/api/v1/artwork")
            assertEquals(401, unauthConn.responseCode)
            unauthConn.disconnect()

            // /api/v1/artwork returns 404 when empty
            val emptyConn = openConn("/api/v1/artwork", token)
            assertEquals(404, emptyConn.responseCode)
            emptyConn.disconnect()

            // /api/v1/artwork serves exact bytes, content type, and ETag when cached
            val sampleBytes = byteArrayOf(0xFF.toByte(), 0xD8.toByte(), 0x01, 0x02, 0xFF.toByte(), 0xD9.toByte())
            val stored = artworkStore.update(sampleBytes, "image/jpeg")!!

            val okConn = openConn("/api/v1/artwork", token)
            assertEquals(200, okConn.responseCode)
            assertTrue(okConn.contentType.startsWith("image/jpeg"))
            assertEquals("\"${stored.hash}\"", okConn.getHeaderField("ETag"))
            val bodyBytes = okConn.inputStream.use { it.readBytes() }
            okConn.disconnect()
            assertEquals(sampleBytes.toList(), bodyBytes.toList())

            // Multi-record (> 32 KiB) valid JPEG is served intact over TLS ending with FF D9
            val largeBytes = ByteArray(48 * 1024) { idx ->
                when (idx) {
                    0 -> 0xFF.toByte()
                    1 -> 0xD8.toByte()
                    48 * 1024 - 2 -> 0xFF.toByte()
                    48 * 1024 - 1 -> 0xD9.toByte()
                    else -> (idx and 0x7F).toByte()
                }
            }
            val largeStored = artworkStore.update(largeBytes, "image/jpeg")!!
            val largeConn = openConn("/api/v1/artwork", token)
            assertEquals(200, largeConn.responseCode)
            assertEquals("\"${largeStored.hash}\"", largeConn.getHeaderField("ETag"))
            val largeBody = largeConn.inputStream.use { it.readBytes() }
            largeConn.disconnect()
            assertEquals(largeBytes.size, largeBody.size)
            assertTrue(largeBytes.contentEquals(largeBody))
            assertEquals(0xFF.toByte(), largeBody[largeBody.size - 2])
            assertEquals(0xD9.toByte(), largeBody[largeBody.size - 1])

            // Optional ?hash= query parameter returns 200 on match and 404 on mismatch
            val matchingHashConn = openConn("/api/v1/artwork?hash=${largeStored.hash}", token)
            assertEquals(200, matchingHashConn.responseCode)
            matchingHashConn.inputStream.use { it.readBytes() }
            matchingHashConn.disconnect()

            val mismatchHashConn = openConn("/api/v1/artwork?hash=0000000000000000", token)
            assertEquals(404, mismatchHashConn.responseCode)
            mismatchHashConn.disconnect()
        } finally {
            server.stop()
        }
    }
}
