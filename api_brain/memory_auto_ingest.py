# -*- coding: utf-8 -*-
"""自动入网运行器（P0，2026-12-06）

把「原始事件池 → 记忆网络」接进 MemoryKeeper 后台，但不在 import 时自动跑：
- 首次启用先记 baseline，不回头吞旧池；
- 只处理 baseline 之后的新事件；
- 先写临时工作副本，校验通过才备份并原子替换主网络；
- 调用失败/预算不足/写盘失败一律不推进，池子和主网络保持原样。
"""
from __future__ import annotations

import json
import shutil
from datetime import datetime
from pathlib import Path

from memory_ingest import load_events, run_ingest
from xlib.chain_events import EVENTS_FILE, sync_from_net
from xlib.clock import local_now
from xlib.xio import _atomic_write_json


class AutoIngest:
    def __init__(self, main_net: Path, pool: Path, work_net: Path | None = None,
                 archive_dir: Path | None = None, backup_dir: Path | None = None,
                 status_path: Path | None = None, *, call_fn=None, budget=None,
                 apply=True, min_events=2, max_age_hours=2.0,
                 min_interval_seconds=600, cap=30, size=10,
                 min_source_coverage=0.8, baseline_on_first=True, log=print,
                 chain_events_path: Path | None = None, daily_quota=0):
        self.main_net = Path(main_net)
        self.pool = Path(pool)
        self.work_net = Path(work_net or (self.main_net.parent / "记忆网络_auto_work.json"))
        self.archive_dir = Path(archive_dir or (self.pool.parent / "原始事件-归档"))
        self.backup_dir = Path(backup_dir or (self.main_net.parent / "备份"))
        self.status_path = Path(status_path or (self.main_net.parent / "auto_ingest_status.json"))
        self.chain_events_path = Path(chain_events_path or EVENTS_FILE)
        self.chain_archive_path = self.chain_events_path.with_name(
            self.chain_events_path.stem + "_archive.json")
        self.call_fn = call_fn
        self.budget = budget
        self.apply = bool(apply)
        self.min_events = max(1, int(min_events))
        self.max_age_hours = float(max_age_hours)
        self.min_interval_seconds = max(0, int(min_interval_seconds))
        self.cap = max(1, int(cap))
        self.size = max(1, int(size))
        self.min_source_coverage = float(min_source_coverage)
        self.baseline_on_first = bool(baseline_on_first)
        self.daily_quota = max(0, int(daily_quota or 0))
        self.log = log
        self._last = None

    def _load_status(self) -> dict:
        try:
            if self.status_path.exists():
                data = json.loads(self.status_path.read_text(encoding="utf-8"))
                return data if isinstance(data, dict) else {}
        except Exception:
            return {}
        return {}

    def _save_status(self, data: dict):
        self.status_path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_json(self.status_path, data)

    def _seed_work(self):
        """首次/主网络更新后，用主网络做工作副本；已有失败候选保留。"""
        try:
            need = (not self.work_net.exists()
                    or (self.main_net.exists()
                        and self.main_net.stat().st_mtime > self.work_net.stat().st_mtime))
        except Exception:
            need = not self.work_net.exists()
        if need:
            self.work_net.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(self.main_net, self.work_net)

    def _promote(self) -> bool:
        if not self.work_net.exists():
            return False
        try:
            data = json.loads(self.work_net.read_text(encoding="utf-8"))
            if not isinstance(data.get("memories"), list):
                return False
            self.backup_dir.mkdir(parents=True, exist_ok=True)
            stamp = local_now().strftime("%Y%m%d-%H%M%S")
            backup = self.backup_dir / ("记忆网络.bak-auto-%s.json" % stamp)
            if self.main_net.exists():
                shutil.copy2(self.main_net, backup)
            _atomic_write_json(self.main_net, data)
            return True
        except Exception as e:
            self.log("[自动入网] 提升主网络失败: %s" % e)
            return False

    def tick(self, force=False, now=None) -> dict:
        now = now or local_now()
        events = load_events(self.pool)
        status = self._load_status()

        # 第一次启用：把当前池子当基线，避免一开开关就把历史池全吞一遍。
        if not status and self.baseline_on_first:
            status = {
                "initialized_at": now.strftime("%Y-%m-%d %H:%M:%S"),
                "baseline_event_ids": sorted(e["event_id"] for e in events),
                "baseline_count": len(events),
                "last_attempt_ts": 0.0,
            }
            self._save_status(status)
            return {"trigger": "baseline_init", "skipped": True, "events": len(events)}

        baseline = set(status.get("baseline_event_ids") or [])
        fresh = [e for e in events if e["event_id"] not in baseline]
        if not fresh:
            return {"trigger": "no_new_events", "skipped": True, "events": len(events)}

        if not force:
            oldest = min(e["dt"] for e in fresh)
            age_h = (now - oldest).total_seconds() / 3600.0
            last = float(status.get("last_attempt_ts") or 0.0)
            if len(fresh) < self.min_events and age_h < self.max_age_hours:
                return {"trigger": "wait_count_or_age", "skipped": True,
                        "fresh": len(fresh), "age_hours": round(age_h, 2)}
            if last and (now.timestamp() - last) < self.min_interval_seconds:
                return {"trigger": "interval", "skipped": True, "fresh": len(fresh)}

        if self.call_fn is None:
            return {"trigger": "no_call_fn", "skipped": True, "fresh": len(fresh)}
        if not self.main_net.exists():
            return {"trigger": "no_main_net", "skipped": True, "fresh": len(fresh)}

        status["last_attempt_ts"] = now.timestamp()
        status["last_attempt_at"] = now.strftime("%Y-%m-%d %H:%M:%S")
        self._save_status(status)

        self._seed_work()
        stats = run_ingest(
            self.pool, self.work_net, self.archive_dir,
            call_fn=self.call_fn, budget=self.budget, force=True, dry_run=False,
            now=now, cap=self.cap, size=self.size, daily_quota=self.daily_quota,
            log=lambda *_a, **_k: None,
        )
        promoted = False
        error = ""
        chain_synced = []
        chain_error = ""
        if self.apply and not stats.get("skipped") and not stats.get("write_error") \
                and not stats.get("updates_error"):
            if stats.get("slices_ok", 0) > 0 and (stats.get("nodes", 0) > 0
                                                  or stats.get("duplicates", 0) > 0
                                                  or stats.get("habit_folded", 0) > 0):
                if float(stats.get("source_coverage", 0.0)) >= self.min_source_coverage:
                    promoted = self._promote()
                else:
                    error = "source_coverage 低于阈值: %s" % stats.get("source_coverage")
            else:
                error = "没有可提升的新节点/合并"
        elif stats.get("write_error"):
            error = str(stats.get("write_error"))
        elif stats.get("updates_error"):
            error = "pending 更新非法: %s" % stats.get("updates_error")

        if promoted:
            try:
                chain_synced = sync_from_net(
                    self.main_net, self.chain_events_path,
                    archive_path=self.chain_archive_path)
            except Exception as e:
                chain_error = str(e)
                self.log("[自动入网] 链条同步失败（主网络已提升）: %s" % e)

        status.update({
            "last_trigger": stats.get("trigger"),
            "last_stats": stats,
            "last_promoted": promoted,
            "last_error": error,
            "last_chain_synced": chain_synced,
            "last_chain_error": chain_error,
        })
        self._save_status(status)
        self.log("[自动入网] %s：fresh=%d nodes=%d dup=%d promoted=%s chain=%d error=%s"
                 % (stats.get("trigger"), len(fresh), stats.get("nodes", 0),
                    stats.get("duplicates", 0), promoted, len(chain_synced), error or "-"))
        return {"trigger": stats.get("trigger"), "skipped": bool(stats.get("skipped")),
                "fresh": len(fresh), "stats": stats, "promoted": promoted, "error": error,
                "chain_synced": chain_synced, "chain_error": chain_error}
