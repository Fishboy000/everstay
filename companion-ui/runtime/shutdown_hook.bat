@echo off
rem ============================================================
rem  QQAI shutdown hook - graceful stop before shutdown/restart
rem  Triggered by scheduled task on EventID 1074 (shutdown/restart)
rem  v2 (2026-09-06): wmic+for/f parsing was broken (col order = CommandLine
rem  first, spaces split tokens -> taskkill got garbage, watchdog/brain/bridge
rem  never died). Rewritten as silent PowerShell one-liners (Get-CimInstance
rem  by command-line match, same as stop_bot.ps1) - no delays so Windows
rem  shutdown is not held up.
rem  ASCII only on purpose (bat codepage safety).
rem ============================================================

rem 1. stop watchdog (powershell running watchdog.ps1)
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*watchdog.ps1*' -and $_.ProcessId -ne $PID } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"

rem 2. stop brain.py
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*api_brain*brain.py*' -and $_.ProcessId -ne $PID } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"

rem 3. stop bridge (qq_bridge_v2.py)
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*qq_bridge_v2.py*' -and $_.ProcessId -ne $PID } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"

rem 4. stop NapCat
taskkill /IM NapCatWinBootMain.exe /F >nul 2>&1

rem 5. stop QQ (login state is flushed when QQ exits before OS shutdown)
taskkill /IM QQ.exe >nul 2>&1
ping -n 2 127.0.0.1 >nul
taskkill /IM QQ.exe /F >nul 2>&1
