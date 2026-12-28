# -*- coding: utf-8 -*-
"""测试：生活词表「整套字段」—— 覆盖实例词表的各个方面（锚词/别名/活树/活动判定/状态锚点/方言词…）
1) 本地兜底模板字段齐全；2) 模型输出收敛 + 自定义生活面（学业）不丢；
3) 预览 ↔ 反向解析往返一致；4) 写入不再沿用示例角色（小满）的词表内容；
5) guide_lexicon 收尾自动补齐整套 + 改锚词后重新补齐 + 接口失败保留上一版。
"""
import json, shutil, sys, tempfile, threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]

ALL_KEYS = ["generic_tags_extra", "aliases", "sf_act_table", "life_tree", "life_face_words",
            "hook_stop3", "ttl_long_hints", "fixed_event_hints", "timeliness_seed", "anchor_state_keys"]


class H(BaseHTTPRequestHandler):
    queues = {"lex": [], "full": []}
    last = {}
    def log_message(self, *a): pass
    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        msgs = body.get("messages") or []
        sys_p = msgs[0]["content"] if msgs else ""
        user_p = msgs[-1]["content"] if msgs else ""
        if "这次要把整套" in sys_p:
            board = "full"
        elif "把「生活锚词」定下来" in sys_p:
            board = "lex"
        else:
            board = "?"
        H.last[board] = {"sys": sys_p, "user": user_p}
        q = H.queues.get(board) or []
        if not q:
            self.send_response(500); self.end_headers(); self.wfile.write(b"no mock queued"); return
        item = q.pop(0)
        content = item if isinstance(item, str) else json.dumps(item, ensure_ascii=False)
        data = json.dumps({"choices": [{"message": {"content": content}}]}, ensure_ascii=False).encode("utf-8")
        self.send_response(200); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)


PERSONA = {"name": "阿棠", "job": "修表铺学徒", "likes": "旧钟、看云",
           "life_radius": "修表铺、海堤", "life_objects": "旧怀表", "life_people": "室友小林",
           "daily": "- 上午在铺子里修表", "dialect": "- 母语/底色：广东广州，粤语是母语"}


def full_payload(alias_extra=False):
    lt = {
        "吃": ["自己煮面", "巷口肠粉", "零食水果", "买菜"],
        "身体": ["睡眠", "疲惫", "小病", "运动", "着凉"],
        "学业": ["上课", "实验课", "作业报告", "测验"],
        "爱好": ["修旧钟", "看云", "海堤散步", "听广播"],
        "家里": ["家务杂事", "家里环境", "搬家"],
        "社交": ["师姐", "街坊", "朋友"],
        "城市": ["老街", "修表铺", "海堤", "公园", "路上见闻"],
        "网络": ["刷手机", "看视频", "网购", "听歌"],
        "天气季节": ["降温", "下雨", "放晴", "回南天", "季节变化"],
        "心里": ["想事", "犹豫", "回忆", "情绪"],
        "突发": ["东西坏了", "磕碰", "学业意外", "意外收获", "家里变故", "身体不适"],
    }
    fw = {k: (v[:8] if len(v) >= 4 else v + ["琐事", "心情"]) for k, v in lt.items() if k != "突发"}
    al = {"钟表铺": "修表铺", "老怀表": "旧怀表", "去海堤": "海堤"}
    if alias_extra:
        al["去老街"] = "老街"
    return {
        "generic_tags_extra": ["阿棠姐"],
        "aliases": al,
        "sf_act_table": [["睡觉躺着", "睡|醒|床|眯|被窝"], ["吃饭", "吃|饭|汤|碗"],
                         ["学业", "上课|作业|实验|考试"], ["修表", "修表|铺子|怀表|齿轮"],
                         ["在途", "路上|走|出门|回家"], ["歇着", "坐|歇|发呆|听|聊天"]],
        "life_tree": lt,
        "life_face_words": fw,
        "hook_stop3": ["在一起", "我家", "修表铺", "海堤", "老街", "周末", "那天", "阿棠"],
        "ttl_long_hints": ["关系", "阶段", "家庭", "妈", "纪念"],
        "anchor_slots": [
            {"kind": "habit", "key": "habit.schedule", "canonical": "作息", "aliases": ["出门", "回家"],
             "anchor_line": "作息", "ttl": "中"},
            {"kind": "object", "key": "object.watchbox_pos", "canonical": "旧怀表盒", "aliases": ["怀表盒", "表盒"],
             "anchor_line": "旧怀表盒位置", "ttl": "长"},
        ],
    }


def main():
    srv = HTTPServer(("127.0.0.1", 0), H)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    tmp = Path(tempfile.mkdtemp(prefix="setup_lexfull_"))
    try:
        shutil.copy2(SRC / "setup.py", tmp / "setup.py")
        shutil.copytree(SRC / "api_brain", tmp / "api_brain", ignore=shutil.ignore_patterns("__pycache__"))
        for fn in ("brain_config.json", "instance_lexicon.json"):
            fp = tmp / "api_brain" / fn
            if fp.exists():
                fp.unlink()
        (tmp / "api_brain" / "providers" / "mock.json").write_text(json.dumps({
            "name": "mock", "base_url": f"http://127.0.0.1:{port}/v1", "api_key": "", "model": "mock-model",
            "type": "openai_compatible"}, ensure_ascii=False), encoding="utf-8")
        sys.path.insert(0, str(tmp))
        import setup as s
        prov = dict(provider="mock", api_key="")

        # ---- 1. 本地兜底模板：12 个方面字段齐全 ----
        d = s._lex_default_full(PERSONA, ["修表铺", "海堤"])
        assert sorted(d.keys()) == sorted(ALL_KEYS), list(d.keys())
        assert len(d["life_tree"]) == 11 and "突发" in d["life_tree"]
        assert len([k for k in d["life_tree"] if k != "突发"]) == 10
        assert set(d["life_face_words"].keys()) == set(d["life_tree"].keys()) - {"突发"}
        assert d["anchor_state_keys"] == {"habit.schedule": "k_schedule"}
        assert d["fixed_event_hints"] == ["修表铺", "海堤"]
        print("[1] 本地兜底模板：整套 12 方面字段齐全 OK")

        # ---- 2. 模型输出收敛：自定义生活面(学业) + 状态锚点槽 ----
        norm = s._normalize_lex_full(full_payload(), PERSONA, ["修表铺", "海堤", "旧怀表"])
        assert len(norm["life_tree"]) == 11 and "学业" in norm["life_tree"] and "工作" not in norm["life_tree"]
        assert list(norm["life_face_words"].keys())[2] == "学业"
        assert norm["aliases"]["钟表铺"] == "修表铺"
        assert norm["generic_tags_extra"] == ["阿棠姐"]
        assert norm["sf_act_table"][2][0] == "学业"
        assert norm["anchor_state_keys"] == {"habit.schedule": "k_schedule", "object.watchbox_pos": "k_watchbox"}
        assert len(norm["timeliness_seed"]) == 2 and all(x.get("anchor_slot") for x in norm["timeliness_seed"])
        # 不合法的槽位 key 被丢弃（非小写英文 / 乱写）
        bad = dict(full_payload(), anchor_slots=[{"key": "object.怀表盒_pos", "canonical": "表盒"},
                                                 {"key": "乱写", "canonical": "x"}])
        norm_bad = s._normalize_lex_full(bad, PERSONA, ["修表铺"])
        assert norm_bad["anchor_state_keys"] == {"habit.schedule": "k_schedule"}, norm_bad["anchor_state_keys"]
        # 缺面/少面 → 退回默认整棵树（不会写半棵树）
        broken = dict(full_payload(), life_tree={"吃": ["煮面"], "突发": ["磕碰"]})
        norm_broken = s._normalize_lex_full(broken, PERSONA, ["修表铺"])
        assert len(norm_broken["life_tree"]) == 11 and "工作" in norm_broken["life_tree"]
        print("[2] 模型输出收敛：学业面/槽位校验/残缺退回 OK")

        # ---- 3. 预览 ↔ 反向解析往返一致 ----
        draft = {"anchors": ["修表铺", "海堤", "旧怀表"], "dialect": {"唔该": "谢谢"}, "why": "来自设定",
                 "full": norm}
        pv = s.preview_lexicon(draft, PERSONA)
        for sec in ("口语变体", "生活树", "生活面关键词", "状态帧活动", "状态锚点", "其他词表项"):
            assert sec in pv, sec
        got = s.parse_lexicon_preview(pv)
        assert got["anchors"] == ["修表铺", "海堤", "旧怀表"]
        assert got["dialect"] == {"唔该": "谢谢"}
        assert got["full"]["aliases"] == norm["aliases"]
        assert got["full"]["life_tree"] == norm["life_tree"], (got["full"]["life_tree"], norm["life_tree"])
        assert got["full"]["life_face_words"] == norm["life_face_words"]
        assert got["full"]["sf_act_table"] == norm["sf_act_table"]
        assert got["full"]["anchor_state_keys"] == norm["anchor_state_keys"]
        norm2 = s._normalize_lex_full(got["full"], PERSONA, got["anchors"])
        assert norm2 == norm, "往返收敛后应完全一致"
        # 手改预览：删一个别名、改一个子类 → 以预览为准
        pv_edit = pv.replace("· 钟表铺 —— 修表铺\n", "").replace("· 学业：上课 / 实验课", "· 学业：上课 / 实验课 / 写报告")
        got2 = s.parse_lexicon_preview(pv_edit)
        assert "钟表铺" not in got2["full"]["aliases"] and "写报告" in got2["full"]["life_tree"]["学业"]
        print("[3] 预览 ↔ 反向解析往返一致 + 手改预览生效 OK")

        # ---- 4. 写入：整套字段落盘，不再残留示例角色（小满）内容 ----
        r = s.write_board("lexicon", {"persona_name": "阿棠", "user_name": "阿宁",
                                      "persona_likes": "旧钟、看云", "life_radius": "修表铺、海堤",
                                      "lexicon_preview_text": pv})
        assert r["ok"] and r["written"] == ["api_brain/instance_lexicon.json"], r
        lex = json.loads((tmp / "api_brain" / "instance_lexicon.json").read_text(encoding="utf-8"))
        for k in ALL_KEYS + ["anchor_words", "dialect_overrides"]:
            assert k in lex, k
        assert lex["anchor_words"] == ["修表铺", "海堤", "旧怀表"]
        assert lex["dialect_overrides"] == {"唔该": "谢谢"}
        assert lex["life_tree"]["学业"][1] == "实验课"
        assert lex["anchor_state_keys"]["object.watchbox_pos"] == "k_watchbox"
        blob = json.dumps(lex, ensure_ascii=False)
        for leak in ("编目", "补书脊", "旧书市", "编目", "\"啥\"", "\"咋\""):
            assert leak not in blob, "残留示例角色内容: " + leak
        # 只有锚词、没有其它（旧调用方式）→ 也按角色设定生成整套，不沿用示例
        r2 = s.write_board("lexicon", {"persona_name": "阿棠", "persona_job": "修表铺学徒",
                                       "persona_likes": "旧钟", "anchor_words": ["修表铺"]})
        assert r2["ok"], r2
        lex2 = json.loads((tmp / "api_brain" / "instance_lexicon.json").read_text(encoding="utf-8"))
        for k in ALL_KEYS:
            assert k in lex2, k
            if k not in ("generic_tags_extra", "aliases"):
                assert lex2[k], k
        assert lex2["dialect_overrides"] == {}
        assert "编目" not in json.dumps(lex2, ensure_ascii=False)
        print("[4] 整套字段写入 + 不残留示例角色内容 OK |", r["summary"][:60])

        # ---- 5. guide_lexicon 收尾：自动补齐整套；改锚词后重生成；接口失败保留上一版 ----
        H.queues["lex"] = [{"say": "挑了修表铺、海堤、旧怀表。", "changes": {"add": ["修表铺", "海堤", "旧怀表"]},
                            "options": [], "done": True}]
        H.queues["full"] = [full_payload()]
        r1 = s.guide_lexicon(mode="answer", answer="直接从设定里挑", previous=None, edited_preview="",
                             history=[], persona=PERSONA, persona_preview="", **prov)
        assert r1["ok"] and r1["done"] and r1["draft"].get("full"), r1
        assert r1["draft"]["full"]["life_tree"].get("学业"), "应按模型给的学业面生成"
        assert "生活树" in r1["preview"] and "状态帧活动" in r1["preview"] and "状态锚点" in r1["preview"]
        assert "整套" in r1["say"]
        assert "【已经定好的生活锚词】" in H.last["full"]["user"] and "修表铺" in H.last["full"]["user"]
        print("[5a] 收尾自动补齐整套词表 OK | keys =", len(r1["draft"]["full"]))

        H.queues["lex"] = [{"say": "换成老茶馆了。", "changes": {"add": ["老茶馆"], "remove": ["海堤"]},
                            "options": [], "done": True}]
        H.queues["full"] = [full_payload(alias_extra=True)]
        r2 = s.guide_lexicon(mode="answer", answer="海堤换成老茶馆", previous=r1["draft"],
                             edited_preview=r1["preview"], history=[], persona=PERSONA,
                             persona_preview="", **prov)
        assert r2["draft"]["anchors"] == ["修表铺", "旧怀表", "老茶馆"], r2["draft"]["anchors"]
        assert r2["draft"]["full"]["aliases"].get("去老街") == "老街"
        assert "老茶馆" not in r1["preview"]
        print("[5b] 改锚词后整套重新补齐 OK")

        # 再改一次但整套补齐接口挂了（mock 队列空 → 500）：保留上一版整套（不被通用模板顶掉）
        H.queues["lex"] = [{"say": "再加个「阁楼」。", "changes": {"add": ["阁楼"]}, "options": [], "done": True}]
        r3 = s.guide_lexicon(mode="answer", answer="再加个阁楼", previous=r2["draft"],
                             edited_preview=r2["preview"], history=[], persona=PERSONA,
                             persona_preview="", **prov)
        assert r3["ok"] and r3["draft"]["anchors"][-1] == "阁楼"
        assert r3["draft"]["full"]["aliases"].get("去老街") == "老街", "接口失败应保留上一版整套词表"
        assert r3["draft"]["full"]["life_tree"].get("学业")
        print("[5c] 整套补齐接口失败 → 保留上一版 OK")

        # ---- 6. manual 模式：直接给整套兜底 ----
        rl = s.guide_lexicon(mode="manual", persona=PERSONA, user_name="阿宁")
        assert rl["ok"] and rl["draft"].get("full") and "生活树" in rl["preview"]
        assert len(rl["draft"]["full"]["life_tree"]) == 11
        print("[6] manual 模式带整套词表兜底 OK")

        print("ALL_LEXICON_FULL_TESTS_PASSED")
    finally:
        srv.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()