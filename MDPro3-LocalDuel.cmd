@echo off
setlocal
cd /d "%~dp0"
set "PYTHONDONTWRITEBYTECODE=1"
where python >nul 2>&1
if not errorlevel 1 (
    python "%~dp0LocalDuel\launcher.py"
) else (
    py -3 "%~dp0LocalDuel\launcher.py"
)
if errorlevel 1 pause
