# -*- coding: utf-8 -*-
"""QQ 链路 · 起小号（QQBot 官方通道）—— QQ链路双入口 S4（2026-10-17）

统一流程（与 start_napcat_chain.py 同一口径，公共件在 stop_lane.py）：
    1. 读 state
    2. 若 active 是【另一条】或另一条仍有进程 → 调 stop_lane.py 停掉它（先礼后兵）
    3. 等端口真的释放：3002（bridge）/ 6099（NapCat）—— 轮询确认，不许 sleep 死等
    4. 起自己（brain → 小号桥 qq_bridge_v2.py）
    5. 写 state（NapCat\\.qq_lane_state.json）→ 起 watchdog

用法：
    python start_bot_chain.py
    python start_bot_chain.py --dry-run     # 只打印将要做什么
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import stop_lane as L  # noqa: E402  公共件：state/判活/等端口/停一条线

LANE = "bot"
OTHER = "napcat"
BY = "start_bot_chain.py"


def start_brain(dry: bool) -> bool:
    if L.port_listening(L.PORT_BRAIN):
        print("[brain] 已在运行 (38571)")
        return True
    if L.brain_pids():
        print("[brain] 进程在但 38571 未监听（疑似卡死）→ 请到管理端重启大脑，本脚本不动它")
        return True
    if dry:
        print("DRY: would start brain %s" % L.BRAIN)
        return True
    if not L.BRAIN.exists():
        print("[brain] 找不到 %s" % L.BRAIN)
        return False
    subprocess.Popen([str(L.PYW), str(L.BRAIN)], cwd=str(L.BRAIN.parent),
                     creationflags=L.CREATE_NO_WINDOW)
    print("[brain] 已拉起 %s" % L.BRAIN)
    return True


def start_bridge(dry: bool) -> bool:
    pids = L.lane_pids(LANE)
    if pids:
        print("[bridge] 小号桥已在运行 (pids %s)，不重复起" % pids)
        return True
    if not L.BOT_BRIDGE.exists():
        print("[bridge] 找不到 %s" % L.BOT_BRIDGE)
        return False
    if dry:
        print("DRY: would start bot bridge %s (cwd=%s)"
              % (L.BOT_BRIDGE, L.BOT_BRIDGE.parent))
        return True
    # 全新克隆没有 NapCat/（被 .gitignore）：先建目录，否则 open(bridge_direct.log) 会 FileNotFoundError
    L.NAP.mkdir(parents=True, exist_ok=True)
    log = open(str(L.NAP / "bridge_direct.log"), "ab")
    subprocess.Popen([str(L.PYW), str(L.BOT_BRIDGE)], cwd=str(L.BOT_BRIDGE.parent),
                     stdout=log, stderr=log, creationflags=L.CREATE_NO_WINDOW)
    print("[bridge] 已拉起 %s" % L.BOT_BRIDGE)
    return True


def start_watchdog(dry: bool) -> None:
    if L.watchdog_pids():
        print("[watchdog] 已在运行 (pids %s)" % L.watchdog_pids())
        return
    if dry:
        print("DRY: would start watchdog via %s" % L.WATCHDOG_VBS)
        return
    if not L.WATCHDOG_VBS.exists():
        print("[watchdog] 找不到 %s（跳过）" % L.WATCHDOG_VBS)
        return
    subprocess.Popen(["wscript.exe", str(L.WATCHDOG_VBS)],
                     creationflags=L.CREATE_NO_WINDOW)
    print("[watchdog] 已拉起（它将只拉 state=active 的那条）")


def main() -> int:
    ap = argparse.ArgumentParser(description="起小号（QQBot 官方通道）")
    ap.add_argument("--dry-run", action="store_true", help="只打印将要做什么，不真执行")
    args = ap.parse_args()
    dry = args.dry_run

    print("=" * 58)
    print("起小号（QQBot 官方）%s" % ("  【DRY-RUN】" if dry else ""))
    print("=" * 58)

    st = L.read_state()
    print("[1] state：active=%r by=%r" % (st.get("active"), st.get("by")))

    # ── 单实例：自己已在跑 → 直接退出并提示，不重复起 ──
    mine = L.lane_pids(LANE)
    if mine:
        print("[2] 单实例：小号桥已在运行 (pids %s) → 直接退出，不重复起" % mine)
        if L.lane_alive(OTHER) or L.napcat_client_pids():
            print("[⚠️] 但大号那条也在跑（state=%r）——两条同时在跑，请先跑 stop_lane.py"
                  % st.get("active"))
        elif st.get("active") != LANE:
            print("[⚠️] state 与实际不一致（active=%r，实际=bot）→ 未擅改 state，请人工确认"
                  % st.get("active"))
        return 0

    # ── 互斥：停另一条 ──
    other_busy = (st.get("active") == OTHER) or L.lane_alive(OTHER) or bool(L.napcat_client_pids())
    if other_busy:
        print("[3] 互斥：大号那条仍在跑（state=%s / 进程桥=%s / 客户端=%s）→ 停它"
              % (st.get("active") == OTHER, L.lane_pids(OTHER), L.napcat_client_pids()))
        if not L.stop_lane(OTHER, dry_run=dry):
            print("[✗] 停大号失败 → 中止，不起自己（否则会抢 3002 / 撞 .bridge.lock）")
            return 2
    else:
        print("[3] 互斥：大号未运行，无需停")

    # ── 等端口释放 ──
    print("[4] 等端口释放：3002 / 6099")
    if not L.wait_ports_free([L.PORT_BRIDGE, L.PORT_NAPCAT], dry_run=dry):
        print("[✗] 端口未释放 → 中止")
        return 3

    # ── 起自己 ──
    print("[5] 起自己：brain → 小号桥")
    if not start_brain(dry):
        return 4
    if not start_bridge(dry):
        return 4
    if not dry:
        # 小号桥起来后会开一个空 3002 监听（brain 据此判「QQ 链在场」）；等它真的听上再说成功
        if not L.wait_ports_listening([L.PORT_BRIDGE], timeout=25):
            print("[⚠️] 25s 内 3002 未监听：桥进程=%s。可能是尚未 READY（看 NapCat\\bridge.log）"
                  % L.lane_pids(LANE))

    # ── 写 state → 起 watchdog ──
    print("[6] 写 state")
    L.write_state(LANE, BY, dry_run=dry)
    print("[7] 起 watchdog")
    start_watchdog(dry)

    print("─" * 58)
    print("[完成] 小号链路已起；state=%s" % (L.read_state().get("active") if not dry else "bot(未写)"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
