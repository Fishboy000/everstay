# -*- coding: utf-8 -*-
"""临时副本测试：write_board 分板块落盘（点「写入设定」只写该板块）+ 最终 run() 兜底。"""
import json, shutil, sys, tempfile
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]

PERSONA_DRAFT = {
    "name": "阿棠", "short_name": "棠棠", "call_user": "阿宁", "age_text": "23 岁",
    "job": "修表铺学徒", "identity_line": "你是阿棠，慢热但认死理。",
    "traits": "- 慢热", "daily": "- 上午修表", "likes": "旧钟、雨后",
    "dislikes": "人多的饭局", "speech": "- 短句", "relation": "- 认识两年了",
    "boundaries": "- 不提前任",
}


def main():
    tmp = Path(tempfile.mkdtemp(prefix="setup_board_"))
    try:
        shutil.copy2(SRC / "setup.py", tmp / "setup.py")
        shutil.copytree(SRC / "api_brain", tmp / "api_brain",
                        ignore=shutil.ignore_patterns("brain.log*", "*.log", "__pycache__", ".brain_status.json", "brain.pid"))
        # 源目录可能已被用户测试过：清掉临时副本里的已初始化痕迹
        for fn in ("brain_config.json", "instance_lexicon.json"):
            fp = tmp / "api_brain" / fn
            if fp.exists():
                fp.unlink()
        for fp in (tmp / "api_brain" / "personas").glob("*.json"):
            if fp.name != "_example.json":
                fp.unlink()
        ex = SRC / "companion-ui" / "人格示例"
        if ex.exists():
            shutil.copytree(ex, tmp / "companion-ui" / "人格示例")
        av = SRC / "companion-ui" / "ui" / "avatar"
        if av.exists():
            shutil.copytree(av, tmp / "companion-ui" / "ui" / "avatar")
        sys.path.insert(0, str(tmp))
        import setup as s
        assert Path(s.__file__).resolve().parent == tmp.resolve()

        # 在 providers 里放个 mock key 目标
        (tmp / "api_brain" / "providers" / "mock.json").write_text(json.dumps({
            "label": "Mock", "base_url": "http://127.0.0.1:1/v1", "api_key": "",
            "model": "mock-model"}, ensure_ascii=False), encoding="utf-8")

        cfg_path = tmp / "api_brain" / "brain_config.json"
        world_path = tmp / "api_brain" / "world.json"
        ta_path = tmp / "api_brain" / "time_anchors.json"
        lex_path = tmp / "api_brain" / "instance_lexicon.json"
        # 全新克隆里 world.json / time_anchors.json 还没生成（它们属于用户数据，不入库）；补一份未初始化的基准
        if not world_path.exists():
            world_path.write_text(json.dumps({
                "mode": "two",
                "worlds": {"near": "这边", "far": "那边", "gate": "门"},
                "carriers": {}, "overrides": {}}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if not ta_path.exists():
            ta_path.write_text(json.dumps({
                "我": {"birth": None, "enroll_year": None},
                "他": {"birth": None, "enroll_year": None},
                "在一起": None}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        world_before = world_path.read_text(encoding="utf-8")
        ta_before = ta_path.read_text(encoding="utf-8")

        flat = s._persona_flat(PERSONA_DRAFT, "阿宁")
        ans = dict(flat)
        ans.update({"provider": "mock", "api_key": "sk-test-123", "aux_provider": "",
                    "user_pronoun": "他", "user_name": "阿宁", "user_profile_line": "喜欢安静",
                    "world_near": "云港", "world_far": "雾城", "world_gate": "渡月门", "world_mode": "two",
                    "anchor_words": ["修表铺", "河边", "旧钟"]})

        # ① provider：只写 key 文件，不建 brain_config
        r = s.write_board("provider", ans)
        assert r["ok"] and r["written"] == ["api_brain/providers/mock.json"], r
        assert not cfg_path.exists(), "provider 板块不应提前创建 brain_config.json"
        pd = json.loads((tmp / "api_brain" / "providers" / "mock.json").read_text(encoding="utf-8"))
        assert pd["api_key"] == "sk-test-123"
        print("[1] provider 写入 OK，brain_config 仍未创建")

        # ③ persona：写 persona json + 人格目录；world / time / lexicon / config 不动
        r = s.write_board("persona", ans)
        assert r["ok"], r
        assert "api_brain/personas/阿棠.json" in r["written"]
        assert "companion-ui/人格/" in r["written"]
        assert "companion-ui/记忆/" in r["written"]
        assert not cfg_path.exists() and not lex_path.exists()
        assert world_path.read_text(encoding="utf-8") == world_before
        assert ta_path.read_text(encoding="utf-8") == ta_before
        pdir = tmp / "companion-ui" / "人格"
        assert (pdir / "设定.md").exists() and (pdir / "生活锚点.md").exists() and (pdir / "生活素材.md").exists()
        assert not (pdir / "阿棠").exists() and not (pdir / "阿棠.md").exists()
        assert (pdir / "阿棠.png").exists() and (pdir / "阿棠_avatar.png").exists()
        assert (tmp / "companion-ui" / "ui" / "avatar" / "阿棠_avatar.png").exists()
        assert (tmp / "companion-ui" / "记忆" / "示例记忆.md").exists()
        assert (tmp / "companion-ui" / "记忆" / "记忆网络.json").exists()
        md = (pdir / "设定.md").read_text(encoding="utf-8")
        assert "阿棠" in md and "修表铺学徒" in md and "「阿宁」" in md
        anchor = (pdir / "生活锚点.md").read_text(encoding="utf-8")
        assert anchor.startswith("# 生活锚点") and "- 作息：" in anchor
        pj = json.loads((tmp / "api_brain" / "personas" / "阿棠.json").read_text(encoding="utf-8"))
        assert pj["name"] == "阿棠" and pj["user"]["name"] == "阿宁"
        assert pj["dir"] == "{ROOT}/companion-ui/人格", pj["dir"]
        assert "设定.md" in pj["files"] and "生活锚点.md" in pj["files"], pj["files"]
        assert pj["life"] == "{ROOT}/companion-ui/人格/生活素材.md"
        assert pj["memory_file"] == "{ROOT}/companion-ui/记忆/示例记忆.md"
        assert pj["impression_file"] == "{ROOT}/companion-ui/记忆/印象卡.md"
        # 再改一版再写入：人格设定.md 要被新版覆盖
        ans2 = dict(ans); ans2["persona_age_text"] = "27 岁"
        r = s.write_board("persona", ans2)
        md2 = (tmp / "companion-ui" / "人格" / "设定.md").read_text(encoding="utf-8")
        assert "27 岁" in md2, "重新写入应覆盖为新版"
        print("[2] persona 写入 OK（仅本板块文件；重新写入可覆盖新版）")

        # ④ world：只写 world.json
        r = s.write_board("world", ans)
        assert r["ok"] and r["written"] == ["api_brain/world.json"], r
        w = json.loads(world_path.read_text(encoding="utf-8"))
        assert w["worlds"] == {"near": "云港", "far": "雾城", "gate": "渡月门"}, w["worlds"]
        assert not cfg_path.exists()
        print("[3] world 写入 OK")

        # ⑤ timeline：写了才改 time_anchors.json，空值写入保持 null
        r = s.write_board("timeline", {})
        assert r["ok"] and r["written"] == ["api_brain/time_anchors.json"], r
        assert not cfg_path.exists()
        print("[4] timeline 写入 OK")

        # ⑥ lexicon：没锚词不写文件；有锚词才写
        r = s.write_board("lexicon", {})
        assert r["ok"] and r["written"] == [] and not lex_path.exists(), r
        r = s.write_board("lexicon", {"anchor_words": ["修表铺", "河边", "旧钟"]})
        assert r["ok"] and r["written"] == ["api_brain/instance_lexicon.json"], r
        lex = json.loads(lex_path.read_text(encoding="utf-8"))
        assert lex["anchor_words"] == ["修表铺", "河边", "旧钟"]
        print("[5] lexicon 写入 OK（无锚词时不写文件）")

        # ⑦ 最终 run()：写 brain_config，并把所有板块再按最终答案对齐
        ans_final = dict(ans2); ans_final["plugin_warp"] = True; ans_final["plugin_qq"] = False
        for k in ("plugin_phone", "plugin_memory", "plugin_background"):
            ans_final[k] = True
        ans_final.update({"proactive_enabled": True, "proactive_window_start": "08:00",
                          "proactive_window_end": "23:00", "proactive_max_per_day": "5",
                          "persona_birth": "2003-05-21", "together_date": "2025-01-01"})
        persona = s.run(ans_final)
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        assert cfg["provider"] == "mock" and cfg["persona"] == "阿棠" and cfg["user"]["name"] == "阿宁"
        assert cfg["memory"]["memory_file"] == "{ROOT}/companion-ui/记忆/示例记忆.md", cfg["memory"]["memory_file"]
        assert cfg["memory"]["midmem_file"] == "{ROOT}/companion-ui/记忆/最近几天.md"
        assert cfg["impression_card"]["path"] == "{ROOT}/companion-ui/记忆/印象卡.md"
        assert not cfg.get("dialog", {}).get("persona_files")  # 不再使用旧 per-persona 子目录配置
        md3 = (tmp / "companion-ui" / "人格" / "设定.md").read_text(encoding="utf-8")
        assert "27 岁" in md3
        ta = json.loads(ta_path.read_text(encoding="utf-8"))
        assert ta["我"]["birth"] == "2003-05-21" and ta["在一起"] == "2025-01-01"
        print("[6] 最终 run() OK，brain_config 已写")
        print("ALL_BOARD_WRITE_TESTS_PASSED")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()