$ErrorActionPreference = 'Stop'
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class R {
    [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    public static extern int RegOpenKeyEx(IntPtr hKey, string lpSubKey, uint ulOptions, int samDesired, out IntPtr phkResult);
    [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    public static extern int RegDeleteKey(IntPtr hKey, string lpSubKey);
    [DllImport("advapi32.dll")]
    public static extern int RegCloseKey(IntPtr hKey);
    [DllImport("shell32.dll")]
    public static extern void SHChangeNotify(uint wEventId, uint uFlags, IntPtr dwItem1, IntPtr dwItem2);
}
'@
function Refresh-Explorer {
    [R]::SHChangeNotify(0x08000000, 0, [IntPtr]::Zero, [IntPtr]::Zero) | Out-Null
}
$hcu = [IntPtr]::new(-2147483647)
$ext = '.pdf'
$choice = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\$ext\UserChoice"
if (Test-Path $choice) {
    $current = (Get-ItemProperty -Path $choice -ErrorAction SilentlyContinue).ProgId
    if ($current -eq 'WorkKnacks.PDF') {
        Write-Host "Default $ext app is already WorkKnacks PDF."
        Refresh-Explorer
        exit 0
    }
}
$parent = "Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\$ext"
$h = [IntPtr]::Zero
$open = [R]::RegOpenKeyEx($hcu, $parent, 0, 0x20006, [ref]$h)
$removed = $false
if ($open -eq 0) {
    $del = [R]::RegDeleteKey($h, 'UserChoice')
    [R]::RegCloseKey($h) | Out-Null
    if ($del -eq 0) {
        Write-Host "Removed stale 'Open with' override (UserChoice) for $ext"
        $removed = $true
    }
}
if (-not $removed) {
    if (Test-Path $choice) {
        Write-Host "Windows protects the current $ext default app (UserChoice / UCPD)."
        Write-Host "Opening Default Apps for WorkKnacks PDF - click 'Set default' once."
        try {
            Start-Process "ms-settings:defaultapps?registeredAppUser=WorkKnacks.PDF"
        } catch {
            Write-Host "Open Settings > Apps > Default apps, search 'WorkKnacks PDF', and click 'Set default'."
        }
    } else {
        Write-Host "No UserChoice override present for $ext; nothing to clean."
    }
}
Refresh-Explorer
