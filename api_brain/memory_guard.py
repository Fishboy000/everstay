# -*- coding: utf-8 -*-
"""记忆守卫 · 身体事实的主语归属（纯函数，不调 API）

为什么要有这一层：
2026-12-07 印象卡把「角色右手背烫伤」写成了「他烫伤」——根因是刷新料源只喂他的发言，
他那句「伤着我都没办法牵你手了」「你也是哈 把烫伤早点养好了牵手手」里的「我/你」
在口语里都指向角色，模型却按字面把主语安到了他头上。

这一层做两件事：
1. 从带说话人标签的原文里抽【身体/伤口事实】，并标清是谁的身体；
2. 在写入前检查生成条目：如果条目说「他烫伤/他受伤/他手冷」，而事实表里
   只有「她」的身体事实，就拦下来，不让这种错误进「近期印象」或主记忆。

设计原则：只拦「他」作主语的身体事实，不拦「他记着我烫伤」「他怕我手冷」
这类关心句；印象卡用严格档（无来源也拦），主记忆用保守档（只有原文明确
有她的同一身体事实才拦），拿不准的宁可不拦（false negative 比 false positive 安全）。
"""
import re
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

# 只收“身体/伤口”类，不收“伤心/心疼/手滑/手机”这类泛词
BODY_WORDS = (
    "烫伤", "烫到", "烧伤", "受伤", "伤着", "伤口", "伤处",
    "手冷", "脚冷", "发烧", "感冒", "生病", "病了",
    "纱布", "水泡", "新皮", "结痂", "淤青",
)
# 手/脚冷有“手也冷、手都是凉的、手凉、手冰”等变体；统一归一到 手冷/脚冷
_BODY_RE = re.compile(
    r"烫伤|烫到|烧伤|受伤|伤着|伤口|伤处|"
    r"手(?:也|都|有点|很|是)?(?:冷|凉|冰)|脚(?:也|都|有点|很|是)?(?:冷|凉)|"
    r"发烧|感冒|生病|病了|纱布|水泡|新皮|结痂|淤青"
)
_TAG_RE = re.compile(r"^\[([^\]]+)\]\s*(.*)$")
_DATE_PREFIX_RE = re.compile(r"^(\d{1,2}/\d{1,2}(?:\s+\d{1,2}:\d{2})?)\s+")
_CLAUSE_RE = re.compile(r"[。！？!?；;\n]+")
_PRONOUN_RE = re.compile(re.escape(_SELF) + "|" + re.escape(_USER) + r"|自己|我|你|他|她")


def canonical_body(body):
    """把“手也冷/手都是凉/手冰”等变体归一成 手冷/脚冷，便于事实表与守卫比对。"""
    s = str(body or "")
    if s.startswith("手"):
        return "手冷"
    if s.startswith("脚"):
        return "脚冷"
    return s


def has_body_word(text):
    """原文/条目里是否出现身体/伤口词。"""
    return bool(_BODY_RE.search(str(text or "")))


def parse_tagged_line(line):
    """`[对方] 11/18 19:59 你也是哈…` → (speaker, date, text)。

    speaker ∈ {"他","她","?"}；没有标签时 speaker="?"、text=原行。
    """
    s = str(line or "").strip()
    m = _TAG_RE.match(s)
    if not m:
        return "?", "", s
    tag, rest = m.group(1).strip(), m.group(2).strip()
    if tag in (_USER, "他"):
        speaker = "他"
    elif tag in (_SELF, "我", "她"):
        speaker = "她"
    else:
        speaker = "?"
    dm = _DATE_PREFIX_RE.match(rest)
    if dm:
        return speaker, dm.group(1), rest[dm.end():].strip()
    return speaker, "", rest


def _nearest_subject(prefix, speaker):
    """取身体词前面最近的一个代词，翻成 {"她","他"}；没有就返回 ""。"""
    ms = list(_PRONOUN_RE.finditer(prefix))
    if not ms:
        return ""
    p = ms[-1].group(0)
    if p in (_SELF, "她"):
        return "她"
    if p in ("他", _USER):
        return "他"
    if p in ("我", "自己"):
        # 他说话时的“我”=用户；她说话时的“我”=角色
        return "他" if speaker == "他" else ("她" if speaker == "她" else "她")
    if p == "你":
        # 他说话时的“你”=角色；她说话时的“你”=用户
        return "她" if speaker == "他" else ("他" if speaker == "她" else "")
    return ""


def extract_body_facts(lines):
    """从带标签原文抽身体事实。

    返回 [{"subject":"她"/"他","body":"烫伤","quote":原句,"speaker":"他/她","date":"11/18"}]。
    同一 (subject, body) 只留第一条；`伤着我` 在他嘴里按“你伤着我”处理。
    """
    facts = []
    seen = set()
    for line in lines or []:
        speaker, date, text = parse_tagged_line(line)
        if speaker == "?" or not text:
            continue
        for clause in _CLAUSE_RE.split(text):
            clause = clause.strip()
            if not clause:
                continue
            for m in _BODY_RE.finditer(clause):
                body = canonical_body(m.group(0))
                prefix = clause[max(0, m.start() - 18):m.start()]
                subject = _nearest_subject(prefix, speaker)
                # “伤着我都没办法牵你手了”= 你伤着我，不是他伤着；只在他说、且句中有“牵你/你的手”时翻
                if (speaker == "他" and body == "伤着"
                        and re.search(r"伤着(?:我|俺)", clause)
                        and re.search(r"牵你|你的手|你手", text)):
                    subject = "她"
                # 他说的话里出现“你+身体词”，默认就是角色
                if speaker == "他" and "你" in clause and body in ("烫伤", "受伤", "伤着", "伤口", "手冷", "脚冷", "发烧", "感冒"):
                    subject = "她"
                if subject not in ("她", "他"):
                    # 没有代词：她自己的话默认是她，他的话默认是他（有“你”已在上面翻成她）
                    subject = "她" if speaker == "她" else "他"
                key = (subject, body)
                if key in seen:
                    continue
                seen.add(key)
                facts.append({
                    "subject": subject, "body": body, "quote": clause[:90],
                    "speaker": speaker, "date": date,
                })
    return facts


def fact_table_text(facts):
    """把事实表压成给刷新模型看的一段硬约束；无事实时给“未检出”。"""
    if not facts:
        return "（未检出身体/伤口事实；凡涉及伤/病/疼/烫的条目，拿不准就整条不写）"
    by = {"她": [], "他": []}
    for f in facts:
        by[f["subject"]].append(f)
    out = []
    for subj, label in (("她", "她（%s）" % _SELF), ("他", "他（%s）" % _USER)):
        items = by[subj]
        if not items:
            continue
        bodies = []
        sources = []
        for f in items:
            if f["body"] not in bodies:
                bodies.append(f["body"])
            src = f"{f['speaker']} {f['date']}「{f['quote']}」".strip()
            if src not in sources:
                sources.append(src)
        out.append(f"- {label}：{'、'.join(bodies)}（来源：{'；'.join(sources[:3])}）")
    if not by["他"]:
        out.append("- 他（%s）：**没有以他为主体的伤/病记录**；他原话里的「伤着我」「你烫伤」都指%s，不能写成他受伤。" % (_USER, _SELF))
    return "\n".join(out)


def extract_mentions(text):
    """从一条生成条目里抽身体词及最近主语；用于写后拦截。"""
    out = []
    for clause in _CLAUSE_RE.split(str(text or "")):
        clause = clause.strip()
        if not clause:
            continue
        for m in _BODY_RE.finditer(clause):
            body = canonical_body(m.group(0))
            prefix = clause[max(0, m.start() - 18):m.start()]
            ms = list(_PRONOUN_RE.finditer(prefix))
            if not ms:
                continue
            p = ms[-1].group(0)
            if p in ("我", _SELF, "自己", "她"):
                subject = "她"
            elif p in ("他", _USER, "你"):
                # 印象卡条目里的“你”是她在对用户说话，仍算“他”
                subject = "他"
            else:
                continue
            out.append({"subject": subject, "body": body, "quote": clause[:80]})
    return out


def guard_bullets(bullets, facts, only_flip=True):
    """写前守卫：只拦“他+身体事实”且事实表里没有他的对应事实的条目。

    only_flip=True（主记忆用，保守）：只有**事实表里明确有她的同一身体事实**时才拦，
      避免“原文说膝盖破了、模型写他受伤”这类词形差异被误杀。
    only_flip=False（印象卡用，严格）：没有他的对应事实就拦（卡片短，宁可不写）。

    返回 (safe, rejected)；rejected 元素含 bullet/reason/evidence，供 brain 记日志、
    印象卡写「记忆守卫-待核.jsonl」。
    """
    have_he = {(f["subject"], f["body"]) for f in (facts or [])}
    have_she = {(f["subject"], f["body"]) for f in (facts or []) if f["subject"] == "她"}
    safe, rejected = [], []
    for b in bullets or []:
        bad = None
        for m in extract_mentions(b):
            if m["subject"] != "他":
                continue
            if ("他", m["body"]) in have_he:
                continue
            if ("她", m["body"]) in have_she:
                bad = ("主语倒置：他说「%s」，事实表里是%s的身体" % (m["body"], _SELF),
                       "她：%s" % m["body"])
                break
            if not only_flip:
                bad = ("无来源：他说「%s」，原文没有他的身体事实" % m["body"],
                       "原文未检出「他：%s」" % m["body"])
                break
        if bad:
            rejected.append({"bullet": str(b), "reason": bad[0], "evidence": bad[1]})
        else:
            safe.append(str(b))
    return safe, rejected


def format_rejects(rejected):
    """待核日志用的一行摘要。"""
    out = []
    for r in rejected or []:
        out.append(f"- {r.get('bullet','')}（{r.get('reason','')}；来源：{r.get('evidence','')}）")
    return "\n".join(out)
