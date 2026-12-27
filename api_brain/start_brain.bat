@echo off
chcp 65001 >nul
title QQ分身 API 大脑
cd /d "%~dp0"
set "PY=%~dp0..\python311\python.exe"
if not exist "%PY%" set "PY=python"
echo ============================================
echo   QQ分身 API 大脑 - 启动中...
echo   python = %PY%
echo   (provider/persona 见 brain_config.json)
echo ============================================
"%PY%" brain.py
pause
