@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"

set "ENGINE=cython"
if /I "%~1"=="nuitka" set "ENGINE=nuitka"

echo ============================================================
echo  Setup Virtual Environment - Oracle Object Comparator
echo ============================================================

where python >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python tidak ditemukan di PATH. Install Python terlebih dahulu.
    pause
    exit /b 1
)

for /f "tokens=*" %%V in ('python --version') do echo [INFO] Menggunakan %%V

if not exist ".venv\Scripts\python.exe" (
    echo [1/3] Membuat virtual environment di build\.venv ...
    python -m venv .venv
    if errorlevel 1 (
        echo [ERROR] Gagal membuat virtual environment.
        pause
        exit /b 1
    )
) else (
    echo [1/3] Virtual environment .venv sudah ada, melewati pembuatan...
)

call ".venv\Scripts\activate.bat"

echo [2/3] Upgrade pip, setuptools, dan wheel ...
python -m pip install --upgrade pip setuptools wheel
if errorlevel 1 (
    echo [ERROR] Gagal upgrade pip/setuptools.
    pause
    exit /b 1
)

echo [3/3] Install dependencies aplikasi ...
if exist "requirements.txt" (
    pip install -r requirements.txt
    if errorlevel 1 (
        echo [ERROR] Gagal install dari requirements.txt.
        pause
        exit /b 1
    )
) else if exist "..\requirements.txt" (
    pip install -r ..\requirements.txt
    if errorlevel 1 (
        echo [ERROR] Gagal install dari ..\requirements.txt.
        pause
        exit /b 1
    )
) else (
    pip install PySide6 oracledb openpyxl
    if errorlevel 1 (
        echo [ERROR] Gagal install library utama.
        pause
        exit /b 1
    )
)

if exist "..\src\ora_compare" (
    echo [DEV] Source folder terdeteksi, install compiler: %ENGINE% ...
    pip install %ENGINE%
    if errorlevel 1 (
        echo [ERROR] Gagal install %ENGINE%.
        pause
        exit /b 1
    )
)

echo.
echo [SUCCESS] Environment siap digunakan!
echo  - Jalankan start.bat di dalam folder ini untuk membuka aplikasi.
echo.
pause