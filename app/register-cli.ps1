$ErrorActionPreference = 'Stop'
$ProjectDir = Split-Path -Parent $PSScriptRoot
$CliScript = Join-Path $ProjectDir 'app\cli.ps1'
$BinDir = Join-Path $env:LOCALAPPDATA 'WorkKnacks\bin'
[IO.Directory]::CreateDirectory($BinDir) | Out-Null
$cmdPath = Join-Path $BinDir 'workknacks.cmd'
$cmdText = "@echo off`r`nsetlocal`r`npowershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$CliScript`" %*`r`n"
[IO.File]::WriteAllText($cmdPath, $cmdText, [Text.Encoding]::ASCII)
$shPath = Join-Path $BinDir 'workknacks'
$cliUnix = $CliScript -replace '\\', '/'
$shText = "#!/bin/sh`nexec powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$cliUnix`" `"`$@`"`n"
[IO.File]::WriteAllText($shPath, $shText, [Text.Encoding]::ASCII)
$envKey = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment', $true)
if ($null -eq $envKey) {
    $envKey = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey('Environment')
}
$rawPath = [string]$envKey.GetValue('Path', '', [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
$parts = @()
foreach ($part in ($rawPath -split ';')) {
    $trimmed = $part.Trim()
    if (-not $trimmed) { continue }
    if ([string]::Equals($trimmed.TrimEnd('\'), $BinDir.TrimEnd('\'), [StringComparison]::OrdinalIgnoreCase)) { continue }
    $parts += $trimmed
}
$parts += $BinDir
$newPath = $parts -join ';'
if ($rawPath -ne $newPath) {
    $kind = [Microsoft.Win32.RegistryValueKind]::ExpandString
    try {
        if ($envKey.GetValueKind('Path') -eq [Microsoft.Win32.RegistryValueKind]::String) {
            $kind = [Microsoft.Win32.RegistryValueKind]::String
        }
    } catch { }
    $envKey.SetValue('Path', $newPath, $kind)
}
$envKey.Close()
try {
    if (-not ('Wkn.NativeMethods' -as [type])) {
        Add-Type -Namespace Wkn -Name NativeMethods -MemberDefinition @'
[System.Runtime.InteropServices.DllImport("user32.dll", SetLastError = true, CharSet = System.Runtime.InteropServices.CharSet.Auto)]
public static extern System.IntPtr SendMessageTimeout(System.IntPtr hWnd, uint Msg, System.UIntPtr wParam, string lParam, uint fuFlags, uint uTimeout, out System.UIntPtr lpdwResult);
'@
    }
    $result = [UIntPtr]::Zero
    [void][Wkn.NativeMethods]::SendMessageTimeout([IntPtr]0xffff, 0x001A, [UIntPtr]::Zero, 'Environment', 0x0002, 5000, [ref]$result)
} catch { }
Write-Host ('  Command: ' + $cmdPath) -ForegroundColor Green
Write-Host '  Open a new terminal, then run: workknacks'
exit 0
