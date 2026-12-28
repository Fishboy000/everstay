@echo off
setlocal
set "ROOT=%~dp0"
for %%I in ("%~dp0.") do set "ROOT=%%~fI\"
title Everstay - 初始化

set "PY=%ROOT%.venv\Scripts\python.exe"
set "PYW=%ROOT%.venv\Scripts\pythonw.exe"
if not exist "%PY%" (
    echo [错误] 未找到 .venv\Scripts\python.exe
    pause
    exit /b 1
)

echo 即将打开图形化初始化向导（在弹出的窗口里完成）。
"%PYW%" "%ROOT%setup_gui.pyw"
echo.
pause
