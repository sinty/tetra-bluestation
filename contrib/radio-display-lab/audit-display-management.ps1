param(
    [Parameter(Mandatory = $true)][string]$Image,
    [string]$Output
)
$ErrorActionPreference = 'Stop'
$auditPython = 'C:\Users\Sinty\.platformio\python3\python.exe'
if (-not (Test-Path -LiteralPath $auditPython)) {
    $auditPython = (Get-Command python -ErrorAction Stop).Source
}
$auditArgs = @((Join-Path $PSScriptRoot 'audit_display_management.py'), $Image)
if ($Output) { $auditArgs += @('--output', $Output) }
& $auditPython @auditArgs
exit $LASTEXITCODE
