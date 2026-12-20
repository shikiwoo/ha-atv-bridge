<#
.SYNOPSIS
    Targeted ADB test and recovery scenarios for ha-atv-bridge.
.DESCRIPTION
    Scenarios:
      t1      Disallow NotificationListener to test recovery
      t2      Reboot TV and check post-boot service & listener state
      t3      Force-stop package and test FGS vs trampoline recovery
      t4      Dump FGS, appops, standby bucket, Doze whitelist, listener state, and recent logs
      rebind  Bounce disallow_listener -> sleep 1 -> allow_listener and verify live binding
      logs    Tail filtered logcat (Ctrl+C to stop)
.EXAMPLE
    .\scripts\test_scenarios.ps1 t4
    .\scripts\test_scenarios.ps1 rebind
    .\scripts\test_scenarios.ps1 logs -Tv 10.90.20.202:5555
#>
param(
    [Parameter(Mandatory = $true, Position = 0)]
    [ValidateSet('t1', 't2', 't3', 't4', 'rebind', 'logs')]
    [string]$Scenario,
    [string]$Tv = $(if ($env:TV) { $env:TV } else { '10.90.20.202:5555' }),
    [string]$Pkg = $(if ($env:PKG) { $env:PKG } else { 'dev.atvbridge.tv' })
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

& $adb connect $Tv
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

switch ($Scenario) {
    't1' {
        Write-Host "==> [T1] Disallowing NotificationListener: $nlsComponent"
        & $adb -s $Tv shell cmd notification disallow_listener $nlsComponent
        Write-Host "==> Current enabled_notification_listeners:"
        & $adb -s $Tv shell settings get secure enabled_notification_listeners
        Write-Host "==> Re-enable with: .\scripts\setup_permissions.ps1 -Tv $Tv -Pkg $Pkg"
    }

    't2' {
        Write-Host "==> [T2] Rebooting $Tv"
        & $adb -s $Tv reboot
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

        Write-Host "==> Waiting for boot completion (timeout: 120s)"
        $deadline = (Get-Date).AddSeconds(120)
        $ready = $false
        while ((Get-Date) -lt $deadline) {
            Start-Sleep -Seconds 3
            & $adb connect $Tv 2>$null | Out-Null
            $bootRaw = & $adb -s $Tv shell getprop sys.boot_completed 2>$null
            $bootDone = if ($bootRaw) { ($bootRaw -join '').Trim() } else { '' }
            if ($bootDone -eq '1') {
                $ready = $true
                break
            }
        }
        if (-not $ready) {
            throw 'TV did not finish booting within 120s'
        }

        Start-Sleep -Seconds 5
        Write-Host "==> Service status post-boot:"
        & $adb -s $Tv shell dumpsys activity services $fgsComponent
        Write-Host "==> Notification listener status post-boot:"
        $isLive = Test-ListenerLive -Adb $adb -Device $Tv -Component $nlsComponent
        if ($isLive) {
            Write-Host "  [OK] Listener is LIVE (bound)" -ForegroundColor Green
        } else {
            Write-Host "  [FAIL] Listener is NOT live (unbound)" -ForegroundColor Red
        }
        $notifDump = & $adb -s $Tv shell dumpsys notification --noredact 2>$null
        if ($notifDump) {
            $notifDump | Select-String -Pattern ([regex]::Escape($Pkg)) -Context 1, 2
        }
    }

    't3' {
        Write-Host "==> [T3] Force-stopping $Pkg"
        & $adb -s $Tv shell am force-stop $Pkg
        Start-Sleep -Seconds 2
        Write-Host "==> Process check (should be empty):"
        & $adb -s $Tv shell pidof $Pkg
        Write-Host "==> Attempting primary FGS start:"
        & $adb -s $Tv shell am start-foreground-service -n $fgsComponent
        Start-Sleep -Seconds 4
        $fgsCheck = (& $adb -s $Tv shell dumpsys activity services $fgsComponent 2>$null) -join "`n"
        if ($fgsCheck -match 'BridgeServerService') {
            Write-Host "  [OK] Primary FGS start succeeded" -ForegroundColor Green
        } else {
            Write-Warning "  [WARN] Primary FGS start did not bring up service; escalating to trampoline"
            & $adb -s $Tv shell am start -n $trampolineComponent
            Start-Sleep -Seconds 4
            & $adb -s $Tv shell dumpsys activity services $fgsComponent
        }
    }

    't4' {
        Write-Host "==> [T4] FGS / appops / standby / notification compat dump for $Pkg"
        Write-Host "--- Package PID ---"
        & $adb -s $Tv shell pidof $Pkg
        Write-Host "--- Activity Services ---"
        & $adb -s $Tv shell dumpsys activity services $Pkg
        Write-Host "--- AppOps ---"
        & $adb -s $Tv shell appops get $Pkg
        Write-Host "--- Standby Bucket ---"
        & $adb -s $Tv shell am get-standby-bucket $Pkg
        Write-Host "--- Doze Whitelist ---"
        $idleRaw = & $adb -s $Tv shell dumpsys deviceidle whitelist 2>$null
        if ($idleRaw) { $idleRaw | Select-String -Pattern ([regex]::Escape($Pkg)) }
        Write-Host "--- Enabled Notification Listeners ---"
        & $adb -s $Tv shell settings get secure enabled_notification_listeners
        Write-Host "--- Live Notification Listener ---"
        if (Test-ListenerLive -Adb $adb -Device $Tv -Component $nlsComponent) {
            Write-Host "  [OK] LIVE (bound)" -ForegroundColor Green
        } else {
            Write-Host "  [FAIL] NOT live (unbound)" -ForegroundColor Red
        }
        Write-Host "--- Recent compat / TclAppBoot log lines ---"
        $logRaw = & $adb -s $Tv logcat -d -v time 2>$null
        if ($logRaw) {
            $logRaw | Select-String -Pattern $logPattern | Select-Object -Last 60
        }
    }

    'rebind' {
        Write-Host "==> Bouncing NotificationListener: $nlsComponent"
        & $adb -s $Tv shell cmd notification disallow_listener $nlsComponent
        Start-Sleep -Seconds 1
        & $adb -s $Tv shell cmd notification allow_listener $nlsComponent
        Start-Sleep -Seconds 2
        if (Test-ListenerLive -Adb $adb -Device $Tv -Component $nlsComponent) {
            Write-Host "  [OK] NotificationListener is LIVE (bound)" -ForegroundColor Green
        } else {
            Write-Host "  [FAIL] NotificationListener is still NOT live (check appops AUTO_START)" -ForegroundColor Red
            exit 1
        }
    }

    'logs' {
        Write-Host "==> Tailing filtered logcat on $Tv (Ctrl+C to stop)"
        & $adb -s $Tv logcat -v time | Select-String -Pattern $logPattern
    }
}
