@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title WorkKnacks Setup
chcp 65001 >nul
echo.
echo   Installing dependencies...
echo.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0app\bootstrap.ps1" -Install
if errorlevel 1 (
  echo.
  echo   Installation failed. Read the message above.
  echo.
  pause
  exit /b 1
)
echo.
echo   Done. Use start.bat or run "workknacks" in a new terminal.
echo.
timeout /t 4 >nul
exit /b 0
