@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

set "PY_EXE=%~dp0.venv\Scripts\python.exe"
if not exist "%PY_EXE%" set "PY_EXE=python"

if not "%~1"=="" (
    "%PY_EXE%" "%~dp0run.py" %*
    exit /b %ERRORLEVEL%
)

:menu
echo.
echo ========================================================
echo   Coding Task Factory ^(thin wrapper -^> run.py^)
echo ========================================================
echo   1. Setup environment ^(.venv + dependencies^)
echo   2. Run Doctor diagnostics
echo   3. Run full test suite ^(pytest^)
echo   4. Analyze a GitHub repository
echo   5. Generate Harbor tasks ^(--resume^)
echo   6. Validate generated tasks
echo   7. Launch Streamlit Studio UI
echo   8. Exit
echo.
set "CHOICE="
set /p "CHOICE=Select an option [1-8]: "
if not defined CHOICE exit /b 0
set "CHOICE=%CHOICE: =%"

if "%CHOICE%"=="1" (
    "%PY_EXE%" "%~dp0run.py" setup
    goto :done
)
if "%CHOICE%"=="2" (
    "%PY_EXE%" "%~dp0run.py" doctor
    goto :done
)
if "%CHOICE%"=="3" (
    "%PY_EXE%" "%~dp0run.py" test
    goto :done
)
if "%CHOICE%"=="4" (
    set "REPO_URL="
    set "REPO_REF="
    set /p "REPO_URL=GitHub HTTPS URL [https://github.com/pallets/click]: "
    if "!REPO_URL!"=="" set "REPO_URL=https://github.com/pallets/click"
    set /p "REPO_REF=Tag, branch, or SHA [optional]: "
    if "!REPO_REF!"=="" (
        "%PY_EXE%" "%~dp0run.py" analyze --repo-url "!REPO_URL!"
    ) else (
        "%PY_EXE%" "%~dp0run.py" analyze --repo-url "!REPO_URL!" --ref "!REPO_REF!"
    )
    goto :done
)
if "%CHOICE%"=="5" (
    set "REPO_URL="
    set "REPO_REF="
    set /p "REPO_URL=GitHub HTTPS URL [https://github.com/pallets/click]: "
    if "!REPO_URL!"=="" set "REPO_URL=https://github.com/pallets/click"
    set /p "REPO_REF=Tag, branch, or SHA [optional]: "
    if "!REPO_REF!"=="" (
        "%PY_EXE%" "%~dp0run.py" generate --repo-url "!REPO_URL!"
    ) else (
        "%PY_EXE%" "%~dp0run.py" generate --repo-url "!REPO_URL!" --ref "!REPO_REF!"
    )
    goto :done
)
if "%CHOICE%"=="6" (
    "%PY_EXE%" "%~dp0run.py" validate
    goto :done
)
if "%CHOICE%"=="7" (
    "%PY_EXE%" "%~dp0run.py" ui
    goto :done
)
if "%CHOICE%"=="8" exit /b 0

echo Invalid choice "%CHOICE%". Please choose 1-8.
goto :menu

:done
set "EXIT_CODE=%ERRORLEVEL%"
echo.
pause
exit /b %EXIT_CODE%
