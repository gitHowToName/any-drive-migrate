@echo off
chcp 65001 >nul
setlocal
set "SCRIPT_DIR=%~dp0"
if defined PYTHONPATH (
    set "PYTHONPATH=%SCRIPT_DIR%;%PYTHONPATH%"
) else (
    set "PYTHONPATH=%SCRIPT_DIR%"
)
set "PY="

rem CLI mode does not require tkinter; prefer py -3, then python
for /f "delims=" %%i in ('py -3 -c "import sys; print(sys.executable)" 2^>nul') do (
    set "PY=%%i"
    goto :found
)
for /f "delims=" %%i in ('python -c "import sys; print(sys.executable)" 2^>nul') do (
    set "PY=%%i"
    goto :found
)

echo [ERROR] Python 3 not found. Please install Python or add py/python to PATH.
exit /b 1

:found
if not exist "%PY%" (
    echo [ERROR] Interpreter not found: %PY%
    exit /b 1
)
"%PY%" "%SCRIPT_DIR%scripts\cli.py" %*
set "RET=%ERRORLEVEL%"
exit /b %RET%
