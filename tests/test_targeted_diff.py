# -*- coding: utf-8 -*-
"""测试：引导 AI 调整 = 定点小版块改写 + 行级对照 diff（临时副本 + mock 接口）。"""
import json, shutil, sys, tempfile, threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]


class H(BaseHTTPRequestHandler):
    last = {}
    mode = {"persona": "edits", "world": "changes", "lex": "changes", "empty": False}
    def log_message(self, *a): pass
    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        msgs = body.get("messages") or []
        sys_p = msgs[0]["content"] if msgs else ""
        user_p = msgs[-1]["content"] if msgs else ""
        H.last = {"sys": sys_p, "user": user_p, "roles": [m.get("role") for m in msgs]}
        if "角色的完整设定" in sys_p:
            board = "persona"
        elif "这次要帮用户定「世界观」" in sys_p:
            board = "world"
        elif "生活锚词" in sys_p:
            board = "lex"
        else:
            board = "?"
        if board == "persona":
            if H.mode["persona"] == "legacy":
                content = json.dumps({"say": "整版兼容返回。", "name": "小满", "short_name": "小满", "call_user": "阿宁",
                                      "gender": "女", "age_text": "27 岁", "look": "短发", "city": "海边小城",
                                      "job": "甜品店店主", "identity_line": "你是小满，慢热。", "origin": "- 从小在花圃长大",
                                      "family": "- 父母在老家", "traits": "- 外向，自来熟", "flaws": "- 嘴硬",
                                      "emotions": "- 开心话多", "daily": "- 上午做甜品", "likes": "旧钟、甜品",
                                      "dislikes": "饭局", "speech": "- 短句", "samples": "刚出炉。",
                                      "acquaintance": "- 你每周来买花认识的", "relation": "- 半熟不熟",
                                      "care": "- 记得你的口味", "memories": "- 第一次来店里", "boundaries": "- 不提前任",
                                      "life_radius": "甜品店、河边", "life_scenes": "- 烤蛋糕", "life_objects": "烤箱",
                                      "life_people": "店员小林"}, ensure_ascii=False)
            elif H.mode.get("empty"):
                content = json.dumps({"say": "只是问个问题，不用改。", "edits": []}, ensure_ascii=False)
            else:
                content = json.dumps({"say": "把性格改得更外向了，其他小节没动。",
                                      "edits": [
                                          {"section": "性格", "content": "- 自来熟，进店三分钟就能聊上。\n- 嘴硬但热心。"},
                                          {"section": "补充设定", "op": "add", "content": "- 怕打雷。"},
                                      ]}, ensure_ascii=False)
        elif board == "world":
            if H.mode["world"] == "legacy":
                content = json.dumps({"say": "改名了。", "mode": "two", "near": "云港", "far": "雾城", "gate": "星门",
                                      "summary": "两座隔着海的城市，星门只在夜里亮。"}, ensure_ascii=False)
            else:
                content = json.dumps({"say": "把门改叫星门了，两个世界名字没动。",
                                      "changes": {"gate": "星门"}}, ensure_ascii=False)
        else:
            if H.mode["lex"] == "legacy":
                content = json.dumps({"say": "换好了。", "anchors": ["修表铺", "老茶馆"], "why": "换成了老茶馆"}, ensure_ascii=False)
            else:
                content = json.dumps({"say": "去掉了看云，加上老茶馆。",
                                      "changes": {"remove": ["看云"], "add": ["老茶馆"]}}, ensure_ascii=False)
        data = json.dumps({"choices": [{"message": {"content": content}}]}, ensure_ascii=False).encode("utf-8")
        self.send_response(200); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)


def main():
    srv = HTTPServer(("127.0.0.1", 0), H)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    tmp = Path(tempfile.mkdtemp(prefix="setup_tdiff_"))
    try:
        shutil.copy2(SRC / "setup.py", tmp / "setup.py")
        shutil.copytree(SRC / "api_brain", tmp / "api_brain", ignore=shutil.ignore_patterns("__pycache__"))
        for f in ("brain_config.json", "instance_lexicon.json"):
            fp = tmp / "api_brain" / f
            if fp.exists(): fp.unlink()
        for fp in (tmp / "api_brain" / "personas").glob("*.json"):
            if fp.name != "_example.json": fp.unlink()
        (tmp / "api_brain" / "providers" / "mock.json").write_text(json.dumps({
            "name": "mock", "base_url": f"http://127.0.0.1:{port}/v1", "api_key": "", "model": "mock-model",
            "type": "openai_compatible"}, ensure_ascii=False), encoding="utf-8")
        sys.path.insert(0, str(tmp))
        import setup as s
        prov = dict(provider="mock", api_key="")

        # ---------- 1. 首轮生成 ----------
        g = s.draft_persona(direction="安静花店店主", name="小满", user_name="阿宁", **prov)
        # mock 首轮 persona 也返回 edits 格式 → 不是 full persona；应走兼容失败/不变？首轮分支要求完整字段：
        # 这里 mock 无脑返回 edits，首轮会 normal 成 fallback 字段；只看结构存在即可
        assert g["ok"] and "preview" in g and g["diff"] == []
        # 手工造一份首版预览（模拟真实首轮）
        d0 = s._persona_fallback("安静花店店主", "小满", "阿宁")
        d0.update({"name": "小满", "short_name": "小满", "call_user": "阿宁", "gender": "女", "age_text": "26 岁",
                   "look": "短发", "city": "老巷子", "job": "花店店主", "identity_line": "你是小满，慢热但记人。",
                   "origin": "- 从小在花圃长大", "family": "- 父母在老家", "traits": "- 慢热\n- 嘴硬心软",
                   "flaws": "- 偶尔转移话题", "emotions": "- 烦了话少", "daily": "- 上午看店",
                   "likes": "旧钟、雨天", "dislikes": "饭局", "speech": "- 短句", "samples": "刚包好花。",
                   "acquaintance": "- 你每周来买花认识的", "relation": "- 半熟不熟", "care": "- 记得你的花",
                   "memories": "- 第一次买花", "boundaries": "- 不提前任",
                   "life_radius": "花店、河边", "life_scenes": "- 修剪花枝", "life_objects": "剪刀、围裙",
                   "life_people": "店员阿青、橘猫团子"})
        base_md = s.preview_persona(d0, "阿宁")
        # 模拟用户在预览里手改了一句（来路）
        base_md = base_md.replace("- 从小在花圃长大", "- 从小在花圃长大（这句是我手改的）")
        assert "这句是我手改的" in base_md

        # ---------- 2. persona 调整：定点 edits ----------
        r = s.draft_persona(direction="安静花店店主", user_name="阿宁", feedback="性格改外向一点",
                            previous=d0, edited_preview=base_md, **prov)
        assert r["ok"] and not r["fallback"], r
        assert "定点改写" in H.last["user"] and "性格改外向一点" in H.last["user"] and "这句是我手改的" in H.last["user"]
        pv = r["preview"]
        assert "自来熟，进店三分钟就能聊上。" in pv and "慢热" not in pv.split("## 性格")[1].split("##")[0]
        assert "这句是我手改的" in pv, "未涉及小节里用户手改的内容必须原样保留"
        assert "## 补充设定" in pv and "怕打雷" in pv and pv.strip().endswith("- 怕打雷。")
        assert "## 家庭" in pv and "- 父母在老家" in pv and "- 住哪儿：老巷子。" in pv  # 未改小节原样
        assert r["changed"] == ["性格", "补充设定"], r["changed"]
        st = r["diff_stats"]
        assert st["add"] >= 2 and st["del"] >= 1, st
        assert any(op["t"] == "del" and op["text"].startswith("- 慢热") and op.get("segs") for op in r["diff"])
        assert any(op["t"] == "add" and "自来熟" in op["text"] and any(sg["t"] == "chg" for sg in op.get("segs", [])) for op in r["diff"])
        # draft 字段同步 + life_* 保留
        assert r["draft"]["traits"].startswith("- 自来熟") and r["draft"]["family"] == "- 父母在老家"
        assert r["draft"]["life_people"] == "店员阿青、橘猫团子" and r["draft"]["life_radius"] == "花店、河边", r["draft"]
        assert r["draft"]["origin"] == "- 从小在花圃长大（这句是我手改的）"
        print("[1] persona 定点改写 OK | changed =", r["changed"], "| diff stats =", st)

        # ---------- 3. 用户名别名 section & delete ----------
        pv2, changed2, applied2 = s.apply_persona_md_edits(
            pv, [{"section": "关系", "content": "- 现在是很熟的朋友。"}, {"section": "补充设定", "op": "delete"}])
        assert "## 关系" in pv2 and "- 现在是很熟的朋友。" in pv2 and "- 半熟不熟" not in pv2
        assert "## 补充设定" not in pv2 and "怕打雷" not in pv2
        assert changed2 == ["关系", "补充设定"], changed2
        print("[2] 别名映射(关系→关系) + delete 节 OK")

        # ---------- 4. 空 edits = 不改 ----------
        H.mode["empty"] = True
        r0 = s.draft_persona(direction="x", user_name="阿宁", feedback="这句是不是太重复了？",
                             previous=d0, edited_preview=base_md, **prov)
        assert r0["preview"] == base_md.strip() and r0["diff"] == [] and r0["changed"] == []
        H.mode["empty"] = False
        print("[3] 空 edits → 预览不变、无对照 OK")

        # ---------- 5. 手改预览 → 写入（手改+AI改动一起落盘） ----------
        ans = s._persona_flat(r["draft"], "阿宁")
        ans.update({"persona_preview_text": pv, "user_name": "阿宁", "user_gender": "男"})
        wr = s.write_board("persona", ans)
        assert wr["ok"], wr
        md_file = tmp / "companion-ui" / "人格" / "设定.md"
        assert md_file.read_text(encoding="utf-8").strip() == pv.strip()
        assert "这句是我手改的" in md_file.read_text(encoding="utf-8")
        assert "自来熟" in md_file.read_text(encoding="utf-8")
        print("[4] 定点改写后的预览写入 OK（md 原样写进 设定.md）")

        # ---------- 6. legacy 整版返回：对照仍能定位改动 ----------
        H.mode["persona"] = "legacy"
        rl = s.draft_persona(direction="x", user_name="阿宁", feedback="改成外向一点，住海边",
                             previous=d0, edited_preview=base_md, **prov)
        assert rl["ok"] and rl["diff_stats"]["add"] > 0 and "外向，自来熟" in rl["preview"]
        assert "性格" in rl["changed"] and "基础信息" in rl["changed"], rl["changed"]
        H.mode["persona"] = "edits"
        print("[5] legacy 整版返回兼容 OK | changed =", rl["changed"])

        # ---------- 7. 世界观点定字段 ----------
        wd0 = {"mode": "two", "near": "这边", "far": "那边", "gate": "门", "summary": "两个世界，一扇门。"}
        wbase = s.preview_world(wd0)
        rw = s.draft_world(feedback="门改叫星门", previous=wd0, edited_preview=wbase, **prov)
        assert rw["ok"] and not rw["fallback"]
        assert "只回要改的字段" in H.last["user"] and "门改叫星门" in H.last["user"]
        assert rw["draft"]["gate"] == "星门" and rw["draft"]["near"] == "这边" and rw["draft"]["far"] == "那边"
        assert rw["draft"]["summary"] == "两个世界，一扇门。"
        assert rw["changed"] == ["两边的门"], rw["changed"]
        assert rw["diff_stats"] == {"add": 1, "del": 1}, rw["diff_stats"]
        assert any(op["t"] == "del" and "门" in op["text"] for op in rw["diff"])
        # legacy 整版字段
        H.mode["world"] = "legacy"
        rw2 = s.draft_world(feedback="全改", previous=wd0, edited_preview=wbase, **prov)
        assert rw2["draft"]["near"] == "云港" and rw2["draft"]["gate"] == "星门" and rw2["draft"]["summary"].startswith("两座")
        assert len(rw2["changed"]) >= 3 and rw2["diff_stats"]["add"] >= 3
        # 写入
        wrw = s.write_board("world", {"world_near": "这边", "world_far": "那边", "world_gate": "门", "world_preview_text": rw["preview"]})
        assert wrw["ok"]
        wjson = json.loads((tmp / "api_brain" / "world.json").read_text(encoding="utf-8"))
        assert wjson["worlds"]["gate"] == "星门"
        H.mode["world"] = "changes"
        print("[6] 世界观点定字段 OK | changed =", rw["changed"], "| stats =", rw["diff_stats"])

        # ---------- 8. 词表 add/remove ----------
        ld0 = {"anchors": ["修表铺", "看云", "旧钟"], "why": "挑了几个"}
        lbase = s.preview_lexicon(ld0)
        rl2 = s.draft_lexicon(feedback="去掉看云，加上老茶馆", previous=ld0, edited_preview=lbase, **prov)
        assert rl2["ok"] and not rl2["fallback"]
        assert "只回要增删的词" in H.last["user"]
        assert rl2["draft"]["anchors"] == ["修表铺", "旧钟", "老茶馆"], rl2["draft"]["anchors"]
        assert rl2["draft"]["why"] == "挑了几个"
        assert "删除「看云」" in rl2["changed"] and "新增「老茶馆」" in rl2["changed"], rl2["changed"]
        assert rl2["diff_stats"]["add"] >= 1 and rl2["diff_stats"]["del"] >= 1
        H.mode["lex"] = "legacy"
        rl3 = s.draft_lexicon(feedback="换掉", previous=ld0, edited_preview=lbase, **prov)
        assert rl3["draft"]["anchors"] == ["修表铺", "老茶馆"] and rl3["draft"]["why"] == "换成了老茶馆"
        assert "删除「看云」" in rl3["changed"] and "新增「老茶馆」" in rl3["changed"] and "说明" in rl3["changed"]
        H.mode["lex"] = "changes"
        print("[7] 生活词表 add/remove OK | changed =", rl2["changed"])

        print("ALL_TARGETED_DIFF_TESTS_PASSED")
    finally:
        srv.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()