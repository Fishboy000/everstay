@echo off
setlocal
set "ROOT=%~dp0"
for %%I in ("%~dp0.") do set "ROOT=%%~fI\"
title AI °éÂÂ¿ªÔ´°æ - Í£Ö¹

set "PY=%ROOT%.venv\Scripts\python.exe"
if not exist "%PY%" (
    echo [´íÎó] Î´ÕÒµ½ .venv
    pause
    exit /b 1
)

"%PY%" "%ROOT%stop.py"
echo.
timeout /t 3 /nobreak >nul
exit /b 0
