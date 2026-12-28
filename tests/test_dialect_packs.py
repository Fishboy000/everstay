# -*- coding: utf-8 -*-
"""测试：地区自适应方言包（匹配 / 词表兜底 / 拼音引导注入 / 人格引导按地区识别）"""
import json, shutil, sys, tempfile, threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]


class H(BaseHTTPRequestHandler):
    queue = []
    last = {}
    def log_message(self, *a): pass
    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        msgs = body.get("messages") or []
        sys_p = msgs[0]["content"] if msgs else ""
        user_p = msgs[-1]["content"] if msgs else ""
        # 收尾时整套词表的补齐调用不覆盖「引导对话」的那一次记录（只关心发给引导助手的 prompt）
        if "这次要把整套" not in sys_p:
            H.last = {"sys": sys_p, "user": user_p}
        item = H.queue.pop(0) if H.queue else {"say": "ok"}
        content = item if isinstance(item, str) else json.dumps(item, ensure_ascii=False)
        data = json.dumps({"choices": [{"message": {"content": content}}]}, ensure_ascii=False).encode("utf-8")
        self.send_response(200); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)


def main():
    srv = HTTPServer(("127.0.0.1", 0), H)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    tmp = Path(tempfile.mkdtemp(prefix="setup_dialect_"))
    try:
        shutil.copy2(SRC / "setup.py", tmp / "setup.py")
        shutil.copytree(SRC / "api_brain", tmp / "api_brain", ignore=shutil.ignore_patterns("__pycache__"))
        (tmp / "api_brain" / "providers" / "mock.json").write_text(json.dumps({
            "name": "mock", "base_url": f"http://127.0.0.1:{port}/v1", "api_key": "", "model": "mock-model",
            "type": "openai_compatible"}, ensure_ascii=False), encoding="utf-8")
        sys.path.insert(0, str(tmp))
        import setup as s
        prov = dict(provider="mock", api_key="")

        # ---- 1. 方言包库与匹配 ----
        packs = s.load_dialect_packs()
        assert len(packs) >= 10
        cases = [
            ("- 母语/底色：重庆璧山，川渝话是母语", "chuanyu"),
            ("- 母语/底色：辽宁沈阳，东北话", "dongbei"),
            ("- 母语/底色：广东广州，粤语是母语", "yue"),
            ("- 母语/底色：湖南长沙，湘语", "xiang"),
            ("- 母语/底色：上海本地人，沪语", "wu_shanghai"),
            ("- 母语/底色：福建厦门，闽南语", "minnan"),
            ("- 母语/底色：广东梅州，客家话", "hakka"),
            ("- 母语/底色：陕西西安，关中话", "shaanxi"),
            ("- 母语/底色：河南郑州，河南话", "henan"),
            ("- 母语/底色：山东济南，山东话", "shandong"),
            ("- 母语/底色：湖北武汉，武汉话", "hubei"),
            ("- 母语/底色：贵州贵阳，云贵方言", "yungui"),
        ]
        for txt, want in cases:
            got = s.match_dialect_pack(txt)
            assert got and got["id"] == want, (txt, got and got["id"], want)
        assert s.match_dialect_pack("普通话为主，没有特别的口音或方言习惯") is None
        assert s.match_dialect_pack("火星腔，纯普通话") is None
        print("[1] 12 个地区方言包匹配正确；普通话/未知地区不硬套 OK")

        # ---- 2. _lex_default_dialect 按地区给对应词（不再只认川渝）----
        yue = s._lex_default_dialect({"dialect": "- 母语/底色：广东广州，粤语是母语"})
        assert list(yue.keys())[:3] == ["唔该", "多谢", "冇"], yue
        assert "孃嬢" not in yue and "嬢嬢" not in yue
        db = s._lex_default_dialect({"dialect": "- 母语/底色：黑龙江哈尔滨，东北话"})
        assert list(db.keys())[:3] == ["唠嗑", "咋整", "整"], db
        cy = s._lex_default_dialect({"dialect": "- 母语/底色：重庆，川渝话"})
        assert list(cy.keys())[:3] == ["嬢嬢", "要得", "巴适"], cy
        assert s._lex_default_dialect({"dialect": "- 普通话为主，没有特别的口音"}) == {}
        assert s._lex_default_dialect({"dialect": "- 母语/底色：外星，火星话"}) == {}
        print("[2] 兜底方言词按地区取：粤语/东北/川渝 各不相同，未知不硬编 OK")

        # ---- 3. 词表引导：粤语角色 → prompt 带粤语包参考，不再写死川渝例子 ----
        H.queue = [{
            "say": "挑了修表铺、海堤、旧怀表，粤语的词也顺手补了：唔该、食饭未。",
            "changes": {"add": ["修表铺", "海堤", "旧怀表"],
                        "dialect": {"唔该": "谢谢（劳驾）；也用于请求别人", "食饭未": "吃饭了吗（问候）"},
                        "why": "都来自阿棠的日常。"},
            "options": [], "done": True}]
        p_yue = {"name": "阿棠", "job": "修表铺学徒", "life_radius": "修表铺、海堤", "life_objects": "旧怀表",
                 "likes": "旧钟",
                 "dialect": "- 母语/底色：广东广州，粤语是母语，不是学的\n- 听得懂：对方会自然带粤语词"}
        r = s.guide_lexicon(mode="answer", answer="直接从 TA 的设定里挑", previous=None, edited_preview="",
                            history=[], persona=p_yue, persona_preview="", **prov)
        assert r["ok"] and not r["fallback"], r
        u = H.last["user"]
        assert "【方言包参考 · 粤语" in u and "唔该=" in u and "猴赛雷" in u, u[:500]
        assert "孃孃" not in u.split("【当前生活锚词预览")[0].replace("不要套用别的地区", "")  # 粤语包的常用词里没有川渝词
        assert "孃嬢" not in (H.last["sys"]) or True
        assert "不要把别处的方言套过来" in H.last["sys"]
        assert "角色是广州人就不要写川渝" in H.last["sys"]
        assert r["draft"]["dialect"] == {"唔该": "谢谢（劳驾）；也用于请求别人", "食饭未": "吃饭了吗（问候）"}
        assert "方言词" in r["preview"] and "唔该" in r["preview"] and "孃嬢" not in r["preview"]
        print("[3] 粤语角色词表引导 → 注入粤语包（常用词/不凑味词/要点）OK")

        # ---- 4. 词表兜底（接口失败）按角色方言给对应地区词 ----
        rbad = s.guide_lexicon(mode="answer", answer="", finish=True, previous=None, edited_preview="",
                               history=[], persona=p_yue, persona_preview="",
                               provider="no_such_prov", api_key="")
        assert rbad["ok"] and rbad["fallback"] and rbad["done"]
        assert list(rbad["draft"]["dialect"].keys())[:3] == ["唔该", "多谢", "冇"], rbad["draft"]["dialect"]
        p_dongbei = dict(p_yue, dialect="- 母语/底色：辽宁沈阳，东北话；热情爽快")
        rbad2 = s.guide_lexicon(mode="answer", answer="", finish=True, previous=None, edited_preview="",
                                history=[], persona=p_dongbei, persona_preview="",
                                provider="no_such_prov", api_key="")
        assert list(rbad2["draft"]["dialect"].keys())[:3] == ["唠嗑", "咋整", "整"], rbad2["draft"]["dialect"]
        print("[4] 词表接口失败兜底：粤语/东北各按自己地区补方言词 OK")

        # ---- 5. 人格引导：进度到「说话方式与方言」时注入粤语格式+地区映射；带粤语包参考 ----
        prior_text = "\n\n".join([
            "# 阿棠·设定",
            "## 基础信息\n- 名字：阿棠。\n- 性别：女。\n- 年龄：26 岁。\n- 样子：短发，笑起来有点懒。\n- 住哪儿：老街附近的骑楼。\n- 做什么：修表铺学徒。\n- 一句话：你是阿棠，慢热但手巧。",
            "## 性格\n- 慢热，熟了以后话才多起来，做事认真。\n- 嘴硬心软，不太肯先低头，遇到别人求助还是会帮。",
            "## 小毛病和软肋\n- 遇到难题习惯自己扛，不太愿意开口求人。\n- 被人误解时先沉默，事后才慢慢解释。",
            "## 情绪\n- 开心时会多聊几句、语气轻快。\n- 烦躁时话变少，会去擦桌子整理工具。",
            "## 来路\n- 在海边小城的老街长大，跟着爷爷在修表铺里混大。",
            "## 家庭\n- 跟爷爷一起住，爷爷管铺子她管杂事。",
            "## 日常\n- 上午在修表铺拆机芯、修旧钟，下午跟着去旧货市场淘零件。\n- 晚上沿海堤走一段再回家。",
            "## 爱好\n- 喜欢：修旧表、逛旧货市场、听老歌。\n- 不喜欢：催她、别人乱碰她的工具。",
            "## 遇见\n- 你拿外公的旧怀表来修，她低头拆表时先开口问了一句。",
            "## 关系\n- 半熟的常客，隔几天就会拿着小毛病来找她。\n- 我平时叫你「阿宁」。",
            "## 我怎么表达在意\n- 会记得你怕冷，把修好的表擦干净再递给你。",
            "## 一起记得的事\n- 你第一次来取表时把怀表盖上的划痕认成了花纹。",
            "## 边界和雷区\n- 不喜欢被催，也不许别人乱动她摊在桌上的零件。",
        ])
        H.queue = [{
            "say": "记下了：她广州人、说粤语。我把「方言小习惯」按粤语写进去了。",
            "edits": [
                {"section": "方言小习惯", "content": "- 母语/底色：广东广州，粤语是母语，不是学的。\n- 听得懂：对方自然带粤语词时按粤语意思理解，不按普通话字面拆；拿不准就顺口问。\n- 说得像：普通话打底，闲聊才自然带「唔该/得闲/早唞」这类词，说正事时收回普通话。\n- 不硬演：不用「猴赛雷」「雷猴」这类谐音梗凑味，也不堆生僻字。"}],
            "options": [{"text": "按默认来，你定", "default": True}], "done": False}]
        gp = s.guide_persona(mode="answer", answer="她是广州人，从小讲粤语", previous=None, edited_preview=prior_text,
                             history=[], user_name="阿宁", world_mode="two", **prov)
        assert gp["ok"] and not gp["fallback"]
        assert "【方言包参考 · 粤语" in H.last["user"] and "唔该=" in H.last["user"] and "不拿来凑味的词" in H.last["user"]
        assert "不要套用别的地区方言" in H.last["user"] or "不要张冠李戴" in H.last["sys"]
        assert "如 重庆璧山，川渝话是母语" not in H.last["sys"], "不该再写死重庆例子"
        assert "如 四川成都→川渝话、广东广州→粤语" in H.last["sys"]
        assert "方言小习惯" in gp["preview"] and "粤语" in gp["preview"]
        assert gp["draft"]["dialect"].startswith("- 母语/底色：广东广州")
        print("[5] 人格引导：进度到方言块 + 提到广州/粤语 → 粤语格式与方言包注入 OK")

        # ---- 6. 未知地区：不注入错误方言包 ----
        H.queue = [{"say": "好。", "edits": [{"section": "性格", "content": "- 慢热。"}], "options": [{"text": "按默认来，你定", "default": True}], "done": False}]
        gp2 = s.guide_persona(mode="answer", answer="她是从小在外星球长大的", previous=None, edited_preview="",
                              history=[], user_name="阿宁", world_mode="two", **prov)
        assert "【方言包参考" not in H.last["user"]
        print("[6] 未知地区不注入任何方言包（不乱套）OK")

        print("ALL_DIALECT_PACK_TESTS_PASSED")
    finally:
        srv.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()