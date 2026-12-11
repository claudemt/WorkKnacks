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
$removed = $false
foreach ($ext in @('.md', '.markdown')) {
    $choice = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\$ext\UserChoice"
    if (Test-Path $choice) {
        $current = (Get-ItemProperty -Path $choice -ErrorAction SilentlyContinue).ProgId
        if ($current -eq 'WorkKnacks.Markdown') {
            Write-Host "Default $ext app is already WorkKnacks Markdown."
            continue
        }
    }
    $parent = "Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\$ext"
    $h = [IntPtr]::Zero
    $open = [R]::RegOpenKeyEx($hcu, $parent, 0, 0x20006, [ref]$h)
    if ($open -ne 0) { continue }
    $del = [R]::RegDeleteKey($h, 'UserChoice')
    [R]::RegCloseKey($h) | Out-Null
    if ($del -eq 0) {
        Write-Host "Removed stale 'Open with' override (UserChoice) for $ext"
        $removed = $true
    }
}
if (-not $removed) {
    Write-Host "No UserChoice override present for .md / .markdown; nothing to clean."
}
Refresh-Explorer
