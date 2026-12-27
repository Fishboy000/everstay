# -*- coding: utf-8 -*-
"""mood_state —— 情绪状态机（情绪机制一期 · 2026-10-24）

把「情绪」从「一个标签 + 一个召回加分」升级成：
    **性质（主标签 + scope）+ 连续强度 v（双时间尺度）+ 未闭合底盘 floor**

真源：`工程文档\\情绪机制-方案定稿-20261024.md`（六稿）
交办单：`工程文档\\情绪机制-一期实施-20261024\\交办单-情绪机制一期-20261024.md`

三层：
  1) 落盘层：`MOOD_STATE_PATH` / `_load` / `_save`（原子写）+ 总开关 `enabled`
  2) 状态机：`update()`（每轮一次，含时间推进 + 三情形 + 档位滞回 + 质变升级）
  3) 只读视图：`view()`（衰减到 now 的副本，**不写盘** —— 给渲染用）

⛔ 边界：
   - 本模块只被 brain 写（`mood_state.json` 归代码独占写，见 AGENTS.md）
   - 不做语音侧映射（judge_emotion 一期不碰）、不改 memory_network、不改帧文件格式
   - 任何异常只告警不抛：情绪坏了不许拖垮聊天（brain 侧另有 try 兜底）

⚠️ 与定稿的偏离（逐条见报告「偏离清单」）：
   1. 衰减用相对式 `v ← floor + (v−floor)·2^(−Δt/3h)`（定稿写成 `(1−floor)`），
      否则「起点分档」失效：任何负向轮隔一轮都会跳回 1.0。
   2. 回弹阻尼作用在**起点**上、先于挂底盘（定稿把底盘排在 ⓪ 之前，会挂出 0.55 又压 v=0.45）。
   3. 补了「正→负」这一情形（定稿 ①②③ 只覆盖 负→负 / 负→正 / 负持续）：按覆盖式脉冲 v←起点。
   4. 挂底盘的「否则 → floor = 0」只对**正向**生效；`scope=外面` / 轻档**不动**已有 floor
      （定稿字面会让一件工作烦把「他欠的那笔」瞬间清零）。
   5. 落盘条件在「floor 变 / 跨档」之外补上「主标签变 / hold 变」——它们是下一轮判定的输入，不写会丢。
"""
import json
import os
from datetime import datetime
from pathlib import Path

from xlib.common import BASE_DIR, log


# ============================================================
# 路径与参数（D17：参数集中成常量）
# ============================================================
MOOD_STATE_PATH = BASE_DIR / "memories" / "mood_state.json"

SCHEMA_V = 1

HALF_LIFE_H = 3.0            # 快曲线：脉冲半衰（实测双峰分布，隔夜必须降档）
FLOOR_HALF_LIFE_H = 168.0    # 慢曲线：底盘半衰 7d
FLOOR_MAX = 0.55             # 单次能挂到的底盘上限
FLOOR_CAP = 0.70             # 质变升级的封顶（D36）

START = {"轻": 0.45, "中": 0.70, "重": 0.95}     # 起点 = 事件重量
T_UP, A_UP = 1.00, 0.70                          # ① 未翻转：向上靠
FLIP = {"轻": (0.15, 0.80), "中": (0.40, 0.35), "重": (0.55, 0.25)}   # ② 翻转落点/速度

WEIGHTS = ("轻", "中", "重")
WEIGHT_DEFAULT = "中"        # D41：输出即显著
SCOPES = ("他", "外面")
SCOPE_DEFAULT = "他"         # D26：她的情绪绝大多数来自他

BANDS = ("平静", "轻", "中", "重")
B_UP_MID = 0.60              # 升：轻→中
B_UP_HEAVY = 0.85            # 升：中→重
B_DOWN_MID = 0.80            # 降：重→中
B_DOWN_LIGHT = 0.55          # 降：中→轻
B_CALM = 0.05                # 降：轻→平静（且 floor < 0.05）

DAMP_ROUNDS = 3              # 回弹阻尼：哄好后 3 轮内再判负向 → 起点按轻档
UPGRADE_EVERY = 3            # 质变升级：hold 每满 3 轮
UPGRADE_STEP = 0.10          # 每次 +0.10

# 23 词封闭表的效价分组（镜像 memory_network.py:63-66，只读镜像不反向依赖）
# 2026-10-24 方案 E：扩表 23 → 30。三处副本必须同步：
#   brain.MOOD_WHITELIST / STYLE_RULES 的 current_mood 行 / 本文件这两个集合。
#   memory_network.py 的镜像本期故意不动（并发窗口），代价＝新词拿不到情绪共振加分。
MOOD_POSITIVE = {"甜", "暖", "感动", "骄傲", "惊喜", "安心", "期待",
                 "心动", "害羞", "亲昵", "好笑",
                 "松快", "高兴", "消气了", "缓过来", "没事了"}
MOOD_NEGATIVE = {"无语", "委屈", "生气", "心疼", "难过", "想哭",
                 "紧张", "遗憾", "后悔", "想念", "吃醋", "糗",
                 "堵", "闷"}
MOOD_ALL = MOOD_POSITIVE | MOOD_NEGATIVE

# 结果态（"我从 X 变成 Y"）：极性仍按 pos，但**渲染层**不显示档位。
#   "消气了"描述的是转变，不是"此刻有多不气"；带「中」会被读成一种强度。
MOOD_RESULT = {"消气了", "缓过来", "没事了"}


def _pol(word) -> str:
    """单标签极性：'neg' / 'pos' / ''（认不出）"""
    w = str(word or "")
    if w in MOOD_NEGATIVE:
        return "neg"
    if w in MOOD_POSITIVE:
        return "pos"
    return ""


def polarity(word) -> str:
    """对外口径：单标签极性 'neg' / 'pos' / ''（state_frame 判「情绪指向」用）。"""
    return _pol(word)


# ============================================================
# 1) 落盘层
# ============================================================
def key_of(uid=None, group_id=None) -> str:
    """私聊 = uid（跨载体共享）；群聊 = uid|gid（D25）"""
    if group_id:
        return "%s|%s" % (uid, group_id)
    return str(uid)


def _load() -> dict:
    """读整份 mood_state.json。缺失/损坏 → {'enabled': True, 'people': {}}（默认开）。"""
    try:
        p = Path(MOOD_STATE_PATH)
        if p.exists():
            d = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                if not isinstance(d.get("people"), dict):
                    d["people"] = {}
                return d
    except Exception:
        log.warning("[mm] mood_state.json 读取失败，按空状态处理", exc_info=True)
    return {"enabled": True, "people": {}}


def _save(d: dict) -> bool:
    """原子写（tmp → os.replace）。失败只告警，绝不抛。"""
    try:
        p = Path(MOOD_STATE_PATH)
        p.parent.mkdir(parents=True, exist_ok=True)
        d["schema_v"] = SCHEMA_V
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1, sort_keys=True),
                       encoding="utf-8", newline="\n")
        os.replace(str(tmp), str(p))
        return True
    except Exception:
        log.warning("[mm] mood_state.json 写盘失败（不影响本轮）", exc_info=True)
        return False


def enabled() -> bool:
    """总开关：同文件里 {"enabled": true}。关掉 = 整个模块空转（回旧行为）。"""
    return bool(_load().get("enabled", True))


def _blank() -> dict:
    return {"mood": "", "tags": [], "scope": SCOPE_DEFAULT, "weight": WEIGHT_DEFAULT,
            "v": 0.0, "ts": "", "floor": 0.0, "floor_ts": "",
            "hold": 0, "warm_since": "", "warm_n": 0,
            "档": "平静", "mood_ts": "", "upg_day": ""}


def _iso(dt) -> str:
    return dt.isoformat(timespec="seconds") if isinstance(dt, datetime) else ""


def _parse(s):
    try:
        return datetime.fromisoformat(str(s)) if s else None
    except Exception:
        return None


# ============================================================
# 2) 纯函数：时间推进 + 档位滞回
# ============================================================
def _decayed(rec: dict, now: datetime) -> dict:
    """把状态衰减到 now（只算不写）。返回 {'v','floor','band'}。

    floor ← floor · 2^(−Δt_floor/168h)          （基准 = floor_ts）
    v     ← floor + (v − floor_at_ts) · 2^(−Δt/3h)（基准 = ts）
    """
    floor0 = float(rec.get("floor") or 0.0)
    v0 = float(rec.get("v") or 0.0)
    fts = _parse(rec.get("floor_ts")) or _parse(rec.get("ts"))
    ts = _parse(rec.get("ts"))
    floor = floor0
    if floor0 > 0 and fts:
        dtf = max(0.0, (now - fts).total_seconds() / 3600.0)
        floor = floor0 * (2.0 ** (-dtf / FLOOR_HALF_LIFE_H))
    v = v0
    if ts:
        dts = max(0.0, (now - ts).total_seconds() / 3600.0)
        excess = max(0.0, v0 - floor0)
        v = floor + excess * (2.0 ** (-dts / HALF_LIFE_H))
    v = max(v, floor) if v0 >= floor0 else v
    return {"v": max(0.0, min(1.0, v)), "floor": max(0.0, floor),
            "band": _band(max(v, 0.0), floor, rec.get("档"))}


def _band(v: float, floor: float, prev=None) -> str:
    """四态三边界 + 5 点滞回（相邻档防抖；跨两档以上按最终值直接定档）。

    ⚠️ 平静需要 floor < 0.05 —— floor 是连续衰减，永不为 0（只会变成 0.003）。
    """
    if not prev or prev not in BANDS:
        if v < B_CALM and floor < B_CALM:
            return "平静"
        if v < B_UP_MID:
            return "轻"
        if v < B_UP_HEAVY:
            return "中"
        return "重"
    cur = prev
    for _ in range(4):                      # 最多走 3 档，循环收敛
        if cur == "平静":
            if v >= B_CALM:
                cur = "轻"
                continue
        elif cur == "轻":
            if v >= B_UP_MID:
                cur = "中"
                continue
            if v < B_CALM and floor < B_CALM:
                cur = "平静"
                continue
        elif cur == "中":
            if v >= B_UP_HEAVY:
                cur = "重"
                continue
            if v < B_DOWN_LIGHT:
                cur = "轻"
                continue
        else:  # 重
            if v < B_DOWN_MID:
                cur = "中"
                continue
        break
    return cur


# ============================================================
# 3) 状态机：每轮一次
# ============================================================
def _diag(key, judged, ov, ofloor, nv, nfloor, band, hold, extra=""):
    """D45：判定值 / 旧状态 / 新状态 / 中间量，一行落齐。"""
    log.info("[mm] 判定=%s → 旧 v=%.2f floor=%.2f → 新 v=%.2f floor=%.2f 档=%s hold=%d%s",
             judged or "无", ov, ofloor, nv, nfloor, band, hold, extra)


def update(uid=None, group_id=None, moods=None, scope=None, weight=None,
           now=None, path=None) -> dict:
    """本轮更新律（顺序不可乱）。返回新状态副本；空转（开关关/无判定）时返回 None。

    moods  : 已过 T9 封闭表的标签列表（第一个 = 主标签）
    scope  : "他" / "外面"（越界 → 缺省"他"）
    weight : "轻" / "中" / "重"（越界 → 缺省"中"）
    now    : 测试注入用；生产不传
    path   : 测试注入用（沙箱副本）；生产不传
    """
    global MOOD_STATE_PATH
    _saved_path = MOOD_STATE_PATH
    if path is not None:
        MOOD_STATE_PATH = Path(path)
    try:
        return _update_inner(uid, group_id, moods, scope, weight, now)
    finally:
        MOOD_STATE_PATH = _saved_path


def _update_inner(uid, group_id, moods, scope, weight, now) -> dict:
    data = _load()
    if not data.get("enabled", True):
        return None
    now = now or datetime.now()
    key = key_of(uid, group_id)
    people = data.setdefault("people", {})
    old = people.get(key)
    rec = dict(_blank())
    if isinstance(old, dict):
        rec.update({k: v for k, v in old.items() if k in rec})

    # ---------- 1) 时间推进（只算不写） ----------
    dec = _decayed(rec, now)
    ov, ofloor = dec["v"], dec["floor"]

    # ---------- 2) 本轮无 mood / 越界 → 停（只衰减，不改任何字段、不写盘） ----------
    clean = [str(m) for m in (moods or []) if str(m) in MOOD_ALL]
    if not clean:
        _diag(key, "", ov, ofloor, ov, ofloor, dec["band"], int(rec.get("hold") or 0), " ［无判定·只衰减］")
        return None

    # ---------- 3) 有新判定 ----------
    lab = clean[0]
    pol = _pol(lab)
    w = weight if weight in WEIGHTS else WEIGHT_DEFAULT
    sc = scope if scope in SCOPES else SCOPE_DEFAULT

    # 上一轮极性：由存量主标签 + 是否已平静推出（平静 = 极性已清零，按"新起"处理）
    prev_band = rec.get("档") or "平静"
    prev_pol = _pol(rec.get("mood")) if rec.get("mood") else ""
    if dec["v"] < B_CALM and dec["floor"] < B_CALM:
        prev_pol = ""

    # 哄好后的第几轮（阻尼计轮，不看钟）
    warm_n = int(rec.get("warm_n") or 0)
    if rec.get("warm_since"):
        warm_n += 1

    # ⓪ 回弹阻尼：刚被哄好 3 轮内又判负向 → 起点强制按轻档
    start = START[w]
    damped = bool(pol == "neg" and rec.get("warm_since") and warm_n <= DAMP_ROUNDS)
    if damped:
        start = START["轻"]

    # 情形判定
    if pol == "neg":
        kind = "stay_neg" if prev_pol == "neg" else "fresh"
    elif pol == "pos":
        # 2026-10-24 修（实测 scene_mood_ab_off）：从平静/无记录起跳的正向必须走 fresh。
        #   原来一律 stay_pos ⇒ `FLIP.get(dec["band"], FLIP["轻"])` 在 band=="平静" 时
        #   回退成轻档 (0.15, 0.80)，把 weight=中 的起点 0.70 压成 0.12（差 5.8 倍）。
        if prev_pol == "neg":
            kind = "flip"
        elif not prev_pol:
            kind = "fresh"
        else:
            kind = "stay_pos"
    else:
        kind = "stay_pos" if prev_pol != "neg" else "fresh"

    # 底盘（同一个门：scope=他 且 weight≥中 且 负向）
    floor, floor_ts = dec["floor"], rec.get("floor_ts") or ""
    if pol == "neg" and sc == "他" and w in ("中", "重"):
        new_floor = min(FLOOR_MAX, start)
        if new_floor >= floor:                      # 只抬不降（升级才可能高于 0.55）
            floor, floor_ts = new_floor, _iso(now)
    elif pol == "pos":
        floor, floor_ts = 0.0, _iso(now)            # ② 立刻清，否则 floor 把 v 托住
    # else：负向但 scope=外面 / 轻档 → 不挂也不清（定稿字面的"否则→0"只对正向生效）

    # 目标 / 速度
    hold = int(rec.get("hold") or 0)
    warm_since = rec.get("warm_since") or ""
    if kind == "stay_neg":
        T, A = T_UP, A_UP
        hold += 1
        v = dec["v"] + (T - dec["v"]) * A
    elif kind == "fresh":
        v = start                                   # D3 覆盖式脉冲：不叠加
        hold = 1 if pol == "neg" else 0             # hold 只数"未闭合的负向"，正向不攒
    else:                                            # flip / stay_pos：按当前档位给 T/α
        T, A = FLIP.get(dec["band"], FLIP["轻"])
        v = dec["v"] + (T - dec["v"]) * A
        hold = 0
        if kind == "flip":
            warm_since, warm_n = _iso(now), 0       # 哄好了：换标签、清底盘、记时刻
    v = max(v, floor)

    # ③ 质变升级（气不是变多，是变坏）：hold≥3 且 3 的倍数 且 当日未升 且 scope=他 且 floor>0
    upg_day = rec.get("upg_day") or ""
    upgraded = False
    today = now.date().isoformat()
    if (kind == "stay_neg" and hold >= UPGRADE_EVERY and hold % UPGRADE_EVERY == 0
            and sc == "他" and floor > 0 and upg_day != today):
        floor = min(FLOOR_CAP, floor + UPGRADE_STEP)
        floor_ts = _iso(now)                        # 升级 = 重新设定，衰减重新起算（D49）
        upg_day = today
        upgraded = True
        v = max(v, floor)

    band = _band(v, floor, prev_band)

    # mood_ts：只在「主标签变 或 档位跨档」时更新（不是每轮，否则时间曲线失效）
    mood_ts = rec.get("mood_ts") or ""
    if lab != (rec.get("mood") or "") or band != prev_band or not mood_ts:
        mood_ts = _iso(now)

    new = {"mood": lab, "tags": clean[1:], "scope": sc, "weight": w,
           "v": round(v, 6), "ts": _iso(now),
           "floor": round(floor, 6), "floor_ts": floor_ts,
           "hold": hold, "warm_since": warm_since, "warm_n": warm_n,
           "档": band, "mood_ts": mood_ts, "upg_day": upg_day}
    people[key] = new

    # 写盘条件：**有有效判定就写，无判定一个字都不写**。
    #   ⚠️ 与定稿字面（"floor 变或跨档才写"）不同 —— 实测：v/ts/hold/主标签 都是下一轮的输入，
    #   按字面条件写会让 v 冻结（本轮源码自我测试 4c 第一版就是因此红的：连跑 4 轮 v 卡在 0.64）。
    #   无判定轮（下面第 2 步就 return 了）永远不写，这才是"不是每轮"的真实边界。
    changed = (old is None
               or abs(float(rec.get("v") or 0.0) - v) > 1e-9
               or abs(float(rec.get("floor") or 0.0) - floor) > 1e-9
               or (old.get("档") or "") != band
               or (old.get("mood") or "") != lab
               or int(old.get("hold") or 0) != hold
               or (old.get("ts") or "") != new["ts"])
    if changed:
        _save(data)

    _diag(key, "%s/%s/%s" % (lab, w, sc), ov, ofloor, v, floor, band, hold,
          (" ［升级+%.2f］" % UPGRADE_STEP if upgraded else "")
          + (" ［阻尼→轻］" if damped else "")
          + (" ［%s］" % {"fresh": "新起", "stay_neg": "未翻转", "flip": "翻转", "stay_pos": "延续"}[kind]))
    return new


# ============================================================
# 4) 只读视图（给渲染用，衰减到 now，不写盘）
# ============================================================
def view(uid=None, group_id=None, now=None, path=None) -> dict:
    """当前可见情绪。开关关 / 无记录 / 无主标签 → None（调用方回旧行为）。"""
    global MOOD_STATE_PATH
    _saved_path = MOOD_STATE_PATH
    if path is not None:
        MOOD_STATE_PATH = Path(path)
    try:
        data = _load()
        if not data.get("enabled", True):
            return None
        rec = (data.get("people") or {}).get(key_of(uid, group_id))
        if not isinstance(rec, dict) or not rec.get("mood"):
            return None
        now = now or datetime.now()
        dec = _decayed(rec, now)
        mts = _parse(rec.get("mood_ts")) or _parse(rec.get("ts"))
        age_h = max(0.0, (now - mts).total_seconds() / 3600.0) if mts else None
        return {"mood": rec.get("mood") or "", "tags": list(rec.get("tags") or []),
                "scope": rec.get("scope") or SCOPE_DEFAULT,
                "weight": rec.get("weight") or WEIGHT_DEFAULT,
                "v": dec["v"], "floor": dec["floor"], "band": dec["band"],
                "hold": int(rec.get("hold") or 0), "age_h": age_h,
                "mood_ts": rec.get("mood_ts") or "", "ts": rec.get("ts") or ""}
    except Exception:
        log.warning("[mm] view 异常，按无情绪处理", exc_info=True)
        return None
    finally:
        MOOD_STATE_PATH = _saved_path


def reset(uid=None, group_id=None, path=None) -> bool:
    """清掉某联系人的状态（测试/人工回退用；生产不该调）。"""
    global MOOD_STATE_PATH
    _saved_path = MOOD_STATE_PATH
    if path is not None:
        MOOD_STATE_PATH = Path(path)
    try:
        data = _load()
        data.setdefault("people", {}).pop(key_of(uid, group_id), None)
        return _save(data)
    finally:
        MOOD_STATE_PATH = _saved_path


# ============================================================
# 5) 自测（A1 验收：5.2 / 5.3 全部分支）
# ============================================================
if __name__ == "__main__":
    import sys
    import tempfile
    from datetime import timedelta

    _tmp = Path(tempfile.mkdtemp(prefix="mood_self_"))
    _P = _tmp / "mood_state.json"
    P = F = 0

    def ck(name, cond, extra=""):
        global P, F
        if cond:
            P += 1
            print("[PASS] %s" % name)
        else:
            F += 1
            print("[FAIL] %s   %s" % (name, extra))

    def fresh(rec=None, enabled=True):
        _P.write_text(json.dumps({"enabled": enabled, "people": {"u": rec or {}}},
                                 ensure_ascii=False), encoding="utf-8")

    def t(minutes=0.0):
        return datetime(2026, 10, 24, 12, 0, 0) + timedelta(minutes=minutes)

    def upd(moods, scope="他", weight="中", minutes=0.0):
        return update("u", None, moods, scope=scope, weight=weight, now=t(minutes), path=_P)

    # 1) 衰减曲线（起点中 .70 / floor .55 稳态后，与定稿 §5 曲线表逐点比）
    fresh({"mood": "委屈", "scope": "他", "weight": "中", "v": 1.0, "ts": _iso(t()),
           "floor": 0.55, "floor_ts": _iso(t()), "hold": 1, "档": "重"})
    curve = {0: 1.00, 1: 0.91, 3: 0.78, 6: 0.65, 12: 0.55, 72: 0.41, 168: 0.28}
    ok = True
    for h, want in curve.items():
        got = view("u", None, now=t(h * 60), path=_P)["v"]
        if abs(got - want) > 0.02:
            ok = False
            print("   [曲线] %3dh 实测 %.3f vs 定稿 %.2f" % (h, got, want))
    ck("1 v(t) 与定稿曲线表一致(±0.02)", ok)
    # 交办单额外点的 2h / 24h：定稿表无此行，按公式手算值断言（floor 也在衰，别漏）
    ck("1b 2h=0.829", abs(view("u", None, now=t(120), path=_P)["v"] - 0.8290) < 0.002,
       view("u", None, now=t(120), path=_P)["v"])
    ck("1c 24h=0.500", abs(view("u", None, now=t(1440), path=_P)["v"] - 0.4999) < 0.002,
       view("u", None, now=t(1440), path=_P)["v"])

    # 2) 档位滞回四点
    ck("2a 0.58 不升档", _band(0.58, 0.0, "轻") == "轻")
    ck("2b 0.61 升档", _band(0.61, 0.0, "轻") == "中")
    ck("2c 0.57 不降档", _band(0.57, 0.0, "中") == "中")
    ck("2d 0.54 降档", _band(0.54, 0.0, "中") == "轻")
    ck("2e 跨两档按最终值", _band(0.92, 0.0, "轻") == "重", _band(0.92, 0.0, "轻"))

    # 3) 轻档起点 0.45 → 翻转 → 连跑 3 轮 → ≈0.15
    fresh({"mood": "委屈", "scope": "他", "weight": "轻", "v": 0.45, "ts": _iso(t()),
           "floor": 0.0, "floor_ts": _iso(t()), "hold": 2, "档": "轻"})
    r = upd(["暖"], minutes=0)
    vals = [r["v"]]
    for i in (1, 2):
        r = upd(["暖"], minutes=i * 0.5)
        vals.append(r["v"])
    ck("3 轻档翻转 3 轮落在 0.15 附近", abs(vals[-1] - 0.15) < 0.03 and r["mood"] == "暖", vals)

    # 4) 重档 0.95 → 翻转 → 连跑 5 轮 → ≈0.55 后收向 0.15（档位逐轮重算）
    fresh({"mood": "生气", "scope": "他", "weight": "重", "v": 0.95, "ts": _iso(t()),
           "floor": 0.55, "floor_ts": _iso(t()), "hold": 4, "档": "重"})
    r = upd(["暖"], minutes=0)
    ck("4a 重档翻转后第一轮 0.85", abs(r["v"] - 0.85) < 0.01, r["v"])
    ck("4b 翻转立刻清 floor 且换标签", r["floor"] == 0 and r["mood"] == "暖", r)
    for i in range(1, 5):
        r = upd(["暖"], minutes=i * 0.5)
    ck("4c 重档翻转 5 轮后 ≤0.60", r["v"] <= 0.60, r["v"])

    # 5) 底盘 = min(0.55, 起点)；轻档不挂（同一个门 weight≥中）
    fresh({"mood": "", "v": 0, "ts": _iso(t())})
    r = upd(["委屈"], weight="轻", minutes=0)
    ck("5a 轻档不挂底盘", r["floor"] == 0.0, r["floor"])
    fresh({"mood": "", "v": 0, "ts": _iso(t())})
    r = upd(["委屈"], weight="中", minutes=0)
    ck("5b 中档挂 0.55", abs(r["floor"] - 0.55) < 1e-9, r["floor"])
    fresh({"mood": "", "v": 0, "ts": _iso(t())})
    r = upd(["委屈"], weight="重", minutes=0)
    ck("5c 重档封到 0.55", abs(r["floor"] - 0.55) < 1e-9, r["floor"])
    fresh({"mood": "", "v": 0, "ts": _iso(t())})
    r = upd(["委屈"], scope="外面", weight="重", minutes=0)
    ck("5d scope=外面 不挂", r["floor"] == 0.0, r["floor"])

    # 6) 升级：hold 到 3 → +0.10 且 floor_ts 刷新；同日第二次不升
    fresh({"mood": "委屈", "scope": "他", "weight": "中", "v": 0.9, "ts": _iso(t()),
           "floor": 0.55, "floor_ts": _iso(t()), "hold": 2, "档": "重"})
    r = upd(["委屈"], minutes=0)
    ck("6a hold=3 升级到 0.65", r["hold"] == 3 and abs(r["floor"] - 0.65) < 1e-9, r)
    ck("6b 升级刷新 floor_ts", r["floor_ts"] == _iso(t()), r["floor_ts"])
    for i in range(1, 4):
        r = upd(["委屈"], minutes=i * 5)
    ck("6c 同日第二次不升（hold=6 仍 ≈0.65，只被 7d 慢衰吃掉一点）",
       r["hold"] == 6 and 0.63 < r["floor"] < 0.66, (r["hold"], r["floor"]))

    # 7) 升级的 scope 门：外面连跑 10 轮 → floor 保持 0
    fresh({"mood": "", "v": 0, "ts": _iso(t())})
    r = None
    for i in range(10):
        r = upd(["难过"], scope="外面", weight="重", minutes=i)
    ck("7 scope=外面 连跑 10 轮 floor 恒 0", r["floor"] == 0.0, r["floor"])

    # 8) 平静：floor=0.003 且 v=0.02
    ck("8 平静判定", _band(0.02, 0.003, "轻") == "平静")
    ck("8b floor≥0.05 不给平静", _band(0.02, 0.06, "轻") == "轻")

    # 9) 回弹阻尼：warm_since 刚设 → 下一轮负向 → 起点必须 0.45（哪怕模型给"重"）
    fresh({"mood": "暖", "scope": "他", "weight": "轻", "v": 0.15, "ts": _iso(t()),
           "floor": 0.0, "floor_ts": _iso(t()), "hold": 0, "档": "轻",
           "warm_since": _iso(t()), "warm_n": 0})
    r = upd(["生气"], weight="重", minutes=1)
    ck("9 阻尼把重档起点压到 0.45（覆盖式，不向上靠）",
       abs(r["v"] - 0.45) < 1e-9 and abs(r["floor"] - 0.45) < 1e-9, r)
    # 阳性对照：把 warm_since 抹掉 → 同输入必须变成 0.70 / 0.55
    fresh({"mood": "暖", "scope": "他", "weight": "轻", "v": 0.15, "ts": _iso(t()),
           "floor": 0.0, "floor_ts": _iso(t()), "hold": 0, "档": "轻"})
    r = upd(["生气"], weight="重", minutes=1)
    ck("9b 无 warm_since 时按重档 0.95 起", abs(r["v"] - 0.95) < 1e-9, r["v"])

    # 10) 落盘：无判定轮 0 写；有判定轮必写（v 是状态）；开关关即空转
    fresh({"mood": "委屈", "scope": "他", "weight": "中", "v": 0.9, "ts": _iso(t()),
           "floor": 0.55, "floor_ts": _iso(t()), "hold": 1, "档": "重"})
    _n = [0]
    _real_save = _save

    def _counting(d):
        _n[0] += 1
        return _real_save(d)

    globals()["_save"] = _counting
    before = _P.read_bytes()
    for i in range(5):
        upd([], minutes=i + 1)
    ck("10a 无判定 5 轮 0 次写盘（字节未变）", _n[0] == 0 and _P.read_bytes() == before, _n[0])
    for i in range(3):
        upd(["委屈"], weight="中", minutes=10 + i)
    ck("10b 有判定 3 轮写 3 次（v/ts/hold 都是下一轮输入）", _n[0] == 3, _n[0])
    fresh({"mood": "", "v": 0, "ts": _iso(t())}, enabled=False)
    _n[0] = 0
    before = _P.read_bytes()
    r = upd(["委屈"], weight="重", minutes=0)
    ck("10c enabled=false 空转且不写盘", r is None and _n[0] == 0 and _P.read_bytes() == before)
    ck("10d enabled=false 时 view 返回 None", view("u", None, now=t(), path=_P) is None)
    globals()["_save"] = _real_save

    import shutil
    shutil.rmtree(_tmp, ignore_errors=True)
    print("\n===== 自测：%d PASS / %d FAIL =====" % (P, F))
    sys.exit(0 if F == 0 else 1)
