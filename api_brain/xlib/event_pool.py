# -*- coding: utf-8 -*-
"""xlib.event_pool —— 原始事件池读写（2026-12-04）

设计见 `工程文档\记忆设计\记忆机制-三层结构与原始事件格式.md`。

文件结构（只有日期节，没有功能节）：

    # 原始事件
    > 说明

    ## 2026-12-03

    - 22:40 [他] 描述…… #暖0.7 @线上
    - 07:20 [我] 描述……

条目行：`- HH:MM [主体] 描述[ #情绪值][ @载体]`
- HH:MM / 主体 可省（历史数据可能缺），解析时容错
- 日期由所在节决定，条目内不写

本模块只做读写与解析，不做业务判断；所有调用方共用，保证格式唯一。
"""
import re
from datetime import datetime, timedelta
from .clock import local_now
from pathlib import Path

from .xio import _atomic_write

POOL_NAME = "原始事件.md"
ARCHIVE_DIR_NAME = "原始事件-归档"

_DATE_RE = re.compile(r"^## (\d{4}-\d{2}-\d{2})\s*$")
_TIME_RE = re.compile(r"^(\d{2}):(\d{2})")
_WHO_RE = re.compile(r"\[(他|我|我们)\]")
_TAG_RE = re.compile(r"#([^\s#]+?)0?\.?\d*\s*$|#([^\s#]+)\s*$")
_CARRIER_RE = re.compile(r"@(线上|当面)\s*$")

WHO_VALUES = ("他", "我", "我们")
SLOT_BOUNDS = (("早", "05:00", "11:30"), ("午", "11:30", "17:30"), ("晚", "17:30", "24:00"))


def _slot_minutes(hm):
    """'HH:MM' → 当日分钟数；非法返回 None。"""
    try:
        h, m = str(hm).split(":")
        return int(h) * 60 + int(m)
    except Exception:
        return None


def slot_index(dt=None):
    """时刻 → 段序号 0/1/2；0:00–5:00 不属于任何段，返回 None。"""
    dt = dt or local_now()
    mins = dt.hour * 60 + dt.minute
    for i, (_name, start, end) in enumerate(SLOT_BOUNDS):
        s, e = _slot_minutes(start), _slot_minutes(end)
        if s <= mins < e:
            return i
    return None


def slot_key(date_str, idx):
    """段 → 持久化键 `YYYY-MM-DD:idx`。"""
    return "%s:%d" % (str(date_str or "")[:10], int(idx))


def _parse_slot_key(key):
    m = re.match(r"^(\d{4}-\d{2}-\d{2}):([0-2])$", str(key or "").strip())
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1), "%Y-%m-%d").date(), int(m.group(2))
    except Exception:
        return None


def slot_time_range(date_str, idx, now=None):
    """段 → 可写时刻区间 (start, end)；今天的当前段截止到 now。"""
    if not (0 <= int(idx) < len(SLOT_BOUNDS)):
        return "", ""
    _name, start, end = SLOT_BOUNDS[int(idx)]
    if now is not None and str(date_str) == now.strftime("%Y-%m-%d"):
        _now = now.hour * 60 + now.minute
        _start, _end = _slot_minutes(start), _slot_minutes(end)
        if _now < _end:
            _end = max(_start, _now)
            end = "%02d:%02d" % (_end // 60, _end % 60)
    return start, end


def slots_between(last_slot, now=None, max_slots=9):
    """上次写到的段之后 → 现在，返回 [(date, idx, 段名), ...]（最多 max_slots 个）。
    - last_slot 为空/非法 ⇒ 只补今天已经过去的段（首刷不翻旧账）
    - 超过 3 天 ⇒ 从今天-2 天早上起算，最多 9 段
    - 0:00–5:00 不产生段；同一段内返回空
    """
    now = now or local_now()
    cur = slot_index(now)
    if cur is None:
        return []
    today = now.date()
    parsed = _parse_slot_key(last_slot)
    if parsed is None:
        start_d, start_i = today, 0
    else:
        start_d, start_i = parsed
        start_i += 1
        if start_i >= len(SLOT_BOUNDS):
            start_d += timedelta(days=1)
            start_i = 0
    floor_d = today - timedelta(days=2)
    if start_d < floor_d:
        start_d, start_i = floor_d, 0
    if start_d > today:
        return []
    out = []
    d, i = start_d, start_i
    while (d < today) or (d == today and i <= cur):
        if len(out) >= int(max_slots):
            break
        out.append((d.strftime("%Y-%m-%d"), i, SLOT_BOUNDS[i][0]))
        i += 1
        if i >= len(SLOT_BOUNDS):
            d += timedelta(days=1)
            i = 0
    return out


# ---------------- 解析 ----------------

def parse(text):
    """→ (header_lines, sections: {date: [entry_line, ...]})，sections 保序（按文件顺序）。"""
    header, sections, cur = [], {}, None
    for ln in str(text or "").splitlines():
        m = _DATE_RE.match(ln.strip())
        if m:
            cur = m.group(1)
            sections.setdefault(cur, [])
            continue
        if cur is None:
            if ln.strip():
                header.append(ln.rstrip())
        elif ln.strip().startswith("- "):
            sections[cur].append(ln.rstrip())
    return header, sections


def parse_item(line):
    """条目行 → dict(time, who, body, mood, carrier)；解析不了返回 None。"""
    s = str(line).strip()
    if s.startswith("- "):
        s = s[2:].strip()
    if not s:
        return None
    out = {"time": "", "who": "", "body": s, "mood": "", "carrier": ""}
    m = _TIME_RE.match(s)
    if m:
        out["time"] = m.group(0)
        s = s[len(m.group(0)):].lstrip("　 -")
    m = _WHO_RE.match(s)
    if m:
        out["who"] = m.group(1)
        s = s[len(m.group(0)):].lstrip("　 -")
    m = _CARRIER_RE.search(s)
    if m:
        out["carrier"] = m.group(1)
        s = s[:m.start()].rstrip()
    body = s.strip()
    # 最后一个 #xxx 视为情绪标签（词表外的也先存下来，由调用方校验）
    parts = body.rsplit(" ", 1)
    if len(parts) == 2 and parts[1].startswith("#") and len(parts[1]) > 1:
        out["mood"] = parts[1][1:]
        body = parts[0].rstrip()
    out["body"] = body
    return out


def coerce_entry(line, default_date, default_time="", default_who="我", default_carrier=""):
    """把模型输出的一行（新格式或旧格式）归一成池子格式行。

    新格式：`- 2026-12-03 08:40 [我] 描述 #暖0.7`
    旧格式兜底：`- 今天：描述` / `- 08:40 描述` / `- 描述`
    返回 (date, item_line)，无法解析返回 (None, None)。

    default_time / default_carrier 由代码按来源时刻、当时载体补；模型没写时用。
    """
    s = str(line or "").strip()
    if not s:
        return None, None
    if s.startswith("- "):
        s = s[2:].strip()
    if not s:
        return None, None
    date, time_str = default_date, default_time
    # 前导日期
    m = re.match(r"^(\d{4}-\d{2}-\d{2})\s*", s)
    if m:
        date = m.group(1)
        s = s[len(m.group(0)):].lstrip()
    # 相对日期词
    for _w, _off in (("今天", 0), ("昨天", 1), ("前天", 2)):
        if s.startswith(_w):
            s = s[len(_w):].lstrip("：: ")
            if _off:
                from datetime import timedelta
                date = (datetime.strptime(date, "%Y-%m-%d") - timedelta(days=_off)).strftime("%Y-%m-%d")
            break
    # 时刻
    m = _TIME_RE.match(s)
    if m:
        time_str = m.group(0)
        s = s[len(m.group(0)):].lstrip("　 -")
    who = ""
    m = _WHO_RE.match(s)
    if m:
        who = m.group(1)
        s = s[len(m.group(0)):].lstrip("　 -")
    if not who:
        who = default_who if default_who in WHO_VALUES else ""
    s = re.sub(r"〔[^〕]*〕", "", s)            # 旧格式的〔子类·物象〕标注
    s = s.strip()
    if not s:
        return None, None
    mood = ""
    parts = s.rsplit(" ", 1)
    if len(parts) == 2 and parts[1].startswith("#") and len(parts[1]) > 1:
        mood = parts[1][1:]
        s = parts[0].rstrip()
    carrier = ""
    m = _CARRIER_RE.search(s)
    if m:
        carrier = m.group(1)
        s = s[:m.start()].rstrip()
    if not carrier:
        carrier = default_carrier
    return date, "- " + format_item(time_str, who, s, mood, carrier)


def format_item(time_str, who, body, mood="", carrier=""):
    """按池子格式拼一行（不含 '- ' 前缀）。"""
    pieces = []
    if time_str:
        pieces.append(time_str)
    if who:
        pieces.append("[%s]" % who)
    pieces.append(str(body).strip())
    tail = ""
    if mood:
        tail += " #%s" % mood
    # 只有涉及他的事件才有"他在哪"的问题；她独处不填载体。
    if carrier and who in ("他", "我们"):
        tail += " @%s" % carrier
    return " ".join(pieces) + tail


# ---------------- 渲染 ----------------

def render(header, sections):
    lines = list(header or ["# 原始事件", ""])
    for d in sorted(sections.keys(), reverse=True):
        items = sections[d]
        if not items:
            continue
        lines.append("")
        lines.append("## %s" % d)
        lines.append("")
        for it in items:
            lines.append(it if it.startswith("- ") else "- " + it)
    return "\n".join(lines).rstrip() + "\n"


# ---------------- 读写 ----------------

def load(path):
    p = Path(path)
    if not p.exists():
        return ["# 原始事件", ""], {}
    return parse(p.read_text(encoding="utf-8", errors="ignore"))


def append(path, date, lines):
    """往指定日期节追加条目（同一天已有则追加到该节末尾），返回写入条数。"""
    clean = [l for l in (lines or []) if str(l).strip()]
    if not clean:
        return 0
    header, sections = load(path)
    bucket = sections.setdefault(date, [])
    for l in clean:
        s = str(l).strip()
        if not s.startswith("- "):
            s = "- " + s
        if s not in bucket:
            bucket.append(s)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(Path(path), render(header, sections))
    return len(clean)


def entries(path, days=None, who=None, since_date=None):
    """→ [(date, line)]，按日期倒序。days=只取最近 N 个日期节。"""
    header, sections = load(path)
    dates = sorted(sections.keys(), reverse=True)
    if since_date:
        dates = [d for d in dates if d >= since_date]
    elif days:
        dates = dates[:days]
    out = []
    for d in dates:
        for line in sections[d]:
            info = parse_item(line)
            if who and info and info["who"] and info["who"] != who:
                continue
            out.append((d, line))
    return out


_EVT_COMMENT_RE = re.compile(r"\s*<!--\s*evt:[^>]*-->\s*$")


def _strip_evt_comment(line):
    return _EVT_COMMENT_RE.sub("", str(line).rstrip())


def load_recent_sections(pool_path, since_date=None):
    """活跃池 + 月档合并后的日期节（{date: [line, ...]}）。

    2026-12-24：自动入网会把 原始事件.md 的条目整批移进 原始事件-归档/YYYY-MM.md；
    注入/主动/生活去重不能只看活跃池，否则入网后“最近几天”恒空、生活刷新也不知道
    最近写过什么。月档行尾的 <!-- evt:... --> 在这里统一剥掉，同日重复行去重。
    """
    pool_path = Path(pool_path)
    merged = {}
    cut = str(since_date)[:10] if since_date else ""
    _, pool_sec = load(pool_path)
    for d, items in pool_sec.items():
        if cut and str(d) < cut:
            continue
        bucket = merged.setdefault(d, [])
        for it in items:
            line = _strip_evt_comment(it)
            if line and line not in bucket:
                bucket.append(line)
    arch_dir = pool_path.parent / ARCHIVE_DIR_NAME
    if arch_dir.exists():
        for ap in sorted(arch_dir.glob("????-??.md")):
            if cut and ap.stem < cut[:7]:
                continue
            _, asec = load(ap)
            for d, items in asec.items():
                if cut and str(d) < cut:
                    continue
                bucket = merged.setdefault(d, [])
                for it in items:
                    line = _strip_evt_comment(it)
                    if line and line not in bucket:
                        bucket.append(line)
    return merged


def recent_entries(pool_path, days=None, who=None, since_date=None):
    """池子 + 月档的最近条目 → [(date, line)]，日期倒序（最新在前）。

    days 取“有内容的最新 N 个日期节”（与原 entries(days=N) 一致）。
    who='我' 时只取她独处的生活流水，避免把对话事件 [他]/[我们] 当日常注入。
    """
    sections = load_recent_sections(pool_path, since_date=since_date)
    dates = sorted(sections.keys(), reverse=True)
    if since_date:
        cut = str(since_date)[:10]
        dates = [d for d in dates if d >= cut]
    if days:
        dates = dates[:max(1, int(days))]
    out = []
    for d in dates:
        for line in sections.get(d, []):
            if who:
                info = parse_item(line)
                if not info or info.get("who") != who:
                    continue
            out.append((d, line))
    return out


def count(path):
    _, sections = load(path)
    return sum(len(v) for v in sections.values())


def all_text(path):
    p = Path(path)
    return p.read_text(encoding="utf-8", errors="ignore") if p.exists() else ""


def slot_of(time_str):
    """HH:MM → 早/午/晚；无时刻返回 ""。"""
    if not time_str or ":" not in time_str:
        return ""
    try:
        h, m = time_str.split(":")[:2]
        minutes = int(h) * 60 + int(m)
    except Exception:
        return ""
    if minutes < 5 * 60 or minutes >= 24 * 60:
        return "晚"          # 深夜归到晚
    if minutes < 11 * 60 + 30:
        return "早"
    if minutes < 17 * 60 + 30:
        return "午"
    return "晚"


def archive_month_path(pool_path, date):
    """按月冷档路径：<池子目录>/原始事件-归档/YYYY-MM.md"""
    y, m = str(date)[:4], str(date)[5:7]
    return Path(pool_path).parent / ARCHIVE_DIR_NAME / ("%s-%s.md" % (y, m))


def archive_batch(pool_path, dates):
    """整批移走：把指定日期节的原文追加进月档，并从池子里删除这些节。返回移走条数。"""
    header, sections = load(pool_path)
    moved = 0
    for d in list(dates):
        items = sections.get(d) or []
        if not items:
            continue
        ap = archive_month_path(pool_path, d)
        ap.parent.mkdir(parents=True, exist_ok=True)
        ah, asec = load(ap)
        bucket = asec.setdefault(d, [])
        for it in items:
            if it not in bucket:
                bucket.append(it)
        _atomic_write(ap, render(ah or ["# 原始事件 · 归档 %s" % str(d)[:7], "> 已入网原料的留档，正常运行不读。", ""], asec))
        moved += len(items)
        sections.pop(d, None)
    _atomic_write(Path(pool_path), render(header, sections))
    return moved
