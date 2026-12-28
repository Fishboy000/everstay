# -*- coding: utf-8 -*-
"""临时副本测试：新增 provider 预设 + 自定义 provider 落盘 + 本地空 model 自动发现。"""
import json, shutil, sys, tempfile, threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]


class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        if self.path.endswith("/models"):
            self._send({"data": [{"id": "auto-discovered-model"}]})
        else:
            self._send({})
    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        H.last_model = body.get("model")
        content = json.dumps({"say": "ok", "near": "这边", "far": "那边", "gate": "门", "summary": "x"}, ensure_ascii=False)
        self._send({"choices": [{"message": {"content": content}}]})
    def _send(self, obj):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(200); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)


def main():
    srv = HTTPServer(("127.0.0.1", 0), H)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    tmp = Path(tempfile.mkdtemp(prefix="setup_prov_"))
    try:
        shutil.copy2(SRC / "setup.py", tmp / "setup.py")
        shutil.copytree(SRC / "api_brain", tmp / "api_brain",
                        ignore=shutil.ignore_patterns("brain.log*", "*.log", "__pycache__"))
        ex = SRC / "companion-ui" / "人格示例"
        if ex.exists():
            shutil.copytree(ex, tmp / "companion-ui" / "人格示例")
        # 清掉可能已初始化的痕迹
        for fn in ("brain_config.json", "instance_lexicon.json"):
            fp = tmp / "api_brain" / fn
            if fp.exists(): fp.unlink()
        sys.path.insert(0, str(tmp))
        import setup as s
        assert Path(s.__file__).resolve().parent == tmp.resolve()

        provs = [n for n, _ in s.list_providers()]
        for must in ("deepseek", "lmstudio", "dashscope", "siliconflow", "kimi", "zhipu", "ark", "openai", "openrouter", "ollama", "custom"):
            assert must in provs, must
        print("[1] provider 预设齐全:", len(provs), provs)

        # 自定义 provider 校验
        r = s.write_board("provider", {"provider": "custom", "custom_base_url": "", "custom_model": "", "api_key": ""})
        assert not r["ok"] and "Base URL" in r["summary"], r
        r = s.write_board("provider", {"provider": "custom", "custom_base_url": "https://x.example/v1", "custom_model": "abc", "api_key": ""})
        assert not r["ok"] and "API Key" in r["summary"], r
        # 合法自定义（本地模拟地址，不需要 key）
        base = f"http://127.0.0.1:{port}/v1"
        r = s.write_board("provider", {"provider": "custom", "custom_base_url": base, "custom_model": "my-model", "api_key": ""})
        assert r["ok"] and r["written"] == ["api_brain/providers/custom.json"], r
        cd = json.loads((tmp / "api_brain" / "providers" / "custom.json").read_text(encoding="utf-8"))
        assert cd["base_url"] == base and cd["model"] == "my-model" and cd["name"] == "custom", cd
        print("[2] custom 校验与落盘 OK:", r["summary"])

        # 用 custom 跑一次 draft_world（走本地假接口）
        rw = s.draft_world(direction="", provider="custom", api_key="")
        assert rw["ok"] and not rw["fallback"] and rw["draft"]["gate"] == "门", rw
        assert H.last_model == "my-model", H.last_model
        print("[3] custom 调接口 OK, model =", H.last_model)

        # 本地 provider model 留空 → 自动发现
        lm = json.loads((tmp / "api_brain" / "providers" / "lmstudio.json").read_text(encoding="utf-8"))
        lm["base_url"] = base; lm["model"] = ""
        (tmp / "api_brain" / "providers" / "lmstudio.json").write_text(json.dumps(lm, ensure_ascii=False), encoding="utf-8")
        rw2 = s.draft_world(direction="", provider="lmstudio", api_key="")
        assert rw2["ok"] and not rw2["fallback"], rw2
        assert H.last_model == "auto-discovered-model", H.last_model
        print("[4] 空 model 自动发现 OK:", H.last_model)
        print("ALL_PROVIDER_TESTS_PASSED")
    finally:
        srv.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()