@echo off
chcp 65001 >nul
title QQ 官方链路 Bridge
set "ROOT=%~dp0..\.."
for %%I in ("%~dp0..\..") do set "ROOT=%%~fI"
set "PYW=%ROOT%\.venv\Scripts\pythonw.exe"

echo ============================================
echo  QQ 官方通道 Bridge（只起 bridge，不碰 NapCat）
echo ============================================
echo.
echo 前提：brain 必须已起（聊天窗开着），否则对方收到消息也不会回。
echo 注意：不要同时起 NapCat 链路（会抢 3002、撞 .bridge.lock）。
echo.

if not exist "%PYW%" (
    echo [ERROR] 找不到解释器 %PYW%
    pause
    exit /b 1
)
if not exist "%ROOT%\companion-ui\runtime\qqbot\qq_bridge_v2.py" (
    echo [ERROR] 找不到 %ROOT%\companion-ui\runtime\qqbot\qq_bridge_v2.py
    pause
    exit /b 1
)

cd /d "%ROOT%\companion-ui\runtime\qqbot"
echo 正在启动...
start "" "%PYW%" "%ROOT%\companion-ui\runtime\qqbot\qq_bridge_v2.py"

timeout /t 3 /nobreak >nul

echo.
echo 已启动。验收：看 %ROOT%\NapCat\bridge.log 末尾，应出现
echo     READY session_id=...
echo     心跳 #1 seq=...
echo.
echo 启动失败排查（看 bridge.log 最后 20 行）：
echo     brain 没起 / NapCat 占着 3002 / 已有另一个 bridge 在跑
echo.
echo 停止：双击本目录下的 stop_official_bridge.bat
timeout /t 6 /nobreak >nul
