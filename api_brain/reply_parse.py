# -*- coding: utf-8 -*-
"""reply_parse —— LLM 回复的容错解析 / JSON 抢救 / 形态硬错判定（纯解析，不碰网络）。

2026-10-18 从 `brain.py` 拆出（brain 拆分 · 批次 2）。

⛔ **边界：本模块不 import `call_api`、不发起任何网络请求。**
   原因：`test_side_char.py` 靠 `brain.call_api = fake` 打桩；若把调 API 的
   `resolve_brain_reply` 也搬进来，它读的会是本模块的 `call_api`，桩打不中——
   测试照样绿但什么也没验（最阴的坑）。所以 `resolve_brain_reply` 留在 brain，
   它从本模块 import 解析函数、自己调 brain 侧被桩替换的 `call_api`。

⚠️ brain.py 用 `from reply_parse import ...` 重新导出，测试靠 `brain.xxx = fake` 打桩。
"""
import json
import re

from xlib.common import log
from xlib.outbound import _CQ_ANY_SEG_RE
from xlib.text_split import smart_split_text, visible_len

# 2026-12-26 单条 reply 的可见字数安全上限（不算 [CQ:...] 表情码）：
#   <= 上限 ⇒ 原样整条发，代码绝不拆条（分不分条由模型用 replies 决定——提示词「默认一条 reply」）；
#   >  上限才按句末标点/换行拆成完整句（见 _parse_brain_reply 的 reply 分支）。
_REPLY_SOFT_LIMIT = 200


def _api_attempts_left(max_attempts, used) -> int:
    """剩余可用 API 请求额度（不小于 0）。used=已真实发出的 HTTP 请求次数。"""
    try:
        return max(0, int(max_attempts) - int(used))
    except Exception:
        return 0

def _looks_like_brain_json(s) -> bool:
    s = (str(s) if s is not None else "").strip()
    return s.startswith("{") and ('"replies"' in s or '"reply"' in s)

def _escape_inner_quotes(s: str) -> str:
    """修复 JSON 字符串【值内部】的裸双引号（模型常犯：引语用了未转义的半角 " ）。
    结构判定：引号前(跳空白)为 { [ , : 或在串首 → 字符串起始引号；
    引号后(跳空白)为 : , } ] 或在串尾 → 字符串结束引号；其余一律视为串内裸引号，转义成 \"。"""
    out = []
    n = len(s); i = 0; in_str = False
    OPEN = frozenset('{[:,')
    CLOSE = frozenset(':},]')
    while i < n:
        ch = s[i]
        if ch == '\\' and in_str and i + 1 < n:      # 已转义字符（含 \"）原样保留
            out.append(ch); out.append(s[i + 1]); i += 2; continue
        if ch == '"':
            if not in_str:
                k = i - 1
                while k >= 0 and s[k] in ' \t\r\n':
                    k -= 1
                if k < 0 or s[k] in OPEN:
                    in_str = True; out.append(ch)
                else:
                    out.append('\\"')                 # 串外异常引号，保守转义
            else:
                k = i + 1
                while k < n and s[k] in ' \t\r\n':
                    k += 1
                if k >= n or s[k] in CLOSE:
                    in_str = False; out.append(ch)
                else:
                    out.append('\\"')                 # 串内裸引号 → 转义
            i += 1; continue
        out.append(ch); i += 1
    return ''.join(out)

def _escape_raw_controls(s: str) -> str:
    """2026-12-03：JSON 字符串值里出现**未转义的换行/制表符**（模型想分段就敲了真回车）→ 转成 \\n 等转义。
    只处理串内控制字符，串外（结构空白）原样保留；反斜杠转义状态严格跟踪，不碰已转义序列。
    背景：面对面线实测第 5 轮，reply 里带真实换行 ⇒ json.loads 报非法 ⇒ 整轮不发。"""
    out = []
    in_str = False
    esc = False
    _MAP = {"\n": "\\n", "\r": "\\r", "\t": "\\t"}
    for ch in s:
        if esc:
            out.append(ch); esc = False; continue
        if ch == "\\":
            out.append(ch); esc = True; continue
        if ch == '"':
            in_str = not in_str; out.append(ch); continue
        if in_str and ch in _MAP:
            out.append(_MAP[ch]); continue
        out.append(ch)
    return "".join(out)


def _clean_reply_seg(seg):
    """P0-4b：抢救/修复出口台词统一清洗——去残留半角双引号（引语一律用「」）、按行拆条、丢空白与空条。"""
    seg = str(seg).replace('\\"', '"').replace('"', '')
    return [q.strip() for q in seg.splitlines() if q.strip()]

def _salvage_replies_text(cand: str):
    """JSON 彻底修不好时，只从 replies 数组体里抢救台词片段；数组未闭合/无 replies → 返回 []。
    P0-4b：每条经 _clean_reply_seg 去裸引号、拆换行。"""
    m = re.search(r'"replies"\s*:\s*\[(.*?)\]', cand, re.S)
    if not m:
        return []
    parts = re.split(r'"\s*,\s*"', m.group(1))
    out = []
    for idx, seg in enumerate(parts):
        if idx == 0:
            seg = re.sub(r'^\s*"', '', seg)
        if idx == len(parts) - 1:
            seg = re.sub(r'"\s*$', '', seg)
        out.extend(_clean_reply_seg(seg))
    return out

def _match_bracket(s: str, open_i: int, op: str = "{", cl: str = "}"):
    """P0-4b：从开括号下标起做字符串感知配平扫描（容忍串内括号、反斜杠转义），返回闭合下标；不闭合 → -1。"""
    depth = 0
    in_str = False
    esc = False
    i = open_i
    n = len(s)
    while i < n:
        c = s[i]
        if esc:
            esc = False
        elif c == "\\":
            esc = True
        elif c == '"':
            in_str = not in_str
        elif not in_str:
            if c == op:
                depth += 1
            elif c == cl:
                depth -= 1
                if depth == 0:
                    return i
        i += 1
    return -1

def _salvage_state(cand: str):
    """P0-4b：整体 JSON 修不好时，配对括号扫描单独抓 "state":{...} 尽力解析；拿不到/为空 → None。"""
    m = re.search(r'"state"\s*:\s*\{', cand)
    if not m:
        return None
    oi = cand.index("{", m.start())
    ci = _match_bracket(cand, oi)
    if ci < 0:
        return None
    sub = cand[oi:ci + 1]
    for att in (sub, _escape_inner_quotes(sub)):
        try:
            o = json.loads(att)
        except Exception:
            continue
        if isinstance(o, dict) and o:
            return o
    return None


# ============================================================
# 2026-12-04 · 形态漏网补齐
#   依据：生产 brain.log（9/6–12/3）里 7 次「抢救未取得任何台词 / 本轮不发」的真实原文。
#   七次的共同点：**台词本身完好，坏掉的只是结构** —— 旧抢救只认 `"replies": [ ... ]`
#   这一种写法，其余形态整轮丢掉。按形态补齐四类，另加 state 一类：
#     ① 被 max_tokens 截断：`{"reply":"…` —— 值完整、引号没闭合
#     ② Ruby/Hash 写法：`{:replies=>["…"]}`
#     ③ 键名写成中文：`{"回复": "…"}`
#     ④ `"replies": "一条字符串"` —— 合法 JSON、只是类型不是数组
#     ⑤ `"state": "位置：X，正在做：Y"` —— state 写成字符串（6 次帧冻结的真因）
#   ⛔ 纪律不变：只抢救**台词文本**，绝不把 JSON 壳当台词外发
#      （见 _dowgrade_chain 注释里的历史血案）。
# ============================================================
_KEY_ALIAS = (("回复", "reply"), ("回应", "reply"), ("答复", "reply"),
              ("状态帧", "state"), ("状态", "state"),
              ("值得记", "memorable"), ("重要", "memorable"))
_STATE_SCALAR_KEYS = ("位置", "正在做", "心情", "关系阶段", "进行中约定")
_TAIL_ENDS = ("。", "！", "？", "…", "；", "!", "?", ";")


def _loosen_json_text(s: str) -> str:
    """把"不是 JSON、但明显是结构化输出"的写法归一成合法 JSON 文本（纯文本替换）。
    只在 json.loads 失败后才尝试 ⇒ 正常路径零影响。"""
    t = str(s or "")
    if "=>" in t:
        # 符号键 :replies =>  →  "replies":
        t = re.sub(r'(?<=[\[{,])\s*:([A-Za-z_][A-Za-z0-9_]*)\s*=>',
                   lambda m: '"%s":' % m.group(1), t)
        t = t.replace("=>", ":")          # 值后面的箭头一律当冒号
    for zh, en in _KEY_ALIAS:
        # ⚠️ 只换"键"（后面紧跟冒号），不换"值"——否则台词里正好是「状态」两个字会被改掉。
        t = re.sub(r'"%s"\s*:' % re.escape(zh), '"%s":' % en, t)
    return t


def _salvage_str_value(cand: str, key: str):
    """从（可能截断的）JSON 文本里抠出某个**字符串键**的值 → (值, 是否闭合)。
    不看整体合法性，只做"值级"抢救：结构坏了、台词还在，这是唯一出路。"""
    m = re.search(r'"%s"\s*:\s*"' % re.escape(key), str(cand or ""))
    if not m:
        return "", True
    i, n, buf = m.end(), len(cand), []
    while i < n:
        ch = cand[i]
        if ch == "\\" and i + 1 < n:
            buf.append({"n": "\n", "t": "\t", "r": "\r"}.get(cand[i + 1], cand[i + 1]))
            i += 2
            continue
        if ch == '"':
            return "".join(buf), True
        buf.append(ch)
        i += 1
    return "".join(buf), False        # 引号没闭合 = 被截断


def _trim_open_tail(t: str, limit: int = 500) -> str:
    """截断样本专用：砍到最后一个句末标点，别把半句话发出去。只在"未闭合"时调用。"""
    t = str(t or "").strip()
    if not t:
        return t
    cut = max([t.rfind(x) for x in _TAIL_ENDS] + [-1])
    if cut > 15:
        t = t[:cut + 1]
    return t[:limit]


def _state_from_text(txt: str):
    """把 `位置：X，正在做：Y，心情：Z` 这类拍平写法 → dict。认不出任何已知键 ⇒ None。"""
    out = {}
    for seg in re.split(r"[，,；;、]+", str(txt or "")):
        for k in _STATE_SCALAR_KEYS:
            m = re.match(r"\s*%s\s*[:：]\s*(.+)" % re.escape(k), seg)
            if m:
                out[k] = m.group(1).strip()
                break
    return out or None


def _parse_state_scalar(cand: str):
    """`"state": "位置：X，正在做：Y"` → dict。只在整体 state 抢救失败后兜底。
    另兼容另一种实测形态：`"state":"位置：X","正在做":"Y"`（缺花括号、键值裸放在对象里）。"""
    out = {}
    txt, _ = _salvage_str_value(cand, "state")
    if txt.strip():
        out = _state_from_text(txt) or {}
    if not out:
        _m = re.search(r'"state"\s*:', str(cand or ""))
        if _m:
            seg = cand[_m.end(): _m.end() + 400]
            for k in _STATE_SCALAR_KEYS:
                mm = re.search(r'"%s"\s*:\s*"([^"]*)"' % re.escape(k), seg)
                if mm:
                    out[k] = mm.group(1)
    return out or None


def _salvage_str_value_multi(cand: str, key: str):
    """抠某个字符串键的值，并把**紧跟着的裸字符串**一并收下 → (值列表, 是否闭合)。
    实测形态：`"replies": "A", "B", "C"` —— 多条台词排成一排、只有第一句挂了键，
    旧抢救只认数组，第二句之后全丢。遇到"下一个键"的裸串（后面紧跟冒号）立即停。"""
    t = str(cand or "")
    m = re.search(r'"%s"\s*:\s*"' % re.escape(key), t)
    if not m:
        return [], True
    i, n, out, closed = m.end(), len(t), [], True

    def _read(k):
        buf = []
        while k < n:
            ch = t[k]
            if ch == "\\" and k + 1 < n:
                buf.append({"n": "\n", "t": "\t", "r": "\r"}.get(t[k + 1], t[k + 1]))
                k += 2
                continue
            if ch == '"':
                return "".join(buf), k + 1, True
            buf.append(ch)
            k += 1
        return "".join(buf), k, False

    val, i, closed = _read(i)
    out.append(val)
    if not closed:
        return out, False
    while True:
        mm = re.match(r'\s*,\s*"', t[i:])
        if not mm:
            break
        j = i + mm.end()
        val, j, _ok = _read(j)
        rest = t[j: j + 40]
        if re.match(r'\s*:', rest):        # 后面紧跟冒号 ⇒ 这是下一个键，不是台词
            break
        if val.strip():
            out.append(val)
        i = j
    return out, True


def _salvage_brain_json(cand: str) -> dict:
    """P0-4 抢救兜底 + P0-4b：台词去裸引号/拆换行，并尽力救 state/delay_seconds/memorable。
    state 救不回 → 不回 state 键（调用方仅在 isinstance(state,dict) 时更新，旧帧得以保留）并记 warning。"""
    cand = _loosen_json_text(cand)        # 2026-12-04 ②③：Ruby 写法 / 中文键名先归一
    replies = _salvage_replies_text(cand)
    if not replies:
        # 2026-12-04 ①④：单条 "reply" / "replies" 写成字符串；多条排成裸串也要收全
        for _k in ("reply", "replies"):
            _vals, _closed = _salvage_str_value_multi(cand, _k)
            if _vals and "".join(_vals).strip():
                if not _closed:
                    _vals[-1] = _trim_open_tail(_vals[-1])
                replies = _clean_reply_seg("\n".join(_vals))
                break
    st = _salvage_state(cand)
    if st is None:
        st = _parse_state_scalar(cand)     # 2026-12-04 ⑤：state 写成字符串
    if st is None:
        log.warning("[解析] 抢救未取得有效 state，本轮保留旧状态帧: %s", cand[:120])
    if not replies:
        # 2026-09-27：原先填「（这轮返回格式坏了）」当台词发进聊天 —— 系统文本绝不外发，本轮不发。
        log.warning("[解析] 抢救未取得任何台词（原文非 JSON / 无 replies / reply 值也抠不出），本轮不发回复: %s", str(cand)[:120])
        return {}
    out = {"replies": replies, "interval_seconds": 2}
    if st is not None:
        out["state"] = st
    dm = re.search(r'"delay_seconds"\s*:\s*(\d+)', cand)
    if dm:
        try:
            out["delay_seconds"] = int(dm.group(1))
        except Exception:
            log.warning("[_salvage_brain_json] 静默异常（原 except: pass）", exc_info=True)
    mb = re.search(r'"memorable"\s*:\s*(true|false)', cand)
    if mb:
        out["memorable"] = (mb.group(1) == "true")
    # 2026-10-24 情绪机制一期：格式坏掉时也尽力救两个新可选字段（救不回 → 缺省，不抛）
    for _k in ("mood_scope", "mood_weight"):
        _m = re.search(r'"%s"\s*:\s*"([^"]{0,8})"' % _k, cand)
        if _m:
            out[_k] = _m.group(1)
    # 2026-12-26 看图：抢救 saw（所见摘要）/ look（再看一眼）
    _sw = re.search(r'"saw"\s*:\s*"([^"]{0,400})"', cand)
    if _sw and _sw.group(1).strip():
        out["saw"] = _sw.group(1)
    if re.search(r'"look"\s*:\s*(?:1|true|"1")\b', cand):
        out["look"] = 1
    return out

BAD_REPLY_PLACEHOLDER = "（这轮返回格式坏了）"

_SYS_LEAK_RE = re.compile(
    r"^\s*(?:state|状态帧|frame|当前状态帧)\s*[:：]"
    r"|^\s*\[(?:当前状态帧|环境注记|前情提要|穿越线记忆|另一条线记忆|记忆网络|印象卡|重要日子)"
    r"|^\s*(?:位置|正在做|心情|最近话题|进行中约定)\s*[:：]"
    r"|｜\s*(?:正在做|最近话题|心情|位置)\s*[:：]"
    r"|（已持续\s*\d|（刚变）|（这状态最近提过了|（自上轮起未变|（同义重复"
)

def _is_system_leak(t: str) -> bool:
    """气泡是不是"系统注入行被当成台词"（状态帧 / 环境注记 / 各块头）。"""
    return bool(_SYS_LEAK_RE.search(str(t or "")))

def _guard_raw_json_line(t: str) -> str:
    """产出最后一道闸：疑似未解析 JSON / 系统注入行 都不当台词（丢该条 + warning）。"""
    if _is_system_leak(t):
        log.warning("[解析] 输出拦截：系统注入行被当作台词，已丢弃该条: %s", str(t)[:120])
        return ""
    if _looks_like_brain_json(t):
        log.warning("[解析] 输出拦截：疑似未解析 JSON 被当作台词，已丢弃该条（不再填系统提示）: %s", str(t)[:120])
        return ""          # 2026-09-27：原为 BAD_REPLY_PLACEHOLDER（系统文本外发）；返回空串由调用方丢弃
    return t

MOOD_SCOPES = ("他", "外面")
MOOD_WEIGHTS = ("轻", "中", "重")


def sanitize_mood_scope(v) -> str:
    """mood_scope 白名单（情绪机制一期 2026-10-24）：越界 / 空串 / 缺字段 → 缺省「他」。
    ⚠️ 与 current_mood 的 T9 口径**不同**：scope 越界只降级、不丢字段（定稿 §6）。"""
    s = str(v or "").strip()
    return s if s in MOOD_SCOPES else "他"


def sanitize_mood_weight(v) -> str:
    """mood_weight 白名单：越界 / 空串 / 缺字段 → 缺省「中」（D41 输出即显著）。"""
    s = str(v or "").strip()
    return s if s in MOOD_WEIGHTS else "中"


def mood_meta(parsed) -> tuple:
    """解析结果 → (scope, weight)。缺字段 / 空串 / 越界词三种输入都不抛错、一律降级到缺省。"""
    if not isinstance(parsed, dict):
        return "他", "中"
    return (sanitize_mood_scope(parsed.get("mood_scope")),
            sanitize_mood_weight(parsed.get("mood_weight")))


def parse_brain_reply(raw: str) -> dict:
    """对外入口：容错解析 + [字段] 埋点（2026-12-04）。埋点异常绝不影响解析结果。"""
    _tr = {}
    try:
        out = _parse_brain_reply(raw, _tr)
    except Exception:
        log.warning("[解析] 解析器异常，按空处理（本轮不发）", exc_info=True)
        out = {}
    _log_field_hit(raw, out, _tr.get("path") or "?")
    return out


def _log_field_hit(raw: str, out: dict, path: str):
    """字段落地率埋点（只记，不判）。
    用途：统计 state / memorable / mood 这类可选字段到底带没带 —— 把"悄悄消失"变成可观测。
    背景：state 曾 8 小时停在旧场景才被发现（见 state_frame.py 的注释），就是因为成功路径没有日志。
    ⚠️ 纯观测：不改返回值、不抛错。"""
    try:
        _rp = (out or {}).get("replies")
        _n = len(_rp) if isinstance(_rp, list) else (1 if (out or {}).get("reply") else 0)
        _mood = (out or {}).get("current_mood")
        log.info("[字段] path=%s replies=%d state=%d memorable=%d mood=%d scope=%d weight=%d raw=%d"
                 % (path, _n,
                    1 if isinstance((out or {}).get("state"), dict) else 0,
                    1 if (out or {}).get("memorable") is True else 0,
                    1 if isinstance(_mood, list) and _mood else 0,
                    1 if (out or {}).get("mood_scope") else 0,
                    1 if (out or {}).get("mood_weight") else 0,
                    len(str(raw or ""))))
    except Exception:
        log.warning("[字段] 埋点异常（忽略）", exc_info=True)


def _parse_brain_reply(raw: str, trace: dict) -> dict:
    """容错解析模型输出 → {"reply": str} 或 {"replies": [...]} + 节奏字段。
    P0-4：JSON 字符串值里出现未转义裸引号 → 先修复再解析；彻底修不好只抢救 replies 文本并 warning；
    任何情况下都不把整段 JSON 当台词。模型回纯文本（非 JSON）时维持大段拆短条。"""
    trace["path"] = "direct"
    text = (raw or "").strip()
    # 2026-09-27：纯表情回复是合法内容（如模型只回一个 [CQ:face,id=101]）——直通，别进抢救兜底。
    #   原先这种输入被判"JSON 非法"→ 抢救兜底抠不出台词 → 填「（大脑空回复）」发进聊天。
    if text and not _CQ_ANY_SEG_RE.sub("", text).strip():
        trace["path"] = "cq_only"
        return {"reply": text}
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text).strip()
    m = re.search(r"\{.*\}", text, re.S)
    if not m and _looks_like_brain_json(text):
        # 像 JSON 但连最外层 } 都没闭合（典型：返回被 max_tokens 截断）→ 只抢救 replies，绝不按纯文本拆条
        log.warning("[解析] 模型返回疑似截断/未闭合 JSON，启用抢救兜底（不把原文当台词）: %s", text[:120])
        trace["path"] = "salvage_trunc"
        return _salvage_brain_json(text)
    if m:
        cand = m.group(0)
        # 2026-12-03：模型有时吐两个相邻 JSON 对象（reply 一个、state 一个），贪婪匹配会把两段一起抓进来
        #   ⇒ 整体非法。这里先按括号配平截到**第一个完整对象**（未闭合时保持原样交给拦截分支）。
        _ci = _match_bracket(cand, cand.find("{"))
        if _ci > 0:
            cand = cand[:_ci + 1]
        obj = None
        _loose = _loosen_json_text(cand)
        _tries = [(cand, False), (_escape_inner_quotes(cand), True),
                  (_escape_raw_controls(cand), True),
                  (_escape_raw_controls(_escape_inner_quotes(cand)), True)]
        if _loose != cand:
            # 2026-12-04 ②③：Ruby 写法 / 中文键名 —— 归一后仍走同一套修复链
            _tries += [(_escape_raw_controls(_loose), True),
                       (_escape_raw_controls(_escape_inner_quotes(_loose)), True)]
        for attempt, repaired in _tries:
            try:
                candidate = json.loads(attempt)
            except Exception:
                continue
            if isinstance(candidate, dict):
                if repaired:
                    log.warning("[解析] 模型返回 JSON 含未转义引号/换行/异形写法，已按容错修复路径解析成功")
                    trace["path"] = "repair"
                obj = candidate
                break
        if isinstance(obj, dict):
            # 2026-12-23：current_mood 归一成 list[str] —— Gemini 实测输出成字符串 "好笑"
            #   或带顿号 "好、笑"；旧下游只认 list，整条被丢、情绪机制空转。
            _cm = obj.get("current_mood")
            if isinstance(_cm, str):
                obj["current_mood"] = [p.strip() for p in re.split(r"[、,，/|\\\s]+", _cm.strip()) if p.strip()]
            elif isinstance(_cm, list):
                _parts = []
                for _x in _cm:
                    _s = str(_x).strip()
                    if _s:
                        _parts.extend(p.strip() for p in re.split(r"[、,，/|\\\s]+", _s) if p.strip())
                if _parts:
                    obj["current_mood"] = _parts
                else:
                    obj.pop("current_mood", None)
            # 2026-12-04 ⑤b：整体"合法"、但 state 被写成字符串/拍平键值（实测 11-15 那轮）
            #   直接路径原本会把 str 原样传下去 ⇒ 下游 isinstance(dict) 不成立 ⇒ 状态帧冻结。
            if isinstance(obj.get("state"), str):
                _stx = _state_from_text(obj["state"]) or {}
                for _k in _STATE_SCALAR_KEYS:          # 裸放在顶层的维度顺手并进来
                    _v = obj.get(_k)
                    if isinstance(_v, str) and _k not in _stx:
                        _stx[_k] = _v
                if _stx:
                    obj["state"] = _stx
                    trace["path"] = (trace.get("path") or "direct") + "+state_str"
                else:
                    obj.pop("state", None)             # 认不出的字符串 state 不留给下游
            # 2026-12-04 ④：`"replies": "一条字符串"` —— 合法 JSON、只是类型不是数组（最冤的一类）
            if isinstance(obj.get("replies"), str) and obj["replies"].strip():
                _flat0 = _clean_reply_seg(obj["replies"])
                if _flat0:
                    obj["replies"] = _flat0
                    trace["path"] = "repair_type"
            if isinstance(obj.get("replies"), list) and obj["replies"]:
                # 换行清洗：一条=一行；多行拆成多条，空行丢弃（避免单气泡内换行坏排版）。
                flat = [p for r in obj["replies"] for p in _clean_reply_seg(r)]
                if flat:
                    obj["replies"] = flat
                return obj
            if "reply" in obj:
                r = str(obj["reply"]).strip()
                if r:
                    # 2026-12-26（要么不切、要么切完整）：单条 reply 原样发——旧逻辑无条件调 smart_split_text(r)，
                    # 超过 70 字就硬切 / 在最后 10 字窗口找逗号空格切，91 字那条被切成「…看是个空｜缸又要念叨」。
                    # 现在只有两种情况才拆：① reply 里有换行（模型自己分行，按行成条，保留 12-03 换行口径）；
                    # ② 可见字数 > _REPLY_SOFT_LIMIT（200）⇒ 只按句末标点/换行拆完整句，找不到边界就整条发。
                    _long = visible_len(r) > _REPLY_SOFT_LIMIT
                    pieces = smart_split_text(r, max_len=_REPLY_SOFT_LIMIT) if (_long or "\n" in r) else [r]
                    if len(pieces) > 1:
                        out = {"replies": pieces}
                        if obj.get("delay_seconds") is not None:
                            out["delay_seconds"] = obj["delay_seconds"]
                        out["interval_seconds"] = obj.get("interval_seconds", 2)
                        if isinstance(obj.get("state"), dict):
                            out["state"] = obj["state"]
                        if obj.get("memorable") is True:
                            out["memorable"] = True
                        if obj.get("want_voice") is True:
                            out["want_voice"] = True
                        if isinstance(obj.get("current_mood"), list) and obj["current_mood"]:
                            out["current_mood"] = obj["current_mood"]
                        # 2026-10-24 情绪机制一期：拆条重建时别把两个新可选字段弄丢
                        # 2026-12-26 看图：saw（所见摘要）/ look（再看一眼）同理
                        for _k in ("mood_scope", "mood_weight", "saw", "look"):
                            if obj.get(_k) is not None:
                                out[_k] = obj[_k]
                        return out
                    return obj
        # —— JSON 形态但解析+修复都失败：只抢救台词，绝不回吐整段 JSON ——
        log.warning("[解析] 模型返回 JSON 非法且修复失败，启用抢救兜底（不把原文当台词）: %s", text[:120])
        trace["path"] = "salvage"
        return _salvage_brain_json(cand)
    # 没有 JSON：模型回了纯文本，维持大段拆短条
    pieces = smart_split_text(text[:600])
    if len(pieces) > 1:
        trace["path"] = "text"
        return {"replies": pieces, "interval_seconds": 2}
    if not pieces:
        log.warning("[解析] 抢救未取得任何台词，本轮不发回复")
        trace["path"] = "empty"
        return {}
    trace["path"] = "text"
    return {"reply": pieces[0][:500]}

_REPLY_REJECT_RETRY_MAX = 1

def _is_shape_hard_error(raw: str, parsed: dict) -> bool:
    """T13：本轮模型输出是否属「JSON/形态硬错」（判定"该不该打回重试"）。
    真 = 需要打回：解析结果为空（无 reply/replies）且原文确实"像 JSON"
    （未闭合 / 含 replies 键 / 以 { 开头 / 带 ``` 围栏）——纯文本空回复不算硬错（那是内容问题，直接不发）。"""
    if isinstance(parsed, dict) and (parsed.get("replies") or parsed.get("reply")):
        return False                      # 拿到台词了，不是硬错
    t = (raw or "").strip()
    if not t:
        return False                      # 完全空白：由 call_api 的空白重试处理，不在此打回
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t).strip()
    return _looks_like_brain_json(t) or t.startswith("{") or t.startswith("```")

def _downgrade_chain(raw: str) -> dict:
    """T13 降级链（重试后仍硬错时调用）：
    ① 抢救版 _salvage_brain_json（从 replies 数组体抠台词）；
    ② 仅当原文**不像 JSON** 时才退纯文字（避免把 JSON 壳原文当台词外发）；
    ③ 仍无 ⇒ 返回 {}（本轮不发）。
    任一步拿到台词立即返回；全程不抛异常、不循环。
    ⛔ 核心纪律：像 JSON 的输出经抢救仍无台词 ⇒ 直接③，绝不退纯文字（否则会把 JSON 当台词发出去）。"""
    t = (raw or "").strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t).strip()
    # ① 抢救版
    try:
        salv = _salvage_brain_json(t)
    except Exception:
        log.warning("[T13] 抢救版异常（忽略，继续降级）", exc_info=True)
        salv = {}
    if isinstance(salv, dict) and (salv.get("replies") or salv.get("reply")):
        log.info("[T13] 降级链①：抢救版取得台词 %d 条", len(salv.get("replies") or [salv.get("reply")]))
        _log_field_hit(raw, salv, "downgrade_salvage")
        return salv
    # ② 退纯文字（仅限"原文不像 JSON"——像 JSON 的原文退纯文字=把 JSON 当台词外发，是历史血案）
    _like_json = _looks_like_brain_json(t) or t.startswith("{") or t.startswith("[")
    if _like_json:
        log.warning("[T13] 降级链①抢救无果且原文像 JSON ⇒ 跳过②退纯文字（防 JSON 外发）⇒ 直接③本轮不发")
        _log_field_hit(raw, {}, "downgrade_empty")
        return {}
    pieces = smart_split_text(t[:600]) if t else []
    pieces = [p for p in pieces if str(p).strip()]
    if pieces:
        log.info("[T13] 降级链②：退纯文字拆条得 %d 条", len(pieces))
        _out = {"replies": pieces, "interval_seconds": 2} if len(pieces) > 1 else {"reply": pieces[0][:500]}
        _log_field_hit(raw, _out, "downgrade_text")
        return _out
    # ③ 本轮不发
    log.warning("[T13] 降级链③：抢救与纯文字均无台词 ⇒ 本轮不发（绝不外发系统文本）")
    _log_field_hit(raw, {}, "downgrade_empty")
    return {}
