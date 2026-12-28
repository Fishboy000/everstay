# -*- coding: utf-8 -*-
"""临时副本测试：全新克隆（没有 NapCat/ 目录）时，官方小号桥与启停器会自动建目录，不再 FileNotFoundError。"""
import importlib.util, logging, shutil, sys, tempfile, types
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]


def _load(name, path, extra_sys_path=None):
    if extra_sys_path:
        sys.path.insert(0, str(extra_sys_path))
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def main():
    tmp = Path(tempfile.mkdtemp(prefix="qq_bridge_dir_"))
    try:
        # 搭一个最小项目骨架：只放 qq_bridge_v2.py / _shared_serialize.py 和定位用的 brain.py 标记
        (tmp / "api_brain").mkdir()
        (tmp / "api_brain" / "brain.py").write_text("# marker\n", encoding="utf-8")
        (tmp / "companion-ui" / "runtime" / "qqbot").mkdir(parents=True)
        shutil.copy2(SRC / "companion-ui" / "_shared_serialize.py", tmp / "companion-ui" / "_shared_serialize.py")
        shutil.copy2(SRC / "companion-ui" / "runtime" / "qqbot" / "qq_bridge_v2.py",
                     tmp / "companion-ui" / "runtime" / "qqbot" / "qq_bridge_v2.py")
        assert not (tmp / "NapCat").exists(), "前提：临时项目一开始没有 NapCat/"

        # 桌面核心 venv 没有 requests / websockets：给桥的 import 打桩（只需要它 import 通过，不联网）
        def _stub(name, **attrs):
            m = types.ModuleType(name)
            for k, v in attrs.items():
                setattr(m, k, v)
            sys.modules[name] = m
            return m

        ws = _stub("websockets")
        ws_exc = _stub("websockets.exceptions")
        ws.exceptions = ws_exc
        sys.modules["websockets"].exceptions = ws_exc
        _stub("requests")
        _stub("urllib3", disable_warnings=lambda *a, **k: None)

        # ① qq_bridge_v2 import 时自动建 NapCat/ 与 bridge.log（原问题是 logging.FileHandler 直接抛）
        mod = _load("qq_bridge_v2_test", tmp / "companion-ui" / "runtime" / "qqbot" / "qq_bridge_v2.py",
                    extra_sys_path=tmp / "companion-ui")
        assert Path(mod.RUNTIME_DIR).resolve() == (tmp / "NapCat").resolve(), mod.RUNTIME_DIR
        assert (tmp / "NapCat").is_dir(), "import 后应自动建出 NapCat/"
        assert (tmp / "NapCat" / "bridge.log").exists(), "bridge.log 应已创建"
        print("[1] qq_bridge_v2 import 自动建 NapCat/ + bridge.log OK")

        # ② start_bot_chain.start_bridge 在真起桥前会自己 mkdir 并打开 bridge_direct.log
        for h in logging.root.handlers[:]:       # 关掉 FileHandler，释放 bridge.log 句柄（Windows 文件锁）
            try:
                h.close()
            except Exception:
                pass
            logging.root.removeHandler(h)
        shutil.rmtree(tmp / "NapCat")
        assert not (tmp / "NapCat").exists()
        shutil.copy2(SRC / "companion-ui" / "runtime" / "stop_lane.py", tmp / "companion-ui" / "runtime" / "stop_lane.py")
        shutil.copy2(SRC / "companion-ui" / "runtime" / "start_bot_chain.py",
                     tmp / "companion-ui" / "runtime" / "start_bot_chain.py")
        sb = _load("start_bot_chain_test", tmp / "companion-ui" / "runtime" / "start_bot_chain.py",
                   extra_sys_path=tmp / "companion-ui" / "runtime")
        assert Path(sb.L.NAP).resolve() == (tmp / "NapCat").resolve(), sb.L.NAP
        sb.L.lane_pids = lambda lane: []          # 不依赖本机进程表
        spawned = []
        orig_popen = sb.subprocess.Popen
        sb.subprocess.Popen = lambda *a, **k: spawned.append((a, k)) or types.SimpleNamespace(pid=1)
        try:
            ok = sb.start_bridge(dry=False)
        finally:
            sb.subprocess.Popen = orig_popen
        assert ok is True and spawned, (ok, spawned)
        assert (tmp / "NapCat").is_dir() and (tmp / "NapCat" / "bridge_direct.log").exists()
        print("[2] start_bot_chain.start_bridge 自动建 NapCat/ + bridge_direct.log OK")
        print("ALL_QQ_BRIDGE_DIR_TESTS_PASSED")
    finally:
        for h in logging.root.handlers[:]:
            try:
                h.close()
            except Exception:
                pass
            logging.root.removeHandler(h)
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
