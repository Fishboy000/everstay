# -*- coding: utf-8 -*-
"""P1 重复节点合并（2026-12-06）

只合并有明确同一件事证据的节点，不做泛化摘要：
- source 有交集；
- 同一 event_key；
- 或 due/status 相同、共享至少 1 个 key、标题相似 ≥0.55；
- 或标题 ≥0.90 且 note ≥0.55。
保留信息更全的节点（source/kind/note/词表），合并字段并改写 links 指向。
"""
from __future__ import annotations

import argparse
import difflib
import json
import re
import shutil
from datetime import datetime
from pathlib import Path

from xlib.clock import local_now
from xlib.xio import _atomic_write_json

FIELDS_UNION = ("keys", "tags", "anchors", "places", "objects", "actions",
                "people", "emotions", "environments", "cues")


def _norm(s):
    return re.sub(r"[\s，。！？、,.!?：:；;“”\"'（）()《》<>·\-]+", "", str(s or ""))


def _sim(a, b):
    return difflib.SequenceMatcher(None, _norm(a), _norm(b)).ratio()


def _s(m, k):
    return str(m.get(k) or "").strip()


def _status(m):
    return _s(m, "status") or "none"


def _kind(m):
    return _s(m, "kind")


def _who(m):
    return _s(m, "who")


def _merge_ok(a, b):
    ka, kb = _kind(a), _kind(b)
    if ka and kb and ka != kb:
        return False
    wa, wb = _who(a), _who(b)
    if wa and wb and wa != wb and "both" not in (wa, wb):
        return False
    sa = {str(x) for x in (a.get("source") or []) if str(x)}
    sb = {str(x) for x in (b.get("source") or []) if str(x)}
    if sa & sb:
        return True
    eka, ekb = _s(a, "event_key"), _s(b, "event_key")
    if eka and eka == ekb:
        return True
    due_a, due_b = _s(a, "due"), _s(b, "due")
    same_due = due_a and due_a == due_b and _status(a) == _status(b)
    keys_a = {str(x) for x in (a.get("keys") or []) if str(x)}
    keys_b = {str(x) for x in (b.get("keys") or []) if str(x)}
    t_sim = _sim(a.get("title"), b.get("title"))
    n_sim = _sim(a.get("note"), b.get("note"))
    if same_due and keys_a & keys_b and t_sim >= 0.55:
        return True
    if t_sim >= 0.90 and n_sim >= 0.55:
        return True
    return False


def _quality(m):
    return (len([x for x in (m.get("source") or []) if str(x)]),
            bool(_kind(m)), len(_s(m, "note")),
            len([x for x in (m.get("keys") or []) if str(x)]),
            len([x for x in (m.get("tags") or []) if str(x)]), _s(m, "id"))


def _union(canon, other, field):
    out = []
    for x in list(canon.get(field) or []) + list(other.get(field) or []):
        if isinstance(x, dict):
            if x not in out:
                out.append(x)
        else:
            s = str(x)
            if s and s not in out:
                out.append(s)
    return out


def _dedupe_links(links):
    out, seen = [], set()
    for x in links or []:
        k = x.get("to") if isinstance(x, dict) else str(x)
        if k and k in seen:
            continue
        seen.add(k)
        out.append(x)
    return out


def _merge(canon, other):
    out = dict(canon)
    for f in FIELDS_UNION:
        out[f] = _union(canon, other, f)
    out["source"] = _union(canon, other, "source")
    out["links"] = _dedupe_links(_union(canon, other, "links"))
    for f in ("kind", "who", "as_of", "status", "due", "event_key", "expire_at",
              "origin", "motive", "object_owners", "location_known"):
        if not out.get(f) and other.get(f):
            out[f] = other[f]
    # 具体的人称/日期优先于宽泛值
    if out.get("who") == "both" and other.get("who") in ("he", "she"):
        out["who"] = other["who"]
    dates = [d for d in (_s(canon, "as_of"), _s(other, "as_of")) if d]
    if dates:
        out["as_of"] = min(dates)
    expires = [d for d in (_s(canon, "expire_at"), _s(other, "expire_at")) if d]
    if expires:
        out["expire_at"] = max(expires)
    if len(_s(other, "note")) > len(_s(out, "note")):
        out["note"] = other["note"]
    merged = list(canon.get("merged_from") or []) + list(other.get("merged_from") or [])
    merged.append(_s(other, "id"))
    out["merged_from"] = sorted({x for x in merged if x and x != _s(out, "id")})
    return out


def _rewrite_links(memories, old_id, new_id):
    for m in memories:
        links = m.get("links")
        if not isinstance(links, list):
            continue
        for l in links:
            if isinstance(l, dict) and l.get("to") == old_id:
                l["to"] = new_id
            elif isinstance(l, str) and l == old_id:
                # 字符串链接无法原地替换，交给调用方对列表整体替换
                pass
        if isinstance(links, list):
            m["links"] = [new_id if (isinstance(x, str) and x == old_id) else x for x in links]


def merge_duplicates(net_path: Path, *, apply=False, backup_dir: Path | None = None,
                     now=None, log=print) -> dict:
    net_path = Path(net_path)
    backup_dir = Path(backup_dir or (net_path.parent / "备份"))
    now = now or local_now()
    data = json.loads(net_path.read_text(encoding="utf-8"))
    memories = [m for m in data.get("memories") or [] if isinstance(m, dict)]
    stats = {"before": len(memories), "pairs": [], "removed": [], "written": False}
    changed = True
    while changed:
        changed = False
        for i in range(len(memories)):
            for j in range(i + 1, len(memories)):
                a, b = memories[i], memories[j]
                if not _merge_ok(a, b):
                    continue
                canon, drop = (a, b) if _quality(a) >= _quality(b) else (b, a)
                merged = _merge(canon, drop)
                stats["pairs"].append({"keep": _s(canon, "id"), "drop": _s(drop, "id")})
                stats["removed"].append(_s(drop, "id"))
                _rewrite_links(memories, _s(drop, "id"), _s(canon, "id"))
                memories[i] = merged
                memories.pop(j)
                changed = True
                break
            if changed:
                break
    data["memories"] = memories
    stats["after"] = len(memories)
    if stats["removed"] and apply:
        backup_dir.mkdir(parents=True, exist_ok=True)
        backup = backup_dir / ("记忆网络.bak-dedup-%s.json" % now.strftime("%Y%m%d-%H%M%S"))
        shutil.copy2(net_path, backup)
        _atomic_write_json(net_path, data)
        stats["written"] = True
        for p in stats["pairs"]:
            log("[去重] %s ← %s" % (p["keep"], p["drop"]))
    return stats


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--net", default=str(Path(__file__).resolve().parent.parent / "companion-ui" / "记忆" / "记忆网络.json"))
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    stats = merge_duplicates(Path(a.net), apply=bool(a.apply and not a.dry_run))
    print(json.dumps(stats, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
