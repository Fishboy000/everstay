# -*- coding: utf-8 -*-
"""记忆自动维护的审查/微调记录（2026-12-25）。

记录文件：companion-ui/记忆/记忆维护记录.json
每次 --apply / 自动维护成功后追加一条 run；记录每次合并/更新/默契候选操作的
before/after、归档的源节点摘要、备份路径，供管理台「维护记录」查看与微调。
微调后由调用方改写真实记忆节点或默契候选，并把 after / edit_history 回写到本记录。
纯标准库，不 import brain / 不调模型。
"""
import copy
import json
import shutil
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent
ROOT = BASE.parent
MEM_DIR = ROOT / "companion-ui" / "记忆"
RECORD_DEFAULT = MEM_DIR / "记忆维护记录.json"
MAX_RUNS = 60

try:
    from xlib.xio import _atomic_write_json
    from xlib.clock import local_now
except Exception:  # pragma: no cover - 仅独立脚本兜底
    import os
    from datetime import datetime as _dt

    def local_now():
        return _dt.now()

    def _atomic_write_json(path, data):
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp.%d" % os.getpid())
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, p)


def load_records(path=None):
    """读记录；坏文件/缺文件返回空结构并带 status（missing/corrupt/ok）。"""
    p = Path(path) if path else RECORD_DEFAULT
    if not p.exists():
        return {"version": 1, "runs": [], "_status": "missing", "_path": str(p)}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or not isinstance(raw.get("runs"), list):
            raise ValueError("bad record schema")
        out = {"version": int(raw.get("version") or 1),
               "runs": [r for r in raw["runs"] if isinstance(r, dict)],
               "_status": "ok", "_path": str(p)}
        return out
    except Exception:
        return {"version": 1, "runs": [], "_status": "corrupt", "_path": str(p)}


def save_records(data, path=None, backup_dir=None, now=None):
    """原子写回记录；如给 backup_dir 则先备份旧文件。返回备份路径（可为空）。"""
    p = Path(path) if path else RECORD_DEFAULT
    clean = {"version": int(data.get("version") or 1),
             "runs": list(data.get("runs") or [])[-MAX_RUNS:]}
    bak = ""
    if p.exists() and backup_dir:
        try:
            bd = Path(backup_dir)
            bd.mkdir(parents=True, exist_ok=True)
            stamp = (now or local_now()).strftime("%Y%m%d-%H%M%S")
            bp = bd / (p.name + ".bak-%s" % stamp)
            n = 1
            while bp.exists():
                bp = bd / (p.name + ".bak-%s-%d" % (stamp, n))
                n += 1
            shutil.copy2(p, bp)
            bak = str(bp)
        except Exception:
            bak = ""
    _atomic_write_json(p, clean)
    return bak


def append_run(run, path=None, backup_dir=None, now=None):
    p = Path(path) if path else RECORD_DEFAULT
    data = load_records(p)
    if data.get("_status") == "corrupt":
        try:
            if p.exists():
                bd = Path(backup_dir) if backup_dir else p.parent
                bd.mkdir(parents=True, exist_ok=True)
                stamp = (now or local_now()).strftime("%Y%m%d-%H%M%S")
                shutil.copy2(p, bd / (p.name + ".corrupt-%s" % stamp))
        except Exception:
            pass
    runs = list(data.get("runs") or [])
    runs.append(copy.deepcopy(run))
    save_records({"version": 1, "runs": runs[-MAX_RUNS:]}, p, backup_dir, now)
    return str(p)


def find_run(data, run_id):
    for r in (data.get("runs") or []):
        if str(r.get("run_id") or "") == str(run_id):
            return r
    return None


def find_op(run, op_id):
    for op in (run.get("ops") or []):
        if str(op.get("op_id") or "") == str(op_id):
            return op
    return None


def mark_reviewed(items, path=None, backup_dir=None, now=None):
    """批量标记维护记录 op 为已审核（隐藏但留档）；返回 reviewed/remaining 统计。"""
    p = Path(path) if path else RECORD_DEFAULT
    now = now or local_now()
    stamp = now.strftime("%Y-%m-%d %H:%M:%S")
    data = load_records(p)
    if data.get("_status") == "corrupt":
        return {"ok": False, "error": "维护记录文件损坏，无法读取",
                "reviewed": 0, "reviewed_items": [], "remaining": 0}
    done = []
    skipped = []
    seen = set()
    for it in (items or []):
        if not isinstance(it, dict):
            continue
        rid = str(it.get("run_id") or it.get("run") or "").strip()
        oid = str(it.get("op_id") or it.get("op") or "").strip()
        key = (rid, oid)
        if not rid or not oid or key in seen:
            continue
        seen.add(key)
        run = find_run(data, rid)
        op = find_op(run, oid) if run else None
        if not op:
            skipped.append({"run_id": rid, "op_id": oid, "reason": "not_found"})
            continue
        if op.get("reviewed"):
            skipped.append({"run_id": rid, "op_id": oid, "reason": "already_reviewed"})
            continue
        op["reviewed"] = True
        op["reviewed_at"] = stamp
        op["review_status"] = "reviewed"
        done.append({"run_id": rid, "op_id": oid})
    if done:
        save_records(data, p, backup_dir, now)
    remaining = 0
    for r in (data.get("runs") or []):
        remaining += sum(1 for o in (r.get("ops") or []) if not o.get("reviewed"))
    return {"ok": True, "reviewed": len(done), "reviewed_items": done,
            "skipped": skipped, "remaining": remaining}


def new_run_id(now=None):
    return (now or local_now()).strftime("%Y%m%d-%H%M%S")


def build_run_record(*, run_id, now, mode, provider_model, summary, memory_res, habit_ops_res,
                     memory_ops, habit_ops, backup_paths, counts=None):
    """按落盘结果构造一条 run 记录（只把真正写入成功的 op 纳入可微调列表）。"""
    stamp = (now or local_now()).strftime("%Y-%m-%d %H:%M:%S")
    ops = []
    for d in (memory_res.get("details") or []):
        if d.get("status") != "applied":
            continue
        kind = "memory_merge" if d.get("kind") == "merge" else "memory_update"
        node_id = str(d.get("keep") or d.get("id") or "")
        ops.append({
            "op_id": "%s:m%d" % (run_id, len(ops)),
            "kind": kind,
            "status": "applied",
            "editable": True,
            "target": {"node_id": node_id},
            "before": d.get("before") or {},
            "auto_after": copy.deepcopy(d.get("after") or {}),
            "after": copy.deepcopy(d.get("after") or {}),
            "meta": {"level": d.get("level"), "absorbed": d.get("absorbed") or [],
                     "reason": d.get("reason") or ""},
            "edit_history": [],
        })
    for d in (habit_ops_res.get("details") or []):
        if d.get("status") != "applied":
            continue
        kind = {"add_candidate": "habit_add", "promote_candidate": "habit_promote",
                "consolidate_candidate": "habit_consolidate"}.get(d.get("kind"), "habit_other")
        ops.append({
            "op_id": "%s:h%d" % (run_id, len(ops)),
            "kind": kind,
            "status": "applied",
            "editable": True,
            "target": {"habit_line": d.get("line") or "", "habit_text": d.get("text") or ""},
            "before": d.get("before") or {},
            "auto_after": copy.deepcopy(d.get("after") or {}),
            "after": copy.deepcopy(d.get("after") or {}),
            "meta": {"dates": d.get("dates") or [], "evidence": d.get("evidence") or [],
                     "removed": d.get("removed") or [], "reason": d.get("reason") or "",
                     "promote": d.get("promote"),
                     "candidate_type": d.get("candidate_type") or "habit"},
            "edit_history": [],
        })
    c = dict(counts or {})
    c.setdefault("memory_ops", len([o for o in ops if o["kind"].startswith("memory_")]))
    c.setdefault("habit_ops", len([o for o in ops if o["kind"].startswith("habit_")]))
    return {
        "run_id": run_id, "at": stamp, "mode": mode or "manual",
        "provider_model": provider_model or "", "summary": summary or "",
        "counts": c, "backups": backup_paths or {}, "ops": ops,
    }