param(
    [string]$PythonExe = "",
    [string]$ModelsSource = "",
    [string]$GuiExeSource = "",
    [switch]$SkipInstaller,
    [switch]$KeepStage
)

$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $Root

if (-not $PythonExe) {
    if (Test-Path (Join-Path $Root ".venv\Scripts\python.exe")) {
        $PythonExe = Join-Path $Root ".venv\Scripts\python.exe"
    }
}

if (-not $PythonExe -or -not (Test-Path $PythonExe)) {
    Write-Host "[ERROR] python.exe not found in .venv. Run install.bat first." -ForegroundColor Red
    exit 1
}

& $PythonExe -c "import PyInstaller" 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Host "[ERROR] pyinstaller not installed for $PythonExe." -ForegroundColor Red
    Write-Host "Install it with: $PythonExe -m pip install pyinstaller" -ForegroundColor Yellow
    exit 1
}

if (-not $ModelsSource) {
    if (Test-Path (Join-Path $Root "models")) {
        $ModelsSource = Join-Path $Root "models"
    }
}

$UserSuppliedGuiExe = [bool]$GuiExeSource
if (-not $GuiExeSource) {
    if (Test-Path (Join-Path $Root "friday-settings.exe")) {
        $GuiExeSource = Join-Path $Root "friday-settings.exe"
    } elseif (Test-Path (Join-Path $Root "desktop_app\target\release\friday-settings.exe")) {
        $GuiExeSource = (Resolve-Path (Join-Path $Root "desktop_app\target\release\friday-settings.exe")).Path
    }
}

$StageModels = Join-Path $Root "release_models"
if (Test-Path $StageModels) {
    Remove-Item -Recurse -Force $StageModels
}
New-Item -ItemType Directory -Force -Path $StageModels | Out-Null

Write-Host "[stage] Generating release_models\friday.ico..." -ForegroundColor Cyan
$icoTarget = Join-Path $StageModels "friday.ico"
& $PythonExe -c "import sys; sys.path.insert(0, r'$Root'); from pathlib import Path; from friday.ui.tray import build_friday_ico_bytes; Path(r'$icoTarget').write_bytes(build_friday_ico_bytes())"
if ($LASTEXITCODE -ne 0) {
    Write-Host "[ERROR] Failed to generate friday.ico." -ForegroundColor Red
    exit 1
}

$DesktopAppDir = Join-Path $Root "desktop_app"
if (-not $UserSuppliedGuiExe -and (Test-Path (Join-Path $DesktopAppDir "Cargo.toml")) -and (Get-Command "cargo" -ErrorAction SilentlyContinue)) {
    Copy-Item -Force $icoTarget (Join-Path $DesktopAppDir "friday.ico")
    Write-Host "[build] Rebuilding friday-settings.exe with embedded icon..." -ForegroundColor Cyan
    Push-Location $DesktopAppDir
    try {
        & cargo build --release
        if ($LASTEXITCODE -ne 0) {
            Write-Host "[ERROR] cargo build --release failed." -ForegroundColor Red
            exit $LASTEXITCODE
        }
    } finally {
        Pop-Location
    }
    $BuiltGuiExe = Join-Path $DesktopAppDir "target\release\friday-settings.exe"
    if (Test-Path $BuiltGuiExe) {
        $GuiExeSource = $BuiltGuiExe
    }
}

$RequiredModels = @("gigaam-v4-rnnt-stream", "vosk-model-small-ru-0.22", "voiceprint")
if ($ModelsSource -and (Test-Path $ModelsSource)) {
    foreach ($m in $RequiredModels) {
        $srcDir = Join-Path $ModelsSource $m
        if (Test-Path $srcDir) {
            Write-Host "[stage] Copying model $m..." -ForegroundColor Cyan
            Copy-Item -Recurse -Force $srcDir (Join-Path $StageModels $m)
        } else {
            Write-Host "[warn] Model not found: $srcDir" -ForegroundColor Yellow
        }
    }
} else {
    Write-Host "[warn] ModelsSource not found; installer will build without offline models." -ForegroundColor Yellow
}

$CopiedGuiToRoot = $false
$RootGuiExe = Join-Path $Root "friday-settings.exe"
if ($GuiExeSource -and (Test-Path $GuiExeSource) -and ($GuiExeSource -ne $RootGuiExe)) {
    Write-Host "[stage] Copying friday-settings.exe..." -ForegroundColor Cyan
    Copy-Item -Force $GuiExeSource $RootGuiExe
    $CopiedGuiToRoot = $true
}

Write-Host "[build] Running PyInstaller (scripts\friday.spec)..." -ForegroundColor Cyan
& $PythonExe -m PyInstaller (Join-Path $Root "scripts\friday.spec") --noconfirm --clean
if ($LASTEXITCODE -ne 0) {
    Write-Host "[ERROR] PyInstaller build failed." -ForegroundColor Red
    exit $LASTEXITCODE
}

if (-not $SkipInstaller) {
    $Iscc = $null
    $IsccCmd = Get-Command "ISCC.exe" -ErrorAction SilentlyContinue
    if ($IsccCmd) {
        $Iscc = $IsccCmd.Source
    } else {
        foreach ($cand in @(
            "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
            "C:\Program Files\Inno Setup 6\ISCC.exe",
            (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe")
        )) {
            if ($cand -and (Test-Path $cand)) {
                $Iscc = $cand
                break
            }
        }
    }

    if (-not $Iscc) {
        Write-Host "[WARN] Inno Setup 6 (ISCC.exe) not found." -ForegroundColor Yellow
        Write-Host "Install it with: winget install JRSoftware.InnoSetup" -ForegroundColor Yellow
        Write-Host "Then run ISCC.exe scripts\friday_setup.iss" -ForegroundColor Yellow
    } else {
        Write-Host "[installer] Building release\FridaySetup.exe via ISCC..." -ForegroundColor Cyan
        & $Iscc (Join-Path $Root "scripts\friday_setup.iss")
        if ($LASTEXITCODE -ne 0) {
            Write-Host "[ERROR] Inno Setup build failed." -ForegroundColor Red
            exit $LASTEXITCODE
        }
        Write-Host "[OK] Installer ready at release\FridaySetup.exe" -ForegroundColor Green
    }
} else {
    Write-Host "[done] PyInstaller bundle ready at dist\Friday (installer skipped)." -ForegroundColor Green
}

if (-not $KeepStage) {
    if ($CopiedGuiToRoot -and (Test-Path $RootGuiExe)) {
        Remove-Item -Force $RootGuiExe
    }
    if (Test-Path $StageModels) {
        Remove-Item -Recurse -Force $StageModels
    }
}
