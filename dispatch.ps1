$ErrorActionPreference = 'Stop'
$py = Join-Path $PSScriptRoot '.venv-ag2\Scripts\python.exe'
if (-not (Test-Path $py)) { $py = 'python' }
& $py -X utf8 (Join-Path $PSScriptRoot 'dispatch.py') @args
exit $LASTEXITCODE
