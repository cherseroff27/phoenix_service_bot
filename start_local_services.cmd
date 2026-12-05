@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo ERROR: .venv\Scripts\python.exe not found.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -m scripts.run_local_services
set "EXIT_CODE=%ERRORLEVEL%"
if not "%EXIT_CODE%"=="0" (
    echo Launcher exited with code %EXIT_CODE%.
    pause
)
exit /b %EXIT_CODE%
