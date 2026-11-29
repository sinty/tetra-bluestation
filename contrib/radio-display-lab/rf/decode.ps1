$ErrorActionPreference='Stop'
$decodePython='C:\Users\Sinty\radioconda\python.exe'
if (!(Test-Path -LiteralPath $decodePython)) { $decodePython='python' }
& $decodePython (Join-Path $PSScriptRoot 'decode.py') @args
exit $LASTEXITCODE
