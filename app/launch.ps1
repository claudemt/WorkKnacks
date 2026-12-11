$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false
$ProjectDir = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $ProjectDir
$RuntimeDir = Join-Path $ProjectDir 'runtime'
$VenvDir = Join-Path $RuntimeDir '.venv'
$PythonExe = Join-Path $VenvDir 'Scripts\python.exe'
$ServerOutLog = Join-Path $RuntimeDir 'server.stdout.log'
$ServerErrorLog = Join-Path $RuntimeDir 'server.stderr.log'
$env:WORKKNACKS_RUNTIME_DIR = $RuntimeDir
[IO.Directory]::CreateDirectory($RuntimeDir) | Out-Null
try {
    if (-not (Test-Path -LiteralPath $PythonExe)) { throw 'Python environment missing. Run install.bat first.' }
    $ServerProc = Start-Process -FilePath $PythonExe -ArgumentList @('-m', 'app.server') `
        -WorkingDirectory $ProjectDir -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput $ServerOutLog -RedirectStandardError $ServerErrorLog
    $ServerProc.WaitForExit()
    $failed = $ServerProc.ExitCode -ne 0
    if (-not $failed -and (Test-Path -LiteralPath $ServerErrorLog)) {
        if ((Get-Content -LiteralPath $ServerErrorLog -Raw)) { $failed = $true }
    }
    if ($failed) { throw '本地服务启动或运行失败。' }
    exit 0
} catch {
    Write-Host ('  [FAILED] ' + $_.Exception.Message) -ForegroundColor Red
    exit 1
}
