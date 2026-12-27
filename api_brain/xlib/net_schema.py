# -*- coding: utf-8 -*-
"""net_schema —— 记忆网络 v4 节点校验（迁移与入网共用）。

只做纯校验/派生，不读写网络文件、不调 API、不写生产。

设计口径见 `工程文档/记忆设计/记忆网络-需求与方案-20261206.md` v4.2：
- kind 五类；type 由 kind 派生，不再落盘；
- kind/who 有蕴含关系；
- expire_at 只给 daily；格式 YYYY-MM-DD HH:MM:SS；
- 旧节点没有 source 时，出处文本 = title + note + keys + tags；
- 新节点按 source 指向的原始事件原文校验；
- places/objects/actions/people/anchors 的每一项必须在出处文本中逐字出现；
- cues 里的数字/已知专名必须在同一条出处文本中有出处。
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Iterable

KINDS = ("milestone", "shared", "daily", "trivia", "fact")
WHO_VALUES = ("she", "he", "both")

# kind → 允许的 who；milestone/shared 必须是 both，daily 必须是单方。
KIND_WHO = {
    "milestone": ("both",),
    "shared": ("both",),
    "daily": ("she", "he"),
    "trivia": ("she", "he", "both"),
    "fact": ("she", "he", "both"),
}

# kind → 运行时兼容 type（只读派生，不落盘）。
KIND_TO_TYPE = {
    "milestone": "A",
    "shared": "A",
    "daily": "B",
    "trivia": "B",
    "fact": "B",
}

MOODS = {
    "甜", "暖", "感动", "骄傲", "惊喜", "安心", "期待", "心动", "害羞",
    "想念", "吃醋", "亲昵", "好笑", "糗", "无语", "委屈", "生气",
    "心疼", "难过", "想哭", "紧张", "遗憾", "后悔",
}
MOOD_DEFAULT_WEIGHT = 0.7


def mood_name(item) -> str:
    """mood 项 → 情绪词；兼容字符串与 {name/word/weight} 对象。"""
    if isinstance(item, dict):
        return str(item.get("name") or item.get("word") or item.get("mood") or "").strip()
    return str(item or "").strip()


def mood_weight(item, default: float | None = 1.0) -> float | None:
    """mood 项 → 0~1 强度；缺省用 default，非法返回 None。兼容轻/中/重。"""
    raw = item.get("weight", item.get("intensity", item.get("w", default))) if isinstance(item, dict) else default
    if raw is None:
        return None
    if isinstance(raw, str):
        table = {"轻": 0.35, "中": 0.65, "重": 1.0}
        if raw.strip() in table:
            raw = table[raw.strip()]
    try:
        w = float(raw)
    except (TypeError, ValueError):
        return None
    if w < 0 or w > 1:
        return None
    return round(w, 2)


def normalize_moods(items, *, default_weight: float = MOOD_DEFAULT_WEIGHT) -> list[dict]:
    """把字符串/对象 mood 归一成 [{name,weight}]，去重并最多保留 2 个。"""
    out = []
    for item in (items or []):
        name = mood_name(item)
        w = mood_weight(item, default=default_weight)
        if name not in MOODS or w is None:
            continue
        if name not in {x["name"] for x in out}:
            out.append({"name": name, "weight": w})
    return out[:2]


def mood_brief(items, *, limit: int = 2) -> str:
    """渲染用短标签：暖0.7 / 亲昵0.7,暖0.7；旧字符串不带权重。"""
    parts = []
    for item in (items or [])[:limit]:
        name = mood_name(item)
        if not name:
            continue
        if isinstance(item, dict):
            w = mood_weight(item, default=None)
            parts.append(f"{name}{w:g}" if w is not None else name)
        else:
            parts.append(name)
    return ",".join(parts)


STATUSES = ("pending", "done", "expired", "cancelled")
_LABEL_STATUSES = ("proposed", "confirmed")
_EXPIRE_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ASOF_RE = re.compile(r"^\d{4}(?:-\d{2}(?:-\d{2})?)?$")
_EVENT_RE = re.compile(r"^evt:\d{4}-\d{2}-\d{2}:(?:\d{2}:\d{2}|--:--):\d+$")
_LEGACY_RE = re.compile(r"^legacy:[A-Za-z0-9_.-]+$")
_NUM_RE = re.compile(r"\d+(?:\.\d+)?")

ENTITY_FIELDS = ("anchors", "places", "objects", "actions", "people")
OPTIONAL_LISTS = ("keys", "tags", "mood", "links", "source", "cues")
MOTIVE_STATUSES = ("explicit", "inferred", "missing")
OWNER_VALUES = ("she", "he", "both")


def derive_type(kind: str) -> str:
    """kind → A/B 兼容 type（不落盘）。未知 kind 返回空串。"""
    return KIND_TO_TYPE.get(str(kind or ""), "")


def normalize_dateish(v) -> str:
    """把 date/datetime 转成约定的字符串；None → ''。"""
    if v is None:
        return ""
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d %H:%M:%S")
    return str(v).strip()


def provenance_text(node: dict) -> str:
    """旧节点的出处文本：title + note + keys + tags。"""
    parts = [
        str(node.get("title") or ""),
        str(node.get("note") or ""),
    ]
    for k in ("keys", "tags"):
        parts.extend(str(x) for x in (node.get(k) or []) if str(x).strip())
    return " ".join(parts)


def _as_list(v) -> bool:
    return isinstance(v, list)


def _term_errors(node: dict, source_text: str | None, require_provenance: bool,
                 known_proper: Iterable[str] | None) -> list[str]:
    errors: list[str] = []
    if source_text is None:
        if require_provenance:
            errors.append("缺少出处文本，无法校验实体/cue")
        return errors
    src = str(source_text or "")
    for field in ENTITY_FIELDS:
        vals = node.get(field)
        if vals is None:
            continue
        if not _as_list(vals):
            errors.append(f"{field} 必须是数组")
            continue
        for v in vals:
            t = str(v or "").strip()
            if not t:
                errors.append(f"{field} 有空项")
                continue
            if t not in src:
                errors.append(f"{field} 实体「{t}」不在出处文本中")
    # cue：数字与已知专名必须有出处；cue 可以为新措辞。
    cues = node.get("cues")
    if cues is not None:
        if not _as_list(cues):
            errors.append("cues 必须是数组")
        else:
            proper = {str(x) for x in (known_proper or []) if str(x).strip()}
            for c in cues:
                s = str(c or "").strip()
                if not s:
                    errors.append("cues 有空项")
                    continue
                for num in _NUM_RE.findall(s):
                    if num not in src:
                        errors.append(f"cue 数字「{num}」不在出处文本中：{s}")
                for term in proper:
                    if term and term in s and term not in src:
                        errors.append(f"cue 专名「{term}」不在出处文本中：{s}")
    return errors


def validate_node(node: dict, *, source_text: str | None = None,
                  require_provenance: bool = False,
                  known_proper: Iterable[str] | None = None,
                  allow_legacy: bool = False) -> list[str]:
    """校验单条节点；返回错误列表，空列表=通过。

    source_text: 新节点=原始事件原文；旧节点=title+note+keys+tags。
    require_provenance: 入网新节点传 True；迁移旧节点可传 True（出处就是自身文本）。
    allow_legacy: 允许旧数据 keys 0~4、source 为空/legacy、type 字段存在。
    """
    errors: list[str] = []
    if not isinstance(node, dict):
        return ["节点不是对象"]

    for k in ("id", "title", "kind", "who", "keys", "tags", "note"):
        if k == "kind" and allow_legacy and str(node.get("type") or "") in ("A", "B"):
            continue  # v4 迁移前旧节点只有 type；兼容读，不强制补 kind
        if k not in node or node.get(k) in (None, ""):
            errors.append(f"缺字段 {k}")
    if errors:
        return errors

    nid = str(node.get("id") or "").strip()
    if not nid or re.search(r"\s", nid):
        errors.append("id 不能为空或含空白")
    title = str(node.get("title") or "").strip()
    if not title:
        errors.append("title 不能为空")

    kind = str(node.get("kind") or "").strip()
    if kind and kind not in KINDS:
        errors.append(f"kind 非法: {kind!r}")
    elif not kind and not (allow_legacy and str(node.get("type") or "") in ("A", "B")):
        errors.append("kind 非法: ''")
    who = str(node.get("who") or "").strip()
    if who not in WHO_VALUES:
        errors.append(f"who 非法: {who!r}")
    elif kind in KIND_WHO and who not in KIND_WHO[kind]:
        errors.append(f"kind/who 冲突: {kind} 只能 {KIND_WHO[kind]}，实际 {who}")

    keys = node.get("keys")
    if not _as_list(keys):
        errors.append("keys 必须是数组")
    else:
        max_keys = 4 if allow_legacy else 2
        if len(keys) > max_keys:
            errors.append(f"keys 最多 {max_keys} 个，实际 {len(keys)}")

    tags = node.get("tags")
    if not _as_list(tags):
        errors.append("tags 必须是数组")
    elif not (2 <= len(tags) <= 8):
        errors.append(f"tags 需要 2~8 个，实际 {len(tags)}")

    mood = node.get("mood")
    if mood is not None:
        if not _as_list(mood):
            errors.append("mood 必须是数组")
        elif len(mood) > 2:
            errors.append(f"mood 最多 2 个，实际 {len(mood)}")
        else:
            for m in mood:
                if isinstance(m, str):
                    if not allow_legacy:
                        errors.append("mood 项需对象 {\"name\":...,\"weight\":0~1}")
                    # 旧数据允许纯字符串；旧词表里的“认真”不在这里判越界
                elif isinstance(m, dict):
                    name = mood_name(m)
                    if not name:
                        errors.append("mood 项缺 name")
                        continue
                    if not allow_legacy and name not in MOODS:
                        errors.append(f"mood 不在封闭表: {name!r}")
                    w = mood_weight(m, default=None)
                    if w is None:
                        errors.append(f"mood 的 weight 必须是 0~1 数字: {m!r}")
                else:
                    errors.append(f"mood 项非法: {m!r}")

    # 约定与日期
    status = node.get("status")
    if status is not None and str(status) not in STATUSES:
        errors.append(f"status 非法: {status!r}")
    due = node.get("due")
    if due is not None and not _DATE_RE.fullmatch(str(due)):
        errors.append(f"due 格式应为 YYYY-MM-DD: {due!r}")
    if str(status or "") == "pending" and not allow_legacy and not due:
        errors.append("pending 缺 due（迁移/新入网均需给出）")

    as_of = node.get("as_of")
    if as_of is not None and not _ASOF_RE.fullmatch(str(as_of)):
        errors.append(f"as_of 格式非法: {as_of!r}（只允许 YYYY / YYYY-MM / YYYY-MM-DD）")

    # 最小有效期/冲突字段（2026-12-25 第二阶段；全部可选）
    valid_from = node.get("valid_from")
    valid_to = node.get("valid_to")
    for _f, _v in (("valid_from", valid_from), ("valid_to", valid_to)):
        if _v is not None and not _DATE_RE.fullmatch(str(_v)):
            errors.append(f"{_f} 格式应为 YYYY-MM-DD: {_v!r}")
    if valid_from is not None and valid_to is not None \
            and _DATE_RE.fullmatch(str(valid_from)) and _DATE_RE.fullmatch(str(valid_to)) \
            and str(valid_to) < str(valid_from):
        errors.append("valid_to 不能早于 valid_from")
    superseded_by = node.get("superseded_by")
    if superseded_by is not None:
        sb = str(superseded_by).strip()
        if not sb or re.search(r"\s", sb):
            errors.append("superseded_by 必须是非空 id 且不能含空白")
        elif sb == nid:
            errors.append("superseded_by 不能指向自己")
    supersedes = node.get("supersedes")
    if supersedes is not None:
        if not _as_list(supersedes):
            errors.append("supersedes 必须是数组")
        elif len(supersedes) > 20:
            errors.append(f"supersedes 最多 20 个，实际 {len(supersedes)}")
        else:
            for s in supersedes:
                ss = str(s or "").strip()
                if not ss or re.search(r"\s", ss):
                    errors.append("supersedes 项必须是非空 id 且不能含空白")
                elif ss == nid:
                    errors.append("supersedes 不能包含自己")
    disputed = node.get("disputed")
    if disputed is not None and not isinstance(disputed, bool):
        errors.append("disputed 必须是布尔值")
    dispute_reason = node.get("dispute_reason")
    if dispute_reason is not None:
        if len(str(dispute_reason)) > 200:
            errors.append("dispute_reason 太长（>200）")

    expire_at = node.get("expire_at")
    if expire_at is not None:
        expire_at = normalize_dateish(expire_at)
        if not _EXPIRE_RE.fullmatch(expire_at):
            errors.append(f"expire_at 格式应为 YYYY-MM-DD HH:MM:SS: {expire_at!r}")
        else:
            try:
                datetime.strptime(expire_at, "%Y-%m-%d %H:%M:%S")
            except ValueError:
                errors.append(f"expire_at 不是合法时间: {expire_at!r}")
        if kind != "daily":
            errors.append("expire_at 只允许 daily 使用")

    source = node.get("source")
    if source is not None:
        if not _as_list(source):
            errors.append("source 必须是数组")
        else:
            for s in source:
                ss = str(s or "")
                if not ss:
                    errors.append("source 有空项")
                elif not (_EVENT_RE.fullmatch(ss) or (_LEGACY_RE.fullmatch(ss) and allow_legacy)):
                    errors.append(f"source 非法: {ss!r}")

    # type 仅兼容旧字段；新写入应无 type。若存在，必须与 kind 派生一致。
    if "type" in node and node.get("type") is not None:
        if not allow_legacy:
            errors.append("type 不落盘；请删除 type，由 kind 派生")
        else:
            derived = derive_type(kind)
            if derived and str(node.get("type")) != derived:
                errors.append(f"type 与 kind 派生不一致: {node.get('type')!r} != {derived}")

    # 网络文件内部引用
    links = node.get("links")
    if links is not None:
        if not _as_list(links):
            errors.append("links 必须是数组")
        elif len(links) > 3:
            errors.append(f"links 最多 3 条，实际 {len(links)}")
        else:
            for l in links:
                if isinstance(l, dict):
                    if not l.get("to") or not l.get("rel"):
                        errors.append("links 项需含 rel/to")
                elif not str(l or "").strip():
                    errors.append("links 项为空")

    if node.get("label_status") is not None and str(node["label_status"]) not in _LABEL_STATUSES:
        errors.append(f"label_status 非法: {node.get('label_status')!r}")

    # 事件帧扩展（2026-12-06，全部可选，旧节点缺字段按 missing 处理）
    event_key = node.get("event_key")
    if event_key is not None:
        ek = str(event_key).strip()
        if not ek:
            errors.append("event_key 不能为空")
        elif len(ek) > 120:
            errors.append("event_key 太长（>120）")
        elif re.search(r"\s", ek):
            errors.append("event_key 不能含空白")

    motive = node.get("motive")
    if motive is not None:
        if not isinstance(motive, dict):
            errors.append("motive 必须是对象")
        else:
            status = str(motive.get("status") or "missing")
            if status not in MOTIVE_STATUSES:
                errors.append(f"motive.status 非法: {status!r}")
            text = str(motive.get("text") or "").strip()
            if status != "missing" and not text:
                errors.append("motive 非 missing 时必须有 text")
            if text and len(text) > 160:
                errors.append("motive.text 太长（>160）")

    object_owners = node.get("object_owners")
    if object_owners is not None:
        if not isinstance(object_owners, dict):
            errors.append("object_owners 必须是对象")
        else:
            known_objects = {str(x) for x in (node.get("objects") or [])}
            for obj, owner in object_owners.items():
                o = str(obj or "").strip()
                if not o:
                    errors.append("object_owners 有空键")
                elif o not in known_objects:
                    errors.append(f"object_owners 的键「{o}」不在 objects 里")
                if str(owner) not in OWNER_VALUES:
                    errors.append(f"object_owners[{o!r}] 归属非法: {owner!r}")

    if node.get("location_known") is not None and not isinstance(node["location_known"], bool):
        errors.append("location_known 必须是布尔值")

    errors.extend(_term_errors(node, source_text, require_provenance, known_proper))
    return errors


def validate_network(memories: list[dict], *, source_texts: dict[str, str] | None = None,
                     require_provenance: bool = False,
                     known_proper: Iterable[str] | None = None,
                     allow_legacy: bool = False) -> dict:
    """校验整张网络；返回 {ok, errors:[{id, errors}], ids, duplicate_ids}。"""
    source_texts = source_texts or {}
    by_ids: dict[str, int] = {}
    errors = []
    for m in memories:
        mid = str((m or {}).get("id") or "")
        by_ids[mid] = by_ids.get(mid, 0) + 1
        src = source_texts.get(mid)
        if src is None and (require_provenance or allow_legacy):
            src = provenance_text(m)
        for e in validate_node(m, source_text=src,
                               require_provenance=require_provenance,
                               known_proper=known_proper,
                               allow_legacy=allow_legacy):
            errors.append({"id": mid or "?", "errors": [e]})
    dup = [k for k, v in by_ids.items() if v > 1]
    return {"ok": not errors and not dup, "errors": errors,
            "ids": len(memories), "duplicate_ids": dup}


__all__ = [
    "KINDS", "WHO_VALUES", "KIND_WHO", "KIND_TO_TYPE", "MOODS", "MOOD_DEFAULT_WEIGHT",
    "STATUSES", "mood_name", "mood_weight", "normalize_moods", "mood_brief",
    "ENTITY_FIELDS", "derive_type", "provenance_text", "normalize_dateish",
    "MOTIVE_STATUSES", "OWNER_VALUES",
    "validate_node", "validate_network",
]
