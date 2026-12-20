# `ha-atv-bridge` Wire Protocol Specification (v1)

This document is the single source of truth shared between the Android TV app
(`android/`), the Home Assistant custom integration (`custom_components/ha_atv_bridge/`),
the automated test suite (`tests/`), and the Fish ADB helper scripts (`scripts/`).

---

## 1. Constants & Android Component Identifiers

| Constant | Value |
| :--- | :--- |
| `PACKAGE` | `dev.atvbridge.tv` |
| `FGS_COMPONENT` | `dev.atvbridge.tv/.service.BridgeServerService` |
| `TRAMPOLINE_COMPONENT` | `dev.atvbridge.tv/.ui.StartBridgeActivity` |
| `NLS_COMPONENT` | `dev.atvbridge.tv/dev.atvbridge.tv.listener.MediaNotificationListener` |
| `PAIR_ACTION` | `dev.atvbridge.tv.ACTION_START_PAIRING` |
| `HA_DOMAIN` | `ha_atv_bridge` |
| `DEFAULT_PORT` | `8765` |
| `PROTO_VERSION` | `1` |
| `MDNS_SERVICE_TYPE_HA` | `_ha-atv-bridge._tcp.local.` |
| `MDNS_SERVICE_TYPE_ANDROID` | `_ha-atv-bridge._tcp.` |

### ADB Recovery Shell Commands

- **Start Foreground Service (primary):**
  ```text
  am start-foreground-service -n dev.atvbridge.tv/.service.BridgeServerService
  ```
- **Start Trampoline Activity (escalation if OEM blocks direct FGS start):**
  ```text
  am start -n dev.atvbridge.tv/.ui.StartBridgeActivity
  ```
- **Rebind Notification Listener:**
  ```text
  cmd notification disallow_listener dev.atvbridge.tv/dev.atvbridge.tv.listener.MediaNotificationListener && sleep 1 && cmd notification allow_listener dev.atvbridge.tv/dev.atvbridge.tv.listener.MediaNotificationListener
  ```
- **Grant Notification Listener (one-time setup, bypasses Android 14 Restricted Settings):**
  ```text
  cmd notification allow_listener dev.atvbridge.tv/dev.atvbridge.tv.listener.MediaNotificationListener
  ```
- **Grant Usage Stats fallback (optional one-time setup):**
  ```text
  appops set dev.atvbridge.tv GET_USAGE_STATS allow
  ```
- **Grant TCL Auto-Start (`TclAppBoot` one-time setup on TCL TVs):**
  ```text
  appops set dev.atvbridge.tv AUTO_START allow
  ```
- **Doze whitelist (optional one-time setup):**
  ```text
  dumpsys deviceidle whitelist +dev.atvbridge.tv
  ```

---

## 2. Transport, TLS & mDNS Discovery

- **Protocol:** HTTPS + WSS on a single TCP port (default `8765`).
- **TLS Certificate:** Per-device self-signed ECDSA P-256 X.509 certificate stored in
  `filesDir/bridge_tls.p12` (PKCS#12).
- **Certificate Fingerprint (`cert_fp` / TXT `fp`):** 64-character **lowercase hex**
  SHA-256 digest of the certificate's DER-encoded bytes (no colons, no spaces).
- **Verification on HA:** Trust-On-First-Use (TOFU) fingerprint pinning. HA disables
  standard CA-chain and hostname checks and verifies the peer certificate DER SHA-256
  matches the pinned `cert_fp`.

### mDNS TXT Records

| Key | Example | Description |
| :--- | :--- | :--- |
| `id` | `c8f1a2b3-4d5e-6f70-8192-a3b4c5d6e7f8` | Stable UUID generated on first app launch |
| `model` | `TCL_55C6K` | Sanitized TV model identifier |
| `app_ver` | `0.1.0` | Android app semantic version |
| `proto` | `1` | Supported wire protocol major version |
| `fp` | `<64 lowercase hex chars>` | SHA-256 DER fingerprint of server TLS cert |
| `paired` | `0` or `1` | Whether at least one HA client token is registered |

---

## 3. HTTP Endpoints (Same TLS Port)

All HTTP endpoints use `application/json; charset=utf-8`.

### 3.1 `GET /api/v1/info` (Unauthenticated)

Used for manual IP setup and version discovery.

**Response `200 OK`:**
```json
{
  "device_id": "c8f1a2b3-4d5e-6f70-8192-a3b4c5d6e7f8",
  "model": "TCL 55C6K",
  "app_version": "0.1.0",
  "proto_min": 1,
  "proto_max": 1,
  "paired": false,
  "cert_fp": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
}
```

### 3.2 `POST /api/v1/pair` (Unauthenticated, PIN-protected, Rate-limited)

Exchanges an active 6-digit pairing PIN (3-minute TTL, single-use, max 5 failed attempts
before 60-second lockout) for a persistent 256-bit bearer token (stored as SHA-256 hash
on the TV).

**Request:**
```json
{
  "pin": "482910",
  "ha_instance_id": "ha-main-01",
  "client_name": "Home Assistant"
}
```

**Response `200 OK`:**
```json
{
  "token": "64-hex-or-base64url-256bit-secret-token",
  "device_id": "c8f1a2b3-4d5e-6f70-8192-a3b4c5d6e7f8",
  "model": "TCL 55C6K",
  "app_version": "0.1.0",
  "proto_version": 1,
  "cert_fp": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
}
```

**Error Responses:**
- `400 Bad Request`: malformed JSON or invalid PIN format (`{"error": "bad_request", "message": "..."}`).
- `401 Unauthorized`: wrong, expired, or no active PIN (`{"error": "invalid_pin", "message": "..."}`).
- `429 Too Many Requests`: locked out after too many failed attempts (`{"error": "rate_limited", "message": "..."}`).

### 3.3 `GET /api/v1/ws` (Authenticated WebSocket Upgrade)

- **Required Header:** `Authorization: Bearer <token>` (never pass tokens in query parameters).
- If missing, invalid, or revoked: HTTP **`401 Unauthorized`** before upgrade.
- If a paired client token is revoked while connected: TV closes the WebSocket with code **`4001`** (`"token_revoked"`).

### 3.4 `GET /api/v1/artwork` (Authenticated Binary Image)

Serves the locally cached artwork image (e.g., extracted from `MediaMetadata` `Bitmap`, `content://` URI, or notification large icon) for the active media session.

- **Required Header:** `Authorization: Bearer <token>` (never pass tokens in query parameters).
- **Optional Query Parameter:** `?hash=<artwork_hash>` — if provided and the currently cached artwork's hash does not match, the server returns **`404 Not Found`** so clients never fetch stale or mismatched bytes during track transitions.
- **Atomicity Guarantee:** Only complete, validated image bytes are stored and served. The TV app stores the immutable image bytes in `GET /api/v1/artwork` *before* emitting `artwork_hash`, `artwork_size`, and `artwork_mime` in `state_update`.
- **Response `200 OK`:** raw image bytes (typically `image/jpeg`), with:
  - `Content-Type: image/jpeg` (or matching image MIME type)
  - `Content-Length: <artwork_size>`
  - `ETag: "<artwork_hash>"`
  - `Cache-Control: private, max-age=60`
- **Error Responses:**
  - `401 Unauthorized`: missing, invalid, or revoked bearer token (`{"error": "unauthorized", "message": "..."}`).
  - `404 Not Found`: no valid local artwork currently cached (`{"error": "no_artwork", "message": "..."}`), or requested `?hash=` does not match the active artwork (`{"error": "artwork_hash_mismatch", "message": "..."}`).

---

## 4. WebSocket JSON Envelope & Message Types

Every text frame in either direction is a UTF-8 JSON object matching:

```json
{
  "v": 1,
  "type": "<message_type>",
  "seq": 1,
  "ts": 1766216341000,
  "payload": {}
}
```

- `v`: integer protocol major version (`1`).
- `seq`: monotonically increasing integer sequence number per connection (starts at `1`).
- `ts`: Unix epoch milliseconds (`int64`).
- `type`: string message type identifier.
- `payload`: JSON object whose schema is defined by `type`.
- Unknown optional fields MUST be ignored by receivers for forward compatibility.

### 4.1 Enums

| Field | Allowed Values |
| :--- | :--- |
| `media.state` | `"playing"`, `"paused"`, `"buffering"`, `"stopped"`, `"idle"` |
| `media.content_type` | `"video"`, `"music"`, `"game"`, `"unknown"` |
| `audio_usage` | `"media"`, `"game"`, `"other"`, `null` |
| `health.overall` | `"healthy"`, `"degraded"` |
| `health.subsystems.notification_listener` | `"bound"`, `"enabled_unbound"`, `"disabled"` |
| `health.subsystems.usage_stats` | `"granted"`, `"denied"` |
| `health.subsystems.audio_monitor` | `"active"`, `"error"` |
| `command.action` | `"play"`, `"pause"`, `"play_pause"`, `"stop"`, `"next"`, `"previous"`, `"request_snapshot"`, `"request_listener_rebind"` |

### 4.2 Server → HA Messages

#### `hello`
Sent immediately after WebSocket upgrade completes.
```json
{
  "proto_version": 1,
  "proto_min": 1,
  "proto_max": 1,
  "app_version": "0.1.0",
  "device_id": "c8f1a2b3-4d5e-6f70-8192-a3b4c5d6e7f8",
  "model": "TCL 55C6K",
  "android_sdk": 34,
  "capabilities": ["media_session", "audio_monitor", "power_monitor", "transport_controls", "media_artwork"],
  "state": { /* StateUpdatePayload */ },
  "health": { /* HealthUpdatePayload */ }
}
```

#### `state_update` (`StateUpdatePayload`)
Sent whenever power, audio, foreground app, or media state changes (deduplicated).
```json
{
  "screen_on": true,
  "audio_active": true,
  "audio_usage": "media",
  "foreground_app": "com.google.android.youtube.tv",
  "media": {
    "state": "playing",
    "app_id": "com.google.android.youtube.tv",
    "app_name": "YouTube",
    "title": "Sample Video Title",
    "subtitle": null,
    "artist": "Sample Channel",
    "album": null,
    "content_type": "video",
    "duration_ms": 600000,
    "position_ms": 42000,
    "position_ts": 1766216341000,
    "playback_speed": 1.0,
    "supported_actions": ["play", "pause", "stop", "next", "previous"],
    "artwork_url": "https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg",
    "artwork_hash": "0123456789abcdef",
    "artwork_size": 60218,
    "artwork_mime": "image/jpeg"
  }
}
```
- When no active media session exists, `media` is still present with `state: "idle"`, nullable strings/numbers as `null`, `playback_speed: 0.0`, and `supported_actions: []`.
- `supported_actions` lists only transport actions supported by the active `MediaController`.
- `artwork_url` is an optional external `http://` or `https://` URL (never `content://`, `file://`, or loopback URLs).
- `artwork_hash` is an optional 16-character lowercase hex SHA-256 digest of the locally cached image served at `GET /api/v1/artwork`.
- `artwork_size` is an optional integer byte length of the locally cached image served at `GET /api/v1/artwork` (used to detect truncated transfers).
- `artwork_mime` is an optional MIME type string (e.g., `"image/jpeg"`) matching the `Content-Type` served at `GET /api/v1/artwork`.
- **Atomic publish order:** On playback start, the TV app emits `state_update` with `state: "playing"`, `title`, etc. immediately without waiting for artwork encoding (leaving `artwork_hash`/`artwork_size`/`artwork_mime` as `null` until ready). Only after the encoded bytes are validated and stored for `GET /api/v1/artwork` does the TV emit a second `state_update` with all three metadata fields set together. Home Assistant fetches and validates the full bytes before exposing `entity_picture` / `media_image_hash`.

#### `health_update` (`HealthUpdatePayload`)
Sent on connect (inside `hello`), on any subsystem transition, and as a periodic heartbeat (every 60s).
```json
{
  "overall": "healthy",
  "uptime_s": 3600,
  "subsystems": {
    "notification_listener": "bound",
    "usage_stats": "granted",
    "audio_monitor": "active"
  },
  "active_sessions": 1,
  "last_listener_bind_ts": 1766212741000,
  "last_error": null
}
```
- `overall` is `"healthy"` when `notification_listener == "bound"` and `audio_monitor == "active"`; otherwise `"degraded"`.

#### `pong`
```json
{
  "id": "ping-1"
}
```

#### `ack`
```json
{
  "cmd_id": "cmd-1",
  "ok": true,
  "error_code": null,
  "message": null
}
```

#### `error`
```json
{
  "cmd_id": "cmd-1",
  "ok": false,
  "error_code": "no_active_session",
  "message": "No active MediaController available"
}
```

### 4.3 HA → Server Messages

#### `ping`
Sent every 15s by HA; if no `pong` arrives within 10s, HA closes the socket as dead and starts reconnect + recovery grace timer.
```json
{
  "id": "ping-1"
}
```

#### `command`
```json
{
  "cmd_id": "cmd-1",
  "action": "play_pause"
}
```

---

## 5. Versioning Rules

- Major breaking changes increment the path prefix (`/api/v2/...`) and envelope `"v": 2`.
- Additive fields within `v1` keep `"v": 1`; receivers must tolerate unknown fields.
- Clients check `proto_min <= 1 <= proto_max` during `/api/v1/info` and `hello`.
