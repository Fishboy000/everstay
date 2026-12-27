# -*- coding: utf-8 -*-
"""xlib.timefmt —— 时间格式化：相对时间词 / 时间跨度 / 消息时间戳迭代。

2026-10-18 从 `brain.py` 拆出（brain 拆分 · 批次 5 第一层）。
搬它的原因：主动消息（`_proactive_note` / `_followup_note`）与环境注记
（`build_env_note`）都要 `fmt_ago_precise` / `fmt_span` / `WEEK_CN` / `_iter_ts`；
不下沉的话，主动消息一旦搬出去就得反向 import brain，成环。

纯函数，零副作用；不读配置、不建目录、不打日志。
⚠️ brain.py 用 `from xlib.timefmt import ...` 重新导出，测试靠 `brain.xxx = fake` 打桩。
"""
from datetime import datetime


WEEK_CN = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]

def _parse_ts(s):
    try:
        return datetime.fromisoformat(str(s))
    except Exception:
        return None

def fmt_ago_precise(dt: datetime, base: datetime) -> str:
    """时间差 → 带"前"的精确描述，秒级可见（fmt_gap 对 <60s 只说"刚刚"，不够用）。
    2026-10-05：治"时间跳变" —— 注入里需要出现"11 秒前"这种量级。"""
    secs = max(0, int((base - dt).total_seconds()))
    if secs < 60:
        return f"{secs} 秒前"
    mins = secs // 60
    if mins < 60:
        return f"{mins} 分钟前"
    hours = mins // 60
    if hours < 24:
        return f"{hours} 小时前"
    return f"{hours // 24} 天前"

def fmt_span(dt: datetime, base: datetime) -> str:
    """时间差 → 不带'前'的间隔描述（几秒/几分钟/x 小时/x 天），用于'隔了 X 才回'等"""
    secs = max(0, int((base - dt).total_seconds()))
    if secs < 60:
        return "几秒"
    mins = secs // 60
    if mins < 60:
        return f"{mins} 分钟"
    hours = mins // 60
    if hours < 24:
        return f"{hours} 小时"
    return f"{hours // 24} 天"

def _iter_ts(recs):
    """返回 (ts, direction, message) 列表（已解析时间、有序）"""
    out = []
    for rec in recs:
        t = _parse_ts(rec.get("ts"))
        if t:
            out.append((t, rec.get("direction"), str(rec.get("message", "")).strip()))
    return out

def fmt_last_self_note(last_self: datetime, now: datetime) -> str:
    """她自己上一条回复距现在多久 → 一句注记（2026-10-22 分档）。

    原实现只有「真实时间只过了这么久」一句，那是给秒级/分钟级写的；
    隔了一夜时（实测 18 小时）数字与措辞互相打架，等于告诉她"刚刚"。
    现在按间隔分档，跨天与否由代码判 —— 比较的结论由代码递，不让模型自己算。
    """
    secs = max(0, int((now - last_self).total_seconds()))
    if secs < 3 * 3600:
        return f"- 你自己上一条消息是{fmt_ago_precise(last_self, now)}发出的 —— 真实时间只过了这么久"
    head = (f"- 你和对方上一次说话是{last_self:%m-%d %H:%M}，"
            f"到现在已经过了{fmt_span(last_self, now)} —— 这不是刚刚发生的事")
    if last_self.date() != now.date():
        head += (f"。现在是第二天（{now:%m-%d} {WEEK_CN[now.weekday()]}）："
                 f"中间那段时间你没有记录，别把上一次说话当成刚发生的，也别自己编中间发生了什么")
    return head + "。"

