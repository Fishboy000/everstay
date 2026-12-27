# -*- coding: utf-8 -*-
"""记忆生命周期第二阶段（2026-12-25）：
每周确定性合并/压缩（无 LLM）+ 冲突标记工具。

目标：
- 只处理 `origin="auto"` 的节点，手工/迁移记忆不自动合并；
- 只合并高度疑似同一件事的 auto 节点（同 kind/who、同状态、日期差 ≤ max_gap_days、
  高相似度，或同 event_key / 重叠 source + 较高相似度）；
- 合并是确定性的：source / 实体 / mood 并集，note 取较完整版本（近似重复不叠加）；
  被合并节点移入 `记忆网络-archive.json`，带 `archive_reason="weekly_duplicate"`、
  `superseded_by`；canonical 记录 `merged_from` 与 `supersedes`；
- 主网写前备份 `记忆网络.bak-weekly-*.json`；
- 提供 `mark_disputed()` 给人工/后续冲突处理（写前备份 `bak-conflict-*`）。

设计原则：宁可少合并，不可把不同事实合并；不调用任何模型。
"""
from __future__ import annotations

import argparse
import copy
import difflib
import json
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))

from memory_ingest import _norm_sim  # noqa: E402
from xlib.clock import local_now  # noqa: E402
from xlib.net_schema import (  # noqa: E402
    KINDS, MOOD_DEFAULT_WEIGHT, normalize_moods, validate_node,
)
from xlib.xio import _atomic_write_json  # noqa: E402

DEFAULT_MAX_GAP_DAYS = 7
DEFAULT_MIN_NOTE_SIM = 0.82
DEFAULT_MIN_TITLE_SIM = 0.82
MAX_CLUSTER = 5
ARCHIVE_KEY = "archived"


def _date(s):
    try:
        return datetime.strptime(str(s or "")[:10], "%Y-%m-%d")
    except Exception:
        return None


def _day_gap(a: dict, b: dict) -> int:
    da, db = _date(a.get("as_of")), _date(b.get("as_of"))
    if not da or not db:
        return 9999
    return abs((da - db).days)


def _eligible(m: dict) -> bool:
    return (
        isinstance(m, dict)
        and str(m.get("origin") or "") == "auto"
        and str(m.get("kind") or "") in KINDS
        and bool(str(m.get("id") or "").strip())
        and bool(m.get("source"))
        and m.get("disputed") is not True
        and not str(m.get("superseded_by") or "").strip()
    )


def _status_key(m: dict):
    st = str(m.get("status") or "").strip().lower()
    return (st, str(m.get("due") or "") if st == "pending" else "")


def _pair_duplicate(a: dict, b: dict, *, max_gap_days: int = DEFAULT_MAX_GAP_DAYS,
                    min_note_sim: float = DEFAULT_MIN_NOTE_SIM,
                    min_title_sim: float = DEFAULT_MIN_TITLE_SIM) -> bool:
    if not _eligible(a) or not _eligible(b):
        return False
    if str(a.get("kind")) != str(b.get("kind")) or str(a.get("who")) != str(b.get("who")):
        return False
    if _status_key(a) != _status_key(b):
        return False
    gap = _day_gap(a, b)
    if gap > int(max_gap_days):
        return False
    t_sim = difflib.SequenceMatcher(None, _norm_sim(a.get("title")),
                                    _norm_sim(b.get("title"))).ratio()
    n_sim = difflib.SequenceMatcher(None, _norm_sim(a.get("note")),
                                    _norm_sim(b.get("note"))).ratio()
    ek_a = str(a.get("event_key") or "").strip()
    ek_b = str(b.get("event_key") or "").strip()
    if ek_a and ek_a == ek_b and (n_sim >= 0.55 or t_sim >= 0.65):
        return True
    sa = {str(x) for x in (a.get("source") or []) if str(x).strip()}
    sb = {str(x) for x in (b.get("source") or []) if str(x).strip()}
    if sa & sb and (n_sim >= 0.72 or (t_sim >= 0.80 and n_sim >= 0.65)):
        return True
    if t_sim >= float(min_title_sim) and n_sim >= max(0.70, float(min_note_sim) - 0.12):
        return True
    if n_sim >= float(min_note_sim):
        return True
    return False


def _clusters(memories: list[dict], *, max_gap_days: int, min_note_sim: float,
              min_title_sim: float) -> list[list[dict]]:
    nodes = [(i, m) for i, m in enumerate(memories) if _eligible(m)]
    parent = {str(m["id"]): str(m["id"]) for _, m in nodes}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(x, y):
        rx, ry = find(x), find(y)
        if rx != ry:
            parent[ry] = rx

    for i in range(len(nodes)):
        for j in range(i + 1, len(nodes)):
            a, b = nodes[i][1], nodes[j][1]
            if _pair_duplicate(a, b, max_gap_days=max_gap_days,
                               min_note_sim=min_note_sim, min_title_sim=min_title_sim):
                union(str(a["id"]), str(b["id"]))

    groups: dict[str, list[tuple[int, dict]]] = {}
    for idx, m in nodes:
        groups.setdefault(find(str(m["id"])), []).append((idx, m))
    out = []
    for rows in groups.values():
        if len(rows) < 2:
            continue
        rows.sort(key=lambda x: (str(x[1].get("as_of") or ""), x[0]))
        for k in range(0, len(rows), MAX_CLUSTER):
            chunk = [m for _, m in rows[k:k + MAX_CLUSTER]]
            if len(chunk) >= 2:
                out.append(chunk)
    return out


def _union_list(nodes: list[dict], field: str, cap: int) -> list:
    out = []
    for n in nodes:
        for x in (n.get(field) or []):
            if x not in out:
                out.append(x)
    return out[:cap]


def _merge_moods(nodes: list[dict]) -> list[dict]:
    out = []
    for n in nodes:
        for nm in normalize_moods(n.get("mood") or [], default_weight=MOOD_DEFAULT_WEIGHT):
            if nm["name"] not in {x["name"] for x in out}:
                out.append(nm)
    return out[:2]


def _merge_note(nodes: list[dict]) -> str:
    notes = [str(n.get("note") or "").strip() for n in nodes]
    notes = [n for n in dict.fromkeys(notes) if n]
    if not notes:
        return ""
    notes.sort(key=len, reverse=True)
    base = notes[0]
    for other in notes[1:]:
        if other in base:
            continue
        sim = difflib.SequenceMatcher(None, _norm_sim(base), _norm_sim(other)).ratio()
        if sim >= 0.80:
            continue
        if len(base) + len(other) + 1 <= 240:
            base = base.rstrip("。！？") + "；" + other
    if base and not base.endswith(("。", "！", "？")):
        base += "。"
    return base


def _merge_cluster(cluster: list[dict], canonical: dict, now: datetime) -> dict:
    """确定性合并：canonical 保留 id/位置，其余字段并集；不调模型。"""
    merged = copy.deepcopy(canonical)
    names = ("keys", "tags", "anchors", "places", "objects", "actions", "people",
             "emotions", "environments", "cues")
    caps = {"keys": 2, "tags": 8, "anchors": 4, "places": 12, "objects": 12,
            "actions": 12, "people": 12, "emotions": 12, "environments": 12, "cues": 5}
    for f in names:
        vals = _union_list(cluster, f, caps[f])
        if vals:
            merged[f] = vals
    merged["source"] = _union_list(cluster, "source", 200)
    merged["mood"] = _merge_moods(cluster)
    merged["title"] = max((str(n.get("title") or "") for n in cluster), key=len)
    merged["note"] = _merge_note(cluster)
    _asofs = [str(n.get("as_of") or "").strip() for n in cluster if str(n.get("as_of") or "").strip()]
    if _asofs:
        merged["as_of"] = max(_asofs)
    _vfs = []
    for n in cluster:
        v = str(n.get("valid_from") or "").strip()
        if not v and len(str(n.get("as_of") or "")) == 10:
            v = str(n.get("as_of"))[:10]
        if v:
            _vfs.append(v)
    if _vfs:
        merged["valid_from"] = min(_vfs)
    _vts = [str(n.get("valid_to") or "").strip() for n in cluster if str(n.get("valid_to") or "").strip()]
    if _vts:
        merged["valid_to"] = max(_vts)
    else:
        merged.pop("valid_to", None)
    # 状态在 _pair_duplicate 已要求一致；pending 的 due 也一致。
    if str(merged.get("kind") or "") == "daily":
        _exps = [str(n.get("expire_at") or "") for n in cluster if n.get("expire_at")]
        if _exps:
            merged["expire_at"] = max(_exps)
    else:
        merged.pop("expire_at", None)
    # 保留来源链/动机等缺失字段（canonical 没有就从同簇补一个）
    for f in ("event_key", "motive", "object_owners", "location_known", "chain", "created_at"):
        if not merged.get(f):
            for n in cluster:
                if n.get(f):
                    merged[f] = copy.deepcopy(n[f])
                    break
    # 并集 links（最多 3 条），并集 merged_from / supersedes
    links = []
    for n in cluster:
        for l in (n.get("links") or []):
            if l not in links:
                links.append(l)
    if links:
        merged["links"] = links[:3]
    merged["merged_from"] = list(dict.fromkeys(
        [x for n in cluster for x in ([n.get("id")] + list(n.get("merged_from") or [])) if x]))
    sup = []
    for n in cluster:
        for x in (n.get("supersedes") or []):
            if x not in sup:
                sup.append(x)
    for n in cluster:
        if str(n.get("id")) != str(canonical.get("id")) and n.get("id") not in sup:
            sup.append(n.get("id"))
    if sup:
        merged["supersedes"] = sup[:20]
    merged.pop("superseded_by", None)
    merged["origin"] = "auto"
    merged["updated_at"] = now.strftime("%Y-%m-%d %H:%M:%S")
    errs = validate_node(merged, allow_legacy=False, require_provenance=False)
    if errs:
        raise ValueError("合并节点校验失败: %s" % "；".join(errs))
    return merged


def _backup_main(net_path: Path, backup_dir: Path, now: datetime, label: str) -> Path:
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = now.strftime("%Y%m%d-%H%M%S")
    bp = backup_dir / ("记忆网络.bak-%s-%s.json" % (label, stamp))
    n = 1
    while bp.exists():
        bp = backup_dir / ("记忆网络.bak-%s-%s-%d.json" % (label, stamp, n))
        n += 1
    shutil.copy2(net_path, bp)
    return bp


def _append_archive(archive_path: Path, rows: list[dict], now: datetime) -> int:
    old = {}
    if archive_path.exists():
        try:
            old = json.loads(archive_path.read_text(encoding="utf-8"))
        except Exception:
            old = {}
    archived = list(old.get(ARCHIVE_KEY) or [])
    have = {str(x.get("id") or "") for x in archived if isinstance(x, dict)}
    added = 0
    for m in rows:
        mid = str(m.get("id") or "")
        if not mid or mid in have:
            continue
        archived.append(m)
        have.add(mid)
        added += 1
    _atomic_write_json(archive_path, {**old, ARCHIVE_KEY: archived,
                                     "updated_at": now.strftime("%Y-%m-%d %H:%M:%S")})
    return added


def run_weekly_compact(net_path: Path, *, archive_path: Path | None = None,
                       backup_dir: Path | None = None, now: datetime | None = None,
                       dry_run: bool = False, max_gap_days: int = DEFAULT_MAX_GAP_DAYS,
                       min_note_sim: float = DEFAULT_MIN_NOTE_SIM,
                       min_title_sim: float = DEFAULT_MIN_TITLE_SIM,
                       log=print) -> dict:
    net_path = Path(net_path)
    now = now or local_now()
    archive_path = Path(archive_path) if archive_path else net_path.with_name("记忆网络-archive.json")
    backup_dir = Path(backup_dir) if backup_dir else (net_path.parent / "备份")
    data = json.loads(net_path.read_text(encoding="utf-8"))
    memories = [m for m in (data.get("memories") or []) if isinstance(m, dict) and m.get("id")]
    stats = {
        "net": str(net_path), "dry_run": dry_run,
        "nodes_before": len(memories), "nodes_after": len(memories),
        "clusters": 0, "merged": 0, "archived": 0, "ids": [], "archived_ids": [],
        "errors": [], "archive_path": str(archive_path),
    }
    clusters = _clusters(memories, max_gap_days=max_gap_days,
                         min_note_sim=min_note_sim, min_title_sim=min_title_sim)
    stats["clusters"] = len(clusters)
    if not clusters:
        log("[周合并] 没有可合并的 auto 重复簇")
        return stats

    result = list(memories)
    archive_rows = []
    for ci, cluster in enumerate(clusters, 1):
        ids = [str(n.get("id")) for n in cluster]
        canonical = cluster[0]
        try:
            merged = _merge_cluster(cluster, canonical, now)
        except Exception as e:
            stats["errors"].append({"ids": ids, "error": str(e)})
            log("[周合并] 跳过簇 %s：%s" % (ids, e))
            continue
        first = min(i for i, m in enumerate(result) if str(m.get("id")) in ids)
        result = [m for m in result if str(m.get("id")) not in ids]
        result.insert(min(first, len(result)), merged)
        for n in cluster[1:]:
            archive_rows.append({
                **copy.deepcopy(n),
                "archive_reason": "weekly_duplicate",
                "archived_at": now.strftime("%Y-%m-%d %H:%M:%S"),
                "superseded_by": merged["id"],
                "archived_by": "weekly_compact",
            })
        stats["merged"] += 1
        stats["ids"].append(merged["id"])
        stats["archived_ids"].extend(str(n.get("id")) for n in cluster[1:])
        log("[周合并] %s ← %s" % (merged["id"], ", ".join(ids)))

    stats["nodes_after"] = len(result)
    if stats["merged"] and not dry_run:
        if net_path.name == "记忆网络.json" and net_path.exists():
            bp = _backup_main(net_path, backup_dir, now, "weekly")
            stats["backup_path"] = str(bp)
        stats["archived"] = _append_archive(archive_path, archive_rows, now)
        _atomic_write_json(net_path, {**data, "memories": result,
                                     "updated_at": now.strftime("%Y-%m-%d %H:%M:%S")})
        log("[周合并] 写入 %s：%d → %d（合并 %d 簇）"
            % (net_path, stats["nodes_before"], stats["nodes_after"], stats["merged"]))
    elif stats["merged"] and dry_run:
        log("[周合并] DRY-RUN：%d 簇，未写盘" % stats["merged"])
    return stats


def mark_disputed(net_path: Path, ids, reason: str = "", *, now: datetime | None = None,
                  dry_run: bool = True, backup_dir: Path | None = None,
                  log=print) -> dict:
    """把指定节点标 disputed（不删节点、不改 status）；写主网前备份 bak-conflict。"""
    net_path = Path(net_path)
    now = now or local_now()
    wanted = {str(x).strip() for x in (ids or []) if str(x).strip()}
    backup_dir = Path(backup_dir) if backup_dir else (net_path.parent / "备份")
    data = json.loads(net_path.read_text(encoding="utf-8"))
    memories = [m for m in (data.get("memories") or []) if isinstance(m, dict) and m.get("id")]
    changed = []
    for m in memories:
        if str(m.get("id")) not in wanted:
            continue
        m["disputed"] = True
        m["dispute_reason"] = str(reason or "")[:200]
        m["disputed_at"] = now.strftime("%Y-%m-%d %H:%M:%S")
        changed.append(str(m.get("id")))
    res = {"net": str(net_path), "dry_run": dry_run, "changed": changed,
           "ids": sorted(wanted), "reason": str(reason or "")[:200]}
    if changed and not dry_run:
        if net_path.name == "记忆网络.json" and net_path.exists():
            bp = _backup_main(net_path, backup_dir, now, "conflict")
            res["backup_path"] = str(bp)
        _atomic_write_json(net_path, {**data, "memories": memories,
                                     "updated_at": now.strftime("%Y-%m-%d %H:%M:%S")})
        log("[冲突] 标记 disputed %s" % ", ".join(changed))
    return res


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--net", required=True)
    ap.add_argument("--archive", default="")
    ap.add_argument("--backup-dir", default="")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--max-gap-days", type=int, default=DEFAULT_MAX_GAP_DAYS)
    ap.add_argument("--min-note-sim", type=float, default=DEFAULT_MIN_NOTE_SIM)
    ap.add_argument("--min-title-sim", type=float, default=DEFAULT_MIN_TITLE_SIM)
    ap.add_argument("--mark-disputed", default="", help="逗号分隔的节点 id")
    ap.add_argument("--reason", default="")
    a = ap.parse_args(argv)
    if a.mark_disputed:
        ids = [x.strip() for x in a.mark_disputed.split(",") if x.strip()]
        r = mark_disputed(Path(a.net), ids, a.reason, dry_run=not a.apply,
                          backup_dir=Path(a.backup_dir) if a.backup_dir else None)
    else:
        r = run_weekly_compact(
            Path(a.net), archive_path=Path(a.archive) if a.archive else None,
            backup_dir=Path(a.backup_dir) if a.backup_dir else None,
            dry_run=not a.apply, max_gap_days=a.max_gap_days,
            min_note_sim=a.min_note_sim, min_title_sim=a.min_title_sim)
    print(json.dumps(r, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())