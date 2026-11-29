$ErrorActionPreference = 'Stop'
& 'C:\Users\Sinty\.platformio\python3\python.exe' (Join-Path $PSScriptRoot 'rcsds-query.py') @args
exit $LASTEXITCODE
