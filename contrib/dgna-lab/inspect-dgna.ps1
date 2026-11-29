param([Parameter(Mandatory=$true)][string]$Journal)
$ErrorActionPreference='Stop'
& 'C:\Users\Sinty\.platformio\python3\python.exe' (Join-Path $PSScriptRoot 'inspect_dgna.py') $Journal
exit $LASTEXITCODE
