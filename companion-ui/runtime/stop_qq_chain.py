# -*- coding: utf-8 -*-
"""纯 Python 停止 QQ 链路：watchdog -> bridge -> NapCat -> QQ（brain 由管理端另行控制）。

2026-09-26 修顺序：原来一次性全停，watchdog 可能在被杀前的那一瞬间又把 bridge 拉起来
（新进程不在枚举结果里 → 残留）。现在先停 watchdog，等它死透，再停链路组件。
"""
import subprocess, time

def _stop(match_ps, timeout=15):
    subprocess.run(["powershell","-NoProfile","-NonInteractive","-Command", match_ps],
                   capture_output=True, timeout=timeout,
                   creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))

# 1) 先停 watchdog（含 vbs 启动器），断掉自动拉起
_STOP_WD = ("Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { "
            "($_.CommandLine -like '*watchdog*.ps1*') -or ($_.CommandLine -like '*watchdog_hidden.vbs*') "
            "} | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }")
_stop(_STOP_WD)
time.sleep(2)   # 等它真的退出

# 2) 先停 bridge（无状态要落盘 ⇒ 照旧硬杀）
#    2026-10-17 回修单2 §R3：本脚本的语义是「**QQ 整链下线：两条线的桥都停**」——
#    两个调用方都是整链场景：offline_shutdown.py:49（关窗秒关收尾）、
#    sim_chat_web.pyw:3617（面板「停止 QQ 链路」）。
#    ⇒ 判据必须【两个关键词都匹配】：大号 qq_bridge_napcat.py + 小号 qq_bridge_v2.py。
#    ⛔ 别为了"精确"去读 .qq_lane_state.json 只停一条 —— 关窗时两条都该停，
#       按 state 只停一条反而会漏（state 写坏 / 两条都在跑 时）。
_STOP_BRIDGE = ("Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { "
                "$_.CommandLine -like '*qq_bridge_napcat.py*' -or "
                "$_.CommandLine -like '*qq_bridge_v2.py*' "
                "} | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }")
_stop(_STOP_BRIDGE)


def _qq_alive():
    """QQ.exe / NapCatWinBootMain.exe 是否还有存活"""
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                        "((Get-Process QQ,NapCatWinBootMain -ErrorAction SilentlyContinue) | Measure-Object).Count"],
                       capture_output=True, timeout=15,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        return int((r.stdout or b"").decode("utf-8", "replace").strip() or 0) > 0
    except Exception:
        return False


# 3) QQ / NapCat：先发礼貌关闭（不带强制参数）⇒ 让它自己退，登录态才有可能落盘
#    （2026-10-16：原来一律强制杀 ⇒ 登录态不落盘 ⇒ 下次启动要重新扫码）
_STOP_QQ_POLITE = ("Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { "
                   "$_.Name -in 'QQ.exe','NapCatWinBootMain.exe' "
                   "} | ForEach-Object { Stop-Process -Id $_.ProcessId -ErrorAction SilentlyContinue }")
_STOP_QQ_FORCE = ("Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { "
                  "$_.Name -in 'QQ.exe','NapCatWinBootMain.exe' "
                  "} | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }")
_stop(_STOP_QQ_POLITE)                                # ① 礼貌关
_t0 = time.time()
while time.time() - _t0 < 3.0 and _qq_alive():        # ② 轮询等它自己退（上限 3s）
    time.sleep(0.5)
_stop(_STOP_QQ_FORCE)                                 # ③ 仍在才硬杀兜底
time.sleep(2)
print("QQ 链路已停止（watchdog 已先停，不会再拉起）")
