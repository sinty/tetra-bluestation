$ErrorActionPreference='Stop'
$analysisPython='C:\Users\Sinty\.platformio\python3\python.exe'
if (!(Test-Path -LiteralPath $analysisPython)) { $analysisPython='python' }
& $analysisPython (Join-Path $PSScriptRoot 'analyze.py') @args
exit $LASTEXITCODE
