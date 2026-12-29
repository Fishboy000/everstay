# -*- coding: utf-8 -*-
r"""提示音 · 候选音效生成器（纯标准库，无外部依赖/素材/联网）

用途：批量生成通知音候选，试听后选定 → 拷进 companion-ui\assets\sounds\ → 设置页切换。
调参：改下面的时长/音高/衰减/音量后重跑本脚本即可。
运行：<项目根>\.venv\Scripts\python.exe companion-ui\runtime\soundfx_generator.py
"""
import math
import random
import struct
import wave
from pathlib import Path

SR = 44100
OUT = Path(__file__).resolve().parent
random.seed(20260918)


# ---------------- 基础合成 ----------------
def _env(t, dur, attack=0.006, decay=4.5):
    """快起 + 指数衰减；尾部 12ms 线性淡出防爆音"""
    if t < 0 or t > dur:
        return 0.0
    a = min(1.0, t / attack) if attack > 0 else 1.0
    fade = min(1.0, (dur - t) / 0.012) if dur - t < 0.012 else 1.0
    return a * math.exp(-decay * t) * fade


def note(freq, dur, amp=0.32, decay=4.5, harm=(1.0, 0.22, 0.08), attack=0.006,
         vibrato=0.0, vib_rate=5.5, glide=0.0):
    """一个音：可带泛音、滑音(glide 为终点频率，0=不滑)、颤音"""
    n = int(SR * dur)
    out = []
    for i in range(n):
        t = i / SR
        f = freq if glide <= 0 else freq + (glide - freq) * (t / dur)
        if vibrato:
            f *= 1.0 + vibrato * math.sin(2 * math.pi * vib_rate * t)
        s = sum(h * math.sin(2 * math.pi * f * k * t) for k, h in enumerate(harm, 1))
        out.append(amp * s / sum(harm) * 1.6 * _env(t, dur, attack, decay))
    return out


def bell(freq, dur, amp=0.30, decay=3.2):
    """钟/风铃色：非谐泛音比（金属感但柔）"""
    return note(freq, dur, amp=amp, decay=decay,
                harm=(1.0, 0.55, 0.28, 0.14, 0.07))


def marimba(freq, dur, amp=0.30, decay=11.0):
    """马林巴/木琴：亮泛音 + 快衰减"""
    return note(freq, dur, amp=amp, decay=decay, harm=(1.0, 0.35, 0.10, 0.04),
                attack=0.003)


def pluck(freq, dur, amp=0.30, decay=7.0):
    """拨弦：泛音偏多 + 稍慢衰减"""
    return note(freq, dur, amp=amp, decay=decay,
                harm=(1.0, 0.5, 0.3, 0.18, 0.10), attack=0.004)


def musicbox(freq, dur, amp=0.26, decay=9.0):
    """八音盒：亮、脆、微颤"""
    return note(freq, dur, amp=amp, decay=decay, harm=(1.0, 0.4, 0.22, 0.12),
                attack=0.003, vibrato=0.004, vib_rate=7.0)


def noise_hit(dur=0.02, amp=0.5, decay=120.0):
    """噪声瞬态：给敲击/木块感加"打击点" """
    n = int(SR * dur)
    return [amp * (random.random() * 2 - 1) * math.exp(-decay * (i / SR)) for i in range(n)]


def lowpass(sig, cutoff=2600.0):
    """一阶低通：削掉电子感的高频毛刺"""
    rc = 1.0 / (2 * math.pi * cutoff)
    dt = 1.0 / SR
    a = dt / (rc + dt)
    out, prev = [], 0.0
    for s in sig:
        prev += a * (s - prev)
        out.append(prev)
    return out


def silence(sec):
    return [0.0] * int(SR * sec)


def mix(*layers):
    n = max(len(l) for l in layers)
    return [sum(l[i] if i < len(l) else 0.0 for l in layers) for i in range(n)]


def norm(sig, peak=0.82):
    m = max((abs(s) for s in sig), default=0.0)
    return [s / m * peak for s in sig] if m > 0 else sig


def write_wav(name, sig):
    p = OUT / name
    with wave.open(str(p), "w") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(b"".join(
            struct.pack("<h", max(-32767, min(32767, int(s * 32767)))) for s in norm(sig)))
    return p


# ---------------- 候选音 ----------------
C5, D5, E5, G5 = 523.25, 587.33, 659.25, 783.99
A5, C6, D6, E6, G6 = 880.00, 1046.50, 1174.66, 1318.51, 1568.00
A6, B6, C7 = 1760.00, 1975.53, 2093.00

CANDS = {
    "01_柔铃双音":  mix(note(G5, .85, amp=.30, decay=4.0),
                        silence(.13) + note(C6, .72, amp=.27, decay=4.2)),
    "02_水滴":      note(1350, .34, amp=.36, decay=9.5, harm=(1.0, .12), glide=780),
    "03_三音轻敲":  mix(marimba(C6, .30, .26),
                        silence(.09) + marimba(E6, .30, .24),
                        silence(.18) + marimba(G6, .34, .22)),
    "04_应答双音":  mix(note(1108.7, .45, amp=.28, decay=6.5),
                        silence(.12) + note(830.6, .62, amp=.25, decay=4.5)),
    "05_风铃":  mix(bell(C6, 1.1, .26, 2.6),
                        silence(.07) + bell(G6, 1.0, .22, 2.8),
                        silence(.15) + bell(C7, .95, .18, 3.0),
                        silence(.24) + bell(E6, .90, .14, 3.4)),
    "06_八音盒":    mix(musicbox(E6, .7, .26),
                        silence(.10) + musicbox(G6, .65, .22),
                        silence(.20) + musicbox(C7, .60, .18)),
    "07_双短响":    mix(note(E6, .10, amp=.30, decay=26, harm=(1.0, .2)),
                        silence(.085) + note(E6, .16, amp=.28, decay=18, harm=(1.0, .2))),
    "08_清脆点击":  mix(noise_hit(.012, .45, 200), note(C7, .07, amp=.30, decay=42,
                                                          harm=(1.0, .3), attack=.001)),
    "09_低音木块":  mix(noise_hit(.02, .38, 110), note(233.1, .17, amp=.34, decay=20,
                                                          harm=(1.0, .35, .12), attack=.002)),
    "10_和弦铃":    mix(note(C6, .95, amp=.20, decay=4.2),
                        note(E6, .95, amp=.17, decay=4.4),
                        note(G6, .95, amp=.14, decay=4.6)),
    "11_上行琶音":  mix(note(C6, .50, amp=.24, decay=9),
                        silence(.055) + note(E6, .50, amp=.22, decay=9),
                        silence(.110) + note(G6, .55, amp=.20, decay=8),
                        silence(.165) + note(C7, .60, amp=.17, decay=7)),
    "12_三角铁":    mix(note(2637.0, 1.0, amp=.22, decay=4.5,
                             harm=(1.0, .5, .22, .1)),
                        silence(.02) + noise_hit(.014, .28, 170)),
    "13_气泡":      mix(note(620, .11, amp=.30, decay=16, glide=1180),
                        silence(.075) + note(760, .13, amp=.26, decay=15, glide=1420)),
    "14_叮咚温柔":  mix(note(E6, .55, amp=.26, decay=6.5),
                        silence(.14) + note(D6, .80, amp=.24, decay=4.2)),
    "15_电子拨弦":  lowpass(pluck(A5, .42, amp=.32, decay=8.5), 2400),
    "16_蝉声点缀":  note(A6, .30, amp=.20, decay=9, harm=(1.0, .25), vibrato=.05,
                         vib_rate=44, attack=.004),

    # ---------------- 第二批：可爱 / 少女向 ----------------
    # 思路：高音区 + 短跳音 + 圆润音色(三角波/木琴) + 快速小滑音，避开方波电子味
    "17_元气三连":  mix(marimba(C6, .12, .30, 30),
                        silence(.075) + marimba(E6, .12, .28, 30),
                        silence(.150) + marimba(G6, .18, .26, 24)),
    "18_元气四连":  mix(marimba(C6, .10, .28, 34),
                        silence(.062) + marimba(D6, .10, .27, 34),
                        silence(.124) + marimba(E6, .10, .26, 34),
                        silence(.186) + marimba(G6, .18, .25, 26)),
    # 圆润音色预设：三角波 = 只留奇数泛音、按 k² 衰减
    "19_泡泡双连":  mix(note(620, .11, amp=.32, decay=15, harm=(1.0, .1), glide=1180),
                        silence(.105) + note(760, .13, amp=.28, decay=14,
                                             harm=(1.0, .1), glide=1430)),
    "20_圆润小铃":  mix(note(C6, .50, amp=.30, decay=6.0,
                             harm=(1.0, 0, .111, 0, .04), vibrato=.006, vib_rate=6.5),
                        silence(.02) + note(C7, .40, amp=.13, decay=8.0,
                                            harm=(1.0, 0, .111, 0, .04))),
    "21_8bit双音":  mix(note(E6, .10, amp=.26, decay=24, harm=(1.0, 0, .333, 0, .2)),
                        silence(.08) + note(A6, .16, amp=.24, decay=16,
                                            harm=(1.0, 0, .333, 0, .2))),
    # 铃铛晃动感 = 两个相差 0.8% 的同音叠在一起产生拍频
    "22_叮铃小摇":  mix(note(G6, .55, amp=.20, decay=7),
                        note(G6 * 1.008, .55, amp=.18, decay=7),
                        silence(.13) + note(C7, .45, amp=.15, decay=8),
                        note(C7 * 1.008, .45, amp=.13, decay=8)),
    "23_木琴滑奏":  mix(noise_hit(.010, .22, 220),
                        note(C6, .34, amp=.30, decay=10, harm=(1.0, .3, .08), glide=C7)),
    "24_甜上升双音": mix(note(G5, .30, amp=.30, decay=9,
                              harm=(1.0, 0, .111, 0, .04)),
                        silence(.11) + note(C6, .60, amp=.28, decay=5.5,
                                            harm=(1.0, 0, .111, 0, .04))),
    "25_卡哇伊Pop": mix(note(300, .13, amp=.32, decay=17, harm=(1.0, .15), glide=1120),
                        silence(.12) + note(1180, .10, amp=.16, decay=22, harm=(1.0, .1))),
    "26_八音盒小旋律": mix(musicbox(E6, .30, .27, 13),
                          silence(.105) + musicbox(G6, .30, .25, 13),
                          silence(.210) + musicbox(C7, .34, .23, 12),
                          silence(.330) + musicbox(E6, .40, .20, 10)),
    "27_打点三连":  mix(note(C7, .06, amp=.30, decay=48, harm=(1.0, .25), attack=.001),
                        silence(.055) + note(C7, .06, amp=.28, decay=48,
                                             harm=(1.0, .25), attack=.001),
                        silence(.110) + note(C7, .10, amp=.26, decay=34,
                                             harm=(1.0, .25), attack=.001)),
    "28_轻快小跳":  mix(marimba(E6, .14, .30, 26),
                        silence(.10) + marimba(B6, .34, .26, 12)),
}


if __name__ == "__main__":
    for name, sig in CANDS.items():
        p = write_wav(name + ".wav", sig)
        print(f"{p.name:<22} {p.stat().st_size:>7} B  {len(sig)/SR:.2f}s")
    print(f"\n共 {len(CANDS)} 个 → {OUT}")
