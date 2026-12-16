@echo off
setlocal
set "PY=%~dp0.venv-ag2\Scripts\python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" -X utf8 "%~dp0dispatch.py" %*
exit /b %ERRORLEVEL%
