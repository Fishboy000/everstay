# -*- coding: utf-8 -*-
"""⛔ 已废弃（QQ链路双入口 S4，2026-10-17）：本文件由 start_napcat_chain.py 取代。

为什么文件还留着：面板 `qq_start`（sim_chat_web.pyw:3602）与 `api_brain_gui.pyw:559`
仍在按这个名字调它 —— 删掉/改名会让调用方**静默失效**（面板点了没反应、还不报错）。
所以保留为**转发壳**，行为 = 完整走 start_napcat_chain.py 的互斥流程
（读 state → 停另一条 → 等 3002/6099 释放 → 起 NapCat+大号桥+brain → 写 state → 起 watchdog）。

历史（为什么必须改）：原来第 80-88 行起的是 `NapCat\\qq_bridge_v2.py` —— 那个文件
在 S2 已整体改造成**官方通道版**并搬到 `companion-ui\\runtime\\qqbot\\`。
照原样调用 = 「起 NapCat（占 3002）+ 起官方桥（也要 3002）」⇒ 抢端口 + 撞 `.bridge.lock`。

分工：
    大号（NapCat）  → start_napcat_chain.py
    小号（QQBot）   → start_bot_chain.py
    停              → stop_lane.py
"""
import runpy
import sys
from pathlib import Path

_TARGET = Path(__file__).resolve().parent / "start_napcat_chain.py"
sys.argv = [str(_TARGET)] + sys.argv[1:]
runpy.run_path(str(_TARGET), run_name="__main__")
