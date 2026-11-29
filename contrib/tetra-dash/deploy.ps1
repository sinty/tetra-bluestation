param(
    [ValidateSet('inspect','stage','deploy','verify','rollback')][string]$Action = 'inspect',
    [string]$Release = '', [string]$HostName = 'tetrabs-2', [string]$Python = ''
)
$ErrorActionPreference = 'Stop'
if (-not $Python) {
    $bundled = Join-Path $env:USERPROFILE '.platformio\python3\python.exe'
    if (Test-Path -LiteralPath $bundled) { $Python = $bundled }
    else { $Python = 'python' }
}
$deployArgs = @((Join-Path $PSScriptRoot 'deploy_dashboard.py'), $Action, '--host', $HostName)
if ($Release) { $deployArgs += @('--release', $Release) }
& $Python @deployArgs
exit $LASTEXITCODE
