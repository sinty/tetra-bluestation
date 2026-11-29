param([int]$Port = 8090, [string]$Python = "")
$ErrorActionPreference = "Stop"
if (-not $Python) {
    $bundled = Join-Path $env:USERPROFILE '.platformio\python3\python.exe'
    if (Test-Path -LiteralPath $bundled) { $Python = $bundled }
    elseif (Get-Command python3 -ErrorAction SilentlyContinue) { $Python = 'python3' }
    else { $Python = 'python' }
}
& $Python (Join-Path $PSScriptRoot 'preview.py') --port $Port
exit $LASTEXITCODE
