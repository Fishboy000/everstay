# -*- coding: utf-8 -*-
"""停止本开源版实例的所有 python 进程（按副本路径匹配，不影响其它实例）。

bat 直接调 powershell 传中文路径有编码坑，这里用 Python 中转：
Python(subprocess, Unicode) → powershell，中文路径可正确传递。
"""
import os
import subprocess

root = os.path.dirname(os.path.abspath(__file__))
ps = (
    "Get-CimInstance Win32_Process | "
    "Where-Object { $_.Name -like 'python*' -and $_.CommandLine -like '*" + root + "*' } | "
    "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue; "
    "Write-Host ('stopped PID ' + $_.ProcessId) }"
)
r = subprocess.run(
    ["powershell", "-NoProfile", "-Command", ps],
    capture_output=True, text=True, encoding="utf-8", errors="replace",
)
out = (r.stdout or "").strip()
print(out if out else "（没有正在运行的本实例进程）")
