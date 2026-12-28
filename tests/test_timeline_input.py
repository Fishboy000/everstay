# -*- coding: utf-8 -*-
"""测试：时间线日期/年份防呆（宽松格式识别 + 日历校验 + 不因格式写失败）"""
import json, shutil, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    tmp = Path(tempfile.mkdtemp(prefix="setup_timeline_"))
    try:
        shutil.copy2(ROOT / "setup.py", tmp / "setup.py")
        shutil.copytree(ROOT / "api_brain", tmp / "api_brain", ignore=shutil.ignore_patterns("__pycache__"))
        sys.path.insert(0, str(tmp))
        import setup as s

        good_dates = {
            "2002-05-21": "2002-05-21",
            "2002-5-1": "2002-05-01",
            "2002/5/21": "2002-05-21",
            "2002.5.21": "2002-05-21",
            "2002年5月21日": "2002-05-21",
            "2002 年 5 月 21 日": "2002-05-21",
            "20020521": "2002-05-21",
            "2002 5 21": "2002-05-21",
            "２００２／５／２１": "2002-05-21",
            "２００２－０５－２１": "2002-05-21",
            " 2002-05-21 ": "2002-05-21",
        }
        for raw, want in good_dates.items():
            got = s.normalize_date(raw)
            assert got == want, (raw, got, want)
        for bad in ("2024-13-40", "2024-02-30", "2023-02-29", "abc", "2024", "1899-12-31", "2101-01-01", "2002-05"):
            assert s.normalize_date(bad) is None, bad
        assert s.normalize_date("") is None and s.normalize_date(None) is None
        print("[1] normalize_date 常见写法全部识别，非法日历日期/乱填返回 None OK")

        for raw, want in {"2024": 2024, "2024年": 2024, "2024.0": 2024, "２０２４": 2024, " 2023 ": 2023}.items():
            assert s.normalize_year(raw) == want, (raw, s.normalize_year(raw))
        for bad in ("24", "2024abc", "2024年秋季", "1899", "2101", "abc"):
            assert s.normalize_year(bad) is None, bad
        assert s.normalize_year("") is None and s.normalize_year(None) is None
        print("[2] normalize_year 宽松识别与非法拦截 OK")

        # 写入时间线：混合格式被规范成 YYYY-MM-DD；绝不抛错/写失败
        w = s.write_board("timeline", {
            "persona_birth": "2003/5/21", "persona_enroll_year": "2024年",
            "user_birth": "2004年6月1日", "user_enroll_year": "２０２３",
            "together_date": "2025.1.9", "provider": "mock", "api_key": "",
        })
        assert w["ok"], w
        ta = json.loads((tmp / "api_brain" / "time_anchors.json").read_text(encoding="utf-8"))
        assert ta["我"]["birth"] == "2003-05-21" and ta["我"]["enroll_year"] == 2024, ta
        assert ta["他"]["birth"] == "2004-06-01" and ta["他"]["enroll_year"] == 2023, ta
        assert ta["在一起"] == "2025-01-09", ta

        # 空字段保持 null
        w2 = s.write_board("timeline", {
            "persona_birth": "", "persona_enroll_year": "", "user_birth": "",
            "user_enroll_year": "", "together_date": "", "provider": "mock", "api_key": "",
        })
        assert w2["ok"], w2
        ta2 = json.loads((tmp / "api_brain" / "time_anchors.json").read_text(encoding="utf-8"))
        assert ta2["我"]["birth"] is None and ta2["我"]["enroll_year"] is None and ta2["在一起"] is None, ta2
        print("[3] 时间线写入：混合格式自动规范为 YYYY-MM-DD，空值/null 正常，不抛错 OK")

        print("ALL_TIMELINE_INPUT_TESTS_PASSED")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()