# -*- coding: utf-8 -*-
"""模型定期维护记忆网络（增量 + 台账锚点 + 合并粒度分级；手动触发，后续可接后台自动）。

定位（见经验 model-driven-memory-consolidation）：
- 语义相似度 / 同一件事 / 习惯归纳交给模型判断；
- 代码只负责：挑增量候选、召回相关旧节点与台账锚点、给提示词、校验证据 id 与 op 结构、
  备份、落盘、生成审查预览、更新维护台账；
- 默认 dry-run：只输出 memory_ops / habit_ops 与 Markdown 预览，不改主网、不写默契、不更新台账；
- --apply 才写：写前备份（bak-llm），主网合并保留原节点归档，默契只动「默契候选」，成功后更新台账。

增量方式（2026-12-25 增强）：
- 持久化台账 `companion-ui/记忆/记忆维护台账.json`：last_run_at / processed_node_ids /
  anchors（merge/episode/pattern 的规范 id、文本、日期、evidence、次数、首末日期）/ recent_runs；
- 首次无台账：全量取近 days 天做 baseline；台账损坏：降级为近 max(days,60) 天 + 现有默契文件；
- 之后每次候选池 = delta（上次维护后新增/修改）+ related_history（按增量与锚点关键词从主网召回的旧节点）
  + anchors（台账锚点，带给模型）。

合并粒度分级（memory_ops.merge.level）：
- duplicate：同一件事的重复版本，必须同一天 / 同 event_key / source 有重合；
- episode：同一主题的有限事件簇（absorbs 1~4、跨度 ≤14 天，记录 occurrence_dates）；
- pattern：反复出现的惯常行为，不走 merge，改走 habit_ops（按 candidate_type 定阈值：
  habit 需 ≥3 个不同日期才允许 promote=true；rule / ritual 明确约定或老规矩 ≥1 个日期即可）。

用法（在 api_brain 目录下运行）：
    python memory_llm_maintain.py --dry-run
    python memory_llm_maintain.py --apply
"""
from __future__ import annotations

import argparse
import copy
import json
import re
import shutil
import sys
from datetime import datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent
ROOT = BASE.parent
sys.path.insert(0, str(BASE))

from memory_ingest import _clean_json, _normalize_expire  # noqa: E402
import memory_habits as mh  # noqa: E402
import memory_maint_records as mmr  # noqa: E402
from memory_weekly import _backup_main, _append_archive  # noqa: E402
from xlib.clock import local_now  # noqa: E402
from xlib.net_schema import validate_node  # noqa: E402
from xlib.prompt_library import load_prompt_block, render_prompt  # noqa: E402
from xlib.xio import _atomic_write, _atomic_write_json  # noqa: E402

NET_DEFAULT = ROOT / "companion-ui" / "记忆" / "记忆网络.json"
HABITS_DEFAULT = ROOT / "companion-ui" / "他" / "默契.md"
ARCHIVE_DEFAULT = ROOT / "companion-ui" / "记忆" / "记忆网络-archive.json"
LEDGER_NAME = "记忆维护台账.json"
LEDGER_DEFAULT = ROOT / "companion-ui" / "记忆" / LEDGER_NAME
BACKUP_DEFAULT = ROOT / "companion-ui" / "记忆" / "备份"
OUT_DIR_DEFAULT = ROOT / "工程文档" / "记忆设计" / "维护预览"
ALLOWED_KINDS = {"daily", "trivia", "shared", ""}
UPDATE_FIELDS = {"title", "note", "keys", "tags"}
MERGE_LEVELS = ("duplicate", "episode", "summary", "pattern")
FORBIDDEN_MERGE_KINDS = ("milestone", "fact")
EPISODE_MAX_ABSORB = 4
EPISODE_MAX_SPAN_DAYS = 14
# 粗粒度 summary：只给已放置 ≥14 天的普通 daily/trivia 做模糊摘要合并
SUMMARY_MIN_AGE_DAYS = 14
SUMMARY_MAX_ABSORB = 9
SUMMARY_MAX_SPAN_DAYS = 30
SUMMARY_MAX_NOTE_LEN = 220
SUMMARY_ALLOWED_KINDS = ("daily", "trivia")
MAX_RELATED_DEFAULT = 30
RECENT_RUNS_KEEP = 12
PROCESSED_IDS_CAP = 2000
TOKEN_FIELDS = ("keys", "tags", "actions", "places", "people")


def _norm(s):
    return re.sub(r"[\s，。！？、,.!?：:；;“”\"'（）()《》<>·\-]+", "", str(s or "")).lower()


def _date(s):
    try:
        return datetime.strptime(str(s or "")[:10], "%Y-%m-%d")
    except Exception:
        return None


def _ts_key(s) -> str:
    return str(s or "").strip().replace("T", " ").ljust(19)[:19]


def _full_date(s, now: datetime | None = None) -> str:
    """把 YYYY-MM-DD 或 MM/DD 归一成 YYYY-MM-DD；非法返回空串。"""
    raw = str(s or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
        try:
            datetime.strptime(raw, "%Y-%m-%d")
            return raw
        except Exception:
            return ""
    m = re.fullmatch(r"(\d{1,2})[/-](\d{1,2})", raw)
    if m:
        base = now or local_now()
        mo, dd = int(m.group(1)), int(m.group(2))
        try:
            d = datetime(base.year, mo, dd)
        except Exception:
            return ""
        # 跨年：MM/DD 比今天晚超过 2 天，视为去年
        if (d - base).days > 2:
            try:
                d = datetime(base.year - 1, mo, dd)
            except Exception:
                return ""
        return d.strftime("%Y-%m-%d")
    return ""


def _node_tokens(node: dict) -> set:
    toks = set()
    for f in TOKEN_FIELDS:
        for v in (node.get(f) or []):
            t = _norm(v)
            if t:
                toks.add(t)
    ek = _norm(node.get("event_key") or "")
    if ek:
        toks.add(ek)
    return toks


def _age_band(age_days: int) -> str:
    if age_days <= 7:
        return "fresh"
    if age_days <= 30:
        return "recent"
    if age_days <= 90:
        return "old"
    return "longterm"


def _make_row(m: dict, as_of: str, now: datetime | None = None) -> dict:
    row = {
        "id": str(m.get("id")), "kind": str(m.get("kind") or "") or "legacy",
        "who": str(m.get("who") or ""), "as_of": as_of,
        "title": str(m.get("title") or ""), "note": str(m.get("note") or "")[:260],
        "keys": list(m.get("keys") or [])[:4], "tags": list(m.get("tags") or [])[:8],
    }
    for f, cap in (("actions", 8), ("places", 8), ("people", 8), ("source", 4)):
        vals = list(m.get(f) or [])
        if vals:
            row[f] = vals[:cap]
    if m.get("event_key"):
        row["event_key"] = str(m.get("event_key"))
    for f in ("created_at", "updated_at", "merge_level"):
        if m.get(f):
            row[f] = str(m.get(f))
    if m.get("occurrence_dates"):
        row["occurrence_dates"] = list(m.get("occurrence_dates"))[:12]
    emo = [str(x).strip() for x in (m.get("emotions") or []) if str(x).strip()]
    if emo:
        row["emotions"] = emo[:6]
    mood = []
    for x in (m.get("mood") or [])[:4]:
        if isinstance(x, dict) and x.get("name"):
            mood.append({"name": str(x.get("name")), "weight": x.get("weight", 0.5)})
        elif isinstance(x, str) and x.strip():
            mood.append({"name": x.strip(), "weight": 0.5})
    if mood:
        row["mood"] = mood
    if now is not None:
        try:
            ad = (now.date() - datetime.strptime(as_of[:10], "%Y-%m-%d").date()).days
        except Exception:
            ad = 0
        ad = max(0, ad)
        row["age_days"] = ad
        row["age_band"] = _age_band(ad)
    return row


def _maintainable_row(m, now: datetime | None = None):
    """可进维护候选池的节点（排除 milestone/fact/pending/disputed/已被替代/无正文/无日期）。"""
    if not isinstance(m, dict) or not m.get("id"):
        return None
    kind = str(m.get("kind") or "")
    if kind not in ALLOWED_KINDS:
        return None
    if str(m.get("status") or "").strip().lower() == "pending":
        return None
    if m.get("disputed") is True or str(m.get("superseded_by") or "").strip():
        return None
    as_of = str(m.get("as_of") or "")[:10]
    if len(as_of) != 10:
        return None
    if not str(m.get("note") or "").strip():
        return None
    return _make_row(m, as_of, now=now)


def _public_row(row: dict) -> dict:
    return {k: v for k, v in row.items() if not str(k).startswith("_")}


def prompt_row(row: dict) -> dict:
    """给模型看的精简字段（去掉内部召回用的 tokens）。"""
    keys = ("id", "kind", "who", "as_of", "title", "note", "keys", "tags",
            "event_key", "merge_level", "occurrence_dates",
            "age_days", "age_band", "emotions", "mood")
    return {k: row[k] for k in keys if k in row and row[k] not in (None, "", [])}


def full_snapshot_rows(memories: list[dict], now: datetime | None = None) -> list[dict]:
    """全量模式：把所有主网节点完整交给模型（不按 delta/processed/相似度预筛）。

    保留全部字段（含 status/due/chain/event_key/source/merged_from 等），额外附
    age_days/age_band 供模型自己套时间标尺。
    """
    rows = []
    now = now or local_now()
    for m in memories:
        if not isinstance(m, dict) or not m.get("id"):
            continue
        row = copy.deepcopy(m)
        as_of = str(row.get("as_of") or "")[:10]
        if len(as_of) == 10:
            try:
                ad = max(0, (now.date() - datetime.strptime(as_of, "%Y-%m-%d").date()).days)
                row["age_days"] = ad
                row["age_band"] = _age_band(ad)
            except Exception:
                pass
        rows.append(row)
    return rows


def collect_candidates(net_path: Path, now: datetime, days: int = 30,
                       max_nodes: int = 160) -> list[dict]:
    """兼容旧接口：取近 days 天可维护节点（baseline 用）。"""
    data = json.loads(Path(net_path).read_text(encoding="utf-8"))
    cutoff = (now - timedelta(days=max(1, int(days)))).strftime("%Y-%m-%d")
    rows = []
    for m in (data.get("memories") or []):
        r = _maintainable_row(m, now=now)
        if r is None or r["as_of"] < cutoff:
            continue
        rows.append(_public_row(r))
    rows.sort(key=lambda x: (x["as_of"], x["id"]))
    if len(rows) > int(max_nodes):
        rows = rows[-int(max_nodes):]
    return rows


# ---------------------------------------------------------------- 维护台账

def _empty_ledger() -> dict:
    return {"version": 1, "last_run_at": "", "processed_node_ids": [],
            "anchors": [], "recent_runs": []}


def _norm_anchor(a: dict, now: datetime | None = None) -> dict:
    ev, seen = [], set()
    for x in (a.get("evidence") or []):
        s = str(x).strip()
        if s and s not in seen:
            seen.add(s)
            ev.append(s)
    dates = sorted({d for d in (_full_date(x, now) for x in (a.get("dates") or [])) if d})
    try:
        count = int(a.get("count") or 0)
    except Exception:
        count = 0
    if count <= 0:
        count = max(len(dates), len(ev), 1)
    kind = str(a.get("kind") or "pattern").strip() or "pattern"
    out = {
        "kind": kind,
        "canon": str(a.get("canon") or "").strip(),
        "text": str(a.get("text") or "").strip()[:160],
        "dates": dates, "evidence": ev[:20], "count": count,
        "first_date": dates[0] if dates else str(a.get("first_date") or "")[:10],
        "last_date": dates[-1] if dates else str(a.get("last_date") or "")[:10],
        "updated_at": str(a.get("updated_at") or ""),
    }
    if kind == "pattern":
        # candidate_type：缺失/空/非法一律回落 habit（兼容旧台账）
        ct, _err = mh.parse_candidate_type(a.get("candidate_type"))
        out["candidate_type"] = ct or mh.CANDIDATE_TYPE_DEFAULT
    return out


def load_ledger(ledger_path: Path):
    """读台账，返回 (ledger, status)；status ∈ ok / missing / corrupt。损坏不抛错。"""
    p = Path(ledger_path)
    if not p.exists():
        return _empty_ledger(), "missing"
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("台账不是 JSON 对象")
        lg = _empty_ledger()
        lg["last_run_at"] = str(raw.get("last_run_at") or "")
        lg["processed_node_ids"] = [str(x).strip() for x in (raw.get("processed_node_ids") or [])
                                    if str(x).strip()]
        anchors = []
        for a in (raw.get("anchors") or []):
            if isinstance(a, dict) and (a.get("text") or a.get("canon")):
                anchors.append(_norm_anchor(a))
        lg["anchors"] = anchors
        lg["recent_runs"] = [r for r in (raw.get("recent_runs") or []) if isinstance(r, dict)][-RECENT_RUNS_KEEP:]
        return lg, "ok"
    except Exception:
        return _empty_ledger(), "corrupt"


def _merge_anchor_list(old_anchors: list, new_anchors: list, now: datetime) -> list:
    out = [dict(a) for a in (old_anchors or [])]
    stamp = now.strftime("%Y-%m-%d %H:%M:%S")
    for na in new_anchors:
        na = _norm_anchor(na, now)
        hit = None
        for i, a in enumerate(out):
            same_canon = bool(na["canon"]) and a.get("canon") == na["canon"] and a.get("kind") == na["kind"]
            same_text = bool(_norm(na["text"])) and _norm(a.get("text")) == _norm(na["text"])
            if same_canon or same_text:
                hit = i
                break
        if hit is None:
            na["updated_at"] = na.get("updated_at") or stamp
            out.append(na)
            continue
        a = out[hit]
        dates = sorted(set(a.get("dates") or []) | set(na["dates"]))
        ev = list(a.get("evidence") or [])
        for x in na["evidence"]:
            if x not in ev:
                ev.append(x)
        a["dates"] = dates
        a["evidence"] = ev[:20]
        a["count"] = int(a.get("count") or 0) + max(1, int(na["count"]))
        a["first_date"] = dates[0] if dates else (a.get("first_date") or na["first_date"])
        a["last_date"] = dates[-1] if dates else max(str(a.get("last_date") or ""), str(na["last_date"] or ""))
        if na["text"] and len(na["text"]) >= len(str(a.get("text") or "")):
            a["text"] = na["text"]
        if na["canon"] and not a.get("canon"):
            a["canon"] = na["canon"]
        if na.get("candidate_type") and (
                not a.get("candidate_type") or a.get("candidate_type") == mh.CANDIDATE_TYPE_DEFAULT):
            a["candidate_type"] = na["candidate_type"]
        a["updated_at"] = stamp
    return out


def collect_delta(data: dict, ledger: dict, ledger_status: str, now: datetime,
                  days: int = 30, max_nodes: int = 160):
    """返回 (delta_rows, all_rows)。all_rows 带内部 `_tokens` 供召回。"""
    rows_all = []
    for m in (data.get("memories") or []):
        r = _maintainable_row(m, now=now)
        if r is None:
            continue
        r["_tokens"] = sorted(_node_tokens(m))
        rows_all.append(r)
    rows = []
    if ledger_status != "ok":
        # 缺失：近 days 天 baseline；损坏：降级近 max(days,60) 天
        win = int(days) if ledger_status == "missing" else max(int(days), 60)
        cutoff = (now - timedelta(days=max(1, win))).strftime("%Y-%m-%d")
        rows = [r for r in rows_all if r["as_of"] >= cutoff]
    else:
        last_s = _ts_key(ledger.get("last_run_at"))
        last = _date(ledger.get("last_run_at"))
        if last is None:
            cutoff = (now - timedelta(days=max(int(days), 60))).strftime("%Y-%m-%d")
            rows = [r for r in rows_all if r["as_of"] >= cutoff]
        else:
            last_day_cutoff = (last - timedelta(days=1)).strftime("%Y-%m-%d")
            processed = set(ledger.get("processed_node_ids") or [])
            for r in rows_all:
                unprocessed = r["id"] not in processed
                ts = _ts_key(r.get("updated_at") or r.get("created_at") or "")
                modified = bool(ts.strip()) and ts > last_s
                recent = r["as_of"] >= last_day_cutoff
                if modified or (unprocessed and recent):
                    rows.append(r)
    rows.sort(key=lambda x: (x["as_of"], x["id"]))
    if len(rows) > int(max_nodes):
        rows = rows[-int(max_nodes):]
    return rows, rows_all


def collect_related(rows_all: list, delta_rows: list, anchors: list,
                    max_related: int = MAX_RELATED_DEFAULT, exclude_ids=None) -> list:
    """用 delta 节点的 keys/tags/actions/places/people/event_key + 锚点关键词召回相关旧节点。"""
    limit = max(20, min(40, int(max_related or MAX_RELATED_DEFAULT)))
    exclude = {r["id"] for r in delta_rows} | set(exclude_ids or [])
    delta_tokens = set()
    for r in delta_rows:
        delta_tokens |= set(r.get("_tokens") or [])
    anchor_texts, anchor_ev, anchor_canon = [], set(), set()
    for a in (anchors or []):
        t = _norm(a.get("text") or "")
        if t:
            anchor_texts.append(t)
        for x in (a.get("evidence") or []):
            anchor_ev.add(str(x))
        if a.get("canon"):
            anchor_canon.add(str(a["canon"]))
            if a.get("kind") in ("duplicate", "episode", "summary"):
                anchor_ev.add(str(a["canon"]))
    by_id = {r["id"]: r for r in rows_all}
    anchor_tokens = set()
    for x in anchor_ev | anchor_canon:
        r = by_id.get(x)
        if r:
            anchor_tokens |= set(r.get("_tokens") or [])
    scored = []
    for r in rows_all:
        if r["id"] in exclude:
            continue
        toks = set(r.get("_tokens") or [])
        score = 0
        score += len(toks & delta_tokens)
        score += 2 * len(toks & anchor_tokens)
        if anchor_texts:
            for t in toks:
                if len(t) >= 2 and any(t in at for at in anchor_texts):
                    score += 2
        in_anchor = r["id"] in anchor_ev or r["id"] in anchor_canon
        if in_anchor:
            score += 3
        if score > 0:
            scored.append((score, in_anchor, r))
    scored.sort(key=lambda x: (-x[0], x[2]["as_of"], x[2]["id"]))
    out, seen = [], set()
    # 先保锚点相关节点（canonical keep / merged / 证据节点）
    for score, in_anchor, r in scored:
        if in_anchor and len(out) < min(12, limit):
            out.append(r)
            seen.add(r["id"])
    for score, _in_anchor, r in scored:
        if len(out) >= limit:
            break
        if r["id"] not in seen:
            out.append(r)
            seen.add(r["id"])
    return out[:limit]


def select_anchors(anchors: list, delta_rows: list, related_rows: list, limit: int = 8) -> list:
    """挑与本次增量相关的台账锚点；无增量时带出最近锚点，保证模型仍能看到历史整理结果。"""
    anchors = list(anchors or [])
    if not anchors:
        return []
    rel_ids = {r["id"] for r in related_rows} | {r["id"] for r in delta_rows}
    delta_tokens = set()
    for r in delta_rows:
        delta_tokens |= set(r.get("_tokens") or [])
    delta_dates = {r["as_of"] for r in delta_rows}

    def _recent_key(a):
        return (str(a.get("last_date") or ""), str(a.get("updated_at") or ""),
                int(a.get("count") or 0))

    if not delta_rows:
        return sorted(anchors, key=_recent_key, reverse=True)[:limit]
    scored = []
    for a in anchors:
        text_norm = _norm(a.get("text") or "")
        score = 0
        for t in delta_tokens:
            if len(t) >= 2 and t in text_norm:
                score += 1
        ev = set(a.get("evidence") or [])
        if a.get("canon"):
            ev.add(a["canon"])
        score += 2 * len(ev & rel_ids)
        if delta_dates and set(a.get("dates") or []) & delta_dates:
            score += 1
        scored.append((score, a))
    hit = [a for s, a in sorted(scored, key=lambda x: (-x[0], _recent_key(x[1])), reverse=False) if s > 0]
    hit.sort(key=lambda a: _recent_key(a), reverse=True)
    if len(hit) < 4:
        for a in sorted(anchors, key=_recent_key, reverse=True):
            if a not in hit:
                hit.append(a)
            if len(hit) >= min(6, limit):
                break
    return hit[:limit]


def _anchors_from_ops(memory_ops: list, habit_ops: list, cand_by_id: dict, now: datetime) -> list:
    out = []
    stamp = now.strftime("%Y-%m-%d %H:%M:%S")
    for op in (memory_ops or []):
        if op.get("op") != "merge":
            continue
        level = op.get("level") or "duplicate"
        keep = op["keep"]
        ev = [keep] + list(op.get("absorb") or [])
        dates = []
        for x in op.get("occurrence_dates") or []:
            fd = _full_date(x, now)
            if fd and fd not in dates:
                dates.append(fd)
        for x in ev:
            r = cand_by_id.get(x) or {}
            d = str(r.get("as_of") or "")[:10]
            if len(d) == 10 and d not in dates:
                dates.append(d)
        dates = sorted(dates)
        kc = cand_by_id.get(keep) or {}
        text = str(op.get("title") or kc.get("title") or "").strip()[:160]
        out.append({"kind": level, "canon": keep, "text": text, "dates": dates,
                    "evidence": ev, "count": max(len(ev), len(set(dates)), 1),
                    "first_date": dates[0] if dates else "", "last_date": dates[-1] if dates else "",
                    "updated_at": stamp})
    for op in (habit_ops or []):
        if op.get("op") not in ("add_candidate", "promote_candidate", "consolidate_candidate"):
            continue
        raw_text = str(op.get("text") or op.get("match") or "").strip()
        if not raw_text:
            continue
        if op.get("op") == "consolidate_candidate":
            raw_text = str(op.get("text") or "").strip()
        dates = sorted({d for d in (_full_date(x, now) for x in (op.get("dates") or [])) if d})
        ev = [str(x) for x in (op.get("evidence") or []) if str(x).strip()]
        clean = re.sub(r"^\[[^\]]+\]\s*", "", raw_text).strip()
        ct, _ct_err = mh.parse_candidate_type(op.get("candidate_type"))
        out.append({"kind": "pattern", "canon": "habit:" + _norm(clean)[:24], "text": raw_text[:160],
                    "dates": dates, "evidence": ev, "count": max(len(dates), len(ev), 1),
                    "first_date": dates[0] if dates else "", "last_date": dates[-1] if dates else "",
                    "candidate_type": ct or mh.CANDIDATE_TYPE_DEFAULT,
                    "updated_at": stamp})
    return out


def _write_ledger(ledger_path: Path, ledger: dict, backup_dir: Path | None, now: datetime):
    p = Path(ledger_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.exists() and backup_dir:
        try:
            bd = Path(backup_dir)
            bd.mkdir(parents=True, exist_ok=True)
            stamp = now.strftime("%Y%m%d-%H%M%S")
            bp = bd / ("记忆维护台账.bak-llm-%s.json" % stamp)
            n = 1
            while bp.exists():
                bp = bd / ("记忆维护台账.bak-llm-%s-%d.json" % (stamp, n))
                n += 1
            shutil.copy2(p, bp)
        except Exception:
            pass
    _atomic_write_json(p, ledger)


# ---------------------------------------------------------------- 模型调用

def _provider(name: str):
    from xlib.llm import load_config, load_aux_provider
    cfg, main_provider, _persona = load_config()
    if str(name or "main").lower() == "aux":
        return load_aux_provider(cfg)
    return main_provider


def _call_model(provider, prompt: str, *, full: bool = False) -> str:
    from xlib.llm import call_api
    messages = [
        {"role": "system", "content": render_prompt(load_prompt_block("通用·严格JSON"),
                                                     role="记忆维护助手")},
        {"role": "user", "content": prompt},
    ]
    _pname = str(provider.get("name") or provider.get("model") or "").lower()
    _is_ds = "deepseek" in _pname
    if _is_ds:
        # DeepSeek 思考模式：medium 强度；call_api 在 thinking 开启时不发 response_format，
        # 依靠「通用·严格JSON」提示词 + _clean_json 解析。
        # DeepSeek 对全量快照输出比 Gemini 啰嗦，实测 8k 会 finish=length 截断，故放宽：
        return call_api(provider, messages, 0.2, 16000 if full else 8000, json_mode=True, thinking=True,
                        reasoning_effort="medium",
                        timeouts=(150, 240, 300) if full else (90, 150, 210),
                        max_tokens_cap=32000 if full else 16000)
    # 非 DeepSeek（如回滚 Gemini）：全量快照约 6~7 万 tokens，给足超时避免误判网络失败
    return call_api(provider, messages, 0.2, 4000, json_mode=True, thinking=False,
                    timeouts=(90, 150, 210) if full else None)


def _candidate_evidence(cand_by_id: dict, ids: list[str]) -> str:
    parts = []
    for i in ids:
        m = cand_by_id.get(str(i)) or {}
        parts.append("%s《%s》" % (i, str(m.get("title") or "")[:24]))
    return "；".join(parts)


# ---------------------------------------------------------------- 校验

def _node_block_reason(c: dict) -> str:
    kind = str(c.get("kind") or "")
    if kind in FORBIDDEN_MERGE_KINDS:
        return "kind=%s 不允许合并" % kind
    if str(c.get("status") or "").strip().lower() == "pending":
        return "pending 节点不允许合并"
    if c.get("disputed") is True:
        return "disputed 节点不允许合并"
    if str(c.get("superseded_by") or "").strip():
        return "已被替代节点不允许合并"
    return ""


def _distinct_habit_dates(dates: list) -> int:
    keys = set()
    for d in dates or []:
        fd = _full_date(d)
        keys.add(fd[5:] if fd else str(d))
    return len(keys)


def validate_ops(obj: dict, candidates: list[dict], habits_text: str = "",
                 *, allow_legacy_level: bool = True, full_mode: bool = False) -> dict:
    """校验模型 op：结构与安全约束 + 合并粒度硬闸（全量模式信任模型，只保留安全闸）。"""
    cand_by_id = {str(c["id"]): c for c in candidates}
    out = {"memory_ops": [], "habit_ops": [], "errors": [], "repairs": [], "summary": ""}
    if not isinstance(obj, dict):
        out["errors"].append("模型输出不是 JSON 对象")
        return out
    out["summary"] = str(obj.get("summary") or "").strip()[:300]
    used = set()
    mops = obj.get("memory_ops")
    if mops is None:
        mops = []
    if not isinstance(mops, list):
        out["errors"].append("memory_ops 不是数组")
        mops = []
    for idx, op in enumerate(mops[:40 if full_mode else 8]):
        if not isinstance(op, dict):
            out["errors"].append("memory_ops[%d] 不是对象" % idx)
            continue
        typ = str(op.get("op") or "")
        reason = str(op.get("reason") or "").strip()[:300]
        if typ == "merge":
            keep0 = str(op.get("keep") or "").strip()
            absorb_raw = op.get("absorb")
            if keep0 not in cand_by_id:
                out["errors"].append("merge keep 不在候选: %s" % keep0)
                continue
            if not isinstance(absorb_raw, list) or not (1 <= len(absorb_raw) <= 12):
                out["errors"].append("merge absorb 需 1~12 个 id: %s" % keep0)
                continue
            absorb0 = [str(x).strip() for x in absorb_raw if str(x).strip()]
            if len(set(absorb0)) != len(absorb0) or keep0 in absorb0:
                out["errors"].append("merge absorb 重复或含 keep: %s" % keep0)
                continue
            bad = [x for x in absorb0 if x not in cand_by_id]
            if bad:
                out["errors"].append("merge absorb 不在候选: %s" % ",".join(bad))
                continue
            if any(x in used for x in [keep0] + absorb0):
                out["errors"].append("merge id 已被前一个 op 使用: %s" % keep0)
                continue
            # ---- 粒度分级
            lv_raw = str(op.get("level") or "").strip().lower()
            if not lv_raw:
                if allow_legacy_level:
                    level = "duplicate"
                else:
                    out["errors"].append("merge 缺 level（duplicate/episode/summary）: %s" % keep0)
                    continue
            elif lv_raw not in MERGE_LEVELS:
                out["errors"].append("merge level 非法 %r: %s" % (lv_raw, keep0))
                continue
            else:
                level = lv_raw
            if level == "pattern":
                out["errors"].append("pattern 不走 merge，请用 habit_ops add_candidate: %s" % keep0)
                continue

            # ---- 自动修正兼容 keep / absorb 名单（不再因为一个不兼容节点整组作废）
            def _eligible(x):
                if full_mode:
                    if str(x.get("kind") or "") in FORBIDDEN_MERGE_KINDS:
                        return False
                    if x.get("disputed") is True or str(x.get("superseded_by") or "").strip():
                        return False
                    return True
                if _node_block_reason(x):
                    return False
                if level == "summary":
                    if x.get("kind") not in SUMMARY_ALLOWED_KINDS:
                        return False
                    try:
                        ad = int(x.get("age_days"))
                    except Exception:
                        ad = 0
                    return ad >= SUMMARY_MIN_AGE_DAYS
                return True

            def _compat(kc, xc):
                if full_mode:
                    return True
                if level == "summary":
                    if kc.get("kind") not in SUMMARY_ALLOWED_KINDS or xc.get("kind") not in SUMMARY_ALLOWED_KINDS:
                        return False
                    return (xc.get("who") == kc.get("who")) or (kc.get("who") == "both")
                same_who = (xc.get("who") == kc.get("who")) or (kc.get("who") == "both")
                same_kind = (xc.get("kind") == kc.get("kind")) or (
                    kc.get("kind") == "shared" and kc.get("who") == "both"
                    and xc.get("kind") in ("daily", "trivia"))
                return same_who and same_kind

            cluster_ids = [keep0] + absorb0
            elig_cluster = [cand_by_id[x] for x in cluster_ids if _eligible(cand_by_id[x])]
            if not elig_cluster:
                out["errors"].append("merge 没有符合 %s 条件的可合并节点: %s" % (level, keep0))
                continue
            if full_mode:
                new_keep = cand_by_id[keep0] if _eligible(cand_by_id[keep0]) else elig_cluster[0]
            elif level == "summary":
                k0c = cand_by_id[keep0]
                new_keep = k0c if _eligible(k0c) else elig_cluster[0]
            else:
                sb = [x for x in elig_cluster if x.get("kind") == "shared" and x.get("who") == "both"]
                k0c = cand_by_id[keep0]
                if k0c.get("kind") == "shared" and k0c.get("who") == "both" and _eligible(k0c):
                    new_keep = k0c
                elif sb:
                    new_keep = sb[0]
                elif _eligible(k0c):
                    new_keep = k0c
                else:
                    new_keep = elig_cluster[0]
            all_cluster = [cand_by_id[x] for x in cluster_ids]
            rest = [x for x in all_cluster if x.get("id") != new_keep.get("id")]
            compatible = [x for x in rest if _eligible(x) and _compat(new_keep, x)]
            max_abs = 12 if full_mode else (SUMMARY_MAX_ABSORB if level == "summary" else (
                EPISODE_MAX_ABSORB if level == "episode" else 5))
            over = []
            if len(compatible) > max_abs:
                over = [x.get("id") for x in compatible[max_abs:]]
                compatible = compatible[:max_abs]
            kept_ids = {new_keep.get("id")} | {x.get("id") for x in compatible}
            over_ids = set(over)
            dropped = [x.get("id") for x in all_cluster
                       if x.get("id") not in kept_ids and x.get("id") not in over_ids]
            absorb = [x.get("id") for x in compatible]
            keep = new_keep.get("id")
            if not absorb:
                out["errors"].append("merge 没有兼容的 absorb 节点（keep=%s）" % keep)
                continue
            all_nodes = [new_keep] + compatible
            if keep != keep0 or absorb != absorb0 or dropped or over:
                bits = []
                if keep != keep0:
                    bits.append("keep %s→%s" % (keep0, keep))
                if dropped:
                    bits.append("剔除不兼容/不满足时间标尺节点: " + ",".join(str(x) for x in dropped))
                if over:
                    bits.append("超出 %s 上限 %d，暂留: %s" % (level, max_abs, ",".join(str(x) for x in over)))
                if absorb != absorb0 and not over and not dropped:
                    bits.append("absorb 按簇重排为: " + ",".join(absorb))
                out["repairs"].append("merge[%s→%s] %s：%s" % (keep0, keep, level, "；".join(bits)))
            blocked = None
            for x in all_nodes:
                br = _node_block_reason(x)
                if full_mode and br == "pending 节点不允许合并":
                    br = ""
                if br:
                    blocked = "%s（%s）" % (x.get("id"), br)
                    break
            if blocked:
                out["errors"].append("merge 含不允许合并的节点: %s" % blocked)
                continue
            node_dates = [d for d in (_date(x.get("as_of")) for x in all_nodes) if d is not None]
            title = str(op.get("title") or "").strip()
            note = str(op.get("note") or "").strip()
            if title and len(title) > 80:
                out["errors"].append("merge title 太长: %s" % keep)
                continue
            if note and len(note) > 400:
                out["errors"].append("merge note 太长: %s" % keep)
                continue
            if level == "duplicate" and not full_mode:
                same_day = len(node_dates) == len(all_nodes) and len({d.date() for d in node_dates}) == 1
                eks = [str(x.get("event_key") or "") for x in all_nodes]
                same_ek = bool(eks[0]) and all(e and e == eks[0] for e in eks)
                srcs = [set(str(s) for s in (x.get("source") or [])) for x in all_nodes]
                src_overlap = any(srcs[i] & srcs[j]
                                  for i in range(len(srcs)) for j in range(i + 1, len(srcs)))
                if not (same_day or same_ek or src_overlap):
                    out["errors"].append("duplicate 需同一天/同 event_key/source 重合: %s" % keep)
                    continue
            elif level == "episode" and not full_mode:
                if len(node_dates) != len(all_nodes):
                    out["errors"].append("episode 节点缺 as_of，无法校验跨度: %s" % keep)
                    continue
                span = (max(node_dates) - min(node_dates)).days
                if span > EPISODE_MAX_SPAN_DAYS:
                    out["errors"].append("episode 跨度 %d 天超过 %d 天上限: %s"
                                         % (span, EPISODE_MAX_SPAN_DAYS, keep))
                    continue
            elif level == "summary":
                if not full_mode:
                    if len(node_dates) != len(all_nodes):
                        out["errors"].append("summary 节点缺 as_of，无法校验跨度: %s" % keep)
                        continue
                    span = (max(node_dates) - min(node_dates)).days
                    if span > SUMMARY_MAX_SPAN_DAYS:
                        out["errors"].append("summary 跨度 %d 天超过 %d 天上限: %s"
                                             % (span, SUMMARY_MAX_SPAN_DAYS, keep))
                        continue
                if len(note) < 4:
                    out["errors"].append("summary 需要 1~2 句概括 note: %s" % keep)
                    continue
                if len(note) > SUMMARY_MAX_NOTE_LEN:
                    out["errors"].append("summary note 超过 %d 字: %s" % (SUMMARY_MAX_NOTE_LEN, keep))
                    continue
            occ = op.get("occurrence_dates")
            occ_clean = []
            if occ is not None:
                if not isinstance(occ, list):
                    out["errors"].append("occurrence_dates 需数组: %s" % keep)
                    continue
                bad_occ = False
                for x in occ:
                    s = str(x).strip()
                    if not s:
                        continue
                    fd = _full_date(s)
                    if not fd:
                        bad_occ = True
                        break
                    if fd not in occ_clean:
                        occ_clean.append(fd)
                if bad_occ or len(occ_clean) > 10:
                    out["errors"].append("occurrence_dates 格式/数量非法: %s" % keep)
                    continue
            if not occ_clean and level in ("episode", "summary") and node_dates:
                occ_clean = sorted({d.strftime("%Y-%m-%d") for d in node_dates})
            out["memory_ops"].append({"op": "merge", "keep": keep, "absorb": absorb, "level": level,
                                      "title": title, "note": note,
                                      "occurrence_dates": sorted(occ_clean), "reason": reason})
            used.update(absorb)
            used.add(keep)
        elif typ == "update":
            mid = str(op.get("id") or "").strip()
            fields = op.get("fields")
            if mid not in cand_by_id:
                out["errors"].append("update id 不在候选: %s" % mid)
                continue
            if mid in used:
                out["errors"].append("update id 已被前一个 op 使用: %s" % mid)
                continue
            if not isinstance(fields, dict) or not fields:
                out["errors"].append("update fields 为空: %s" % mid)
                continue
            clean = {}
            bad = False
            for k, v in fields.items():
                if k not in UPDATE_FIELDS:
                    out["errors"].append("update 不允许字段 %s: %s" % (k, mid))
                    bad = True
                    break
                if k in ("title", "note"):
                    s = str(v or "").strip()
                    if not s:
                        out["errors"].append("update %s 为空: %s" % (k, mid))
                        bad = True
                        break
                    clean[k] = s[:400]
                elif k == "keys":
                    if not isinstance(v, list) or len(v) > 2:
                        out["errors"].append("update keys 需 ≤2 个数组: %s" % mid)
                        bad = True
                        break
                    clean[k] = [str(x).strip() for x in v if str(x).strip()][:2]
                elif k == "tags":
                    if not isinstance(v, list) or not (2 <= len(v) <= 8):
                        out["errors"].append("update tags 需 2~8 个: %s" % mid)
                        bad = True
                        break
                    clean[k] = [str(x).strip() for x in v if str(x).strip()][:8]
            if bad or not clean:
                continue
            out["memory_ops"].append({"op": "update", "id": mid, "fields": clean, "reason": reason})
            used.add(mid)
        else:
            out["errors"].append("未知 memory_op: %r" % typ)

    hops = obj.get("habit_ops")
    if hops is None:
        hops = []
    if not isinstance(hops, list):
        out["errors"].append("habit_ops 不是数组")
        hops = []
    for idx, op in enumerate(hops[:12 if full_mode else 8]):
        if not isinstance(op, dict):
            out["errors"].append("habit_ops[%d] 不是对象" % idx)
            continue
        typ = str(op.get("op") or "")
        reason = str(op.get("reason") or "").strip()[:300]
        if typ == "add_candidate":
            text = str(op.get("text") or "").strip()
            text = _strip_pending_marker(text)
            text = re.sub(r"[（(][^（）()]*\d{1,2}[/-]\d{1,2}[^（）()]*[）)]\s*$", "", text).strip()
            text = _strip_pending_marker(text)
            if len(text) < 4 or len(text) > 120:
                out["errors"].append("add_candidate text 长度不合法: %r" % text)
                continue
            if re.search(r"\d{1,2}[/-]\d{1,2}\s*$", text):
                out["errors"].append("add_candidate text 不应带日期括号: %s" % text)
                continue
            dates = op.get("dates") or []
            if not isinstance(dates, list):
                dates = []
            dates = [str(x).strip() for x in dates if str(x).strip()][:10]
            if any(not re.fullmatch(r"(?:\d{1,2}/\d{1,2}|\d{4}-\d{2}-\d{2})", d) for d in dates):
                out["errors"].append("add_candidate dates 格式非法: %s" % dates)
                continue
            ev = op.get("evidence") or []
            if not isinstance(ev, list):
                ev = []
            ev = [str(x).strip() for x in ev if str(x).strip() in cand_by_id][:8]
            if not ev:
                out["errors"].append("add_candidate 缺有效 evidence: %s" % text[:24])
                continue
            if habits_text and _norm(text) and _norm(text) in _norm(habits_text):
                out["errors"].append("add_candidate 与默契文件已有文本完全相同，跳过: %s" % text[:24])
                continue
            ct, ct_err = mh.parse_candidate_type(op.get("candidate_type"))
            if ct is None:
                out["errors"].append("add_candidate %s: %s" % (ct_err, text[:24]))
                continue
            promote = bool(op.get("promote"))
            # 固化硬闸按候选类型区分：rule/ritual ≥1 个不同日期即可；habit 仍要 ≥3 个
            min_days = mh.min_promote_dates(ct)
            distinct_days = _distinct_habit_dates(dates)
            if promote and distinct_days < min_days:
                promote = False
                out["errors"].append(
                    "add_candidate promote 需 ≥%d 个不同日期（candidate_type=%s，实际 %d），已降级为 false: %s"
                    % (min_days, ct, distinct_days, text[:24]))
            out["habit_ops"].append({"op": "add_candidate", "text": text, "dates": dates,
                                     "evidence": ev, "promote": promote,
                                     "candidate_type": ct, "reason": reason})
        elif typ == "promote_candidate":
            match = str(op.get("match") or "").strip()
            if not match or match not in habits_text:
                out["errors"].append("promote_candidate match 找不到: %s" % match[:30])
                continue
            text = _strip_pending_marker(op.get("text"))
            if text:
                text = re.sub(r"[（(][^（）()]*\d{1,2}[/-]\d{1,2}[^（）()]*[）)]\s*$", "", text).strip()
                text = _strip_pending_marker(text)
            dates = op.get("dates") or []
            dates = [str(x).strip() for x in dates if str(x).strip()][:10] if isinstance(dates, list) else []
            ev = op.get("evidence") or []
            ev = [str(x).strip() for x in ev if str(x).strip() in cand_by_id][:8] if isinstance(ev, list) else []
            out["habit_ops"].append({"op": "promote_candidate", "match": match,
                                     "text": text, "dates": dates, "evidence": ev,
                                     "reason": reason})
        elif typ == "consolidate_candidate":
            raw_matches = op.get("matches") or []
            if not isinstance(raw_matches, list):
                out["errors"].append("consolidate_candidate matches 不是数组")
                continue
            matches = []
            for x in raw_matches:
                s = str(x or "").strip()
                if s and s not in matches:
                    matches.append(s)
            if len(matches) < 2:
                out["errors"].append("consolidate_candidate 至少需要 2 条不同候选片段")
                continue
            text = _strip_pending_marker(op.get("text"))
            text = re.sub(r"[（(][^（）()]*\d{1,2}[/-]\d{1,2}[^（）()]*[）)]\s*$", "", text).strip()
            text = _strip_pending_marker(text)
            if len(text) < 4 or len(text) > 160:
                out["errors"].append("consolidate_candidate text 长度不合法: %r" % text[:30])
                continue
            dates = op.get("dates") or []
            if not isinstance(dates, list):
                dates = []
            dates = [str(x).strip() for x in dates if str(x).strip()][:15]
            if any(not re.fullmatch(r"(?:\d{1,2}/\d{1,2}|\d{4}-\d{2}-\d{2})", d) for d in dates):
                out["errors"].append("consolidate_candidate dates 格式非法: %s" % dates)
                continue
            ev = op.get("evidence") or []
            if not isinstance(ev, list):
                ev = []
            ev = [str(x).strip() for x in ev if str(x).strip() in cand_by_id][:8]
            if not ev:
                out["errors"].append("consolidate_candidate 缺有效 evidence: %s" % text[:24])
                continue
            _hl = habits_text.splitlines()
            _cb = _section_bounds(_hl, "默契候选")
            if _cb is None:
                out["errors"].append("consolidate_candidate 现有默契文件缺少「默契候选」区")
                continue
            _cs, _ce = _cb
            _hit_lines = set()
            _match_err = False
            for m in matches:
                hh = [i for i in range(_cs, _ce) if _hl[i].lstrip().startswith("- ") and m in _hl[i]]
                if len(hh) != 1:
                    out["errors"].append(
                        "consolidate_candidate match %s 命中 %d 条候选: %s"
                        % ("不唯一" if len(hh) > 1 else "找不到", len(hh), m[:28]))
                    _match_err = True
                    break
                _hit_lines.add(hh[0])
            if _match_err:
                continue
            if len(_hit_lines) < 2:
                out["errors"].append("consolidate_candidate matches 只对应 1 条候选行，无法归并")
                continue
            ct, ct_err = mh.parse_candidate_type(op.get("candidate_type"))
            if ct is None:
                out["errors"].append("consolidate_candidate %s: %s" % (ct_err, text[:24]))
                continue
            promote = bool(op.get("promote", True))
            min_days = mh.min_promote_dates(ct)
            distinct_days = _distinct_habit_dates(dates)
            if promote and distinct_days < min_days:
                promote = False
                out["errors"].append(
                    "consolidate_candidate promote 需 ≥%d 个不同日期（candidate_type=%s，实际 %d），已降级为 false: %s"
                    % (min_days, ct, distinct_days, text[:24]))
            out["habit_ops"].append({"op": "consolidate_candidate", "matches": matches,
                                     "text": text, "dates": dates, "evidence": ev,
                                     "promote": promote, "candidate_type": ct, "reason": reason})
        else:
            out["errors"].append("未知 habit_op: %r" % typ)
    return out


# ---------------------------------------------------------------- 落盘

def _section_bounds(lines: list[str], key: str):
    start = None
    for i, ln in enumerate(lines):
        if ln.startswith("## ") and key in ln:
            start = i
            break
    if start is None:
        return None
    end = len(lines)
    for j in range(start + 1, len(lines)):
        if lines[j].startswith("## "):
            end = j
            break
    return start + 1, end


def _strip_pending_marker(text: str) -> str:
    """去掉模型误带在首尾的 [待固化] 标记；该标记只由 _habit_line 统一加在行首。"""
    s = str(text or "").strip()
    for _ in range(2):
        s = re.sub(r"^\[待固化\]\s*", "", s)
        s = re.sub(r"\s*\[待固化\]$", "", s).strip()
    return s


def _habit_line(text: str, dates: list[str], promote: bool):
    suffix = ("（%s）" % "、".join(dates)) if dates else ""
    prefix = "- [待固化] " if promote else "- "
    return prefix + _strip_pending_marker(text) + suffix


def _apply_habit_ops(habits_path: Path, ops: list[dict], now: datetime, backup_dir: Path) -> dict:
    res = {"added": 0, "promoted": 0, "consolidated": 0, "errors": [], "details": []}
    if not ops:
        return res
    if not habits_path.exists():
        res["errors"].append("默契文件不存在: %s" % habits_path)
        return res
    line_ops = [op for op in ops if op.get("op") in ("add_candidate", "promote_candidate")]
    consolidate_ops = [op for op in ops if op.get("op") == "consolidate_candidate"]
    for op in ops:
        if op.get("op") not in ("add_candidate", "promote_candidate", "consolidate_candidate"):
            res["errors"].append("未知 habit_op: %r" % op.get("op"))
    text = habits_path.read_text(encoding="utf-8", errors="ignore")
    lines = text.splitlines()
    changed = False
    for op in line_ops:
        if op["op"] == "add_candidate":
            start_end = _section_bounds(lines, "默契候选")
            if not start_end:
                res["errors"].append("默契文件没有「默契候选」区，跳过: %s" % op["text"][:24])
                continue
            _s, e = start_end
            while e > _s and not lines[e - 1].strip():
                e -= 1
            new_line = _habit_line(op["text"], op.get("dates") or [], op.get("promote"))
            lines.insert(e, new_line)
            res["added"] += 1
            changed = True
            _pi = mh._parse_item(new_line, 0) if hasattr(mh, "_parse_item") else None
            res["details"].append({
                "kind": "add_candidate", "status": "applied",
                "before": {}, "after": {"text": (_pi or {}).get("body", op["text"]),
                                        "line": new_line.strip(),
                                        "dates": list(op.get("dates") or []),
                                        "promote": bool(op.get("promote"))},
                "dates": list(op.get("dates") or []),
                "evidence": list(op.get("evidence") or []),
                "candidate_type": op.get("candidate_type") or mh.CANDIDATE_TYPE_DEFAULT,
                "reason": op.get("reason") or "",
            })
        elif op["op"] == "promote_candidate":
            start_end = _section_bounds(lines, "默契候选")
            if not start_end:
                res["errors"].append("默契文件没有「默契候选」区")
                continue
            _s, e = start_end
            hit = None
            for i in range(_s, e):
                if lines[i].startswith("- ") and op["match"] in lines[i]:
                    hit = i
                    break
            if hit is None:
                res["errors"].append("promote_candidate 找不到候选行: %s" % op["match"][:30])
                continue
            old_line = lines[hit]
            if op.get("text"):
                dates = op.get("dates") or []
                if not dates:
                    mm = re.search(r"[（(]([^（）()]*)[）)]\s*$", old_line)
                    dates = [mm.group(1)] if mm else []
                new_line = _habit_line(op["text"], dates, True)
                lines[hit] = new_line
            else:
                body = re.sub(r"^-\s*(\[待固化\])?\s*", "", old_line).strip()
                new_line = "- [待固化] " + body
                lines[hit] = new_line
            res["promoted"] += 1
            changed = True
            _old_it = mh._parse_item(old_line, 0) if hasattr(mh, "_parse_item") else {}
            _new_it = mh._parse_item(new_line, 0) if hasattr(mh, "_parse_item") else {}
            res["details"].append({
                "kind": "promote_candidate", "status": "applied",
                "before": {"text": (_old_it or {}).get("body", ""), "line": old_line.strip()},
                "after": {"text": (_new_it or {}).get("body", (op.get("text") or "")),
                          "line": new_line.strip(),
                          "dates": list(op.get("dates") or [])},
                "dates": list(op.get("dates") or []),
                "evidence": list(op.get("evidence") or []),
                "reason": op.get("reason") or "",
            })
    if changed:
        backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = now.strftime("%Y%m%d-%H%M%S")
        bp = backup_dir / ("默契.md.bak-llm-%s" % stamp)
        n = 1
        while bp.exists():
            bp = backup_dir / ("默契.md.bak-llm-%s-%d" % (stamp, n))
            n += 1
        shutil.copy2(habits_path, bp)
        _atomic_write(habits_path, "\n".join(lines).rstrip() + "\n")
        res["backup_path"] = str(bp)
    # 多条候选碎片归并：复用 memory_habits 的解析 / 备份 / 原子写 / 固化记录
    for op in consolidate_ops:
        try:
            cr = mh.consolidate_candidates(
                habits_path, op.get("matches") or [], op.get("text") or "",
                dates=op.get("dates") or [], promote=bool(op.get("promote", True)),
                candidate_type=op.get("candidate_type"),
                reason=op.get("reason") or "", backup_dir=backup_dir, now=now)
        except Exception as e:
            res["errors"].append("consolidate_candidate 异常: %s" % e)
            continue
        if cr.get("ok"):
            res["consolidated"] += 1
            if cr.get("backup_path") and not res.get("backup_path"):
                res["backup_path"] = cr.get("backup_path")
            res["details"].append({
                "kind": "consolidate_candidate", "status": "applied",
                "before": {"texts": list(cr.get("removed") or [])},
                "after": {"text": cr.get("text") or "", "line": cr.get("line") or "",
                          "dates": list(cr.get("dates") or []),
                          "promote": bool(op.get("promote", True)),
                          "consolidate_status": cr.get("status") or ""},
                "removed": list(cr.get("removed") or []),
                "dates": list(cr.get("dates") or []),
                "evidence": list(op.get("evidence") or []),
                "promote": bool(op.get("promote", True)),
                "candidate_type": cr.get("candidate_type") or mh.CANDIDATE_TYPE_DEFAULT,
                "reason": op.get("reason") or "",
                "backup_path": cr.get("backup_path") or "",
            })
        else:
            res["errors"].append("consolidate_candidate 失败(%s): %s"
                                 % (cr.get("error_code") or "error", cr.get("error") or ""))
    return res


def _apply_memory_ops(net_path: Path, archive_path: Path, backup_dir: Path,
                      ops: list[dict], now: datetime, full_mode: bool = False) -> dict:
    res = {"merged": 0, "updated": 0, "archived": 0, "errors": [], "backup_path": "",
           "levels": {"duplicate": 0, "episode": 0, "summary": 0}, "details": []}
    if not ops:
        return res
    data = json.loads(net_path.read_text(encoding="utf-8"))
    memories = [m for m in (data.get("memories") or []) if isinstance(m, dict) and m.get("id")]
    by_id = {str(m["id"]): m for m in memories}
    archive_rows = []
    changed = False
    stamp = now.strftime("%Y-%m-%d %H:%M:%S")
    for op in ops:
        if op["op"] == "update":
            m = by_id.get(op["id"])
            if not m:
                res["errors"].append("update 找不到 id: %s" % op["id"])
                continue
            before = {k: copy.deepcopy(m.get(k)) for k in op["fields"].keys()}
            for k, v in op["fields"].items():
                m[k] = v
            m["updated_at"] = stamp
            res["updated"] += 1
            changed = True
            res["details"].append({
                "kind": "update", "status": "applied", "id": op["id"],
                "before": {"title": before.get("title", m.get("title")), "note": before.get("note", m.get("note")),
                           "fields": before},
                "after": {"title": m.get("title", ""), "note": m.get("note", ""),
                          "fields": {k: copy.deepcopy(m.get(k)) for k in op["fields"].keys()}},
                "reason": op.get("reason") or "",
            })
        elif op["op"] == "merge":
            keep = by_id.get(op["keep"])
            if not keep:
                res["errors"].append("merge 找不到 keep: %s" % op["keep"])
                continue
            absorb_nodes = [by_id.get(x) for x in op["absorb"]]
            if any(x is None for x in absorb_nodes):
                res["errors"].append("merge 找不到 absorb: %s" % op["keep"])
                continue
            level = str(op.get("level") or "duplicate").strip().lower()
            if level not in ("duplicate", "episode", "summary"):
                res["errors"].append("merge level 非法: %s（%s）" % (level, op["keep"]))
                continue
            kk, kw = str(keep.get("kind") or ""), str(keep.get("who") or "")
            compat = True
            if not full_mode:
                for x in absorb_nodes:
                    xk, xw = str(x.get("kind") or ""), str(x.get("who") or "")
                    same_who = (xw == kw) or (kw == "both")
                    if level == "summary":
                        same_kind = xk in SUMMARY_ALLOWED_KINDS and kk in SUMMARY_ALLOWED_KINDS
                    else:
                        same_kind = (xk == kk) or (kk == "shared" and kw == "both" and xk in ("daily", "trivia"))
                    if not (same_who and same_kind):
                        compat = False
                        break
            if not compat:
                res["errors"].append("merge 跨 kind/who 不兼容: %s" % op["keep"])
                continue
            merged = copy.deepcopy(keep)
            if op.get("title"):
                merged["title"] = op["title"]
            if op.get("note"):
                merged["note"] = op["note"]
            for f, cap in (("keys", 2), ("tags", 8), ("anchors", 4), ("places", 12),
                           ("objects", 12), ("actions", 12), ("people", 12),
                           ("emotions", 12), ("environments", 12), ("cues", 5), ("source", 200)):
                vals = list(merged.get(f) or [])
                for x in absorb_nodes:
                    for v in (x.get(f) or []):
                        if v not in vals:
                            vals.append(v)
                if vals:
                    merged[f] = vals[:cap]
            if not merged.get("tags") or len(merged["tags"]) < 2:
                res["errors"].append("merge 后 tags 不足 2 个: %s" % op["keep"])
                continue
            if str(merged.get("kind") or "") == "daily" and not merged.get("expire_at"):
                exps = [str(x.get("expire_at") or "") for x in absorb_nodes if x.get("expire_at")]
                if exps:
                    merged["expire_at"] = max(exps)
                else:
                    _base = _date(merged.get("as_of") or keep.get("as_of"))
                    if _base is not None:
                        merged["expire_at"] = _normalize_expire(None, _base.date())
            mf = list(merged.get("merged_from") or [])
            for x in absorb_nodes:
                if x["id"] not in mf:
                    mf.append(x["id"])
            merged["merged_from"] = mf[:20]
            sup = list(merged.get("supersedes") or [])
            for x in absorb_nodes:
                if x["id"] not in sup:
                    sup.append(x["id"])
            if sup:
                merged["supersedes"] = sup[:20]
            # 合并粒度与发生日期
            merged["merge_level"] = level
            occ = []
            for x in list(op.get("occurrence_dates") or []):
                fd = _full_date(x, now)
                if fd and fd not in occ:
                    occ.append(fd)
            for x in [keep] + absorb_nodes:
                d = str(x.get("as_of") or "")[:10]
                if len(d) == 10 and d not in occ:
                    occ.append(d)
            if occ:
                merged["occurrence_dates"] = sorted(occ)[:12]
            _asofs = [str(x.get("as_of") or "") for x in [keep] + absorb_nodes if str(x.get("as_of") or "")]
            if _asofs:
                merged["as_of"] = max(_asofs)
            merged["updated_at"] = stamp
            errs = validate_node(merged, allow_legacy=True, require_provenance=False)
            if errs:
                res["errors"].append("merge 后校验失败 %s: %s" % (op["keep"], "；".join(errs)))
                continue
            memories = [merged if str(m.get("id")) == op["keep"] else m
                        for m in memories if str(m.get("id")) not in set(op["absorb"])]
            by_id[op["keep"]] = merged
            for x in absorb_nodes:
                archive_rows.append({
                    **copy.deepcopy(x), "archive_reason": "llm_merge",
                    "archived_at": stamp,
                    "superseded_by": op["keep"], "archived_by": "memory_llm_maintain",
                    "merge_level": level,
                })
            res["merged"] += 1
            res["levels"][level] = res["levels"].get(level, 0) + 1
            res["archived"] += len(absorb_nodes)
            changed = True
            res["details"].append({
                "kind": "merge", "status": "applied", "level": level,
                "keep": op["keep"], "absorb": list(op.get("absorb") or []),
                "before": {"title": keep.get("title", ""), "note": keep.get("note", ""),
                           "kind": keep.get("kind"), "who": keep.get("who")},
                "after": {"title": merged.get("title", ""), "note": merged.get("note", ""),
                          "kind": merged.get("kind"), "who": merged.get("who"),
                          "merge_level": merged.get("merge_level"),
                          "occurrence_dates": list(merged.get("occurrence_dates") or []),
                          "merged_from": list(merged.get("merged_from") or [])},
                "absorbed": [{"id": x.get("id"), "title": x.get("title", ""),
                              "as_of": x.get("as_of", ""),
                              "note": str(x.get("note") or "")[:300]} for x in absorb_nodes],
                "reason": op.get("reason") or "",
            })
    if changed:
        bp = _backup_main(net_path, backup_dir, now, "llm")
        res["backup_path"] = str(bp)
        if archive_rows:
            res["archived"] = _append_archive(archive_path, archive_rows, now)
        _atomic_write_json(net_path, {**data, "memories": memories,
                                     "updated_at": stamp})
    return res


# ---------------------------------------------------------------- 预览

def build_preview_md(report: dict) -> str:
    s = report.get("summary") or ""
    cands = {c["id"]: c for c in (report.get("candidates") or [])}
    delta = report.get("delta") or []
    related = report.get("related_history") or []
    anchors = report.get("anchors_used") or []
    lg = report.get("ledger") or {}
    lg_state = {"ok": "正常", "missing": "首次（无台账）", "corrupt": "损坏（已降级）"}.get(
        lg.get("status"), str(lg.get("status") or "-"))
    if report.get("mode") == "full":
        lines = ["# 记忆维护**全量**预览（%s）" % report.get("now", ""), "",
                 "> 全量快照维护：主网全部节点 %d 条完整交给模型（不按增量/processed/相似度预筛）。模型：%s%s" % (
                     len(report.get("candidates") or []), report.get("provider_model") or "-",
                     "" if report.get("dry_run") else " · 已 apply"),
                 "",
                 "## 全量统计",
                 "",
                 "- 主网全部节点：%d 条" % len(report.get("candidates") or []),
                 "- 维护台账锚点：%d 条（台账：%s；上次维护：%s）" % (
                     len(anchors), lg_state, lg.get("last_run_at") or "-"),
                 ""]
    else:
        lines = ["# 记忆维护预览（%s）" % report.get("now", ""), "",
                 "> dry-run 预览：未写主网/默契文件。模型：%s · 候选节点 %d 条（近 %s 天）" % (
                     report.get("provider_model") or "-", len(report.get("candidates") or []),
                     report.get("days", "-")),
                 "",
                 "## 候选来源统计",
                 "",
                 "- 本次增量：%d 条" % len(delta),
                 "- 相关旧节点：%d 条" % len(related),
                 "- 维护台账锚点：%d 条（台账：%s；上次维护：%s）" % (
                     len(anchors), lg_state, lg.get("last_run_at") or "-"),
                 ""]
    _ab = {}
    for _c in (report.get("candidates") or []):
        _k = _c.get("age_band") or "unknown"
        _ab[_k] = _ab.get(_k, 0) + 1
    lines.append("- 时间标尺分布：fresh（≤7天）%d 条 / recent（8–30天）%d 条 / old（31–90天）%d 条 / longterm（>90天）%d 条"
                 % (_ab.get("fresh", 0), _ab.get("recent", 0), _ab.get("old", 0), _ab.get("longterm", 0)))
    lines.append("")
    if anchors:
        lines += ["### 本次带入的台账锚点", ""]
        for a in anchors:
            lines.append("- [%s] %s · 次数 %s · 日期 %s · 证据 %s" % (
                a.get("kind") or "-", a.get("text") or a.get("canon") or "-",
                a.get("count", "-"),
                "、".join(a.get("dates") or []) or "-",
                "、".join(a.get("evidence") or []) or "-"))
        lines.append("")
    if related:
        lines += ["### 本次召回的相关旧节点", ""]
        for r in related:
            lines.append("- `%s` · %s · %s《%s》" % (
                r.get("id"), r.get("as_of") or "-", r.get("kind") or "-",
                str(r.get("title") or "")[:24]))
        lines.append("")
    lines += ["## 模型总结", "", s or "（无）", ""]
    mops = report.get("memory_ops") or []
    lines += ["## 记忆网络操作（%d）" % len(mops), ""]
    if not mops:
        lines += ["（无）", ""]
    for i, op in enumerate(mops, 1):
        if op["op"] == "merge":
            lines.append("%d. 合并[%s]：`%s` ← `%s`" % (
                i, op.get("level") or "duplicate", op["keep"], "`, `".join(op["absorb"])))
            if op.get("occurrence_dates"):
                lines.append("   - 发生日期：%s" % "、".join(op["occurrence_dates"]))
            if op.get("title"):
                lines.append("   - 新标题：%s" % op["title"])
            if op.get("note"):
                lines.append("   - 新正文：%s" % op["note"])
            lines.append("   - 原因：%s" % (op.get("reason") or "-"))
        elif op["op"] == "update":
            lines.append("%d. 更新：`%s` → %s" % (i, op["id"], ", ".join(op["fields"].keys())))
            for k, v in op["fields"].items():
                lines.append("   - %s：%s" % (k, v))
            lines.append("   - 原因：%s" % (op.get("reason") or "-"))
    lines.append("")
    hops = report.get("habit_ops") or []
    lines += ["## 默契候选操作（%d）" % len(hops), ""]
    if not hops:
        lines += ["（无）", ""]
    for i, op in enumerate(hops, 1):
        if op["op"] == "consolidate_candidate":
            lines.append("%d. 归并候选（%d 条碎片 → 1 条）：%s" % (
                i, len(op.get("matches") or []), op.get("text") or ""))
            for m in (op.get("matches") or []):
                lines.append("   - 归并片段：%s" % m)
        else:
            lines.append("%d. %s：%s" % (i, op["op"], op.get("text") or op.get("match")))
            if op.get("match") and op["op"] == "promote_candidate":
                lines.append("   - 匹配原候选：%s" % op.get("match"))
        if op.get("dates"):
            lines.append("   - 日期：%s" % "、".join(op["dates"]))
        if op.get("candidate_type"):
            lines.append("   - 候选类型：%s" % op["candidate_type"])
        if op.get("evidence"):
            lines.append("   - 证据：%s" % "；".join(
                "%s《%s》" % (x, str((cands.get(x) or {}).get("title") or "")[:24]) for x in op["evidence"]))
        if op.get("promote") is not None and op["op"] in ("add_candidate", "consolidate_candidate"):
            lines.append("   - 建议标待固化：%s" % ("是" if op.get("promote") else "否"))
        lines.append("   - 原因：%s" % (op.get("reason") or "-"))
    lines.append("")
    if report.get("repairs"):
        lines += ["## 自动修正（保留并修正模型 op）", ""] + ["- %s" % s for s in report["repairs"]] + [""]
    if report.get("errors"):
        lines += ["## 校验提示", ""] + ["- %s" % e for e in report["errors"]] + [""]
    return "\n".join(lines).rstrip() + "\n"


# ---------------------------------------------------------------- 主流程

def _run_note(delta_rows, related_rows, anchors_used, ledger, ledger_status, days) -> str:
    if ledger_status == "missing":
        mode = "首次运行（无台账）baseline：取近 %s 天节点" % int(days)
    elif ledger_status == "corrupt":
        mode = "台账损坏，已降级为近 %s 天 baseline + 现有默契文件" % max(int(days), 60)
    else:
        mode = "增量维护：上次维护 %s" % (ledger.get("last_run_at") or "-")
    return ("模式：%s；本次增量 %d 条 / 相关旧节点 %d 条 / 台账锚点 %d 条。"
            % (mode, len(delta_rows), len(related_rows), len(anchors_used)))


def run_maintenance(net_path: Path = NET_DEFAULT, habits_path: Path = HABITS_DEFAULT,
                    *, days: int = 30, max_nodes: int = 160, provider_name: str = "aux",
                    dry_run: bool = True, out_dir: Path | None = OUT_DIR_DEFAULT,
                    now: datetime | None = None, call_fn=None, log=print,
                    ledger_path: Path | None = None,
                    max_related: int = MAX_RELATED_DEFAULT,
                    trigger: str = "manual",
                    record_path: Path | None = None,
                    mode: str = "incremental") -> dict:
    now = now or local_now()
    net_path = Path(net_path)
    habits_path = Path(habits_path)
    mode = "full" if str(mode or "").lower() == "full" else "incremental"
    is_full = mode == "full"
    ledger_path = Path(ledger_path) if ledger_path else (net_path.parent / LEDGER_NAME)
    archive_path = net_path.parent / "记忆网络-archive.json"
    backup_dir = net_path.parent / "备份"
    data = json.loads(net_path.read_text(encoding="utf-8"))
    ledger, ledger_status = load_ledger(ledger_path)
    if ledger_status == "corrupt" and not is_full:
        log("[记忆维护] 台账损坏，降级为近 %d 天 baseline + 现有默契文件" % max(int(days), 60))
    anchors_all = ledger["anchors"] if ledger_status == "ok" else []
    if is_full:
        # 全量模式：主网所有节点完整交给模型；不用 processed / 相似度 / delta 预筛
        delta_rows = full_snapshot_rows(data.get("memories") or [], now)
        rows_all = delta_rows
        related_rows = []
        anchors_used = list(anchors_all[:50])
        cand_rows = delta_rows
        log("[记忆维护] 全量模式：主网节点 %d 条完整交给模型" % len(cand_rows))
    else:
        delta_rows, rows_all = collect_delta(data, ledger, ledger_status, now,
                                             days=days, max_nodes=max_nodes)
        pre_anchors = select_anchors(anchors_all, delta_rows, [], limit=12)
        related_rows = collect_related(rows_all, delta_rows,
                                       pre_anchors if pre_anchors else anchors_all,
                                       max_related=max_related)
        anchors_used = select_anchors(anchors_all, delta_rows, related_rows, limit=8)
        cand_rows = delta_rows + related_rows
    cand_by_id = {r["id"]: r for r in cand_rows}
    habits_text = habits_path.read_text(encoding="utf-8", errors="ignore") if habits_path.exists() else ""
    report = {
        "now": now.strftime("%Y-%m-%d %H:%M:%S"), "dry_run": dry_run, "mode": mode,
        "days": days, "net": str(net_path), "habits": str(habits_path),
        "provider": provider_name, "provider_model": "",
        "candidates": [_public_row(r) for r in cand_rows], "summary": "",
        "delta": [_public_row(r) for r in delta_rows],
        "related_history": [_public_row(r) for r in related_rows],
        "anchors_used": anchors_used,
        "delta_ids": [r["id"] for r in delta_rows],
        "related_ids": [r["id"] for r in related_rows],
        "delta_count": len(delta_rows), "related_count": len(related_rows),
        "anchor_count": len(anchors_used),
        "ledger": {"path": str(ledger_path), "status": ledger_status,
                   "last_run_at": ledger.get("last_run_at") if ledger_status == "ok" else "",
                   "updated": False, "anchors_total": len(anchors_all)},
        "memory_ops": [], "habit_ops": [], "errors": [], "applied": None,
        "trigger": trigger, "record_path": "", "record_run_id": "",
    }
    if not is_full and not delta_rows and not related_rows and not anchors_used:
        if ledger_status == "corrupt":
            report["errors"].append("没有增量、相关旧节点或台账锚点（台账损坏已降级），跳过本次维护")
        else:
            report["errors"].append("没有增量、相关旧节点或台账锚点，跳过本次维护")
        return report
    if is_full and not cand_rows:
        report["errors"].append("主网没有节点，跳过全量维护")
        return report
    if is_full:
        prompt = render_prompt(
            load_prompt_block("记忆维护·全量"),
            now_text=now.strftime("%Y-%m-%d %H:%M:%S"),
            node_count=str(len(cand_rows)),
            full_nodes_json=json.dumps(cand_rows, ensure_ascii=False, separators=(",", ":")),
            anchors_json=json.dumps(anchors_used, ensure_ascii=False, separators=(",", ":")),
            habits_md=habits_text[:12000] or "（无）",
        )
    else:
        prompt = render_prompt(
            load_prompt_block("记忆维护·定期"),
            run_note=_run_note(delta_rows, related_rows, anchors_used, ledger, ledger_status, days),
            delta_json=json.dumps([prompt_row(r) for r in delta_rows], ensure_ascii=False, indent=1),
            related_json=json.dumps([prompt_row(r) for r in related_rows], ensure_ascii=False, indent=1),
            anchors_json=json.dumps(anchors_used, ensure_ascii=False, indent=1),
            habits_md=habits_text[:12000] or "（无）",
        )
    if call_fn is None:
        provider = _provider(provider_name)
        report["provider_model"] = str(provider.get("model") or provider.get("name") or "")
        raw = _call_model(provider, prompt, full=is_full)
    else:
        report["provider_model"] = "fake"
        raw = call_fn(prompt, "memory-maintenance-full" if is_full else "memory-maintenance", len(cand_rows))
    report["raw_model_output"] = str(raw or "")[:20000]
    try:
        obj = _clean_json(raw)
    except Exception as e:
        report["errors"].append("模型输出不是合法 JSON: %s" % e)
        report["raw_preview"] = str(raw or "")[:1000]
        return report
    validated = validate_ops(obj, cand_rows, habits_text, full_mode=is_full)
    report.update(validated)
    if dry_run:
        report["applied"] = {"dry_run": True}
    else:
        mres = _apply_memory_ops(net_path, archive_path, backup_dir, report["memory_ops"], now, full_mode=is_full)
        hres = _apply_habit_ops(habits_path, report["habit_ops"], now, backup_dir)
        report["applied"] = {"memory": mres, "habits": hres}
        # apply 成功后更新台账：processed / anchors / recent_runs / last_run_at
        try:
            new_anchors = _anchors_from_ops(report["memory_ops"], report["habit_ops"], cand_by_id, now)
            base_ledger = ledger if ledger_status == "ok" else _empty_ledger()
            proc = list(base_ledger.get("processed_node_ids") or [])
            for i in [r["id"] for r in cand_rows] + [
                    op.get("keep") for op in report["memory_ops"] if op.get("op") == "merge"]:
                if i and i not in proc:
                    proc.append(i)
            run_rec = {
                "at": now.strftime("%Y-%m-%d %H:%M:%S"),
                "delta": len(delta_rows), "related": len(related_rows),
                "anchors_used": len(anchors_used), "anchors_total": 0,
                "memory_ops": len(report["memory_ops"]), "habit_ops": len(report["habit_ops"]),
                "merged": mres.get("merged", 0), "updated": mres.get("updated", 0),
                "habits_added": hres.get("added", 0), "habits_promoted": hres.get("promoted", 0),
                "habits_consolidated": hres.get("consolidated", 0),
                "errors": len(report["errors"]) + len(mres.get("errors") or []) + len(hres.get("errors") or []),
                "summary": str(report.get("summary") or "")[:160],
            }
            new_ledger = {
                "version": 1,
                "last_run_at": now.strftime("%Y-%m-%d %H:%M:%S"),
                "processed_node_ids": proc[-PROCESSED_IDS_CAP:],
                "anchors": _merge_anchor_list(base_ledger.get("anchors") or [], new_anchors, now),
                "recent_runs": (list(base_ledger.get("recent_runs") or []) + [run_rec])[-RECENT_RUNS_KEEP:],
            }
            run_rec["anchors_total"] = len(new_ledger["anchors"])
            _write_ledger(ledger_path, new_ledger, backup_dir, now)
            report["ledger"]["updated"] = True
            report["ledger"]["anchors_total"] = len(new_ledger["anchors"])
        except Exception as e:
            report["errors"].append("更新维护台账失败: %s" % e)
        # 留痕：每次真正写入后追加一条可审查/可微调的维护记录
        try:
            run_id = mmr.new_run_id(now)
            counts = {
                "delta": len(delta_rows), "related": len(related_rows),
                "anchors_used": len(anchors_used),
                "memory_merged": mres.get("merged", 0), "memory_updated": mres.get("updated", 0),
                "habits_added": hres.get("added", 0), "habits_promoted": hres.get("promoted", 0),
                "habits_consolidated": hres.get("consolidated", 0),
                "errors": len(mres.get("errors") or []) + len(hres.get("errors") or []),
            }
            run = mmr.build_run_record(
                run_id=run_id, now=now, mode=trigger,
                provider_model=report.get("provider_model") or "",
                summary=str(report.get("summary") or ""),
                memory_res=mres, habit_ops_res=hres,
                memory_ops=report.get("memory_ops") or [],
                habit_ops=report.get("habit_ops") or [],
                backup_paths={"net": mres.get("backup_path") or "",
                              "habits": hres.get("backup_path") or "",
                              "ledger_file": str(ledger_path)}, counts=counts)
            rp = record_path or (net_path.parent / "记忆维护记录.json")
            saved_rp = mmr.append_run(run, rp, backup_dir, now)
            report["record_path"] = saved_rp
            report["record_run_id"] = run_id
        except Exception as e:
            report["errors"].append("写维护记录失败: %s" % e)
    if out_dir:
        try:
            od = Path(out_dir)
            od.mkdir(parents=True, exist_ok=True)
            stamp = now.strftime("%Y%m%d-%H%M%S")
            jp = od / ("记忆维护预览-%s.json" % stamp)
            mp = od / ("记忆维护预览-%s.md" % stamp)
            _atomic_write_json(jp, report)
            _atomic_write(mp, build_preview_md(report))
            report["preview_json"] = str(jp)
            report["preview_md"] = str(mp)
            log("[记忆维护] 预览已写入 %s" % mp)
        except Exception as e:
            log("[记忆维护] 写预览失败: %s" % e)
    log("[记忆维护] 增量 %d / 相关旧节点 %d / 锚点 %d，memory_ops %d，habit_ops %d，errors %d，dry_run=%s"
        % (len(delta_rows), len(related_rows), len(anchors_used),
           len(report["memory_ops"]), len(report["habit_ops"]), len(report["errors"]), dry_run))
    return report


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--net", default=str(NET_DEFAULT))
    ap.add_argument("--habits", default=str(HABITS_DEFAULT))
    ap.add_argument("--ledger", default="", help="维护台账路径（默认与记忆网络同目录）")
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--max-nodes", type=int, default=160)
    ap.add_argument("--max-related", type=int, default=MAX_RELATED_DEFAULT)
    ap.add_argument("--provider", default="aux", choices=("main", "aux"))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--full", action="store_true", help="全量快照维护（不按增量/processed 预筛）")
    ap.add_argument("--out-dir", default=str(OUT_DIR_DEFAULT))
    a = ap.parse_args(argv)
    r = run_maintenance(Path(a.net), Path(a.habits), days=a.days, max_nodes=a.max_nodes,
                        provider_name=a.provider, dry_run=not a.apply,
                        out_dir=Path(a.out_dir) if a.out_dir else None,
                        ledger_path=Path(a.ledger) if a.ledger else None,
                        max_related=a.max_related, mode="full" if a.full else "incremental")
    print(json.dumps({k: r.get(k) for k in ("summary", "errors", "preview_md",
                                             "preview_json", "applied", "delta_count",
                                             "related_count", "anchor_count", "ledger")},
                     ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())