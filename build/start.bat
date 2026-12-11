@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"

if exist ".venv\Scripts\activate.bat" (
    call ".venv\Scripts\activate.bat"
) else if exist "..\.venv\Scripts\activate.bat" (
    call "..\.venv\Scripts\activate.bat"
)

set "FORCE_DEV=0"
if /I "%~1"=="--dev" set "FORCE_DEV=1"

set "HAS_PYD=0"
if exist "ora_compare" (
    for /r "ora_compare" %%F in (*.pyd) do (
        set "HAS_PYD=1"
        goto :check_done
    )
)
:check_done

if "%FORCE_DEV%"=="0" if "%HAS_PYD%"=="1" if exist "launch.py" (
    echo [START] Menjalankan aplikasi dalam mode BUILD ^(.pyd^)...
    python launch.py
    if errorlevel 1 (
        echo [ERROR] Aplikasi berhenti dengan error.
        pause
        exit /b 1
    )
    exit /b 0
)

if exist "..\src\ora_compare" (
    echo [START] File .pyd belum ditemukan ^(atau mode --dev aktif^), menjalankan dari ..\src\ ...
    set "PYTHONPATH=%~dp0..\src"
    python -m ora_compare
    if errorlevel 1 (
        if exist "..\src\ora_compare\main.py" (
            python ..\src\ora_compare\main.py
        ) else (
            echo [ERROR] Gagal menjalankan aplikasi dari ..\src\.
            pause
            exit /b 1
        )
    )
    exit /b 0
)

echo [ERROR] File binary .pyd tidak ditemukan di folder ora_compare\.
pause
exit /b 1