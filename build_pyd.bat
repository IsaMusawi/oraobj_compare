@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"

if exist "build\.venv\Scripts\activate.bat" (
    call "build\.venv\Scripts\activate.bat"
) else if exist ".venv\Scripts\activate.bat" (
    call ".venv\Scripts\activate.bat"
)

set "ENGINE=cython"
if /I "%~1"=="nuitka" set "ENGINE=nuitka"

echo ============================================================
echo  Building .pyd Modules (Engine: %ENGINE%)
echo ============================================================

python -c "import %ENGINE%" >nul 2>&1
if errorlevel 1 (
    echo [INFO] %ENGINE% belum terinstal, menginstal %ENGINE% ...
    pip install %ENGINE%
    if errorlevel 1 (
        echo [ERROR] Gagal menginstal %ENGINE%.
        pause
        exit /b 1
    )
)

python scripts\build_pyd.py --engine %ENGINE%
if errorlevel 1 (
    echo.
    echo [ERROR] Proses build .pyd gagal.
    echo         Pastikan build\create_env.bat sudah dijalankan dan
    echo         Microsoft C++ Build Tools terinstal di Windows.
    pause
    exit /b 1
)

echo.
pause