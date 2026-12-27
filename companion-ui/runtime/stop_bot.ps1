# -*- coding: utf-8 -*-
# QQ分身 一键停止 (PowerShell 原生, 2026-09-06 重写)
# 为什么重写: 旧 stop_bot.bat 用 wmic + for /f "tokens=N" 解析进程列表,
#   但 wmic 输出列序=CommandLine在左/ProcessId在右 且 CommandLine 含空格会被切碎,
#   tokens 永远拿不到 PID → 杀 brain/watchdog/bridge 全部静默失效;
#   且 wmic 管道输出为 UTF-16, findstr 匹配不可靠。只有 taskkill /IM 能杀 NapCat/QQ,
#   于是 watchdog 存活 → 30 秒内把被杀进程全部拉回。
# 本脚本与 watchdog.ps1 的 Test-PyProc 同思路: Get-CimInstance 按命令行精确匹配。
# 停止顺序: watchdog 最先(否则它会拉回后面的), 再 brain/bridge/NapCat/QQ。
$ErrorActionPreference = 'SilentlyContinue'

function Stop-CmdLine([string]$nameMatch, [string]$desc) {
    $hits = Get-CimInstance Win32_Process |
        Where-Object { $_.CommandLine -like "*$nameMatch*" -and $_.ProcessId -ne $PID }
    if (-not $hits) {
        Write-Host ("[停止] {0} 未在运行" -f $desc)
        return
    }
    foreach ($p in $hits) {
        Stop-Process -Id $p.ProcessId -Force
        Write-Host ("[停止] {0} PID {1}" -f $desc, $p.ProcessId)
    }
}

Write-Host "================================================"
Write-Host "  QQ分身 一键停止 (v2 - PowerShell 原生)"
Write-Host "================================================"

Write-Host "[1/5] 停止守护进程 watchdog..."
Stop-CmdLine "watchdog" "watchdog(vbs/ps1)"
Start-Sleep -Seconds 2   # 确保 watchdog 先死透, 不会拉回后续进程

Write-Host "[2/5] 停止 AI大脑 brain.py..."
Stop-CmdLine "api_brain\brain.py" "brain.py"

Write-Host "[3/5] 停止 Bridge qq_bridge_v2.py..."
Stop-CmdLine "qq_bridge_v2.py" "qq_bridge_v2.py"

Write-Host "[4/5] 停止 NapCat..."
$nap = Get-Process NapCatWinBootMain -ErrorAction SilentlyContinue
if ($nap) {
    # 先礼貌关（不带强制参数）⇒ 让它自己退，登录态才有可能落盘（2026-10-16）
    $nap | Stop-Process -ErrorAction SilentlyContinue
    $t0 = Get-Date
    while ((((Get-Date) - $t0).TotalSeconds -lt 3) -and (Get-Process NapCatWinBootMain -ErrorAction SilentlyContinue)) {
        Start-Sleep -Milliseconds 500
    }
    $nap2 = Get-Process NapCatWinBootMain -ErrorAction SilentlyContinue
    if ($nap2) { $nap2 | Stop-Process -Force; Write-Host "[停止] NapCatWinBootMain (兜底强杀)" }
    else       { Write-Host "[停止] NapCatWinBootMain" }
} else { Write-Host "[停止] NapCat 未在运行" }

Write-Host "[5/5] 停止 QQ..."
$qq = Get-Process QQ -ErrorAction SilentlyContinue
if ($qq) {
    # 先礼貌关（不带强制参数）⇒ 让 QQ 自己退，登录态才有可能落盘（2026-10-16）
    $qq | Stop-Process -ErrorAction SilentlyContinue
    $t0 = Get-Date
    while ((((Get-Date) - $t0).TotalSeconds -lt 3) -and (Get-Process QQ -ErrorAction SilentlyContinue)) {
        Start-Sleep -Milliseconds 500
    }
    $qq2 = Get-Process QQ -ErrorAction SilentlyContinue
    if ($qq2) { $qq2 | Stop-Process -Force; Write-Host "[停止] QQ (兜底强杀)" }
    else      { Write-Host "[停止] QQ" }
} else { Write-Host "[停止] QQ 未在运行" }

Start-Sleep -Seconds 2
Write-Host "================================================"
Write-Host "  最终状态:"
$chkBrain  = Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like "*api_brain*brain.py*" }
$chkBridge = Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like "*qq_bridge_v2.py*" }
$chkWatch  = Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like "*watchdog*" }
$chkNap    = Get-Process NapCatWinBootMain -ErrorAction SilentlyContinue
$chkQQ     = Get-Process QQ -ErrorAction SilentlyContinue
Write-Host ("  [watchdog] {0}" -f ($(if ($chkWatch) { '仍在运行!' } else { '已停止' })))
Write-Host ("  [AI大脑]   {0}" -f ($(if ($chkBrain) { '仍在运行!' } else { '已停止' })))
Write-Host ("  [Bridge]   {0}" -f ($(if ($chkBridge) { '仍在运行!' } else { '已停止' })))
Write-Host ("  [NapCat]   {0}" -f ($(if ($chkNap) { '仍在运行!' } else { '已停止' })))
Write-Host ("  [QQ]       {0}" -f ($(if ($chkQQ) { '仍在运行!' } else { '已停止' })))
Write-Host "================================================"
