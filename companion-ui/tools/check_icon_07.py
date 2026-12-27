# -*- coding: utf-8 -*-
"""07「断点」图标替换自检（只读，不改任何运行态）。

四步：① 重生成 app.ico  ② 数 ico 档位  ③ 托盘按 SM_CXSMICON 取档能否拿到句柄
     ④ 窗口图标路径 + 任务栏 AUMID 调用是否成立

跑法：双击 tools\scripts\check_icon_07.bat（或 python311\python.exe companion-ui\tools\check_icon_07.py）
判读：四步全 OK 只代表**机制通了**；任务栏/托盘/标题栏三处观感要重启窗口后肉眼定。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import struct
import subprocess
import sys

MID = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))     # companion-ui
ROOT = os.path.dirname(MID)                                           # 仓库根
ICO = os.path.join(MID, "assets", "app.ico")

fails = []


def step(name, ok, detail=""):
    print("[%s] %s%s" % ("OK  " if ok else "FAIL", name, ("  -> " + detail) if detail else ""))
    if not ok:
        fails.append(name)


def main() -> int:
    print("== 07 断点图标自检 ==  ROOT=%s" % ROOT)

    # ① 重生成
    gen = os.path.join(MID, "tools", "make_icon_07.py")
    r = subprocess.run([sys.executable, gen], capture_output=True, text=True, errors="replace")
    step("重生成 app.ico", r.returncode == 0, (r.stdout or r.stderr).strip().splitlines()[-1] if r.stdout or r.stderr else "")

    # ② 档位
    with open(ICO, "rb") as f:
        d = f.read()
    n = struct.unpack("<H", d[4:6])[0]
    sizes = [(struct.unpack("<BB", d[6 + 16 * i:8 + 16 * i])[0] or 256) for i in range(n)]
    step("ico 档位", 16 in sizes and 256 in sizes, "%d 帧 %s" % (n, sizes))

    # ③ 托盘取档（导入真源，别抄逻辑）
    sys.path.insert(0, MID)
    try:
        import _tray_notify as t
        cx = t.user32.GetSystemMetrics(t.SM_CXSMICON)
        n_ = t.TrayNotifier.__new__(t.TrayNotifier)
        own, h = n_._load_app_icon()
        step("托盘按小图标尺寸取档", bool(h), "SM_CXSMICON=%d  HICON=%s" % (cx, h))
        if h:
            t.user32.DestroyIcon(wt.HANDLE(own))
        step("托盘图标走的是自有句柄（非系统通用）", own != 0 and bool(h), "")
    except Exception as e:
        step("托盘取档", False, repr(e))

    # ④ 窗口 + 任务栏
    step("窗口图标文件在位", os.path.isfile(ICO), ICO)
    _aumid = os.environ.get("AC_APP_USER_MODEL_ID") or "AICompanion.SimChat"
    rc = ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(_aumid)
    step("任务栏 AUMID 可设（%s）" % _aumid, rc == 0, "rc=%d" % rc)
    try:
        import webview
        import inspect
        has_icon = "icon" in inspect.signature(webview.start).parameters
        step("pywebview.start 认 icon 参数", has_icon,
             "pywebview %s" % __import__("importlib.metadata", fromlist=["version"]).version("pywebview"))
    except Exception as e:
        step("pywebview.start 认 icon 参数", False, repr(e))

    print("\n结论：%s" % ("机制全通 —— 重启窗口后肉眼看三处：任务栏按钮 / 托盘位 / 标题栏小图标"
                          if not fails else "未通过 %d 项：%s" % (len(fails), "、".join(fails))))
    return 0 if not fails else 1


if __name__ == "__main__":
    raise SystemExit(main())
