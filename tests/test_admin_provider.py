# -*- coding: utf-8 -*-
"""测试：管理台模型配置 —— 主模型与辅助模型独立配置（providers/aux.json + brain_config.aux_provider）。"""
import importlib.util
import json
import shutil
import sys
import tempfile
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]


def _load_mod(tmp):
    path = tmp / "api_brain" / "admin_config_api.py"
    spec = importlib.util.spec_from_file_location("tmp_admin_config_api", str(path))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def main():
    tmp = Path(tempfile.mkdtemp(prefix="admin_provider_"))
    try:
        shutil.copytree(SRC / "api_brain", tmp / "api_brain",
                        ignore=shutil.ignore_patterns("__pycache__", "*.log", "brain.log*"))
        (tmp / "api_brain" / "brain_config.json").unlink(missing_ok=True)
        (tmp / "api_brain" / "providers" / "aux.json").unlink(missing_ok=True)
        m = _load_mod(tmp)

        # 1. 初始：辅助默认跟随主服务；提供方列表不含 aux
        cfg = m.get_config()
        assert cfg["ok"] and cfg["aux"]["mode"] == "follow", cfg.get("aux")
        names = [p["name"] for p in cfg["providers"]]
        assert "aux" not in names and "deepseek" in names and "custom" in names, names
        print("[1] 初始状态：辅助跟随主服务，提供方列表干净 OK")

        # 2. 独立辅助模型：另一家提供方 + 不同模型 + 独立 Key
        r = m.handle_post("/api/admin/save/aux", {
            "mode": "custom", "preset": "dashscope",
            "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "model": "qwen-max", "api_key": "sk-aux-test-1"})
        assert r and r.get("ok"), r
        auxp = tmp / "api_brain" / "providers" / "aux.json"
        aux = json.loads(auxp.read_text(encoding="utf-8"))
        assert aux["name"] == "aux" and aux["preset"] == "dashscope"
        assert aux["model"] == "qwen-max" and aux["api_key"] == "sk-aux-test-1"
        bcfg = json.loads((tmp / "api_brain" / "brain_config.json").read_text(encoding="utf-8"))
        assert bcfg["aux_provider"] == "aux"
        cfg2 = m.get_config()
        assert cfg2["aux"]["mode"] == "custom" and cfg2["aux"]["preset"] == "dashscope"
        assert cfg2["aux"]["model"] == "qwen-max" and cfg2["aux"]["api_key_set"] is True
        assert "aux" not in [p["name"] for p in cfg2["providers"]]
        print("[2] 独立辅助模型 dashscope/qwen-max/独立 Key → aux.json + aux_provider=aux OK")

        # 3. 改主模型（设为主服务 + 换 Key）不会清掉或覆盖辅助模型
        r = m.handle_post("/api/admin/save/provider", {
            "name": "deepseek", "base_url": "https://api.deepseek.com/v1",
            "model": "deepseek-chat", "temperature": "1", "max_tokens": "800",
            "api_key": "sk-main-test-2", "set_active": True})
        assert r and r.get("ok"), r
        bcfg = json.loads((tmp / "api_brain" / "brain_config.json").read_text(encoding="utf-8"))
        assert bcfg["provider"] == "deepseek" and bcfg["aux_provider"] == "aux", bcfg
        aux_after = json.loads(auxp.read_text(encoding="utf-8"))
        assert aux_after["api_key"] == "sk-aux-test-1" and aux_after["model"] == "qwen-max"
        print("[3] 保存主模型不影响独立辅助模型 OK")

        # 4. 同提供方换模型，Key 留空保留原 Key
        r = m.handle_post("/api/admin/save/aux", {
            "mode": "custom", "preset": "dashscope", "base_url": "", "model": "qwen-plus", "api_key": ""})
        assert r and r.get("ok"), r
        aux_after = json.loads(auxp.read_text(encoding="utf-8"))
        assert aux_after["model"] == "qwen-plus" and aux_after["api_key"] == "sk-aux-test-1", aux_after
        print("[4] 辅助换模型、Key 留空不改 → 保留原 Key OK")

        # 5. 校验：自定义缺 Base URL / 缺 Key / 非法 URL / 未知提供方
        rb = m.handle_post("/api/admin/save/aux", {"mode": "custom", "preset": "custom", "base_url": "", "model": "x", "api_key": ""})
        assert rb and rb["ok"] is False and "Base URL" in rb["error"], rb
        rb = m.handle_post("/api/admin/save/aux", {"mode": "custom", "preset": "custom", "base_url": "https://api.example.com/v1", "model": "x", "api_key": ""})
        assert rb and rb["ok"] is False and "API Key" in rb["error"], rb
        rb = m.handle_post("/api/admin/save/aux", {"mode": "custom", "preset": "custom", "base_url": "ftp://x", "model": "x", "api_key": ""})
        assert rb and rb["ok"] is False and "http" in rb["error"], rb
        rb = m.handle_post("/api/admin/save/aux", {"mode": "custom", "preset": "no_such", "base_url": "", "model": "x", "api_key": ""})
        assert rb and rb["ok"] is False and "未知" in rb["error"], rb
        print("[5] 辅助模型校验与错误提示 OK")

        # 6. 自定义辅助接口（本地免 Key）
        r = m.handle_post("/api/admin/save/aux", {
            "mode": "custom", "preset": "custom", "base_url": "http://127.0.0.1:11434/v1",
            "model": "qwen2.5:7b", "api_key": ""})
        assert r and r.get("ok"), r
        aux3 = json.loads(auxp.read_text(encoding="utf-8"))
        assert aux3["preset"] == "custom" and aux3["api_key_env"] == ""
        assert aux3["base_url"] == "http://127.0.0.1:11434/v1" and aux3["model"] == "qwen2.5:7b"
        print("[6] 自定义辅助接口（本地免 Key）OK")

        # 7. 切回跟随主服务
        r = m.handle_post("/api/admin/save/aux", {"mode": "follow"})
        assert r and r.get("ok"), r
        bcfg = json.loads((tmp / "api_brain" / "brain_config.json").read_text(encoding="utf-8"))
        assert "aux_provider" not in bcfg, bcfg.get("aux_provider")
        assert m.get_config()["aux"]["mode"] == "follow"
        print("[7] 切回跟随主服务 → 清 aux_provider，aux.json 保留可复用 OK")

        # 8. 主模型接口拒绝把 aux 当主服务
        rb = m.handle_post("/api/admin/save/provider", {"name": "aux", "model": "x"})
        assert rb and rb["ok"] is False, rb
        print("[8] 主模型接口拒绝 aux 名称 OK")

        print("ALL_ADMIN_PROVIDER_TESTS_PASSED")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()