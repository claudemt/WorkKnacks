@echo off
setlocal enableextensions
rem =================================================================
rem  register.markdown.cmd
rem  Make the WorkKnacks Markdown editor the default handler for .md files.
rem  Writes per-user HKCU entries (no administrator rights needed).
rem  Run once, then double-clicking any .md opens the live editor.
rem  (ASCII only on purpose: cmd parses this file with the OEM code
rem   page, so any non-ASCII byte could corrupt the lines.)
rem =================================================================

for %%i in ("%~dp0..\main.py") do set "WORKKNACKS=%%~fi"
set "PY="
set "PYW="

rem --- use python for setup; prefer pythonw for the registered opener.
rem      Prefer a real install under "C:\Program Files\Python*" first, so
rem      the registered command never points at a Store stub or a sandbox
rem      runtime that can vanish from PATH. Fall back to PATH only then. ---
for /d %%D in ("C:\Program Files\Python*") do (
    if exist "%%D\pythonw.exe" set "PYW=%%D\pythonw.exe"
    if exist "%%D\python.exe" set "PY=%%D\python.exe"
)
if not defined PYW for /f "delims=" %%i in ('where pythonw 2^>nul') do if not defined PYW set "PYW=%%i"
if not defined PY  for /f "delims=" %%i in ('where python 2^>nul')  do if not defined PY  set "PY=%%i"
if not defined PY goto :nopython
if not defined PYW set "PYW=%PY%"

echo Downloading Markdown editor resources...
"%PY%" "%WORKKNACKS%" --prepare-markdown-assets
if errorlevel 1 goto :downloadfailed

echo Using  : %PYW%
echo Script : %WORKKNACKS%
echo.

reg add "HKCU\Software\Classes\.md"            /ve /t REG_SZ /d "WorkKnacks.Markdown" /f >nul
reg add "HKCU\Software\Classes\.markdown"      /ve /t REG_SZ /d "WorkKnacks.Markdown" /f >nul
reg add "HKCU\Software\Classes\WorkKnacks.Markdown" /ve /t REG_SZ /d "WorkKnacks Markdown" /f >nul
reg add "HKCU\Software\Classes\WorkKnacks.Markdown\shell\open\command" /ve /t REG_SZ /d "\"%PYW%\" \"%WORKKNACKS%\" --markdown \"%%1\"" /f >nul

rem --- drop any stale "Open with" override (UserChoice) from
rem      FileExts; if present it outranks the class mapping above,
rem      and reg.exe cannot remove it (protected ACL), so use the
rem      PowerShell helper next to this script ---
if exist "%~dp0clear-userchoice.ps1" (
    powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0clear-userchoice.ps1"
)
echo.

echo Done. Double-clicking any .md / .markdown will now open the WorkKnacks editor.
echo.
echo If it does not take effect right away:
echo   - right-click a .md file, Open with, pick WorkKnacks Markdown, tick "Always use"
echo   - or restart Windows Explorer (task manager) / log off and back on
pause
exit /b 0

:nopython
echo [ERROR] Could not find python / pythonw in PATH.
echo         Install Python and enable "Add python.exe to PATH", then rerun.
pause
exit /b 1

:downloadfailed
echo [ERROR] Could not download the Markdown editor resources.
echo         Check the network connection and rerun this script.
pause
exit /b 1
