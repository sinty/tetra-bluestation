param(
    [Parameter(Mandatory = $true)][string]$Image,
    [string]$DspSegment,
    [string]$Output,
    [string]$Python = "python"
)
$arguments = @((Join-Path $PSScriptRoot "audit_call_screen.py"), $Image)
if ($DspSegment) { $arguments += @("--dsp-segment", $DspSegment) }
if ($Output) { $arguments += @("--output", $Output) }
& $Python @arguments
exit $LASTEXITCODE
