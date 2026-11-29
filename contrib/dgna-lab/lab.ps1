param([ValidateSet('prepare','isolate','status','candidate','candidate_v2','candidate_dgna','neutral_panel','dgna_panel','restore')][string]$Action='status')
$ErrorActionPreference='Stop'
$labPython='C:\Users\Sinty\.platformio\python3\python.exe'
if (!(Test-Path -LiteralPath $labPython)) { $labPython='python' }
& $labPython (Join-Path $PSScriptRoot 'labctl.py') $Action
exit $LASTEXITCODE
