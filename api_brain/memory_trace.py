# -*- coding: utf-8 -*-
"""memory_trace —— 记忆网络节点 → 原始事件 → 原始聊天消息 的精确溯源（2026-12-25）

链路：
  记忆网络节点.source = ["evt:YYYY-MM-DD:HH:MM:N", ...]
    → 原始事件.md（活跃池）/ 原始事件-归档/YYYY-MM.md（归档，行尾带 `<!-- evt:... -->`）
    → 原始事件-来源.jsonl（event_id / line_hash → msg_refs，如 ["main:1798118058165"]）
    → 聊天记录/<uid>.jsonl（main）或 <uid>_sim.jsonl（sim），按 seq 精确取消息

设计约束：
- 旧数据没有新字段（无来源索引、无 msg_refs、无旁路 meta）时不能崩，只显示能解析到的部分；
- 找不到就明确返回原因（unlinked_reason / note），绝不编造引用；
- 只读；不写网络/不调模型；jsonl 索引按 mtime+size 缓存。
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
from datetime import datetime
from pathlib import Path

from xlib import event_pool
from xlib.clock import local_now

# 开源解耦 W4：默认 uid/角色名从配置读（缺省兜底示例角色）。
try:
    from xlib.llm import load_config
    _c0, _p0, _pe0 = load_config()
    _TRACE_SELF = str((_p0 or {}).get("name") or "小满")
    _TRACE_NICK = str((_c0.get("impression_card") or {}).get("nick") or "主人")
    _TRACE_UID = str((_c0.get("user") or {}).get("qq_id") or "10000")
except Exception:
    _TRACE_SELF, _TRACE_NICK, _TRACE_UID = "小满", "主人", "10000"

BASE_DIR = Path(__file__).resolve().parent                      # api_brain
ROOT_DIR = BASE_DIR.parent                                      # 项目根
DEFAULT_MEM_DIR = ROOT_DIR / "companion-ui" / "记忆"
DEFAULT_CHAT_DIR = ROOT_DIR / "companion-ui" / "聊天记录"
DEFAULT_UID = _TRACE_UID
SOURCE_INDEX_NAME = "原始事件-来源.jsonl"

# [ref=main:1798118058165]（模型输入里的稳定引用标记）
REF_TOKEN_RE = re.compile(r"\[ref=([A-Za-z0-9_]+):([^\]\s]+)\]")
# 单独的引用值：main:1798118058165 / [ref=main:1798118058165] / ref=main:1798118058165
REF_VALUE_RE = re.compile(r"^(?:\[?ref=)?([A-Za-z0-9_]+):([^\]\s]+)\]?$")
_EVT_COMMENT_RE = re.compile(r"\s*<!--\s*(evt:[^>]+?)\s*-->\s*$")
_FLOW_DATE_RE = r"^## %s\s*$.*?(?=^## \d{4}-\d{2}-\d{2}|\Z)"
_FLOW_LINE_RE = re.compile(r"^\[(\d{1,2}:\d{2})\]\s*([^:：]+)[:：]\s*(.*)$")

_APPEND_LOCK = threading.Lock()
_CACHE_LOCK = threading.Lock()
_CHAT_CACHE = {}
_EVENT_CACHE = {}
_META_CACHE = {}
_SOURCE_CACHE = {}


def _sha1_16(s: str) -> str:
    return hashlib.sha1(str(s).encode("utf-8", errors="ignore")).hexdigest()[:16]


# ---------------- 原始事件行工具 ----------------

def parse_evt_comment(line) -> str:
    """行尾 `<!-- evt:... -->` → event_id；没有返回空串。"""
    m = _EVT_COMMENT_RE.search(str(line or "").rstrip())
    return m.group(1).strip() if m else ""


def strip_evt_comment(line) -> str:
    s = _EVT_COMMENT_RE.sub("", str(line or "").rstrip())
    return s.strip()


def clean_event_line(line) -> str:
    """去掉 evt 注释与行首 `- `，用于 hash 与正文比较。"""
    s = strip_evt_comment(line)
    if s.startswith("- "):
        s = s[2:].strip()
    return s


def line_hash(line) -> str:
    return _sha1_16(clean_event_line(line))


def make_event_id(date_str, time_str, seq) -> str:
    t = str(time_str or "").strip()
    if not re.fullmatch(r"\d{2}:\d{2}", t):
        t = "--:--"
    return "evt:%s:%s:%d" % (str(date_str)[:10], t, int(seq))


def parse_event_id(event_id):
    """evt:YYYY-MM-DD:HH:MM:N → (date, time, seq)；解析不了返回 ({}, '', 0)。"""
    m = re.match(r"^evt:(\d{4}-\d{2}-\d{2}):(\d{2}:\d{2}|--:--):(\d+)$", str(event_id or ""))
    if m:
        try:
            return m.group(1), m.group(2), int(m.group(3))
        except Exception:
            return m.group(1), m.group(2), 0
    return "", "", 0


# ---------------- 消息引用 ----------------

def make_ref(key: str, seq) -> str:
    return "%s:%s" % (str(key or "main"), str(seq or "").strip())


def parse_ref(ref):
    """'main:123' / '[ref=main:123]' → (key, seq)；非法返回 None。"""
    m = REF_VALUE_RE.match(str(ref or "").strip())
    if not m:
        return None
    return m.group(1), m.group(2)


def extract_refs(text) -> list[str]:
    """从模型输入文本里抽出所有 [ref=key:seq] → ['key:seq', ...]（保序去重）。"""
    out = []
    for m in REF_TOKEN_RE.finditer(str(text or "")):
        r = "%s:%s" % (m.group(1), m.group(2))
        if r not in out:
            out.append(r)
    return out


def normalize_ref_list(values, allowed=None) -> list[str]:
    """把模型给的 msg_refs 清洗成合法引用列表；allowed 给定时只保留其中出现过的。"""
    if values is None:
        return []
    if isinstance(values, str):
        parts = re.split(r"[\s,，;；]+", values.strip())
    elif isinstance(values, (list, tuple)):
        parts = [str(x).strip() for x in values]
    else:
        return []
    out = []
    for p in parts:
        if not p:
            continue
        m = REF_VALUE_RE.match(p.strip().strip('"\'`').strip())
        if not m:
            continue
        r = "%s:%s" % (m.group(1), m.group(2))
        if allowed is not None and r not in allowed:
            continue
        if r not in out:
            out.append(r)
        if len(out) >= 8:
            break
    return out


# ---------------- 聊天 jsonl 索引 ----------------

def _is_skipped_jsonl(name: str) -> bool:
    n = str(name or "")
    return (".meta." in n) or (".bak" in n) or n.endswith(".tmp")


def _key_for_filename(name: str) -> str:
    return "sim" if str(name or "").endswith("_sim.jsonl") else "main"


def _ts_date_sec(ts):
    """ts → (date, 当日秒数)；解析失败 ('', -1)。"""
    m = re.match(r"^(\d{4}-\d{2}-\d{2})[T ](\d{2}):(\d{2})(?::(\d{2}))?", str(ts or ""))
    if not m:
        return "", -1
    try:
        return m.group(1), int(m.group(2)) * 3600 + int(m.group(3)) * 60 + int(m.group(4) or 0)
    except Exception:
        return m.group(1), -1


def _hhmm_sec(hhmm) -> int:
    try:
        h, m = str(hhmm or "").split(":")[:2]
        return int(h) * 3600 + int(m) * 60
    except Exception:
        return -1


def _norm_msg(s) -> str:
    return str(s or "").replace("\r\n", "\n").replace("\r", "\n").strip()


def _load_chat_index(chat_dir, uid=None):
    """加载聊天记录目录下所有 jsonl 的索引：按文件 (mtime_ns, size) 缓存。"""
    d = Path(chat_dir)
    if not d.exists():
        return {"files": {}, "by_date": {}, "seq_keys": {}, "sig": ()}
    sig = []
    try:
        for p in sorted(d.glob("*.jsonl")):
            if _is_skipped_jsonl(p.name):
                continue
            try:
                st = p.stat()
                sig.append((p.name, st.st_mtime_ns, st.st_size))
            except Exception:
                continue
    except Exception:
        sig = []
    sig = tuple(sig)
    key_cache = str(d.resolve()) if d.exists() else str(d)
    with _CACHE_LOCK:
        cached = _CHAT_CACHE.get(key_cache)
        if cached and cached.get("sig") == sig:
            return cached
    files, by_date, seq_keys = {}, {}, {}
    for name, _mt, _sz in sig:
        p = d / name
        fkey = _key_for_filename(name)
        byseq = {}
        try:
            with open(p, "r", encoding="utf-8", errors="ignore") as fh:
                for ln in fh:
                    ln = ln.strip()
                    if not ln:
                        continue
                    try:
                        rec = json.loads(ln)
                    except Exception:
                        continue
                    if not isinstance(rec, dict):
                        continue
                    seq = str(rec.get("seq") or "").strip()
                    if not seq:
                        continue
                    byseq[seq] = rec
                    seq_keys.setdefault(seq, []).append((fkey, name))
                    date, sec = _ts_date_sec(rec.get("ts"))
                    if date:
                        direction = "out" if str(rec.get("direction")) == "out" else "in"
                        by_date.setdefault((date, direction), []).append((sec, fkey, rec))
        except Exception:
            continue
        files[fkey] = {"path": p, "name": name, "by_seq": byseq}
    # 兼容旧 main 文件名不是 <uid>.jsonl 的情况：额外保存按文件名的映射
    idx = {"files": files, "by_date": by_date, "seq_keys": seq_keys, "sig": sig}
    with _CACHE_LOCK:
        _CHAT_CACHE[key_cache] = idx
    return idx


def _resolve_file_entry(idx, fkey, uid=None):
    """按 ref 的 key 找文件条目；main/sim 找不到时按 uid 或首个同类文件兜底。"""
    files = idx.get("files") or {}
    if fkey in files:
        return fkey, files[fkey]
    # 兼容：fkey 直接是文件名
    for k, f in files.items():
        if f.get("name") == fkey:
            return k, f
    # 按 uid / 命名规则猜文件
    file_map = {f.get("name"): (k, f) for k, f in files.items()}
    cands = []
    if uid:
        cands.append(f"{uid}_sim.jsonl" if fkey == "sim" else f"{uid}.jsonl")
    cands.append(f"{DEFAULT_UID}_sim.jsonl" if fkey == "sim" else f"{DEFAULT_UID}.jsonl")
    for nm in cands:
        if nm in file_map:
            return file_map[nm]
    # 同类兜底
    for k, f in files.items():
        if (k == "sim") == (fkey == "sim"):
            return k, f
    return None, None


def resolve_ref(ref, chat_dir=None, self_name=_TRACE_SELF, nick=_TRACE_NICK, uid=None):
    """'main:1798...' → 原始消息 dict；找不到返回 None。"""
    parsed = parse_ref(ref)
    if not parsed:
        return None
    fkey, seq = parsed
    idx = _load_chat_index(chat_dir or DEFAULT_CHAT_DIR, uid)
    k, f = _resolve_file_entry(idx, fkey, uid)
    rec = None
    if f:
        rec = (f.get("by_seq") or {}).get(seq)
    if rec is None:
        # seq 在另一个文件里（调用方 key 没写准）→ 兜底跨文件找
        for kk, ff in (idx.get("files") or {}).items():
            r2 = (ff.get("by_seq") or {}).get(seq)
            if r2 is not None:
                k, f, rec = kk, ff, r2
                break
    if rec is None:
        return None
    direction = "out" if str(rec.get("direction")) == "out" else "in"
    return {
        "ref": make_ref(k, seq),
        "file": (f or {}).get("name", ""),
        "file_key": k,
        "seq": str(rec.get("seq") or seq),
        "ts": rec.get("ts") or "",
        "direction": direction,
        "sender": self_name if direction == "out" else (nick or "他"),
        "message": rec.get("message") or "",
        "message_id": rec.get("message_id") or "",
        "user_id": rec.get("user_id"),
        "world": rec.get("world") or rec.get("src") or "",
    }


def find_ref_by_seq(seq, chat_dir=None, prefer_key=None, uid=None):
    """按 seq 在 jsonl 里定位消息 → (ref, key, record)；找不到 (None, '', None)。"""
    seq = str(seq or "").strip()
    if not seq:
        return None, "", None
    idx = _load_chat_index(chat_dir or DEFAULT_CHAT_DIR, uid)
    keys = []
    if prefer_key and prefer_key in (idx.get("files") or {}):
        keys.append(prefer_key)
    for k in idx.get("files") or {}:
        if k not in keys:
            keys.append(k)
    for k in keys:
        rec = ((idx["files"][k].get("by_seq") or {}).get(seq))
        if rec is not None:
            return make_ref(k, seq), k, rec
    return None, "", None


def match_message_ref(chat_dir, date, hhmm, content, role, uid=None,
                      prefer_key=None, out_window_sec=1800, in_window_sec=900):
    """旧数据/出站兼容：按 日期+时刻+正文 在 jsonl 里找对应消息 → ref 或 None。"""
    d = str(date or "")[:10]
    content = _norm_msg(content)
    if not d or not content:
        return None
    idx = _load_chat_index(chat_dir or DEFAULT_CHAT_DIR, uid)
    direction = "out" if str(role) == "out" else "in"
    win = out_window_sec if direction == "out" else in_window_sec
    tsec = _hhmm_sec(hhmm)
    cands = []
    for (dd, dirn), rows in (idx.get("by_date") or {}).items():
        if dd != d or dirn != direction:
            continue
        for sec, fkey, rec in rows:
            msg = _norm_msg(rec.get("message"))
            if not msg:
                continue
            exact = (msg == content)
            prefix = (not exact) and msg.startswith(content) and len(content) >= 4
            if not (exact or prefix):
                continue
            diff = abs(sec - tsec) if (sec >= 0 and tsec >= 0) else 0
            # 跨零点兜底
            if sec >= 0 and tsec >= 0:
                diff = min(diff, abs(86400 - diff))
            elif tsec < 0:
                diff = 0
            if diff > win:
                continue
            score = (0 if exact else 1, diff,
                     0 if (not prefer_key or fkey == prefer_key) else 1,
                     str(rec.get("seq") or ""))
            cands.append((score, fkey, rec))
    if not cands:
        return None
    cands.sort(key=lambda x: x[0])
    _score, fkey, rec = cands[0]
    return make_ref(fkey, rec.get("seq"))


# ---------------- 流水 md 旁路索引（QQ聊天记录.meta.jsonl） ----------------

def flow_meta_path(md_path) -> Path:
    p = Path(md_path)
    return p.with_name(p.stem + ".meta.jsonl")


def _section_text(text, date):
    m = re.search(_FLOW_DATE_RE % re.escape(str(date)), str(text or ""), re.M | re.S)
    return m.group(0) if m else ""


def flow_section_lines(text, date):
    """流水 md 某天的正文物理行（去空行、去 ## 头）—— 与 _midmem_take_* 同口径。"""
    sec = _section_text(text, date)
    if not sec:
        return None
    return [l.strip() for l in sec.splitlines()
            if l.strip() and not l.strip().startswith("##")]


def count_flow_slots(text, date) -> int:
    lines = flow_section_lines(text, date)
    return len(lines) if lines else 0


def _load_flow_meta(md_path):
    p = flow_meta_path(md_path)
    if not p.exists():
        return []
    try:
        st = p.stat()
        sig = (st.st_mtime_ns, st.st_size)
    except Exception:
        return []
    key = str(p.resolve())
    with _CACHE_LOCK:
        cached = _META_CACHE.get(key)
        if cached and cached.get("sig") == sig:
            return cached.get("records") or []
    recs = []
    try:
        with open(p, "r", encoding="utf-8", errors="ignore") as fh:
            for ln in fh:
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    rec = json.loads(ln)
                except Exception:
                    continue
                if isinstance(rec, dict):
                    recs.append(rec)
    except Exception:
        recs = []
    with _CACHE_LOCK:
        _META_CACHE[key] = {"sig": sig, "records": recs}
    return recs


def append_flow_meta(md_path, records):
    """把流水行↔消息引用映射追加到旁路索引（append-only jsonl）。"""
    recs = [r for r in (records or []) if isinstance(r, dict)]
    if not recs:
        return 0
    p = flow_meta_path(md_path)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        blob = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in recs)
        with _APPEND_LOCK:
            with open(p, "a", encoding="utf-8", newline="\n") as fh:
                fh.write(blob)
        with _CACHE_LOCK:
            _META_CACHE.pop(str(p.resolve()), None)
        return len(recs)
    except Exception:
        return 0


def _resolve_in_ref(m, date, hhmm, msg, chat_dir, uid=None):
    """入站消息 dict（可能带 seq/ts/message_id/world/_hist_file）→ (ref, key, rec)。"""
    seq = str(m.get("seq") or "").strip()
    prefer_key = None
    hfile = str(m.get("_hist_file") or "").strip()
    if hfile:
        prefer_key = _key_for_filename(hfile)
    elif str(m.get("world") or "") in ("sim_face", "sim_phone"):
        prefer_key = "sim"
    if seq:
        ref, key, rec = find_ref_by_seq(seq, chat_dir, prefer_key=prefer_key, uid=uid)
        if ref:
            return ref, key, rec
        # jsonl 里暂时还没有该 seq（理论不会）→ 仍保留候选引用，便于后补解析
        k = prefer_key or "main"
        return make_ref(k, seq), k, None
    ref = match_message_ref(chat_dir, date, hhmm, msg, "in", uid=uid, prefer_key=prefer_key)
    if ref:
        parsed = parse_ref(ref)
        key = parsed[0] if parsed else "main"
        idx = _load_chat_index(chat_dir or DEFAULT_CHAT_DIR, uid)
        _k, f = _resolve_file_entry(idx, key, uid)
        rec = ((f or {}).get("by_seq") or {}).get(parsed[1] if parsed else "")
        return ref, key, rec
    return None, "", None


def resolve_in_message_ref(m, date, hhmm, msg, chat_dir=None, uid=None):
    """入站消息引用解析（供快照/缓冲元信息复用）：→ {ref,file_key,seq,ts,message_id}。"""
    ref, key, rec = _resolve_in_ref(m, date, hhmm, msg, chat_dir or DEFAULT_CHAT_DIR, uid=uid)
    out = {"ref": ref or "", "file_key": key or ""}
    if rec:
        out.update({
            "seq": str(rec.get("seq") or ""),
            "ts": rec.get("ts") or "",
            "message_id": rec.get("message_id") or "",
        })
    return out


def build_flow_exchange(md_path, date, in_msgs, out_texts, nick, self_name,
                        chat_dir=None, now_hhmm="", out_refs=None, uid=None):
    """为一次 archive_exchange 生成「要写进流水 md 的行」+「旁路引用映射」。

    line_start/line_end 是该消息在流水 md 当天分节里的物理行号（1 起、非空行计数）；
    多行消息（sim 面对面常见）按物理行覆盖，读取时同一引用可挂到续行。
    返回 (lines, meta_records)：lines 与旧 archive_exchange 的格式逐字一致（含空消息占位）。
    """
    md_path = Path(md_path)
    chat_dir = Path(chat_dir) if chat_dir else DEFAULT_CHAT_DIR
    base = 0
    try:
        if md_path.exists():
            base = count_flow_slots(md_path.read_text(encoding="utf-8", errors="ignore"), date)
    except Exception:
        base = 0
    now_iso = local_now().isoformat(timespec="seconds")
    slot = base
    lines, out_recs = [], []

    def _add(role, m_nick, hhmm, text, ref, key, rec, match=True):
        nonlocal slot
        line = f"[{hhmm}] {m_nick}: {text}"
        lines.append(line)
        parts = [x for x in line.splitlines() if x.strip()]
        if not parts:
            parts = [line.strip()]
        rec_out = {
            "date": date, "role": role, "nick": m_nick, "hhmm": hhmm,
            "text": text, "line_start": slot + 1, "line_end": slot + len(parts),
            "line_hashes": [_sha1_16(x.strip()) for x in parts],
            "recorded_at": now_iso,
        }
        if ref:
            rec_out["ref"] = ref
            rec_out["file_key"] = key
            if rec:
                try:
                    _idx = _load_chat_index(chat_dir, uid)
                    _k, _f = _resolve_file_entry(_idx, key, uid)
                    rec_out["file"] = (_f or {}).get("name", "")
                except Exception:
                    rec_out["file"] = ""
                rec_out["seq"] = str(rec.get("seq") or "")
                rec_out["ts"] = rec.get("ts") or ""
                rec_out["message_id"] = rec.get("message_id") or ""
                rec_out["direction"] = "out" if str(rec.get("direction")) == "out" else "in"
        elif match:
            rec_out["ref"] = ""
            rec_out["match"] = {"date": date, "hhmm": hhmm, "text": text, "role": role}
        out_recs.append(rec_out)
        slot += len(parts)

    for m in (in_msgs or []):
        if not isinstance(m, dict):
            m = {"message": str(m)}
        text = str(m.get("message", ""))
        hhmm = str(m.get("ts", ""))[11:16] or now_hhmm
        ref, key, rec = _resolve_in_ref(m, date, hhmm, text, chat_dir, uid=uid)
        _add("in", nick, hhmm, text, ref, key, rec)

    out_srcs = list(out_refs or [])
    for i, t in enumerate(out_texts or []):
        text = str(t)
        src = out_srcs[i] if i < len(out_srcs) and isinstance(out_srcs[i], dict) else None
        hhmm = str((src or {}).get("ts", ""))[11:16] or now_hhmm
        ref, key, rec = None, "", None
        if src:
            seq = str(src.get("seq") or "").strip()
            prefer = _key_for_filename(src.get("_hist_file", "")) if src.get("_hist_file") else None
            if str(src.get("world") or "") in ("sim_face", "sim_phone"):
                prefer = "sim"
            if seq:
                ref, key, rec = find_ref_by_seq(seq, chat_dir, prefer_key=prefer, uid=uid)
                if not ref:
                    k = prefer or "main"
                    ref, key = make_ref(k, seq), k
            else:
                ref = match_message_ref(chat_dir, date, hhmm,
                                        src.get("message", text), "out", uid=uid)
                if ref:
                    p = parse_ref(ref)
                    key = p[0] if p else ""
        # 出站常常在 archive_exchange 时还没落 jsonl：先记 match 提示，取料/溯源时再按 日期+时刻+正文 解析
        _add("out", self_name, hhmm, text, ref, key, rec, match=True)
    return lines, out_recs


def build_flow_meta_records(md_path, date, in_msgs, out_texts, nick, self_name,
                            chat_dir=None, now_hhmm="", out_refs=None, uid=None):
    """兼容入口：只要旁路映射记录。"""
    return build_flow_exchange(md_path, date, in_msgs, out_texts, nick, self_name,
                               chat_dir=chat_dir, now_hhmm=now_hhmm,
                               out_refs=out_refs, uid=uid)[1]


def flow_lines_with_refs(md_path, date, chat_dir=None, self_name=_TRACE_SELF,
                         nick=_TRACE_NICK, uid=None):
    """读流水 md 某天 → [{text, ref, role, nick, hhmm, source}]，带稳定 [ref=...] 标记。

    优先用旁路 meta 精确映射；旧流水没有 meta 时按 日期+时刻+正文 兜底匹配；
    仍匹配不到 → ref=""（不编造）。
    """
    p = Path(md_path)
    if not p.exists():
        return None
    try:
        text = p.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return None
    lines = flow_section_lines(text, date)
    if not lines:
        return None
    chat_dir = Path(chat_dir) if chat_dir else DEFAULT_CHAT_DIR
    meta = [r for r in _load_flow_meta(p) if str(r.get("date") or "") == str(date)]
    by_slot, used_meta = {}, set()
    for mi, rec in enumerate(meta):
        try:
            s = int(rec.get("line_start") or 0)
            e = int(rec.get("line_end") or s)
        except Exception:
            continue
        hashes = rec.get("line_hashes") or []
        ok = s >= 1 and e >= s
        for off, slot in enumerate(range(s, e + 1)):
            if slot - 1 >= len(lines) or off >= len(hashes):
                ok = False
                break
            if _sha1_16(lines[slot - 1].strip()) != str(hashes[off]):
                ok = False
                break
        if ok:
            for slot in range(s, e + 1):
                by_slot[slot] = (mi, rec)
            used_meta.add(mi)
    # 首行 hash 兜底（行号错位时）
    first_hash = {}
    for mi, rec in enumerate(meta):
        if mi in used_meta:
            continue
        hs = rec.get("line_hashes") or []
        if hs:
            first_hash.setdefault(str(hs[0]), []).append((mi, rec))
    out = []
    prev = None
    for i, line in enumerate(lines, 1):
        rec = None
        hit = by_slot.get(i)
        if hit:
            _mi, rec = hit
        else:
            for mi, r in first_hash.get(_sha1_16(line), []):
                if mi not in used_meta:
                    rec = r
                    used_meta.add(mi)
                    break
        ref, role, hhmm, mnick = "", "", "", ""
        lmatch = _FLOW_LINE_RE.match(line)
        if lmatch:
            hhmm, mnick, content = lmatch.group(1), lmatch.group(2).strip(), lmatch.group(3)
            role = "out" if mnick == self_name else "in"
        if rec is not None:
            role = rec.get("role") or role
            hhmm = rec.get("hhmm") or hhmm
            mnick = rec.get("nick") or mnick
            ref = str(rec.get("ref") or "").strip()
            if not ref:
                m_text = rec.get("text")
                if m_text:
                    ref = match_message_ref(chat_dir, date, hhmm, m_text, role or "in", uid=uid) or ""
        elif lmatch and role:
            # 旧流水兜底：内容可能是多行消息的首行（prefix 匹配）
            prefer = "sim" if role == "out" and prev and prev.get("role") == "out" else None
            ref = match_message_ref(chat_dir, date, hhmm, lmatch.group(3), role,
                                    uid=uid, prefer_key=prefer) or ""
        elif prev and prev.get("ref"):
            # 多行消息的续行（旧流水没有 meta）→ 继承上一条引用
            ref = prev.get("ref", "")
        entry = {"text": line, "ref": ref, "role": role,
                 "nick": mnick, "hhmm": hhmm,
                 "source": "meta" if rec is not None else ("match" if ref else "")}
        out.append(entry)
        prev = entry
    return out


# ---------------- 原始事件索引 ----------------

def _event_file_sig(pool_path: Path, archive_dir: Path):
    sig = []
    for p in [pool_path] + sorted(archive_dir.glob("*.md")) if archive_dir.exists() else [pool_path]:
        try:
            if p.exists():
                st = p.stat()
                sig.append((p.name, str(p), st.st_mtime_ns, st.st_size))
        except Exception:
            continue
    return tuple(sig)


def _add_event(by_id, eid, date, line, location, file_name, seq):
    if not eid:
        return
    if eid in by_id:
        return
    clean = strip_evt_comment(line)
    info = event_pool.parse_item(clean) or {}
    d = date or parse_event_id(eid)[0]
    by_id[eid] = {
        "event_id": eid,
        "date": d,
        "time": info.get("time") or parse_event_id(eid)[1],
        "who": info.get("who") or "",
        "body": info.get("body") or "",
        "raw_line": clean,
        "location": location,
        "file": file_name,
        "seq": seq,
    }


def _load_event_index(mem_dir, pool_path=None, archive_dir=None):
    mem_dir = Path(mem_dir)
    pool_path = Path(pool_path) if pool_path else mem_dir / "原始事件.md"
    archive_dir = Path(archive_dir) if archive_dir else mem_dir / event_pool.ARCHIVE_DIR_NAME
    sig = _event_file_sig(pool_path, archive_dir)
    key = str(mem_dir.resolve()) if mem_dir.exists() else str(mem_dir)
    with _CACHE_LOCK:
        cached = _EVENT_CACHE.get(key)
        if cached and cached.get("sig") == sig:
            return cached
    by_id = {}
    # 活跃池：与 memory_ingest.load_events 同口径（节内 1 起序号；有 evt 注释以注释为准）
    try:
        _h, sections = event_pool.load(pool_path)
        for d in sorted(sections.keys()):
            for seq, line in enumerate(sections[d], 1):
                info = event_pool.parse_item(line) or {}
                eid = parse_evt_comment(line) or make_event_id(d, info.get("time") or "", seq)
                _add_event(by_id, eid, d, line, "active", pool_path.name, seq)
    except Exception:
        pass
    # 月档归档 + 隔离
    if archive_dir.exists():
        for ap in sorted(archive_dir.glob("*.md")):
            is_quar = "隔离" in ap.name
            try:
                text = ap.read_text(encoding="utf-8", errors="ignore")
                _h, sections = event_pool.load(ap)
                for d in sorted(sections.keys()):
                    for seq, line in enumerate(sections[d], 1):
                        info = event_pool.parse_item(line) or {}
                        eid = parse_evt_comment(line) or make_event_id(d, info.get("time") or "", seq)
                        _add_event(by_id, eid, d, line,
                                   "quarantine" if is_quar else "archive", ap.name, seq)
                # 隔离文件用 "## 隔离批次" 头，常规节解析不到 → 扫全行里的 evt 注释兜底
                if is_quar:
                    for ln in text.splitlines():
                        eid = parse_evt_comment(ln)
                        if eid and eid not in by_id:
                            _add_event(by_id, eid, parse_event_id(eid)[0], ln,
                                       "quarantine", ap.name, 0)
            except Exception:
                continue
    idx = {"by_id": by_id, "sig": sig, "pool_path": str(pool_path), "archive_dir": str(archive_dir)}
    with _CACHE_LOCK:
        _EVENT_CACHE[key] = idx
    return idx


def _load_source_index(mem_dir):
    mem_dir = Path(mem_dir)
    p = mem_dir / SOURCE_INDEX_NAME
    if not p.exists():
        return {"by_event_id": {}, "by_hash": {}, "exists": False}
    try:
        st = p.stat()
        sig = (st.st_mtime_ns, st.st_size)
    except Exception:
        return {"by_event_id": {}, "by_hash": {}, "exists": False}
    key = str(p.resolve())
    with _CACHE_LOCK:
        cached = _SOURCE_CACHE.get(key)
        if cached and cached.get("sig") == sig:
            return cached.get("data")
    by_eid, by_hash = {}, {}
    with open(p, "r", encoding="utf-8", errors="ignore") as fh:
        for ln in fh:
            ln = ln.strip()
            if not ln:
                continue
            try:
                rec = json.loads(ln)
            except Exception:
                continue
            if not isinstance(rec, dict):
                continue
            refs = normalize_ref_list(rec.get("msg_refs"))
            rec = dict(rec)
            rec["msg_refs"] = refs
            h = str(rec.get("line_hash") or "").strip()
            if not h and rec.get("raw_line"):
                h = line_hash(rec.get("raw_line"))
                rec["line_hash"] = h
            eid = str(rec.get("event_id") or "").strip()
            for store, k in ((by_eid, eid), (by_hash, h)):
                if not k:
                    continue
                prev = store.get(k)
                # 有引用的记录优先；同为有引用则后来的覆盖（最新一次抽取为准）
                if prev is None or len(refs) > 0 or not (prev.get("msg_refs") or []):
                    store[k] = rec
    data = {"by_event_id": by_eid, "by_hash": by_hash, "exists": True}
    with _CACHE_LOCK:
        _SOURCE_CACHE[key] = {"sig": sig, "data": data}
    return data


def record_event_sources(pool_path, date, items, day_label=""):
    """把本次新入池的原始事件行 + msg_refs 写入原始事件-来源.jsonl。

    items: [{"line": "- HH:MM [who] ...", "msg_refs": ["main:..."], "time"?, "who"?}, ...]
          也兼容纯字符串（无引用）。
    返回写入的记录列表。
    """
    pool_path = Path(pool_path)
    src_path = pool_path.parent / SOURCE_INDEX_NAME
    _, sections = event_pool.load(pool_path)
    date_lines = sections.get(str(date)) or []
    hash_to_eid = {}
    for seq, line in enumerate(date_lines, 1):
        info = event_pool.parse_item(line) or {}
        eid = parse_evt_comment(line) or make_event_id(date, info.get("time") or "", seq)
        hash_to_eid.setdefault(line_hash(line), eid)
    now_iso = local_now().isoformat(timespec="seconds")
    out = []
    for it in (items or []):
        if isinstance(it, str):
            it = {"line": it, "msg_refs": []}
        if not isinstance(it, dict):
            continue
        line = str(it.get("line") or "").strip()
        if not line:
            continue
        if not line.startswith("- "):
            line = "- " + line
        h = line_hash(line)
        info = event_pool.parse_item(line) or {}
        refs = normalize_ref_list(it.get("msg_refs"))
        rec = {
            "event_id": hash_to_eid.get(h, ""),
            "date": str(date)[:10],
            "time": info.get("time") or str(it.get("time") or ""),
            "who": info.get("who") or str(it.get("who") or ""),
            "raw_line": strip_evt_comment(line),
            "line_hash": h,
            "msg_refs": refs,
            "extracted_at": now_iso,
        }
        if day_label:
            rec["day_label"] = str(day_label)
        out.append(rec)
    if out:
        try:
            src_path.parent.mkdir(parents=True, exist_ok=True)
            blob = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in out)
            with _APPEND_LOCK:
                with open(src_path, "a", encoding="utf-8", newline="\n") as fh:
                    fh.write(blob)
            with _CACHE_LOCK:
                _SOURCE_CACHE.pop(str(src_path.resolve()), None)
        except Exception:
            pass
    return out


# ---------------- 溯源主入口 ----------------

def _read_json(path, default):
    try:
        p = Path(path)
        if not p.exists():
            return default
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return default


def _as_id_list(v):
    if not v:
        return []
    if isinstance(v, str):
        return [v.strip()] if v.strip() else []
    out = []
    if isinstance(v, (list, tuple)):
        for x in v:
            if isinstance(x, dict):
                x = x.get("id") or x.get("node_id") or ""
            s = str(x or "").strip()
            if s:
                out.append(s)
    return out


def _event_trace_entry(eid, ev_index, src_index, chat_dir, self_name, nick, uid, origin):
    ev = (ev_index.get("by_id") or {}).get(eid)
    if not ev:
        date, time_s, _seq = parse_event_id(eid)
        srec = (src_index.get("by_event_id") or {}).get(eid)
        return {
            "event_id": eid,
            "found": False,
            "date": date,
            "time": time_s,
            "who": "",
            "raw_line": "",
            "body": "",
            "location": "missing",
            "file": "",
            "seq": 0,
            "linked": False,
            "msg_refs": [],
            "messages": [],
            "missing_refs": [],
            "from_nodes": list(origin or []),
            "has_source_record": bool(srec),
            "note": "未在原始事件池/归档中找到该事件" + (
                "（来源索引有记录但无原文行）" if srec else ""),
        }
    h = line_hash(ev.get("raw_line") or "")
    srec = ((src_index.get("by_event_id") or {}).get(eid)
            or (src_index.get("by_hash") or {}).get(h))
    refs = list((srec or {}).get("msg_refs") or [])
    messages, missing, seen = [], [], set()
    for ref in refs:
        if ref in seen:
            continue
        seen.add(ref)
        msg = resolve_ref(ref, chat_dir=chat_dir, self_name=self_name, nick=nick, uid=uid)
        if msg:
            messages.append(msg)
        else:
            missing.append(ref)
    return {
        "event_id": eid,
        "found": True,
        "date": ev.get("date") or "",
        "time": ev.get("time") or "",
        "who": ev.get("who") or "",
        "raw_line": ev.get("raw_line") or "",
        "body": ev.get("body") or "",
        "location": ev.get("location") or "",
        "file": ev.get("file") or "",
        "seq": ev.get("seq") or 0,
        "linked": bool(messages),
        "msg_refs": refs,
        "messages": messages,
        "missing_refs": missing,
        "from_nodes": list(origin or []),
        "has_source_record": bool(srec),
        "note": "" if messages else (
            "未关联到对话原文（原始事件无消息引用或引用无法解析）"
            if not refs else "消息引用无法在聊天记录中解析"),
    }


def trace_node(node_id, net_path=None, archive_path=None, mem_dir=None,
               pool_path=None, archive_dir=None, chat_dir=None,
               self_name=_TRACE_SELF, nick=_TRACE_NICK, uid=None):
    """节点 → 原始事件 → 原始聊天消息 精确溯源（当前节点/归档节点/合并节点通用）。"""
    node_id = str(node_id or "").strip()
    mem_dir = Path(mem_dir) if mem_dir else DEFAULT_MEM_DIR
    net_path = Path(net_path) if net_path else mem_dir / "记忆网络.json"
    archive_path = Path(archive_path) if archive_path else mem_dir / "记忆网络-archive.json"
    pool_path = Path(pool_path) if pool_path else mem_dir / "原始事件.md"
    archive_dir = Path(archive_dir) if archive_dir else mem_dir / event_pool.ARCHIVE_DIR_NAME
    chat_dir = Path(chat_dir) if chat_dir else mem_dir.parent / "聊天记录"

    net = _read_json(net_path, {})
    arch = _read_json(archive_path, {})
    main_list = [m for m in (net.get("memories") or []) if isinstance(m, dict)]
    arch_list = [m for m in (arch.get("archived") or []) if isinstance(m, dict)]
    main_map = {str(m.get("id")): m for m in main_list if m.get("id")}
    arch_map = {str(m.get("id")): m for m in arch_list if m.get("id")}

    def lookup(nid):
        if nid in main_map:
            return main_map[nid], "main"
        if nid in arch_map:
            return arch_map[nid], "archive"
        return None, ""

    node, found_in = lookup(node_id)
    if node is None:
        return {
            "node_id": node_id,
            "found": False,
            "found_in": "",
            "node": None,
            "merged_sources": [],
            "events": [],
            "unlinked_reason": "节点不存在（主网与归档均未找到）",
            "summary": {"events": 0, "linked": 0, "messages": 0},
        }

    event_ids, origin_map = [], {}
    merged_sources = []
    visited = {node_id}

    def collect(n, origin_id, depth=0):
        for sid in _as_id_list(n.get("source")):
            if sid not in origin_map:
                origin_map[sid] = []
                event_ids.append(sid)
            if origin_id not in origin_map[sid]:
                origin_map[sid].append(origin_id)
        if depth >= 8:
            return
        for field in ("merged_from", "supersedes"):
            for rid in _as_id_list(n.get(field)):
                if rid in visited:
                    continue
                visited.add(rid)
                tnode, twhere = lookup(rid)
                merged_sources.append({
                    "id": rid,
                    "field": field,
                    "found": bool(tnode),
                    "found_in": twhere,
                    "title": (tnode or {}).get("title", ""),
                    "source_count": len(_as_id_list((tnode or {}).get("source"))),
                })
                if tnode:
                    collect(tnode, rid, depth + 1)

    collect(node, "self")
    ev_index = _load_event_index(mem_dir, pool_path=pool_path, archive_dir=archive_dir)
    src_index = _load_source_index(mem_dir)
    events = [_event_trace_entry(eid, ev_index, src_index, chat_dir,
                                 self_name, nick, uid, origin_map.get(eid))
              for eid in event_ids]
    linked_events = sum(1 for e in events if e.get("linked"))
    linked_msgs = sum(len(e.get("messages") or []) for e in events)
    if not events:
        reason = ("无原始事件（仅 as_of=%s）" % node.get("as_of")) if node.get("as_of") \
            else "无原始事件（节点未绑定 source）"
    elif linked_events == 0:
        reason = "未关联到对话原文（旧事件或缺消息引用）"
    else:
        reason = ""
    return {
        "node_id": node_id,
        "found": True,
        "found_in": found_in,
        "node": {
            "id": str(node.get("id") or node_id),
            "title": node.get("title") or "",
            "kind": node.get("kind") or node.get("type") or "",
            "who": node.get("who") or "",
            "note": node.get("note") or "",
            "source": _as_id_list(node.get("source")),
            "merged_from": _as_id_list(node.get("merged_from")),
            "supersedes": _as_id_list(node.get("supersedes")),
            "superseded_by": node.get("superseded_by") or "",
            "as_of": node.get("as_of"),
            "status": node.get("status") or "",
        },
        "merged_sources": merged_sources,
        "events": events,
        "unlinked_reason": reason,
        "summary": {
            "events": len(events),
            "linked_events": linked_events,
            "messages": linked_msgs,
        },
    }