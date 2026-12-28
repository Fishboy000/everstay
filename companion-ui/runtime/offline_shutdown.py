# -*- coding: utf-8 -*-
"""关窗秒关 · 后台收尾进程（2026-10-13 工程文档\\关窗秒关-20261013）。

用途：由 sim 窗口在关窗瞬间以 DETACHED_PROCESS 派发，脱离父进程继续把
      「关窗 = 全下线」的剩余三步做完 —— 停手机端 / 停 QQ 链 / 停 TTS。
      这样前台只写停止标记就销毁窗口（目标 <0.200 s，无卡顿、无白窗）。

命令行：
    pythonw offline_shutdown.py <发起它的 sim PID> [--dry]

硬约束（施工步骤 §3 待办 2）：
  · 纯标准库，⛔ 不 import 项目任何模块（sim 可能已退出、sys.path 不可信）
  · 全程静默：⛔ 不弹窗、⛔ 不黑窗（一律 CREATE_NO_WINDOW）
  · 每个外部命令独立 try + 独立 timeout
  · --dry：所有「真停」动作换成只写 would-stop 日志，不产生任何副作用
  · 停 TTS 前必须先做 Windows 侧端口预判；不在听就绝不启动 wsl.exe（省 3~6 s 冷启）
  · PEND_FILE 必须写在 try/finally 里删干净 —— 残留会让以后每次开窗都进 20 s 刹车
"""
import ctypes
import json
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
UI_DIR = HERE.parent
WSL_EXE = r"C:\Windows\System32\wsl.exe"
TTS_PORT = 28123

# 0x00000008 DETACHED_PROCESS：父进程退出后仍存活
# 0x08000000 CREATE_NO_WINDOW：不弹黑窗（§0-1）
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)


def _find_root():
    """向上找项目根：以 api_brain/brain.py 为标记。⛔ 不许写 parents[N]（目录深度会变）。"""
    for p in [HERE, *HERE.parents]:
        if (p / "api_brain" / "brain.py").exists():
            return p
    return UI_DIR


ROOT = _find_root()
# 2026-12-28 修：路径全部相对本文件所在副本（开源版 companion-ui / 稳定版 midsummer-cicada 通用）。
SESS_FILE = UI_DIR / ".sim_session.json"
PEND_FILE = UI_DIR / ".offline_pending.json"
LOG_FILE = UI_DIR / "tools" / "runtime" / "offline_shutdown.log"


def _pick_pythonw():
    """优先用本副本的 venv pythonw；稳定版旧布局仍是 python311/pythonw.exe。
    2026-12-28 修：开源版没有 python311/，之前硬编码会让后台收尾派不起来。"""
    for p in (ROOT / ".venv" / "Scripts" / "pythonw.exe",
              ROOT / "python311" / "pythonw.exe"):
        if p.exists():
            return p
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe":
        return exe
    alt = exe.with_name("pythonw.exe")
    return alt if alt.exists() else exe


PYTHONW = _pick_pythonw()
# 2026-12-28 修：stop_qq_chain.py 实际与 offline_shutdown.py 同在 runtime/；
# 旧代码误写到 tools/runtime，导致每次关窗都 skipped(no script)，QQ 桥一直残留。
STOP_CHAIN = HERE / "stop_qq_chain.py"


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _log(line):
    """追加一行（UTF-8），⛔ 绝不抛（日志是唯一证据，但不能因为它自己崩掉收尾）。"""
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write("%s | %s\n" % (_now(), line))
    except Exception:
        pass


def _same_generation(pid):
    """会话代际号核验：SESS_FILE 里的 pid == 传入 pid ⇒ True（还是同一代会话，继续收尾）。
    读不到 / 解析失败 ⇒ True（fail-open：宁可按原样收尾，也不要因为文件被删而漏停服务）；
    读到了但不相等 ⇒ False（用户已重开新窗口，这轮收尾必须让位，别把新服务停掉）。
    """
    try:
        rec = json.loads(SESS_FILE.read_text(encoding="utf-8"))
        got = int(rec.get("pid"))
        return got == int(pid)
    except Exception:
        return True


def _port_listening(port):
    """端口是否处于 LISTEN（IPv4）：直接读内核 TCP 表，不建连、无子进程开销。

    语义抄 sim_chat_web.pyw 的 _port_listening@1285（三态）：
      True  在听 / False 不在听 / None iphlpapi 不可用（调用方须按 False 保守处理，
      即「不在听」⇒ 跳过 wsl.exe，避免因探测失败白等 3~6 s）。
    """
    try:
        from ctypes import wintypes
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


def _kill_mobile(dry):
    """① 停手机端：枚举 CommandLine 含 web_chat_server.py 的进程再 Stop-Process。
    命令照抄 sim 的 _stop_mobile()@392~396（含 CREATE_NO_WINDOW），timeout=10。"""
    if dry:
        _log("step=mobile would-stop (dry)")
        return 0
    ps = ("Get-CimInstance Win32_Process | Where-Object { "
          "$_.CommandLine -like '*web_chat_server.py*' -and $_.ProcessId -ne $PID "
          "} | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }")
    try:
        subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                       capture_output=True, timeout=10,
                       creationflags=CREATE_NO_WINDOW)
        return 0
    except Exception:
        return 1


def _stop_chain(dry):
    """② 停 QQ 链：⛔ 不等待 —— stop_qq_chain.py 内部有 2×time.sleep(2) + 两次 PowerShell
    （实测 4~6 s），它自己有顺序保证；等它只会拉长「用户手快重开」的竞态窗口。
    ⛔ 不许把它的逻辑复制进来（一处逻辑原则）。"""
    if dry:
        _log("step=qq_chain would-stop (dry)")
        return
    try:
        if not STOP_CHAIN.exists():
            _log("step=qq_chain skipped(no script)")
            return
        subprocess.Popen([str(PYTHONW), str(STOP_CHAIN)], cwd=str(STOP_CHAIN.parent),
                         creationflags=CREATE_NO_WINDOW,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, close_fds=True)
        _log("step=qq_chain dispatched")
    except Exception as e:
        _log("step=qq_chain error=%r" % (e,))


def _stop_tts(dry):
    """③ 停 TTS：先做 Windows 侧端口预判；28123 不在听就绝不启动 wsl.exe。
    _port_listening 是三态 ⇒ 判据写 is True（None 当「不在听」保守处理）。"""
    try:
        listening = _port_listening(TTS_PORT)
    except Exception:
        listening = None
    if listening is not True:
        _log("step=tts skipped(not_listening)")
        return
    if dry:
        _log("step=tts would-stop (dry)")
        return
    try:
        p = subprocess.run([WSL_EXE, "bash", "-lc", "pkill -f tts_server.py"],
                           creationflags=CREATE_NO_WINDOW, timeout=15)
        _log("step=tts rc=%s" % p.returncode)
    except Exception as e:
        _log("step=tts error=%r" % (e,))


def main(argv=None):
    argv = list(argv if argv is not None else sys.argv[1:])
    dry = "--dry" in argv
    pid = 0
    for a in argv:
        if not a.startswith("--"):
            try:
                pid = int(a)
            except Exception:
                pass
            break

    t0 = time.perf_counter()
    try:
        try:
            PEND_FILE.write_text(
                json.dumps({"pid": __import__("os").getpid(), "started_at": _now()},
                           ensure_ascii=False),
                encoding="utf-8")
        except Exception:
            _log("warn: PEND_FILE write failed")

        _log("start gen=%s dry=%s" % (pid, dry))

        if not _same_generation(pid):
            _log("abort: new session")
            return 0

        _t = time.perf_counter()
        rc = _kill_mobile(dry)
        _log("step=mobile rc=%s cost=%.2fs" % (rc, time.perf_counter() - _t))

        if not _same_generation(pid):
            _log("abort: new session")
            return 0

        _stop_chain(dry)

        if not _same_generation(pid):
            _log("abort: new session")
            return 0

        _stop_tts(dry)

        _log("total=%.2fs ok=True" % (time.perf_counter() - t0))
        return 0
    finally:
        try:
            PEND_FILE.unlink()
        except Exception:
            pass


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception:
        _log("fatal=%r" % (sys.exc_info()[1],))
        sys.exit(1)
