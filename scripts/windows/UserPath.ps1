# Keep unexpanded entries, empty components and the registry value type intact.
function Edit-ArcTreePath([string]$Value, [string]$Bin, [bool]$Remove) {
    $entries = @($Value -split ';')
    $match = -1
    for ($i = 0; $i -lt $entries.Count; $i++) {
        $path = [Environment]::ExpandEnvironmentVariables($entries[$i].Trim().Trim('"')).TrimEnd('\')
        if ($path -eq $Bin) { $match = $i; break }
    }
    if (!$Remove -and $match -lt 0) {
        if (!$Value) { return $Bin }
        return "$Value;$Bin"
    }
    if ($Remove -and $match -ge 0) {
        $entries = for ($i = 0; $i -lt $entries.Count; $i++) {
            if ($i -ne $match) { $entries[$i] }
        }
        return ($entries -join ';')
    }
    return $Value
}

function Send-ArcTreeEnvironmentChange {
    try {
        if (!('ArcTree.EnvironmentChange' -as [type])) {
            Add-Type -Namespace ArcTree -Name EnvironmentChange -MemberDefinition @'
                [System.Runtime.InteropServices.DllImport("user32.dll", CharSet=System.Runtime.InteropServices.CharSet.Unicode)]
                public static extern System.IntPtr SendMessageTimeout(System.IntPtr window, uint message,
                    System.IntPtr wParam, string lParam, uint flags, uint timeout, out System.IntPtr result);
'@
        }
        $result = [IntPtr]::Zero
        [void][ArcTree.EnvironmentChange]::SendMessageTimeout([IntPtr]65535, 26, [IntPtr]::Zero,
            'Environment', 2, 2000, [ref]$result)
    } catch { Write-Warning "Could not broadcast the PATH change. Sign out and back in." }
}
