# ProGuard / R8 keep rules for ha-atv-bridge

# --- Netty (used by Ktor Server Netty engine) ---
-keep class io.netty.** { *; }
-dontwarn io.netty.**
-keepclassmembers class * extends io.netty.channel.ChannelHandlerAdapter {
    <init>(...);
}

# --- Ktor ---
-keep class io.ktor.** { *; }
-dontwarn io.ktor.**

# --- BouncyCastle (ECDSA P-256 X.509 self-signed cert generation) ---
-keep class org.bouncycastle.** { *; }
-dontwarn org.bouncycastle.**

# --- SLF4J (transitive from Ktor/Netty) ---
-dontwarn org.slf4j.**
-dontwarn java.lang.management.**
-dontwarn sun.misc.**

# --- Optional compile-time annotations referenced by Tink (androidx.security:security-crypto) ---
-dontwarn com.google.errorprone.annotations.CanIgnoreReturnValue
-dontwarn com.google.errorprone.annotations.CheckReturnValue
-dontwarn com.google.errorprone.annotations.Immutable
-dontwarn com.google.errorprone.annotations.RestrictedApi
-dontwarn javax.annotation.Nullable
-dontwarn javax.annotation.concurrent.GuardedBy

# --- kotlinx.serialization generated serializers & protocol models ---
-keepattributes *Annotation*, InnerClasses
-dontnote kotlinx.serialization.AnnotationsKt

-keepclassmembers class kotlinx.serialization.json.** {
    *** Companion;
}
-keepclasseswithmembers class kotlinx.serialization.json.** {
    kotlinx.serialization.KSerializer serializer(...);
}

-keep,includedescriptorclasses class dev.atvbridge.tv.model.**$$serializer { *; }
-keepclassmembers class dev.atvbridge.tv.model.** {
    *** Companion;
}
-keepclasseswithmembers class dev.atvbridge.tv.model.** {
    kotlinx.serialization.KSerializer serializer(...);
}
-keep @kotlinx.serialization.Serializable class dev.atvbridge.tv.model.** { *; }
