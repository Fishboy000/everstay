# -*- coding: utf-8 -*-
"""proactive —— 主动消息的「想」与「由头」：判定、注记构造、去重、限流。

2026-10-18 从 `brain.py` 拆出（brain 拆分 · 批次 5 主体）。

⛔ **边界：本模块不发消息、不调 API、不调 TTS。**
   发送编排（`_send_via_note` / `_proactive_send` / `maybe_proactive`）留在 brain ——
   它们要走「生成 → 审核 → 语音闸门 → TTS → 出口清洗」整条链，依赖半个 brain。
   本模块只负责「该不该开口、说什么由头」这个纯判断层。

搬它的实据：这 28 个定义、653 行在 brain.py 里**出边为 0**
（不引用 brain 里任何其他顶层名字），是一个天然封闭的块。

⚠️ brain.py 用 `from proactive import ...` 重新导出，测试靠 `brain.xxx = fake` 打桩。
"""
import difflib
from xlib.instance_lexicon import load_lexicon

_LEX = load_lexicon()
import json
import os
import random
import re
from datetime import datetime, timedelta
from pathlib import Path

from state_frame import load_state_frame, save_state_frame, state_frame_note
from xlib.common import BASE_DIR, anchor_rel_time, log
from xlib.memory_io import parse_memory_blocks
from xlib.env_notes import (WX_HARD_RULE, get_calendar_note, get_today_facts_note,
                            get_weather_note, important_date_note, pick_important_date)
from xlib.text_split import sim_ratio
from xlib.timefmt import WEEK_CN, _iter_ts, fmt_ago_precise, fmt_span


def _proactive_cfg(cfg):
    p = cfg.get("proactive") or {}
    return {
        "enabled": bool(p.get("enabled", False)),
        "targets": [str(x) for x in (p.get("targets") or [])],
        "window_start": str(p.get("window_start", "09:00")),
        "window_end": str(p.get("window_end", "23:00")),
        "min_idle_minutes": float(p.get("min_idle_minutes", 45)),
        "min_gap_minutes": float(p.get("min_gap_minutes", 120)),
        "max_per_day": int(p.get("max_per_day", 5)),
        "chance": float(p.get("chance", 1.0)),
        "check_interval_seconds": float(p.get("check_interval_seconds", 60)),
        "history_tail": int(p.get("history_tail", 30)),
        "max_replies": int(p.get("max_replies", 3)),
        "state_file": str(p.get("state_file", "proactive_state.json")),
        # 对话内续话（2026-09-09）：热聊后对方沉默 3~15 分钟且无道别 → 补一句/开新话题/体面收尾
        "followup_enabled": bool(p.get("followup_enabled", True)),
        "followup_min_silence": float(p.get("followup_min_silence", 3)),    # 沉默下限(分钟)
        "followup_max_silence": float(p.get("followup_max_silence", 15)),   # 沉默上限(分钟)，超过=对方已走,归久别主动管
        # 2026-09-20 概率曲线（取代固定 chance 的"必中"）：
        #   p = p_floor + (p_ceil - p_floor) * (1 - e^(-(idle-min_idle)/ramp_tau))
        #   p_ceil<1 永远留"这次不说"的余地；p_floor>0 小概率也会早早开口。
        "boot_cooldown_minutes": float(p.get("boot_cooldown_minutes", 10)),
        "p_floor": float(p.get("p_floor", 0.03)),
        "p_ceil": float(p.get("p_ceil", 0.85)),
        "ramp_tau": float(p.get("ramp_tau", 25)),
        "followup_chance": float(p.get("followup_chance", 0.5)),            # 续话概率(别每次都续,真人有时就自然结束)
        # —— 2026-09-24 主动消息三道闸门（只新增、不改上面任何频率/概率/日限参数）——
        "unreplied_max_out": int(p.get("unreplied_max_out", 3)),   # 她单方面发出这么多条他仍没回 → 静默到他再发言
        "dedup_recent_n": int(p.get("dedup_recent_n", 12)),        # 去重记忆：最近多少条主动发言参与比对（b 之后由"时间窗"取代，保留兼容）
        "recent_window_h": float(p.get("recent_window_h", 12.0)),   # b(2026-10-01)：去重比对看最近 N 小时，不再按条数
        "recent_max": int(p.get("recent_max", 40)),                 # b：本地比对列表硬上限（防无限增长；不进 prompt）
        "dedup_similarity": float(p.get("dedup_similarity", 0.82)),# 归一文本相似度≥此值视为重复
        "recent_show_n": int(p.get("recent_show_n", 4)),           # prompt 里给模型看的最近已说原话条数
        # —— 2026-09-24 记忆由头事件簇冷却（P0-3，纯新增，不改上面任何频率/概率/日限）——
        "hook_recent_max": int(p.get("hook_recent_max", 15)),           # 记住最近多少个用过的由头
        "hook_cooldown_hours": float(p.get("hook_cooldown_hours", 12)),# 同一事件簇由头冷却小时数
        "hook_sim": float(p.get("hook_sim", 0.60)),                    # 由头文本相似度≥此值算"刚用过"
    }

def _pro_state_path(state_file: str) -> Path:
    p = Path(state_file)
    return p if p.is_absolute() else BASE_DIR / p

def _load_pro_state(state_file: str) -> dict:
    path = _pro_state_path(state_file)
    try:
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
            # 合法 JSON 但顶层不是对象（被截断成数字/写成数组/null 等）：按空状态重建，
            # 否则调用方 state.get(uid) 直接崩，且坏文件永远轮不到 _save 自愈 → 主动消息永久瘫。
            log.warning("[主动] 状态文件顶层不是对象(JSON %s)，按空状态重建: %s",
                        type(data).__name__, path)
    except Exception:
        log.warning("[_load_pro_state] 静默异常（原 except: pass）", exc_info=True)
    return {}

def _save_pro_state(state_file: str, state: dict):
    path = _pro_state_path(state_file)
    try:
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(path)
    except Exception as e:
        log.warning(f"[主动] 状态保存失败: {e}")

def _pro_user_state(state: dict, uid):
    """取某联系人的主动状态子 dict。顶层 uid 子项不是对象（手改/旧格式/被写坏成非空 list/str）
    时按空状态重建——`state.get(uid) or {}` 只挡 falsy，挡不住非空非法值，随后 st.get / st[...]= 会崩
    且每个心跳复现、永久停摆。顺带把两个每心跳高频读取的计数字段（非 int）归零，避免 int() 抛错。"""
    if not isinstance(state, dict):
        return {}
    st = state.get(uid)
    if not isinstance(st, dict):
        if st is not None:
            log.warning("[主动] %s 状态子项不是对象(%s)，本帧按空状态重建", uid, type(st).__name__)
        return {}
    for _k in ("sent_today", "unreplied_out"):
        if not isinstance(st.get(_k), int):
            st[_k] = 0
    return st

def _in_pro_window(now: datetime, pc: dict) -> bool:
    def _m(s):
        try:
            h, m = s.strip().split(":")
            return int(h) * 60 + int(m)
        except Exception:
            return 0
    cur = now.hour * 60 + now.minute
    return _m(pc["window_start"]) <= cur < _m(pc["window_end"])

PRESENCE_FILE_NAME = ".sim_presence.json"

PRESENCE_TTL_SECONDS = 45

def _presence_alive(cfg, now: datetime) -> bool:
    """在场判据（2026-10-02）：窗口进程活着 = 她在场。

    主动消息只在窗口在场时生成 —— 在线陪伴语义（取代"离线补发"）：窗口关着时
    她完全不主动，既不积压也不白调 API，因此不会出现"一开窗就弹旧消息"。
    严格模式：文件缺失 / 读不到 / 时间戳过期 → 判离场（不主动）。
    """
    p = Path(cfg["bridge_dir"]) / PRESENCE_FILE_NAME
    try:
        if not p.exists():
            return False
        d = json.loads(p.read_text(encoding="utf-8-sig"))
        if not isinstance(d, dict) or not d.get("alive", True):
            return False
        ts = datetime.fromisoformat(str(d.get("ts") or ""))
        return (now - ts).total_seconds() <= PRESENCE_TTL_SECONDS
    except Exception:
        return False

def _has_unreplied(uid: str, bridge_dir: Path, max_age_hours: float = 2.0) -> bool:
    """.pending.json 中存在该联系人**最近的**未回复消息 → 不主动打扰。

    ⚠️ 2026-09-19 修正：原实现只要文件里有一条该 uid 的项就返回 True，但
      (a) .pending.json 是 **QQ bridge 的通道**，mini mode（无 bridge）下它是陈旧残留；
      (b) 它的 status 从不被改成 replied（实测 12 条**全部已回复**却仍是 unreplied，
          最早 2026-09-10）→ 一旦写入就**永久阻塞**主动发言
          （日志里"有未回复消息，跳过"累计 7592 次，最早 2026-09-06）。
      所以只认最近 max_age_hours 小时内的项 —— 本意是"他刚发消息还没回，先别打扰"，
      两小时前的旧项没有这个含义。
    """
    pf = bridge_dir / ".pending.json"
    try:
        if not pf.exists():
            return False
        pending = json.loads(pf.read_text(encoding="utf-8-sig"))
        cutoff = datetime.now() - timedelta(hours=max_age_hours)
        for x in pending:
            if str(x.get("user_id")) != uid:
                continue
            try:
                ts = datetime.fromisoformat(str(x.get("ts") or ""))
            except Exception:
                continue
            if ts >= cutoff:
                return True
    except Exception:
        log.warning("[_has_unreplied] 静默异常（原 except: pass）", exc_info=True)
    return False

def _hook_cn_grams(s, ns=(2, 3, 4)):
    """条目内连续中文片段(2/3/4字)集合——零分词依赖，用于事件簇判定。"""
    s = "".join(ch for ch in str(s) if "一" <= ch <= "鿿")
    out = set()
    for n in ns:
        for i in range(len(s) - n + 1):
            out.add(s[i:i + n])
    return out

# 事件簇停用词已外置（开源解耦 W4）：instance_lexicon.json → hook_stop3（换角色=换表）。
_HOOK_STOP3 = set(_LEX.get("hook_stop3") or [
    "在一起", "我家", "他家", "她家", "妈妈", "我妈", "他妈", "她妈",
    "学校", "食堂", "公园", "二楼", "楼上", "座位", "骑车",
    "重逢", "那天", "暑假", "寒假", "周末", "第一", "第一次",
    "主动说", "说想见", "一整天", "留一整",
])

_HOOK_STOP34 = set(["一起去", "一起到", "那一天", "这一天", "第二天", "一大早",
                    "留一整天", "摆龙门阵"])

_HOOK_FUNC_CHARS = set("了的是在有没去来上下个到着过还也就都又和与把被让给吗呢吧啊呀哦哈很最你我他她")

def _hook_event_features(item, df, pool_size, topk=8):
    """一条记忆的"事件簇特征"（v2，真实 30 条记忆标定）。

    只用 3/4 字、且只被少数几条共享的**具体片段**；2 字一律不参与连簇（'排骨/自家/二楼'偶合太多）。
    同事件被拆成的多条往往文字差异大、归一相似度 <0.6（发送前去重抓不住，实测'野蔷薇/渔夫帽/
    徒步帐/凉拌黄瓜'几对仅 0.19~0.56），但共享罕见具体专名 → 据此聚成一簇一起冷却。
    设计取向**宁紧勿松**：误聚（把不相干的事封 12h、可抽池骤减、反逼重复）危害远大于漏聚
    （漏聚还有全等+相似度+12h 窗口兜底）。返回 (主key, cluster_keys)。
    """
    grams = _hook_cn_grams(item)
    if not grams:
        return "", []
    cl = []
    for g in grams:
        ln = len(g)
        if ln == 2:
            continue  # 2字偶合率最高，不参与连簇
        d = df.get(g, 0)
        if d < 2:
            continue
        if ln == 3:
            if d > 3:
                continue
        else:  # 4字：稍宽
            if d > 4:
                continue
        if g in _HOOK_STOP3 or g in _HOOK_STOP34:
            continue
        if any(c in _HOOK_FUNC_CHARS for c in g):
            continue
        cl.append(g)
    cl.sort(key=lambda x: (-len(x), df.get(x, 0), x))  # 长字专名优先
    cluster = cl[:topk]
    key = cluster[0] if cluster else ""
    if not key:
        # 与别条无可信共享片段 → 退回独有(df=1)长片段，仅作 key（只命中自己，不会误聚）
        solo = [g for g in grams
                if len(g) >= 3 and df.get(g, 0) == 1
                and g not in _HOOK_STOP3 and g not in _HOOK_STOP34
                and not any(c in _HOOK_FUNC_CHARS for c in g)]
        if solo:
            solo.sort(key=lambda x: (-len(x), x))
            key = solo[0]
    return key, cluster

def _memory_hook_note(cfg, now=None, used=(), pick=None, cooldown_h=12.0, sim_th=0.60):
    """主动消息'记忆由头'：从共享记忆主库捞 1 条可回望的旧事/约定/里程碑。
    P0-2 只取'两人之间'的分区（里程碑/高兴的事/未完成约定），剔除「你告诉我的事」
         （那是他的事务流水，抽到只会查岗式追问；该区本属归档区，剔除不损失上下文能力）。
    P0-3 事件簇冷却：used 命中（共享稀有片段=同事件簇 / 归一全等 / 相似度≥sim_th）的候选先排除，
         超 cooldown_h 小时的记录解禁；全池都在冷却则重置。选中项写入 pick 供'真发出后'记账；
         本轮若被去重拦下不发，上层不记，下次同一由头仍可用。
    返回注记行(可能为空)；失败/无内容静默返回 ''——主动消息不强依赖它。"""
    try:
        mem_cfg = (cfg or {}).get("memory") or {}
        mf = mem_cfg.get("memory_file", "")
        if not mf or not Path(mf).exists():
            return ""
        text = Path(mf).read_text(encoding="utf-8", errors="ignore")
        _, blocks = parse_memory_blocks(text)
        # 2026-12-04：她独处的生活流水「最近的事」已从记忆主库搬到暂存区（最近几天.md）。
        #   由头池要接着读它，否则主动消息少掉「她今天过得怎样」这一整类由头。
        _mid = str(mem_cfg.get("midmem_file") or "")
        if _mid:
            try:
                _mp = Path(_mid)
                if _mp.exists():
                    # 2026-12-04：midmem 已换成原始事件池（只有 ## YYYY-MM-DD 日期节），
                    #   不再有「最近的事」功能节 ⇒ 直接按日期取最近 2 天的条目。
                    from xlib.event_pool import recent_entries as _pool_recent_entries
                    _life = [l for _d, l in _pool_recent_entries(_mp, days=2, who="我")]
                    if _life:
                        blocks = list(blocks) + [("最近的事", _life)]
            except Exception:
                log.warning("[主动] 事件池读取失败（由头池少「最近的事」）", exc_info=True)
        # 2026-12-04：里程碑已从记忆主库搬到 他\我们.md —— 由头池要接着读，否则少掉整类"回望某个节点"的由头。
        _we = str(mem_cfg.get("we_file") or "") or str(Path(mf).parent.parent / "他" / "我们.md")
        try:
            _wp = Path(_we)
            if _wp.exists():
                _wb = parse_memory_blocks(_wp.read_text(encoding="utf-8", errors="ignore"))[1]
                blocks = list(blocks) + [(_t, _b) for _t, _b in _wb if _t == "我们的里程碑"]
        except Exception:
            log.warning("[主动] 我们.md 读取失败（由头池少「我们的里程碑」）", exc_info=True)
        # 2026-12-04：约定已从记忆主库搬到 他\约定.md（只存未兑现的）—— 由头池接着读，
        #   否则主动消息少掉整类"还欠着的那件事"由头。
        _pm = str(mem_cfg.get("promise_file") or "") or str(Path(mf).parent.parent / "他" / "约定.md")
        try:
            _pp = Path(_pm)
            if _pp.exists():
                _pb = parse_memory_blocks(_pp.read_text(encoding="utf-8", errors="ignore"))[1]
                blocks = list(blocks) + [(_t, _b) for _t, _b in _pb if "约定" in _t]
        except Exception:
            log.warning("[主动] 约定.md 读取失败（由头池少「未兑现约定」）", exc_info=True)
        # 可回望分区（按价值排序）：我们的里程碑 > 高兴的事 > 约定(未完成)。
        # 2026-09-24 起不再取「你告诉我的事」。
        pool = []
        for title, body in blocks:
            if title == "我们的里程碑":
                pool = [l for l in body if l.strip().startswith("- ")] + pool
            elif title == "高兴的事":
                pool += [l for l in body if l.strip().startswith("- ")]
            elif "约定" in title:
                # 只看未完成的约定(没划线没标已完成)
                pool += [l for l in body if l.strip().startswith("- ")
                         and "~~" not in l and "已完成" not in l]
            elif title == "最近的事":
                # d(2026-10-01)：她自己的生活素材也纳入"由头池 + 冷却"。
                # 原来这类只靠整段注入裸奔、毫无登记 ⇒ 反复拿同一条当"新事"报
                # （实测 09-23「喂完鱼了缸边站着」逐字 5 次、09-30 又拿"阳台收东西"当开场）。
                # 这里剥掉"今天/昨天/前天/[前几天]/[更早]："前缀——它是相对时间，隔天就假了。
                for _l in body:
                    if not _l.strip().startswith("- "):
                        continue
                    _it = re.sub(r"^(今天|昨天|前天|今早|昨晚|\[前几天\]|\[更早\])\s*[:：]\s*", "", _l[2:].strip())
                    if len(_it) > 5:
                        # 补回 "- " 行首：下方统一 l[2:] 去前缀，否则此处纯内容会被多剥开头2字（2026-10-02 修）
                        pool.append("- " + _it)
        pool = [l[2:].strip() for l in pool if len(l.strip()) > 5]
        if not pool:
            return ""
        # 全池中文片段文档频率（事件簇聚簇用，纯本地零依赖）
        df, grams_of = {}, []
        for it in pool:
            gs = _hook_cn_grams(it)
            grams_of.append(gs)
            for g in gs:
                df[g] = df.get(g, 0) + 1
        # 只把冷却窗口内的历史记录用于排除
        fresh = []
        cutoff = None
        try:
            if now is not None:
                cutoff = now - timedelta(hours=float(cooldown_h))
        except Exception:
            cutoff = None
        for r in (used or ()):
            if not isinstance(r, dict):
                continue
            if cutoff is not None:
                try:
                    if datetime.fromisoformat(str(r.get("ts") or "")) < cutoff:
                        continue  # 已过冷却期 → 解禁
                except Exception:
                    log.warning("[_memory_hook_note] 静默异常（原 except: pass）", exc_info=True)
            fresh.append(r)

        def _cooled(it):
            gn = _pro_norm(it)
            igs = _hook_cn_grams(it)
            for r in fresh:
                rkeys = set(r.get("keys") or ([r.get("key")] if r.get("key") else []))
                if rkeys and igs.intersection(rkeys):
                    return True          # 同一事件簇（厉兵杯被拆的多条在此聚到一起）
                rn = _pro_norm(str(r.get("norm") or ""))
                if rn and gn and gn == rn:
                    return True          # 归一全等
                if rn and gn and len(gn) > 6 and len(rn) > 6 \
                        and difflib.SequenceMatcher(None, gn, rn).ratio() >= float(sim_th):
                    return True          # 高度相似的换说法
            return False

        avail = [it for it in pool if not _cooled(it)]
        if not avail:
            avail = list(pool)           # 整池都在冷却 → 重置，保证总有得可说
        item = random.choice(avail)
        key, keys = _hook_event_features(item, df, len(pool))
        if isinstance(pick, dict):
            pick["key"] = key
            pick["keys"] = keys
            pick["norm"] = _pro_norm(item)
        show = item if len(item) <= 60 else item[:60] + "…"
        return (f"- 记忆里忽然想起的一件事（可提可不提）：{show}。"
                "真人聊天本来就会莫名其妙想起一件旧事、或自己刚过的一天，不用非得有什么勾到才提——想提就自然说，像脑子里刚冒出来一样；"
                "但别像报菜单一样把条目内容原样念出来、也别一条条罗列，用你自己的话拣一两个细节带出来就行；没感觉就聊当下。")
    except Exception:
        return ""

def _cool_state_frame(sf, used, now, cooldown_h, sim_th):
    """e(2026-10-01)：状态帧「用后降温」。要注入的现状字段若最近刚被她当过开口由头，就撤掉细节
    （位置/心情留着），免得她连着几轮从同一个状态起句——实测"刚关灯躺下"连出 3 次。
    只在取料侧做，命中时注记反而更短；返回 (新帧, 本轮真用到的字段值)。"""
    if not isinstance(sf, dict):
        return sf, []
    try:
        cutoff = now - timedelta(hours=float(cooldown_h))
    except Exception:
        cutoff = None
    fresh = []
    for r in (used or ()):
        if not isinstance(r, dict):
            continue
        if cutoff is not None:
            try:
                if datetime.fromisoformat(str(r.get("ts") or "")) < cutoff:
                    continue
            except Exception:
                log.warning("[_cool_state_frame] 静默异常（原 except: pass）", exc_info=True)
        fresh.append(r)
    out, used_vals = dict(sf), []
    for k in ("正在做",):
        v = str(sf.get(k) or "").strip()
        if not v:
            continue
        gn = _pro_norm(v)
        hit = False
        for r in fresh:
            rn = _pro_norm(str(r.get("norm") or ""))
            if not rn or not gn:
                continue
            if gn == rn or (len(gn) > 6 and difflib.SequenceMatcher(None, gn, rn).ratio() >= float(sim_th)):
                hit = True
                break
        if hit:
            out.pop(k, None)
            log.info(f"[主动] 状态帧降温: 撤「{k}」= {v[:24]}")
        else:
            used_vals.append(v)
    return out, used_vals

def _pro_filter_persona_for_proactive(ps):
    """e(2026-10-01)：主动线只拿"这两天的日子"当话题库 —— 把「最近的事」里 前天/[前几天]/[更早]
    的条目从这份人格里剔掉（实测：前天的看星素材被说成"刚在阳台又站了会儿"）。
    只过滤主动线副本、不动被动回复；剔掉即省 token，不新增任何字。"""
    if not ps:
        return ps
    try:
        return re.sub(r"^- (?:前天|\[前几天\]|\[更早\])：.*(?:\n|$)", "", ps, flags=re.M)
    except Exception:
        return ps

def _proactive_note(uid, nick, hist_recs, pc, now, cfg=None, recent_raw=(), hook_used=(), hook_pick=None):
    """主动开场场景的环境注记：真实时间 + 上次聊到哪 + 开口要求 + 记忆由头 + 天气情境"""
    recs = _iter_ts(hist_recs)
    in_ts = [t for t, d, m in recs if d != "out"]
    out_ts = [t for t, d, m in recs if d == "out"]
    now_str = f"{now:%Y-%m-%d} {WEEK_CN[now.weekday()]} {now:%H:%M}"
    lines = [
        "## 当前真实时间（权威信息，优先级最高）",
        f"现在真实时间：{now_str}（绝对准确）",
        "",
    ]
    # 状态帧注记：主动开口同样以状态帧为权威现状（位置/正在做/心情/约定），
    # 与被动回复路径同一纪律——变了要口语交代并用 state 字段同步，禁止无声漂移
    try:
        _sf = load_state_frame(uid)
        _sf_cool, _sf_used = _cool_state_frame(_sf, hook_used, now,
                                               pc.get("hook_cooldown_hours", 12),
                                               pc.get("hook_sim", 0.60))
        if isinstance(hook_pick, dict) and _sf_used:
            hook_pick["state_used"] = _sf_used      # 真发出后由 _pro_record_attempt 记进同一套冷却
        sf_note = state_frame_note(_sf_cool, uid)
        if sf_note:
            lines.append(sf_note)
            lines.append("")
    except Exception as e:
        log.warning(f"[状态帧] 主动注记失败: {e}")
    # 你自己上一条消息距今（2026-10-05）：主动开口同样要知道"距上次说话只过了多久"，
    # 否则会把 5 分钟前的"刚吃完"直接推成"躺床上等睡"（16:57 实测就走这条线）。
    if out_ts:
        _last_out = max(out_ts)
        if (now - _last_out).total_seconds() >= 10:
            lines.append(f"- 你自己上一条消息是{fmt_ago_precise(_last_out, now)}发出的 —— 真实时间只过了这么久")
            lines.append("")
    lines += [
        "## 主动消息场景（重要）",
        f"此刻 {nick} 没有给你发来新消息，是你主动想找 ta 说话。",
    ]
    # 记忆由头（2026-09-09 新增：从共享记忆库捞一件可回望的旧事，让主动开口有'想念'感）
    try:
        hook = _memory_hook_note(cfg, now, used=hook_used, pick=hook_pick,
                                 cooldown_h=pc.get("hook_cooldown_hours", 12),
                                 sim_th=pc.get("hook_sim", 0.60))
        if hook:
            lines.append(hook)
    except Exception:
        log.warning("[_proactive_note] 静默异常（原 except: pass）", exc_info=True)
    # 日历（2026-09-29 新增：农历/节气/节日 —— 见 get_calendar_note；治"节日当未来"）
    try:
        _cal = get_calendar_note(now)
        if _cal:
            lines.append("")
            lines.append("## 日历（自然参考：可随口带出也可不提）")
            lines.append(_cal)
    except Exception:
        log.warning("[_proactive_note] 静默异常（原 except: pass）", exc_info=True)
    # 天气情境（2026-09-09 新增：所在地下雨/变天时主动消息可自然关心）
    # 2026-11-01 改：布尔提示 → 此刻一句 + 「下过且已停」括号背景，防主动消息把「此刻」当「全天」。
    try:
        wx = get_weather_note(now, allow_fetch=False)  # 只读缓存，绝不阻塞本次回复
        _facts = get_today_facts_note(now)
        if wx or _facts:
            lines.append("")
            lines.append("## 环境·天气（你自己所在地，只管你自己）")
            if wx:
                lines.append(wx)
            if _facts:
                lines.append(_facts)
            lines.append(WX_HARD_RULE)   # A7（2026-11-13）：注记不授权把「远处有雨」说成正在下
            lines.append("- 若今天下过雨/正在变天，可自然带一句关心，别硬凑。")
    except Exception:
        log.warning("[_proactive_note] 静默异常（原 except: pass）", exc_info=True)
    # 里程碑回望情境（2026-09-09 新增：本自然月/上月有里程碑 → 主动开口可自然带出"X个月了"类话）
    # ⚠️ 2026-09-24 去掉示例措辞：原文写过"'快满一个月了/在一起一个月啦'这类话是自然的，可用"
    #    → 模型直接照抄成台词（她开口就是"快满一个月了"，可实际已在一起一年多）。
    #    原则：prompt 里不放会随日期波动的具体措辞当例子（周期/天数/周年这类），只给事实 + 自由度。
    try:
        mem_cfg = (cfg or {}).get("memory") or {}
        _mf = mem_cfg.get("memory_file", "")
        # 2026-12-04：里程碑已搬到 他\我们.md（原读记忆主库，搬走后这里会永远为空 → 日历提醒整块失效）
        _wef = str(mem_cfg.get("we_file") or "") or (str(Path(_mf).parent.parent / "他" / "我们.md") if _mf else "")
        if _wef and Path(_wef).exists():
            _txt = Path(_wef).read_text(encoding="utf-8", errors="ignore")
            _, _blks = parse_memory_blocks(_txt)
            _hits = []
            for _t, _b in _blks:
                if _t != "我们的里程碑":
                    continue
                for _l in _b:
                    _m = re.match(r"-\s*(\d{4})\.(\d{1,2})\s+(.*)", _l.strip())
                    if not _m:
                        continue
                    _mon = int(_m.group(2))
                    if _mon == now.month or _mon == (now.month - 1 or 12):
                        _hits.append(f"{_m.group(2)}月·{_m.group(3).strip()[:30]}")
            if _hits:
                lines.append("- 日历事实（仅供你参考，不是让你说什么）：最近一个月里有里程碑（" + "；".join(_hits[:2]) + "）。"
                             "要不要提起、怎么提起，你自己拿主意——别为了提而提。")
    except Exception:
        log.warning("[_proactive_note] 静默异常（原 except: pass）", exc_info=True)
    _imp = important_date_note(now)          # 重要日子表（2026-10-05）
    if _imp:
        lines.append(_imp)
    if in_ts:
        last_in = max(in_ts)
        gap = fmt_span(last_in, now)
        last_msg = ""
        for t, d, m in recs:
            if d != "out" and t == last_in:
                last_msg = m
                break
        lines.append(f"- 你们上次聊天是 {gap} 前（约 {last_in:%H:%M}），对方最后说：{last_msg[:60]}")
    if out_ts:
        lines.append(f"- 你上一次开口是 {fmt_span(max(out_ts), now)} 前")
    lines += [
        "要求（必须遵守）：",
        "1. 以你一贯的人设口吻自然开启话题，像真人想起对方一样，禁止任务汇报感；",
        "2. 严禁出现'系统/主动/生成/消息/模型/测试'等字眼，也不要解释'为什么突然发消息'；",
        "3. 单条为主、短而自然（10~40 字），最多 " + str(pc["max_replies"]) + " 条；",
        "   可以接着上次没聊完的话题、分享此刻身边的小事、或一句走心的关心/想念；",
        "4. 允许用'在吗/在干嘛/吃饭没'这类日常搭话自然开头，像真人想起对方一样，不必每次都找正式话题；",
        "   但最好顺势带点由头——结合你记得的关于 ta 的事（约定/近况/上次没聊完的），或分享你此刻身边正发生的小事、心情、刚看到的东西；",
        "5. 若此刻确实无话可说，一句轻轻的问候/想念也可以，别硬编。",
    ]
    _recent = [str(x) for x in (recent_raw or []) if str(x).strip()][-int(pc.get("recent_show_n", 4)):]
    if _recent:
        lines.append("6. 你最近已经主动对 ta 说过这些（原话）：" + "；".join(f"「{x}」" for x in _recent))
        lines.append("   这些事/这些问句最近说过了——禁止再提、禁止换句式追问同一件；若里面有提问也别再追，等 ta 回。说件此刻全新的小事，没有就只发一句轻问候。")
    return "\n".join(lines)

def _last_turn_is_bye(text: str) -> bool:
    """粗略判断我方最后一条是否已是明确道别/收尾（若是就不再续话）"""
    t = str(text or "").strip()
    if not t:
        return False
    BYE = ("晚安", "拜拜", "再见", "先睡", "去睡", "不聊了", "下了", "撤了", "先忙", "去忙",
           "上班", "上课", "先走", "下次聊", "回头聊", "明天说", "嗯嗯晚安", "睡啦", "挂了")
    return any(k in t for k in BYE)

_PRO_LEAVE_HINT = (
    "上课去", "开会去", "上班去", "去开会", "值班去", "加班去", "出任务去",
    "去忙", "先忙", "忙去了", "干活去", "洗澡去", "吃饭去", "睡觉去", "睡了", "去睡",
    "晚安", "拜拜", "拜了", "先下", "下了", "撤了", "先走了", "回见",
    # 2026-11-29 补：原表漏了日常高频离场词，导致「马上检查去了 晚点聊哈」判不成离场
    #   → 16:39 刚道别 15 分钟就续话追问（实测：11-29 对话）。这几条与既有「去忙/上班/上课」
    #   同性质、同风险等级，只抑制主动线（handle_batch 不看 left，被动回复不受影响）。
    #   ⚠️ 刻意不用裸词「开会」：长段倾诉里夹着「突然要开会」这类词会被误判成离场，
    #   故一律用带方向的搭配。
    "晚点聊", "先不聊", "回聊",
    "开个会", "开会了", "在开会", "要开会",
)

_PRO_RETURN_HINT = (
    "回来了", "刚回来", "到家了", "结束了", "完事了", "练完了", "下课了", "下班了",
    "醒了", "回来啦",
    # 2026-11-29 补：与上面新增离场词配对——先判回归再判离场，避免「检查完了/点完名了」
    #   被当成离场而长期静默。
    "检查完", "开完会", "会开完", "回来咯", "才回来",
)

def _pro_in_leaving(text) -> bool:
    """对方(in)最后一句是否声明离场/道别；含回归词（回来了/练完了）不算。只看 in，纯本地。"""
    t = str(text or "").strip()
    if not t:
        return False
    if any(k in t for k in _PRO_RETURN_HINT):
        return False
    return any(k in t for k in _PRO_LEAVE_HINT)

def _pro_norm(text) -> str:
    """去重归一：剥 CQ 码/空白/标点/表情，只留汉字字母数字。"""
    t = re.sub(r"\[CQ:[^\]]*\]", "", str(text or ""))
    return "".join(ch for ch in t if ("\u4e00" <= ch <= "\u9fff") or ch.isalnum())

def _pro_is_dup(text, recent_norm, sim_th) -> bool:
    """与最近已发任一重复：全等；长句再看子串包含/相似度；短词(≤6字)只认全等防误杀。"""
    a = _pro_norm(text)
    if not a:
        return False
    for b0 in recent_norm or []:
        b = _pro_norm(b0)
        if not b:
            continue
        if a == b:
            return True
        if len(a) <= 6 or len(b) <= 6:
            continue
        if a in b or b in a:
            return True
        if difflib.SequenceMatcher(None, a, b).ratio() >= float(sim_th):
            return True
    return False

def _pro_record_attempt(st, today, replies, pc, now, hook_pick=None):
    """一次主动尝试后更新 state。
    发出(replies非空)：沿用原 按批 sent_today+1 / last_ts，另加 无回应计数(按实际条数)+最近文本；
    没发成(去重全撞/空/失败)：只把 last_ts 顶到现在做时间节流，避免下心跳立刻重试（不计数、不发空炮）。
    原日限/间隔/概率语义不变。"""
    st["last_ts"] = now.isoformat()
    if replies:
        st["day"] = today
        st["sent_today"] = int(st.get("sent_today", 0)) + 1
        st["unreplied_out"] = int(st.get("unreplied_out", 0)) + len(replies)
        raw = list(st.get("recent_raw") or [])
        tss = list(st.get("recent_ts") or [])
        if len(tss) != len(raw):          # 兼容旧 state（无时间戳）：按"现在"回填
            tss = [now.isoformat()] * len(raw)
        raw.extend(anchor_rel_time(str(x), now.date()) for x in replies)   # 2026-10-02 锚定：主动消息入池前换算相对时间词
        tss.extend([now.isoformat()] * len(replies))
        # b(2026-10-01)：比对窗口从"最近 N 条"改为"最近 recent_window_h 小时"+硬上限——
        # 原按条数会在跨时段时把旧记录挤出去（实测 09-30「哪号过来」跨 8.5h 就漏了）。
        # 注意：这只影响本地比对列表，_recent 注入给模型的仍固定 recent_show_n 条。
        try:
            _cut = now - timedelta(hours=float(pc.get("recent_window_h", 12.0)))
            _keep = []
            for _t, _x in zip(tss, raw):
                try:
                    if datetime.fromisoformat(str(_t)) >= _cut:
                        _keep.append((_t, _x))
                except Exception:
                    _keep.append((_t, _x))
        except Exception:
            _keep = list(zip(tss, raw))
        _keep = _keep[-int(pc.get("recent_max", 40)):]
        st["recent_ts"] = [t for t, _ in _keep]
        st["recent_raw"] = [x for _, x in _keep]
        # P0-3 由头冷却记账：只有真发出去才记本轮喂过的记忆由头（被去重全拦/空/失败都不进此分支）
        _hp = hook_pick if isinstance(hook_pick, dict) else {}
        if _hp.get("norm") or _hp.get("state_used"):
            hr = [r for r in (st.get("hook_recent") or []) if isinstance(r, dict)]
            try:
                _cut = now - timedelta(hours=float(pc.get("hook_cooldown_hours", 12)))
                hr = [r for r in hr
                      if datetime.fromisoformat(str(r.get("ts") or "")) >= _cut]
            except Exception:
                log.warning("[_pro_record_attempt] 静默异常（原 except: pass）", exc_info=True)
            if _hp.get("norm"):
                hr.append({"key": _hp.get("key", ""),
                           "keys": list(_hp.get("keys") or []),
                           "norm": _hp.get("norm", ""),
                           "ts": now.isoformat()})
            # e(2026-10-01)：状态帧里当过开口场景的字段也登记（同一套冷却）
            for _sv in (_hp.get("state_used") or []):
                _sv = str(_sv).strip()
                if _sv:
                    hr.append({"key": "", "keys": [], "norm": _pro_norm(_sv),
                               "ts": now.isoformat()})
            st["hook_recent"] = hr[-int(pc.get("hook_recent_max", 15)):]
    return st

def _followup_note(uid, nick, hist_recs, pc, now, cfg=None, recent_raw=(), hook_used=(), hook_pick=None):
    """对话内续话注记：刚聊完还没道别,对方沉默了几分钟 → 补一句/开新话题/体面收尾。
    口吻与'久别主动'完全不同：这是对话的延续,不是想念后的重新联系。"""
    recs = list(_iter_ts(hist_recs))
    now_str = f"{now:%Y-%m-%d} {WEEK_CN[now.weekday()]} {now:%H:%M}"
    lines = [
        "## 当前真实时间（权威信息，优先级最高）",
        f"现在真实时间：{now_str}（绝对准确）",
        "",
        "## 对话内续话场景（重要：区别于'久别想念'）",
        f"你和 {nick} 刚才还在聊，气氛正常没有闹别扭，但 ta 已经几分钟没发新消息了，也没说结束/晚安。",
        "这时你有三种自然的做法，选一种：",
        "1. 顺着刚才的话再补一句（想到的补充/追问/打趣），像真人聊天意犹未尽时补一句；",
        "2. 开个自然的新话题（你此刻想到的、身边发生的小事、之前约好的事）；",
        "3. 若确实聊完了，就体面收个尾——自然地结束这次对话：交代一句你去做什么、或让他先去忙，让对话有交代地停下来，别悬着。",
        "不要：不告而别（他最后一条你已回过、对话没结束就不该无声消失）；不要解释'为什么突然说话'；",
        "不要用'在吗''在干嘛'生硬重开（刚才还在聊,不需要这样开场）；别翻旧账、别质问他为什么不回。",
        "⚠️ 以上每种做法的具体话术都要随当下心情和语境现场组织——不许套固定句子、不许重复用过的说法，像真人每次随口说的一样不重样。",
    ]
    # 状态帧
    try:
        sf_note = state_frame_note(load_state_frame(uid), uid)
        if sf_note:
            lines.append("")
            lines.append(sf_note)
    except Exception as e:
        log.warning(f"[状态帧] 续话注记失败: {e}")
    # 记忆由头（可作新话题素材）
    try:
        hook = _memory_hook_note(cfg, now, used=hook_used, pick=hook_pick,
                                 cooldown_h=pc.get("hook_cooldown_hours", 12),
                                 sim_th=pc.get("hook_sim", 0.60))
        if hook:
            lines.append("")
            lines.append(hook)
    except Exception:
        log.warning("[_followup_note] 静默异常（原 except: pass）", exc_info=True)
    # 日历（2026-09-29 新增：农历/节气/节日 —— 见 get_calendar_note；治"节日当未来"）
    try:
        _cal = get_calendar_note(now)
        if _cal:
            lines.append("")
            lines.append("## 日历（自然参考：可随口带出也可不提）")
            lines.append(_cal)
    except Exception:
        log.warning("[_followup_note] 静默异常（原 except: pass）", exc_info=True)
    # 天气情境（2026-11-01 改：布尔提示 → 此刻一句 + 「下过且已停」括号背景）
    try:
        wx = get_weather_note(now, allow_fetch=False)  # 只读缓存，绝不阻塞本次回复
        _facts = get_today_facts_note(now)
        if wx or _facts:
            lines.append("")
            lines.append("## 环境·天气（你自己所在地，只管你自己）")
            if wx:
                lines.append(wx)
            if _facts:
                lines.append(_facts)
            lines.append(WX_HARD_RULE)   # A7（2026-11-13）：注记不授权把「远处有雨」说成正在下
            lines.append("- 若今天下过雨/正在变天，可自然带一句关心，别硬凑。")
    except Exception:
        log.warning("[_followup_note] 静默异常（原 except: pass）", exc_info=True)
    lines += [
        "",
        "要求：",
        "1. 以你一贯人设口吻，自然得像继续聊天，禁止任务汇报感；",
        "2. 严禁出现'系统/主动/生成/消息/模型/测试'等字眼，也不要解释'为什么又说话'；",
        "3. 短而自然（5~30 字），最多 " + str(pc["max_replies"]) + " 条；",
        "4. 如果觉得真没什么好说的，选'体面收尾'也可以——不是每轮都必须续出新话题。",
    ]
    _recent = [str(x) for x in (recent_raw or []) if str(x).strip()][-int(pc.get("recent_show_n", 4)):]
    if _recent:
        lines.append("5. 你最近已经主动对 ta 说过这些（原话）：" + "；".join(f"「{x}」" for x in _recent))
        lines.append("   这些事/这些问句最近说过了——禁止再提、禁止换句式追问同一件；若里面有提问也别再追，等 ta 回。要续就说件全新的小事，否则选体面收尾。")
    return "\n".join(lines)

def _dedupe_batch_replies(replies, sim_th=0.82):
    """批内自去重（2026-09-30 修「同一句吐两遍」）。
    实测 09-30 20:49：同一批 4 条 = A,B,A,B（逐条间隔 1 秒）—— 温度 1 下模型自我复读。
    主动发言线早有 _pro_is_dup 闸门，常规回复线一直没有。尺子沿用项目 dedup_similarity=0.82。
    只做「同一批内部」去重，不跨轮（跨轮的内容复读是另一个问题，别混）。"""
    kept, seen = [], []
    for x in replies or []:
        n = re.sub(r"\s+", "", str(x))
        if any(n == y or (len(n) > 3 and sim_ratio(n, y) >= float(sim_th)) for y in seen):
            log.info(f"[回复] 批内去重丢弃: {str(x)[:24]}")
            continue
        seen.append(n)
        kept.append(x)
    return kept
