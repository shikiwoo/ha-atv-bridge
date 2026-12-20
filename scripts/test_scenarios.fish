#!/usr/bin/env fish
# Targeted ADB test scenarios for ha-atv-bridge.
# Scenarios: t1 (disallow listener), t2 (reboot), t3 (force-stop), t4 (FGS compat dump), logs.

set -l default_tv 10.90.20.202:5555
set -l default_pkg dev.atvbridge.tv

if set -q TV
    set default_tv $TV
end
if set -q PKG
    set default_pkg $PKG
end

argparse 't/tv=' 'p/pkg=' 'h/help' -- $argv
or exit 1

if set -q _flag_help; or test (count $argv) -lt 1
    echo "Usage: test_scenarios.fish [--tv HOST:PORT] [--pkg PACKAGE] <scenario>"
    echo "Scenarios:"
    echo "  t1    Disallow NotificationListener to test soft/hard rebind recovery"
    echo "  t2    Reboot TV and check post-boot service & listener state"
    echo "  t3    Force-stop package and test FGS vs trampoline recovery"
    echo "  t4    Dump FGS, appops, standby bucket, and TclAppBoot diagnostics"
    echo "  logs  Tail filtered logcat (TclAppBoot|atvbridge|NotificationListener|ForegroundService)"
    echo "Defaults: TV=$default_tv PKG=$default_pkg"
    if set -q _flag_help
        exit 0
    end
    exit 1
end

set -l tv $default_tv
set -l pkg $default_pkg
if set -q _flag_tv
    set tv $_flag_tv
end
if set -q _flag_pkg
    set pkg $_flag_pkg
end

set -l scenario $argv[1]
set -l fgs_component "$pkg/.service.BridgeServerService"
set -l trampoline_component "$pkg/.ui.StartBridgeActivity"
set -l nls_component "$pkg/$pkg.listener.MediaNotificationListener"
set -l log_pattern "TclAppBoot|atvbridge|NotificationListener|ForegroundService"

adb connect $tv
or exit 1

switch $scenario
    case t1
        echo "==> [T1] Disallowing NotificationListener: $nls_component"
        adb -s $tv shell cmd notification disallow_listener $nls_component
        echo "==> Current enabled_notification_listeners:"
        adb -s $tv shell settings get secure enabled_notification_listeners
        echo "==> Observe HA health sensor switching to degraded_listener_disabled,"
        echo "    or re-enable with: ./scripts/setup_permissions.fish --tv $tv --pkg $pkg"

    case t2
        echo "==> [T2] Rebooting $tv"
        adb -s $tv reboot
        or exit 1
        echo "==> Waiting for boot completion"
        set -l deadline (math (date +%s) + 120)
        set -l ready 0
        while test (date +%s) -lt $deadline
            sleep 3
            adb connect $tv >/dev/null 2>&1
            set -l boot_done (adb -s $tv shell getprop sys.boot_completed 2>/dev/null | string trim)
            if test "$boot_done" = "1"
                set ready 1
                break
            end
        end
        if test $ready -ne 1
            echo "Error: TV did not finish booting within 120s" >&2
            exit 1
        end
        sleep 5
        echo "==> Service status post-boot:"
        adb -s $tv shell dumpsys activity services $fgs_component
        echo "==> Notification listener status post-boot:"
        adb -s $tv shell dumpsys notification --noredact 2>/dev/null | grep -i -C 2 "$pkg"

    case t3
        echo "==> [T3] Force-stopping $pkg"
        adb -s $tv shell am force-stop $pkg
        sleep 2
        echo "==> Process check (should be empty):"
        adb -s $tv shell pidof $pkg
        echo "==> Attempting primary FGS start:"
        adb -s $tv shell am start-foreground-service -n $fgs_component
        sleep 4
        set -l fgs_check (adb -s $tv shell dumpsys activity services $fgs_component 2>/dev/null)
        if string match -q "*BridgeServerService*" -- $fgs_check
            echo "  [OK] Primary FGS start succeeded"
        else
            echo "  [WARN] Primary FGS start did not bring up service; escalating to trampoline"
            adb -s $tv shell am start -n $trampoline_component
            sleep 4
            adb -s $tv shell dumpsys activity services $fgs_component
        end

    case t4
        echo "==> [T4] FGS / appops / standby / notification compat dump for $pkg"
        echo "--- Package PID ---"
        adb -s $tv shell pidof $pkg
        echo "--- Activity Services ---"
        adb -s $tv shell dumpsys activity services $pkg
        echo "--- AppOps ---"
        adb -s $tv shell appops get $pkg
        echo "--- Standby Bucket ---"
        adb -s $tv shell am get-standby-bucket $pkg
        echo "--- Doze Whitelist ---"
        adb -s $tv shell dumpsys deviceidle whitelist | grep "$pkg"
        echo "--- Enabled Notification Listeners ---"
        adb -s $tv shell settings get secure enabled_notification_listeners
        echo "--- Recent compat / TclAppBoot log lines ---"
        adb -s $tv logcat -d -v time | grep -E "$log_pattern" | tail -n 60

    case logs
        echo "==> Tailing filtered logcat on $tv (Ctrl+C to stop)"
        adb -s $tv logcat -v time | grep --line-buffered -E "$log_pattern"

    case '*'
        echo "Error: Unknown scenario '$scenario'. Expected one of: t1, t2, t3, t4, logs" >&2
        exit 1
end
