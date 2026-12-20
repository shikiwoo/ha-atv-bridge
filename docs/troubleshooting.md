# Troubleshooting

## Home Assistant fails with TLS handshake error (Netty ALPN on Android Conscrypt)

### Symptom
- Adding the integration manually fails with *"Connected to the TV bridge, but the TLS handshake failed"* (previously *"Unable to connect to the TV bridge"*).
- mDNS discovery never shows up in Home Assistant, even though `BridgeServerService` is running and TCP connections reach port `8765`.
- TV logcat shows:

```text
[L:[::]:8765 ! R:/10.90.20.231:49296] Failed to select the application-level protocol:
java.lang.AssertionError
  at io.netty.handler.ssl.JdkAlpnSslEngine$AlpnSelector.checkUnsupported(JdkAlpnSslEngine.java:74)
  at io.netty.handler.ssl.JdkAlpnSslEngine.verifyProtocolSelection(JdkAlpnSslEngine.java:140)
  at io.netty.handler.ssl.JdkAlpnSslEngine.wrap(JdkAlpnSslEngine.java:153)
  at io.netty.handler.ssl.SslHandler.wrap(SslHandler.java:1129)
  ...
  at io.ktor.server.netty.EventLoopGroupProxy...(NettyApplicationEngine.kt:296)
```

### Root cause
- Ktor's Netty engine enables HTTP/2 by default when an `sslConnector` is configured.
- In Ktor **2.3.12**, `NettyChannelInitializer` has no `enableHttp2` flag at all; it unconditionally calls `SslProvider.isAlpnSupported(SslProvider.JDK)`, which returns `true` on Android 14 because Conscrypt implements `SSLEngine.getApplicationProtocol()`.
- Netty wraps Conscrypt's `SSLEngine` in `JdkAlpnSslEngine`. When a client such as `aiohttp` negotiates no ALPN protocol, `AlpnSelector.checkUnsupported()` asserts `getApplicationProtocol() != null`. OpenJDK returns `""`, while Android's Conscrypt returns `null` -> `AssertionError` (or `NullPointerException` with assertions disabled), terminating the TLS handshake before any HTTP request is read.

### Fix
- Upgrade Ktor to **3.x** (which adds `enableHttp2` to `NettyApplicationEngine.Configuration`) and explicitly set `enableHttp2 = false` inside `BridgeHttpServer.configureNettyEngine`.
- With `enableHttp2 = false`, Ktor's `NettyChannelInitializer` skips `ApplicationProtocolConfig` and `ApplicationProtocolNegotiationHandler`, serving TLS + HTTP/1.1 + WSS cleanly without touching `JdkAlpnSslEngine`.
- `BridgeHttpServer` also installs a Netty pipeline error handler (`tlsHandshakeErrorHandler`) and `handshakeFuture()` listener that log one concise line (`TLS handshake failed from <ip>: <cause>`) and expose it via `health_update.last_error`.
- Regression guards:
  - Android: `BridgeHttpServer.configureNettyEngine` runs a startup `check(!config.enableHttp2)`, and `BridgeHttpServerTest` asserts `enableHttp2 == false`, verifies `/api/v1/info` succeeds over HTTP/1.1 TLS without `ApplicationProtocolNegotiationHandler`, and confirms handshake failures populate `last_error`.
  - Python: `tests/test_client.py` tests plaintext responses and mid-handshake TCP resets raise `BridgeTlsHandshakeError`, while TCP refused/timeout raise `BridgeConnectionError` (not TLS).

### How to verify from a LAN machine
Note that the info endpoint path is **`/api/v1/info`** (not `/api/info`):

```bash
curl -vk https://<tv-ip>:8765/api/v1/info
```

Expected: TLS handshake completes over HTTP/1.1 (`HTTP/1.1 200 OK`) and returns JSON containing `device_id`, `model`, `proto_min`, `proto_max`, `paired`, and `cert_fp`.

## mDNS Discovery Does Not Show Up

1. Check TLS first: `config_flow.py`'s `async_step_zeroconf` fetches `https://<host>:<port>/api/v1/info` before showing the discovery card. If the TLS handshake fails, Home Assistant aborts discovery with `tls_handshake_failed` (logged as a warning).
2. Inspect `NsdAdvertiser` logs directly on the TV (note that `scripts/test_scenarios.fish logs` does not include `NsdAdvertiser` by default):

```bash
adb -s <tv-ip>:5555 logcat -v time -s NsdAdvertiser BridgeHttpServer BridgeServerService
```

Look for `mDNS registered as 'ha-atv-bridge-...'` vs `mDNS registration failed (errorCode=...)`.
3. Verify service types match `protocol/SPEC.md`:
   - Android (`BridgeConstants.MDNS_SERVICE_TYPE_ANDROID`): `_ha-atv-bridge._tcp.`
   - Home Assistant (`custom_components/ha_atv_bridge/manifest.json`): `_ha-atv-bridge._tcp.local.`
