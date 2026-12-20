<#
.SYNOPSIS
    Grant Notification Listener, Usage Stats fallback, TCL AUTO_START, and Doze whitelist via ADB, then verify.
.EXAMPLE
    .\scripts\setup_permissions.ps1
    .\scripts\setup_permissions.ps1 -Tv 10.90.20.202:5555 -Rebind
#>
param(
    [string]$Tv = $(if ($env:TV) { $env:TV } else { '10.90.20.202:5555' }),
    [string]$Pkg = $(if ($env:PKG) { $env:PKG } else { 'dev.atvbridge.tv' }),
    [switch]$Rebind
)

$ErrorActionPreference = 'Stop'

function Resolve-AdbPath {
    $cmd = Get-Command adb -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }

    $scriptDir = Split-Path -Parent $PSCommandPath
    $repoRoot = Split-Path -Parent $scriptDir
    $localProps = Join-Path $repoRoot 'android\local.properties'
    if (Test-Path $localProps) {
        $sdkLine = Get-Content $localProps | Where-Object { $_ -match '^sdk\.dir=' } | Select-Object -First 1
        if ($sdkLine) {
            $sdkDir = ($sdkLine -replace '^sdk\.dir=', '').Replace('\:', ':').Replace('\\', '\').Trim()
            $candidate = Join-Path $sdkDir 'platform-tools\adb.exe'
            if (Test-Path $candidate) { return $candidate }
        }
    }

    foreach ($base in @("$env:LOCALAPPDATA\Android\Sdk", $env:ANDROID_HOME, $env:ANDROID_SDK_ROOT)) {
        if ($base) {
            $candidate = Join-Path $base 'platform-tools\adb.exe'
            if (Test-Path $candidate) { return $candidate }
        }
    }

    throw 'adb.exe not found. Add platform-tools to PATH or set ANDROID_HOME.'
}

function Test-ListenerLive {
    param(
        [string]$Adb,
        [string]$Device,
        [string]$Component
    )
    $dump = & $Adb -s $Device shell dumpsys notification --noredact 2>$null
    if (-not $dump) { return $false }

    $inLiveSection = $false
    foreach ($line in $dump) {
        if ($line -match 'Live notification listeners') {
            $inLiveSection = $true
            continue
        }
        if ($inLiveSection -and $line -match 'Snoozed notification listeners') {
            break
        }
        if ($inLiveSection -and $line.Contains($Component)) {
            return $true
        }
    }
    return $false
}

$adb = Resolve-AdbPath
$nlsComponent = "$Pkg/$Pkg.listener.MediaNotificationListener"
$failed = $false

Write-Host "==> Connecting to $Tv"
& $adb connect $Tv
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "==> Granting Notification Listener access ($nlsComponent)"
& $adb -s $Tv shell cmd notification allow_listener $nlsComponent
if ($LASTEXITCODE -ne 0) { $failed = $true }

Write-Host "==> Granting GET_USAGE_STATS via appops"
& $adb -s $Tv shell appops set $Pkg GET_USAGE_STATS allow
if ($LASTEXITCODE -ne 0) { $failed = $true }

Write-Host "==> Granting AUTO_START via appops (TCL TclAppBoot)"
$autoStartOut = & $adb -s $Tv shell appops set $Pkg AUTO_START allow 2>&1
if ($LASTEXITCODE -ne 0) {
    Write-Warning "Could not set AUTO_START (may be unsupported on non-TCL TVs): $autoStartOut"
}

Write-Host "==> Adding $Pkg to Doze whitelist"
& $adb -s $Tv shell dumpsys deviceidle whitelist "+$Pkg"
if ($LASTEXITCODE -ne 0) { $failed = $true }

$isLive = Test-ListenerLive -Adb $adb -Device $Tv -Component $nlsComponent
if ($Rebind -or -not $isLive) {
    Write-Host "==> Bouncing Notification Listener to force bind"
    & $adb -s $Tv shell cmd notification disallow_listener $nlsComponent
    Start-Sleep -Seconds 1
    & $adb -s $Tv shell cmd notification allow_listener $nlsComponent
    Start-Sleep -Seconds 2
    $isLive = Test-ListenerLive -Adb $adb -Device $Tv -Component $nlsComponent
}

Write-Host "==> Verifying permissions via dumpsys"

$enabledRaw = & $adb -s $Tv shell settings get secure enabled_notification_listeners 2>$null
$enabledListeners = if ($enabledRaw) { ($enabledRaw -join "`n").Trim() } else { '' }
if ($enabledListeners.Contains($nlsComponent)) {
    Write-Host "  [OK] NotificationListener enabled: $nlsComponent"
} else {
    Write-Error "  [FAIL] NotificationListener NOT enabled (enabled_notification_listeners=$enabledListeners)" -ErrorAction Continue
    $failed = $true
}

if ($isLive) {
    Write-Host "  [OK] NotificationListener is LIVE (bound)"
} else {
    Write-Error "  [FAIL] NotificationListener is enabled but NOT live (unbound)" -ErrorAction Continue
    $failed = $true
}

$usageRaw = & $adb -s $Tv shell appops get $Pkg GET_USAGE_STATS 2>$null
$usageOut = if ($usageRaw) { ($usageRaw -join ' ').Trim() } else { '' }
if ($usageOut -match 'allow') {
    Write-Host "  [OK] GET_USAGE_STATS: $usageOut"
} else {
    Write-Error "  [FAIL] GET_USAGE_STATS unexpected state: $usageOut" -ErrorAction Continue
    $failed = $true
}

$autoRaw = & $adb -s $Tv shell appops get $Pkg AUTO_START 2>$null
$autoOut = if ($autoRaw) { ($autoRaw -join ' ').Trim() } else { '' }
if ($autoOut -match 'allow') {
    Write-Host "  [OK] AUTO_START: $autoOut"
} elseif ($autoOut -match 'No operations|Error|Unknown') {
    Write-Warning "  [WARN] AUTO_START: $autoOut"
} else {
    Write-Error "  [FAIL] AUTO_START unexpected state: $autoOut" -ErrorAction Continue
    $failed = $true
}

$idleRaw = & $adb -s $Tv shell dumpsys deviceidle whitelist 2>$null
$idleText = if ($idleRaw) { $idleRaw -join "`n" } else { '' }
if ($idleText.Contains($Pkg)) {
    Write-Host "  [OK] Doze whitelist contains $Pkg"
} else {
    Write-Error "  [FAIL] Doze whitelist does NOT contain $Pkg" -ErrorAction Continue
    $failed = $true
}

if ($failed) {
    Write-Host "==> Completed with errors" -ForegroundColor Red
    exit 1
}

Write-Host "==> All permissions granted and verified" -ForegroundColor Green
