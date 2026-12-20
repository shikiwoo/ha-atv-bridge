#!/usr/bin/env fish
# Build the debug APK, connect over ADB, install, and check key permissions.

set -l default_tv 10.90.20.202:5555
set -l default_pkg dev.atvbridge.tv

if set -q TV
    set default_tv $TV
end
if set -q PKG
    set default_pkg $PKG
end

argparse 't/tv=' 'p/pkg=' 'skip-build' 'h/help' -- $argv
or exit 1

if set -q _flag_help
    echo "Usage: sideload.fish [--tv HOST:PORT] [--pkg PACKAGE] [--skip-build]"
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
set -l script_dir (status dirname)
set -l repo_root (realpath "$script_dir/..")
set -l android_dir "$repo_root/android"
set -l apk_path "$android_dir/app/build/outputs/apk/debug/app-debug.apk"

if not set -q _flag_skip_build
    echo "==> Building debug APK in $android_dir"
    if not test -d "$android_dir"
        echo "Error: Android directory not found: $android_dir" >&2
        exit 1
    end
    pushd "$android_dir"
    if test -x ./gradlew
        ./gradlew assembleDebug
    else if type -q gradle
        gradle assembleDebug
    else
        echo "Error: Neither ./gradlew nor gradle is available" >&2
        popd
        exit 1
    end
    set -l build_status $status
    popd
    if test $build_status -ne 0
        echo "Error: Debug APK build failed (exit $build_status)" >&2
        exit $build_status
    end
end

if not test -f "$apk_path"
    echo "Error: APK not found at $apk_path" >&2
    exit 1
end

echo "==> Connecting to $tv"
adb connect $tv
or exit 1

echo "==> Installing $apk_path"
adb -s $tv install -r "$apk_path"
or exit 1

echo "==> Checking permission status for $pkg"
set -l nls_dump (adb -s $tv shell dumpsys notification --noredact 2>/dev/null)
if string match -q "*$nls_component*" -- $nls_dump
    echo "  [OK] NotificationListener entry present ($nls_component)"
else
    echo "  [WARN] NotificationListener not found in dumpsys notification"
    echo "         Run ./scripts/setup_permissions.fish --tv $tv --pkg $pkg"
end

set -l usage_out (adb -s $tv shell appops get $pkg GET_USAGE_STATS 2>/dev/null)
if string match -q "*allow*" -- $usage_out
    echo "  [OK] GET_USAGE_STATS: allow"
else
    echo "  [WARN] GET_USAGE_STATS: $usage_out"
end

set -l idle_out (adb -s $tv shell dumpsys deviceidle whitelist 2>/dev/null)
if string match -q "*$pkg*" -- $idle_out
    echo "  [OK] Doze whitelist: present"
else
    echo "  [WARN] Doze whitelist: missing"
end

echo "==> Done"
