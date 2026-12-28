# -*- coding: utf-8 -*-
"""Everstay 统一启动器（全程无 cmd / 控制台窗口）。

桌面快捷方式指向：.venv\\Scripts\\pythonw.exe  +  <项目根>\\Everstay.pyw

行为：
  - 首次运行（api_brain\\brain_config.json 不存在）：先打开图形化初始化向导 setup_gui.pyw；
    向导完成并写入 brain_config.json 后自动继续启动 brain + 聊天窗口；用户取消则安静退出。
  - 已初始化：直接后台拉起 brain + 聊天窗口。
  - 聊天窗口已在运行时：只再次唤起 sim_chat_web（它会把已有窗口激活到前台），不重复拉 brain。
  - 全程 pythonw，无 cmd 窗口；缺环境/依赖或异常时用原生 MessageBox 提示并写 companion-ui\\launcher.log。
  - 环境变量与「启动.bat」的 oss 实例保持一致；已存在的同名环境变量优先（便于测试/多实例隔离）。
"""
from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
API_DIR = ROOT / "api_brain"
UI_DIR = ROOT / "companion-ui"
SETUP_GUI = ROOT / "setup_gui.pyw"
BRAIN = API_DIR / "brain.py"
SIM = UI_DIR / "sim_chat_web.pyw"
CONFIG = API_DIR / "brain_config.json"
PY = ROOT / ".venv" / "Scripts" / "python.exe"
PYW = ROOT / ".venv" / "Scripts" / "pythonw.exe"
LOG_FILE = UI_DIR / "launcher.log"

CREATE_NO_WINDOW = 0x08000000
DETACHED_PROCESS = 0x00000008

DEFAULT_ENV = {
    "AC_INSTANCE": "oss",
    "AC_BRAIN_LOCK_PORT": "48581",
    "AC_MOBILE_PORT": "29088",
    "AC_UI_MUTEX": r"Local\AICompanion_SimChat_SingleInstance_oss",
    "AC_HIST_MUTEX": r"Local\AICompanion_HistLock_oss",
    "AC_TTS_PORT": "38133",
    "AC_TTS_AUTOSTART": "0",
    "AC_APP_USER_MODEL_ID": "AICompanion.SimChat",
}


def _log(msg):
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write("[%s] %s\n" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


def _msgbox(text, title="Everstay", flags=0x10):
    """pythonw 无控制台：用 Win32 原生弹窗提示错误（flags: 0x10 错误 / 0x40 信息）。"""
    try:
        if sys.platform == "win32":
            ctypes.windll.user32.MessageBoxW(0, str(text), str(title), flags)
    except Exception:
        pass


def _apply_env():
    for k, v in DEFAULT_ENV.items():
        os.environ.setdefault(k, v)
    return os.environ


def _deps_ok():
    if not PY.exists() or not PYW.exists():
        _log("缺少 .venv\\Scripts\\pythonw.exe 或 python.exe")
        _msgbox(
            "未找到虚拟环境 .venv。\n\n"
            "请在项目根目录执行：\n"
            "python -m venv .venv\n"
            ".venv\\Scripts\\python.exe -m pip install -r requirements.txt",
            "Everstay · 缺少运行环境")
        return False
    try:
        r = subprocess.run(
            [str(PY), "-c", "import webview, cnlunar, PIL"],
            cwd=str(ROOT), env=os.environ.copy(),
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW, timeout=30)
    except Exception as e:
        _log("依赖预检异常: %r" % (e,))
        r = None
    if r is None or r.returncode != 0:
        _log("核心依赖缺失或 import 失败")
        _msgbox(
            "缺少核心依赖（pywebview / cnlunar / Pillow），或当前虚拟环境不完整。\n\n"
            "请在项目根目录执行：\n"
            ".venv\\Scripts\\python.exe -m pip install -r requirements.txt",
            "Everstay · 缺少依赖")
        return False
    return True


def _ui_running():
    """是否已有聊天窗口在运行（与 sim_chat_web 同一个命名 Mutex 判据）。"""
    if sys.platform != "win32":
        return False
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
        k32.CreateMutexW.restype = ctypes.c_void_p
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        name = os.environ.get("AC_UI_MUTEX") or DEFAULT_ENV["AC_UI_MUTEX"]
        h = k32.CreateMutexW(None, False, name)
        err = ctypes.get_last_error()
        if h:
            k32.CloseHandle(h)
        return err == 183  # ERROR_ALREADY_EXISTS
    except Exception as e:
        _log("_ui_running 异常: %r" % (e,))
        return False


def _run_setup():
    """打开图形化初始化向导并等待它关闭；返回是否已生成 brain_config.json。"""
    if not SETUP_GUI.exists():
        _msgbox("缺少 setup_gui.pyw，无法初始化。", "Everstay · 初始化失败")
        return False
    _log("首次运行：打开图形化初始化向导")
    try:
        r = subprocess.run(
            [str(PYW), str(SETUP_GUI)], cwd=str(ROOT), env=os.environ.copy(),
            creationflags=CREATE_NO_WINDOW)
        _log("初始化向导退出 code=%r" % (r.returncode,))
    except Exception as e:
        _log("初始化向导启动失败: %r" % (e,))
        _msgbox("初始化向导启动失败：\n%s" % e, "Everstay · 初始化失败")
        return False
    if not CONFIG.exists():
        _log("初始化未完成（无 brain_config.json），本次不启动")
        return False
    return True


def _spawn(script, cwd):
    """后台启动一个 pythonw 脚本（不阻塞、不显示控制台），返回子进程 pid。"""
    p = subprocess.Popen(
        [str(PYW), str(script)], cwd=str(cwd), env=os.environ.copy(),
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=DETACHED_PROCESS | CREATE_NO_WINDOW, close_fds=True)
    _log("启动 %s pid=%s" % (script.name, p.pid))
    return p.pid


def main():
    _apply_env()
    _log("---- 启动器开始 ----")
    if not _deps_ok():
        return 1

    if not CONFIG.exists():
        if not _run_setup():
            return 0
        _log("初始化完成，继续启动软件")

    if not BRAIN.exists() or not SIM.exists():
        _msgbox("缺少 brain.py 或 sim_chat_web.pyw，无法启动。", "Everstay · 启动失败")
        return 1

    if _ui_running():
        _log("检测到聊天窗口已在运行：唤起已有窗口")
        _spawn(SIM, UI_DIR)
        return 0

    _spawn(BRAIN, API_DIR)
    time.sleep(1.5)          # 与 启动.bat 的 2s 等价：给 brain 一点启动时间（sim 自身也会自动拉 brain 兜底）
    _spawn(SIM, UI_DIR)
    _log("---- 启动器完成 ----")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main() or 0)
    except Exception:
        _log("未捕获异常:\n" + traceback.format_exc())
        _msgbox("启动失败：\n%s\n\n日志：%s" % (traceback.format_exc().splitlines()[-1], LOG_FILE),
                "Everstay · 启动失败")
        sys.exit(1)