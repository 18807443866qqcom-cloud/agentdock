@echo off
setlocal
if exist "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" (
  "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" -X utf8 "%~dp0orchestrator.py" %*
) else (
  py.exe -3 -X utf8 "%~dp0orchestrator.py" %*
)
exit /b %ERRORLEVEL%
