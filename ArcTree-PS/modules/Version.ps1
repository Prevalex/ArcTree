function Get-ArcTreeSourceVersion {
    $root = [IO.Path]::GetFullPath("$PSScriptRoot/../..")
    if (Test-Path -LiteralPath "$root/.git") {
        $git = Get-Command git -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($git) {
            $description = & $git.Source -C $root describe --tags --match 'v[0-9]*' --always --dirty 2>$null
            if ($LASTEXITCODE -eq 0) { return $description -creplace '^v', '' }
        }
    }
    return 'unknown'
}

function Show-ArcTreeVersion([string]$Program) {
    $app = [IO.Path]::GetFullPath("$PSScriptRoot/..")
    $marker = "$app/../.arctree-install.json"
    if ([IO.Path]::GetFileName($app) -eq 'app' -and [IO.File]::Exists($marker)) {
        $state = [IO.File]::ReadAllText($marker) | ConvertFrom-Json
        if ($state.PSObject.Properties['SourceVersion']) {
            $version = $state.SourceVersion
            $method = 'Windows installer (source)'
        } else {
            $version = $state.Version
            $method = 'Windows ZIP'
        }
    } elseif ([IO.File]::Exists("$app/VERSION")) {
        $version = [IO.File]::ReadAllText("$app/VERSION").Trim()
        $method = 'portable'
    } else {
        $version = Get-ArcTreeSourceVersion
        $method = 'source'
    }
    [Console]::WriteLine("$Program $version (PowerShell, $method)")
}
