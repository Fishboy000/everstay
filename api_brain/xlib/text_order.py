# -*- coding: utf-8 -*-
"""记忆正文的时间顺序检查：拦“下午……上午……”“第二天下午……再补上午”这类倒叙。"""
import re

TIME_WORDS = ("凌晨", "早上", "上午", "中午", "下午", "傍晚", "晚上", "夜里", "深夜")
_DAY_PHRASES = ("第二天", "次日", "隔天", "前一晚", "前一天", "头一天", "当天", "那天")


def chronology_ok(note: str) -> bool:
    """按时间词出现位置扫描；句内和句间都要求 上午→下午→晚上。"""
    sents = [x.strip() for x in re.split(r"(?<=[。！？])", str(note or "")) if x.strip()]
    if not sents:
        return True
    last_time = None
    for s in sents:
        cleaned = s
        for p in _DAY_PHRASES:
            cleaned = cleaned.replace(p, "")
        hits = [(cleaned.find(w), i) for i, w in enumerate(TIME_WORDS) if w in cleaned]
        if not hits:
            continue
        for _pos, intra in sorted(hits):
            if last_time is not None and intra < last_time:
                return False
            last_time = intra
    return True
