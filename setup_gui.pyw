# -*- coding: utf-8 -*-
"""AI 伴侣开源版 · 初始化引导窗口（pywebview GUI，分板块引导）。

替代 setup.py 的命令行交互，让用户在弹出的软件窗口里按 7 个板块完成初始化：
  ① 模型服务（Provider + API Key）  ② 你的信息  ③ 世界观  ④ 角色设定
  ⑤ 时间线  ⑥ 生活词表  ⑦ 偏好与玩法

落地逻辑复用 setup.py 的 run()/list_providers()，与命令行版保持一致。
③ 世界观 / ④ 角色设定 / ⑥ 生活词表 走「大方向 → 设定预览 → 按意见调整 → 定稿」：
前端通过 draft_persona / draft_world / draft_lexicon 调用所选模型生成草稿，失败时由 setup.py 本地模板兜底。
流程：本窗口关闭后（点「进入聊天」或「×」），由 启动.bat 检测 brain_config.json 决定是否继续拉起 brain + 聊天窗口。
"""
import os
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# pythonw 运行无控制台，sys.stdout/stderr 为 None；setup.py 的 print 会因此抛 AttributeError。
# 这里兜底指向 devnull，让复用代码里的 print 静默丢弃。
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

import setup as setup_mod  # noqa: E402  复用落地逻辑（list_providers / run）

try:
    import webview  # noqa: E402
except Exception:
    webview = None

SETUP_HTML = ROOT / "setup.html"


def _msgbox(text, title="初始化", flags=0x10):
    """pythonw 无控制台，用原生弹窗兜底提示。"""
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, str(text), str(title), flags)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 自绘窗口的拖动 / 缩放（frameless 在 WebView2 下没有系统边框可拖，需自己调 Win32）
# 做法与聊天窗口（sim_chat_web.pyw）一致：逻辑像素入参，内部按 DPI 缩放转物理像素。
# ---------------------------------------------------------------------------
_IS_WIN = sys.platform.startswith("win")


def _scale_for(hwnd):
    if not _IS_WIN:
        return 1.0
    try:
        import ctypes
        d = ctypes.windll.user32.GetDpiForWindow(hwnd)
        return (d / 96.0) if d else 1.0
    except Exception:
        return 1.0


def _rect_logical(hwnd):
    """物理 GetWindowRect → 逻辑 (x, y, w, h)"""
    if not _IS_WIN:
        return None
    import ctypes
    class _R(ctypes.Structure):
        _fields_ = [("l", ctypes.c_long), ("t", ctypes.c_long),
                    ("r", ctypes.c_long), ("b", ctypes.c_long)]
    r = _R()
    ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(r))
    s = _scale_for(hwnd)
    return (int(round(r.l / s)), int(round(r.t / s)),
            int(round((r.r - r.l) / s)), int(round((r.b - r.t) / s)))


def _screen_logical(hwnd):
    if not _IS_WIN:
        return (1920.0, 1080.0)
    import ctypes
    s = _scale_for(hwnd)
    u = ctypes.windll.user32
    return (u.GetSystemMetrics(0) / s, u.GetSystemMetrics(1) / s)


class SetupApi:
    """暴露给前端的桥（window.pywebview.api.*）。"""

    def __init__(self):
        self._window = None

    def list_providers(self):
        """返回可用 provider 清单（排除 _ 开头模板），前端渲染卡片用。"""
        try:
            provs = setup_mod.list_providers()
            return [{"name": n, **(d or {})} for n, d in provs]
        except Exception as e:
            return {"error": "%s: %s" % (type(e).__name__, e)}

    def _draft(self, fn, payload, keys):
        """通用草稿桥：从 payload 里取参数调 setup.draft_*，返回统一结构。"""
        try:
            payload = dict(payload or {})
            kw = {k: payload.get(k) for k in keys}
            res = fn(**kw)
            return res if isinstance(res, dict) else {"ok": True, "draft": {}, "preview": "", "fallback": True, "note": "返回格式异常"}
        except Exception as e:
            return {"ok": False, "note": "%s: %s" % (type(e).__name__, e)}

    def draft_persona(self, payload):
        """引导对话 · 角色设定：大方向/调整意见 + 历史（+ 用户手改的预览）→ 引导助手回复 + 设定草稿。"""
        return self._draft(setup_mod.draft_persona, payload,
                           ("direction", "name", "user_name", "user_pronoun", "world_mode",
                            "user_profile_line", "user_place", "user_background", "user_gender",
                            "world_geo", "world_near", "world_far",
                            "history", "feedback", "previous", "edited_preview",
                            "provider", "api_key"))

    def draft_world(self, payload):
        """引导对话 · 世界观：方向/调整意见 + 历史（+ 手改预览）→ 引导助手回复 + 世界设定草稿。"""
        return self._draft(setup_mod.draft_world, payload,
                           ("direction", "history", "feedback", "previous",
                            "edited_preview", "provider", "api_key", "world_mode", "geo", "user_place"))

    def draft_lexicon(self, payload):
        """引导对话 · 生活锚词：角色设定 + 方向 + 历史（+ 手改预览）→ 引导助手回复 + 锚词草稿。"""
        return self._draft(setup_mod.draft_lexicon, payload,
                           ("direction", "persona", "history", "feedback", "previous",
                            "edited_preview", "provider", "api_key"))

    # ---------- 一问一答式引导（边聊边写）：open 出第一问 / answer 逐轮写预览 ----------
    def guide_persona(self, payload):
        return self._draft(setup_mod.guide_persona, payload,
                           ("mode", "answer", "previous", "edited_preview", "history",
                            "user_name", "user_pronoun", "user_gender", "user_profile_line",
                            "user_place", "user_background", "world_mode", "world_geo",
                            "world_near", "world_far", "finish", "default_pick", "name",
                            "provider", "api_key"))

    def guide_world(self, payload):
        return self._draft(setup_mod.guide_world, payload,
                           ("mode", "answer", "previous", "edited_preview", "history",
                            "world_mode", "geo", "world_geo", "world_near", "world_far",
                            "user_name", "user_pronoun", "user_gender", "user_profile_line",
                            "user_place", "user_background", "finish", "default_pick",
                            "provider", "api_key"))

    def guide_lexicon(self, payload):
        return self._draft(setup_mod.guide_lexicon, payload,
                           ("mode", "answer", "previous", "edited_preview", "history",
                            "persona", "persona_preview", "user_name", "user_pronoun",
                            "user_gender", "user_profile_line", "finish", "default_pick",
                            "provider", "api_key"))

    # ---------- 窗口控制（frameless 自绘标题栏拖动 + 边缘缩放）----------
    MIN_W, MIN_H = 840.0, 620.0

    def _hwnd(self):
        return int(self._window.native.Handle.ToInt64())

    def get_win_rect(self):
        """逻辑像素窗口矩形（物理 GetWindowRect ÷ DPI 缩放），与 JS 的 screenX/CSS 同坐标系。"""
        try:
            if not _IS_WIN:
                wd = self._window
                return {"x": int(wd.x), "y": int(wd.y), "width": int(wd.width), "height": int(wd.height)}
            x, y, ww, hh = _rect_logical(self._hwnd())
            return {"x": x, "y": y, "width": ww, "height": hh}
        except Exception:
            return {"x": 0, "y": 0, "width": 960, "height": 780}

    def move_to(self, x, y):
        """按逻辑坐标移动（拖动标题栏时连续调用）。"""
        try:
            if not _IS_WIN:
                self._window.move(int(round(x)), int(round(y)))
                return True
            import ctypes
            hwnd = self._hwnd()
            s = _scale_for(hwnd)
            SWP_NOSIZE, SWP_NOZORDER, SWP_NOACTIVATE = 0x0001, 0x0004, 0x0010
            ctypes.windll.user32.SetWindowPos(hwnd, 0, int(round(x * s)), int(round(y * s)), 0, 0,
                                              SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE)
        except Exception:
            pass
        return True

    def set_rect(self, x, y, w, h):
        """原子设置位置+尺寸（拖动边缘缩放时调用）；夹住最小尺寸并按屏幕边界收一下，别拖丢。"""
        try:
            if not _IS_WIN:
                self._window.move(int(round(x)), int(round(y)))
                self._window.resize(int(round(max(self.MIN_W, w))), int(round(max(self.MIN_H, h))))
                return True
            import ctypes
            hwnd = self._hwnd()
            s = _scale_for(hwnd)
            sw, sh = _screen_logical(hwnd)
            w = min(max(self.MIN_W, float(w)), sw - 40)
            h = min(max(self.MIN_H, float(h)), sh - 60)
            x = min(max(-w + 80, float(x)), sw - 80)
            y = min(max(0.0, float(y)), sh - 60)
            SWP_NOZORDER, SWP_NOACTIVATE = 0x0004, 0x0010
            ctypes.windll.user32.SetWindowPos(hwnd, 0, int(round(x * s)), int(round(y * s)),
                                              int(round(w * s)), int(round(h * s)),
                                              SWP_NOZORDER | SWP_NOACTIVATE)
        except Exception:
            pass
        return True

    def minimize(self):
        try:
            self._window.minimize()
        except Exception:
            pass
        return True

    def write_board(self, payload):
        """用户在某板块明确点「写入设定」后，只把该板块写进对应文件。"""
        try:
            payload = dict(payload or {})
            board = payload.get("board")
            answers = dict(payload.get("answers") or {})
            res = setup_mod.write_board(board, answers)
            return res if isinstance(res, dict) else {"ok": False, "summary": "返回格式异常"}
        except Exception as e:
            return {"ok": False, "written": [], "summary": "%s: %s" % (type(e).__name__, e)}

    def submit(self, answers):
        """前端收集的答案 → 落地初始化。返回 {ok, message}。"""
        try:
            answers = dict(answers or {})
            persona = setup_mod.run(answers)
            name = persona.get("name") if isinstance(persona, dict) else None
            return {"ok": True, "message": "初始化完成", "persona": name}
        except Exception as e:
            return {"ok": False, "message": "%s: %s" % (type(e).__name__, e)}

    def finish(self):
        """完成：关窗（bat 检测到 brain_config.json 后继续启动）。"""
        self._destroy()
        return True

    def cancel(self):
        """取消/关闭：关窗（bat 检测不到 config 则不启动）。"""
        self._destroy()
        return True

    def _destroy(self):
        """异步销毁窗口：绝不在 js_api 调用线程里直接 destroy。
        之前直接在桥线程里调 window.destroy() 在 WebView2 下会和 JS 调用互相等待导致关不掉；
        现在先立刻返回给前端，再由后台线程延迟一点销毁，超时还活着就强制结束本进程兜底。"""
        if getattr(self, "_closing", False):
            return
        self._closing = True

        def _worker():
            time.sleep(0.12)
            try:
                if self._window is not None:
                    self._window.destroy()
            except Exception:
                pass
            # 给 webview 主循环收尾时间；若窗口仍在（destroy 卡住）→ 结束进程，避免留下关不掉的窗口
            for _ in range(25):
                time.sleep(0.12)
                try:
                    alive = bool(webview is not None and getattr(webview, "windows", None))
                except Exception:
                    alive = False
                if not alive:
                    return
            try:
                os._exit(0)
            except Exception:
                pass

        threading.Thread(target=_worker, name="setup-window-close", daemon=True).start()


def main():
    if webview is None:
        _msgbox("pywebview 未安装，无法打开引导窗口。\n请检查副本内 .venv 是否完整。", "初始化失败")
        sys.exit(1)

    if not SETUP_HTML.exists():
        _msgbox("缺少引导页面 setup.html，无法初始化。", "初始化失败")
        sys.exit(1)

    api = SetupApi()
    try:
        window = webview.create_window(
            "初始化 · AI 伴侣开源版",
            url=SETUP_HTML.as_uri(),
            js_api=api,
            width=960,
            height=780,
            min_size=(840, 620),
            frameless=True,
            resizable=True,
            easy_drag=False,         # 与聊天窗口一致；frameless+easy_drag 在 WebView2 下点击会卡死（hang）
            background_color="#15161a",
        )
    except Exception as e:
        _msgbox("创建引导窗口失败：%s" % e, "初始化失败")
        sys.exit(1)

    api._window = window
    try:
        webview.start(private_mode=True)
    except Exception as e:
        _msgbox("引导窗口启动失败：%s" % e, "初始化失败")


if __name__ == "__main__":
    main()
