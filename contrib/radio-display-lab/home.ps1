$ErrorActionPreference='Stop'
& 'C:\Users\Sinty\.platformio\python3\python.exe' (Join-Path $PSScriptRoot 'home.py') @args
exit $LASTEXITCODE
