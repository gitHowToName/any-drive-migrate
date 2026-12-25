@echo off
chcp 65001 >nul
setlocal
set "SCRIPT_DIR=%~dp0"
set "PY="

rem 优先 py -3，其次 python；要求解释器具备 tkinter 支持
for /f "delims=" %%i in ('py -3 -c "import sys, tkinter; print(sys.executable)" 2^>nul') do (
    set "PY=%%i"
    goto :found
)
for /f "delims=" %%i in ('python -c "import sys, tkinter; print(sys.executable)" 2^>nul') do (
    set "PY=%%i"
    goto :found
)

echo [ERROR] 未找到带 tkinter 的 Python 3，请先安装 Python 并勾选 tcl/tk 支持。
pause
exit /b 1

:found
if not exist "%PY%" (
    echo [ERROR] 解释器不存在：%PY%
    pause
    exit /b 1
)
rem 优先使用无控制台窗口的 pythonw.exe
for %%j in ("%PY%") do (
    if exist "%%~dpjpythonw.exe" set "PY=%%~dpjpythonw.exe"
)
start "" "%PY%" "%SCRIPT_DIR%gui.py"
