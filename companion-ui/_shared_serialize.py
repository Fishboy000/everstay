# -*- coding: utf-8 -*-
"""双端共享序列化（唯一源 —— 禁止两端各写一份）
桌面 sim_chat_web.pyw 与手机 web_chat_server.py 共用：
  tokenize_text / tokens_to_plain（表情 / 语音 CQ 码唯一正则）
  sep_label / need_sep（QQ 时间分隔 6 档）
  serialize_item / build_history_items（渲染条目序列化）
数据常量 PANEL_FACES / FACE_NAMES / _WEEKDAYS 也收在这里。
"""
import base64
import hashlib
import json
import os
import re
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent      # 项目根（本文件在 companion-ui/ 下）


def read_cfg_persona():
    """读 brain_config.json + personas/<persona>.json，返回 (cfg, persona)。

    2026-10-21 去字面量·角色（方案 B）：角色名/用户身份不再写死在代码里，
    本函数是**读这两份配置的唯一路径**（sim_chat_web.pyw 复用，避免各写一份）。
    任何异常（文件缺失/JSON 坏/类型不对）⇒ 对应返回 {}，**绝不抛**、绝不拖垮启动。

    ⚠️ 两处 `user` **同名不同义**，别混用：
      · brain_config.json 的 user = {name, qq_id} → 用户显示名 + QQ 号（本函数取 name 做 NICK_ME）
      · personas/<角色>.json 的 user = {role, background, place, calls_her} → 角色关系设定（喂 prompt，与身份层无关）
    """
    cfg = {}
    persona = {}
    try:
        raw = json.loads((_ROOT / "api_brain" / "brain_config.json").read_text(encoding="utf-8-sig"))
        if isinstance(raw, dict):
            cfg = raw
    except Exception:
        cfg = {}
    try:
        pname = str(cfg.get("persona") or "").strip()
        if pname:
            raw = json.loads((_ROOT / "api_brain" / "personas" / (pname + ".json")).read_text(encoding="utf-8-sig"))
            if isinstance(raw, dict):
                persona = raw
    except Exception:
        persona = {}
    return cfg, persona


_TA_CACHE = {"mtime": None, "data": {}}


def _load_time_anchors_shared():
    try:
        p = _ROOT / "api_brain" / "time_anchors.json"
        if not p.exists():
            return {}
        m = p.stat().st_mtime
        if _TA_CACHE.get("mtime") == m:
            return _TA_CACHE.get("data") or {}
        data = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            data = {}
        _TA_CACHE.update({"mtime": m, "data": data})
        return data
    except Exception:
        return {}


def _grade_of(enroll_year, now):
    try:
        ey = int(enroll_year)
    except Exception:
        return ""
    anchor = datetime(now.year, 9, 1)
    school_year = now.year if now >= anchor else now.year - 1
    seq = school_year - ey + 1
    if seq > 4:
        return "已毕业"
    if seq < 1:
        return "未入学"
    name = {1: "大一", 2: "大二", 3: "大三", 4: "大四"}[seq]
    if now.month in (7, 8):
        name += "（暑假）"
    return name


def time_placeholder_values(now=None):
    """读 api_brain/time_anchors.json，算 {{年龄}} / {{年级}} / {{在一起}} / {{他的年级}}（与 brain.time_values 同口径）。"""
    now = now or datetime.now()
    a = _load_time_anchors_shared()
    me = a.get("我") if isinstance(a.get("我"), dict) else {}
    him = a.get("他") if isinstance(a.get("他"), dict) else {}

    def _dt(s):
        try:
            return datetime.strptime(str(s).strip(), "%Y-%m-%d")
        except Exception:
            return None

    out = {}
    b = _dt(me.get("birth"))
    if b is not None:
        out["年龄"] = str(now.year - b.year - (1 if (now.month, now.day) < (b.month, b.day) else 0))
    g = _grade_of(me.get("enroll_year"), now)
    if g:
        out["年级"] = g
    gh = _grade_of(him.get("enroll_year"), now)
    if gh:
        out["他的年级"] = gh
    t0 = _dt(a.get("在一起"))
    if t0 is not None:
        months = (now.year - t0.year) * 12 + (now.month - t0.month)
        if now.day < t0.day:
            months -= 1
        if months < 0:
            months = 0
        y, m = divmod(months, 12)
        if months < 1:
            out["在一起"] = "不满 1 个月"
        elif y == 0:
            out["在一起"] = f"{m} 个月"
        elif m == 0:
            out["在一起"] = f"{y} 年"
        else:
            out["在一起"] = f"{y} 年 {m} 个月"
    return out


def subst_time_placeholders(text, now=None):
    """把文本里的 {{年龄}}/{{年级}}/{{在一起}}/{{他的年级}} 换成当前值（未登记的占位符原样保留）。"""
    s = str(text or "")
    if "{{" not in s:
        return s
    vals = time_placeholder_values(now)
    return re.sub(r"\{\{\s*([^{}]+?)\s*\}\}", lambda m: vals.get(m.group(1).strip(), m.group(0)), s)


def gender_code(raw):
    """性别文字 → "female" / "male" / ""（男女/女男/female/male 等写法都认）。"""
    g = str(raw or "").strip().lower()
    if g in ("女", "女生", "女性", "female", "f", "她"):
        return "female"
    if g in ("男", "男生", "男性", "male", "m", "他"):
        return "male"
    return ""


def persona_gender_code(persona=None):
    """角色性别 → "female" / "male" / ""。优先 persona 文档的 gender 字段（引导写入）；
    旧数据没有该字段就读 人格/设定.md 的「- 性别：X」。"""
    p = persona if isinstance(persona, dict) else {}
    g = gender_code(p.get("gender"))
    if g:
        return g
    try:
        d = str(p.get("dir") or "").replace("{ROOT}", str(_ROOT)).strip()
        md = (Path(d) if d else (_ROOT / "companion-ui" / "人格")) / "设定.md"
        if md.exists():
            for ln in md.read_text(encoding="utf-8").splitlines()[:24]:
                s = ln.strip().lstrip("- ").strip()
                if s.startswith("性别：") or s.startswith("性别:"):
                    val = s.split("：", 1)[-1] if "：" in s else s.split(":", 1)[-1]
                    g = gender_code(val.strip().rstrip("。.，,；; "))
                    if g:
                        return g
    except Exception:
        pass
    return ""


def default_avatar_rel(gender="", avatar_dir=None):
    """按角色性别给默认头像相对 ui/ 的路径：女→avatar/default_avatar_female.png，
    男→avatar/default_avatar_male.png；对应文件缺失时依次回退（另一版 → 旧默认 default_avatar.png）；
    都没有返回 ""（前端用自带兜底）。"""
    ad = Path(avatar_dir) if avatar_dir else (_ROOT / "companion-ui" / "ui" / "avatar")
    order = {
        "female": ("default_avatar_female.png", "default_avatar_male.png", "default_avatar.png"),
        "male": ("default_avatar_male.png", "default_avatar_female.png", "default_avatar.png"),
    }.get(gender_code(gender), ("default_avatar_female.png", "default_avatar_male.png", "default_avatar.png"))
    for fn in order:
        if (ad / fn).exists():
            return "avatar/" + fn
    return ""


def _resolve_nicks():
    """配置 → (NICK_ME, NICK_AI)：user.name / persona.name；任一缺失回退 "我" / "AI"。"""
    cfg, persona = read_cfg_persona()
    user = cfg.get("user") if isinstance(cfg.get("user"), dict) else {}
    nick_me = str(user.get("name") or "").strip() or "我"
    nick_ai = str(persona.get("name") or "").strip() or "AI"
    return nick_me, nick_ai


NICK_ME, NICK_AI = _resolve_nicks()   # 窗口自己显示名 / 分身（配置驱动，读法见 read_cfg_persona）

# ---- QQ 系统小表情（阶段 1 只做「CQ 码 → 名称」的纯文本化；面板/行内贴图在阶段 2）----
PANEL_FACES = [
    ("13", "呲牙"), ("20", "偷笑"), ("21", "可爱"), ("49", "拥抱"),
    ("101", "坏笑"), ("109", "亲亲"), ("264", "捂脸"), ("277", "汪汪"),
    ("4", "得意"), ("5", "流泪"), ("6", "害羞"), ("9", "大哭"),
    ("11", "发怒"), ("12", "调皮"), ("14", "微笑"), ("27", "流汗"),
    ("28", "憨笑"), ("32", "疑问"), ("34", "晕"), ("63", "玫瑰"),
    ("66", "爱心"), ("67", "心碎"), ("76", "赞"), ("85", "飞吻"),
    ("172", "眨眼睛"), ("173", "泪奔"), ("174", "无奈"), ("178", "斜眼笑"),
    ("179", "doge"), ("182", "笑哭"), ("194", "不开心"), ("268", "问号脸"),
    ("270", "emm"), ("271", "吃瓜"), ("273", "我酸了"), ("292", "让我康康"),
    ("294", "期待"), ("319", "比心"), ("323", "嫌弃"), ("338", "我想开了"),
    ("349", "坚强"), ("350", "贴贴"), ("353", "拜托"), ("355", "耶"),
    ("356", "666"), ("357", "裂开"), ("386", "呜呜呜"), ("410", "么么哒"),
]
FACE_NAMES = dict(PANEL_FACES)

_WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")

_FACE_CQ_RE = re.compile(r"\[(?:CQ|citation):face\b[^\]]*\]", re.IGNORECASE)  # 大小写通吃；citation=引用格式
_RECORD_CQ_RE = re.compile(r"\[CQ:record\b[^\]]*\]", re.IGNORECASE)           # 语音条（阶段1新增）
_CQ_TOKEN_RE = re.compile(                                                     # 单独成词元的两类 CQ（face / record）
    r"\[(?:CQ|citation):face\b[^\]]*\]|\[CQ:record\b[^\]]*\]", re.IGNORECASE)
_FACE_ID_RE = re.compile(r"\bid\s*=\s*(\d+)")
_RECORD_FILE_RE = re.compile(r"\bfile\s*=\s*([^,\]]+)", re.IGNORECASE)        # record 段取 file=… 到 ,/] 前
_ANY_CQ_RE = re.compile(r"\[CQ:[^\[\]]*\]")


def _strip_other_cq(text: str) -> str:
    """剔除尚未单独成词元的 CQ 码（图片等），保留文字。"""
    return _ANY_CQ_RE.sub("", text)


def _record_file(seg: str) -> str:
    """从 [CQ:record,file=…] 段里取出文件路径（无 file= 时返回空串）。"""
    m = _RECORD_FILE_RE.search(seg)
    return m.group(1).strip() if m else ""


def tokenize_text(text: str):
    """原始消息文本 → 渲染词元列表 [('text',str)|('face','13')|('audio','<路径>')]。"""
    tokens, pos = [], 0
    for m in _CQ_TOKEN_RE.finditer(text):
        if m.start() > pos:
            chunk = _strip_other_cq(text[pos:m.start()])
            if chunk:
                tokens.append(("text", chunk))
        seg = m.group(0)
        if _RECORD_CQ_RE.match(seg):        # 语音条 → audio 词元（无 file= 时退化为 [语音] 文字占位）
            path = _record_file(seg)
            tokens.append(("audio", path) if path else ("text", "[语音]"))
        else:                               # 表情 → face 词元
            fm = _FACE_ID_RE.search(seg)
            tokens.append(("face", fm.group(1) if fm else "?"))
        pos = m.end()
    tail = _strip_other_cq(text[pos:])
    if tail:
        tokens.append(("text", tail))
    merged = []
    for kind, val in tokens:
        if kind == "text" and merged and merged[-1][0] == "text":
            merged[-1] = ("text", merged[-1][1] + val)
        else:
            merged.append((kind, val))
    return merged


def tokens_to_plain(tokens) -> str:
    """词元 → 纯文本（可复制/可展示）：表情换 [名称]，语音换 [语音]，未知 id 换 [表情#id]。"""
    out = []
    for kind, val in tokens:
        if kind == "text":
            out.append(val)
        elif kind == "audio":
            out.append("[语音]")
        else:
            out.append("[%s]" % FACE_NAMES.get(val, "表情#" + str(val)))
    return "".join(out).strip()


# ---- QQ 时间显示规则（6 档递进：今天 → 昨天 → 前天 → 周X → 月日 → 年月日）----
def sep_label(dt, now=None):
    now = now or datetime.now()
    day = dt.date()
    td = (now.date() - day).days
    if td <= 0:
        return "今天 " + dt.strftime("%H:%M")
    if td == 1:
        return "昨天 " + dt.strftime("%H:%M")
    if td == 2:
        return "前天 " + dt.strftime("%H:%M")
    if day.year == now.year:
        monday = now.date() - timedelta(days=now.weekday())
        if monday <= day and td >= 3:
            return _WEEKDAYS[dt.weekday()] + " " + dt.strftime("%H:%M")
        return dt.strftime("%m月%d日 %H:%M")
    return dt.strftime("%Y年%m月%d日 %H:%M")


def need_sep(dt, last_dt, sep_min):
    if dt is None:
        return False
    if last_dt is None:
        return True                # 首条（启动/清屏后新会话）必插
    if dt.date() != last_dt.date():
        return True                # 跨天必插
    if sep_min <= 0:
        return False               # 间隔档已关闭：仅首条/跨天插
    return (dt - last_dt).total_seconds() >= sep_min * 60


def serialize_item(item):
    """渲染条目 → 桥接传输结构（msg 带 tokens/ISO ts；sep/sys 原样）"""
    if item["t"] == "msg":
        dt = item.get("dt")
        toks = item.get("tokens")
        if toks is None:
            toks = [["text", item["text"]]]
        out = {"t": "msg", "who": item["who"], "text": item["text"],
                "tokens": toks,
                "ts": dt.isoformat() if dt else ""}
        if item.get("reply_to"):
            out["reply_to"] = item["reply_to"]
        if item.get("name"):
            out["name"] = item["name"]   # 配角独立气泡说话人；普通消息不带→前端回退主角色
        if item.get("images"):
            out["images"] = item["images"]   # 2026-12-26 看图：气泡内照片（[{url,w,h,sticker}]）
        return out
    if item["t"] == "sep":
        return {"t": "sep", "label": item["label"]}
    return {"t": "sys", "text": item["text"], "err": bool(item.get("err")),
            "action": item.get("action")}


def build_history_items(msgs, time_sep_min):
    """历史消息列表 [{who,text,dt,audio?}] → 序列化条目列表（与桌面 load_history 输出逐字段一致）

    阶段4·T7（2026-10-09）：除走 tokenize_text 外，再认消息项上的 **audio 字段**（一条语音的载体是
    {text: 原文字, audio: "<wav 路径>"}，**不是** [CQ:record,…]——档案绝不存 CQ 码）。
    命中 audio 时，词元**只留** ("audio", 路径)（纯语音气泡，不拼文字词元），
    原文字一律放进 text 字段（供右键「转文字」/复制/检索）——2026-10-11 语音体验三件补严。
    """
    items = []
    last_dt = None
    for m in msgs:
        dt = m.get("dt")
        if need_sep(dt, last_dt, time_sep_min):
            items.append({"t": "sep", "label": sep_label(dt)})
        _orig = str(m["text"])                    # 原文（含换行），「转文字」要它
        tokens = tokenize_text(_orig)
        _aud = m.get("audio")                     # T7：消息项上的 audio 字段 → audio 词元
        if _aud:
            tokens = [("audio", str(_aud))]        # 语音气泡：不拼文字词元（原文留在 text）
            plain = _orig
        else:
            plain = tokens_to_plain(tokens)
        if not plain:              # 纯图片 CQ（sim 无通道）整条不显示；纯语音条已由 audio 词元放行
            continue
        it = {"t": "msg", "who": m["who"], "text": plain,
              "dt": dt, "tokens": tokens}
        if m.get("reply_to"):
            it["reply_to"] = m["reply_to"]
        if m.get("name"):
            it["name"] = m["name"]       # 历史重建同样带上配角说话人（刷新/切世界不退回主角色）
        items.append(it)
        last_dt = dt
    return [serialize_item(it) for it in items]


# ===========================================================================
# 跨进程写锁（R2·2026-09-30 拍板方案：命名互斥体，替代 .hist.lock 文件锁）
# Local\AICompanion_HistLock_v1 —— ctypes 调 CreateMutexW / WaitForSingleObject /
# ReleaseMutex / CloseHandle（与窗口单实例锁同套路）：零新依赖、零常驻文件、
# 进程死由 OS 自动释放（WAIT_ABANDONED）、无"删锁竞态"可言。
#
# 跨平台（2026-10-20 去平台绑定）：命名互斥体是 Win32 专属。
# 非 Windows 退化为空实现（HistMutex 恒 ok=True、不互斥）——接受单进程下的
# 不互斥（调用方语义「if not lm.ok: return」不触发即直写历史，桌面端通常单进程）；
# 跨进程真锁（fcntl/flock）留后续批次，勿在本文件顺手加。
# ===========================================================================
_WIN = (sys.platform == "win32")
if _WIN:
    import ctypes
    from ctypes import wintypes
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.CreateMutexW.restype = wintypes.HANDLE
    _kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    _kernel32.WaitForSingleObject.restype = wintypes.DWORD
    _kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _kernel32.ReleaseMutex.argtypes = [wintypes.HANDLE]
    _kernel32.ReleaseMutex.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL
else:
    _kernel32 = None        # 非 Windows：无 Win32 互斥体；HistMutex 走空实现（见下）

_HIST_MUTEX_NAME = os.environ.get("AC_HIST_MUTEX") or "Local\\AICompanion_HistLock_v1"
_WAIT_OBJECT_0 = 0x00000000
_WAIT_ABANDONED = 0x00000080
_WAIT_TIMEOUT = 0x00000102


class HistMutex:
    """跨进程互斥体上下文管理器（写侧互斥，三端共用同一命名互斥体）。

    用法：with HistMutex() as lm:
              if not lm.ok:  # WAIT_TIMEOUT：报错并跳过本次写入（绝不无锁写）
                  log 后 return
              临界区…
    语义：WAIT_OBJECT_0 / WAIT_ABANDONED（持有者进程已死，OS 已释放）→ 获锁；
          WAIT_TIMEOUT → ok=False；同线程嵌套 Wait 由系统递归计数，天然可重入。
          非 Windows：空实现（模块级 _WIN=False）——恒 ok=True、不互斥，__exit__ 无操作。
    """
    def __init__(self, timeout_ms=5000):
        self._timeout = timeout_ms
        self.ok = False
        self._handle = None

    def __enter__(self):
        if not _WIN:                    # 非 Windows：空实现（不互斥），语义见模块头注释
            self.ok = True
            return self
        h = _kernel32.CreateMutexW(None, False, _HIST_MUTEX_NAME)
        if not h:
            return self                      # 创建失败（极罕见）：视为未拿到
        r = _kernel32.WaitForSingleObject(h, self._timeout)
        if r in (_WAIT_OBJECT_0, _WAIT_ABANDONED):
            self.ok = True
            self._handle = h
            return self
        _kernel32.CloseHandle(h)              # 超时/错误：未持有，关闭句柄
        return self

    def __exit__(self, *exc):
        if not _WIN:                    # 非 Windows：无句柄可释放
            return False
        if self._handle is not None:
            _kernel32.ReleaseMutex(self._handle)
            _kernel32.CloseHandle(self._handle)
            self._handle = None
        return False


# ---- 共享 gen_seq（窗口同款：毫秒时间戳 + 同毫秒自增 + 线程锁）----
_last_seq_ms = [0]
_seq_lock = threading.Lock()


def gen_seq():
    """毫秒时间戳 seq；同一毫秒内自增防撞（进程内线程锁；跨进程窗口仍各自独立）。"""
    with _seq_lock:
        ms = int(time.time() * 1000)
        if ms <= _last_seq_ms[0]:
            ms = _last_seq_ms[0] + 1
        _last_seq_ms[0] = ms
        return str(ms)


# ===========================================================================
# QQ 记录规范化（§10 格式兼容：QQ 侧去兼容窗口格式）
# 只处理 face 的 raw= 剥离；[CQ:reply,…] 逐字符保留；【…】原样。
# ===========================================================================
_FACE_RAW_RE = re.compile(
    r'(\[(?:CQ|citation):face\b[^\]]*?)raw=\{[^}]*\}([^\]]*\])', re.IGNORECASE)


def _strip_face_raw(text):
    """剥掉 [CQ:face,id=N,raw={…}] 里的 raw= 段（噪音）；其余逐字符保留。"""
    if not isinstance(text, str):
        return text
    return _FACE_RAW_RE.sub(r"\1\2", text)


def normalize_qq_record(rec):
    """（§10.2）QQ 原始记录 → 窗口格式 + src:"qq"；已是窗口格式的记录逐字段原样（幂等）。

    - 判定：QQ 原始记录必带 message_id（窗口格式没有它）→ 有则规范化；无则原样返回。
    - seq **原样保留**（bridge 构造点已用共享 gen_seq 同毫秒自增，实现 §10.2 目标；
      落盘 seq 与聚合/标记用的 seq 必须一致，重发会破坏 mark_replied）；缺失才补发。
    - message 剥 raw=；保留 message_id（引用反查）；direction/status/reply_time 原样；
      ts 全精度；不加 world；去 group_id 等。
    """
    if not isinstance(rec, dict) or rec.get("message_id") is None:
        return rec                           # 已窗口格式 / 非 dict：不动
    out = {}
    out["user_id"] = rec.get("user_id")
    out["seq"] = rec.get("seq") or gen_seq()
    out["message"] = _strip_face_raw(str(rec.get("message", "")))
    out["direction"] = rec.get("direction")
    out["ts"] = rec.get("ts") or datetime.now().isoformat()
    out["message_type"] = rec.get("message_type", "private")
    out["proactive"] = bool(rec.get("proactive", False))
    out["src"] = "qq"
    if rec.get("status") is not None:
        out["status"] = rec.get("status")
    if rec.get("reply_time") is not None:
        out["reply_time"] = rec.get("reply_time")
    if rec.get("message_id") is not None:    # ⛔ 必须保留：brain 引用反查（_qq_msg_text_by_id）
        out["message_id"] = rec.get("message_id")
    if rec.get("images"):                    # 2026-12-26 看图：入站照片附件（[{path,hash,w,h,sticker}]）
        out["images"] = rec["images"]
    if rec.get("world"):                     # 2026-12-27 一界模式：QQ 归小手机（sim_phone）时带 world 标记
        out["world"] = rec["world"]
    return out


# ===========================================================================
# 入站图片落盘（2026-12-26 看图 · 桌面窗口发图入口；QQ 侧同口径在 qq_bridge_v2.fetch_attachment_image）
# 记录形状与 QQ 完全一致：{"path": ROOT 相对 posix, "hash": md5[:12], "w","h", "sticker": bool}
#   · sticker：GIF 或最长边 < STICKER_MAX_EDGE（表情包/贴图，不当实拍照片）
#   · 格式/宽高用 Pillow 实测（打不开即拒绝）；媒体目录与 QQ 共用（brain 侧 30 天清理）
# ===========================================================================
IMAGE_MAX_BYTES = 25 * 1024 * 1024
STICKER_MAX_EDGE = 200
_IMG_FMT_EXT = {"jpeg": ".jpg", "png": ".png", "webp": ".webp", "gif": ".gif"}


def save_data_url_image(data_url, media_dir, root, now=None, max_bytes=IMAGE_MAX_BYTES):
    """data URL 图片 → 媒体目录落盘 → image 记录 dict；失败返回 {"error": 原因}。

    原因码：bad_data_url / bad_base64 / empty / too_large / unsupported_type / invalid_image / write_failed
    """
    s = str(data_url or "").strip()
    if not s.lower().startswith("data:") or "," not in s:
        return {"error": "bad_data_url"}
    head, b64 = s.split(",", 1)
    if ";base64" not in head.lower():
        return {"error": "bad_data_url"}
    try:
        raw = base64.b64decode("".join(b64.split()), validate=True)
    except Exception:
        return {"error": "bad_base64"}
    if not raw:
        return {"error": "empty"}
    if len(raw) > int(max_bytes):
        return {"error": "too_large"}
    try:
        from PIL import Image
    except Exception:
        return {"error": "missing_pillow"}
    try:
        import io
        im = Image.open(io.BytesIO(raw))
        im.load()
        w, h = im.size
        fmt = str(im.format or "").lower()
    except Exception:
        return {"error": "invalid_image"}
    ext = _IMG_FMT_EXT.get(fmt)
    if not ext or not w or not h:
        return {"error": "unsupported_type"}
    digest = hashlib.md5(raw).hexdigest()[:12]
    try:
        md = Path(media_dir)
        md.mkdir(parents=True, exist_ok=True)
        stamp = (now or datetime.now()).strftime("%Y%m%d_%H%M%S")
        p = md / ("%s_%s%s" % (stamp, digest, ext))
        p.write_bytes(raw)
        try:
            rel = p.resolve().relative_to(Path(root).resolve()).as_posix()
        except Exception:
            rel = p.as_posix()
    except Exception:
        return {"error": "write_failed"}
    sticker = (ext == ".gif") or (0 < max(w, h) < STICKER_MAX_EDGE)
    return {"path": rel, "hash": digest, "w": int(w), "h": int(h), "sticker": bool(sticker)}


# ---------------------------------------------------------------------------
# 人格记忆文件路径（2026-10-21 造示例角色 §2.5）
# ---------------------------------------------------------------------------
def persona_mem_paths(persona, base_dir):
    """persona 的 memory_file / impression_file → {"memory": Path, "impression": Path}。

    背景：`sim_chat_web.pyw` 的 `_board_paths` 原先把 `人格/记忆/<角色>记忆.md` +
    `人格/记忆/印象卡.md` 写死，换 persona 就指错文件。改由 persona 声明后，
    换角色只需换 `<角色>.json`。

    约定：
      · `{ROOT}` 由本函数展开 —— 这里读的是**裸 json**（read_cfg_persona 不展开占位），
        与 brain 侧 `llm._expand_root` 展开的是同一份字段，别在两处写不同口径。
      · 相对路径按 base_dir 解析；绝对路径原样用（与 load_persona_files 的
        `dir_path / fname` 同义：pathlib 遇到绝对路径会丢弃左边）。
      · 字段缺失/空串 ⇒ **回落 base_dir 下的 `记忆/` 默认文件名**（2026-12-04 记忆已与人格并列，
        所以 base_dir 传的是 companion-ui 而非 人格）。多角色并存时必须显式声明，否则会共用同一份。
    """
    base = Path(base_dir)
    root = base.parent                       # 项目根 = 人格根目录（companion-ui/）的上一级
    doc = persona if isinstance(persona, dict) else {}

    def _pick(key, fallback_parts):
        raw = str(doc.get(key) or "").strip()
        if not raw:
            return base.joinpath(*fallback_parts)
        p = Path(raw.replace("{ROOT}", str(root)))
        return p if p.is_absolute() else base / p

    return {
        "memory": _pick("memory_file", ("记忆", "原始事件.md")),
        "impression": _pick("impression_file", ("他", "我们.md")),   # 2026-12-04：印象卡拆成 我们.md（近期印象/待固化）+ 档案.md「我眼里的他」
    }
