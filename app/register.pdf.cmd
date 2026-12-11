@echo off
setlocal enableextensions

set "INSTALL_ROOT=%LOCALAPPDATA%\WorkKnacks\pdf-viewer"
set "INSTALL_APP=%INSTALL_ROOT%\app"
set "WORKKNACKS=%INSTALL_APP%\__main__.py"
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

set "ICON=%INSTALL_APP%\library\assets\pdf.ico"
if not exist "%~dp0library\pdfview.py" goto :copyfailed
if not exist "%~dp0library\assets\pdf.ico" goto :copyfailed
if not exist "%~dp0web\pdf-viewer.js" goto :copyfailed
if not exist "%~dp0web\pdf-viewer.css" goto :copyfailed
if not exist "%~dp0web\vendor\pdfjs\pdf.min.js" goto :copyfailed
if not exist "%INSTALL_APP%\library\assets" mkdir "%INSTALL_APP%\library\assets"
if not exist "%INSTALL_APP%\web\vendor" mkdir "%INSTALL_APP%\web\vendor"
copy /Y "%~dp0__main__.py" "%INSTALL_APP%\__main__.py" >nul
if errorlevel 1 goto :copyfailed
copy /Y "%~dp0__init__.py" "%INSTALL_APP%\__init__.py" >nul
if errorlevel 1 goto :copyfailed
copy /Y "%~dp0desktop.py" "%INSTALL_APP%\desktop.py" >nul
if errorlevel 1 goto :copyfailed
copy /Y "%~dp0library\__init__.py" "%INSTALL_APP%\library\__init__.py" >nul
if errorlevel 1 goto :copyfailed
copy /Y "%~dp0library\pdfview.py" "%INSTALL_APP%\library\pdfview.py" >nul
if errorlevel 1 goto :copyfailed
copy /Y "%~dp0library\assets\pdf.ico" "%ICON%" >nul
if errorlevel 1 goto :copyfailed
copy /Y "%~dp0web\pdf-viewer.js" "%INSTALL_APP%\web\pdf-viewer.js" >nul
if errorlevel 1 goto :copyfailed
copy /Y "%~dp0web\pdf-viewer.css" "%INSTALL_APP%\web\pdf-viewer.css" >nul
if errorlevel 1 goto :copyfailed
xcopy "%~dp0web\vendor\pdfjs" "%INSTALL_APP%\web\vendor\pdfjs\" /E /I /Y /Q >nul
if errorlevel 1 goto :copyfailed

echo Installing PDF viewer to %INSTALL_ROOT% ...
echo Using  : %PYW%
echo Script : %WORKKNACKS%
echo.

reg add "HKCU\Software\Classes\.pdf" /ve /t REG_SZ /d "WorkKnacks.PDF" /f >nul
reg add "HKCU\Software\Classes\.pdf\OpenWithProgids" /v "WorkKnacks.PDF" /t REG_SZ /d "" /f >nul
reg add "HKCU\Software\Classes\WorkKnacks.PDF" /ve /t REG_SZ /d "WorkKnacks PDF" /f >nul
reg add "HKCU\Software\Classes\WorkKnacks.PDF\DefaultIcon" /ve /t REG_SZ /d "\"%ICON%\",0" /f >nul
reg add "HKCU\Software\Classes\WorkKnacks.PDF\shell\open\command" /ve /t REG_SZ /d "\"%PYW%\" \"%WORKKNACKS%\" --pdf \"%%1\"" /f >nul
reg add "HKCU\Software\WorkKnacks\PDF\Capabilities" /v "ApplicationName" /t REG_SZ /d "WorkKnacks PDF" /f >nul
reg add "HKCU\Software\WorkKnacks\PDF\Capabilities" /v "ApplicationDescription" /t REG_SZ /d "WorkKnacks PDF Viewer" /f >nul
reg add "HKCU\Software\WorkKnacks\PDF\Capabilities\FileAssociations" /v ".pdf" /t REG_SZ /d "WorkKnacks.PDF" /f >nul
reg add "HKCU\Software\RegisteredApplications" /v "WorkKnacks.PDF" /t REG_SZ /d "Software\WorkKnacks\PDF\Capabilities" /f >nul

if exist "%~dp0clear-pdf-userchoice.ps1" (
    powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0clear-pdf-userchoice.ps1"
)
echo.

echo Done. WorkKnacks PDF viewer is registered for .pdf files.
echo If Windows still opens another app, follow the on-screen prompt once.
pause
exit /b 0

:nopython
echo [ERROR] Could not find python / pythonw in PATH.
echo         Install Python and enable "Add python.exe to PATH", then rerun.
pause
exit /b 1

:copyfailed
echo [ERROR] Could not copy the PDF viewer files.
pause
exit /b 1
