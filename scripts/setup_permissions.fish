#!/usr/bin/env fish
# Grant Notification Listener, Usage Stats fallback, and Doze whitelist via ADB, then verify.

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

if set -q _flag_help
    echo "Usage: setup_permissions.fish [--tv HOST:PORT] [--pkg PACKAGE]"
    echo "Defaults: TV=$default_tv PKG=$default_pkg"
    exit 0
end

set -l tv $default_tv
set -l pkg $default_pkg
if set -q _flag_tv
    set tv $_flag_tv
end
if set -q _flag_pkg
    set pkg $_flag_pkg
end

set -l nls_component "$pkg/$pkg.listener.MediaNotificationListener"
set -l failed 0

echo "==> Connecting to $tv"
adb connect $tv
or exit 1

echo "==> Granting Notification Listener access ($nls_component)"
adb -s $tv shell cmd notification allow_listener $nls_component
or set failed 1

echo "==> Granting GET_USAGE_STATS via appops"
adb -s $tv shell appops set $pkg GET_USAGE_STATS allow
or set failed 1

echo "==> Granting AUTO_START via appops (TCL TclAppBoot)"
set -l auto_set_out (adb -s $tv shell appops set $pkg AUTO_START allow 2>&1)
if test $status -ne 0
    echo "  [WARN] Could not set AUTO_START (may be unsupported on non-TCL TVs): $auto_set_out"
end

echo "==> Adding $pkg to Doze whitelist"
adb -s $tv shell dumpsys deviceidle whitelist "+$pkg"
or set failed 1

echo "==> Verifying permissions via dumpsys"

set -l enabled_listeners (adb -s $tv shell settings get secure enabled_notification_listeners 2>/dev/null | string trim)
set -l nls_dump (adb -s $tv shell dumpsys notification --noredact 2>/dev/null)
if string match -q "*$nls_component*" -- $enabled_listeners; or string match -q "*$nls_component*" -- $nls_dump
    echo "  [OK] NotificationListener enabled: $nls_component"
else
    echo "  [FAIL] NotificationListener NOT enabled (enabled_notification_listeners=$enabled_listeners)" >&2
    set failed 1
end

set -l usage_out (adb -s $tv shell appops get $pkg GET_USAGE_STATS 2>/dev/null | string trim)
if string match -q "*allow*" -- $usage_out
    echo "  [OK] GET_USAGE_STATS: $usage_out"
else
    echo "  [FAIL] GET_USAGE_STATS unexpected state: $usage_out" >&2
    set failed 1
end

set -l auto_out (adb -s $tv shell appops get $pkg AUTO_START 2>/dev/null | string trim)
if string match -q "*allow*" -- $auto_out
    echo "  [OK] AUTO_START: $auto_out"
else if string match -rq "No operations|Error|Unknown" -- $auto_out
    echo "  [WARN] AUTO_START: $auto_out"
else
    echo "  [FAIL] AUTO_START unexpected state: $auto_out" >&2
    set failed 1
end

set -l idle_out (adb -s $tv shell dumpsys deviceidle whitelist 2>/dev/null)
if string match -q "*$pkg*" -- $idle_out
    echo "  [OK] Doze whitelist contains $pkg"
else
    echo "  [FAIL] Doze whitelist does NOT contain $pkg" >&2
    set failed 1
end

if test $failed -ne 0
    echo "==> Completed with errors" >&2
    exit 1
end

echo "==> All permissions granted and verified"
