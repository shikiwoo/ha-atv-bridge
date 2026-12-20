# ha-atv-bridge

A local-first Android TV bridge app and Home Assistant custom integration for reliable, low-latency media playback state, power/audio signals, and transport control — designed to survive aggressive OEM background killing (such as TCL `TclAppBoot`) and Android 14 Restricted Settings.

## Why This Exists

Stock Android TV Remote / ADB polling in Home Assistant struggles with:

- **Delayed or stuck playback state** when apps don't expose clean media metadata over Cast or Android TV Remote.
- **OEM background killers** (e.g., TCL `TclAppBoot`) stopping companion services after reboot or idle periods.
- **NotificationListenerService drops** leaving `MediaSessionManager` blind while ADB still looks connected.
- **Android 14 Restricted Settings** blocking sideloaded apps from enabling Notification Listener access via the TV UI.

`ha-atv-bridge` runs a tiny HTTPS + WSS server directly on the TV (`dev.atvbridge.tv`), pushes deduplicated `MediaSession`, audio, and screen-state events to Home Assistant over a persistent pinned-TLS WebSocket, and pairs cleanly with Home Assistant's ADB integration for automated self-healing recovery.

## Architecture Overview

```text
+-----------------------------------+          HTTPS + WSS (port 8765)          +---------------------------------------+
|  Android TV (dev.atvbridge.tv)    | <---------------------------------------- |  Home Assistant                       |
|                                   |     TOFU ECDSA P-256 cert pinning         |  custom_components/ha_atv_bridge      |
|  - BridgeServerService (FGS)      |     Authorization: Bearer <token>         |                                       |
|  - MediaNotificationListener      |                                           |  - BridgeWsClient (ping/pong, backoff)|
|  - AudioPlaybackCallback fallback |     hello / state_update / health_update  |  - AdbRecoveryManager (grace, rebind, |
|  - StartBridgeActivity trampoline |     command (play/pause/rebind/...)       |    FGS -> trampoline, circuit breaker)|
|  - mDNS (_ha-atv-bridge._tcp.)    |                                           |  - media_player / sensor / binary_sns |
+-----------------------------------+                                           +---------------------------------------+
                  ^                                                                                |
                  |                        Optional ADB self-healing                               |
                  +--------------------------------------------------------------------------------+
                           am start-foreground-service / am start / cmd notification
```

- **Protocol Specification:** [`protocol/SPEC.md`](protocol/SPEC.md) (v1)
- **Shared Test Vectors:** [`protocol/vectors/v1_messages.json`](protocol/vectors/v1_messages.json)
- **Troubleshooting:** [`docs/troubleshooting.md`](docs/troubleshooting.md) (TLS/ALPN handshake failures & mDNS diagnostics)

## Quickstart

### 1. Build & Sideload the Android App

The helper scripts under [`scripts/`](scripts/) default to `TV=10.90.20.202:5555` and `PKG=dev.atvbridge.tv`.

#### Windows (PowerShell)

```powershell
# Build debug APK, connect over ADB, install, start via trampoline, and check permissions
.\scripts\sideload.ps1 -Tv 10.90.20.202:5555

# Grant Notification Listener, Usage Stats fallback, TCL AUTO_START, Doze whitelist, and bind
.\scripts\setup_permissions.ps1 -Tv 10.90.20.202:5555
```

#### Linux / macOS (Fish)

Override defaults with `--tv` / `--pkg` or the `TV` / `PKG` environment variables.

```fish
# Build debug APK, connect over ADB, install, and check key permissions
./scripts/sideload.fish --tv 10.90.20.202:5555

# Grant Notification Listener, Usage Stats fallback, TCL AUTO_START, and Doze whitelist
./scripts/setup_permissions.fish --tv 10.90.20.202:5555
```

> **Android 14 Restricted Settings:** Running `cmd notification allow_listener` via ADB (handled by `setup_permissions.fish`) bypasses the restricted-settings lock on sideloaded APKs.

### 2. Install the Home Assistant Integration

#### Option A: HACS (custom repository)

1. Open **HACS → Integrations → ⋮ → Custom repositories**.
2. Add this repository URL with category **Integration**.
3. Install **HA ATV Bridge** and restart Home Assistant.

#### Option B: Manual copy

Copy `custom_components/ha_atv_bridge` into your Home Assistant `<config>/custom_components/` directory and restart Home Assistant.

### 3. Pair the TV in Home Assistant

1. Ensure the bridge app is running on the TV and open pairing mode (shows a 6-digit PIN, 3-minute TTL, single-use).
2. In Home Assistant go to **Settings → Devices & Services → Add Integration → HA ATV Bridge** (or accept the mDNS `_ha-atv-bridge._tcp.local.` discovery prompt).
3. Enter the TV IP (default port `8765`) and the 6-digit PIN. Home Assistant pins the server's self-signed ECDSA P-256 certificate SHA-256 fingerprint (TOFU) and stores the 256-bit bearer token.

### 4. Configure ADB Self-Healing Recovery (Optional, Recommended)

Link your existing Home Assistant Android Debug Bridge (`media_player.*` / ADB command) entity in the integration options. `AdbRecoveryManager` automatically:

- Waits a **grace period** before taking action so brief Wi-Fi blips cancel cleanly.
- Attempts a **soft WebSocket rebind** (`request_listener_rebind`) when `notification_listener` is `enabled_unbound`, escalating to `cmd notification disallow_listener ... && sleep 1 && cmd notification allow_listener ...` if needed.
- Starts `BridgeServerService` via `am start-foreground-service`, escalating to the `StartBridgeActivity` trampoline (`am start`) if the OEM blocks direct FGS starts.
- Applies a **cooldown schedule and circuit breaker**, and skips recovery whenever the ADB entity is `unavailable`, `unknown`, or missing.

## TCL `TclAppBoot` Notes

On TCL Google TV sets (e.g., **TCL 55C6K**), the proprietary `TclAppBoot` subsystem can block `BOOT_COMPLETED` receivers or direct background `am start-foreground-service` launches after a cold reboot or force-stop.

Use the Phase 0 diagnostic script to inspect your TV's exact behavior:

```powershell
# Windows (PowerShell)
.\scripts\tcl_spike.ps1 -Tv 10.90.20.202:5555
.\scripts\test_scenarios.ps1 t4       # FGS, appops (incl. AUTO_START), live listener & logs
.\scripts\test_scenarios.ps1 rebind   # bounce disallow/allow listener & verify live
.\scripts\test_scenarios.ps1 logs     # tail filtered logcat
```

```fish
# Reboot TV, wait for ADB, capture filtered logcat, check autostart, test FGS vs trampoline
./scripts/tcl_spike.fish --tv 10.90.20.202:5555

# Targeted regression scenarios
./scripts/test_scenarios.fish t1      # disallow/verify listener recovery
./scripts/test_scenarios.fish t2      # reboot recovery test
./scripts/test_scenarios.fish t3      # force-stop recovery test
./scripts/test_scenarios.fish t4      # FGS & appops compat dump
./scripts/test_scenarios.fish logs    # tail filtered logcat
```

If `TclAppBoot` blocks boot start or listener binding with `callee_does't_have_OP_AUTO_START_permission`, grant `appops set dev.atvbridge.tv AUTO_START allow` (handled automatically by `setup_permissions.ps1` / `setup_permissions.fish`) and keep **Auto-Start / Allow background running** enabled for `dev.atvbridge.tv` in the TV's Safety Guard / App permissions settings. Keep Home Assistant ADB recovery enabled so it can launch the `StartBridgeActivity` trampoline and rebind automatically if needed.

## Running Tests & Linting

### Python (protocol vectors, TLS/WSS client, recovery manager, HA entities)

```bash
python -m pip install -e ".[dev]"
ruff check custom_components tests
pytest -v
```

### Android

```bash
cd android
./gradlew testDebugUnitTest assembleDebug
```
