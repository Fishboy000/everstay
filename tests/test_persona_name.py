# -*- coding: utf-8 -*-
"""测试：角色名字解析 —— 「- 名字：」一行只取名字本身，括号里的补充说明拆成昵称；
引导写坏格式 / 手改预览里带括号说明时，不会把括号说明写进名字、文件名和标题。"""
import json, shutil, sys, tempfile
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]


def main():
    tmp = Path(tempfile.mkdtemp(prefix="setup_pname_"))
    try:
        shutil.copy2(SRC / "setup.py", tmp / "setup.py")
        shutil.copytree(SRC / "api_brain", tmp / "api_brain", ignore=shutil.ignore_patterns("__pycache__"))
        for fn in ("brain_config.json", "instance_lexicon.json"):
            fp = tmp / "api_brain" / fn
            if fp.exists():
                fp.unlink()
        for fp in (tmp / "api_brain" / "personas").glob("*.json"):
            if fp.name != "_example.json":
                fp.unlink()
        for d in (tmp / "companion-ui" / "人格").glob("*") if (tmp / "companion-ui" / "人格").exists() else []:
            shutil.rmtree(d, ignore_errors=True)
        ex = SRC / "companion-ui" / "人格示例"
        if ex.exists():
            shutil.copytree(ex, tmp / "companion-ui" / "人格示例")
        sys.path.insert(0, str(tmp))
        import setup as s

        # ---- 1. 名字/昵称拆分 ----
        cases = [
            ("岑宁（小名岑岑，平时都叫岑岑）", "岑宁", "岑岑"),
            ("岑宁（平时也叫「岑岑」）", "岑宁", "岑岑"),
            ("岑宁（小名：岑岑）", "岑宁", "岑岑"),
            ("岑宁（小名「岑岑」）", "岑宁", "岑岑"),
            ("岑宁（岑岑）", "岑宁", "岑岑"),
            ("岑宁", "岑宁", "岑宁"),
            ("阿棠。", "阿棠", "阿棠"),
        ]
        for raw, want_nm, want_sn in cases:
            nm, sn = s._split_persona_name(raw)
            assert (nm, sn) == (want_nm, want_sn), (raw, nm, sn)
        print("[1] 名字/昵称拆分（括号说明不并进名字）OK")

        # ---- 2. 预览反解：写坏的「名字」行也只取名字本身 ----
        preview = (
            "# 岑宁（小名岑岑，平时都叫岑岑）\n\n"
            "> 这是 岑宁（小名岑岑，平时都叫岑岑） 的人格设定，由初始化引导生成。\n\n"
            "## 基础信息\n"
            "- 名字：岑宁（小名岑岑，平时都叫岑岑）。\n"
            "- 性别：女。\n"
            "- 年龄：24 岁。\n"
            "- 一句话：你是岑宁，慢热但认真。\n\n"
            "## 性格\n- 慢热、细心。\n"
        )
        d = s.parse_persona_preview_draft(preview)
        assert d["name"] == "岑宁" and d["short_name"] == "岑岑", (d["name"], d["short_name"])
        assert "小名" not in d["name"] and "（" not in d["name"]
        # 标题/引言同步修成干净的名字
        fixed = s._persona_preview_fix_header(preview)
        assert fixed.startswith("# 岑宁·设定\n"), fixed[:40]
        assert "小名岑岑" not in fixed.split("\n")[0]
        print("[2] 预览反解 + 标题修复 OK")

        # ---- 3. 写入：文件名/目录/配置都用纯名字，昵称进 short_name ----
        r = s.write_board("persona", {"persona_name": d["name"], "short_name": d["short_name"],
                                      "persona_gender": "女", "user_name": "阿松",
                                      "persona_preview_text": fixed})
        assert r["ok"], r
        pj = tmp / "api_brain" / "personas" / "岑宁.json"
        assert pj.exists(), list((tmp / "api_brain" / "personas").glob("*.json"))
        data = json.loads(pj.read_text(encoding="utf-8"))
        assert data["name"] == "岑宁" and data["short_name"] == "岑岑", (data.get("name"), data.get("short_name"))
        assert data["label"] == "岑宁（我的伴侣）" and "小名" not in data["label"]
        assert (tmp / "companion-ui" / "人格" / "设定.md").exists()
        md = (tmp / "companion-ui" / "人格" / "设定.md").read_text(encoding="utf-8")
        assert md.startswith("# 岑宁·设定\n") and "- 名字：岑宁（平时也叫「岑岑」）。" in md
        assert "小名岑岑" not in md
        assert not list((tmp / "api_brain" / "personas").glob("*小名*"))
        print("[3] 写入文件名/目录/JSON 均为纯名字 + 昵称拆到 short_name OK")

        # ---- 4. 引导 prompt 按进度注入时，第一块（含基础信息格式）已写明名字行约束 ----
        first_prompt = s._persona_interview_sys_prompt("", user_name="阿松")
        assert "只写名字本身" in first_prompt
        assert "平时也叫「Y」" in first_prompt
        assert "母语/底色" not in first_prompt, "第一块不应把方言格式整段塞进来"
        print("[4] 角色设定引导 prompt 分块注入，基础信息里的「名字」行格式约束 OK")

        print("ALL_PERSONA_NAME_TESTS_PASSED")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()