# -*- coding: utf-8 -*-
"""手机端 Web 聊天服务
手机连同一局域网 WiFi，浏览器访问 http://<电脑IP>:19078/ 即可聊天。
直接调用 brain.py 函数（不走 IPC 文件），与 brain.py 零冲突。
对话历史与 QQ 共用同一 jsonl，保证跨端连续。
启动：桌面 sim 面板「手机端」开关（sim_chat_web.pyw）或 ..\python311\python.exe web_chat_server.py
"""
import hashlib
import hmac
import itertools
import json
import logging
import os
import secrets
import socket
import sys
import threading
import time
from datetime import datetime
from email.utils import formatdate
from http.server import HTTPServer, ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse, unquote, quote

BASE = Path(__file__).resolve().parent
LOG_FILE = BASE / "mobile_server.log"
_log = logging.getLogger("mobile_server")
try:
    from logging.handlers import RotatingFileHandler
    _h = RotatingFileHandler(str(LOG_FILE), maxBytes=1_000_000, backupCount=2,
                             encoding="utf-8")
    _h.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
    _log.addHandler(_h)
    _log.setLevel(logging.INFO)
except Exception:
    _log.setLevel(logging.INFO)
    _log.addHandler(logging.NullHandler())
# brain.py / memory_network.py 仍在 api_brain（本文件 2026-09-16 移至 companion-ui 目录）
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "api_brain"))
sys.path.insert(0, str(BASE))

import brain
import guide_ai
from _shared_serialize import (
    NICK_ME, NICK_AI, PANEL_FACES, build_history_items,
    HistMutex, gen_seq,
    persona_gender_code, default_avatar_rel,   # 默认头像按角色性别选女版/男版剪影
    subst_time_placeholders,   # 人物卡副标题里的 {{年龄}}/{{年级}} 等时间线占位符
)

# ============================================================
# 配置（从 brain_config.json 加载，与 brain.py 共用）
# ============================================================
cfg, _, persona = brain.load_config()
PERSONA_DIR = persona.get("dir", str(Path(__file__).resolve().parent / "人格"))


def _resolve_user_id(_cfg):
    """user.qq_id → str（文件名用）；缺失/非法 → "10000"（历史文件名不变，旧数据照读）。"""
    try:
        _user = _cfg.get("user") if isinstance(_cfg.get("user"), dict) else {}
        _uid = _user.get("qq_id")
        return str(int(_uid)) if _uid else "10000"
    except Exception:
        return "10000"


USER_ID = _resolve_user_id(cfg)
def _ava_rel_path():
    """ui/avatar/<角色名>_avatar.png 存在则返回相对路径；
    否则按角色性别给默认头像（女版/男版剪影），再否则空串。（开源解耦 W4）"""
    try:
        _av = Path(__file__).resolve().parent / "ui" / "avatar"
        _name = str((persona or {}).get("name") or "小满")
        _p = _av / ("%s_avatar.png" % _name)
        if _p.exists():
            return "avatar/%s_avatar.png" % _name
        return default_avatar_rel(persona_gender_code(persona), _av)
    except Exception:
        return ""

def _profile_line():
    """人物卡副标题：取角色自己的 identity_line（去掉开头「你是<角色名>，」）；空 → 空串。
    {{年龄}}/{{年级}}/{{在一起}} 等时间线占位符按 time_anchors.json 当轮值替换后再显示。"""
    try:
        s = str((persona or {}).get("identity_line") or "").strip()
        nm = str((persona or {}).get("name") or "").strip()
        if nm:
            for pre in (f"你是{nm}，", f"你是{nm},", f"你是{nm}"):
                if s.startswith(pre):
                    s = s[len(pre):].strip()
                    break
        return subst_time_placeholders(s)
    except Exception:
        return ""

HISTORY_DIR = Path(__file__).resolve().parent / "聊天记录"  # 迁移后固定指 companion-ui（brain_config.history_dir 曾指向已不存在的 QQ分身）
HISTORY_FILE = HISTORY_DIR / f"{USER_ID}.jsonl"
HISTORY_TAIL = int(cfg.get("history_tail", 40))
SIM_HISTORY_FILE = HISTORY_DIR / f"{USER_ID}_sim.jsonl"   # 模拟线（穿越）独立档案
PORT = int(os.environ.get("AC_MOBILE_PORT") or 19078)

# ============================================================
# 鉴权（M1 · 2026-10-21）
#   · 6 位 PIN 换 32-hex token；token 只走请求头 X-XC-Token
#     ⛔ 不收 query `t=` —— BaseHTTPRequestHandler 的默认日志格式就是请求行，
#        token 会随 `GET /api/history?t=...` 明文落进 mobile_server.log（会长久留存）
#   · /audio/ 用 HMAC 签名 URL（<audio src> 带不了请求头）
#   · 凭据落盘 .mobile_auth.json / .audio_secret（均已在 .gitignore）
#   · 日志一律不打 PIN / token 明文
# ============================================================
_AUTH_FILE = BASE / ".mobile_auth.json"
_AUDIO_SECRET_FILE = BASE / ".audio_secret"
_AUTH_HDR = "X-XC-Token"
_FAIL_WINDOW = 300          # 失败计数窗口 5 分钟
_FAIL_MAX = 5               # 窗口内满 5 次 ⇒ 锁定
_LOCK_SECONDS = 300         # 锁 5 分钟
_BODY_MAX = 1 << 20         # POST body 上限 1 MiB
_FAILS = {}                 # {ip: [ts, ...]}：进程内即可，不落盘
_FAILS_LOCK = threading.Lock()


def _atomic_write_text(path, text):
    """tmp + os.replace 原子写（鉴权凭据用；一次性写，不需要 _atomic_write_ui_state 的重试）。"""
    p = Path(path)
    tmp = p.with_name("%s.tmp.%d" % (p.name, os.getpid()))
    tmp.write_text(text, encoding="utf-8")
    os.replace(str(tmp), str(p))


def _load_or_create_auth():
    """读凭据；不存在则生成 6 位 PIN + 32-hex token 并原子写。返回 (dict, 是否新建)。"""
    try:
        d = json.loads(_AUTH_FILE.read_text(encoding="utf-8"))
        if isinstance(d, dict) and d.get("pin") and d.get("token"):
            env_pin = str(os.environ.get("AC_MOBILE_PIN") or "").strip()
            if env_pin:                 # B-5：环境变量优先，重设不必删文件
                d["pin"] = env_pin
            return d, False
    except Exception:
        pass
    d = {"ver": 1,
         "pin": "%06d" % secrets.randbelow(10 ** 6),
         "token": secrets.token_hex(16),
         "created": datetime.now().isoformat(timespec="seconds")}
    try:
        _atomic_write_text(_AUTH_FILE, json.dumps(d, ensure_ascii=False))
    except Exception:
        _log.warning("[鉴权] 凭据落盘失败（本次仅进程内有效）", exc_info=True)
    return d, True


def _load_or_create_audio_secret():
    """签名密钥独立落盘（⛔ 不复用 PIN：PIN 会换，换了就全历史语音链接失效）。"""
    try:
        s = _AUDIO_SECRET_FILE.read_text(encoding="utf-8").strip()
        if s:
            return s
    except Exception:
        pass
    s = secrets.token_hex(32)
    try:
        _atomic_write_text(_AUDIO_SECRET_FILE, s)
    except Exception:
        _log.warning("[鉴权] audio 签名密钥落盘失败（本次仅进程内有效）", exc_info=True)
    return s


AUDIO_SECRET = _load_or_create_audio_secret()
_AUTH, _AUTH_NEW = _load_or_create_auth()
_TOKEN = str(_AUTH.get("token") or "")
_PIN = str(_AUTH.get("pin") or "")


def _check_pin(pin):
    """B-1：常数时间比较（⛔ 禁用 ==）。"""
    return bool(_PIN) and secrets.compare_digest(str(pin or ""), _PIN)


def _is_locked(ip):
    """B-2/B-3：窗口内失败满 _FAIL_MAX 次 ⇒ 锁定。必须【先】判锁，再判 PIN。"""
    now = time.time()
    with _FAILS_LOCK:
        arr = [t for t in _FAILS.get(ip, []) if now - t < _FAIL_WINDOW]
        _FAILS[ip] = arr
        return len(arr) >= _FAIL_MAX


def _note_fail(ip):
    """记一次失败，返回窗口内累计次数（B-4：只记次数，不记 PIN）。"""
    now = time.time()
    with _FAILS_LOCK:
        arr = [t for t in _FAILS.get(ip, []) if now - t < _FAIL_WINDOW]
        arr.append(now)
        _FAILS[ip] = arr
        return len(arr)


def _clear_fail(ip):
    with _FAILS_LOCK:
        _FAILS.pop(ip, None)


def _parse_simple_qs(qs):
    """极简 query 解析（签名参数只有 e / s，无需 urlencode 语义）。"""
    out = {}
    for kv in (qs or "").split("&"):
        if not kv:
            continue
        k, _, v = kv.partition("=")
        out[k] = v
    return out


def _signed_audio_url(name):
    """给 /audio/<name> 出签名 URL（默认 6 小时）。只在本文件的 _load_history 出口调用，
    ⛔ 不许放进 _shared_serialize.build_history_items（那层是纯序列化契约，离线探针零依赖）。"""
    exp = int(time.time()) + 6 * 3600
    sig = hmac.new(AUDIO_SECRET.encode("utf-8"),
                   f"{name}|{exp}".encode("utf-8"), hashlib.sha256).hexdigest()[:16]
    return f"/audio/{quote(name)}?e={exp}&s={sig}"


def _verify_audio_sig(name, exp, sig):
    """校验签名；过期或篡改都返回 False。"""
    try:
        exp_i = int(exp)
    except Exception:
        return False
    if exp_i < time.time():
        return False
    want = hmac.new(AUDIO_SECRET.encode("utf-8"),
                    f"{name}|{exp_i}".encode("utf-8"), hashlib.sha256).hexdigest()[:16]
    return hmac.compare_digest(str(sig or ""), want)


# ---- 穿越模式（手机端同步，2026-09-19）：.ui_state.json 为唯一来源，与 brain 同规则 ----
_WORLD_JSON = BASE.parent / "api_brain" / "world.json"

def _world_policy():
    """读 api_brain/world.json → (mode, allowed_modes, default_mode)。异常回落两界默认。"""
    try:
        raw = json.loads(_WORLD_JSON.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and str(raw.get("mode") or "").strip().lower() in ("one", "same", "single"):
            return "one", ("sim_face", "sim_phone"), "sim_phone"
    except Exception:
        pass
    return "two", ("online", "sim_face", "sim_phone"), "online"

def _world_ui_info():
    wmode, allowed, dflt = _world_policy()
    return {"mode": wmode, "allowed_modes": list(allowed), "default_mode": dflt}

def _current_mode():
    """读当前 mode：缺失/非法/非当前形态允许/超时(120s)/未来戳 → 当前形态默认态（两界 online / 一界 sim_phone）。"""
    _wmode, _allowed, _dflt = _world_policy()
    try:
        p = Path(cfg["bridge_dir"]) / ".ui_state.json"
        if not p.exists():
            return _dflt
        d = json.loads(p.read_text(encoding="utf-8-sig"))
        m = str(d.get("mode") or "").strip()
        if m not in _allowed:
            return _dflt
        if str(d.get("writer") or "").strip() == "pc":
            return m     # PC 主动保存的世界：不因 TTL 过期丢失
        up = d.get("updated_at")
        if not up:
            return _dflt
        ts = datetime.fromisoformat(str(up))
        age = (datetime.now() - ts).total_seconds()
        if age > 120 or age < -5:
            return _dflt
        return m
    except Exception:
        return _dflt

# .ui_state.json 专用原子写：tmp 名带 pid+序号（避免与桌面窗口 .ui_state.json.tmp 撞名），
# os.replace 被占用时退避重试。
_TMP_SEQ = itertools.count()


def _atomic_write_ui_state(path, text, tries=8, delay=0.05):
    """原子写 .ui_state.json（tmp + os.replace），**带重试**。

    2026-10-16 实证：切世界时前端**同时**发 `POST /api/ui_mode`（本函数写）与
    `GET /api/history`（`_current_mode()` 读同一文件），ThreadingHTTPServer 并发处理
    ⇒ 读句柄未关时 `os.replace` 抛 `PermissionError: [WinError 5] 拒绝访问`，
    写**静默失败**、mode 停在旧世界（电脑端不跟随、手机端重载到旧历史）。
    对策：① tmp 名带 pid+序号，防与桌面 `atomic_write_text` 撞名；
    ② replace 被占用时短暂退避重试（读者句柄瞬时释放）。重试后仍失败即抛错（不再静默）。
    """
    p = Path(path)
    tmp = p.with_name("%s.tmp.%d.%d" % (p.name, os.getpid(), next(_TMP_SEQ)))
    tmp.write_text(text, encoding="utf-8")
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


def _write_ui_mode(mode):
    """写 .ui_state.json（与桌面 Api.set_ui_mode 同格式，双端共享同一文件）。
    返回 True=已写盘 / False=写失败——供 /api/ui_mode 如实回报，不再「静默成功」。"""
    if mode not in _world_policy()[1]:
        return False
    try:
        p = Path(cfg["bridge_dir"]) / ".ui_state.json"
        _atomic_write_ui_state(p, json.dumps(
            {"mode": mode, "updated_at": datetime.now().isoformat(timespec="seconds"),
             "writer": "phone"},
            ensure_ascii=False))
        return True
    except Exception:
        _log.warning("[_write_ui_mode] 写入失败（重试后仍失败）", exc_info=True)
        return False

def _hist_file():
    """按 mode 取档案：sim → 模拟线 _sim.jsonl；online → 真实线。"""
    return SIM_HISTORY_FILE if _current_mode() in ("sim_face", "sim_phone") else HISTORY_FILE

_chat_lock = threading.Lock()  # 串行化聊天轮次

# ---------------------------------------------------------------------------
# 跨进程写锁（R2·2026-09-30 拍板）：命名互斥体 Local\AICompanion_HistLock_v1
# （实现见 _shared_serialize.HistMutex）—— 零常驻文件、进程死由 OS 释放、
# WAIT_TIMEOUT 跳过本次写入并记日志，绝不无锁写。.hist.lock 整套已弃用。
# ---------------------------------------------------------------------------


def _now_iso():
    return datetime.now().isoformat()


def _append_history(rec):
    """原子追加一条记录到 jsonl（按 mode 分流：模拟线进 _sim 档案；R2 起进跨进程互斥体）"""
    hp = _hist_file()
    hp.parent.mkdir(parents=True, exist_ok=True)
    with HistMutex() as lm:
        if not lm.ok:
            _log.error("[锁] 互斥体超时，跳过本次写入 append")
            return
        with open(hp, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def _mark_replied(seq):
    """标记入站消息为已回复（按 mode 分流；R2 起进跨进程互斥体）"""
    hp = _hist_file()
    if not hp.exists():
        return
    changed = False
    with HistMutex() as lm:
        if not lm.ok:
            _log.error("[锁] 互斥体超时，跳过本次写入 mark_replied")
            return
        try:
            lines = hp.read_text(encoding="utf-8", errors="ignore").splitlines()
        except Exception:
            return
        out = []
        for line in lines:
            try:
                r = json.loads(line)
            except Exception:
                out.append(line)
                continue
            if r.get("seq") == seq and r.get("direction") == "in" and r.get("status") != "replied":
                r["status"] = "replied"
                r["reply_time"] = _now_iso()
                changed = True
            out.append(json.dumps(r, ensure_ascii=False))
        if changed:
            # 2026-12-26 修：与 sim_chat_web 共用带 pid+序号 tmp 与退避重试，防并发读句柄导致 WinError 5
            _atomic_write_ui_state(hp, "\n".join(out) + "\n", tries=12, delay=0.1)


def _do_chat(text):
    """单条入口（兼容旧调用）→ 批量实现"""
    return _do_chat_batch([text])


def _do_chat_batch(items):
    """手机端已交出 LLM 管线（2026-10-11 · 手机端并入统一管线 · 方案B）：
    本函数只做两件事 —— ① 把入站消息逐条落盘为 in/unreplied（src:"mobile"，保持原语义）；
    ② 返回「已受理」给手机。
    不再调 LLM、不再拼注入、不写 out 回复、不标记 replied：回复统一由桌面 sim 窗口走
    brain.handle_batch 生成（掷语音闸门→调 TTS→带 audio），落进同一份档案；
    手机端本来就是轮询 /api/history 取回复（ui/bridge.js start_poll），无需同步回包。"""
    norm = []
    for it in (items or []):
        if isinstance(it, str):
            t = str(it).strip()
            if t: norm.append({"text": t, "reply_to": None})
        elif isinstance(it, dict):
            t = str(it.get("text") or "").strip()
            if t:
                rt = it.get("reply_to") or it.get("reply")
                rt = rt if (isinstance(rt, dict) and str(rt.get("text") or "").strip()) else None
                norm.append({"text": t, "reply_to": rt})
    if not norm:
        return {"error": "空消息"}

    # 穿越分档（与桌面同源：.ui_state.json 唯一来源）—— 决定落哪份档案、带不带 world
    mode = _current_mode()
    sim_mode = mode in ("sim_face", "sim_phone")

    seqs = []
    ts = _now_iso()
    # 入站消息逐条落盘（src:mobile：桌面 sim 靠它识别来源并代发）
    for x in norm:
        seq = gen_seq()
        rec = {
            "seq": seq, "user_id": USER_ID, "message": x["text"],
            "direction": "in", "status": "unreplied", "ts": ts,
            "src": "mobile",
        }
        if sim_mode:
            rec["world"] = mode     # 模拟线按世界落盘（sim_face 面对面 / sim_phone 手机对话）
        if x.get("reply_to"):
            rec["reply_to"] = x["reply_to"]
        _append_history(rec)
        seqs.append(seq)

    _log.info("[受理] mobile 入站 %d 条 → 档案（交由桌面 sim 代发），mode=%s", len(seqs), mode)
    return {
        "accepted": len(seqs),
        "seqs": seqs,
        "ts": ts,
        "replies": [], "tokens": [], "dt": 0.0, "interval": 0,
        "seq": seqs[-1] if seqs else 0,
        "prefix_preview": "", "memorable": False,
    }


def _load_history(tail=80, after=0):
    """读取历史尾部，返回 {items, last_seq}（双端实时同步）。
    after>0 时只返回 seq>after 的增量条目（轮询用）；tail 不足时自动放大。
    口径对齐：桌面 sim_chat_web 的历史 loader 内部按 lines*2 取（历史遗留），
    这里同样 ×2，保证两端同一 tail 值下的首屏条数一致（tail=80 → 约 160 条消息）。"""
    n = max(1, int(tail)) * 2
    if after:
        n = max(n, 1000)          # 增量轮询：保证 after 之后的新消息不被截断
    recs = brain.load_history_tail(USER_ID, None, HISTORY_DIR, n, fname=_hist_file().name, mode=_current_mode())
    msgs = []
    last_seq = 0
    for r in recs:
        try:
            seq = int(r.get("seq", 0) or 0)
        except Exception:
            seq = 0
        if seq > last_seq:
            last_seq = seq
        text = str(r.get("message", "")).strip()
        _aud = r.get("audio")            # 语音载体：档案里 {message:原文, audio:wav路径}
        if r.get("images"):              # 2026-12-26 看图：入站照片 → 历史先显示 [图片] 占位
            text = ("[图片] " + text) if text else "[图片]"
        if not text and not _aud:        # 既无文字也无语音 ⇒ 真空白，才跳过
            continue
        if after and seq <= after:
            continue
        direction = "in" if r.get("direction") == "in" else "out"
        dt = None
        try:
            dt = datetime.fromisoformat(str(r.get("ts", "")))
        except Exception:
            _log.warning("[_load_history] 静默异常（原 except: pass）", exc_info=True)
        side_name = r.get("speaker") or None   # 配角独立气泡（配角说话人）：透传 name → 前端琥珀名字栏+等宽占位头像
        rec = {"who": "me" if direction == "in" else "ai",
               "text": text, "dt": dt}
        if _aud:
            # ★ M1：只在本层签，不碰 _shared_serialize（那是纯序列化契约，离线探针零依赖）
            rec["audio"] = _signed_audio_url(Path(str(_aud)).name)
        if side_name:
            rec["name"] = side_name
        rt = r.get("reply_to")
        if rt and isinstance(rt, dict) and str(rt.get("text") or "").strip():
            rec["reply_to"] = rt
        msgs.append(rec)
    return {"items": build_history_items(msgs, time_sep_min=5), "last_seq": last_seq}


def _api_init():
    """与桌面 Api.get_init() 同结构（手机无窗口状态，聚合档位读桌面配置）"""
    agg_ms = 15000
    try:
        sw = json.loads((BASE / ".sim_window.json").read_text(encoding="utf-8-sig"))
        if sw.get("agg_ms") is not None:
            agg_ms = int(sw.get("agg_ms"))   # 0 = 不限时（手动发送），不能用 or 吞掉 0
    except Exception:
        _log.warning("[_api_init] 静默异常（原 except: pass）", exc_info=True)
    return {
        "draft": "", "theme": "dark", "zoom": 1,
        "notify_flash": False, "notify_sound": False, "notify_toast": False, "autostart": False,
        "nick_me": NICK_ME, "nick_ai": NICK_AI,
        "ava": _ava_rel_path(), "profile": _profile_line(),
        "accent_color": "green", "time_sep": 5, "agg_ms": agg_ms,
        "mode": _current_mode(),
        "world": _world_ui_info(),
    }


def _api_status():
    """与桌面 request_status 同结构（手机进程内直连 brain）"""
    return {"brain": True, "bridge": False, "text": "在线中"}


def _api_faces():
    base = BASE / "assets" / "faces"
    return [{"id": fid, "name": name} for fid, name in PANEL_FACES
            if (base / (fid + ".png")).exists()]


# ---- 静态托管（/ui/*、/faces/*）：后缀白名单 + 路径穿越防护 ----
_MIME = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".ttf": "font/ttf",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ico": "image/x-icon",
    ".json": "application/json; charset=utf-8",
    ".wav": "audio/wav",
}


def _serve_static(rel, root):
    """安全静态文件：防穿越 + 后缀白名单；返回 (Path, ctype) 或 None"""
    safe = rel.replace("\\", "/")
    if ".." in safe.split("/") or safe.startswith("/"):
        return None
    root_r = root.resolve()
    full = (root_r / safe).resolve()
    if not str(full).lower().startswith(str(root_r).lower()):
        return None
    if not full.is_file():
        return None
    ctype = _MIME.get(full.suffix.lower())
    if ctype is None:
        return None
    return full, ctype


def _file_validators(full):
    """静态文件校验器：强 ETag（mtime_ns+size）+ HTTP-date Last-Modified。
    ⚠️ 必须用 email.utils.formatdate：time.strftime 的 %a/%b 受 locale 影响，
       中文 Windows 下会输出中文星期/月名，破坏 HTTP-date。"""
    st = full.stat()
    return '"%x-%x"' % (st.st_mtime_ns, st.st_size), formatdate(st.st_mtime, usegmt=True)


# ============================================================
# HTTP 处理器
# ============================================================
class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *a):
        # 默认实现打 stderr（pythonw 下丢弃）；这里落 mobile_server.log。
        # 每条请求一行：客户端 IP + 请求行 + 状态码 —— 直接看消息有没有进来。
        try:
            _log.info("%s - - %s", self.client_address[0], fmt % a)
        except Exception:
            _log.warning("[log_message] 静默异常（原 except: pass）", exc_info=True)

    def _require_auth(self):
        """通过返回 True；否则发 401（JSON，不含任何聊天内容）并返回 False。
        ⛔ 只认请求头 X-XC-Token —— 服务端不提供 query 通道。"""
        hdr = str(self.headers.get(_AUTH_HDR) or "")
        if _TOKEN and hdr and secrets.compare_digest(hdr, _TOKEN):
            return True
        self._send(401, json.dumps({"error": "unauthorized", "need": "pin"},
                                   ensure_ascii=False), "application/json; charset=utf-8")
        try:
            _log.warning("[鉴权] 拒绝 %s %s", self.client_address[0],
                         urlparse(self.path).path)
        except Exception:
            pass
        return False

    def _handle_auth(self):
        """POST /api/auth {"pin":"123456"} → {"ok":true,"token":...}（免鉴权口之一）。
        ⛔ 先判锁再判 PIN（B-3）；日志不记 PIN 明文（B-4）。"""
        ip = self.client_address[0]
        if _is_locked(ip):                       # ← 顺序不能反
            self._send(429, json.dumps({"error": "locked", "retry_after": _LOCK_SECONDS},
                                       ensure_ascii=False), "application/json; charset=utf-8")
            return
        body = self._read_body()
        if body is None:
            return
        pin = str(body.get("pin") or "").strip()
        if _check_pin(pin):
            _clear_fail(ip)
            self._send(200, json.dumps({"ok": True, "token": _TOKEN}, ensure_ascii=False),
                       "application/json; charset=utf-8")
            return
        n = _note_fail(ip)
        try:
            _log.warning("[鉴权] PIN 失败 %s（窗口内第 %d 次）", ip, n)
        except Exception:
            pass
        self._send(401, json.dumps({"error": "unauthorized", "need": "pin"},
                                   ensure_ascii=False), "application/json; charset=utf-8")

    def _send(self, code, body, ctype="text/html; charset=utf-8"):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def _not_modified(self, etag, last_modified):
        """RFC 7232：有 If-None-Match 就只用它（忽略 If-Modified-Since）。"""
        inm = self.headers.get("If-None-Match")
        if inm:
            tags = [t.strip() for t in inm.split(",")]
            return "*" in tags or etag in tags
        ims = self.headers.get("If-Modified-Since")
        return bool(ims) and ims.strip() == last_modified

    def _send_file(self, full, ctype):
        """静态文件的统一出口：带校验器；命中 ⇒ 304（无 body），否则 200 + 全量。
        ⚠️ 保留 no-cache（与 _send 一致）：保证"改了立刻生效"；本单修的是"缺校验器"。"""
        try:
            etag, lm = _file_validators(full)
        except OSError:
            self._send(404, "not found"); return
        if self._not_modified(etag, lm):
            self.send_response(304)
            self.send_header("Cache-Control", "no-cache")
            self.send_header("ETag", etag)
            self.send_header("Last-Modified", lm)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        try:
            data = full.read_bytes()
        except OSError:
            self._send(404, "not found"); return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("ETag", etag)
        self.send_header("Last-Modified", lm)
        self.end_headers()
        self.wfile.write(data)

    def _read_body(self):
        """读 JSON body。⚠️ 超 _BODY_MAX 已回 413 并返回 None —— 调用方必须
        `if body is None: return`，否则会二次发响应。"""
        try:
            n = int(self.headers.get("Content-Length", 0) or 0)
        except Exception:
            n = 0
        if n > _BODY_MAX:
            self._send(413, json.dumps({"error": "payload too large"}, ensure_ascii=False),
                       "application/json; charset=utf-8")
            return None
        raw = self.rfile.read(n) if n else b"{}"
        try:
            return json.loads(raw)
        except Exception:
            return {}

    def do_GET(self):
        p = urlparse(self.path).path
        if p.startswith("/api/") and p not in ("/api/health", "/api/auth"):
            if not self._require_auth():
                return
        if p == "/" or p == "/index.html":
            self.send_response(302)                     # 旧内嵌页已删，根路径统一跳转 /ui/
            self.send_header("Location", "/ui/")
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif p == "/ui" or p == "/ui/":
            # 目录默认页
            try:
                self._send(200, (BASE / "ui" / "index.html").read_bytes(),
                           _MIME[".html"])
            except Exception:
                self._send(404, "not found")
        elif p.startswith("/ui/"):
            hit = _serve_static(unquote(p[len("/ui/"):]), BASE / "ui")
            if hit:
                full, ctype = hit
                try:
                    self._send_file(full, ctype)
                except Exception:
                    self._send(404, "not found")
            else:
                self._send(404, "not found")
        elif p.startswith("/faces/"):
            fid = unquote(p[len("/faces/"):]).removesuffix(".png")
            if fid.isdigit():
                hit = _serve_static(fid + ".png", BASE / "assets" / "faces")
                if hit:
                    full, ctype = hit
                    try:
                        self._send_file(full, ctype)
                    except Exception:
                        self._send(404, "not found")
                    return
            self._send(404, "not found")
        elif p.startswith("/audio/"):
            # 阶段6（2026-10-11）：手机端取语音 wav。这里只认"纯文件名 + .wav"，
            # _serve_static 里还有第二道防穿越（拒 .. / 绝对路径 / resolve 前缀校验）。
            # M1（2026-10-21）：<audio src> 带不了请求头 ⇒ 必须带 HMAC 签名，否则 403 且不回字节
            name = unquote(p[len("/audio/"):]).strip()
            _qs = _parse_simple_qs(urlparse(self.path).query)
            shape_ok = (bool(name) and "/" not in name and "\\" not in name
                        and ".." not in name and name.lower().endswith(".wav"))
            if not shape_ok:
                self._send(404, "not found")
                return
            if not _verify_audio_sig(name, _qs.get("e"), _qs.get("s")):
                self.send_response(403)          # ⛔ 签名失败/过期：零字节
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            hit = _serve_static(name, BASE / "语音缓存")
            if hit:
                full, ctype = hit
                try:
                    self._send_file(full, ctype)
                except Exception:
                    self._send(404, "not found")
            else:
                self._send(404, "not found")
        elif p == "/api/health":
            self._send(200, json.dumps({"ok": True}, ensure_ascii=False),
                       "application/json; charset=utf-8")
        elif p == "/api/init":
            self._send(200, json.dumps(_api_init(), ensure_ascii=False),
                       "application/json; charset=utf-8")
        elif p == "/api/status":
            self._send(200, json.dumps(_api_status(), ensure_ascii=False),
                       "application/json; charset=utf-8")
        elif p == "/api/faces":
            self._send(200, json.dumps(_api_faces(), ensure_ascii=False),
                       "application/json; charset=utf-8")
        elif p == "/api/ui_mode":
            self._send(200, json.dumps({"mode": _current_mode()}, ensure_ascii=False),
                       "application/json; charset=utf-8")
        elif p == "/api/history":
            q = urlparse(self.path).query
            tail = 40
            after = 0
            if q:
                for kv in q.split("&"):
                    k, _, v = kv.partition("=")
                    if k == "tail":
                        try:
                            tail = int(v)
                        except Exception:
                            _log.warning("[do_GET] 静默异常（原 except: pass）", exc_info=True)
                    elif k == "after":
                        try:
                            after = int(v)
                        except Exception:
                            _log.warning("[do_GET] 静默异常（原 except: pass）", exc_info=True)
            self._send(200, json.dumps(_load_history(tail, after), ensure_ascii=False),
                       "application/json; charset=utf-8")
        elif p == "/api/guide/chapters":
            self._send(200, json.dumps(guide_ai.guide_chapters(), ensure_ascii=False),
                       "application/json; charset=utf-8")
        else:
            self._send(404, "not found")

    def do_POST(self):
        p = urlparse(self.path).path
        if p.startswith("/api/") and p not in ("/api/health", "/api/auth"):
            if not self._require_auth():
                return
        if p == "/api/auth":
            self._handle_auth()
        elif p == "/api/chat":
            body = self._read_body()
            if body is None:
                return
            text = str(body.get("text", "")).strip()
            _log.info("POST /api/chat from %s: %r", self.client_address[0], text[:60])
            if not text:
                self._send(400, json.dumps({"error": "空消息"}, ensure_ascii=False),
                           "application/json")
                return
            with _chat_lock:
                try:
                    result = _do_chat(text)
                    self._send(200, json.dumps(result, ensure_ascii=False),
                               "application/json; charset=utf-8")
                except Exception as e:
                    self._send(500, json.dumps({"error": str(e)}, ensure_ascii=False),
                               "application/json; charset=utf-8")
        elif p == "/api/ui_mode":
            body = self._read_body()
            if body is None:
                return
            m = str(body.get("mode") or "").strip()
            if m not in _world_policy()[1]:
                self._send(400, json.dumps({"error": "非法 mode"}, ensure_ascii=False),
                           "application/json")
                return
            ok = _write_ui_mode(m)
            self._send(200 if ok else 500,
                       json.dumps({"ok": ok, "mode": m}, ensure_ascii=False),
                       "application/json; charset=utf-8")
        elif p == "/api/chat_batch":
            body = self._read_body()
            if body is None:
                return
            items = body.get("items")
            _log.info("POST /api/chat_batch from %s: %d 条, 首条=%r",
                      self.client_address[0],
                      len(items) if isinstance(items, list) else 0,
                      (str((items[0] or {}).get("text") or "")[:60])
                      if isinstance(items, list) and items else "")
            if items is None:                  # 兼容旧格式 {texts: [...]}
                items = [{"text": t} for t in (body.get("texts") or [])]
            if not isinstance(items, list) or not any(str(x.get("text") or "").strip() for x in items if isinstance(x, dict)):
                self._send(400, json.dumps({"error": "空消息"}, ensure_ascii=False),
                           "application/json")
                return
            with _chat_lock:
                try:
                    result = _do_chat_batch(items)
                    self._send(200, json.dumps(result, ensure_ascii=False),
                               "application/json; charset=utf-8")
                except Exception as e:
                    self._send(500, json.dumps({"error": str(e)}, ensure_ascii=False),
                               "application/json; charset=utf-8")
        elif p == "/api/guide/ask":
            body = self._read_body()
            if body is None:
                return
            try:
                res = guide_ai.guide_ask(str(body.get("question") or ""),
                                         history=body.get("history") or [])
            except Exception as e:
                _log.warning("[guide_ask] 异常: %r", e)
                res = {"ok": False, "error": "指南助手暂时无法回答，请稍后重试。"}
            self._send(200 if res.get("ok") else 400,
                       json.dumps(res, ensure_ascii=False),
                       "application/json; charset=utf-8")
        else:
            self._send(404, "not found")


def _get_lan_ip():
    """获取局域网 IP"""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        try:
            return socket.gethostbyname(socket.gethostname())
        except Exception:
            return "127.0.0.1"


def main():
    port = PORT
    while True:
        try:
            srv = ThreadingHTTPServer(("0.0.0.0", port), Handler)  # 多线程：单个卡住的请求不再拖瘫整个服务（_chat_lock 仍串行化聊天轮次）
            break
        except OSError:
            print(f"端口 {port} 被占用，尝试 {port+1} ...")
            port += 1
            if port > PORT + 20:
                print("找不到可用端口，退出")
                return

    lan_ip = _get_lan_ip()
    _log.info("手机端服务启动 on 0.0.0.0:%d，LAN=%s", port, lan_ip)
    print("=" * 50)
    print(f"  {NICK_AI} · 手机端 Web 聊天服务")
    print("=" * 50)
    print(f"  本机访问:  http://127.0.0.1:{port}/ui/")
    print(f"  统一 UI:   http://{lan_ip}:{port}/ui/")
    print(f"  手机访问:  http://{lan_ip}:{port}/ui/  （需连同一 WiFi）")
    print(f"  鉴权:      已启用（首次访问输入 6 位 PIN，之后免输）")
    if _AUTH_NEW:
        print(f"  首次 PIN:  {_PIN}   ← 只在首次生成时打印这一次")
    else:
        print(f"  PIN 在哪:  companion-ui/.mobile_auth.json 的 pin 字段"
              f"（或设环境变量 AC_MOBILE_PIN 后重启）")
    print("=" * 50)
    print("按 Ctrl+C 退出\n")

    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已退出")
        srv.server_close()


if __name__ == "__main__":
    main()
