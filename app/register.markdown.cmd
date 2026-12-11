@echo off
setlocal enableextensions

set "INSTALL_ROOT=%LOCALAPPDATA%\WorkKnacks\md-editor"
set "INSTALL_APP=%INSTALL_ROOT%\app"
set "WORKKNACKS=%INSTALL_APP%\__main__.py"
set "ICON=%INSTALL_APP%\library\assets\markdown.ico"
set "PY="
set "PYW="

for /d %%D in ("C:\Program Files\Python*") do (
    if exist "%%D\pythonw.exe" set "PYW=%%D\pythonw.exe"
    if exist "%%D\python.exe" set "PY=%%D\python.exe"
)
if not defined PYW for /f "delims=" %%i in ('where pythonw 2^>nul') do if not defined PYW set "PYW=%%i"
if not defined PY  for /f "delims=" %%i in ('where python 2^>nul')  do if not defined PY  set "PY=%%i"
if not defined PY goto :nopython
if not defined PYW set "PYW=%PY%"

if not exist "%~dp0library\assets\markdown.ico" goto :copyfailed
if not exist "%INSTALL_APP%\core" mkdir "%INSTALL_APP%\core"
if not exist "%INSTALL_APP%\library" mkdir "%INSTALL_APP%\library"
copy /Y "%~dp0__main__.py" "%INSTALL_APP%\__main__.py" >nul
copy /Y "%~dp0__init__.py" "%INSTALL_APP%\__init__.py" >nul
copy /Y "%~dp0desktop.py" "%INSTALL_APP%\desktop.py" >nul
copy /Y "%~dp0core\__init__.py" "%INSTALL_APP%\core\__init__.py" >nul
copy /Y "%~dp0core\atomic_io.py" "%INSTALL_APP%\core\atomic_io.py" >nul
copy /Y "%~dp0library\__init__.py" "%INSTALL_APP%\library\__init__.py" >nul
copy /Y "%~dp0library\md.py" "%INSTALL_APP%\library\md.py" >nul
if exist "%~dp0library\assets" (
    xcopy "%~dp0library\assets" "%INSTALL_APP%\library\assets\" /E /I /Y /Q >nul
)

echo Installing Markdown editor to %INSTALL_ROOT% ...
echo Downloading Markdown editor resources...
"%PY%" "%WORKKNACKS%" --prepare-markdown-assets
if errorlevel 1 goto :downloadfailed

echo Using  : %PYW%
echo Script : %WORKKNACKS%
echo.

reg add "HKCU\Software\Classes\.md"            /ve /t REG_SZ /d "WorkKnacks.Markdown" /f >nul
reg add "HKCU\Software\Classes\.markdown"      /ve /t REG_SZ /d "WorkKnacks.Markdown" /f >nul
reg add "HKCU\Software\Classes\WorkKnacks.Markdown" /ve /t REG_SZ /d "WorkKnacks Markdown" /f >nul
reg add "HKCU\Software\Classes\WorkKnacks.Markdown\DefaultIcon" /ve /t REG_SZ /d "\"%ICON%\",0" /f >nul
reg add "HKCU\Software\Classes\WorkKnacks.Markdown\shell\open\command" /ve /t REG_SZ /d "\"%PYW%\" \"%WORKKNACKS%\" --markdown \"%%1\"" /f >nul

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

:copyfailed
echo [ERROR] Could not copy the Markdown editor files.
pause
exit /b 1

:downloadfailed
echo [ERROR] Could not download the Markdown editor resources.
echo         Check the network connection and rerun this script.
pause
exit /b 1
