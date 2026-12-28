# -*- coding: utf-8 -*-
"""运行 tests/ 下全部回归测试（每个测试都在临时副本里跑，不会动当前目录的设定/数据）。

用法（在仓库根目录）：
    .venv\\Scripts\\python.exe tests\\run_all.py
"""
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


def main():
    tests = sorted(p for p in HERE.glob("test_*.py") if p.name != Path(__file__).name)
    if not tests:
        print("tests/ 下没有测试文件")
        return 1
    env = dict(os.environ)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUTF8", "1")
    failed = []
    for p in tests:
        t0 = time.time()
        r = subprocess.run([sys.executable, str(p)], cwd=str(ROOT), capture_output=True, env=env, timeout=180)
        out = (r.stdout or b"").decode("utf-8", "replace")
        err = (r.stderr or b"").decode("utf-8", "replace")
        tail = [ln for ln in (out + "\n" + err).splitlines() if ln.strip()]
        last = tail[-1] if tail else ""
        ok = (r.returncode == 0)
        print(("[PASS] " if ok else "[FAIL] ") + p.name + f"  ({time.time() - t0:.1f}s)  " + last[:90])
        if not ok:
            failed.append(p.name)
            print((out + "\n" + err)[-1200:])
    print()
    print(f"共 {len(tests)} 套：通过 {len(tests) - len(failed)}，失败 {len(failed)}")
    if failed:
        print("失败：" + ", ".join(failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())