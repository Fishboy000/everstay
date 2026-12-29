# -*- coding: utf-8 -*-
"""
sim_chat_web.pyw · 模拟对话窗口（WebView 版 · 阶段 1 骨架）

界面层：pywebview + HTML/CSS/JS（ui/index.html，视觉基准 桌面预览\index.html）。
业务逻辑：从 sim_chat.pyw 原样搬运（聚合节奏/收发轮询/状态检测/历史/窗口状态），
         只把 UI 反馈换成 evaluate_js 推送；sim_chat.pyw 保留作回滚与逻辑参照。

阶段 1 范围：pywebview 窗口 + 头像/气泡/输入框 + 历史加载 + 发/收 + 聚合倒计时
             + 状态条 + 「启动brain」入口 + 关窗持久化（几何/草稿）。
表情面板、多选、搜索、设置、分享 → 阶段 2。
主动消息（brain 主动心跳进窗 + 未读提醒）：已含（原样搬 sim_chat.pyw）。

运行：双击（pythonw）或 ..\python311\python.exe sim_chat_web.pyw
      （必须用这个解释器，pywebview 已装进它）
"""
import base64
import ctypes
import itertools
import json
import os
import queue
import re
import socket
import subprocess
import sys
import threading
import time
try:                          # 跨平台：非 Windows 没有 winsound（ImportError），降级为 None
    import winsound
except ImportError:
    winsound = None
from datetime import datetime, timedelta
from _shared_serialize import (
    NICK_ME, NICK_AI, PANEL_FACES, FACE_NAMES, _WEEKDAYS,
    read_cfg_persona, persona_mem_paths,   # persona.memory_file / impression_file（造示例角色 §2.5）
    persona_gender_code, default_avatar_rel,   # 默认头像按角色性别选女版/男版剪影
    subst_time_placeholders,   # 人物卡副标题里的 {{年龄}}/{{年级}} 等时间线占位符
    tokenize_text, tokens_to_plain,
    sep_label as _sep_label_shared, need_sep as _need_sep_shared,
    serialize_item as _serialize_shared,
    save_data_url_image,
    HistMutex,
)
from pathlib import Path

# ---- 平台探测（单点判断）----
# 所有 Windows 专属调用（ctypes.windll / winsound / winreg / ctypes.WinDLL）统一用它判断：
# 非 Windows 一律走降级分支，sys.platform == "win32" 时原路径逐字不变。
_WIN = (sys.platform == "win32")

try:
    import webview
except Exception:
    webview = None

# ---- 托盘气泡提醒 ----
# 2026-09-20 清理：原 winotify 路线已废弃（Win11 26200 的 toast AppId 注册不可靠 ——
#   implicit AUMID 与注册表 AUMID 均静默失效，实测结论见 _tray_notify.py 头注），
#   改走 Shell_NotifyIcon 托盘气泡，100% 可弹。相关死代码（_WToast/_HAS_TOAST/
#   _TOAST_COOLDOWN/_toast_last_ts/_toast_app_id）已删除；8s 冷却现由 _tray_notify 内部负责。
try:
    import _tray_notify as _tray
except Exception:            # 降级：气泡不可用，但不拖垮窗口启动（其余提醒通道照常）
    _tray = None

def _toast_show(preview, unread):
    """托盘气泡提醒（Shell_NotifyIcon，零依赖可靠）：非前台时弹，8s 冷却合并，
    标题带未读数，点击气泡唤醒窗口。"""
    if _tray is None:
        return
    try:
        title = "%s：%s" % (BASE_TITLE, preview) if unread <= 1 else "%s：%s（%d 条新消息）" % (BASE_TITLE, preview, unread)
        _tray.tray_notify(title, "")
    except Exception:
        _log_write("[_toast_show] 静默异常: %r" % (sys.exc_info()[1],))


# ---------------------------------------------------------------------------
# 常量（身份三项 2026-10-21 改配置驱动：brain_config.json 的 persona / user 段。
#        USER_ID / BASE_TITLE 的赋值是**默认值**，读配置成功后会被覆盖）
# ---------------------------------------------------------------------------
USER_ID = 10000              # 大号（默认值；brain_config.json → user.qq_id）
BASE_TITLE = "小满"               # 窗口标题（默认值；brain_config.json → persona → personas/<x>.json → name）
_HIST_DIR = Path(__file__).resolve().parent.parent / "companion-ui" / "聊天记录"


def _resolve_identity():
    """配置 → (user_id:int, title:str)。读失败/字段非法 → (10000, "小满")，绝不抛。"""
    try:
        _cfg, _persona_doc = read_cfg_persona()
        _user = _cfg.get("user") if isinstance(_cfg.get("user"), dict) else {}
        _uid = int(_user.get("qq_id") or 10000)
        _title = str(_persona_doc.get("name") or "").strip() or "小满"
        return _uid, _title
    except Exception:
        return 10000, "小满"


USER_ID, BASE_TITLE = _resolve_identity()

def _ava_rel_path():
    """ui/avatar/<角色名>_avatar.png 存在则返回相对路径；
    否则按角色性别给默认头像（女版/男版剪影），再否则空串（前端用自带兜底）。（开源解耦 W4）"""
    try:
        _av = Path(__file__).resolve().parent / "ui" / "avatar"
        _p = _av / ("%s_avatar.png" % BASE_TITLE)
        if _p.exists():
            return "avatar/%s_avatar.png" % BASE_TITLE
        _cfg, _persona_doc = read_cfg_persona()
        return default_avatar_rel(persona_gender_code(_persona_doc), _av)
    except Exception:
        return ""

def _profile_line():
    """人物卡副标题：取角色自己的 identity_line（去掉开头「你是<角色名>，」）；空 → 空串。
    {{年龄}}/{{年级}}/{{在一起}} 等时间线占位符按 time_anchors.json 当轮值替换后再显示。"""
    try:
        _cfg, _persona_doc = read_cfg_persona()
        s = str(_persona_doc.get("identity_line") or "").strip()
        nm = str(_persona_doc.get("name") or "").strip()
        if nm:
            for pre in (f"你是{nm}，", f"你是{nm},", f"你是{nm}"):
                if s.startswith(pre):
                    s = s[len(pre):].strip()
                    break
        return subst_time_placeholders(s)
    except Exception:
        return ""
HISTORY_FILE = _HIST_DIR / f"{USER_ID}.jsonl"
SIM_HISTORY_FILE = _HIST_DIR / f"{USER_ID}_sim.jsonl"  # 模拟线（穿越）独立档案
MEDIA_DIR = _HIST_DIR / "媒体"   # 2026-12-26 看图：入站照片原图（与 QQ 共用，brain 30 天清理）
WIN_STATE_FILE = Path(__file__).resolve().parent / ".sim_window.json"  # 窗口状态（几何/字号/草稿，结构别改）
NAP_CAT_DIR = Path(__file__).resolve().parent.parent / "NapCat"
# 2026-12-04：信箱目录必须在模块加载时就存在。窗口写 .reply_request.json 用的是
# atomic_write_text（不建父目录），目录缺失 ⇒ 第一次发声就抛 FileNotFoundError，
# 表现为「点发送没反应」。新环境（影子目录）首次起来就踩这个。
NAP_CAT_DIR.mkdir(parents=True, exist_ok=True)
BRIDGE_LOCK_FILE = NAP_CAT_DIR / ".bridge.lock"            # bridge 启动时写入自己的 PID（判活在用，别删）
LANE_STATE_FILE = NAP_CAT_DIR / ".qq_lane_state.json"      # 双入口互斥状态（QQ链路双入口 S4，2026-10-17）
REQUEST_FILE = NAP_CAT_DIR / ".reply_request.json"
RESPONSE_FILE = NAP_CAT_DIR / ".reply_response.json"
PENDING_FILE = NAP_CAT_DIR / ".pending.json"
SEND_REQUEST_FILE = NAP_CAT_DIR / ".send_request.json"     # brain 主动消息出口
SEND_CLAIM_FILE = NAP_CAT_DIR / ".send_request.sim.json"   # sim 抢占后的私有副本
PRESENCE_FILE = NAP_CAT_DIR / ".sim_presence.json"         # 在场心跳（brain 主动消息前置闸门）
PRO_CHECK_MS = 3000               # 主动消息检查周期（bridge 未挂时消费）
PRO_STALE_MIN = 20                # 主动/续话投递时效（分钟）：生成后超过这么久还没投出去就丢弃（2026-09-29）
BRAIN_SCRIPT = Path(__file__).resolve().parent.parent / "api_brain" / "brain.py"
# v2 影子实例：允许启动器用 AC_PYTHONW 指到 v1 自带的 3.11 解释器；
# 没配就沿用相对 python311，再退到当前解释器，避免“v2 没有 python311”直接拉不起 brain。
PYTHONW = Path(os.environ.get("AC_PYTHONW") or (Path(__file__).resolve().parent.parent / "python311" / "pythonw.exe"))
PYTHON = Path(os.environ.get("AC_PYTHON") or (Path(__file__).resolve().parent.parent / "python311" / "python.exe"))
if not PYTHONW.exists():
    PYTHONW = Path(sys.executable)
if not PYTHON.exists():
    PYTHON = Path(sys.executable)
UI_INDEX = Path(__file__).resolve().parent / "ui" / "index.html"

HISTORY_TAIL_LINES = 80           # 启动时加载 jsonl 尾部行数
SOUNDS_DIR = Path(__file__).resolve().parent / "assets" / "sounds"   # 提示音库（候选音效入库处）
DEFAULT_SOUND = "三音轻敲"          # 默认选中音效（可改）
SOUND_MIN_GAP = 8.0               # 提示音合并窗口：8s 内连续来的多条只响一次（试听 force 除外）
_last_sound_ts = [0.0]

POLL_INTERVAL = 0.8               # 回复轮询间隔（秒）
STATUS_INTERVAL = 3.0             # brain/bridge 状态检查间隔（秒）
SEND_TIMEOUT = 90                 # 等待回复超时（秒）
AGG_MS = 15000                    # 默认聚合等待(ms)：设置面板可调 5/10/15/20/30 秒；0 = 不限时（手动 Ctrl+Enter 发送）
AGG_TICK = 500                    # 聚合倒计时 UI 刷新间隔(ms)
TIME_SEP_MINUTES = 5               # 默认：超过该间隔插入时间分隔条（分钟），设置项 5/10/20/0(关闭)
# ---- 最近使用表情（优化清单第3项）：独立文件，不塞进 .sim_window.json ----
RECENT_FACES_FILE = Path(__file__).resolve().parent / "ui_recent_faces.json"
MAX_RECENT_FACES = 16


def load_recent_faces():
    """读最近表情列表；文件缺失/损坏/非法 id → 返回 []，绝不报错。"""
    try:
        if RECENT_FACES_FILE.exists():
            data = json.loads(RECENT_FACES_FILE.read_text(encoding="utf-8-sig"))
            if isinstance(data, list):
                out = []
                for x in data:
                    s = str(x)
                    if s in FACE_NAMES and s not in out:
                        out.append(s)
                return out[:MAX_RECENT_FACES]
    except Exception:
        _log_write("[load_recent_faces] 静默异常: %r" % (sys.exc_info()[1],))
    return []


def save_recent_faces(ids):
    """规范化（去重保序/合法过滤/上限16）后原子落盘。"""
    out = []
    for x in ids:
        s = str(x)
        if s in FACE_NAMES and s not in out:
            out.append(s)
        if len(out) >= MAX_RECENT_FACES:
            break
    try:
        atomic_write_text(RECENT_FACES_FILE,
                          json.dumps(out, ensure_ascii=False))
    except Exception:
        _log_write("[save_recent_faces] 静默异常: %r" % (sys.exc_info()[1],))
    return out


# ---- 快捷键（优化清单第4项）：与设置一起存 .sim_window.json 的 hotkeys 键 ----
DEFAULT_HOTKEYS = {
    "ctrl_enter":    {"key": "Enter", "ctrl": True,  "shift": False, "alt": False},
    "toggle_theme":  {"key": "T",     "ctrl": True,  "shift": True,  "alt": False},
    "open_settings": {"key": ",",     "ctrl": True,  "shift": False, "alt": False},
    "toggle_hero":   {"key": "Tab",   "ctrl": False, "shift": False, "alt": False},
}


def _load_hotkeys():
    """读快捷键配置；缺失/损坏字段回退默认。"""
    cur = load_win_state().get("hotkeys")
    out = {}
    for name, d in DEFAULT_HOTKEYS.items():
        v = cur.get(name) if isinstance(cur, dict) else None
        if (isinstance(v, dict) and isinstance(v.get("key"), str)
                and v.get("key")):
            out[name] = {"key": v["key"], "ctrl": bool(v.get("ctrl")),
                         "shift": bool(v.get("shift")), "alt": bool(v.get("alt"))}
        else:
            out[name] = dict(d)
    return out


def _save_hotkeys(hk):
    cur = load_win_state()
    cur["hotkeys"] = hk
    save_win_state(cur)


def _validate_hotkey_combo(name, combo):
    """结构校验：name 合法、combo 有合法 key（拒绝空键）。冲突由 JS 侧实时检测。"""
    if name not in DEFAULT_HOTKEYS:
        return "未知快捷键项"
    if not isinstance(combo, dict) or not isinstance(combo.get("key"), str):
        return "无效键组合"
    key = str(combo.get("key") or "").strip()
    if not key:
        return "无效键"
    return None


def now_iso():
    return datetime.now().isoformat()


_seq_lock = threading.Lock()
_last_seq_ms = 0

# ---- 穿越分档（2026-09-19）：模拟线对话独立档案，online/sim 各读各的 ----
# 2026-12-27 世界形态：两界=三态（online/sim_face/sim_phone，默认 online）；
#   一界=两态（sim_face/sim_phone，默认 sim_phone，没有线上线）。统一由 _world_policy() 读 world.json。
_WORLD_JSON = Path(__file__).resolve().parent.parent / "api_brain" / "world.json"

def _world_policy():
    """读 api_brain/world.json → (mode, allowed_modes, default_mode)。异常回落两界默认。"""
    try:
        raw = json.loads(_WORLD_JSON.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and str(raw.get("mode") or "").strip().lower() in ("one", "same", "single"):
            return "one", ("sim_face", "sim_phone"), "sim_phone"
    except Exception:
        pass
    return "two", ("online", "sim_face", "sim_phone"), "online"

_cur_mode = _world_policy()[2]
_world_of_seq = {}   # seq(str) → 发出时所在世界（回复落盘按它分流，防中途切世界）

def _set_mode_global(mode):
    """同步模块级当前世界（set_ui_mode/启动时调用），档案读写按它分流（非法/不允许 → 该形态默认态）"""
    global _cur_mode
    _wmode, _allowed, _dflt = _world_policy()
    m = str(mode)
    _cur_mode = m if m in _allowed else _dflt

def _title_base():
    """当前世界该显示的基础标题（两界穿越线加后缀" · 在那边"；一界面对面加" · 见面"，手机联系不加）。"""
    _wmode, _allowed, _dflt = _world_policy()
    if _wmode == "one":
        return BASE_TITLE + (" · 见面" if _cur_mode == "sim_face" else "")
    return BASE_TITLE + (" · 在那边" if _cur_mode in ("sim_face", "sim_phone") else "")


def _mode_media_ok(mode=None):
    """当前载体能不能发/看图片：两界=仅 online；一界=sim_phone（手机联系）。"""
    m = str(mode or _cur_mode)
    _wmode = _world_policy()[0]
    if _wmode == "one":
        return m == "sim_phone"
    return m == "online"


def _hist_file():
    """当前世界对应的历史档案：sim → _sim.jsonl；online → 真实 jsonl"""
    return SIM_HISTORY_FILE if _cur_mode in ("sim_face", "sim_phone") else HISTORY_FILE

def _world_file(world):
    """按指定世界取档案（回复落盘用，防中途切世界写错档）"""
    return SIM_HISTORY_FILE if str(world or _cur_mode) in ("sim_face", "sim_phone") else HISTORY_FILE


# ---- 看图（2026-12-26 桌面端发图）：媒体路径 → 前端可用的相对 URL（index.html 在 companion-ui/ui/）----
def _img_display_url(rel):
    """记录里的 images[].path（ROOT 相对 posix）→ 相对 index.html 的 URL（同 ../assets/faces 写法）。"""
    s = str(rel or "").replace("\\", "/").strip()
    if not s:
        return ""
    try:
        base = Path(__file__).resolve().parent          # companion-ui
        root = base.parent
        p = Path(s)
        ap = (p if p.is_absolute() else (root / s)).resolve()
        return "../" + ap.relative_to(base.resolve()).as_posix()
    except Exception:
        return ""


def _img_items(images):
    """历史记录里的 images（[{path,hash,w,h,sticker}]）→ 前端渲染项 [{url,w,h,sticker}]（缺文件跳过）。"""
    out = []
    for im in (images or []):
        if not isinstance(im, dict) or im.get("error"):
            continue
        u = _img_display_url(im.get("path"))
        if not u:
            continue
        try:
            w = int(im.get("w") or 0)
            h = int(im.get("h") or 0)
        except Exception:
            w = h = 0
        out.append({"url": u, "w": w, "h": h, "sticker": bool(im.get("sticker"))})
    return out

def _world_ui_info():
    """给前端的当前世界形态配置：{"mode","allowed_modes","default_mode"}。"""
    _wmode, _allowed, _dflt = _world_policy()
    return {"mode": _wmode, "allowed_modes": list(_allowed), "default_mode": _dflt}


def _read_ui_state_mode(expired_to="__world_default__"):
    """启动恢复世界：读 .ui_state.json（缺失/非法/非当前形态允许/超时 → expired_to）。
    2026-12-27 世界形态：expired_to 缺省 = 当前形态默认态（两界 online / 一界 sim_phone）。
    status_loop 跟随检测传 expired_to=None：文件过期时不动作（返回 None，避免把正在模拟线的 PC 窗口弹回默认态）。
    writer=="pc"（PC 主动保存的世界）→ 永按 mode 恢复，不因 TTL 过期丢失（关闭窗口在模拟线→重开仍回模拟线）；
    writer=="phone"/无 writer → 维持 TTL 检查（手机端退出后过期回默认态）。"""
    _wmode, _allowed, _dflt = _world_policy()
    if expired_to == "__world_default__":
        expired_to = _dflt
    try:
        p = NAP_CAT_DIR / ".ui_state.json"
        try:
            cfg = _brain_cfg_raw(expand=True)
            bd = str(cfg.get("bridge_dir") or "").strip()
            if bd:
                p = Path(bd) / ".ui_state.json"
        except Exception:
            _log_write("[_read_ui_state_mode] 静默异常: %r" % (sys.exc_info()[1],))
        if not p.exists():
            return expired_to
        d = json.loads(p.read_text(encoding="utf-8-sig"))
        m = str(d.get("mode") or "").strip()
        if m not in _allowed:
            return expired_to
        if str(d.get("writer") or "").strip() == "pc":
            return m
        up = d.get("updated_at")
        if not up:
            return expired_to
        ts = datetime.fromisoformat(str(up))
        age = (datetime.now() - ts).total_seconds()
        if age > 120 or age < -5:   # 未来戳（时钟回拨/手改）按失效处理
            return expired_to
        return m
    except Exception:
        return expired_to


def gen_seq():
    """毫秒时间戳 seq；同毫秒内连续调用自增 1，保证进程内唯一。"""
    global _last_seq_ms
    with _seq_lock:
        s = int(time.time() * 1000)
        if s <= _last_seq_ms:
            s = _last_seq_ms + 1
        _last_seq_ms = s
        return str(s)


def _log_render_err():
    """异常落盘（渲染/后台回调不能因单条异常静默白屏——排查用）"""
    import traceback as _tb
    try:
        with open(Path(__file__).with_name("sim_web_render_err.log"), "a",
                  encoding="utf-8") as f:
            f.write("[%s]\n" % now_iso())
            _tb.print_exc(file=f)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 异常日志（优化清单第1项）：未捕获异常 / JS 异常 → sim_web.log，超 1MB 轮转
# 只记异常消息与栈，不记录聊天正文；日志自身异常不许外抛
# ---------------------------------------------------------------------------
LOG_FILE = Path(__file__).resolve().parent / "sim_web.log"
MAX_LOG_BYTES = 1024 * 1024


def _rotate_log():
    """超 1MB 轮转：sim_web.log → sim_web.log.1（只留 1 份，先删旧再改名）"""
    try:
        if LOG_FILE.exists() and LOG_FILE.stat().st_size > MAX_LOG_BYTES:
            old = LOG_FILE.with_name("sim_web.log.1")
            if old.exists():
                old.unlink()
            LOG_FILE.replace(old)
    except Exception:
        pass


def _log_write(msg, src="py"):
    """写一行异常日志（[ISO时间戳] [py|js] 内容）"""
    try:
        _rotate_log()
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write("[%s] [%s] %s\n" % (now_iso(), src, msg))
    except Exception:
        pass


def _log_exc(exc_type, exc, tb):
    """sys / threading 的 excepthook：完整 traceback 落盘"""
    try:
        import traceback as _tb
        _log_write("未捕获异常:\n" + "".join(
            _tb.format_exception(exc_type, exc, tb)).strip(), "py")
    except Exception:
        pass


sys.excepthook = _log_exc


def _log_thread_exc(args):
    """threading.excepthook 适配：回调收到的是 ExcepthookArgs 对象（非三元组）"""
    try:
        _log_exc(args.exc_type, args.exc_value, args.exc_traceback)
    except Exception:
        pass


if hasattr(threading, "excepthook"):
    threading.excepthook = _log_thread_exc


# ---------------------------------------------------------------------------
# 历史记录 / 标记 / 窗口状态（镜像 sim_chat.pyw，功能层未改动）
# ---------------------------------------------------------------------------
def load_win_state():
    try:
        if WIN_STATE_FILE.exists():
            # utf-8-sig：容忍被手工编辑带上 BOM 的文件（strict utf-8 会抛异常）
            return json.loads(WIN_STATE_FILE.read_text(encoding="utf-8-sig"))
    except Exception:
        _log_write("[load_win_state] 静默异常: %r" % (sys.exc_info()[1],))
    return {}


def save_win_state(data):
    try:
        tmp = WIN_STATE_FILE.with_name(WIN_STATE_FILE.name + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(WIN_STATE_FILE)
    except Exception:
        _log_write("[save_win_state] 静默异常: %r" % (sys.exc_info()[1],))

# ---- 手机端服务开关（web_chat_server.py；v2 用 AC_MOBILE_PORT=19088）----
MOBILE_SERVER = Path(__file__).resolve().parent / "web_chat_server.py"
MOBILE_PORT = int(os.environ.get("AC_MOBILE_PORT") or 19078)
# 2026-12-28：开源版开发者管理平台独立端口段（默认 28777 起；稳定版占用 18977-18997，不能混用）
ADMIN_BASE_PORT = int(os.environ.get("AC_ADMIN_PORT") or 28777)

def _mobile_running():
    """19078 是否在听：纯 urlopen 单连接（双连接会占住单线程 HTTPServer）。"""
    try:
        import urllib.request
        urllib.request.urlopen("http://127.0.0.1:%d/api/health" % MOBILE_PORT,
                               timeout=1.5).close()
        return True
    except Exception:
        return False

def _mobile_url():
    """局域网访问地址（给设置面板提示）。"""
    try:
        import socket
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return "http://%s:%d/ui/" % (ip, MOBILE_PORT)
    except Exception:
        return "http://<电脑IP>:%d/ui/" % MOBILE_PORT

def _mobile_pin():
    """手机端 6 位 PIN（读 .mobile_auth.json；环境变量 AC_MOBILE_PIN 优先）。读不到返回 None。"""
    import os
    env_pin = str(os.environ.get("AC_MOBILE_PIN") or "").strip()
    if env_pin:
        return env_pin
    try:
        d = json.loads((MOBILE_SERVER.parent / ".mobile_auth.json").read_text(encoding="utf-8"))
        return str(d.get("pin") or "") or None
    except Exception:
        return None

def _start_mobile():
    """拉起手机服务（pythonw 无黑窗；已在跑则跳过）。"""
    if _mobile_running():
        return True
    exe = sys.executable
    if exe.lower().endswith("python.exe"):
        exe = exe[:-4] + "w.exe"
    try:
        subprocess.Popen([exe, str(MOBILE_SERVER)],
                         cwd=str(MOBILE_SERVER.parent),
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return True
    except Exception:
        return False

def _stop_mobile():
    """终止 web_chat_server.py 进程（按命令行匹配；排除自身 PID，不误伤）。"""
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*web_chat_server.py*' -and $_.ProcessId -ne $PID } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"],
            capture_output=True, timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))   # 2026-10-06：别弹黑窗
        return True
    except Exception:
        return False


# ---- 关窗全下线（2026-10-06 拍板：模式 A）------------------------------
# 关窗 = 窗口 + 手机端 + QQ链 + 大脑 一起下线。大脑走它自己的优雅退出
# （收到 api_brain\.stop_request 后先补一次记忆沉淀再退），这里不 kill 它。
STOP_REQUEST = Path(__file__).resolve().parent.parent / "api_brain" / ".stop_request"
# 2026-10-13（关窗秒关）：会话代际号文件 —— 窗口启动时写本进程 pid，收尾进程核验它决定是否继续。
SIM_SESSION = Path(__file__).resolve().parent / ".sim_session.json"
# 收尾进程「正在下线」标记：存在即表示上一轮停机还没做完（窗口侧刹车读它）。
OFFLINE_PENDING = Path(__file__).resolve().parent / ".offline_pending.json"

# ---- 语音服务随窗启停（2026-10-10 工程文档\语音服务随窗启停-20261010）-----
# wsl.exe 绝对路径（§0-6：项目首次用 wsl.exe；施工方沙箱禁 wsl.exe 仅影响自测）
WSL_EXE = r"C:\Windows\System32\wsl.exe"
TTS_PORT = int(os.environ.get("AC_TTS_PORT") or 28123)  # tts_server.py 的 HTTP 端口（brain 侧 tts_url 与 tts_config 的 server.port 必须一致）
TTS_START_SH_WSL = os.environ.get("AC_TTS_START_SH") or ""  # WSL 侧启动器（需自行用环境变量指定；留空则不自动拉起 TTS）
TTS_LOG_WSL = os.environ.get("AC_TTS_LOG") or "/tmp/tts_server.log"  # WSL 侧日志
TTS_AUTOSTART = str(os.environ.get("AC_TTS_AUTOSTART") or "1").strip().lower() not in ("0", "false", "off", "no")


# 2026-10-06 要求：关窗静默全下线，不再弹确认框（原 _ask_all_offline 已删）。


def _shutdown_all_offline():
    """全下线：前台只写停止标记 + 派发收尾进程（目标 <20 ms），实际停机在后台完成。
    2026-10-13（关窗秒关）：原实现同步跑 _stop_mobile() / stop_qq_chain / stop_tts()，
    实测 0.8~7 s（其中唤醒 WSL 占 3~6 s）⇒ 窗口在关窗事件里干等，看起来像卡住。"""
    t0 = time.perf_counter()
    try:
        STOP_REQUEST.parent.mkdir(parents=True, exist_ok=True)
        STOP_REQUEST.write_text(datetime.now().isoformat(timespec="seconds"), encoding="utf-8")
    except Exception:
        _log_write("[_shutdown_all_offline] 静默异常: %r" % (sys.exc_info()[1],))
    try:
        # 后台收尾进程（DETACHED_PROCESS）接手停 手机端 / QQ链 / TTS；
        # ⛔ 不许用 threading.Thread —— 窗口一销毁 pythonw 就退出，daemon 线程被连坐杀掉。
        _spawn_offline_shutdown()
    except Exception:
        _log_write("[_shutdown_all_offline] 静默异常: %r" % (sys.exc_info()[1],))
    try:
        _log_write("[关窗] 前台耗时 %.3f s" % (time.perf_counter() - t0))
    except Exception:
        pass


_TMP_SEQ = itertools.count()


def atomic_write_text(path, content, encoding="utf-8", tries=12, delay=0.1):
    """原子写文本：先写同目录 tmp 再 os.replace 覆盖目标（sim↔brain IPC 必须）。
    2026-12-26 修：Windows 上读者句柄未释放时 os.replace 会抛 WinError 5（拒绝访问），
    例如 mark_replied 重写 <uid>.jsonl 时撞上手机端/brain 同时读档。
    改为 tmp 名带 pid+序号（防与 web_chat_server 撞名）+ 短暂退避重试。"""
    p = Path(path)
    tmp = p.with_name("%s.tmp.%d.%d" % (p.name, os.getpid(), next(_TMP_SEQ)))
    tmp.write_text(content, encoding=encoding)
    err = None
    for _ in range(tries):
        try:
            os.replace(str(tmp), str(p))
            return
        except OSError as e:            # WinError 5/32/33：目标被并发读者占用
            err = e
            time.sleep(delay)
    try:
        tmp.unlink()
    except OSError:
        pass
    raise err


def _virtual_screen_rect():
    if not _WIN:              # 非 Windows：无 GetSystemMetrics(76..79)，返回 None（跳过可见性校验）
        return None
    try:
        import ctypes
        u = ctypes.windll.user32
        x, y = u.GetSystemMetrics(76), u.GetSystemMetrics(77)
        return x, y, x + u.GetSystemMetrics(78), y + u.GetSystemMetrics(79)
    except Exception:
        return None


def _geo_visible_and_fit(geo, min_w, min_h):
    """校验 WxH+X+Y：尺寸不小于下限，且窗口至少 100px 与虚拟屏重叠。"""
    m = re.match(r"^(\d+)x(\d+)\+(-?\d+)\+(-?\d+)$", geo or "")
    if not m:
        return None
    w, h, x, y = (int(v) for v in m.groups())
    if w < min_w or h < min_h:
        return None
    vr = _virtual_screen_rect()
    if vr and not (x + w > vr[0] + 100 and x < vr[2] - 100
                   and y + h > vr[1] + 60 and y < vr[3] - 60):
        return None
    return "%dx%d+%d+%d" % (w, h, x, y)


# ---------------------------------------------------------------------------
# 跨进程写锁（R2·2026-09-30 拍板）：命名互斥体 Local\AICompanion_HistLock_v1
# （实现见 _shared_serialize.HistMutex）—— 零常驻文件、进程死由 OS 释放、
# WAIT_TIMEOUT 跳过本次写入并记日志，绝不无锁写。.hist.lock 整套已弃用。
# ---------------------------------------------------------------------------


def append_history(rec, world=None):
    """追加一条记录到当前世界档案（JSONL 单行原子追加，R2 起进跨进程互斥体）；world 指定时按它分流"""
    f = _world_file(world)
    f.parent.mkdir(parents=True, exist_ok=True)
    with HistMutex() as lm:
        if not lm.ok:
            _log_write("[锁] 互斥体超时，跳过本次写入 append")
            return
        with open(f, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


def mark_replied(seq, world=None):
    """将历史区中指定 seq 的入站消息标记为已回复（按 world 分流档案；R2 起进跨进程互斥体）"""
    f = _world_file(world)
    if not f.exists():
        return
    changed = False
    with HistMutex() as lm:
        if not lm.ok:
            _log_write("[锁] 互斥体超时，跳过本次写入 mark_replied")
            return
        try:
            lines = f.read_text(encoding="utf-8").splitlines()
        except Exception:
            return
        out = []
        for line in lines:
            try:
                rec = json.loads(line)
            except Exception:
                continue
            if (rec.get("seq") == seq and rec.get("direction") == "in"
                    and rec.get("status") != "replied"):
                rec["status"] = "replied"
                rec["reply_time"] = now_iso()
                changed = True
            out.append(json.dumps(rec, ensure_ascii=False))
        if changed:
            atomic_write_text(f, "\n".join(out) + "\n")
    if changed:
        refresh_pending()


def remove_history_in(seq):
    """撤回用：删除档案中指定 seq 的 in/unreplied 记录（尚未被 brain 回复的才能删；R2 起进跨进程互斥体）"""
    f = _world_file(None)
    if not f.exists():
        return
    changed = False
    with HistMutex() as lm:
        if not lm.ok:
            _log_write("[锁] 互斥体超时，跳过本次撤回 remove_history_in")
            return
        try:
            lines = f.read_text(encoding="utf-8").splitlines()
        except Exception:
            return
        out = []
        for line in lines:
            try:
                rec = json.loads(line)
            except Exception:
                out.append(line)
                continue
            if (rec.get("seq") == seq and rec.get("direction") == "in"
                    and rec.get("status") == "unreplied"):
                changed = True
                continue
            out.append(line)
        if changed:
            atomic_write_text(f, "\n".join(out) + "\n")
    if changed:
        refresh_pending()


def refresh_pending():
    """全量扫描历史区，把 unreplied 消息汇总到 .pending.json（R2 起进跨进程互斥体，防读到写一半）"""
    with HistMutex() as lm:
        if not lm.ok:
            _log_write("[锁] 互斥体超时，跳过本次刷新 pending")
            return
        pending = []
        hist_dir = HISTORY_FILE.parent
        if hist_dir.exists():
            for f in hist_dir.glob("*.jsonl"):
                try:
                    for line in f.read_text(encoding="utf-8").splitlines():
                        try:
                            rec = json.loads(line)
                        except Exception:
                            continue
                        if (rec.get("direction") == "in" and rec.get("status") == "unreplied"):
                            # 2026-10-11 方案B（手机端并入统一管线）：手机来源(src:mobile)也纳入 pending，
                            #   改由本窗口代发（已删原先的 "src != mobile" 跳过）
                            pending.append(rec)
                except Exception:
                    continue
        try:
            atomic_write_text(PENDING_FILE,
                              json.dumps(pending, ensure_ascii=False, indent=1))
        except Exception:
            _log_write("[refresh_pending] 静默异常: %r" % (sys.exc_info()[1],))


_TAIL_BYTE_BUDGET = 1024 * 1024   # 读 jsonl 尾部字节预算：只读尾部 1MB，不随文件无限增长
def _tail_starts_full_line(f, start):
    """start>0 时检查偏移前一字节是否换行（是→首行完整；否→半截丢弃）。
    追加语义下 [start:] 从新行行首开始（前一字节是 \n），不能用 data.startswith(b"\n") 判断。"""
    if start <= 0:
        return True
    try:
        with open(f, "rb") as fh:
            fh.seek(start - 1)
            return fh.read(1) == b"\n"
    except Exception:
        return False




def _sim_world_ok_rec(rec):
    """模拟线档案按当前世界过滤：sim_phone 只显示手机对话；sim_face 显示面对面（world=sim_face 或旧数据无标记）。"""
    if _cur_mode == "sim_phone":
        return rec.get("world") == "sim_phone"
    if _cur_mode == "sim_face":
        return rec.get("world") in (None, "sim_face")
    return True


def _read_jsonl_tail_local(f, want_lines: int, keep_lines: int):
    """读 jsonl 尾部最多 want_lines 行（再截 keep_lines）。只 seek 尾部 _TAIL_BYTE_BUDGET 字节；
    UTF-8 多字节安全：丢弃可能被截断的半截首行。与 brain._read_jsonl_tail 同口径（各自独立实现，避免跨进程耦合）。"""
    try:
        size = f.stat().st_size
    except Exception:
        return []
    start = max(0, size - _TAIL_BYTE_BUDGET)
    try:
        with open(f, "rb") as fh:
            fh.seek(start)
            data = fh.read()
    except Exception:
        return []
    text = data.decode("utf-8", errors="ignore")
    lines = text.splitlines()
    if not _tail_starts_full_line(f, start):
        lines = lines[1:]          # 丢弃半截首行
    recs = []
    for line in lines[-want_lines:]:
        line = line.strip()
        if not line:
            continue
        try:
            recs.append(json.loads(line))
        except Exception:
            continue
    return recs[-keep_lines:]


def _read_raw_tail(n: int = 800):
    """读取 jsonl 尾部原始记录（保留 seq/src 字段，供双端同步轮询；按当前世界分流+过滤；只读尾部字节预算）。"""
    f = _hist_file()
    if not f.exists():
        return []
    out = [r for r in _read_jsonl_tail_local(f, n, n) if _sim_world_ok_rec(r)]
    return out


def _read_incremental(f, prev_offset):
    """从 prev_offset 字节读新增记录（PC 单窗口轮询专用；双端轮询不再全量读文件）。
    文件被重写/撤回（大小回退）→ 回退读尾部预算段；UTF-8 多字节安全（半截首行丢弃）。
    返回 (records, next_offset)。重复行（重写场景）由调用方按 seq 去重。"""
    try:
        size = f.stat().st_size
    except Exception:
        return [], prev_offset
    if size < prev_offset:                       # 文件被重写（撤回/标记 replied）→ 回退尾部预算
        start = max(0, size - _TAIL_BYTE_BUDGET)
    elif size == prev_offset:
        return [], prev_offset
    else:
        start = prev_offset
    try:
        with open(f, "rb") as fh:
            fh.seek(start)
            data = fh.read()
    except Exception:
        return [], prev_offset
    text = data.decode("utf-8", errors="ignore")
    lines = text.splitlines()
    if not _tail_starts_full_line(f, start):
        lines = lines[1:]          # 丢弃半截首行
    recs = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            recs.append(json.loads(line))
        except Exception:
            continue
    return recs, size


def load_history_tail(lines: int = HISTORY_TAIL_LINES):
    """读取 jsonl 尾部记录（保持时序），返回含 datetime 的消息列表（仅展示用；按当前世界分流）"""
    f = _hist_file()
    if not f.exists():
        return []
    recs = [r for r in _read_jsonl_tail_local(f, lines * 2, lines * 2) if _sim_world_ok_rec(r)]
    msgs = []
    for rec in recs:
        text = str(rec.get("message", "")).strip()
        audio = rec.get("audio") or None        # 语音消息载体（阶段4·语音接入）：wav 路径
        images = rec.get("images") or None      # 2026-12-26 看图：入站照片（前端渲染缩略图）
        if not text and not audio and not images:
            continue
        direction = "in" if rec.get("direction") == "in" else "out"
        dt = None
        try:
            dt = datetime.fromisoformat(str(rec.get("ts", "")))
        except Exception:
            _log_write("[load_history_tail] 静默异常: %r" % (sys.exc_info()[1],))
        side_name = rec.get("speaker") or None
        msgs.append({"who": "me" if direction == "in" else "ai",
                     "text": text, "dt": dt, "name": side_name, "audio": audio,
                     "images": images})
    return msgs


# ---------------------------------------------------------------------------
# 坐标单位：pywebview 的 window.x/y/width/height 是「逻辑像素」（= 物理 ÷ DPI缩放），
# 而 ctypes 的 SetWindowPos / GetWindowRect 是「物理像素」。
# 150% 缩放下两者差 1.5 倍 —— 混用会让窗口瞬移/缩小、拖动直接断掉。
# 约定：JS 侧一律用逻辑像素（与 e.screenX/screenY、CSS 一致），Python 侧统一换算。
# ---------------------------------------------------------------------------
def _scale_for(hwnd):
    if not _WIN:              # 非 Windows：无 DPI API，逻辑像素 = 物理像素
        return 1.0
    try:
        d = ctypes.windll.user32.GetDpiForWindow(hwnd)
        return (d / 96.0) if d else 1.0
    except Exception:
        return 1.0


def _rect_logical(hwnd):
    """物理 GetWindowRect → 逻辑 (x, y, w, h)"""
    if not _WIN:              # 非 Windows：无 GetWindowRect，返回 None（调用方改走 pywebview 属性）
        return None
    class _R(ctypes.Structure):
        _fields_ = [("l", ctypes.c_long), ("t", ctypes.c_long),
                    ("r", ctypes.c_long), ("b", ctypes.c_long)]
    r = _R()
    ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(r))
    s = _scale_for(hwnd)
    return (int(round(r.l / s)), int(round(r.t / s)),
            int(round((r.r - r.l) / s)), int(round((r.b - r.t) / s)))


def _screen_size_fallback():
    """非 Windows 主屏尺寸：先试 tkinter（标准库），拿不到就用 1280x800 兜底（窗口会再夹屏）。"""
    try:
        import tkinter as tk
        root = tk.Tk()
        root.withdraw()
        try:
            return root.winfo_screenwidth(), root.winfo_screenheight()
        finally:
            root.destroy()
    except Exception:
        return 1280, 800


def _screen_logical(hwnd):
    if not _WIN:              # 非 Windows：无 GetSystemMetrics；调用点已 _WIN 短路，此处仅防御
        return (1920.0, 1080.0)
    s = _scale_for(hwnd)
    u = ctypes.windll.user32
    return (u.GetSystemMetrics(0) / s, u.GetSystemMetrics(1) / s)


# ---------------------------------------------------------------------------
# 剪贴板（纯 ctypes Win32，CF_UNICODETEXT，中文安全）
# ---------------------------------------------------------------------------
def _set_clipboard(text):
    if not _WIN:              # 非 Windows：无 Win32 剪贴板 API，走与现有失败一致的返回值
        return False
    try:
        text = str(text)
        data = (text + "\0").encode("utf-16-le")
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        # 64 位句柄必须显式 restype + argtypes，否则截断/溢出
        kernel32.GlobalAlloc.restype = ctypes.c_void_p
        kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
        kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        user32.SetClipboardData.restype = ctypes.c_void_p
        user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
        user32.GetClipboardData.restype = ctypes.c_void_p
        user32.GetClipboardData.argtypes = [ctypes.c_uint]
        if not user32.OpenClipboard(None):
            return False
        try:
            user32.EmptyClipboard()
            h = kernel32.GlobalAlloc(0x0042, len(data))  # GMEM_MOVEABLE|GMEM_ZEROINIT
            if not h:
                return False
            p = kernel32.GlobalLock(h)
            if p:
                ctypes.memmove(p, data, len(data))
                kernel32.GlobalUnlock(h)
            r = user32.SetClipboardData(13, h)  # CF_UNICODETEXT（成功后系统接管 h）
            if not r:
                kernel32.GlobalFree(h)
            return bool(r)
        finally:
            user32.CloseClipboard()
    except Exception:
        return False


# ---------------------------------------------------------------------------
# 未读提醒 / 主动消息辅助（原样搬 sim_chat.pyw）
# ---------------------------------------------------------------------------
class FLASHWINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("hwnd", ctypes.c_void_p),
                ("dwFlags", ctypes.c_uint), ("uCount", ctypes.c_uint),
                ("dwTimeout", ctypes.c_uint)]


def _win_foreground_hwnd():
    if not _WIN:              # 非 Windows：无 GetForegroundWindow，返回 0（调用方按「拿不到」处理）
        return 0
    try:
        return ctypes.windll.user32.GetForegroundWindow()
    except Exception:
        return 0


def _flash_window(hwnd):
    """任务栏闪烁（直到窗口被聚焦）。失败静默。"""
    if not _WIN:              # 非 Windows：无任务栏闪烁，跳过
        return
    try:
        # FLASHW_ALL|FLASHW_TIMERNOFG = 0x0E：持续闪烁直到窗口获得焦点
        fw = FLASHWINFO(ctypes.sizeof(FLASHWINFO), hwnd, 0x0E, 0, 0)
        ctypes.windll.user32.FlashWindowEx(ctypes.byref(fw))
    except Exception:
        _log_write("[_flash_window] 静默异常: %r" % (sys.exc_info()[1],))


def _stop_flash(hwnd):
    if not _WIN:              # 非 Windows：无任务栏闪烁，跳过
        return
    try:
        fw = FLASHWINFO(ctypes.sizeof(FLASHWINFO), hwnd, 0x00, 0, 0)
        ctypes.windll.user32.FlashWindowEx(ctypes.byref(fw))
    except Exception:
        _log_write("[_stop_flash] 静默异常: %r" % (sys.exc_info()[1],))


# ---- 开机自启（HKCU Run；键名 XiaChanSim 勿改，改了就成两套自启）----
_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_RUN_VAL = "XiaChanSim"
AUTOSTART_SCRIPT = Path(__file__).resolve().parent / "autostart.py"


def _autostart_cmd():
    return '"%s" "%s"' % (PYTHONW, AUTOSTART_SCRIPT)


def _autostart_enabled():
    if not _WIN:              # 非 Windows 无 winreg：不支持开机自启（查询不记日志，避免轮询刷屏）
        return False
    try:
        import winreg
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_READ)
        try:
            val, _ = winreg.QueryValueEx(k, _RUN_VAL)
        finally:
            winreg.CloseKey(k)
        return bool(val)
    except FileNotFoundError:
        return False
    except Exception:
        return False


def _set_autostart(enable):
    if not _WIN:              # 非 Windows 无 winreg：不支持开机自启，直接返回（记一次日志）
        _log_write("[_set_autostart] 当前平台不支持开机自启（非 Windows）")
        return False
    try:
        import winreg
        k = winreg.CreateKey(winreg.HKEY_CURRENT_USER, _RUN_KEY)
        try:
            if enable:
                winreg.SetValueEx(k, _RUN_VAL, 0, winreg.REG_SZ, _autostart_cmd())
            else:
                try:
                    winreg.DeleteValue(k, _RUN_VAL)
                except FileNotFoundError:
                    _log_write("[_set_autostart] 静默异常: %r" % (sys.exc_info()[1],))
        finally:
            winreg.CloseKey(k)
        return True
    except Exception:
        return False


def _current_sound_name():
    """当前选中音效名（.sim_window.json -> notify_sound_name，缺省 DEFAULT_SOUND）"""
    try:
        return str(load_win_state().get("notify_sound_name") or DEFAULT_SOUND)
    except Exception:
        return DEFAULT_SOUND

def list_sounds():
    """扫音效库：按名字排序（不写死清单，丢 wav 进去就自动出现在设置里）"""
    try:
        return sorted(p.stem for p in SOUNDS_DIR.glob("*.wav"))
    except Exception:
        return []

def _play_notify_sound(name=None, force=False):
    """提示音：播放选中 wav（SND_ASYNC 异步不卡 UI；SND_NODEFAULT 坏文件不偷放系统音）。
    name=None 用当前选中；force=True 跳过 800ms 节流（试听用）。
    文件缺失/播放异常 → 退回系统音并记日志（不静默）。"""
    if winsound is None:      # 非 Windows 无 winsound：静默跳过（不刷日志）
        return
    now = time.monotonic()
    if not force and (now - _last_sound_ts[0]) < SOUND_MIN_GAP:
        return
    _last_sound_ts[0] = now
    sel = name or _current_sound_name()
    wav = SOUNDS_DIR / (sel + ".wav")
    if wav.exists():
        try:
            winsound.PlaySound(str(wav), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
            return
        except Exception as e:
            _log_write("提示音播放异常 %s: %s" % (wav.name, e))
    # 兜底：文件缺失/播放失败 → 系统音 + 日志
    if not wav.exists():
        _log_write("提示音缺失: %s（退回系统音）" % wav.name)
    try:
        winsound.MessageBeep(winsound.MB_ICONINFORMATION)
    except Exception:
        _log_write("[_play_notify_sound] 静默异常: %r" % (sys.exc_info()[1],))


def _pro_age_minutes(path, data=None):
    """主动消息请求的年龄（分钟）：优先用请求里可能带的时间戳字段，否则用文件 mtime。
    读不到返回 None（None 不当过期，保守）。
    2026-09-29 新增：窗口关着时 brain 照常生成主动消息，请求就积压在文件里，
    下次开窗被一次性补发 ⇒ 实测 13:42 生成的内容 18:31 才冒出来（她还在说"下午还有两节课"）。"""
    try:
        v = None
        if isinstance(data, dict):
            for k in ("ts", "timestamp", "generated_at", "created_at"):
                if data.get(k):
                    v = data[k]
                    break
        if v:
            try:
                dt = datetime.fromisoformat(str(v).replace("Z", "+00:00").strip())
                return (datetime.now() - dt).total_seconds() / 60.0
            except Exception:
                _log_write("[_pro_age_minutes] 静默异常: %r" % (sys.exc_info()[1],))
        return (time.time() - Path(path).stat().st_mtime) / 60.0
    except Exception:
        return None


def _log_proactive_skip(reason, data):
    """群/其他账号的主动消息在 sim 模式无法投递、且无法还给 bridge 时落 log。"""
    try:
        with open(Path(__file__).with_name("sim_proactive_skip.log"), "a",
                  encoding="utf-8") as f:
            f.write("[%s] %s %s\n" % (now_iso(), reason,
                                       json.dumps(data, ensure_ascii=False)))
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 大脑参数面板（2026-09-18 方案 §九 #3）：读改写 + 备份回滚（留最近 5 份）
# ---------------------------------------------------------------------------
BRAIN_CONFIG = Path(__file__).resolve().parent.parent / "api_brain" / "brain_config.json"
BRAIN_PROVIDERS = Path(__file__).resolve().parent.parent / "api_brain" / "providers"
BRAIN_STATUS = Path(__file__).resolve().parent.parent / "api_brain" / ".brain_status.json"
PARAM_BACKUP_KEEP = 5

# ---------------------------------------------------------------------------
# 插件表（界面插件化 · 地基）：人物卡功能入口（数量随插件扩展，勿写死计数）。
# brain_config.json 缺 plugins 键时用此默认表
# ---------------------------------------------------------------------------
def _bg_default_config():
    """聊天背景（background）插件默认配置：线上 / 穿越线各自独立、参数互不串。
    2026-12-28：开源版不内置预设底图，默认无背景（source=none / image 空），由用户自行上传。"""
    def _line():
        return {"source": "none", "image": "",
                "peak": 0.82, "start": 0.18, "veil": 1.0, "vmask": True,
                "brightness": 0.85, "autoAccent": False, "palette": None}
    return {"online": _line(), "offline": _line()}


def _bg_normalize_config(cfg):
    """背景插件配置迁移：只保留自定义上传的图；旧版 builtin 预设引用清空为无背景。"""
    if not isinstance(cfg, dict):
        return cfg
    for key in ("online", "offline"):
        line = cfg.get(key)
        if isinstance(line, dict):
            img = line.get("image")
            if line.get("source") != "custom" or not isinstance(img, str) or not img.strip():
                line["source"] = "none"
                line["image"] = ""
    return cfg

DEFAULT_PLUGINS = {
    # ⚠️ 加新插件时，**这张表必须同步**（2026-10-07 踩过：只改 brain_config.json、
    #    漏了这里 → curset != defset 且不是真子集 → _plugins_ensure 回默认序 → 前端没入口）。
    #    漏登记还会让 set_plugin_enabled() 把该插件判为「未知插件」而点不动。
    "order": ["memory", "qq", "warp", "phone", "background"],
    "items": {
        "memory": {"enabled": True, "label": "开发者管理", "icon": "memory", "entry": None,
                   "desc": "打开开发者管理平台：记忆网络、模型、世界观、时间线、词表、人格规则与插件配置",
                   "off_hint": "关掉后内存网络等配置暂时不能在平台里看（记忆后台仍会按配置运行）"},
        "qq":     {"enabled": True, "label": "QQ 链路", "icon": "qq", "entry": None,
                   "desc": "让角色在 QQ 上跟你聊天",
                   "off_hint": "关掉后 QQ 上就联系不到角色了"},
        "warp":   {"enabled": True, "label": "去那边", "icon": "warp", "entry": None,
                   "desc": "到那边去（世界切换）",
                   "off_hint": "关掉后就不能去那边了"},
        "phone":  {"enabled": True, "label": "手机端", "icon": "phone", "entry": None,
                   "desc": "让手机连进这个窗口",
                   "off_hint": "关掉后手机就连不上了"},
        "background": {"enabled": True, "label": "聊天背景", "icon": "background",
                       "entry": "plugins/background/background.js",
                       "desc": "自定义聊天背景，上传图片自动适配配色",
                       "off_hint": "关掉后恢复默认界面背景",
                       "config": _bg_default_config()},
    },
}

def _plugins_default():
    """默认插件表副本（json round-trip 深拷贝，防调用方改到常量）"""
    return json.loads(json.dumps(DEFAULT_PLUGINS))

def _plugins_ensure(cfg):
    """确保 cfg['plugins'] 结构完整（items 按 DEFAULT_PLUGINS 逐条补齐 + order）；返回 plugins 段。
    order 升级迁移：磁盘为旧版插件集合（当前集合的真子集，如四插件升五插件）时，
    保留用户原有顺序，把新增插件按默认顺序追加到末尾；含非法/已删 id 才回默认序。"""
    pl = cfg.setdefault("plugins", {})
    items = pl.setdefault("items", {})
    # 2026-12-08：已删除的插件不再保留在 items / order 里。
    for pid in list(items):
        if pid not in DEFAULT_PLUGINS["items"]:
            items.pop(pid, None)
    for pid, it in DEFAULT_PLUGINS["items"].items():
        items.setdefault(pid, json.loads(json.dumps(it)))
    # 旧版背景配置（builtin 预设图）迁移为无背景
    bg = items.get("background")
    if isinstance(bg, dict) and isinstance(bg.get("config"), dict):
        _bg_normalize_config(bg["config"])
    default_order = list(DEFAULT_PLUGINS["order"])
    cur = pl.get("order")
    if not isinstance(cur, list):
        pl["order"] = list(default_order)
        return pl
    seen = set()
    dedup = [x for x in cur if not (x in seen or seen.add(x))]   # 保序去重
    dedup = [x for x in dedup if x in set(default_order)]        # 丢掉已删除插件 id
    curset, defset = set(dedup), set(default_order)
    if curset == defset:
        pl["order"] = dedup                                        # 已对齐：保留用户顺序
    elif curset < defset:
        # 旧版本插件集：原顺序保留，新出现的插件按默认顺序追加末尾（不丢用户自定义排序）
        pl["order"] = dedup + [pid for pid in default_order if pid not in curset]
    else:
        pl["order"] = list(default_order)                          # 出现未知 id：回默认
    return pl

def get_plugins():
    """插件表：读 brain_config.json 的 plugins 键；缺键 ⇒ 返回默认全开表（向后兼容）"""
    try:
        cfg = json.loads(BRAIN_CONFIG.read_text(encoding="utf-8"))
        if "plugins" in cfg and isinstance(cfg["plugins"], dict):
            return _plugins_ensure(cfg)
    except Exception:
        _log_write("[get_plugins] 静默异常: %r" % (sys.exc_info()[1],))
    return _plugins_default()

def set_plugin_enabled(plugin_id, enabled):
    """改插件开关：读改写 + atomic_write_text（同 set_params 模式）。id 非法拒绝。"""
    try:
        plugin_id = str(plugin_id or "").strip()
        if plugin_id not in DEFAULT_PLUGINS["items"]:
            return {"ok": False, "error": "未知插件: %s" % plugin_id}
        cfg = json.loads(BRAIN_CONFIG.read_text(encoding="utf-8"))
        pl = _plugins_ensure(cfg)
        pl["items"][plugin_id]["enabled"] = bool(enabled)
        _param_backup(BRAIN_CONFIG)
        atomic_write_text(BRAIN_CONFIG, json.dumps(cfg, ensure_ascii=False, indent=2))
        return {"ok": True, "enabled": bool(enabled)}
    except Exception as e:
        return {"ok": False, "error": str(e)}

def set_plugin_order(order):
    """写回插件顺序（面板拖拽）。必须是当前全部插件 id 的一个排列，否则拒绝。"""
    try:
        order = [str(x or "").strip() for x in (order or [])]
        want = set(DEFAULT_PLUGINS["order"])
        if set(order) != want or len(order) != len(want):
            return {"ok": False, "error": "顺序必须是全部 %d 个插件的排列" % len(want)}
        cfg = json.loads(BRAIN_CONFIG.read_text(encoding="utf-8"))
        _plugins_ensure(cfg)["order"] = order
        _param_backup(BRAIN_CONFIG)
        atomic_write_text(BRAIN_CONFIG, json.dumps(cfg, ensure_ascii=False, indent=2))
        return {"ok": True, "order": order}
    except Exception as e:
        return {"ok": False, "error": str(e)}

# ---------------------------------------------------------------------------
# 插件通用配置 / 素材落盘（首用方 = background 背景插件；接口本身通用，不写死任何插件）
# ---------------------------------------------------------------------------
_PLUGIN_CONFIG_MAX_BYTES = 200 * 1024            # config 序列化上限：图片绝不进配置文件
_PLUGIN_ASSET_MAX_BYTES = 20 * 1024 * 1024       # 单个素材文件上限 20MB
_ASSET_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_ASSET_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}

def _plugin_assets_dir(plugin_id):
    """插件素材目录绝对路径：<ui>/plugins/<id>/assets（与该插件 entry 同源推导）"""
    return (UI_INDEX.parent / "plugins" / plugin_id / "assets").resolve()

def _merge_config(default, saved):
    """dict 递归合并：以 default 为底、saved 覆盖；线内缺键用默认补齐（向后兼容旧配置）。"""
    if not isinstance(default, dict):
        return default if saved is None else saved
    out = json.loads(json.dumps(default))
    if isinstance(saved, dict):
        for k, v in saved.items():
            if isinstance(out.get(k), dict) and isinstance(v, dict):
                out[k] = _merge_config(out[k], v)
            else:
                out[k] = v
    return out

def get_plugin_config(plugin_id):
    """读 plugins.items.<id>.config，与该插件默认 config 深合并补键后返回；id 非法拒绝。"""
    try:
        plugin_id = str(plugin_id or "").strip()
        if plugin_id not in DEFAULT_PLUGINS["items"]:
            return {"ok": False, "error": "未知插件: %s" % plugin_id}
        cfg = json.loads(BRAIN_CONFIG.read_text(encoding="utf-8"))
        pl = _plugins_ensure(cfg)
        saved = (pl["items"].get(plugin_id) or {}).get("config")
        default = DEFAULT_PLUGINS["items"][plugin_id].get("config", {}) or {}
        merged = _merge_config(default, saved if isinstance(saved, dict) else {})
        if plugin_id == "background":
            merged = _bg_normalize_config(merged)
        return {"ok": True, "config": merged}
    except Exception as e:
        return {"ok": False, "error": str(e)}

def set_plugin_config(plugin_id, config):
    """写 plugins.items.<id>.config：读改写 + _param_backup + 原子写（完全同 set_plugin_enabled）。
    config 须为 dict，序列化 ≤200KB（图片一律走 save_plugin_asset，禁止 base64 撑大配置）。"""
    try:
        plugin_id = str(plugin_id or "").strip()
        if plugin_id not in DEFAULT_PLUGINS["items"]:
            return {"ok": False, "error": "未知插件: %s" % plugin_id}
        if not isinstance(config, dict):
            return {"ok": False, "error": "config 必须是 JSON 对象"}
        blob = json.dumps(config, ensure_ascii=False).encode("utf-8")
        if len(blob) > _PLUGIN_CONFIG_MAX_BYTES:
            return {"ok": False, "error": "配置过大（>200KB）；图片请走文件上传接口"}
        cfg = json.loads(BRAIN_CONFIG.read_text(encoding="utf-8"))
        pl = _plugins_ensure(cfg)
        if plugin_id == "background":
            config = _bg_normalize_config(json.loads(json.dumps(config, ensure_ascii=False)))
        pl["items"].setdefault(plugin_id, {})["config"] = config
        _param_backup(BRAIN_CONFIG)
        atomic_write_text(BRAIN_CONFIG, json.dumps(cfg, ensure_ascii=False, indent=2))
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "error": str(e)}

def save_plugin_asset(plugin_id, name, data_b64, old_name=None):
    """插件素材落盘：base64 解码写入 <ui>/plugins/<id>/assets/<name>，返回相对路径 "assets/<name>"。
    安全校验：id 白名单；name basename 化 + 仅限 [A-Za-z0-9_.-] + 图片后缀白名单（防路径穿越）；
    解码后 ≤20MB；写入路径解析后必须仍在 assets 目录内。
    old_name 给定时，新图写成功后删除旧素材（重新上传默认删旧，仅保留当前引用）。"""
    try:
        plugin_id = str(plugin_id or "").strip()
        if plugin_id not in DEFAULT_PLUGINS["items"]:
            return {"ok": False, "error": "未知插件: %s" % plugin_id}
        raw_name = str(name or "")
        if not raw_name or not _ASSET_NAME_RE.match(raw_name):
            # 先校验原始名：白名单不含 / \ 与 ..，任何目录成分/穿越尝试直接拒绝
            return {"ok": False, "error": "非法文件名"}
        name = Path(raw_name).name                    # 纵深防御：再 basename 化（此时必等于原名）
        if Path(name).suffix.lower() not in _ASSET_EXTS:
            return {"ok": False, "error": "不支持的图片类型"}
        s = "".join(str(data_b64 or "").split())             # 去所有空白
        if s[:5].lower() == "data:":                         # 兼容 dataURL：剥掉 "data:...;base64," 头
            s = s.split(",", 1)[-1]
        try:
            raw = base64.b64decode(s, validate=True)
        except Exception:
            return {"ok": False, "error": "base64 解码失败"}
        if len(raw) > _PLUGIN_ASSET_MAX_BYTES:
            return {"ok": False, "error": "图片过大（>20MB）"}
        assets_dir = _plugin_assets_dir(plugin_id)
        assets_dir.mkdir(parents=True, exist_ok=True)
        dst = (assets_dir / name).resolve()
        if dst.parent != assets_dir:                         # 双保险：解析后仍须正好落在 assets 内
            return {"ok": False, "error": "非法路径"}
        dst.write_bytes(raw)
        if old_name:
            old_raw = str(old_name)
            if old_raw and _ASSET_NAME_RE.match(old_raw) \
                    and Path(old_raw).suffix.lower() in _ASSET_EXTS:
                oldn = Path(old_raw).name
                oldp = (assets_dir / oldn).resolve()
                if oldp.parent == assets_dir and oldp.is_file():
                    oldp.unlink()
        return {"ok": True, "path": "assets/" + name}
    except Exception as e:
        return {"ok": False, "error": str(e)}

def _mem_viz_alive():
    """管理平台服务(ADMIN_BASE_PORT 起 21 个端口)是否在跑：纯探测，不懒启动（三态灯判据用）"""
    import urllib.request
    for port in range(ADMIN_BASE_PORT, ADMIN_BASE_PORT + 21):
        try:
            urllib.request.urlopen(
                "http://127.0.0.1:%d/api/state" % port, timeout=0.15).read()
            return True
        except Exception:
            _log_write("[_mem_viz_alive] 静默异常: %r" % (sys.exc_info()[1],))
    return False

def get_plugin_states():
    """插件三态灯判据（只探测，不启动任何进程）"""
    return {
        "memory": _mem_viz_alive(),
        "qq":     bool(_bridge_lock_alive()),
        "phone":  bool(_port_listening(MOBILE_PORT)),
        "warp":   bool(brain_running()),
    }
def _brain_cfg_raw(expand=True):
    """读 brain_config.json；expand=True 时把 {ROOT} 占位展开（与 brain.load_config 同规则）。
    仅 bridge_dir 等路径消费用展开版；写回面板（set_params）一律用不展开的原文，保留 {ROOT}。"""
    cfg = json.loads(BRAIN_CONFIG.read_text(encoding="utf-8"))
    if not expand:
        return cfg

    def _ex(obj):
        if isinstance(obj, str):
            return obj.replace("{ROOT}", str(Path(__file__).resolve().parent.parent))
        if isinstance(obj, dict):
            return {_ex(k): _ex(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [_ex(v) for v in obj]
        return obj

    return _ex(cfg)



def _param_backup(path: Path):
    """写前备份：<name>.bak-<时间戳>，同前缀只留最近 5 份"""
    try:
        bak = path.with_name(path.name + ".bak-%s" % datetime.now().strftime("%Y%m%d_%H%M%S"))
        bak.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
        olds = sorted(path.parent.glob(path.name + ".bak-*"), key=lambda p: p.name, reverse=True)
        for o in olds[PARAM_BACKUP_KEEP:]:
            try:
                o.unlink()
            except Exception:
                _log_write("[_param_backup] 静默异常: %r" % (sys.exc_info()[1],))
        return str(bak)
    except Exception:
        return None

# 面板可写键白名单（防止 UI 改到记忆/路径等需重启键）
PARAM_CFG_KEYS = ("provider", "history_tail", "side_history_tail", "cross_world_tail", "proactive")
PARAM_PROV_KEYS = ("model", "temperature", "max_tokens")
# 语音段（阶段4 · 语音管理面板）：只允许 UI 改这 5 个键，tts_url/state_file 等保护起来
PARAM_VOICE_KEYS = ("enabled", "base", "clamp_lo", "clamp_hi")

# ---------------------------------------------------------------------------
# 进程检测 / 启动 brain（镜像 sim_chat.pyw，功能层未改动）
# ---------------------------------------------------------------------------
BRAIN_PID = Path(__file__).resolve().parent.parent / "api_brain" / "brain.pid"
BRAIN_LOCK_PORT = int(os.environ.get("AC_BRAIN_LOCK_PORT") or 38571)   # = brain.py INSTANCE_LOCK_PORT。在线判据：该端口在 LISTEN 才是真 brain（PID 复用打不到）
NAPCAT_WS_PORT  = 3002    # NapCat 的 OneBot WS 端口：**登录成功后才 LISTEN** ⇒ 「QQ 真在线」的唯一判据。
                          # ⚠️ 别拿它判 bridge（bridge 是连出去的客户端，两者互不相干，见 _bridge_lock_alive）
_SLOW_EVERY = 10          # 慢速兜底枚举间隔（轮；3s/轮 → 30s 一次）
_bridge_slow_n = 0

def _port_listening(port):
    """端口是否处于 LISTEN（IPv4）：直接读内核 TCP 表，不建连、不占对端 backlog。
    用于探测 brain 的 38571 锁端口——该 socket 只 bind/listen(1)、从不 accept，
    绝不能用 connect 探（实测：第 1 个连接占满 backlog 后，后续 connect 全部超时，
    会把活着的 brain 误判成离线）。
    返回 True/False；iphlpapi 不可用时返回 None，交由调用方降级到 PID+映像名核验。"""
    try:
        import ctypes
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

def _pid_image_is_python(pid):
    """降级身份核验：PID 对应进程的映像名必须是 python*.exe。
    挡 PID 复用成 conhost.exe 等无关进程（2026-09-22 假死误判根因）。
    用独立 WinDLL 实例并显式声明 64 位句柄类型，避免污染模块里其它 kernel32 调用。"""
    try:
        import os
        import ctypes
        from ctypes import wintypes
        k = ctypes.WinDLL("kernel32")
        k.OpenProcess.restype = wintypes.HANDLE
        k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k.QueryFullProcessImageNameW.restype = wintypes.BOOL
        k.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        h = k.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not h:
            return False
        try:
            buf = ctypes.create_unicode_buffer(260)
            n = wintypes.DWORD(260)
            if not k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
                return False
            return os.path.basename(buf.value).lower().startswith("python")
        finally:
            k.CloseHandle(h)
    except Exception:
        return False

def _port_alive(port, timeout=0.5):
    """TCP 端口探测（毫秒级）"""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except Exception:
        return False

LANE_HINTS = {"napcat": "qq_bridge_napcat.py", "bot": "qq_bridge_v2.py"}   # 各条线桥的命令行特征

def _read_lane_state():
    """读双入口互斥状态 NapCat\\.qq_lane_state.json（2026-10-17 · QQ链路双入口 S6）。

    返回 'napcat' / 'bot' / None。**只读不写** —— 写由 start_*_chain.py / stop_lane.py 负责，
    sim 侧多写一处就会和启停器抢（同一状态机两个写者，迟早不一致）。
    缺失/坏 JSON/active 非白名单值 → None（⛔ 不猜默认值，调用方按「两个都判」兜底）。"""
    try:
        d = json.loads(LANE_STATE_FILE.read_text(encoding="utf-8"))
        a = d.get("active") if isinstance(d, dict) else None
        a = str(a).strip().lower() if a is not None else None     # 防 "Napcat" 这类大小写变体
        return a if a in LANE_HINTS else None
    except Exception:
        return None

# ---- QQ 桥消息聚合等待（2026-12-26）：两条 QQ 线共用同一份配置（brain_config.json → qq_aggregate）----
QQ_AGG_DEFAULT_SEC = 60          # 默认 60 秒（桥侧 AGGREGATE_WINDOW 同值；缺失/非法时回退）
QQ_AGG_MIN, QQ_AGG_MAX = 5, 600
QQ_AGG_PRESETS = (30, 45, 60, 90, 120, 180)   # 面板档位（秒）

def _qq_agg_window():
    """读 brain_config.json → qq_aggregate.window_seconds（QQ 桥聚合等待，秒）。
    缺失/非法 → QQ_AGG_DEFAULT_SEC（与桥 aggregate_window_seconds() 回退口径一致）。只读不改。"""
    try:
        cfg = json.loads(BRAIN_CONFIG.read_text(encoding="utf-8-sig"))
        raw = (cfg.get("qq_aggregate") or {}).get("window_seconds")
        if raw is not None:
            v = float(raw)
            if QQ_AGG_MIN <= v <= QQ_AGG_MAX:
                return int(v) if v.is_integer() else v
    except Exception:
        pass
    return QQ_AGG_DEFAULT_SEC

def _lane_bridge_cmdline(lane=None):
    """该条线桥的「命令行特征串」；lane=None（state 缺失/非法）⇒ 返回全部（⇒ 两个都判）。

    为什么不直接用 .bridge.lock 就完事：两条桥都往同一把锁写 PID（大号 BRIDGE_DIR /
    小号 RUNTIME_DIR 都指向 NapCat\\\\），锁判活天然与「哪条线」无关 ⇒ 本兜底只是降频枚举，
    但枚举时**必须按当前线挑特征串**，否则小号在线时兜底会永远打不中。"""
    if lane in LANE_HINTS:
        return (LANE_HINTS[lane],)
    return tuple(LANE_HINTS.values())

def _enum_cmdline():
    """旧兜底：PowerShell CIM 枚举全部 python 命令行（慢，仅降频使用）"""
    try:
        ps = ("Get-CimInstance Win32_Process -ErrorAction SilentlyContinue "
              "| Where-Object { $_.Name -like 'python*' -and $_.CommandLine } "
              "| ForEach-Object { $_.CommandLine }")
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
            capture_output=True, timeout=12,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        raw = out.stdout or b""
        text = None
        for enc in ("utf-8", "gbk", "mbcs"):
            try:
                text = raw.decode(enc)
                break
            except Exception:
                continue
        if text is None:
            text = raw.decode("utf-8", errors="replace")
        return text or ""
    except Exception:
        return ""

def _bridge_lock_alive():
    """bridge 存活判据（2026-09-30 修）：读 .bridge.lock 里的 PID，核验进程映像必须是 python*.exe。

    ⚠️ 别再用「3002 端口在听」判 bridge —— 3002 是 **NapCat（QQ.exe）** 的 OneBot WS 端口，
    bridge 是**客户端**连出去的（本机随机端口 → 127.0.0.1:3002），两者的「在不在」互不相干：
    NapCat 在跑/bridge 已挂 → 旧判据会显示「已连接」（假阳性，watchdog v2 2026-09-06 已因同一坑
    改成按进程判）；反过来 bridge 在跑/NapCat 未起 → 旧判据显示「未连接」。
    另：本文件此前没有顶层 `import socket`，_port_alive() 里 socket 未定义 → NameError 被
    except 吞掉 ⇒ 快路径**永远** False，只有每 30s 的枚举兜底偶尔亮一次。"""
    try:
        pid = int(BRIDGE_LOCK_FILE.read_text(encoding="utf-8").strip())
    except Exception:
        return False
    return pid > 0 and _pid_image_is_python(pid)


def _query_components():
    """检测 brain/bridge（返回 (brain_ok, bridge_on)）：
    brain 判据 = 38571 锁端口是否在 LISTEN（端口在=真 brain；PID 复用打不到），
               iphlpapi 异常时才降级为 brain.pid + 映像名必须 python*.exe；
    bridge 判据 = .bridge.lock 的 PID 存活（_bridge_lock_alive），失败再降频（30s）全进程枚举兜底
              （2026-10-17 双入口：兜底按 .qq_lane_state.json 的 active 挑特征串，
                大号 qq_bridge_napcat.py / 小号 qq_bridge_v2.py；state 缺失或非法 ⇒ 两个都判）。
    注意：brain 不再用"命令行里有 brain.py"兜底——进程在但 38571 没监听=启动中/卡死/
    bind 失败，这种状态放行了消息也没人消费，必须按离线处理。"""
    global _bridge_slow_n
    # --- brain：端口判据（修 2026-09-22 PID 复用假死误判）---
    brain_ok = False
    listening = _port_listening(BRAIN_LOCK_PORT)
    if listening is True:
        brain_ok = True
    elif listening is False:
        try:
            if BRAIN_PID.exists():
                BRAIN_PID.unlink()        # brain 确定没在服务：清掉崩溃/强杀残留的 brain.pid
        except Exception:
            _log_write("[_query_components] 静默异常: %r" % (sys.exc_info()[1],))
    else:
        # iphlpapi 不可用（极少见）才降级到 PID 文件，并核验进程映像必须是 python*.exe
        try:
            d = json.loads(BRAIN_PID.read_text(encoding="utf-8"))
            pid = int(d.get("pid") or 0)
            brain_ok = pid > 0 and _pid_image_is_python(pid)
        except Exception:
            brain_ok = False
    # --- 插件关闭 = 源头短路：窗口永不认为 bridge 在线（2026-10-03 · 04-warp-qq）---
    if not get_plugins()["items"].get("qq", {}).get("enabled", True):
        return (brain_ok, False)
    # --- bridge 快路径（2026-09-30 改：bridge.pid 式锁文件判活，不再探 3002）---
    bridge_on = _bridge_lock_alive()
    if not bridge_on:
        _bridge_slow_n += 1
        if _bridge_slow_n >= _SLOW_EVERY:
            _bridge_slow_n = 0
            text = _enum_cmdline()
            # 只认「本副本」目录下的桥进程：同机并存的正式版/影子版 bridge 不能把本窗口误判成已挂 QQ
            _root_n = str(Path(__file__).resolve().parent.parent).replace("\\", "/").lower()
            _lines = [ln for ln in text.splitlines() if _root_n in ln.replace("\\", "/").lower()]
            bridge_on = any(h in ln for ln in _lines for h in _lane_bridge_cmdline(_read_lane_state()))
    return (brain_ok, bridge_on)

def _query_components_now():
    """强制即时检测（启动/手动触发用，准确优先）：PID/端口 + 枚举一次"""
    global _bridge_slow_n
    _bridge_slow_n = _SLOW_EVERY - 1
    return _query_components()


# ---- QQ 链路进程判据：toolhelp 快路径 + 分级缓存 ----
# 2026-12-01 性能实测：旧实现每次调用都起 PowerShell 做 CIM 全进程枚举（中位 789ms、
# 最差 1472ms），面板是 5s 轮询 ⇒ 面板开着时约 16% 单核被吃掉。拆两级（三灯语义不变，
# 只是灯最多慢 15s / 60s）：
#   qq / nap = 只看进程名 → toolhelp 快照（实测 ~8ms，零子进程），15s 缓存
#   watchdog = 命令行含 watchdog，只能靠 CIM → 60s 缓存
_QQ_PROC_TTL = 15.0
_WD_TTL = 60.0
_qq_proc_cache = {"ts": -1e9, "qq": False, "nap": False}
_wd_cache = {"ts": -1e9, "on": False}
_QQ_NAMES_CTX = None


def _proc_names_lower():
    """当前可见进程名（小写 set）；拿不到返回 None，由调用方回退 CIM 判据。"""
    global _QQ_NAMES_CTX
    try:
        if _QQ_NAMES_CTX is None:
            from ctypes import wintypes

            class _PE32W(ctypes.Structure):
                _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                            ("th32ProcessID", wintypes.DWORD),
                            ("th32DefaultHeapID", ctypes.c_size_t),
                            ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                            ("th32ParentProcessID", wintypes.DWORD),
                            ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
                            ("szExeFile", wintypes.WCHAR * 260)]

            _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            _k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
            _k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
            _k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PE32W)]
            _k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PE32W)]
            _k32.CloseHandle.argtypes = [wintypes.HANDLE]
            _QQ_NAMES_CTX = (_PE32W, _k32)
        PE, k32 = _QQ_NAMES_CTX
        snap = k32.CreateToolhelp32Snapshot(0x00000002, 0)      # TH32CS_SNAPPROCESS
        if not snap or snap == ctypes.c_void_p(-1).value:
            return None
        names = set()
        try:
            pe = PE()
            pe.dwSize = ctypes.sizeof(PE)
            if k32.Process32FirstW(snap, ctypes.byref(pe)):
                while True:
                    names.add(pe.szExeFile.lower())
                    if not k32.Process32NextW(snap, ctypes.byref(pe)):
                        break
        finally:
            k32.CloseHandle(snap)
        return names or None
    except Exception:
        _log_write("[_proc_names_lower] 静默异常: %r" % (sys.exc_info()[1],))
        return None


def _query_cim_lines():
    """CIM 全进程枚举（贵）：返回 [(name_lower, cmdline_lower), ...]。"""
    ps = ("Get-CimInstance Win32_Process -ErrorAction SilentlyContinue "
          "| ForEach-Object { $_.Name + '|' + $_.CommandLine }")
    r = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
        capture_output=True, timeout=10,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    raw = r.stdout or b""
    text = None
    for enc in ("utf-8", "gbk", "mbcs"):
        try:
            text = raw.decode(enc)
            break
        except Exception:
            continue
    if text is None:
        text = raw.decode("utf-8", errors="replace")
    out = []
    for line in (text or "").splitlines():
        line = line.rstrip("\r\n")
        if "|" in line:
            name, cmd = line.split("|", 1)
        else:
            name, cmd = line, ""
        out.append(((name or "").strip().lower(), (cmd or "").lower()))
    return out


def _query_qq_procs_cim():
    """原实现（一次 CIM 出三灯）：只在 toolhelp 拿不到进程时兜底。"""
    out = {"qq": False, "nap": False, "watchdog": False}
    try:
        for nm, cmd in (_query_cim_lines() or []):
            if nm == "qq.exe":
                out["qq"] = True
            elif nm == "napcatwinbootmain.exe":
                out["nap"] = True
            if "watchdog" in cmd:
                out["watchdog"] = True
    except Exception:
        _log_write("[_query_qq_procs_cim] 静默异常: %r" % (sys.exc_info()[1],))
    return out


def _query_qq_procs():
    """QQ 链路面板进程判据（三灯）：
    QQ 客户端 = QQ.exe；NapCat = NapCatWinBootMain.exe；watchdog = 命令行含 watchdog。
    qq/nap 走 toolhelp 快照（~8ms，15s 缓存）；watchdog 要命令行，CIM 60s 一次。
    toolhelp 失败 ⇒ 整体回退旧的 CIM 一次出三灯（宁可慢，不能三灯全灭）。"""
    global _qq_proc_cache, _wd_cache
    out = {"qq": False, "nap": False, "watchdog": False}
    try:
        now = time.monotonic()
        if now - _qq_proc_cache["ts"] > _QQ_PROC_TTL:
            names = _proc_names_lower()
            if names is None:
                return _query_qq_procs_cim()
            _qq_proc_cache = {"ts": now, "qq": "qq.exe" in names,
                              "nap": "napcatwinbootmain.exe" in names}
        out["qq"] = _qq_proc_cache["qq"]
        out["nap"] = _qq_proc_cache["nap"]
        if now - _wd_cache["ts"] > _WD_TTL:
            on = False
            try:
                for _nm, cmd in (_query_cim_lines() or []):
                    if "watchdog" in cmd:
                        on = True
                        break
            except Exception:
                _log_write("[_query_qq_procs.watchdog] 静默异常: %r" % (sys.exc_info()[1],))
            # 失败也记时间：别让 CIM 挂掉时变成每次重试都吃 789ms
            _wd_cache = {"ts": now, "on": on}
        out["watchdog"] = _wd_cache["on"]
    except Exception:
        _log_write("[_query_qq_procs] 静默异常: %r" % (sys.exc_info()[1],))
    return out


def brain_running():
    return _query_components_now()[0]


def start_brain():
    """用 pythonw 拉起 api_brain/brain.py"""
    try:
        subprocess.Popen(
            [str(PYTHONW), str(BRAIN_SCRIPT)],
            cwd=str(BRAIN_SCRIPT.parent),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return True
    except Exception:
        try:
            subprocess.Popen([str(PYTHON), str(BRAIN_SCRIPT)],
                             cwd=str(BRAIN_SCRIPT.parent),
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return True
        except Exception:
            return False

def _auto_start_brain():
    """窗口启动时若 brain 未运行则自动拉起（守护逻辑；独立线程不阻塞窗口创建）。"""
    # 2026-10-13（关窗秒关）：先等上一轮的收尾进程跑完，别抢跑 ——
    # 旧收尾还在停手机端/QQ链/TTS 时抢跑：新 brain 撞 38571 单实例锁秒退、刚被停的 TTS 又被拉起，
    # 就是 2026-10-06 那个「打开了没把 brain 拉起来」的翻版。⛔ 必须放在清 .stop_request 之前。
    _wait_offline_done()
    try:
        # 2026-10-06：先清掉上次关窗留下的停止标记 —— 否则刚拉起的 brain 一启动就自杀。
        try:
            if STOP_REQUEST.exists():
                STOP_REQUEST.unlink()
        except Exception:
            _log_write("[_auto_start_brain] 静默异常: %r" % (sys.exc_info()[1],))
        if not brain_running():
            start_brain()
    except Exception:
        _log_write("[_auto_start_brain] 静默异常: %r" % (sys.exc_info()[1],))


# ---------------------------------------------------------------------------
# 语音服务随窗启停（2026-10-10 · 工程文档\语音服务随窗启停-20261010）
# 目标：voice.enabled=true 时，sim 窗口打开后静默拉起 WSL 里 TTS 常驻服务；关窗随手停。
# 全程不 wait、无黑窗；留痕走 _log_write。幂等闸 ensure_tts() 见 P2。
# ---------------------------------------------------------------------------
def _tts_alive():
    """TTS 服务是否「真的可用」——判据必须与 brain 同路（回修单 P7 教训）。
    前一工程遗留：只看「端口有人在听」⇒ 第三方（WorkBuddy McpAppsHost）随机抢到同端口时
    永久假阳性（端口有人听、但应答者不是我们的服务）⇒ brain 语音请求 404 而无人察觉。
    故本函数三条性质：
    ① 通路判据优先，且与 brain 完全同路：从 Windows 侧 GET http://127.0.0.1:<TTS_PORT>/status
       （短超时 0.5s），解析 JSON 校验指纹 state=="ok" 且 "load" 且 "stats"（server.port 交叉校验）。
       通 ⇒ True（唯一「真的能用」的判据）。
    ② 进程判据兜底：pgrep -c -f tts_server.py > 0 ⇒ 服务在跑（覆盖约 25~30s 模型加载期，
       此期间 /status 可能还没就绪）。但「进程在跑而通路不通」必须记一条告警（极可能端口被占），
       随后仍返回 True（避免重复拉起、防双模型抢显存双崩）。
    ③ 异常一律 False（fail-safe）。
    ⛔ 不再用 _port_listening()（brain 锁端口 38571 还在用它，那个函数别动）。"""
    # ① 通路判据（与 brain 同一条路，Windows 侧发）
    try:
        import urllib.request
        with urllib.request.urlopen("http://127.0.0.1:%d/status" % TTS_PORT, timeout=0.5) as r:
            obj = json.loads(r.read().decode("utf-8"))
        if obj.get("state") == "ok" and "load" in obj and "stats" in obj:
            srv = obj.get("server") or {}
            if srv.get("port") in (None, TTS_PORT):
                return True
    except Exception:
        _log_write("[_tts_alive] 静默异常: %r" % (sys.exc_info()[1],))
    # ② 进程判据（加载期兜底）+ 通路不通要留告警
    try:
        out = _wsl_run("pgrep -c -f tts_server.py").strip()
        if out.isdigit() and int(out) > 0:
            _log_write("⚠️ 语音服务随窗启停：tts_server 在跑，但 Windows 侧 :%d 连不上（极可能端口被占）" % TTS_PORT)
            return True
    except Exception:
        _log_write("[_tts_alive] 静默异常: %r" % (sys.exc_info()[1],))
    return False


def _voice_synth_active():
    """brain 正在合成语音？（状态行显示「正在说给你听…」用；2026-10-11 语音体验三件）
    标记文件 = bridge_dir/.voice_synth，brain 合成前写、finally 删；sim 侧读它（目录同 NAP_CAT_DIR）。
    TTL 60s 兜底：防 brain 被杀后标记残留 ⇒ 状态永久卡在「正在说给你听…」。"""
    try:
        st = (NAP_CAT_DIR / ".voice_synth").stat()
        return (time.time() - st.st_mtime) < 60
    except Exception:
        return False


def _tts_state():
    """语音服务四态（设置页「语音」显示用；2026-10-11 语音体验三件 待办6）。
    ready    ：Windows 侧 GET http://127.0.0.1:<TTS_PORT>/status 指纹命中（state==ok + load + stats）
    loading  ：/status 不通，但 pgrep -c -f tts_server.py > 0（模型加载中 ~70~90 秒）
    occupied ：/status 不通、进程不在，但 _port_listening(TTS_PORT) 为真（端口被别的东西占）
    off      ：以上都不成立
    判据三件与 _tts_alive() 完全同路（GET 指纹 / pgrep / _port_listening），只改组合语义。"""
    # ① 通路指纹命中 ⇒ ready
    try:
        import urllib.request
        with urllib.request.urlopen("http://127.0.0.1:%d/status" % TTS_PORT, timeout=0.5) as r:
            obj = json.loads(r.read().decode("utf-8"))
        if obj.get("state") == "ok" and "load" in obj and "stats" in obj:
            srv = obj.get("server") or {}
            if srv.get("port") in (None, TTS_PORT):
                return "ready"
    except Exception:
        _log_write("[_tts_state] 静默异常: %r" % (sys.exc_info()[1],))
    # ② 进程在跑但通路不通 ⇒ loading（模型加载期）
    try:
        out = _wsl_run("pgrep -c -f tts_server.py").strip()
        if out.isdigit() and int(out) > 0:
            return "loading"
    except Exception:
        _log_write("[_tts_state] 静默异常: %r" % (sys.exc_info()[1],))
    # ③ 端口有人听（但应答者非本服务）⇒ occupied
    try:
        if _port_listening(TTS_PORT) is True:
            return "occupied"
    except Exception:
        _log_write("[_tts_state] 静默异常: %r" % (sys.exc_info()[1],))
    return "off"


def start_tts():
    """静默拉起 WSL 里 TTS 常驻服务（setsid nohup 脱离会话，日志落文件）。
    抄 start_brain() 风格：Popen 不等待、CREATE_NO_WINDOW、stdin/stdout/stderr 全 DEVNULL、
    异常吞掉返回 False。⛔ 绝不 wait()/communicate()（模型加载 ~60s，等待会卡死窗口）。
    ⚠️ 回修单 P1：`bash -lc "<cmd> &"` 把作业 fork 后立刻退出 ⇒ wsl.exe 随之返回 ⇒
    WSL 会话里已无进程、刚 fork 的后台作业被一并收走（在打开日志重定向前就被杀）。
    故命令末尾补 `& sleep 3`（keep-alive），保证子进程完成 detach 后 wsl.exe 才返回。"""
    if not TTS_START_SH_WSL:
        return False
    cmd = "setsid nohup bash %s > %s 2>&1 < /dev/null & sleep 3" % (TTS_START_SH_WSL, TTS_LOG_WSL)
    try:
        subprocess.Popen([WSL_EXE, "bash", "-lc", cmd],
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except Exception:
        return False


def stop_tts():
    """停 WSL 里的 TTS 常驻服务（pkill，同步限时 10s）。按退出码写日志（回修单 P5）：
    0=已停 / 1=本就没在跑 / 其它=异常。返回 bool（是否真的停掉了）。"""
    try:
        p = subprocess.run([WSL_EXE, "bash", "-lc", "pkill -f tts_server.py"],
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                           timeout=10)
        if p.returncode == 0:
            _log_write("语音服务随窗启停：已停 tts_server")
        elif p.returncode == 1:
            _log_write("语音服务随窗启停：tts_server 本就没在跑")
        else:
            _log_write("语音服务随窗启停：停止 tts_server 异常 rc=%s" % p.returncode)
        return p.returncode == 0
    except Exception:
        return False


def _wsl_run(cmd, timeout=15):
    """跑 wsl.exe bash -lc <cmd>，返回 stdout 字符串。
    回修单 P4：wsl.exe 的输出编码取决于 stdout 是管道还是控制台，不可假定：
    · 经 Python capture_output 管道 → 单字节（utf-8/gbk），ASCII 输出几乎不含 NUL；
    · 经 MSYS 管道/控制台 → UTF-16LE，ASCII 输出带大量 NUL（W·NUL·S·NUL·L·NUL…）。
    故按 NUL 字节占比选解码：占比高 → UTF-16LE；否则 → 依次 utf-8/gbk/mbcs。
    异常/超时 → 空串（fail-safe）。"""
    try:
        p = subprocess.run([WSL_EXE, "bash", "-lc", cmd], capture_output=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                           timeout=timeout)
        raw = p.stdout or b""
        if not raw:
            return ""
        # UTF-16LE 的纯 ASCII 文本约一半字节是 NUL；单字节编码几乎不含 NUL
        if raw.count(b"\x00") / len(raw) > 0.2:
            return raw.decode("utf-16-le", errors="replace")
        for enc in ("utf-8", "gbk", "mbcs"):
            try:
                return raw.decode(enc)
            except Exception:
                continue
        return raw.decode("utf-8", errors="replace")
    except Exception:
        return ""


def _voice_enabled():
    """读 brain_config.json 的 voice.enabled（只读不改）。任何异常 → False（fail-safe：不拉）。"""
    try:
        cfg = json.loads(BRAIN_CONFIG.read_text(encoding="utf-8"))
        return bool((cfg.get("voice") or {}).get("enabled"))
    except Exception:
        return False


def _tts_train_running():
    """探训练：wsl 里 cosyvoice/bin/train.py 是否在跑（pgrep -c 计数 > 0 = 在跑）。
    §0-4：训练占 ~7.9G 显存，与 TTS 互斥，在跑就绝不拉。
    ⚠️ 回修单 P6 约束：本探针必须是「单条命令」。单命令时 bash 用 exec 接管、pgrep 不把
    自己数进去；任何人若给它加 `;` 或 `&&`（变多命令），bash 不再 exec，pgrep 会把探针
    自己的 bash 也算进去（+1）⇒ 恒为 True ⇒ ensure_tts() 永远卡在「训练在跑」。
    若要改多命令，必须改脚本文件调用并自证阳性/阴性对照。"""
    try:
        out = _wsl_run("pgrep -c -f cosyvoice/bin/train.py").strip()
        return out.isdigit() and int(out) > 0
    except Exception:
        return False


def ensure_tts():
    """幂等闸（待办4，本工程核心）。顺序⛔不可调换：
    ① voice.enabled=false → 记"闸门关"return（不开白拉）
    ② 28123 已活 → 记"已活"return（覆盖强杀后重开窗口，防双模型抢显存双崩）
    ③ 训练在跑 → 记"训练在跑"return（防把训练 OOM）
    ④ 才 start_tts() + 记"拉起/拉起失败"
    五种情形各留一行日志（待办8：静默失败最危险，必须留痕）。"""
    try:
        if not TTS_AUTOSTART:
            _log_write("语音服务随窗启停：本实例关闭自动拉TTS(AC_TTS_AUTOSTART=0)，跳过")
            return
        if not _voice_enabled():
            _log_write("语音服务随窗启停：闸门关(enabled=false)，跳过")
            return
        if _tts_alive():
            _log_write("语音服务随窗启停：已活(%d)，跳过" % TTS_PORT)
            return
        if _tts_train_running():
            _log_write("语音服务随窗启停：训练在跑，跳过")
            return
        if start_tts():
            _log_write("语音服务随窗启停：拉起 tts_server")
        else:
            _log_write("语音服务随窗启停：拉起失败")
    except Exception:
        _log_write("[ensure_tts] 静默异常: %r" % (sys.exc_info()[1],))


def _auto_start_tts_delayed():
    """窗口打开后延迟 3.5s 静默拉起 TTS（待办5）：daemon 线程睡再 ensure_tts()，绝不阻塞窗口。"""
    # 2026-10-13（关窗秒关）：同 _auto_start_brain()，先等上一轮收尾跑完再拉起 TTS，
    # 否则刚被旧收尾进程 pkill 掉的 TTS 会被本窗口重新拉起（手快重开竞态）。
    _wait_offline_done()
    try:
        time.sleep(3.5)
        ensure_tts()
    except Exception:
        _log_write("[_auto_start_tts_delayed] 静默异常: %r" % (sys.exc_info()[1],))


# ---------------------------------------------------------------------------
# 主应用：业务逻辑原样搬（聚合/发送/轮询/超时/重试），UI 反馈走 evaluate_js
# ---------------------------------------------------------------------------
class SimChatWebApp:
    def __init__(self):
        # 持久状态（几何/字号/主题/草稿）
        self._win_state = load_win_state()
        self.theme_pref = str(self._win_state.get("theme", "dark"))
        # 设置项持久化进 .sim_window.json（只加键，不改老键名；默认对齐老版）
        self._notify_flash = bool(self._win_state.get("notify_flash", True))
        self._notify_sound = bool(self._win_state.get("notify_sound", True))
        self._notify_toast = bool(self._win_state.get("notify_toast", True))
        self._sound_name = str(self._win_state.get("notify_sound_name") or DEFAULT_SOUND)
        try:
            self.font_zoom = round(min(1.4, max(0.85, float(
                self._win_state.get("zoom", 1.0)))), 2)
        except Exception:
            self.font_zoom = 1.0

        self.window = None            # pywebview 窗口，create_window 后赋值
        self._page_ready = False      # JS 侧 pywebviewready 是否已上报
        _set_mode_global(_read_ui_state_mode())   # 穿越分档：启动按 .ui_state.json 恢复世界
        self._ui_buf = []             # 页面就绪前的 UI 推送缓冲
        self._msgs = []               # 已渲染消息条目（含 sep/sys，与 JS 视图对齐）
        self._last_dt = None          # 上一条消息时间（追加时判定时间分隔）
        self._time_sep_min = int(self._win_state.get("time_sep_min") or TIME_SEP_MINUTES)
        _agg_saved = self._win_state.get("agg_ms")
        try:
            # 0 = 不限时（手动发送），不能用 `or` 兜底否则 0 会被吞回默认值
            self._agg_ms = AGG_MS if _agg_saved in (None, "") else int(_agg_saved)
        except Exception:
            self._agg_ms = AGG_MS
        self._timeout_batch = []      # 最近一次超时批次（「重试本批」用）

        self.sending = False          # 有批次在途（等待回复/聚合中）
        self.bridge_lock = False      # bridge 在线时锁定发送（挂 QQ 模式）
        self.brain_ok = False
        self.bridge_on = False
        self._agg_timer = None        # 聚合节拍器（threading.Timer 500ms 一跳）
        self._agg_msgs = []           # 待打包消息 [{seq,message,ts}]
        self._agg_last_ts = 0.0       # 最后一条消息入缓冲的 monotonic 时刻
        self._mobile_ingested = set()  # 已并入待发的手机消息 seq（2026-10-11 方案B：防 3s 扫描重复喂）
        self._boot_ts = now_iso()      # F1(2026-10-11 回修)：窗口启动时刻——手机接管的时间下限
        self._sent_msgs = []          # 本批在途消息（超时重试用）
        self.current_in_seq = None
        self.poll_stop = threading.Event()
        self.status_stop = threading.Event()
        self._unread = 0            # 未读计数（消息到达提醒）
        self._closed = False        # 关闭标记：销毁后停止一切推送/定时链
        # (notify_flash/notify_sound 已在上方按 win_state 初始化，勿再写死)
        self._pro_consuming = False
        self._pro_timer = None

        # 单线程业务调度器：所有业务状态变更（js_api 回调/定时器/轮询线程）
        # 都串行进队列，等价于原 tkinter 主线程的 after()，避免并发竞态
        self._q = queue.Queue()
        self._dispatch = threading.Thread(target=self._dispatch_loop,
                                          daemon=True)
        self._dispatch.start()

        # 后台状态线程：监测 brain / bridge 并刷新状态条
        threading.Thread(target=self._status_loop, daemon=True).start()

        # 主动消息检查器：未挂 QQ 时接管 brain 的 .send_request.json（原样搬）
        self._pro_timer = self._after(PRO_CHECK_MS, self._check_proactive)

    # ---- 调度 / UI 推送 ----
    def post(self, fn, *a, **k):
        try:
            self._q.put((fn, a, k))
        except Exception:
            _log_write("[post] 静默异常: %r" % (sys.exc_info()[1],))

    def _dispatch_loop(self):
        while True:
            fn, a, k = self._q.get()
            try:
                fn(*a, **k)
            except Exception:
                _log_render_err()

    def _after(self, ms, fn):
        """等价原 root.after：延时后回业务线程执行"""
        t = threading.Timer(ms / 1000.0, lambda: self.post(fn))
        t.daemon = True
        t.start()
        return t

    def _push(self, js):
        """推送一段 JS 到页面；页面未就绪先缓冲；已关闭直接丢弃"""
        if self._closed:
            return
        if not self._page_ready:
            self._ui_buf.append(js)
            return
        try:
            self.window.evaluate_js(js)
        except Exception:
            _log_write("[_push] 静默异常: %r" % (sys.exc_info()[1],))

    def _flush_ui(self):
        buf, self._ui_buf = self._ui_buf, []
        for js in buf:
            try:
                self.window.evaluate_js(js)
            except Exception:
                _log_write("[_flush_ui] 静默异常: %r" % (sys.exc_info()[1],))

    # ---- 页面就绪 / 初始化 ----
    def page_ready(self):
        self._page_ready = True
        self._flush_ui()

    def load_history(self):
        """JS 启动时拉取历史：返回可直接渲染的条目列表（含时间分隔/系统提示）。
        与 JS 视图共用 self._msgs / _last_dt，保持状态一致。"""
        self._msgs = []
        self._last_dt = None
        self._sync_base = max((_seq_int(r.get("seq")) for r in _read_raw_tail(800)), default=0)
        # 增量轮询偏移对齐：基线已覆盖全文件，下次轮询从文件尾开始（不重读历史）
        try:
            _f = _hist_file()
            if _f.exists():
                if not hasattr(self, "_poll_offsets"):
                    self._poll_offsets = {}
                self._poll_offsets[str(_f)] = _f.stat().st_size
        except Exception:
            _log_write("[load_history] 静默异常: %r" % (sys.exc_info()[1],))
        msgs = load_history_tail()
        items = []
        if not msgs:
            items.append(self._append_sys("（暂无历史记录 — 发条消息开始吧）",
                                          push=False))
        else:
            for m in msgs:
                it = self._append_msg(m["who"], m["text"], m["dt"], push=False,
                                        name=m.get("name"), audio=m.get("audio"),
                                        images=m.get("images"))
                if it:
                    items.append(it)
            items.append(self._append_sys("— 以上为历史记录 —", push=False))
        return items

    def _reload_after_mode_switch(self):
        """穿越/回程后：按新世界重载历史（显示隔离：sim 只看模拟线，online 只看真实线）"""
        self._msgs = []
        self._last_dt = None
        try:
            items = self.load_history()
        except Exception as e:
            items = [{"t": "sys", "text": "重载失败：%s" % e, "err": True}]
        self._push("App.reloadItems(%s);" % json.dumps(
            [self._serialize(it) for it in items]))   # 必走 _serialize：items 含 datetime，直传会 TypeError 静默失败

    def _serialize(self, item):
        return _serialize_shared(item)

    # ---- 追加消息（时间分隔规则：对齐 QQ，6 档递进）----
    def _sep_label(self, dt):
        return _sep_label_shared(dt)

    def _need_sep(self, dt):
        return _need_sep_shared(dt, self._last_dt, self._time_sep_min)

    def _append_msg(self, who, text, dt=None, push=True, notify=True, reply_to=None, seq=None, name=None, audio=None, images=None):
        """追加一条消息：必要时先插时间分隔条；文本统一词元化为纯文本。
        reply_to = {who, text} 可选（引用回复，渲染引用块）。
        seq 非空时透传给前端（撤回按钮只挂在"发送中"消息上）。
        audio = wav 路径（语音消息载体，阶段4·语音接入）：存在时词元只留 ("audio", 路径)，原文留在 item["text"]（转文字/复制用）。
        images = 记录里的 images 列表（2026-12-26 看图）：气泡内渲染照片缩略图；纯图可无文字。"""
        tokens = tokenize_text(str(text))
        plain = tokens_to_plain(tokens)
        imgs = _img_items(images)
        if audio:
            tokens = [("audio", str(audio))]     # 纯语音气泡：原文留在 item["text"]
            plain = plain or "[语音]"
        if images and not imgs and not plain:
            plain = "[图片]"                     # 路径拿不到时兜底占位
            tokens = [("text", "[图片]")]
        if not plain and not imgs:
            return None              # 纯图片 CQ（sim 无通道）整条不显示
        # 首条消息到来时，撤掉新会话的空态占位「（暂无历史记录 — 发条消息开始吧）」
        if push and who != "ai" and self._msgs and self._msgs[0].get("t") == "sys" \
                and "暂无历史记录" in str(self._msgs[0].get("text") or ""):
            self._msgs.pop(0)
            self._push("(()=>{const s=document.querySelector('#feed > .sys'); if(s&&s.textContent.indexOf('暂无历史记录')>=0)s.remove();})();")
        if self._need_sep(dt):
            self._append_sep(self._sep_label(dt), push=push)
        item = {"t": "msg", "who": who, "text": plain, "dt": dt,
                "tokens": tokens}   # 词元供 JS 渲染表情图片
        if imgs:
            item["images"] = imgs
        if reply_to:
            item["reply_to"] = reply_to
        if seq is not None:
            item["seq"] = seq       # 撤回按钮标识（发送中消息才有）
        if name:
            item["name"] = name     # 配角独立气泡说话人（配角说话人）；普通消息不带→前端回退主角色
        self._msgs.append(item)
        self._last_dt = dt
        if push:
            s = self._serialize(item)
            self._push("App.appendMsg(%s,%s,%s,%s,%s,%s,%s,%s);" % (
                json.dumps(s["who"]), json.dumps(s["tokens"]), json.dumps(s["ts"]),
                json.dumps(s.get("reply_to") or None), json.dumps(plain),
                json.dumps(item.get("seq") or None),
                json.dumps(item.get("name") or None),
                json.dumps(imgs or None)))   # 第7参 name：配角名字栏；第8参 images：气泡照片（末尾追加，旧调用不受影响）
        # 角色消息到达：窗口不在前台时任务栏闪烁 + 标题预览 + 可选提示音
        # 仅真实新消息（push=True）触发；历史加载（push=False）不响、不计数、不闪
        # 双端同步显示的手机消息 notify=False：静默入屏，不打扰
        if who == "ai" and push and notify:
            self._notify_arrival(plain)
        return item

    # ---- 双端实时同步：只读显示手机端(src:mobile)/QQ(src:qq) 产生的对话 ----
    def sync_loop(self):
        """轮询 jsonl：把手机端/QQ 写入的新消息静默追加显示；不聚合、不回复。
        电脑端自己发送/聚合的消息（无 src:mobile/qq）由本地逻辑显示，这里跳过防重复。"""
        last = getattr(self, "_sync_base", 0)
        offsets = getattr(self, "_poll_offsets", None)
        if offsets is None:
            offsets = self._poll_offsets = {}
        while not getattr(self, "_closed", False):
            try:
                f = _hist_file()
                key = str(f)
                if key not in offsets:
                    # 首扫（此时 load_history 可能还没跑过，_poll_offsets 还没建）：从文件尾起步。
                    # 若从 0 开始，整个档案里 src=mobile/qq/speaker 的老记录会被当成"新消息"
                    # 逐条 push 到界面 —— 就是「打开窗口先空→不断滚到底把消息冒出来」的真因。
                    try:
                        offsets[key] = f.stat().st_size
                    except Exception:
                        offsets[key] = 0
                recs, off = _read_incremental(f, offsets.get(key, 0))
                offsets[key] = off
                if not recs:
                    time.sleep(2.5)
                    continue
                mseq = max((_seq_int(r.get("seq")) for r in recs), default=0)
                if mseq <= last:
                    time.sleep(2.5)
                    continue
                for r in recs:
                    seq = _seq_int(r.get("seq"))
                    if seq <= last:
                        continue
                    if not _sim_world_ok_rec(r):
                        continue
                    is_side = bool(r.get("speaker"))
                    if r.get("src") not in ("mobile", "qq") and not is_side:
                        # 电脑端本地消息由本地逻辑显示；手机消息/QQ 消息与配角独立气泡走这条增量通道
                        continue
                    text = str(r.get("message", "")).strip()
                    audio = r.get("audio") or None     # 语音消息载体（阶段4·语音接入）
                    imgs = r.get("images") or None     # 2026-12-26 看图：QQ 来的照片消息 → 气泡缩略图
                    if not text and not audio and not imgs:
                        continue
                    dt = None
                    try:
                        dt = datetime.fromisoformat(str(r.get("ts", "")))
                    except Exception:
                        _log_write("[sync_loop] 静默异常: %r" % (sys.exc_info()[1],))
                    # 配角气泡按她侧消息样式渲染（独立一条）；speaker 作为名字栏 name 透传给前端
                    who = "me" if r.get("direction") == "in" else "ai"
                    self._append_msg(who, text, dt, push=True, notify=False,
                                     name=r.get("speaker"), audio=audio, images=imgs)
                last = mseq
            except Exception:
                _log_write("[sync_loop] 静默异常: %r" % (sys.exc_info()[1],))
            time.sleep(2.5)

    def _append_sep(self, label, push=True):
        item = {"t": "sep", "label": label}
        self._msgs.append(item)
        if push:
            self._push("App.appendSep(%s);" % json.dumps(label))
        return item

    def _append_sys(self, text, err=False, push=True, action=None):
        item = {"t": "sys", "text": text, "err": err, "action": action}
        self._msgs.append(item)
        if push:
            self._push("App.appendSys(%s,%s,%s);" % (
                json.dumps(text),
                "true" if err else "false",
                json.dumps(action) if action else "null"))
        return item

    def _qq_live(self):
        """窗口该不该为 QQ 链「让位」= QQ 链**真的在通**：bridge 进程在跑 **且** NapCat 已登录。
        ⚠️ 只看 self.bridge_on 会把「bridge 活着但没登录」误判成让位 —— 那时窗口不接管主动消息，
        而 bridge 又连不上 NapCat ⇒ .send_request.json 没人消费，她的话静默丢（实测有过 1h47m）。
        反向为什么不会双发：窗口接管走 .sim 抢占式重命名，bridge 之后连上也看不到同一份文件
        （见 _check_proactive 的注释）⇒ 安全。
        2026-10-10 修（与 qq_status.nap_logged 同一判据）。
        ⚠️ 只用于「主动消息接管」。窗口**发送锁**（_refresh_status / _send）仍按 self.bridge_on 保守 ——
        那防的是窗口与 bridge 抢同一个 .reply_request.json，不放。"""
        return bool(self.bridge_on) and _port_listening(NAPCAT_WS_PORT) is True

    # ---- 状态条（优化清单第2项：对话对象状态文案；kind 与 JS setStatus 白名单对应）----
    def _refresh_status(self):
        self.bridge_lock = self.bridge_on and not self.sending
        if self.sending:
            # 已 flush、等待回复（_flush_agg 之后 → _on_reply/_on_timeout）：显示正在输入
            if _voice_synth_active():
                kind, text = "busy", "正在说给你听…"   # brain 正在合成语音（见 _voice_synth_active）
            else:
                kind, text = "busy", "正在输入文字…"
        elif not self.brain_ok:
            kind, text = "off", "已离线"
        elif self.bridge_lock:
            kind, text = "err", "连接异常 · 已挂真实 QQ，窗口发送锁定"
        elif self._agg_msgs:
            # 聚合窗口期内：已送达但还没开始处理（不要显示"正在输入"）
            if self._agg_ms <= 0:
                kind, text = "agg", "已送达 · 继续说 · 手动发送"
            else:
                remain = max(1, int(round((self._agg_ms - (time.monotonic() - self._agg_last_ts) * 1000) / 1000)))
                kind, text = "agg", "已送达 · 继续说 · %ds 后发送" % remain
        else:
            kind, text = "ok", "在线中"
        self._push("App.setStatus(%s,%s);" % (json.dumps(kind), json.dumps(text)))
        # 「正在输入」仅限发送等待期；回复/超时/断线都经此处自动回落（不卡状态）
        self._push("App.typing(%s);" % ("true" if self.sending else "false"))

        can_send = self.brain_ok and not self.bridge_lock
        self._push("App.setSendEnabled(%s);" % ("true" if can_send else "false"))
        self._push("App.setFlashEnabled(%s);" % (
            "true" if (can_send and self._agg_msgs and not self.sending) else "false"))
        if can_send and self._agg_msgs and not self.sending:
            if self._agg_ms <= 0:
                self._push("App.beginAgg(0);")   # 0 = 不限时：只提示手动发送，不倒计时
            else:
                remain_ms = max(1, int(round(self._agg_ms - (time.monotonic() - self._agg_last_ts) * 1000)))
                self._push("App.beginAgg(%d);" % remain_ms)
        else:
            self._push("App.endAgg();")

    def _status_loop(self):
        first = True
        while not self.status_stop.is_set():
            ok, br = _query_components_now() if first else _query_components()
            first = False
            if ok != self.brain_ok or br != self.bridge_on:
                self.brain_ok, self.bridge_on = ok, br
                self.post(self._refresh_status)
            if self._unread > 0 and self._is_window_foreground():
                self.post(self._clear_unread)
            # 穿越跟随：手机端/外部改 .ui_state.json 后，PC 窗口自动切换世界并重载历史
            try:
                m = _read_ui_state_mode(expired_to=None)   # 过期→None：不弹回正在模拟线的窗口
                if m and m != _cur_mode:
                    _set_mode_global(m)
                    self.post(self._reload_after_mode_switch)
                    self._push("setWorld(%s);" % json.dumps(m))   # setWorld 是全局函数，非 App 方法
            except Exception:
                _log_write("[_status_loop] 静默异常: %r" % (sys.exc_info()[1],))
            # 方案B（2026-10-11）：手机来源消息并入本窗口代发（brain 在线且未挂 QQ 时生效）
            self.post(self._ingest_mobile_pending)
            self.status_stop.wait(STATUS_INTERVAL)

    # ---- 状态操作 ----
    def on_start_brain(self):
        if brain_running():
            self._append_sys("brain 已在运行，无需重复启动")
            self.brain_ok = True
            self._refresh_status()
            return
        if not start_brain():
            self._append_sys("启动 brain 失败，请手动运行 api_brain\\start_brain.bat",
                             err=True)
            return
        self._append_sys("正在启动 brain ... 检测到运行后即可发送")
        self._refresh_status()

    # ================= 发送（聚合/轮询逻辑原样搬，只换 UI 反馈）=================
    def on_send(self, text, reply=None):
        """输入一条消息：立即展示+落盘，进聚合缓冲；停手 AGG_MS 后自动打包发送。
        reply = {who, text} 可选（引用回复）。"""
        text = str(text or "").strip()
        reply = reply if (reply and isinstance(reply, dict) and str(reply.get("text") or "").strip()) else None
        if not text:
            return
        if not self.brain_ok:
            self._append_sys("brain 未运行，请先点「启动brain」", err=True)
            return
        # 兜底：bridge 在线（挂 QQ）时禁止模拟发送，防止被 bridge 真发到 QQ。
        if self.bridge_on:
            self._append_sys("bridge 正在运行（挂 QQ 模式），窗口发送已锁定，请用真实 QQ 聊天")
            return
        self._push("App.clearInput();")
        # 立即展示自己的消息（带 seq：撤回按钮只挂在发送中消息上）
        seq = gen_seq()
        self._append_msg("me", text, datetime.now(), reply_to=reply, seq=seq)
        # 对齐真实 bridge：每条先落盘 in/unreplied + 刷 pending（保证不丢）
        ts = now_iso()
        rec = {
            "seq": seq, "user_id": USER_ID,
            "message": text, "direction": "in",
            "status": "unreplied", "ts": ts, "message_type": "private",
            "world": _cur_mode,          # 穿越分档：标记该条属于哪个世界
        }
        if reply:
            rec["reply_to"] = reply
        append_history(rec)
        _world_of_seq[str(seq)] = _cur_mode   # 回复落盘按发出时的世界分流
        refresh_pending()
        # 进聚合缓冲，重置聚合计时基准
        buf = {"seq": seq, "message": text, "ts": ts}
        if reply:
            buf["reply_to"] = reply
        self._agg_msgs.append(buf)
        self._agg_last_ts = time.monotonic()   # 记录本条到达时刻（节拍器据此判空闲）
        self._ensure_agg_tick()
        self._refresh_status()

    def on_send_image(self, images):
        """发图（桌面窗口·线上线）：images 已在 Api.send_image 里落盘校验（[{path,hash,w,h,sticker}]）。
        与文字消息共用同一条聚合发送通道：纯图也落盘 in/unreplied + 进缓冲，空闲满窗口/立即发送一起打包给 brain。
        面对面（sim_face/sim_phone）不发图——前端隐藏入口，后端这里再挡一道。"""
        images = [im for im in (images or []) if isinstance(im, dict)]
        if not images:
            return
        if not self.brain_ok:
            self._append_sys("brain 未运行，请先点「启动brain」", err=True)
            return
        if self.bridge_on:
            self._append_sys("bridge 正在运行（挂 QQ 模式），窗口发送已锁定，请用真实 QQ 聊天")
            return
        if not _mode_media_ok(_cur_mode):
            self._append_sys("面对面的时候发不了图", err=True)
            return
        seq = gen_seq()
        self._append_msg("me", "", datetime.now(), seq=seq, images=images)
        ts = now_iso()
        rec = {
            "seq": seq, "user_id": USER_ID,
            "message": "", "direction": "in",
            "status": "unreplied", "ts": ts, "message_type": "private",
            "world": _cur_mode,
            "images": images,
        }
        append_history(rec)
        _world_of_seq[str(seq)] = _cur_mode
        refresh_pending()
        buf = {"seq": seq, "message": "", "ts": ts, "images": images}
        self._agg_msgs.append(buf)
        self._agg_last_ts = time.monotonic()
        self._ensure_agg_tick()
        self._refresh_status()

    def _ensure_agg_tick(self):
        """确保聚合节拍器在跑（500ms 一跳；无缓冲或「不限时」时不起）"""
        if self._agg_ms <= 0:
            return
        if self._agg_timer is None:
            self._agg_timer = self._after(AGG_TICK, self._agg_tick)

    def _force_flush(self):
        """「立即发送」/Ctrl+Enter：不等聚合窗口，立即打包当前缓冲。"""
        if self.sending or not self._agg_msgs:
            return
        if self._agg_timer is not None:
            try:
                self._agg_timer.cancel()
            except Exception:
                _log_write("[_force_flush] 静默异常: %r" % (sys.exc_info()[1],))
            self._agg_timer = None
        self._flush_agg()

    def _agg_tick(self):
        """聚合节拍：距最后一条消息空闲满 AGG_MS 才 flush；期间新消息会重置 last_ts。
        「不限时」（_agg_ms <= 0）不自动 flush，等手动 Ctrl+Enter / 立即发送。"""
        if self._closed:
            return
        self._agg_timer = None
        if self.sending or not self._agg_msgs or self._agg_ms <= 0:
            return
        idle = (time.monotonic() - self._agg_last_ts) * 1000
        if idle >= self._agg_ms:
            self._flush_agg()
            return
        # 未满窗口：继续等（刷新胶囊倒计时）
        self._refresh_status()
        self._ensure_agg_tick()

    def _agg_setting_changed(self):
        """「发送等待」切档后（调度线程）：不限时→停节拍器；切回定时且有待发→重新计时。"""
        if self._agg_ms <= 0:
            if self._agg_timer is not None:
                try:
                    self._agg_timer.cancel()
                except Exception:
                    _log_write("[_agg_setting_changed] 静默异常: %r" % (sys.exc_info()[1],))
                self._agg_timer = None
        elif self._agg_msgs and not self.sending:
            self._agg_last_ts = time.monotonic()   # 从切档起重新计时，避免老消息立刻冲出去
            self._ensure_agg_tick()
        self._refresh_status()

    # ---- 手机消息接入（2026-10-11 方案B：手机端交出管线，本窗口代发）----
    def _ingest_mobile_pending(self):
        """把手机来源(src:mobile)的未回复消息并进本窗口既有的聚合发送通道（on_send→_flush_agg）。
        前置闸门：brain 在线、且未挂 QQ（bridge_on 时窗口整体让位，防与 bridge 抢 .reply_response.json）。
        只入内存聚合缓冲、不重复落盘（手机端已落 in 记录）；world 按记录自身补登（online 记录无 world→online）。
        经 post() 进单线程业务调度器执行，与 on_send 同线程，无竞态。"""
        if self._closed or not self.brain_ok or self.bridge_on:
            return
        recs = []
        try:
            for f in {_hist_file(), HISTORY_FILE, SIM_HISTORY_FILE}:
                recs.extend(_read_jsonl_tail_local(f, 800, 800))
        except Exception:
            return
        added = 0
        for rec in recs:
            try:
                if (rec.get("direction") != "in" or rec.get("status") != "unreplied"
                        or rec.get("src") != "mobile"):
                    continue
                # F1(2026-10-11 回修)：加时间下限——只接管本窗口启动之后到达的手机消息。
                #   ts 与 _boot_ts 同为 now_iso() 同格式 ISO 串，可直接字典序比大小；
                #   早于启动的一律跳过，否则上一窗口遗留 / 几天前的未回记录会被"复活"。
                if str(rec.get("ts") or "") < self._boot_ts:
                    continue
                seq = rec.get("seq")
                if seq is None or str(seq) in self._mobile_ingested:
                    continue
                text = str(rec.get("message") or "").strip()
                if not text:
                    continue
                buf = {"seq": seq, "message": text, "ts": rec.get("ts") or now_iso(),
                       "src": "mobile"}   # 保留来源，供 memory.feed 与手机补喂做跨路径幂等
                if rec.get("reply_to"):
                    buf["reply_to"] = rec["reply_to"]
                self._agg_msgs.append(buf)
                _world_of_seq[str(seq)] = str(rec.get("world") or "online")   # 回复落盘按发出世界分流
                self._mobile_ingested.add(str(seq))
                added += 1
            except Exception:
                continue
        if added:
            self._agg_last_ts = time.monotonic()
            self._ensure_agg_tick()   # 兜底节拍（有批次在途时 _force_flush 会自动跳过）
            # F2(2026-10-11 回修)：手机来源消息不参与 AGG_MS 空闲等待——并入后立即 flush，
            #   消除"发出→见回复"的 36 秒沉默（§3.5 裁决1细化a 要求的"直接 flush"）。
            #   复用既有「立即发送」入口 _force_flush()（先取消空闲定时器再打包），时间语义与
            #   Ctrl+Enter 一致；桌面 on_send 仍走 AGG_MS（T-D 回归不受影响）。同 dispatcher 线程内调用，无竞态。
            self._force_flush()
            _log_write("[手机接入] 并入 %d 条待发（src:mobile）" % added)

    def _flush_agg(self):
        """空闲满窗口（或上一批回复到达后接续）：把缓冲消息打包发送。"""
        self._agg_timer = None
        self._agg_last_ts = 0.0
        if self.sending or not self._agg_msgs:
            return
        msgs = list(self._agg_msgs)
        self._agg_msgs = []
        self._sent_msgs = msgs
        seqs = [str(m["seq"]) for m in msgs]
        self.current_in_seq = seqs[0] if seqs else None
        self.sending = True
        self._refresh_status()
        try:
            # 覆写请求文件为新批次（timestamp 变化 = brain 新批判定）
            req = {
                "user_id": USER_ID,
                "messages": msgs,
                "timestamp": now_iso(),
                "message_type": "private",
                "batch": True,
            }
            atomic_write_text(REQUEST_FILE,
                              json.dumps(req, ensure_ascii=False))
            # 已发出（进入 brain 队列）就不能再撤回：把这几条消息的「撤回」按钮收起
            for _sq in seqs:
                self._push("App.clearRecall(%s);" % json.dumps(str(_sq)))
        except Exception as e:
            self._agg_msgs = msgs + self._agg_msgs  # 写失败退回缓冲
            self.sending = False
            self._on_error("写请求失败：%s" % e)
            return
        threading.Thread(target=self._poll_reply, args=(seqs,), daemon=True).start()

    def _poll_reply(self, seqs):
        """后台轮询响应文件：须本批全部 seq 都在响应 seqs 中（防旧残留/半批误判）"""
        deadline = time.time() + SEND_TIMEOUT
        payload = None
        while time.time() < deadline:
            if self.poll_stop.is_set():
                return
            try:
                content = RESPONSE_FILE.read_text(encoding="utf-8-sig").strip()
                if content:
                    data = json.loads(content)
                    resp_seqs = [str(s) for s in (data.get("seqs") or [])]
                    if data.get("seq"):
                        resp_seqs.append(str(data.get("seq")))
                    if all(s in resp_seqs for s in seqs):
                        payload = data
                        break
            except Exception:
                _log_write("[_poll_reply] 静默异常: %r" % (sys.exc_info()[1],))
            time.sleep(POLL_INTERVAL)
        if payload is None:
            self.post(self._on_timeout, seqs)
            return
        # 解析回复文本（reply 单条 或 replies 多条）
        replies = [str(r) for r in (payload.get("replies") or []) if str(r).strip()]
        if not replies:
            single = str(payload.get("reply", "")).strip()
            if single:
                replies = [single]
        if not replies:
            replies = ["（空回复）"]
        _audio = payload.get("audio") or None    # 语音载体(T4 实装 2026-10-11)：brain 放行且合成成功时才有
        self.post(self._on_reply, seqs, replies, _audio)

    def _on_reply(self, seqs, replies, audio=None):
        """回复到达：展示 → 逐条落盘 out → 本批全部 mark_replied → 清空响应文件
        audio（2026-10-11 语音体验三件）：本轮语音 wav 路径 —— 有 audio 时整轮原文拼成一条纯语音气泡 + 一条落档（原文进 message/气泡 text）。"""
        if audio:
            _vt = "\n".join(str(t) for t in replies)     # 整轮原文（转文字用）
            self._append_msg("ai", _vt, datetime.now(), audio=audio)
        else:
            for text in replies:
                self._append_msg("ai", text, datetime.now())
        try:
            out_world = _world_of_seq.get(str(seqs[0]), _cur_mode) if seqs else _cur_mode
            if audio:
                append_history({"seq": gen_seq(), "user_id": USER_ID, "message": _vt,
                                "direction": "out", "ts": now_iso(),
                                "world": out_world, "audio": audio}, world=out_world)
            else:
                for text in replies:
                    _rec = {
                        "seq": gen_seq(), "user_id": USER_ID,
                        "message": text, "direction": "out",
                        "ts": now_iso(),
                        "world": out_world,     # 回复也带世界标记（小手机/面对面显示分离）
                    }
                    append_history(_rec, world=out_world)
            for seq in seqs:
                mark_replied(seq, world=out_world)   # 内部会 refresh_pending
                _world_of_seq.pop(str(seq), None)    # 清理映射，防内存涨
            try:
                atomic_write_text(RESPONSE_FILE, "")
            except Exception:
                _log_write("[_on_reply] 静默异常: %r" % (sys.exc_info()[1],))
        except Exception as e:
            self._append_sys("落盘失败：%s" % e, err=True)
        self.sending = False
        self._refresh_status()
        self._push("App.focusInput();")
        # 等待期间又有新输入 → 定时档自动接发下一批（不限时档留给手动 Ctrl+Enter）
        if self._agg_msgs and self._agg_ms > 0:
            self._flush_agg()

    def _on_timeout(self, seqs):
        """超时：已落盘消息放回待发队列（不重复落盘，只重发请求），
        可点「重试本批」立即重发，或再发一条时自然带出。"""
        batch = list(self._sent_msgs or [])
        self._timeout_batch = batch
        self._append_sys("等待回复超时（90 秒）。brain 可能繁忙或异常；"
                         "消息已放回待发队列，可点「重试本批」立即重发，"
                         "或再发一条自动带出。若迟迟无响应请检查 brain.log。",
                         err=True, action="retry")
        self._agg_msgs = batch + self._agg_msgs
        self._sent_msgs = []
        self.sending = False
        self._refresh_status()

    def _retry_batch(self, batch):
        """把指定批次从待发队列取出并立即重发（不重复落盘）。"""
        if self.sending or not batch:
            return
        seq_set = {m["seq"] for m in batch}
        rest = [m for m in self._agg_msgs if m["seq"] not in seq_set]
        self._agg_msgs = list(batch)
        self._flush_agg()
        self._agg_msgs = rest

    def _retry_timeout(self):
        if self._timeout_batch:
            self._retry_batch(self._timeout_batch)

    def _on_error(self, err):
        self._append_sys("发送出错：%s" % err, err=True)
        self.sending = False
        self._refresh_status()

    # ================= 消息到达提醒（原样搬 sim_chat.pyw）=================
    def _is_window_foreground(self):
        """本窗口是否在前台（hwnd 匹配 GetForegroundWindow）。"""
        try:
            return self.window.native.Handle.ToInt64() == _win_foreground_hwnd()
        except Exception:
            return True   # 拿不到则视为前台，不打扰

    def _is_window_minimized(self):
        """本窗口是否最小化（IsIconic）：提示音只在最小化时播，像 QQ"""
        if not _WIN:              # 非 Windows：无 IsIconic，视为未最小化（不打扰）
            return False
        try:
            return bool(ctypes.windll.user32.IsIconic(self.window.native.Handle.ToInt64()))
        except Exception:
            return False   # 拿不到视为未最小化 → 不打扰

    def _notify_arrival(self, plain):
        """窗口不在前台时：未读+1、标题预览、任务栏闪烁、可选提示音。"""
        if self._is_window_foreground():
            return
        self._unread += 1
        preview = str(plain).replace("\n", " ").strip()
        if len(preview) > 18:
            preview = preview[:18] + "…"
        if self._unread > 1:
            title = "%s：%s（%d 条新消息）" % (BASE_TITLE, preview, self._unread)
        else:
            title = "%s：%s" % (BASE_TITLE, preview)
        try:
            # 记录通知前的基础标题（仅在当前不是"未读预览"标题时）——
            # 供 _clear_unread 精确恢复，避免穿越线"· 在那边"被踩掉后回不来。
            _cur_t = str(self.window.title or "")
            if not _cur_t.startswith(BASE_TITLE + "："):
                self._title_before_notify = _cur_t
            self.window.title = title
        except Exception:
            _log_write("[_notify_arrival] 静默异常: %r" % (sys.exc_info()[1],))
        if self._notify_flash:
            try:
                _flash_window(self.window.native.Handle.ToInt64())
            except Exception:
                _log_write("[_notify_arrival] 静默异常: %r" % (sys.exc_info()[1],))
        if self._notify_sound and self._is_window_minimized():
            # 只最小化时响（挂桌面可见不打扰）；8s 合并窗口内多条只响一次
            try:
                _play_notify_sound()
            except Exception:
                _log_write("[_notify_arrival] 静默异常: %r" % (sys.exc_info()[1],))
        if self._notify_toast:
            # 系统通知中心 toast：非前台即弹（最小化/被遮挡都算），8s 冷却合并
            try:
                _toast_show(preview, self._unread)
            except Exception:
                _log_write("[_notify_arrival] 静默异常: %r" % (sys.exc_info()[1],))

    def _clear_unread(self):
        """窗口获得前台：清零未读、恢复标题、停止任务栏闪烁。"""
        if self._unread <= 0:
            return
        self._unread = 0
        try:
            # 恢复到"通知前"的标题（穿越线含"· 在那边"）；没记录过就按当前世界现算。
            self.window.title = getattr(self, "_title_before_notify", None) or _title_base()
        except Exception:
            _log_write("[_clear_unread] 静默异常: %r" % (sys.exc_info()[1],))
        try:
            _stop_flash(self.window.native.Handle.ToInt64())
        except Exception:
            _log_write("[_clear_unread] 静默异常: %r" % (sys.exc_info()[1],))

    # ================= 主动消息（原样搬 sim_chat.pyw 1722-1806）=================
    def _write_presence(self, alive=True):
        """在场心跳（2026-10-02）：窗口进程活着 = 她在场。

        brain 的主动消息以此为前置闸门 —— 在线陪伴语义：窗口关着时她完全不主动
        （不生成、不积压、不白调 API，也就没有"一开窗就弹几小时前旧消息"）。
        本文件由 3s 轮询续写；关闭时写 alive=False，brain 立刻判离场。
        """
        try:
            import os
            atomic_write_text(PRESENCE_FILE, json.dumps(
                {"alive": bool(alive), "pid": os.getpid(), "ts": now_iso()},
                ensure_ascii=False))
        except Exception:
            _log_write("[_write_presence] 静默异常: %r" % (sys.exc_info()[1],))

    def _check_proactive(self):
        """主动消息检查器（3s 周期）：brain 的主动心跳（久别主动/续话/
        日历提醒/天气关心）写 .send_request.json，此前只有 qq_bridge 消费。
        未挂 QQ 时由本窗口接管：先原子重命名抢占为 .sim 私有副本（bridge 在
        消费窗口期启动也绝不会再看到原文件 → 不会真机/窗口双发），再逐条
        显示 + 落盘（proactive 标记，协议同 bridge）+ 删副本。挂 QQ 时不碰。
        ⚠️ 2026-10-10：让位判据从 self.bridge_on 换成 self._qq_live() ——
        「bridge 活着但 NapCat 没登录」时链路是死的，窗口必须接着接管，否则她的话静默丢。"""
        try:
            self._write_presence()          # 在场心跳（2026-10-02）：窗口活着 = 她在场
            if not self._pro_consuming and not self._qq_live():
                if SEND_CLAIM_FILE.exists():
                    self._consume_proactive()      # 上次中断的续显
                elif SEND_REQUEST_FILE.exists():
                    try:
                        SEND_REQUEST_FILE.rename(SEND_CLAIM_FILE)
                    except Exception:
                        _log_write("[_check_proactive] 静默异常: %r" % (sys.exc_info()[1],))  # 被并发动过：下轮再看
                    else:
                        self._consume_proactive()
        except Exception:
            _log_write("[_check_proactive] 静默异常: %r" % (sys.exc_info()[1],))
        self._pro_timer = self._after(PRO_CHECK_MS, self._check_proactive)

    def _consume_proactive(self, idx=0, replies=None, interval=0):
        """消费抢占副本：第 idx 条显示+落盘；多条按 interval 分条（同 bridge
        节奏）。全部完成后删除副本。中途关窗则副本保留，下次启动续显。"""
        if replies is None:
            try:
                data = json.loads(
                    SEND_CLAIM_FILE.read_text(encoding="utf-8-sig"))
            except Exception:
                return              # 半写入/损坏：留待下轮再试
            # 投递时效（2026-09-29）：过期就别补发了 —— "一打开就蹦出几小时前的消息"最出戏。
            # 丢弃后 brain 的下一次心跳会自然生成新的（主动之间有 min_gap 间隔）。
            _age = _pro_age_minutes(SEND_CLAIM_FILE, data)
            if _age is not None and _age > PRO_STALE_MIN:
                _log_proactive_skip("stale_%.0fmin" % _age, data)
                try:
                    SEND_CLAIM_FILE.unlink()
                except Exception:
                    _log_write("[_consume_proactive] 静默异常: %r" % (sys.exc_info()[1],))
                return
            try:
                uid_ok = int(data.get("user_id") or 0) == USER_ID
            except Exception:
                uid_ok = False
            if data.get("group_id") or not uid_ok:
                try:                # 群/其他账号：还回去给真机 bridge
                    if SEND_REQUEST_FILE.exists():
                        SEND_CLAIM_FILE.unlink()   # brain 又写了新请求：还回去会覆盖，只能丢
                        _log_proactive_skip("new_send_request_overwrote", data)
                    else:
                        SEND_CLAIM_FILE.rename(SEND_REQUEST_FILE)
                except Exception:
                    _log_proactive_skip("return_failed", data)
                return
            replies = [str(r) for r in (data.get("replies") or [])
                       if str(r).strip()]
            if not replies:
                single = str(data.get("message", "")).strip()
                if single:
                    replies = [single]
            if not replies:
                try:
                    SEND_CLAIM_FILE.unlink()     # 空内容：清掉防永久占位
                except Exception:
                    _log_write("[_consume_proactive] 静默异常: %r" % (sys.exc_info()[1],))
                return
            self._pro_consuming = True
            try:
                interval = max(0, min(int(data.get("interval_seconds") or 0),
                                      10))
            except Exception:
                interval = 0
        text = replies[idx]
        self._append_msg("ai", text, datetime.now())
        try:
            append_history({
                "seq": gen_seq(), "user_id": USER_ID,
                "message": text, "direction": "out",
                "ts": now_iso(), "proactive": True,
                "world": _cur_mode,     # 2026-12-27：sim 线按世界过滤，主动消息也要带 world（否则一界默认 sim_phone 下被过滤掉）
            })
        except Exception:
            _log_write("[_consume_proactive] 静默异常: %r" % (sys.exc_info()[1],))
        if idx + 1 < len(replies):
            delay = max(1, interval) * 1000 if interval > 0 else 350
            self._after(delay,
                        lambda: self._consume_proactive(idx + 1, replies,
                                                        interval))
            return
        self._pro_consuming = False
        try:
            SEND_CLAIM_FILE.unlink()
        except Exception:
            _log_write("[_consume_proactive] 静默异常: %r" % (sys.exc_info()[1],))

    # ---- 设置持久化（只加键，不改老键名）----
    def _persist_setting(self, key, val):
        try:
            cur = load_win_state()
            cur[key] = val
            save_win_state(cur)
        except Exception:
            _log_write("[_persist_setting] 静默异常: %r" % (sys.exc_info()[1],))

    # ---- 草稿持久化 ----
    def _save_draft(self, text):
        try:
            cur = load_win_state()
            cur["draft"] = str(text or "").strip()
            save_win_state(cur)
        except Exception:
            _log_write("[_save_draft] 静默异常: %r" % (sys.exc_info()[1],))

    # ---- 关窗收尾（几何/草稿落盘 + 停线程）----
    def _save_window_state(self):
        try:
            cur = load_win_state()
            try:
                w = self.window
                geo = "%dx%d+%d+%d" % (int(w.width), int(w.height),
                                       int(w.x), int(w.y))
                if _geo_visible_and_fit(geo, 1, 1):
                    cur["geo"] = geo
                    cur.pop("maximized", None)
            except Exception:
                _log_write("[_save_window_state] 静默异常: %r" % (sys.exc_info()[1],))
            # 草稿由 JS 侧 save_draft 即时维护（输入 600ms 防抖上报），
            # 关闭路径绝不 evaluate_js：窗口销毁时 WebView2 信号量会永久等待。
            save_win_state(cur)
        except Exception:
            _log_write("[_save_window_state] 静默异常: %r" % (sys.exc_info()[1],))

    def _cleanup(self):
        try:
            self._closed = True
            self._write_presence(False)   # 离场：立即告知 brain，不必等心跳超时
            self.poll_stop.set()
            self.status_stop.set()
            if self._pro_timer is not None:
                try:
                    self._pro_timer.cancel()
                except Exception:
                    _log_write("[_cleanup] 静默异常: %r" % (sys.exc_info()[1],))
                self._pro_timer = None
            self._save_window_state()
        except Exception:
            _log_write("[_cleanup] 静默异常: %r" % (sys.exc_info()[1],))

    def _once_shutdown(self):
        """静默全下线，只做一次（2026-10-06 要求：不要提示、不要黑窗）。"""
        if getattr(self, "_shutdown_done", False):
            return
        self._shutdown_done = True
        _shutdown_all_offline()

    def on_closing(self):
        """窗口关闭事件（GUI 线程）：静默全下线 + 收尾保存状态。"""
        self._cleanup()
        self._once_shutdown()
        return None

    def close(self):
        """js_api 关闭：静默全下线，收尾后销毁窗口。"""
        self._cleanup()
        self._once_shutdown()
        try:
            self.window.destroy()
        except Exception:
            _log_write("[close] 静默异常: %r" % (sys.exc_info()[1],))


# ---------------------------------------------------------------------------
# Python ← JS 桥（js_api）
# ---------------------------------------------------------------------------
class Api:
    def __init__(self, app):
        self._app = app

    # 初始化
    def page_ready(self):
        self._app.page_ready()
        return True

    def get_init(self):
        try:
            _app_ver = self._self_update_mod().current_version()
        except Exception:
            _app_ver = ""
        return {
            "app_version": _app_ver,
            "draft": str(self._app._win_state.get("draft") or ""),
            "theme": self._app.theme_pref,
            "zoom": self._app.font_zoom,
            "notify_flash": self._app._notify_flash,
            "notify_sound": self._app._notify_sound,
            "notify_toast": self._app._notify_toast,
            "autostart": _autostart_enabled(),
            "nick_me": NICK_ME,
            "nick_ai": NICK_AI,
            "ava": _ava_rel_path(),
            "profile": _profile_line(),
            "accent_color": str(self._app._win_state.get("accent_color") or "green"),
            "time_sep": self._app._time_sep_min,
            "agg_ms": self._app._agg_ms,
            "mobile": bool(self._app._win_state.get("mobile")),
            "sound_name": str(self._app._win_state.get("notify_sound_name") or DEFAULT_SOUND),
            "sounds": list_sounds(),
            "world": _world_ui_info(),
        }

    def load_history(self):
        items = self._app.load_history()
        # 桥接层传输适配：统一走 _serialize（msg 带 tokens/ISO ts；sep/sys 原样），
        # datetime 不可 JSON 序列化，_serialize 已转 ISO 字符串
        return [self._app._serialize(it) for it in items or []]

    def request_status(self):
        self._app.post(self._app._refresh_status)
        return True

    # 发送
    def send_text(self, text, reply=None):
        """发送消息；reply = {who, text} 可选（引用回复，JSON 字符串或 dict）"""
        if isinstance(reply, str):
            try:
                reply = json.loads(reply)
            except Exception:
                reply = None
        reply = reply if isinstance(reply, dict) else None
        self._app.post(self._app.on_send, str(text), reply)
        return True

    # 看图（2026-12-26 桌面端发图）：data URL 图片 → 落盘媒体目录 → 进聚合发送管道
    def send_image(self, data_url):
        """返回 {ok: True} 或 {ok: False, error: 给用户看的原因}。
        门（与 QQ 侧同口径）：仅线上线、brain 在线、未挂 QQ；图片格式/大小/能否解码在 save_data_url_image 里校验。"""
        app = self._app
        if not _mode_media_ok(_cur_mode):
            return {"ok": False, "error": "面对面的时候发不了图"}
        if not app.brain_ok:
            return {"ok": False, "error": "brain 未运行，请先点「启动brain」"}
        if app.bridge_on:
            return {"ok": False, "error": "bridge 正在运行（挂 QQ 模式），窗口发送已锁定"}
        res = save_data_url_image(data_url, MEDIA_DIR, Path(__file__).resolve().parent.parent)
        if res.get("error"):
            msg = {
                "too_large": "图片太大（超过 25MB）",
                "unsupported_type": "只支持 jpg / png / webp / gif 图片",
                "invalid_image": "这张图片打不开，换一张试试",
                "missing_pillow": "缺少图像组件 Pillow：请执行 pip install pillow 后重试",
                "bad_data_url": "图片数据不对",
                "bad_base64": "图片数据不对",
                "empty": "图片是空的",
                "write_failed": "图片保存失败",
            }.get(res.get("error"), "发图失败")
            return {"ok": False, "error": msg}
        app.post(app.on_send_image, [res])
        return {"ok": True}

    def recall_message(self, seq):
        """撤回（发送间隙）：消息仍在聚合缓冲（未写 .reply_request.json）时可撤。
        从缓冲移除 + 删档案 in 记录 + 刷 pending；已发送（brain 已接管）拒绝。"""
        seq = str(seq or "")
        if not seq:
            return {"ok": False, "err": "缺少消息标识"}
        app = self._app
        for i, m in enumerate(app._agg_msgs):
            if str(m.get("seq")) == seq:
                del app._agg_msgs[i]
                app._agg_last_ts = time.monotonic()   # 重置节拍基准，避免空转
                remove_history_in(seq)
                app._refresh_status()
                return {"ok": True, "seq": seq}
        return {"ok": False, "err": "消息已发送，无法撤回"}

    def flush_now(self):
        self._app.post(self._app._force_flush)
        return True

    def retry_timeout(self):
        self._app.post(self._app._retry_timeout)
        return True

    def save_draft(self, text):
        self._app.post(self._app._save_draft, str(text))
        return True

    def copy_text(self, text):
        """写剪贴板（Python 侧更稳，多选复制/单条复制共用）。"""
        return _set_clipboard(str(text))

    # 表情面板
    def list_faces(self):
        """返回面板可用表情 [{id,name}]：素材存在才列入（离线自足，img 用相对路径）。"""
        base = Path(__file__).resolve().parent / "assets" / "faces"
        faces = []
        for fid, name in PANEL_FACES:
            if (base / (fid + ".png")).exists():
                faces.append({"id": fid, "name": name})
        return faces

    # 最近使用表情（优化清单第3项）
    def get_recent_faces(self):
        return load_recent_faces()

    def push_recent_face(self, fid):
        """记录一次使用：去重后置顶，上限 16；非法 id 忽略不报错。返回新列表。"""
        s = str(fid or "")
        if s not in FACE_NAMES:
            return load_recent_faces()
        cur = load_recent_faces()
        if s in cur:
            cur.remove(s)
        cur.insert(0, s)
        return save_recent_faces(cur)

    def clear_recent_faces(self):
        save_recent_faces([])
        return []

    # 设置面板（阶段2-4）
    def set_theme(self, pref):
        if str(pref) not in ("dark", "light", "system"):
            return False
        self._app.theme_pref = str(pref)
        self._app._persist_setting("theme", self._app.theme_pref)
        return True

    def set_accent(self, color):
        """主题色预设（让她换衣服）：green/cyan/purple/orange"""
        if str(color) not in ("green", "cyan", "purple", "orange"):
            return False
        self._app._persist_setting("accent_color", str(color))
        return True

    def set_time_sep(self, minutes):
        """时间标签间隔档位：5/10/20 分钟，0=关闭（仅首条/跨天插）"""
        try:
            m = int(minutes)
        except Exception:
            return False
        if m not in (5, 10, 20, 0):
            return False
        self._app._time_sep_min = m
        self._app._persist_setting("time_sep_min", m)
        return True

    def set_agg_ms(self, sec):
        """聚合发送等待档位：0=不限时（不自动发，靠 Ctrl+Enter/立即发送），5/10/15/20/30 秒"""
        try:
            s = int(sec)
        except Exception:
            return False
        if s not in (0, 5, 10, 15, 20, 30):
            return False
        self._app._agg_ms = s * 1000
        self._app._persist_setting("agg_ms", s * 1000)
        self._app.post(self._app._agg_setting_changed)
        return True

    def set_zoom(self, delta):
        """字号缩放：±0.1 步进，夹在 0.85~1.4（对齐老版 _zoom_fonts），返回新值。"""
        z = round(min(1.4, max(0.85, self._app.font_zoom
                              + 0.1 * float(delta))), 2)
        if z != self._app.font_zoom:
            self._app.font_zoom = z
            self._app._persist_setting("zoom", z)
        return z

    def set_notify(self, flash, sound, toast=None):
        self._app._notify_flash = bool(flash)
        self._app._notify_sound = bool(sound)
        if toast is not None:
            self._app._notify_toast = bool(toast)
        cur = load_win_state()
        cur["notify_flash"] = self._app._notify_flash
        cur["notify_sound"] = self._app._notify_sound
        cur["notify_toast"] = self._app._notify_toast
        save_win_state(cur)
        if self._app._notify_sound:
            try:
                _play_notify_sound(force=True)      # 开启时试听一次（走当前选中音）
            except Exception:
                _log_write("[set_notify] 静默异常: %r" % (sys.exc_info()[1],))

    def list_sounds(self):
        """音效清单（设置页下拉；不写死，目录丢 wav 自动出现）"""
        return list_sounds()

    def get_sound(self):
        """当前选中音效名"""
        return str(self._app._win_state.get("notify_sound_name") or DEFAULT_SOUND)

    def set_sound(self, name):
        """切换提示音：只加 notify_sound_name 键，老键 notify_sound 不动"""
        name = str(name or "")
        if not (SOUNDS_DIR / (name + ".wav")).exists():
            return {"ok": False, "error": "音效不存在: " + name}
        self._app._sound_name = name
        self._app._persist_setting("notify_sound_name", name)
        return {"ok": True, "name": name}

    def preview_sound(self, name):
        """试听（和真通知同一个播放函数，force 跳过节流）"""
        name = str(name or _current_sound_name())
        _play_notify_sound(name, force=True)
        return {"ok": True, "name": name}

    def get_autostart(self):
        return _autostart_enabled()

    def set_autostart(self, enable):
        ok = _set_autostart(bool(enable))
        return {"ok": ok, "enabled": _autostart_enabled()}

    # 手机端开关（设置面板）：拉起/停止 web_chat_server.py :19078
    def get_mobile(self):
        on = bool(load_win_state().get("mobile"))
        return {"on": on, "running": _mobile_running(), "url": _mobile_url(),
                "pin": _mobile_pin()}

    def set_mobile(self, enable):
        enable = bool(enable)
        cur = load_win_state()
        cur["mobile"] = enable
        save_win_state(cur)
        if enable:
            ok = _start_mobile()
        else:
            ok = _stop_mobile()
        return {"ok": ok, "on": enable, "running": _mobile_running(),
                "url": _mobile_url()}

    # 快捷键（优化清单第4项）
    def get_hotkeys(self):
        return _load_hotkeys()

    def set_hotkey(self, name, combo):
        """持久化一项快捷键；结构非法返回 err（冲突检测在 JS 录制时做）。"""
        err = _validate_hotkey_combo(str(name or ""), combo)
        if err:
            return {"ok": False, "err": err}
        hk = _load_hotkeys()
        hk[str(name)] = {"key": str(combo["key"]).strip(),
                         "ctrl": bool(combo.get("ctrl")),
                         "shift": bool(combo.get("shift")),
                         "alt": bool(combo.get("alt"))}
        _save_hotkeys(hk)
        return {"ok": True, "hotkeys": hk}

    def reset_hotkeys(self):
        """恢复默认：删掉 hotkeys 键，返回默认配置。"""
        cur = load_win_state()
        cur.pop("hotkeys", None)
        save_win_state(cur)
        return _load_hotkeys()

    # 状态操作
    def start_brain(self):
        self._app.post(self._app.on_start_brain)
        return True

    # 窗口控制（frameless 自绘标题栏）
    def get_win_rect(self):
        """逻辑像素窗口矩形（物理 GetWindowRect ÷ DPI缩放），与 JS 的 screenX/CSS 同一坐标系。"""
        if not _WIN:              # 非 Windows：pywebview 的 x/y/width/height 本身就是逻辑像素
            try:
                wd = self._app.window
                return {"x": int(wd.x), "y": int(wd.y),
                        "width": int(wd.width), "height": int(wd.height)}
            except Exception:
                return {"x": 0, "y": 0, "width": 1200, "height": 800}
        try:
            hwnd = int(self._app.window.native.Handle.ToInt64())
            x, y, ww, hh = _rect_logical(hwnd)
            return {"x": x, "y": y, "width": ww, "height": hh}
        except Exception:
            return {"x": 0, "y": 0, "width": 1200, "height": 800}

    def move_to(self, x, y):
        """逻辑坐标移动：×缩放转物理，SWP_NOSIZE 不碰尺寸。"""
        if not _WIN:              # 非 Windows：交给 pywebview 自带的 move（无需 DPI 换算）
            try:
                self._app.window.move(int(round(x)), int(round(y)))
                return True
            except Exception:
                _log_write("[move_to] 非 Windows move 失败: %r" % (sys.exc_info()[1],))
                return False
        try:
            hwnd = int(self._app.window.native.Handle.ToInt64())
            s = _scale_for(hwnd)
            SWP_NOSIZE, SWP_NOZORDER, SWP_NOACTIVATE = 0x0001, 0x0004, 0x0010
            ctypes.windll.user32.SetWindowPos(hwnd, 0, int(round(x * s)), int(round(y * s)), 0, 0,
                                              SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE)
        except Exception:
            _log_write("[move_to] 静默异常: %r" % (sys.exc_info()[1],))
        return True

    def get_win_size(self):
        """同 get_win_rect（逻辑像素窗口矩形）；名字保留给 JS 旧调用，转发收敛为一份实现。"""
        return self.get_win_rect()

    def resize_win(self, w, h):
        """旧回退路径（逻辑入参）：×缩放转物理后 SetWindowPos + SWP_NOMOVE。"""
        if not _WIN:              # 非 Windows：pywebview 自带 resize（不做 DPI 换算/夹屏）
            try:
                self._app.window.resize(int(round(w)), int(round(h)))
                return True
            except Exception:
                return False
        try:
            hwnd = int(self._app.window.native.Handle.ToInt64())
            s = _scale_for(hwnd)
            sw, sh = _screen_logical(hwnd)
            w = min(max(560.0, float(w)), sw - 40)
            h = min(max(620.0, float(h)), sh - 90)
            SWP_NOMOVE, SWP_NOZORDER, SWP_NOACTIVATE = 0x0002, 0x0004, 0x0010
            ctypes.windll.user32.SetWindowPos(hwnd, 0, 0, 0, int(round(w * s)), int(round(h * s)),
                                              SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE)
            return True
        except Exception:
            return False

    def set_rect(self, x, y, w, h):
        """原子设置「位置+尺寸」。入参是**逻辑像素**（JS 坐标系），内部 ×缩放 转物理。"""
        if not _WIN:              # 非 Windows：pywebview 自带 move+resize（不做 DPI 换算/夹屏）
            try:
                self._app.window.move(int(round(x)), int(round(y)))
                self._app.window.resize(int(round(w)), int(round(h)))
                return True
            except Exception:
                return False
        try:
            hwnd = int(self._app.window.native.Handle.ToInt64())
            s = _scale_for(hwnd)
            sw, sh = _screen_logical(hwnd)
            w = min(max(560.0, float(w)), sw - 40)
            h = min(max(620.0, float(h)), sh - 90)
            x = min(max(-w + 80, float(x)), sw - 80)      # 至少留 80px 在屏内，别拖丢
            y = min(max(0.0, float(y)), sh - 60)
            SWP_NOZORDER, SWP_NOACTIVATE = 0x0004, 0x0010
            ctypes.windll.user32.SetWindowPos(hwnd, 0, int(round(x * s)), int(round(y * s)),
                                              int(round(w * s)), int(round(h * s)),
                                              SWP_NOZORDER | SWP_NOACTIVATE)
            return True
        except Exception:
            return False

    def minimize(self):
        try:
            self._app.window.minimize()
        except Exception:
            _log_write("[minimize] 静默异常: %r" % (sys.exc_info()[1],))
        return True

    def close(self):
        self._app.post(self._app.close)
        return True

    # 异常日志（优化清单第1项）
    def log_js_error(self, msg, stack=""):
        """JS 侧 window.onerror / unhandledrejection 上报，写进 sim_web.log"""
        _log_write("JS 异常: %s\n%s" % (str(msg or ""), str(stack or "")), "js")
        return True

    def open_log(self):
        """设置面板「打开日志」：记事本打开 sim_web.log（无文件则先建空文件）"""
        try:
            if not LOG_FILE.exists():
                LOG_FILE.touch()
            subprocess.Popen(["notepad.exe", str(LOG_FILE)])
            return True
        except Exception:
            return False

    # ---- 软件更新（设置 → 通用「检查更新 / 立即更新」）----
    # 逻辑在 api_brain/xlib/self_update.py：从 GitHub 拉最新代码，只覆盖程序文件，
    # 用户数据（配置/角色/记忆/聊天记录/凭据/运行态）在保护名单里，永不覆盖。
    def _self_update_mod(self):
        import importlib.util
        f = Path(__file__).resolve().parent.parent / "api_brain" / "xlib" / "self_update.py"
        spec = importlib.util.spec_from_file_location("everstay_self_update", str(f))
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        return m

    def update_check(self):
        try:
            return self._self_update_mod().check_update()
        except Exception as e:
            return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}

    def update_apply(self, confirm_rules=False, skip_rules=False):
        try:
            return self._self_update_mod().apply_update(
                confirm_rules=bool(confirm_rules), skip_rules=bool(skip_rules))
        except Exception as e:
            return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}

    # ---- 使用指南助手（设置 → 使用指南）----
    # 知识库 = 仓库根目录《使用指南.md》；检索 + 后台辅助模型整理在 api_brain/guide_ai.py。
    def _guide_mod(self):
        import importlib.util
        f = Path(__file__).resolve().parent.parent / "api_brain" / "guide_ai.py"
        spec = importlib.util.spec_from_file_location("everstay_guide_ai", str(f))
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        return m

    def guide_chapters(self):
        try:
            return self._guide_mod().guide_chapters()
        except Exception as e:
            return {"ok": False, "error": "指南读取失败：%s: %s" % (type(e).__name__, e)}

    def guide_ask(self, question, history_json=None):
        """问指南助手；history_json 为最近几轮对话的 JSON 字符串（可选）。"""
        hist = history_json
        if isinstance(hist, str):
            try:
                hist = json.loads(hist) if hist.strip() else []
            except Exception:
                hist = []
        try:
            return self._guide_mod().guide_ask(str(question or ""), history=hist)
        except Exception as e:
            _log_write("[guide_ask] 异常: %r" % (e,))
            return {"ok": False, "error": "指南助手暂时无法回答，请稍后重试。"}

    # ---- 记忆面板（记忆面板嵌入方案 阶段1：只读；写操作阶段2 一律走 viz 接口）----
    def _mem_viz_base(self):
        """确保开发者管理平台在跑（懒启动 + 端口探测 ADMIN_BASE_PORT 起 21 个端口），返回可用 base url。
        2026-12-28：开源版独立端口段（默认 28777-28797），不探测/复用稳定版 18977-18997。"""
        import socket
        import urllib.request
        base_port = ADMIN_BASE_PORT
        max_port = base_port + 20

        def _probe(port):
            # 只用 urlopen 单连接探测：create_connection 裸连接会占住
            # viz 单线程 HTTPServer（读请求阻塞），导致 urlopen 排队超时
            try:
                urllib.request.urlopen(
                    "http://127.0.0.1:%d/api/state" % port, timeout=0.25).read()
                return True
            except Exception:
                return False

        # 1) 首选端口秒探（已在跑 → 立即返回）
        if _probe(base_port):
            return "http://127.0.0.1:%d" % base_port
        # 2) 近邻回退端口（懒启动过的实例多在 base 附近；7×0.25≈1.75s）
        for port in range(base_port + 1, base_port + 8):
            if _probe(port):
                return "http://127.0.0.1:%d" % port
        # 3) 懒启动 + 就绪轮询（先探首选，再探近邻回退端口）
        try:
            subprocess.Popen(
                [sys.executable, str(Path(__file__).resolve().parent.parent / "api_brain" / "memory_viz_server.py")],
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception:
            _log_write("[_mem_viz_base] 静默异常: %r" % (sys.exc_info()[1],))
        for _ in range(24):
            time.sleep(0.5)
            if _probe(base_port):
                return "http://127.0.0.1:%d" % base_port
            for port in range(base_port + 1, base_port + 8):
                if _probe(port):
                    return "http://127.0.0.1:%d" % port
            if _probe(base_port):   # 近邻扫后复查 base（服务冷启动约 1.6s 就绪，早于下一轮）
                return "http://127.0.0.1:%d" % base_port
        # 4) 全段扫描兜底（前 3 步全失败才走，罕见路径）
        for port in range(base_port + 8, max_port + 1):
            if _probe(port):
                return "http://127.0.0.1:%d" % port
        return None

    def mem_get_overview(self):
        """记忆概览（只读）：主库条数 / 状态 / 最近 2 条标题

        2026-12-07：候选/审计链停用，viz 的 /api/candidates 已删，这里不再拉候选数
        （否则 404 会让整个概览报"记忆服务未就绪"）。
        """
        base = self._mem_viz_base()
        if not base:
            return {"error": "管理平台服务未就绪（%d-%d 无响应）" % (ADMIN_BASE_PORT, ADMIN_BASE_PORT + 20)}
        import urllib.request
        try:
            e = json.loads(urllib.request.urlopen(base + "/api/entries", timeout=5).read())
            st = json.loads(urllib.request.urlopen(base + "/api/state", timeout=5).read())
            entries = e.get("entries") or []
            recent = []
            for m in entries[-2:]:
                t = str(m.get("title") or "").strip()
                if t:
                    recent.append(t[:24] + ("…" if len(t) > 24 else ""))
            return {
                "base": base,
                "entries": len(entries),
                "state": st if isinstance(st, dict) else {},
                "recent": recent,
            }
        except Exception as ex:
            return {"error": str(ex)}

    def mem_recall(self, text):
        """召回测试（只读，viz 用 __viz_debug__ 隔离 uid，不污染生产状态）"""
        base = self._mem_viz_base()
        if not base:
            return {"error": "管理平台服务未就绪（%d-%d 无响应）" % (ADMIN_BASE_PORT, ADMIN_BASE_PORT + 20)}
        import urllib.request
        try:
            body = json.dumps({"text": str(text or "")}).encode("utf-8")
            req = urllib.request.Request(
                base + "/api/recall", data=body,
                headers={"Content-Type": "application/json"}, method="POST")
            return json.loads(urllib.request.urlopen(req, timeout=15).read())
        except Exception as ex:
            return {"error": str(ex)}

    def mem_open_viz(self):
        """打开开发者管理平台（浏览器 ADMIN_BASE_PORT）；3 秒内重复调用去重，不再开新标签页"""
        import webbrowser
        base = self._mem_viz_base()
        url = (base or ("http://127.0.0.1:%d" % ADMIN_BASE_PORT)) + "/"
        now = time.time()
        last = getattr(self, "_viz_last_open", None)
        if last is not None and (now - last) < 3.0:   # 3 秒去重窗口（前端防连点 + 后端兜底）
            return {"ok": True, "url": getattr(self, "_viz_last_url", url), "dedup": True}
        try:
            webbrowser.open(url)
            self._viz_last_open = now
            self._viz_last_url = url
        except Exception:
            _log_write("[mem_open_viz] 静默异常: %r" % (sys.exc_info()[1],))
        return {"ok": True, "url": url, "dedup": False}


    def mem_entries(self):
        """主库条目列表（只读）"""
        base = self._mem_viz_base()
        if not base:
            return {"error": "管理平台服务未就绪（%d-%d 无响应）" % (ADMIN_BASE_PORT, ADMIN_BASE_PORT + 20)}
        import urllib.request
        try:
            return json.loads(urllib.request.urlopen(base + "/api/entries", timeout=6).read())
        except Exception as ex:
            return {"error": str(ex)}


    # ---- 待固化 · 拍板（记忆面板第五页 · 2026-10-15）----
    # 与既有 7 个 mem_* RPC 不同：这两个**只读/只写本地文件**，不经过 viz 服务；
    # 真正的搬移由 brain 在主循环里执行（brain 是这两个 md 的唯一写者）。
    def _board_paths(self):
        root = Path(__file__).parent
        _p = persona_mem_paths(read_cfg_persona()[1], root)   # 读不到字段则回落旧硬编码
        return {
            "memory": _p["memory"], "impression": _p["impression"],
            "req": root.parent / "api_brain" / ".board_request.json",
            "resp": root.parent / "api_brain" / ".board_response.json",
        }

    def _board_split_sections(self, text):
        """按 '## ' 切块 → [(title, [lines])]，与 brain.parse_memory_blocks 同思路。"""
        lines = text.splitlines()
        blocks, cur_t, cur_b = [], None, []
        for l in lines:
            if l.startswith("## "):
                if cur_t is not None:
                    blocks.append((cur_t, cur_b))
                cur_t, cur_b = l[3:].strip(), []
            elif cur_t is not None:
                cur_b.append(l)
        if cur_t is not None:
            blocks.append((cur_t, cur_b))
        return blocks

    def mem_board(self):
        """面板第五页只读拉取：默契候选区全部条目 + 印象卡待固化区条目 + 最近一次响应。"""
        try:
            paths = self._board_paths()
            habits = []
            if paths["memory"].exists():
                txt = paths["memory"].read_text(encoding="utf-8", errors="ignore")
                blocks = self._board_split_sections(txt)
                cand = next((b for t, b in blocks if "默契候选" in t), [])
                for l in cand:
                    if not l.startswith("- "):
                        continue
                    fixed = l.startswith("- [待固化]")
                    habits.append({"text": l[2:], "fixed": fixed})
            impressions = []
            if paths["impression"].exists():
                txt = paths["impression"].read_text(encoding="utf-8", errors="ignore")
                blocks = self._board_split_sections(txt)
                pend = next((b for t, b in blocks if t.startswith("待固化")), [])
                for l in pend:
                    if l.startswith("- "):
                        impressions.append({"text": l[2:], "fixed": True})
            last = None
            report_ts = None
            if paths["resp"].exists():
                try:
                    last = json.loads(paths["resp"].read_text(encoding="utf-8-sig"))
                    report_ts = datetime.fromtimestamp(paths["resp"].stat().st_mtime).isoformat(timespec="seconds")
                except Exception:
                    last, report_ts = None, None
            return {
                "habits": habits,
                "impressions": impressions,
                "report_ts": report_ts,
                "last": last,
            }
        except Exception as ex:
            return {"error": str(ex)}

    def mem_board_apply(self, ops):
        """写 .board_request.json（brain 唯一写者，本 RPC 只入队，不真搬移）。"""
        try:
            if not isinstance(ops, list):
                return {"error": "ops 必须是数组"}
            clean = []
            for op in ops:
                if not isinstance(op, dict):
                    continue
                kind = str(op.get("op") or "").strip()
                key = str(op.get("key") or "").strip()
                if not kind or not key:
                    continue
                clean.append({"op": kind, "key": key, "by": "用户"})
            if not clean:
                return {"error": "ops 为空或全部无效"}
            paths = self._board_paths()
            # 防丢单：旧 req 里未消费的 pending ops（ops 非空 = brain 还没处理）合并到前面
            old = {}
            if paths["req"].exists():
                try:
                    old = json.loads(paths["req"].read_text(encoding="utf-8-sig"))
                except Exception:
                    old = {}
            pending = old.get("ops") if isinstance(old, dict) else None
            if not isinstance(pending, list):
                pending = []
            merged = [o for o in pending if isinstance(o, dict) and o.get("key")] + clean
            payload = {"ts": datetime.now().isoformat(timespec="seconds"), "ops": merged}
            atomic_write_text(paths["req"], json.dumps(payload, ensure_ascii=False, indent=2))
            return {"ok": True, "queued": len(clean), "merged_pending": len(merged) - len(clean)}
        except Exception as ex:
            return {"error": str(ex)}

    # ---- 插件表（界面插件化 · 地基）----
    def get_plugins(self):
        """插件表（前端启动拉一次）"""
        return {"ok": True, "plugins": get_plugins()}

    def set_plugin_enabled(self, plugin_id, enabled):
        """改插件开关（读改写 + atomic_write_text）"""
        return set_plugin_enabled(plugin_id, enabled)

    def set_plugin_order(self, order):
        """写回插件顺序（面板拖拽）"""
        return set_plugin_order(order)

    def get_plugin_config(self, plugin_id):
        """读插件配置（与默认深合并补键）"""
        return get_plugin_config(plugin_id)

    def set_plugin_config(self, plugin_id, config):
        """写插件配置（dict，≤200KB；读改写 + 备份 + 原子写）"""
        return set_plugin_config(plugin_id, config)

    def save_plugin_asset(self, plugin_id, name, data_b64, old_name=None):
        """插件素材落盘（图片 base64 → 该插件 assets 目录，可顺带删旧图）"""
        return save_plugin_asset(plugin_id, name, data_b64, old_name)

    def get_plugin_states(self):
        """插件三态灯判据（只探测，不启动）"""
        return {"ok": True, "states": get_plugin_states()}

    # ---- 大脑参数面板（2026-09-18 方案）----
    def get_params(self):
        """返回 brain_config + 当前 provider + providers 清单（面板渲染用）"""
        try:
            cfg = json.loads(BRAIN_CONFIG.read_text(encoding="utf-8"))
            pn = cfg.get("provider", "deepseek")
            pf = BRAIN_PROVIDERS / (pn + ".json")
            prov = json.loads(pf.read_text(encoding="utf-8")) if pf.exists() else {}
            providers = []
            for f in sorted(BRAIN_PROVIDERS.glob("*.json")):
                if f.name.startswith("_"):
                    continue
                try:
                    providers.append(json.loads(f.read_text(encoding="utf-8")).get("name", f.stem))
                except Exception:
                    providers.append(f.stem)
            return {"ok": True, "cfg": cfg, "provider": prov, "providers": providers}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def set_params(self, payload):
        """保存：payload = {cfg:{...}, provider:{...}}，只改白名单键，写前备份"""
        try:
            payload = payload or {}
            nc = payload.get("cfg") or {}
            np = payload.get("provider") or {}
            cfg = _brain_cfg_raw(expand=False)  # 写回保留 {ROOT} 占位，保证可搬迁
            old_voice_enabled = bool((cfg.get("voice") or {}).get("enabled"))  # 语音随窗启停：记下保存前开关
            for k in PARAM_CFG_KEYS:
                if k in nc:
                    cfg[k] = nc[k]
            # 语音段（阶段4）：只改白名单键，浅合并，不覆盖 tts_url/state_file/_note 等
            if "voice" in nc and isinstance(nc.get("voice"), dict):
                nv = nc["voice"] or {}
                v = dict(cfg.get("voice") or {})
                for k in PARAM_VOICE_KEYS:
                    if k in nv:
                        v[k] = nv[k]
                cfg["voice"] = v
            _param_backup(BRAIN_CONFIG)
            atomic_write_text(BRAIN_CONFIG, json.dumps(cfg, ensure_ascii=False, indent=2))
            # 语音随窗启停（待办6 / 回修单 P3）：enabled false→true 那一刻，异步拉起（不阻塞 Web 响应）。
            # ⛔ 必须在落盘【之后】：ensure_tts() 第①步会重读磁盘的 voice.enabled，
            # 若在落盘前拉起，线程读到的还是旧 false ⇒ 记「闸门关」跳过 ⇒ 永不拉起（竞态）。
            if bool((cfg.get("voice") or {}).get("enabled")) and not old_voice_enabled:
                threading.Thread(target=ensure_tts, daemon=True).start()
            # 语音随窗启停（2026-10-11 补）：enabled true→false 那一刻，异步停服务（释放显存，不阻塞 Web 响应）。
            if old_voice_enabled and not bool((cfg.get("voice") or {}).get("enabled")):
                threading.Thread(target=stop_tts, daemon=True).start()
            pn = cfg.get("provider", "deepseek")
            pf = BRAIN_PROVIDERS / (pn + ".json")
            prov = json.loads(pf.read_text(encoding="utf-8")) if pf.exists() else {}
            for k in PARAM_PROV_KEYS:
                if k in np:
                    prov[k] = np[k]
            _param_backup(pf)
            atomic_write_text(pf, json.dumps(prov, ensure_ascii=False, indent=2))
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def get_brain_status(self):
        """读 .brain_status.json（「当前生效」区数据源）；无状态文件返回 None"""
        try:
            st = json.loads(BRAIN_STATUS.read_text(encoding="utf-8"))
            return {"ok": True, "status": st}
        except Exception:
            return {"ok": True, "status": None}

    def get_voice_state(self):
        """读语音闸门运行态 voice_state.json（上次语音时间 + 当日计数）。设置页「语音」显示用。"""
        try:
            cfg = json.loads(BRAIN_CONFIG.read_text(encoding="utf-8"))
            sf = ((cfg.get("voice") or {}).get("state_file")) or "voice_state.json"
            p = Path(sf)
            if not p.is_absolute():
                p = BRAIN_CONFIG.parent / p
            if not p.exists():
                return {"ok": True, "state": None, "svc": _tts_state()}
            st = json.loads(p.read_text(encoding="utf-8"))
            return {"ok": True, "state": st if isinstance(st, dict) else None, "svc": _tts_state()}
        except Exception as e:
            return {"ok": False, "error": str(e), "svc": _tts_state()}

    def restore_backup(self, kind):
        """恢复上次备份：kind = "cfg" | "provider"（面板「恢复上次」）"""
        try:
            if kind == "cfg":
                path = BRAIN_CONFIG
            elif kind == "provider":
                cfg = json.loads(BRAIN_CONFIG.read_text(encoding="utf-8"))
                path = BRAIN_PROVIDERS / (cfg.get("provider", "deepseek") + ".json")
            else:
                return {"ok": False, "error": "未知类型"}
            baks = sorted(path.parent.glob(path.name + ".bak-*"), key=lambda p: p.name, reverse=True)
            if not baks:
                return {"ok": False, "error": "没有可用备份"}
            atomic_write_text(path, baks[0].read_text(encoding="utf-8"))
            return {"ok": True, "backup": baks[0].name}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # ---- 穿越模式（阶段3）：写/读 .ui_state.json + 窗口标题 ----
    def _ui_state_path(self):
        """.ui_state.json 位置 = brain_config.json 的 bridge_dir（唯一来源），fallback NAP_CAT_DIR。"""
        try:
            cfg = _brain_cfg_raw(expand=True)
            bd = str(cfg.get("bridge_dir") or "").strip()
            if bd:
                return Path(bd) / ".ui_state.json"
        except Exception:
            _log_write("[_ui_state_path] 静默异常: %r" % (sys.exc_info()[1],))
        return NAP_CAT_DIR / ".ui_state.json"

    def set_ui_mode(self, mode):
        """写 .ui_state.json（brain 侧 read_ui_mode 唯一来源）。mode ∈ online/sim_face/sim_phone。
        成功后同步档案分流 + 触发消息列表按新世界重载。
        2026-09-25 守卫（交办单 §4.6 方向 B）：两界 QQ 链路在跑（bridge_on = .bridge.lock 进程判据）时
        拒绝切穿越线（sim_face/sim_phone）——穿越线里 QQ 上线会穿帮；
        一界只在切线下见面（sim_face）时拒绝，切回线上（sim_phone）放行。
        前端 #hcwarp 只是提示，这里才是真挡（手机端 /api/ui_mode 同样可改 mode）。"""
        _wmode, _allowed, _dflt = _world_policy()
        if str(mode) not in _allowed:
            return False
        # 两界：QQ 链路在跑时拒绝切穿越线（`online` 才和 QQ 兼容）；
        # 一界：只有线下见面（sim_face）和 QQ 互斥；sim_phone=线上手机聊天，本来就兼容 QQ。
        if _wmode == "one":
            _blocked = (str(mode) == "sim_face")
        else:
            _blocked = (str(mode) in ("sim_face", "sim_phone"))
        if _blocked and self._app.bridge_on:
            return False
        try:
            p = self._ui_state_path()
            if not p.parent.exists():
                return False
            atomic_write_text(p, json.dumps(
                {"mode": str(mode), "updated_at": datetime.now().isoformat(timespec="seconds"),
                 "writer": "pc"},   # PC 主动保存的世界：重开窗口时不因 TTL 过期丢回线上
                ensure_ascii=False))
            changed = _cur_mode != str(mode)
            _set_mode_global(mode)
            if changed:   # 只在世界真正变化时重载历史；心跳/回前台重复 set_ui_mode 只保活文件，不刷新面板
                self._app.post(self._app._reload_after_mode_switch)
            return True
        except Exception:
            return False

    def get_ui_mode(self):
        """读当前 mode（前端启动恢复走这里）。直接委托模块函数（单一来源）：
        缺失/非法/超时(120s)/未来戳 → 'online'；writer=='pc'（PC 主动保存）永按 mode 恢复——
        否则完全关闭后重开（超过 TTL）前端会误回默认态，窗口世界 UI 与 Python 侧不一致。"""
        return _read_ui_state_mode()

    # ---- QQ 链路面板（2026-09-25）：状态 / 启停 / 投递目标 / 管理后台 ----
    # 2026-10-17 双入口（S6）：大号走 NapCat、小号走 QQBot 官方 API。两条互斥（共用 3002 +
    # .bridge.lock），由 runtime/start_*_chain.py 保证；面板这侧只负责「看清 state」+「别起错」。
    def _qq_block_reason(self, mode=None, wmode=None):
        """当前界面态是否与 QQ 链路互斥；返回阻塞原因（空串=允许启动/切换）。
        两界：online 才允许 QQ，sim_face/sim_phone（穿越线/那边）拦截；
        一界：线上（sim_phone，手机聊天）允许 QQ；只有线下见面（sim_face）拦截。"""
        _wm = wmode if wmode in ("one", "two") else _world_policy()[0]
        _m = str(mode if mode is not None else _read_ui_state_mode())
        if _wm == "one":
            if _m == "sim_face":
                return ("线下见面时不能开 QQ：QQ 消息会按「线上聊天」处理，角色会以为你们不在一处，"
                        "和面对面的场景对不上（会穿帮）。请先在界面切回「线上」再启动 QQ。")
            return ""
        if _m in ("sim_face", "sim_phone"):
            return ("在穿越线/那边时不能开 QQ：QQ 消息会按线上状态处理，角色会以为你不在身边，"
                    "和当前场景对不上（会穿帮）。请先在界面回到「这边」再启动 QQ。")
        return ""

    def qq_status(self):
        """QQ 链路面板状态（判据全部复用现成，单一真相源）：
        bridge = _query_components() 的 .bridge.lock PID 判据（同窗口状态循环）；进程灯 = 一次枚举。
        nap_logged = 3002 是否在 LISTEN。⚠️ 它的语义**随线不同**（2026-10-17 双入口）：
            大号：3002 是 NapCat 的 OneBot WS，**登录成功后才监听** ⇒「QQ 真的在线」的唯一判据；
            小号：3002 是官方桥自己起的空 listener（换来 brain 零改动，见 qq_bridge_v2.py:1072）
                  ⇒ **在听 ≠ 已连上官方**，只说明桥起来了。
            ⇒ 桥「在线」这一盏按线给不同的 on 值（见 conn_on），别把两套语义混成一个布尔。
            ⚠️ bridge 进程在跑 ≠ 大号已登录（它起手就写 .bridge.lock，连不上 3002 只无限重连、永不退出；
               实测曾与 NapCat 断开 1h47m 而灯仍绿）⇒ 大号收码、灯变绿都必须看 nap_logged。
               反向坑见 _bridge_lock_alive 的注释（拿 3002 判 bridge 也曾假阳性）。
        lane = .qq_lane_state.json 的 active（'napcat' / 'bot' / None）—— 面板据此决定显示哪条线。
        投递目标：bridge 在线 ⇒ QQ 链；否则 ⇒ 本机窗口（sim 窗口接管）。"""
        try:
            _, bridge_on = _query_components()
            mode = _read_ui_state_mode()
            procs = _query_qq_procs()
            lane = _read_lane_state()
            listening = _port_listening(NAPCAT_WS_PORT) is True
            bot = (lane == "bot")
            # conn_on：这一盏「已连上」到底要不要亮 —— 大号看 3002 登录态，小号看桥活着
            conn_on = bool(bridge_on) and (True if bot else listening)
            _wmode = _world_policy()[0]
            _block_reason = self._qq_block_reason(mode, _wmode)
            return {
                "ok": True,
                "lane": lane,                       # 'napcat' | 'bot' | None（None = 未知，按大号显示）
                "lane_label": {"napcat": "大号（NapCat）", "bot": "小号（QQBot 官方）"}.get(lane, "未知"),
                "qq": procs["qq"],
                "nap": procs["nap"],
                "bridge": bool(bridge_on),
                "conn": conn_on,                    # ⭐ 面板「桥在线」灯的唯一判据（按线区分语义）
                "nap_logged": listening,            # 原义保留：3002 在听（大号=已登录 / 小号=桥在听）
                "watchdog": procs["watchdog"],
                "mode": mode,
                "world_mode": _wmode,               # 'one' 同一个世界 / 'two' 两个世界
                "qq_blocked": bool(_block_reason),  # 适配世界形态后的 QQ 互斥态（一界只拦线下）
                "block_reason": _block_reason,      # 给用户看的「为什么线下/那边不让开 QQ」
                "in_sim": bool(_block_reason),      # 旧字段兼容：现在等同于 qq_blocked，不再等于「所有 sim」
                "target": "QQ 链" if bridge_on else "本机窗口",
                "agg_window": _qq_agg_window(),    # 桥消息聚合等待（秒）；两条 QQ 线共用，写入口 qq_set_agg
            }
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def qq_start(self, lane=None):
        """启动 QQ 链路：异步跑对应启停器（内部 35s 级等待，立刻返回"已开始"，前端轮询看结果）。
        lane: 'napcat'（大号，默认）/ 'bot'（小号官方）；非法值 → 拒绝（⛔ 不猜默认）。
        后端守卫（§4.6 方向 A）：重读 mode，与 QQ 互斥的态拒绝（两界=sim_face/sim_phone；一界=仅线下 sim_face）—— 前端禁用只是提示，这里才是真挡。
        双入口守卫（2026-10-17）：**任一条线的桥在跑就拒绝** —— 两条共用 3002 + .bridge.lock，
        重复起只会撞锁；要换线请先停。"""
        if lane is None:
            lane = "napcat"                  # 兼容旧调用（前端不传参时的历史默认＝大号）
        if str(lane) not in LANE_HINTS:
            return {"ok": False, "error": "未知的线：%r（只接受 napcat / bot）" % (lane,)}
        if self._app.bridge_on:
            return {"ok": False, "error": "QQ 链路已在运行（bridge 在线），无需重复启动；换线请先停止"}
        _wmode = _world_policy()[0]
        _block_reason = self._qq_block_reason(wmode=_wmode)
        if _block_reason:
            return {"ok": False, "error": _block_reason}
        name = "start_napcat_chain.py" if lane == "napcat" else "start_bot_chain.py"
        chain = Path(__file__).resolve().parent / "runtime" / name
        if not chain.exists():
            return {"ok": False, "error": "找不到 %s" % name}
        def _run():
            try:
                subprocess.run([str(PYTHONW), str(chain)],
                               cwd=str(chain.parent),
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except Exception as _e:      # 2026-09-26 修：原为 PYW（本文件未定义）→ 静默失败
                _log_qq_chain_err("run %s: %r" % (chain.name, _e))
        threading.Thread(target=_run, daemon=True).start()
        return {"ok": True, "started": True, "lane": lane}

    def qq_stop(self):
        """停止 QQ 链路：异步跑 stop_qq_chain.py（立刻返回"已开始停止"）。
        2026-10-17 双入口：stop_qq_chain.py 的判据已改成「两条线的桥都停」⇒ 这里不分线，
        一键停干净（含 watchdog / NapCat / QQ 客户端），不读 state 只停一条（回修单第 2 单 R3 定法）。"""
        chain = Path(__file__).resolve().parent / "runtime" / "stop_qq_chain.py"
        if not chain.exists():
            return {"ok": False, "error": "找不到 stop_qq_chain.py"}
        def _run():
            try:
                subprocess.run([str(PYTHONW), str(chain)],
                               cwd=str(chain.parent),
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except Exception as _e:      # 2026-09-26 修：原为 PYW（本文件未定义）→ 静默失败
                _log_qq_chain_err("run %s: %r" % (chain.name, _e))
        threading.Thread(target=_run, daemon=True).start()
        return {"ok": True, "started": True}

    def open_qq_admin(self):
        """打开完整管理后台 api_brain_gui.pyw（QQ 链路启停/参数的完整版）。"""
        try:
            exe = Path(__file__).resolve().parent.parent / "python311" / "pythonw.exe"
            gui = Path(__file__).resolve().parent.parent / "api_brain" / "api_brain_gui.pyw"
            if not gui.exists():
                return {"ok": False, "error": "找不到 api_brain_gui.pyw"}
            subprocess.Popen([str(exe), str(gui)],
                             cwd=str(gui.parent),
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def qq_qr(self):
        """取当前登录二维码（供面板实时显示）。纯读文件，不启动任何进程。
        注意：日志里中文是 GBK 字节，别用中文标签匹配 —— 只匹配 URL 本身。
        返回 {ok, url, ts}；url 空 = 暂时没有二维码；ts = 该码生成时刻(epoch 秒)。"""
        try:
            log = NAP_CAT_DIR / "napcat_direct.log"
            png = NAP_CAT_DIR / "cache" / "qrcode.png"
            ts = png.stat().st_mtime if png.exists() else 0
            url = ""
            if log.exists():
                with open(log, "rb") as f:                 # 只读尾部 16KB，别整文件读
                    try:
                        f.seek(-16384, 2)
                    except OSError:
                        f.seek(0)
                    tail = f.read().decode("utf-8", "replace")
                hits = re.findall(r"https://txz\.qq\.com/p\?k=\S+", tail)
                if hits:
                    url = hits[-1]
            return {"ok": True, "url": url, "ts": ts}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def qq_set_agg(self, sec):
        """设置 QQ 桥「消息聚合等待」秒数（QQ 链路面板档位按钮 → 这里写盘）。
        写 brain_config.json → qq_aggregate.window_seconds（保留 {ROOT} 占位，写前备份）。
        大号/小号两条 QQ 线共用这一份；桥侧 aggregate_window_seconds() 按 mtime 热读 ⇒
        保存即对下一条消息生效，不用重启 bridge。只接受 QQ_AGG_MIN~QQ_AGG_MAX 的整数秒。"""
        try:
            v = float(sec)
        except Exception:
            return {"ok": False, "error": "非法秒数：%r" % (sec,)}
        if not v.is_integer() or not (QQ_AGG_MIN <= v <= QQ_AGG_MAX):
            return {"ok": False, "error": "秒数需为 %d–%d 的整数" % (QQ_AGG_MIN, QQ_AGG_MAX)}
        try:
            cfg = _brain_cfg_raw(expand=False)          # 写回保留 {ROOT} 占位，保证可搬迁
            agg = dict(cfg.get("qq_aggregate") or {})
            agg["window_seconds"] = int(v)
            cfg["qq_aggregate"] = agg
            _param_backup(BRAIN_CONFIG)
            atomic_write_text(BRAIN_CONFIG, json.dumps(cfg, ensure_ascii=False, indent=2))
            return {"ok": True, "agg_window": int(v)}
        except Exception as e:
            return {"ok": False, "error": str(e)}


    def set_window_title(self, title):
        """穿越时改窗口标题（pywebview window.title 直接赋值，与 _notify_arrival 同机制）。"""
        try:
            self._app.window.title = str(title)
            return True
        except Exception:
            return False


def _log_qq_chain_err(msg):
    """QQ 链路启停失败落盘（pythonw 下 print 不可见）。"""
    try:
        p = Path(__file__).resolve().parent / "qq_chain_err.log"
        with open(p, "a", encoding="utf-8") as f:
            f.write("[%s] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 单实例保护（Windows 命名 Mutex，原样）
# ---------------------------------------------------------------------------
SIM_MUTEX_NAME = os.environ.get("AC_UI_MUTEX") or "Local\\AICompanion_SimChat_SingleInstance_v1"
ERROR_ALREADY_EXISTS = 183


def _acquire_single_instance():
    """创建进程级命名互斥量，返回 (handle, already_running)。"""
    if not _WIN:              # 非 Windows：命名互斥体是 Win32 专属，不做单实例保护
        return None, False
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        h = k32.CreateMutexW(None, False, SIM_MUTEX_NAME)
        return h, (ctypes.get_last_error() == ERROR_ALREADY_EXISTS)
    except Exception:
        return None, False


def _activate_existing_window():
    """把已在运行的对话窗口唤到前台（第二个实例是用户双击的进程，有前台激活权）。
    匹配三种主窗口标题（在线/穿越/有未读），不误碰提示框、失败弹窗；
    最小化则先 SW_RESTORE 还原再置前。返回是否找到窗口。"""
    if not _WIN:              # 非 Windows：无 EnumWindows/SetForegroundWindow，跳过
        return False
    try:
        user32 = ctypes.windll.user32
        PFN = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        found = []

        def _cb(hwnd, _lparam):
            ln = user32.GetWindowTextLengthW(hwnd)
            if ln <= 0:
                return True
            buf = ctypes.create_unicode_buffer(ln + 1)
            user32.GetWindowTextW(hwnd, buf, ln + 1)
            # 主窗口标题：线上 "<角色名>" / 那边 "<角色名> · 在那边" / 有未读时 "<角色名>：预览…（N 条）"
            # 2026-09-20 修：未读标题原先不匹配 → 有未读时双击快捷方式会被判成"没窗口在跑"，开出第二个窗口。
            if buf.value in (BASE_TITLE, BASE_TITLE + " · 在那边") or buf.value.startswith(BASE_TITLE + "："):
                found.append(hwnd)
            return True

        user32.EnumWindows(PFN(_cb), 0)
        if not found:
            return False
        hwnd = found[0]
        user32.ShowWindow(hwnd, 9)            # SW_RESTORE：最小化则还原
        # 组合拳：TOPMOST 强制到顶再还原（不钉死），绕过前台锁
        SWP_NOMOVE = 0x0002; SWP_NOSIZE = 0x0001
        user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE)      # HWND_TOPMOST
        user32.SetWindowPos(hwnd, -2, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE)      # HWND_NOTOPMOST
        # AttachThreadInput：附加到当前前台线程输入队列，让 SetForegroundWindow 合法
        try:
            fg = user32.GetForegroundWindow()
            fg_tid = user32.GetWindowThreadProcessId(fg, None)
            cur_tid = ctypes.windll.kernel32.GetCurrentThreadId()
            if fg_tid and fg_tid != cur_tid:
                user32.AttachThreadInput(cur_tid, fg_tid, True)
                user32.SetForegroundWindow(hwnd)
                user32.BringWindowToTop(hwnd)
                user32.AttachThreadInput(cur_tid, fg_tid, False)
        except Exception:
            _log_write("[_activate_existing_window] 静默异常: %r" % (sys.exc_info()[1],))
        user32.SetForegroundWindow(hwnd)
        user32.BringWindowToTop(hwnd)
        return True
    except Exception:
        return False


def _msgbox(text, title, flags=0x40):
    """弹窗单点：Windows 走原生 MessageBoxW（无控制台也能弹，pythonw 下唯一可靠）；
    非 Windows 退回 tkinter.messagebox（标准库），两者都不可用就只写日志。"""
    if _WIN:
        ctypes.windll.user32.MessageBoxW(0, text, title, flags)
        return
    try:
        import tkinter as tk
        from tkinter import messagebox as _mb
        root = tk.Tk()
        root.withdraw()
        try:
            if flags == 0x10:
                _mb.showerror(title, text)
            else:
                _mb.showinfo(title, text)
        finally:
            root.destroy()
    except Exception:
        _log_write("[_msgbox] %s: %s" % (title, str(text).replace("\n", " ")))


def _already_running_dialog():
    """pythonw 无控制台：用原生 MessageBox 提示（不依赖 Tk 初始化）。"""
    try:
        _msgbox(
            "对话窗口已经在运行了，请勿重复打开。",
            "模拟对话", 0x40)   # MB_ICONINFORMATION
    except Exception:
        _log_write("[_already_running_dialog] 静默异常: %r" % (sys.exc_info()[1],))


def _fatal(msg):
    try:
        _msgbox(msg, "启动失败", 0x10)
    except Exception:
        _log_write("[_fatal] 静默异常: %r" % (sys.exc_info()[1],))


def main():
    _mutex_handle, already = _acquire_single_instance()
    if already:
        # 重复双击：把已有窗口唤到前台（找不到窗口再提示）
        if not _activate_existing_window():
            _already_running_dialog()
        return
    if webview is None:
        _fatal("pywebview 未安装或加载失败。\n\n"
               "安装：..\\python311\\python.exe -m pip install pywebview\n"
               "或改用兜底方式：双击 桌面预览\\打开预览.bat（纯预览，无 Python 桥）。")
        return

    win_state = load_win_state()
    if _WIN:
        try:
            sw = ctypes.windll.user32.GetSystemMetrics(0)
            sh = ctypes.windll.user32.GetSystemMetrics(1)
        except Exception:
            sw, sh = 1280, 800
    else:
        sw, sh = _screen_size_fallback()
    # 默认就开紧凑小窗（560x680，与最小尺寸一致）：之前默认 1180 宽太宽太丑；
    # 用户手动拖大/挪位置后会存进 .sim_window.json，下次按存下来的来。
    w, h = 560, 680
    if sw - 40 < w:
        w = max(420, sw - 40)
    if sh - 90 < h:
        h = max(560, sh - 90)
    x = y = None
    geo = _geo_visible_and_fit(win_state.get("geo"), 560, 620)
    if geo:
        m = re.match(r"^(\d+)x(\d+)\+(-?\d+)\+(-?\d+)$", geo)
        if m:
            w = min(1180, max(560, int(m.group(1))))
            h = min(800, max(620, int(m.group(2))))
            x, y = int(m.group(3)), int(m.group(4))
            if w + x > sw - 8:
                x = max(0, sw - w - 8)
            if h + y > sh - 8:
                y = max(0, sh - h - 8)

    app = SimChatWebApp()
    threading.Thread(target=app.sync_loop, daemon=True).start()  # 双端实时同步：显示手机端消息
    threading.Thread(target=_auto_start_brain, daemon=True).start()  # 窗口启动自动带 brain
    threading.Thread(target=_auto_start_tts_delayed, daemon=True).start()  # 语音随窗启停：开窗后延迟拉起 TTS
    if load_win_state().get("mobile"):
        _start_mobile()          # 手机端开关开着：窗口启动自动拉起服务
    kw = dict(
        title=BASE_TITLE,
        url=UI_INDEX.as_uri(),
        # 中文路径必须 as_uri（file:// 加 query 会让 WebView2 报 ERR_FILE_NOT_FOUND）
        js_api=Api(app),
        width=w, height=h,
        min_size=(560, 680),   # 2026-09-25 拉高：人物卡内容（头像+5按钮≈620px）矮窗会被裁，680 保底可全显
        frameless=True,
        resizable=True,
        background_color="#15161a",
        easy_drag=False,
    )
    # 2026-11-09：应用图标（07 断点，多尺寸 app.ico）。
    # 本 pywebview 版本的 create_window 不接受 icon= 参数（会抛 unexpected keyword argument），
    # 图标须经 webview.start(icon=...) 写入全局 _state['icon']，winforms 后端在 create_window 时读取。
    app_ico = str(Path(__file__).resolve().parent / "assets" / "app.ico")
    if _WIN:
        # 任务栏按钮按 AppUserModelID 归组：不设则 pythonw 拉起的进程被并进 pythonw.exe 一组，
        # 按钮上还是 Python 图标 —— Form.Icon 只管窗口/titlebar，管不到任务栏归组。
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                os.environ.get("AC_APP_USER_MODEL_ID") or "AICompanion.SimChat")
        except Exception:
            _log_write("[main] 静默异常: %r" % (sys.exc_info()[1],))
    if x is not None:
        kw["x"], kw["y"] = x, y
    try:
        window = webview.create_window(**kw)
    except Exception as e:
        _fatal("创建窗口失败：%s\n\n"
               "请确认系统装有 WebView2 运行时（Edge 自带）。"
               "也可改用兜底方式：双击 桌面预览\\打开预览.bat。" % e)
        return
    app.window = window
    # 2026-10-13（关窗秒关）：写会话代际号 —— 收尾进程据此判断「窗口是否已被重开」。
    # 旧收尾进程跑完会核验 pid == 本进程 pid，不等就 abort（别把新窗口拉起的服务停掉）。
    try:
        # 模块顶部已 import os；这里不要再局部 import，否则整个 main() 里的 os 会被当成未赋值局部变量
        # （2026-12-28 修：此前导致 main 里 AUMID 那段报 UnboundLocalError「不能访问局部变量 os」）。
        atomic_write_text(SIM_SESSION, json.dumps(
            {"pid": os.getpid(),
             "started_at": datetime.now().isoformat(timespec="seconds")},
            ensure_ascii=False))
    except Exception:
        _log_write("[main] 静默异常: %r" % (sys.exc_info()[1],))
    try:
        window.events.closing += app.on_closing
    except Exception:
        _log_write("[main] 静默异常: %r" % (sys.exc_info()[1],))
    try:
        webview.start(private_mode=True, icon=app_ico)
        # private_mode=WebView2 InPrivate：无持久缓存，重启必拉最新前端
        # （窗口不依赖 localStorage，设置/草稿全走 Python 侧持久化，无副作用）
    except Exception as e:
        _fatal("WebView 启动失败：%s" % e)




# ---- 老数据防御：seq 可能非数字（历史档里有 'test0001'）⇒ 容错解析，绝不抛 ----
def _seq_int(v):
    try:
        return int(v or 0)
    except Exception:
        return 0


# ---------------------------------------------------------------------------
# 关窗秒关（2026-10-13 · 工程文档\关窗秒关-20261013）
# 前台只写 .stop_request + 派发脱离父进程的收尾进程，立即销毁窗口（<0.200 s）；
# 手机端 / QQ链 / TTS 由 runtime\offline_shutdown.py 在后台静默停掉。
# 新函数刻意放文件末尾：前面所有顶层 def 行号不漂，PROJECT_MAP.md 表受影响最小。
# ---------------------------------------------------------------------------
def _spawn_offline_shutdown():
    """起一个脱离父进程的收尾进程（窗口销毁后它继续跑完停机）。返回是否派发成功。"""
    script = Path(__file__).resolve().parent / "runtime" / "offline_shutdown.py"
    if not script.exists():
        return False
    import os                          # ⚠️ 模块级没有 import os（详见 1328/2417 惯例）
    DETACHED_PROCESS = 0x00000008      # 父进程退出后仍存活（关键；⛔ 不许用线程代替）
    subprocess.Popen(
        [str(PYTHONW), str(script), str(os.getpid())],
        cwd=str(script.parent),
        creationflags=DETACHED_PROCESS | getattr(subprocess, "CREATE_NO_WINDOW", 0),
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        close_fds=True)
    return True


def _wait_offline_done(timeout=20.0):
    """窗口侧刹车：上一轮收尾进程还在跑时，等它把 .offline_pending.json 删掉再继续。
    ⛔ 绝不抛异常、绝不无限等；到 timeout 或文件消失即返回。
    残留该文件的后果：每次开窗都进 20 s 刹车 ⇒ 收尾进程必须 try/finally 删它。"""
    try:
        t0 = time.perf_counter()
        while True:
            try:
                if not OFFLINE_PENDING.exists():
                    return True
            except Exception:
                return True
            if time.perf_counter() - t0 >= timeout:
                _log_write("[_wait_offline_done] 超时 %.1fs，仍存在 .offline_pending.json，放行" % timeout)
                return False
            time.sleep(0.3)
    except Exception:
        return True

if __name__ == "__main__":
    try:
        main()
    except Exception:
        _log_exc(*sys.exc_info())
        try:
            _msgbox(
                "启动失败：%s\n\n详情见日志：%s" % (sys.exc_info()[1], LOG_FILE),
                "启动失败", 0x10)
        except Exception:
            _log_write("[module] 静默异常: %r" % (sys.exc_info()[1],))


