# -*- coding: utf-8 -*-
"""记忆网络 v4 · 自动入网后台（阶段 2；由 MemoryKeeper 的 auto_ingest 开关接入，import 时不自跑）。

用法（在 api_brain 目录下运行）：
    python memory_ingest.py --dry-run --force
    python memory_ingest.py --pool <原始事件副本> --net <记忆网络_work.json> \\
        --archive-dir <归档目录> --force

铁律：
- `--net` 只允许工作副本；默认是 `记忆网络_work.json`，绝不写主网络；
- 主池 `原始事件.md` 只读：本脚本只在传入的副本上清池；
- 整批先写网络临时文件，写成功后才归档，归档后才从池子移除；
- 失败重试 3 次，仍失败则写隔离文件，不影响其它分片；
- 不新增第三方依赖；事件 ID 由“日期 + HH:MM + 序号”确定性生成。
"""
from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))

from xlib.paths import MEM_DIR, TITLE_SIM_DUP, NOTE_SIM_DUP  # noqa: E402
from xlib.instance_lexicon import load_lexicon

_LEX = load_lexicon()
from xlib.prompt_library import load_prompt_block, render_prompt  # noqa: E402
from xlib.clock import local_now  # noqa: E402
from xlib.xio import _atomic_write, _atomic_write_json  # noqa: E402
from xlib.text_order import chronology_ok  # noqa: E402
from xlib.event_pool import load, parse_item  # noqa: E402
from xlib.net_schema import (  # noqa: E402
    KINDS, MOOD_DEFAULT_WEIGHT, validate_node, normalize_dateish,
    normalize_moods, mood_name,
)
from xlib.api_budget import ApiBudget, BudgetExceeded  # noqa: E402

SLICE_SIZE = 15
SOFT_CAP = 60
TRIGGER_COUNT = 12
TRIGGER_HOURS = 8
FORCE_HOURS = 36
MAX_RETRY = 3
MOOD_JSON_EXAMPLE = '{"name":"暖","weight":0.7}'
WORK_FILE = MEM_DIR / "记忆网络_work.json"
POOL_FILE = MEM_DIR / "原始事件.md"
ANCHOR_WORDS = set(_LEX.get("anchor_words") or ("看云", "旧书市", "水库"))

ENTITY_LIST_FIELDS = ("keys", "tags", "anchors", "places", "objects", "actions",
                      "people", "emotions", "environments", "cues", "links", "source", "mood")
TEXT_FIELDS = ("note",)
_NODE_KEYS = {
    "id", "title", "kind", "who", "keys", "tags", "anchors", "places",
    "objects", "actions", "people", "emotions", "environments", "cues",
    "note", "mood", "as_of", "status", "due", "expire_at", "links", "source",
    "origin", "event_key", "motive", "object_owners", "location_known",
    "chain", "valid_from", "valid_to", "superseded_by", "supersedes",
    "disputed", "dispute_reason",
    # 习惯节点（2026-12-26）：反复发生的同类互动归并成一条，不再每晚新长一条 daily
    "habit", "habit_key", "occurrence_dates", "repeat_count",
}
# 动机必须是“原因”，不是动作/约定/结果。没有这些因果线索，一律标 missing。
MOTIVE_CUE_RE = re.compile(r"(怕|想|担心|因为|为了|舍不得|不放心|觉得|希望|不想|惦记|心疼|特意|专门|让着)")

# keys 只放能独立指涉事件/对象的词；这些是对话应答/感知词，单独作 key 会把
# “还记得吗/记到没”之类的话头误召回到具体事件。需要保留时放 cues。
KEY_ECHO_STOP = {"记到", "晓得", "晓得了", "记得", "记住了", "知道了",
                 "听到", "听到没", "看到", "说到", "想到", "觉得"}
CHAIN_TYPES = ("scheduled", "state")
CHAIN_TRANSITIONS = ("start", "update", "resolve", "claim", "none")
STATE_KEY_RE = re.compile(r"^[a-z][a-z0-9_-]*(?:\.[a-z][a-z0-9_-]*){1,3}$")


def _clean_keys(values) -> list[str]:
    """清掉应答词并截到 schema 上限 2 个。"""
    return [str(x).strip() for x in (values or [])
            if str(x).strip() and str(x).strip() not in KEY_ECHO_STOP][:2]


class SliceError(RuntimeError):
    """分片失败（可重试；重试耗尽后隔离）。"""


# ---------------- 事件与触发 ----------------

def make_event_id(date_str: str, time_str: str, seq: int) -> str:
    t = str(time_str or "").strip()
    if not re.fullmatch(r"\d{2}:\d{2}", t):
        t = "--:--"
    return "evt:%s:%s:%d" % (str(date_str)[:10], t, int(seq))


def load_events(pool_path: Path) -> list[dict]:
    """读池子 → 事件列表（按日期/文件顺序升序，保留 event_id 与原文行）。"""
    _header, sections = load(pool_path)
    out = []
    for d in sorted(sections.keys()):
        for seq, line in enumerate(sections[d], 1):
            info = parse_item(line)
            if not info:
                continue
            out.append({
                "event_id": make_event_id(d, info.get("time") or "", seq),
                "date": d,
                "time": info.get("time") or "",
                "who": info.get("who") or "",
                "line": line,
                "body": info.get("body") or "",
                "dt": _event_dt(d, info.get("time") or ""),
            })
    return out


def _event_dt(date_str: str, time_str: str) -> datetime:
    try:
        d = datetime.strptime(str(date_str)[:10], "%Y-%m-%d")
    except Exception:
        d = local_now().replace(hour=0, minute=0, second=0, microsecond=0)
    try:
        h, m = str(time_str).split(":")[:2]
        return d.replace(hour=int(h), minute=int(m))
    except Exception:
        return d


def trigger_reason(events: list[dict], now: datetime | None = None, force: bool = False) -> str:
    """返回触发原因；空串=不触发。"""
    if force:
        return "force"
    if not events:
        return ""
    now = now or local_now()
    if len(events) >= TRIGGER_COUNT:
        return "count>=%d" % TRIGGER_COUNT
    oldest = min(e["dt"] for e in events)
    age_h = (now - oldest).total_seconds() / 3600.0
    if age_h >= FORCE_HOURS:
        return "age>=%dh(force)" % FORCE_HOURS
    if age_h >= TRIGGER_HOURS:
        return "age>=%dh" % TRIGGER_HOURS
    return ""


def split_slices(events: list[dict], cap: int = SOFT_CAP, size: int = SLICE_SIZE) -> list[list[dict]]:
    """按原料条数分片；超过软上限只取最早的 cap 条。"""
    picked = list(events[:max(1, int(cap))])
    return [picked[i:i + int(size)] for i in range(0, len(picked), int(size))]


def pending_clause(net: dict) -> str:
    rows = []
    for m in (net.get("memories") or []):
        if not isinstance(m, dict) or str(m.get("status") or "") != "pending":
            continue
        rows.append({"id": m.get("id"), "title": m.get("title"), "due": m.get("due") or ""})
    return json.dumps(rows, ensure_ascii=False)


def habit_clause(net: dict) -> str:
    """已有习惯节点清单（给入网模型认“又是这一类”用）；没有就写（暂无）。"""
    rows, seen = [], set()
    for m in (net.get("memories") or []):
        if not isinstance(m, dict) or not m.get("habit"):
            continue
        mid = str(m.get("id") or "")
        if mid in seen:
            continue
        seen.add(mid)
        dates = [str(d) for d in (m.get("occurrence_dates") or []) if str(d).strip()]
        rows.append("- %s | habit_key=%s | %s | 动作: %s | 次数: %s | 最近: %s" % (
            m.get("id"), m.get("habit_key") or "", m.get("title") or "",
            "、".join(str(x) for x in (m.get("actions") or [])[:6]) or "-",
            m.get("repeat_count") or len(dates), dates[-1] if dates else "-"))
    return "\n".join(rows) if rows else "（暂无）"


def _habit_index(nodes) -> dict:
    """习惯节点索引：{id: node, "key:<habit_key>": node}；非习惯节点不进。"""
    idx = {}
    for m in (nodes or []):
        if not isinstance(m, dict) or not m.get("habit"):
            continue
        if m.get("id") and str(m["id"]) not in idx:
            idx[str(m["id"])] = m
        hk = str(m.get("habit_key") or "").strip()
        if hk and ("key:" + hk) not in idx:
            idx["key:" + hk] = m
    return idx


_HABIT_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{1,40}$")
_DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _fold_into_habit(target: dict, date: str, event_ids=None) -> None:
    """把一次新的发生并进习惯节点：日期集合、次数、来源；不改 note。"""
    dates = {str(d).strip() for d in (target.get("occurrence_dates") or [])
             if _DATE_ONLY_RE.fullmatch(str(d).strip())}
    if date and _DATE_ONLY_RE.fullmatch(str(date).strip()):
        dates.add(str(date).strip())
    target["occurrence_dates"] = sorted(dates)
    try:
        rc = int(target.get("repeat_count") or 0)
    except (TypeError, ValueError):
        rc = 0
    target["repeat_count"] = max(rc, len(dates))
    srcs = [str(x) for x in (target.get("source") or []) if str(x).strip()]
    for e in (event_ids or []):
        e = str(e or "").strip()
        if e and e not in srcs:
            srcs.append(e)
    if srcs:
        target["source"] = srcs


def _prep_habit_hit(h, events_by_id: dict, habit_index: dict) -> dict:
    """校验一条 habit_hits 项：指向已有习惯节点（id 或 habit_key）+ 本片 event_ids。"""
    if not isinstance(h, dict):
        raise SliceError("habit_hits 项不是对象")
    hid = str(h.get("id") or "").strip()
    hk = str(h.get("habit_key") or "").strip()
    target = habit_index.get(hid) if hid else None
    if target is None and hk:
        target = habit_index.get("key:" + hk)
    if target is None:
        raise SliceError("habit_hits 指向不存在的习惯节点: %r" % (hid or hk))
    eids = h.get("event_ids")
    if not isinstance(eids, list) or not eids:
        raise SliceError("habit_hits 缺 event_ids")
    eids = [str(x).strip() for x in eids if str(x).strip()]
    if not eids or any(e not in events_by_id for e in eids):
        raise SliceError("habit_hits 含本片外 event_id: %s" % eids)
    date = str(h.get("date") or "").strip()
    if not date:
        date = max(events_by_id[e]["date"] for e in eids)
    if not _DATE_ONLY_RE.fullmatch(date):
        raise SliceError("habit_hits date 非法: %r" % date)
    return {"target_id": str(target.get("id")), "event_ids": eids, "date": date}


# ---------------- 模型输出 ----------------

def _balanced_object(s: str) -> str:
    """取第一个完整 JSON 对象；字符串内的花括号不算。找不到返回空串。"""
    start = s.find("{")
    if start < 0:
        return ""
    depth, in_str, esc = 0, False, False
    for i in range(start, len(s)):
        ch = s[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return s[start:i + 1]
    return ""   # 截断，交给修复/重试


def _escape_ctrl_in_strings(s: str) -> str:
    """把字符串里未转义的换行/制表符/控制字符转成 JSON 转义。"""
    out, in_str, esc = [], False, False
    for ch in s:
        if in_str:
            if esc:
                esc = False
                out.append(ch)
                continue
            if ch == "\\":
                esc = True
                out.append(ch)
                continue
            if ch == '"':
                in_str = False
                out.append(ch)
                continue
            if ch == "\n":
                out.append("\\n")
                continue
            if ch == "\r":
                out.append("\\r")
                continue
            if ch == "\t":
                out.append("\\t")
                continue
            if ord(ch) < 0x20:
                out.append("\\u%04x" % ord(ch))
                continue
            out.append(ch)
            continue
        if ch == '"':
            in_str = True
        out.append(ch)
    return "".join(out)


def _repair_json_text(s: str) -> str:
    s = _escape_ctrl_in_strings(s)
    s = re.sub(r",\s*([}\]])", r"\1", s)           # 尾逗号
    s = re.sub(r"}\s*(?={)", "},", s)              # 对象之间漏逗号
    s = re.sub(r"]\s*(?=\[)", "],[", s)
    return s


def _clean_json(raw: str) -> dict:
    s = str(raw or "").strip()
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", s, flags=re.I).strip()
    s = _balanced_object(s) or s
    last = None
    for cand in (s, _repair_json_text(s)):
        try:
            obj = json.loads(cand)
        except Exception as e:
            last = e
            continue
        if isinstance(obj, dict):
            return obj
        last = ValueError("模型返回不是对象")
    raise SliceError("JSON 解析失败: %s" % last)


def _prompt(events: list[dict], net: dict) -> str:
    lines = []
    for e in events:
        lines.append("%s | %s %s" % (e["event_id"], e["date"], e["line"]))
    return render_prompt(
        load_prompt_block("入网·归一"),
        event_count=len(events),
        event_lines="\n".join(lines),
        pending_clause=pending_clause(net),
        habit_clause=habit_clause(net),
        mood_json_example=MOOD_JSON_EXAMPLE,
    )


def _call_default(provider, budget, messages, purpose, item_count):
    return budget.call(provider, messages, 0.2, 6000,
                       purpose=purpose, item_count=item_count,
                       json_mode=True, thinking=False)


def _provider():
    # 2026-12-22：后台/写侧任务统一走 aux_provider（未配置=主 provider）
    from xlib.llm import load_aux_provider
    return load_aux_provider()


# ---------------- 校验/合并 ----------------

def _note_perspective(node: dict) -> list[str]:
    who = str(node.get("who") or "")
    note = str(node.get("note") or "").strip()
    if who == "she":
        # 角色自己的事：不能写成“他/她”的旁白；名词短语可接受，不强求句句带“我”。
        if note.startswith("他") or note.startswith("她"):
            return ["note 不是角色视角（who=she 不能以“他/她”开头）"]
    elif who == "both":
        if (note.startswith("他") or note.startswith("她")) and not (
                "我们" in note or "你我" in note or "我" in note or "给我" in note):
            return ["note 不是共同视角（who=both 需含“我们/你我”，不能只写他/她）"]
    elif who == "he":
        if note.startswith("我") and "他" not in note:
            return ["note 不是他的视角（who=he 需含“他”）"]
    return []


def _refine_group(node: dict) -> None:
    """只按“事件核心主体”校正，不因正文里出现另一个人就抬成共同事件。
    只有明确共同动作（我们/两人/一起/互相…）才升级；单方事件保持 she/he。"""
    note = str(node.get("note") or "")
    who = str(node.get("who") or "")
    kind = str(node.get("kind") or "")
    joint = re.search(r"(我们|我俩|两人|两个人|一起|一块|互相|彼此|共同|陪同)", note)
    if who in ("she", "he") and joint:
        node["who"] = "both"
        if kind == "daily":
            node["kind"] = "shared"
            node.pop("expire_at", None)
    elif who == "both" and not joint:
        # 没有共同动作标记的 both 是误分组：按正文里先出现的主体降回单方。
        # “我妈/我爸/我家”里的“我”是限定语，不算事件主体。
        probe = re.sub(r"我(?:妈|爸|家|屋|房间)", "", note)
        first_i = probe.find("我")
        first_h = probe.find("他")
        if first_i >= 0 or first_h >= 0:
            node["who"] = "he" if (first_h >= 0 and (first_i < 0 or first_h < first_i)) else "she"
            if kind == "shared":
                node["kind"] = "daily"
                node.pop("expire_at", None)
    if node.get("kind") == "shared" and node.get("who") in ("she", "he"):
        node["kind"] = "daily"
    if node.get("kind") == "daily" and node.get("who") == "both":
        node["kind"] = "shared"
        node.pop("expire_at", None)
    if node.get("kind") == "daily" and not node.get("expire_at") and node.get("as_of"):
        base = datetime.strptime(str(node["as_of"]), "%Y-%m-%d").date()
        node["expire_at"] = _normalize_expire(None, base)


def _normalize_expire(v, base: date) -> str:
    s = str(v or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        s += " 00:00:00"
    dt = None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", s):
        try:
            dt = datetime.strptime(s, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            dt = None
    lo = datetime.combine(base + timedelta(days=21), datetime.min.time())
    hi = datetime.combine(base + timedelta(days=180), datetime.min.time())
    if dt is None:
        dt = lo
    dt = max(lo, min(hi, dt))
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _cn_day_num(s: str) -> int:
    """把「八号 / 十八号 / 二十三号」里的中文日号转成 1~31；不合法返回 0。"""
    digits = {"零": 0, "〇": 0, "一": 1, "二": 2, "三": 3, "四": 4,
              "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
    s = (s or "").strip()
    if not s:
        return 0
    if "十" in s:
        left, _, right = s.partition("十")
        tens = digits.get(left, 0) if left else 1
        ones = digits.get(right, 0) if right else 0
        n = tens * 10 + ones
    elif len(s) == 1:
        n = digits.get(s, 0)
    else:
        return 0
    return n if 1 <= n <= 31 else 0


def _due_supported(due: str, src_text: str, as_of: str) -> bool:
    """pending 的 due 必须有出处：原文写了这个日期、同一天、或明天/后天/下周。"""
    if not due:
        return False
    d = due[:10]
    if d and d in src_text:
        return True
    m = re.search(r"(\d{1,2})月(\d{1,2})[日号]?", src_text)
    if m:
        try:
            md = "%02d-%02d" % (int(m.group(1)), int(m.group(2)))
            if d[5:] == md:
                return True
        except ValueError:
            pass
    for m in re.finditer(r"(?<!\d)(\d{1,2})[/-](\d{1,2})(?!\d)", src_text):
        try:
            md = "%02d-%02d" % (int(m.group(1)), int(m.group(2)))
            if d[5:] == md:
                return True
        except ValueError:
            pass
    # 「八号」这类只有日号的说法：按 as_of 所在年月补全；跨月时也认下个月。
    m = re.search(r"([一二三四五六七八九十零〇]{1,3})号", src_text)
    if m:
        day = _cn_day_num(m.group(1))
        if day:
            try:
                base = datetime.strptime(as_of, "%Y-%m-%d").date()
                due_d = datetime.strptime(d, "%Y-%m-%d").date()
                for y, mo in ((base.year, base.month),
                              (base.year + (base.month // 12), (base.month % 12) + 1)):
                    try:
                        if due_d == datetime(y, mo, day).date():
                            return True
                    except ValueError:
                        pass
            except ValueError:
                pass
    if d == as_of:
        return True
    try:
        base = datetime.strptime(as_of, "%Y-%m-%d").date()
        due_d = datetime.strptime(d, "%Y-%m-%d").date()
    except ValueError:
        return False
    if "这周末" in src_text and due_d.weekday() in (5, 6) \
            and 0 <= (due_d - base).days <= 7:
        return True
    for word, days in (("明天", 1), ("后天", 2), ("下周", 7), ("下下周", 14)):
        if word in src_text and due_d == base + timedelta(days=days):
            return True
    return False


def _normalize_due(v) -> str:
    s = str(v or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        try:
            datetime.strptime(s, "%Y-%m-%d")
            return s
        except ValueError:
            pass
    return ""


def _normalize_chain_dt(v) -> str:
    """链式状态时间：接受 date/datetime，统一成 YYYY-MM-DD HH:MM:SS。"""
    s = str(v or "").strip()
    if not s:
        return ""
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
    return ""


def _chain_text(v, limit: int = 80) -> str:
    return re.sub(r"\s+", " ", str(v or "").strip())[:limit]


def _chain_bool(v) -> bool:
    if isinstance(v, bool):
        return v
    return str(v or "").strip().lower() in ("1", "true", "yes", "on")


def _normalize_chain(raw, node: dict, events_by_id: dict, src_ids: list[str],
                     src_text: str):
    """把模型给的 chain 归一成 chain_events 可消费的种子。

    只保存“时间轴 + 渲染短句”，事实正文仍留在记忆网络节点里。
    claim / none 不建链；状态不编具体痊愈日期，expected_until 可空。
    """
    if not isinstance(raw, dict):
        return None
    ctype = str(raw.get("type") or "none").strip().lower()
    if ctype in ("", "none", "null"):
        return None
    if ctype not in CHAIN_TYPES:
        return None
    transition = str(raw.get("transition") or ("start" if ctype == "state" else "none")).strip().lower()
    if transition not in CHAIN_TRANSITIONS:
        transition = "start" if ctype == "state" else "none"
    if ctype == "state" and transition == "claim":
        return None
    start_dt = min((events_by_id[s]["dt"] for s in src_ids if s in events_by_id),
                   default=None)
    if start_dt is None:
        return None
    started_at = start_dt.strftime("%Y-%m-%d %H:%M:%S")
    as_of = max(events_by_id[s]["date"] for s in src_ids)

    if ctype == "scheduled":
        due = _normalize_due(raw.get("due") or node.get("due"))
        if not due or not _due_supported(due, src_text, as_of):
            return None
        repeat = str(raw.get("repeat") or "").strip().lower()
        texts = {k: _chain_text(raw.get(k), 100) for k in ("prep", "day", "answer", "after")}
        if not any(texts.values()):
            return None
        try:
            after_days = max(1, min(3, int(raw.get("after_days") or 1)))
        except (TypeError, ValueError):
            after_days = 1
        out = {"type": "scheduled", "due": due, "transition": "none",
               "after_days": after_days}
        out.update({k: v for k, v in texts.items() if v})
        if repeat == "yearly":
            out["repeat"] = "yearly"
        return out

    state_key = str(raw.get("state_key") or "").strip()
    if not STATE_KEY_RE.fullmatch(state_key):
        return None
    render_raw = raw.get("render")
    if not isinstance(render_raw, dict):
        return None
    active = _chain_text(render_raw.get("active"))
    if not active:
        return None
    render = {
        "active": active,
        "stale": _chain_text(render_raw.get("stale")) or "这事还没完全过去。",
        "resolved": _chain_text(render_raw.get("resolved")) or "那件事已经过去了。",
    }
    expected_until = _normalize_chain_dt(raw.get("expected_until"))
    if expected_until and expected_until < started_at:
        expected_until = ""
    try:
        stale_days = max(1, min(30, int(raw.get("stale_after_days") or 7)))
    except (TypeError, ValueError):
        stale_days = 7
    salience = str(raw.get("salience") or "normal").strip().lower()
    if salience not in ("critical", "high", "normal"):
        salience = "normal"
    return {
        "type": "state",
        "state_key": state_key,
        "transition": transition if transition in ("start", "update", "resolve") else "start",
        "started_at": started_at,
        "last_confirmed": started_at,
        "expected_until": expected_until,
        "resolved_at": started_at if transition == "resolve" else "",
        "stale_after_days": stale_days,
        "render": render,
        "salience": salience,
        "always": _chain_bool(raw.get("always")),
    }


def _unique_id(base: str, used: set[str]) -> str:
    s = re.sub(r"[^A-Za-z0-9_-]+", "-", str(base or "").strip()).strip("-") or "auto"
    s = s[:40]
    if s not in used:
        return s
    i = 2
    while "%s-%d" % (s, i) in used:
        i += 1
    return "%s-%d" % (s, i)


def _src_text(source_ids, events_by_id) -> str:
    return "\n".join(events_by_id[str(x)]["line"] for x in source_ids if str(x) in events_by_id)


def _source_mood_weight(src_text: str, name: str) -> float | None:
    """从原料的 `#情绪0.7` 标号取强度；没有就返回 None。"""
    if not name:
        return None
    hits = re.findall(r"#%s\s*(\d+(?:\.\d+)?)" % re.escape(name), str(src_text or ""))
    if not hits:
        return None
    try:
        return max(0.0, min(1.0, max(float(x) for x in hits)))
    except ValueError:
        return None


def _normalize_motive(motive, source_text: str = ""):
    """动机槽统一入口：只保留“原因”，动作/约定/结果一律 missing。"""
    if isinstance(motive, str):
        motive = {"text": motive, "status": "explicit"}
    if not isinstance(motive, dict):
        return None
    status = str(motive.get("status") or "missing").strip()
    if status not in ("explicit", "inferred", "missing"):
        status = "missing"
    text = str(motive.get("text") or "").strip()
    src_type = str(motive.get("source_type") or "").strip()
    if src_type not in ("chat", "event", "user_confirm", "inferred"):
        src_type = ""
    norm = {"status": status, "text": text, "source_type": src_type,
            "source_ref": str(motive.get("source_ref") or "").strip()}
    if not text and status != "missing":
        norm["status"] = "missing"
    if norm["status"] != "missing" and not MOTIVE_CUE_RE.search(norm["text"]):
        norm["status"] = "missing"
    # inferred 必须有原文因果线索；原文只有动作/约定/结果时，不许替人补心理。
    if norm["status"] == "inferred" and source_text and not MOTIVE_CUE_RE.search(source_text):
        norm["status"] = "missing"
    if norm["status"] == "missing":
        norm["text"] = ""
    return norm


def _prep_node(raw: dict, events_by_id: dict, used_ids: set[str], net_ids: set[str],
               check_chronology: bool = False) -> dict:
    if not isinstance(raw, dict):
        raise SliceError("节点不是对象")
    node = {k: v for k, v in raw.items() if k in _NODE_KEYS}
    node.pop("type", None)
    node["origin"] = "auto"   # 召回侧对自动节点做“泛词仅联想不开门”的额外约束
    for f in ("keys", "tags", "anchors", "places", "objects", "actions",
              "people", "emotions", "environments", "cues", "source", "mood"):
        if f in node and node[f] is None:
            node.pop(f, None)
    for f in ("places", "objects", "actions", "cues", "anchors", "people",
              "emotions", "environments"):
        if f in node and not isinstance(node[f], list):
            raise SliceError("%s 必须是数组" % f)
    # 模型偶尔多写一两个 key/tag；schema 是硬上限，超出部分截掉，不因数量问题整片毒丸。
    if isinstance(node.get("keys"), list):
        node["keys"] = _clean_keys(node["keys"])
    if isinstance(node.get("tags"), list):
        node["tags"] = [str(x).strip() for x in node["tags"] if str(x).strip()][:8]

    # id：模型给的 id 可用；为空则自动生成；避免撞已有节点。
    base_id = str(node.get("id") or "auto-%d" % (len(used_ids) + 1))
    node["id"] = _unique_id(base_id, used_ids | net_ids)
    used_ids.add(node["id"])

    src = node.get("source")
    if not isinstance(src, list) or not src:
        raise SliceError("缺 source（必须引用本片 event_id）")
    src_ids = [str(x) for x in src if str(x).strip()]
    if not src_ids or any(s not in events_by_id for s in src_ids):
        raise SliceError("source 含本片外 event_id: %s" % src_ids)
    src_text = _src_text(src_ids, events_by_id)
    node["source"] = src_ids

    # 实体字段只保留出处里逐字出现的项；anchors 只认已知专名表。
    # 模型可能把日期/时间塞进 anchors，这类不是锚点，直接去掉，不补造。
    for f in ("places", "objects", "actions", "people", "emotions", "environments"):
        if f in node:
            node[f] = [str(x).strip() for x in node[f]
                       if str(x).strip() and str(x).strip() in src_text][:12]
    # mood 是召回用的封闭情绪 + 强度；模型若只写 emotions，能映射就补。
    mood_raw = node.get("mood")
    if mood_raw is not None and not isinstance(mood_raw, list):
        raise SliceError("mood 必须是数组")
    mood_items = list(mood_raw or [])
    if not mood_items:
        mood_items = list(node.get("emotions") or [])
    weighted = []
    for item in mood_items:
        nm = mood_name(item)
        w = _source_mood_weight(src_text, nm)
        if w is not None:
            weighted.append({"name": nm, "weight": w})
        else:
            weighted.append(item)
    node["mood"] = normalize_moods(weighted, default_weight=MOOD_DEFAULT_WEIGHT)
    if "anchors" in node:
        node["anchors"] = [str(x).strip() for x in node["anchors"]
                           if str(x).strip() in ANCHOR_WORDS and str(x).strip() in src_text][:4]
    # cue 的数字/专名不合格直接丢弃；保留可用的触发短语。
    if "cues" in node:
        cues = []
        for c in node["cues"]:
            s = str(c or "").strip()
            if not s:
                continue
            if any(num not in src_text for num in re.findall(r"\d+(?:\.\d+)?", s)):
                continue
            if any(a in s and a not in src_text for a in ANCHOR_WORDS):
                continue
            cues.append(s)
        node["cues"] = cues[:5]

    kind = str(node.get("kind") or "")
    if kind not in KINDS:
        raise SliceError("kind 非法: %r" % kind)
    who = str(node.get("who") or "")
    if who not in ("she", "he", "both"):
        raise SliceError("who 非法: %r" % who)
    # 硬口径 daily 只能 she/he；模型给了 both 时按语义升为 shared，不丢原料。
    if kind == "daily" and who == "both":
        kind = "shared"
        node.pop("expire_at", None)
    node["kind"] = kind
    node["who"] = who

    # 习惯节点（2026-12-26）：反复发生的同类互动归并成一条 shared/fact，不按 daily 过期。
    habit_flag = node.get("habit")
    if habit_flag is True or str(habit_flag).strip().lower() == "true":
        node["habit"] = True
        hk = str(node.get("habit_key") or "").strip()
        if not _HABIT_KEY_RE.fullmatch(hk):
            raise SliceError("habit 节点缺合法 habit_key（小写英文/数字/下划线）: %r" % hk)
        node["habit_key"] = hk
        raw_dates = node.get("occurrence_dates")
        if not isinstance(raw_dates, list) or not raw_dates:
            raise SliceError("habit 节点缺 occurrence_dates")
        dates = sorted({str(x).strip() for x in raw_dates if str(x).strip()})
        if not dates or any(not _DATE_ONLY_RE.fullmatch(d) for d in dates):
            raise SliceError("occurrence_dates 非法: %r" % raw_dates)
        src_dates = {events_by_id[s]["date"] for s in src_ids}
        if not any(d in src_dates for d in dates):
            raise SliceError("occurrence_dates 与来源事件日期无交集")
        node["occurrence_dates"] = dates
        try:
            rc = int(node.get("repeat_count") or len(dates))
        except (TypeError, ValueError):
            rc = len(dates)
        node["repeat_count"] = max(len(dates), rc)
        # 习惯节点只归 shared（双方）或 fact（单方稳定习惯）；不设 expire_at
        node["kind"] = "shared" if who == "both" else "fact"
        node.pop("expire_at", None)
    else:
        for k in ("habit", "habit_key", "occurrence_dates", "repeat_count"):
            node.pop(k, None)

    if node.get("habit"):
        as_of = min(node["occurrence_dates"])
    else:
        as_of = max(events_by_id[s]["date"] for s in src_ids)
    if node["kind"] == "daily":
        base = datetime.strptime(as_of, "%Y-%m-%d").date()
        node["expire_at"] = _normalize_expire(node.get("expire_at"), base)
    else:
        node.pop("expire_at", None)

    if node.get("status") == "pending":
        node["due"] = _normalize_due(node.get("due"))
        if not node["due"]:
            raise SliceError("pending 缺合法 due")
        # 模糊承诺不能被模型随手填成年底/当天：due 必须在原文有出处，否则退回已发生事件。
        if not _due_supported(node["due"], src_text, as_of):
            node.pop("status", None)
            node.pop("due", None)
    else:
        node.pop("status", None) if node.get("status") is None else None
        if "due" in node and node.get("due"):
            node["due"] = _normalize_due(node.get("due"))
        if node.get("due") is None:
            node.pop("due", None)

    # 事件帧扩展（2026-12-06）：event_key/motive/object_owners 均由模型给，
    # 代码只做归一化，不替模型补因果、不替模型猜归属。
    if node.get("event_key") is not None:
        ek = str(node.get("event_key") or "").strip()
        node["event_key"] = ek[:120] if ek else None
        if not node["event_key"]:
            node.pop("event_key", None)
    motive = node.get("motive")
    if isinstance(motive, str):
        motive = {"text": motive, "status": "explicit"}
    norm = _normalize_motive(motive, src_text)
    if norm is not None:
        node["motive"] = norm
    else:
        node.pop("motive", None)
    owners = node.get("object_owners")
    if isinstance(owners, dict):
        known_objects = {str(x).strip() for x in (node.get("objects") or [])}
        clean_owners = {}
        for k, v in owners.items():
            obj = str(k or "").strip()
            ow = str(v or "").strip()
            if obj and obj in known_objects and ow in ("she", "he", "both"):
                clean_owners[obj] = ow
        node["object_owners"] = clean_owners if clean_owners else None
        if not clean_owners:
            node.pop("object_owners", None)
    else:
        node.pop("object_owners", None)

    if "location_known" in node:
        lk = node.get("location_known")
        if isinstance(lk, str) and lk.strip().lower() in ("true", "false"):
            node["location_known"] = lk.strip().lower() == "true"
        elif not isinstance(lk, bool):
            node.pop("location_known", None)

    node["note"] = str(node.get("note") or "").strip()
    if not node["note"]:
        raise SliceError("缺 note")
    node["note"] = node["note"].replace("；", "。")
    if check_chronology and not chronology_ok(node["note"]):
        raise SliceError("note 时间顺序不对：不要把第二天下午/晚上的结果写在前面再补上午")
    node["as_of"] = as_of
    if not node.get("valid_from") and len(str(as_of)) == 10:
        node["valid_from"] = as_of
    chain = _normalize_chain(node.get("chain"), node, events_by_id, src_ids, src_text)
    if chain:
        node["chain"] = chain
    else:
        node.pop("chain", None)
    _refine_group(node)

    errors = _note_perspective(node) + validate_node(
        node, source_text=src_text, require_provenance=True,
        known_proper=ANCHOR_WORDS, allow_legacy=False)
    if errors:
        raise SliceError("节点 %s 校验失败：%s" % (node.get("id"), "；".join(errors)))
    return node


def _repair_notes(prep: list[dict], call_fn) -> tuple[int, list[str]]:
    """只重写时间顺序不合格的 note；不整片隔离、不改变事实字段。"""
    bad = [n for n in prep if not chronology_ok(n.get("note"))]
    if not bad or call_fn is None:
        return 0, []
    payload = [{"id": n["id"], "title": n.get("title"), "note": n.get("note"),
                "who": n.get("who")} for n in bad]
    prompt = render_prompt(
        load_prompt_block("入网·正文修复"),
        notes_json=json.dumps(payload, ensure_ascii=False, indent=2),
    )
    try:
        raw = call_fn(prompt, "note-repair", len(bad))
        obj = _clean_json(raw)
        rows = obj.get("notes") if isinstance(obj, dict) else None
        if not isinstance(rows, list):
            return 0, ["note-repair 返回缺 notes"]
        by_id = {str(n["id"]): n for n in prep}
        fixed, errors = 0, []
        for row in rows:
            if not isinstance(row, dict):
                continue
            nid, note = str(row.get("id") or ""), str(row.get("note") or "").strip()
            if nid not in by_id or not note:
                continue
            note = note.replace("；", "。")
            if not chronology_ok(note):
                errors.append("%s 仍倒序" % nid)
                continue
            if _note_perspective({"who": by_id[nid].get("who"), "note": note}):
                errors.append("%s 视角不对" % nid)
                continue
            by_id[nid]["note"] = note
            fixed += 1
        return fixed, errors
    except Exception as e:
        return 0, ["%s: %s" % (type(e).__name__, e)]


def _norm_sim(s: str) -> str:
    return re.sub(r"[\s，。！？、,.!?：:；;“”\"'（）()《》<>·\-]+", "", str(s or ""))


def _find_duplicate(node: dict, memories: list[dict], word_index: dict) -> dict | None:
    words = [str(x) for f in ("keys", "tags", "anchors", "places", "objects", "actions", "cues")
             for x in (node.get(f) or []) if str(x).strip()]
    cand_ids = set()
    for w in words:
        cand_ids |= set(word_index.get(w, set()))
    # 同一 event_key 即使词表不完全重合也算同一件事的候选
    _ek = str(node.get("event_key") or "").strip()
    if _ek:
        cand_ids |= {str(m.get("id")) for m in memories
                     if str(m.get("event_key") or "").strip() == _ek}
    best, best_score = None, 0.0
    for mid in cand_ids:
        other = next((m for m in memories if str(m.get("id")) == mid), None)
        if not other:
            continue
        t_sim = difflib.SequenceMatcher(None, _norm_sim(node.get("title")),
                                        _norm_sim(other.get("title"))).ratio()
        n_sim = difflib.SequenceMatcher(None, _norm_sim(node.get("note")),
                                        _norm_sim(other.get("note"))).ratio()
        score = max(t_sim, n_sim)
        if (t_sim >= TITLE_SIM_DUP or n_sim >= NOTE_SIM_DUP) and score > best_score:
            best, best_score = other, score
            continue
        # 旧手工 pending 与 auto 节点的同 due + 同 key + 标题相近（如后勤概论）
        if (str(node.get("due") or "") == str(other.get("due") or "")
                and str(node.get("status") or "") == str(other.get("status") or "")
                and node.get("due")
                and (set(node.get("keys") or []) & set(other.get("keys") or []))
                and t_sim >= 0.55 and 1.0 > best_score):
            best, best_score = other, 1.0
            continue
        # source 有交集：同一来源事件的不同版本
        _sa = {str(x) for x in (node.get("source") or []) if str(x)}
        _sb = {str(x) for x in (other.get("source") or []) if str(x)}
        if _sa & _sb and 1.0 > best_score:
            best, best_score = other, 1.0
    return best


def _merge_node(old: dict, new: dict) -> None:
    for f in ("keys", "tags", "anchors", "places", "objects", "actions",
              "cues", "people", "emotions", "environments", "source"):
        vals = list(old.get(f) or [])
        for v in (new.get(f) or []):
            if v not in vals:
                vals.append(v)
        if vals:
            cap = 2 if f == "keys" else (8 if f == "tags" else 12)
            old[f] = vals[:cap]
    old_moods = normalize_moods(old.get("mood") or [], default_weight=1.0)
    for nm in normalize_moods(new.get("mood") or [], default_weight=MOOD_DEFAULT_WEIGHT):
        if nm["name"] not in {x["name"] for x in old_moods}:
            old_moods.append(nm)
    old["mood"] = old_moods[:2]
    if not old.get("note") and new.get("note"):
        old["note"] = new["note"]
    if new.get("status") == "pending" and old.get("status") != "pending":
        old["status"] = "pending"
        old["due"] = new.get("due") or old.get("due")
    # 重复事件合并时不要把链种子丢掉：状态更新/结束要覆盖旧链；日程只补缺。
    new_chain = new.get("chain")
    if isinstance(new_chain, dict) and new_chain.get("type") in ("state", "scheduled"):
        old_chain = old.get("chain")
        if not isinstance(old_chain, dict) or not old_chain.get("type"):
            old["chain"] = new_chain
        elif (new_chain.get("type") == "state"
              and (old_chain.get("type") != "state"
                   or (new_chain.get("state_key") == old_chain.get("state_key")
                       and new_chain.get("transition") in ("update", "resolve")))):
            old["chain"] = new_chain
    # 第二阶段最小字段：有效期合并取并集，取代/争议标记不静默丢
    _vf = [str(x).strip() for x in (old.get("valid_from"), new.get("valid_from")) if str(x or "").strip()]
    if _vf:
        old["valid_from"] = min(_vf)
    _vt = [str(x).strip() for x in (old.get("valid_to"), new.get("valid_to")) if str(x or "").strip()]
    if _vt:
        old["valid_to"] = max(_vt)
    _sup = list(old.get("supersedes") or [])
    for _x in (new.get("supersedes") or []):
        if _x not in _sup:
            _sup.append(_x)
    if _sup:
        old["supersedes"] = _sup[:20]
    if new.get("disputed") is True:
        old["disputed"] = True
        if new.get("dispute_reason"):
            old["dispute_reason"] = new["dispute_reason"]
    if new.get("superseded_by") and not old.get("superseded_by"):
        old["superseded_by"] = new["superseded_by"]


def _word_index(memories: list[dict]) -> dict:
    idx = {}
    for m in memories:
        for f in ("keys", "tags", "anchors", "places", "objects", "actions", "cues"):
            for w in (m.get(f) or []):
                if str(w).strip():
                    idx.setdefault(str(w), set()).add(str(m.get("id")))
    return idx


def _apply_updates(updates, memories: list[dict]) -> list[str]:
    by_id = {str(m.get("id")): m for m in memories}
    errors = []
    seen = set()
    for u in (updates or []):
        if not isinstance(u, dict):
            continue
        mid = str(u.get("id") or "")
        if mid in seen:
            continue
        seen.add(mid)
        target = by_id.get(mid)
        if not target:
            errors.append("update 指向不存在的 id: %s" % mid)
            continue
        if str(target.get("status") or "") != "pending":
            errors.append("update 指向非 pending: %s" % mid)
            continue
        st = str(u.get("status") or "")
        if st not in ("done", "expired"):
            errors.append("update 状态非法: %s" % st)
            continue
        target["status"] = st
        target["status_reason"] = str(u.get("reason") or "")[:120]
        target["status_changed_at"] = local_now().strftime("%Y-%m-%d %H:%M:%S")
        # 2026-12-25：完成/过期后即视为已结算的事件记录（不再是待兑现约定），留审计时间与原因
        target["settled_at"] = local_now().strftime("%Y-%m-%d %H:%M:%S")
        target["settle_reason"] = str(u.get("reason") or st)[:120] or st
    return errors


# ---------------- 归档 / 隔离 / 池子清理 ----------------

def _append_archive(archive_dir: Path, events: list[dict]) -> None:
    """按月归档；每行保留 event_id（HTML 注释形式，不破坏池子格式解析）。"""
    archive_dir.mkdir(parents=True, exist_ok=True)
    by_month = {}
    for e in events:
        by_month.setdefault(str(e["date"])[:7], []).append(e)
    from xlib.event_pool import render
    for month, rows in by_month.items():
        p = archive_dir / ("%s.md" % month)
        header, sections = load(p)
        for e in rows:
            sections.setdefault(e["date"], []).append(
                e["line"].rstrip() + " <!-- %s -->" % e["event_id"])
        _atomic_write(p, render(header or ["# 原始事件 · 归档 %s" % month,
                                          "> 已入网原料的留档，正常运行不读。", ""], sections))


def _append_quarantine(archive_dir: Path, slice_events: list[dict], reason: str) -> None:
    archive_dir.mkdir(parents=True, exist_ok=True)
    month = (str(slice_events[0]["date"])[:7].replace("-", "")
             if slice_events else local_now().strftime("%Y%m"))
    p = archive_dir / ("原始事件-隔离-%s.md" % month)
    lines = []
    if p.exists():
        lines = p.read_text(encoding="utf-8", errors="ignore").rstrip("\n").splitlines()
    if not lines:
        lines = ["# 原始事件 %s · 隔离" % month, ""]
    lines += ["", "## 隔离批次 %s" % local_now().strftime("%Y-%m-%d %H:%M:%S"),
              "> 原因：%s" % str(reason).replace("\n", " ")[:200], ""]
    for e in slice_events:
        lines.append(e["line"].rstrip() + " <!-- %s -->" % e["event_id"])
    _atomic_write(p, "\n".join(lines).rstrip() + "\n")


def _remove_events_from_pool(pool_path: Path, event_ids: set[str]) -> int:
    """按 event_id 重建池子；只删除指定事件，其余原样保留。"""
    _header, sections = load(pool_path)
    removed = 0
    for d in list(sections.keys()):
        kept = []
        for seq, line in enumerate(sections[d], 1):
            info = parse_item(line)
            eid = make_event_id(d, (info or {}).get("time") or "", seq)
            if eid in event_ids:
                removed += 1
            else:
                kept.append(line)
        sections[d] = kept
    header_lines = _header or ["# 原始事件", ""]
    from xlib.event_pool import render
    _atomic_write(pool_path, render(header_lines, sections))
    return removed


# ---------------- 主流程 ----------------

def _slice_payload(slice_events, net, extra=""):
    return _prompt(slice_events, net) + (("\n\n" + extra) if extra else "")


def run_ingest(pool_path: Path, net_path: Path, archive_dir: Path,
               *, call_fn=None, budget=None, force=False, dry_run=False,
               now=None, cap=SOFT_CAP, size=SLICE_SIZE,
               daily_quota=0, write_json=None, log=print) -> dict:
    """执行一批入网。call_fn(messages,purpose,item_count)→str；测试可注入。"""
    now = now or local_now()
    events = load_events(pool_path)
    reason = trigger_reason(events, now, force)
    stats = {"events": len(events), "trigger": reason, "slices": 0,
             "slices_ok": 0, "slices_bad": 0, "nodes": 0, "schema_ok": 0,
             "duplicates": 0, "updates": 0, "archived": 0, "quarantined": 0,
             "removed": 0, "skipped": False, "kind_dist": {}, "cue_total": 0,
             "source_coverage": 0.0, "note_repairs": 0, "note_repair_errors": [],
             "quota_skipped": 0, "habit_folded": 0}
    if not reason:
        stats["skipped"] = True
        log("[入网] SKIP 未到触发条件（%d 条）" % len(events))
        return stats
    if not events:
        stats["skipped"] = True
        log("[入网] SKIP 池子为空")
        return stats

    net = _read_json(net_path, {"memories": []})
    memories = [m for m in (net.get("memories") or []) if isinstance(m, dict) and m.get("id")]
    slices = split_slices(events, cap=cap, size=size)
    stats["slices"] = len(slices)
    all_new, bad = [], []
    for i, sl in enumerate(slices):
        purpose = "ingest-%d-%d" % (i, len(sl))
        last_err = ""
        for attempt in range(1, MAX_RETRY + 1):
            try:
                extra = ""
                if attempt > 1 and "时间顺序" in last_err:
                    extra = ("【重试修正】上一版 note 时间顺序不对：不要把“第二天下午/晚上”写在前面再补“上午”。"
                             "请严格按当天上午→中午→下午→晚上重写 note；其他字段可保留。")
                elif attempt > 1 and last_err:
                    extra = "【重试修正】上一版失败原因：%s。请修正后重新输出完整 JSON。" % last_err
                raw = call_fn(_slice_payload(sl, net, extra), purpose, len(sl)) if call_fn else None
                if raw is None:
                    raise SliceError("无模型调用器")
                obj = _clean_json(raw)
                raw_nodes = obj.get("nodes")
                if raw_nodes is None:
                    raw_nodes = []
                if not isinstance(raw_nodes, list):
                    raise SliceError("nodes 必须是数组")
                raw_hits = obj.get("habit_hits") or []
                if not isinstance(raw_hits, list):
                    raise SliceError("habit_hits 必须是数组")
                if not raw_nodes and not raw_hits:
                    raise SliceError("nodes 为空")
                ev_by_id = {e["event_id"]: e for e in sl}
                used_ids = {str(m.get("id")) for m in memories} | {str(n.get("id")) for n in all_new}
                prep = [_prep_node(n, ev_by_id, used_ids, set()) for n in raw_nodes]
                hidx = _habit_index(memories + [n for g in all_new for n in g["nodes"]] + prep)
                hits = [_prep_habit_hit(h, ev_by_id, hidx) for h in raw_hits]
                covered = {s for n in prep for s in n.get("source") or []}
                covered |= {e for h in hits for e in h["event_ids"]}
                missing = sorted(set(ev_by_id) - covered)
                if missing:
                    raise SliceError("有原料未被任何节点或 habit_hits 引用: %s" % missing)
                fixed, repair_errors = _repair_notes(prep, call_fn)
                stats["note_repairs"] += fixed
                stats["note_repair_errors"] += repair_errors
                if repair_errors:
                    log("[入网] note 修复未完全成功: %s" % "；".join(repair_errors[:3]))
                updates = obj.get("updates") or []
                if not isinstance(updates, list):
                    raise SliceError("updates 必须是数组")
                all_new.append({"slice": i, "nodes": prep, "updates": updates,
                                "events": sl, "habit_hits": hits})
                stats["schema_ok"] += len(prep) + len(hits)
                break
            except BudgetExceeded as e:
                stats["skipped"] = True
                log("[入网] 预算用尽: %s" % e)
                return stats
            except Exception as e:
                last_err = "%s: %s" % (type(e).__name__, e)
                log("[入网] 分片 %d 第 %d/%d 次失败: %s" % (i, attempt, MAX_RETRY, last_err))
        else:
            bad.append({"slice": i, "events": sl, "reason": last_err})

    stats["slices_ok"] = len(all_new)
    stats["slices_bad"] = len(bad)
    stats["nodes"] = sum(len(x["nodes"]) for x in all_new)
    if not all_new:
        for b in bad:
            _append_quarantine(archive_dir, b["events"], "重试 %d 次仍失败：%s" % (MAX_RETRY, b["reason"]))
            stats["quarantined"] += len(b["events"])
        log("[入网] 无成功分片；已隔离 %d 条" % stats["quarantined"])
        return stats

    # 合并新节点，检测重复
    fresh = []
    idx = _word_index(memories)
    for group in all_new:
        for node in group["nodes"]:
            if node.get("habit"):
                # 同一习惯再次被建成新节点：并日期/来源进已有习惯节点，不重复建
                same_h = next((m for m in (memories + fresh)
                               if m.get("habit") and m.get("habit_key") == node.get("habit_key")), None)
                if same_h is not None:
                    _merge_node(same_h, node)
                    for d in (node.get("occurrence_dates") or []):
                        _fold_into_habit(same_h, d)
                    try:
                        same_h["repeat_count"] = max(int(same_h.get("repeat_count") or 0),
                                                     int(node.get("repeat_count") or 0))
                    except (TypeError, ValueError):
                        pass
                    stats["duplicates"] += 1
                    continue
            dup = _find_duplicate(node, memories + fresh, idx)
            if dup:
                _merge_node(dup, node)
                if dup.get("habit") and not node.get("habit"):
                    # 新建的普通节点撞上习惯节点：按“又一次发生”并入，不另起炉灶
                    _fold_into_habit(dup, str(node.get("as_of") or "")[:10], node.get("source") or [])
                stats["duplicates"] += 1
            else:
                fresh.append(node)
                for f in ("keys", "tags", "anchors", "places", "objects", "actions", "cues"):
                    for w in (node.get(f) or []):
                        if str(w).strip():
                            idx.setdefault(str(w), set()).add(node["id"])
    # 日写入配额（2026-12-25 第一阶段）：只限制 daily/trivia 新节点，重要类型豁免。
    # 注意：source_coverage 仍按配额裁剪前解析出的节点计算，避免 AutoIngest 误判覆盖不足。
    all_parsed = [n for g in all_new for n in g["nodes"]]
    quota = int(daily_quota or 0)
    if quota > 0:
        today = now.strftime("%Y-%m-%d")
        used_today = sum(
            1 for m in memories
            if str(m.get("kind") or "") in ("daily", "trivia")
            and str(m.get("created_at") or "").startswith(today)
        )
        slots = max(0, quota - used_today)
        kept, skipped_nodes = [], []
        used = 0
        for node in fresh:
            if str(node.get("kind") or "") in ("daily", "trivia"):
                if used >= slots:
                    skipped_nodes.append(node)
                    continue
                used += 1
            kept.append(node)
        fresh = kept
        stats["quota_skipped"] = len(skipped_nodes)
        if skipped_nodes:
            log("[入网] 日配额 %d 已用 %d，跳过 %d 条 daily/trivia（原始事件仍归档）"
                % (quota, used_today + used, len(skipped_nodes)))
    created_at = now.strftime("%Y-%m-%d %H:%M:%S")
    for node in fresh:
        node.setdefault("created_at", created_at)
    # 习惯节点归并（2026-12-26）：同一类反复互动的又一次发生 → 只追加日期/来源，不新长 daily
    hidx_apply = _habit_index(memories + fresh)
    for group in all_new:
        for hit in group.get("habit_hits") or []:
            target = hidx_apply.get(hit["target_id"])
            if target is None:
                continue
            _fold_into_habit(target, hit["date"], hit["event_ids"])
            stats["habit_folded"] += 1
    # 应用 pending 更新（所有成功分片的 updates）
    up_errors = _apply_updates([u for g in all_new for u in g["updates"]], memories)
    if up_errors:
        # 更新非法不写网络：整批保持原状，避免半成功。
        for b in bad:
            _append_quarantine(archive_dir, b["events"], "重试 %d 次仍失败：%s" % (MAX_RETRY, b["reason"]))
            stats["quarantined"] += len(b["events"])
        stats["updates_error"] = up_errors
        log("[入网] pending 更新非法，未写网络: %s" % "；".join(up_errors))
        return stats
    stats["updates"] = sum(len(g["updates"]) for g in all_new)
    memories += fresh
    stats["nodes"] = len(fresh)
    stats["kind_dist"] = {k: sum(1 for n in fresh if n.get("kind") == k) for k in KINDS}
    stats["cue_total"] = sum(len(n.get("cues") or []) for n in fresh)
    _covered = {s for n in all_parsed for s in (n.get("source") or [])}
    _covered |= {e for g in all_new for h in (g.get("habit_hits") or []) for e in h["event_ids"]}
    stats["source_coverage"] = round(
        len(_covered & {e["event_id"] for e in events})
        / float(len(events)), 4) if events else 0.0

    if dry_run:
        log("[入网] DRY-RUN：将新增 %d 条、合并重复 %d 条、并入习惯 %d 次、归档 %d 条；不写盘"
            % (len(fresh), stats["duplicates"], stats["habit_folded"],
               sum(len(g["events"]) for g in all_new)))
        return stats

    # 先写网络临时文件 + 原子替换；失败则不动归档/池子
    out = {"schema_version": "v4",
           "generated_at": local_now().strftime("%Y-%m-%d %H:%M:%S"),
           "memories": memories}
    wj = write_json or _atomic_write_json
    try:
        wj(Path(net_path), out)
    except Exception as e:
        for b in bad:
            _append_quarantine(archive_dir, b["events"], "重试 %d 次仍失败：%s" % (MAX_RETRY, b["reason"]))
            stats["quarantined"] += len(b["events"])
        stats["write_error"] = "%s: %s" % (type(e).__name__, e)
        log("[入网] 写网络失败，未归档/未清池: %s" % stats["write_error"])
        return stats

    # 网络写成功后才归档；只归档成功分片
    processed_ids = set()
    for g in all_new:
        _append_archive(archive_dir, g["events"])
        processed_ids |= {e["event_id"] for e in g["events"]}
        stats["archived"] += len(g["events"])
    for b in bad:
        _append_quarantine(archive_dir, b["events"], "重试 %d 次仍失败：%s" % (MAX_RETRY, b["reason"]))
        processed_ids |= {e["event_id"] for e in b["events"]}
        stats["quarantined"] += len(b["events"])

    try:
        stats["removed"] = _remove_events_from_pool(pool_path, processed_ids)
    except Exception as e:
        stats["pool_error"] = "%s: %s" % (type(e).__name__, e)
        log("[入网] 清池失败（网络/归档已写）: %s" % stats["pool_error"])
    log("[入网] 完成：节点 +%d，重复 %d，并入习惯 %d 次，配额跳过 %d，归档 %d，隔离 %d，清池 %d"
        % (stats["nodes"], stats["duplicates"], stats["habit_folded"],
           stats.get("quota_skipped", 0),
           stats["archived"], stats["quarantined"], stats["removed"]))
    return stats


def _read_json(path: Path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return default


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--pool", default=str(POOL_FILE))
    ap.add_argument("--net", default=str(WORK_FILE))
    ap.add_argument("--archive-dir", default=str(Path(POOL_FILE).parent / "原始事件-归档"))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--cap", type=int, default=SOFT_CAP)
    ap.add_argument("--size", type=int, default=SLICE_SIZE)
    ap.add_argument("--daily-quota", type=int, default=0)
    args = ap.parse_args(argv)

    if Path(args.net).resolve() == Path(MEM_DIR / "记忆网络.json").resolve():
        print("ERROR: 拒绝写主网络 记忆网络.json；请传 work 副本")
        return 2

    try:
        provider = _provider()
    except Exception as e:
        print("[入网] SKIPPED：API 配置不可用：%s" % e)
        return 0
    budget = ApiBudget()
    def call_fn(prompt, purpose, item_count):
        return _call_default(provider, budget,
                             [{"role": "system",
                               "content": render_prompt(load_prompt_block("通用·严格JSON"),
                                                        role="记忆入网助手")},
                              {"role": "user", "content": prompt}],
                             purpose, item_count)
    stats = run_ingest(Path(args.pool), Path(args.net), Path(args.archive_dir),
                       call_fn=call_fn, budget=budget, force=args.force,
                       dry_run=args.dry_run, cap=args.cap, size=args.size,
                       daily_quota=args.daily_quota)
    print(json.dumps(stats, ensure_ascii=False, indent=1))
    print("[预算] 已用 %d/%d" % (budget.used, budget.max_calls))
    return 0


if __name__ == "__main__":
    sys.exit(main())
