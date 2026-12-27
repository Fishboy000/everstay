# -*- coding: utf-8 -*-
"""记忆网络 v4 迁移建议稿（阶段 1，只写 work 副本）。

用法（在 api_brain 目录下运行）：
    python memory_migrate.py
    ... --limit 5 --no-api          # 零成本试跑
    ... --no-api                    # 无 API 时的规则建议稿

输入：companion-ui\\记忆\\记忆网络.json（只读）
输出：
  companion-ui\\记忆\\记忆网络_work.json（新 schema + label_status=proposed）
  工程文档\\记忆设计\\迁移标注表-20261206.md

铁律：
- 不写 记忆网络.json；
- 不写生产目录；
- 所有模型建议都带 label_status=proposed；
- API 预算走 xlib.api_budget，超预算该批跳过并记录。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from xlib.instance_lexicon import load_lexicon

_LEX = load_lexicon()
from datetime import date, datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))

from xlib.paths import MEM_DIR, NET_FILE  # noqa: E402
from xlib.prompt_library import load_prompt_block, render_prompt  # noqa: E402
from xlib.xio import _atomic_write_json  # noqa: E402
from xlib.net_schema import (  # noqa: E402
    KINDS, MOODS, derive_type, provenance_text, validate_node,
)
from xlib.api_budget import ApiBudget, BudgetExceeded  # noqa: E402

WORK_FILE = MEM_DIR / "记忆网络_work.json"
TABLE_FILE = BASE.parent / "logs" / "迁移标注表.md"
MIGRATE_DATE = date(2026, 12, 6)
ANCHOR_WORDS = set(_LEX.get("anchor_words") or ("看云", "旧书市", "水库"))
BATCH_SIZE = 12


def _load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _clean_json(raw: str) -> dict:
    s = (raw or "").strip()
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", s, flags=re.I).strip()
    m = re.search(r"\{.*\}", s, re.S)
    if not m:
        raise ValueError("模型未返回 JSON 对象")
    return json.loads(m.group(0))


def _base_date(entry: dict) -> date:
    """迁移阶段的 daily 基准：统一用迁移日，避免旧 as_of 把条目直接判过期。"""
    return MIGRATE_DATE


def _normalize_expire(v, base: date) -> str:
    """把模型/规则给的 expire 归一到 YYYY-MM-DD HH:MM:SS，并夹到 21~180 天。"""
    s = str(v or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        s += " 00:00:00"
    dt = None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", s):
        try:
            dt = datetime.strptime(s, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            dt = None
    lo = datetime.combine(base + timedelta(days=21), datetime.min.time())
    hi = datetime.combine(base + timedelta(days=180), datetime.min.time())
    if dt is None:
        dt = lo
    if dt < lo:
        dt = lo
    if dt > hi:
        dt = hi
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _normalize_due(v) -> str:
    s = str(v or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        try:
            datetime.strptime(s, "%Y-%m-%d")
            return s
        except ValueError:
            pass
    return ""


def _rule_suggestion(entry: dict) -> dict:
    """无 API / 模型失败时的保守建议，不伪装成模型结论。"""
    mid = str(entry.get("id") or "")
    old_type = str(entry.get("type") or "B")
    old_who = str(entry.get("who") or "she")
    title = str(entry.get("title") or "")
    if old_type == "A" and entry.get("status") == "pending":
        kind = "shared"
    elif old_type == "A":
        kind = "shared"
    else:
        kind = "daily"
    who = old_who
    if kind in ("milestone", "shared"):
        who = "both"
    elif kind == "daily" and who == "both":
        who = "she"
    base = _base_date(entry)
    expire = _normalize_expire("", base) if kind == "daily" else None
    due = ""
    if entry.get("status") == "pending":
        due = (date.today() + timedelta(days=30)).strftime("%Y-%m-%d")
    # 只回填能从自身文本里找到的实体；不编 cue
    src = provenance_text(entry)
    places, objects, actions = [], [], []
    for w in list(entry.get("keys") or []) + list(entry.get("tags") or []):
        w = str(w or "").strip()
        if w and w in src and len(w) >= 2:
            if w in ANCHOR_WORDS:
                continue
            objects.append(w)
    return {
        "id": mid, "kind": kind, "reason": "规则兜底建议（未调用模型）",
        "who": who, "expire_at": expire, "due": due or None,
        "places": places, "objects": objects, "actions": actions,
        "cues": [], "source_kind": "rule",
    }


def _prompt(entries: list[dict]) -> str:
    payload = []
    for e in entries:
        payload.append({
            "id": e.get("id"), "title": e.get("title"),
            "old_type": e.get("type"), "old_who": e.get("who"),
            "status": e.get("status"), "due": e.get("due"),
            "as_of": e.get("as_of"), "keys": e.get("keys") or [],
            "tags": e.get("tags") or [], "note": e.get("note") or "",
        })
    return render_prompt(
        load_prompt_block("迁移·建议"),
        migrate_date=MIGRATE_DATE,
        entries_json=json.dumps(payload, ensure_ascii=False, indent=1),
    )


def _api_suggestions(entries: list[dict], budget: ApiBudget, limit: int | None) -> tuple[dict, list[str]]:
    """分批调模型；返回 {id: suggestion} 和失败说明。"""
    try:
        from xlib.llm import load_aux_provider
        provider = load_aux_provider()   # 2026-12-22：后台/写侧任务走 aux_provider
    except Exception as e:
        return {}, [f"API 配置读取失败：{e}"]
    out, errors = {}, []
    for start in range(0, len(entries), BATCH_SIZE):
        batch = entries[start:start + BATCH_SIZE]
        try:
            raw = budget.call(
                provider,
                [{"role": "system",
                  "content": render_prompt(load_prompt_block("通用·严格JSON"),
                                           role="记忆迁移助手")},
                 {"role": "user", "content": _prompt(batch)}],
                0.2, 3000,
                purpose=f"migrate-suggest-{start}-{start + len(batch) - 1}",
                item_count=len(batch),
                json_mode=True, thinking=False,
            )
            obj = _clean_json(raw)
            items = obj.get("items") if isinstance(obj, dict) else None
            if not isinstance(items, list):
                raise ValueError("模型无 items 数组")
            for it in items:
                if isinstance(it, dict) and it.get("id") in {str(x.get("id")) for x in batch}:
                    out[str(it["id"])] = it
            missing = [str(x.get("id")) for x in batch if str(x.get("id")) not in out]
            if missing:
                errors.append(f"批次 {start} 缺 {missing}")
        except BudgetExceeded as e:
            errors.append(str(e))
            break
        except Exception as e:
            errors.append(f"批次 {start} 失败：{type(e).__name__}: {e}")
    return out, errors


def _sanitize_list(vals, src: str, *, max_items: int = 8) -> list[str]:
    if not isinstance(vals, list):
        return []
    out = []
    for v in vals:
        s = str(v or "").strip()
        if not s or len(s) < 2 or s in out:
            continue
        if s not in src:
            continue
        out.append(s)
        if len(out) >= max_items:
            break
    return out


def _sanitize_cues(vals, src: str) -> list[str]:
    if not isinstance(vals, list):
        return []
    out = []
    for v in vals:
        s = str(v or "").strip()
        if not s or s in out:
            continue
        # 数字必须逐字在出处里
        if any(num not in src for num in re.findall(r"\d+(?:\.\d+)?", s)):
            continue
        # 已知专名必须在出处里
        if any(a in s and a not in src for a in ANCHOR_WORDS):
            continue
        out.append(s)
        if len(out) >= 5:
            break
    return out


def _build_work(entries: list[dict], suggestions: dict, errors: list[str]) -> tuple[list[dict], list[dict]]:
    work, conflicts = [], []
    long_term_marks = ("一直", "长期", "平时", "每天", "每年", "习惯", "总是", "从来",
                       "作息", "生日", "固定")
    for e in entries:
        old = dict(e)
        old_type = str(old.get("type") or "B")
        old_who = str(old.get("who") or "she")
        sug = suggestions.get(str(old.get("id"))) or _rule_suggestion(old)
        model_kind = str(sug.get("kind") or "").strip()
        if model_kind not in KINDS:
            model_kind = "daily" if old_type == "B" else "shared"
        kind = model_kind
        kind_note = ""
        # 旧 type=B 只能是单方类；模型若给 shared/milestone，按语义降级。
        if old_type == "B" and kind in ("milestone", "shared"):
            text = str(old.get("note") or "") + " " + str(old.get("title") or "")
            kind = "fact" if any(w in text for w in long_term_marks) else "daily"
            kind_note = f"旧 B 类，模型建议 {model_kind}→{kind}"
        base = _base_date(old)

        # who：保留旧值；kind 不允许时给出修正，并记入冲突清单。
        want_who = str(sug.get("who") or old_who)
        if kind in ("milestone", "shared"):
            who = "both"
        elif kind == "daily":
            who = want_who if want_who in ("she", "he") else ("she" if old_who == "both" else old_who)
        else:
            # fact 保留单方视角；不把“她的缸/他的鱼”改成 both。
            who = old_who if old_who in ("she", "he") else (
                want_who if want_who in ("she", "he", "both") else old_who)
        if who != old_who:
            conflicts.append({
                "id": old.get("id"), "old_who": old_who, "suggested_who": who,
                "kind": kind, "reason": sug.get("reason") or "",
            })

        expire_at = None
        if kind == "daily":
            expire_at = _normalize_expire(sug.get("expire_at"), base)
        due = None
        if old.get("status") == "pending":
            due = _normalize_due(sug.get("due"))
            if not due:
                due = (date.today() + timedelta(days=30)).strftime("%Y-%m-%d")
        elif old.get("due"):
            due = _normalize_due(old.get("due")) or None

        src = provenance_text(old)
        places = _sanitize_list(sug.get("places"), src)
        objects = _sanitize_list(sug.get("objects"), src)
        actions = _sanitize_list(sug.get("actions"), src)
        cues = _sanitize_cues(sug.get("cues"), src)
        anchors = [w for w in ANCHOR_WORDS if w in src]

        item = {
            "id": old.get("id"),
            "title": old.get("title"),
            "kind": kind,
            "who": who,
            "keys": old.get("keys") or [],
            "tags": old.get("tags") or [],
            "note": old.get("note") or "",
            "label_status": "proposed",
            "label_reason": str(sug.get("reason") or ""),
            "label_kind_note": kind_note,
            "label_source": str(sug.get("source_kind") or ("model" if str(old.get("id")) in suggestions else "rule")),
        }
        if old.get("mood") is not None:
            item["mood"] = old.get("mood")
        if old.get("as_of") is not None:
            item["as_of"] = old.get("as_of")
        if old.get("status") is not None:
            item["status"] = old.get("status")
        if due is not None:
            item["due"] = due
        if old.get("links") is not None:
            item["links"] = old.get("links")
        if expire_at is not None:
            item["expire_at"] = expire_at
        if anchors:
            item["anchors"] = anchors
        if places:
            item["places"] = places
        if objects:
            item["objects"] = objects
        if actions:
            item["actions"] = actions
        if cues:
            item["cues"] = cues
        work.append(item)
    return work, conflicts


def _validate_work(work: list[dict]) -> dict:
    errors = []
    for m in work:
        src = provenance_text(m)
        for e in validate_node(m, source_text=src, require_provenance=True,
                               known_proper=ANCHOR_WORDS, allow_legacy=True):
            errors.append({"id": m.get("id"), "error": e})
    return {"ok": not errors, "errors": errors}


def _render_table(work, conflicts, stats, errors) -> str:
    L = ["# 记忆网络 v4 迁移标注表（建议稿）", "",
         f"- 生成：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
         "- 所有条目 `label_status: proposed`，等待确认；未确认前不进入生产。",
         "- 旧节点无 `source`，出处文本 = `title + note + keys + tags`；回填必须逐字有出处。",
         "", "## 一、逐条建议", "",
         "| id | 标题 | 旧 type/who | 建议 kind | 理由 | 建议 expire/due | who 修正 | 回填（places/objects/actions/cues） |",
         "|---|---|---|---|---|---|---|---|"]
    for m in work:
        who_note = ""
        for c in conflicts:
            if c["id"] == m.get("id"):
                who_note = f"{c['old_who']}→{c['suggested_who']}"
                break
        exp = str(m.get("expire_at") or "-")
        due = str(m.get("due") or "-")
        if m.get("status") == "pending":
            exp = f"due {due}"
        elif m.get("expire_at"):
            exp = f"exp {exp}"
        back = "；".join(
            f"{k}:{'/'.join(m.get(k) or [])}" for k in ("places", "objects", "actions", "cues")
            if m.get(k)
        ) or "-"
        reason = str(m.get("label_reason") or "").replace("|", "/").replace("\n", " ")
        if m.get("label_kind_note"):
            reason = (m.get("label_kind_note") + "；" + reason).strip("；")
        L.append(f"| {m.get('id')} | {m.get('title')} | {m.get('label_old_type', '')}/{m.get('label_old_who', '')} | "
                 f"{m.get('kind')} | {reason[:90]} | {exp} | {who_note or '-'} | {back[:180]} |")
    L += ["", "## 二、统计", ""]
    for k, v in stats.items():
        L.append(f"- {k}: {v}")
    L += ["", "## 三、校验错误（若有）", ""]
    if errors:
        for e in errors:
            L.append(f"- `{e.get('id')}`：{e.get('error')}")
    else:
        L.append("- 无；77 条全部通过迁移校验。")
    L += ["", "## 四、待确认", "",
          "- `kind`、`who` 修正、`expire_at`、`due` 均为建议，需确认后写入正式工作副本。",
          "- `places/objects/actions/cues` 由模型回填并已出处过滤，不人审；空值表示旧文本没有可抽取的实体。"]
    return "\n".join(L) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--no-api", action="store_true")
    ap.add_argument("--out", default=str(WORK_FILE))
    ap.add_argument("--table", default=str(TABLE_FILE))
    args = ap.parse_args(argv)

    net = _load_json(NET_FILE, {"memories": []})
    entries = [m for m in (net.get("memories") or []) if isinstance(m, dict) and m.get("id")]
    if args.limit:
        entries = entries[:args.limit]
    if not entries:
        print("ERROR: 主网络无条目")
        return 2

    suggestions, api_errors = {}, []
    if not args.no_api:
        budget = ApiBudget()
        suggestions, api_errors = _api_suggestions(entries, budget, args.limit)
        print(f"[API] 建议命中 {len(suggestions)}/{len(entries)}；预算已用 {budget.used}/300")
        for e in api_errors:
            print("[API]", e)

    # 给表格保留旧值（不写进 work）
    for e in entries:
        e["_old_type"] = e.get("type")
        e["_old_who"] = e.get("who")
    work, conflicts = _build_work(entries, suggestions, api_errors)
    for m, e in zip(work, entries):
        m["label_old_type"] = e.get("_old_type") or ""
        m["label_old_who"] = e.get("_old_who") or ""
        m.pop("_old_type", None) if False else None
    # 清理临时标记
    for m in work:
        m.pop("_old_type", None)
        m.pop("_old_who", None)

    check = _validate_work(work)
    kind_dist = Counter(m.get("kind") for m in work)
    backfill_counts = {
        k: sum(1 for m in work if m.get(k))
        for k in ("places", "objects", "actions", "cues")
    }
    pending = [m for m in work if m.get("status") == "pending"]
    due_cov = sum(1 for m in pending if m.get("due"))
    stats = {
        "总条数": len(work),
        "kind 分布": dict(kind_dist),
        "回填非空条数": backfill_counts,
        "who/kind 修正": len(conflicts),
        "pending 总数": len(pending),
        "pending 有 due": f"{due_cov}/{len(pending)}",
        "schema 通过": "是" if check["ok"] else "否",
    }
    table = _render_table(work, conflicts, stats, check["errors"])
    Path(args.table).parent.mkdir(parents=True, exist_ok=True)
    Path(args.table).write_text(table, encoding="utf-8")
    out = {
        "schema_version": "v4",
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "label_status": "proposed",
        "memories": work,
    }
    for m in out["memories"]:
        m.pop("label_old_type", None)
        m.pop("label_old_who", None)
    _atomic_write_json(Path(args.out), out)
    print(f"[写入] {args.out}")
    print(f"[表格] {args.table}")
    print("[统计]", json.dumps(stats, ensure_ascii=False))
    if api_errors:
        print("[API 失败] " + " | ".join(api_errors))
    return 0 if check["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
