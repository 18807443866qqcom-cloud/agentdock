@echo off
setlocal
set "ROOT=%~dp0"
set "PY=%ROOT%.venv-ag2\Scripts\pythonw.exe"
if not exist "%PY%" set "PY=powershell"
if /i "%PY%"=="powershell" (
  powershell -NoProfile -WindowStyle Hidden -Command "Start-Process -WindowStyle Hidden -FilePath 'pythonw' -ArgumentList '-X','utf8','\"%ROOT%ui\\server.py\"','--open'"
) else (
  start "" "%PY%" -X utf8 "%ROOT%ui\server.py" --open
)
exit /b 0
