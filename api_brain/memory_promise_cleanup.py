# -*- coding: utf-8 -*-
"""清理旧「摘要区约定 → p_<md5> 裸 pending 节点」遗留重复（2026-12-25）。

背景：旧 `memory_keeper._do_summarize` 的约定分支用 `_net_promise_add` 生成
`p_xxxxxxxx`（tags=["约定","新约定"]、kind 缺失、due/source 为空、who=both）的裸 pending
节点；与自动入网生成的带 kind/due/source 的 scheduled 节点形成双份记录，且因 due 为空
永远不被 settle_overdue_pending 结算，一直挂在约定里。

本脚本只做一件事：把符合该旧格式签名的 p_* 节点原样移入 记忆网络-archive.json（不删除，
保留全部字段，archive_reason=legacy_summary_promise_duplicate），主网不再保留这些重复裸条目。
默认 dry-run；--apply 才写盘，写前备份主网与归档。

用法：
  python memory_promise_cleanup.py            # dry-run
  python memory_promise_cleanup.py --apply    # 执行清理
"""
import argparse
import copy
import json
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent
ROOT = BASE.parent
DEFAULT_NET = ROOT / "companion-ui" / "记忆" / "记忆网络.json"
DEFAULT_ARCHIVE = ROOT / "companion-ui" / "记忆" / "记忆网络-archive.json"
DEFAULT_BACKUP = ROOT / "companion-ui" / "记忆" / "备份"
_LEGACY_ID_RE = re.compile(r"^p_[0-9a-f]{8}$")

try:
    from xlib.xio import _atomic_write_json
except Exception:  # pragma: no cover
    import os

    def _atomic_write_json(path, data):
        p = Path(path)
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, p)


def is_legacy_summary_promise(m: dict) -> bool:
    """旧摘要区约定裸节点签名：p_<8hex> + tags 新约定 + kind 缺失 + due/source 为空。"""
    if not isinstance(m, dict):
        return False
    if not _LEGACY_ID_RE.match(str(m.get("id") or "")):
        return False
    tags = [str(x) for x in (m.get("tags") or [])]
    if "新约定" not in tags:
        return False
    if str(m.get("kind") or "").strip():
        return False
    if m.get("due") not in (None, ""):
        return False
    if list(m.get("source") or []):
        return False
    return str(m.get("status") or "").strip().lower() in ("pending", "done", "expired", "cancelled", "")


def plan_cleanup(memories: list[dict]) -> dict:
    legacy = [m for m in memories if is_legacy_summary_promise(m)]
    ids = [str(m.get("id")) for m in legacy]
    return {
        "total": len(memories),
        "legacy_count": len(legacy),
        "legacy_ids": ids,
        "legacy_pending": sum(1 for m in legacy if str(m.get("status") or "") == "pending"),
        "legacy_done": sum(1 for m in legacy if str(m.get("status") or "") == "done"),
        "remain": len(memories) - len(legacy),
    }


def cleanup_legacy_summary_promises(net_path=None, archive_path=None, *, dry_run=True,
                                    backup_dir=None, now=None):
    net_path = Path(net_path) if net_path else DEFAULT_NET
    archive_path = Path(archive_path) if archive_path else (net_path.parent / "记忆网络-archive.json")
    backup_dir = Path(backup_dir) if backup_dir else (net_path.parent / "备份")
    now = now or datetime.now()
    data = json.loads(net_path.read_text(encoding="utf-8"))
    memories = [m for m in (data.get("memories") or []) if isinstance(m, dict)]
    legacy = [m for m in memories if is_legacy_summary_promise(m)]
    plan = plan_cleanup(memories)
    res = {"dry_run": bool(dry_run), "net": str(net_path), "archive": str(archive_path),
           "before": len(memories), "removed": len(legacy),
           "removed_pending": plan["legacy_pending"], "removed_done": plan["legacy_done"],
           "ids": plan["legacy_ids"], "after": len(memories) - len(legacy),
           "backups": [], "archive_total": 0}
    if not legacy or dry_run:
        try:
            if archive_path.exists():
                ad = json.loads(archive_path.read_text(encoding="utf-8"))
                res["archive_total"] = len(ad.get("archived") or []) + len(legacy)
        except Exception:
            pass
        return res
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = now.strftime("%Y%m%d-%H%M%S")
    for p in (net_path, archive_path):
        if p.exists():
            bp = backup_dir / ("%s.bak-promise-clean-%s" % (p.name, stamp))
            n = 1
            while bp.exists():
                bp = backup_dir / ("%s.bak-promise-clean-%s-%d" % (p.name, stamp, n))
                n += 1
            shutil.copy2(p, bp)
            res["backups"].append(str(bp))
    remain = [m for m in memories if not is_legacy_summary_promise(m)]
    arch = {"archived": []}
    if archive_path.exists():
        try:
            arch = json.loads(archive_path.read_text(encoding="utf-8"))
            if not isinstance(arch.get("archived"), list):
                arch = {"archived": []}
        except Exception:
            arch = {"archived": []}
    archived = list(arch.get("archived") or [])
    ts = now.strftime("%Y-%m-%d %H:%M:%S")
    for m in legacy:
        item = copy.deepcopy(m)
        item["archive_reason"] = "legacy_summary_promise_duplicate"
        item["archived_at"] = ts
        item["archived_by"] = "memory_promise_cleanup"
        archived.append(item)
    arch["archived"] = archived
    data["memories"] = remain
    data["updated_at"] = ts
    _atomic_write_json(net_path, data)
    _atomic_write_json(archive_path, arch)
    res["archive_total"] = len(archived)
    return res


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--net", default=str(DEFAULT_NET))
    ap.add_argument("--archive", default="")
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args(argv)
    r = cleanup_legacy_summary_promises(
        Path(a.net), Path(a.archive) if a.archive else None, dry_run=not a.apply)
    print(json.dumps(r, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())