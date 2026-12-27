# -*- coding: utf-8 -*-
"""字体专项实测：24MB TTF 的解析成本 与 子集化后体积。

零副作用：只读文件 + 往 %TEMP% 写子集产物，不动项目里任何文件。
跑法：python311\python.exe tools\_perf_font.py
"""
import os, re, sys, time, json, tempfile
from pathlib import Path
from io import BytesIO

from fontTools.ttLib import TTFont
from fontTools import subset

ROOT = Path(__file__).resolve().parent.parent
FONT = ROOT / "assets" / "fonts" / "LXGWWenKai-Regular.ttf"
UI = ROOT / "ui"

MS = lambda t0: (time.perf_counter() - t0) * 1000.0


def bench(fn, n=5):
    ts = []
    for _ in range(n):
        t = time.perf_counter()
        fn()
        ts.append(MS(t))
    ts.sort()
    return {"min": round(ts[0], 2), "med": round(ts[len(ts) // 2], 2), "max": round(ts[-1], 2)}


def cjk_of(text):
    return set(ch for ch in text if "\u3400" <= ch <= "\u9fff" or "\u3000" <= ch <= "\u303f"
               or "\uff00" <= ch <= "\uffef" or ch in "‘’“”—…·")


def scan_chars():
    """收集三档字符集：A=UI 静态文案  B=A+项目语料  C=B+GB2312 全集"""
    ui_txt = []
    for p in list(UI.rglob("*.js")) + list(UI.rglob("*.html")) + list(UI.rglob("*.css")):
        if ".bak" in p.name:
            continue
        try:
            ui_txt.append(p.read_text(encoding="utf-8", errors="ignore"))
        except Exception:
            pass
    A = cjk_of("".join(ui_txt))

    corpus = []
    pats = [(ROOT / "人格", "*.json"), (ROOT / "人格", "*.md"), (ROOT / "人格", "*.txt"),
            (ROOT / "人格示例", "*.json"), (ROOT / "人格示例", "*.md"),
            (ROOT.parent / "维护手册", "*.md"), (ROOT, "*.md")]
    for d, g in pats:
        if d.is_dir():
            for p in d.glob(g):
                try:
                    corpus.append(p.read_text(encoding="utf-8", errors="ignore"))
                except Exception:
                    pass
    for p in (ROOT / "聊天记录").glob("*.jsonl"):
        try:
            with p.open("r", encoding="utf-8", errors="ignore") as f:
                for i, line in enumerate(f):
                    if i >= 300:
                        break
                    corpus.append(line)
        except Exception:
            pass
    B = A | cjk_of("".join(corpus))

    C = set(B)
    for hi in range(0xB0, 0xF8):
        for lo in range(0xA1, 0xFF):
            try:
                C.add(bytes([hi, lo]).decode("gb2312"))
            except Exception:
                pass
    return A, B, C


def subset_font(chars, label, fmt):
    ss = subset.Subsetter(subset.Options())
    ss.options.layout_features = ["*"]
    ss.options.name_IDs = ["*"]
    ss.options.notdef_outline = True
    ss.options.recalc_bounds = True
    uni = set(ord(c) for c in chars)
    uni.add(0x20)  # 空格必须有
    ss.populate(unicodes=uni)
    t = time.perf_counter()
    font = TTFont(FONT, lazy=False)
    load_ms = MS(t)
    t = time.perf_counter()
    ss.subset(font)
    if fmt == "woff2":
        font.flavor = "woff2"
    out = Path(tempfile.gettempdir()) / ("_perf_sub_%s.%s" % (label, fmt))
    font.save(str(out))
    save_ms = MS(t)
    size = out.stat().st_size
    try:
        out.unlink()
    except Exception:
        pass
    return {"label": label, "fmt": fmt, "chars": len(chars), "kb": round(size / 1024.0, 1),
            "load_ms": round(load_ms, 1), "subset_save_ms": round(save_ms, 1)}


def main():
    rep = {"font_file": str(FONT), "bytes": FONT.stat().st_size,
           "mb": round(FONT.stat().st_size / 1048576.0, 2)}

    # 1) 读盘
    rep["read_ms"] = bench(lambda: FONT.read_bytes(), 5)
    data = FONT.read_bytes()

    # 2) 解析（lazy / 全量 / 取字形序 + cmap）
    rep["parse_lazy_ms"] = bench(lambda: TTFont(BytesIO(data), lazy=True), 3)

    def full_parse():
        f = TTFont(BytesIO(data), lazy=False)
        f.getGlyphOrder()
        f["cmap"].getBestCmap()
        return f

    rep["parse_full_ms"] = bench(full_parse, 3)
    f = full_parse()
    rep["glyphs"] = len(f.getGlyphOrder())
    rep["cmap_entries"] = len(f["cmap"].getBestCmap())

    # 3) 三档字符集
    A, B, C = scan_chars()
    rep["charset"] = {"ui_only": len(A), "ui+corpus": len(B), "ui+corpus+gb2312": len(C)}

    subs = []
    for chars, label in ((A, "ui"), (B, "ui_corpus")):
        for fmt in ("ttf", "woff2"):
            try:
                subs.append(subset_font(chars, label, fmt))
            except Exception as e:
                subs.append({"label": label, "fmt": fmt, "error": repr(e)})
    rep["subsets"] = subs

    print(json.dumps(rep, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
