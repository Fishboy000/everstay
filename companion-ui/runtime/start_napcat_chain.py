# -*- coding: utf-8 -*-
"""QQ 链路 · 起大号（NapCat + qq_bridge_napcat.py）—— QQ链路双入口 S4（2026-10-17）

统一流程（与 start_bot_chain.py 同一口径，公共件在 stop_lane.py）：
    1. 读 state
    2. 若 active 是【另一条】或另一条仍有进程 → 调 stop_lane.py 停掉它（先礼后兵）
    3. 等端口真的释放：3002（bridge）/ 6099（NapCat）—— 轮询确认，不许 sleep 死等
    4. 起自己（NapCat → 大号桥 → brain）
    5. 写 state（NapCat\\.qq_lane_state.json）→ 起 watchdog

NapCat 启动段（start_napcat）逐行沿用 start_qq_chain.py 的既有实现，只把
末尾的 `time.sleep(15)` 换成「轮询 6099」（6099 = WebUI，启动即听；3002 = OneBot WS，扫码登录后才听）。

用法：
    python start_napcat_chain.py
    python start_napcat_chain.py --dry-run     # 只打印将要做什么
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import stop_lane as L  # noqa: E402  公共件：state/判活/等端口/停一条线

LANE = "napcat"
OTHER = "bot"
BY = "start_napcat_chain.py"

NAP = L.NAP
XIA = L.XIA
PYW = L.PYW
QQ_NUM = "10000"   # 开源解耦 W4：实例 QQ 号不再入库，占位示意


# ─────────── NapCat 启动（逐行沿用 start_qq_chain.py，勿重构） ───────────
def ps1(cmd, timeout=8):
    return L._ps(cmd, timeout=timeout)


def start_napcat() -> None:
    uni = ""
    r = ps1("(Get-ItemProperty 'HKLM:\\SOFTWARE\\WOW6432Node\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\QQ' -ErrorAction SilentlyContinue).UninstallString", timeout=8)
    if r:
        uni = (r.stdout or b"").decode("utf-8", "replace").strip().strip('"')
    qq_exe = os.path.join(os.path.dirname(uni), "QQ.exe") if uni else ""
    if not (qq_exe and os.path.exists(qq_exe)):
        subprocess.Popen(["cmd", "/c", "cd /d \"%s\" && launcher-user.bat %s" % (NAP, QQ_NUM)],
                         cwd=str(NAP))
        return
    np = str(NAP)
    env = dict(os.environ)
    env["NAPCAT_PATCH_PACKAGE"] = os.path.join(np, "qqnt.json")
    env["NAPCAT_LOAD_PATH"] = os.path.join(np, "loadNapCat.js")
    env["NAPCAT_INJECT_PATH"] = os.path.join(np, "NapCatWinBootHook.dll")
    env["NAPCAT_LAUNCHER_PATH"] = os.path.join(np, "NapCatWinBootMain.exe")
    env["NAPCAT_MAIN_PATH"] = "file:///" + np.replace("\\", "/") + "/napcat.mjs"
    with open(os.path.join(np, "loadNapCat.js"), "w", encoding="utf-8") as f:
        f.write('(async () => {await import("file:///' + np.replace("\\", "/") + '/napcat.mjs")})()')
    log = open(os.path.join(np, "napcat_direct.log"), "ab")
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = subprocess.SW_HIDE          # 藏掉 NapCat 的控制台窗口（二维码已进面板）
    subprocess.Popen([os.path.join(np, "NapCatWinBootMain.exe"), qq_exe,
                      os.path.join(np, "NapCatWinBootHook.dll"), QQ_NUM],
                     cwd=np, env=env, stdout=log, stderr=log, startupinfo=si)


# ─────────── 其余步骤 ───────────
def start_bridge(dry: bool) -> bool:
    pids = L.lane_pids(LANE)
    if pids:
        print("[bridge] 大号桥已在运行 (pids %s)，不重复起" % pids)
        return True
    if not L.NAPCAT_BRIDGE.exists():
        print("[bridge] 找不到 %s" % L.NAPCAT_BRIDGE)
        return False
    if dry:
        print("DRY: would start napcat bridge %s (cwd=%s)" % (L.NAPCAT_BRIDGE, NAP))
        return True
    log = open(os.path.join(str(NAP), "bridge_direct.log"), "ab")
    subprocess.Popen([str(PYW), str(L.NAPCAT_BRIDGE)], cwd=str(NAP),
                     stdout=log, stderr=log, creationflags=L.CREATE_NO_WINDOW)
    print("[bridge] 已拉起 %s" % L.NAPCAT_BRIDGE)
    return True


def start_brain(dry: bool) -> bool:
    if L.port_listening(L.PORT_BRAIN):
        print("[brain] 已在运行 (%d)" % L.PORT_BRAIN)
        return True
    if L.brain_pids():
        print("[brain] 进程在但 %d 未监听（疑似卡死）→ 请到管理端重启大脑，本脚本不动它" % L.PORT_BRAIN)
        return True
    if dry:
        print("DRY: would start brain %s" % L.BRAIN)
        return True
    if not L.BRAIN.exists():
        print("[brain] 找不到 %s" % L.BRAIN)
        return False
    subprocess.Popen([str(PYW), str(L.BRAIN)], cwd=str(L.BRAIN.parent),
                     creationflags=L.CREATE_NO_WINDOW)
    print("[brain] 已拉起 %s" % L.BRAIN)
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
    ap = argparse.ArgumentParser(description="起大号（NapCat + qq_bridge_napcat.py）")
    ap.add_argument("--dry-run", action="store_true", help="只打印将要做什么，不真执行")
    args = ap.parse_args()
    dry = args.dry_run

    print("=" * 58)
    print("起大号（NapCat）%s" % ("  【DRY-RUN】" if dry else ""))
    print("=" * 58)

    st = L.read_state()
    print("[1] state：active=%r by=%r" % (st.get("active"), st.get("by")))

    # ── 单实例：自己已在跑 → 直接退出并提示，不重复起 ──
    mine = L.lane_pids(LANE)
    if mine:
        print("[2] 单实例：大号桥已在运行 (pids %s) → 直接退出，不重复起" % mine)
        if L.lane_alive(OTHER):
            print("[⚠️] 但小号桥也在跑（state=%r）——两条同时在跑，请先跑 stop_lane.py"
                  % st.get("active"))
        elif st.get("active") != LANE:
            print("[⚠️] state 与实际不一致（active=%r，实际=napcat）→ 未擅改 state，请人工确认"
                  % st.get("active"))
        return 0

    # ── 互斥：停另一条 ──
    other_busy = (st.get("active") == OTHER) or L.lane_alive(OTHER)
    if other_busy:
        print("[3] 互斥：小号那条仍在跑（state=%s / 进程=%s）→ 停它"
              % (st.get("active") == OTHER, L.lane_pids(OTHER)))
        if not L.stop_lane(OTHER, dry_run=dry):
            print("[✗] 停小号失败 → 中止，不起自己（否则会抢 3002 / 撞 .bridge.lock）")
            return 2
    else:
        print("[3] 互斥：小号未运行，无需停")

    # ── 等端口释放 ──
    print("[4] 等端口释放：3002 / 6099")
    if not L.wait_ports_free([L.PORT_BRIDGE, L.PORT_NAPCAT], dry_run=dry):
        print("[✗] 端口未释放 → 中止")
        return 3

    # ── 起自己 ──
    if L.port_listening(L.PORT_NAPCAT):
        print("[5-1] NapCat 已在运行 (6099)")
    elif dry:
        print("DRY: would start NapCat (NapCatWinBootMain.exe + launcher-user.bat %s)" % QQ_NUM)
    else:
        print("[5-1] 启动 NapCat ...")
        start_napcat()
        # 6099 = WebUI，启动即听；3002 要等扫码登录。⛔ 轮询确认，不用 sleep 死等。
        if not L.wait_ports_listening([L.PORT_NAPCAT], timeout=45):
            print("[⚠️] 45s 内 6099 未监听 —— 可能仍在启动；大号桥照样起（它会自己重试连 3002）")

    print("[5-2] 起大号桥")
    if not start_bridge(dry):
        return 4

    print("[5-3] brain")
    if not start_brain(dry):
        return 4

    # ── 写 state → 起 watchdog ──
    print("[6] 写 state")
    L.write_state(LANE, BY, dry_run=dry)
    print("[7] 起 watchdog")
    start_watchdog(dry)

    print("─" * 58)
    print("[完成] 大号链路已起；6099=%s 3002=%s；state=%s"
          % (L.port_listening(L.PORT_NAPCAT), L.port_listening(L.PORT_BRIDGE),
             L.read_state().get("active") if not dry else "napcat(未写)"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
