# -*- coding: utf-8 -*-
"""xlib.text_split —— 长文本拆条（只按完整句边界拆 + CQ 段保护 + 合并）。

2026-10-18 从 `brain.py` 拆出（brain 拆分 · 批次 2 的配套）。
搬它的原因：`parse_brain_reply` / `_downgrade_chain`（解析层）要用 `smart_split_text`，
而它原来住在语音区（Z04）——不搬就会让「解析层 → 语音区」多一条反向依赖边。

2026-12-26 拆条口径重写（用户定调：**要么不切、要么切完整**）：
  ⛔ 删掉「超过 max_len 就在第 max_len 字硬切」「最后 10 字窗口里找空格/逗号断句」两套兜底——
     角色口语没有句末标点，旧逻辑会把「…看是个空｜缸又要念叨」切在词中间，或在逗号处留下半句。
  ✅ 只在**句末标点**（。！？!?…）和**换行**处断句（连续标点如 `……`/`？！` 留在一起）；
     相邻完整句合起来不超过 max_len 才合并；单句本身就超 max_len ⇒ 整句保留，绝不切字。
  ✅ 字数是**可见字数**：`[CQ:...]` 表情/媒体码不计入（代码占位不该吃字数预算）。

纯函数，零副作用：只用 `re`，不读配置、不建目录、不打日志。
⚠️ brain.py 用 `from xlib.text_split import ...` 重新导出，测试靠 `brain.xxx = fake` 打桩。
"""
import difflib
import re

_CQ_SEG_RE = re.compile(r"\[CQ:[^\[\]]*\]")
_SENT_END = "。！？!?…"          # 句末标点（逗号/分号/顿号/空格 不算句子边界）


def visible_len(text: str) -> int:
    """可见字数：去掉 [CQ:...] 段后的长度（表情/媒体码不占字数预算）。"""
    return len(_CQ_SEG_RE.sub("", str(text or "")))


def split_sentences(text: str) -> list:
    """把文本切成「完整句」单元（每句带着自己的句末标点；换行也是边界）。
    - 句内字符原样保留（逗号/空格/CQ 段都不断句）；连续句末标点（…… / ？！）不被拆散；
    - CQ 段里的标点不当句末（整段跳过）；
    - 只丢换行和各单元首尾空白，空单元丢弃；没有任何边界 ⇒ 返回 [text]（单元素）。"""
    text = str(text or "").strip()
    if not text:
        return []
    units = []
    buf = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch in "\r\n":
            if buf:
                u = "".join(buf).strip()
                if u:
                    units.append(u)
                buf = []
            i += 1
            continue
        m = _CQ_SEG_RE.match(text, i)
        if m:
            buf.append(m.group(0))
            i = m.end()
            continue
        buf.append(ch)
        i += 1
        if ch in _SENT_END:
            # 连着来的句末标点（…… / ？！ / ！？）一起留在本句
            while i < n and text[i] in _SENT_END:
                buf.append(text[i])
                i += 1
            u = "".join(buf).strip()
            if u:
                units.append(u)
            buf = []
    if buf:
        u = "".join(buf).strip()
        if u:
            units.append(u)
    return units or [text]


def split_sentence_pack(text: str, max_len: int) -> list:
    """按完整句拆开，再把相邻完整句贪心合并到接近 max_len 的短条（只在句子边界合并/断开）。
    - 单句可见字数 > max_len：这一句自己成条（原样整句保留，绝不硬切、不按逗号/空格断）；
    - 合并只在完整句之间：相邻句合起来可见字数 <= max_len 才并。
    返回非空短条列表。"""
    text = str(text or "").strip()
    if not text:
        return []
    units = split_sentences(text)
    out, buf = [], ""
    for u in units:
        if not buf:
            buf = u
        elif visible_len(buf) + visible_len(u) <= max_len:
            buf += u
        else:
            out.append(buf)
            buf = u
    if buf:
        out.append(buf)
    return out


def smart_split_text(text: str, max_len: int = 70, max_parts: int = 5) -> list:
    """把模型输出的长文本拆成 2~max_parts 条短消息（宁缺毋滥：够短/没有句子边界就不拆）。
    顺序：换行分段 → 句末标点拆句并合并 → 尾条合并；**没有硬切兜底**（单句超长整句保留）。

    2026-11-30 max_len 55→70：只是抬高门槛，超 70 仍会硬切（91 字那条切在「空｜缸」）。
    2026-12-26 彻底去掉硬切/逗号切：口语长句（无句末标点或超 max_len）一律整条发。
    返回非空短条列表。"""
    text = str(text or "").strip()
    if not text:
        return []
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return []
    if len(lines) > 1:
        parts = []
        for ln in lines:
            if visible_len(ln) > max_len:
                parts.extend(split_sentence_pack(ln, max_len))
            else:
                parts.append(ln)
    else:
        if visible_len(text) <= max_len:
            return [text]
        parts = split_sentence_pack(text, max_len)
    if not parts:
        return [text]
    if len(parts) <= max_parts:
        return parts
    return parts[: max_parts - 1] + ["".join(parts[max_parts - 1:])]


def sim_ratio(a: str, b: str) -> float:
    """文本相似度 0~1(去重判重用,标准库 difflib)"""
    if not a or not b:
        return 0.0
    return difflib.SequenceMatcher(None, a, b).ratio()