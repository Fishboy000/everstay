# -*- coding: utf-8 -*-
"""一次性:把 9 月流水档改名成按月命名（QQ聊天记录.md → QQ聊天记录-202609.md）。

为什么需要停 brain：
  改名后，正在运行的 brain（旧代码）会在原路径找不到文件而静默跳过存档 → 丢档。
  所以本脚本先自查 brain 进程，还在跑就拒绝执行。

不改名也行：新代码已支持自动分档（当月档不存在时看基名档最后分节日期，
  是历史月份就自动新建当月档）。改名只是让 9 月档也纳入统一命名。
"""
import subprocess
import sys
from pathlib import Path

def _find_root():
    """向上找项目根：以 api_brain/brain.py 为标记。⛔ 不许写 parents[N]（目录深度会变）。"""
    here = Path(__file__).resolve().parent
    for p in [here, *here.parents]:
        if (p / "api_brain" / "brain.py").exists():
            return p
    return here.parent


MEM = _find_root() / "api_brain" / "memories"
SRC = MEM / "QQ聊天记录.md"
DST = MEM / "QQ聊天记录-202609.md"


def brain_running() -> int:
    """返回带 brain.py 的 python 进程数。"""
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "@(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | "
             "Where-Object { $_.Name -like 'python*' -and $_.CommandLine -like '*brain.py*' }).Count"],
            capture_output=True, text=True, timeout=20)
        out = (r.stdout or "").strip()
        return int(out) if out.isdigit() else 0
    except Exception as e:
        print("[警告] 进程检测失败:", e)
        return -1


def main() -> int:
    if DST.exists():
        print("[跳过] 目标文件已存在:", DST.name)
        return 0
    if not SRC.exists():
        print("[跳过] 源文件不存在（可能已经改过名）")
        return 0

    n = brain_running()
    print("检测到 brain.py 进程数:", n)
    if n != 0:
        print("[中止] brain 还在跑 —— 先停 brain 再改名，否则会丢档。")
        print("       正常路径：双击 stop_sim.bat，再跑本脚本，最后 start_sim.bat。")
        return 2

    size = SRC.stat().st_size
    SRC.rename(DST)
    print("[完成]", SRC.name, "→", DST.name, f"({size} 字节)")
    print("       9 月档已统一命名；10 月起代码会自动新建 QQ聊天记录-YYYYMM.md。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
