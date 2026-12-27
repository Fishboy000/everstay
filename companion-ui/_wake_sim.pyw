# -*- coding: utf-8 -*-
"""系统 toast 点击唤醒：把已打开的对话窗口唤到前台（协议 companion-wake://wake 触发）。"""
import ctypes
import sys

SW_RESTORE = 9
user32 = ctypes.windll.user32

def _wake_prefix():
    """窗口标题前缀 = 当前角色名（brain_config → personas/<x>.json 的 name）；读不到 → "小满"。（开源解耦 W4）"""
    try:
        import json as _json
        from pathlib import Path as _P
        _root = _P(__file__).resolve().parent.parent
        _cfg = _json.loads((_root / "api_brain" / "brain_config.json").read_text(encoding="utf-8"))
        _pj = _root / "api_brain" / "personas" / ("%s.json" % _cfg.get("persona", "_example"))
        return str(_json.loads(_pj.read_text(encoding="utf-8")).get("name") or "小满")
    except Exception:
        return "小满"

def _find_main_hwnd(prefix=None):
    """枚举顶层可见窗口，标题以 prefix 开头（窗口在未读时标题会变成 <角色名>：xxx（N 条））。"""
    if not prefix:
        prefix = _wake_prefix()
    found = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def cb(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        buf = ctypes.create_unicode_buffer(512)
        user32.GetWindowTextW(hwnd, buf, 512)
        if buf.value.startswith(prefix):
            found.append(hwnd)
        return True
    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return found[0] if found else None

def main():
    hwnd = _find_main_hwnd()
    if not hwnd:
        return 1
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    try:
        # 附加到前台线程，避免 SetForegroundWindow 被拒
        fg = user32.GetForegroundWindow()
        if fg:
            tid = user32.GetWindowThreadProcessId(fg, None)
            me = user32.GetCurrentThreadId()
            user32.AttachThreadInput(me, tid, True)
        user32.ShowWindow(hwnd, 5)
        user32.SetForegroundWindow(hwnd)
        if fg:
            user32.AttachThreadInput(me, tid, False)
    except Exception as _e:
        _log_silent("唤醒窗口: 置前失败", _e)
    return 0

def now_iso():
    """[交办单4 新建] 本地时间 ISO 串 —— 本文件原无时间函数，此处新建等价小函数"""
    from datetime import datetime as _dt
    return _dt.now().isoformat()


from pathlib import Path


# ---------------------------------------------------------------------------
# 通用静默异常落盘（交办单4 · 2026-10-12）：wake_silent.log，超 1MB 轮转
# 本文件原无日志设施；注入的 except 分支统一落此处（排查用）
# ---------------------------------------------------------------------------
SILENT_LOG_FILE = Path(__file__).with_name("wake_silent.log")
SILENT_MAX_BYTES = 1024 * 1024


def _rotate_silent_log():
    """超 1MB 轮转：wake_silent.log → wake_silent.log.1（只留 1 份）"""
    try:
        if (SILENT_LOG_FILE.exists()
                and SILENT_LOG_FILE.stat().st_size > SILENT_MAX_BYTES):
            old = SILENT_LOG_FILE.with_name("wake_silent.log.1")
            if old.exists():
                old.unlink()
            SILENT_LOG_FILE.replace(old)
    except Exception:
        pass


def _log_silent(where, exc=None):
    """[ISO时间] 说明 异常repr —— 静默异常落盘（排查用）"""
    try:
        _rotate_silent_log()
        with open(SILENT_LOG_FILE, "a", encoding="utf-8") as f:
            f.write("[%s] %s %r\n" % (now_iso(), where, exc))
    except Exception:
        pass


if __name__ == "__main__":
    sys.exit(main())
