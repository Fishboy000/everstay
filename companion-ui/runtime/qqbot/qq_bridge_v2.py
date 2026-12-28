"""
QQ Bridge v8 - 异步非阻塞（历史区 + 消息聚合 + 回复节奏模拟 + 分条发送）
基于 v7 改造，新增分条发送：
- 响应文件支持 replies 数组，逐条发送并带条间间隔，模拟真人分条说话的节奏
保留 v7 全部能力：消息聚合、delay_seconds 延迟、历史区、未回复标记、主动发送
"""
import json, asyncio, websockets, os, sys, logging, time, threading, re, hashlib, requests
import websockets.exceptions as _ws_exc
import socket, ssl, urllib3
from pathlib import Path
urllib3.disable_warnings()
from datetime import datetime

def _find_root():
    """向上找项目根：以 api_brain/brain.py 为标记。
    照抄 start_qq_chain.py 头部的既有惯例。
    ⛔ 不许写 parents[N] —— 本文件会搬家，目录深度会变。"""
    here = Path(__file__).resolve().parent
    for p in [here, *here.parents]:
        if (p / "api_brain" / "brain.py").exists():
            return p
    return here.parent


# ==== 2026-10-17 双入口工程 S2：把「一个目录」拆成两个概念 ====
#   CODE_DIR    = 代码所在目录：代码、.env、official_openid_map.json、contacts.json
#   RUNTIME_DIR = 运行时文件目录：与 brain_config.json 的 "bridge_dir" 一致（{ROOT}/NapCat）
#                 ⛔ 不许改 bridge_dir：brain.py 还用它定位 .ui_state.json /
#                    .voice_synth / .sim_presence.json（她在场心跳，与 QQ 无关）等
#   ⛔ 若把 RUNTIME_DIR 也搬走，brain 与 sim 那条在场链会一起断。
ROOT = _find_root()
CODE_DIR = Path(__file__).resolve().parent
RUNTIME_DIR = ROOT / "NapCat"
# §10.1：引用 companion-ui 目录的共享序列化模块（互斥体/seq/QQ 规范化单一来源）
sys.path.insert(0, str(ROOT / "companion-ui"))
from _shared_serialize import HistMutex, gen_seq, normalize_qq_record

def _main_uid() -> str:
    """主号 uid：brain_config.json → user.qq_id；读不到 → "10000"。（开源解耦 W4）"""
    try:
        return str((json.loads((Path(__file__).resolve().parents[3] / "api_brain" / "brain_config.json").read_text(encoding="utf-8")).get("user") or {}).get("qq_id") or "10000")
    except Exception:
        return "10000"


def _world_mode() -> str:
    """当前世界形态：'one' = 同一个世界（QQ 归小手机联系，走模拟线档案）；否则 'two'（默认两界·线上线）。"""
    try:
        raw = json.loads((ROOT / "api_brain" / "world.json").read_text(encoding="utf-8"))
        if isinstance(raw, dict) and str(raw.get("mode") or "").strip().lower() in ("one", "same", "single"):
            return "one"
    except Exception:
        pass
    return "two"
LOCK_FILE = RUNTIME_DIR / ".bridge.lock"
REQUEST_FILE = RUNTIME_DIR / ".reply_request.json"
RESPONSE_FILE = RUNTIME_DIR / ".reply_response.json"
SEND_REQUEST_FILE = RUNTIME_DIR / ".send_request.json"
PING_FILE = RUNTIME_DIR / ".ping.json"
PENDING_FILE = RUNTIME_DIR / ".pending.json"
# ==== 官方 QQ Bot API v2（2026-10-17 换桥：NapCat/OneBot → 官方；传输层抄 _qqbot_demo/ws_probe.py）====
API_BASE = "https://api.bot.qq.com"
# 本机 WSA/getaddrinfo 偶发 11001（路由器/双网卡环境），直连 IPv4 兜底：
# 解析失败时用这里的 IP 连，SNI/Host 头仍按域名，证书校验不受影响。
_API_FALLBACK_IPS = ["120.233.109.139", "120.232.32.207"]

def _api_host_ip():
    try:
        return socket.gethostbyname("api.bot.qq.com")
    except Exception:
        return None

# 本机 WSA/getaddrinfo 偶发 11001（路由器/双网卡环境）；域名解析失败时按域直连
# 已知兜底 IP。WS/TLS 同样走这里，避免 gateway 域名再次卡解析。
_WS_FALLBACK = {
    "api.sgroup.qq.com": ["112.53.42.141", "120.241.201.18"],
}

def _ws_connect_kwargs(url):
    """WS 连接参数：域名解析失败时，直连兜底 IP，但保留 URI 域名作 TLS/SNI 与握手 Host。
    （websockets 17 的 host/port 走 loop.create_connection，Host 头取自 URI；
     因此只覆盖 host=IP 给建连，不替换整条 URL。）"""
    try:
        u = re.match(r"wss://([^/]+)(/.*)", url)
        if not u:
            return {}
        host, path = u.group(1), u.group(2)
        try:
            socket.gethostbyname(host)
            return {}
        except Exception:
            ips = _WS_FALLBACK.get(host)
            if not ips:
                return {}
            ip = ips[0]
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            return {"ssl": ctx, "host": ip, "port": 443,
                    "server_hostname": host}
    except Exception:
        return {}

def _api_session():
    s = requests.Session()
    ip = _api_host_ip()
    if ip:
        # 解析正常，直连域名
        return s, API_BASE, True
    # 解析失败：用兜底 IP 直连（TLS 证书是签给域名的，IP 直连无法校验 ⇒ verify 关；
    # Host/SNI 仍按域名，凭据走 POST body，安全风险可接受）。
    base = "https://" + _API_FALLBACK_IPS[0]
    s.headers["Host"] = "api.bot.qq.com"
    s.verify = False
    return s, base, False
ENV_FILE = CODE_DIR / ".env"                                   # S1：凭据已从 _qqbot_demo 搬来
OPENID_MAP_FILE = CODE_DIR / "official_openid_map.json"        # T3：openid→QQ号 映射（配置化）
INTENT_GROUP_AND_C2C = 1 << 25                                 # 单聊/群消息事件（官方 autogen）
CQ_SEG_RE = re.compile(r"\[CQ:[^\[\]]*\]", re.I)               # T5 出站剥除：一切 CQ 段
PASSIVE_WINDOW_MIN = 60                                        # T7：官方被动回复窗口（分钟）
CONTACTS_FILE = RUNTIME_DIR / "contacts.json"   # 与 NapCat 桥共用同一份（L3：孪生件必分叉）
HISTORY_DIR_OLD = ROOT / "QQ分身" / "聊天记录"
BRAIN_CONFIG_FILE = ROOT / "api_brain" / "brain_config.json"
def _load_history_dir():
    """单一来源：读 api_brain/brain_config.json 的 history_dir 并展开 {ROOT}（= _find_root()）。
    读不到 / 解析失败 / 无 history_dir 键 → 回退旧路径（保持现状，不许崩）。"""
    try:
        cfg = json.loads(BRAIN_CONFIG_FILE.read_text(encoding="utf-8"))
        raw = cfg.get("history_dir")
        if isinstance(raw, str) and raw:
            return Path(raw.replace("{ROOT}", str(ROOT)))
    except Exception:
        pass
    return HISTORY_DIR_OLD
HISTORY_DIR = _load_history_dir()

# ---------------------------------------------------------------------------
# 跨进程写锁（R2·2026-09-30 拍板）：命名互斥体 Local\AICompanion_HistLock_v1
# （实现见 _shared_serialize.HistMutex）—— 零常驻文件、进程死由 OS 释放、
# WAIT_TIMEOUT 跳过本次写入并记日志，绝不无锁写。.hist.lock 整套已弃用。
# ---------------------------------------------------------------------------

# 聚合窗口（秒）：窗口内同一联系人的多条消息合并为一次批量请求
AGGREGATE_WINDOW = 60.0   # 2026-12-26：默认 20→60（打字打一半被截断）；可用 brain_config.json 的 qq_aggregate.window_seconds 覆盖
AGGREGATE_WINDOW_MIN = 5.0
AGGREGATE_WINDOW_MAX = 600.0
_agg_window_cache = {"mtime": None, "window": AGGREGATE_WINDOW}


def aggregate_window_seconds():
    """当前生效的聚合等待（秒）：读 brain_config.json → qq_aggregate.window_seconds。
    按文件 mtime 缓存热读 —— 面板/手改配置后不用重启 bridge，下一条消息即按新值计时；
    文件缺失/坏 JSON/键缺失/越界 → 回退 AGGREGATE_WINDOW（不崩）。"""
    try:
        st = BRAIN_CONFIG_FILE.stat().st_mtime
    except OSError:
        return AGGREGATE_WINDOW
    if _agg_window_cache["mtime"] == st:
        return _agg_window_cache["window"]
    win = AGGREGATE_WINDOW
    try:
        cfg = json.loads(BRAIN_CONFIG_FILE.read_text(encoding="utf-8-sig"))
        raw = (cfg.get("qq_aggregate") or {}).get("window_seconds")
        if raw is not None:
            v = float(raw)
            if AGGREGATE_WINDOW_MIN <= v <= AGGREGATE_WINDOW_MAX:
                win = v
            else:
                log.warning("[聚合] qq_aggregate.window_seconds=%r 越界（%s~%s），回退默认 %ss",
                            raw, AGGREGATE_WINDOW_MIN, AGGREGATE_WINDOW_MAX, AGGREGATE_WINDOW)
    except Exception as e:
        log.warning("[聚合] 读 qq_aggregate 配置失败: %r，回退默认 %ss", e, AGGREGATE_WINDOW)
    _agg_window_cache["mtime"] = st
    _agg_window_cache["window"] = win
    return win
# 聚合等待上限（秒）：防止窗口被持续新消息无限延长（输入中可撑到该值）
AGGREGATE_MAX_WAIT = 30.0
# 方案三输入状态常量
# TYPING_GRACE：最后一条"正在输入"事件后仍按输入中对待的时长——QQ输入事件约3-10s一条，
#               用户停顿想词/长输入期间间隔更大，窗口必须显著大于推送间隔才不会被误判为停手
TYPING_GRACE = 30.0
# TYPING_STOP_GRACE：收到"停止输入"(status_text为空)事件后仍保守等待的时长，防QQ通知交错误放行
TYPING_STOP_GRACE = 8.0
TYPING_CHECK_INTERVAL = 2.0
# 主动消息投递时效（分钟）：生成后超过这么久还没投出去就丢弃（2026-09-29，与窗口同规则）
SEND_STALE_MIN = 20

# ---------------------------------------------------------------------------
# 语音条（2026-10-16）：**代码侧是 CQ 码的唯一构造者**。
#   brain 放行语音且合成成功 ⇒ .reply_response.json 顶层带 "audio"（Windows wav 路径）
#   ⇒ 这里拼成 [CQ:record,file=…] 外发（NapCat 解析成真语音条），并让档案带 audio
#     （桌面 / 手机端历史据此渲染语音条）。
#   ⛔ 白名单是本机制的安全核心：只放行 companion-ui\语音缓存\ 下真实存在的 .wav
#      （口径同 brain.sanitize_face_cq 的 image 白名单）。模型侧自编的 record 一律剥除。
# ---------------------------------------------------------------------------
VOICE_CACHE_DIR = ROOT / "companion-ui" / "语音缓存"
# 模型侧自编的 [CQ:record…] 段（大小写都算）——只用于【剥除】，不用于构造
_MODEL_RECORD_CQ_RE = re.compile(r"\[CQ:record(?:,[^\[\]]*)?\]", re.I)


def voice_record_cq(wav):
    """wav 路径 → 标准 [CQ:record,file=…] 串；不在白名单内 / 不存在 / 非 .wav ⇒ None。

    白名单判据（全过才返回）：
      ① 原始串不含 ".."（防穿越）
      ② 后缀 .wav 且是文件
      ③ resolve() 后的父目录 == VOICE_CACHE_DIR.resolve()
    返回形态用正斜杠 Windows 路径（`C:/<项目>/companion-ui/语音缓存/x.wav`）—— 2026-10-10 实证形态。
    ⛔ 不许放宽成"任意路径"：那等于把本地任意文件外发的能力交给模型。
    """
    try:
        if not wav or ".." in str(wav):
            return None
        p = Path(str(wav))
        if p.suffix.lower() != ".wav" or not p.is_file():
            return None
        if p.resolve().parent != VOICE_CACHE_DIR.resolve():
            return None
        return "[CQ:record,file=%s]" % p.resolve().as_posix()
    except Exception:
        return None


def send_request_age_min():
    """当前 .send_request.json 的年龄（分钟）；读不到返回 None（不当过期，保守）。"""
    try:
        return (time.time() - SEND_REQUEST_FILE.stat().st_mtime) / 60.0
    except Exception:
        return None


# ---------------------------------------------------------------------------
# 看图（2026-12-26）：官方 C2C 入站 attachments（image/*）→ 立刻下载落盘
#   · 媒体目录：{history_dir}/媒体（与聊天记录同处，不入库；brain 侧 30 天清理）
#   · rec.images = [{"path": ROOT 相对 posix, "hash": md5[:12], "w","h", "sticker": bool}]
#   · 下载失败记 {"error": ...}（brain 会落「照片没加载出来」占位，不让整条消息消失）
#   · sticker：GIF 或 最长边 < 200px（表情包/贴图，不当实拍照片）
# ---------------------------------------------------------------------------
MEDIA_DIR = HISTORY_DIR / "媒体"
IMAGE_MAX_BYTES = 25 * 1024 * 1024
STICKER_MAX_EDGE = 200


def _safe_int(v, default=0):
    try:
        return int(v)
    except Exception:
        return default


def fetch_attachment_image(att):
    """下载一个 image/* 附件到媒体目录 → image 记录 dict；非图片返回 None；失败返回 {"error": ...}。"""
    att = att or {}
    ct = str(att.get("content_type") or "").lower()
    if not ct.startswith("image/"):
        return None
    url = str(att.get("url") or "").strip()
    if not url:
        return {"error": "no_url"}
    try:
        r = requests.get(url, timeout=20, headers={"User-Agent": "Mozilla/5.0"})
        if r.status_code != 200:
            return {"error": "http_%d" % r.status_code}
        data = r.content or b""
        if not data:
            return {"error": "empty"}
        if len(data) > IMAGE_MAX_BYTES:
            return {"error": "too_large"}
        if "gif" in ct:
            ext = ".gif"
        elif "png" in ct:
            ext = ".png"
        elif "webp" in ct:
            ext = ".webp"
        else:
            ext = ".jpg"
        digest = hashlib.md5(data).hexdigest()[:12]
        MEDIA_DIR.mkdir(parents=True, exist_ok=True)
        p = MEDIA_DIR / ("%s_%s%s" % (datetime.now().strftime("%Y%m%d_%H%M%S"), digest, ext))
        p.write_bytes(data)
        try:
            rel = p.relative_to(ROOT).as_posix()
        except Exception:
            rel = p.as_posix()
        w, h = _safe_int(att.get("width")), _safe_int(att.get("height"))
        sticker = ("gif" in ct) or (0 < max(w, h) < STICKER_MAX_EDGE)
        return {"path": rel, "hash": digest, "w": w, "h": h, "sticker": bool(sticker)}
    except Exception as e:
        log.warning("[看图] 附件下载失败: %r", e)
        return {"error": "download_failed"}
# 硬上限：对方持续输入（事件不断）时最久顺延时长，防止无限等待冷场
TYPING_MAX_WAIT = 120.0


def acquire_lock():
    """单实例锁——检测并防止重复启动"""
    try:
        with open(LOCK_FILE, "r") as f:
            old_pid = int(f.read().strip())
        import subprocess
        result = subprocess.run(['tasklist', '/FI', f'PID eq {old_pid}'], capture_output=True, text=True)
        _out = result.stdout or ""
        if f'python' in _out.lower() and str(old_pid) in _out:
            print(f"[ERROR] Bridge 已在运行 (PID {old_pid})，退出", file=sys.stderr)
            sys.exit(1)
    except (FileNotFoundError, ValueError):
        pass
    LOCK_FILE.write_text(str(os.getpid()))


_WL_CACHE = set()          # 上一次成功读到的白名单；读失败时回退到它（⛔ 不许"读不到就当没人"）


def load_whitelist():
    """从 contacts.json 读取白名单 uid 集合。

    读失败**不静默降级成空白名单**（那会让全员被"不在白名单，忽略"误拒）：
    缓存非空 ⇒ 返回上次成功的集合 + warning；首次即失败 ⇒ 返回 set() + error。
    """
    global _WL_CACHE
    try:
        data = json.loads(CONTACTS_FILE.read_text(encoding="utf-8-sig"))
        wl = {item["uid"] for item in data if item.get("whitelist")}
    except (OSError, ValueError, KeyError, TypeError) as e:
        if _WL_CACHE:
            log.warning("[白名单] 读 %s 失败: %r → 沿用上次成功的 %d 个 uid",
                        CONTACTS_FILE, e, len(_WL_CACHE))
            return _WL_CACHE
        log.error("[白名单] 读 %s 失败且无缓存: %r → 本次返回空集合（所有入站都会被拒）",
                  CONTACTS_FILE, e)
        return set()
    _WL_CACHE = wl
    return wl


# 全新克隆没有 NapCat/（整个目录被 .gitignore）：在 import 阶段就要先建目录，
# 否则下面的 logging.FileHandler 会直接 FileNotFoundError（别把 mkdir 挪到 main 里）。
RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
LOG_FILE = RUNTIME_DIR / "bridge.log"
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.FileHandler(LOG_FILE, encoding="utf-8"), logging.StreamHandler(sys.stdout)])
log = logging.getLogger("bridge")

# 输入状态表（方案三）：user_id -> {"last_ts": float, "event_type": int, "typing": bool}
# typing=True  最近事件为"正在输入"(status_text 非空)，对方大概率仍在打字
# typing=False 最近事件为"停止输入"(status_text 空)，对方已停手/发送
# input_status 事件仅来自私聊，群聊可忽略
typing_state = {}


def is_user_typing(user_id, now=None):
    """判断对方当前是否仍应视为'正在输入'（仅私聊）。
    依据最近一条输入状态事件：正在输入事件后宽限 TYPING_GRACE；
    停止输入事件后保守等待 TYPING_STOP_GRACE（防QQ通知交错）。"""
    st = typing_state.get(user_id)
    if not st:
        return False
    now = now or time.time()
    elapsed = now - st["last_ts"]
    if st.get("typing"):
        return elapsed < TYPING_GRACE
    return elapsed < TYPING_STOP_GRACE


def history_path(user_id, group_id=None):
    """按对话对象分文件（R1 范围补丁 2026-09-30：只有主号 uid 写主档案；
    群聊 / 其他联系人继续写旧目录 QQ分身\聊天记录，别整体指过去）。
    2026-12-27 一界模式：QQ 归「小手机（sim_phone）」→ 主号记录写进模拟线档案 <uid>_sim.jsonl，
    和桌面窗口的 sim_phone 对话同一份历史。"""
    if group_id:
        dir_ = HISTORY_DIR_OLD
    elif str(user_id) == _main_uid():
        dir_ = HISTORY_DIR
        dir_.mkdir(parents=True, exist_ok=True)
        if _world_mode() == "one":
            return dir_ / f"{user_id}_sim.jsonl"
    else:
        dir_ = HISTORY_DIR_OLD
    dir_.mkdir(parents=True, exist_ok=True)
    if group_id:
        return dir_ / f"group_{group_id}.jsonl"
    return dir_ / f"{user_id}.jsonl"


def append_history(rec):
    """追加一条记录到历史区（JSONL，单行原子追加；R2 起进跨进程互斥体。
    落盘前走 §10 规范化：QQ 原始记录（带 message_id）洗成窗口格式+src:qq；已窗口格式原样。）"""
    rec = normalize_qq_record(rec)
    # 2026-12-27 一界模式：QQ 主号私聊 = 小手机联系 → 记录打 world=sim_phone（界面按世界过滤时能看见）
    if _world_mode() == "one" and not rec.get("group_id") and str(rec.get("user_id")) == _main_uid():
        rec = dict(rec); rec.setdefault("world", "sim_phone")
    path = history_path(rec.get("user_id", 0), rec.get("group_id"))
    with HistMutex() as lm:
        if not lm.ok:
            log.error("[锁] 互斥体超时，跳过本次写入 append")
            return
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def mark_replied(user_id, seq, group_id=None):
    """将历史区中指定 seq 的入站消息标记为已回复（R2 起进跨进程互斥体）"""
    path = history_path(user_id, group_id)
    if not path.exists():
        return
    changed = False
    with HistMutex() as lm:
        if not lm.ok:
            log.error("[锁] 互斥体超时，跳过本次写入 mark_replied")
            return
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except:
            return
        out = []
        for line in lines:
            try:
                rec = json.loads(line)
            except:
                continue
            if rec.get("seq") == seq and rec.get("direction") == "in" and rec.get("status") != "replied":
                rec["status"] = "replied"
                rec["reply_time"] = datetime.now().isoformat()
                changed = True
            out.append(json.dumps(rec, ensure_ascii=False))
        if changed:
            path.write_text("\n".join(out) + "\n", encoding="utf-8")
    if changed:
        refresh_pending()


def refresh_pending():
    """全量扫描历史区，把 unreplied 消息汇总到 .pending.json（R2 起进跨进程互斥体，防读到写一半）"""
    with HistMutex() as lm:
        if not lm.ok:
            log.error("[锁] 互斥体超时，跳过本次刷新 pending")
            return []
        pending = []
        if HISTORY_DIR.exists():
            for f in HISTORY_DIR.glob("*.jsonl"):
                try:
                    for line in f.read_text(encoding="utf-8").splitlines():
                        try:
                            rec = json.loads(line)
                        except:
                            continue
                        if rec.get("direction") == "in" and rec.get("status") == "unreplied":
                            pending.append(rec)
                except:
                    continue
        try:
            PENDING_FILE.write_text(json.dumps(pending, ensure_ascii=False, indent=1), encoding="utf-8")
        except Exception as e:
            log.error(f"刷新 pending 失败: {e}")
        return pending


# ---------------------------------------------------------------------------
# 官方通道基建（2026-10-17 换桥；抄 _qqbot_demo/ws_probe.py，勿重写）
# ---------------------------------------------------------------------------
def _load_env_official(path=None):
    path = Path(path) if path else ENV_FILE
    env = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            env[k.strip()] = v.strip().strip('"').strip("'")
    return env


class OfficialTokenManager:
    """access_token 缓存：expires_in ≈ 7200s，提前 10 分钟刷新。
    ★ getAppAccessToken 失败时 HTTP 仍是 200 ⇒ 必须判 body.code（§0 坑 6）。"""
    def __init__(self, app_id, secret):
        self.app_id, self.secret = str(app_id), str(secret)
        self._token, self._expires_at = None, 0.0

    def _fetch(self):
        sess, base, _v = _api_session()
        r = sess.post(base + "/app/getAppAccessToken",
                      json={"appId": self.app_id, "clientSecret": self.secret},
                      timeout=10, verify=sess.verify)
        try:
            data = r.json()
        except ValueError:
            raise RuntimeError("getAppAccessToken 响应非 JSON: http=%s raw=%r"
                               % (r.status_code, r.text[:120]))
        code = str(data.get("code", "0"))
        if code not in ("0", ""):
            raise RuntimeError("getAppAccessToken 失败 code=%s message=%s"
                               % (code, data.get("message")))
        token = data["access_token"]
        try:
            expires = int(data.get("expires_in") or 7200)
        except ValueError:
            expires = 7200
        return token, expires

    def get(self, force=False):
        now = time.time()
        if force or self._token is None or now >= self._expires_at:
            token, expires = self._fetch()
            self._token, self._expires_at = token, now + max(expires - 600, 300)
            log.info("[官方] token 已获取 expires_in=%s", expires)
        return self._token


_TM = None
def official_tm():
    global _TM
    if _TM is None:
        env = _load_env_official()
        app_id, secret = env.get("QQ_APPID") or "", env.get("QQ_SECRET") or ""
        if not app_id or not secret:
            raise RuntimeError("[官方] 缺凭据：%s 里配 QQ_APPID / QQ_SECRET" % ENV_FILE)
        _TM = OfficialTokenManager(app_id, secret)
    return _TM


def official_fetch_gateway():
    """GET /gateway —— 2 QPM 限频：一个进程只在地址作废时才重取（§0 坑 3）。"""
    token = official_tm().get()
    sess, base, _v = _api_session()
    r = sess.get(base + "/gateway",
                 headers={"Authorization": "QQBot " + token}, timeout=10, verify=sess.verify)
    try:
        data = r.json()
    except ValueError:
        raise RuntimeError("/gateway 响应非 JSON: http=%s raw=%r" % (r.status_code, r.text[:120]))
    code = str(data.get("code", "0"))
    if code not in ("0", "") or "url" not in data:
        raise RuntimeError("/gateway 失败 code=%s message=%s" % (code, data.get("message")))
    return data["url"]


# 2026-12-22：官方 REST 瞬时网络异常重试（15:22 实测 api.bot.qq.com ConnectTimeout 丢了一条回复）。
#   只重试「连接层失败」（请求肯定没送到，重发不会重复消息）；ReadTimeout 那类可能已送达，不重试。
_REST_RETRY_ATTEMPTS = 3          # 含首次尝试
_REST_RETRY_BACKOFF = (1.0, 2.0)  # 每次失败后的等待秒数


def official_rest_post(path, payload, timeout=10):
    token = official_tm().get()
    sess, base, _v = _api_session()
    last_err = None
    for attempt in range(_REST_RETRY_ATTEMPTS):
        try:
            r = sess.post(base + path,
                          headers={"Authorization": "QQBot " + token},
                          json=payload, timeout=timeout, verify=sess.verify)
            try:
                return r.status_code, r.json()
            except ValueError:
                return r.status_code, {"raw": r.text[:200]}
        except (requests.exceptions.ConnectTimeout,
                requests.exceptions.ConnectionError) as e:
            last_err = e
            if attempt < _REST_RETRY_ATTEMPTS - 1:
                wait = _REST_RETRY_BACKOFF[min(attempt, len(_REST_RETRY_BACKOFF) - 1)]
                log.warning("[官方] REST 网络异常(%s)，%.1fs 后重试 %d/%d: %r",
                            path, wait, attempt + 1, _REST_RETRY_ATTEMPTS - 1, e)
                time.sleep(wait)
    raise last_err


def _load_openid_map():
    """T3：openid → 整数 QQ 号映射（配置化，逻辑里不写死长串）。
    文件 <CODE_DIR>/official_openid_map.json（S2 搬入本目录）：
        {"openid_map": {"<openid>": 10000}}"""
    try:
        data = json.loads(OPENID_MAP_FILE.read_text(encoding="utf-8-sig"))
        return {str(k): int(v) for k, v in (data.get("openid_map") or {}).items()}
    except FileNotFoundError:
        return {}
    except Exception as e:
        log.error("[官方] openid 映射文件解析失败: %r → 按空映射处理", e)
        return {}


def openid_to_uid(openid):
    uid = _load_openid_map().get(str(openid))
    if uid is None:
        log.error("[官方] 未知 openid=%s（全值见本行）未映射 → 拒收该条；"
                  "请写入 %s 的 openid_map 后重启", openid, OPENID_MAP_FILE.name)
    return uid


def uid_to_openid(uid):
    m = _load_openid_map()
    for k, v in m.items():
        if int(v) == int(uid):
            return k
    log.error("[官方] user_id=%s 无对应 openid 映射 → 无法发送（请补 %s）",
              uid, OPENID_MAP_FILE.name)
    return None


def official_outbound_text(text):
    """T5 出站翻译（§0 坑 7）：文本原样；face 一律剥除；其余 CQ 段一律剥除。
    返回 (clean, stripped_count)；全剥光 = ''（宁可丢表情，绝不把 CQ 字面量发出去）。"""
    clean = str(text or "")
    segs = CQ_SEG_RE.findall(clean)
    if segs:
        log.info("[出站翻译] 剥除 CQ 段 %d 处: %r", len(segs), segs)
        clean = CQ_SEG_RE.sub("", clean).strip()
    return clean, len(segs)


_MSG_SEQ_FILE = RUNTIME_DIR / ".msg_seq.json"   # R4：msg_seq 落盘（防 bridge 重启归零撞 40054005）


# ---------------------------------------------------------------------------
# 语音出站（回修单第 2 单 · 2026-10-17）
#   官方富媒体要三步：预上传(拿 presigned) → 分片 PUT + part_finish → 合并拿 file_info
#   → msg_type=7 带 media.file_info 发。⛔ 不用 srv_send_msg=true（会占主动频次）。
#   ⛔ 本地 wav 无公网 URL ⇒ 只能走分片，不能走 URL 上传。
# ---------------------------------------------------------------------------
FILE_TYPE_VOICE = 3          # 官方 file_type：1 图片 / 2 视频 / 3 语音 / 4 文件
VOICE_MAX_HARD = 200 * 1024 * 1024      # 硬限制 200 MB
VOICE_MAX_SOFT = 20 * 1024 * 1024       # 软限制 20 MB（超了官方降级成文件类型）


def _file_digests(path):
    """(size, md5, sha1, md5_10m) —— md5_10m = 前 10002432 字节的 MD5（官方口径）。"""
    h_md5, h_sha1, h_10m = hashlib.md5(), hashlib.sha1(), hashlib.md5()
    size, head = 0, 10002432
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1024 * 256)
            if not chunk:
                break
            if size < head:
                h_10m.update(chunk[:head - size])
            size += len(chunk)
            h_md5.update(chunk)
            h_sha1.update(chunk)
    return size, h_md5.hexdigest(), h_sha1.hexdigest(), h_10m.hexdigest()


def _official_upload_voice_sync(openid, wav_path):
    """同步（在线程里跑）：本地 wav → file_info。任何一步失败抛异常，由调用方降级。
    ⛔ 整文件上传接口要的是公网 URL（平台来抓），本地盘没有 ⇒ 只能分片。"""
    p = Path(wav_path)
    if not p.is_file():
        raise RuntimeError("wav 不存在: %s" % wav_path)
    size, md5, sha1, md5_10m = _file_digests(p)
    if size > VOICE_MAX_HARD:
        raise RuntimeError("wav 超过官方硬限制 %d MB（实际 %.1f MB）"
                           % (VOICE_MAX_HARD // 1024 // 1024, size / 1024 / 1024))
    if size > VOICE_MAX_SOFT:
        log.warning("[语音] wav %.1f MB 超软限制 20 MB，官方会降级成文件类型",
                    size / 1024 / 1024)

    # ① 预上传
    status, data = official_rest_post("/v2/users/%s/upload_prepare" % openid, {
        "file_type": FILE_TYPE_VOICE,
        "file_size": str(size),
        "file_name": p.name,
        "md5": md5,
        "sha1": sha1,
        "md5_10m": md5_10m,
    }, timeout=15)
    if status != 200 or str(data.get("code", "0")) not in ("0", ""):
        raise RuntimeError("upload_prepare 失败 http=%s body=%r" % (status, data))
    upload_id = data.get("upload_id")
    parts = data.get("parts") or []
    if not upload_id or not parts:
        raise RuntimeError("upload_prepare 返回缺 upload_id/parts: %r" % data)
    log.info("[语音] 预上传 OK upload_id=%s 分片数=%d 文件=%.1f KB",
             upload_id, len(parts), size / 1024)

    # ② 逐片 PUT + part_finish
    #   ⚠️ 2026-10-17 真机实测（upload_prepare 原始响应）：
    #      ① parts[].index 是【1 起算】；② block_size 是【字符串】；
    #      ③ 顶层 block_size = 每片【步长】(10 MB 分片)，而 part 自带的 block_size =
    #         本片【实际大小】——末片会小于步长（30 MB → 4 片，末片 block_size="4"）。
    #   ⇒ 切片必须「顶层步长 × (idx-1) 起，取本片大小」，⛔ 不能拿 part 的 block_size 当步长。
    #   踩坑记录：早先按 0 起算 + 用 part.block_size 当步长 ⇒ 首片 PUT 0 字节
    #   ⇒ 合并报 40093009「音频文件为空」。
    blob = p.read_bytes()
    stride = int(data.get("block_size") or len(blob))
    _plan = sum(int(pt.get("block_size") or stride) for pt in parts)
    if _plan < len(blob):
        raise RuntimeError("分片计划只覆盖 %d/%d 字节 ⇒ 合并必报 40093009，上传前中止"
                           % (_plan, len(blob)))
    for part in parts:
        idx = int(part.get("index", 0))
        bsize = int(part.get("block_size") or stride)      # 本片实际字节数（finish 上报用这个）
        start = (idx - 1) * stride                          # 偏移按【顶层步长】算
        chunk = blob[start: start + bsize]
        if not chunk:
            raise RuntimeError("分片 %d 切片为空（index/block_size 口径不符）: "
                               "idx=%d stride=%d bsize=%d blob=%d B"
                               % (idx, idx, stride, bsize, len(blob)))
        put = requests.put(part["presigned_url"], data=chunk, timeout=30)
        if put.status_code not in (200, 201, 204):
            raise RuntimeError("分片 %d PUT 失败 http=%s body=%r"
                               % (idx, put.status_code, put.text[:200]))
        st2, d2 = official_rest_post("/v2/users/%s/upload_part_finish" % openid, {
            "upload_id": upload_id,
            "part_index": idx,
            "block_size": str(bsize),
            "md5": hashlib.md5(chunk).hexdigest(),
        }, timeout=15)
        if st2 != 200 or str(d2.get("code", "0")) not in ("0", ""):
            raise RuntimeError("分片 %d part_finish 失败 http=%s body=%r" % (idx, st2, d2))
        log.info("[语音] 分片 %d/%d 完成 (%d B)", idx, len(parts), len(chunk))

    # ③ 合并 → file_info
    st3, d3 = official_rest_post("/v2/users/%s/files" % openid,
                                 {"file_type": FILE_TYPE_VOICE, "upload_id": upload_id},
                                 timeout=20)
    if st3 != 200 or str(d3.get("code", "0")) not in ("0", ""):
        raise RuntimeError("合并上传失败 http=%s body=%r" % (st3, d3))
    file_info = d3.get("file_info")
    if not file_info:
        raise RuntimeError("合并上传未返回 file_info: %r" % d3)
    log.info("[语音] 上传完成 file_info 长度=%d", len(str(file_info)))
    return file_info


async def official_send_voice(openid, wav_path, msg_id=None):
    """发语音条：上传拿 file_info → msg_type=7 立刻发（ttl 短，不缓存）。
    返回 (ok, err_str)；err 非空即调用方该降级发文字。"""
    try:
        file_info = await asyncio.to_thread(_official_upload_voice_sync, openid, wav_path)
    except Exception as e:
        log.warning("[语音] 上传失败 → 需降级发文字: %r", e)
        return False, str(e)
    payload = {"msg_type": 7, "media": {"file_info": file_info},
               "msg_seq": _next_msg_seq(msg_id) if msg_id else 1}
    if msg_id:
        payload["msg_id"] = msg_id
    status, data = await asyncio.to_thread(official_rest_post,
                                           "/v2/users/%s/messages" % openid,
                                           payload, 20)
    code = str(data.get("code", "0"))
    ok = status == 200 and code in ("0", "")
    log.info("[语音] 发送 msg_type=7 %s openid=%s... http=%s code=%s",
             "被动" if msg_id else "主动", str(openid)[:8], status, data.get("code"))
    if not ok:
        log.warning("[语音] 发送失败 body=%r → 需降级发文字", data)
        return False, "send http=%s body=%r" % (status, data)
    return True, ""

_MSG_SEQ = {}          # msg_id -> 已用 msg_seq（官方：同一条入站最多被动回 4 次）


def _load_msg_seq():
    try:
        d = json.loads(_MSG_SEQ_FILE.read_text(encoding="utf-8-sig"))
        return {str(k): int(v) for k, v in d.items()}
    except FileNotFoundError:
        return {}
    except Exception as e:
        log.warning("[官方] msg_seq 状态文件解析失败: %r → 从零开始", e)
        return {}


def _save_msg_seq():
    """原子写（tmp→os.replace），读不到旧文件 / 首次也照写。"""
    try:
        tmp = _MSG_SEQ_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(_MSG_SEQ, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, _MSG_SEQ_FILE)
    except Exception as e:
        log.warning("[官方] msg_seq 状态落盘失败: %r", e)


def _next_msg_seq(msg_id):
    v = _MSG_SEQ.get(msg_id, 0) + 1
    _MSG_SEQ[msg_id] = v
    _save_msg_seq()
    return v


def _prune_msg_seq(keep=200):
    """只留最近 keep 条，防状态文件无限膨胀（保插入序尾部的）。"""
    if len(_MSG_SEQ) <= keep:
        return
    for k in list(_MSG_SEQ.keys())[:-keep]:
        del _MSG_SEQ[k]
    _save_msg_seq()


def _msg_id_for_uid(user_id):
    """T7 被动判据：.reply_request.json 里该 user 最近一条入站消息的 message_id，
    且入站时刻在 60 分钟内 → 返回 msg_id；否则 None（走主动）。
    只读不写 REQUEST_FILE；查不到/超窗/解析失败一律按主动处理。"""
    try:
        req = json.loads(REQUEST_FILE.read_text(encoding="utf-8-sig"))
        if str(req.get("user_id")) != str(user_id):
            return None
        newest = None
        for m in (req.get("messages") or []):
            if m.get("message_id") and (newest is None
                                        or str(m.get("ts", "")) > str(newest.get("ts", ""))):
                newest = m
        if not newest:
            return None
        ts = datetime.fromisoformat(str(newest.get("ts")))
        if (datetime.now() - ts).total_seconds() > PASSIVE_WINDOW_MIN * 60:
            log.info("[官方] 最近入站已超 %d 分钟窗口 → 走主动", PASSIVE_WINDOW_MIN)
            return None
        return newest["message_id"]
    except Exception:
        return None


async def official_send(openid, text, msg_id=None):
    """POST /v2/users/{openid}/messages（带 msg_id=被动 / 不带=主动）。
    失败码落日志（T8：40054004 / 40054013 / 40034128 / 100001 / 100007 随 body 原样落）。"""
    clean, stripped = official_outbound_text(text)
    if not clean:
        if stripped:
            log.warning("[官方] 内容剥除 CQ 后为空，不发送（原文=%r）", text)
        return False
    payload = {"content": clean, "msg_type": 0,
               "msg_seq": _next_msg_seq(msg_id) if msg_id else 1}
    if msg_id:
        payload["msg_id"] = msg_id
    status, data = await asyncio.to_thread(official_rest_post,
                                           "/v2/users/%s/messages" % openid, payload)
    code = str(data.get("code", "0"))
    ok = status == 200 and code in ("0", "")
    log.info("[官方] 发消息 %s openid=%s... http=%s code=%s 剥除=%d",
             "被动" if msg_id else "主动", str(openid)[:8], status, data.get("code"), stripped)
    if not ok:
        log.warning("[官方] 发消息失败 body=%r", data)
        if msg_id and code == "40034128":
            # T7 兜底：被动超窗/超次 → 改走主动重发一次（§0 坑 4）
            log.warning("[官方] 被动超限（40034128），改走主动重发")
            return await official_send(openid, text, msg_id=None)
    return ok


async def _official_heartbeat(ws, interval_ms, state):
    """官方心跳（抄 ws_probe.heartbeat_loop）：Hello 给的 interval × 0.8；等不到 op11 断开重连。
    ⛔ 间隔不许写死（§0 坑 2）。"""
    interval = max(interval_ms * 0.8 / 1000.0, 1.0)
    try:
        while True:
            await asyncio.sleep(interval)          # 先睡满一个周期，才有资格判上一拍
            if state["beats"] > 0 and not state["ack"]:
                log.warning("[官方] 心跳无 ACK，主动断开触发重连")
                await ws.close()
                return
            state["ack"] = False
            await ws.send(json.dumps({"op": 1, "d": state["seq"]}))
            state["beats"] += 1
            log.info("[官方] 心跳 #%d seq=%s", state["beats"], state["seq"])
    except asyncio.CancelledError:
        pass
    except Exception as e:
        log.warning("[官方] 心跳协程退出: %r", e)


async def send_group_msg(ws, group_id, text):
    """官方通道本轮不支持群聊（非目标，§1）——如实记日志，不假装支持。"""
    log.warning("[官方] 群聊本轮不支持（官方群窗口另立项），丢弃: %r", str(text)[:60])


async def send_private_msg(ws, user_id, text):
    """官方发送：POST /v2/users/{openid}/messages。
    T7：从 .reply_request.json 反查 60 分钟内的 message_id → 被动；否则主动。"""
    openid = uid_to_openid(user_id)
    if not openid:
        log.warning("[官方] 丢弃无法路由的消息（user_id=%s）: %r", user_id, str(text)[:60])
        return
    await official_send(openid, text, msg_id=_msg_id_for_uid(user_id))


async def poll_send_requests(ws):
    """轮询 .send_request.json，主动发送消息（v8 支持 replies 数组分条）"""
    while True:
        await asyncio.sleep(0.5)
        try:
            if not SEND_REQUEST_FILE.exists():
                continue
            data = json.loads(SEND_REQUEST_FILE.read_text(encoding="utf-8-sig"))
            # 投递时效（2026-09-29）：断线期间积压的主动消息不补发（内容已过期）
            _age = send_request_age_min()
            if _age is not None and _age > SEND_STALE_MIN:
                log.warning(f"[主动发送] 请求已过期 {_age:.0f} 分钟，丢弃不补发")
                try:
                    SEND_REQUEST_FILE.unlink()
                except Exception:
                    pass
                continue
            user_id = data.get("user_id")
            messages = [m for m in (data.get("replies") or []) if str(m).strip()]
            if not messages:
                single = data.get("message", "")
                if single:
                    messages = [single]
            if not user_id or not messages:
                # 2026-09-29 坏请求兜底：uid 缺失/消息为空 = 确认坏数据，删除防止永久堵队列
                #   （brain 的久别主动看到"有未消费请求"就再也不生成 ⇒ 静默停摆）。
                #   json.loads 抛异常那条分支保持不删（可能是半写入竞态，留给下轮重试）。
                log.warning("[主动发送] 坏请求（uid 缺失或消息为空），删除队列文件防止永久堵塞")
                try:
                    SEND_REQUEST_FILE.unlink()
                except Exception:
                    pass
                continue
            # T4（2026-10-16）：主动 lane 一律剥除模型自编的 [CQ:record…]。
            #   代码侧在主动 lane 不构造语音（brain 全文件 audio 只出现在回复通道）
            #   ⇒ 这里出现 record 必是模型编的（历史 2026-10-10 21:17 那次偶发成功即此路径）⇒ 剥除。
            _stripped = 0
            _cleaned = []
            for _t in messages:
                _n = len(_MODEL_RECORD_CQ_RE.findall(_t))
                if _n:
                    _stripped += _n
                    _t = _MODEL_RECORD_CQ_RE.sub("", _t).strip()
                if _t:
                    _cleaned.append(_t)
            if _stripped:
                log.info(f"[主动] 剥除模型自编 record {_stripped} 处")
            messages = _cleaned
            if not messages:
                log.warning("[主动发送] 剥除 record 后消息为空，删除队列文件")
                try:
                    SEND_REQUEST_FILE.unlink()
                except Exception:
                    pass
                continue
            group_id = data.get("group_id")
            interval = data.get("interval_seconds", 0) or 0
            try:
                interval = float(interval)
            except Exception:
                interval = 0
            if interval < 1.2:
                interval = 1.2      # 下限兜底：同毫秒连发会让 QQ 侧顺序不确定（模型可能吐 0）
            delay = data.get("delay_seconds", 0)
            if delay and delay > 0:
                await asyncio.sleep(min(delay, 30))
            total = len(messages)
            for i, text in enumerate(messages):
                if i > 0 and interval > 0:
                    await asyncio.sleep(min(interval, 10))
                if group_id:
                    await send_group_msg(ws, group_id, text)
                    log.info(f"[主动发送] → 群 {group_id} ({i+1}/{total}): {text}")
                else:
                    await send_private_msg(ws, user_id, text)
                    log.info(f"[主动发送] → {user_id} ({i+1}/{total}): {text}")
                # 主动消息落盘：独立 seq + proactive 标记，进历史区供后续上下文使用
                append_history({
                    "seq": gen_seq(), "user_id": user_id,
                    **({"group_id": group_id} if group_id else {}),
                    "message": text, "direction": "out",
                    "ts": datetime.now().isoformat(),
                    "proactive": True,
                    "src": "qq",
                })
            SEND_REQUEST_FILE.unlink()
        except FileNotFoundError:
            pass
        except Exception as e:
            log.error(f"发送失败: {e}")


async def settle_replies(ws):
    """后台结算：轮询 .reply_response.json，有回复即（按需延迟后）发送并标记已回复
    支持分条发送：replies 数组逐条发送，条间间隔 interval_seconds，模拟真人节奏"""
    while True:
        await asyncio.sleep(0.5)
        try:
            if not RESPONSE_FILE.exists():
                continue
            content = RESPONSE_FILE.read_text(encoding="utf-8-sig").strip()
            if not content:
                continue
            data = json.loads(content)
            # 分条发送：优先 replies 数组，否则用单条 reply
            replies = [r for r in (data.get("replies") or []) if str(r).strip()]
            if not replies:
                single = data.get("reply", "").strip()
                if not single:
                    # 2026-09-27：无回复可发（brain 判空）→ 静默跳过；但必须标记已回复并清空响应文件，
                    #   否则该入站消息永远挂"未回复"、响应文件被 0.5s 轮询反复重读。
                    try:
                        _uid = data.get("user_id"); _gid = data.get("group_id")
                        _seqs = data.get("seqs") or []
                        if data.get("seq"):
                            _seqs.append(data.get("seq"))
                        for _s in _seqs:
                            if _s:
                                mark_replied(_uid, _s, _gid)
                        RESPONSE_FILE.write_text("", encoding="utf-8")
                        log.info("[结算] 本轮无回复内容，静默跳过并标记已回复")
                    except Exception as _silent_e:
                        log.warning(f"[结算] 静默跳过清理失败: {_silent_e}")
                    continue
                replies = [single]

            # T2（2026-10-16）：语音轮 —— 顶层 audio 过白名单 ⇒ 整轮只发这一条语音条。
            #   事件级二分（一轮要么全语音要么全文字）：正文由 audio 承载，
            #   ⇒ 把 replies 换成单元素 CQ 数组，下面的分条发送段一字不改地复用。
            #   _orig_text = 语音轮的档案原文（message 存它，⛔ 绝不把 CQ 码写进档案）。
            _wav_in = data.get("audio")
            _cq = voice_record_cq(_wav_in) if _wav_in else None
            _voice_wav = str(_wav_in) if _cq else None
            _orig_text = "\n".join(replies) if _cq else None
            if _cq:
                replies = [_cq]
                log.info(f"[语音] 本轮发语音条 wav={_wav_in}")
                if not (_orig_text or "").strip():
                    # V2 前置：没有转录文本就没法降级 ⇒ 明确记日志，别静默
                    log.warning("[语音] 本轮无转录文本，语音一旦失败将无字可发")

            user_id = data.get("user_id")
            group_id = data.get("group_id")
            seqs = data.get("seqs") or []
            if data.get("seq"):
                seqs.append(data.get("seq"))
            # 兼容旧格式：单条 seq 以字符串形式给出
            seq = seqs[0] if seqs else data.get("seq", "")

            if not user_id and not group_id:
                # 兼容旧格式：按 REQUEST_FILE 当前消息路由
                try:
                    req = json.loads(REQUEST_FILE.read_text(encoding="utf-8-sig"))
                    user_id = req.get("user_id")
                    group_id = req.get("group_id")
                    if not seqs:
                        seqs = [m.get("seq") for m in req.get("messages", []) if m.get("seq")]
                        seq = seqs[0] if seqs else req.get("seq", "")
                except:
                    log.error("[结算] 回复缺少路由信息，无法发送")
                    RESPONSE_FILE.write_text("", encoding="utf-8")
                    continue

            # 回复节奏模拟：delay_seconds > 0 时延迟发送，避免秒回
            delay = data.get("delay_seconds", 0)
            if delay and delay > 0:
                log.info(f"[节奏] 延迟 {delay}s 后发送")
                await asyncio.sleep(min(delay, 30))

            interval = data.get("interval_seconds", 0) or 0
            try:
                interval = float(interval)
            except Exception:
                interval = 0
            if interval < 1.2:
                interval = 1.2      # 下限兜底：同毫秒连发会让 QQ 侧顺序不确定（模型可能吐 0）
            is_group = data.get("message_type") == "group" or bool(group_id)

            # 方案三：发送前检查对方是否仍在输入（仅私聊），在输入则顺延等待，避免打断对方
            if not is_group and user_id:
                waited = 0.0
                while is_user_typing(user_id) and waited < TYPING_MAX_WAIT:
                    log.info(f"[输入状态] {user_id} 发送前仍在输入，顺延 {TYPING_CHECK_INTERVAL}s")
                    await asyncio.sleep(TYPING_CHECK_INTERVAL)
                    waited += TYPING_CHECK_INTERVAL

            total = len(replies)
            # ---- V1/V2（回修单第 2 单）：语音轮走官方富媒体接口；任何一步失败立刻降级发文字 ----
            #   ⛔ V2 铁律：语音这条路径【任何】不成功都必须退回文字，绝不许整条消失。
            #   2026-10-17 探针抓到的坑：早先「无 openid / 群聊」两支只打了"降级"日志却没换
            #   replies ⇒ 仍发裸 [CQ:record]，被 official_outbound_text 剥空后判定"内容为空，
            #   不发送" ⇒ 整条静默丢失。故把"不成功"统一收敛成 _degrade_reason，只在出口处降级。
            if _cq:
                _degrade_reason = None
                if is_group:
                    _degrade_reason = "群聊不支持语音条（官方会剥掉 CQ）"
                elif not user_id:
                    _degrade_reason = "缺 user_id"
                else:
                    _openid = uid_to_openid(user_id)
                    if not _openid:
                        _degrade_reason = "无 openid 映射"
                    else:
                        _mid = _msg_id_for_uid(user_id)
                        _ok, _err = await official_send_voice(_openid, _voice_wav, msg_id=_mid)
                        if _ok:
                            log.info("[语音] 语音条已发出（被动=%s）", bool(_mid))
                            # 语音已发 ⇒ replies 清空跳过文字循环，但【档案必须落盘】
                            #   （原语音轮靠循环里的 append_history 落；清空会连带跳过 ⇒ 这里补）
                            append_history({
                                "seq": gen_seq(), "user_id": user_id,
                                "message": _orig_text or "",
                                "direction": "out",
                                "ts": datetime.now().isoformat(),
                                "src": "qq",
                                "audio": _voice_wav,
                            })
                            total = 0
                            replies = []
                        else:
                            _degrade_reason = _err
                if _degrade_reason is not None:
                    # ⛔ V2 核心：语音失败绝不允许整条消失 ⇒ 退回转录文字
                    _fallback = (_orig_text or "").strip()
                    log.warning("[语音] 语音失败 → 降级发文字（原因：%s）", _degrade_reason)
                    if _fallback:
                        replies = [_fallback]
                        total = 1
                        _voice_wav = None      # 降级成文字：档案里不该再挂 audio
                    else:
                        log.error("[语音] 语音失败且无转录文本，本轮无可发送内容")
                        replies = []
                        total = 0

            for i, text in enumerate(replies):
                if i > 0 and interval > 0:
                    await asyncio.sleep(min(interval, 10))
                if is_group:
                    await send_group_msg(ws, group_id, text)
                    log.info(f"[回复] → 群 {group_id} ({i+1}/{total}): {text}")
                else:
                    await send_private_msg(ws, user_id, text)
                    log.info(f"[回复] → {user_id} ({i+1}/{total}): {text}")
                # 逐条落盘出站记录（独立出站 seq，勿复用入站 seqs——
                # 旧版嵌套 for s in seqs 造成笛卡尔积：单回复×N条聚合消息=记N次，
                # 分条回复×单消息=同 seq 双写，历史区严重重复并诱发"自接话"观感）
                append_history({
                    "seq": gen_seq(), "user_id": user_id,
                    **( {"group_id": group_id} if is_group else {}),
                    "message": (_orig_text or text), "direction": "out",
                    "ts": datetime.now().isoformat(),
                    "src": "qq",
                    # T3（2026-10-16）：语音轮把 wav 落进档案 ⇒ 桌面/手机端历史能渲染语音条。
                    #   message 存【原文】不存 CQ 码（⛔ 核心设计 3）；语音只走 audio 字段。
                    #   ⚠️ 不变量：本记录不带 message_id ⇒ normalize_qq_record 原样返回、不吞字段
                    #      （若将来给 out 记录加 message_id，audio 会被吃掉，届时同步改那儿）。
                    **({"audio": _voice_wav} if _voice_wav else {}),
                })
            # 全部发送完成后统一标记已回复
            for s in seqs:
                if s:
                    mark_replied(user_id, s, group_id)

            RESPONSE_FILE.write_text("", encoding="utf-8")
        except Exception as e:
            log.error(f"结算失败: {e}")
            # 根治孤儿：发送中断(被踢/WS断)时 out 可能已逐条落盘但 mark_replied 未执行
            # → in 永远 unreplied → .pending.json 全量捞回 → brain 主动功能永久卡死(2026-09-09实测P0)
            # 中断批次宁可全部标记已回：损失=个别未发消息(下轮对话自然补齐)，
            # 孤儿代价=主动消息永不触发(远大于单条丢失)。mark_replied 内部有 status!=replied 保护。
            try:
                for s in (seqs or []):
                    if s:
                        mark_replied(user_id, s, group_id)
                log.info(f"[结算] 发送中断，已强制归档 seqs={seqs} 防孤儿")
            except Exception as e2:
                log.error(f"[结算] 强制归档也失败: {e2}")
            try:
                RESPONSE_FILE.write_text("", encoding="utf-8")
            except:
                pass


class MessageAggregator:
    """消息聚合器：按对话对象聚合同一窗口内的消息，窗口结束后统一通知 Marvis"""
    def __init__(self):
        self.buffers = {}  # key(user_id|group_id) -> {recs: [], first_ts: float, timer: None, deadline: float}

    def key_of(self, user_id, group_id):
        return f"{user_id}|{group_id or ''}"

    def add(self, rec):
        """追加一条入站记录；若该对话对象尚无聚合任务则启动窗口"""
        key = self.key_of(rec.get("user_id", 0), rec.get("group_id"))
        now = time.time()
        if key not in self.buffers:
            self.buffers[key] = {
                "recs": [],
                "first_ts": now,
                "timer": None,
                "deadline": now + AGGREGATE_MAX_WAIT
            }
        buf = self.buffers[key]
        buf["recs"].append(rec)
        # 已有 timer 则重置为完整窗口
        if buf["timer"]:
            buf["timer"].cancel()
        win = aggregate_window_seconds()            # 每条消息热读窗口：面板改完不用重启
        buf["window"] = win
        buf["timer"] = asyncio.get_event_loop().call_later(win, self.try_flush, key)

    def try_flush(self, key):
        """窗口到期检查：对方仍在输入则继续等待，否则真正 flush（方案三）"""
        buf = self.buffers.get(key)
        if not buf or not buf["recs"]:
            return
        now = time.time()
        user_id = buf["recs"][0].get("user_id", 0)
        group_id = buf["recs"][0].get("group_id")
        # 仅私聊生效：对方仍在输入且未超硬上限 → 继续等
        if not group_id and user_id and is_user_typing(user_id, now):
            if (now - buf["first_ts"]) < TYPING_MAX_WAIT:
                buf["timer"] = asyncio.get_event_loop().call_later(TYPING_CHECK_INTERVAL, self.try_flush, key)
                log.info(f"[输入状态] {user_id} 正在输入，等待 {TYPING_CHECK_INTERVAL}s 再检查")
                return
            log.info(f"[输入状态] {user_id} 已等满 {TYPING_MAX_WAIT}s 硬上限，强制结算")
        self.flush(key)

    def flush(self, key):
        """窗口结束：将缓冲消息打包为批量请求写入 .reply_request.json"""
        buf = self.buffers.pop(key, None)
        if not buf or not buf["recs"]:
            return
        recs = buf["recs"]
        user_id = recs[0].get("user_id", 0)
        group_id = recs[0].get("group_id")
        messages = []
        for r in recs:                        # 2026-10-25：reply_to 透传给 brain（与桌面对话同源）
            _m = {"seq": r["seq"], "message_id": r.get("message_id", ""), "message": r["message"], "ts": r["ts"]}
            if r.get("reply_to"):
                _m["reply_to"] = r["reply_to"]
            if r.get("images"):               # 2026-12-26 看图：图片附件透传给 brain
                _m["images"] = r["images"]
            messages.append(_m)
        req = {
            "user_id": user_id,
            "messages": messages,
            "timestamp": datetime.now().isoformat(),
            "message_type": "group" if group_id else "private",
            "batch": True,
            "via": "qq",     # 2026-12-27：一界模式下 brain 凭这个把 QQ 批归到「小手机（sim_phone）」
        }
        if group_id:
            req["group_id"] = group_id
        try:
            RESPONSE_FILE.write_text("", encoding="utf-8")
            REQUEST_FILE.write_text(json.dumps(req, ensure_ascii=False), encoding="utf-8")
            PING_FILE.touch()
            log.info(f"[聚合] {user_id} 批量 {len(messages)} 条（静默窗口 {buf.get('window', AGGREGATE_WINDOW)}s）→ 请求文件")
        except Exception as e:
            log.error(f"[聚合] 写请求失败: {e}")
        refresh_pending()


def _quoted_text(d, own_content=""):
    """取「引用回复」里的被引原文（2026-10-25 实测事件体）：
    官方 C2C_MESSAGE_CREATE 把被引原文放在 `msg_elements[].content`（message_type=103），
    退路是 `parallel_message.msg_nodes[].content`。`msg_idx`/`REFIDX_…` 是加密索引，⛔ 不能拿来发引用。
    取不到返回 ''；与自己的正文相同则视为误判，不加。"""
    out = []
    for el in (d.get("msg_elements") or []):
        t = (el.get("content") or "").strip()
        if t:
            out.append(t)
    if not out:
        for node in ((d.get("parallel_message") or {}).get("msg_nodes") or []):
            t = (node.get("content") or "").strip()
            if t:
                out.append(t)
    if not out:
        return ""
    s = " / ".join(out)
    if own_content and s == own_content.strip():
        return ""
    return s[:200]


def _handle_c2c(d, aggregator, is_dup):
    """T6 入站合成：官方 C2C_MESSAGE_CREATE → 她期望的 rec 形状。
    T3：openid → 整数 QQ 号（映射配置）；attachments 里的图片（image/*）立刻下载落盘 → rec.images。
    其他附件（语音/视频/文件）仍只记日志不落文本。"""
    openid = (d.get("author") or {}).get("id") or d.get("user_id")
    content = d.get("content") or ""
    # 2026-12-26 看图：图片附件 → 落盘成 images 列表（先落盘再判空：纯图无文字也要进）
    _atts = d.get("attachments") or []
    images = []
    for _a in _atts:
        _im = fetch_attachment_image(_a)
        if _im is not None:
            images.append(_im)
    if _atts and not images:
        log.warning("[官方] 入站带 attachments %d 个（非图片/无图，只落文本）: %r",
                    len(_atts), [a.get("filename") or a.get("url") for a in _atts])
    uid = openid_to_uid(openid)
    if uid is None:
        return
    # 引用回复（2026-10-25）：走软件**已有**的 reply_to 机制 —— brain 会把它转成
    # 「对方引用了「…」，然后说：」再喂模型（与桌面对话窗口 on_send 的引用同一条路）。
    # ⛔ 不再把引用拼进正文（拼过一版，历史里会留一段假对话文本）。
    _q = _quoted_text(d, content)
    if not content.strip() and not images:
        return
    if uid not in load_whitelist():
        log.info("[官方] %s 不在白名单，忽略", uid)
        return
    mid = d.get("id") or ""
    if is_dup("%s|%s|%s" % (mid, uid, content)):
        log.info("[去重] %s: %s", uid, content)
        return
    log.info("[收] %s: %s%s%s", uid, content,
             ("（图x%d）" % len(images)) if images else "",
             ("（引用：" + _q[:40] + "…）") if _q else "")
    # 1. 先落盘历史区（unreplied），保证不丢。⛔ message_id 必须非 None
    #    （_shared_serialize.py:283 靠它判定「原始记录 vs 窗口格式」）。
    rec = {
        "seq": gen_seq(),
        "user_id": uid,
        "message_id": mid,
        "message": content,
        "direction": "in",
        "status": "unreplied",
        "ts": datetime.now().isoformat(),
        "src": "qq",
        "message_type": "private",
    }
    if images:
        rec["images"] = images
    if _q:
        # who 只影响前端引用块的署名（'me'→他 / 其他→她）。官方事件不带被引作者，
        # 默认按「引她的话」渲染（绝大多数场景）。
        rec["reply_to"] = {"who": "her", "text": _q}
    append_history(rec)
    # 2. 进入聚合缓冲：窗口内多条消息打包，窗口结束统一通知 brain
    aggregator.add(rec)


async def main():
    acquire_lock()
    log.info("QQ Bridge v10 启动（官方 QQ Bot API v2 通道；业务层沿用 v8/v9）")
    # S2（2026-10-17）：代码/运行时两目录分离 —— 显式打出，供面板与人工核对（勿删）
    log.info("[路径] root_dir    = %s", ROOT)
    log.info("[路径] code_dir    = %s", CODE_DIR)
    log.info("[路径] runtime_dir = %s", RUNTIME_DIR)
    log.info("[路径] history_dir = %s", HISTORY_DIR)
    log.info("[官方] 凭据=%s 映射=%s", ENV_FILE.name, OPENID_MAP_FILE.name)
    # 启动时清空回复文件，防止残留旧回复被误发
    try:
        RESPONSE_FILE.write_text("", encoding="utf-8")
    except Exception:
        pass
    refresh_pending()
    # R4：msg_seq 从盘上读回（重启不归零，同一条消息二次回复不再撞 40054005）
    _MSG_SEQ.update(_load_msg_seq())
    log.info("[官方] msg_seq 已从 %s 读回 %d 条", _MSG_SEQ_FILE.name, len(_MSG_SEQ))
    # ⇒ 新 bridge 自己监听 3002（空 listener），换取 brain 零改动。
    listener = None
    try:
        listener = await asyncio.start_server(lambda r, w: None, "127.0.0.1", 3002)
        log.info("[在场] 本地 3002 监听已起（brain 据此判「QQ链(NapCat)」在场）")
    except OSError as e:
        log.warning("[在场] 3002 监听失败（%r）——NapCat 是否还在听？brain 会判离场", e)

    recent_keys = []
    aggregator = MessageAggregator()

    def is_dup(key):
        if key in recent_keys:
            return True
        recent_keys.append(key)
        if len(recent_keys) > 50:
            recent_keys.pop(0)
        return False

    # 官方会话状态（抄 ws_probe）：state 全进程只建一次（计数器不因重连重建而丢失）
    session_id, seq = None, None
    gateway = None
    state = {"seq": None, "ack": True, "beats": 0}

    while True:
        try:
            if gateway is None:
                gateway = await asyncio.to_thread(official_fetch_gateway)
                log.info("gateway=%s", gateway)

            ws_ctx = _ws_connect_kwargs(gateway)
            async with websockets.connect(gateway, open_timeout=10,
                                          close_timeout=5, **ws_ctx) as ws:
                hello = json.loads(await ws.recv())
                if hello.get("op") != 10:
                    raise RuntimeError("首包不是 op10 Hello: %r" % hello)
                hb_ms = int(hello["d"]["heartbeat_interval"])
                log.info("Hello op=10 heartbeat_interval=%sms → 心跳 %.1fs",
                         hb_ms, hb_ms * 0.8 / 1000.0)
                token = await asyncio.to_thread(official_tm().get)

                if session_id and seq is not None:          # 断线 → 先试 Resume
                    log.info("尝试 Resume session_id=%s seq=%s", session_id, seq)
                    await ws.send(json.dumps({"op": 6, "d": {
                        "token": "QQBot " + token,
                        "session_id": session_id, "seq": seq}}))
                else:                                        # 首次 → Identify
                    await ws.send(json.dumps({"op": 2, "d": {
                        "token": "QQBot " + token,
                        "intents": INTENT_GROUP_AND_C2C, "shard": [0, 1]}}))
                    log.info("已发 Identify op=2 intents=%d", INTENT_GROUP_AND_C2C)

                # 新连接重置回执位（防重连首拍误判 → 重连风暴，ws_probe 回修单同款）
                state["ack"] = True
                _prune_msg_seq()      # R4：状态文件只留最近 200 条
                hb = asyncio.create_task(_official_heartbeat(ws, hb_ms, state))
                send_task = asyncio.create_task(poll_send_requests(ws))
                settle_task = asyncio.create_task(settle_replies(ws))
                try:
                    async for raw in ws:
                        msg = json.loads(raw)
                        op = msg.get("op")
                        if op == 11:
                            state["ack"] = True
                        elif op == 0:                       # Dispatch
                            seq = msg.get("s")
                            state["seq"] = seq
                            t = msg.get("t")
                            d = msg.get("d") or {}
                            if t == "READY":
                                session_id = d.get("session_id")
                                log.info("READY session_id=%s user=%s",
                                         session_id, (d.get("user") or {}).get("id"))
                            elif t == "RESUMED":
                                log.info("RESUMED 成功（会话已恢复）")
                            elif t == "C2C_MESSAGE_CREATE":
                                _handle_c2c(d, aggregator, is_dup)
                            else:
                                log.info("[官方] Dispatch t=%s", t)
                        elif op == 9:
                            log.warning("[官方] 服务端要求重新 Identify（op9）")
                            session_id, seq = None, None
                            await asyncio.sleep(3)     # 与 ConnectionClosed 同级退避；⛔ 别省
                            break
                finally:
                    hb.cancel()
                    send_task.cancel()
                    settle_task.cancel()

        except KeyboardInterrupt:
            raise
        except (_ws_exc.InvalidURI,
                _ws_exc.InvalidHandshake) as e:
            # 网关地址本身不可用 → 地址作废重取（全文件仅此分支与初始化处允许 gateway=None，§0 坑 3）
            log.warning("[官方] 网关不可用：%r → 地址作废，5s 后重取", e)
            gateway = None
            await asyncio.sleep(5)
        except asyncio.TimeoutError:
            log.warning("[官方] 读超时，重连（Resume 优先）...")
            await asyncio.sleep(2)
        except _ws_exc.ConnectionClosed:
            log.warning("[官方] WebSocket 断开，重连（Resume 优先，网关地址保留）...")
            await asyncio.sleep(3)
        except Exception as e:
            log.error("[官方] 异常: %r → 5s 后重连", e)
            await asyncio.sleep(5)

    if listener:                       # 不可达（while True），仅声明所有权
        listener.close()


if __name__ == "__main__":
    asyncio.run(main())
