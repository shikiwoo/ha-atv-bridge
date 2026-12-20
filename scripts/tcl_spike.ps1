<#
.SYNOPSIS
    Phase 0 TCL reboot & TclAppBoot diagnostic script.
    Reboots the TV, waits for ADB, captures filtered logcat, checks whether
    BridgeServerService and MediaNotificationListener started automatically,
    and compares direct FGS start vs StartBridgeActivity trampoline launch.
.EXAMPLE
    .\scripts\tcl_spike.ps1
    .\scripts\tcl_spike.ps1 -Tv 10.90.20.202:5555 -WaitSeconds 120 -CaptureSeconds 20
#>
param(
    [string]$Tv = $(if ($env:TV) { $env:TV } else { '10.90.20.202:5555' }),
    [string]$Pkg = $(if ($env:PKG) { $env:PKG } else { 'dev.atvbridge.tv' }),
    [int]$WaitSeconds = 120,
    [int]$CaptureSeconds = 20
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
$fgsComponent = "$Pkg/.service.BridgeServerService"
$trampolineComponent = "$Pkg/.ui.StartBridgeActivity"
$nlsComponent = "$Pkg/$Pkg.listener.MediaNotificationListener"
$logPattern = 'TclAppBoot|atvbridge|NotificationListener|ForegroundService|MediaNotifListener|BridgeServerService|BridgeHttpServer'
$logFile = Join-Path ([System.IO.Path]::GetTempPath()) ("tcl_spike_logcat_{0}.txt" -f (Get-Date -Format 'yyyyMMdd_HHmmss'))

Write-Host "==> Phase 0 TCL spike starting against $Tv ($Pkg)"
Write-Host "==> Logcat output will be saved to $logFile"

& $adb connect $Tv
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "==> Pre-reboot service status:"
$preSvc = & $adb -s $Tv shell dumpsys activity services $Pkg 2>$null
if ($preSvc) {
    $preSvc | Select-String -Pattern '(ServiceRecord|app=ProcessRecord)'
}

Write-Host "==> Rebooting $Tv"
& $adb -s $Tv reboot
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "==> Waiting for ADB reconnection (timeout: ${WaitSeconds}s)"
$deadline = (Get-Date).AddSeconds($WaitSeconds)
$reconnected = $false
while ((Get-Date) -lt $deadline) {
    Start-Sleep -Seconds 3
    & $adb connect $Tv 2>$null | Out-Null
    $stateRaw = & $adb -s $Tv get-state 2>$null
    $state = if ($stateRaw) { ($stateRaw -join '').Trim() } else { '' }
    if ($state -eq 'device') {
        $bootRaw = & $adb -s $Tv shell getprop sys.boot_completed 2>$null
        $bootDone = if ($bootRaw) { ($bootRaw -join '').Trim() } else { '' }
        if ($bootDone -eq '1') {
            $reconnected = $true
            break
        }
    }
}

if (-not $reconnected) {
    throw "TV did not finish booting and reconnect over ADB within ${WaitSeconds}s"
}

Write-Host "==> TV booted and ADB is ready; capturing logcat for ${CaptureSeconds}s"
Start-Sleep -Seconds $CaptureSeconds
$rawLog = & $adb -s $Tv logcat -d -v time 2>$null
$matchedLines = @()
if ($rawLog) {
    $matchedLines = $rawLog | Where-Object { $_ -match $logPattern }
}
$matchedLines | Out-File -FilePath $logFile -Encoding utf8
Write-Host "==> Captured $($matchedLines.Count) matching log lines"

Write-Host "==> Checking if BridgeServerService and listener auto-started after reboot"
$autoSvc = (& $adb -s $Tv shell dumpsys activity services $fgsComponent 2>$null) -join "`n"
if ($autoSvc -match 'BridgeServerService') {
    Write-Host "  [AUTO-START OK] BridgeServerService is running after reboot" -ForegroundColor Green
} else {
    Write-Host "  [AUTO-START BLOCKED/ABSENT] BridgeServerService is NOT running after reboot" -ForegroundColor Yellow
}

if (Test-ListenerLive -Adb $adb -Device $Tv -Component $nlsComponent) {
    Write-Host "  [LISTENER OK] MediaNotificationListener is LIVE after reboot" -ForegroundColor Green
} else {
    Write-Host "  [LISTENER UNBOUND] MediaNotificationListener is NOT live after reboot" -ForegroundColor Red
}

Write-Host "==> Testing direct FGS launch (am start-foreground-service)"
& $adb -s $Tv shell am force-stop $Pkg 2>$null | Out-Null
Start-Sleep -Seconds 2
$fgsOut = (& $adb -s $Tv shell am start-foreground-service -n $fgsComponent 2>&1) -join ' '
Write-Host "  Output: $fgsOut"
Start-Sleep -Seconds 4
$fgsCheck = (& $adb -s $Tv shell dumpsys activity services $fgsComponent 2>$null) -join "`n"
if ($fgsCheck -match 'BridgeServerService') {
    Write-Host "  [FGS OK] BridgeServerService started via am start-foreground-service" -ForegroundColor Green
} else {
    Write-Host "  [FGS FAILED] BridgeServerService did NOT start via direct FGS command" -ForegroundColor Yellow
}

Write-Host "==> Testing trampoline launch (am start StartBridgeActivity)"
& $adb -s $Tv shell am force-stop $Pkg 2>$null | Out-Null
Start-Sleep -Seconds 2
$trampOut = (& $adb -s $Tv shell am start -n $trampolineComponent 2>&1) -join ' '
Write-Host "  Output: $trampOut"
Start-Sleep -Seconds 4
$trampCheck = (& $adb -s $Tv shell dumpsys activity services $fgsComponent 2>$null) -join "`n"
if ($trampCheck -match 'BridgeServerService') {
    Write-Host "  [TRAMPOLINE OK] BridgeServerService started via StartBridgeActivity" -ForegroundColor Green
} else {
    Write-Host "  [TRAMPOLINE FAILED] BridgeServerService did NOT start via trampoline" -ForegroundColor Red
}

Write-Host "==> Summary logcat tail (last 40 lines):"
if ($matchedLines.Count -gt 0) {
    $matchedLines | Select-Object -Last 40
} else {
    Write-Host "  (no matching log lines captured)"
}
Write-Host "==> Full filtered logcat saved at: $logFile"
