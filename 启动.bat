@echo off
setlocal
set "ROOT=%~dp0"
for %%I in ("%~dp0.") do set "ROOT=%%~fI\"
title AI 伴侣开源版 - 启动

rem ---------- 开源版实例隔离参数（与其它实例彻底隔离，互不抢端口/互斥） ----------
set "AC_INSTANCE=oss"
set "AC_BRAIN_LOCK_PORT=48581"
set "AC_MOBILE_PORT=29088"
set "AC_UI_MUTEX=Local\AICompanion_SimChat_SingleInstance_oss"
set "AC_HIST_MUTEX=Local\AICompanion_HistLock_oss"
set "AC_TTS_PORT=38133"
set "AC_TTS_AUTOSTART=0"
set "AC_APP_USER_MODEL_ID=AICompanion.SimChat"

rem ---------- Python（副本内 venv，与系统/其它项目隔离） ----------
set "PY=%ROOT%.venv\Scripts\python.exe"
set "PYW=%ROOT%.venv\Scripts\pythonw.exe"
if not exist "%PY%" (
    echo [错误] 未找到 .venv\Scripts\python.exe，请重新解压开源版。
    pause
    exit /b 1
)

rem ---------- 首次运行：自动进入图形化初始化向导 ----------
if not exist "%ROOT%api_brain\brain_config.json" (
    echo ================================================
    echo   首次运行：请在弹出的图形化窗口里完成初始化
    echo ================================================
    "%PYW%" "%ROOT%setup_gui.pyw"
    if not exist "%ROOT%api_brain\brain_config.json" (
        echo [已取消] 初始化未完成，本次不启动。
        pause
        exit /b 1
    )
    echo.
)

rem ---------- 1) 启动 brain（后台） ----------
echo [1/2] 启动 brain ...
pushd "%ROOT%api_brain"
start "" "%PYW%" "%ROOT%api_brain\brain.py"
popd
"%PY%" -c "import time;time.sleep(2)" >nul 2>&1

rem ---------- 2) 启动聊天窗口 ----------
echo [2/2] 启动聊天窗口 ...
pushd "%ROOT%companion-ui"
start "" "%PYW%" "%ROOT%companion-ui\sim_chat_web.pyw"
popd

echo ================================================
echo   已启动。聊天窗口稍后弹出。
echo   想重新初始化（换模型/换角色）：双击 初始化.bat
echo   想停止：双击 停止.bat
echo ================================================
timeout /t 6 /nobreak >nul
exit /b 0
