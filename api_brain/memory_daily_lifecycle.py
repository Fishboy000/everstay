# -*- coding: utf-8 -*-
"""P1 daily 生命周期回流（2026-12-06）

规则（方案 §6.2）：
- 同一条 daily 在按消息间隔划分的 ≥3 个不同会话被强命中，且命中 ≥2 类独立线索；
- 允许自动延长 expire_at；不改 kind、不改 who。
- 会话记录由 memory_network 写 记忆/daily_sessions.json，本模块只做离线结算。
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

from xlib.clock import local_now
from xlib.xio import _atomic_write_json


def _parse_dt(s):
    s = str(s or "").strip()
    try:
        return datetime.strptime(s, "%Y-%m-%d %H:%M:%S")
    except Exception:
        pass
    try:
        return datetime.strptime(s[:10], "%Y-%m-%d")
    except Exception:
        return None


def extend_daily_expire(main_net: Path, ledger_path: Path | None = None, *,
                        backup_dir: Path | None = None, min_sessions=3,
                        extend_days=30, now=None, dry_run=False, log=print) -> dict:
    main_net = Path(main_net)
    ledger_path = Path(ledger_path or (main_net.parent / "daily_sessions.json"))
    backup_dir = Path(backup_dir or (main_net.parent / "备份"))
    now = now or local_now()
    stats = {"checked": 0, "eligible": 0, "extended": [], "skipped": [], "dry_run": bool(dry_run)}
    if not main_net.exists() or not ledger_path.exists():
        stats["skipped"].append("missing_main_or_ledger")
        return stats
    try:
        net = json.loads(main_net.read_text(encoding="utf-8"))
        ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
    except Exception as e:
        stats["skipped"].append("read_error:%s" % e)
        return stats
    if not isinstance(net.get("memories"), list) or not isinstance(ledger, dict):
        stats["skipped"].append("bad_shape")
        return stats

    changed = []
    for m in net["memories"]:
        if not isinstance(m, dict) or str(m.get("kind") or "") != "daily":
            continue
        stats["checked"] += 1
        mid = str(m.get("id") or "")
        rec = ledger.get(mid) or {}
        sessions = {str(x) for x in (rec.get("sessions") or []) if str(x)}
        if len(sessions) < int(min_sessions):
            continue
        stats["eligible"] += 1
        if int(m.get("expire_extended_sessions") or 0) >= len(sessions):
            stats["skipped"].append(mid + ":already_extended")
            continue
        old_s = str(m.get("expire_at") or "").strip()
        old_dt = _parse_dt(old_s)
        if old_dt is None:
            stats["skipped"].append(mid + ":no_expire_at")
            continue
        base = max(old_dt, now)
        new_dt = base + timedelta(days=int(extend_days))
        if new_dt <= old_dt:
            stats["skipped"].append(mid + ":not_later")
            continue
        m["expire_at"] = new_dt.strftime("%Y-%m-%d %H:%M:%S")
        m["expire_extended_sessions"] = len(sessions)
        m["expire_extended_at"] = now.strftime("%Y-%m-%d %H:%M:%S")
        changed.append({"id": mid, "old": old_s, "new": m["expire_at"],
                        "sessions": len(sessions)})
        stats["extended"].append(mid)

    if changed and not dry_run:
        backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = now.strftime("%Y%m%d-%H%M%S")
        backup = backup_dir / ("记忆网络.bak-daily-%s.json" % stamp)
        backup.write_text(json.dumps(net, ensure_ascii=False, indent=1), encoding="utf-8")
        _atomic_write_json(main_net, net)
        for c in changed:
            log("[daily回流] %s: %s → %s（%d 个会话）" % (c["id"], c["old"], c["new"], c["sessions"]))
    stats["changes"] = changed
    return stats
