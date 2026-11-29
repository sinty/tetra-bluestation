$ErrorActionPreference='Stop'
$capturePython='C:\Users\Sinty\.platformio\python3\python.exe'
if (!(Test-Path -LiteralPath $capturePython)) { $capturePython='python' }
& $capturePython (Join-Path $PSScriptRoot 'capture.py') @args
exit $LASTEXITCODE
