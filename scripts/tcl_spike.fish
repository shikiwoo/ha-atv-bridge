#!/usr/bin/env fish
# Phase 0 TCL 55C6K reboot & TclAppBoot diagnostic script.
# Reboots the TV, waits for ADB, captures filtered logcat, checks whether
# BridgeServerService started automatically, and compares direct FGS start
# vs StartBridgeActivity trampoline launch.

set -l default_tv 10.90.20.202:5555
set -l default_pkg dev.atvbridge.tv

if set -q TV
    set default_tv $TV
end
if set -q PKG
    set default_pkg $PKG
end

argparse 't/tv=' 'p/pkg=' 'w/wait=' 'c/capture=' 'h/help' -- $argv
or exit 1

if set -q _flag_help
    echo "Usage: tcl_spike.fish [--tv HOST:PORT] [--pkg PACKAGE] [--wait SECONDS] [--capture SECONDS]"
    echo "Defaults: TV=$default_tv PKG=$default_pkg wait=120 capture=20"
    exit 0
end

set -l tv $default_tv
set -l pkg $default_pkg
set -l wait_s 120
set -l capture_s 20

if set -q _flag_tv
    set tv $_flag_tv
end
if set -q _flag_pkg
    set pkg $_flag_pkg
end
if set -q _flag_wait
    set wait_s $_flag_wait
end
if set -q _flag_capture
    set capture_s $_flag_capture
end

set -l fgs_component "$pkg/.service.BridgeServerService"
set -l trampoline_component "$pkg/.ui.StartBridgeActivity"
set -l log_pattern "TclAppBoot|atvbridge|NotificationListener|ForegroundService"
set -l out_dir (mktemp -d)
set -l log_file "$out_dir/tcl_spike_logcat.txt"

echo "==> Phase 0 TCL spike starting against $tv ($pkg)"
echo "==> Logcat output will be saved to $log_file"

adb connect $tv
or exit 1

echo "==> Pre-reboot service status:"
adb -s $tv shell dumpsys activity services $pkg 2>/dev/null | string match -r "(ServiceRecord|app=ProcessRecord).*"

echo "==> Rebooting $tv"
adb -s $tv reboot
or exit 1

echo "==> Waiting for ADB reconnection (timeout: {$wait_s}s)"
set -l deadline (math (date +%s) + $wait_s)
set -l reconnected 0
while test (date +%s) -lt $deadline
    sleep 3
    adb connect $tv >/dev/null 2>&1
    set -l state (adb -s $tv get-state 2>/dev/null | string trim)
    if test "$state" = "device"
        set -l boot_done (adb -s $tv shell getprop sys.boot_completed 2>/dev/null | string trim)
        if test "$boot_done" = "1"
            set reconnected 1
            break
        end
    end
end

if test $reconnected -ne 1
    echo "Error: TV did not finish booting and reconnect over ADB within {$wait_s}s" >&2
    exit 1
end

echo "==> TV booted and ADB is ready; capturing logcat for {$capture_s}s"
timeout $capture_s adb -s $tv logcat -v time | grep -E "$log_pattern" >"$log_file" 2>&1
echo "==> Captured "(wc -l <"$log_file" | string trim)" matching log lines"

echo "==> Checking if BridgeServerService auto-started after reboot"
set -l auto_svc (adb -s $tv shell dumpsys activity services $fgs_component 2>/dev/null)
if string match -q "*BridgeServerService*" -- $auto_svc
    echo "  [AUTO-START OK] BridgeServerService is running after reboot"
else
    echo "  [AUTO-START BLOCKED/ABSENT] BridgeServerService is NOT running after reboot"
end

echo "==> Testing direct FGS launch (am start-foreground-service)"
adb -s $tv shell am force-stop $pkg 2>/dev/null
sleep 2
set -l fgs_out (adb -s $tv shell am start-foreground-service -n $fgs_component 2>&1)
echo "  Output: $fgs_out"
sleep 4
set -l fgs_check (adb -s $tv shell dumpsys activity services $fgs_component 2>/dev/null)
if string match -q "*BridgeServerService*" -- $fgs_check
    echo "  [FGS OK] BridgeServerService started via am start-foreground-service"
else
    echo "  [FGS FAILED] BridgeServerService did NOT start via direct FGS command"
end

echo "==> Testing trampoline launch (am start StartBridgeActivity)"
adb -s $tv shell am force-stop $pkg 2>/dev/null
sleep 2
set -l tramp_out (adb -s $tv shell am start -n $trampoline_component 2>&1)
echo "  Output: $tramp_out"
sleep 4
set -l tramp_check (adb -s $tv shell dumpsys activity services $fgs_component 2>/dev/null)
if string match -q "*BridgeServerService*" -- $tramp_check
    echo "  [TRAMPOLINE OK] BridgeServerService started via StartBridgeActivity"
else
    echo "  [TRAMPOLINE FAILED] BridgeServerService did NOT start via trampoline"
end

echo "==> Summary logcat tail (last 40 lines):"
if test -s "$log_file"
    tail -n 40 "$log_file"
else
    echo "  (no matching log lines captured)"
end
echo "==> Full filtered logcat saved at: $log_file"
