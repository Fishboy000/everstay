# -*- coding: utf-8 -*-
"""history —— 读侧：历史载入 / 入站归一 / 复读折叠 / 转对话稿。

2026-10-18 从 `brain.py` 拆出（brain 拆分 · 批次 7）。

⛔ **边界：只管「读进来的东西」，不管输出。**
   出口清洗在 `xlib/outbound.py`，发送编排在 brain。

搬它的实据：这 20 个定义、334 行在 brain.py 里**出边为 0**（不引用 brain 任何其他
顶层名字），是输入侧最干净的一块。

三组内容：
  1) 读侧折叠：`fold_own_repeats`（治复读）/ `build_midmem_note`（暂存区注入块）/
     `_mm_line_followed_up`（跟进降权）/ `_split_short_sents` / `_SELF_FOLD_MARK`
  2) 历史载入与归一：`load_history_tail` / `load_sim_history_split` / `to_dialogue` /
     `normalize_incoming_text` / `_qq_msg_text_by_id` / `fmt_gap` / `_CQ_*_SEG_RE`
  3) 时间锚点：`_load_time_anchors` / `_tl_grade` / `TIME_ANCHORS_FILE`

⚠️ brain.py 用 `from history import ...` 重新导出，测试靠 `brain.xxx = fake` 打桩。
"""
import json
import os
import re
import time
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from pathlib import Path

from xlib.common import BASE_DIR, ROOT, log, coarse_relative_day
from xlib.memory_io import (OUT_OF_WINDOW_FLAG, _MIDMEM_NOTE_HEADER, _history_window,
                            _midmem_note_cache, _read_jsonl_tail, _ts_to_dt,
                            parse_memory_blocks)
from xlib.outbound import _CQ_ANY_SEG_RE, strip_yo_opener


def _mm_line_followed_up(line, her_text):
    """跟进过就降权（2026-10-14）：暂存区条目内容若已在她的最近回复里出现
    （她问过/她提过、他答过了），本轮不再注入该条 —— 断掉「冷场就抓他未完结
    事项」的复读循环（实测 23:05→23:11 三次重提同一批事）。
    判据：去日期/[谁] 标后取中文二元组，与她的回复重叠 ≥3 个；短条目（≤3 组）
    命中 ≥2 即算。纯只读匹配、无状态文件；她的回复滚出历史窗口后该条自然恢复，
    与「最近 N 天」窗口互补。"""
    if not her_text:
        return False
    body = re.sub(r"^- \d{2}-\d{2}(（[^）]*）)?\s*", "", str(line))   # A6：连「（昨天）」相对标签一起剥
    body = re.sub(r"^\s*\[[^\]]{1,4}\]\s*", "", body).strip()
    if len(body) < 4:
        return False
    grams = {body[i:i + 2] for i in range(len(body) - 1)
             if re.match(r"[0-9A-Za-z\u4e00-\u9fff]{2}", body[i:i + 2])}
    if not grams:
        return False
    hits = sum(1 for g in grams if g in her_text)
    # 2026-12-05：长条目常把两个动作写在同一段（如“妈剁肉馅 + 我铲霜”）。
    #   原来只提过一半（3 个二元组）就整条撤掉，后半截会连带失忆；长条目改成
    #   覆盖到 1/4 才算“讲过了”，让没被问到的另一半还能留到下一轮。
    if len(grams) <= 3:
        return hits >= 2
    return hits >= max(3, int(len(grams) * 0.25))

# ── 「今天这一条她已经讲过了」（2026-11-29 加）─────────────────────────────
# 起因（实测 probe_realflow 22:37 那 6 轮）：「最近的事」整块躺在 system 里（每轮不变），
#   当天只有 1~2 条「今天」；他隔 6.5 小时又问一次「你今天咋过的」，她只能把同一条的
#   细节链再讲一遍（与 16:18 那段相似度 0.46）。而「（还没跟他讲过 MM/DD）」标记只在
#   **刷新时**才摘 ⇒ 一天之内注入侧不知道"这条已经讲过了"。
# 这里补一条每轮算的提示行：命中就提醒她「讲过了，一句带过」，命不中则整行为空（常态 0 字符）。
#   判据与 `_mm_line_followed_up` 同族（中文二元组重合），但阈值不同：那边是"降权"，宁可
#   多滤；这边是"当面提醒她别复述"，误判会让真话变敷衍，所以收紧成双条件。
#   校准（2026-11-29 生产语料，命中率 = 条目中文二元组出现在她当天话里的占比）：
#     真复读 16:18 那段        18/42 = 0.43  → 必须抓到
#     同事件换个说法的压缩版     9/42 = 0.21  → 也要抓到（真人复述不会逐字一样）
#     只带一句「上午去拍稻草垛」  2/42 = 0.05  → 不该抓（那是正常接话，不是复读）
#     只聊天气（今天另一条）      5/50 = 0.10  → 不该抓
#   取 hits≥7 且 ratio≥0.20：真复读/压缩版都进，只提一句和天气条都出局。
_TOLD_HITS_MIN = 7
_TOLD_RATIO_MIN = 0.20
_TOLD_NOTE_HEAD = "[今天你已经跟他讲过的]"
_told_note_cache = {"path": None, "mtime": None, "hkey": None, "note": ""}


def _told_body(line):
    """剥掉 `- 今天：`/`- [2026-11-29]`/`- 昨天：` 这类前缀，只留事实本体。"""
    b = re.sub(r"^-\s*", "", str(line))
    b = re.sub(r"^(今天|昨天|前天|\[前几天\]|\[更早\])：", "", b)
    b = re.sub(r"^\[\d{4}-\d{2}-\d{2}\]\s*", "", b)
    return b.strip()


def _told_label(body, maxlen=26):
    """取条目头两段当"是哪件事"的短标签（供提示行指认，不是转述）。"""
    segs = [s.strip() for s in re.split(r"[；;，,。]", body) if s.strip()]
    out = "、".join(segs[:2]) if segs else body
    return out[:maxlen]


def _told_today_note(cfg, her_today, now=None):
    """今天「最近的事」里，哪几条她已经在对话里讲过了 → 拼成一句提醒。无命中返回 ""。
    her_today=她今天说过的原话拼串（**当天全量**，不是最近 8 条 —— 上午讲的事滚出 8 条窗口后
    仍要能命中，否则下午照样复读）。任何异常一律返回 ""（空串 = 零影响）。
    数据源 2026-12-04 改：读暂存区（midmem_file）的「最近的事」节 —— 该节已从记忆主库搬走。"""
    try:
        if not her_today:
            return ""
        mem = (cfg or {}).get("memory") or {}
        path = str(mem.get("midmem_file") or "").replace("{ROOT}", str(ROOT))
        if not path:
            return ""
        p = Path(path)
        if not p.exists():
            return ""
        now = now or datetime.now()
        hkey = hash(str(her_today) + "|" + now.strftime("%Y-%m-%d"))
        mt = p.stat().st_mtime
        if (_told_note_cache["path"] == path and _told_note_cache["mtime"] == mt
                and _told_note_cache["hkey"] == hkey):
            return _told_note_cache["note"]
        _h, blocks = parse_memory_blocks(p.read_text(encoding="utf-8", errors="ignore"))
        body_lines = next((b for t_, b in blocks if "最近的事" in str(t_)), None)
        note = ""
        if body_lines:
            ymd = now.strftime("%Y-%m-%d")
            hits_all = []
            for l in body_lines:
                s = str(l).strip()
                if not s.startswith("- "):
                    continue
                if ymd not in s and "今天：" not in s:      # 只认今天这一层
                    continue
                body = _told_body(s)
                if len(body) < 8:
                    continue
                grams = {body[i:i + 2] for i in range(len(body) - 1)
                         if re.match(r"[0-9A-Za-z\u4e00-\u9fff]{2}", body[i:i + 2])}
                if not grams:
                    continue
                hit = sum(1 for g in grams if g in her_today)
                if hit >= _TOLD_HITS_MIN and hit / float(len(grams)) >= _TOLD_RATIO_MIN:
                    hits_all.append(_told_label(body))
            if hits_all:
                note = (_TOLD_NOTE_HEAD + "、".join(hits_all[:2])
                        + " —— 他要是又提起，一句「跟你摆过了」就够，别再把细节重讲一遍。")
        _told_note_cache.update(path=path, mtime=mt, hkey=hkey, note=note)
        return note
    except Exception:
        return ""


def _build_midmem_core(cfg, uid, days=None, her_text=None, recent_only=False, now=None):
    """P0-C-1（2026-10-13 历史注入时间分层）：把「最近几天」做成受控注入块。
    her_text=她的最近回复拼串（2026-10-14 跟进降权）：非空时，内容已被她提过的条目本轮不注入。
    每轮动态读文件（带 mtime 缓存），只取最近 N 天（N=cfg["midmem_inject_days"]，默认 2）。
    任何异常一律返回 ""（空串 = 零影响）；形状照 impression_card.get_card_note。
    返回 = 块头 + 条目原文（每条一行，不改写、不滤词）。"""
    try:
        mem = (cfg or {}).get("memory") or {}
        path = str(mem.get("midmem_file") or "")
        if not path:
            return ""
        path = path.replace("{ROOT}", str(ROOT))
        p = Path(path)
        if not p.exists():
            return ""
        try:
            n_days = int(days if days is not None else cfg.get("midmem_inject_days", 2) or 0)
        except Exception:
            n_days = 2
        if n_days <= 0:
            return ""
        mt = p.stat().st_mtime
        # A6（2026-11-13）：note 里现在带「昨天/前天/N 天前」相对标签 ⇒ 缓存键必须含当天日期，
        #   否则跨零点后仍返回昨天的标签（把昨天说成今天）。
        _hk = hash(str(her_text or "") + "|" + datetime.now().strftime("%Y-%m-%d")
                   + ("|ro" if recent_only else ""))   # recent_only 必须进键：否则主动线吃到回复线的缓存
        if (_midmem_note_cache["path"] == str(p) and _midmem_note_cache["mtime"] == mt
                and _midmem_note_cache["days"] == n_days and _midmem_note_cache["hkey"] == _hk):
            return _midmem_note_cache["note"]
        from xlib.event_pool import recent_entries as _pool_recent_entries
        # 2026-12-24：原始事件池会被自动入网整批清空，注入侧必须把月档一起合并读；
        #   只取 [我] 的生活流水，避免把 [他]/[我们] 的对话事件重复塞进日常块。
        _by_d = {}
        for _d, _l in _pool_recent_entries(p, days=max(1, n_days), who="我"):
            _by_d.setdefault(_d, []).append(_l)
        _keep_dates = sorted(_by_d.keys(), reverse=True)[:max(1, n_days)]
        _keep_dates.reverse()
        _now_base = now or datetime.now()
        lines = []
        for _d in _keep_dates:
            _delta = None
            try:
                _delta = (_now_base.date() - datetime.strptime(_d, "%Y-%m-%d").date()).days
            except Exception:
                _delta = None
            if _delta == 0:
                _tag = "今天"
            elif _delta == 1:
                _tag = "昨天"
            elif _delta == 2:
                _tag = "前天"
            elif _delta == 3:
                _tag = "大前天"
            elif _delta and _delta > 3:
                # 与 common.rel_date_tag 同一分档：前几天/上星期/上个月/半年前…
                _tag = coarse_relative_day(_delta)
            else:
                _tag = ""
            # 2026-12-05：注入侧只给相对日期（不再拼绝对日期），顺序 `- 前天 08:40 [我] …`
            _prefix = ("- %s " % _tag) if _tag else "- "
            for _l in _by_d.get(_d, []):
                _s = re.sub(r"^- ", _prefix, str(_l).rstrip(), count=1)
                lines.append(_s)
        life_lines = []
        # 主动消息线只要"这两天的日子"当话题库（原 _pro_filter_persona_for_proactive 的语义，
        #   该节搬走后它在人格串里过滤不到，改由这里按同一口径剔：前天/[前几天]/[更早] 一律不进）。
        if recent_only:
            life_lines = [l for l in life_lines
                          if not re.match(r"^- (?:前天|\[前几天\]|\[更早\])[:：]", l)]
        if not lines and not life_lines:
            _midmem_note_cache.update(path=str(p), mtime=mt, days=n_days, hkey=_hk, note="")
            return ""
        if her_text:
            lines = [l for l in lines if not _mm_line_followed_up(l, her_text)]
            if not lines and not life_lines:
                _midmem_note_cache.update(path=str(p), mtime=mt, days=n_days, hkey=_hk, note="")
                return ""
        _parts = []
        if lines:
            _parts.append("\n".join(lines))
        if life_lines:
            # 必须标出来源：不标的话模型会把她自己过的日子当成「跟你聊过的事」，回头又复述一遍。
            _parts.append("（下面几条是她自己的日子，你不在场时发生的，不是你们俩的对话）")
            _parts.append("\n".join(life_lines))
        note = _MIDMEM_NOTE_HEADER + "\n" + "\n".join(_parts)
        _midmem_note_cache.update(path=str(p), mtime=mt, days=n_days, hkey=_hk, note=note)
        return note
    except Exception:
        return ""


def build_midmem_note(cfg, uid, days=None, her_text=None, her_today=None, recent_only=False, now=None):
    """「最近几天」注入块 = 暂存区条目（原逻辑）+ 今天已讲提醒（2026-11-29 加）。

    her_text  ：她的**最近 8 条**（只用于 `_mm_line_followed_up` 的降权，长度必须有界——
                2026-11-13 A3 踩过：喂整条 tail 会把 23 条滤成 1 条）。
    her_today ：她**当天全部**原话（只用于「今天这条讲没讲过」的判定，要有足够长度，
                否则上午讲的事滚出 8 条窗口后下午照样复读）。
    recent_only：主动消息线专用 —— 「最近的事」只留 今天/昨天 两层，前天及更早一律不进
                （替代原 _pro_filter_persona_for_proactive 对该节的过滤，该节 2026-12-04 已搬出人格串）。

    两件事刻意分开传：降权要短、已讲判定要长，混用一个参数必有一头出错。
    任何异常一律降级成原行为（返回 core 结果，绝不抛）。"""
    core = _build_midmem_core(cfg, uid, days=days, her_text=her_text, recent_only=recent_only, now=now)
    try:
        extra = _told_today_note(cfg, her_today) if her_today else ""
    except Exception:
        extra = ""
    if core and extra:
        return core + "\n" + extra
    return core or extra


def load_sim_history_split(history_dir: Path, user_id: str, mode: str, main_tail: int, cross_tail: int, window_h=0, min_keep=0):
    """一次读模拟线档案尾部并分世界：
    主线 = 当前世界（main_tail 条）；穿越线记忆 = 另一世界（cross_tail 条）。各自保持时序。"""
    path = history_dir / f"{user_id}_sim.jsonl"
    if not path.exists():
        return [], []
    recs = _read_jsonl_tail(path, (main_tail + cross_tail) * 3, main_tail + cross_tail)
    if mode == "sim_face":
        def cross_ok(w):
            return w == "sim_phone"
    else:  # sim_phone
        def cross_ok(w):
            return w in (None, "sim_face")
    main_recs = [r for r in recs if _sim_world_ok(r.get("world"), mode)][-main_tail:]
    if window_h and float(window_h) > 0:          # P0-A 时间闸（只闸主线；穿越线记忆按 §1 不动）
        main_recs = _history_window(main_recs, window_h, min_keep)
    cross_recs = [r for r in recs if cross_ok(r.get("world"))][-cross_tail:]
    return main_recs, cross_recs

def _sim_world_ok(w, mode):
    """模拟线档案按世界过滤：sim_phone 只显示手机对话；sim_face 显示面对面（world=sim_face 或旧数据无标记）；
    online/None 全量。"""
    if mode == "sim_phone":
        return w == "sim_phone"
    if mode == "sim_face":
        return w in (None, "sim_face")
    return True

def load_history_tail(user_id, group_id, history_dir: Path, tail: int, fname: str = None, mode: str = None, window_h=0, min_keep=0):
    """读该对话对象 jsonl 尾部，转对话记录列表（保持时序）
    fname: 可选覆盖文件名（如 <uid>_sim.jsonl），None 走默认命名规则。
    mode∈sim_face/sim_phone 时按 world 过滤（小手机/面对面显示分离）。"""
    if not fname:
        fname = f"group_{group_id}.jsonl" if group_id else f"{user_id}.jsonl"
    path = history_dir / fname
    if not path.exists():
        return []
    recs = _read_jsonl_tail(path, tail * 3, tail)   # 多读点再截，保证尾部完整
    if mode in ("sim_face", "sim_phone"):
        recs = [r for r in recs if _sim_world_ok(r.get("world"), mode)]
    if window_h and float(window_h) > 0:                   # P0-A 时间闸（默认 0=不过滤）
        recs = _history_window(recs, window_h, min_keep)
    return recs

_CQ_REPLY_SEG_RE = re.compile(r"\[CQ:reply[^\[\]]*?\]")

_CQ_FACE_SEG_RE = re.compile(r"\[CQ:face,([^\[\]]*?)\]")

def _qq_msg_text_by_id(mid, recs, history_path=None):
    """按 QQ 原始 message_id 在 recs / 历史 jsonl 中反查原文文本；命中返回，否则 None。"""
    if not mid:
        return None
    mid_s = str(mid)
    for r in recs:
        if str(r.get("message_id", "")) == mid_s:
            t = str(r.get("message", "")).strip()
            if t:
                return t
    if history_path:
        try:
            for line in Path(history_path).read_text(encoding="utf-8", errors="ignore").splitlines():
                try:
                    r = json.loads(line)
                except Exception:
                    continue
                if str(r.get("message_id", "")) == mid_s:
                    t = str(r.get("message", "")).strip()
                    if t:
                        return t
        except Exception:
            log.warning("[_qq_msg_text_by_id] 静默异常（原 except: pass）", exc_info=True)
    return None

def _norm_face_seg(m):
    params = dict(re.findall(r"([a-zA-Z0-9_]+)=([^,\]]+)", m.group(1)))
    if params.get("id"):
        return f"[CQ:face,id={params['id']}]"
    return ""

def normalize_incoming_text(text, recs, history_path=None):
    """入站消息喂模型前规范化：
    1) 引用码 [CQ:reply,id=X]：能按 message_id 反查原文则标成［引用你的消息「原文」］，
       查不到（旧记录无 message_id）则剥掉码段只留新内容，避免裸 CQ 码进上下文；
    2) CQ:face 带 raw 噪音 → 规范为 [CQ:face,id=n]；
    3) 其余 CQ 段兜底剥除。"""
    if not text or "[CQ:" not in text:
        return text

    def _reply(m):
        mm = re.search(r"id=([0-9]+)", m.group(0))
        mid = mm.group(1) if mm else ""
        orig = _qq_msg_text_by_id(mid, recs, history_path) if mid else None
        if orig:
            return f"［引用你的消息「{orig[:120]}」］"
        return ""

    out = _CQ_REPLY_SEG_RE.sub(_reply, text)
    out = _CQ_FACE_SEG_RE.sub(_norm_face_seg, out)
    # 只剥其它 CQ 段，保留上一步规范化出来的 [CQ:face,id=n]（否则纯表情消息会被剥成空串）
    out = re.sub(r"\[CQ:(?!face,)[^\[\]]*?\]", "", out)
    out = re.sub(r"\s+", " ", out).strip(" ，,、")
    return out.strip()

DIALOG_STAMP_MIN = 3.0

_SELF_FOLD_MARK = "（这句上一轮说过了）"

# ── R1.4 历史形态开关（2026-10-24）─────────────────────────────────────────
# 起因：历史里 assistant 侧全是裸文本 ⇒ 模型照着抄裸文本，JSON 遵从率只有 5~8%。
# 做法：只把**回放给模型看的历史**包成 JSON 文本（键同输出契约 reply/replies），
#      正文一个字不动；存储、前端、reply_parse 契约统统不动。
# ⛔ 默认关。关着时 to_dialogue 的输出与改前逐字节相同 —— 这是唯一回滚手段：
#      不设 XCH_HIST_JSON（或设成 0）即回到改造前行为。
#   这条等价性由 `tests\probe_hist_json_r14_20261024.py` 拿 git HEAD 版对照守着。
_R14_ENV = "XCH_HIST_JSON"


def _hist_json_mode():
    """三态开关（2026-10-24 M1 扩展，A/B 用）：
        未设 / 0 / 其它        ⇒ "off"    改造前行为，逐字节等价
        1 / true / on / yes   ⇒ "array"  历史示范 {"replies":[...]}（R1.4 原形态）
        single                ⇒ "single" 历史示范 {"reply":"…"}（M1：不示范分条）
    为什么加 "single"：10-24 实测发现，只要历史里是 replies 数组，她就一直分成 3 条；
    删掉提示词里的「每条 5~30 字」也没用（3 条占比 83%）。示范比措辞有力。
    """
    v = (os.environ.get(_R14_ENV) or "").strip().lower()
    if v == "single":
        return "single"
    if v in ("1", "true", "on", "yes"):
        return "array"
    return "off"


def _hist_json_on():
    """开关：任意非 "off" 模式 ⇒ 开；未设 / 其它值（含 0）⇒ 关。"""
    return _hist_json_mode() != "off"


def _hist_json_wanted(stamp_min, include_speaker):
    """这份 dialogue 该不该包 JSON。

    该包 = 它会整段进 messages（回复线 / 主动线）；
    不包 = 它会被拼成散文注记（穿越线记忆渲染成「她：…」）—— 包了就是往注记里塞 JSON。
    当前四个调用点落到：
      回复线   stamp_min 非空（=3.0）        ⇒ 包
      主动线   无戳 + 无配角                  ⇒ 包
      穿越线   无戳 + 带配角                  ⇒ 不包
    """
    if not _hist_json_on():
        return False
    return (stamp_min is not None) or (not include_speaker)


def _hist_json_wrap(pieces):
    """若干条原始台词 → 一个 JSON 文本。
    1 条用 reply（契约里 reply 会被 smart_split 再拆条）；多条用 replies（= 多个气泡）。"""
    if _hist_json_mode() == "single":
        # M1：合并成一条 reply（空格拼接 —— 契约禁换行，避免被当成分条依据）
        return json.dumps({"reply": " ".join(pieces)}, ensure_ascii=False)
    if len(pieces) == 1:
        return json.dumps({"reply": pieces[0]}, ensure_ascii=False)
    return json.dumps({"replies": list(pieces)}, ensure_ascii=False)


def _hist_json_unwrap(text):
    """JSON 形态 → 原始条列表；不是本期形态 ⇒ None（供 fold / 断言用）。"""
    s = str(text or "").strip()
    if not s.startswith("{"):
        return None
    try:
        o = json.loads(s)
    except Exception:
        return None
    if not isinstance(o, dict):
        return None
    r = o.get("replies")
    if isinstance(r, list) and r and all(isinstance(x, str) for x in r):
        return list(r)
    q = o.get("reply")
    return [q] if isinstance(q, str) else None

def _split_short_sents(text, lo=4, hi=35):
    """把一个气泡切成短句（去括号动作前缀），只留 4~35 字的。"""
    out = []
    for line in str(text or "").split("\n"):
        for s in re.split(r"[。！？；\n]", line):
            s = re.sub(r"^\s*（[^）]*）\s*", "", s).strip()
            s = re.sub(r"\[CQ:[^\]]*\]", "", s).strip()
            if lo <= len(s) <= hi:
                out.append(s)
    return out

def fold_own_repeats(dialogue):
    """读侧折叠：她自己的消息里，与更早的自己重复的短句 → 占位。返回折叠句数。

    只动 role="assistant"（她自己说的）；user（他说的）不碰。首次出现一律保留。"""
    def _lcs(a, b):
        best = ""
        for i in range(len(a)):
            for j in range(i + len(best) + 1, len(a) + 1):
                if a[i:j] in b:
                    best = a[i:j]
                else:
                    break
        return best
    seen = []            # 更早出现过的她自己的短句
    folded = 0
    for msg in dialogue or []:
        if msg.get("role") != "assistant":
            continue
        txt = str(msg.get("content") or "")
        # R1.4：开了历史形态时必须在**原文**上折 —— 直接对 JSON 文本替换，
        #   会连收尾的 "} 一起被换掉，历史里就会出现解析不了的 JSON。
        _js = _hist_json_unwrap(txt)
        if _js is not None:
            txt = "\n".join(_js)
        if _SELF_FOLD_MARK in txt:
            continue
        hits = []
        for s in _split_short_sents(txt):
            dup = False
            for ps in seen:
                if SequenceMatcher(None, s, ps).ratio() >= 0.55 or len(_lcs(s, ps)) >= 5:
                    dup = True
                    break
            if dup:
                hits.append(s)
        if hits:
            new = txt
            for s in sorted(hits, key=len, reverse=True):   # 长句先换，避免短句吃掉长句的一部分
                if s in new:                                # 只统计真的换掉的（CQ 码等差异会换不掉）
                    new = new.replace(s, _SELF_FOLD_MARK)
                    folded += 1
            _mk = re.escape(_SELF_FOLD_MARK)
            new = re.sub(r"%s[。！？；，、…]*" % _mk, _SELF_FOLD_MARK, new)     # 占位符后面悬着的标点吃掉
            new = re.sub(r"%s(\s*\n?\s*%s)+" % (_mk, _mk), _SELF_FOLD_MARK, new)  # 连续重复的占位符并成一个
            _new = new.strip()
            # 折完按原条数包回去（≤1 条用 reply，多条用 replies）；拆回再拼字面无损
            msg["content"] = (_hist_json_wrap(_new.split("\n") if len(_js) > 1 else [_new])
                              if _js is not None else _new)
        seen.extend(_split_short_sents(txt))              # 注意：用原文入 seen（保留原始素材做比对基准）
    # 2026-11-19：同主题叮嘱折叠（治"管教唠叨"回声正反馈）。
    #   背景：字面折叠只认"字面重复"，而唠叨是"同主题换着说"（别摸手机→别睡过头→别硬撑），
    #   躲过字面判据，在窗口里堆成 N 条 ⇒ 她对着自己的回声越接越像管教。
    #   做法：只在最近 12 条内、只动 assistant；对"强叮嘱标记"命中的短语按主题去重，
    #   每个主题只留首次（信息不丢），后续同主题叮嘱短语 → 占位。窄判据避免误伤打趣/方言。
    folded += _fold_topic_nudges(dialogue)
    return folded


# 2026-11-19 同主题叮嘱折叠（字面折叠的补充，见 fold_own_repeats 末尾调用）。
# 强叮嘱标记：刻意不含"睡/起来/回去/上去/莫/快"等宽词 —— 那些会误伤打趣（"你睡醒了再说"）
#   与当地方言（"莫得"=没有）。只认明确指向"安排对方行为"的词。
_NUDGE_MARKERS = (
    "别", "早点", "趁", "记得", "记到", "赶紧", "该躺", "爬起来",
    "熬夜", "吱一声", "回来说", "免得", "误了", "记一笔", "硬撑",
    "硬扛", "穿暖", "到点", "摸手机",
)
# 主题桶：同一桶内第 2 条起的叮嘱短语折叠；顺序 = 归类优先级
_NUDGE_TOPICS = (
    ("睡眠作息", ("躺", "睡", "爬起来", "熬夜", "到点", "摸手机")),
    ("新闻汇报", ("新闻", "吱一声", "回来说", "误了", "记一笔")),
    ("穿衣身体", ("穿暖", "护腰", "硬撑", "硬扛", "冻")),
    ("吃饭", ("饭", "食堂", "吃热的")),
)


def _fold_topic_nudges(dialogue, window=12):
    """近 window 条内，她的叮嘱短语按主题去重：每主题留首次，其余 → 占位。返回折叠数。

    只动 assistant 侧；user 不碰。判据窄、只在近期窗口，避免误伤打趣与旧账。
    """
    def _units(txt):
        # 线上消息用空格分隔短语、常无标点 ⇒ 空格也要切；去历史戳/CQ/动作前缀
        out = []
        for s in re.split(r"[。！？；\n ]+", txt):
            s = re.sub(r"^\s*（[^）]*）\s*", "", s).strip()
            s = re.sub(r"\[CQ:[^\]]*\]", "", s).strip()
            s = re.sub(r"^\[\d{2}-\d{2}\s[\d:]+\]\s*", "", s).strip()
            if 4 <= len(s) <= 40:
                out.append(s)
        return out

    def _is_nudge(u):
        return any(m in u for m in _NUDGE_MARKERS)

    def _topic(u):
        for name, kws in _NUDGE_TOPICS:
            if any(k in u for k in kws):
                return name
        return None

    seen, folded = {}, 0
    for msg in (dialogue or [])[-window:]:
        if msg.get("role") != "assistant" or _SELF_FOLD_MARK in str(msg.get("content") or ""):
            continue
        txt = str(msg.get("content") or "")
        # R1.4：JSON 形态历史先在**原文**上折，最后按原条数包回
        _js = _hist_json_unwrap(txt)
        if _js is not None:
            txt = "\n".join(_js)
        hits = []
        for u in _units(txt):
            if not _is_nudge(u):
                continue
            tp = _topic(u)
            if tp is None:
                continue
            if tp in seen:
                hits.append(u)
            else:
                seen[tp] = u          # 首次保留
        if not hits:
            continue
        for u in sorted(hits, key=len, reverse=True):
            if u in txt:
                txt = txt.replace(u, _SELF_FOLD_MARK)
                folded += 1
        txt = re.sub(r"%s[。！？；，、… ]*" % re.escape(_SELF_FOLD_MARK), _SELF_FOLD_MARK, txt)
        txt = re.sub(r"%s(\s*%s)+" % (re.escape(_SELF_FOLD_MARK), re.escape(_SELF_FOLD_MARK)),
                     _SELF_FOLD_MARK, txt)
        msg["content"] = (_hist_json_wrap(txt.strip().split("\n") if len(_js) > 1 else [txt.strip()])
                          if _js is not None else txt.strip())
    return folded

def split_window_recs(recs):
    """时间闸结果 → (眼前记录, 窗外兜底记录)。2026-11-13 修 A1 配套。
    `_history_window` 兜底补回的旧记录带 OUT_OF_WINDOW_FLAG（dict 拷贝，不污染 hist_recs）。"""
    now_r, old_r = [], []
    for r in recs or []:
        (old_r if r.get(OUT_OF_WINDOW_FLAG) else now_r).append(r)
    return now_r, old_r


def fmt_past_chat(recs, cap=600, scrub_yo=False):
    """窗外兜底记录 → 「上次聊天」注记块（**不是眼前对话**，2026-11-13 修 A1）。

    为什么单独成块：这些是时间闸窗内为空时补回来的旧记录（他很久没来的保底记忆，
    §0-④ 的本意是"别让她忘掉上次见面"）。原实现把它们原样混进 dialogue ⇒ 昨夜的对话
    与眼前的消息在模型眼里连成一片，她照着"我刚站完岗"往下接，时间感直接错位。
    每条都带绝对时刻，块头明说"已经过去"。空 ⇒ 返回 ""（零注入）。

    scrub_yo：True 时只洗「她」的句首「哟 / 哦哟」；配角（他人 speaker）不动。
    默认 False 保持旧输出；生产 prompt 侧由 brain 显式传 True。"""
    if not recs:
        return ""
    lines = []
    for r in recs:
        txt = str(r.get("message") or "").strip().replace("\n", " ")
        if r.get("images") and str(r.get("direction")) != "out":
            # 2026-12-26 看图：入站照片记录在旧记录里也要留下"发过照片"的痕迹（saw 摘要若已写回）
            _saw = str(r.get("saw") or "").strip().replace("\n", " ")
            _iph = ("（他发来一张照片：%s）" % _saw) if _saw else "（他发来一张照片）"
            txt = (_iph + " " + txt).strip() if txt else _iph
        if not txt:
            continue
        _d = _ts_to_dt(r.get("ts"))
        stamp = f"{_d:%m-%d %H:%M}" if _d else "时间不详"
        if r.get("speaker"):
            who = str(r.get("speaker"))
        elif str(r.get("direction")) == "out":
            who = "她"
        else:
            who = "他"
        if who == "她" and scrub_yo:
            # 历史断根（2026-12-07）：只洗她的句首「哟 / 哦哟」，配角台词不动。
            txt = strip_yo_opener(txt)
            if not txt:
                continue
        lines.append(f"- {stamp} {who}：{txt[:120]}")
    if not lines:
        return ""
    body = "\n".join(lines)
    if len(body) > cap:
        body = body[-cap:]
        _i = body.find("\n")
        body = body[_i + 1:] if _i != -1 else body
    return ("[上次聊天·已经过去的事，不是眼前正在说的（别当成刚发生、别顺着它的情境往下接）]\n"
            + body)


def _hist_mutex():
    """拿跨进程历史写互斥体（与 bridge / 双端共用的 Local\\AICompanion_HistLock_v1）。
    取不到（非 Windows / import 失败）→ None（退化为不加锁）。"""
    try:
        import sys as _sys
        _mid = str(ROOT / "companion-ui")
        if _mid not in _sys.path:
            _sys.path.insert(0, _mid)
        from _shared_serialize import HistMutex
        return HistMutex()
    except Exception:
        return None


def patch_history_records(history_path, patches) -> int:
    """按 seq 给历史 jsonl 的入站记录补字段（原子重写；走 HistMutex 与 bridge/双端互斥）。
    patches: {seq_str: {字段: 值}}；只改命中的 in 记录，其余行原样保留。返回命中条数。
    用途：看图轮把模型写的 saw 摘要回写进对应照片记录（2026-12-26）。"""
    try:
        hp = Path(history_path)
        if not patches or not hp.exists():
            return 0

        def _apply():
            lines = hp.read_text(encoding="utf-8").splitlines()
            out, hits = [], 0
            for line in lines:
                try:
                    rec = json.loads(line)
                except Exception:
                    out.append(line)
                    continue
                if isinstance(rec, dict) and rec.get("direction") == "in":
                    p = patches.get(str(rec.get("seq")))
                    if p:
                        rec.update(p)
                        hits += 1
                out.append(json.dumps(rec, ensure_ascii=False))
            if hits:
                tmp = hp.with_name(hp.name + ".tmp.patch")
                tmp.write_text("\n".join(out) + "\n", encoding="utf-8")
                os.replace(str(tmp), str(hp))
            return hits

        cm = _hist_mutex()
        if cm is not None:
            with cm:
                if not getattr(cm, "ok", False):
                    log.error("[history] 互斥体超时，跳过 patch_history_records")
                    return 0
                return _apply()
        return _apply()
    except Exception:
        log.warning("[history] patch_history_records 失败", exc_info=True)
        return 0


def to_dialogue(recs, history_path=None, include_speaker=False, stamp_min=None,
                scrub_yo=False):
    """历史记录 → OpenAI 对话（连续同角色合并，去掉当前未回复的 in）。

    stamp_min：给数字（分钟）时打开"断点时间戳" —— 距上一条记录间隔 ≥ stamp_min 的条目，
    正文前加 `[月-日 时:分] `（同角色续说时插在行内换行处）。默认 None = 关
    （穿越线记忆层/主动消息那几条路径自带时间说明，不需要）。

    scrub_yo：True 时只洗 assistant（她自己）的句首「哟 / 哦哟」，user / 配角不动。
    默认 False —— 历史读取层保持逐字节不变（R1.4 回归靠这条守着）；生产 prompt 侧
    由 brain 显式传 True，断掉旧示范的自我强化。

    R1.4（2026-10-24）：环境变量 XCH_HIST_JSON 打开时，assistant 侧改渲染成 JSON 文本
    （`{"reply": …}` 单条 / `{"replies": […]}` 合并多条，键同输出契约），正文一字不动。
    默认关；关着时本函数输出与改造前逐字节相同。穿越线记忆那条（无戳+带配角）永不包 ——
    它要被拼成散文注记。

    include_speaker=True（2026-09-27 新增）：把配角独立气泡（带 speaker 字段）也并入，
    角色用 user —— 内容自带【名字】前缀，上游据此署名（不能给 assistant，否则她会以为是自己说的）。
    配角条目**独立成条、不参与合并**，免得被拼进"他："那一块后丢掉署名。
    线上线档案里本就没有配角记录，传 False 与传 True 等价。"""
    dialogue = []
    # R1.4：与 dialogue 逐项对齐的"原始条"表 —— assistant 条目存该轮合并前的台词列表，
    #   其余为 None。用途：开关打开时按原始条决定 reply/replies，且保证
    #   content 恒等于 "\n".join(该表条目)（开与不开，正文文本完全同一份）。
    _pieces = []
    _prev_side = False          # 上一条是否为配角条目（阻止合并，保署名）
    _prev_ts = None             # 上一条记录的时间（判"断点"用）
    _thr = (float(stamp_min) * 60.0) if stamp_min else 0.0
    _wrap_json = _hist_json_wanted(stamp_min, include_speaker)

    for rec in recs:
        _cur_dt = _ts_to_dt(rec.get("ts"))
        _pre_dt = _ts_to_dt(_prev_ts) if _prev_ts else None
        _stamp_txt = ""
        if _thr > 0 and _cur_dt is not None and _pre_dt is not None:
            if (_cur_dt - _pre_dt).total_seconds() >= _thr:
                _stamp_txt = "[%s] " % _cur_dt.strftime("%m-%d %H:%M")
        if rec.get("speaker"):
            if not include_speaker:
                continue        # 不并入：不是她说的，也不进她的对话史
            _t = str(rec.get("message", "")).strip()
            if _t:
                dialogue.append({"role": "user", "content": _stamp_txt + _t})
                _pieces.append(None)
            _prev_side = True
            _prev_ts = rec.get("ts") or _prev_ts
            continue
        if rec.get("direction") == "out":
            role = "assistant"
        elif rec.get("status") == "replied":
            role = "user"
        else:
            continue  # unreplied 的 in（当前批）不放进历史
        if role == "user" and _wrap_json:
            # 2026-10-24 时间锚修复：JSON 历史下，每个新的 user 条目无条件带该条自身时刻的戳。
            # 原来只有距上一条 >= stamp_min 才标 => 连续对话里整段无锚，
            # 12:32「昨天夜里那岗」到 15:56 塌成「前几天」就是因此。
            # 只作用于 user 侧（模型不模仿 user 形态，不会污染输出）；assistant 侧形状不动。
            _is_new_user = not (dialogue and dialogue[-1]["role"] == "user" and not _prev_side)
            if _is_new_user and _cur_dt is not None:
                _stamp_txt = "[%s] " % _cur_dt.strftime("%m-%d %H:%M")
        text = str(rec.get("message", "")).strip()
        if role == "assistant" and scrub_yo:
            # 历史断根（2026-12-07）：只洗注入副本，不动存档；默认关，生产 prompt 侧显式开。
            text = strip_yo_opener(text)
        if role == "user" and rec.get("images"):
            # 2026-12-26 看图：入站照片在历史里只留文字摘要（当轮已给原图，后续轮不重复带图）
            _saw = str(rec.get("saw") or "").strip()
            _iph = ("（他发来一张照片：%s）" % _saw) if _saw else "（他发来一张照片）"
            text = (_iph + ("\n" + text if text else "")) if text else _iph
        if not text:
            continue
        if role == "user":
            # 入站历史消息也做引用/表情规范化（引用原文反查可能命中更早记录）
            text = normalize_incoming_text(text, recs, history_path)
        if dialogue and dialogue[-1]["role"] == role and not _prev_side:
            # 同角色续说：若中间隔了断点，戳插在行内换行处（保住刻度，也保住合并省 token）
            dialogue[-1]["content"] += ("\n" + _stamp_txt if _stamp_txt else "\n") + text
            if _pieces and _pieces[-1] is not None:
                _pieces[-1].append(_stamp_txt + text)
        else:
            dialogue.append({"role": role, "content": _stamp_txt + text})
            _pieces.append([_stamp_txt + text] if role == "assistant" else None)
        _prev_side = False
        _prev_ts = rec.get("ts") or _prev_ts
    if _wrap_json:
        for _i, _m in enumerate(dialogue):
            _ps = _pieces[_i] if _i < len(_pieces) else None
            if _m.get("role") == "assistant" and _ps:
                _m["content"] = _hist_json_wrap(_ps)
    return dialogue

def fmt_gap(dt: datetime, base: datetime) -> str:
    """时间差 → 人性化描述（刚刚/x 分钟前/x 小时前/x 天前）"""
    secs = max(0, int((base - dt).total_seconds()))
    if secs < 60:
        return "刚刚"
    mins = secs // 60
    if mins < 60:
        return f"{mins} 分钟前"
    hours = mins // 60
    if hours < 24:
        return f"{hours} 小时前"
    return f"{hours // 24} 天前"

TIME_ANCHORS_FILE = Path(__file__).resolve().parent / "time_anchors.json"

_time_anchors_cache = {"path": None, "mtime": None, "data": {}}

def _load_time_anchors() -> dict:
    """惰性读 time_anchors.json，按 mtime 变化重读（改完不必重启 brain）。
    读不到 / 坏了 ⇒ 返回 {}，绝不挡回复（照 load_important_dates 的失败静默风格）。"""
    try:
        p = TIME_ANCHORS_FILE
        if not p.exists():
            return {}
        m = p.stat().st_mtime
        if _time_anchors_cache.get("path") == str(p) and _time_anchors_cache.get("mtime") == m:
            return _time_anchors_cache["data"]
        data = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            data = {}
        _time_anchors_cache.update({"path": str(p), "mtime": m, "data": data})
        return data
    except Exception as e:
        log.warning(f"[时间线变量] 读 time_anchors.json 失败（已忽略）: {e}")
        return {}

def _tl_grade(enroll_year, now, who: str) -> str:
    """学年锚 9/1：学年年 = 今年(≥9/1) 否则 今年-1；学年序 = 学年年 - enroll_year + 1。

    ⇒ 1 大一 / 2 大二 / 3 大三 / 4 大四；7~8 月加后缀「（暑假）」；
      学年序 > 4 ⇒ 输出「已毕业」并且 log 一行提醒补设定。
    """
    anchor = datetime(now.year, 9, 1)
    school_year = now.year if now >= anchor else now.year - 1
    seq = school_year - int(enroll_year) + 1
    if seq > 4:
        log.warning(f"[时间线变量] {who}学年序={seq} > 4（已超过 4 学年）⇒ 输出「已毕业」，请补设定")
        return "已毕业"
    if seq < 1:
        return "未入学"
    name = {1: "大一", 2: "大二", 3: "大三", 4: "大四"}[seq]
    if now.month in (7, 8):
        name += "（暑假）"
    return name
