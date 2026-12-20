<#
.SYNOPSIS
    Build the debug APK (optional), connect over ADB, install, start via trampoline, and check key permissions.
.EXAMPLE
    .\scripts\sideload.ps1
    .\scripts\sideload.ps1 -Tv 10.90.20.202:5555 -SkipBuild
#>
param(
    [string]$Tv = $(if ($env:TV) { $env:TV } else { '10.90.20.202:5555' }),
    [string]$Pkg = $(if ($env:PKG) { $env:PKG } else { 'dev.atvbridge.tv' }),
    [switch]$SkipBuild,
    [switch]$NoStart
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

function Resolve-JavaHome {
    if ($env:JAVA_HOME -and (Test-Path (Join-Path $env:JAVA_HOME 'bin\java.exe'))) {
        return $env:JAVA_HOME
    }

    $javaCmd = Get-Command java -ErrorAction SilentlyContinue
    if ($javaCmd) {
        return (Split-Path -Parent (Split-Path -Parent $javaCmd.Source))
    }

    $candidates = @(
        "$env:LOCALAPPDATA\Programs\temurin-17",
        'C:\Program Files\Android\Android Studio\jbr'
    )
    $adoptiumDirs = Get-ChildItem 'C:\Program Files\Eclipse Adoptium' -Directory -Filter 'jdk-17*' -ErrorAction SilentlyContinue
    if ($adoptiumDirs) {
        $candidates += ($adoptiumDirs | Select-Object -ExpandProperty FullName)
    }
    $msDirs = Get-ChildItem 'C:\Program Files\Microsoft' -Directory -Filter 'jdk-17*' -ErrorAction SilentlyContinue
    if ($msDirs) {
        $candidates += ($msDirs | Select-Object -ExpandProperty FullName)
    }

    foreach ($dir in $candidates) {
        if ($dir -and (Test-Path (Join-Path $dir 'bin\java.exe'))) {
            return $dir
        }
    }

    throw 'Java 17 JDK not found. Set JAVA_HOME or install Temurin 17.'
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

$scriptDir = Split-Path -Parent $PSCommandPath
$repoRoot = Split-Path -Parent $scriptDir
$androidDir = Join-Path $repoRoot 'android'
$apkPath = Join-Path $androidDir 'app\build\outputs\apk\debug\app-debug.apk'
$nlsComponent = "$Pkg/$Pkg.listener.MediaNotificationListener"
$trampolineComponent = "$Pkg/.ui.StartBridgeActivity"

if (-not $SkipBuild) {
    Write-Host "==> Building debug APK in $androidDir"
    if (-not (Test-Path $androidDir)) {
        throw "Android directory not found: $androidDir"
    }
    $env:JAVA_HOME = Resolve-JavaHome
    Write-Host "    Using JAVA_HOME=$env:JAVA_HOME"

    Push-Location $androidDir
    try {
        $gradlew = Join-Path $androidDir 'gradlew.bat'
        if (Test-Path $gradlew) {
            & $gradlew assembleDebug
        } elseif (Get-Command gradle -ErrorAction SilentlyContinue) {
            gradle assembleDebug
        } else {
            throw 'Neither gradlew.bat nor gradle is available.'
        }
        if ($LASTEXITCODE -ne 0) {
            throw "Debug APK build failed (exit $LASTEXITCODE)"
        }
    } finally {
        Pop-Location
    }
}

if (-not (Test-Path $apkPath)) {
    throw "APK not found at $apkPath"
}

$adb = Resolve-AdbPath

Write-Host "==> Connecting to $Tv"
& $adb connect $Tv
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "==> Installing $apkPath"
& $adb -s $Tv install -r $apkPath
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

if (-not $NoStart) {
    Write-Host "==> Starting bridge via trampoline ($trampolineComponent)"
    & $adb -s $Tv shell am start -n $trampolineComponent
    Start-Sleep -Seconds 2
}

Write-Host "==> Checking permission status for $Pkg"
$enabledRaw = & $adb -s $Tv shell settings get secure enabled_notification_listeners 2>$null
$enabledText = if ($enabledRaw) { ($enabledRaw -join "`n").Trim() } else { '' }
$isLive = Test-ListenerLive -Adb $adb -Device $Tv -Component $nlsComponent
$needsSetup = $false

if ($enabledText.Contains($nlsComponent)) {
    if ($isLive) {
        Write-Host "  [OK] NotificationListener enabled and LIVE ($nlsComponent)"
    } else {
        Write-Warning "  [WARN] NotificationListener enabled but NOT live (unbound)"
        $needsSetup = $true
    }
} else {
    Write-Warning "  [WARN] NotificationListener not enabled ($nlsComponent)"
    $needsSetup = $true
}

$usageRaw = & $adb -s $Tv shell appops get $Pkg GET_USAGE_STATS 2>$null
$usageOut = if ($usageRaw) { ($usageRaw -join ' ').Trim() } else { '' }
if ($usageOut -match 'allow') {
    Write-Host "  [OK] GET_USAGE_STATS: $usageOut"
} else {
    Write-Warning "  [WARN] GET_USAGE_STATS: $usageOut"
    $needsSetup = $true
}

$autoRaw = & $adb -s $Tv shell appops get $Pkg AUTO_START 2>$null
$autoOut = if ($autoRaw) { ($autoRaw -join ' ').Trim() } else { '' }
if ($autoOut -match 'allow') {
    Write-Host "  [OK] AUTO_START: $autoOut"
} elseif ($autoOut -match 'ignore|deny') {
    Write-Warning "  [WARN] AUTO_START: $autoOut (TCL TclAppBoot will block boot/bind)"
    $needsSetup = $true
} else {
    Write-Host "  [INFO] AUTO_START: $autoOut"
}

$idleRaw = & $adb -s $Tv shell dumpsys deviceidle whitelist 2>$null
$idleText = if ($idleRaw) { $idleRaw -join "`n" } else { '' }
if ($idleText.Contains($Pkg)) {
    Write-Host "  [OK] Doze whitelist: present"
} else {
    Write-Warning "  [WARN] Doze whitelist: missing"
    $needsSetup = $true
}

if ($needsSetup) {
    Write-Host "    Run .\scripts\setup_permissions.ps1 -Tv $Tv -Pkg $Pkg" -ForegroundColor Yellow
}

Write-Host "==> Done"
