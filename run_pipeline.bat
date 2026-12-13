@echo off
setlocal
cd /d "%~dp0"

set "PY_EXE=%~dp0.venv\Scripts\python.exe"
if not exist "%PY_EXE%" set "PY_EXE=python"

if "%~1"=="" (
    "%PY_EXE%" "%~dp0run.py" --help
    exit /b %ERRORLEVEL%
)

"%PY_EXE%" "%~dp0run.py" %*
exit /b %ERRORLEVEL%
