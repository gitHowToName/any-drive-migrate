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

rem GUI mode requires tkinter; prefer py -3, then python
for /f "delims=" %%i in ('py -3 -c "import sys, tkinter; print(sys.executable)" 2^>nul') do (
    set "PY=%%i"
    goto :found
)
for /f "delims=" %%i in ('python -c "import sys, tkinter; print(sys.executable)" 2^>nul') do (
    set "PY=%%i"
    goto :found
)

echo [ERROR] Python 3 with tkinter not found. Please install Python with tcl/tk support.
exit /b 1

:found
if not exist "%PY%" (
    echo [ERROR] Interpreter not found: %PY%
    exit /b 1
)
rem Prefer pythonw.exe so no console window is shown
for %%j in ("%PY%") do (
    if exist "%%~dpjpythonw.exe" set "PY=%%~dpjpythonw.exe"
)
start "" "%PY%" -m gui
exit /b 0
