# -*- coding: utf-8 -*-
"""state_frame —— 状态帧：每轮注入的权威自我状态，防场景/时间线漂移。

2026-10-18 从 `brain.py` 拆出（brain 拆分 · 批次 3）。

包含三层：
  1) 存取层：`_sf_path` / `_read_sf` / `load_state_frame` / `save_state_frame`（含帧档 append 日志）
  2) 判定层：`_SF_*` 常量 + `_sf_*` 系列（维度键归一、「持续未变」tick、最近提过窗）
  3) 组装层：`state_frame_note`（拼注入文本）+ `apply_state_update`（模型 state 落帧）

2026-10-24 情绪机制一期（`mood_state.py`）：心情行改为**判定生成**的
「主标签（档·时长）」，`state.心情` 仍存仍参与防漂移但不再上屏；
6h / 20h 两档心情时效提示已删，换一句不带时间的常驻软化纪律（定稿 §7 / D20）。

⛔ 不含：天气（`get_weather_note`）、时间线占位替换（`time_values`）、日历 ——
   那些留在 brain，属于「环境注记」侧，与本模块只共享「帧」这一个数据源。

⚠️ brain.py 用 `from state_frame import ...` 重新导出，测试靠 `brain.xxx = fake` 打桩。
"""
import json
import re
from datetime import datetime, timedelta
from pathlib import Path

from xlib.common import BASE_DIR, anchor_rel_time, log
from xlib.text_split import sim_ratio
from xlib.instance_lexicon import load_lexicon

_LEX = load_lexicon()


STATE_FRAME_DIR = BASE_DIR / "memories"

STATE_FRAME_FILE = STATE_FRAME_DIR / "state_frame.json"

# 2026-12-21：配角机制已砍 ——「在场的人」不再是状态帧维度；
#   下面这几个是旧帧里可能残留的键，读帧时直接剥掉（不再注入、不再落盘）。
_SF_LEGACY_SIDE_KEYS = ("在场的人", "配角动态", "在场配角")

STATE_FRAME_DIMS = ("位置", "正在做", "心情", "进行中约定", "关系阶段")

SELF_DIMS = ("位置", "正在做", "心情")

def _sf_path(uid=None, group_id=None) -> Path:
    """状态帧文件路径: 有 uid/group_id → 专属帧; 无 → 默认帧"""
    if group_id:
        return STATE_FRAME_DIR / f"state_frame_group_{group_id}.json"
    if uid is not None:
        return STATE_FRAME_DIR / f"state_frame_{uid}.json"
    return STATE_FRAME_FILE

def _read_sf(path: Path) -> dict:
    try:
        if path.exists():
            f = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(f, dict) and isinstance(f.get("frame"), dict):
                frame = f["frame"]
                for _k in _SF_LEGACY_SIDE_KEYS:
                    frame.pop(_k, None)
                return frame
    except Exception:
        log.warning("[_read_sf] 静默异常（原 except: pass）", exc_info=True)
    return {}

def load_state_frame(uid=None, group_id=None) -> dict:
    """当前对话对象的权威帧：专属帧存在用专属，否则回退默认帧（自我状态，不泄漏关系维度）"""
    p = _sf_path(uid, group_id)
    if p != STATE_FRAME_FILE and p.exists():
        return _read_sf(p)
    return _read_sf(STATE_FRAME_FILE)


def state_frame_age_hours(uid=None, group_id=None, now=None):
    """状态帧距最后同步多少小时；文件缺失/时间戳非法返回 None。

    2026-12-05：生活刷新也要用这个时效判断——不能拿两天前的“在家/书桌边”
    去硬管补写的过去段。与 state_frame_note 的 4h 过期口径共用。
    """
    p = _sf_path(uid, group_id)
    try:
        if not p.exists():
            return None
        obj = json.loads(p.read_text(encoding="utf-8"))
        ts = str((obj or {}).get("updated_at") or "")
        if not ts:
            return None
        dt = datetime.fromisoformat(ts)
        return ((now or datetime.now()) - dt).total_seconds() / 3600.0
    except Exception:
        return None

def save_state_frame(frame: dict, uid=None, group_id=None, mood_ts=None):
    """保存状态帧。mood_ts=心情最后一次变更的时间（用于情绪时效判断）；
    不传则保留文件中已有的 mood_ts——避免"位置/正在做"等无关维度的保存刷新心情计时。"""
    try:
        p = _sf_path(uid, group_id)
        p.parent.mkdir(parents=True, exist_ok=True)
        # 2026-10-02 锚定：状态帧文本字段（维度/进行中约定）落盘前换算相对时间词。
        # 幂等：已含 M/D 的不再变。
        _bd = datetime.now().date()
        frame = {k: ([anchor_rel_time(x, _bd) for x in v] if isinstance(v, list)
                     else anchor_rel_time(v, _bd) if isinstance(v, str) else v)
                 for k, v in (frame or {}).items()
                 if k not in _SF_LEGACY_SIDE_KEYS}
        old_mood, prev_frame, _old_obj = "", {}, {}
        try:
            if p.exists():
                _o = json.loads(p.read_text(encoding="utf-8")) or {}
                _old_obj = _o
                old_mood = _o.get("mood_ts", "") or ""
                # 上一轮的 frame 存进顶层 prev：给 state_frame_note 判「哪些维度自上轮起没变」（2026-09-28 选 A）
                prev_frame = _o.get("frame") if isinstance(_o.get("frame"), dict) else {}
        except Exception:
            old_mood, prev_frame = "", {}
        # 兼容旧帧：无 mood_ts 且当前有心情 → 用旧 updated_at 兜底起算（近似心情记录时间），再退 now
        if not mood_ts and not old_mood and frame.get("心情"):
            try:
                old_obj = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
                old_mood = old_obj.get("updated_at", "") or datetime.now().isoformat(timespec="seconds")
            except Exception:
                old_mood = datetime.now().isoformat(timespec="seconds")
        obj = {"updated_at": datetime.now().isoformat(timespec="seconds"),
               "mood_ts": mood_ts or old_mood,
               "prev": prev_frame,
               "chg": _sf_chg_tick(frame, _old_obj.get("chg")),
               "parse_miss": 0,      # 2026-12-04：成功写入即清零（连续 miss 的计数见 mark_state_miss）
               "frame": frame}
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(p)
        # 帧档（2026-10-04，时效层交办单 A3）：append-only 构建输入，只记帧、不回灌。
        # 注意：此处记的是【已被 anchor_rel_time 锚定过】的 frame（与帧文件内容一致），不是模型原始输出。
        # 它只是运行日志/构建输入，不是记忆层，不替换任何现有文件。
        try:
            with open(STATE_FRAME_DIR / "state_frame_log.jsonl", "a", encoding="utf-8", newline="\n") as _lf:
                _lf.write(json.dumps({"schema_v": 1,
                                      "ts": datetime.now().isoformat(timespec="seconds"),
                                      "uid": (str(uid) if uid is not None else ""),
                                      "frame": frame, "src": "state_frame"}, ensure_ascii=False) + "\n")
        except Exception:
            log.warning("[save_state_frame] 静默异常（原 except: pass）", exc_info=True)
    except Exception as e:
        log.warning(f"[状态帧] 保存失败: {e}")

def mark_state_miss(uid=None, group_id=None) -> int:
    """2026-12-04：模型 raw 里**明明有 state**、但解析/抢救都没拿到 → 记一次 miss（不动 frame）。
    用途：连续 miss 说明"帧一直没被同步"，state_frame_note 会据此把「权威帧」降级为
    「可能已过期」——治"帧悄悄冻结、8 小时后才发现"（见 state_frame_note 的 4h 注释）。
    成功写入帧（save_state_frame）会把计数清零。返回累计 miss 次数。"""
    try:
        p = _sf_path(uid, group_id)
        obj = {}
        if p.exists():
            try:
                obj = json.loads(p.read_text(encoding="utf-8")) or {}
            except Exception:
                obj = {}
        if not isinstance(obj, dict):
            obj = {}
        obj["parse_miss"] = int(obj.get("parse_miss") or 0) + 1
        obj.setdefault("updated_at", "")
        obj.setdefault("frame", {})
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(p)
        return obj["parse_miss"]
    except Exception as e:
        log.warning(f"[状态帧] miss 记账失败: {e}")
        return 0


def apply_state_update(frame: dict, upd: dict, uid=None, group_id=None) -> dict:
    """模型 state 字段 → 更新帧。实时维度(位置/正在做/心情/关系阶段)直接覆盖;
    进行中约定: "完成:xxx"/"结束:xxx" 移除, 其余文本自动加入(去重, 上限5条)。
    带 uid/group_id 时写联系人专属帧(懒创建), 不带写默认帧(仅自我维度)。"""
    if not isinstance(upd, dict) or not isinstance(frame, dict):
        return frame
    # 写入目标: 专属帧 vs 默认帧。默认帧只收自我维度，关系维度一律进专属帧
    target_uid, target_gid = uid, group_id
    if uid is None and group_id is None:
        upd = {k: v for k, v in upd.items() if k in SELF_DIMS}
    changed = False
    mood_changed = False
    for k, v in upd.items():
        if k not in STATE_FRAME_DIMS:
            continue
        if k == "进行中约定":
            items = [x for x in (frame.get(k) or []) if isinstance(x, str)]
            sv = str(v).strip()
            if not sv:
                continue
            if sv.startswith("完成:") or sv.startswith("结束:"):
                kw = sv.split(":", 1)[1].strip()
                items = [x for x in items if kw not in x]
            else:
                if not any(sim_ratio(x, sv) > 0.8 for x in items):
                    items.append(sv[:60])
            frame[k] = items[-5:]
        else:
            sv = str(v).strip()[:60]
            if not sv:
                continue
            if frame.get(k) != sv:
                frame[k] = sv
                if k == "心情":
                    mood_changed = True  # 心情真正变化 → 更新时效计时
        changed = True
    if changed:
        save_state_frame(frame, target_uid, target_gid,
                         mood_ts=datetime.now().isoformat(timespec="seconds") if mood_changed else None)
    return frame

# 活动表已外置（开源解耦 W4）：instance_lexicon.json → sf_act_table（有序=互斥优先级）。
_SF_ACT_TABLE = tuple((r[0], r[1]) for r in (_LEX.get("sf_act_table") or [
    ["睡觉躺着", "睡|醒|床|眯|被窝|躺|赖|翻身"],
    ["洗漱", "洗漱|洗澡|吹头|头发没干"],
    ["吃饭", "吃|饭|汤|碗|菜|食堂|厨房|结账|洗碗|端菜"],
    ["学习", "课|教室|笔记|作业|实验|报告|背|书本|开学"],
    ["家务", "收拾|打扫|晾|晒衣|晒被|挂|叠|柜|换季"],
    ["在途", "路上|走|散步|上楼|下楼|楼道|出门|回家|送|目送|门口|玄关|换鞋|回屋|避雨|接到|等他"],
    ["户外", "山|河|公园|亭|露营|钓|捞|星|瀑"],
    ["歇着", "沙发|坐|歇|发呆|晒太阳|看天|站着|听|消息|聊天|斗嘴|商量|陪|手机"],
]))

_SF_POS_TABLE = (
    ("阳台", "阳台"), ("书房", "书房|书桌"), ("卧室", "卧室|床边|床头"), ("厨房", "厨房"),
    ("客厅", "客厅|沙发"), ("楼道", "楼道|楼梯|玄关|门口|楼上|楼下"), ("店里", "馆子|店"),
    ("食堂教室", "食堂|教室|学校"), ("河边公园", "河|公园|亭|湖"), ("山上野外", "山|瀑|露营"),
    ("路上", "路上|途中"), ("家", "家|屋里|屋内"),
)

_SF_MARK_UNCH = "（自上轮起未变——别再提了）"

_SF_MARK_REPEAT = "（这状态最近提过了——别再重报）"

_SF_WINDOW_H = 12.0

_SF_HOLD_MIN = 90.0

_SF_RECENT_MAX = 40

def _sf_flat(v) -> str:
    """归一化：去空白/标点（治"只差标点就算变了"）"""
    return re.sub(r"[\s，。、；：！？…·—\-~～（）()\[\]【】/]+", "", str(v or ""))

def _sf_act_key(txt) -> str:
    t = str(txt or "")
    for name, pat in _SF_ACT_TABLE:
        if re.search(pat, t):
            return name
    return "其他"

def _sf_pos_key(txt) -> str:
    t = str(txt or "")
    for name, pat in _SF_POS_TABLE:
        if re.search(pat, t):
            return name
    return "其他"

def _sf_key(frame) -> tuple:
    """(活动类目, 位置类目)；两者都落不进表 ⇒ ("其他","其他") = 无信号"""
    f = frame if isinstance(frame, dict) else {}
    return (_sf_act_key(f.get("正在做")), _sf_pos_key(f.get("位置")))

def _sf_key_weak(key) -> bool:
    return not key or key == ("其他", "其他")

def _sf_key_seen(chg: dict, key) -> bool:
    """该键在最近 _SF_WINDOW_H 小时内出现过（治"值来回摆动"：阳台→书房→阳台）"""
    if not isinstance(chg, dict) or _sf_key_weak(key):
        return False
    cut = datetime.now() - timedelta(hours=_SF_WINDOW_H)
    for it in (chg.get("recent") or []):
        try:
            if tuple(it.get("k") or ()) == tuple(key) and datetime.fromisoformat(it.get("ts")) >= cut:
                return True
        except Exception:
            continue
    return False

def _sf_hold_min(chg: dict) -> float:
    """当前键已持续多少分钟（治"值合法地没变却反复报"）"""
    if not isinstance(chg, dict) or not chg.get("first_seen"):
        return 0.0
    try:
        return (datetime.now() - datetime.fromisoformat(chg["first_seen"])).total_seconds() / 60.0
    except Exception:
        return 0.0

def _sf_chg_tick(frame, chg, now_iso=None):
    """维护 chg = {key, first_seen, recent[...]}：键变了就重置 first_seen，永远往 recent 记一笔"""
    now_iso = now_iso or datetime.now().isoformat(timespec="seconds")
    chg = chg if isinstance(chg, dict) else {}
    key = _sf_key(frame)
    if tuple(chg.get("key") or ()) != tuple(key):
        chg = {"key": key, "first_seen": now_iso, "recent": chg.get("recent") or []}
    rec = [x for x in (chg.get("recent") or []) if isinstance(x, dict) and x.get("k") and x.get("ts")]
    if not _sf_key_weak(key):
        rec.append({"k": key, "ts": now_iso})
    cut = datetime.now() - timedelta(hours=_SF_WINDOW_H)
    kept = []
    for x in rec:
        try:
            if datetime.fromisoformat(x["ts"]) >= cut:
                kept.append(x)
        except Exception:
            continue
    chg["recent"] = kept[-_SF_RECENT_MAX:]
    return chg

def state_frame_note(frame: dict, uid=None, group_id=None, mood_view=None) -> str:
    """状态帧 → 每轮注入文本(与 env_note 同性质, 拼在当前 user 消息前)。
    uid/group_id 用于定位帧文件读 updated_at（整体时效判断）。

    2026-10-24 情绪机制一期：心情行改为**判定生成**的「主标签（档·时长）」，
    由 `mood_state.view()` 提供；`state.心情` 仍存、仍参与防无声漂移，但**不再上屏**（定稿 §7 法甲）。
    mood_view 不传且给了 uid ⇒ 自己取（proactive 等旁路调用点同样吃新口径，一个真源）。
    开关关 / 无记录 ⇒ 回落裸标签（旧行为）。"""
    if not frame:
        return ""
    if mood_view is None and uid is not None:
        try:
            from mood_state import view as _mood_view
            mood_view = _mood_view(uid, group_id)
        except Exception:
            log.warning("[state_frame_note] 情绪状态读取失败，回落裸标签", exc_info=True)
            mood_view = None
    pos = frame.get("位置") or "?"
    doing = frame.get("正在做") or "?"
    mood = frame.get("心情") or "?"
    agrees = [x for x in (frame.get("进行中约定") or []) if isinstance(x, str)]
    rel = frame.get("关系阶段") or ""
    # ⭐「自上轮起未变」逐维度标注（2026-09-28 选 A）：
    #   治"同一个事实一轮说一遍"——帧里没变化的字段会一直躺着被每轮注入，
    #   光靠 head 里那句总则挡不住（实测：加了总则后从"头发还没干"变成"裙子白晾"，照旧 4 遍）。
    #   只给【正在做/位置】这两个"会被复述"的维度做；心情不加（心情本来就该表达）。
    _prev, _chg, _miss = {}, {}, 0
    try:
        _pp = _sf_path(uid, group_id)
        if _pp.exists():
            _obj = json.loads(_pp.read_text(encoding="utf-8")) or {}
            _prev = _obj.get("prev") or {}
            _chg = _obj.get("chg") if isinstance(_obj.get("chg"), dict) else {}
            _miss = int(_obj.get("parse_miss") or 0)
    except Exception:
        _prev, _chg, _miss = {}, {}, 0
    # 变化维度 v1（判据可靠化）：结构化键 = 活动类目 × 位置类目
    _cur_key = _sf_key(frame)
    _prev_key = _sf_key(_prev) if _prev else ()
    _key_same = bool(_prev) and not _sf_key_weak(_cur_key) and _cur_key == _prev_key

    def _unch(dim):
        """该维度自上轮起没变 ⇒ 贴一句"别再提"（首次运行无 prev，一律不加）"""
        if not _prev or dim not in _prev:
            return ""
        if _sf_flat(_prev.get(dim)) != _sf_flat(frame.get(dim)):
            return ""
        return _SF_MARK_UNCH

    def _mk_doing():
        """正在做：字面同 / 结构化键同 ⇒ "别再提"；键近 12h 出现过 或 已持续≥90 分 ⇒ "最近提过了"。
        （首次无 prev ⇒ 一律不标，安全降级；键落不进表 ⇒ 不标，防误判）"""
        if not _prev:
            return ""
        if _unch("正在做"):
            return ""      # 值已省略成「（同上）」，不必再贴"别再提"（2026-10-06）
        if _key_same:
            return _SF_MARK_UNCH
        if _sf_key_seen(_chg, _cur_key):
            return _SF_MARK_REPEAT
        if tuple(_chg.get("key") or ()) == tuple(_cur_key) and _sf_hold_min(_chg) >= _SF_HOLD_MIN:
            return _SF_MARK_REPEAT
        return ""

    # 2026-10-06 回滚：原 _mk_hold() 在这里给「正在做」贴「（刚变/已持续X）」——但它按
    #   "活动类目键"计时，值文本变了（"在家吃早饭" → "在家吃早饭，他刚过来"）仍显示
    #   "已持续2小时50分钟" ⇒ 输出假事实；且让该行更像能顺口复述的台词，诱发了一次
    #   系统行外发（真故障见 _SYS_LEAK_RE 注释）。收益未验证、风险已现 ⇒ 撤掉。
    #   （_sf_hold_min 保留：_mk_doing 的"≥90 分最近提过了"标记还在用它）
    def _val(dim, text):
        """该维度自上轮起**原文未变** ⇒ 只写「（同上）」，不再把那句话贴出来。
        2026-10-06：治"素材常驻被复读"——实测帧里「最近话题：他10/6夜里过来睡，10/7四点半走」
        被每轮注入，她就每轮复述一遍（"四点半"成了甩不开的后缀）。只省原文相同的
        （值变了但类目键相同仍然照常给出，那是新信息、不是重复）。"""
        return "（同上）" if _unch(dim) else text

    line1 = (f"位置：{pos}｜正在做：{doing}")
    # 2026-12-05：约定不再逐条念（约定.md 已停注入，条目迁进记忆网络，靠召回自然想起），
    #   这里只给数量，避免"报清单"的机械感。
    if agrees:
        line2 = ""
    else:
        line2 = ""

    # 帧文件时间戳（2026-09-20：提到函数级，整体时效与心情时效共用，避免重复读文件）
    # 2026-09-09 修正：整体时效用 updated_at（帧最后同步时间）、心情时效用 mood_ts（心情最后变更时间），
    # 两者不可混用——否则"心情没变但帧常更新"时整体时效误报过期。
    # 2026-10-24 情绪机制一期：心情时效不再读帧的 mood_ts（两档提示已删），
    #   时长改由 mood_state 的 mood_ts 算（判定独占）；帧的 mood_ts 仍照写，只是不再参与注入。
    hours_old = state_frame_age_hours(uid, group_id)

    # 整体时效（2026-09-20 新增）：状态帧靠模型输出里的 state 字段更新，而 state 曾标"可选"，
    # 模型长期不带就让帧无限期停在旧场景（实测：停 8 小时后仍是"被他抱着"，切回线上后
    # 她照旧说"坐下说""松开一下"）。过期时不再宣称绝对权威。
    stale_tip = ""
    if hours_old is not None and hours_old >= 4:
        stale_tip = ("（注：这条状态帧已 {} 未同步，可能停在旧场景 —— 若它与最近几轮对话不符，"
                     "以最近的对话为准，并在本轮顺手用 state 字段校正。）").format(_fmt_hours(hours_old))

    head = "[当前状态帧]"
    note = f"{head}\n{line1}\n"
    if stale_tip:
        note += stale_tip + "\n"
    # 2026-12-07：解析失败记账的语义降级（12-04 加的，后续改动把它读进来却没用 ——
    #   探针 ③ 抓到 `_miss` 在 349 行读出后全函数无人使用）。
    #   条件与 4h 时效互补：4h 内连续失败 ≥2 轮也该自我怀疑，否则她照旧按旧场景演。
    elif _miss >= 2:
        note += (f"（注：连续 {_miss} 轮没能更新状态帧（解析失败），这段可能停在上一个场景 —— "
                 f"以最近几轮对话为准，并在本轮顺手用 state 字段校正。）\n")
    for _h in _mood_hints(mood_view):
        note += _h + "\n"
    return note


def _fmt_age(h) -> str:
    """情绪持续时长（用 mood_state 的 mood_ts 算，不是 ts）：刚刚 / x 分钟前 / x 小时前 / x 天前"""
    if h is None:
        return ""
    try:
        h = float(h)
    except Exception:
        return ""
    if h * 60 < 2:
        return "刚刚"
    if h < 1:
        return f"{int(h * 60)} 分钟前"
    if h < 24:
        return f"{int(h)} 小时前"
    return f"{int(h // 24)} 天前"


def _render_mood(raw, mv) -> str:
    """心情行：判定生成「主标签（档·时长）」。无情绪状态 → 回落裸标签（旧行为）。

    ⚠️ 时长用 mood_ts（情绪持续时长）；衰减用 ts（脉冲新鲜度）。混用会显示"刚刚"，
       看着像她刚被惹 —— 连续气 10 轮时正确显示是「3 小时前」而 v 仍是满额。
    """
    if not isinstance(mv, dict) or not mv.get("mood"):
        return str(raw or "?")
    label = str(mv.get("mood") or "")
    band = str(mv.get("band") or "")
    if band == "平静":
        return "平静"
    age = _fmt_age(mv.get("age_h"))
    # 2026-10-24 方案 E：结果态词（消气了/缓过来/没事了）不显示档位 ——
    #   "消气了"描述的是"从气到不气"，不是"此刻有多不气"；带「中」会被读成一种强度。
    try:
        from mood_state import MOOD_RESULT
        _is_result = label in MOOD_RESULT
    except Exception:
        _is_result = False
    if _is_result:
        return f"平复了（{age}）" if age else "平复了"
    return f"{label}（{band}·{age}）" if (band and age) else (f"{label}（{band}）" if band else label)


# 2026-12-03：负向情绪分两类。火气类沿用「可以带刺」；其余负向（心疼/难过/想哭/委屈/
#   想念/紧张/糗/遗憾/后悔）都是软刀子，统一改走"软下来"文案。
MOOD_FIRE = {"生气", "无语", "堵", "闷", "吃醋"}


def _mood_hints(mv) -> list:
    """情绪指向 / 别重复同一句（都不带时间，也不写出 scope 两个字）。

    指向的门：负向 且 weight≥中 且 **档≥中**。
    后一条是本期加的第二道（定稿只写了 weight≥中）：weight 是"判定那一刻"的强度，
    而档是"现在"的强度。只按 weight 判，会出现「情绪已经淡到轻了，注入还在催她带刺」
    —— 40 轮实测第 30/36 轮就是这个样子（判定停在 13 小时前的中，她已经在正常聊了）。
    判定当轮两者等价（中→档中、重→档重），所以这条只影响"淡下去以后"。
    """
    if not isinstance(mv, dict) or not mv.get("mood"):
        return []
    out = []
    try:
        from mood_state import polarity
        neg = polarity(mv.get("mood")) == "neg"
    except Exception:
        neg = False
    if (neg and str(mv.get("weight") or "") in ("中", "重")
            and str(mv.get("band") or "") in ("中", "重")):
        if str(mv.get("scope") or "") == "外面":
            out.append("情绪指向：这不是他的错：低落但别冲他发火，反而需要他。")
        elif str(mv.get("mood") or "") in MOOD_FIRE:
            out.append("情绪指向：这股气是冲他的：可以敷衍、可以抱怨、可以带刺。")
        else:
            # 2026-12-03：负向不等于「气」。心疼/委屈/想念这类是软刀子——同一句"可以带刺"
            #   会把她越推越硬（实测 12-03 第 3/4 轮：心情=心疼，注入却在催她带刺）。
            out.append("情绪指向：这股难受是因为他：可以软下来、可以黏他，别端着，也别冲他发火。")
    try:
        hold = int(mv.get("hold") or 0)
    except Exception:
        hold = 0
    if hold >= 3:
        out.append("情绪提醒：你已经挑明过、他没接住 → 别重复同一句，更明确或更冷一点。")
    return out

def _fmt_hours(h: float) -> str:
    """时长人性化（x 小时/x 天）"""
    if h >= 24:
        return f"{int(h // 24)} 天"
    return f"{int(h)} 小时"
