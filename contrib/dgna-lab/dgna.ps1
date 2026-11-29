$ErrorActionPreference='Stop'
& 'C:\Users\Sinty\.platformio\python3\python.exe' (Join-Path $PSScriptRoot 'dgna.py') @args
exit $LASTEXITCODE
