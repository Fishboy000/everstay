@echo off
chcp 65001 >nul
title 停止 QQ 官方链 Bridge
echo 正在停止官方通道 bridge（qq_bridge_v2.py）...
echo （只停 bridge，不碰 NapCat / brain）
powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name='pythonw.exe' or Name='python.exe'\" | Where-Object { $_.CommandLine -match 'qq_bridge_v2' } | ForEach-Object { Write-Host ('  kill PID ' + $_.ProcessId); Stop-Process -Id $_.ProcessId -Force }"
timeout /t 2 /nobreak >nul
echo 完成。
timeout /t 4 /nobreak >nul
