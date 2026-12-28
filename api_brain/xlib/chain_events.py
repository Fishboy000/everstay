# -*- coding: utf-8 -*-
"""xlib.chain_events —— 链条事件与日期固化（交办单 2026-10-22，A 批）。

一句话：让她随口编出来的时间，变成之后不能自相矛盾的事实。

职责（A 批）：
  1. 读事件库 `chain_events.json`（seed 类型 = 人给的确切日期；said 类型 B 批才有）
  2. 每日判断：每天第一次对话跑一次，日期种子（md5(id+日期)），同一天结果不变
  3. 每轮判断：N=0 必提 / 他发问必答 / 每日放行的 prep 注入
  4. 渲染 user 侧 notes 文案（⛔ 不进 system —— 每轮变的内容进 system 会废前缀缓存）

拍板约束（交办单 §2，不许自行改动）：
  - 放行不是常驻：没放行 = 一个字都不注入
  - 一条线路：生日/纪念日/实习/考试走同一套放行规则，不分类
  - 每天最多放行 1 条（N=0 与他发问不占名额）
  - 他发问 = 问句 + 命中 keys 双条件，只判他的消息，不判她的
  - keys 纯子串匹配（大小写无关），不做模糊匹配/正则
  - Q_HINTS 是 timeliness.QUESTION_HINTS 去掉"吧"的子集——"走吧/好吧/就这样吧"
    不是发问，不能因为一个"吧"就硬塞事实给她

实现口径（交办单未细说、按最贴近伪码的方式落地，回报中已列待确认）：
  - last_shown 是全事件当天的注入锁：一条事件一天最多注入一条文案
    （同轮多条件命中时按 answer > day > prep 取一条——"他发问必答"优先）
  - N=0 不进每日判断候选（day 文案走每轮硬条件注入，不占"每天 1 条"名额）
  - seen_window 只在「首进窗口保底被放行注入」那次置 true
  - 文案字段支持 {date}(MM-DD) / {n}(剩余天数) 占位符，渲染时由代码替换；
    没写占位符就是纯静态文案

失败静默：库缺失/损坏/单条字段非法 ⇒ 跳过该条，不影响回复，不抛异常；
同一份坏文件只告警一次（_EV_WARNED / _ST_WARNED），防每轮刷屏。
"""
import hashlib
import json
import random
import re
from datetime import date, datetime, timedelta
from pathlib import Path

from xlib.common import BASE_DIR, log
from xlib.xio import _atomic_write

EVENTS_FILE = BASE_DIR / "chain_events.json"            # 事件库（手动 + B 批捕获写入）
ARCHIVE_FILE = BASE_DIR / "chain_events_archive.json"   # 已关闭事件的归档（不参与召回）
STATE_FILE = BASE_DIR / "memories" / "chain_state.json"  # 放行状态（运行时落账）

Q_HINTS = ("？", "?", "吗", "咋", "怎么", "什么", "啥", "几号", "哪天", "什么时候")

# 2026-12-07：完成态召回分三档——当前 / 状态 / 历史。
# 只做“这句话在问什么”的粗分类，不替代模型理解；宁可多给历史，不把旧事当现在。
_HISTORY_HINTS = (
    "上次", "之前", "以前", "那次", "当时", "后来", "起初", "原来",
    "还记得", "记不记得", "哪一天", "哪天", "什么时候", "隔了多久",
    "过了多久", "去年", "前年", "上个月", "上星期", "上周",
)
_STATUS_HINTS = (
    "好没好", "好了没", "好点没", "还疼", "还肿", "还痒", "还难受",
    "消了没", "消了吗", "还在不在", "还在吗", "结束了吗", "结束了没",
    "完了没", "考完了吗", "考完没", "考得怎么样", "考得咋样",
    "怎么样了", "咋样了", "有没有好", "恢复了没", "好彻底没",
    "还咳", "还发烧", "还晕", "还有几天", "还有多久", "还要多久",
)
_CURRENT_HINTS = (
    "现在", "目前", "今天", "最近", "今晚", "明天", "接下来",
    "还", "有没有", "在不在", "怎么样", "咋样", "什么情况",
)


def query_intent(text) -> str:
    """粗分这句话要的是「历史事实」还是「当前/完成状态」。

    history > status > current：带“上次/之前”的即使末尾问“好了没”，
    也按历史处理，允许把来龙去脉说清楚；纯“好了没/考完了吗”按 status，
    只补一句收尾，不把旧 note 当现在。
    """
    t = str(text or "").strip().lower()
    if not t:
        return "current"
    if any(w in t for w in _HISTORY_HINTS):
        return "history"
    if any(w in t for w in _STATUS_HINTS):
        return "status"
    return "current"


def _status_ask(text) -> bool:
    return query_intent(text) == "status"

DEFAULT_LEAD = 10          # 提前几天进窗口
DEFAULT_WEIGHT = 1.0       # 0.5~1.0，乘进概率

_EV_CACHE = {"key": None, "events": None}   # mtime+size 缓存，防每轮重读
_EV_WARNED = set()                          # 事件库已告警过的签名（同一错误只告警一次）
_ST_WARNED = set()                          # 状态文件已告警过的签名


def _is_ask(text) -> bool:
    """问句判定：Q_HINTS 纯子串。⚠️ 故意不含"吧"（"走吧/好吧"不是发问）。"""
    t = str(text or "")
    return any(q in t for q in Q_HINTS)


def _warn_once(seen, key, msg, *args):
    if key in seen:
        return
    seen.add(key)
    log.warning(msg, *args)


def _parse_when(v):
    """YYYY-MM-DD → date；非法 ⇒ None。"""
    try:
        return date.fromisoformat(str(v or "").strip())
    except Exception:
        return None


def _parse_dt(v):
    """date/datetime → datetime；非法 ⇒ None。"""
    s = str(v or "").strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def _normalize_state_obj(raw):
    """状态型事件的时间轴；只保存事实，不在这里编阶段。"""
    if not isinstance(raw, dict):
        return None
    started = _parse_dt(raw.get("started_at"))
    if started is None:
        return None
    expected = _parse_dt(raw.get("expected_until"))
    resolved = _parse_dt(raw.get("resolved_at"))
    last_confirmed = _parse_dt(raw.get("last_confirmed")) or started
    try:
        stale_days = max(1, min(30, int(raw.get("stale_after_days") or 7)))
    except (TypeError, ValueError):
        stale_days = 7
    return {
        "started_at": started.strftime("%Y-%m-%d %H:%M:%S"),
        "expected_until": expected.strftime("%Y-%m-%d %H:%M:%S") if expected else "",
        "last_confirmed": last_confirmed.strftime("%Y-%m-%d %H:%M:%S"),
        "resolved_at": resolved.strftime("%Y-%m-%d %H:%M:%S") if resolved else "",
        "stale_after_days": stale_days,
    }


def _normalize_event(x):
    """单条校验：id / when / title 非法 ⇒ 返回 None（跳过该条）；其余字段给默认。"""
    if not isinstance(x, dict):
        return None
    eid = str(x.get("id") or "").strip()
    when = _parse_when(x.get("when"))
    title = str(x.get("title") or "").strip()
    if not eid or when is None or not title:
        _warn_once(_EV_WARNED, "bad:" + eid,
                   "[链条事件] 单条字段非法（跳过该条）: id=%r when=%r", x.get("id"), x.get("when"))
        return None
    keys = [str(k).strip() for k in (x.get("keys") or []) if str(k).strip()]
    try:
        lead = int(x.get("lead", DEFAULT_LEAD))
    except Exception:
        lead = DEFAULT_LEAD
    try:
        weight = float(x.get("weight", DEFAULT_WEIGHT))
    except Exception:
        weight = DEFAULT_WEIGHT
    weight = min(1.0, max(0.5, weight))     # 口径 0.5~1.0
    repeat = str(x.get("repeat") or "").strip().lower()   # P0-2：yearly=生日/纪念日逐年顺延
    if repeat != "yearly":
        repeat = None                        # 非法/空值降级 null（写法 C 拍板）
    owner = str(x.get("owner") or "us").strip()           # P0-3：me/him/us，缺失默认 us
    if owner not in ("me", "him", "us"):
        owner = "us"
    ctype = str(x.get("type") or "scheduled").strip().lower()
    if ctype not in ("scheduled", "state"):
        ctype = "scheduled"
    state = _normalize_state_obj(x.get("state"))
    render = x.get("render") if isinstance(x.get("render"), dict) else {}
    if ctype == "state":
        if state is None:
            _warn_once(_EV_WARNED, "badstate:" + eid,
                       "[链条事件] 状态型事件缺合法 state（跳过）: id=%r", eid)
            return None
        if not str(render.get("active") or "").strip():
            _warn_once(_EV_WARNED, "badrender:" + eid,
                       "[链条事件] 状态型事件缺 active 文案（跳过）: id=%r", eid)
            return None
        render = dict(render)
        render["stale"] = str(render.get("stale") or "").strip() or str(render["active"]).strip()
        render["resolved"] = str(render.get("resolved") or "").strip() or "那件事已经过去了。"
    after = str(x.get("after") or "").strip()
    try:
        after_days = max(1, min(3, int(x.get("after_days") or 1)))
    except (TypeError, ValueError):
        after_days = 1
    salience = str(x.get("salience") or "normal").strip().lower()
    if salience not in ("critical", "high", "normal"):
        salience = "normal"
    return {
        "id": eid, "title": title,
        "source": str(x.get("source") or "seed"),
        "type": ctype,
        "when": when, "precision": x.get("precision"), "said": x.get("said"),
        "keys": keys, "lead": lead, "weight": weight,
        "prep": str(x.get("prep") or ""), "day": str(x.get("day") or ""),
        "answer": str(x.get("answer") or ""), "after": after,
        "after_days": after_days,
        "repeat": repeat, "owner": owner,
        "state_key": str(x.get("state_key") or "").strip(),
        "memory_id": str(x.get("memory_id") or "").strip(),
        "state": state,
        "render": {k: str(render.get(k) or "").strip()
                   for k in ("active", "stale", "resolved")},
        "salience": salience, "always": bool(x.get("always")),
        # 2026-12-07：正式关闭/归档。closed_at 一旦落下，state_phase 返回 closed，
        # 所有主动注入停止；事实仍留在记忆网络，历史问句仍可召回。
        "closed_at": str(x.get("closed_at") or "").strip(),
        "close_reason": str(x.get("close_reason") or "").strip(),
        # R10：捕获当天强制放一次 prep 的一次性标记（写在事件本身，⛔ 不新增 state 字段）
        "just_captured": bool(x.get("just_captured")),
    }


def _load_events() -> list:
    """读事件库。缺失/损坏 ⇒ []；mtime+size 缓存，改文件立即生效。"""
    try:
        if not EVENTS_FILE.exists():
            if "missing" not in _EV_WARNED:      # 可选事件库未创建属正常态：只提示一次 info，不刷告警
                _EV_WARNED.add("missing")
                log.info("[链条事件] 事件库不存在（跳过）: %s", EVENTS_FILE)
            return []
        st = EVENTS_FILE.stat()
        key = (st.st_mtime_ns, st.st_size)
        if _EV_CACHE["key"] == key and _EV_CACHE["events"] is not None:
            return _EV_CACHE["events"]
        raw = json.loads(EVENTS_FILE.read_text(encoding="utf-8"))
        events = []
        for x in (raw.get("events") or []):
            e = _normalize_event(x)
            if e is not None:
                events.append(e)
        _EV_CACHE["key"], _EV_CACHE["events"] = key, events
        return events
    except Exception as e:
        _warn_once(_EV_WARNED, "broken:" + str(e),
                   "[链条事件] 事件库损坏（跳过，不影响回复）: %s", e)
        return []


def _empty_state():
    return {"judged_date": None, "events": {}}


def _load_state():
    """读放行状态；坏文件 ⇒ 当「今天没判断过」重判，绝不抛。"""
    try:
        if not STATE_FILE.exists():
            return _empty_state()
        d = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        if not isinstance(d, dict):
            raise ValueError("顶层不是 JSON 对象")
        st = _empty_state()
        jd = d.get("judged_date")
        st["judged_date"] = str(jd) if isinstance(jd, str) and jd else None
        ev = d.get("events")
        if isinstance(ev, dict):
            st["events"] = {str(k): (v if isinstance(v, dict) else {})
                            for k, v in ev.items()}
        return st
    except Exception as e:
        _warn_once(_ST_WARNED, "broken:" + str(e),
                   "[链条事件] 放行状态损坏（按今天未判断处理，重判）: %s", e)
        return _empty_state()


def _save_state(st):
    """原子写（tmp + os.replace）。写失败只告警——下一轮重判，绝不抛。"""
    try:
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write(STATE_FILE, json.dumps(st, ensure_ascii=False, indent=2))
    except Exception as e:
        log.warning("[链条事件] 放行状态保存失败: %s", e)


def _ev_state(st, eid):
    return st.setdefault("events", {}).setdefault(eid, {})


# ---------------- repeat 顺延（回修单 P0-2，写法 C） ----------------

def _yearly_next(when, today):
    """同月同日里严格大于 today 的下一个；2-29 平年取 3-1（回修单拍板）。"""
    def mk(y):
        try:
            return date(y, when.month, when.day)
        except ValueError:                       # 2-29 落在平年
            return date(y, 3, 1)
    cand = mk(today.year)
    if cand <= today:
        cand = mk(today.year + 1)
    return cand


def _apply_repeat(events, today) -> list:
    """内存顺延：repeat=="yearly" 且 when < today ⇒ 顺延到下一个周年。
    返回 dirty 列表 [(id, 旧when, 新when)]；只改传入对象，不碰文件。"""
    dirty = []
    for e in events:
        if e.get("repeat") != "yearly" or e["when"] >= today:
            continue
        old = e["when"].isoformat()
        e["when"] = _yearly_next(e["when"], today)
        dirty.append((e["id"], old, e["when"].isoformat()))
        log.info("[链条事件] yearly 顺延: %s %s → %s", e["id"], old, e["when"].isoformat())
    return dirty


def _persist_repeat(dirty) -> None:
    """dirty 真非空才回写事件库（⛔ 不许每次读都写）；保留 raw 其余字段原样。
    回写后 _EV_CACHE 必须失效；写失败只 warning（下次再顺延）。"""
    if not dirty:
        return
    try:
        raw = json.loads(EVENTS_FILE.read_text(encoding="utf-8")) if EVENTS_FILE.exists() else None
        if not isinstance(raw, dict) or not isinstance(raw.get("events"), list):
            return
        m = {eid: (old, new) for eid, old, new in dirty}
        n_done = 0
        for x in raw["events"]:
            if not isinstance(x, dict):
                continue
            eid = str(x.get("id") or "")
            if eid in m and str(x.get("when") or "") == m[eid][0]:
                x["when"] = m[eid][1]
                n_done += 1
        if n_done:
            _atomic_write(EVENTS_FILE, json.dumps(raw, ensure_ascii=False, indent=2))
            _EV_CACHE["key"], _EV_CACHE["events"] = None, None   # 缓存失效
            log.info("[链条事件] yearly 顺延回写 %d 条", n_done)
    except Exception as e:
        log.warning("[链条事件] yearly 顺延回写失败（下次再顺延，不影响回复）: %s", e)


# ---------------- 系数（交办单 §4.2，不许改） ----------------

def _base_p(n):
    """N=剩余天数 → 基础概率。"""
    if n <= 0:
        return 1.00
    if n <= 3:
        return 0.60
    if n <= 10:
        return 0.30
    return 0.15


def _damp(d):
    """d=距上次她提过（last_mentioned）的天数 → 衰减。没提过按 99（不衰减）。"""
    if d <= 1:
        return 0.0
    if d == 2:
        return 0.3
    return 1.0


def _days_since(ent, today):
    v = ent.get("last_mentioned")
    try:
        d = (today - date.fromisoformat(str(v))).days
        return d if d >= 0 else 99
    except Exception:
        return 99


def _roll_u(eid, today):
    """日期种子：md5(f"{id}{today}") 前 8 位 → [0,1)。同一天内结果不变，跨天自动换。"""
    h = hashlib.md5(f"{eid}{today.isoformat()}".encode("utf-8")).hexdigest()[:8]
    return int(h, 16) % 1000 / 1000.0


# ---------------- 每日判断（纯函数，不落账；验收项 4 直接测它） ----------------

def daily_pick(events, state, today=None):
    """今日放行（prep）的事件或 None。

    出口：N=0 硬条件不在此处（每轮自行注入，不占名额）；
    「首进窗口保底 + 概率放行」合并后最多 1 条，按 N 升序取最小的。
    """
    today = today or date.today()
    cands = []
    for e in events:
        if str(e.get("type") or "") == "state":
            continue                                   # 状态型不走日程放行
        n = (e["when"] - today).days
        if not (0 <= n <= e["lead"]):
            continue
        ent = (state.get("events") or {}).get(e["id"]) or {}
        if n == 0:
            continue                                   # 硬条件走每轮注入
        # 2026-10-23 修复①：原来只判「窗口首日那一天」（精确相等）。窗口首日若没聊天
        #   （无判断），次日起 n 已是 lead-1，这个分支永久不可达（seen_window 永远 false
        #   ⇒ 保底作废）。改成 <=：n 已被上面限定 0<=n<=lead，故等价于「窗口内没保底过
        #   就必中一次」。
        if n <= e["lead"] and not ent.get("seen_window"):
            cands.append((n, e))                       # 首进窗口保底（不过骰子）
            continue
        p = _base_p(n) * _damp(_days_since(ent, today)) * e["weight"]
        if _roll_u(e["id"], today) < p:
            cands.append((n, e))
    if not cands:
        return None
    cands.sort(key=lambda t: t[0])                     # N 升序取最小
    return cands[0][1]


def today_titles(now=None) -> list:
    """今天有 N==0 的事件 ⇒ 返回 title 列表（生活刷新联动 §7.2 用）；无则 []。零副作用。"""
    try:
        today = (now or datetime.now()).date()
        events = _load_events()
        _apply_repeat(events, today)             # 内存顺延，保证 N 按新日期算
        return [e["title"] for e in events
                if str(e.get("type") or "") != "state" and e["when"] == today]
    except Exception as e:
        log.warning("[链条事件] today_titles 失败（忽略）: %s", e)
        return []


# ---------------- owner / answer 命中（回修单 P0-3、P1-1、P2-2） ----------------

_OWNER_HINTS = (("你的", "me"), ("我的", "him"), ("我们", "us"), ("咱俩", "us"),
                ("你", "me"), ("我", "him"), ("咱", "us"))   # 二字词在前 = 长词优先


def _owner_hint(text):
    """他的话 → owner 提示；无代词 ⇒ None。⛔ 长词优先的纯子串，不做模糊匹配
    （"我们"必须先于"我"判定，否则会被"我"抢成 him）。"""
    t = str(text or "")
    for w, own in _OWNER_HINTS:
        if w in t:
            return own
    return None


def _keys_union_hit(text_l, events) -> bool:
    """P2-2："吧"补判用——与**全部事件 keys 的并集**比对，不先按 owner 过滤。"""
    for e in events:
        for k in (e.get("keys") or []):
            if str(k).lower() in text_l:
                return True
    return False


def _keys_hit(event, text_l) -> bool:
    """事件 keys 纯子串命中（大小写无关）；after 补答用。"""
    return any(str(k).lower() in text_l for k in (event.get("keys") or []))


def _answer_hit(e, text, text_l, is_ask, owner_hint, ent, today) -> bool:
    """answer 通路命中判定。
    P0-3：owner 不匹配 ⇒ 不答（owner_hint 为空 = 无代词，不过滤）。
    P1-3：不受 last_shown 约束，但同一事件每天最多一次（last_answer 独立记账）。
    2026-12-07：过期“日程”不再走通用 answer（source=auto 或带 after 的旧日程），
    否则 12/7 考试过了还会被 answer 文案重新说成将来；said / seed 的旧原话仍可
    按历史事实回答。过期日程的补答只走 after 窗口。
    P1-1：seed 只走 keys；said 事件放宽为 keys 或 title 的 LCS≥2 / said 原话的 LCS≥3（接话门槛
          低于改口的 4 字，误判代价小）。"""
    if not is_ask or not e["answer"]:
        return False
    w = e.get("when")
    if isinstance(w, datetime):
        w = w.date()
    elif not isinstance(w, date):
        w = _parse_when(w)
    if w is not None and (w - today).days < 0:
        # 过期“日程”不再走通用 answer（12/7 后勤考试过了还会被说成将来）；
        # said / seed 的旧原话仍可按历史事实回答，不能一刀切。
        if str(e.get("source") or "") == "auto" or (
                e.get("after") and str(e.get("source") or "") != "said"):
            return False
    if owner_hint and e.get("owner", "us") != owner_hint:
        return False
    if str(ent.get("last_answer") or "") == today.isoformat():
        return False
    if e["keys"] and any(k.lower() in text_l for k in e["keys"]):
        return True
    if str(e.get("source") or "") == "said":
        return (_lcs_len(text, e["title"]) >= 2
                or _lcs_len(text, str(e.get("said") or "")) >= 3)
    return False


# ---------------- 渲染与每轮入口 ----------------

def _render(line, e, n):
    """文案 → 一行注入文本；{date}→MM-DD、{n}→剩余天数、{title}→标题
    （没写占位符=纯静态）。回修单 P0-1：占位符漏配会让 {title} 原样漏进
    prompt，两套探针现在都有「渲染结果不许出现 { / None」硬断言兜底。"""
    d = e["when"]
    return ("- " + str(line).replace("{date}", f"{d.month:02d}-{d.day:02d}")
            .replace("{n}", str(max(0, n)))
            .replace("{title}", str(e.get("title") or "")))


def _clear_just_captured(ids) -> None:
    """R10：一次性标记用完即清——写回事件库本身（⛔ 不新增独立 state 字段）。"""
    ids = [str(x) for x in (ids or []) if str(x)]
    if not ids:
        return
    try:
        raw = json.loads(EVENTS_FILE.read_text(encoding="utf-8")) if EVENTS_FILE.exists() else None
        if not isinstance(raw, dict) or not isinstance(raw.get("events"), list):
            return
        want, n = set(ids), 0
        for x in raw["events"]:
            if isinstance(x, dict) and str(x.get("id") or "") in want and x.get("just_captured"):
                x.pop("just_captured", None)
                n += 1
        if n:
            _atomic_write(EVENTS_FILE, json.dumps(raw, ensure_ascii=False, indent=2))
            _EV_CACHE["key"], _EV_CACHE["events"] = None, None
            log.info("[链条事件] just_captured 标记已清: %s", sorted(want))
    except Exception as e:
        log.warning("[链条事件] 清 just_captured 失败（下轮再清）: %s", e)


def _near_date_hit(e, blob, ent, today) -> bool:
    """日期型提及：她说的是「10-26 / 10月26日 / 26 号」，而不是事件标题。

    ⛔ **只在「最近注入过」时才算数**（last_shown == 今天 或 昨天）。
    放开的代价是可算的：`「26 号要交报告」`这种无关句也会命中，而它的后果不是多写一个字段，
    是**第二天该提的时候不提**——比多提一次更难查。所以用 last_shown 当门：
    系统刚从她嘴里引出过这件事，她接着提日期，才算"她提了"。
    命中面三种形态（数字前后加边界，免得 126 号 / 26号x 被误吃），任意一种即可。
    """
    ls = str(ent.get("last_shown") or "")
    if ls not in (today.isoformat(), (today - timedelta(days=1)).isoformat()):
        return False
    d = e.get("when")
    if not isinstance(d, date):
        return False
    m, dd = d.month, d.day
    # ⚠️ 允许数字与「号/日」之间有空格：她真会写成「26 号那天」（实测原话），
    #   而纯 `26[日号]` 会漏掉——T15 第一版就是这么红的。
    for pat in (r"(?<!\d)%02d-%02d(?!\d)" % (m, dd),
                r"(?<!\d)%d\s*月\s*%d\s*[日号]" % (m, dd),
                r"(?<!\d)%d\s*[日号](?!\d)" % dd):
        if re.search(pat, blob):
            return True
    return False


def mark_mentioned(her_texts, now=None) -> list:
    """⑦（2026-10-23）：她真的把这件事说出口之后，回填 last_mentioned，供 _damp 衰减用。

    为什么不能放进 _note_impl：那是生成**之前**跑的，那时她还没有回复，写不了。
    所以由 brain 在 replies 定稿之后调一次。

    命中口径（故意比 answer 通路宽松——「提过」≠「答对」）：
      keys 纯子串（大小写无关）  或  title 的 LCS≥2（她说「生日」就算提到了「他生日」）
      或  日期型（`10-26` / `10月26日` / `26号`）——**但只在 last_shown 是今天或昨天时才认**，
      见 _near_date_hit：实测她真会只报日期（「对了 26 号那天你摸得到手机不」）。
    幂等：同一天重复调用不重复写、也不重复进返回值。
    失败静默：库坏/状态坏 ⇒ 返回 []，绝不影响回复。
    """
    try:
        events = _load_events()
        if not events:
            return []
        blob = "\n".join(str(t or "") for t in (her_texts or []))
        if not blob.strip():
            return []
        today = (now or datetime.now()).date()
        iso = today.isoformat()
        blob_l = blob.lower()
        state = _load_state()
        hit = []
        for e in events:
            if str(e.get("type") or "") == "state":
                continue                               # 状态型不走日程 last_mentioned
            ent = _ev_state(state, e["id"])
            ok = any(str(k).lower() in blob_l for k in (e.get("keys") or []))
            if not ok and e.get("title"):
                # 2026-11-13 修 A8：门槛原为「LCS ≥ 2」（任意两字公共子串即命中）。
                #   生产 11-13 实测：一句闲话里的「一起」就撞上「在一起纪念日」的标题，
                #   love_anniv 被记成"她已提过"，此后整段纪念日的保底注入全被这条假账抑制。
                #   误记是单向的（记过就不再提），比漏记贵得多 ⇒ 提到 3 且至少覆盖标题一半。
                _t = str(e["title"]).strip()
                ok = bool(_t) and _lcs_len(blob, _t) >= max(3, (len(_t) + 1) // 2)
            if not ok:
                ok = _near_date_hit(e, blob, ent, today)   # 日期型（带 last_shown 门）
            if not ok:
                continue
            prev = str(ent.get("last_mentioned") or "")
            if prev < iso:                             # 只前进不后退（同日/更早都跳过）
                ent["last_mentioned"] = iso
                # ①+⑦ 联动：她自己已经提过 ⇒ 窗口内「至少提一次」的目的已达成，
                #   保底不必再来（否则她昨天刚说完，今天还会被保底强塞一次）。
                n = (e["when"] - today).days
                if 0 <= n <= e["lead"]:
                    ent["seen_window"] = True
                hit.append(e["id"])
        if hit:
            _save_state(state)
            log.info("[链条事件] 她说到了：%s（记 last_mentioned=%s）", hit, iso)
        return hit
    except Exception as e:
        log.warning("[链条事件] last_mentioned 回填失败（不影响回复）: %s", e)
        return []


def state_phase(event, now=None):
    """状态型事件 → active / stale / resolved / closed / upcoming。

    阶段只由时间轴算，不让模型在对话里硬编：
      closed_at 有值 ⇒ closed（归档前的正式关闭）
      resolved_at 有值 ⇒ resolved
      now < started_at ⇒ upcoming
      expected_until 已过 ⇒ stale
      否则 active
    """
    if str(event.get("type") or "") != "state":
        return "scheduled"
    if _parse_dt(event.get("closed_at")) is not None:
        return "closed"
    st = event.get("state") or {}
    now = now or datetime.now()
    started = _parse_dt(st.get("started_at"))
    resolved = _parse_dt(st.get("resolved_at"))
    expected = _parse_dt(st.get("expected_until"))
    confirmed = _parse_dt(st.get("last_confirmed")) or started
    if resolved is not None:
        return "resolved"
    if started is not None and now < started:
        return "upcoming"
    if expected is not None and now >= expected:
        # 新的观察晚于预期窗口 ⇒ 以新观察为准，不因为旧 expected 直接判 stale。
        if confirmed is None or confirmed <= expected:
            return "stale"
    if confirmed is not None:
        try:
            stale_days = max(1, min(30, int(st.get("stale_after_days") or 7)))
            if (now - confirmed).days > stale_days:
                return "stale"
        except (TypeError, ValueError):
            pass
    return "active"


def _state_note(text, now=None, state=None):
    """状态型事件注入：核心状态常驻；普通状态只在 key 命中时带出。

    2026-12-07 完成态：
      - closed 一律不注入；
      - resolved 只在“状态问句”里补一次收尾（同事件同一天最多一次）；
      - 带“上次/之前”的历史问句不在这里抢答，交给记忆网络讲来龙去脉。
    """
    events = [e for e in _load_events() if str(e.get("type") or "") == "state"]
    if not events:
        return [], False
    now = now or datetime.now()
    today = now.date()
    text_l = str(text or "").lower()
    rows = []
    changed = False
    for e in events:
        phase = state_phase(e, now)
        if phase in ("upcoming", "closed"):
            continue
        hit = any(str(k).lower() in text_l for k in (e.get("keys") or []))
        if phase == "resolved":
            if not (hit and _status_ask(text)):
                continue
            ent = _ev_state(state, e["id"]) if state is not None else {}
            if str(ent.get("last_resolved_shown") or "") == today.isoformat():
                continue
            if state is not None:
                ent["last_resolved_shown"] = today.isoformat()
                changed = True
        elif not (hit or (phase == "active" and e.get("always"))):
            continue
        line = str((e.get("render") or {}).get(phase) or "").strip()
        if not line:
            continue
        rank = {"critical": 0, "high": 1, "normal": 2}.get(
            str(e.get("salience") or "normal"), 2)
        if phase == "active":
            rank -= 0.2
        rows.append((rank, e.get("id"), line, phase))
    rows.sort(key=lambda r: (r[0], r[1] or ""))
    out = []
    for _, eid, line, phase in rows[:3]:
        out.append("- " + line)
        log.info("[链条事件] 注入 state/%s：%s", phase, eid)
    return out, changed


def chain_event_note(his_text, now=None) -> str:
    """每轮入口（brain 在 build_env_note 之后调）：返回本次该注入的文案，无则 ''。

    每轮三条件（交办单 §4.3）：
      - N == 0                          → day    （硬条件，不占名额，每事件每天 1 次）
      - 他的消息是问句 且 命中 keys      → answer （硬条件"他发问必答"，不占名额）
      - 每日判断放行（含首进窗口保底）    → prep   （占"每天最多 1 条"名额，当天已注入即撤）
    同一条事件同轮多条件命中 ⇒ 只注一条，优先级 answer > day > prep。
    注入过即写 last_shown（当天锁）；她的回复命中 keys 才写 last_mentioned（B 批接线）。
    全程异常 ⇒ 返回 ''，不影响回复。
    """
    try:
        return _note_impl(his_text, now)
    except Exception as e:
        log.warning("[链条事件] 每轮判断失败（跳过）: %s", e)
        return ""


def _note_impl(his_text, now=None) -> str:
    events = _load_events()
    if not events:
        return ""
    now = now or datetime.now()
    today = now.date()
    dirty = _apply_repeat(events, today)               # P0-2：过期 yearly 先顺延（内存）
    state = _load_state()
    judged = state.get("judged_date") == today.isoformat()
    if judged:
        log.info("[链条事件] 今日已判断（%s），跳过每日判断", today.isoformat())
        daily = None
    else:
        daily = daily_pick(events, state, today)
        log.info("[链条事件] 每日判断完成（%s）：放行=%s",
                 today.isoformat(), daily["id"] if daily else "无")

    text = str(his_text or "")
    text_l = text.lower()
    state_out, state_changed = _state_note(text, now, state)
    is_ask = _is_ask(text) or ("吧" in text and _keys_union_hit(text_l, events))  # P2-2
    owner_hint = _owner_hint(text)                     # P0-3
    _rank = {"answer": 0, "after": 1, "day": 2, "prep": 3}
    best = {}
    for e in events:
        if str(e.get("type") or "") == "state":
            continue                                   # 状态型已由 _state_note 处理
        ent = _ev_state(state, e["id"])
        n = (e["when"] - today).days
        shown_today = str(ent.get("last_shown") or "") == today.isoformat()
        line, kind = None, None
        if (n < 0 and e.get("after") and -e.get("after_days", 1) <= n
              and _is_ask and _keys_hit(e, text_l)
              and (not owner_hint or e.get("owner", "us") == owner_hint)
              and str(ent.get("last_answer") or "") != today.isoformat()):
            line, kind = e["after"], "after"           # 过期事件补答优先于通用 answer
        elif _answer_hit(e, text, text_l, is_ask, owner_hint, ent, today):
            line, kind = e["answer"], "answer"         # 不受 last_shown 约束（P1-3）
        elif n == 0 and e["day"] and not shown_today:
            line, kind = e["day"], "day"
        elif (e.get("just_captured") and e["prep"] and n >= 0 and not shown_today):
            line, kind = e["prep"], "prep"             # R10：捕获当天强制一次（不过骰子、
            #   不受 lead 窗口限制、不占「每天最多 1 条」名额——名额只由 daily_pick 决定）
        elif (daily is not None and e["id"] == daily["id"] and e["prep"]
              and not shown_today):
            line, kind = e["prep"], "prep"
        if line is None:
            continue
        cur = best.get(e["id"])
        if cur is None or _rank[kind] < _rank[cur[1]]:
            best[e["id"]] = (e, kind, line)

    # P0-3④：answer/after 通路一轮最多 1 条——N 升序，N 相同按 weight 降序
    _ans = [((e["when"] - today).days, -e["weight"], eid)
            for eid, (e, kind, _l) in best.items() if kind in ("answer", "after")]
    if len(_ans) > 1:
        _ans.sort()
        for _, _, _eid in _ans[1:]:
            del best[_eid]
            log.info("[链条事件] answer 多条命中，按 N/weight 只留一条（撤 %s）", _eid)

    _persist_repeat(dirty)                             # P0-2：真的过期才回写文件
    out, changed = [], state_changed
    if not judged:
        state["judged_date"] = today.isoformat()
        changed = True
    _used_once = []                                    # R10：本轮用掉的 just_captured
    for e, kind, line in best.values():
        ent = _ev_state(state, e["id"])
        ent["last_shown"] = today.isoformat()
        if kind == "answer":
            ent["last_answer"] = today.isoformat()     # P1-3：answer 独立记账
        # 2026-10-23 修复①配套：置位条件必须与 daily_pick 对称改成 <=。
        #   只改入口 A 的话，n=lead-1 命中保底后这里不置位 ⇒ 次日仍命中 ⇒ 连提 N 天。
        if kind == "prep" and (e["when"] - today).days <= e["lead"]:
            ent["seen_window"] = True                  # 首进窗口保底用完
        if e.get("just_captured"):
            _used_once.append(e["id"])                 # 出过一次就清（写回事件库）
        changed = True
        log.info("[链条事件] 注入 %s 文案：%s", kind, e["id"])
        out.append(_render(line, e, (e["when"] - today).days))
    if changed:
        _save_state(state)
    _clear_just_captured(_used_once)
    return "\n".join(state_out + out)


# ---------------- 刷新联动（P2-3：N=0 强制刷新 / N=-1 补刷） ----------------

def refresh_targets(now=None) -> list:
    """生活刷新联动（取代 today_titles 的判定口径，today_titles 保留兼容）。
    N==0 未刷 ⇒ {"kind":"today"}；N==-1 未刷 ⇒ {"kind":"catchup"}；N<=-2 不刷。
    "未刷" = state 里 refreshed_for != 当前 when（when 会因 repeat 顺延而变，
    所以记日期不记布尔）。只读不写，盖章节由 mark_refreshed 在刷新成功后做。"""
    try:
        now = now or datetime.now()
        today = now.date()
        events = _load_events()
        _apply_repeat(events, today)
        state = _load_state()
        out = []
        for e in events:
            if str(e.get("type") or "") == "state":
                continue                               # 状态型不参与日程刷新
            ent = (state.get("events") or {}).get(e["id"]) or {}
            if str(ent.get("refreshed_for") or "") == e["when"].isoformat():
                continue                               # 这个日子已经刷过了
            n = (e["when"] - today).days
            if n == 0:
                out.append({"id": e["id"], "title": e["title"],
                            "when": e["when"].isoformat(), "kind": "today"})
            elif n == -1:
                out.append({"id": e["id"], "title": e["title"],
                            "when": e["when"].isoformat(), "kind": "catchup"})
        return out
    except Exception as ex:
        log.warning("[链条事件] refresh_targets 失败（忽略）: %s", ex)
        return []


def mark_refreshed(ids, now=None) -> None:
    """刷新成功落账后给事件盖 refreshed_for 章；失败只告警，不影响刷新。"""
    try:
        now = now or datetime.now()
        events = {e["id"]: e for e in _load_events()}
        state = _load_state()
        changed = False
        for eid in (ids or []):
            e = events.get(str(eid))
            if e is None:
                continue
            ent = _ev_state(state, e["id"])
            if str(ent.get("refreshed_for") or "") != e["when"].isoformat():
                ent["refreshed_for"] = e["when"].isoformat()
                changed = True
        if changed:
            _save_state(state)
            log.info("[链条事件] refreshed_for 盖章: %s", list(ids or []))
    except Exception as ex:
        log.warning("[链条事件] mark_refreshed 失败（忽略）: %s", ex)


# ═══════════════ B 批：捕获与落定（交办单 §5，2026-10-23） ═══════════════
# 目标：接住她随口编的时间（"大概下个月"），就地落定成具体日期入库，
#       之后它就是事实（放行规则与 seed 一条线路），后续不许自相矛盾。
# 口径：宁漏勿错（B 批不做准确率打磨）；落定是纯算术（md5 种子随机），
#       ⛔ 不许让模型决定日期；said 比对允许用最长公共子串（§3.1 明说
#       said 字段就是"用于改口比对"，keys 的纯子串禁令只管 keys 匹配）。

# 时间短语表（按优先级排列——更具体的在前）。
#   kind: nextmonth_dom=次月第 lo~hi 日 / thismonth_dom=本月第 lo~hi 日（已过则放弃）
#         nextweek=下周一~周五 / plus=今天+lo~hi 天
#   "月底"按本月底落（"下个月底"才落次月底）——交办单表把"月底"并进下旬行，
#   本实现取更保守的字面义，回报中已列待确认。
_TIME_PHRASES = (
    ("下个月上旬", "nextmonth_dom", (3, 8)),
    ("下个月中旬", "nextmonth_dom", (14, 19)),
    ("下个月下旬", "nextmonth_dom", (26, 28)),
    ("下个月月底", "nextmonth_dom", (26, 28)),
    ("下个月底",   "nextmonth_dom", (26, 28)),
    ("月底",      "thismonth_dom", (26, 28)),
    ("下个月",    "nextmonth_dom", (10, 25)),
    ("下周",      "nextweek", None),
    ("过几天",    "plus", (3, 5)),
    ("过两天",    "plus", (2, 3)),    # P3-2：字面义就是 +2，单独给区间，别跟"过几天"共用
)

_TITLE_CLEAN_RE = re.compile(r"[（(][^）)]*[）)]|[〔【][^〕】]*[〕】]")
_SAID_TITLE_MAX = 20      # 新建 said 事件的标题上限（截原话清洗结果）
_LCS_MIN = 4              # 改口比对门槛：与 said 原话的最长公共子串 ≥4 字才算同一话题

# R2：「N 月」兜底（她最常说“改到 12 月了”）。负向断言 + 下面的显式前两字复判双保险。
_MONTH_RE = re.compile(r"(?<![下上这])\s*(\d{1,2})\s*月")
_MONTH_SKIP_PREFIX = ("下个", "上个", "这个")   # 这些前面已由固定表命中，正则不许抢读
_MONTH_DOM_RNG = (10, 25)                      # 只说了月份 ⇒ 当月 10~25 日（月中）
_MONTH_SUFFIX_RNG = (                        # 「12 月中旬」这类：月份后跟旬期，比整月窄
    ("上旬", (3, 8)),
    ("中旬", (14, 19)),
    ("下旬", (26, 28)),
    ("月底", (26, 28)),
    ("底",   (26, 28)),
)

# R5：按分句取标题（只取含时间短语的那一句，不剥语气词）
_CLAUSE_SPLIT_RE = re.compile(r"[。！？；\n，,]+")

_SAID_TPL = {                                   # R9：只给事实、不给判断（不带"定"字）
    "prep": "{date}「{title}」——还有 {n} 天",
    "day": "今天就是 {date}「{title}」那天",
    "answer": "{date}「{title}」（你自己说过大概这个时间）",
}


def _find_time_phrase(text):
    """按优先级找时间表述 → (短语, kind, rng)；无 → None。

    顺序铁律（回修单 R2）：固定表在前，「N 月」正则在后——否则“下个月”会被
    正则里的“个月”拆读抢走。返回的 rng：month_dom=(月份, lo, hi)，其余 =(lo, hi)。
    """
    t = str(text or "")
    for phrase, kind, rng in _TIME_PHRASES:
        if phrase not in t:
            continue
        if phrase == "月底":
            # 「12 月底」不能被本月底抢读：前面（跳过空白）是数字 ⇒ 交给下面的正则走 month_dom
            i = t.find(phrase)
            j = i - 1
            while j >= 0 and t[j] in " 　月":
                j -= 1
            if j >= 0 and t[j].isdigit():
                continue
        return phrase, kind, rng
    m = _MONTH_RE.search(t)
    if m:
        # 显式再判一次前两字：固定表顺序将来被人改动时，这条兜底也不会抢“下个月”
        left = t[max(0, m.start() - 2):m.start()]
        if left in _MONTH_SKIP_PREFIX:
            return None
        mon = int(m.group(1))
        if 1 <= mon <= 12:
            # 「12 月中旬」：月份后面紧跟旬期就收窄区间，否则按整月 10~25
            rng = _MONTH_DOM_RNG
            tail = t[m.end():m.end() + 2]
            for suf, r in _MONTH_SUFFIX_RNG:
                if tail.startswith(suf):
                    rng = r
                    break
            return m.group(0).strip(), "month_dom", (mon,) + rng
    return None


def _lcs_len(a, b):
    """最长公共子串长度（她的话都在百字内，O(nm) 够用）。"""
    a, b = str(a or ""), str(b or "")
    if not a or not b:
        return 0
    prev, best = [0] * (len(b) + 1), 0
    for i in range(1, len(a) + 1):
        cur, ca = [0] * (len(b) + 1), a[i - 1]
        for j in range(1, len(b) + 1):
            if ca == b[j - 1]:
                cur[j] = prev[j - 1] + 1
                if cur[j] > best:
                    best = cur[j]
        prev = cur
    return best


def _said_title(text, phrase):
    """她原话 → 新建事件标题（回修单 R5：按分句取，不是剥语气词）。

    实测旧版把整句当前缀（`"累死了……不过我跟你说，缙云山那边大概去"`）原样进
    prompt。四步：①按 。！？；换行， 切分 ②取含短语的那个分句 ③该分句去掉短语
    后不足 3 字 ⇒ 合并相邻分句（优先前一个，没有前一个才用后一个）
    ④再剥括号/标注、压空白、截断 20 字。
    """
    raw = _TITLE_CLEAN_RE.sub("", str(text or ""))
    clauses = [c.strip() for c in _CLAUSE_SPLIT_RE.split(raw) if c.strip()]
    if not clauses:
        return str(phrase or "")[:_SAID_TITLE_MAX]
    idx = next((i for i, c in enumerate(clauses) if phrase in c), None)
    if idx is None:                                  # 短语被切分吃掉（极少）：退回整句
        pick = clauses[0]
    else:
        pick = clauses[idx]
        if len(pick.replace(phrase, "").strip(" 　的了")) < 3:
            if idx > 0:
                pick = clauses[idx - 1] + pick
            elif idx + 1 < len(clauses):
                pick = pick + clauses[idx + 1]
    t = pick.replace(phrase, "")
    t = re.sub(r"\s+", "", t).strip(" 　，。！？、…—-~～的了呢吧啊")
    if len(t) < 3:                              # 分句去掉短语后太短（"改到 12 月了"）⇒
        t = re.sub(r"\s+", "", pick)            #   退回完整分句，别造出「改到」这种标题
    return (t or phrase)[:_SAID_TITLE_MAX]


def _resolve_date(kind, rng, today, occupied, seed_str):
    """短语 → 具体某一天（§5 落定算法，纯算术）。

    种子随机：md5(seed_str) 前 8 位作 random.Random 种子——同一 id+同一原话
    重放结果一致；改口换原话 ⇒ 换种子 ⇒ 换日期，天然合理。
    kind=month_dom（R2）：rng=(月, lo, hi)；跨年规则见分支内注释。
    两条约束按序执行：①避开周末（顺延下周一）②避开已占用日期（撞了 +1，
    **+1 之后重新过一遍周末检查**——R6，实测旧版会从周五 +1 落到周六；
    最多 7 次，都撞就用原值——宁可撞，不许丢）。
    """
    r = random.Random(int(hashlib.md5(seed_str.encode("utf-8")).hexdigest()[:8], 16))
    if kind == "nextmonth_dom":
        ny, nm = (today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1)
        lo, hi = rng
        cand = date(ny, nm, r.randint(lo, min(hi, 28)))
    elif kind == "thismonth_dom":
        lo, hi = rng
        lo = max(lo, today.day + 1)
        if lo > hi:
            return None                      # 本月窗口已过 ⇒ 宁漏
        cand = date(today.year, today.month, r.randint(lo, hi))
    elif kind == "month_dom":
        mon, lo, hi = rng
        hi2, lo2 = min(hi, 28), min(lo, 28)
        year = today.year
        if mon < today.month:
            year += 1                        # 说“12 月”而现在是 10 月 ⇒ 今年 12 月；
        elif mon == today.month:             #   若是 12 月说“12 月”则落明年（宁晚不早）
            if today.day > 15:
                year += 1                    # 本月已过月中 ⇒ 落明年
            else:
                lo2 = max(lo2, today.day + 1)   # 本月未过月中 ⇒ 只取今天之后的
                if lo2 > hi2:
                    year += 1
                    lo2 = min(lo, 28)
        cand = date(year, mon, r.randint(lo2, hi2))
    elif kind == "nextweek":
        nm_mon = today + timedelta(days=7 - today.weekday())   # 下周一
        cand = nm_mon + timedelta(days=r.randint(0, 4))         # 下周一~周五
    else:                                        # plus：今天 +N
        lo, hi = rng
        cand = today + timedelta(days=r.randint(lo, hi))
    if cand.weekday() >= 5:                      # ① 避开周末 → 顺延下周一
        cand += timedelta(days=7 - cand.weekday())
    orig = cand                                  # ② 避开已占用 → +1 ×7 后用原值
    tries = 0                                    #   只数「真撞占用」的次数：周末顺延
    while tries < 7:                             #   不占次数（否则顺延会偷走重试预算）
        if cand.weekday() >= 5:                  # R6：+1 可能踩到周末，重新顺延
            cand += timedelta(days=7 - cand.weekday())
            continue
        if cand.isoformat() not in occupied:
            return cand
        cand += timedelta(days=1)
        tries += 1
    log.info("[链条事件] 落定避占用连撞 7 次，用原值 %s（宁可撞，不许丢）", orig.isoformat())
    return orig


def _belong_event(text, events):
    """归属判定（窄做），返回三态（回修单 R7）：

      命中 said 事件 ⇒ (事件, "keys"/"lcs")
      命中 seed 事件 ⇒ (None, "seed")   ← 调用方只记日志后 continue：既不新建也不改口
      无归属         ⇒ (None, None)

    优先级（R7 实测补）：said 的精确 keys → seed 的精确 keys → said 原话的模糊 LCS。
    seed keys 必须排在 LCS 之前——否则「他生日大概是下个月，我记不清了」会因为
    和某条 said 事件共享「是下个月」4 个字（LCS=4）被误判成改口，既改了别的话题、
    又绕过了 seed 保护。

    ⛔ seed 事件不改口——那是人给的确切日期（宁漏勿错）。旧版把 seed 命中当成
    “没归属”，于是额外新建一条 said 事件（实测：his_birthday 11-22 不动，却多出
    said_31c5dcff），两条同话题不同日期，之后必然自相矛盾——所以必须区分三态。
    """
    tl = str(text or "").lower()
    said_events, seed_hit = [], False
    for e in events:
        hit = any(str(k).lower() in tl for k in (e.get("keys") or []))
        if str(e.get("source") or "") != "said":
            seed_hit = seed_hit or hit
            continue
        said_events.append(e)
        if hit:
            return e, "keys"
    if seed_hit:                                 # seed 精确命中：模糊 LCS 不许抢
        return None, "seed"
    best, best_n = None, 0
    for e in said_events:
        n = _lcs_len(text, str(e.get("said") or ""))
        if n > best_n:
            best, best_n = e, n
    return (best, "lcs") if best_n >= _LCS_MIN else (None, None)


def capture(her_lines, now=None) -> list:
    """扫她的回复，提时间表述，落定入库（B 批入口，memory_keeper 刷新完调用）。

    返回本次写入的事件 id 列表；全程异常静默，绝不影响刷新/回复。
    每条话至多处理一个时间短语（优先级最高的那个）；同一句原话只捕获一次。
    """
    try:
        return _capture_impl(her_lines, now)
    except Exception as e:
        log.warning("[链条事件] 捕获失败（忽略，不影响刷新）: %s", e)
        return []


def _capture_impl(her_lines, now=None) -> list:
    today = (now or datetime.now()).date()
    lines = [str(x or "").strip() for x in (her_lines or []) if str(x or "").strip()]
    if not lines:
        return []
    try:
        raw = json.loads(EVENTS_FILE.read_text(encoding="utf-8")) if EVENTS_FILE.exists() \
            else {"events": []}
    except Exception as e:
        log.warning("[链条事件] 捕获时事件库不可读（放弃本次捕获）: %s", e)
        return []
    if not isinstance(raw, dict) or not isinstance(raw.get("events"), list):
        raw = {"events": []}
    events = raw["events"]
    occupied = {str(e.get("when") or "") for e in events}
    touched = []
    for text in lines:
        hit = _find_time_phrase(text)
        if not hit:
            continue
        phrase, kind, rng = hit
        if any(str(e.get("said") or "") == text for e in events):
            continue                                 # 同一句原话已捕获过 → 去重
        target, how = _belong_event(text, events)
        if how == "seed":                            # R7：命中 seed ⇒ 只记日志，绝不新建
            log.info("[链条事件] 命中 seed（%s），跳过：%s", phrase, text[:24])
            continue
        seed = None
        if target is not None:                       # 改口：覆盖 when，旧值不保留
            eid = str(target.get("id") or "")
            title = str(target.get("title") or phrase)
            seed = f"{eid}|{text}"
        else:                                        # 新建 said 事件
            title = _said_title(text, phrase)
            eid = "said_" + hashlib.md5(title.encode("utf-8")).hexdigest()[:8]
            dup = next((e for e in events if str(e.get("id") or "") == eid), None)
            if dup is not None:                      # 同标题哈希 → 视为同一话题改口
                target, how, seed = dup, "dup", f"{eid}|{text}"
                title = str(dup.get("title") or title)
            seed = seed or f"{eid}|{text}"
        when = _resolve_date(kind, rng, today, occupied, seed)
        if when is None:
            log.info("[链条事件] 「%s」落定窗口已过，本句放弃（宁漏）", phrase)
            continue
        if target is not None:                       # 覆盖
            target["when"] = when.isoformat()
            target["precision"] = phrase
            target["said"] = text
            target["locked"] = True
            target["resolved_at"] = today.isoformat()
        else:                                        # 新建
            events.append({
                "id": eid, "title": title, "source": "said",
                "when": when.isoformat(), "precision": phrase, "said": text,
                "keys": [], "lead": DEFAULT_LEAD, "weight": DEFAULT_WEIGHT,
                "prep": _SAID_TPL["prep"], "day": _SAID_TPL["day"],
                "answer": _SAID_TPL["answer"],
                "repeat": None, "owner": "me",       # P0 验收5：said 事件带全 schema 字段
                #   P1-1 修正：捕获的是她自己的日程，必须 me——写 us 会被「你实习…」的 owner 过滤挡掉
                "just_captured": True,               # R10：捕获当天强制放一次 prep（用完即清）
                "locked": True, "resolved_at": today.isoformat(),
                "created_at": today.isoformat(),
            })
        occupied.add(when.isoformat())
        touched.append(eid)
        log.info("[链条事件] 捕获落定（%s）：id=%s %s=%s",
                 how or "new", eid, phrase, when.isoformat())
    if touched:
        _atomic_write(EVENTS_FILE, json.dumps(raw, ensure_ascii=False, indent=2))
        _EV_CACHE["key"], _EV_CACHE["events"] = None, None   # 立即生效
    return touched


# ═══════════════ 自动入网 → 链条种子（2026-12-07） ═══════════════
# 记忆网络节点里的 chain 是分类结果；这里只把“时间轴 + 渲染短句”同步到
# chain_events.json。事实正文仍留在记忆网络，不复制第二套真相。

def _auto_event_id(ctype: str, key: str, memory_id: str) -> str:
    raw = f"{'state' if ctype == 'state' else 'sched'}_{key or memory_id}_{memory_id}"
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", raw).strip("_")[:110]


def _node_keys(node: dict) -> list:
    out = []
    for k in list(node.get("keys") or []) + list(node.get("cues") or []):
        s = str(k or "").strip()
        if s and s not in out:
            out.append(s)
    return out[:8]


def _boolish(v) -> bool:
    if isinstance(v, bool):
        return v
    return str(v or "").strip().lower() in ("1", "true", "yes", "on")


_LIFE_CACHE = {"key": None, "data": None}


def _scheduled_phase(e, today):
    """日程型阶段：upcoming / due / after / closed；yearly 永远不 closed。"""
    if e.get("repeat") == "yearly":
        return "upcoming"
    n = (e["when"] - today).days
    if n > 0:
        return "upcoming"
    if n == 0:
        return "due"
    if -int(e.get("after_days") or 1) <= n < 0:
        return "after"
    return "closed"


def lifecycle_snapshot(now=None) -> dict:
    """把链条事件压成记忆召回可读的生命周期快照。

    返回 {"by_memory": {mid: entry}, "by_state": {state_key: entry}}。
    只读，不写盘；cache 按事件库 mtime+size+日期失效。
    entry = {phase,type,title,when,resolved_at,closed_at,status_render,...}
    """
    now = now or datetime.now()
    today = now.date() if isinstance(now, datetime) else now
    try:
        st = EVENTS_FILE.stat()
        key = (str(EVENTS_FILE), st.st_mtime_ns, st.st_size, today.isoformat())
    except Exception:
        key = (str(EVENTS_FILE), None, None, today.isoformat())
    if _LIFE_CACHE["key"] == key and _LIFE_CACHE["data"] is not None:
        return _LIFE_CACHE["data"]
    events = _load_events()
    _apply_repeat(events, today)
    by_mid, by_state = {}, {}
    for e in events:
        ctype = str(e.get("type") or "")
        if ctype == "state":
            phase = state_phase(e, now)
            resolved = str((e.get("state") or {}).get("resolved_at") or "")
            status_render = str((e.get("render") or {}).get("resolved") or "").strip()
        else:
            phase = _scheduled_phase(e, today)
            resolved = ""
            status_render = str(e.get("after") or "").strip()
        entry = {
            "id": e.get("id"), "type": ctype, "phase": phase,
            "title": e.get("title"), "when": e["when"].isoformat(),
            "state_key": e.get("state_key") or "",
            "memory_id": e.get("memory_id") or "",
            "resolved_at": resolved,
            "closed_at": str(e.get("closed_at") or ""),
            "status_render": status_render,
            "salience": e.get("salience") or "normal",
        }
        if entry["memory_id"]:
            by_mid[entry["memory_id"]] = entry
        if entry["state_key"]:
            by_state[entry["state_key"]] = entry
    data = {"by_memory": by_mid, "by_state": by_state}
    _LIFE_CACHE["key"], _LIFE_CACHE["data"] = key, data
    return data


def _load_archive(archive_path=None) -> list:
    archive_path = Path(archive_path) if archive_path else ARCHIVE_FILE
    try:
        if not archive_path.exists():
            return []
        raw = json.loads(archive_path.read_text(encoding="utf-8"))
        return list(raw.get("events") or []) if isinstance(raw, dict) else []
    except Exception as e:
        log.warning("[链条事件] 归档读取失败（按空处理）: %s", e)
        return []


def _archive_match(archive, mid, key, chain, now=None):
    """归档墓碑：同一 memory_id/state_key 的旧事件不再被同步复活。

    只有明确的“新一轮 start/update”且开始时间晚于 closed_at，才放行重开。
    """
    by_mid = {str(x.get("memory_id") or ""): x for x in archive if x.get("memory_id")}
    by_state = {str(x.get("state_key") or ""): x for x in archive if x.get("state_key")}
    old = by_mid.get(mid) or by_state.get(key)
    if not old:
        return False
    transition = str((chain or {}).get("transition") or "")
    closed = _parse_dt(old.get("closed_at"))
    started = _parse_dt((chain or {}).get("started_at"))
    if transition in ("start", "update") and closed and started and started > closed:
        return False
    return True


def archive_closed(events_path=None, archive_path=None, now=None, retention_days=14) -> list:
    """把已经走完且超过保留期的事件移入 chain_events_archive.json。

    - 状态型：resolved_at 起算；
    - 日程型：due + after_days 起算；yearly 永不关闭；
    - 只动链条时间轴，不删记忆网络里的事实；
    - 归档后 `sync_from_net` 用墓碑挡住旧节点复活。
    """
    events_path = Path(events_path) if events_path else EVENTS_FILE
    archive_path = Path(archive_path) if archive_path else ARCHIVE_FILE
    now = now or datetime.now()
    if not isinstance(now, datetime):
        now = datetime.combine(now, datetime.min.time())
    try:
        raw = json.loads(events_path.read_text(encoding="utf-8")) if events_path.exists() \
            else {"events": []}
    except Exception as e:
        log.warning("[链条事件] 归档读事件库失败（跳过）: %s", e)
        return []
    if not isinstance(raw, dict) or not isinstance(raw.get("events"), list):
        return []
    keep, moved = [], []
    for x in raw["events"]:
        e = _normalize_event(x) if isinstance(x, dict) else None
        if e is None or e.get("repeat") == "yearly":
            keep.append(x)
            continue
        closed = _parse_dt(e.get("closed_at"))
        if closed is None and e.get("type") == "state":
            closed = _parse_dt((e.get("state") or {}).get("resolved_at"))
        if closed is None and e.get("type") == "scheduled":
            closed = datetime.combine(e["when"], datetime.min.time()) + timedelta(
                days=int(e.get("after_days") or 1))
        if closed is None or (now - closed).days < max(0, int(retention_days)):
            keep.append(x)
            continue
        archived = dict(x)
        archived["closed_at"] = closed.strftime("%Y-%m-%d %H:%M:%S")
        archived["close_reason"] = ("resolved" if e.get("type") == "state"
                                    else "after_window")
        moved.append(archived)
    if not moved:
        return []
    old_archive = _load_archive(archive_path)
    ids = {str(x.get("id") or "") for x in old_archive}
    for x in moved:
        if str(x.get("id") or "") not in ids:
            old_archive.append(x)
            ids.add(str(x.get("id") or ""))
    _atomic_write(archive_path, json.dumps(
        {"_note": "已关闭的链条事件；只作时间轴留档，不参与主动注入。",
         "events": old_archive}, ensure_ascii=False, indent=2))
    raw["events"] = keep
    _atomic_write(events_path, json.dumps(raw, ensure_ascii=False, indent=2))
    _EV_CACHE["key"], _EV_CACHE["events"] = None, None
    _LIFE_CACHE["key"], _LIFE_CACHE["data"] = None, None
    log.info("[链条事件] 归档 %d 条：%s", len(moved),
             [x.get("id") for x in moved])
    return [str(x.get("id") or "") for x in moved]


def sync_from_net(net_path, events_path=None, archive_path=None) -> list:
    """把主记忆网络里带 chain 的节点同步成链条事件；幂等，可反复跑。

    - 按 memory_id / state_key 匹配更新，不重复 append；
    - 只同步 type=scheduled|state；claim/none 跳过；
    - 不删除 chain_events 里已有的 seed / 手工事件。
    """
    net_path = Path(net_path)
    events_path = Path(events_path) if events_path else EVENTS_FILE
    archive_path = Path(archive_path) if archive_path else ARCHIVE_FILE
    if not net_path.exists():
        return []
    archive = _load_archive(archive_path)
    try:
        net = json.loads(net_path.read_text(encoding="utf-8"))
    except Exception as e:
        log.warning("[链条事件] 同步读网络失败（跳过）: %s", e)
        return []
    nodes = net.get("memories") if isinstance(net, dict) else None
    if not isinstance(nodes, list):
        return []
    try:
        raw = json.loads(events_path.read_text(encoding="utf-8")) if events_path.exists() \
            else {"events": []}
    except Exception as e:
        log.warning("[链条事件] 同步读事件库失败（跳过）: %s", e)
        return []
    if not isinstance(raw, dict) or not isinstance(raw.get("events"), list):
        raw = {"events": []}
    events = raw["events"]
    by_mid = {str(e.get("memory_id") or ""): e for e in events if e.get("memory_id")}
    by_state = {str(e.get("state_key") or ""): e for e in events if e.get("state_key")}
    changed, synced = False, []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        chain = node.get("chain")
        if not isinstance(chain, dict):
            continue
        ctype = str(chain.get("type") or "").strip().lower()
        if ctype not in ("scheduled", "state"):
            continue
        if ctype == "state" and str(chain.get("transition") or "start") == "claim":
            continue
        mid = str(node.get("id") or "").strip()
        if not mid:
            continue
        key = str(chain.get("state_key") or mid).strip()
        eid = _auto_event_id(ctype, key, mid)
        old = by_mid.get(mid) or (by_state.get(key) if ctype == "state" else None)
        if old is None and _archive_match(archive, mid, key, chain):
            log.info("[链条事件] 归档墓碑命中，跳过同步：%s", mid)
            continue
        keys = _node_keys(node)
        owner = {"she": "me", "he": "him", "both": "us"}.get(
            str(node.get("who") or ""), "us")
        title = str(node.get("title") or "").strip() or key
        src = node.get("source") or []
        source = src if isinstance(src, str) else str((src[0] if src else "") or "")
        if ctype == "state":
            render = chain.get("render") if isinstance(chain.get("render"), dict) else {}
            if not str(render.get("active") or "").strip():
                continue
            started = str(chain.get("started_at") or "")
            if not started:
                as_of = str(node.get("as_of") or "").strip()
                started = (as_of + " 00:00:00") if as_of else ""
            if not started:
                continue
            transition = str(chain.get("transition") or "start")
            resolved = str(chain.get("resolved_at") or "")
            if transition == "resolve":
                resolved = started
            st = {
                "started_at": str((old or {}).get("state", {}).get("started_at") or started)
                if transition != "start" else started,
                "expected_until": str(chain.get("expected_until") or ""),
                "last_confirmed": started,
                "resolved_at": resolved if transition == "resolve" else (
                    str((old or {}).get("state", {}).get("resolved_at") or "")),
                "stale_after_days": int(chain.get("stale_after_days") or 7),
            }
            event = {
                "id": (old or {}).get("id") or eid,
                "title": title,
                "source": "auto",
                "type": "state",
                "memory_id": mid,
                "state_key": key,
                "when": st["started_at"][:10],
                "keys": keys,
                "lead": DEFAULT_LEAD,
                "weight": DEFAULT_WEIGHT,
                "owner": owner,
                "state": st,
                "closed_at": ("" if transition in ("start", "update")
                              else str((old or {}).get("closed_at") or "")),
                "close_reason": str((old or {}).get("close_reason") or ""),
                "render": {
                    "active": str(render.get("active") or "").strip(),
                    "stale": str(render.get("stale") or "").strip(),
                    "resolved": str(render.get("resolved") or "").strip(),
                },
                "salience": str(chain.get("salience") or "normal"),
                "always": _boolish(chain.get("always")),
                "source_event": source,
            }
        else:
            due = str(chain.get("due") or "").strip()
            if not due or not (chain.get("prep") or chain.get("day")
                               or chain.get("answer") or chain.get("after")):
                continue
            event = {
                "id": (old or {}).get("id") or eid,
                "title": title,
                "source": "auto",
                "type": "scheduled",
                "memory_id": mid,
                "when": due,
                "keys": keys,
                "lead": DEFAULT_LEAD,
                "weight": DEFAULT_WEIGHT,
                "owner": owner,
                "prep": str(chain.get("prep") or ""),
                "day": str(chain.get("day") or ""),
                "answer": str(chain.get("answer") or ""),
                "after": str(chain.get("after") or ""),
                "after_days": int(chain.get("after_days") or 1),
                "repeat": "yearly" if str(chain.get("repeat") or "") == "yearly" else None,
                "closed_at": str((old or {}).get("closed_at") or ""),
                "close_reason": str((old or {}).get("close_reason") or ""),
                "source_event": source,
            }
        if old is not None:
            old.clear()
            old.update(event)
            event = old                                 # 保持 events 列表里的同一对象
        else:
            events.append(event)
        by_mid[mid] = event
        if ctype == "state":
            by_state[key] = event
        if event["id"] not in synced:
            synced.append(event["id"])
        changed = True
    if changed:
        _atomic_write(events_path, json.dumps(raw, ensure_ascii=False, indent=2))
        if events_path == EVENTS_FILE:
            _EV_CACHE["key"], _EV_CACHE["events"] = None, None
        _LIFE_CACHE["key"], _LIFE_CACHE["data"] = None, None
        log.info("[链条事件] 自动同步 %d 条：%s", len(synced), synced)
    try:
        archive_closed(events_path=events_path, archive_path=archive_path)
    except Exception as e:
        log.warning("[链条事件] 自动归档失败（不影响同步）: %s", e)
    return synced
