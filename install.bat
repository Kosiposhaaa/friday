@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion
cd /d "%~dp0"

set "INSTALL_MODE=full"
set "NO_PAUSE=0"
for %%A in (%*) do (
    if /I "%%~A"=="--core" set "INSTALL_MODE=core"
    if /I "%%~A"=="--full" set "INSTALL_MODE=full"
    if /I "%%~A"=="--no-pause" set "NO_PAUSE=1"
)

echo ==================================================
echo   Friday AI Assistant - Windows Installer
echo   Mode: !INSTALL_MODE!
echo ==================================================

set "PY_CMD="
py -3.11 -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>&1
if not errorlevel 1 set "PY_CMD=py -3.11"

if not defined PY_CMD (
    py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>&1
    if not errorlevel 1 set "PY_CMD=py -3"
)

if not defined PY_CMD (
    python -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>&1
    if not errorlevel 1 set "PY_CMD=python"
)

if not defined PY_CMD (
    echo [ERROR] Python 3.11+ not found.
    echo Download Python 3.11+ from https://www.python.org/downloads/ and check "Add python.exe to PATH".
    if "!NO_PAUSE!"=="0" pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo [1/4] Creating virtual environment .venv...
    %PY_CMD% -m venv .venv
    if errorlevel 1 (
        echo [ERROR] Failed to create .venv.
        if "!NO_PAUSE!"=="0" pause
        exit /b 1
    )
) else (
    echo [1/4] Using existing .venv...
)

echo [2/4] Updating pip...
".venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 (
    echo [WARN] pip self-upgrade failed, continuing with bundled pip...
)

echo [3/4] Installing dependencies ^(!INSTALL_MODE!^)...
if /I "!INSTALL_MODE!"=="core" (
    ".venv\Scripts\python.exe" -m pip install --prefer-binary -e .
    if errorlevel 1 (
        echo [ERROR] Core dependency installation failed.
        if "!NO_PAUSE!"=="0" pause
        exit /b 1
    )
) else (
    ".venv\Scripts\python.exe" -m pip install -r requirements.lock
    if errorlevel 1 (
        echo [WARN] requirements.lock failed for this Python build, falling back to requirements.txt...
        ".venv\Scripts\python.exe" -m pip install --prefer-binary -r requirements.txt
        if errorlevel 1 (
            echo [ERROR] Full dependency installation failed. Try: install.bat --core
            if "!NO_PAUSE!"=="0" pause
            exit /b 1
        )
    )
    ".venv\Scripts\python.exe" -m pip install --no-deps -e .
    if errorlevel 1 (
        echo [WARN] Editable metadata registration returned non-zero, continuing...
    )
)

if not exist ".env" (
    if exist ".env.example" (
        copy /Y ".env.example" ".env" >nul
        echo [INFO] Created .env from .env.example. Add your GEMINI_API_KEY in .env or in the Web Settings panel.
    )
)

echo [4/4] Running self-test (--selftest)...
".venv\Scripts\python.exe" -m friday.main --selftest
if errorlevel 1 (
    echo [WARN] --selftest reported warnings. Check output above.
)

echo.
echo Setup complete! Launch Friday with:
echo   launch_friday.pyw   (tray + desktop panel)
echo   scripts\start_friday.bat   (console mode)
if "!NO_PAUSE!"=="0" pause
exit /b 0
