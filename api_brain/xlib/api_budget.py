# -*- coding: utf-8 -*-
"""api_budget —— 施工期真 API 调用预算 + 日志。

每次调用写一行 JSONL：用途 / 条数 / 成败 / 耗时 / HTTP 尝试次数。
预算按真实 HTTP 尝试数累计（call_api 内部可能重试）；超过 400 次由调用方停止依赖步骤。
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from xlib.llm import call_api


DEFAULT_LOG = Path(__file__).resolve().parents[1] / "logs" / "api-calls.jsonl"
MAX_CALLS = 400  # 预算上限：真实 HTTP 尝试数


class BudgetExceeded(RuntimeError):
    pass


class ApiBudget:
    def __init__(self, log_path: str | Path | None = None, max_calls: int = MAX_CALLS):
        self.path = Path(log_path or DEFAULT_LOG)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.max_calls = int(max_calls)
        self.used = self._read_used()

    def _read_used(self) -> int:
        used = 0
        if self.path.exists():
            for line in self.path.read_text(encoding="utf-8", errors="ignore").splitlines():
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                try:
                    used += int(rec.get("http_attempts") or 0)
                except Exception:
                    continue
        return used

    def remaining(self) -> int:
        return max(0, self.max_calls - self.used)

    def call(self, provider, messages, temperature, max_tokens,
             purpose: str, item_count: int = 0, json_mode=None, thinking=None):
        """包一层 call_api；超预算抛 BudgetExceeded。"""
        if self.used >= self.max_calls:
            raise BudgetExceeded(f"API 预算已用尽：{self.used}/{self.max_calls}")
        attempts = []
        t0 = time.time()
        rec = {
            "at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "purpose": str(purpose),
            "item_count": int(item_count),
            "max_tokens": int(max_tokens),
            "ok": False,
            "elapsed_ms": 0,
            "http_attempts": 0,
        }
        try:
            raw = call_api(provider, messages, temperature, max_tokens,
                           json_mode=json_mode, thinking=thinking,
                           attempts_out=attempts)
            rec["ok"] = True
            return raw
        except Exception as e:
            rec["error"] = type(e).__name__ + ": " + str(e)[:180]
            raise
        finally:
            rec["http_attempts"] = max(1, int(attempts[-1] if attempts else 1))
            rec["elapsed_ms"] = int((time.time() - t0) * 1000)
            self.used += rec["http_attempts"]
            rec["used_total"] = self.used
            with self.path.open("a", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")


__all__ = ["ApiBudget", "BudgetExceeded", "DEFAULT_LOG", "MAX_CALLS"]
