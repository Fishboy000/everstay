# -*- coding: utf-8 -*-
"""xlib.event_extract —— 对话 → 原始事件的结构化抽取与渲染（2026-12-06）

设计目标：
- 原始事件池是记忆沉淀的原材料，要保留细节；
- 但正文必须先写事件核心，再写原因/过程/结果；
- 不逐句转写聊天，不把“他说/我说”当正文主干；
- 用 JSON 字段把“核心/细节/结果”分开，代码负责渲染，减少自由文本跑偏。
"""
from __future__ import annotations

import json
import re
from typing import Callable

from .llm import call_api
from .prompt_library import load_prompt_block

# 2026-12-08：两份 system prompt 正文已迁到 rules\后台提示词库.md 的
#   「原始事件·结构化」/「原始事件·自然」；调用时读块，代码不留第二份正文。

MOOD_WORDS = {
    "甜", "暖", "感动", "骄傲", "惊喜", "安心", "心动", "害羞", "想念",
    "吃醋", "亲昵", "好笑", "糗", "无语", "委屈", "生气", "心疼",
    "难过", "想哭", "紧张", "遗憾", "后悔",
}
_MOOD_RE = re.compile(r"^([\u4e00-\u9fa5]{1,4})(?:0?\.?\d+)?$")
# 只有这些“共同动作”标记，才允许把单方 who 抬成“我们”；
# 仅仅正文里同时出现“我/他”（如“他给我披外套”）不算共同事件。
JOINT_RE = re.compile(r"(我们|我俩|两人|两个人|一起|一块|互相|彼此|共同|陪同)")

# 2026-12-25：消息引用标记（[ref=main:1798118058165]）—— 只做引用校验，不进事件正文。
_REF_TOKEN_RE = re.compile(r"\[ref=([A-Za-z0-9_]+):([^\]\s]+)\]")
_REF_VALUE_RE = re.compile(r"^(?:\[?ref=)?([A-Za-z0-9_]+):([^\]\s]+)\]?$")


def _allowed_refs(raw) -> set[str]:
    return {"%s:%s" % (m.group(1), m.group(2))
            for m in _REF_TOKEN_RE.finditer(str(raw or ""))}


def _clean_msg_refs(ev: dict, allowed: set[str]) -> list[str]:
    """模型给的 msg_refs → 合法引用列表（只允许本次输入出现过的 ref；0~8 个；去重保序）。"""
    if not isinstance(ev, dict) or not allowed:
        return []
    raw = ev.get("msg_refs")
    if isinstance(raw, str):
        parts = re.split(r"[\s,，;；]+", raw.strip())
    elif isinstance(raw, (list, tuple)):
        parts = [str(x).strip() for x in raw]
    else:
        return []
    out = []
    for p in parts:
        if not p:
            continue
        m = _REF_VALUE_RE.match(p.strip().strip('"\'`').strip())
        if not m:
            continue
        ref = "%s:%s" % (m.group(1), m.group(2))
        if ref not in allowed or ref in out:
            continue
        out.append(ref)
        if len(out) >= 8:
            break
    return out


def _clean(s) -> str:
    return re.sub(r"\s+", " ", str(s or "").strip()).strip("；;。 ")


def _parse(raw) -> list[dict]:
    s = str(raw or "").strip()
    if s.startswith("```"):
        s = re.sub(r"^```(?:json)?\s*", "", s, flags=re.I)
        s = re.sub(r"\s*```$", "", s)
    try:
        obj = json.loads(s)
    except Exception:
        m = re.search(r"\{.*\}", s, re.S)
        if not m:
            raise ValueError("模型返回不是 JSON")
        obj = json.loads(m.group(0))
    evs = obj.get("events") if isinstance(obj, dict) else None
    if not isinstance(evs, list):
        raise ValueError("events 不是数组")
    return evs


def _fix_who(who: str, core: str) -> str:
    """核首先出现的人称与 who 不一致时，按事件主语兜底修正。
    只有明确的共同动作标记才升为“我们”；不然“他给我披外套”仍是他的事。"""
    if who == "我" and core.startswith("他"):
        if JOINT_RE.search(core):
            return "我们"
        return "他"
    if who == "他" and core.startswith("我"):
        if JOINT_RE.search(core):
            return "我们"
        return "我"
    if who == "我们" and not JOINT_RE.search(core):
        if core.startswith("他"):
            return "他"
        if core.startswith("我"):
            return "我"
    return who


def _join_natural(parts: list[str]) -> str:
    out = "。".join(p.replace("；", "，").strip("。 ") for p in parts if p)
    if out and not out.endswith(("。", "！", "？")):
        out += "。"
    return out


def _fit_natural(core: str, detail: str, outcome: str, weight: str, room: int,
                 include_outcome: bool = False) -> str:
    """超长时优先保 core 和 outcome；detail 按整句取舍，绝不把结果截掉。"""
    ds = [x.strip() for x in re.split(r"(?<=[。！？])", detail or "") if x.strip()]
    for n in range(len(ds), -1, -1):
        ps = [core] + ds[:n]
        if include_outcome and outcome:
            ps.append(outcome)
        cand = _join_natural(ps)
        if len(cand) <= room:
            return cand
    fallback = _join_natural([core] + ([outcome] if include_outcome and outcome else []))
    if len(fallback) > room:
        fallback = fallback[:room].rstrip("。；， ") + "。"
    return fallback


def _fix_body_who(who: str, body: str) -> str:
    """正文里双方都出现且确有共同动作时，才从“他/我”升为“我们”；
    只是对方在句子里作为受益者/旁观者出现，不升级。"""
    if who in ("我", "他") and (
            "我们" in body
            or ("我" in body and "他" in body and JOINT_RE.search(body))):
        return "我们"
    return who


# 开源解耦 W4：实例名/用户称呼从配置读（缺省兜底示例角色），运行时与硬编码版字节级一致。
try:
    from xlib.llm import load_config
except Exception:
    try:
        from .llm import load_config
    except Exception:
        load_config = None
if load_config is not None:
    try:
        _c0, _p0, _pe0 = load_config()
        _SELF = str((_p0 or {}).get("name") or "小满")
        _USER = str((_c0.get("impression_card") or {}).get("nick") or "主人")
    except Exception:
        _SELF, _USER = "小满", "主人"
else:
    _SELF, _USER = "小满", "主人"
def _normalize_names(s: str) -> str:
    """原始事件正文只允许第一/第三人称，不把“用户/角色/她”留在正文。"""
    return (str(s or "").replace(_USER, "他")
            .replace(_SELF, "我").replace("她", "我"))


def render_natural(ev: dict, line_max: int = 150) -> str | None:
    """自然叙述版：core/detail/outcome 各是完整句子，用句号连接；按 weight 控制详略。"""
    if not isinstance(ev, dict):
        return None
    who = str(ev.get("who") or "").strip()
    if who not in ("我", "他", "我们"):
        return None
    core = _normalize_names(_clean(ev.get("core")).rstrip("。"))
    detail = _normalize_names(_clean(ev.get("detail")).rstrip("。"))
    outcome = _normalize_names(_clean(ev.get("outcome")).rstrip("。"))
    if not core:
        return None
    who = _fix_who(who, core)
    weight = str(ev.get("weight") or "medium").strip().lower()
    if weight not in ("high", "medium", "low"):
        weight = "medium"
    try:
        mentions = int(ev.get("mentions") or 1)
    except Exception:
        mentions = 1
    kind = str(ev.get("kind") or "").strip().lower()
    if kind not in ("event", "thread"):
        kind = "thread" if mentions >= 2 else "event"
    # 用自然叙述把“只提一嘴”和“多次聊到”显性化，避免详略看起来一样。
    repeated = ("多次", "反复", "几次", "好几", "聊了几轮", "绕回")
    if kind == "thread" and mentions >= 3 and not any(x in core for x in repeated):
        core = "这件事你们这天反复聊到，" + core
    elif weight == "low" and mentions <= 1 and kind == "event":
        core = "聊天时顺口提到，" + core
    parts = [core]
    if detail:
        parts.append(detail)
    if outcome and (weight == "high" or (weight != "low" and ev.get("promise") is True)):
        parts.append(outcome)
    # 自然叙述：句号连接；分号改成逗号，避免“雷霆短句”式三截拼贴。
    body = _join_natural(parts)
    if not body:
        return None
    if not body.endswith(("。", "！", "？")):
        body += "。"
    who = _fix_body_who(who, body)
    time_s = str(ev.get("time") or "").strip()
    if not re.match(r"^\d{2}:\d{2}$", time_s):
        time_s = ""
    tail = ""
    mood = _clean(ev.get("mood"))
    mm = _MOOD_RE.match(mood) if mood else None
    if mm and mm.group(1) in MOOD_WORDS:
        tail += " #" + mood
    if ev.get("promise") is True:
        tail += " #约定"
    carrier = str(ev.get("carrier") or "").strip()
    if carrier in ("线上", "当面"):
        tail += " @" + carrier
    prefix = (time_s + " " if time_s else "") + "[%s] " % who
    room = max(20, line_max - len(prefix) - len(tail))
    if len(body) > room:
        body = _fit_natural(core, detail, outcome, weight, room,
                            include_outcome=bool(outcome and outcome in parts))
    return prefix + body + tail


def render(ev: dict, line_max: int = 150) -> str | None:
    if not isinstance(ev, dict):
        return None
    who = str(ev.get("who") or "").strip()
    if who not in ("我", "他", "我们"):
        return None
    core = _clean(ev.get("core"))
    detail = _clean(ev.get("detail"))
    outcome = _clean(ev.get("outcome"))
    body = "；".join(x for x in (core, detail, outcome) if x)
    if not body:
        return None
    who = _fix_who(who, core)
    time_s = str(ev.get("time") or "").strip()
    if not re.match(r"^\d{2}:\d{2}$", time_s):
        time_s = ""
    tail = ""
    mood = _clean(ev.get("mood"))
    mm = _MOOD_RE.match(mood) if mood else None
    if mm and mm.group(1) in MOOD_WORDS:
        tail += " #" + mood
    if ev.get("promise") is True:
        tail += " #约定"
    carrier = str(ev.get("carrier") or "").strip()
    if carrier in ("线上", "当面"):
        tail += " @" + carrier
    prefix = (time_s + " " if time_s else "") + "[%s] " % who
    room = max(20, line_max - len(prefix) - len(tail))
    if len(body) > room:
        cut = body[:room]
        if "；" in cut:
            cut = cut.rsplit("；", 1)[0]
        body = cut.rstrip("；;。 ")
    line = prefix + body + tail
    # 原始事件行不带 "- "，由调用方按池子格式补。
    return line


def generate(provider, y_full: str, weekday: str, raw: str,
             per_day: int = 3, line_max: int = 150,
             call_fn: Callable | None = None,
             return_meta: bool = False):
    """从一天对话生成原始事件行（不带 "- " 前缀）。失败抛异常，空事件返回 []。

    return_meta=True → [{"line": 事件行, "msg_refs": [合法引用]}]；默认仍返回字符串列表（兼容）。
    """
    user = (
        f"这一天是 {y_full}（{weekday}）。\n\n"
        f"那一整天的对话原文（每条已截断）：\n{raw}\n\n"
        "按规则只输出 JSON。最多 %d 条。" % int(per_day)
    )
    messages = [{"role": "system", "content": load_prompt_block("原始事件·结构化")},
                {"role": "user", "content": user}]
    if call_fn is not None:
        raw_out = call_fn(messages, "event_extract", 1)
    else:
        raw_out = call_api(provider, messages, 0.4, 1600,
                           json_mode=True, thinking=False)
    evs = _parse(raw_out)
    allowed = _allowed_refs(raw)
    lines, metas = [], []
    for ev in evs[:max(1, int(per_day))]:
        line = render(ev, line_max=line_max)
        if line:
            lines.append(line)
            metas.append({"line": line, "msg_refs": _clean_msg_refs(ev, allowed)})
    if return_meta:
        return metas
    return lines


def generate_natural(provider, y_full: str, weekday: str, raw: str,
                     per_day: int = 3, line_max: int = 150,
                     call_fn: Callable | None = None,
                     return_raw: bool = False,
                     return_meta: bool = False):
    """自然叙述版：按 weight 控制详略，用句号连接完整句子。

    return_meta=True → [{"line": 事件行, "msg_refs": [合法引用]}]；
    默认仍返回字符串列表；return_raw=True 保持旧行为返回 (evs, lines)。
    """
    user = (
        f"这一天是 {y_full}（{weekday}）。\n\n"
        f"那一整天的对话原文（每条已截断）：\n{raw}\n\n"
        "按规则只输出 JSON。最多 %d 条。" % int(per_day)
    )
    messages = [{"role": "system", "content": load_prompt_block("原始事件·自然")},
                {"role": "user", "content": user}]
    if call_fn is not None:
        raw_out = call_fn(messages, "event_extract_natural", 1)
    else:
        raw_out = call_api(provider, messages, 0.4, 1800,
                           json_mode=True, thinking=False)
    evs = _parse(raw_out)
    allowed = _allowed_refs(raw)
    lines, metas = [], []
    for ev in evs[:max(1, int(per_day))]:
        line = render_natural(ev, line_max=line_max)
        if line:
            lines.append(line)
            metas.append({"line": line, "msg_refs": _clean_msg_refs(ev, allowed)})
    if return_meta:
        return metas
    if return_raw:
        return evs, lines
    return lines

