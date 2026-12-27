# -*- coding: utf-8 -*-
"""按已确认的迁移标注表给 legacy 节点补 kind（2026-12-06）。

只处理旧 type=A/B 且没有 kind 的节点；kind/who 冲突或 who 需改写的条目跳过，
留给人工逐条确认。应用时备份主网络并移除旧 type（type 只做兼容读，不落盘）。
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from xlib.xio import _atomic_write_json  # noqa: E402

KINDS = ("milestone", "shared", "daily", "trivia", "fact")


def parse_table(path: Path):
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.startswith("| ") or line.startswith("| id |") or line.startswith("|---"):
            continue
        p = [x.strip() for x in line.strip("|").split("|")]
        if len(p) < 8:
            continue
        mid, title, old, kind, reason, expire_due, who_fix, _backfill = p[:8]
        if old.count("/") != 1:
            continue
        old_type, old_who = old.split("/", 1)
        rows.append({"id": mid, "title": title, "old_type": old_type.strip(),
                     "old_who": old_who.strip(), "kind": kind, "reason": reason,
                     "expire_due": expire_due, "who_fix": who_fix})
    return rows


def compatible(r):
    k, t, w = r["kind"], r["old_type"], r["old_who"]
    if k not in KINDS:
        return False, "kind 不在五类"
    if r.get("who_fix") and r["who_fix"] != "-":
        return False, "who 需改写：%s" % r["who_fix"]
    if k in ("milestone", "shared") and w != "both":
        return False, "kind 要求 both，旧 who=%s" % w
    if k == "daily" and w == "both":
        return False, "daily 只能单方，旧 who=both"
    if t == "B" and k in ("milestone", "shared"):
        return False, "旧 B 类不能升 shared/milestone"
    if t == "A" and k in ("daily", "trivia"):
        return False, "旧 A 类不能降 daily/trivia"
    return True, ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--net", default=str(Path(__file__).resolve().parent.parent / "companion-ui" / "记忆" / "记忆网络.json"))
    ap.add_argument("--table", default=str(Path(__file__).resolve().parent.parent / "工程文档" / "记忆设计" / "迁移标注表-20261206.md"))
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    rows = parse_table(Path(args.table))
    data = json.loads(Path(args.net).read_text(encoding="utf-8"))
    by_id = {str(m.get("id")): m for m in data.get("memories", [])}
    applied, skipped, missing = [], [], []
    for r in rows:
        m = by_id.get(r["id"])
        if not m:
            missing.append(r["id"])
            continue
        if m.get("kind"):
            continue
        ok, why = compatible(r)
        if not ok:
            skipped.append({"id": r["id"], "why": why, "suggest": r["kind"],
                            "old": "%s/%s" % (r["old_type"], r["old_who"])})
            continue
        m["kind"] = r["kind"]
        m.pop("type", None)
        if r["kind"] == "daily" and not m.get("expire_at"):
            ed = r["expire_due"]
            if ed.startswith("exp "):
                m["expire_at"] = ed[4:].strip()
        if m.get("status") == "pending" and not m.get("due"):
            ed = r["expire_due"]
            if ed.startswith("due "):
                m["due"] = ed[4:].strip()
        m["migration_status"] = "confirmed"
        applied.append(r["id"])
    stats = {"table": len(rows), "applied": len(applied), "skipped": skipped,
             "missing_in_net": missing, "apply": bool(args.apply)}
    if args.apply and applied:
        backup = Path(args.net).parent / "备份" / ("记忆网络.bak-migrate-%s.json"
                                                   % datetime.now().strftime("%Y%m%d-%H%M%S"))
        shutil.copy2(args.net, backup)
        _atomic_write_json(Path(args.net), data)
        stats["backup"] = str(backup)
    print(json.dumps(stats, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
