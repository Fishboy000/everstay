"""importance —— 「这一窗值不值得现在沉淀」的代码判据（2026-12-07）

为什么不给"重要程度"打分：
  - 连续分要标注数据定权重，现在没有；改一次权重就得回归一次，出问题还难归因。
  - 可核对的是「这一窗里有几类新的可落地事实」，不是一个 0~1 的玄学数。
为什么把触发权从模型手里拿回来：
  - `memorable` 是回复 JSON 里的可选字段，实测 67 轮只吐 1 次（12-06 23:42 唯一一次 true）。
  - 旧逻辑还要求"连续 2 轮 true"才触发，单轮命中率被平方、且任一轮 false 直接清零
    ⇒ 实测触发 0 次（白留一个字段 + 白烧判定）。
非对称成本（决定阈值该往哪边松）：
  - 假阳性 = 一次 flash 小总结（约 6k prompt tokens，约 1 秒）；
  - 假阴性 = 一个承诺 / 里程碑永久缺席。
  ⇒ 阈值往低定，靠 `small_per_day` 配额 + 去重 + 容量上限兜成本。

边界（不假装能替代语义判断）：
  - 规则抓不到"我今天想明白一件事"这类无关键词的重事，
    由 50 条 / 6h 兜底与模型自评（S0）补。
  - 只做"类目计数"，每条命中都能写进日志供回放；不引入加权黑箱。

用法：
    res = score_turn(his_texts, her_texts, memorable=True, state_changed=True)
    do, why = decide(res)        # 强信号 / 单轮类目数 两条通道
"""
from __future__ import annotations

import re

# 类目 → 中文标签（日志/探针共用，改名会破探针断言）
CAT_LABELS = {
    "self": "模型自评",
    "state": "状态帧变更",
    "mood": "情绪档",
    "promise": "承诺",
    "date": "时间锚点",
    "change": "状态变更",
    "fact": "硬事实",
    "engage": "连发投入",
}

# 强信号：单独命中即可立即沉淀（不等 15 分钟闸门）
STRONG_CATS = ("promise", "change")

DEFAULT_CFG = {
    "enabled": True,
    # 2026-12-07 回放校准定 2：去掉「回来了/陪你」这类假强信号后，68 轮里只有 1 轮达到 2 类
    #   （"明天后勤考试 + 下午外出"）。定 3 会变成 0 次触发 —— 等于又回到"闸门形同虚设"。
    #   "2 类就沉淀"靠 small_per_day=5 兜成本，不必靠抬高阈值省钱。
    "min_cats": 2,
    "strong_per_day": 3,    # 强信号触发不受 small_per_day 配额限制，单独封顶
    "promise_keywords": [
        "答应", "约定", "说好", "讲好", "承诺", "保证", "不许", "一定要",
        "下次", "回头", "改天", "见面", "来接", "等你", "给你带",
    ],
    # 2026-12-07 回放校准：去掉「陪你 / 记得 / 别忘」——"我陪你"多是安慰语，
    #   不是可兑现的约定，当强信号会把情绪对话误判成承诺。
    # 同理去掉「回来了 / 到了 / 出发」这类进出场词：实测「吼吼 回来了」被当成
    #   状态变更强信号触发了一次沉淀，纯噪音。真正的状态变更看下面这组。
    "change_keywords": [
        "第一次", "头一回", "最后一次", "不去了", "不来了", "取消了",
        "决定了", "分手", "住院", "出院", "退伍", "转业", "调动", "辞职", "不再",
    ],
    # 2026-12-07 20 轮压测：日常买卖/换东西不算"状态变更"，只记 1 分（soft）。
    #   实测「把鱼缸的水换了」被判成强信号触发了一次沉淀，纯噪音。
    "change_soft_keywords": [
        "买了", "换了", "扔了", "送了", "搬了", "退了", "改成", "换成", "定下来",
    ],
    "fact_nouns": [
        "手机", "耳机", "电脑", "键盘", "鞋", "衣服", "外套", "车", "鱼缸", "鱼",
        "盆", "枪", "弹", "背包", "背囊", "帐篷", "水壶", "书", "笔", "琴",
        "镜子", "灯", "锅", "米", "面", "菜", "药", "针", "线", "票",
    ],
}

# 日期：1月2日 / 12月7号 / 明天 / 后天 / 下周X / 这周末 / X点
_DATE_RE = re.compile(
    r"(\d{1,2}\s*月\s*\d{1,2}\s*[日号])"
    r"|(\d{1,2}\s*[日号](?!\s*线))"
    r"|(明天|后天|大后天|昨天|前天)"
    r"|(下周[一二三四五六日天]?|这周[六日天]|周末)"
    r"|(\d{1,2}\s*[点:：]\s*\d{0,2})"
)

# 数字+量词：3个 / 两斤 / 半个 / 5 公里
_NUM_QTY_RE = re.compile(
    r"(\d+(?:\.\d+)?|[一二三四五六七八九十两半几]+)\s*"
    r"(个|只|斤|公斤|块|件|双|瓶|包|盒|袋|台|次|天|号|点|分钟|小时|公里|米|岁|条|张)"
)

# 地名后缀：XX街 / XX路 / XX站 / XX店 / XX校 / XX院 / XX山 / XX河 / XX湖
_PLACE_RE = re.compile(r"[\u4e00-\u9fa5]{2,4}(街|路|站|店|学校|医院|营区|山|河边|湖边|门口)")


def _text_of(items) -> str:
    return " ".join(str(x or "") for x in (items or []) if str(x or "").strip())


def _has(text: str, words) -> bool:
    return any(w and w in text for w in (words or ()))


def _fact_kinds(text: str, nouns) -> set:
    """硬事实的**种类**（数量 / 日期 / 地点 / 物件），不按出现次数堆分。

    2026-12-07 修正：原先按次数计，"明天见"会同时被算成 date 和 fact 两次命中，
    凑出"2 类"直接触发 —— 一句话靠自重复达标，阈值等于没有。改成种类去重。
    """
    kinds = set()
    if _NUM_QTY_RE.search(text):
        kinds.add("量")
    if _DATE_RE.search(text):
        kinds.add("期")
    if _PLACE_RE.search(text):
        kinds.add("地")
    if any(w and w in text for w in (nouns or ())):
        kinds.add("物")
    return kinds


def score_turn(his_texts, her_texts=None, *, memorable=False, state_changed=False,
               mood_present=False, mood_weight="", cfg=None) -> dict:
    """判一轮。返回 {"cats": [...], "n": int, "strong": bool, "detail": str}。

    任何异常都不外抛（调用方在回复主链路里），失败按"无信号"处理。
    """
    c = dict(DEFAULT_CFG)
    c.update(cfg or {})
    try:
        his = _text_of(his_texts)
        her = _text_of(her_texts)
        both = his + " " + her

        cats, detail = [], []

        # S0 模型自评（2026-12-07 已从输出契约移除 —— 只用于兼容旧输出/历史回放，正常不会再出现）
        if bool(memorable):
            cats.append("self")
            detail.append("自评")

        # S1 状态帧有变更（她主动报了"正在做/位置"的新值）
        if bool(state_changed):
            cats.append("state")
            detail.append("状态")

        # S2 情绪档位（中/重才算；轻档太常见，会把阈值冲垮）
        if mood_present and str(mood_weight or "") in ("中", "重"):
            cats.append("mood")
            detail.append("情绪" + str(mood_weight))

        # S3 承诺（强信号）：只认**他**的消息。2026-12-07 20 轮压测发现她一句
        #   "我等你回来"就把普通聊天判成强信号 —— 她的安慰台词不该当承诺。
        if _has(his, c["promise_keywords"]):
            cats.append("promise")
            detail.append("承诺")

        # S4 状态变更（强信号）：同样只认他这边。
        #   拆两档：人生/计划节点算强；日常买卖（买了膏药/换了鱼缸水）只记 1 分。
        if _has(his, c["change_keywords"]):
            cats.append("change")
            detail.append("变更")
        elif _has(his, c.get("change_soft_keywords", [])):
            cats.append("change_soft")
            detail.append("日常变动")

        # S5 硬事实：按**种类**计（量/期/地/物），≥2 类才算信号；
        #   只有时间词时降为 date 一格 —— 否则"明天见"每轮都能凑出一类，阈值等于没有。
        # S5 硬事实：只统计**他**的消息。她的台词里常自带"楼下菜市场/两站路"这类
        #   场景描写，20 轮压测里第 17 轮就靠她一句闲话凑出"地+量"误触了一次。
        #   她的生活由"生活刷新"单独走锚点，不靠这里兜。
        kinds = _fact_kinds(his, c["fact_nouns"])
        facts = len(kinds)
        if facts >= 2:
            cats.append("fact")
            detail.append("事实" + "".join(sorted(kinds)))
        elif "期" in kinds:
            cats.append("date")
            detail.append("时间锚点")

        # S6 投入度：他连发 ≥3 条且总长 ≥50 字（说明这段不是插科打诨，是在讲一件事）
        his_lines = [str(x or "").strip() for x in (his_texts or []) if str(x or "").strip()]
        if len(his_lines) >= 3 and len(his) >= 50:
            cats.append("engage")
            detail.append("连发%d" % len(his_lines))

        strong = any(x in STRONG_CATS for x in cats) or (mood_present and str(mood_weight or "") == "重")
        # 计分：fact 是"密度型"信号，封顶记 2 分；其余每类 1 分。
        #   state **不计分**，只留日志：实测 68 轮里它命中 47 轮（69%，她几乎每轮都报"正在做"），
        #   当判据用等于"每轮都触发"，会把 5 次/天的小总结配额烧光。它是状态同步，不是"有事发生"。
        n = len([x for x in cats if x not in ("fact", "state")]) + (2 if "fact" in cats else 0)
        return {"cats": cats, "n": n, "strong": bool(strong),
                "detail": "+".join(detail), "facts": facts}
    except Exception as e:      # 主链路里绝不抛
        return {"cats": [], "n": 0, "strong": False, "detail": "err:%s" % e, "facts": 0}


def decide(res: dict, cfg=None) -> tuple:
    """要不要现在触发小总结。返回 (bool, reason)。

    只有两条：强信号单独成立；或单轮类目数达到 min_cats。
    2026-12-07 删掉原「窗口累计/近几轮接近达标」通道 —— 回放 68 轮它一次都没触发，
    留着只是多一个没人验证的旋钮；真正的节流交给 15 分钟闸门与 5 次/天配额。
    """
    c = dict(DEFAULT_CFG)
    c.update(cfg or {})
    try:
        if res.get("strong"):
            return True, "强信号:" + str(res.get("detail") or "")
        if int(res.get("n") or 0) >= int(c["min_cats"]):
            return True, "单轮%s类:%s" % (res.get("n"), res.get("detail") or "")
        return False, ""
    except Exception:
        return False, ""
