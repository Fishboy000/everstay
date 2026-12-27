# -*- coding: utf-8 -*-
"""xlib.jobs —— 任务存活体检：每次刷新任务记一行结果，供体检与人可见的终点使用。

2026-10-18 从 `brain.py` 拆出（brain 拆分 · 批次 4，交办单授权"一并下沉到 xlib"）。
为什么单独成模块：`MemoryKeeper` 的 4 处 `job_record(...)` 与 3 处 `JOBS_HEALTH_FILE`
跨域使用，留在 brain 会让 `memory_keeper.py` 反向 import brain（成环）；这 28 行没有别的依赖。

`source_rows == 0` 一律视为失败 —— 禁止"静默 return False"（印象卡 61 次全败、
暂存区停更 3 天，都是静默造成的）。

⚠️ brain.py 用 `from xlib.jobs import ...` 重新导出；impression_card / timeliness 只在自己的
   docstring 里提到它，不 import，无需改。
"""
import json
from datetime import datetime

from xlib.common import log
from state_frame import STATE_FRAME_DIR


JOBS_HEALTH_FILE = STATE_FRAME_DIR / "jobs_health.jsonl"

def _ts_epoch(ts):
    try:
        return datetime.fromisoformat(str(ts)).timestamp()
    except Exception:
        return 0.0

def job_record(job, attempted=True, source_rows=None, wrote=None, skip_reason=""):
    """存活体检（2026-10-04）：每次刷新任务写一行结果，供体检与人可见的终点使用。

    `source_rows == 0` 一律视为失败 —— 禁止"静默 return False"（本项目历史上
    印象卡 61 次大总结全败、暂存区停更 3 天，都是静默造成的）。
    任何异常吞掉：体检本身绝不允许影响主链路。
    """
    try:
        rec = {"ts": datetime.now().isoformat(timespec="seconds"), "job": str(job),
               "attempted": bool(attempted),
               "source_rows": (None if source_rows is None else int(source_rows)),
               "wrote": (None if wrote is None else bool(wrote)),
               "skip_reason": str(skip_reason or "")}
        STATE_FRAME_DIR.mkdir(parents=True, exist_ok=True)
        with open(JOBS_HEALTH_FILE, "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        log.warning("[job_record] 静默异常（原 except: pass）", exc_info=True)
