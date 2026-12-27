# -*- coding: utf-8 -*-
"""生成 07「断点」应用图标（多尺寸 .ico）。

方法论：不用 SVG 栅格（本机无 cairosvg），改为用 Pillow 按尺寸分层手绘，
契合「≤48px 绕开 SVG 用整数像素重画」的经验。深底圆角方块 + ECG 一颤 + 峰点，
小尺寸自动简化（虚线基线/晕/余波在 ≤48px 隐去，只留尖峰与亮点）。

用法（在 companion-ui 下）：
    ..\\python311\\python.exe tools\\make_icon_07.py
输出：assets\\app.ico（16/20/24/32/36/40/48/64/128/256 多档）
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

# ---- 调色（与预览页一致）----
BG = (12, 22, 38, 255)          # #0C1626 深底
BORDER = (24, 95, 165, 90)      # #185FA5 极淡蓝边
BASE = (24, 95, 165, 140)       # 虚线基线 #185FA5 @ .55
GLOW_A = (55, 138, 221, 31)     # #378ADD @ .12
GLOW_B = (55, 138, 221, 51)     # #378ADD @ .20
SPIKE = (133, 183, 235, 255)    # #85B7EB 主线
TAIL = (55, 138, 221, 128)      # #378ADD @ .50
PEAK = (181, 212, 244, 255)     # #B5D4F4 峰值亮点

SIZES = [16, 20, 24, 32, 36, 40, 48, 64, 128, 256]


def _cubic(p0, p1, p2, p3, steps=14):
    """采样一条三次贝塞尔，返回像素点列表（输入为 100 坐标系）。"""
    pts = []
    for i in range(steps + 1):
        t = i / steps
        u = 1 - t
        x = (u**3 * p0[0] + 3 * u * u * t * p1[0] +
             3 * u * t * t * p2[0] + t**3 * p3[0])
        y = (u**3 * p0[1] + 3 * u * u * t * p1[1] +
             3 * u * t * t * p2[1] + t**3 * p3[1])
        pts.append((x, y))
    return pts


def render(size: int) -> Image.Image:
    s = size
    sc = s / 100.0
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    # 背景：深底圆角方块
    r = max(2, 0.22 * s)
    d.rounded_rectangle([0, 0, s, s], radius=r, fill=BG)
    bw = 1 if s < 48 else max(1, int(0.012 * s))
    d.rounded_rectangle([bw / 2, bw / 2, s - bw / 2, s - bw / 2],
                        radius=r, outline=BORDER, width=bw)

    # 虚线基线（虚拟态）——仅大尺寸
    if s >= 64:
        x0, y0, x1 = 8 * sc, 50 * sc, 94 * sc
        dash, gap = 4 * sc, 6 * sc
        x = x0
        while x < x1:
            xe = min(x + dash, x1)
            d.line([(x, y0), (xe, y0)], fill=BASE, width=max(1, int(1.6 * sc)))
            x = xe + gap
    elif s >= 48:
        d.line([(8 * sc, 50 * sc), (94 * sc, 50 * sc)],
               fill=BASE, width=max(1, int(1.6 * sc)))

    # 峰顶晕——中、大尺寸
    if s >= 48:
        cx, cy = 46 * sc, 20 * sc
        d.ellipse([cx - 14 * sc, cy - 14 * sc, cx + 14 * sc, cy + 14 * sc], fill=GLOW_A)
        d.ellipse([cx - 9 * sc, cy - 9 * sc, cx + 9 * sc, cy + 9 * sc], fill=GLOW_B)

    # ECG 一颤（主线，最醒目）
    spike_pts = [(30, 50), (36, 55), (46, 20), (54, 76), (60, 50), (70, 50)]
    sw = max(2.0, 3 * sc)
    d.line([(x * sc, y * sc) for x, y in spike_pts],
           fill=SPIKE, width=int(round(sw)), joint="curve")

    # 余波小弧——中、大尺寸
    if s >= 32:
        tail = (_cubic((70, 50), (74, 50), (75, 45), (78, 45)) +
                _cubic((78, 45), (81, 45), (82, 49), (86, 49)) +
                [(86, 49), (94, 49)])
        tw = max(1.5, 2 * sc)
        d.line([(x * sc, y * sc) for x, y in tail],
               fill=TAIL, width=int(round(tw)), joint="curve")

    # 峰值亮点
    pr = max(1.5, 3 * sc) if s >= 32 else max(1.5, 2.5 * sc)
    cx, cy = 46 * sc, 20 * sc
    d.ellipse([cx - pr, cy - pr, cx + pr, cy + pr], fill=PEAK)
    return img


def main() -> int:
    import io
    import struct

    out = Path(__file__).resolve().parent.parent / "assets" / "app.ico"
    out.parent.mkdir(parents=True, exist_ok=True)

    # 逐档渲染为 RGBA PNG，再手写 ICO 容器装配（PNG 帧，Windows 全版本支持）。
    # 这样多尺寸一定有保证，且保留逐档绘制（小尺寸自动简化）。
    frames = []  # (size, png_bytes)
    for s in SIZES:
        buf = io.BytesIO()
        render(s).save(buf, format="PNG")
        frames.append((s, buf.getvalue()))

    offset = 6 + 16 * len(frames)
    with open(out, "wb") as f:
        f.write(struct.pack("<HHH", 0, 1, len(frames)))  # ICONDIR
        for s, data in frames:
            w = s % 256  # 256 在 ICO 目录里记 0
            # ICONDIRENTRY: w,h,colorcount,reserved,planes,bitcount,bytesInRes,imageOffset
            f.write(struct.pack("<BBBBHHII", w, w, 0, 0, 1, 32, len(data), offset))
            offset += len(data)
        for _, data in frames:
            f.write(data)

    print(f"已生成 {out}")
    print("尺寸档位:", SIZES, "  帧数:", len(frames))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
