# -*- coding: utf-8 -*-
"""时效层：规范断言台账（派生、可重建的索引）+ 提取器 + upsert/裁决 + 视图构建。

设计裁决以 `工程文档\\时效层设计纪要-20261004\\设计纪要.md`（冻结版）为准。

铁律（违反即退回）：
- 台账是【从流水派生、可随时重建的索引文件】，不是新的权威存储；回滚＝删文件。
- 人工固定区不参与重建、不被覆盖、不回写（见台账文件头 _note 与 built_from）。
- 重建只走「构建到临时文件 → 加锁原子替换」，绝不 in-place merge。
- 单写入管道：持久流水档 + 状态帧档 两条上游喂【同一个提取器 + 同一个 upsert 路径】，
  差异只在 source 标签。
- 锁（进程内 RLock + msvcrt 文件锁兜底）只护 durable / fixed_event 提取路径；
  ephemeral 不入锁；每轮回复路径不新增任何锁/同步点（本模块不被 brain 每轮路径引用）。
- 本模块零第三方依赖（仅标准库）。
"""
import hashlib
import json
import os
import re
import threading
from datetime import date, datetime
from pathlib import Path

try:
    import msvcrt  # Windows 文件锁（跨进程兜底）；不可用时降级为进程内线程锁
except Exception:  # pragma: no cover
    msvcrt = None

from xlib.common import BASE_DIR, ROOT, anchor_rel_time
from xlib.instance_lexicon import load_lexicon

_LEX = load_lexicon()
import logging
log = logging.getLogger("timeliness")

# ---------------- 路径与常量 ----------------

LEDGER_PATH = BASE_DIR / "memories" / "timeliness_ledger.json"
REGISTRY_PATH = BASE_DIR / "memories" / "aspect_registry.json"
FRAME_LOG_PATH = BASE_DIR / "memories" / "state_frame_log.jsonl"

NAMESPACES = ("ephemeral", "durable", "fixed_event")
EPHEMERAL_KEYS = ("doing_now", "mood_now", "location_now")  # 本轮结构保留、不接线

# 来源优先级（高→低）。提取器产出 他亲口说 / 她自己的旧台词 / 流水事实（帧）。
# 「入网归一」2026-12-07 加：入网模型判出来的锚点槽行，与「他行为透露」同级 ——
#   低于他亲口说（原话该压过归一），高于她自己的旧台词（随口一句"缸挪阳台了"要能覆盖旧值）。
SOURCE_LEVELS = {"他亲口说": 4, "他行为透露": 3, "入网归一": 3, "流水事实": 2, "她自己的旧台词": 1}

# 状态断言标记：durable 行内出现别名 且 出现任一标记 才视为状态断言（事件型不受此限）
# 用短语不用单字：避免「养鱼」「早上好」这类非断言误伤（宁漏勿噪，漏掉的行会被更高权威行覆盖）
STATE_MARKERS = ("痛", "疼", "没事", "酸", "胀", "复发", "老毛病", "不老实", "叫唤",
                 "痊愈", "恢复", "好了", "刚好", "还好", "伤", "遭不住")

# 疑问句/非断言跳过标记（粗启发，宁漏勿噪；漏掉的行会被更高权威行覆盖）
QUESTION_HINTS = ("？", "?", "吗", "吧", "咋", "怎么", "什么", "啥", "疼不疼", "跑不跑", "没闹", "什么样", "还疼着")

FIXED_EVENT_HINTS = ("生日", "纪念日", "接力", "万米", "比赛", "奖", "初吻", "表白",
                     "露营", "看雪", "瀑布", "里程碑", "军训", "报到", "毕业") + \
                    tuple(_LEX.get("fixed_event_hints") or ())

POSITIVE_HINTS = ("好了", "不疼", "不痛", "没事", "痊愈", "恢复", "稳定", "正常", "刚好")
NEGATIVE_HINTS = ("还疼", "还痛", "痛", "疼", "酸", "胀", "老毛病", "不老实", "叫唤", "难受", "复发", "没好", "没养好")

_MONOTONIC_ASPECTS = ("relationship_stage",)  # 关系阶段只进不退

# 2026-12-07：锚点槽的固定 state_key（与 memory_ingest._prompt「锚点槽」那条纪律一一对应）。
# 为什么走 state 而不是新开字段：入网模型本来就要判"现在有状态、以后会变化"，
#   chain.render.active 又要求是 40 字内的短句 —— 正好是锚点要的值形态，不必再加字段。
# 改这里必须同步改 prompt 里那三行，否则模型输出的 key 对不上，槽永远是空的。
ANCHOR_STATE_KEYS = dict(_LEX.get("anchor_state_keys") or {})

# 手工补录的状态型 aspect（召回库 keys 是事件/身份键；膝/开学/关系阶段这类状态键按设计 §3.3 人工精修补录）
# 框架只内置通用条目；实例专属的生活锚点（位置/养什么/作息/伤病等）外置到
# instance_lexicon.json → timeliness_seed，换角色=换数据、缺失回退内置。
# anchor_slot=True 是闸门：只有带这个标记的 aspect 会被 sync_anchor_file 回写锚点文件；
# anchor_line 是锚点文件里的实体名（行首 `- 实体名：` 用它匹配），与 canonical 分开。
_DEFAULT_SEED = [
    {"id": "relationship_stage", "canonical": "关系阶段", "aliases": ["关系阶段", "感情阶段"],
     "namespace": "durable", "who": "我们", "merge_rule": "latest_wins", "default_ttl_hint": "长",
     "built_from": "manual_seed", "reason": "帧的「关系阶段」维度落台账"},
]
MANUAL_SEED = _DEFAULT_SEED + list(_LEX.get("timeliness_seed") or [])

# bootstrap_registry 合并 MANUAL_SEED 时允许 seed 覆盖的字段白名单。
# 2026-12-07：加 anchor_slot / anchor_line / retired —— 否则重建注册表时
#   锚点槽标记会被静默丢掉，sync_anchor_file 就再也找不到该回写哪一行。
_SEED_FIELDS = ("namespace", "who", "merge_rule", "default_ttl_hint",
                "anchor", "anchor_label", "anchor_slot", "anchor_line", "retired",
                "force_new")


# ---------------- 基础工具 ----------------

def slug(key):
    return re.sub(r"[\s，。、/\\（）()]+", "_", str(key)).strip("_") or "k"


def resolve_cfg(cfg):
    """把 brain_config.json 里的 {ROOT} 占位符解析成绝对路径（与 brain 运行期一致）。"""
    if not isinstance(cfg, dict):
        return cfg
    out = {}
    for k, v in cfg.items():
        if isinstance(v, str) and "{ROOT}" in v:
            out[k] = v.replace("{ROOT}", str(ROOT))
        elif isinstance(v, dict):
            out[k] = resolve_cfg(v)
        else:
            out[k] = v
    return out


def _atomic_write_json(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(str(tmp), str(path))


# ---------------- 台账锁 ----------------

_LOCK = threading.RLock()


class _ledger_guard:
    """台账锁：进程内 RLock ＋ msvcrt 文件锁（跨进程兜底）。
    只护 durable / fixed_event 路径；ephemeral 不入锁。"""

    def __init__(self):
        self._fh = None

    def __enter__(self):
        _LOCK.acquire()
        if msvcrt is not None:
            try:
                lf = LEDGER_PATH.with_name("timeliness_ledger.lock")
                lf.parent.mkdir(parents=True, exist_ok=True)
                fh = open(lf, "a+b")
                fh.seek(0)
                if fh.read(1) == b"":
                    fh.write(b"\0")
                    fh.flush()
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
                self._fh = fh
            except Exception:
                try:
                    if self._fh is not None:
                        self._fh.close()
                except Exception:
                    log.warning("[__enter__] 静默异常（原 except: pass）", exc_info=True)
                self._fh = None
        return self

    def __exit__(self, *a):
        if self._fh is not None:
            try:
                self._fh.seek(0)
                msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
            except Exception:
                log.warning("[__exit__] 静默异常（原 except: pass）", exc_info=True)
            try:
                self._fh.close()
            except Exception:
                log.warning("[__exit__] 静默异常（原 except: pass）", exc_info=True)
            self._fh = None
        _LOCK.release()


# ---------------- 身份注册表 bootstrap（D3） ----------------

def _namespace_for_key(key):
    if key in ("心情", "正在做", "位置"):
        return "ephemeral"
    if re.search(r"\d{1,2}月\d{1,2}日", key):   # 具体日期键（如「11月8日」）＝锚定事件
        return "fixed_event"
    if any(h in key for h in FIXED_EVENT_HINTS):
        return "fixed_event"
    return "durable"


def _ttl_hint_for_key(key, ns):
    if ns == "ephemeral":
        return "短"
    if any(h in key for h in _LEX.get("ttl_long_hints") or ("关系", "阶段", "家庭", "妈", "纪念")):
        return "长"
    return "中"


def _who_map(who):
    return {"he": "他", "me": "我", "both": "我们"}.get(who, "我们")


def bootstrap_registry(recall_path, out_path=None):
    """从 记忆网络.json（44 条）离线派生身份注册表（零模型调用、幂等）。
    - 去重 keys[] → 每个唯一键一个 aspect；重复键聚合 linked_recall_ids（不合并语义）。
    - 显式手工补录 MANUAL_SEED（状态型 aspect，按设计 §3.3 人工精修补录）。
    - 不修改召回库文件；召回回链只写在本注册表侧。"""
    recall = {}
    try:
        recall = json.loads(Path(recall_path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        recall = {}
    entries = recall.get("memories", [])
    aspects = {}
    order = []
    for e in entries:
        for key in e.get("keys") or []:
            key = str(key).strip()
            if not key:
                continue
            aid = "k_" + slug(key)
            ns = _namespace_for_key(key)
            if aid not in aspects:
                aspects[aid] = {
                    "id": aid, "canonical": key, "aliases": [key],
                    "namespace": ns, "value_type": "text",
                    "merge_rule": "append_only" if ns == "fixed_event" else "latest_wins",
                    "default_ttl_hint": _ttl_hint_for_key(key, ns),
                    "who": _who_map(e.get("who")),
                    "linked_recall_ids": [e.get("id")],
                    "built_from": "recall",
                }
                order.append(aid)
            else:
                if e.get("id") not in aspects[aid]["linked_recall_ids"]:
                    aspects[aid]["linked_recall_ids"].append(e.get("id"))
                if key not in aspects[aid]["aliases"]:
                    aspects[aid]["aliases"].append(key)
    # 手工补录（与召回派生 aspect 合并，不重复建）
    for seed in MANUAL_SEED:
        target = None
        # force_new：集合型槽不能按别名并进个体槽——
        #   个体的状态（活着/多大）和集合的构成（哪几条鱼）是两件事，并了就只能表达一件。
        if not seed.get("force_new"):
            for aid in order:
                if seed["canonical"] in aspects[aid]["aliases"] or aspects[aid]["canonical"] in seed["aliases"]:
                    target = aid
                    break
        if target is None:
            aid = seed["id"]
            aspects[aid] = dict(seed)
            order.append(aid)
        else:
            for k, v in seed.items():
                if k == "aliases":
                    for a in v:
                        if a not in aspects[target]["aliases"]:
                            aspects[target]["aliases"].append(a)
                elif k in _SEED_FIELDS:
                    aspects[target][k] = v
                if seed.get("built_from") != aspects[target].get("built_from"):
                    aspects[target]["built_from"] = "recall+seed"
    # 疑似同义键（待归并队列：只报告，不合并）
    suspects = []
    for i in range(len(order)):
        for j in range(i + 1, len(order)):
            a, b = aspects[order[i]]["canonical"], aspects[order[j]]["canonical"]
            if a in b or b in a:
                suspects.append((order[i], order[j], "包含"))
            elif len(a) >= 2 and len(b) >= 2 and any(a[p:p + 2] in b for p in range(len(a) - 1)):
                suspects.append((order[i], order[j], "二字重叠"))
    registry = {
        "_note": "身份注册表（派生件）。人工固定区不参与重建、不被覆盖、不回写。重复运行幂等。",
        "schema_version": 1,
        "built_from": "companion-ui/记忆/记忆网络.json (recall keys -> aspects)",
        "built_at": "2026-10-04",
        "aspect_count": len(order),
        "suspect_synonyms": [{"a": s[0], "b": s[1], "why": s[2]} for s in suspects],
        "aspects": [aspects[a] for a in order],
    }
    if out_path is not None:
        _atomic_write_json(out_path, registry)
    return registry


_registry_cache = {"data": None, "mtime": 0}
_RECALL_FILE = ROOT / "companion-ui" / "记忆" / "记忆网络.json"


def _merge_missing_seeds(reg, out_path=None):
    """注册表里缺了 MANUAL_SEED 的槽（新实例首次生成 / 用户后改词表）→ 补齐并落盘。
    否则锚点体检会把 ANCHOR_STATE_KEYS 里这些槽误报成「映射断裂」。"""
    if not isinstance(reg, dict):
        return reg
    aspects = reg.get("aspects") if isinstance(reg.get("aspects"), list) else []
    ids = {str(a.get("id") or "") for a in aspects if isinstance(a, dict)}
    added = []
    for seed in MANUAL_SEED:
        sid = str(seed.get("id") or "")
        if sid and sid not in ids:
            aspects.append(dict(seed))
            added.append(sid)
    if added:
        reg["aspects"] = aspects
        reg["aspect_count"] = len(aspects)
        if out_path is not None:
            try:
                _atomic_write_json(out_path, reg)
            except Exception:
                log.warning("[timeliness] 补充注册表种子失败", exc_info=True)
    return reg


def load_registry(path=None):
    path = Path(path or REGISTRY_PATH)
    try:
        mt = path.stat().st_mtime
        if _registry_cache["data"] is not None and _registry_cache["mtime"] == mt:
            return _registry_cache["data"]
        data = json.loads(path.read_text(encoding="utf-8"))
        data = _merge_missing_seeds(data, path if path == REGISTRY_PATH else None)
        _registry_cache.update(data=data, mtime=path.stat().st_mtime)
        return data
    except Exception:
        # 新实例还没有 aspect_registry.json（派生件不在仓库里）→ 按记忆网络 + 词表种子自动补建一次
        if path == REGISTRY_PATH:
            try:
                data = bootstrap_registry(_RECALL_FILE, out_path=REGISTRY_PATH)
                _registry_cache.update(data=data, mtime=REGISTRY_PATH.stat().st_mtime)
                return data
            except Exception:
                log.warning("[timeliness] 自动初始化注册表失败（已忽略）", exc_info=True)
        return {"aspects": []}


def _aspects_for_extract():
    reg = load_registry()
    if reg.get("aspects"):
        return reg["aspects"]
    return list(MANUAL_SEED)  # 注册表缺失时退化为内置种子（不落盘）


# ---------------- 提取器（上游：流水档＋状态帧档） ----------------

_MSG_RE = re.compile(r"^\[(\d{1,2}:\d{2})\]\s*([^:：]+?)\s*[:：]\s*(.+)$")
_SEC_RE = re.compile(r"^##\s*(\d{4})-(\d{2})-(\d{2})")


def _clean_line(text):
    text = re.sub(r"\[CQ:[^\]]*\]", "", text)      # CQ 段
    text = re.sub(r"[（(][^）)]*[）)]", "", text)     # 舞台指示
    return text.strip(" \t-")


def _is_question(text):
    return any(q in text for q in QUESTION_HINTS)


def _clauses_with_alias(text, alias):
    parts = re.split(r"[，。！？；、\s]+", text)
    keep = [p for p in parts if alias in p]
    return "，".join(keep) if keep else ""


def _polarity(value):
    pos = any(p in value for p in POSITIVE_HINTS)
    neg = any(n in value for n in NEGATIVE_HINTS)
    if pos and not neg:
        return 1
    if neg and not pos:
        return -1
    return 0


def _polarity_flip(a, b):
    pa, pb = _polarity(a), _polarity(b)
    return pa != 0 and pb != 0 and pa != pb


def _iter_flow_files(cfg):
    """基名档在前 ＋ 当月档（与基名档同目录的 QQ聊天记录-*.md，排除 .bak 与基名档自身）。
    2026-10-04 实测：当月档在 api_brain\\memories\\QQ聊天记录-202610.md，
    而 history_dir 是聊天 jsonl 目录（角色聊天记录目录）——不要在错误目录找流水档。"""
    files = []
    base = (cfg.get("memory") or {}).get("archive_file")
    if base:
        bp = Path(base)
        files.append(bp)
        if bp.parent.exists():
            for p in sorted(bp.parent.glob("QQ聊天记录-*.md")):
                if p.name.endswith(".bak") or p.name == bp.name:
                    continue
                files.append(p)
    return files


def extract_events(cfg, start=None, end=None):
    """流水档（基名＋当月）＋ 状态帧档 → 原始事件行（未裁决、未折叠）。
    返回按 observed_at 有序的 rows 列表。零模型调用、只读。"""
    rows = []
    seen = set()
    start_dt = datetime.combine(start, datetime.min.time()) if start else None
    end_dt = datetime.combine(end, datetime.max.time()) if end else None
    he_nick = (cfg.get("impression_card") or {}).get("nick") or "主人"
    she_nick = cfg.get("persona") or "小满"
    aspects = _aspects_for_extract()
    for fp in _iter_flow_files(cfg):
        if not fp.exists():
            continue
        cur_date = None
        for raw in fp.read_text(encoding="utf-8").splitlines():
            line = raw.rstrip("\n")
            m = _SEC_RE.match(line)
            if m:
                try:
                    cur_date = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
                except Exception:
                    cur_date = None
                continue
            if cur_date is None:
                continue
            m = _MSG_RE.match(line)
            if not m:
                continue
            hhmm, nick, text = m.group(1), m.group(2).strip(), m.group(3)
            text = _clean_line(text)
            if not text:
                continue
            try:
                hh, mm = hhmm.split(":")
                when = datetime(cur_date.year, cur_date.month, cur_date.day, int(hh), int(mm))
            except Exception:
                continue
            if start_dt and when < start_dt:
                continue
            if end_dt and when > end_dt:
                continue
            if _is_question(text):
                continue
            if nick not in (he_nick, she_nick):
                continue
            src = "他亲口说" if nick == he_nick else "她自己的旧台词"
            dedup = (str(when), nick, text)
            if dedup in seen:
                continue
            seen.add(dedup)
            for asp in aspects:
                alias_hit = next((a for a in asp["aliases"] if a in text), None)
                if alias_hit is None:
                    continue
                # 2026-12-07：锚点槽一律不走词表。词表给的是原话子句，而锚点要的是干净的值；
                # 更糟的是一句话能同时命中两个槽，把位置写成鱼的状态。锚点槽只认
                # 入网模型判出来的 chain.state（rows_from_network_chain）。
                if asp.get("anchor_slot"):
                    continue
                ns = asp["namespace"]
                if ns == "durable" and not any(mk in text for mk in STATE_MARKERS):
                    continue
                if ns == "fixed_event" and src != "他亲口说":
                    continue   # 事件型事实只收本人叙述；她转述（"哟 万米接力 又是你们那套"）不可靠
                if len(text) > 80:
                    continue
                if ns == "fixed_event":
                    value = text
                    occurred = cur_date
                else:
                    value = _clauses_with_alias(text, alias_hit)
                    if not value:
                        continue
                    value = anchor_rel_time(value, cur_date)
                    occurred = None
                rows.append({
                    "aspect_id": asp["id"], "canonical": asp.get("canonical", asp["id"]),
                    "who": asp.get("who", "他"), "namespace": ns,
                    "value": value, "observed_at": when.strftime("%Y-%m-%d %H:%M"),
                    "occurred_at": occurred.strftime("%Y-%m-%d") if occurred else None,
                    "source": src, "ttl_hint": asp.get("default_ttl_hint", "中"),
                    "built_from": "flow:" + fp.name,
                })
    # 状态帧档：只提取「关系阶段」→ durable(我们, 流水事实)
    if FRAME_LOG_PATH.exists():
        for raw in FRAME_LOG_PATH.read_text(encoding="utf-8").splitlines():
            try:
                fr = json.loads(raw)
            except Exception:
                continue
            frm = fr.get("frame") or {}
            stage = frm.get("关系阶段") or frm.get("relationship_stage")
            if not stage:
                continue
            ts = fr.get("ts") or ""
            try:
                when = datetime.strptime(ts[:19], "%Y-%m-%d %H:%M:%S")
            except Exception:
                continue
            if start_dt and when < start_dt:
                continue
            if end_dt and when > end_dt:
                continue
            rows.append({
                "aspect_id": "relationship_stage", "canonical": "关系阶段", "who": "我们",
                "namespace": "durable", "value": str(stage).strip(),
                "observed_at": when.strftime("%Y-%m-%d %H:%M"),
                "occurred_at": None, "source": "流水事实", "ttl_hint": "长",
                "built_from": "state_frame",
            })
    rows.sort(key=lambda r: r["observed_at"])
    return rows


# ---------------- upsert / 裁决（§3.2） ----------------

def _is_monotonic(row, cur):
    if row["aspect_id"] in _MONOTONIC_ASPECTS and _polarity(cur["value"]) == 1 and _polarity(row["value"]) == -1:
        return True
    return False


def upsert_row(ledger, row):
    """按设计 §3.2 裁决。返回 (action, detail)。
    actions: written(首条) / covered(覆盖) / appended(只增) / gated_candidate(入候选) / ignored(忽略)"""
    ns = row.get("namespace")
    stats = ledger.setdefault("stats", {})
    for k in ("fired_rows", "overwritten", "written_first", "appended_fixed", "gated_candidate", "ignored"):
        stats.setdefault(k, 0)
    stats["fired_rows"] += 1
    if ns == "ephemeral":
        return ("ignored", "ephemeral 不接线")
    if ns == "fixed_event":
        key = (row["aspect_id"], row.get("occurred_at"), row["value"])
        if any((r.get("aspect_id"), r.get("occurred_at"), r.get("value")) == key
               for r in ledger["fixed_event"]):
            stats["ignored"] += 1
            return ("ignored", "fixed_event 已存在同值同日")
        ledger["fixed_event"].append(row)
        stats["appended_fixed"] += 1
        return ("appended", "")
    # durable
    dkey = f"{row['aspect_id']}__{row['who']}"
    cur = ledger["durable"].get(dkey)
    if cur is None:
        ledger["durable"][dkey] = row
        stats["written_first"] += 1
        return ("written", "首条")
    if _is_monotonic(row, cur):
        ledger["candidates"].append({**row, "candidate_reason": "单调方面不允许退档"})
        stats["gated_candidate"] += 1
        return ("gated_candidate", "单调退档")
    new_lv = SOURCE_LEVELS.get(row["source"], 0)
    old_lv = SOURCE_LEVELS.get(cur["source"], 0)
    if new_lv < old_lv:
        if _polarity_flip(cur["value"], row["value"]):
            ledger["candidates"].append({**row,
                "candidate_reason": f"低权威({row['source']})试图翻转高权威({cur['source']})状态"})
            stats["gated_candidate"] += 1
            return ("gated_candidate", "低权威翻转被拒")
        if row["observed_at"] > cur["observed_at"]:
            ledger["candidates"].append({**row, "candidate_reason": "低权威新表述，未达翻转门槛"})
            stats["gated_candidate"] += 1
            return ("gated_candidate", "低权威新表述")
        stats["ignored"] += 1
        return ("ignored", "低权威且不更新")
    if new_lv > old_lv:
        ledger["durable"][dkey] = row
        stats["overwritten"] += 1
        return ("covered", "高权威覆盖")
    # 同级：最新者胜；值未变不许 bump observed_at
    if row["observed_at"] > cur["observed_at"]:
        if row["value"] == cur["value"]:
            stats["ignored"] += 1
            return ("ignored", "值未变")
        ledger["durable"][dkey] = row
        stats["overwritten"] += 1
        return ("covered", "同级更新")
    stats["ignored"] += 1
    return ("ignored", "旧于现行")


# ---------------- 台账读写与重建 ----------------

def fresh_ledger(rows):
    obs = [r["observed_at"] for r in rows]
    built_at = max(obs) if obs else "1970-01-01 00:00"
    src_txt = "".join(r.get("built_from", "") + r["observed_at"] + r["value"] for r in rows)
    return {
        "_note": "规范断言台账（派生、可重建索引）。人工固定区不参与重建、不被覆盖、不回写。回滚＝删文件。",
        "schema_version": 1,
        "built_from": "sha1:" + hashlib.sha1(src_txt.encode("utf-8")).hexdigest()[:16],
        # O2（2026-10-04 回修单观察项）：built_at 实为 data_horizon —— 输入数据的最大观察时刻，
        # 而非"构建时刻"字面义；因字节幂等要求保持确定性，仅注释说明，不改字段名、不重构。
        "built_at": built_at,
        "ephemeral": {},
        "durable": {},
        "fixed_event": [],
        "candidates": [],
        "stats": {},
    }


def _as_of_when(s):
    """as_of 补全到日：'2026-12-07'→当天；'2026-12'→当月 1 日；'2026'→当年 1 月 1 日。

    粗粒度（只有年份）故意落成 1 月 1 日而不是"今天"：早的 observed_at 容易被后续行覆盖，
    锚点宁可认新值，也不要因为一个补出来的日期把更新挡回去。
    """
    s = str(s or "").strip().replace("/", "-")
    m = re.match(r"^(\d{4})(?:-(\d{1,2}))?(?:-(\d{1,2}))?", s)
    if not m:
        return None
    try:
        return datetime(int(m.group(1)), int(m.group(2) or 1), int(m.group(3) or 1))
    except Exception:
        return None


def _net_default_path(net_path=None):
    if net_path:
        return Path(net_path)
    for base in (BASE_DIR.parent / "companion-ui", BASE_DIR / "companion-ui"):
        cand = base / "记忆" / "记忆网络.json"
        if cand.exists():
            return cand
    return None


def rows_from_network_chain(net_path=None, registry=None, start=None, end=None):
    """从记忆网络节点的 chain.state 产出台账行（只认 ANCHOR_STATE_KEYS 里的三个槽）。

    为什么加这条上游：词表提取器只认「痛/好了/复发」这类状态词 —— "缸搬到阳台了"
    一个状态词都不命中，位置类变化靠 extract_events 永远抓不到。入网模型能判断，
    它的 chain.render.active 已经是压好的短值（40 字内），正好是锚点值形态。

    observed_at：优先节点 as_of（补全到日），没有再退网络 generated_at。
    任何异常 → []（不拖累 rebuild）。
    """
    out = []
    try:
        path = _net_default_path(net_path)
        if path is None or not path.exists():
            return out
        net = json.loads(path.read_text(encoding="utf-8"))
        reg = registry if registry is not None else load_registry()
        asp_by_id = {str(a.get("id")): a for a in (reg.get("aspects") or [])}
        gen = _as_of_when(str(net.get("generated_at") or "")[:10])
        start_dt = datetime.combine(start, datetime.min.time()) if start else None
        end_dt = datetime.combine(end, datetime.max.time()) if end else None
        for m in (net.get("memories") or []):
            if not isinstance(m, dict):
                continue
            ch = m.get("chain")
            if not isinstance(ch, dict) or str(ch.get("type")) != "state":
                continue
            key = str(ch.get("state_key") or "")
            aid = ANCHOR_STATE_KEYS.get(key)
            if not aid:
                continue
            render = ch.get("render")
            val = str((render or {}).get("active") if isinstance(render, dict) else "").strip()
            if not val or "\n" in val:
                continue
            if not _looks_like_value(val):
                log.info("[锚点] chain 值不像值，跳过（%s）：%s", key, val[:30])
                continue
            asp = asp_by_id.get(aid)
            if not asp or not asp.get("anchor_slot"):
                continue
            when = _as_of_when(m.get("as_of")) or gen
            if when is None:
                continue
            if start_dt and when < start_dt:
                continue
            if end_dt and when > end_dt:
                continue
            out.append({
                "aspect_id": aid, "canonical": asp.get("canonical") or aid,
                "who": asp.get("who") or "我", "namespace": "durable",
                "value": val, "observed_at": when.strftime("%Y-%m-%d %H:%M"),
                "occurred_at": None, "source": "入网归一",
                "ttl_hint": asp.get("default_ttl_hint") or "长",
                "built_from": "net:chain:" + str(m.get("id") or ""),
            })
    except Exception as e:
        log.warning("[锚点] 网络 chain 抽取失败（不拖累 rebuild）: %s", e)
        return []
    return out


def load_ledger(path=None):
    path = Path(path or LEDGER_PATH)
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        d.setdefault("ephemeral", {})
        d.setdefault("durable", {})
        d.setdefault("fixed_event", [])
        d.setdefault("candidates", [])
        d.setdefault("stats", {})
        return d
    except Exception:
        return None


def rebuild_ledger(cfg, start=None, end=None, out_path=None, net_path=None):
    """重建：提取 → 全新台账 → 逐个 upsert → （锁内）原子替换。
    连跑两次（输入不变）字节级相同：built_from 为输入指纹、built_at 为最大 observed_at。

    2026-12-07 多加一条上游 rows_from_network_chain：位置/构成/作息这三类锚点槽
    在流水里没有状态词可命中，只能从入网节点 chain.state 取。两条上游合并后统一排序，
    再走同一个 upsert 裁决 —— 台账仍然是"可重建的派生件"，不是新增的权威存储。
    """
    with _ledger_guard():
        rows = extract_events(cfg, start=start, end=end)
        rows += rows_from_network_chain(net_path=net_path, start=start, end=end)
        rows.sort(key=lambda r: str(r.get("observed_at") or ""))
        ledger = fresh_ledger(rows)
        for r in rows:
            upsert_row(ledger, r)
        if out_path is not None:
            _atomic_write_json(out_path, ledger)
        return ledger


def upsert(cfg, row, ledger_path=None):
    """运行期单条写入（锁内读-改-写）。本单未接入 brain 每轮路径，仅测试/后续接线用。"""
    ledger_path = Path(ledger_path or LEDGER_PATH)
    with _ledger_guard():
        ledger = load_ledger(ledger_path)
        if ledger is None:
            ledger = fresh_ledger([row])
        act, detail = upsert_row(ledger, row)
        _atomic_write_json(ledger_path, ledger)
        return ledger, act, detail


# ---------------- 视图构建（D5，开关默认关） ----------------

def _render_relative(asp, today):
    anchor = asp.get("anchor")
    if not anchor:
        return None
    try:
        ad = datetime.strptime(anchor, "%Y-%m-%d").date()
    except Exception:
        return None
    days = (today - ad).days
    if days < 0:
        return None
    label = asp.get("anchor_label") or asp.get("canonical") or ""
    if label == "开学":
        return f"{label}第 {days // 7 + 1} 周"
    return f"{label}至今第 {days + 1} 天"


def _card_var_lines(card_path):
    """读印象卡【可变区】的原始 "- " 行（原样，供视图保留"未被台账覆盖"的部分）。异常 → []。"""
    try:
        txt = Path(card_path).read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return []
    out, cur = [], None
    for l in txt.split("\n"):
        if l.startswith("## "):
            cur = l
            continue
        if cur and (cur.startswith("## 可变区") or cur.startswith("## 近期印象")) and l.strip().startswith("- "):
            out.append(l.rstrip().rstrip("\r"))
    return out


def _covered_aliases(ledger, asp_by_id):
    """台账里【实际有行】的 aspect → 其别名词表（>=2 字），用于决定哪些旧行该被替换掉。

    只认"台账确实有替代值"的 aspect：没进台账的 aspect 不删旧行，避免无谓丢信息。
    """
    cov, names = set(), []
    for d in ("durable", "fixed_event"):
        v = ledger.get(d) or {}
        it = list(v.values()) if isinstance(v, dict) else list(v)
        for r in it:
            if isinstance(r, dict) and r.get("aspect_id"):
                cov.add(str(r.get("aspect_id")))
    for aid in cov:
        asp = asp_by_id.get(aid) or {}
        ns = [str(asp.get("canonical") or "")] + [str(x) for x in (asp.get("aliases") or [])]
        names.extend([n for n in ns if len(n) >= 2])
    return list(set(names))


def build_view(card_path, ledger, today=None, registry=None):
    """视图构建器（2026-10-04 返工：合并式）。

    台账负责"会翻转的状态断言"：durable 按 (who, aspect) 折叠为最新一条，相对时间现算、不持久化。
    卡文件负责"其余内容"：**只替换命中台账 aspect 的旧行，未被命中的旧行原样保留**
    —— 印象卡可变区还承载"近期叙事/可聊素材"，整段替换会把它退化成两条事实。
    输出顺序：台账状态行在前 → 保留行在后。返回「新的可变区文本」（"- " 行，无则空串）。
    R4甲（2026-10-04 拍板）：台账定位 = 内部索引 + 供查询，**只做纠错、不做替代**；
    锚点现算（R5乙）见 anchor_view_lines，由 D5 视图分支（默认关）追加。"""
    if not ledger:
        return ""
    today = today or date.today()
    reg = registry if registry is not None else load_registry()
    asp_by_id = {a["id"]: a for a in (reg.get("aspects") or [])}
    by_key = {}
    for _dkey, r in (ledger.get("durable") or {}).items():
        key = (r.get("aspect_id"), r.get("who"))
        cur = by_key.get(key)
        if cur is None or r.get("observed_at", "") > cur.get("observed_at", ""):
            by_key[key] = r
    lines = []
    _DATE_RE = re.compile(r"\d{1,2}/\d{1,2}|\d{4}-\d{1,2}-\d{1,2}|\d{1,2}月\d{1,2}日")
    for (_aid, _who), r in sorted(by_key.items(),
                                  key=lambda kv: kv[1].get("observed_at", ""), reverse=True):
        v = (r.get("value") or "").strip()
        if not v:
            continue
        asp = asp_by_id.get(r.get("aspect_id"))
        if asp:
            rel = _render_relative(asp, today)
            if rel:
                v = f"{v}（{rel}）"
        # 缺口①可见面：状态行补观察日锚（缺口①的可见面），值本身无日期时才补
        if r.get("namespace") == "durable" and not _DATE_RE.search(v):
            obs = (r.get("observed_at") or "")[:10]
            if len(obs) == 10:
                v = "%s（%d/%d）" % (v, int(obs[5:7]), int(obs[8:10]))
        lines.append(f"- {v}")

    # ---- 合并（返工）：只替换命中台账 aspect 的旧行，其余旧行原样保留 ----
    kept, seen = [], set(x.strip() for x in lines)
    names = _covered_aliases(ledger, asp_by_id)
    for ol in _card_var_lines(card_path):
        body = ol.strip()
        if any(n in body for n in names):      # 命中台账 → 由上面的状态行接管
            continue
        if body in seen:
            continue
        seen.add(body)
        kept.append(body)
    return "\n".join(lines + kept)


# ---------------- R5乙：锚点现算行（默认关，走 D5 视图开关） ----------------

def anchor_view_lines(ledger, registry=None, today=None):
    """R5乙（2026-10-04 拍板）：注册表里有 anchor 的 aspect（台账未覆盖的）→ 现算相对时间行。

    复用 _render_relative 按锚点现算，不落盘、不写台账/记忆；由 D5 视图分支（默认关）追加到视图文本，
    用于补"台账没有行、但注册表有锚点（如 school_phase 开学）"的时效盲区。
    任何异常 → []（不拖累注入主流程）。"""
    try:
        reg = registry if registry is not None else load_registry()
        today = today or date.today()
        covered = set()
        for d in ("durable", "fixed_event"):
            v = ledger.get(d) or {}
            it = list(v.values()) if isinstance(v, dict) else list(v)
            for r in it:
                if isinstance(r, dict) and r.get("aspect_id"):
                    covered.add(str(r["aspect_id"]))
        out = []
        for asp in (reg.get("aspects") or []):
            aid = str(asp.get("id") or "")
            if aid in covered or not asp.get("anchor"):
                continue
            rel = _render_relative(asp, today)
            if not rel:
                continue
            anchor = str(asp.get("anchor") or "")
            lbl = str(asp.get("anchor_label") or "")
            out.append("- %s（%s %s）" % (rel, anchor, lbl) if lbl else "- %s（%s）" % (rel, anchor))
        return out
    except Exception:
        return []


# ---------------- R4甲③：台账缺行体检（软告警，不报警 GUI） ----------------

def ledger_coverage_check(ledger, registry=None, now=None, stale_days=3):
    """R4甲③（2026-10-04 拍板）：注册表 durable 且 ttl 短/中 的 aspect，
    台账里连续 stale_days 无该 (aspect_id, who) 行 ⇒ 返回软告警条目。

    只做体检（读派生数据，不写不改）；由 brain 的 reload_hook 记 job_record("ledger_coverage")，
    不报警到 GUI。任何异常 → []。"""
    try:
        reg = registry if registry is not None else load_registry()
        today = now or date.today()
        latest = {}
        for r in (ledger.get("durable") or {}).values():
            if not isinstance(r, dict) or not r.get("aspect_id"):
                continue
            k = (str(r["aspect_id"]), str(r.get("who") or ""))
            oa = (r.get("observed_at") or "")[:10]
            if oa:
                latest[k] = max(latest.get(k, ""), oa)
        out = []
        for asp in (reg.get("aspects") or []):
            if str(asp.get("namespace")) != "durable":
                continue
            if str(asp.get("default_ttl_hint") or "") not in ("短", "中"):
                continue
            aid = str(asp.get("id") or "")
            who = str(asp.get("who") or "")
            oa = latest.get((aid, who))
            days = (today - datetime.strptime(oa, "%Y-%m-%d").date()).days if oa else None
            if days is None or days > stale_days:
                out.append("%s(%s) %s" % (asp.get("canonical") or aid, aid,
                                          "无行" if days is None else "超%d天" % days))
        return out
    except Exception:
        return []


# ═══════════ 生活锚点回写（2026-12-07）：台账当前值 → 人格\生活锚点.md ═══════════
# 为什么回写文件而不是另开注入层：锚点文件是 persona files 的一部分，整篇进 system。
#   再开一个"槽渲染块"等于同一件事两处注入，且每轮变动会废前缀缓存。回写文件让
#   注入路径一个字不改，缓存行为也不变。
# 为什么值后面不带观察日：文件在 system 里，带日期等于每天变一次 ⇒ 每天废一次缓存。
#   build_view（印象卡，user 侧）才需要日期标签，这里不要。
# 为什么找不到行就不新增：宁漏勿造。锚点文件是人排的版式，代码只许改冒号后的值。

ANCHOR_VALUE_MAX = 40          # 值上限：锚点要短。超长原话说明它是"他说的话"不是"值"
ANCHOR_VALUE_SOFT_MAX = 24     # 更像值的上限：位置/鱼名单/作息都在这个量级
# 值形态闸门：锚点值是"物件在哪/有哪几条/几点出门"这类短语，不是句子。
# 出现人称代词、指示量词、动作词、日期碎片、分号句号 ⇒ 判定为原话残片，拒绝回写。
# 为什么必须拦：词表提取器给的是整句（原话子句），
#   它和"阳台窗台边"在长度上分不出来，只能按形态分。
# 2026-12-08：全角逗号不再拦。作息/位置这类合法值天生带逗号
#   （"一点四十出门上课，中午不睡只坐二十分钟"），原截断它等于让 habit.schedule 槽永远空转；
#   原话残片仍有人称/动作词（我/把/了…）兜底。半角逗号继续拦（英文句式特征）。
_VALUE_BAD_CHARS = (",", "；", ";", "。", "！", "？")
_VALUE_BAD_WORDS = ("我", "你", "他", "她", "它", "那条", "这条", "把", "被", "了",
                    "已经", "还是", "时候", "那次", "今天", "昨天")
_VALUE_DATE_RE = re.compile(r"\d{1,2}/\d{1,2}|\d{1,2}月\d{1,2}|\d{4}-\d{2}")


def _looks_like_value(s):
    s = str(s or "").strip()
    if not s or len(s) > ANCHOR_VALUE_SOFT_MAX:
        return False
    if any(c in s for c in _VALUE_BAD_CHARS):
        return False
    if _VALUE_DATE_RE.search(s):
        return False
    if any(w in s for w in _VALUE_BAD_WORDS):
        return False
    return True


def _norm_ws(s):
    return re.sub(r"\s+", "", str(s or ""))


def _anchor_line_split(line, name):
    """行内定位锚点实体：返回 (冒号下标, body) 或 None。

    只认 `- 名称：值` 这一种形态；名称两侧空白差异忽略。
    """
    s = str(line or "").strip()
    if not s.startswith("- "):
        return None
    body = s[2:]
    for i, ch in enumerate(body):
        if ch in "：:":
            if _norm_ws(body[:i]) == _norm_ws(name):
                return i, body
            return None
    return None


def anchor_targets(ledger=None, registry=None):
    """列出当前可回写的锚点槽 → [{line, value, aspect_id, observed_at, retired}]。

    只认 registry 里 anchor_slot=True 的 aspect；一个 aspect 若有多个 who 的行，
    取 observed_at 最新的那条（同一实体不该有两个当前值）。
    """
    reg = registry if registry is not None else load_registry()
    led = ledger if ledger is not None else (load_ledger(LEDGER_PATH) or {})   # 新实例还没有台账文件：按空台账处理
    latest = {}
    for row in (led.get("durable") or {}).values():
        if not isinstance(row, dict):
            continue
        aid = str(row.get("aspect_id") or "")
        if not aid:
            continue
        cur = latest.get(aid)
        if cur is None or str(row.get("observed_at") or "") > str(cur.get("observed_at") or ""):
            latest[aid] = row
    out = []
    for asp in (reg.get("aspects") or []):
        if not asp.get("anchor_slot"):
            continue
        aid = str(asp.get("id") or "")
        row = latest.get(aid)
        if not row:
            continue
        val = str(row.get("value") or "").strip().strip("\u201c\u201d\"'")
        if not val or len(val) > ANCHOR_VALUE_MAX or "\n" in val:
            log.info("[锚点] 值过长，跳过（%s 字）：%s", len(val), val[:30])
            continue
        if not _looks_like_value(val):
            log.info("[锚点] 值不像值（像原话残片），跳过：%s", val[:30])
            continue
        out.append({"line": str(asp.get("anchor_line") or asp.get("canonical") or aid),
                    "value": val, "aspect_id": aid,
                    "observed_at": str(row.get("observed_at") or ""),
                    "retired": bool(asp.get("retired"))})
    return out


ANCHOR_STALE_DAYS = 45         # 槽超过这么久没被覆盖 ⇒ 数据源可能断了（不是"值过期"）


def _anchor_path(anchor_path=None):
    """锚点文件路径：显式传入优先，否则在影子目录两侧探测 companion-ui/人格/生活锚点.md。"""
    if anchor_path:
        return Path(anchor_path)
    for base in (BASE_DIR.parent / "companion-ui", BASE_DIR / "companion-ui"):
        cand = base / "人格" / "生活锚点.md"
        if cand.exists():
            return cand
    return None


def sync_anchor_file(anchor_path=None, ledger=None, registry=None, *, apply=False):
    """把锚点槽的当前值回写到锚点文件的那一行。

    - 只替换冒号后的值；实体名、小节标题、其余行一律原样（逐行改，不做重排）。
    - 找不到对应行 ⇒ 跳过并记日志，不新增行（宁漏勿造）。
    - retired 的槽不回写（已退役的实体不该再有当前值）。
    - apply=False 只返回计划（dry-run）。写盘走临时文件 + 原子替换；失败静默返回 error。
    返回 {"planned": [...], "written": int, "skipped": [...], "errors": [...]}。
    """
    from pathlib import Path
    result = {"planned": [], "written": 0, "skipped": [], "errors": []}
    try:
        path = _anchor_path(anchor_path)
        if path is None or not path.exists():
            result["errors"].append("锚点文件不存在")
            return result
        targets = anchor_targets(ledger, registry)
        text = path.read_text(encoding="utf-8", errors="ignore")
        lines = text.splitlines()
        for t in targets:
            if t["retired"]:
                result["skipped"].append({"line": t["line"], "why": "retired"})
                continue
            hit = None
            for i, ln in enumerate(lines):
                sp = _anchor_line_split(ln, t["line"])
                if sp:
                    hit = (i, sp[0], sp[1])
                    break
            if hit is None:
                result["skipped"].append({"line": t["line"], "why": "文件里没有这一行"})
                continue
            i, ci, body = hit
            new_body = body[:ci].strip() + "：" + t["value"]
            if new_body == body:
                result["skipped"].append({"line": t["line"], "why": "值未变"})
                continue
            result["planned"].append({"line": t["line"], "old": body[ci + 1:].strip(),
                                      "new": t["value"], "aspect_id": t["aspect_id"]})
            lines[i] = "- " + new_body
        if apply and result["planned"]:
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
            os.replace(str(tmp), str(path))
            result["written"] = len(result["planned"])
            for p in result["planned"]:
                log.info("[锚点] 回写 %s：%s → %s", p["line"], p["old"][:20], p["new"][:20])
        return result
    except Exception as e:
        result["errors"].append("%s: %s" % (type(e).__name__, e))
        log.warning("[锚点] 回写失败（不影响入网）: %s", e)
        return result


# ================= 锚点体检（2026-12-07） =================
# 为什么做这个：锚点槽改成自动写入以后，失败是静默的 —— 值不像值就跳过、模型换了
#   state_key 就永远空转、reload_hook 没接线就永远不落地。人不会天天看日志，
#   所以把"机制还活着吗"编译成一份可归因的体检报告：每条异常都指出该改哪个机制，
#   而不是让人自己猜。命令行 `python -m timeliness --audit` 和 viz 面板渲染同一份。

def _file_value_of(lines, name):
    """在锚点文件行里找 `- name：值`，返回值部分；没有返回 None。"""
    for ln in lines:
        sp = _anchor_line_split(ln, name)
        if sp:
            return sp[1][sp[0] + 1:].strip()
    return None


def _comp_val(s):
    """比较用的归一：空白、「、」与逗号视为同一分隔，去尾标点。只用于判定"变没变"。"""
    s = re.sub(r"\s+", "", str(s or ""))
    for a, b in ((",", "、"), ("，", "、"), (";", "、"), ("；", "、")):
        s = s.replace(a, b)
    return s.strip("。.")


def _state_keys_in_network(net_path=None):
    """记忆网络里出现过的 chain.state 的 state_key 集合（用来发现模型自创的 key）。"""
    p = _net_default_path(net_path)
    keys = set()
    if not p or not p.exists():
        return keys
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return keys
    nodes = data.get("nodes") if isinstance(data, dict) else data
    if not isinstance(nodes, list):
        return keys
    for n in nodes:
        if not isinstance(n, dict):
            continue
        ch = n.get("chain")
        if isinstance(ch, dict) and str(ch.get("type") or "") == "state":
            k = str(ch.get("state_key") or "").strip()
            if k:
                keys.add(k)
    return keys


def _latest_rows_by_aspect(ledger):
    latest = {}
    for row in (ledger.get("durable") or {}).values():
        if not isinstance(row, dict):
            continue
        aid = str(row.get("aspect_id") or "")
        if not aid:
            continue
        cur = latest.get(aid)
        if cur is None or str(row.get("observed_at") or "") > str(cur.get("observed_at") or ""):
            latest[aid] = row
    return latest


def audit_anchor(anchor_path=None, ledger=None, registry=None, now=None,
                 stale_days=ANCHOR_STALE_DAYS, net_path=None):
    """只读体检：把"锚点自动写入是否还活着"翻译成可归因的异常清单。

    查五类：
      1. 台账有新值但文件没跟上（回写没生效 / 文件缺行）
      2. 台账最新值被形态闸门拦下（值像原话残片）
      3. 网络里出现 ANCHOR_STATE_KEYS 之外的 state_key（模型自创 key）
      4. 锚点槽的别名过宽 / 与别的槽疑似同槽
      5. 槽长期无更新（数据源断了）
    返回 {"checked_at","file_missing","slots","issues","suspects","retired","state_keys_seen"}。
    """
    reg = registry if registry is not None else load_registry()
    led = ledger if ledger is not None else (load_ledger(LEDGER_PATH) or {})   # 新实例还没有台账文件：按空台账处理
    path = _anchor_path(anchor_path)
    today = now or date.today()
    if isinstance(today, datetime):
        today = today.date()

    slots, issues, suspects = [], [], []
    anchor_asps = [a for a in (reg.get("aspects") or []) if a.get("anchor_slot") and isinstance(a, dict)]
    retired = sum(1 for a in anchor_asps if a.get("retired"))
    latest = _latest_rows_by_aspect(led)
    keys_seen = _state_keys_in_network(net_path)

    file_missing = path is None or not path.exists()
    lines = []
    if file_missing:
        issues.append({
            "level": "bad", "kind": "锚点文件缺失",
            "detail": "没找到 companion-ui/人格/生活锚点.md",
            "fix_hint": "确认影子目录路径；文件不存在时回写全部跳过（宁漏勿造），注入侧也读不到锚点",
        })
    else:
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()

    # ── 3. state_key 覆盖 ───────────────────────────────────────────────
    known_ids = {str(a.get("id") or "") for a in (reg.get("aspects") or [])}
    for k, aid in ANCHOR_STATE_KEYS.items():
        if aid not in known_ids:
            issues.append({
                "level": "bad", "kind": "state_key 映射断裂",
                "detail": "%s → %s，但注册表里没有这个槽" % (k, aid),
                "fix_hint": "跑 bootstrap_registry 重建；若 MANUAL_SEED 里改过 id，同步改 ANCHOR_STATE_KEYS",
            })
    unknown = sorted(k for k in keys_seen if k not in ANCHOR_STATE_KEYS)
    if unknown:
        issues.append({
            "level": "warn", "kind": "未知 state_key",
            "detail": "网络里有 %d 个锚点外的 state_key：%s" % (len(unknown), "、".join(unknown[:6])),
            "fix_hint": "入网 prompt 的「锚点槽」三行没约束住，模型自创了 key；"
                        "要么在 ANCHOR_STATE_KEYS 补映射（同时补 prompt），要么把 prompt 的 key 写死",
        })

    # ── 1/2/5. 逐槽 ────────────────────────────────────────────────────
    for asp in anchor_asps:
        aid = str(asp.get("id") or "")
        line = str(asp.get("anchor_line") or asp.get("canonical") or aid)
        canon = str(asp.get("canonical") or aid)

        # 别名过宽（一个字的别名必然误命中，2026-12-07 的"缸"就是这么被抓出来的）
        for al in (asp.get("aliases") or []):
            if len(str(al)) <= 1:
                issues.append({
                    "level": "warn", "kind": "别名过宽",
                    "detail": "槽「%s」的别名「%s」只有一个字" % (canon, al),
                    "fix_hint": "在注册表别名表里删掉它，或换成两字以上的说法；单字会命中任何含该字的句子",
                })

        if asp.get("retired"):
            continue   # 退役槽不体检值（它的值本来就不该再落地）

        row = latest.get(aid)
        raw = str((row or {}).get("value") or "").strip().strip("\u201c\u201d\"'")
        led_val = None
        if raw:
            if len(raw) > ANCHOR_VALUE_MAX or "\n" in raw or not _looks_like_value(raw):
                issues.append({
                    "level": "warn", "kind": "值被形态闸门拦下",
                    "detail": "%s 台账最新值是「%s」（%d 字），不像值，未回写" % (line, raw[:36], len(raw)),
                    "fix_hint": "这是 _looks_like_value 在拦原话残片（含人称/日期/标点或过长）。"
                                "若确认是真值，放宽闸门阈值；否则改入网 prompt，让 render.active 输出更短的值",
                })
            else:
                led_val = raw

        fv = _file_value_of(lines, line) if lines else None
        consistent = None
        if led_val:
            if fv is None:
                consistent = False
                issues.append({
                    "level": "bad", "kind": "文件缺这一行",
                    "detail": "台账里 %s 有值「%s」，但锚点文件里没有 `- %s：` 这一行" % (line, led_val, line),
                    "fix_hint": "在生活锚点.md 补一行（值随便填，回写会覆盖）；"
                                "若这个槽不该再进锚点，在注册表里标 retired",
                })
            else:
                consistent = _comp_val(fv) == _comp_val(led_val)
                if not consistent:
                    issues.append({
                        "level": "bad", "kind": "台账有新值但文件没跟上",
                        "detail": "%s 文件「%s」 / 台账「%s」" % (line, fv, led_val),
                        "fix_hint": "先查 brain._reload_persona_ctx 是否真调了 sync_anchor_file(apply=True)、"
                                    "以及 job_record('anchor_sync') 有没有 written；确认无误后点「以台账为准」",
                    })
        else:
            issues.append({
                "level": "info", "kind": "槽还没有数据",
                "detail": "槽「%s」在台账里没有可用行%s" % (canon, "（文件里有旧值「%s」）" % fv if fv else ""),
                "fix_hint": "正常空转：还没出现 chain.state 命中这个 key。"
                            "查 memory_ingest 的「锚点槽」纪律是否生效、auto_ingest_status.json 是否在跑",
            })

        obs_raw = str((row or {}).get("observed_at") or "")
        obs = _as_of_when(obs_raw)
        if led_val and obs and (today - obs.date()).days > stale_days:
            issues.append({
                "level": "warn", "kind": "槽长期无更新",
                "detail": "槽「%s」最近一次更新是 %s（%d 天前）" % (canon, obs.date(), (today - obs.date()).days),
                "fix_hint": "数据源可能断了：看 auto_ingest_status.json 的 last_attempt_at；"
                            "若确实没变化，把这个槽 retired，别再占位",
            })

        slots.append({
            "id": aid, "line": line, "file_value": fv, "ledger_value": led_val,
            "observed_at": obs_raw, "consistent": consistent, "retired": False,
        })

    # ── 4. 疑似同槽（只看与锚点槽相关的；who 不同的直接排除） ──────────
    # who 不同 = 不是同一个人的同一件事（"她的作息"和"他的作息"只差两个字，
    #   但合并会让两个槽互相覆盖）。这类名字包含关系是正常现象，不该进待办。
    name_map = {}
    # who 表要覆盖整个注册表，不只是锚点槽：撞名的一方往往是个普通 aspect（k_作息）
    who_of = {str(x.get("id") or ""): str(x.get("who") or "") for x in (reg.get("aspects") or [])}
    for asp in anchor_asps:
        aid = str(asp.get("id") or "")
        names = {str(asp.get("id") or ""), str(asp.get("canonical") or ""),
                 str(asp.get("anchor_line") or "")}
        names.update(str(x) for x in (asp.get("aliases") or []))
        name_map[aid] = {n for n in names if n}
    id_of = {str(a.get("canonical") or ""): str(a.get("id") or "") for a in (reg.get("aspects") or [])}
    for s in (reg.get("suspect_synonyms") or []):
        a, b = str(s.get("a") or ""), str(s.get("b") or "")
        if not a or not b:
            continue
        for aid, names in name_map.items():
            inside_a, inside_b = a in names, b in names
            if inside_a == inside_b:
                continue
            other = b if inside_a else a
            other_id = id_of.get(other, other)
            if who_of.get(aid) and who_of.get(other_id) and who_of[aid] != who_of[other_id]:
                break   # 不同人，名字撞了也不合并
            suspects.append({"a": aid, "b": other_id, "why": str(s.get("why") or "")})
            break

    rank = {"bad": 0, "warn": 1, "info": 2}
    issues.sort(key=lambda x: (rank.get(str(x.get("level")), 3), str(x.get("kind") or "")))

    return {
        "checked_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "file_missing": bool(file_missing),
        "slots": slots,
        "issues": issues,
        "suspects": suspects,
        "retired": retired,
        "state_keys_seen": sorted(keys_seen),
    }


def _audit_cli():
    """`python -m timeliness --audit [--json]`：人肉看一眼锚点机制还活着没有。"""
    import argparse
    ap = argparse.ArgumentParser(prog="timeliness")
    ap.add_argument("--audit", action="store_true", help="锚点体检")
    ap.add_argument("--json", action="store_true", help="输出原始 JSON")
    a = ap.parse_args()
    if not a.audit:
        ap.print_help()
        return 0
    r = audit_anchor()
    if a.json:
        print(json.dumps(r, ensure_ascii=False, indent=2))
        return 0
    print("锚点体检 %s" % r["checked_at"])
    if r["file_missing"]:
        print("  ⚠️ 锚点文件不存在")
    print("\n槽 %d 个（退役 %d）：" % (len(r["slots"]), r["retired"]))
    for s in r["slots"]:
        mark = "✓" if s["consistent"] else ("—" if s["consistent"] is None else "✗")
        print("  %s %-14s 文件「%s」 台账「%s」 观察 %s"
              % (mark, s["line"], s["file_value"] or "—", s["ledger_value"] or "—",
                 s["observed_at"] or "—"))
    print("\n异常 %d 条：" % len(r["issues"]))
    for it in r["issues"]:
        print("  [%s] %s —— %s" % (it["level"], it["kind"], it["detail"]))
        print("        → %s" % it["fix_hint"])
    if r["suspects"]:
        print("\n疑似同槽 %d 对：" % len(r["suspects"]))
        for s in r["suspects"]:
            print("  %s ↔ %s（%s）" % (s["a"], s["b"], s["why"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(_audit_cli())
