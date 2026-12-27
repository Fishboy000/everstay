# -*- coding: utf-8 -*-
"""历史读取实测：桌面首屏 load_history(tail=80) 与手机端增量(tail=500)的真实成本。

零副作用：只读 jsonl。
跑法：python311\python.exe tools\_perf_history.py
"""
import json, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PARENT = ROOT.parent
sys.path.insert(0, str(PARENT / "api_brain"))

HIST = ROOT / "聊天记录"
USER_ID = 10000
FNAME = "10000.jsonl"

MS = lambda t0: (time.perf_counter() - t0) * 1000.0


def bench(fn, n=10):
    ts = []
    for _ in range(n):
        t = time.perf_counter()
        r = fn()
        ts.append(MS(t))
    ts.sort()
    return {"min": round(ts[0], 2), "med": round(ts[len(ts) // 2], 2), "max": round(ts[-1], 2)}


def main():
    rep = {"file": str(HIST / FNAME), "bytes": (HIST / FNAME).stat().st_size}
    try:
        import history
    except Exception as e:
        print(json.dumps({"err": "import history 失败: %r" % e}, ensure_ascii=False))
        return

    # 桌面首屏：_heartbeat → load_history(80) → load_history_tail(tail=160)
    def desk():
        return history.load_history_tail(USER_ID, None, HIST, 160, fname=FNAME, mode=None)

    rep["desktop_tail160"] = bench(desk, 10)
    rep["desktop_rows"] = len(desk())

    # 手机端增量：_load_history(tail=500) → n=max(500*2,1000)=1000
    def mobile():
        return history.load_history_tail(USER_ID, None, HIST, 1000, fname=FNAME, mode=None)

    rep["mobile_tail1000"] = bench(mobile, 10)
    rep["mobile_rows"] = len(mobile())

    # 冷读（丢弃 OS 缓存不可行，这里测"首次"与"之后"的差）
    first = []
    for _ in range(3):
        t = time.perf_counter()
        history.load_history_tail(USER_ID, None, HIST, 1000, fname=FNAME, mode=None)
        first.append(round(MS(t), 2))
    rep["mobile_repeat"] = first

    print(json.dumps(rep, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
