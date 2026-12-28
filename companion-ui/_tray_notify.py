# -*- coding: utf-8 -*-
"""托盘气泡提醒（Shell_NotifyIcon，零依赖 ctypes）。
不依赖 toast AppId 注册（Win11 26200 的坑已验证：implicit/注册表 AUMID 均静默失效），
改走托盘图标气泡：100% 可弹，点击气泡唤醒主窗口。
"""
import ctypes
import ctypes.wintypes as wt
import os
import threading
import time
import logging
log = logging.getLogger("_tray_notify")

user32 = ctypes.windll.user32
shell32 = ctypes.windll.shell32

WM_USER = 0x0400
WM_DESTROY = 0x0002

NIM_ADD = 0
NIM_MODIFY = 1
NIM_DELETE = 2
NIM_SETVERSION = 4

NIF_MESSAGE = 0x01
NIF_ICON = 0x02
NIF_TIP = 0x04
NIF_INFO = 0x10

NIIF_INFO = 0x01
NIIF_NOSOUND = 0x10

NIN_SELECT = WM_USER + 0
NIN_BALLOONSHOW = WM_USER + 3
NIN_BALLOONHIDE = WM_USER + 4
NIN_BALLOONTIMEOUT = WM_USER + 5
NIN_BALLOONUSERCLICK = WM_USER + 6

NOTIFYICON_VERSION_4 = 4
IDI_APPLICATION = 32512

SW_RESTORE = 9

# 托盘位的小图标尺寸（GetSystemMetrics 索引）：100% DPI=16，125%=20，150%=24
SM_CXSMICON = 49
SM_CYSMICON = 50

IMAGE_ICON = 1
LR_LOADFROMFILE = 0x10

# 07「断点」应用图标（由 tools/make_icon_07.py 生成，多档 16~256）
ICO_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "app.ico")

# LoadImageW 返回 HICON：64 位下必须显式置返回类型，否则被当 c_int 截断成坏句柄
user32.LoadImageW.argtypes = [wt.HINSTANCE, wt.LPCWSTR, wt.UINT,
                              ctypes.c_int, ctypes.c_int, wt.UINT]
user32.LoadImageW.restype = wt.HANDLE
# 64 位下 lparam 是 64 位指针量：不声明 argtypes 会被当 c_int 截断 → 回调里 OverflowError
user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.DefWindowProcW.restype = ctypes.c_ssize_t


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("hWnd", wt.HWND),
        ("uID", wt.UINT),
        ("uFlags", wt.UINT),
        ("uCallbackMessage", wt.UINT),
        ("hIcon", wt.HANDLE),
        ("szTip", ctypes.c_wchar * 128),
        ("dwState", wt.DWORD),
        ("dwStateMask", wt.DWORD),
        ("szInfo", ctypes.c_wchar * 256),
        ("uVersion", wt.UINT),
        ("szInfoTitle", ctypes.c_wchar * 64),
        ("dwInfoFlags", wt.DWORD),
        ("guidItem", ctypes.c_byte * 16),
        ("hBalloonIcon", wt.HANDLE),
    ]


WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)


class WNDCLASSW(ctypes.Structure):
    """⚠️ 2026-09-20 补：标准库 ctypes / ctypes.wintypes 都**没有** WNDCLASSW，
    必须自己定义 —— 否则 ctypes.WNDCLASSW() 直接 AttributeError，
    而它又被 tray_notify() 的 try/except 吞掉 → 气泡永远不弹（静默失效）。
    字段全用基础类型，避免 wt 里各版本不齐（HICON/HBRUSH 等）。"""
    _fields_ = [
        ("style", wt.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wt.HANDLE),
        ("hIcon", wt.HANDLE),
        ("hCursor", wt.HANDLE),
        ("hbrBackground", wt.HANDLE),
        ("lpszMenuName", ctypes.c_wchar_p),
        ("lpszClassName", ctypes.c_wchar_p),
    ]


class TrayNotifier:
    """单例：message-only 窗口 + 线程跑消息循环；notify() 弹气泡；点气泡唤醒主窗。"""

    def __init__(self, tooltip="", on_activate=None):
        self._tid = threading.get_ident()
        self._tooltip = tooltip
        self._on_activate = on_activate
        self._nid = None
        self._last = 0.0
        self._own_icon = 0        # 自有 HICON（LoadImageW 载入的 app.ico），close() 时要 DestroyIcon
        self._hooked = []          # 保留位（历史遗留，现由 _wndproc_ref 持有回调）
        self._create_window()
        self._add_icon()
        self._thread = threading.Thread(target=self._run, daemon=True, name="tray-notify")
        self._thread.start()

    # ---------- 窗口 ----------
    def _wndproc(self, hwnd, msg, wparam, lparam):
        if msg == WM_DESTROY:
            user32.PostQuitMessage(0)
            return 0
        # ⚠️ 2026-09-20：_add_icon 失败时 self._nid 为 None，而窗口过程会收到各种消息
        #   → 原先每次都 AttributeError（刷日志/影响消息循环）。
        if self._nid is not None and msg == self._nid.uCallbackMessage and lparam == NIN_BALLOONUSERCLICK:
            self._activate()
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _create_window(self):
        inst = ctypes.windll.kernel32.GetModuleHandleW(None)
        cls = "AICompanionTrayMsgWnd"
        # ⚠️ 2026-09-20：WNDPROC 回调必须被持有引用，否则注册后被 GC 回收，
        #   留下悬空函数指针 → 点气泡/收消息时进程崩溃。
        self._wndproc_ref = WNDPROC(self._wndproc)
        wc = WNDCLASSW()
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = inst
        wc.lpszClassName = cls
        try:
            user32.RegisterClassW(ctypes.byref(wc))
        except Exception:
            log.warning("[_create_window] 静默异常（原 except: pass）", exc_info=True)
        # message-only 窗口：父窗 HWND_MESSAGE = -3
        self._hwnd = user32.CreateWindowExW(
            0, cls, "companion-tray", 0, 0, 0, 0, 0,
            wt.HWND(-3), None, inst, None)

    def _load_app_icon(self):
        """按托盘小图标实际尺寸取档，让 make_icon_07 为小尺寸手绘的档位真正生效。
        失败必须打日志：退回系统通用图标 = 「换了但看不出没换」的静默失效。"""
        if not os.path.isfile(ICO_PATH):
            log.warning("[_load_app_icon] 找不到 %s，退回系统通用图标", ICO_PATH)
            return 0, user32.LoadIconW(None, IDI_APPLICATION)
        cx = user32.GetSystemMetrics(SM_CXSMICON) or 16
        cy = user32.GetSystemMetrics(SM_CYSMICON) or cx
        h = user32.LoadImageW(None, ICO_PATH, IMAGE_ICON, cx, cy, LR_LOADFROMFILE)
        if not h:
            log.warning("[_load_app_icon] LoadImageW 取 %dx%d 档失败（err=%s），退回系统通用图标",
                        cx, cy, ctypes.GetLastError())
            return 0, user32.LoadIconW(None, IDI_APPLICATION)
        log.info("[_load_app_icon] 托盘图标 = %s @ %dx%d", ICO_PATH, cx, cy)
        return h, h        # 本进程自有句柄（需 DestroyIcon），与 LoadIconW 的共享句柄不同

    def _add_icon(self):
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self._hwnd
        nid.uID = 1
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_USER + 1
        self._own_icon, nid.hIcon = self._load_app_icon()
        nid.szTip = self._tooltip[:127]
        if not shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)):
            log.warning("[_add_icon] Shell_NotifyIcon NIM_ADD 失败（err=%s）", ctypes.GetLastError())
            if self._own_icon:
                user32.DestroyIcon(wt.HANDLE(self._own_icon))
                self._own_icon = 0
            self._hwnd = None
            return
        nid.uVersion = NOTIFYICON_VERSION_4
        shell32.Shell_NotifyIconW(NIM_SETVERSION, ctypes.byref(nid))
        self._nid = nid

    def _run(self):
        msg = wt.MSG()
        while True:
            r = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if r <= 0:
                break
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    # ---------- 对外 ----------
    def notify(self, title, msg, cooldown=8.0):
        """弹气泡（冷却期内合并：只更新内容不重弹，与提示音同语义）。"""
        if self._nid is None:
            return False
        now = time.time()
        if now - self._last < cooldown:
            return False
        self._last = now
        nid = self._nid
        nid.uFlags = NIF_INFO
        nid.szInfoTitle = str(title)[:63]
        nid.szInfo = str(msg)[:255]
        nid.dwInfoFlags = NIIF_INFO | NIIF_NOSOUND   # 声音归提示音管
        return bool(shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid)))

    def _activate(self):
        """点击气泡：唤醒对话主窗口（独立进程跑 _wake_sim.pyw，避免线程/消息循环冲突）。"""
        try:
            import subprocess
            subprocess.Popen(
                [os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "python311", "pythonw.exe"),
                 os.path.join(os.path.dirname(os.path.abspath(__file__)), "_wake_sim.pyw")],
                creationflags=0x08000000)  # CREATE_NO_WINDOW
        except Exception:
            log.warning("[_activate] 静默异常（原 except: pass）", exc_info=True)

    def close(self):
        if self._nid is not None:
            shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid))
            self._nid = None
        if self._own_icon:
            user32.DestroyIcon(wt.HANDLE(self._own_icon))
            self._own_icon = 0


_tray = None
_tray_last_ts = 0.0


def ensure_tray():
    global _tray
    if _tray is None:
        _tray = TrayNotifier()
    return _tray


def tray_notify(title, msg):
    """模块级便捷入口（带 8s 冷却，与 _toast_show 同语义）。"""
    global _tray_last_ts
    try:
        t = ensure_tray()
        if t is None:
            return
        now = time.time()
        if now - _tray_last_ts < 8.0:
            return
        _tray_last_ts = now
        t.notify(title, msg, cooldown=0.0)
    except Exception:
        log.warning("[tray_notify] 静默异常（原 except: pass）", exc_info=True)
