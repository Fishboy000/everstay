# -*- coding: utf-8 -*-
"""测试：生活锚点.md 生成质量 —— 作息不用模板句、家里不混社交人物、自定义固定项不写「待补充」、基础信息句号规范化。"""
import shutil
import sys
import tempfile
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]


def main():
    tmp = Path(tempfile.mkdtemp(prefix="anchor_out_"))
    try:
        shutil.copy2(SRC / "setup.py", tmp / "setup.py")
        shutil.copytree(SRC / "api_brain", tmp / "api_brain",
                        ignore=shutil.ignore_patterns("__pycache__", "*.log", "brain.log*"))
        sys.path.insert(0, str(tmp))
        import setup as s

        ans = {
            "persona_city": "湖南·梧桐里，三栋老楼里的一间小两居，阳台朝南，晒着床单和几盆薄荷",
            "persona_daily": (
                "- 白班六点半起床，先给阳台的薄荷浇水，再煮一小锅粥配咸菜；七点二十出门，走巷子去坐公交。\n"
                "- 诊所八点开门，上午量血压、换药；中午在休息室扒两口饭，趴桌上睡二十分钟。\n"
                "- 下午五点半下班，绕到菜市场买当天的菜；晚上九点多给阿松发消息问今天吃了什么。"
            ),
            "persona_family": (
                "- 爸妈还住在县城，小卖部改成了杂货铺，妈妈管账、爸爸进货，两个人吵吵闹闹。\n"
                "- 家里还有一个大她六岁的哥哥，在省内跑货运，逢年过节总往她这儿塞米和油。\n"
                "- 和妈妈最亲，一周通两次电话；跟爸爸话少，但每次回家他都会提前切好腊肉。"
            ),
            "life_radius": "梧桐里小区、后门巷口、城东社区诊所、菜市场、河滨路",
            "life_objects": "保温杯、润喉糖、菜篮子、笔记本、帆布鞋、阳台上的薄荷",
            "life_people": "阿松（楼上邻居）、诊所同事、妈妈、爸爸、哥哥、一只常来蹭饭的橘猫",
            "lexicon_full": {"timeliness_seed": [
                {"id": "k_schedule", "anchor_line": "作息"},
                {"id": "k_mint", "anchor_line": "阳台薄荷", "value": "阳台上朝南那几盆"},
                {"id": "k_thermos", "anchor_line": "诊所保温杯"},
            ]},
        }
        md = s.build_anchor_md("苏棠", ans)

        # 1. 作息槽来自实际日常，不再出现模板句
        assert "- 作息：按自己的节奏过日子" not in md
        assert "- 作息：白班六点半起床，先给阳台的薄荷浇水，再煮一小锅粥配咸菜" in md
        assert "- 七点二十出门" in md and "- 下午五点半下班" in md
        print("[1] 习惯：作息用实际日常、拆成短条、无模板句 OK")

        # 2. 家里：有住处、家人短条、宠物；不混邻居/同事，不整段搬家庭设定
        home_sec = md.split("## 家里", 1)[1].split("## ", 1)[0]
        assert "- 住房：湖南·梧桐里，三栋老楼里的一间小两居" in home_sec
        assert "爸妈还住在县城，小卖部改成了杂货铺" in home_sec
        assert "一只常来蹭饭的橘猫" in home_sec
        assert "阿松" not in home_sec and "诊所同事" not in home_sec
        assert "妈妈管账" not in home_sec and "腊肉" not in home_sec
        print("[2] 家里：住处+家人短条+宠物，无邻居/同事、无长段重复 OK")

        # 3. 其他固定项：有 value 的才落盘；没有值的槽不写「待补充」
        assert "阳台薄荷：阳台上朝南那几盆" in md
        assert "诊所保温杯" not in md and "待补充" not in md
        ans2 = dict(ans, lexicon_full={"timeliness_seed": [
            {"id": "k_mint", "anchor_line": "阳台薄荷"},
            {"id": "k_thermos", "anchor_line": "诊所保温杯", "value": "待补充"},
        ]})
        md2 = s.build_anchor_md("苏棠", ans2)
        assert "其他固定项" not in md2 and "待补充" not in md2
        print("[3] 其他固定项：无值/待补充不落盘 OK")

        # 4. 槽位 value 经过收敛、词表预览、反解往返不丢
        full = s._normalize_lex_full({"anchor_slots": [
            {"kind": "object", "key": "object.mint_pos", "canonical": "阳台薄荷",
             "aliases": ["薄荷"], "anchor_line": "阳台薄荷", "ttl": "长", "value": "阳台上朝南那几盆"}
        ]}, {"name": "苏棠"}, ["阳台薄荷"])
        seed = next(x for x in full["timeliness_seed"] if x.get("anchor_line") == "阳台薄荷")
        assert seed.get("value") == "阳台上朝南那几盆", seed
        pv = s.preview_lexicon({"anchors": ["阳台薄荷"], "dialect": {}, "why": "", "full": full}, {"name": "苏棠"})
        got = s.parse_lexicon_preview(pv)
        seed2 = next(x for x in got["full"]["timeliness_seed"] if x.get("anchor_line") == "阳台薄荷")
        assert seed2.get("value") == "阳台上朝南那几盆", seed2
        assert "value" in s._LEX_FULL_SYS and "初始具体短语" in s._LEX_FULL_SYS
        print("[4] 状态锚点 value 在生成/预览/反解往返保留，prompt 已要求填初始值 OK")

        # 5. 基础信息每行统一以句号收尾
        fixed = s._persona_preview_fix_header(
            "# 苏棠\n\n## 基础信息\n- 名字：苏棠\n- 性别：女\n- 年龄：22 岁\n- 一句话：你是苏棠。\n")
        assert "- 名字：苏棠。" in fixed and "- 性别：女。" in fixed and "- 年龄：22 岁。" in fixed
        assert "- 一句话：你是苏棠。" in fixed
        print("[5] 基础信息行句号规范化 OK")

        print("ALL_ANCHOR_OUTPUT_TESTS_PASSED")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()