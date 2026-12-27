# -*- coding: utf-8 -*-
"""记忆网络 trace 统计脚本（纯观测：只读不写、不调 API）。

用法（在 api_brain 目录下运行）：
    python trace_report.py <uid> [--limit 50]

读 `xlib.paths.STATE_DIR` 下的 `network_trace_<uid>.jsonl`，输出四项汇总：
    1. 总轮数 / 命中轮数 / 纯零命中轮数
    2. 注入条数分布（picked 长度 -> 轮数）
    3. missed 榜（命中但没注入的条目 -> 次数，漏召排查入口）
    4. 最近 N 轮明细（at / picked / missed）

读不到文件或文件为空 → 打印一行提示后正常退出（不报 traceback）。
"""
import argparse
import json
import sys
from collections import Counter
from pathlib import Path

try:
    from xlib.paths import STATE_DIR
except Exception:  # noqa: BLE001 —— 独立跑时兜底到本目录
    STATE_DIR = Path(__file__).resolve().parent / "memories"


def _load(uid):
    p = Path(STATE_DIR) / f"network_trace_{uid}.jsonl"
    if not p.exists():
        return None, []
    rows = []
    for ln in p.read_text(encoding="utf-8").splitlines():
        ln = ln.strip()
        if not ln:
            continue
        try:
            rows.append(json.loads(ln))
        except json.JSONDecodeError:
            continue
    return p, rows


def main():
    ap = argparse.ArgumentParser(description="记忆网络 trace 统计")
    ap.add_argument("uid")
    ap.add_argument("--limit", type=int, default=50)
    args = ap.parse_args()

    p, rows = _load(args.uid)
    if p is None:
        print(f"找不到 {STATE_DIR / ('network_trace_' + args.uid + '.jsonl')}")
        sys.exit(0)
    if not rows:
        print(f"{p} 为空或无有效行")
        sys.exit(0)

    total = len(rows)
    hit_rounds = sum(1 for r in rows if r.get("hit"))
    zero_rounds = sum(1 for r in rows if not r.get("hit"))
    dist = Counter(len(r.get("picked") or []) for r in rows)
    missed = Counter()
    for r in rows:
        for mid in (r.get("missed") or []):
            missed[mid] += 1

    print("== 记忆网络 trace 汇总 ==")
    print(f"总轮数 {total} / 命中轮 {hit_rounds} / 纯零命中轮 {zero_rounds}")
    print("注入条数分布（picked 长度 -> 轮数）：",
          "  ".join(f"{k}:{v}" for k, v in sorted(dist.items())))
    if missed:
        print("missed 榜（命中但没注入，次数）：")
        for mid, c in missed.most_common(20):
            print(f"  {mid}  x{c}")
    else:
        print("missed 榜：无")
    print(f"最近 {args.limit} 轮明细：")
    for r in rows[-args.limit:]:
        print(f"  {r.get('at')} picked={r.get('picked')} missed={r.get('missed')}")


if __name__ == "__main__":
    main()
