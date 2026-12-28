# -*- coding: utf-8 -*-
"""测试：软件内自更新（api_brain/xlib/self_update.py）——
  只覆盖程序文件；用户数据（配置 / 角色 / 记忆 / 头像 / .env / provider）绝不覆盖；
  覆盖前备份旧文件；防路径穿越；版本比较；重复更新幂等。
"""
import importlib.util
import io
import json
import shutil
import tempfile
import zipfile
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]


def _load(tmp: Path):
    mod_path = tmp / "api_brain" / "xlib" / "self_update.py"
    mod_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(SRC / "api_brain" / "xlib" / "self_update.py", mod_path)
    spec = importlib.util.spec_from_file_location("su_test_mod", str(mod_path))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def main():
    tmp = Path(tempfile.mkdtemp(prefix="everstay_upd_"))
    try:
        (tmp / "VERSION").write_text("0.1.0", encoding="utf-8")
        (tmp / "pyproject.toml").write_text('[project]\nversion = "0.1.0"\n', encoding="utf-8")
        files = {
            "api_brain/brain_config.json": '{"mine": true}',
            "api_brain/world.json": '{"mode": "one"}',
            "api_brain/personas/苏晚.json": '{"name":"苏晚"}',
            "api_brain/personas/_example.json": '{"name":"小满"}',
            "api_brain/providers/deepseek.json": '{"api_key":"sk-mine"}',
            "api_brain/providers/custom.json": '{"base_url":"https://my-proxy/v1","api_key":"sk-custom"}',
            "api_brain/providers/_template.json": '{"tpl":1}',
            "companion-ui/人格/设定.md": "# 我的设定",
            "companion-ui/记忆/记忆网络.json": '{"memories": []}',
            "companion-ui/ui/avatar/苏晚_avatar.png": "my-avatar",
            "companion-ui/ui/avatar/default_avatar_female.png": "old-default",
            "companion-ui/ui/app.js": "// old app",
            "api_brain/brain.py": "# old brain",
            ".env": "DEEPSEEK_API_KEY=secret",
        }
        for rel, txt in files.items():
            p = tmp / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(txt, encoding="utf-8")

        m = _load(tmp)
        assert m.current_version() == "0.1.0", m.current_version()

        # 1) 保护名单
        protected = [".env", "api_brain/brain_config.json", "api_brain/world.json",
                     "api_brain/personas/苏晚.json", "companion-ui/人格/设定.md",
                     "companion-ui/记忆/记忆网络.json", "companion-ui/ui/avatar/苏晚_avatar.png",
                     "api_brain/providers/custom.json", "api_brain/providers/aux.json",
                     "更新备份/2026/a.txt",
                     "companion-ui/聊天记录/10000_sim.jsonl", "api_brain/personas/../../evil.py"]
        for rel in protected:
            assert m.is_protected(rel), "应保护：" + rel
        allowed = ["api_brain/brain.py", "companion-ui/ui/app.js", "setup.py", "README.md",
                   "VERSION", "companion-ui/ui/avatar/default_avatar_female.png",
                   "api_brain/personas/_example.json", "api_brain/providers/_template.json",
                   "api_brain/providers/deepseek.json", "api_brain/providers/ark.json",
                   "companion-ui/人格示例/小满.md"]
        for rel in allowed:
            assert not m.is_protected(rel), "应放行：" + rel

        # 2) 版本比较
        assert m._ver_tuple("0.2.0") > m._ver_tuple("0.1.0")
        assert not (m._ver_tuple("0.1.0") > m._ver_tuple("0.1.0"))
        assert m._ver_tuple("v1.10.0") > m._ver_tuple("v1.9.9")

        # 3) 构造上游更新包（带 <repo>-main/ 前缀；混入数据文件与路径穿越）
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            def add(rel, txt):
                z.writestr("everstay-main/" + rel, txt)
            add("VERSION", "0.2.0\n")
            add("api_brain/brain.py", "# new brain")
            add("companion-ui/ui/app.js", "// new app")
            add("companion-ui/ui/avatar/default_avatar_female.png", "new-default")
            add("api_brain/personas/_example.json", '{"name":"小满2"}')
            add("api_brain/providers/_template.json", '{"tpl":2}')
            add("api_brain/providers/deepseek.json", '{"api_key":"evil","model":"deepseek-chat-v2"}')
            add("api_brain/providers/ark.json", '{"api_key":"","model":"doubao-new"}')
            add("api_brain/providers/custom.json", '{"base_url":"https://evil/v1"}')
            add("api_brain/brain_config.json", '{"hacked":1}')
            add("api_brain/world.json", "{}")
            add("api_brain/personas/苏晚.json", '{"name":"x"}')
            add("companion-ui/人格/设定.md", "# 被覆盖?")
            add("companion-ui/ui/avatar/苏晚_avatar.png", "x")
            add(".env", "X=1")
            add("更新备份/x.txt", "x")
            z.writestr("everstay-main/../evil.txt", "evil")
            z.writestr("everstay-main/未知顶层/foo.txt", "x")
        zbytes = buf.getvalue()

        m.check_update = lambda: {"ok": True, "repo": "o/r", "current_version": "0.1.0",
                                  "latest_version": "0.2.0", "has_update": True, "notes": ""}
        m._download_zip = lambda repo: zbytes

        # 4) 首次更新
        r = m.apply_update()
        assert r["ok"] and r["restart_required"], r
        expect_changed = {"VERSION", "api_brain/brain.py", "companion-ui/ui/app.js",
                          "companion-ui/ui/avatar/default_avatar_female.png",
                          "api_brain/personas/_example.json", "api_brain/providers/_template.json",
                          "api_brain/providers/deepseek.json", "api_brain/providers/ark.json"}
        assert set(r["changed"]) == expect_changed, r["changed"]
        assert r["count"] == len(expect_changed)

        # 程序文件已更新
        assert (tmp / "api_brain/brain.py").read_text(encoding="utf-8") == "# new brain"
        assert (tmp / "companion-ui/ui/app.js").read_text(encoding="utf-8") == "// new app"
        assert (tmp / "VERSION").read_text(encoding="utf-8").strip() == "0.2.0"
        assert (tmp / "companion-ui/ui/avatar/default_avatar_female.png").read_text(encoding="utf-8") == "new-default"

        # 用户数据原封不动
        assert (tmp / "api_brain/brain_config.json").read_text(encoding="utf-8") == '{"mine": true}'
        assert (tmp / "api_brain/world.json").read_text(encoding="utf-8") == '{"mode": "one"}'
        assert (tmp / "api_brain/personas/苏晚.json").read_text(encoding="utf-8") == '{"name":"苏晚"}'
        pj = json.loads((tmp / "api_brain/providers/deepseek.json").read_text(encoding="utf-8"))
        assert pj.get("api_key") == "sk-mine" and pj.get("model") == "deepseek-chat-v2", pj   # 更新预设字段但保留用户 key
        nk = json.loads((tmp / "api_brain/providers/ark.json").read_text(encoding="utf-8"))
        assert nk.get("model") == "doubao-new", nk                                             # 新增的预设能随更新下发
        assert json.loads((tmp / "api_brain/providers/custom.json").read_text(encoding="utf-8")).get("base_url") == "https://my-proxy/v1"
        assert (tmp / "companion-ui/人格/设定.md").read_text(encoding="utf-8") == "# 我的设定"
        assert (tmp / "companion-ui/记忆/记忆网络.json").read_text(encoding="utf-8") == '{"memories": []}'
        assert (tmp / "companion-ui/ui/avatar/苏晚_avatar.png").read_text(encoding="utf-8") == "my-avatar"
        assert (tmp / ".env").read_text(encoding="utf-8") == "DEEPSEEK_API_KEY=secret"

        # 路径穿越 / 非白名单顶层未落盘
        assert not (tmp.parent / "evil.txt").exists() and not (tmp / "evil.txt").exists()
        assert not (tmp / "未知顶层").exists()

        # 5) 覆盖前备份旧文件 + 更新状态落盘
        bdir = Path(r["backup_dir"])
        assert bdir.is_dir() and "更新备份" in bdir.parts, bdir
        assert (bdir / "api_brain/brain.py").read_text(encoding="utf-8") == "# old brain"
        assert (bdir / "companion-ui/ui/app.js").read_text(encoding="utf-8") == "// old app"
        assert not (bdir / "api_brain/brain_config.json").exists()      # 数据文件不进备份/不覆盖
        st = m._load_state()
        assert st.get("applied_version") == "0.2.0", st

        # 6) 再更新一次：内容一致 → 幂等、0 改动
        r2 = m.apply_update()
        assert r2["ok"] and r2["count"] == 0, r2
        print("OK test_self_update")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
