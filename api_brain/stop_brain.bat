@echo off
chcp 65001 >nul
echo 停止 API 大脑...
taskkill /f /fi "WINDOWTITLE eq QQ分身 API 大脑*" >nul 2>&1
powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | Where-Object { $_.CommandLine -like '*api_brain*brain.py*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force; Write-Host ('已停止 PID ' + $_.ProcessId) }"
echo 完成
pause
