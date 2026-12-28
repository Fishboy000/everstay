# -*- coding: utf-8 -*-
"""测试：后台记忆独立辅助模型（提供方 + 模型名 + Key + Base URL → providers/aux.json + brain_config.aux_provider）"""
import json, shutil, sys, tempfile
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]


def main():
    tmp = Path(tempfile.mkdtemp(prefix="setup_aux_"))
    try:
        shutil.copy2(SRC / "setup.py", tmp / "setup.py")
        shutil.copytree(SRC / "api_brain", tmp / "api_brain", ignore=shutil.ignore_patterns("__pycache__"))
        for f in ("brain_config.json", "instance_lexicon.json", "world.json"):
            fp = tmp / "api_brain" / f
            if fp.exists(): fp.unlink()
        auxp = tmp / "api_brain" / "providers" / "aux.json"
        if auxp.exists(): auxp.unlink()
        sys.path.insert(0, str(tmp))
        import setup as s
        assert Path(s.__file__).resolve().parent == tmp.resolve()

        # ---- 1. 独立提供方（dashscope）不同模型 + 独立 Key ----
        ans = {"provider": "deepseek", "api_key": "sk-main-123",
               "aux_enabled": True, "aux_preset": "dashscope", "aux_model": "qwen-max",
               "aux_api_key": "sk-aux-456", "aux_base_url": ""}
        r = s.write_board("provider", ans)
        assert r["ok"], r
        assert "api_brain/providers/aux.json" in r["written"], r["written"]
        assert "api_brain/providers/deepseek.json" in r["written"]
        aux = json.loads((tmp / "api_brain" / "providers" / "aux.json").read_text(encoding="utf-8"))
        assert aux["name"] == "aux" and aux["base_url"] == "https://dashscope.aliyuncs.com/compatible-mode/v1"
        assert aux["model"] == "qwen-max" and aux["api_key"] == "sk-aux-456" and "dashscope" in aux["label"], aux
        ds = json.loads((tmp / "api_brain" / "providers" / "deepseek.json").read_text(encoding="utf-8"))
        assert ds["model"] == "deepseek-chat" and ds["api_key"] == "sk-main-123"
        print("[1] 独立提供方 dashscope/qwen-max/独立 Key → aux.json OK；主 deepseek 未被混写")

        # ---- 2. 同一提供方换不同模型（deepseek-chat 主 / deepseek-reasoner 辅）互不覆盖 ----
        ans2 = dict(ans, aux_preset="deepseek", aux_model="deepseek-reasoner", aux_api_key="sk-aux-deep")
        # 先改主模型 key 为另一个，确认写主时不会覆盖辅助的 aux.json
        ans2["api_key"] = "sk-main-789"
        r2 = s.write_board("provider", ans2)
        assert r2["ok"], r2
        aux2 = json.loads((tmp / "api_brain" / "providers" / "aux.json").read_text(encoding="utf-8"))
        ds2 = json.loads((tmp / "api_brain" / "providers" / "deepseek.json").read_text(encoding="utf-8"))
        assert aux2["model"] == "deepseek-reasoner" and aux2["api_key"] == "sk-aux-deep", aux2
        assert ds2["model"] == "deepseek-chat" and ds2["api_key"] == "sk-main-789", ds2
        print("[2] 同提供方不同模型/不同 Key：主 deepseek-chat 与辅 deepseek-reasoner 各自独立 OK")

        # ---- 3. 自定义接口（本地地址免 Key）----
        ans3 = {"provider": "deepseek", "api_key": "",
                "aux_enabled": True, "aux_preset": "custom", "aux_model": "qwen2.5:7b",
                "aux_api_key": "", "aux_base_url": "http://127.0.0.1:11434/v1"}
        r3 = s.write_board("provider", ans3)
        assert r3["ok"], r3
        aux3 = json.loads((tmp / "api_brain" / "providers" / "aux.json").read_text(encoding="utf-8"))
        assert aux3["base_url"] == "http://127.0.0.1:11434/v1" and aux3["model"] == "qwen2.5:7b" and aux3["api_key"] == ""
        assert aux3["name"] == "aux" and aux3["api_key_env"] == ""
        print("[3] 自定义辅助接口（本地免 Key）→ aux.json OK")

        # ---- 4. 校验：自定义缺 Base URL/模型/Key、非法 URL ----
        bad = dict(ans3, aux_base_url="", aux_model="x")
        rb = s.write_board("provider", bad); assert rb["ok"] is False and "Base URL" in rb["summary"], rb
        bad = dict(ans3, aux_base_url="https://api.example.com/v1", aux_api_key="")
        rb = s.write_board("provider", bad); assert rb["ok"] is False and "API Key" in rb["summary"], rb
        bad = dict(ans3, aux_base_url="ftp://x"); rb = s.write_board("provider", bad)
        assert rb["ok"] is False and "http" in rb["summary"], rb
        bad = dict(ans, aux_preset="no_such"); rb = s.write_board("provider", bad)
        assert rb["ok"] is False and "未知" in rb["summary"], rb
        print("[4] 辅助模型校验错误提示 OK")

        # ---- 5. 最终 run()：brain_config.aux_provider → aux，并产出 aux.json ----
        flat = s._persona_flat({"name": "小满", "gender": "女"}, "阿宁")
        answers = dict(flat)
        answers.update({
            "provider": "deepseek", "api_key": "", "user_name": "阿宁", "user_gender": "男", "user_pronoun": "他",
            "aux_enabled": True, "aux_preset": "siliconflow", "aux_model": "deepseek-ai/DeepSeek-V4.1-Flash",
            "aux_api_key": "sk-sf-000", "aux_base_url": "",
            "world_mode": "two", "world_near": "这边", "world_far": "那边", "world_gate": "门",
            "anchor_words": [], "persona_preview_text": "",
        })
        p = s.run(answers)
        assert "api_brain/providers/aux.json" in p["_written"], p["_written"]
        cfg = json.loads((tmp / "api_brain" / "brain_config.json").read_text(encoding="utf-8"))
        assert cfg["aux_provider"] == "aux" and cfg["provider"] == "deepseek", cfg.get("aux_provider")
        auxf = json.loads((tmp / "api_brain" / "providers" / "aux.json").read_text(encoding="utf-8"))
        assert auxf["model"] == "deepseek-ai/DeepSeek-V4.1-Flash" and auxf["api_key"] == "sk-sf-000"
        # 模拟运行时 load_aux_provider 解析到 aux
        llm_path = str(tmp / "api_brain" / "xlib" / "llm.py")
        import importlib.util
        spec = importlib.util.spec_from_file_location("tmp_llm_mod", llm_path)
        # xlib.llm 内部依赖包结构，简单直接核对文件字段即可（brain.py 按 aux_provider 读 providers/aux.json）
        print("[5] run() → brain_config.aux_provider=aux + providers/aux.json OK")

        # ---- 6. 关闭开关：run() 清掉 aux_provider（跟随主模型）----
        answers2 = dict(answers, aux_enabled=False, aux_preset="", aux_model="", aux_api_key="", aux_base_url="")
        p2 = s.run(answers2)
        cfg2 = json.loads((tmp / "api_brain" / "brain_config.json").read_text(encoding="utf-8"))
        assert "aux_provider" not in cfg2, cfg2.get("aux_provider")
        assert "api_brain/providers/aux.json" not in p2["_written"]
        print("[6] 关闭开关 → brain_config 移除 aux_provider（跟随主模型）OK")

        # ---- 7. 老 CLI 方式（只填 aux_provider=preset 名，无结构化字段）保持兼容 ----
        answers3 = dict(answers2, aux_provider="dashscope")
        for k in ("aux_enabled", "aux_preset", "aux_model", "aux_api_key", "aux_base_url"):
            answers3.pop(k, None)
        p3 = s.run(answers3)
        cfg3 = json.loads((tmp / "api_brain" / "brain_config.json").read_text(encoding="utf-8"))
        assert cfg3.get("aux_provider") == "dashscope"
        print("[7] 老 CLI aux_provider=已有 provider 名 兼容 OK")

        print("ALL_AUX_TESTS_PASSED")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()