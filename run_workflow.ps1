$ErrorActionPreference = 'Stop'
$entry = Join-Path $PSScriptRoot 'orchestrator.py'
$installed = Get-ChildItem -Path "$env:LOCALAPPDATA\Programs\Python\Python3*\python.exe" -ErrorAction SilentlyContinue |
    Where-Object { $_.Directory.Name -match '^Python3\d{2}$' } |
    Sort-Object FullName -Descending | Select-Object -First 1
if ($installed) {
    & $installed.FullName -X utf8 $entry @args
} elseif (Get-Command py.exe -ErrorAction SilentlyContinue) {
    & py.exe -3 -X utf8 $entry @args
} else {
    & python.exe -X utf8 $entry @args
}
exit $LASTEXITCODE
