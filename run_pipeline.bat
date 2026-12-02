@echo off
setlocal enabledelayedexpansion

cd /d "%~dp0"

set "PY_EXE=%~dp0.venv\Scripts\python.exe"
set "HARBOR_EXE=%~dp0.venv\Scripts\harbor.exe"
set "DOCKER_BIN=C:\Program Files\Docker\Docker\resources\bin"

if not exist "%PY_EXE%" (
    echo [ERROR] Virtual environment not found at "%PY_EXE%".
    echo Please create .venv and install dependencies first. See README.md.
    exit /b 1
)

if exist "%DOCKER_BIN%\docker.exe" (
    set "PATH=%DOCKER_BIN%;%PATH%"
)

set "ACTION=%~1"
if "%ACTION%"=="" goto :menu
goto :dispatch

:menu
echo.
echo ========================================================
echo   Innodata AI Hackathon - Track 1 Coding Task Factory
echo ========================================================
echo   1. Run Factory Unit Tests
echo   2. Analyze Target Repository (repos\click)
echo   3. Generate 5 Harbor Tasks (--resume)
echo   4. Generate 5 Harbor Tasks Fresh (--clean)
echo   5. Validate All Generated Tasks (Local Isolated Check)
echo   6. Validate All Generated Tasks + Harbor Docker (nop + oracle)
echo   7. Exit
echo.
set /p "CHOICE=Select an option [1-7]: "
if "%CHOICE%"=="1" set "ACTION=test"
if "%CHOICE%"=="2" set "ACTION=analyze"
if "%CHOICE%"=="3" set "ACTION=generate"
if "%CHOICE%"=="4" set "ACTION=clean-generate"
if "%CHOICE%"=="5" set "ACTION=validate"
if "%CHOICE%"=="6" set "ACTION=docker"
if "%CHOICE%"=="7" exit /b 0
if "%ACTION%"=="" (
    echo Invalid choice.
    goto :menu
)

:dispatch
if /i "%ACTION%"=="test" (
    "%PY_EXE%" -m pytest tests/test_task_factory.py -v
    goto :done
)
if /i "%ACTION%"=="analyze" (
    "%PY_EXE%" -m task_factory analyze --repo repos/click
    goto :done
)
if /i "%ACTION%"=="generate" (
    "%PY_EXE%" -m task_factory generate --repo repos/click --output-dir generated_tasks --num-tasks 5 --max-repairs 3 --resume
    goto :done
)
if /i "%ACTION%"=="clean-generate" (
    "%PY_EXE%" -m task_factory generate --repo repos/click --output-dir generated_tasks --num-tasks 5 --max-repairs 3 --clean
    goto :done
)
if /i "%ACTION%"=="validate" (
    "%PY_EXE%" -m task_factory validate --tasks-dir generated_tasks --repo repos/click
    goto :done
)
if /i "%ACTION%"=="docker" (
    "%PY_EXE%" -m task_factory validate --tasks-dir generated_tasks --repo repos/click --docker
    goto :done
)

echo Unknown command "%ACTION%".
echo Usage: run_pipeline.bat [test^|analyze^|generate^|clean-generate^|validate^|docker]
exit /b 1

:done
set "EXIT_CODE=%ERRORLEVEL%"
if "%~1"=="" (
    echo.
    pause
)
exit /b %EXIT_CODE%
