# -*- coding: utf-8 -*-
"""记忆沉淀 · episode 聚合（原始事件入网后的第二层压缩）。

目标：同一件事在多条节点里出现时（如八号生日在 11-02/11-03 各一条、线代考试在
考前/考后各一条），把它们合并成一条 episode 节点。不是按时间做摘要，也不是把
所有节点都压成一条；只合并“有明确同一话题证据”的小簇。

设计：
- 只处理 shared/milestone/trivia（daily 有自己的 expire_at，第一版不碰）。
- 聚类证据：同 due、共享钥匙词、共享具体 tag、标题/note 相似度；日期差默认≤10天。
- 每簇最多 5 条，避免链式合并把无关事件拖进来；超出的按日期拆开。
- 合并节点由模型写标题/正文/词表；代码负责 source 并集、as_of、status/due、
  merged_from、schema 校验。模型不能凭空造实体。
- 先写 out 副本，不覆盖 net；CLI 默认 out=net 同目录的 记忆网络_episode.json。

用法（在 api_brain 目录下运行）：
    python memory_consolidate.py --net 记忆网络_work.json --out 记忆网络_episode.json
    python memory_consolidate.py --net 记忆网络_work.json --dry-run
"""
from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import re
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))

from memory_ingest import _clean_json, _prep_node, _read_json  # noqa: E402
from xlib.api_budget import ApiBudget, BudgetExceeded  # noqa: E402
from xlib.llm import load_aux_provider  # noqa: E402
from xlib.prompt_library import load_prompt_block, render_prompt  # noqa: E402
from xlib.text_order import chronology_ok as _chronology_ok  # noqa: E402
from xlib.xio import _atomic_write_json  # noqa: E402

WORK_FILE = BASE.parent / "companion-ui" / "记忆" / "记忆网络_work.json"
ELIGIBLE_KINDS = ("shared", "milestone", "trivia")
MAX_GAP_DAYS = 10
MAX_CLUSTER = 5
TITLE_SIM = 0.55
NOTE_SIM = 0.45
PAIR_SCORE_MIN = 2

# 这些词只说明“日常/关系/时间”，不能单独作为同一件事的证据。
GENERIC_GROUP_TAGS = {
    "约定", "考试", "安心", "日常", "线上", "当面", "聊天", "聊",
    "晚上", "中午", "下午", "早上", "今天", "昨天", "明天",
    "我们", "他", "我", "事情", "时候", "生活", "回忆",
}




def _norm_sim(s: str) -> str:
    return re.sub(r"[\s，。！？、,.!?：:；;“”\"'（）()《》<>·\-]+", "", str(s or ""))


def _date(s: str) -> datetime | None:
    try:
        return datetime.strptime(str(s or "")[:10], "%Y-%m-%d")
    except Exception:
        return None


def _day_gap(a: dict, b: dict) -> int:
    da, db = _date(a.get("as_of")), _date(b.get("as_of"))
    if not da or not db:
        return 9999
    return abs((da - db).days)


def _terms(node: dict) -> set[str]:
    """聚类用具体词：keys/tags/objects/actions/places/people；不含 anchors，避免同锚不同事。"""
    out = set()
    for f in ("keys", "tags", "objects", "actions", "places", "people"):
        for x in (node.get(f) or []):
            s = str(x or "").strip()
            if len(s) < 2 or s in GENERIC_GROUP_TAGS:
                continue
            out.add(s)
    return out


def _keys(node: dict) -> set[str]:
    return {str(x).strip() for x in (node.get("keys") or []) if str(x).strip()}


def _eligible(node: dict) -> bool:
    return (str(node.get("kind") or "") in ELIGIBLE_KINDS
            and bool(node.get("source")) and bool(node.get("id")))


def _pair_score(a: dict, b: dict) -> int:
    """0=无关；>=PAIR_SCORE_MIN 可进同一簇。"""
    if not _eligible(a) or not _eligible(b):
        return 0
    gap = _day_gap(a, b)
    if gap > MAX_GAP_DAYS:
        return 0
    same_due = bool(a.get("due")) and str(a.get("due")) == str(b.get("due"))
    shared_keys = _keys(a) & _keys(b)
    shared_terms = _terms(a) & _terms(b)
    t_sim = difflib.SequenceMatcher(None, _norm_sim(a.get("title")),
                                    _norm_sim(b.get("title"))).ratio()
    n_sim = difflib.SequenceMatcher(None, _norm_sim(a.get("note")),
                                    _norm_sim(b.get("note"))).ratio()
    score = 0
    # 同 due + 有共同话题：生日类，两个节点都是同一约定。
    if same_due and (shared_terms or t_sim >= 0.35):
        score += 3
    # 同一个钥匙词 + 相邻日期 + 两边标题都出现该词：考试/行程类的前后阶段。
    title_a, title_b = _norm_sim(a.get("title")), _norm_sim(b.get("title"))
    shared_in_titles = {k for k in shared_keys if _norm_sim(k) in title_a and _norm_sim(k) in title_b}
    if shared_in_titles and gap <= 3:
        score += 3
    # 共同具体词 + 标题/正文都相近：同话题的不同侧面。只靠标题像不够，避免同类词串到别的事上。
    if shared_terms and gap <= 7 and t_sim >= TITLE_SIM and n_sim >= NOTE_SIM:
        score += 2
    # 标题和正文都高度相似：保守兜底。
    if t_sim >= 0.70 and n_sim >= 0.60 and gap <= 7:
        score += 2
    return score


def _clusters(memories: list[dict]) -> list[list[dict]]:
    """并查集聚类；每簇最多 MAX_CLUSTER，超出的按日期拆开。"""
    nodes = [m for m in memories if _eligible(m)]
    parent = {str(m["id"]): str(m["id"]) for m in nodes}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for i, a in enumerate(nodes):
        for b in nodes[i + 1:]:
            if _pair_score(a, b) >= PAIR_SCORE_MIN:
                union(str(a["id"]), str(b["id"]))

    groups: dict[str, list[dict]] = {}
    for m in nodes:
        groups.setdefault(find(str(m["id"])), []).append(m)

    out = []
    for rows in groups.values():
        if len(rows) < 2:
            continue
        rows.sort(key=lambda x: (str(x.get("as_of") or ""), str(x.get("id") or "")))
        for i in range(0, len(rows), MAX_CLUSTER):
            chunk = rows[i:i + MAX_CLUSTER]
            if len(chunk) >= 2:
                out.append(chunk)
    return out


def _compact(node: dict) -> dict:
    fields = ("id", "title", "kind", "who", "note", "source", "keys", "tags",
              "places", "objects", "actions", "people", "anchors", "cues",
              "emotions", "environments", "mood", "status", "due", "as_of",
              "valid_from", "valid_to", "superseded_by", "supersedes",
              "disputed", "dispute_reason", "origin", "merged_from")
    return {k: node.get(k) for k in fields if k in node}


def _merge_prompt(nodes: list[dict]) -> str:
    return render_prompt(
        load_prompt_block("网络·episode聚合"),
        nodes_json=json.dumps([_compact(x) for x in nodes], ensure_ascii=False, indent=2),
    )


def _union_list(nodes: list[dict], field: str, cap: int) -> list:
    out = []
    for n in nodes:
        for x in (n.get(field) or []):
            if x not in out:
                out.append(x)
    return out[:cap]


def _fallback_note(nodes: list[dict]) -> str:
    parts = []
    for n in nodes:
        s = str(n.get("note") or "").strip()
        if s and s not in parts:
            parts.append(s)
    return "。".join(p.rstrip("。") for p in parts) + "。"


def _merge_id(nodes: list[dict], used: set[str]) -> str:
    seed = "|".join(str(n.get("id")) for n in nodes)
    h = hashlib.sha1(seed.encode("utf-8")).hexdigest()[:8]
    base = "ep-%s-%s" % (str(max(n.get("as_of") or "" for n in nodes))[:10].replace("-", ""), h)
    nid, i = base, 2
    while nid in used:
        nid = "%s-%d" % (base, i)
        i += 1
    return nid


def _pick_kind_who(nodes: list[dict]) -> tuple[str, str]:
    kinds = {str(n.get("kind") or "") for n in nodes}
    whos = {str(n.get("who") or "") for n in nodes}
    if "milestone" in kinds and kinds <= {"milestone", "shared"}:
        kind = "milestone"
    elif kinds == {"trivia"}:
        kind = "trivia"
    else:
        kind = "shared"
    if kind in ("shared", "milestone") or "both" in whos or len(whos) > 1:
        who = "both"
    else:
        who = next(iter(whos)) if whos else "both"
    return kind, who


def _status_due(nodes: list[dict]) -> tuple[str | None, str | None]:
    """所有子节点都 pending 且 due 一致 → pending；只要有一个已落地 → 不再 pending。"""
    dues = []
    for n in nodes:
        if str(n.get("status") or "") != "pending":
            return None, None
        d = str(n.get("due") or "")
        if not d:
            return None, None
        dues.append(d)
    if len(set(dues)) == 1:
        return "pending", dues[0]
    return None, None


def _events_by_id(nodes: list[dict]) -> dict:
    """给 _prep_node 做 provenance 校验的伪事件：每条的正文=该子节点的全部文本。"""
    out = {}
    for n in nodes:
        text = " ".join(str(n.get(f) or "") for f in
                        ("title", "note", "keys", "tags", "places", "objects",
                         "actions", "people", "anchors", "cues", "emotions", "environments"))
        for sid in (n.get("source") or []):
            out[str(sid)] = {"date": str(n.get("as_of") or "")[:10], "line": text}
    return out


def _build_merged(raw: dict, nodes: list[dict], used: set[str]) -> dict:
    """模型输出 + 代码派生字段 → 通过 _prep_node 校验的节点。"""
    raw = dict(raw or {})
    raw_title = str(raw.get("title") or "").strip()
    if raw_title and len(raw_title) < 2:
        raise ValueError("合并输出 title 过短")
    raw["title"] = raw_title or str(nodes[0].get("title") or "").strip()
    raw["note"] = str(raw.get("note") or "").strip() or _fallback_note(nodes)
    raw["note"] = re.sub(r"；+", "。", raw["note"]).strip()
    if raw["note"] and not raw["note"].endswith(("。", "！", "？")):
        raw["note"] += "。"
    for f, cap in (("keys", 2), ("tags", 8), ("cues", 5), ("places", 12),
                   ("objects", 12), ("actions", 12), ("people", 12), ("anchors", 4),
                   ("emotions", 12), ("environments", 12)):
        if not isinstance(raw.get(f), list) or not raw.get(f):
            raw[f] = _union_list(nodes, f, cap)
        else:
            raw[f] = [str(x).strip() for x in raw[f] if str(x).strip()][:cap]
    if not isinstance(raw.get("mood"), list):
        raw["mood"] = []
    kind, who = _pick_kind_who(nodes)
    raw["kind"], raw["who"] = kind, who
    raw["source"] = sorted({str(s) for n in nodes for s in (n.get("source") or []) if str(s)})
    raw["as_of"] = max(str(n.get("as_of") or "")[:10] for n in nodes)
    raw["status"], raw["due"] = _status_due(nodes)
    raw.pop("expire_at", None)
    raw["id"] = _merge_id(nodes, used)
    raw["merged_from"] = [str(n.get("id")) for n in nodes]
    raw["origin"] = "auto"

    prep = _prep_node(raw, _events_by_id(nodes), used, set(), check_chronology=False)
    prep["merged_from"] = raw["merged_from"]
    return prep


def run_consolidate(net_path: Path, out_path: Path, *, call_fn=None, dry_run=False,
                    max_gap=MAX_GAP_DAYS, max_cluster=MAX_CLUSTER, log=print) -> dict:
    global MAX_GAP_DAYS, MAX_CLUSTER
    MAX_GAP_DAYS, MAX_CLUSTER = int(max_gap), int(max_cluster)
    data = _read_json(Path(net_path), {"memories": []})
    memories = [m for m in (data.get("memories") or []) if isinstance(m, dict) and m.get("id")]
    stats = {"input": len(memories), "clusters": 0, "merged": 0, "errors": [],
             "nodes_after": len(memories), "merged_from": [], "api_calls": 0}
    clusters = _clusters(memories)
    stats["clusters"] = len(clusters)
    if not clusters:
        log("[聚合] 没有可合并的簇")
        return stats

    used = {str(m.get("id")) for m in memories}
    result = list(memories)
    for ci, cluster in enumerate(clusters, 1):
        ids = [str(n.get("id")) for n in cluster]
        log("[聚合] 簇 %d: %s" % (ci, " / ".join(ids)))
        if dry_run and call_fn is None:
            stats["merged_from"].append(ids)
            continue
        try:
            raw = None
            merged = None
            for attempt in range(2):
                prompt = _merge_prompt(cluster)
                if attempt:
                    prompt += "\n\n" + render_prompt(
                        load_prompt_block("网络·episode聚合·重试"),
                        prev_note=(merged.get("note") if merged else ""),
                    )
                stats["api_calls"] += 1
                raw = call_fn(prompt, "episode-merge-%d" % ci, len(cluster)) if call_fn else None
                if raw is None:
                    raise RuntimeError("无模型调用器")
                obj = _clean_json(raw)
                merged = _build_merged(obj, cluster, used)
                if _chronology_ok(merged.get("note")):
                    break
            if merged is None or not _chronology_ok(merged.get("note")):
                raise RuntimeError("note 时间顺序仍不合格")
            used.add(merged["id"])
            # 在第一个子节点位置插入合并节点，删除其余子节点。
            first = min(i for i, m in enumerate(result) if str(m.get("id")) in ids)
            result = [m for m in result if str(m.get("id")) not in ids]
            result.insert(min(first, len(result)), merged)
            stats["merged"] += 1
            stats["merged_from"].append(ids)
        except BudgetExceeded as e:
            stats["errors"].append({"ids": ids, "error": "BudgetExceeded: %s" % e})
            break
        except Exception as e:
            stats["errors"].append({"ids": ids, "error": "%s: %s" % (type(e).__name__, e)})
    stats["nodes_after"] = len(result)
    if not dry_run and stats["merged"]:
        out = dict(data)
        out["memories"] = result
        _atomic_write_json(Path(out_path), out)
        log("[聚合] 写入 %s：%d → %d（合并 %d 簇）"
            % (out_path, stats["input"], stats["nodes_after"], stats["merged"]))
    elif dry_run:
        log("[聚合] DRY-RUN：%d 簇，未写盘" % len(clusters))
    return stats


def _provider():
    # 2026-12-22：后台/写侧任务统一走 aux_provider（未配置=主 provider）
    return load_aux_provider()


def _call_default(provider, budget, messages, purpose, item_count):
    return budget.call(provider, messages, 0.25, 3000,
                       purpose=purpose, item_count=item_count,
                       json_mode=True, thinking=False)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--net", default=str(WORK_FILE))
    ap.add_argument("--out", default="")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--max-gap", type=int, default=MAX_GAP_DAYS)
    ap.add_argument("--max-cluster", type=int, default=MAX_CLUSTER)
    args = ap.parse_args(argv)
    net = Path(args.net)
    out = Path(args.out) if args.out else net.with_name(net.stem + "_episode.json")
    if out.resolve() == (net.parent / "记忆网络.json").resolve():
        print("ERROR: 拒绝写主网络 记忆网络.json")
        return 2
    provider = _provider()
    budget = ApiBudget()
    def call_fn(prompt, purpose, item_count):
        return _call_default(provider, budget,
                             [{"role": "system",
                               "content": render_prompt(load_prompt_block("通用·严格JSON"),
                                                        role="episode 聚合器")},
                              {"role": "user", "content": prompt}],
                             purpose, item_count)
    stats = run_consolidate(net, out, call_fn=call_fn, dry_run=args.dry_run,
                            max_gap=args.max_gap, max_cluster=args.max_cluster)
    print(json.dumps(stats, ensure_ascii=False, indent=1))
    print("[预算] 已用 %d/%d" % (budget.used, budget.max_calls))
    return 0


if __name__ == "__main__":
    sys.exit(main())
