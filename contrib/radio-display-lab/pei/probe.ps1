$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new()
$env:PYTHONIOENCODING = 'utf-8'
$taskPython = Join-Path $env:USERPROFILE '.platformio\python3\python.exe'
if (-not (Test-Path -LiteralPath $taskPython)) {
    $taskPython = (Get-Command python -ErrorAction Stop).Source
}
& $taskPython (Join-Path $PSScriptRoot 'probe.py') @args
exit $LASTEXITCODE
