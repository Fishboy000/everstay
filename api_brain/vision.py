# -*- coding: utf-8 -*-
"""vision —— 「看图」：QQ 入站照片 → 主模型原生多模态看（2026-12-26）。

边界（同 state_frame / mood_state 惯例外挂）：
  · 纯工具：配置归一 / 媒体目录与清理 / 图片→data URL / 挑选与配额 / 重看计数。
  · 不调 LLM、不 import brain（brain 反向 import 本模块）。
  · 落盘状态：`api_brain/memories/vision_state.json`（日配额 + 重看计数）；
    原图：`companion-ui/聊天记录/媒体/`（随聊天记录，不入库）。

设计定稿（2026-12-26 与用户逐条敲定）：
  · 原图直送（token 实测与分辨率无关：512~4096 都是 1064 image tokens）；
    GIF 取首帧转 JPEG；单张 > max_file_mb 才压到长边 2048。
  · 批内最多 batch_max 张；同 hash 去重；单日 daily_max 张。
  · 重看：近 rewatch_window_min 分钟内、同图最多 rewatch_max 次（她输出 look:1 触发）。
  · keep_days 天后清掉媒体原图（历史里 saw 摘要不动）。
"""
import base64
import hashlib
import io
import json
import os
import threading
import time
from datetime import datetime
from pathlib import Path

from xlib.common import BASE_DIR, ROOT, log

try:                       # 仅 GIF 首帧 / 超大图压缩用；没有 Pillow 时其余路径照常
    from PIL import Image
except Exception:          # pragma: no cover
    Image = None

MEDIA_DIR = ROOT / "companion-ui" / "聊天记录" / "媒体"
STATE_FILE = BASE_DIR / "memories" / "vision_state.json"

DEFAULTS = {
    "enabled": True,          # 看图总开关（brain_config.vision.enabled，可热重载）
    "batch_max": 3,           # 一批最多看几张
    "daily_max": 50,          # 单日上限（超出只落占位，不再送图）
    "keep_days": 30,          # 原图保留天数
    "rewatch_window_min": 30, # 重看窗口
    "rewatch_max": 3,         # 同图重看上限
    "max_file_mb": 15,        # 超过才压到长边 2048
}

_LOCK = threading.Lock()

_MIME = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
         ".webp": "image/webp", ".gif": "image/gif"}


# ---------------------------------------------------------------- 配置
def vision_cfg(cfg) -> dict:
    """brain_config.vision → 归一 dict（缺省回落 DEFAULTS；数值夹范围，坏值不抛）。"""
    raw = (cfg or {}).get("vision") if isinstance(cfg, dict) else None
    out = dict(DEFAULTS)
    if isinstance(raw, dict):
        for k in DEFAULTS:
            if k in raw and raw[k] is not None:
                out[k] = raw[k]
    out["enabled"] = bool(out.get("enabled", True))
    for k, lo, hi in (("batch_max", 1, 10), ("daily_max", 1, 500), ("keep_days", 1, 3650),
                      ("rewatch_window_min", 1, 1440), ("rewatch_max", 0, 10),
                      ("max_file_mb", 1, 100)):
        try:
            v = int(out[k])
        except Exception:
            v = DEFAULTS[k]
        out[k] = max(lo, min(hi, v))
    return out


def provider_has_vision(provider) -> bool:
    """provider 配置声明 vision:true 才可看图（切到纯文本模型时自动退化）。"""
    try:
        return bool((provider or {}).get("vision"))
    except Exception:
        return False


# ---------------------------------------------------------------- 状态（日配额 + 重看计数）
def _today_str() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _load_state() -> dict:
    try:
        if STATE_FILE.exists():
            d = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return d
    except Exception:
        log.warning("[看图] vision_state 读取失败，按空状态处理")
    return {}


def _save_state(st: dict) -> None:
    try:
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = STATE_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(str(tmp), str(STATE_FILE))
    except Exception:
        log.warning("[看图] vision_state 写入失败", exc_info=True)


def day_count() -> int:
    st = _load_state()
    if st.get("date") != _today_str():
        return 0
    try:
        return int(st.get("day_count") or 0)
    except Exception:
        return 0


def note_viewed(n: int) -> None:
    """记今天看了 n 张图（日配额计数）。"""
    with _LOCK:
        st = _load_state()
        today = _today_str()
        if st.get("date") != today:
            st = {"date": today, "day_count": 0, "rewatch": st.get("rewatch") if isinstance(st.get("rewatch"), dict) else {}}
        try:
            st["day_count"] = int(st.get("day_count") or 0) + int(n)
        except Exception:
            st["day_count"] = int(n)
        _save_state(st)


def rewatch_count(h: str, cfg) -> int:
    v = vision_cfg(cfg)
    win = v["rewatch_window_min"] * 60
    now = time.time()
    rw = _load_state().get("rewatch")
    arr = rw.get(h) if isinstance(rw, dict) else None
    if not isinstance(arr, list):
        return 0
    out = 0
    for t in arr:
        try:
            if now - float(t) <= win:
                out += 1
        except Exception:
            continue
    return out


def can_rewatch(h: str, cfg) -> bool:
    return rewatch_count(h, cfg) < vision_cfg(cfg)["rewatch_max"]


def note_rewatch(h: str, cfg) -> None:
    """记一次重看（同图窗口内计数；顺手剪掉过期项）。"""
    v = vision_cfg(cfg)
    win = v["rewatch_window_min"] * 60
    now = time.time()
    with _LOCK:
        st = _load_state()
        rw = st.get("rewatch") if isinstance(st.get("rewatch"), dict) else {}
        arr = []
        for t in (rw.get(h) or []):
            try:
                if now - float(t) <= win:
                    arr.append(float(t))
            except Exception:
                continue
        arr.append(now)
        rw[h] = arr[-20:]
        # 清理其它过期键，防 state 越滚越大
        clean = {}
        for k, vv in rw.items():
            try:
                keep = [float(t) for t in vv if now - float(t) <= win]
            except Exception:
                keep = []
            if keep:
                clean[str(k)] = keep
        st["rewatch"] = clean
        if st.get("date") != _today_str():
            st["date"] = _today_str()
            st["day_count"] = 0
        _save_state(st)


# ---------------------------------------------------------------- 路径 / 转码
def abs_path(rel):
    """记录里的 images[].path（ROOT 相对 posix 路径）→ 绝对 Path；非法/越界 → None。"""
    s = str(rel or "").strip()
    if not s:
        return None
    if ".." in s.replace("\\", "/").split("/"):
        return None
    p = Path(s)
    if not p.is_absolute():
        p = ROOT / s
    try:
        rp = p.resolve()
        root_rp = ROOT.resolve()
        if rp != root_rp and root_rp not in rp.parents:
            return None
        return rp
    except Exception:
        return None


def image_data_url(path, max_file_mb=15):
    """图片文件 → data URL（原图直送；GIF 取首帧转 JPEG；超过 max_file_mb 才缩到长边 2048）。
    文件缺失/读坏/缺 Pillow 时返回 None（调用方当"看不到"处理）。"""
    p = Path(path)
    try:
        if not p.is_file():
            return None
        size = p.stat().st_size
        if size <= 0:
            return None
        ext = p.suffix.lower()
        raw = p.read_bytes()
        need_pil = (ext == ".gif") or (size > int(max_file_mb) * 1024 * 1024)
        if need_pil:
            if Image is None:
                log.warning("[看图] 需要转码(%.1fMB/%s)但缺 Pillow，跳过", size / 1048576.0, ext)
                return None
            im = Image.open(io.BytesIO(raw))
            if ext == ".gif":
                try:
                    im.seek(0)
                except Exception:
                    pass
            im = im.convert("RGB")
            if ext != ".gif":                      # 仅超大图才缩；原图保持分辨率
                w, h = im.size
                long_edge = max(w, h)
                if long_edge > 2048:
                    sc = 2048.0 / long_edge
                    im = im.resize((max(1, round(w * sc)), max(1, round(h * sc))), Image.LANCZOS)
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=90)
            raw = buf.getvalue()
            mime = "image/jpeg"
        else:
            mime = _MIME.get(ext) or "image/jpeg"
        return "data:%s;base64,%s" % (mime, base64.b64encode(raw).decode("ascii"))
    except Exception:
        log.warning("[看图] 图片转 data URL 失败: %s", path, exc_info=True)
        return None


# ---------------------------------------------------------------- 批内挑选
def _vision_mode_ok(mode) -> bool:
    """看图按哪个载体开：两界=只有 online；一界（没有线上线）=手机联系 sim_phone。"""
    m = str(mode or "")
    if m == "online":
        return True
    if m == "sim_phone":
        try:
            w = json.loads((BASE_DIR / "world.json").read_text(encoding="utf-8"))
            if isinstance(w, dict) and str(w.get("mode") or "").strip().lower() in ("one", "same", "single"):
                return True
        except Exception:
            pass
    return False


def collect_images(messages_in, cfg, mode, provider):
    """本轮批内图片 → (send, meta)。

    send: [{"msg_index", "seq", "hash", "path", "sticker", "data_url"}]
    meta: {"on", "seen", "skipped_dup", "skipped_limit", "skipped_daily", "missing"}

    门：vision.enabled 且 载体允许看图（两界=online / 一界=sim_phone）且 provider.vision 才看（面对面/文本模型一律不看）。
    """
    v = vision_cfg(cfg)
    on = bool(v["enabled"] and _vision_mode_ok(mode) and provider_has_vision(provider))
    meta = {"on": on, "seen": 0, "skipped_dup": 0, "skipped_limit": 0,
            "skipped_daily": 0, "missing": 0}
    send = []
    if not on:
        return send, meta
    seen_hash = set()
    used_today = day_count()
    for mi, m in enumerate(messages_in or []):
        if not isinstance(m, dict):
            continue
        for im in (m.get("images") or []):
            if not isinstance(im, dict):
                continue
            if im.get("error"):
                meta["missing"] += 1
                continue
            p = abs_path(im.get("path"))
            if p is None or not p.is_file():
                meta["missing"] += 1
                continue
            h = str(im.get("hash") or "").strip()
            if not h:
                try:
                    h = hashlib.md5(p.read_bytes()).hexdigest()[:12]
                except Exception:
                    h = p.name
            if h in seen_hash:
                meta["skipped_dup"] += 1
                continue
            seen_hash.add(h)
            if len(send) >= v["batch_max"]:
                meta["skipped_limit"] += 1
                continue
            if used_today + len(send) >= v["daily_max"]:
                meta["skipped_daily"] += 1
                continue
            du = image_data_url(p, v["max_file_mb"])
            if not du:
                meta["missing"] += 1
                continue
            send.append({"msg_index": mi, "seq": str(m.get("seq") or ""), "hash": h,
                         "path": str(p), "sticker": bool(im.get("sticker")), "data_url": du})
    meta["seen"] = len(send)
    return send, meta


# ---------------------------------------------------------------- 最近一张可重看的图
def _parse_dt(s):
    try:
        return datetime.fromisoformat(str(s))
    except Exception:
        return None


def find_recent_image(recs, now, cfg):
    """最近 rewatch_window_min 分钟内、仍可重看的入站照片 → dict 或 None。

    recs：历史原始记录（时序，direction/message/ts/images/saw）；
    只看 direction=in 且带 images 的记录；窗口外直接停（更早只会更早）。
    """
    v = vision_cfg(cfg)
    if v["rewatch_max"] <= 0 or not recs:
        return None
    win = v["rewatch_window_min"] * 60
    now_dt = now if isinstance(now, datetime) else datetime.now()
    for r in reversed(list(recs or [])):
        if not isinstance(r, dict):
            continue
        if str(r.get("direction") or "") != "in":
            continue
        imgs = r.get("images") or []
        if not imgs:
            continue
        dt = _parse_dt(r.get("ts"))
        if dt is None:
            continue
        try:
            age = (now_dt - dt).total_seconds()
        except Exception:
            continue
        if age > win:
            return None              # 这条都超窗了，更早的更不用说
        if age < -300:
            continue                 # 时钟异常的 future 记录不认
        picked = None
        for im in reversed(imgs):    # 同条多图取最后一张（最近）
            if not isinstance(im, dict) or im.get("error"):
                continue
            p = abs_path(im.get("path"))
            if p is None or not p.is_file():
                continue
            h = str(im.get("hash") or "").strip() or p.name
            if not can_rewatch(h, cfg):
                continue
            picked = {"hash": h, "path": str(p), "abs": p,
                      "saw": str(r.get("saw") or "").strip(), "ts": r.get("ts")}
            break
        if picked:
            return picked
    return None


# ---------------------------------------------------------------- 清理
def cleanup_media(cfg) -> int:
    """删除超过 keep_days 天的原图；顺手清理过期重看计数。返回删除的文件数。"""
    v = vision_cfg(cfg)
    keep = int(v["keep_days"]) * 86400
    now = time.time()
    n = 0
    try:
        if MEDIA_DIR.exists():
            for p in MEDIA_DIR.iterdir():
                try:
                    if p.is_file() and (now - p.stat().st_mtime) > keep:
                        p.unlink()
                        n += 1
                except Exception:
                    continue
    except Exception:
        log.warning("[看图] 清理媒体目录失败", exc_info=True)
    # 过期重看计数
    try:
        win = int(v["rewatch_window_min"]) * 60
        with _LOCK:
            st = _load_state()
            rw = st.get("rewatch")
            if isinstance(rw, dict):
                clean = {}
                for k, vv in rw.items():
                    keep_t = []
                    for t in (vv or []):
                        try:
                            if now - float(t) <= win:
                                keep_t.append(float(t))
                        except Exception:
                            continue
                    if keep_t:
                        clean[str(k)] = keep_t
                if clean != rw:
                    st["rewatch"] = clean
                    _save_state(st)
    except Exception:
        log.warning("[看图] 清理重看计数失败", exc_info=True)
    return n