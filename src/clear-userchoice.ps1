# clear-userchoice.ps1
# Remove the protected "Open with" (UserChoice) override for .md / .markdown
# so the default class mapping (WorkKnacks.Markdown) wins on double-click.
#
# Why not reg.exe? Windows puts an explicit Deny-SetValue ACE on UserChoice
# keys; reg.exe opens the key with KEY_WRITE and is refused. Deleting the
# child via RegDeleteKey on the parent handle only needs DELETE permission
# on the child (inherited, not denied), so it works without admin rights.
# ASCII only on purpose, same as the caller script.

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
}
'@

$hcu = [IntPtr]::new(-2147483647)   # HKEY_CURRENT_USER (0x80000001)
$removed = $false

foreach ($ext in @('.md', '.markdown')) {
    $parent = "Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts$ext"
    $h = [IntPtr]::Zero
    # KEY_WRITE (0x20006) on the PARENT key; parent has no Deny ACE.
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
