# -*- coding: utf-8 -*-
"""记忆网络 v4 · 冷记忆归档（MemoryOS-lite，2026-12-06）
+ 2026-12-25 第一阶段：主网软上限 / 自动维护 / 备份轮转 / 热度与情绪优先级

不是硬删除：把长期未被召回、且属于日常碎片的节点从“现行网络”移到独立归档文件；
归档保留完整节点、source、note，可随时 restore。

默认归档只处理工作副本 `记忆网络_work.json`，主网络 `记忆网络.json` 拒绝归档写；
`allow_main=True` 仅供 run_maintenance() 内部在备份后调用。
`--settle-overdue` 是独立的状态结算，可显式加 `--apply` 对主网络只改 pending→expired。
默认 **dry-run**，加 `--apply` 才写盘。

用法（在 api_brain 目录下运行）：
    python memory_lifecycle.py --net ..\\companion-ui\\记忆\\记忆网络_work.json --dry-run
    python memory_lifecycle.py --net ..\\companion-ui\\记忆\\记忆网络_work.json --apply
    python memory_lifecycle.py --maintenance --net ..\\companion-ui\\记忆\\记忆网络.json --dry-run

口径：
- trivia：as_of 超过 90 天，且 state 里 hit_rounds==0（从未被实际使用，2026-12-25 起）→ 归档；
- daily：expire_at 已过 7 天以上 → 归档；
- shared/fact/milestone：不按时间归档（只由人工/冲突处理）；
- pending：永不自动归档（约定还没完成）；到期由 --settle-overdue 单独结算为 expired，不删节点。
- 软上限：活跃节点 > soft_cap 时，仅从 daily/trivia 中按 archive_priority 升序淘汰；
  高热度/高情绪节点排在后面优先保留；保护类型不够时允许主网暂时超限，不碰保护类型。
- 归档不删 source；回退时把 archived 节点移回 memories 即可。
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from datetime import datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))

from xlib.xio import _atomic_write_json  # noqa: E402

DEFAULT_TRIVIA_DAYS = 90
DEFAULT_DAILY_GRACE_DAYS = 7
DEFAULT_SOFT_CAP = 600
DEFAULT_BACKUP_KEEP_RECENT = 30
DEFAULT_BACKUP_KEEP_DAILY = 14
ARCHIVE_KEY = "archived"
PROTECTED_KINDS = ("shared", "fact", "milestone")
ELIGIBLE_KINDS = ("daily", "trivia")


def _parse_dt(s: str):
    s = str(s or "").strip()
    if not s:
        return None
    for fmt, n in (("%Y-%m-%d %H:%M:%S", 19), ("%Y-%m-%dT%H:%M:%S", 19),
                   ("%Y-%m-%d", 10), ("%Y-%m", 7), ("%Y", 4)):
        try:
            return datetime.strptime(s[:n], fmt)
        except Exception:
            continue
    return None


def _read_stats_file(p: Path) -> dict:
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        st = data.get("stats") if isinstance(data, dict) else None
        return st if isinstance(st, dict) else {}
    except Exception:
        return {}


def load_heat_stats(state_path=None, state_dir=None) -> dict:
    """读取热度统计：state_path 可以是文件或目录；state_dir 下只合并正式 uid 的 network_state_<uid>.json。"""
    stats = {}
    def _merge(p: Path):
        s = _read_stats_file(p)
        for k, v in s.items():
            if isinstance(v, dict) and k not in stats:
                stats[k] = v
    if state_path:
        sp = Path(state_path)
        if sp.is_dir():
            state_dir = sp
        elif sp.exists():
            _merge(sp)
    if state_dir:
        sd = Path(state_dir)
        if sd.exists() and sd.is_dir():
            for p in sorted(sd.glob("network_state_*.json")):
                if "__" in p.stem:
                    continue
                suffix = p.stem.rsplit("_", 1)[-1]
                if not suffix.isdigit():
                    continue
                _merge(p)
    return stats


def _load_state(path: Path | None) -> dict:
    """兼容旧调用：path 可为文件或目录。"""
    if not path:
        return {}
    p = Path(path)
    if p.is_dir():
        return load_heat_stats(state_dir=p)
    if p.exists():
        return _read_stats_file(p)
    return {}


def classify(m: dict, now: datetime, stats: dict, *, trivia_days: int, daily_grace: int) -> str:
    """返回 archive 原因；空串=保留。"""
    if str(m.get("kind") or "") == "pending" or str(m.get("status") or "") == "pending":
        return ""
    kind = str(m.get("kind") or "")
    mid = str(m.get("id") or "")
    if kind == "trivia":
        d = _parse_dt(m.get("as_of"))
        if d and (now - d).days >= trivia_days:
            hit = int((stats.get(mid) or {}).get("hit_rounds", 0) or 0)
            if hit <= 0:
                return "trivia_%dd_unused" % trivia_days
        return ""
    if kind == "daily":
        d = _parse_dt(m.get("expire_at"))
        if d and now >= d + timedelta(days=daily_grace):
            return "daily_expired_%dd" % daily_grace
        return ""
    return ""


def _emotion_score(m: dict) -> float:
    mood = m.get("mood")
    if isinstance(mood, (list, tuple)):
        n = sum(1 for x in mood if str(x).strip())
    elif isinstance(mood, dict):
        n = 1 if mood.get("name") else 0
    elif isinstance(mood, str):
        n = 1 if mood.strip() else 0
    else:
        n = 0
    return min(n, 2) * 0.5


def _heat_score(m: dict, stats: dict, now: datetime) -> float:
    st = stats.get(str(m.get("id") or "")) or {}
    try:
        rounds = int(st.get("hit_rounds", 0) or 0)
    except Exception:
        rounds = 0
    if rounds <= 0:
        return 0.0
    ts = st.get("last_hit_ts")
    if not ts:
        return float(rounds)
    try:
        age_days = max(0.0, (now.timestamp() - float(ts)) / 86400.0)
    except Exception:
        return float(rounds)
    half = 21.0 if str(m.get("kind") or "") == "daily" else 30.0
    return float(rounds) * (0.5 ** (age_days / half))


def archive_priority(m: dict, stats: dict | None = None, now: datetime | None = None) -> float:
    """归档保留优先级：越高越晚被淘汰（只用于 soft_cap 排序，不参与召回打分）。"""
    now = now or datetime.now()
    stats = stats or {}
    heat = _heat_score(m, stats, now)
    emo = _emotion_score(m)
    both = 0.25 if str(m.get("who") or "") == "both" else 0.0
    return round(heat + emo + both, 4)


def settle_overdue_pending(net_path: Path, *, now: datetime | None = None,
                           dry_run: bool = True) -> dict:
    """把已过 due 的 pending 约定结算为 expired（不是归档，不删节点）。

    语义：pending 是“将来时”的约定；due 当天仍是今天，过了 due 且没有
    新的入网事件把它标 done，就不能继续以“未完成约定”注入。结算保留
    due / source / note，另写 settled_at 和 settle_reason，供审计与历史回溯。

    - due 缺失/非法：不动（legacy 约定没有日期，不能凭空判过期）
    - due == today：不动，今天还没过完
    - 已 done/cancelled/expired：不动
    - 幂等：重复跑 changed=0
    """
    net_path = Path(net_path)
    now = now or datetime.now()
    data = json.loads(net_path.read_text(encoding="utf-8"))
    memories = list(data.get("memories") or [])
    today = now.date()
    changed, skipped_invalid = [], []
    for m in memories:
        if str(m.get("status") or "").strip().lower() != "pending":
            continue
        due = _parse_dt(m.get("due"))
        if not due:
            if m.get("due"):
                skipped_invalid.append({"id": m.get("id"), "due": m.get("due")})
            continue
        if due.date() >= today:
            continue
        changed.append({"id": m.get("id"), "due": str(m.get("due")), "from": "pending"})
        m["status"] = "expired"
        m["settled_at"] = now.strftime("%Y-%m-%d %H:%M:%S")
        m["settle_reason"] = "due_passed"
    result = {
        "net": str(net_path), "dry_run": dry_run,
        "now": now.strftime("%Y-%m-%d %H:%M:%S"),
        "before": len(memories), "changed": len(changed),
        "ids": [x["id"] for x in changed],
        "invalid_due": skipped_invalid,
    }
    if not dry_run and changed:
        _atomic_write_json(net_path, {**data, "memories": memories,
                                     "updated_at": now.strftime("%Y-%m-%d %H:%M:%S")})
    return result


def _main_backup(net_path: Path, backup_dir: Path, now: datetime) -> Path | None:
    if not net_path.exists():
        return None
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = now.strftime("%Y%m%d-%H%M%S")
    bp = backup_dir / ("记忆网络.bak-maint-%s.json" % stamp)
    n = 1
    while bp.exists():
        bp = backup_dir / ("记忆网络.bak-maint-%s-%d.json" % (stamp, n))
        n += 1
    shutil.copy2(net_path, bp)
    return bp


def apply_archive(net_path: Path, *, archive_path: Path | None = None, state_path: Path | None = None,
                  state_dir: Path | None = None, now: datetime | None = None,
                  trivia_days: int = DEFAULT_TRIVIA_DAYS,
                  daily_grace: int = DEFAULT_DAILY_GRACE_DAYS,
                  soft_cap: int = 0, dry_run: bool = True, allow_main: bool = False,
                  backup_dir: Path | None = None) -> dict:
    net_path = Path(net_path)
    if net_path.name == "记忆网络.json" and not allow_main:
        raise SystemExit("拒绝直接写主网络 记忆网络.json；请用工作副本")
    now = now or datetime.now()
    data = json.loads(net_path.read_text(encoding="utf-8"))
    memories = list(data.get("memories") or [])
    stats = load_heat_stats(state_path=state_path, state_dir=state_dir)
    keep, moved = [], []
    for m in memories:
        reason = classify(m, now, stats, trivia_days=trivia_days, daily_grace=daily_grace)
        if reason:
            moved.append({**m, "archive_reason": reason,
                          "archived_at": now.strftime("%Y-%m-%d %H:%M:%S"),
                          "archive_priority": archive_priority(m, stats, now)})
        else:
            keep.append(m)
    moved_mandatory = len(moved)

    moved_cap = 0
    if int(soft_cap or 0) > 0 and len(keep) > int(soft_cap):
        need = len(keep) - int(soft_cap)
        eligible = []
        for idx, m in enumerate(keep):
            kind = str(m.get("kind") or "")
            status = str(m.get("status") or "").strip().lower()
            if kind in ELIGIBLE_KINDS and status != "pending":
                eligible.append((archive_priority(m, stats, now), idx, m))
        eligible.sort(key=lambda x: (x[0], str(x[2].get("id") or "")))
        evict_idx = set()
        for pri, idx, m in eligible[:need]:
            moved.append({**m, "archive_reason": "soft_cap_low_priority",
                          "archived_at": now.strftime("%Y-%m-%d %H:%M:%S"),
                          "archive_priority": pri})
            evict_idx.add(idx)
            moved_cap += 1
        if evict_idx:
            keep = [m for i, m in enumerate(keep) if i not in evict_idx]

    result = {
        "net": str(net_path), "dry_run": dry_run, "now": now.strftime("%Y-%m-%d %H:%M:%S"),
        "before": len(memories), "after": len(keep),
        "moved": len(moved), "moved_mandatory": moved_mandatory, "moved_cap": moved_cap,
        "soft_cap": int(soft_cap or 0),
        "reasons": sorted({m["archive_reason"] for m in moved}),
        "ids": [m["id"] for m in moved],
    }
    if not dry_run and moved:
        if allow_main and net_path.name == "记忆网络.json" and net_path.exists():
            bp = _main_backup(net_path, Path(backup_dir) if backup_dir else (net_path.parent / "备份"), now)
            if bp:
                result["backup_path"] = str(bp)
        archive_path = Path(archive_path) if archive_path else net_path.with_name("记忆网络-archive.json")
        old_archive = {}
        if archive_path.exists():
            try:
                old_archive = json.loads(archive_path.read_text(encoding="utf-8"))
            except Exception:
                old_archive = {}
        archived = list(old_archive.get(ARCHIVE_KEY) or [])
        have_ids = {str(x.get("id") or "") for x in archived if isinstance(x, dict)}
        for m in moved:
            mid = str(m.get("id") or "")
            if mid and mid in have_ids:
                continue
            archived.append(m)
            if mid:
                have_ids.add(mid)
        _atomic_write_json(archive_path, {**old_archive, ARCHIVE_KEY: archived,
                                         "updated_at": now.strftime("%Y-%m-%d %H:%M:%S")})
        _atomic_write_json(net_path, {**data, "memories": keep,
                                     "updated_at": now.strftime("%Y-%m-%d %H:%M:%S")})
        result["archive_path"] = str(archive_path)
    return result


def rotate_backups(backup_dir: Path, *, keep_recent: int = DEFAULT_BACKUP_KEEP_RECENT,
                   keep_daily: int = DEFAULT_BACKUP_KEEP_DAILY, dry_run: bool = False) -> dict:
    """备份轮转：保留最新 keep_recent 个 + 更早文件中最近 keep_daily 个日期的每日代表。"""
    bd = Path(backup_dir)
    res = {"dir": str(bd), "before": 0, "kept": 0, "deleted": 0,
           "deleted_files": [], "dry_run": dry_run}
    if not bd.exists() or not bd.is_dir():
        return res
    # 只轮转自动生成的备份（auto/daily/maint）；手工/迁移备份（如 bak-v4迁移前）不动。
    files = []
    for pat in ("记忆网络.bak-auto-*.json", "记忆网络.bak-daily-*.json",
                "记忆网络.bak-maint-*.json", "记忆网络.bak-weekly-*.json",
                "记忆网络.bak-conflict-*.json", "记忆网络.bak-llm-*.json"):
        files.extend(p for p in bd.glob(pat) if p.is_file())
    def _stamp(p: Path):
        m = re.search(r"(?:auto|daily|maint|weekly|conflict|llm)-(\d{8})-(\d{6})", p.name)
        if m:
            try:
                return (datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S").timestamp(),
                        m.group(1))
            except Exception:
                pass
        try:
            st = p.stat()
            return st.st_mtime, datetime.fromtimestamp(st.st_mtime).strftime("%Y%m%d")
        except Exception:
            return 0.0, ""

    files.sort(key=lambda p: (_stamp(p)[0], p.name), reverse=True)
    res["before"] = len(files)
    keep_names = {p.name for p in files[:max(0, int(keep_recent))]}
    seen_days = set()
    for p in files:
        if p.name in keep_names:
            continue
        day = _stamp(p)[1]
        if not day or day in seen_days:
            continue
        if len(seen_days) >= max(0, int(keep_daily)):
            break
        seen_days.add(day)
        keep_names.add(p.name)
    deleted = [p for p in files if p.name not in keep_names]
    if not dry_run:
        for p in deleted:
            try:
                p.unlink()
            except Exception:
                pass
    res["kept"] = len(files) - len(deleted)
    res["deleted"] = len(deleted)
    res["deleted_files"] = [p.name for p in deleted]
    return res


def run_maintenance(net_path: Path, *, archive_path: Path | None = None,
                    state_path: Path | None = None, state_dir: Path | None = None,
                    backup_dir: Path | None = None,
                    soft_cap: int = DEFAULT_SOFT_CAP,
                    daily_grace: int = DEFAULT_DAILY_GRACE_DAYS,
                    trivia_days: int = DEFAULT_TRIVIA_DAYS,
                    keep_recent: int = DEFAULT_BACKUP_KEEP_RECENT,
                    keep_daily: int = DEFAULT_BACKUP_KEEP_DAILY,
                    dry_run: bool = False, now: datetime | None = None) -> dict:
    """主网维护入口：强制归档 + 软上限裁剪（带备份）+ 备份轮转。仅供后台维护调用。"""
    net_path = Path(net_path)
    bdir = Path(backup_dir) if backup_dir else (net_path.parent / "备份")
    apath = Path(archive_path) if archive_path else net_path.with_name("记忆网络-archive.json")
    res = apply_archive(
        net_path, archive_path=apath, state_path=state_path, state_dir=state_dir,
        now=now, trivia_days=trivia_days, daily_grace=daily_grace,
        soft_cap=soft_cap, dry_run=dry_run, allow_main=True, backup_dir=bdir,
    )
    res["backup_rotation"] = rotate_backups(
        bdir, keep_recent=keep_recent, keep_daily=keep_daily, dry_run=dry_run)
    return res


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--net", required=True)
    p.add_argument("--archive", default="")
    p.add_argument("--state", default="")
    p.add_argument("--state-dir", default="")
    p.add_argument("--backup-dir", default="")
    p.add_argument("--trivia-days", type=int, default=DEFAULT_TRIVIA_DAYS)
    p.add_argument("--daily-grace", type=int, default=DEFAULT_DAILY_GRACE_DAYS)
    p.add_argument("--soft-cap", type=int, default=0)
    p.add_argument("--keep-recent", type=int, default=DEFAULT_BACKUP_KEEP_RECENT)
    p.add_argument("--keep-daily", type=int, default=DEFAULT_BACKUP_KEEP_DAILY)
    p.add_argument("--maintenance", action="store_true",
                   help="主网维护入口（备份后归档 + 软上限 + 备份轮转）")
    p.add_argument("--settle-overdue", action="store_true",
                   help="只结算过期 pending（不改其他节点）；默认 dry-run")
    p.add_argument("--dry-run", action="store_true", help="显式 dry-run（默认也是 dry-run）")
    p.add_argument("--apply", action="store_true", help="实际写盘；缺省 dry-run")
    a = p.parse_args(argv)
    if a.maintenance:
        r = run_maintenance(
            Path(a.net), archive_path=Path(a.archive) if a.archive else None,
            state_path=Path(a.state) if a.state else None,
            state_dir=Path(a.state_dir) if a.state_dir else None,
            backup_dir=Path(a.backup_dir) if a.backup_dir else None,
            soft_cap=a.soft_cap or DEFAULT_SOFT_CAP, daily_grace=a.daily_grace,
            trivia_days=a.trivia_days, keep_recent=a.keep_recent, keep_daily=a.keep_daily,
            dry_run=not a.apply,
        )
    elif a.settle_overdue:
        r = settle_overdue_pending(Path(a.net), dry_run=not a.apply)
    else:
        r = apply_archive(
            Path(a.net), archive_path=Path(a.archive) if a.archive else None,
            state_path=Path(a.state) if a.state else None,
            state_dir=Path(a.state_dir) if a.state_dir else None,
            trivia_days=a.trivia_days, daily_grace=a.daily_grace,
            soft_cap=a.soft_cap, dry_run=not a.apply,
        )
    print(json.dumps(r, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())