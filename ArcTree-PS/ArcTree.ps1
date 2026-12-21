# Windows PowerShell can launch the same engine when pwsh is installed side by side.
if ($PSVersionTable.PSVersion.Major -lt 7) {
    if (!(Get-Command pwsh.exe -CommandType Application -ErrorAction SilentlyContinue)) {
        [Console]::Error.WriteLine('ArcTree requires PowerShell 7.6 (pwsh.exe).')
        exit 104
    }
    & pwsh.exe -NoProfile -File $PSCommandPath @args
    exit $LASTEXITCODE
}
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$usage = @'
usage: ArcTree.ps1 {backup,status,archive} ...
       ArcTree.ps1 -V | --version | --check-update | --update

commands:
  backup    create or update directory archives
  status    report problems in a backup destination
  archive   manage unfinished archives

options:
  -h, --help      show this help message and exit
  -V, --version   show version, implementation and installation method
  --check-update  check GitHub Releases for updates (Windows only)
  --update        update this installation (Windows only)

Use each version or update option on its own.
Use ArcTree.ps1 COMMAND -h for command-specific help.
'@
if ($args.Count -and $args[0] -ceq 'backup') {
    $usage = @'
usage: ArcTree.ps1 backup sourcePath destPath [options]
       ArcTree.ps1 backup --export-config [FILE]

backup accepts a source folder or "@listfile" and an existing destination.
Example: pwsh -File ArcTree.ps1 backup "@backup.lst" D:\Backup --incremental
  -a, --archiver NAME      profile name (default: rar)
  -s, --slash              fullwidth slash separator (default)
  -b, --square, --square-brackets, --square_brackets
                           enclose path components in brackets
  --incremental            use .arctree-state.json and its mirror
  --verify-content         compare SHA-256 as well as size and modification time
  --fft                    allow clock rounding below two seconds between runs
  --rebuild                force full staged replacement
  --group-size SIZE        group subtrees strictly smaller than SIZE (e.g. 10MiB)
  --group-depth N          protect levels 0 through N from grouping
  --dry-run                preview actions without writes or native launches
  --config FILE            use custom ArcTree JSON profiles
  --exclude-from FILE      additional UTF-8 ignore rules
  --store-only LIST        extensions to store without compression (RAR)
  --password-file FILE     encrypt contents and internal names
  --password [TEXT]        encrypt and imply --incremental. Omit TEXT after paths
                           for a hidden prompt. Explicit text is visible in process arguments
  --no-encryption          explicitly remove encryption with --rebuild
  --fips                   enable SecureZIP FIPS mode for encrypted ZIP
'@
} elseif ($args.Count -and $args[0] -ceq 'status') {
    $usage = 'usage: ArcTree.ps1 status destPath [--config FILE] [--report FILE] [--fft]'
} elseif ($args.Count -and $args[0] -ceq 'archive') {
    $usage = 'usage: ArcTree.ps1 archive cleanup destPath --unfinished [--force] [--dry-run]'
}
function Stop-TreeUsage([string]$Reason) {
    [Console]::Error.WriteLine($usage)
    [Console]::Error.WriteLine("ArcTree.ps1: error: $Reason")
    exit 2
}

if (!$args.Count) { Stop-TreeUsage 'command required' }
if ($args.Count -eq 1 -and $args[0] -cin '-V','--version') {
    . "$PSScriptRoot/modules/Version.ps1"
    Show-ArcTreeVersion 'ArcTree'
    exit 0
}
if ($args.Count -eq 1 -and $args[0] -cin '--check-update','--update') {
    & "$PSScriptRoot/modules/InvokeUpdate.ps1" -CheckOnly:($args[0] -ceq '--check-update')
    exit 0
}
if ($args[0] -cin '-h','--help') { [Console]::WriteLine($usage); exit 0 }
$command = $args[0]
$start = 1
switch -CaseSensitive ($command) {
    'backup' {
        $flags = 'incremental','verify-content','fft','rebuild','dry-run','slash','square','no-encryption','fips'
        $values = 'archiver','store-only','config','export-config','exclude-from','password-file','group-size','group-depth'
    }
    'status' { $flags = @('fft'); $values = 'config','report' }
    'archive' {
        if ($args.Count -gt 1 -and $args[1] -cin '-h','--help') { [Console]::WriteLine($usage); exit 0 }
        if ($args.Count -lt 2 -or $args[1] -cne 'cleanup') { Stop-TreeUsage 'expected archive cleanup' }
        $command = 'cleanup'
        $start = 2
        $flags = 'unfinished','force','dry-run'
        $values = @()
    }
    default { Stop-TreeUsage 'unknown command' }
}
$options = @{Command=$command}
$publicArgs = $args.Clone()
$aliases = @{'-s'='--slash';'-b'='--square';'--square-brackets'='--square';'--square_brackets'='--square';'-store-only'='--store-only';'-a'='--archiver'}
$paths = @()
$literal = $false
for ($i = $start; $i -lt $args.Count; $i++) {
    $token = [string]$args[$i]
    if ($literal -or !$token.StartsWith('-') -or $token -eq '-') { $paths += $token; continue }
    if ($token -ceq '--') { $literal = $true; continue }
    if ($token -cin '-h','--help') { [Console]::WriteLine($usage); exit 0 }
    if ($token -cmatch '^-a([^=].*)$') { $token = '--archiver=' + $Matches[1] }
    $key, $value = $token -csplit '=', 2
    if ($key -cin $aliases.Keys) { $key = $aliases[$key] }
    if (!$key.StartsWith('--')) { Stop-TreeUsage 'unknown option' }
    $name = $key.Substring(2)
    if ($command -ceq 'backup' -and $name -ceq 'password') {
        if ($options.ContainsKey('password')) { Stop-TreeUsage 'specify --password only once' }
        # Redact the exact token consumed by the parser before formatting the log header.
        if ($null -ne $value) {
            $publicArgs[$i] = '--password=[hidden]'
        } elseif ($i + 1 -lt $args.Count -and !([string]$args[$i + 1]).StartsWith('-')) {
            $value = [string]$args[++$i]
            $publicArgs[$i] = '[hidden]'
        } else {
            $value = $true
        }
        $options['password'] = $value
        continue
    }
    if ($name -cin $flags -and $null -eq $value) { $options[$name] = $true; continue }
    if ($name -cnotin $values) { Stop-TreeUsage 'unexpected option' }
    if ($null -eq $value) {
        if ($i + 1 -ge $args.Count -or (([string]$args[$i+1]).StartsWith('-') -and $args[$i+1] -notmatch '^-\d+$')) {
            if ($name -ne 'export-config') { Stop-TreeUsage "$key requires a value" }
            $value = Join-Path $PSScriptRoot 'ArcTree.json'
            if (Test-Path -LiteralPath "$PSScriptRoot/../src/arctree/archive_common.py") { $value = "$PSScriptRoot/../ArcTree.json" }
        } else { $i++; $value = [string]$args[$i] }
    }
    if (!$value -and $name -ne 'store-only') { Stop-TreeUsage "$key requires a value" }
    if ($name -eq 'group-size') {
        if ($value.Trim() -notmatch '^(\d+)\s*(B|KB|MB|GB|KIB|MIB|GIB)?$') { Stop-TreeUsage 'invalid group size' }
        $factors = @{B=1;KB=1000;MB=1000000;GB=1000000000;KIB=1KB;MIB=1MB;GIB=1GB}
        $factor = 1
        if ($Matches[2]) { $factor = $factors[$Matches[2]] }
        try { $value = [long]([long]$Matches[1] * $factor) } catch { Stop-TreeUsage 'invalid size' }
        if ($value -le 0) { Stop-TreeUsage 'group size must be positive' }
    } elseif ($name -eq 'group-depth') {
        try { $value = [int]::Parse($value) } catch { Stop-TreeUsage 'invalid depth' }
    }
    $options[$name] = $value
}
if ($options['slash'] -and $options['square']) { Stop-TreeUsage 'choose one naming style' }
if (@($options.Keys | Where-Object { $_ -cin 'password','password-file','no-encryption' }).Count -gt 1) {
    Stop-TreeUsage 'conflicting encryption options'
}
if ($command -eq 'cleanup' -and !$options['unfinished']) { Stop-TreeUsage '--unfinished required' }
if ($command -eq 'backup') {
    if ($paths.Count -gt 2 -or (!$options['export-config'] -and $paths.Count -ne 2)) { Stop-TreeUsage 'sourcePath and destPath required' }
    if ($paths.Count -eq 2) { $options.Source=$paths[0]; $options.Destination=$paths[1] }
} elseif ($paths.Count -eq 1) { $options.Destination=$paths[0] }
else { Stop-TreeUsage 'one destination required' }

$options.Invocation = $publicArgs -join ' '
$code = 130
try {
    Import-Module (Join-Path $PSScriptRoot 'modules/ArchiveBackup.psm1') -Scope Local
    $code = Invoke-ArcTree $options
} catch {
    $code = $_.Exception.Data['ArcTreeExitCode']
    if (!$code) { $code = 108 }
    [Console]::Error.WriteLine("ArcTree.ps1: Error: $($_.Exception.Message)")
    Write-Verbose $_.ScriptStackTrace
} finally {
    if ($code -eq 130) { exit 130 }
}
exit $code
