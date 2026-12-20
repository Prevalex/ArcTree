#requires -Version 7.6
using namespace System.IO

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot/modules/ArchiveTypes.ps1"

$bin = [Path]::Combine($PSScriptRoot, 'bin')
$stage = [Directory]::CreateDirectory([Path]::Combine($bin, ".build-$([guid]::NewGuid().ToString('N'))")).FullName
try {
    # Finish compilation before replacing any working helper. A mismatched pair
    # during publication simply falls back to the corresponding source file.
    foreach ($name in $archiveHelpers) {
        $code = [File]::ReadAllText([Path]::Combine($PSScriptRoot, 'modules', "$name.cs"))
        $dll = [Path]::Combine($stage, "$name.dll")
        # -OutputAssembly resolves wildcard characters even in parent directories.
        Push-Location -LiteralPath $stage
        try { Add-Type -TypeDefinition $code -OutputAssembly "$name.dll" }
        finally { Pop-Location }
        $stamp = Get-ArchiveHelperStamp $code ([File]::ReadAllBytes($dll))
        [File]::WriteAllText("$dll.sha256", $stamp)
    }
    foreach ($name in $archiveHelpers) {
        $target = [Path]::Combine($bin, "$name.dll")
        $dll = [Path]::Combine($stage, "$name.dll")
        [File]::Move($dll, $target, $true)
        [File]::Move("$dll.sha256", "$target.sha256", $true)
        Write-Output "Built $target"
    }
} finally {
    foreach ($name in $archiveHelpers) {
        [File]::Delete([Path]::Combine($stage, "$name.dll"))
        [File]::Delete([Path]::Combine($stage, "$name.dll.sha256"))
    }
    [Directory]::Delete($stage)
}
