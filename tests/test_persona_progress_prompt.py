# -*- coding: utf-8 -*-
"""测试：角色设定引导按当前进度分块注入提示词（不把全部小节格式一次性堆给 AI）。"""
import json
import shutil
import sys
import tempfile
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]


def main():
    tmp = Path(tempfile.mkdtemp(prefix="persona_prompt_"))
    try:
        shutil.copy2(SRC / "setup.py", tmp / "setup.py")
        shutil.copytree(SRC / "api_brain", tmp / "api_brain",
                        ignore=shutil.ignore_patterns("__pycache__", "*.log", "brain.log*"))
        for f in ("brain_config.json", "instance_lexicon.json", "world.json"):
            (tmp / "api_brain" / f).unlink(missing_ok=True)
        sys.path.insert(0, str(tmp))
        import setup as s

        # ---- 1. 空预览 → 只注入第一块「基础与性格」，不出现后面块的格式细节 ----
        p0 = s._persona_interview_sys_prompt("", user_name="阿宁")
        assert "把角色设定聊出来" in p0
        assert "只写名字本身" in p0 and "平时也叫「Y」" in p0
        assert "具体的毛病或软肋" in p0 and "分别写开心/烦躁" in p0
        assert "家乡/成长经历" not in p0, "第二块的来路格式不该出现"
        assert "认识经过" not in p0, "第三块的遇见格式不该出现"
        assert "母语/底色" not in p0, "第四块的方言格式不该出现"
        print("[1] 空预览 → 只注入第一块（基础/性格/小毛病/情绪）格式 OK")

        # ---- 2. 第一块只写了一半 → 只补缺的那几节格式，已写的基础信息/性格不再重复注入 ----
        partial = "\n\n".join([
            "# 阿棠·设定",
            "## 基础信息\n- 名字：阿棠。\n- 性别：女。\n- 年龄：26 岁。\n- 样子：短发，手指常带点机油印。\n- 一句话：你是阿棠，慢热但认死理。",
            "## 性格\n- 慢热，熟了以后话才多起来。\n- 嘴硬心软，不太肯先低头。",
        ])
        pp = s._persona_interview_sys_prompt(partial, user_name="阿宁")
        assert "只写名字本身" not in pp, "已写的「基础信息」不应再注入格式"
        assert "写 3-4 条" not in pp or "小毛病" in pp
        assert "具体的毛病或软肋" in pp and "分别写开心/烦躁" in pp
        assert "家乡/成长经历" not in pp and "认识经过" not in pp and "母语/底色" not in pp
        filled, pending = s._persona_interview_progress(partial)
        assert filled == {"基础信息", "性格"} and pending[0][1] == ["小毛病和软肋", "情绪"]
        print("[2] 第一块半成品 → 只注入缺失的小毛病/情绪格式 OK | pending =", pending[0][1])

        # ---- 3. 第一块写完 → 切到第二块「生活与喜好」；后面的格式仍不出现 ----
        part1 = partial + (
            "\n\n## 小毛病和软肋\n- 遇到难题习惯自己扛，不愿开口求人。\n- 被人误解时先沉默，事后才慢慢解释。"
            "\n\n## 情绪\n- 开心时会多聊几句，语气轻快。\n- 烦躁时话变少，会去擦桌子整理工具。"
        )
        p1 = s._persona_interview_sys_prompt(part1, user_name="阿宁")
        assert "家乡/成长经历" in p1 and "具体的家庭成员、住处和相处方式" in p1 and "只写两行" in p1
        assert "只写名字本身" not in p1
        assert "认识经过" not in p1 and "母语/底色" not in p1
        assert "写完后的下一问" in p1 and "关系阶段" in p1
        print("[3] 第一块完成 → 切第二块（日常/来路/家庭/爱好+基础信息住哪儿）OK")

        # ---- 4. 第二块写完 → 第三块「关系与相处」；再写完 → 第四块「说话方式与方言」 ----
        part2 = part1 + (
            "\n\n## 来路\n- 在海边小城的老街长大，跟着爷爷在修表铺里混大。"
            "\n\n## 家庭\n- 跟爷爷一起住，爷爷管铺子她管杂事。"
            "\n\n## 日常\n- 上午在修表铺拆机芯、修旧钟，下午去旧货市场淘零件。"
            "\n\n## 爱好\n- 喜欢：修旧表、逛旧货市场、听老歌。\n- 不喜欢：催她、别人乱碰她的工具。"
        )
        p2 = s._persona_interview_sys_prompt(part2, user_name="阿宁")
        assert "认识经过" in p2 and "亲近程度和分寸" in p2
        assert "具体边界" in p2 and "共同经历" in p2
        assert "家乡/成长经历" not in p2 and "母语/底色" not in p2
        assert "写完后的下一问" in p2 and "怎么说话" in p2
        print("[4] 第二块完成 → 切第三块（遇见/关系/在意/记得/边界）OK")

        part3 = part2 + (
            "\n\n## 遇见\n- 你拿外公的旧怀表来修，她低头拆表时先开口问了一句。"
            "\n\n## 关系\n- 半熟的常客，隔几天就会拿着小毛病来找她。\n- 我平时叫你「阿宁」。"
            "\n\n## 我怎么表达在意\n- 会记得你怕冷，把修好的表擦干净再递给你。"
            "\n\n## 一起记得的事\n- 你第一次来取表时把怀表盖上的划痕认成了花纹。"
            "\n\n## 边界和雷区\n- 不喜欢被催，也不许别人乱动她摊在桌上的零件。"
        )
        p3 = s._persona_interview_sys_prompt(part3, user_name="阿宁")
        assert "母语/底色" in p3 and "口吻示例" in p3 and "不拿来凑味的网络梗" in p3
        assert "认识经过" not in p3 and "家乡/成长经历" not in p3 and "亲近程度和分寸" not in p3
        assert "写完后的收尾" in p3 and "done 设 true" in p3
        print("[5] 第三块完成 → 切第四块（说话方式/口吻示例/方言）并提示收尾 OK")

        # ---- 5. 四块写完 → 不再注入任何格式，只提示检查/收尾 ----
        part4 = part3 + (
            "\n\n## 说话方式\n- 短句，说话不急，熟了会带点调侃。\n- 认真时会把事情一句句讲清楚。"
            "\n\n## 口吻示例\n刚修好，你明天来拿。\n今天风大，路上慢点。"
            "\n\n## 方言小习惯\n- 普通话为主，没有特别口音；对方偶尔带方言时按语境领会，拿不准就问一句。"
        )
        _filled, pending = s._persona_interview_progress(part4)
        assert not pending, pending
        p4 = s._persona_interview_sys_prompt(part4, user_name="阿宁")
        assert "所有小节都已写完" in p4 and "done 设 true" in p4
        assert "母语/底色" not in p4 and "只写名字本身" not in p4 and "认识经过" not in p4
        print("[6] 四块写完 → 不注入格式，只做收尾检查 OK")

        # ---- 6. 兜底占位句不算已写：旧模板文本会重新被当成待写 ----
        old_placeholder = "\n\n".join([
            "# 阿棠·设定",
            "## 基础信息\n- 名字：阿棠。\n- 性别：女。\n- 年龄：26 岁。\n- 样子：短发。\n- 一句话：你是阿棠，慢热。",
            "## 来路\n- 来路还没细写，慢慢聊出来。",
            "## 家庭\n- 家里的事不多提，问起来会简单说两句。",
        ])
        filled_old, pending_old = s._persona_interview_progress(old_placeholder)
        assert "基础信息" in filled_old and "来路" not in filled_old and "家庭" not in filled_old
        assert pending_old[0][0]["id"] == "base"
        print("[7] 兜底占位句不算已写，仍会要求重新写具体 OK")

        # ---- 7. 集成：guide_persona 确实把按进度生成的 prompt 发给模型 ----
        sent = []

        def fake_chat(provider, api_key, messages, temperature=0.7, max_tokens=2600):
            sys_p = messages[0]["content"]
            sent.append(sys_p)
            if len(sent) == 1:
                return json.dumps({
                    "say": "我把她的基本资料写进左边了，接着想问你：她平时做什么、住在哪儿？",
                    "edits": [{"section": "基础信息", "content": "- 名字：阿棠。\n- 性别：女。\n- 年龄：26 岁。\n- 样子：短发，手指常带点机油印。\n- 一句话：你是阿棠，慢热但认死理。"}],
                    "options": [{"text": "按默认来，你定", "default": True}], "done": False,
                }, ensure_ascii=False)
            return json.dumps({
                "say": "性格和小心思也补上了。接着问：她平时做什么、住在哪儿？",
                "edits": [
                    {"section": "性格", "content": "- 慢热，熟了以后话才多起来。\n- 嘴硬心软，不太肯先低头。"},
                    {"section": "小毛病和软肋", "content": "- 遇到难题自己扛，不愿求人。\n- 被误解时先沉默。"},
                    {"section": "情绪", "content": "- 开心时话多；烦躁时少说话。\n- 委屈时会自己待一会儿。"},
                ],
                "options": [{"text": "按默认来，你定", "default": True}], "done": False,
            }, ensure_ascii=False)

        orig = s._http_chat
        s._http_chat = fake_chat
        try:
            r1 = s.guide_persona(mode="answer", answer="女生，温柔慢热", previous=None, edited_preview="",
                                 history=[], user_name="阿宁", user_pronoun="他", user_gender="男",
                                 world_mode="two", provider="mock", api_key="")
            assert r1["ok"] and not r1["fallback"]
            assert r1["done"] is False and r1["complete"] is False, r1
            assert "基础信息" in r1["filled_sections"] and "性格" in r1["pending_sections"]
            assert "只写名字本身" in sent[0] and "具体的毛病或软肋" in sent[0]
            assert "家乡/成长经历" not in sent[0] and "母语/底色" not in sent[0]
            r2 = s.guide_persona(mode="answer", answer="她在海边小城修表", previous=r1["draft"],
                                 edited_preview=r1["preview"], history=[], user_name="阿宁", user_pronoun="他",
                                 user_gender="男", world_mode="two", provider="mock", api_key="")
            assert r2["ok"] and not r2["fallback"]
            assert r2["done"] is False and r2["complete"] is False, r2
            assert "性格" in r2["filled_sections"] and "日常" in r2["pending_sections"]
            assert "只写名字本身" not in sent[1], "基础信息已写，下一轮不该再重复注入它的格式"
            assert "具体的毛病或软肋" in sent[1] and "写 3-4 条" in sent[1]
            assert "家乡/成长经历" not in sent[1]
        finally:
            s._http_chat = orig
        print("[8] guide_persona 集成：第一轮只注入第一块，第二轮只补剩余小节格式 OK")

        # ---- 8. 前端闸门：人物设定未写完时不允许写入/下一步，不能直接跳到时间线 ----
        html = (SRC / "setup.html").read_text(encoding="utf-8")
        assert "人物设定还没写完" in html
        assert "state.persona.done" in html
        assert "board === 'persona' && !st.done" in html
        print("[9] 前端人物设定未完成闸门（写入/下一步）存在 OK")

        print("ALL_PERSONA_PROGRESS_PROMPT_TESTS_PASSED")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()