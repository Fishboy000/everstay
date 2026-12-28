# -*- coding: utf-8 -*-
"""临时副本测试：预览手改 → 写入 / 讨论调整保留手改。"""
import json, shutil, sys, tempfile, threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]


class H(BaseHTTPRequestHandler):
    last_user = ""
    def log_message(self, *a): pass
    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        msgs = body.get("messages") or []
        sys_p = msgs[0]["content"] if msgs else ""
        H.last_user = msgs[-1]["content"] if msgs else ""
        if "角色的完整设定" in sys_p:
            content = json.dumps({"say": "好，按你的意见把年龄改成了 30 岁，其他保留。",
                                  "name": "阿棠", "short_name": "棠棠", "call_user": "阿宁",
                                  "gender": "女", "age_text": "30 岁", "look": "短发，手指有机油印",
                                  "city": "海边小城", "job": "修表铺学徒",
                                  "identity_line": "你是阿棠，慢热但认死理。",
                                  "origin": "- 跟爷爷在修表铺长大", "family": "- 父母在外地",
                                  "traits": "- 慢热", "flaws": "- 嘴硬", "emotions": "- 烦了话少",
                                  "daily": "- 上午修表", "likes": "旧钟、雨天", "dislikes": "饭局",
                                  "speech": "- 短句", "samples": "刚修好一块表。",
                                  "acquaintance": "- 你拿旧怀表来修认识的", "relation": "- 半熟不熟的朋友",
                                  "care": "- 记得你的表带尺寸", "memories": "- 第一次修表",
                                  "boundaries": "- 不提前任",
                                  "life_radius": "修表铺、河边", "life_scenes": "- 拆机芯",
                                  "life_objects": "放大镜、旧怀表", "life_people": "隔壁老周、花猫"},
                                 ensure_ascii=False)
        else:
            content = json.dumps({"say": "ok", "near": "这边", "far": "那边", "gate": "门", "summary": "x"}, ensure_ascii=False)
        data = json.dumps({"choices": [{"message": {"content": content}}]}, ensure_ascii=False).encode("utf-8")
        self.send_response(200); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)


def main():
    srv = HTTPServer(("127.0.0.1", 0), H)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    tmp = Path(tempfile.mkdtemp(prefix="setup_preview_"))
    try:
        shutil.copy2(SRC / "setup.py", tmp / "setup.py")
        shutil.copytree(SRC / "api_brain", tmp / "api_brain",
                        ignore=shutil.ignore_patterns("brain.log*", "*.log", "__pycache__"))
        ex = SRC / "companion-ui" / "人格示例"
        if ex.exists():
            shutil.copytree(ex, tmp / "companion-ui" / "人格示例")
        for fn in ("brain_config.json", "instance_lexicon.json"):
            fp = tmp / "api_brain" / fn
            if fp.exists(): fp.unlink()
        for fp in (tmp / "api_brain" / "personas").glob("*.json"):
            if fp.name != "_example.json": fp.unlink()
        (tmp / "api_brain" / "providers" / "mock.json").write_text(json.dumps({
            "label": "Mock", "base_url": f"http://127.0.0.1:{port}/v1", "api_key": "",
            "model": "mock-model"}, ensure_ascii=False), encoding="utf-8")
        sys.path.insert(0, str(tmp))
        import setup as s
        assert Path(s.__file__).resolve().parent == tmp.resolve()

        # ---- 1. 预览 md 反向解析（模拟用户手改）----
        flat0 = s._persona_flat(s._persona_fallback("花店店主", "小满", "阿宁"), "阿宁")
        flat0.update({"persona_gender": "女", "persona_age_text": "26 岁", "persona_look": "短发",
                      "persona_city": "老巷子", "persona_job": "花店店主",
                      "persona_origin": "- 从小在花圃长大", "persona_traits": "- 嘴硬心软",
                      "persona_acquaintance": "- 你每周来买花认识的"})
        md = s.render_persona_md("小满", flat0)
        edited = md.replace("小满", "阿棠").replace("26 岁", "27 岁").replace("花店店主", "甜品店店主").replace("老巷子", "海边小城")
        edited += "\n## 补充设定\n- 怕打雷\n"  # 用户自己加的节
        parsed = s.parse_persona_preview_draft(edited)
        assert parsed["name"] == "阿棠" and parsed["age_text"] == "27 岁" and parsed["job"] == "甜品店店主"
        assert parsed["city"] == "海边小城" and parsed["call_user"] == "阿宁", parsed["call_user"]
        print("[1] 预览反向解析 OK:", parsed["name"], parsed["age_text"], parsed["job"], parsed["city"])

        # ---- 2. 讨论调整：后端把用户手改的预览作为基础带给 AI ----
        r = s.draft_persona(direction="安静花店店主", name="", user_name="阿宁",
                            history=[{"role": "user", "content": "安静花店店主"}],
                            previous={"name": "小满", "age_text": "26 岁", "city": "老巷子", "job": "花店店主"},
                            feedback="把年龄改成 30 岁，其他保留",
                            edited_preview=edited, provider="mock", api_key="")
        assert r["ok"] and not r["fallback"], r
        u = H.last_user
        assert "当前设定预览" in u and "定点改写" in u and "甜品店店主" in u and "海边小城" in u and "怕打雷" in u, u[:400]
        assert "把年龄改成 30 岁" in u
        assert r["draft"]["age_text"] == "30 岁" and "海边小城" in r["preview"]
        print("[2] 讨论调整携带手改预览 OK；新预览含手改内容:", "海边小城" in r["preview"], "| 年龄:", r["draft"]["age_text"])

        # ---- 3. 手改预览 → 写入设定：md 原样写、json/设定.md 按解析后的字段 ----
        ans = s._persona_flat({"name": "小满", "age_text": "26 岁", "job": "花店店主"}, "阿宁")
        ans.update({"persona_preview_text": edited, "user_name": "阿宁", "user_gender": "男"})
        r = s.write_board("persona", ans)
        assert r["ok"], r
        d = tmp / "companion-ui" / "人格"
        md_written = (d / "设定.md").read_text(encoding="utf-8")
        assert md_written.strip() == edited.strip(), "手改后的预览应原样写进人格设定.md"
        assert "甜品店店主" in md_written and "海边小城" in md_written and "27 岁" in md_written, md_written[:400]
        assert (d / "生活锚点.md").exists() and (d / "生活素材.md").exists()
        pj = json.loads((tmp / "api_brain" / "personas" / "阿棠.json").read_text(encoding="utf-8"))
        assert pj["name"] == "阿棠" and pj["identity_line"] == parsed["identity_line"], pj
        print("[3] persona 手改预览写入 OK（设定.md 原样 + 生活锚点/生活素材 + persona json 同步解析字段）")

        # ---- 4. world / lexicon 手改预览写入 ----
        wtext = ("世界观 · 两个世界 + 一扇门\n\n· TA 住的世界：云港\n· 你住的世界：雾城\n"
                 "· 两边的门：渡月门（只有 TA 能开）\n\n说明：隔着海的両座城")
        r = s.write_board("world", {"world_near": "这边", "world_far": "那边", "world_gate": "门",
                                    "world_preview_text": wtext})
        assert r["ok"], r
        w = json.loads((tmp / "api_brain" / "world.json").read_text(encoding="utf-8"))
        assert w["worlds"] == {"near": "云港", "far": "雾城", "gate": "渡月门"}, w["worlds"]
        ltext = "生活锚词（2 个）\n· 修表铺\n· 河边\n\n说明：手改后的"
        r = s.write_board("lexicon", {"anchor_words": ["看云"], "lexicon_preview_text": ltext})
        assert r["ok"] and "api_brain/instance_lexicon.json" in r["written"], r
        lx = json.loads((tmp / "api_brain" / "instance_lexicon.json").read_text(encoding="utf-8"))
        assert lx["anchor_words"] == ["修表铺", "河边"], lx["anchor_words"]
        print("[4] world / lexicon 手改预览写入 OK:", w["worlds"], lx["anchor_words"])

        # ---- 5. 最终 run() 也尊重预览文本 ----
        ans2 = dict(ans)
        ans2.update({"provider": "mock", "world_preview_text": wtext, "lexicon_preview_text": ltext,
                     "anchor_words": ["看云"], "persona_preview_text": edited})
        p = s.run(ans2)
        assert p["name"] == "阿棠"
        assert (tmp / "companion-ui" / "人格" / "设定.md").read_text(encoding="utf-8").strip() == edited.strip()
        w2 = json.loads((tmp / "api_brain" / "world.json").read_text(encoding="utf-8"))
        assert w2["worlds"]["gate"] == "渡月门"
        lx2 = json.loads((tmp / "api_brain" / "instance_lexicon.json").read_text(encoding="utf-8"))
        assert lx2["anchor_words"] == ["修表铺", "河边"]
        print("[5] 最终 run() 保留手改预览内容 OK")
        print("ALL_PREVIEW_EDIT_TESTS_PASSED")
    finally:
        srv.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()