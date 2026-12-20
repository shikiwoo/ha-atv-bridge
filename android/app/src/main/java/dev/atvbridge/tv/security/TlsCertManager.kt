package dev.atvbridge.tv.security

import android.content.Context
import android.content.SharedPreferences
import android.util.Log
import androidx.security.crypto.EncryptedSharedPreferences
import androidx.security.crypto.MasterKey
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
import java.io.ByteArrayInputStream
import java.io.File
import java.io.FileInputStream
import java.io.FileOutputStream
import java.math.BigInteger
import java.security.KeyPairGenerator
import java.security.KeyStore
import java.security.MessageDigest
import java.security.SecureRandom
import java.security.cert.CertificateFactory
import java.security.cert.X509Certificate
import java.security.spec.ECGenParameterSpec
import java.util.Date

/**
 * Generates or loads the bridge's per-device self-signed ECDSA P-256 X.509 certificate
 * stored in `filesDir/bridge_tls.p12` (PKCS#12 format).
 *
 * Important Android + Netty lesson:
 * We deliberately DO NOT pass `AndroidKeyStore` directly to Ktor/Netty's `sslConnector`.
 * Netty reads raw key material / PKCS#12 bytes from a standard file-backed `KeyStore`,
 * whereas `AndroidKeyStore` hides private key bytes behind hardware-backed handles and
 * fails with opaque SSL exceptions inside Netty. Storing a PKCS#12 file on internal app
 * storage and keeping its random password in `EncryptedSharedPreferences` works reliably
 * across all Android TV chipsets.
 */
class TlsCertManager(
    context: Context,
    private val deviceId: String,
) {
    data class TlsMaterial(
        val keyStore: KeyStore,
        val keyStoreFile: File,
        val keyAlias: String,
        val password: CharArray,
        val fingerprintHex: String,
    ) {
        val shortFingerprint: String
            get() = "${fingerprintHex.take(8)}…${fingerprintHex.takeLast(8)}"
    }

    private val appContext = context.applicationContext
    private val certFile = File(appContext.filesDir, CERT_FILE_NAME)
    private val prefs: SharedPreferences = openSecurePrefs(appContext)

    @Volatile
    private var cachedMaterial: TlsMaterial? = null

    fun loadOrCreate(): TlsMaterial {
        cachedMaterial?.let { return it }
        synchronized(this) {
            cachedMaterial?.let { return it }
            val material = if (certFile.exists()) {
                tryLoadExisting() ?: regenerate()
            } else {
                regenerate()
            }
            cachedMaterial = material
            return material
        }
    }

    private fun tryLoadExisting(): TlsMaterial? {
        val storedPassword = prefs.getString(KEY_PKCS12_PASSWORD, null) ?: return null
        return try {
            val passwordChars = storedPassword.toCharArray()
            val keyStore = KeyStore.getInstance(KEYSTORE_TYPE)
            FileInputStream(certFile).use { input ->
                keyStore.load(input, passwordChars)
            }
            val cert = keyStore.getCertificate(KEY_ALIAS) as? X509Certificate
                ?: throw IllegalStateException("PKCS#12 missing certificate alias '$KEY_ALIAS'")
            val fingerprint = computeSha256Hex(cert.encoded)
            Log.i(TAG, "Loaded existing TLS certificate (fp=${fingerprint.take(12)}…)")
            TlsMaterial(
                keyStore = keyStore,
                keyStoreFile = certFile,
                keyAlias = KEY_ALIAS,
                password = passwordChars,
                fingerprintHex = fingerprint,
            )
        } catch (t: Throwable) {
            Log.w(TAG, "Failed to load existing bridge_tls.p12; regenerating", t)
            null
        }
    }

    private fun regenerate(): TlsMaterial {
        val random = SecureRandom()
        val passwordBytes = ByteArray(32).also { random.nextBytes(it) }
        val passwordHex = passwordBytes.toHexString()
        val passwordChars = passwordHex.toCharArray()

        // Generate ECDSA P-256 (secp256r1) keypair using platform JCA.
        val keyPairGenerator = KeyPairGenerator.getInstance("EC")
        keyPairGenerator.initialize(ECGenParameterSpec("secp256r1"), random)
        val keyPair = keyPairGenerator.generateKeyPair()

        // Start validity 24h in the past so TVs without NTP sync yet still present a valid cert.
        val nowMs = System.currentTimeMillis()
        val notBefore = Date(nowMs - 86_400_000L)
        val notAfter = Date(nowMs + 10L * 365L * 86_400_000L)
        val serial = BigInteger(128, random).abs().add(BigInteger.ONE)

        val subject = X500Name("CN=ha-atv-bridge-$deviceId,O=ha-atv-bridge")
        val builder = JcaX509v3CertificateBuilder(
            subject,
            serial,
            notBefore,
            notAfter,
            subject,
            keyPair.public,
        )

        builder.addExtension(
            Extension.basicConstraints,
            true,
            BasicConstraints(false),
        )
        builder.addExtension(
            Extension.keyUsage,
            true,
            KeyUsage(KeyUsage.digitalSignature),
        )
        builder.addExtension(
            Extension.extendedKeyUsage,
            false,
            ExtendedKeyUsage(KeyPurposeId.id_kp_serverAuth),
        )
        val san = GeneralNames(
            arrayOf(
                GeneralName(GeneralName.dNSName, "ha-atv-bridge.local"),
                GeneralName(GeneralName.dNSName, "localhost"),
                GeneralName(GeneralName.iPAddress, "127.0.0.1"),
            ),
        )
        builder.addExtension(Extension.subjectAlternativeName, false, san)

        val contentSigner = JcaContentSignerBuilder("SHA256withECDSA").build(keyPair.private)
        val certHolder = builder.build(contentSigner)

        // Convert via standard X.509 CertificateFactory to avoid clashing with Android's
        // bundled stripped-down "BC" provider name.
        val certFactory = CertificateFactory.getInstance("X.509")
        val x509Cert = certFactory.generateCertificate(
            ByteArrayInputStream(certHolder.encoded),
        ) as X509Certificate

        val keyStore = KeyStore.getInstance(KEYSTORE_TYPE)
        keyStore.load(null, null)
        keyStore.setKeyEntry(
            KEY_ALIAS,
            keyPair.private,
            passwordChars,
            arrayOf(x509Cert),
        )

        // Persist PKCS#12 atomically using a temp file + rename.
        val tmpFile = File(appContext.filesDir, "$CERT_FILE_NAME.tmp")
        FileOutputStream(tmpFile).use { output ->
            keyStore.store(output, passwordChars)
        }
        if (certFile.exists()) {
            certFile.delete()
        }
        if (!tmpFile.renameTo(certFile)) {
            tmpFile.copyTo(certFile, overwrite = true)
            tmpFile.delete()
        }

        prefs.edit().putString(KEY_PKCS12_PASSWORD, passwordHex).apply()

        val fingerprint = computeSha256Hex(x509Cert.encoded)
        Log.i(TAG, "Generated new ECDSA P-256 TLS certificate (fp=${fingerprint.take(12)}…)")
        return TlsMaterial(
            keyStore = keyStore,
            keyStoreFile = certFile,
            keyAlias = KEY_ALIAS,
            password = passwordChars,
            fingerprintHex = fingerprint,
        )
    }

    private fun openSecurePrefs(context: Context): SharedPreferences {
        return try {
            val masterKey = MasterKey.Builder(context)
                .setKeyScheme(MasterKey.KeyScheme.AES256_GCM)
                .build()
            EncryptedSharedPreferences.create(
                context,
                PREFS_NAME,
                masterKey,
                EncryptedSharedPreferences.PrefKeyEncryptionScheme.AES256_SIV,
                EncryptedSharedPreferences.PrefValueEncryptionScheme.AES256_GCM,
            )
        } catch (t: Throwable) {
            // Some budget TV firmwares have broken AndroidKeyStore implementations.
            // Fall back to app-private SharedPreferences instead of crashing on launch.
            Log.w(TAG, "EncryptedSharedPreferences unavailable; falling back to private prefs", t)
            context.getSharedPreferences(PREFS_NAME_FALLBACK, Context.MODE_PRIVATE)
        }
    }

    companion object {
        private const val TAG = "TlsCertManager"
        private const val CERT_FILE_NAME = "bridge_tls.p12"
        private const val KEYSTORE_TYPE = "PKCS12"
        private const val KEY_ALIAS = "atv-bridge"
        private const val PREFS_NAME = "atv_bridge_tls_secure"
        private const val PREFS_NAME_FALLBACK = "atv_bridge_tls_private"
        private const val KEY_PKCS12_PASSWORD = "pkcs12_password"

        fun computeSha256Hex(bytes: ByteArray): String {
            val digest = MessageDigest.getInstance("SHA-256").digest(bytes)
            return digest.toHexString()
        }

        private fun ByteArray.toHexString(): String = buildString(size * 2) {
            for (b in this@toHexString) {
                val i = b.toInt() and 0xFF
                append(HEX_CHARS[i ushr 4])
                append(HEX_CHARS[i and 0x0F])
            }
        }

        private const val HEX_CHARS = "0123456789abcdef"
    }
}
