# -*- coding: utf-8 -*-
"""测试：软件内更新遇到规则文件改动时先确认，不静默覆盖用户规则。"""
import importlib.util
import io
import shutil
import tempfile
import zipfile
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]
RULE = "api_brain/rules/风格脊柱.md"


def _load(tmp: Path):
    mod_path = tmp / "api_brain" / "xlib" / "self_update.py"
    mod_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(SRC / "api_brain" / "xlib" / "self_update.py", mod_path)
    spec = importlib.util.spec_from_file_location("su_rules_test_mod", str(mod_path))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _zip_bytes():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("everstay-main/VERSION", "0.2.0\n")
        z.writestr("everstay-main/api_brain/brain.py", "# NEW_BRAIN\n")
        z.writestr("everstay-main/" + RULE, "# OFFICIAL_NEW_RULE\n")
    return buf.getvalue()


def _setup(tmp: Path, m):
    (tmp / "VERSION").write_text("0.1.0\n", encoding="utf-8")
    (tmp / "api_brain/brain.py").write_text("# OLD_BRAIN\n", encoding="utf-8")
    (tmp / RULE).parent.mkdir(parents=True, exist_ok=True)
    (tmp / RULE).write_text("# MY_CUSTOM_RULE\n", encoding="utf-8")
    m.check_update = lambda: {"ok": True, "repo": "o/r", "current_version": "0.1.0",
                              "latest_version": "0.2.0", "has_update": True, "notes": ""}
    m._download_zip = lambda repo: _zip_bytes()


def main():
    # 场景 A：未确认 -> 不写任何文件；选择跳过规则 -> 只更新其他文件
    tmp = Path(tempfile.mkdtemp(prefix="everstay_upd_rules_a_"))
    try:
        m = _load(tmp)
        _setup(tmp, m)
        r = m.apply_update()
        assert r["ok"] and r["needs_rule_confirm"], r
        assert r["rule_changes"] == [RULE], r
        assert (tmp / "VERSION").read_text(encoding="utf-8").strip() == "0.1.0"
        assert (tmp / "api_brain/brain.py").read_text(encoding="utf-8") == "# OLD_BRAIN\n"
        assert (tmp / RULE).read_text(encoding="utf-8") == "# MY_CUSTOM_RULE\n"

        r = m.apply_update(skip_rules=True)
        assert r["ok"] and not r["needs_rule_confirm"], r
        assert r["skipped_rules"] == [RULE], r
        assert (tmp / RULE).read_text(encoding="utf-8") == "# MY_CUSTOM_RULE\n"
        assert (tmp / "api_brain/brain.py").read_text(encoding="utf-8") == "# NEW_BRAIN\n"
        assert (tmp / "VERSION").read_text(encoding="utf-8").strip() == "0.2.0"
        assert "本地规则" in r["message"], r
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # 场景 B：确认覆盖 -> 规则更新且旧规则已备份
    tmp = Path(tempfile.mkdtemp(prefix="everstay_upd_rules_b_"))
    try:
        m = _load(tmp)
        _setup(tmp, m)
        r = m.apply_update(confirm_rules=True)
        assert r["ok"] and not r["needs_rule_confirm"], r
        assert (tmp / RULE).read_text(encoding="utf-8") == "# OFFICIAL_NEW_RULE\n"
        bdir = Path(r["backup_dir"])
        assert (bdir / RULE).read_text(encoding="utf-8") == "# MY_CUSTOM_RULE\n"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("OK test_self_update_rules")


if __name__ == "__main__":
    main()