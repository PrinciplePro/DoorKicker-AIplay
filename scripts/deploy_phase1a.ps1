<#
.SYNOPSIS
    Phase 1A one-click build, symtest.exe dry run, and dev deploy for dk2_ai_bridge.
.DESCRIPTION
    1. Configures and builds native/ with VS x64 + CMake + Ninja (default: Release, per dk2ml Rule R21).
    2. Runs dk2ml symtest.exe dry run against the real DoorKickers2.pdb (must exit 0).
    3. Deploys native/mod/mod.xml and build/dk2_ai_bridge.dll into
       %LOCALAPPDATA%\KillHouseGames\DoorKickers2\mods_upload\dk2_ai_bridge\ (never writes to the game install dir).
#>
param(
    [ValidateSet("Release", "RelWithDebInfo", "Debug")]
    [string]$Config = "Release",
    [string]$GameDir = "C:\Program Files (x86)\Steam\steamapps\common\DoorKickers2",
    [string]$SymTest = "",
    [switch]$SkipInstall
)

$ErrorActionPreference = "Stop"

$repoRoot = Split-Path $PSScriptRoot -Parent
$nativeDir = Join-Path $repoRoot "native"
$buildDir = Join-Path $repoRoot "build"
$dllPath = Join-Path $buildDir "dk2_ai_bridge.dll"

# Locate Visual Studio x64 environment
$vswhere = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe"
$vcvars = $null
if (Test-Path $vswhere) {
    $vsInstall = & $vswhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath | Select-Object -First 1
    if ($vsInstall) {
        $cand = Join-Path $vsInstall "VC\Auxiliary\Build\vcvars64.bat"
        if (Test-Path $cand) { $vcvars = $cand }
    }
}
if (-not $vcvars) {
    $fallback = "C:\Program Files\Microsoft Visual Studio\18\Community\VC\Auxiliary\Build\vcvars64.bat"
    if (Test-Path $fallback) { $vcvars = $fallback }
}
if (-not $vcvars) {
    throw "Visual Studio x64 build tools (vcvars64.bat) not found."
}

Write-Host "[1/3] Building dk2_ai_bridge ($Config) via CMake + Ninja..." -ForegroundColor Cyan
$cmdLine = "`"$vcvars`" >nul && cmake -S `"$nativeDir`" -B `"$buildDir`" -G Ninja -DCMAKE_BUILD_TYPE=$Config && cmake --build `"$buildDir`""
cmd /c $cmdLine
if ($LASTEXITCODE -ne 0) {
    throw "Build failed with exit code $LASTEXITCODE"
}
if (-not (Test-Path $dllPath)) {
    throw "Expected output DLL not found: $dllPath"
}

Write-Host "[2/3] Running dk2ml symtest.exe dry run against DoorKickers2.pdb..." -ForegroundColor Cyan
if (-not $SymTest) {
    $SymTest = Join-Path $repoRoot "_reference\dk2ml-template-for-devs-v2.1.0\tools\symtest.exe"
}
if (-not (Test-Path $SymTest)) {
    throw "symtest.exe not found at $SymTest (pass -SymTest <path>)"
}
& $SymTest $GameDir $dllPath
if ($LASTEXITCODE -ne 0) {
    throw "symtest.exe dry run failed with exit code $LASTEXITCODE"
}

if ($SkipInstall) {
    Write-Host "[3/3] -SkipInstall specified; skipping deployment to mods_upload." -ForegroundColor Yellow
    exit 0
}

if (Get-Process -Name "DoorKickers2" -ErrorAction SilentlyContinue) {
    throw "DoorKickers2.exe is currently running (locks the DLL). Please close the game first and re-run."
}

$targetDir = Join-Path $env:LOCALAPPDATA "KillHouseGames\DoorKickers2\mods_upload\dk2_ai_bridge"
$targetNative = Join-Path $targetDir "native"
Write-Host "[3/3] Deploying mod.xml and dk2_ai_bridge.dll to $targetDir ..." -ForegroundColor Cyan
New-Item -ItemType Directory -Force $targetNative | Out-Null
Copy-Item (Join-Path $nativeDir "mod\*") $targetDir -Recurse -Force
Copy-Item $dllPath $targetNative -Force

Write-Host ""
Write-Host "Deploy OK!" -ForegroundColor Green
Write-Host "  Mod folder : $targetDir"
Write-Host "  Plugin DLL : $(Join-Path $targetNative 'dk2_ai_bridge.dll')"
Write-Host "  Log file   : $env:LOCALAPPDATA\KillHouseGames\DoorKickers2\dk2ml\dk2ml.log"
Write-Host "  Next step  : Start DoorKickers2.exe (unsandboxed), enable 'DK2 AI Bridge (Phase 1A)' in Mods menu (once), restart game, then run: py scripts\smoke_phase1a.py"
