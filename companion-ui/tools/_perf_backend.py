# -*- coding: utf-8 -*-
"""后端实测：PowerShell 进程枚举 / JSON 读写盘 / Python 导入开销。

零副作用：不启动应用、不 import 会跑主流程的模块；写盘只写 %TEMP%。
跑法：python311\python.exe tools\_perf_backend.py
"""
import json, os, subprocess, tempfile, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = ROOT.parent / "python311" / "python.exe"
BRAIN_CFG = ROOT.parent / "api_brain" / "brain_config.json"
UI_STATE = ROOT / ".ui_state.json"

MS = lambda t0: (time.perf_counter() - t0) * 1000.0


def bench(fn, n=5):
    ts = []
    for _ in range(n):
        t = time.perf_counter()
        fn()
        ts.append(MS(t))
    ts.sort()
    return {"min": round(ts[0], 2), "med": round(ts[len(ts) // 2], 2), "max": round(ts[-1], 2)}


# ---- 与 sim_chat_web.pyw:483 atomic_write_text 同构（写临时 + os.replace） ----
def atomic_write_text(path, content, encoding="utf-8"):
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding=encoding, newline="") as f:
        f.write(content)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def ps_enum():
    """与 _query_qq_procs 完全同一条 PowerShell（sim_chat_web.pyw:1556-1560）"""
    ps = ("Get-CimInstance Win32_Process -ErrorAction SilentlyContinue "
          "| ForEach-Object { $_.Name + '|' + $_.CommandLine }")
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                       capture_output=True, timeout=30,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return r.stdout


def import_cost(mod):
    t = time.perf_counter()
    r = subprocess.run([str(PY), "-c", "import %s" % mod], capture_output=True, timeout=120)
    return {"module": mod, "ms": round(MS(t), 1), "ok": r.returncode == 0}


def main():
    rep = {}

    # 1) PowerShell 全进程枚举（QQ 面板 5s 一次的真实成本）
    rep["ps_enum"] = bench(ps_enum, 5)
    out = ps_enum()
    rep["ps_enum"]["lines"] = len(out.splitlines())

    # 2) 原子写盘（set_ui_mode 每 30s 一次）
    tmpdir = Path(tempfile.mkdtemp(prefix="_perf_w_"))
    target = tmpdir / ".ui_state.json"
    payload = json.dumps({"mode": "sim_face", "updated_at": "2026-12-01T16:00:00", "writer": "pc"},
                         ensure_ascii=False)
    rep["atomic_write"] = bench(lambda: atomic_write_text(target, payload), 50)

    # 3) 读配置解析（_ui_state_path / _read_ui_state_mode 每次都要跑）
    if BRAIN_CFG.exists():
        rep["brain_cfg"] = {"path": str(BRAIN_CFG), "bytes": BRAIN_CFG.stat().st_size}
        rep["brain_cfg"]["read_parse"] = bench(
            lambda: json.loads(BRAIN_CFG.read_text(encoding="utf-8-sig")), 50)
    else:
        rep["brain_cfg"] = {"err": "not found"}

    # 4) 读 .ui_state.json（status_loop 每 3s 一次）
    if UI_STATE.exists():
        rep["ui_state"] = {"bytes": UI_STATE.stat().st_size}
        rep["ui_state"]["read_parse"] = bench(
            lambda: json.loads(UI_STATE.read_text(encoding="utf-8-sig")), 50)
        # 与 _read_ui_state_mode 同构：既读配置又读状态
        def full_path():
            cfg = json.loads(BRAIN_CFG.read_text(encoding="utf-8-sig")) if BRAIN_CFG.exists() else {}
            bd = str(cfg.get("bridge_dir") or "").strip()
            p = Path(bd) / ".ui_state.json" if bd else UI_STATE
            if p.exists():
                json.loads(p.read_text(encoding="utf-8-sig"))
        rep["ui_state"]["full_read_ui_state_mode"] = bench(full_path, 50)
    else:
        rep["ui_state"] = {"err": "not found"}

    # 5) 导入开销（冷启动 Python 侧的一部分）
    rep["imports"] = [import_cost(m) for m in ("webview", "json", "threading")]

    # 6) 静态体积：Python 侧首屏要 import 的自有模块
    rep["self_modules"] = []
    for p in sorted(ROOT.glob("*.py*")):
        if p.suffix in (".pyw", ".py") and ".bak" not in p.name:
            rep["self_modules"].append({"f": p.name, "kb": round(p.stat().st_size / 1024, 1)})

    try:
        import shutil
        shutil.rmtree(tmpdir, ignore_errors=True)
    except Exception:
        pass

    print(json.dumps(rep, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
