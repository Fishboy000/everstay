# -*- coding: utf-8 -*-
"""开机自启隐藏启动器（由注册表 HKCU\\...\\Run 以 pythonw 调起，无控制台窗口）。

行为与 start_sim.bat 一致：
  1) brain.py 未运行则用 pythonw 后台拉起，轮询它的锁端口直到 LISTEN（就绪即放行，不再固定等 4 秒）；
  2) 拉起同目录 sim_chat_web.pyw（pywebview 最小形态窗口）。
路径含中文，本文件以 UTF-8 保存，python 3.11 直接解析无虞。

在线判据（2026-09-22 修，对齐 sim_chat_web.pyw）：只认 38571 锁端口是否在 LISTEN。
旧"brain.pid + 按 PID 查进程"在 PID 被系统复用（如 conhost 占了同一 PID）时会误判
brain 已在跑、开机不拉起；端口判据不吃 PID 复用。iphlpapi 极罕见不可用才降级到
命令行枚举（命令行匹配同样不吃 PID 复用）。
"""
import ctypes
import os
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path
import logging
log = logging.getLogger("autostart")
if not log.handlers:
    # pythonw 下 stderr 直接丢弃：不挂 handler，本文件所有 log.warning 都是哑的（2026-11-10 发现）
    _h = logging.FileHandler(Path(__file__).resolve().parent / "autostart.log", encoding="utf-8")
    _h.setFormatter(logging.Formatter("[%(asctime)s] %(levelname)s %(message)s"))
    log.addHandler(_h)
    log.setLevel(logging.INFO)

ROOT = Path(__file__).resolve().parent.parent
PYW = Path(os.environ.get("AC_PYTHONW") or (ROOT / "python311" / "pythonw.exe"))
if not PYW.exists():
    PYW = Path(sys.executable)
BRAIN = ROOT / "api_brain" / "brain.py"
SIM = Path(__file__).resolve().parent / "sim_chat_web.pyw"
NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW，pythonw 下双保险


BRAIN_PID = BRAIN.parent / "brain.pid"
BRAIN_LOCK_PORT = int(os.environ.get("AC_BRAIN_LOCK_PORT") or 38571)   # = brain.py INSTANCE_LOCK_PORT


def _port_listening(port):
    """端口是否处于 LISTEN（IPv4）：读内核 TCP 表，不建连、不占对端 backlog。
    brain 的 38571 只 bind/listen(1)、从不 accept，绝不能用 connect 探（会占满 backlog）。
    True/False；iphlpapi 不可用时返回 None 交由调用方降级。"""
    try:
        AF_INET = 2
        TCP_TABLE_OWNER_PID_LISTENER = 3
        iphlpapi = ctypes.WinDLL("iphlpapi")
        size = wintypes.DWORD(0)
        iphlpapi.GetExtendedTcpTable(None, ctypes.byref(size), False,
                                     AF_INET, TCP_TABLE_OWNER_PID_LISTENER, 0)
        if size.value < 4:
            return None
        buf = ctypes.create_string_buffer(size.value)
        rc = iphlpapi.GetExtendedTcpTable(buf, ctypes.byref(size), False,
                                          AF_INET, TCP_TABLE_OWNER_PID_LISTENER, 0)
        if rc != 0:
            return None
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
        return None


def _brain_running_by_cmdline():
    """降级（仅 iphlpapi 不可用时）：命令行含 brain.py 的 python 进程。
    命令行匹配不吃 PID 复用的坑。"""
    ps = ("Get-CimInstance Win32_Process | Where-Object { "
          "$_.Name -like 'python*' -and $_.CommandLine -like '*brain.py*' } "
          "| Select-Object -ExpandProperty ProcessId")
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
            capture_output=True, text=True, timeout=12,
            creationflags=NO_WINDOW)
        return bool(out.stdout.split())
    except Exception:
        return False


def brain_running():
    # 主判据：38571 锁端口在 LISTEN 才是真 brain（修 2026-09-22 PID 复用误判）
    listening = _port_listening(BRAIN_LOCK_PORT)
    if listening is True:
        return True
    if listening is False:
        # brain 确定没在服务：清掉崩溃/强杀残留的 brain.pid
        try:
            if BRAIN_PID.exists():
                BRAIN_PID.unlink()
        except Exception:
            log.warning("[brain_running] 静默异常（原 except: pass）", exc_info=True)
        return False
    # iphlpapi 不可用（极少见）才降级到命令行枚举
    return _brain_running_by_cmdline()


def _wait_brain_ready(port=BRAIN_LOCK_PORT, timeout=12.0, step=0.2):
    """等 brain 的锁端口开始 LISTEN —— 代替原来固定的 sleep(4)。
    依据：`_acquire_instance_lock()` 是 brain.py `main()` 的第一行，得等它 2800 行模块级 import
    全跑完才 bind ⇒ LISTEN ≈ 就绪。省掉的是「import 其实只用一两秒、却固定等 4 秒」那截。
    返回实测秒数；超时返回负数（照样放行拉窗口 —— sim 自己的 _auto_start_brain 线程兜这个场景）。"""
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < timeout:
        listening = _port_listening(port)
        if listening is None:            # 判据本身失效（iphlpapi 不可用）：退回老口径，别越改越险
            log.warning("[_wait_brain_ready] iphlpapi 不可用，退回固定 4s")
            time.sleep(4.0)
            return 4.0
        if listening:
            return time.perf_counter() - t0
        time.sleep(step)
    return -(time.perf_counter() - t0)


def spawn(script, cwd):
    """pythonw 无窗口拉起一个脚本（父进程退出后子进程继续）。"""
    subprocess.Popen([str(PYW), str(script)], cwd=str(cwd),
                     creationflags=NO_WINDOW, close_fds=True)


def main():
    if not brain_running():
        try:
            spawn(BRAIN, BRAIN.parent)
            waited = _wait_brain_ready()
            if waited < 0:
                log.warning("[main] 等 brain 就绪超时 %.1fs，仍先拉窗口（sim 侧 _auto_start_brain 兜底）", -waited)
            else:
                log.info("[main] brain 冷启→锁端口 LISTEN 实测 %.2fs（原来是固定 sleep 4）", waited)
        except Exception:
            log.warning("[main] 静默异常（原 except: pass）", exc_info=True)
    spawn(SIM, SIM.parent)


if __name__ == "__main__":
    main()
    sys.exit(0)
