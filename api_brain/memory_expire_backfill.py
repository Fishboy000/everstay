# -*- coding: utf-8 -*-
"""给缺失 expire_at 的活跃 daily 节点补默认到期日（2026-12-25）。

规则与 memory_ingest.sing 一致：daily 无 expire_at 时按 as_of + 21 天（下限）补齐；
不带 kind 的 legacy 节点不动；trivia/shared/fact/milestone 不动。
默认 dry-run；--apply 写前备份 + 原子写。
"""
import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent
ROOT = BASE.parent
sys.path.insert(0, str(BASE))
from memory_ingest import _normalize_expire  # noqa: E402
from xlib.xio import _atomic_write_json  # noqa: E402

DEFAULT_NET = ROOT / "companion-ui" / "记忆" / "记忆网络.json"


def backfill_missing_daily_expire(net_path=None, *, dry_run=True, backup_dir=None, now=None):
    net_path = Path(net_path) if net_path else DEFAULT_NET
    backup_dir = Path(backup_dir) if backup_dir else (net_path.parent / "备份")
    now = now or datetime.now()
    data = json.loads(net_path.read_text(encoding="utf-8"))
    memories = [m for m in (data.get("memories") or []) if isinstance(m, dict)]
    rows = []
    for m in memories:
        if str(m.get("kind") or "") != "daily" or str(m.get("expire_at") or "").strip():
            continue
        as_of = str(m.get("as_of") or "")[:10]
        try:
            base = datetime.strptime(as_of, "%Y-%m-%d").date()
        except Exception:
            base = now.date()
        exp = _normalize_expire(None, base)
        rows.append({"id": m.get("id"), "as_of": as_of or "", "expire_at": exp})
        if not dry_run:
            m["expire_at"] = exp
    res = {"dry_run": bool(dry_run), "net": str(net_path), "missing": len(rows),
           "fixed": rows, "backup": ""}
    if not dry_run and rows:
        backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = now.strftime("%Y%m%d-%H%M%S")
        bp = backup_dir / ("记忆网络.json.bak-expire-backfill-%s" % stamp)
        n = 1
        while bp.exists():
            bp = backup_dir / ("记忆网络.json.bak-expire-backfill-%s-%d" % (stamp, n))
            n += 1
        import shutil
        shutil.copy2(net_path, bp)
        res["backup"] = str(bp)
        data["memories"] = memories
        data["updated_at"] = now.strftime("%Y-%m-%d %H:%M:%S")
        _atomic_write_json(net_path, data)
    return res


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--net", default=str(DEFAULT_NET))
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args(argv)
    r = backfill_missing_daily_expire(Path(a.net), dry_run=not a.apply)
    print(json.dumps(r, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())