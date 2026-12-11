@echo off
setlocal enableextensions

echo Registering the workknacks terminal command...
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0register-cli.ps1"
if errorlevel 1 (
    echo.
    echo [ERROR] Could not register the command.
    pause
    exit /b 1
)
echo.
echo Done. Open a new terminal and run: workknacks
echo.
pause
exit /b 0
