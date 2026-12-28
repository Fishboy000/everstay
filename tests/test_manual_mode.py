# -*- coding: utf-8 -*-
"""测试：跳过对话直接手写（guide_* mode=manual 本地出模板 + 手改后 write_board 落盘）"""
import json, shutil, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    tmp = Path(tempfile.mkdtemp(prefix="setup_manual_"))
    try:
        shutil.copy2(ROOT / "setup.py", tmp / "setup.py")
        shutil.copytree(ROOT / "api_brain", tmp / "api_brain", ignore=shutil.ignore_patterns("__pycache__"))
        sys.path.insert(0, str(tmp))
        import setup as s

        # ---- 1. 人格 manual：不调模型，直接出完整 16 节模板 ----
        rp = s.guide_persona(mode="manual", user_name="阿宁", provider="no_such_provider", api_key="")
        assert rp["ok"] and rp["draft"] and rp["preview"] and rp["done"] is True
        assert not rp["fallback"]
        for sec in s._PERSONA_SECTIONS:
            assert "## " + sec in rp["preview"], sec
        assert "## 方言小习惯" in rp["preview"]

        # 手改：改名 + 改住址
        pv = rp["preview"].replace("# 小满", "# 阿棠").replace("- 名字：小满", "- 名字：阿棠")
        pv = pv.replace("- 一句话：你是小满，一个温柔、真诚、记得住小事的人", "- 一句话：你是阿棠，爱笑、爱逛旧货市场的人")
        ans = s._persona_flat(rp["draft"], "阿宁")
        ans.update({"user_name": "阿宁", "user_gender": "男", "user_pronoun": "他",
                    "persona_name": "小满", "persona_preview_text": pv,
                    "world_mode": "two", "world_near": "那边", "world_far": "这边", "world_gate": "门",
                    "world_geo": "", "provider": "mock", "api_key": ""})
        w = s.write_board("persona", ans)
        assert w["ok"], w
        pj = json.loads((tmp / "api_brain" / "personas" / "阿棠.json").read_text(encoding="utf-8"))
        assert pj["name"] == "阿棠", pj.get("name")
        md = (tmp / "companion-ui" / "人格" / "设定.md").read_text(encoding="utf-8")
        assert "# 阿棠" in md and "爱逛旧货市场" in md and "## 方言小习惯" in md, md[:300]
        assert (tmp / "companion-ui" / "人格" / "生活锚点.md").exists()
        print("[1] 人格 manual 模板 + 手改名字/一句话后写盘 OK")

        # ---- 2. 世界观 manual：two / one 都无（待定）、可手改落盘 ----
        rw2 = s.guide_world(mode="manual", world_mode="two", user_name="阿宁")
        assert rw2["ok"] and "（待定）" not in rw2["preview"]
        pw2 = s.parse_world_preview(rw2["preview"])
        assert pw2["mode"] == "two" and pw2["near"] and pw2["far"] and pw2["gate"] and pw2["summary"], pw2
        wv = rw2["preview"].replace("TA 住的世界：", "TA 住的世界：雾城").split("\n", 1)
        # 手改近处世界名与说明
        edited_w = "\n".join(l if not l.startswith("· TA 住的世界：") else "· TA 住的世界：雾城" for l in rw2["preview"].splitlines())
        edited_w = edited_w.replace("说明：", "说明：常年有雾，夜里才亮灯。", 1) if "说明：" in edited_w else edited_w
        ans2 = {"user_name": "阿宁", "user_gender": "男", "user_pronoun": "他", "user_place": "", "user_background": "",
                "world_mode": "two", "world_near": "", "world_far": "", "world_gate": "", "world_geo": "",
                "world_preview_text": edited_w, "provider": "mock", "api_key": ""}
        w2 = s.write_board("world", ans2)
        assert w2["ok"], w2
        wj = json.loads((tmp / "api_brain" / "world.json").read_text(encoding="utf-8"))
        assert wj["worlds"]["near"] == "雾城", wj
        rw1 = s.guide_world(mode="manual", world_mode="one", geo="far", user_name="阿宁")
        assert rw1["ok"] and "（待定）" not in rw1["preview"] and "同一个世界" in rw1["preview"]
        pw1 = s.parse_world_preview(rw1["preview"])
        assert pw1["mode"] == "one" and pw1["geo"] == "far" and pw1["near"] and pw1["far"] and pw1["summary"] and not pw1["gate"], pw1
        w1 = s.write_board("world", {"user_name": "阿宁", "user_gender": "男", "user_pronoun": "他",
                                     "user_place": "", "user_background": "", "world_mode": "one", "world_geo": "far",
                                     "world_preview_text": rw1["preview"], "provider": "mock", "api_key": ""})
        assert w1["ok"], w1
        print("[2] 世界观 manual（two/one）无（待定），手改后写盘 OK")

        # ---- 3. 词表 manual：按角色方言带方言词、手改后写盘 ----
        p_yue = {"name": "阿棠", "dialect": "- 母语/底色：广东广州，粤语是母语",
                 "likes": "旧钟", "life_radius": "修表铺、海堤", "life_objects": "旧怀表",
                 "life_scenes": "", "life_people": ""}
        rl = s.guide_lexicon(mode="manual", persona=p_yue, user_name="阿宁")
        assert rl["ok"] and rl["draft"]["anchors"] and rl["draft"]["dialect"].get("唔该")
        assert "生活锚词" in rl["preview"] and "方言词" in rl["preview"]
        # 手改：删一个锚词、加一个锚词
        edited_l = rl["preview"].replace("生活锚词（", "生活锚词（", 1)
        lines = edited_l.splitlines()
        out_l, dropped = [], False
        for ln in lines:
            if (not dropped) and ln.startswith("· "):
                # 跳过第一个锚词（在方言词之前的）
                dropped = True
                continue
            out_l.append(ln)
        # 在「方言词」区前插入新锚词
        final_l = []
        for ln in out_l:
            if ln.startswith("方言词"):
                final_l.append("· 老码头")
            final_l.append(ln)
        edited_l = "\n".join(final_l)
        wl = s.write_board("lexicon", {"persona_name": "阿棠", "user_name": "阿宁",
                                       "lexicon_preview_text": edited_l, "provider": "mock", "api_key": ""})
        assert wl["ok"], wl
        lx = json.loads((tmp / "api_brain" / "instance_lexicon.json").read_text(encoding="utf-8"))
        assert "老码头" in lx.get("anchor_words", []), lx.get("anchor_words")
        assert "唔该" in (lx.get("dialect_overrides") or {}), lx.get("dialect_overrides")
        print("[3] 词表 manual（粤语角色带方言词）+ 手改增删后写盘 OK")

        print("ALL_MANUAL_MODE_TESTS_PASSED")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()