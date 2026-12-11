param([switch]$Install)
$ErrorActionPreference = 'Stop'
$ProjectDir = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $ProjectDir
$RuntimeDir = Join-Path $ProjectDir 'runtime'
$VenvDir = Join-Path $RuntimeDir '.venv'
$PythonExe = Join-Path $VenvDir 'Scripts\python.exe'
$Requirements = Join-Path $ProjectDir 'requirements.txt'
$OptionalRequirements = Join-Path $ProjectDir 'config\requirements-optional.txt'
$InstallLog = Join-Path $RuntimeDir 'install.log'
$Stamp = Join-Path $RuntimeDir '.installed'
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
$env:WORKKNACKS_RUNTIME_DIR = $RuntimeDir
function Write-Banner([string]$Subtitle) {
    $Line = '=' * 48
    Write-Host ''
    Write-Host $Line -ForegroundColor Cyan
    Write-Host ('  WorkKnacks  |  ' + $Subtitle) -ForegroundColor Cyan
    Write-Host $Line -ForegroundColor Cyan
    Write-Host ''
}
function Write-Step([string]$Text) { Write-Host ('  - ' + $Text) -ForegroundColor Gray }
function Write-Ok([string]$Text) { Write-Host ('  ' + $Text) -ForegroundColor Green }
function Write-Err([string]$Text) { Write-Host ('  ' + $Text) -ForegroundColor Red }
function Get-Fingerprint {
    $hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $Requirements).Hash
    $version = (& $PythonExe -c 'import sys; print(sys.version)' 2>$null)
    return ($hash + ':' + $version.Trim())
}
function Test-CorePackages {
    & $PythonExe -c 'import fastapi, uvicorn, httpx, curl_cffi, mineru_open_api, markdown, pypdf, fitz' 2>$null
    return ($LASTEXITCODE -eq 0)
}
function Add-InstallSummary([string]$Line) {
    $stamp = Get-Date -Format 'yyyy-MM-dd HH:mm:ss'
    Add-Content -LiteralPath $InstallLog -Value ("[" + $stamp + "] " + $Line) -Encoding UTF8
}
function Ensure-Venv {
    if (Test-Path -LiteralPath $PythonExe) { return }
    Write-Step 'Creating Python environment...'
    $launcher = Get-Command py -ErrorAction SilentlyContinue
    if ($launcher) {
        & $launcher.Source -3 -m venv $VenvDir
    } else {
        $py = Get-Command python -ErrorAction SilentlyContinue
        if (-not $py) { throw 'Python not found. Install Python 3.10+ first.' }
        & $py.Source -m venv $VenvDir
    }
    if (-not (Test-Path -LiteralPath $PythonExe)) { throw 'Could not create the Python environment.' }
    & $PythonExe -m ensurepip --upgrade
}
function Install-OptionalPackages {
    if (-not (Test-Path -LiteralPath $OptionalRequirements)) { return }
    Write-Step 'Installing optional packages...'
    & $PythonExe -m pip install --disable-pip-version-check -r $OptionalRequirements
    if ($LASTEXITCODE -ne 0) {
        Write-Step 'Optional packages skipped.'
    }
}
function Register-Cli {
    $script = Join-Path $PSScriptRoot 'register-cli.ps1'
    if (-not (Test-Path -LiteralPath $script)) { return }
    try {
        & $script
    } catch {
        Write-Step ('Terminal command registration skipped: ' + $_.Exception.Message)
    }
}
Write-Banner 'Setup'
try {
    [IO.Directory]::CreateDirectory($RuntimeDir) | Out-Null
    Ensure-Venv
    $fingerprint = Get-Fingerprint
    $saved = ''
    if (Test-Path -LiteralPath $Stamp) { $saved = (Get-Content -LiteralPath $Stamp -Raw).Trim() }
    if ($saved -eq $fingerprint -and (Test-CorePackages)) {
        Write-Step 'Dependencies already installed.'
        Register-Cli
        exit 0
    }
    Write-Step 'Installing dependencies...'
    & $PythonExe -m ensurepip --upgrade
    if ($LASTEXITCODE -ne 0) { throw 'Could not prepare pip.' }
    & $PythonExe -m pip install --disable-pip-version-check -r $Requirements
    if ($LASTEXITCODE -ne 0) { throw 'Dependency install failed. Check your network and retry.' }
    & $PythonExe -m pip check
    if ($LASTEXITCODE -ne 0) { throw 'Dependency check failed.' }
    Install-OptionalPackages
    [IO.File]::WriteAllText($Stamp, $fingerprint)
    Add-InstallSummary 'Dependencies ready.'
    Write-Ok 'Dependencies ready.'
    Register-Cli
    exit 0
} catch {
    Write-Err $_.Exception.Message
    Add-InstallSummary ('Failed: ' + $_.Exception.Message)
    exit 1
}
