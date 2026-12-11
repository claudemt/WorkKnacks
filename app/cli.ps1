$ErrorActionPreference = 'Stop'
$ProjectDir = Split-Path -Parent $PSScriptRoot
$RuntimeDir = Join-Path $ProjectDir 'runtime'
$PythonExe = Join-Path $RuntimeDir '.venv\Scripts\python.exe'
$TokenFile = Join-Path $RuntimeDir 'session.token'
$ServerOutLog = Join-Path $RuntimeDir 'server.stdout.log'
$ServerErrorLog = Join-Path $RuntimeDir 'server.stderr.log'
$Port = 8758
if ($env:WORKKNACKS_PORT) {
    try { $Port = [int]$env:WORKKNACKS_PORT } catch { $Port = 8758 }
}
$HostAddr = '127.0.0.1'
if ($env:WORKKNACKS_HOST) { $HostAddr = $env:WORKKNACKS_HOST }
$BaseUrl = 'http://' + $HostAddr + ':' + $Port
function Write-Err([string]$Text) { Write-Host ('[WorkKnacks] ' + $Text) -ForegroundColor Red }
$targetArg = ''
if ($args.Count -gt 0) { $targetArg = [string]$args[0] }
if (-not $targetArg) { $targetArg = (Get-Location).Path }
try {
    $Target = (Resolve-Path -LiteralPath $targetArg -ErrorAction Stop).Path
} catch {
    Write-Err ('Folder not found: ' + $targetArg)
    exit 1
}
if (-not (Test-Path -LiteralPath $Target -PathType Container)) {
    Write-Err ('Not a folder: ' + $Target)
    exit 1
}
function Test-Service {
    try {
        $resp = Invoke-RestMethod -Uri ($BaseUrl + '/api/version') -TimeoutSec 1
        return ($resp.ok -eq $true)
    } catch {
        return $false
    }
}
if (-not (Test-Service)) {
    if (-not (Test-Path -LiteralPath $PythonExe)) {
        Write-Err 'Dependencies are not installed. Run install.bat first.'
        exit 1
    }
    [IO.Directory]::CreateDirectory($RuntimeDir) | Out-Null
    $env:WORKKNACKS_RUNTIME_DIR = $RuntimeDir
    $env:WORKKNACKS_PROJECT_DIR = $Target
    $env:PYTHONUTF8 = '1'
    $env:PYTHONIOENCODING = 'utf-8'
    try {
        Start-Process -FilePath $PythonExe -ArgumentList @('-m', 'app.server') `
            -WorkingDirectory $ProjectDir -WindowStyle Hidden -PassThru `
            -RedirectStandardOutput $ServerOutLog -RedirectStandardError $ServerErrorLog | Out-Null
    } catch {
        Write-Err ('Could not start local service: ' + $_.Exception.Message)
        exit 1
    }
    $ready = $false
    for ($i = 0; $i -lt 125; $i++) {
        Start-Sleep -Milliseconds 200
        if (Test-Service) { $ready = $true; break }
    }
    if (-not $ready) {
        Write-Err 'Local service did not start. Run start.bat to see the error.'
        exit 1
    }
    Write-Host ('[WorkKnacks] ' + $BaseUrl + '/')
    exit 0
}
$token = ''
if (Test-Path -LiteralPath $TokenFile) {
    try { $token = (Get-Content -LiteralPath $TokenFile -Raw).Trim() } catch { $token = '' }
}
if (-not $token) {
    Write-Err 'The running service needs a restart. Run start.bat once, then retry.'
    exit 1
}
$headers = @{ 'x-workknacks-token' = $token }
$body = @{ path = $Target } | ConvertTo-Json -Compress
try {
    $resp = Invoke-RestMethod -Uri ($BaseUrl + '/api/project/open') -Method Post `
        -ContentType 'application/json' -Headers $headers -Body $body -TimeoutSec 20
} catch {
    $status = ''
    if ($_.Exception.Response) {
        try { $status = [string][int]$_.Exception.Response.StatusCode } catch { $status = '' }
    }
    if ($status -eq '401') {
        Write-Err 'The running service rejected this session. Run start.bat once, then retry.'
    } else {
        Write-Err ('Could not open folder: ' + $_.Exception.Message)
    }
    exit 1
}
if (-not $resp.ok) {
    Write-Err 'The local service could not open this folder.'
    exit 1
}
Start-Process ($BaseUrl + '/')
Write-Host ('[WorkKnacks] ' + $Target)
exit 0
