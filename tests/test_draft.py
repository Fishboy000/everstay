# -*- coding: utf-8 -*-
"""临时副本测试：draft_* 的 AI 路径（本地假接口）+ 兜底路径 + run() 落地。"""
import json, os, shutil, sys, tempfile, threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]


class H(BaseHTTPRequestHandler):
    mode = "persona"
    last_messages = None
    def log_message(self, *a):
        pass
    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        H.last_messages = body["messages"]
        sys_p = body["messages"][0]["content"]
        if "角色的完整设定" in sys_p:
            content = json.dumps({
                "say": "我按你的方向写了一版修表铺学徒，你看看哪里要改。",
                "name": "阿棠", "short_name": "棠棠", "call_user": "阿宁",
                "age_text": "23 岁", "job": "老城区修表铺的学徒",
                "identity_line": "你是阿棠，慢热但认死理，熟了以后嘴很碎。",
                "traits": "- 慢热\n- 认死理", "daily": "- 上午修表\n- 傍晚去河边",
                "likes": "旧钟、雨后、糖炒栗子", "dislikes": "人多的饭局",
                "speech": "- 短句\n- 偶尔反问", "relation": "- 认识两年了，半熟不熟的朋友",
                "boundaries": "- 不提前任",
                "gender": "女", "look": "总穿深色外套，手指常年有机油印子",
                "city": "老城区的巷子里，住铺子后头的小屋", "origin": "- 小时候跟着爷爷在修表铺长大",
                "family": "- 爷爷留下的铺子，父母在外地", "flaws": "- 嘴硬，不肯先低头",
                "emotions": "- 烦的时候话变少，一个人擦工具", "samples": "刚修好一块表，秒针总算肯走了。\n你吃饭没？",
                "acquaintance": "- 你拿一块旧怀表来修，她嫌你催得急，后来还是熬夜修好了",
                "care": "- 不直说关心，但会记得你上次提过的表带尺寸",
                "memories": "- 第一次见面那块修不好的旧怀表",
                "life_radius": "修表铺、河边、旧钟市场", "life_scenes": "- 在铺子里拆机芯\n- 傍晚去河边走一圈",
                "life_objects": "放大镜、镊子、旧怀表", "life_people": "隔壁修鞋的老周、一只花猫",
            }, ensure_ascii=False)
            content = "```json\n" + content + "\n```"
        elif "帮用户定「世界观」" in sys_p:
            content = json.dumps({"say": "我按海边小城定了云港、雾城和渡月门。", "near": "云港", "far": "雾城", "gate": "渡月门",
                                  "summary": "两个城隔着一片海，只有阿棠能推开渡月门。"}, ensure_ascii=False)
        else:
            content = json.dumps({"say": "从日常里挑了修表铺、河边、旧钟。", "anchors": ["修表铺", "河边", "旧钟"], "why": "从日常里挑的。"}, ensure_ascii=False)
        out = {"choices": [{"message": {"content": content}, "finish_reason": "stop"}]}
        data = json.dumps(out, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def main():
    srv = HTTPServer(("127.0.0.1", 0), H)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    tmp = Path(tempfile.mkdtemp(prefix="setup_draft_"))
    try:
        shutil.copy2(SRC / "setup.py", tmp / "setup.py")
        shutil.copytree(SRC / "api_brain", tmp / "api_brain",
                        ignore=shutil.ignore_patterns("brain.log*", "*.log", "__pycache__"))
        ex = SRC / "companion-ui" / "人格示例"
        if ex.exists():
            shutil.copytree(ex, tmp / "companion-ui" / "人格示例")
        # 模拟一份 mock provider
        (tmp / "api_brain" / "providers" / "mock.json").write_text(json.dumps({
            "label": "Mock", "base_url": f"http://127.0.0.1:{port}/v1", "api_key": "",
            "model": "mock-model", "json_mode": True,
        }, ensure_ascii=False), encoding="utf-8")
        # 移除 deepseek 的 key，测无 key 兜底
        dp = tmp / "api_brain" / "providers" / "deepseek.json"
        if dp.exists():
            d = json.loads(dp.read_text(encoding="utf-8"))
            d["api_key"] = ""
            dp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")

        sys.path.insert(0, str(tmp))
        import setup as s
        assert Path(s.__file__).resolve().parent == tmp.resolve(), s.__file__

        # ---- 1. AI 路径（本地假接口）----
        r1 = s.draft_persona(direction="修表铺学徒,慢热", name="", user_name="阿宁",
                             provider="mock", api_key="")
        assert r1["ok"] and not r1["fallback"], r1
        assert r1["say"] and "修表" in r1["say"], r1["say"]
        assert r1["assistant_content"] and "阿棠" in r1["assistant_content"]
        assert r1["draft"]["name"] == "阿棠" and r1["draft"]["call_user"] == "阿宁"
        assert "阿棠" in r1["preview"] and "修表" in r1["preview"]
        assert "遇见" in r1["preview"] and "来路" in r1["preview"] and "口吻示例" in r1["preview"], r1["preview"][:200]
        assert r1["draft"]["acquaintance"] and r1["draft"]["family"] and r1["draft"]["life_radius"]
        print("[1] persona AI 路径 OK，say =", r1["say"], "| 预览长度", len(r1["preview"]))

        hist = [
            {"role": "user", "content": "修表铺学徒,慢热"},
            {"role": "assistant", "content": r1["assistant_content"]},
        ]
        r1b = s.draft_persona(history=hist, previous=r1["draft"],
                              feedback="把工作换成甜品师", provider="mock", api_key="")
        assert r1b["ok"] and r1b["draft"]["name"] == "阿棠" and r1b["say"], r1b
        # 校验：注入 = 引导身份 system + 对话历史 + 当前意见；历史确实带上了
        msgs = H.last_messages
        assert "初始化引导助手" in msgs[0]["content"], msgs[0]["content"][:60]
        assert [m["role"] for m in msgs] == ["system", "user", "assistant", "user"], [m["role"] for m in msgs]
        assert "把工作换成甜品师" in msgs[-1]["content"]
        print("[1b] persona 多轮调整路径 OK；注入角色序列 =", [m["role"] for m in msgs])

        r2 = s.draft_world(direction="海边小城", provider="mock", api_key="")
        assert r2["ok"] and not r2["fallback"] and r2["draft"]["gate"] == "渡月门", r2
        assert "云港" in r2["preview"] and r2["say"]
        print("[2] world AI 路径 OK")

        r3 = s.draft_lexicon(direction="", persona=r1["draft"], provider="mock", api_key="")
        assert r3["ok"] and not r3["fallback"] and r3["draft"]["anchors"] == ["修表铺", "河边", "旧钟"], r3
        assert r3["say"]
        print("[3] lexicon AI 路径 OK")

        # ---- 2. 不可用（lmstudio 没配 model，直接兜底，不发网络请求）----
        f1 = s.draft_persona(direction="安静的女生", name="小满", user_name="阿宁",
                             provider="lmstudio", api_key="")
        assert f1["ok"] and f1["fallback"] and f1["draft"]["name"] == "小满", f1
        assert "小满" in f1["preview"] and f1["note"]
        print("[4] persona 兜底 OK:", f1["note"][:40])

        f2 = s.draft_world(direction="", provider="lmstudio", api_key="")
        assert f2["ok"] and f2["fallback"] and f2["draft"]["near"] == "这边", f2
        assert "这边" in f2["preview"]
        print("[5] world 兜底 OK")

        f3 = s.draft_lexicon(direction="看云, 旧书市", provider="lmstudio", api_key="")
        assert f3["ok"] and f3["fallback"] and f3["draft"]["anchors"] == ["看云", "旧书市"], f3
        print("[6] lexicon 兜底 OK:", f3["preview"].splitlines()[0])

        # 拼错的 JSON 解析
        assert s._parse_json_obj('前言{"a":1}后话') == {"a": 1}
        print("[7] JSON 抽取 OK")

        # ---- 3. 用草稿结果走 run() 落地 ----
        flat = s._persona_flat(r1["draft"], "阿宁")
        answers = dict(flat)
        answers.update({
            "provider": "mock", "api_key": "",
            "user_pronoun": "他", "user_profile_line": "喜欢安静",
            "world_near": r2["draft"]["near"], "world_far": r2["draft"]["far"],
            "world_gate": r2["draft"]["gate"], "world_mode": "two",
            "anchor_words": r3["draft"]["anchors"],
            "proactive_enabled": True, "proactive_window_start": "08:00",
            "proactive_window_end": "23:00", "proactive_max_per_day": "5",
            "plugin_warp": True, "plugin_qq": False, "plugin_phone": True,
            "plugin_memory": True, "plugin_background": False,
        })
        persona = s.run(answers)
        assert persona["name"] == "阿棠", persona
        md = (tmp / "companion-ui" / "人格" / "设定.md").read_text(encoding="utf-8")
        assert "阿棠" in md and "修表" in md and "「阿宁」" in md, md[:300]
        assert "## 遇见" in md and "## 来路" in md and "## 口吻示例" in md and "## 情绪" in md, md[-400:]
        pdir = tmp / "companion-ui" / "人格"
        assert (pdir / "生活锚点.md").exists() and "- 作息：" in (pdir / "生活锚点.md").read_text(encoding="utf-8")
        life_md = (pdir / "生活素材.md").read_text(encoding="utf-8")
        for sec in ("## 取材范围", "## 允许人物", "## 场景例", "## 物件例", "## 家人与宠物"):
            assert sec in life_md, sec
        assert "修表铺" in life_md and "示例角色" not in life_md and "图书馆" not in life_md
        assert (tmp / "companion-ui" / "记忆" / "记忆网络.json").exists()
        print("   设定.md / 生活锚点.md / 生活素材.md 结构 OK；记忆在 companion-ui/记忆/（与人格并列）")
        cfg = json.loads((tmp / "api_brain" / "brain_config.json").read_text(encoding="utf-8"))
        assert cfg["persona"] == "阿棠" and cfg["provider"] == "mock"
        w = json.loads((tmp / "api_brain" / "world.json").read_text(encoding="utf-8"))
        assert w["worlds"]["gate"] == "渡月门", w["worlds"]
        lex = json.loads((tmp / "api_brain" / "instance_lexicon.json").read_text(encoding="utf-8"))
        assert lex["anchor_words"] == ["修表铺", "河边", "旧钟"], lex["anchor_words"]
        print("[8] run() 落地 OK:", persona.get("_written"))
        print("ALL_DRAFT_TESTS_PASSED")
    finally:
        srv.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()