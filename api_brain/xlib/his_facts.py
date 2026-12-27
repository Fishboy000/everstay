# -*- coding: utf-8 -*-
"""xlib.his_facts —— 「他此刻」的事实源（手动维护 + 读取时判新鲜度）。

2026-10-21 新增。治的病：注入里原本只有「她」的状态帧（位置/正在做/心情），
「他」的位置/阶段/健康/可及性全由叙事体的印象卡承担 —— 没有唯一权威源。
于是她答「你那边天气」时无真值可用，抓了语义上最近的意象（「高原」）填空。

设计（2026-10-21 定稿）：
  · 数据**手动维护** `companion-ui/他/此刻.json`（2026-12-04 从 api_brain/his_facts.json 迁入），不做推断、不做后台刷新；
  · 读取时判新鲜度，不靠写入时打标（valid-time 在读取侧算，不在写入侧存）；
  · 过期**降精度**（「约 N 天前」），不删除、也不假装还准；
  · 超过 7 天该条不再注入（当历史，别当现在）。

⛔ 不含：位置推断、对话解析、TTL 自动续期。
⚠️ 任何异常一律静默返回 ''（绝不拖累聊天主流程）。
"""
import json
from datetime import datetime

from xlib.common import BASE_DIR, log


HIS_FACTS_FILE = BASE_DIR.parent / "companion-ui" / "他" / "此刻.json"   # 2026-12-04：他的数据独立成文件夹（原 api_brain/his_facts.json）

DEFAULT_TTL_H = 48        # 条目没写 ttl_h 时的默认有效期（小时）
HARD_STALE_D = 7          # 超过这么多天：不再当「现在」，该条不输出

# 渲染顺序与说法（json 的键 → 注入里的标签）；不在这张表里的键一律不输出
_FACT_LABELS = (
    ("驻地", "他常在哪（长期，不会变）"),
    ("位置", "他现在"),
    ("可及性", "他现在能怎样"),
    ("阶段", "他的阶段"),
    ("健康", "他身体"),
)

_HEAD = "[他此刻·权威事实源·只管「他现在」，不管「往事」]"

_TAIL = (
    "纪律：\n"
    "1) 「他常在哪」「他现在」这两行是权威。印象卡、记忆、往事里出现的地点与状态，全是过去，"
    "不许拿来回答「他现在在哪」。\n"
    "2) 没写在这段里、也没写在印象卡里的具体事实（他那边今天什么天气、中午吃了什么）"
    "一律当作不知道：别硬编，顺着他的话聊，不确定就问一句。\n"
    "3) 反过来——**已经记着的别再问回去**（「你几点睡」「你家在哪儿」这类），"
    "问一遍像没在听；拿不准是会过期的（「约 N 天前」）才问。\n"
    "4) 标了「约 N 天前」的就是大概，别当精确，说的时候带「大概/前阵子」。"
)


def load_facts() -> dict:
    """读 his_facts.json → facts 字典；任何异常返回 {}。"""
    try:
        if HIS_FACTS_FILE.exists():
            raw = json.loads(HIS_FACTS_FILE.read_text(encoding="utf-8"))
            f = raw.get("facts")
            if isinstance(f, dict):
                return f
    except Exception:
        log.warning("[his_facts] 读取失败（已降级为空）", exc_info=True)
    return {}


def _age_h(item, now):
    """条目距现在的小时数；没有合法 updated → None（视为时间不明）。"""
    ts = (item or {}).get("updated")
    if not ts:
        return None
    try:
        return (now - datetime.fromisoformat(str(ts))).total_seconds() / 3600
    except Exception:
        return None


def _fmt_age(age_h: float) -> str:
    if age_h < 1:
        return "不到一小时前"
    if age_h < 24:
        return "%d 小时前" % int(age_h)
    return "%d 天前" % max(1, int(age_h // 24))


def _render_item(label: str, item, now) -> str:
    """一条事实 → 一行注入；空值/超期太久返回 ''。"""
    val = str((item or {}).get("value") or "").strip()
    if not val:
        return ""
    try:
        ttl = float((item or {}).get("ttl_h", DEFAULT_TTL_H))
    except Exception:
        ttl = DEFAULT_TTL_H
    age = _age_h(item, now)
    if ttl and ttl > 0:
        if age is None:
            # 没有时间戳：当过期处理，但保留值 —— 手动维护的文件，值本身仍可信
            return "- %s：%s（时间不明，可能是旧的——说的时候含糊点）" % (label, val)
        if age > HARD_STALE_D * 24:
            return ""                                   # 超 7 天：不参与
        if age > ttl:
            return "- %s：约 %s看是「%s」——这之后没再更新，说的时候带「大概/前阵子」" % (
                label, _fmt_age(age), val)
    return "- %s：%s" % (label, val)


def get_his_facts_note(now=None) -> str:
    """「他此刻」→ 注入文本；无有效条目返回 ''。"""
    try:
        now = now or datetime.now()
        facts = load_facts()
        if not facts:
            return ""
        lines = []
        for key, label in _FACT_LABELS:
            item = facts.get(key)
            if isinstance(item, dict):
                seg = _render_item(label, item, now)
                if seg:
                    lines.append(seg)
        if not lines:
            return ""
        return "\n".join([_HEAD] + lines + [_TAIL])
    except Exception:
        log.warning("[his_facts] 注记生成失败（本轮跳过）", exc_info=True)
        return ""
