@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title WorkKnacks
chcp 65001 >nul
echo.
echo [WorkKnacks] Starting...
echo.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0app\serve.ps1"
set "CODE=%ERRORLEVEL%"
echo.
if not "%CODE%"=="0" echo [WorkKnacks] Exit code %CODE%.
echo [WorkKnacks] Press any key to close.
pause >nul
exit /b %CODE%
