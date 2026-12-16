@echo off
setlocal
"%~dp0.venv-ag2\Scripts\python.exe" -X utf8 "%~dp0orchestrator.py" --ag2 %*
exit /b %ERRORLEVEL%
