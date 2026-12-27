@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "PY=%~dp0..\python311\python.exe"
if not exist "%PY%" set "PY=python"
echo 正在启动开发者管理台（%PY%）...
"%PY%" memory_viz_server.py
pause
