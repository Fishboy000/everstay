# -*- coding: utf-8 -*-
"""纯 Python 停止本副本的 QQ 链路：watchdog → bridge → 本副本的 NapCat 进程树。

2026-12-28 修：
  · 匹配只认本副本路径（同机并存稳定版/开源版时不会误杀别的副本）；
  · 只停本副本 NapCat 启动的进程树（NapCatWinBootMain.exe 及其子进程），
    不再按进程名杀所有 QQ.exe —— 避免关软件把用户自己的 QQ 客户端一起关掉；
  · 顺序仍先停 watchdog，再停 bridge，最后停 NapCat 进程树。
"""
import subprocess
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent          # companion-ui/runtime 或 midsummer-cicada/runtime
ROOT = HERE.parents[1]                          # 副本根目录（api_brain / companion-ui 的上一级）


def _root_ps() -> str:
    return str(ROOT).replace("'", "''").lower()


def _stop(match_ps: str, timeout: int = 15):
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", match_ps],
            capture_output=True, timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception:
        pass


# 1) 先停 watchdog（含 vbs 启动器），断掉自动拉起；只匹配本副本路径。
_STOP_WD = """
$rt = '%s'
Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
  $_.CommandLine -and $_.CommandLine.ToLower().Contains($rt) -and (
    $_.CommandLine -like '*watchdog*.ps1*' -or $_.CommandLine -like '*watchdog_hidden.vbs*'
  )
} | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
""" % _root_ps()
_stop(_STOP_WD)
time.sleep(2)   # 等 watchdog 真正退出，防止它把 bridge 又拉起来

# 2) 再停 bridge（两条线都匹配：大号 qq_bridge_napcat.py + 小号 qq_bridge_v2.py），限定本副本路径。
_STOP_BRIDGE = """
$rt = '%s'
Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
  $_.CommandLine -and $_.CommandLine.ToLower().Contains($rt) -and (
    $_.CommandLine -like '*qq_bridge_napcat.py*' -or $_.CommandLine -like '*qq_bridge_v2.py*'
  )
} | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
""" % _root_ps()
_stop(_STOP_BRIDGE)

# 3) 停本副本的 NapCat 进程树（NapCatWinBootMain.exe 及其子进程 QQ.exe）。
#    不按名字全局杀 QQ.exe —— 用户自己的 QQ 客户端可能也开着。
_STOP_NAPCAT_TREE = """
$rt = '%s'
$all = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue)
$roots = @($all | Where-Object {
  $_.Name -eq 'NapCatWinBootMain.exe' -and $_.CommandLine -and $_.CommandLine.ToLower().Contains($rt)
})
if ($roots.Count -gt 0) {
  $kill = New-Object 'System.Collections.Generic.HashSet[int]'
  foreach ($p in $roots) { [void]$kill.Add([int]$p.ProcessId) }
  $changed = $true
  while ($changed) {
    $changed = $false
    foreach ($proc in $all) {
      if ($kill.Contains([int]$proc.ParentProcessId) -and -not $kill.Contains([int]$proc.ProcessId)) {
        [void]$kill.Add([int]$proc.ProcessId)
        $changed = $true
      }
    }
  }
  foreach ($procId in $kill) { Stop-Process -Id $procId -Force -ErrorAction SilentlyContinue }
  Write-Output ("napcat_tree=" + ($kill -join ','))
}
""" % _root_ps()
_stop(_STOP_NAPCAT_TREE)
time.sleep(0.5)
print("QQ 链路已停止（仅本副本：watchdog / bridge / NapCat 进程树；未动其它副本与个人 QQ）")