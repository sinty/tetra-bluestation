param(
    [Parameter(Mandatory = $true)][string]$Segment,
    [string]$Assembly,
    [string]$Output
)
$ErrorActionPreference = 'Stop'
$auditPython = 'C:\Users\Sinty\.platformio\python3\python.exe'
if (-not (Test-Path -LiteralPath $auditPython)) {
    $auditPython = (Get-Command python -ErrorAction Stop).Source
}
$auditArgs = @((Join-Path $PSScriptRoot 'audit_ss_schema.py'), $Segment)
if ($Assembly) { $auditArgs += @('--assembly', $Assembly) }
if ($Output) { $auditArgs += @('--output', $Output) }
& $auditPython @auditArgs
exit $LASTEXITCODE
