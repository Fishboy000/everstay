# -*- coding: utf-8 -*-
"""测试一问一答式引导（边聊边写）：guide_persona / guide_world / guide_lexicon（临时副本 + mock 接口）。"""
import json, shutil, sys, tempfile, threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]


class H(BaseHTTPRequestHandler):
    queues = {"persona": [], "world": [], "lex": []}
    last = {}
    def log_message(self, *a): pass
    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        msgs = body.get("messages") or []
        sys_p = msgs[0]["content"] if msgs else ""
        user_p = msgs[-1]["content"] if msgs else ""
        if "把角色设定聊出来" in sys_p:
            board = "persona"
        elif "把「世界观」定下来" in sys_p:
            board = "world"
        elif "把「生活锚词」定下来" in sys_p:
            board = "lex"
        else:
            board = "?"
        H.last[board] = {"sys": sys_p, "user": user_p, "roles": [m.get("role") for m in msgs]}
        q = H.queues.get(board) or []
        if not q:
            self.send_response(500); self.end_headers(); self.wfile.write(b"no mock queued"); return
        item = q.pop(0)
        content = item if isinstance(item, str) else json.dumps(item, ensure_ascii=False)
        data = json.dumps({"choices": [{"message": {"content": content}}]}, ensure_ascii=False).encode("utf-8")
        self.send_response(200); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)


def main():
    srv = HTTPServer(("127.0.0.1", 0), H)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    tmp = Path(tempfile.mkdtemp(prefix="setup_interview_"))
    try:
        shutil.copy2(SRC / "setup.py", tmp / "setup.py")
        shutil.copytree(SRC / "api_brain", tmp / "api_brain", ignore=shutil.ignore_patterns("__pycache__"))
        for f in ("brain_config.json", "instance_lexicon.json"):
            fp = tmp / "api_brain" / f
            if fp.exists(): fp.unlink()
        for fp in (tmp / "api_brain" / "personas").glob("*.json"):
            if fp.name != "_example.json": fp.unlink()
        ex = SRC / "companion-ui" / "人格示例"
        if ex.exists():
            shutil.copytree(ex, tmp / "companion-ui" / "人格示例")
        (tmp / "api_brain" / "providers" / "mock.json").write_text(json.dumps({
            "name": "mock", "base_url": f"http://127.0.0.1:{port}/v1", "api_key": "", "model": "mock-model",
            "type": "openai_compatible"}, ensure_ascii=False), encoding="utf-8")
        sys.path.insert(0, str(tmp))
        import setup as s
        prov = dict(provider="mock", api_key="")
        base_ctx = dict(user_name="阿宁", user_pronoun="他", user_gender="男", user_profile_line="喜欢安静看云的普通年轻人",
                        user_place="", user_background="")

        # ================= ④ 角色设定 =================
        op = s.guide_persona(mode="open", **base_ctx)
        assert op["ok"] and op["options"] and any(o.get("default") for o in op["options"])
        assert "理想中的 TA" in op["say"] and op["preview"] == ""
        print("[P0] persona open OK | options =", len(op["options"]))

        H.queues["persona"] = [
            {"say": "我把她的基本资料和性格写进去了：叫阿棠，27 岁……接下来想问你：她平时做什么工作、住在什么样的地方？",
             "edits": [
                 {"section": "基础信息", "content": "- 名字：阿棠。\n- 性别：女。\n- 年龄：27 岁。\n- 样子：短发，手指常带点机油印。\n- 一句话：你是阿棠，慢热但认死理。"},
                 {"section": "性格", "content": "- 慢热，熟了以后话才多起来。\n- 嘴硬心软，不太肯先低头。"}],
             "life": {"radius": "", "scenes": "", "objects": "", "people": ""},
             "options": [{"text": "她在海边小城修表"}, {"text": "她开花店"}, {"text": "按默认来，你定", "default": True}],
             "done": False},
        ]
        r1 = s.guide_persona(mode="answer", answer="女生，比我小一点，温柔细心慢热型", world_mode="two",
                             previous=None, edited_preview="", history=[], **base_ctx, **prov)
        assert r1["ok"] and not r1["fallback"], r1
        assert "用户这一句回答" in H.last["persona"]["user"] and "温柔细心慢热型" in H.last["persona"]["user"]
        assert r1["preview"].startswith("# 阿棠"), r1["preview"][:80]
        assert "## 基础信息" in r1["preview"] and "## 性格" in r1["preview"]
        assert r1["draft"]["name"] == "阿棠" and r1["draft"]["age_text"] == "27 岁" and "慢热" in r1["draft"]["traits"]
        assert r1["changed"] == ["基础信息", "性格"] and r1["diff_stats"]["add"] > 5 and r1["diff_stats"]["del"] == 0
        assert r1["done"] is False and any(o.get("default") for o in r1["options"]) and len(r1["options"]) == 3
        assert r1["options"][-1]["default"] is True
        print("[P1] persona 第1答 → 写入『基础信息/性格』+ 下一问+默认选项 OK")

        # 第 2 答：追加 来路/日常，并更新 基础信息（住哪儿/做什么），前两节不能丢
        H.queues["persona"] = [
            {"say": "好，她在海边小城修表，我把工作和日常补上了。接着问：你们是怎么认识的？现在是什么关系？",
             "edits": [
                 {"section": "基础信息", "content": "- 名字：阿棠。\n- 性别：女。\n- 年龄：27 岁。\n- 样子：短发，手指常带点机油印。\n- 住哪儿：海边小城的老街。\n- 做什么：修表铺学徒。\n- 一句话：你是阿棠，慢热但认死理。"},
                 {"section": "来路", "content": "- 跟爷爷在修表铺长大。"},
                 {"section": "日常", "content": "- 上午拆机芯、修旧钟。\n- 晚上沿着海堤走一段。"}],
             "life": {"radius": "修表铺、海堤、旧货市场", "scenes": "- 拆机芯", "objects": "放大镜、旧手表", "people": "隔壁修鞋的老周、一只三花猫"},
             "options": [{"text": "你拿爷爷的旧怀表去修认识的"}, {"text": "按默认来，你定", "default": True}],
             "done": False},
        ]
        prev_draft = r1["draft"]
        r2 = s.guide_persona(mode="answer", answer="她在海边小城修表", world_mode="two",
                             previous=prev_draft, edited_preview=r1["preview"], history=[], **base_ctx, **prov)
        assert r2["ok"] and not r2["fallback"]
        assert "当前预览" in H.last["persona"]["user"] and "## 性格" in H.last["persona"]["user"]
        pv2 = r2["preview"]
        assert "## 性格" in pv2 and "嘴硬心软" in pv2 and "修表铺学徒" in pv2 and "## 来路" in pv2 and "## 日常" in pv2
        assert r2["draft"]["life_radius"] == "修表铺、海堤、旧货市场" and "三花猫" in r2["draft"]["life_people"]
        assert set(r2["changed"]) >= {"基础信息", "来路", "日常"}, r2["changed"]
        # 第 2 版对照里，老的『性格』行必须是 ctx（未改动），新增的来路/日常是 add
        assert any(op["t"] == "ctx" and "嘴硬心软" in op["text"] for op in r2["diff"])
        assert any(op["t"] == "add" and "修表铺学徒" in op["text"] for op in r2["diff"])
        assert not any(op["t"] == "del" and "嘴硬心软" in op["text"] for op in r2["diff"])
        print("[P2] persona 第2答 → 只追加/定点改，前一节原样保留，diff 只标新改动 OK | changed =", r2["changed"])

        # 用户在预览里手改一句，再答 3（AI 只改 相识/关系）
        manual = r2["preview"].replace("- 跟爷爷在修表铺长大。", "- 跟爷爷在修表铺长大（这句是我手改的）")
        assert "这句是我手改的" in manual
        H.queues["persona"] = [
            {"say": "相识和关系我写好了。最后问问：她说话是什么感觉？",
             "edits": [
                 {"section": "遇见", "content": "- 你拿外公的旧怀表来修，她低头拆表时先开口问了一句。"},
                 {"section": "关系", "content": "- 半熟的常客，隔几天就会拿着小毛病来找她。\n- 我平时叫你「阿宁」。"}],
             "options": [{"text": "话少、短句、不太用表情"}, {"text": "按默认来，你定", "default": True}], "done": False},
        ]
        r3 = s.guide_persona(mode="answer", answer="拿旧怀表去修认识的", world_mode="two",
                             previous=r2["draft"], edited_preview=manual, history=[], **base_ctx, **prov)
        assert "这句是我手改的" in r3["preview"], "未涉及小节的手改必须保留"
        assert "## 遇见" in r3["preview"] and "## 关系" in r3["preview"]
        assert r3["draft"]["call_user"] == "阿宁" and r3["draft"]["origin"] == "- 跟爷爷在修表铺长大（这句是我手改的）"
        assert any(op["t"] == "ctx" and "这句是我手改的" in op["text"] for op in r3["diff"])
        print("[P3] persona 手改保留 + 只追加相识/关系 OK")

        # 用户点「剩下的按默认补齐」：mock 只回空 edits，代码要补齐全部 15 节 + done
        H.queues["persona"] = [
            {"say": "好，剩下的我按默认补齐。", "edits": [], "options": [], "done": False},
        ]
        r4 = s.guide_persona(mode="answer", answer="", finish=True, world_mode="two",
                             previous=r3["draft"], edited_preview=r3["preview"], history=[], **base_ctx, **prov)
        assert r4["ok"] and r4["done"] is True and r4["options"] == []
        assert "剩下的小节我按默认补齐" in r4["say"] or "补齐" in r4["say"]
        for sec in s._PERSONA_SECTIONS:
            assert ("## " + sec) in r4["preview"], "缺节：" + sec
        assert "这句是我手改的" in r4["preview"] and "修表铺学徒" in r4["preview"]
        assert r4["diff_stats"]["add"] >= 2 and "er".encode() not in b""
        print("[P4] persona finish → 15 节补齐且保留已写/手改 OK | added lines =", r4["diff_stats"]["add"])

        # 写入：人格设定.md 保留手改、按标准节序、全 15 节；设定.md 同步
        ans = s._persona_flat(r4["draft"], "阿宁")
        ans.update({"persona_preview_text": r4["preview"], "user_name": "阿宁", "user_gender": "男"})
        wr = s.write_board("persona", ans)
        assert wr["ok"], wr
        md = (tmp / "companion-ui" / "人格" / "设定.md").read_text(encoding="utf-8")
        assert "这句是我手改的" in md and md.count("\n## ") == len(s._PERSONA_SECTIONS), md.count("\n## ")
        # 节顺序为标准顺序
        idxs = [md.index("## " + sec) for sec in s._PERSONA_SECTIONS]
        assert idxs == sorted(idxs), "写盘后小节应按标准顺序排列"
        pdir = tmp / "companion-ui" / "人格"
        assert (pdir / "设定.md").exists() and (pdir / "生活锚点.md").exists() and (pdir / "生活素材.md").exists()
        assert "修表铺学徒" in md and "海边小城" in md and "这句是我手改的" in md
        assert (pdir / "生活素材.md").stat().st_size > 0
        print("[P5] persona 写入 OK（16 节标准顺序 + 手改原文保留 + 设定.md / 生活锚点.md / 生活素材.md 同目录）")

        # 兜底：接口报错 + finish=True → 本地按默认补齐
        rbad = s.guide_persona(mode="answer", answer="", finish=True, world_mode="two",
                               previous=None, edited_preview="", history=[], **base_ctx, provider="no_such_prov", api_key="")
        assert rbad["ok"] and rbad["fallback"] and rbad["done"] and rbad["preview"].startswith("# ")
        assert all(("## " + sec) in rbad["preview"] for sec in s._PERSONA_SECTIONS)
        print("[P6] persona 接口失败兜底 OK（本地默认补齐）")

        # ================= ③ 世界观（两个世界） =================
        ow = s.guide_world(mode="open", world_mode="two", geo="same_city", user_name="阿宁")
        assert ow["ok"] and any(o.get("default") for o in ow["options"]) and "两个世界" in ow["say"]
        H.queues["world"] = [
            {"say": "记下了：TA 那边叫云港，靠海常年有雾。接着问：你住的这边想叫什么？",
             "changes": {"near": "云港", "summary": "云港是座靠海的小城，常年有雾，日子很慢。"},
             "options": [{"text": "我住的城市叫雾城"}, {"text": "按默认来，你定", "default": True}], "done": False},
        ]
        w1 = s.guide_world(mode="answer", answer="叫云港，靠海有雾的小城", world_mode="two", geo="same_city",
                           previous=None, edited_preview="", history=[], user_name="阿宁", **prov)
        assert w1["ok"] and not w1["fallback"]
        assert "还没定" in H.last["world"]["user"] and "云港" in H.last["world"]["user"]
        assert "· TA 住的世界：云港" in w1["preview"] and "你住的世界：（待定）" in w1["preview"] and "两边的门：（待定）" in w1["preview"]
        assert w1["done"] is False and any(o.get("default") for o in w1["options"])
        assert w1["draft"]["_filled"] == ["near", "summary"], w1["draft"].get("_filled")
        print("[W1] world 第1答 → 写 near+summary，其余显示（待定）+ 下一问 OK")

        H.queues["world"] = [
            {"say": "好，你住雾城。那连接两边的门叫什么名字？",
             "changes": {"far": "雾城"},
             "options": [{"text": "门叫星门"}, {"text": "按默认来，你定", "default": True}], "done": False},
        ]
        w2 = s.guide_world(mode="answer", answer="雾城", world_mode="two", geo="same_city",
                           previous=w1["draft"], edited_preview=w1["preview"], history=[], user_name="阿宁", **prov)
        assert "· 你住的世界：雾城" in w2["preview"] and "两边的门：（待定）" in w2["preview"]
        assert w2["done"] is False and w2["draft"]["_filled"] == ["far", "near", "summary"]
        assert w2["diff_stats"]["del"] == 1 and w2["diff_stats"]["add"] == 1
        print("[W2] world 第2答 → 只写 far，diff 只标这一行 OK")

        H.queues["world"] = [
            {"say": "门叫星门，挺贴切的。世界观齐了，你看看左边预览，满意就点「确定，写入设定」。",
             "changes": {"gate": "星门", "summary": "云港是座靠海有雾的小城，雾城在另一个世界；两地只能隔着世界发消息，只有你能打开星门跨过去。"},
             "done": True},
        ]
        w3 = s.guide_world(mode="answer", answer="门叫星门", world_mode="two", geo="same_city",
                           previous=w2["draft"], edited_preview=w2["preview"], history=[], user_name="阿宁", **prov)
        assert w3["done"] is True and w3["options"] == []
        assert "· 两边的门：星门" in w3["preview"] and "（待定）" not in w3["preview"]
        assert w3["draft"]["near"] == "云港" and w3["draft"]["far"] == "雾城" and w3["draft"]["gate"] == "星门"
        wrw = s.write_board("world", {"world_mode": "two", "world_near": "这边", "world_far": "那边", "world_gate": "门",
                                      "world_preview_text": w3["preview"]})
        assert wrw["ok"], wrw
        wj = json.loads((tmp / "api_brain" / "world.json").read_text(encoding="utf-8"))
        assert wj["worlds"] == {"near": "云港", "far": "雾城", "gate": "星门"}, wj["worlds"]
        print("[W3] world 第3答收尾 + 写入 OK")

        # 提前结束补齐
        H.queues["world"] = [{"say": "好，剩下的按默认补齐。", "changes": {}, "options": [], "done": False}]
        wf = s.guide_world(mode="answer", answer="", finish=True, world_mode="two", geo="same_city",
                           previous=w1["draft"], edited_preview=w1["preview"], history=[], user_name="阿宁", **prov)
        assert wf["done"] and wf["options"] == [] and "（待定）" not in wf["preview"]
        assert wf["draft"]["near"] == "云港" and wf["draft"]["far"] == "那边" and wf["draft"]["gate"] == "门"
        print("[W4] world finish 提前补齐 OK:", wf["draft"]["near"], wf["draft"]["far"], wf["draft"]["gate"])

        # 同一个世界（异地·1~2小时）
        ow1 = s.guide_world(mode="open", world_mode="one", geo="nearby")
        assert "同一个世界" in ow1["say"] and any(o.get("default") for o in ow1["options"])
        H.queues["world"] = [
            {"say": "好，TA 住临江市。你住哪座城市？",
             "changes": {"near": "临江市", "summary": "临江市是座沿江的旧城；TA 住城东老城区，日子安静。"},
             "options": [{"text": "我住云州市"}, {"text": "按默认来，你定", "default": True}], "done": False}]
        wo1 = s.guide_world(mode="answer", answer="TA 住临江市", world_mode="one", geo="nearby",
                            previous=None, edited_preview="", history=[], **prov)
        assert "· TA 住的地方：临江市" in wo1["preview"] and "同一座" not in wo1["preview"]
        assert "（待定）" in wo1["preview"] and wo1["done"] is False
        assert "地理关系" in H.last["world"]["sys"] and "异地" in H.last["world"]["sys"]
        H.queues["world"] = [
            {"say": "好，你住云州市。这样世界观就齐了，你看左边预览，满意点「确定，写入设定」。",
             "changes": {"far": "云州市"}, "options": [], "done": True}]
        wo2 = s.guide_world(mode="answer", answer="云州市", world_mode="one", geo="nearby",
                            previous=wo1["draft"], edited_preview=wo1["preview"], history=[], **prov)
        assert wo2["done"] and wo2["options"] == [] and "（待定）" not in wo2["preview"]
        assert wo2["draft"]["near"] == "临江市" and wo2["draft"]["far"] == "云州市" and wo2["draft"]["geo"] == "nearby"
        assert "同一个世界" in wo2["preview"] and "两边的门" not in wo2["preview"]
        print("[W5] world 同一个世界(异地) 问答 + 收尾 OK")
        # 接口挂 + 第一次回答 → 默认补齐
        wbad = s.guide_world(mode="answer", answer="随便", world_mode="two", geo="same_city",
                             previous=None, edited_preview="", history=[], provider="no_such_prov", api_key="")
        assert wbad["ok"] and wbad["fallback"] and wbad["done"] and wbad["draft"]["gate"] == "门" and "（待定）" not in wbad["preview"]
        print("[W6] world 接口失败兜底 OK")

        # ================= ⑥ 生活词表 =================
        persona_draft = r4["draft"]
        persona_prev = r4["preview"]
        ol = s.guide_lexicon(mode="open", persona=persona_draft, persona_preview=persona_prev)
        assert ol["ok"] and any(o.get("default") for o in ol["options"]) and "阿棠" in ol["say"]
        H.queues["lex"] = [
            {"say": "我从她的设定里挑了三个：修表铺、海堤、旧怀表。你看看合不合适，想换哪个直接说；满意就点「确定，写入设定」。",
             "changes": {"add": ["修表铺", "海堤", "旧怀表"], "why": "都来自阿棠的工作和日常。"},
             "options": [], "done": True},
        ]
        l1 = s.guide_lexicon(mode="answer", answer="直接从 TA 的设定里挑", previous=None, edited_preview="",
                             history=[], persona=persona_draft, persona_preview=persona_prev, **prov)
        assert l1["ok"] and not l1["fallback"], l1
        assert "角色设定" in H.last["lex"]["user"] and "修表铺" in H.last["lex"]["user"]
        assert l1["draft"]["anchors"] == ["修表铺", "海堤", "旧怀表"] and l1["done"] is True and l1["options"] == []
        assert "· 修表铺" in l1["preview"] and "说明：" in l1["preview"]
        assert l1["diff_stats"]["add"] >= 3
        print("[L1] lexicon 第1答 → 写入 3 个词 + 自动收尾 OK | changed =", l1["changed"])

        H.queues["lex"] = [
            {"say": "换好了：去掉「海堤」，加上「老茶馆」，现在是修表铺、旧怀表、老茶馆。满意就点「确定，写入设定」。",
             "changes": {"remove": ["海堤"], "add": ["老茶馆"]}, "options": [], "done": True},
        ]
        l2 = s.guide_lexicon(mode="answer", answer="海堤去掉，加上老茶馆", previous=l1["draft"],
                             edited_preview=l1["preview"], history=[], persona=persona_draft,
                             persona_preview=persona_prev, **prov)
        assert l2["draft"]["anchors"] == ["修表铺", "旧怀表", "老茶馆"], l2["draft"]["anchors"]
        assert "删除「海堤」" in l2["changed"] and "新增「老茶馆」" in l2["changed"]
        assert any(op["t"] == "del" and "海堤" in op["text"] for op in l2["diff"])
        assert any(op["t"] == "add" and "老茶馆" in op["text"] for op in l2["diff"])
        assert any(op["t"] == "ctx" and "修表铺" in op["text"] for op in l2["diff"])
        print("[L2] lexicon 后续增删 → 定点改 + diff 位置 OK | changed =", l2["changed"])

        # finish 补齐（只有 1 个词时）
        H.queues["lex"] = [{"say": "好，按默认补齐。", "changes": {}, "options": [], "done": False}]
        l3 = s.guide_lexicon(mode="answer", answer="", finish=True, previous={"anchors": ["修表铺"], "why": ""},
                             edited_preview=s.preview_lexicon({"anchors": ["修表铺"], "why": ""}), history=[],
                             persona=persona_draft, persona_preview=persona_prev, **prov)
        assert l3["done"] and l3["options"] == [] and len(l3["draft"]["anchors"]) >= 3 and "（还没有词）" not in l3["preview"]
        print("[L3] lexicon finish 补齐 OK:", l3["draft"]["anchors"])

        lbad = s.guide_lexicon(mode="answer", answer="默认", previous=None, edited_preview="", history=[],
                               persona=persona_draft, persona_preview=persona_prev,
                               provider="no_such_prov", api_key="")
        assert lbad["ok"] and lbad["fallback"] and lbad["done"] and len(lbad["draft"]["anchors"]) >= 3
        print("[L4] lexicon 接口失败兜底 OK:", lbad["draft"]["anchors"])

        print("ALL_INTERVIEW_TESTS_PASSED")
    finally:
        srv.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()