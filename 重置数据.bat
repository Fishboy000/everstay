@echo off
cd /d "%~dp0"
".venv\Scripts\python.exe" "reset_data.py" %*
echo.
pause
