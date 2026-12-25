@echo off
chcp 65001 >nul
setlocal
set "SCRIPT_DIR=%~dp0"
set "PY="

rem 命令行模式不需要 tkinter；优先 py -3，其次 python
for /f "delims=" %%i in ('py -3 -c "import sys; print(sys.executable)" 2^>nul') do (
    set "PY=%%i"
    goto :found
)
for /f "delims=" %%i in ('python -c "import sys; print(sys.executable)" 2^>nul') do (
    set "PY=%%i"
    goto :found
)

echo [ERROR] 未找到 Python 3，请先安装 Python 或确保 py / python 在 PATH 中。
pause
exit /b 1

:found
if not exist "%PY%" (
    echo [ERROR] 解释器不存在：%PY%
    pause
    exit /b 1
)
"%PY%" "%SCRIPT_DIR%cli.py" %*
set "RET=%ERRORLEVEL%"
if not "%RET%"=="0" pause
exit /b %RET%
