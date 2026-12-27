# -*- coding: utf-8 -*-
"""QQ 链路 · 统一停（QQ链路双入口 S4，2026-10-17）

按 NapCat\\.qq_lane_state.json 停「当前那条线」，**先礼后兵**：
    礼貌关 → 轮询最多 3s → 硬杀兜底（沿用 stop_qq_chain.py 既有做法）

本文件同时是三条启停器的公共件（读/写 state、判活、等端口、停一条线）：
    start_napcat_chain.py / start_bot_chain.py / stop_lane.py 都 import 它 ⇒ 口径只有一份。

用法：
    python stop_lane.py                 # 停 state 里 active 的那条，成功后 state 置 null
    python stop_lane.py --dry-run       # 只打印将要做什么，不动任何东西
    python stop_lane.py --lane napcat   # 只停指定那条，**不改 state**（供启停器调用）

⚠️ 本脚本只做「停」。起由 start_*_chain.py 负责 ⇒ 谁起的谁写 state。
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _find_root() -> Path:
    """向上找项目根：以 api_brain/brain.py 为标记。⛔ 不许写 parents[N]（目录深度会变）。"""
    here = Path(__file__).resolve().parent
    for p in [here, *here.parents]:
        if (p / "api_brain" / "brain.py").exists():
            return p
    return here.parent


ROOT = _find_root()
NAP = ROOT / "NapCat"
XIA = ROOT / "companion-ui"
# v2 没有自己的 python311，复用 v1 的只读解释器（2026-12-07 迁移 QQ 链时补）
_pyw = ROOT / "python311" / "pythonw.exe"
if not _pyw.exists():
    _pyw = Path(sys.executable).with_name("pythonw.exe")
PYW = _pyw
TOOLS = XIA / "runtime"

# ⛔ 状态文件放 NapCat\ 不放 qqbot\ —— 它与 .bridge.lock 同理属运行时；
#    NapCat\ 整目录已被 gitignore，不需要再加规则。
STATE_FILE = NAP / ".qq_lane_state.json"

BOT_BRIDGE = TOOLS / "qqbot" / "qq_bridge_v2.py"     # 小号：官方 QQ Bot API v2
NAPCAT_BRIDGE = NAP / "qq_bridge_napcat.py"          # 大号：NapCat / OneBot WS
WATCHDOG_PS1 = TOOLS / "watchdog.ps1"
WATCHDOG_VBS = TOOLS / "watchdog_hidden.vbs"
BRAIN = ROOT / "api_brain" / "brain.py"

LANES = ("napcat", "bot")
LANE_LABEL = {"napcat": "大号（NapCat）", "bot": "小号（QQBot 官方）"}

PORT_BRIDGE = 3002   # NapCat 的 OneBot WS / 官方桥的在场监听（互斥后任一时刻只一个）
PORT_NAPCAT = 6099   # NapCat WebUI（启动即听，早于扫码登录）
PORT_BRAIN = int(os.environ.get("AC_BRAIN_LOCK_PORT") or 38571)   # 由 启动.bat 注入 48581


# ────────────────────────── state ──────────────────────────
def read_state() -> dict:
    """读 .qq_lane_state.json；读不到/坏掉 → {"active": None}（⛔ 不猜默认值）。"""
    try:
        d = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        if isinstance(d, dict):
            return d
    except Exception:
        pass
    return {"active": None, "ts": None, "by": None}


def write_state(active, by: str, dry_run: bool = False) -> None:
    """原子写 state（tmp → os.replace）。active 只能是 'napcat' / 'bot' / None。"""
    if active not in LANES:
        active = None
    payload = {"active": active,
               "ts": datetime.now().isoformat(timespec="seconds"),
               "by": by}
    if dry_run:
        print("DRY: would write %s = %s" % (STATE_FILE, json.dumps(payload, ensure_ascii=False)))
        return
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_name(STATE_FILE.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, STATE_FILE)
    print("[state] 已写 %s = active:%s by:%s" % (STATE_FILE.name, active, by))


# ────────────────────────── 进程 ──────────────────────────
def _ps(cmd: str, timeout: int = 15):
    try:
        return subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd],
            capture_output=True, timeout=timeout,
            creationflags=CREATE_NO_WINDOW)
    except Exception:
        return None


def _out(r) -> str:
    return (r.stdout or b"").decode("utf-8", "replace") if r else ""


def _ids(text: str) -> list:
    return [int(x) for x in text.split() if x.strip().isdigit()]


def proc_pids(keyword: str) -> list:
    """命令行含 keyword 的进程 PID。
    ⚠️ 必须 -ne $PID：这条 PowerShell 自己的命令行里就带着 keyword（字面量），
       不排除会把自己算进去（stop_qq_chain.py 的老写法就有这个隐患）。"""
    cmd = ("Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { "
           "$_.CommandLine -like '*%s*' -and $_.ProcessId -ne $PID "
           "} | ForEach-Object { $_.ProcessId }" % keyword)
    return [p for p in _ids(_out(_ps(cmd))) if p != os.getpid()]


def pids_by_names(names) -> list:
    """按进程名取 PID（QQ.exe / NapCatWinBootMain.exe）"""
    lst = ",".join("'%s'" % n for n in names)
    cmd = ("Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { "
           "$_.Name -in %s } | ForEach-Object { $_.ProcessId }" % lst)
    return _ids(_out(_ps(cmd)))


def pids_alive(pids) -> list:
    pids = [p for p in pids if p]
    if not pids:
        return []
    cmd = ("Get-Process -Id %s -ErrorAction SilentlyContinue | ForEach-Object { $_.Id }"
           % ",".join(str(p) for p in pids))
    return _ids(_out(_ps(cmd)))


def _kill(pids, force: bool) -> None:
    if not pids:
        return
    tail = "-Force" if force else "-ErrorAction SilentlyContinue"
    _ps("Get-Process -Id %s -ErrorAction SilentlyContinue | Stop-Process %s"
        % (",".join(str(p) for p in pids), tail))


def stop_pids(pids, label: str, dry_run: bool = False, force_only: bool = False) -> bool:
    """先礼后兵：礼貌关 → 轮询最多 3s → 仍在才硬杀兜底。返回是否全部停下。"""
    pids = [p for p in pids if p and p != os.getpid()]
    if not pids:
        print("[停] %s：未在运行" % label)
        return True
    if dry_run:
        print("DRY: would stop %s (pids %s)%s"
              % (label, pids, " [直接硬杀]" if force_only else " [礼貌关→3s→硬杀]"))
        return True
    _kill(pids, force=force_only)
    rest = pids_alive(pids)
    t0 = time.time()
    while rest and (time.time() - t0) < 3.0:      # 轮询，不死等
        time.sleep(0.2)
        rest = pids_alive(pids)
    if rest:
        print("[停] %s 礼貌关未退（%s）→ 硬杀兜底" % (label, rest))
        _kill(rest, force=True)
        t0 = time.time()
        while rest and (time.time() - t0) < 1.5:
            time.sleep(0.2)
            rest = pids_alive(rest)
    print("[停] %s → %s" % (label, "已停" if not rest else "仍在运行 %s" % rest))
    return not rest


# ────────────────────────── 端口 ──────────────────────────
def port_listening(port: int, timeout: float = 0.3) -> bool:
    """只读内核 TCP 表判断 LISTEN，**绝不发起 connect**（2026-12-07 实测教训）。

    brain 的单实例锁 socket 是 listen(1) 且从不 accept：用 connect 探一次就占一个
    backlog 位，探两次队列就满，之后连真在监听的端口都会返回失败 —— 链路启停器
    会误判「brain 进程在但端口没监听」。iphlpapi 不可用才退回 connect 兜底。
    """
    try:
        import ctypes
        from ctypes import wintypes
        AF_INET, TCP_TABLE_OWNER_PID_LISTENER = 2, 3
        iphlpapi = ctypes.WinDLL("iphlpapi")
        size = wintypes.DWORD(0)
        iphlpapi.GetExtendedTcpTable(None, ctypes.byref(size), False,
                                     AF_INET, TCP_TABLE_OWNER_PID_LISTENER, 0)
        if size.value < 4:
            raise OSError("empty tcp table")
        buf = ctypes.create_string_buffer(size.value)
        rc = iphlpapi.GetExtendedTcpTable(buf, ctypes.byref(size), False,
                                          AF_INET, TCP_TABLE_OWNER_PID_LISTENER, 0)
        if rc != 0:
            raise OSError("GetExtendedTcpTable rc=%s" % rc)
        num = ctypes.cast(buf, ctypes.POINTER(wintypes.DWORD))[0]

        class _ROW(ctypes.Structure):
            _fields_ = [("state", wintypes.DWORD), ("laddr", wintypes.DWORD),
                        ("lport", wintypes.DWORD), ("raddr", wintypes.DWORD),
                        ("rport", wintypes.DWORD), ("opid", wintypes.DWORD)]

        rows = (_ROW * num).from_buffer(buf, ctypes.sizeof(wintypes.DWORD))
        want = int(port)
        for row in rows:
            local = (row.lport >> 8) | ((row.lport & 0xFF) << 8)   # ntohs
            if local == want:
                return True
        return False
    except Exception:
        s = socket.socket()
        s.settimeout(timeout)
        try:
            return s.connect_ex(("127.0.0.1", port)) == 0
        finally:
            s.close()


def wait_ports_free(ports, timeout: float = 15.0, dry_run: bool = False) -> bool:
    """等端口真的释放。⛔ 轮询确认，不许 sleep 死等。"""
    ports = list(ports)
    if dry_run:
        busy = [p for p in ports if port_listening(p)]
        print("DRY: would wait until %s released (now busy=%s)" % (ports, busy or "无"))
        return True
    t0 = time.time()
    while True:
        busy = [p for p in ports if port_listening(p)]
        if not busy:
            print("[端口] %s 已释放（等待 %.1fs）" % (ports, time.time() - t0))
            return True
        if (time.time() - t0) >= timeout:
            print("[端口] 超时 %.0fs，仍被占用: %s" % (timeout, busy))
            return False
        time.sleep(0.25)


def wait_ports_listening(ports, timeout: float = 20.0, dry_run: bool = False) -> bool:
    """等端口起来（起完自己后确认真的活了）。同样轮询。"""
    ports = list(ports)
    if dry_run:
        print("DRY: would wait until %s listening" % ports)
        return True
    t0 = time.time()
    while True:
        ok = [p for p in ports if port_listening(p)]
        if len(ok) == len(ports):
            print("[端口] %s 已监听（等待 %.1fs）" % (ports, time.time() - t0))
            return True
        if (time.time() - t0) >= timeout:
            print("[端口] 超时 %.0fs，未监听: %s（已听: %s）"
                  % (timeout, [p for p in ports if p not in ok], ok))
            return False
        time.sleep(0.25)


# ────────────────────────── 判活 ──────────────────────────
def lane_pids(lane: str) -> list:
    if lane == "bot":
        return proc_pids("qq_bridge_v2.py")
    if lane == "napcat":
        return proc_pids("qq_bridge_napcat.py")
    return []


def lane_alive(lane: str) -> bool:
    return bool(lane_pids(lane))


def napcat_client_pids() -> list:
    return pids_by_names(["NapCatWinBootMain.exe", "QQ.exe"])


def watchdog_pids() -> list:
    return sorted(set(proc_pids("watchdog.ps1") + proc_pids("watchdog_hidden.vbs")))


def brain_pids() -> list:
    return proc_pids("brain.py")


def snapshot() -> dict:
    return {
        "state": read_state(),
        "bot_bridge": lane_pids("bot"),
        "napcat_bridge": lane_pids("napcat"),
        "napcat_client": napcat_client_pids(),
        "watchdog": watchdog_pids(),
        "brain": brain_pids(),
        "ports": {p: port_listening(p) for p in (PORT_BRIDGE, PORT_NAPCAT, PORT_BRAIN)},
    }


# ────────────────────────── 停一条线 ──────────────────────────
def stop_lane(lane: str, dry_run: bool = False) -> bool:
    """停指定那条线的全部进程，并等它占的端口释放。不改 state（由调用方决定）。"""
    if lane not in LANES:
        print("[停] 未知 lane: %r（只接受 %s）" % (lane, LANES))
        return False
    print("─" * 58)
    print("[停] %s  lane=%s%s" % (LANE_LABEL[lane], lane, "  【DRY-RUN】" if dry_run else ""))
    print("─" * 58)

    ok = True
    # ① watchdog 先停 —— 否则它会在我们杀 bridge 的间隙把链路又拉回来（stop_qq_chain.py 同款顺序）
    ok &= stop_pids(watchdog_pids(), "watchdog（watchdog.ps1 / watchdog_hidden.vbs）", dry_run)

    if lane == "bot":
        ok &= stop_pids(lane_pids("bot"), "小号桥 qq_bridge_v2.py", dry_run)
        ok &= wait_ports_free([PORT_BRIDGE], dry_run=dry_run)
    else:
        ok &= stop_pids(lane_pids("napcat"), "大号桥 qq_bridge_napcat.py", dry_run)
        # NapCat 与它注入的 QQ 客户端：礼貌关 → 3s → 硬杀（让登录态有机会落盘，2026-10-16 定法）
        ok &= stop_pids(pids_by_names(["NapCatWinBootMain.exe"]),
                        "NapCatWinBootMain.exe", dry_run)
        ok &= stop_pids(pids_by_names(["QQ.exe"]), "QQ.exe", dry_run)
        ok &= wait_ports_free([PORT_BRIDGE, PORT_NAPCAT], dry_run=dry_run)
    return bool(ok)


def main() -> int:
    ap = argparse.ArgumentParser(description="QQ 链路统一停（按 .qq_lane_state.json）")
    ap.add_argument("--lane", choices=LANES, default=None,
                    help="只停指定那条，不改 state（供 start_*_chain 调用）")
    ap.add_argument("--dry-run", action="store_true", help="只打印将要做什么，不真执行")
    args = ap.parse_args()

    snap = snapshot()
    print("[现状] state=%s" % json.dumps(snap["state"], ensure_ascii=False))
    print("[现状] 小号桥=%s 大号桥=%s NapCat客户端=%s watchdog=%s 端口=%s"
          % (snap["bot_bridge"], snap["napcat_bridge"], snap["napcat_client"],
             snap["watchdog"], snap["ports"]))

    # ── 只停指定那条（启停器内部调用）：不动 state ──
    if args.lane:
        return 0 if stop_lane(args.lane, args.dry_run) else 1

    # ── 按 state 停当前那条 ──
    active = snap["state"].get("active")
    todo = []
    if active in LANES:
        todo.append(active)
    else:
        print("[state] active 为空/未知（%r）⇒ 不猜，改为「谁在跑就停谁」" % active)
    for lane in LANES:                       # 防御：state 与实际不一致时一并停
        if lane not in todo and (lane_alive(lane) or (lane == "napcat" and napcat_client_pids())):
            print("[state] 与实际不一致：%s 仍有进程在跑，一并停" % lane)
            todo.append(lane)

    if not todo and not watchdog_pids():
        print("[停] 两条线都没在跑，无需停止。")
        if not args.dry_run and active is not None:
            write_state(None, "stop_lane.py")
        return 0

    if not todo:                              # 只有 watchdog 在跑
        ok = stop_pids(watchdog_pids(), "watchdog", args.dry_run)
    else:
        ok = True
        for lane in todo:
            ok &= stop_lane(lane, args.dry_run)

    if ok:
        write_state(None, "stop_lane.py", dry_run=args.dry_run)
        print("[完成] 链路已停，state=null")
        return 0
    print("[失败] 有进程/端口没停下来 ⇒ 保留 state 原值（active=%s），请人工检查" % active)
    return 1


if __name__ == "__main__":
    sys.exit(main())
