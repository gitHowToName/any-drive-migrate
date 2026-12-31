@echo off
chcp 65001 >nul
setlocal
set "SCRIPT_DIR=%~dp0"
if defined PYTHONPATH (
    set "PYTHONPATH=%SCRIPT_DIR%;%PYTHONPATH%"
) else (
    set "PYTHONPATH=%SCRIPT_DIR%"
)
pushd "%SCRIPT_DIR%" || exit /b 1
set "PY="

rem Prefer py -3, then python on PATH, then common install locations; Python 3.9+ required
for /f "delims=" %%i in ('py -3 -c "import sys; print(sys.executable) if sys.version_info >= (3, 9) else sys.exit(1)" 2^>nul') do (
    set "PY=%%i"
    goto :found
)
for /f "delims=" %%i in ('python -c "import sys; print(sys.executable) if sys.version_info >= (3, 9) else sys.exit(1)" 2^>nul') do (
    set "PY=%%i"
    goto :found
)
for %%p in (
    "%LOCALAPPDATA%\Python\pythoncore-3.14-64\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python314\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
    "C:\Python314\python.exe"
    "C:\Python313\python.exe"
    "C:\Python312\python.exe"
) do (
    if exist %%p (
        for /f "delims=" %%i in ('call %%p -c "import sys; print(sys.executable) if sys.version_info >= (3, 9) else sys.exit(1)" 2^>nul') do (
            set "PY=%%i"
            goto :found
        )
    )
)

echo [ERROR] Python 3.9+ not found. Please install Python or add py/python to PATH.
pause
popd
exit /b 1

:found
if not exist "%PY%" (
    echo [ERROR] Interpreter not found: %PY%
    pause
    popd
    exit /b 1
)
"%PY%" "%SCRIPT_DIR%scripts\cli.py" %*
set "RET=%ERRORLEVEL%"
popd
exit /b %RET%
