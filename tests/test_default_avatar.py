# -*- coding: utf-8 -*-
"""测试：按角色性别选两版剪影默认头像（女版 / 男版）——
  初始化写占位头像；旧占位（旧默认圆点）自动升级；用户自定义头像不覆盖；
  桌面/手机端共享的默认头像解析（persona.gender 优先，旧数据读 设定.md）。
"""
import json, shutil, sys, tempfile
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]


def main():
    tmp = Path(tempfile.mkdtemp(prefix="setup_ava_"))
    try:
        shutil.copy2(SRC / "setup.py", tmp / "setup.py")
        shutil.copytree(SRC / "api_brain", tmp / "api_brain", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(SRC / "companion-ui" / "ui" / "avatar", tmp / "companion-ui" / "ui" / "avatar")
        shutil.copy2(SRC / "companion-ui" / "_shared_serialize.py", tmp / "companion-ui" / "_shared_serialize.py")
        for fn in ("brain_config.json", "instance_lexicon.json"):
            fp = tmp / "api_brain" / fn
            if fp.exists():
                fp.unlink()
        for fp in (tmp / "api_brain" / "personas").glob("*.json"):
            if fp.name != "_example.json":
                fp.unlink()
        for d in (tmp / "companion-ui" / "人格").glob("*") if (tmp / "companion-ui" / "人格").exists() else []:
            shutil.rmtree(d, ignore_errors=True)
        ex = SRC / "companion-ui" / "人格示例"
        if ex.exists():
            shutil.copytree(ex, tmp / "companion-ui" / "人格示例")
        sys.path.insert(0, str(tmp))
        sys.path.insert(0, str(tmp / "companion-ui"))
        import setup as s

        fem = (tmp / "companion-ui" / "ui" / "avatar" / "default_avatar_female.png").read_bytes()
        male = (tmp / "companion-ui" / "ui" / "avatar" / "default_avatar_male.png").read_bytes()
        old = (tmp / "companion-ui" / "ui" / "avatar" / "default_avatar.png").read_bytes()
        assert fem != male and fem != old, "两版默认头像应是不同的剪影图"

        # ---- 1. 按性别选默认头像 ----
        assert s._default_avatar_for_gender("女") == tmp / "companion-ui" / "ui" / "avatar" / "default_avatar_female.png"
        assert s._default_avatar_for_gender("男") == tmp / "companion-ui" / "ui" / "avatar" / "default_avatar_male.png"
        assert s._default_avatar_for_gender("女生").name == "default_avatar_female.png"
        assert s._default_avatar_for_gender("male").name == "default_avatar_male.png"
        assert s._default_avatar_for_gender("").name == "default_avatar_female.png"
        print("[1] 性别 → 默认剪影头像选择 OK")

        # ---- 2. 写角色：女→女版，男→男版；persona json 带 gender；占位头像三处都写对 ----
        pv_f = "# 温棠·设定\n\n## 基础信息\n- 名字：温棠。\n- 性别：女。\n"
        r = s.write_board("persona", {"persona_gender": "女", "persona_preview_text": pv_f,
                                      "user_name": "阿松"})
        assert r["ok"], r
        pj = json.loads((tmp / "api_brain" / "personas" / "温棠.json").read_text(encoding="utf-8"))
        assert pj.get("gender") == "女", pj.get("gender")
        for fp in (tmp / "companion-ui" / "ui" / "avatar" / "温棠_avatar.png",
                   tmp / "companion-ui" / "人格" / "温棠_avatar.png",
                   tmp / "companion-ui" / "人格" / "温棠.png"):
            assert fp.exists() and fp.read_bytes() == fem, fp
        pv_m = "# 陆野·设定\n\n## 基础信息\n- 名字：陆野。\n- 性别：男。\n"
        r2 = s.write_board("persona", {"persona_gender": "男", "persona_preview_text": pv_m,
                                       "user_name": "阿松"})
        assert r2["ok"], r2
        pjm = json.loads((tmp / "api_brain" / "personas" / "陆野.json").read_text(encoding="utf-8"))
        assert pjm.get("gender") == "男"
        for fp in (tmp / "companion-ui" / "ui" / "avatar" / "陆野_avatar.png",
                   tmp / "companion-ui" / "人格" / "陆野_avatar.png",
                   tmp / "companion-ui" / "人格" / "陆野.png"):
            assert fp.exists() and fp.read_bytes() == male, fp
        print("[2] 女→女版 / 男→男版 占位头像 + persona.gender OK")

        # ---- 3. 旧占位（旧默认圆点）自动升级；用户自定义头像不被覆盖 ----
        av = tmp / "companion-ui" / "ui" / "avatar"
        (av / "旧角色_avatar.png").write_bytes(old)
        s._ensure_persona_avatars("旧角色", "男")
        assert (av / "旧角色_avatar.png").read_bytes() == male, "旧默认占位应升级成性别版"
        custom = b"CUSTOM-USER-AVATAR-BYTES"
        (av / "自定义_avatar.png").write_bytes(custom)
        s._ensure_persona_avatars("自定义", "女")
        assert (av / "自定义_avatar.png").read_bytes() == custom, "用户自定义头像不能被覆盖"
        print("[3] 旧占位升级 + 自定义头像不覆盖 OK")

        # ---- 4. 共享解析：persona.gender 优先；旧数据读 设定.md；按性别给默认相对路径 ----
        sys.path.insert(0, str(tmp / "companion-ui"))
        import _shared_serialize as ss
        try:
            import importlib
            importlib.reload(ss)
        except Exception:
            pass
        ad = tmp / "companion-ui" / "ui" / "avatar"
        assert ss.gender_code("女") == "female" and ss.gender_code("男生") == "male" and ss.gender_code("") == ""
        assert ss.persona_gender_code({"gender": "男"}) == "male"
        # 旧数据：persona 没有 gender，从 人格/设定.md 读
        md = tmp / "companion-ui" / "人格" / "设定.md"
        md.write_text("# 旧角色·设定\n\n## 基础信息\n- 名字：旧角色。\n- 性别：女。\n", encoding="utf-8")
        assert ss.persona_gender_code({"dir": str(tmp / "companion-ui" / "人格")}) == "female"
        assert ss.default_avatar_rel("female", ad) == "avatar/default_avatar_female.png"
        assert ss.default_avatar_rel("male", ad) == "avatar/default_avatar_male.png"
        # 默认文件缺失时回退
        ad2 = tmp / "empty_avatar_dir"
        ad2.mkdir()
        (ad2 / "default_avatar.png").write_bytes(old)
        assert ss.default_avatar_rel("male", ad2) == "avatar/default_avatar.png"
        print("[4] 共享默认头像解析（gender 优先 / 设定.md 兜底 / 缺图回退）OK")

        print("ALL_DEFAULT_AVATAR_TESTS_PASSED")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()