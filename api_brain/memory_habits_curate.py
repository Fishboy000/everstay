# -*- coding: utf-8 -*-
"""memory_habits_curate —— 「默契候选池」清理（默认 dry-run 预览 / --apply 才落盘）。

只看两份输入：他/默契.md 的「相处默契」（只读、绝不自动改）和「默契候选」（可归并/标待固化/归档）。
不依赖记忆网络.json、不调真实模型（测试可注入 fake call_fn）。

提示词块：`后台提示词库.md` 的「默契维护·候选池清理」。
模型输出 JSON：
    {
      "consolidate_ops": [{"matches": [...], "text": "...", "dates": [...], "candidate_type": "rule|ritual|habit", "reason": "..."}],
      "promote_ops":     [{"match": "...", "text": "可选", "dates": [...], "candidate_type": "...", "reason": "..."}],
      "archive_ops":     [{"match": "...", "reason": "duplicate_of_promoted|one_off_event|superseded", "reason_detail": "..."}],
      "base_generalize_suggestions": [{"current": "...", "suggest": "...", "reason": "..."}]
    }

落盘（仅 --apply）：
  · consolidate_ops → memory_habits.consolidate_candidates（写前备份 + 固化记录 + 保留日期并集；
    promote 由阈值决定：habit ≥3 个不同日期，rule/ritual ≥1 个）；
  · promote_ops     → memory_habits.mark_candidate_pending（只标 [待固化]，不搬进相处默契）；
  · archive_ops     → memory_habits.archive_candidate（备份 + 固化记录 action=archive + 归档 jsonl）；
  · base_generalize_suggestions 只写进预览，不自动应用。
同一行候选只能被一个 op 命中；冲突的 op 在预览阶段就被剔除并记入 errors。

CLI（在 api_brain 目录下运行）：
    python memory_habits_curate.py                 # 默认 dry-run，出预览到 工程文档/记忆设计/维护预览/
    python memory_habits_curate.py --apply         # 才真正写入 默契.md / 固化记录 / 归档库
    python memory_habits_curate.py --provider aux --out-dir <目录>
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent
ROOT = BASE.parent
sys.path.insert(0, str(BASE))

from memory_ingest import _clean_json  # noqa: E402
import memory_habits as mh  # noqa: E402
from xlib.clock import local_now  # noqa: E402
from xlib.prompt_library import load_prompt_block, render_prompt  # noqa: E402
from xlib.xio import _atomic_write, _atomic_write_json  # noqa: E402

HABITS_DEFAULT = mh.HABITS_DEFAULT
OUT_DIR_DEFAULT = ROOT / "工程文档" / "记忆设计" / "维护预览"
PROMPT_BLOCK = "默契维护·候选池清理"
MAX_CONSOLIDATE = 20
MAX_PROMOTE = 10
MAX_ARCHIVE = 60
MAX_SUGGEST = 8

_DATE_RE = re.compile(r"^(?:\d{1,2}/\d{1,2}|\d{4}-\d{2}-\d{2})$")


# ---------------------------------------------------------------- 小工具

def _one_line(s, limit=200) -> str:
    return " ".join(str(s or "").split()).strip()[:limit]


def _day_key(tok: str) -> str:
    """把 12/2、2026-12-02 统一成 12/02，用于「不同日期」计数。"""
    t = str(tok or "").strip()
    m = re.match(r"^(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})", t)
    if m:
        return "%d/%d" % (int(m.group(2)), int(m.group(3)))
    m = re.match(r"^(\d{1,2})[/-](\d{1,2})$", t)
    if m:
        return "%d/%d" % (int(m.group(1)), int(m.group(2)))
    return t


def distinct_days(dates) -> int:
    """不同日期数（去重、跨 MM/DD 与 YYYY-MM-DD 标注归一）。"""
    keys = set()
    for d in dates or []:
        for tok in mh._split_date_tokens(d):
            k = _day_key(tok)
            if k:
                keys.add(k)
    return len(keys)


def _clean_dates(raw):
    """→ (dates, error)：只接受 MM/DD 或 YYYY-MM-DD，最多 20 个，去重保序。"""
    if raw is None:
        return [], ""
    if not isinstance(raw, list):
        return [], "dates 不是数组"
    out = []
    for x in raw:
        s = str(x or "").strip()
        if not s:
            continue
        if not _DATE_RE.match(s):
            return [], "dates 格式非法: %r" % x
        if s not in out:
            out.append(s)
    return out[:20], ""


def _provider(name: str):
    from xlib.llm import load_config, load_aux_provider
    cfg, main_provider, _persona = load_config()
    if str(name or "main").lower() == "aux":
        return load_aux_provider(cfg)
    return main_provider


def _call_model(provider, prompt: str) -> str:
    from xlib.llm import call_api
    messages = [
        {"role": "system", "content": render_prompt(load_prompt_block("通用·严格JSON"),
                                                     role="默契候选池整理助手")},
        {"role": "user", "content": prompt},
    ]
    return call_api(provider, messages, 0.2, 8000, json_mode=True, thinking=False)


# ---------------------------------------------------------------- 提示词输入

def _section_lines(lines, key):
    b = mh._section_bounds(lines, key)
    if not b:
        return []
    return lines[b[0]:b[1]]


def build_prompt(habits_path, now: datetime):
    """读默契.md → 渲染「默契维护·候选池清理」提示词；返回 (prompt, ctx)。"""
    p = Path(habits_path)
    raw = p.read_bytes()
    text, _bom, _nl, _end = mh._decode_doc(raw)
    lines = text.splitlines()
    base_lines = [ln for ln in _section_lines(lines, mh.SEC_BASE) if ln.strip()]
    cand_lines = []
    b = mh._section_bounds(lines, mh.SEC_CAND)
    if b:
        for i in range(b[0], b[1]):
            if lines[i].strip():
                cand_lines.append("%4d| %s" % (i + 1, lines[i]))
    items = mh.load_habits(p)
    base_items = [x for x in items[mh.SEC_BASE] if not x["group"]]
    cand_items = [x for x in items[mh.SEC_CAND] if not x["group"]]
    dist = Counter(distinct_days([x.get("date") or ""]) for x in cand_items)
    pending = sum(1 for x in cand_items if x.get("pending"))
    stats = ("相处默契 %d 条（含分类行 %d 条）；默契候选 %d 条（其中 [待固化] %d 条）；"
             "候选按不同日期数分布：1 天 %d 条 / 2 天 %d 条 / ≥3 天 %d 条"
             % (len(base_items), len(items[mh.SEC_BASE]) - len(base_items),
                len(cand_items), pending, dist.get(1, 0), dist.get(2, 0),
                sum(v for k, v in dist.items() if k >= 3)))
    prompt = render_prompt(
        load_prompt_block(PROMPT_BLOCK),
        today=now.strftime("%Y-%m-%d"),
        stats=stats,
        base_md="\n".join(base_lines) or "（无）",
        candidates_md="\n".join(cand_lines) or "（无）",
    )
    ctx = {"base_items": base_items, "cand_items": cand_items, "stats": stats,
           "cand_count": len(cand_items), "base_count": len(base_items)}
    return prompt, ctx


# ---------------------------------------------------------------- 校验

def _clean_op_text(raw) -> str:
    """清理模型给的候选正文：去行首 `- ` / `[待固化]` / 尾部日期括号 / 〔…〕 标记。"""
    t = re.sub(r"^-\s+", "", str(raw or "").strip())
    return mh._loose_body(t)


def _find_cand_hits(match: str, cand_items: list[dict]) -> list[dict]:
    m = str(match or "").strip()
    if not m:
        return []
    return [it for it in cand_items if not it.get("group") and m in it["raw"]]


def _tag_of(item: dict) -> str:
    return item.get("tag") or ""


def validate_curation(obj, base_items: list[dict], cand_items: list[dict]) -> dict:
    """校验模型输出：matches 必须唯一命中当前候选、归档类目合法、同一行不被多个 op 命中。"""
    out = {"consolidate_ops": [], "promote_ops": [], "archive_ops": [],
           "base_generalize_suggestions": [], "errors": [], "warnings": [],
           "dropped": [], "raw_counts": {}}
    if not isinstance(obj, dict):
        out["errors"].append("模型输出不是 JSON 对象")
        return out
    used_lines = set()  # 被占用的候选行 raw（同一行只允许一个 op）

    def _take(hits, label):
        raws = [it["raw"] for it in hits]
        clash = [r for r in raws if r in used_lines]
        if clash:
            out["errors"].append("%s 与前面的 op 命中同一候选行，已跳过: %s"
                                 % (label, clash[0][:48]))
            out["dropped"].append({"kind": label, "lines": [r.strip() for r in clash]})
            return None
        for r in raws:
            used_lines.add(r)
        return hits

    # ---- 1) consolidate_ops
    raw_cons = obj.get("consolidate_ops")
    if raw_cons is None:
        raw_cons = []
    if not isinstance(raw_cons, list):
        out["errors"].append("consolidate_ops 不是数组")
        raw_cons = []
    out["raw_counts"]["consolidate_ops"] = len(raw_cons)
    new_texts = []
    for idx, op in enumerate(raw_cons[:MAX_CONSOLIDATE]):
        label = "consolidate_ops[%d]" % idx
        if not isinstance(op, dict):
            out["errors"].append("%s 不是对象" % label)
            continue
        raw_matches = op.get("matches") or []
        matches = []
        for x in (raw_matches if isinstance(raw_matches, list) else []):
            s = str(x or "").strip()
            if s and s not in matches:
                matches.append(s)
        if len(matches) < 2:
            out["errors"].append("%s 至少需要 2 条不同候选片段: %s" % (label, str(matches)[:40]))
            continue
        ct, ct_err = mh.parse_candidate_type(op.get("candidate_type"))
        if ct is None:
            out["errors"].append("%s %s" % (label, ct_err))
            continue
        if not str(op.get("candidate_type") or "").strip():
            out["warnings"].append("%s 未写 candidate_type，已按 habit 处理" % label)
        hit_groups = []
        bad = False
        for m in matches:
            hh = _find_cand_hits(m, cand_items)
            if len(hh) != 1:
                out["errors"].append("%s match %s命中 %d 条候选: %s"
                                     % (label, "不唯一" if len(hh) > 1 else "找不到", len(hh), m[:28]))
                bad = True
                break
            if any(hh[0] is it for grp in hit_groups for it in grp):
                out["errors"].append("%s 多条片段指向同一候选行: %s" % (label, m[:28]))
                bad = True
                break
            hit_groups.append(hh)
        if bad:
            continue
        hits = [g[0] for g in hit_groups]
        clean = _clean_op_text(op.get("text"))
        if clean and not mh._TAG_RE.match(clean):
            tg = _tag_of(hits[0])
            if tg:
                clean = "[%s] %s" % (tg, clean)
        if len(clean) < 4 or len(clean) > 160:
            out["errors"].append("%s text 长度不合法（需 4~160 字）: %r" % (label, clean[:30]))
            continue
        dates, derr = _clean_dates(op.get("dates"))
        if derr:
            out["errors"].append("%s %s" % (label, derr))
            continue
        taken = _take(hits, label)
        if taken is None:
            continue
        all_days = list(dates)
        for it in hits:
            all_days.extend(mh._split_date_tokens(it.get("date") or ""))
        nd = distinct_days(all_days)
        min_days = mh.min_promote_dates(ct)
        promote = nd >= min_days
        if not promote:
            out["warnings"].append("%s 归并后仅 %d 个不同日期（%s 需 ≥%d），不标 [待固化]: %s"
                                   % (label, nd, ct, min_days, clean[:24]))
        out["consolidate_ops"].append({
            "matches": matches, "text": clean, "dates": dates,
            "candidate_type": ct, "promote": promote,
            "distinct_days": nd, "matched_lines": [it["raw"].strip() for it in hits],
            "reason": _one_line(op.get("reason"), 300),
        })
        new_texts.append((label, clean))

    # ---- 2) promote_ops
    raw_prom = obj.get("promote_ops")
    if raw_prom is None:
        raw_prom = []
    if not isinstance(raw_prom, list):
        out["errors"].append("promote_ops 不是数组")
        raw_prom = []
    out["raw_counts"]["promote_ops"] = len(raw_prom)
    for idx, op in enumerate(raw_prom[:MAX_PROMOTE]):
        label = "promote_ops[%d]" % idx
        if not isinstance(op, dict):
            out["errors"].append("%s 不是对象" % label)
            continue
        match = str(op.get("match") or "").strip()
        hh = _find_cand_hits(match, cand_items)
        if len(hh) != 1:
            out["errors"].append("%s match %s命中 %d 条候选: %s"
                                 % (label, "不唯一" if len(hh) > 1 else "找不到", len(hh), match[:28]))
            continue
        it = hh[0]
        ct, ct_err = mh.parse_candidate_type(op.get("candidate_type"))
        if ct is None:
            out["errors"].append("%s %s" % (label, ct_err))
            continue
        if not str(op.get("candidate_type") or "").strip():
            out["warnings"].append("%s 未写 candidate_type，已按 habit 处理" % label)
        clean = _clean_op_text(op.get("text")) if op.get("text") else ""
        if clean:
            if not mh._TAG_RE.match(clean) and _tag_of(it):
                clean = "[%s] %s" % (_tag_of(it), clean)
            if len(clean) < 4 or len(clean) > 160:
                out["errors"].append("%s text 长度不合法（需 4~160 字）: %r" % (label, clean[:30]))
                continue
        dates, derr = _clean_dates(op.get("dates"))
        if derr:
            out["errors"].append("%s %s" % (label, derr))
            continue
        hits = _take(hh, label)
        if hits is None:
            continue
        all_days = list(dates) + mh._split_date_tokens(it.get("date") or "")
        nd = distinct_days(all_days)
        min_days = mh.min_promote_dates(ct)
        promote = nd >= min_days
        if not promote:
            out["warnings"].append("%s 只有 %d 个不同日期（%s 需 ≥%d），不标待固化: %s"
                                   % (label, nd, ct, min_days, (clean or it["body"])[:24]))
        out["promote_ops"].append({
            "match": match, "text": clean, "dates": dates,
            "candidate_type": ct, "promote": promote,
            "distinct_days": nd, "matched_line": it["raw"].strip(),
            "reason": _one_line(op.get("reason"), 300),
        })

    # ---- 3) archive_ops
    raw_arch = obj.get("archive_ops")
    if raw_arch is None:
        raw_arch = []
    if not isinstance(raw_arch, list):
        out["errors"].append("archive_ops 不是数组")
        raw_arch = []
    out["raw_counts"]["archive_ops"] = len(raw_arch)
    for idx, op in enumerate(raw_arch[:MAX_ARCHIVE]):
        label = "archive_ops[%d]" % idx
        if not isinstance(op, dict):
            out["errors"].append("%s 不是对象" % label)
            continue
        match = str(op.get("match") or "").strip()
        hh = _find_cand_hits(match, cand_items)
        if len(hh) != 1:
            out["errors"].append("%s match %s命中 %d 条候选: %s"
                                 % (label, "不唯一" if len(hh) > 1 else "找不到", len(hh), match[:28]))
            continue
        code = str(op.get("reason") or "").strip()
        if code not in mh.ARCHIVE_REASONS:
            out["errors"].append("%s reason 非法 %r（只允许 %s）"
                                 % (label, code, " / ".join(mh.ARCHIVE_REASONS)))
            continue
        hits = _take(hh, label)
        if hits is None:
            continue
        it = hits[0]
        out["archive_ops"].append({
            "match": match, "reason_code": code,
            "reason_detail": _one_line(op.get("reason_detail"), 200),
            "matched_line": it["raw"].strip(), "text": it["body"],
            "evidence_or_dates": it.get("date") or "",
        })

    # 归并后的新正文不能吞掉后面 op 的 match（否则顺序执行时匹配会漂移）
    if new_texts:
        guarded = []
        for grp_name, grp in (("promote_ops", out["promote_ops"]), ("archive_ops", out["archive_ops"])):
            keep = []
            for op in grp:
                collapse = False
                for label, nt in new_texts:
                    if op["match"] and op["match"] in nt:
                        out["errors"].append("%s 的 match 已被 %s 的新正文包含，已跳过: %s"
                                             % (grp_name, label, op["match"][:28]))
                        out["dropped"].append({"kind": grp_name, "match": op["match"]})
                        collapse = True
                        break
                if not collapse:
                    keep.append(op)
            if grp_name == "promote_ops":
                out["promote_ops"] = keep
            else:
                out["archive_ops"] = keep

    # ---- 4) base_generalize_suggestions（只建议）
    raw_sug = obj.get("base_generalize_suggestions")
    if raw_sug is None:
        raw_sug = []
    if not isinstance(raw_sug, list):
        out["errors"].append("base_generalize_suggestions 不是数组")
        raw_sug = []
    out["raw_counts"]["base_generalize_suggestions"] = len(raw_sug)
    for idx, s in enumerate(raw_sug[:MAX_SUGGEST]):
        label = "base_generalize_suggestions[%d]" % idx
        if not isinstance(s, dict):
            out["errors"].append("%s 不是对象" % label)
            continue
        cur = _one_line(s.get("current"), 200)
        sug = _one_line(s.get("suggest"), 200)
        if not cur or not sug:
            out["errors"].append("%s current/suggest 不能为空" % label)
            continue
        hit = [it for it in base_items if not it.get("group") and cur in it["raw"]]
        if not hit:
            # 允许 current 去掉 [我们] 等前缀后命中
            cur_nt = re.sub(r"^\[[^\]]+\]\s*", "", cur)
            hit = [it for it in base_items
                   if not it.get("group") and cur_nt and cur_nt in it["raw"]]
        if not hit:
            out["errors"].append("%s current 在相处默契里找不到: %s" % (label, cur[:30]))
            continue
        out["base_generalize_suggestions"].append({
            "current": cur, "suggest": sug, "reason": _one_line(s.get("reason"), 300),
            "matched_line": hit[0]["raw"].strip(),
        })
    return out


# ---------------------------------------------------------------- 预览

def build_preview_md(report: dict) -> str:
    mode = "apply（已落盘）" if not report.get("dry_run") else "dry-run（未写任何真实文件）"
    if report.get("dry_run"):
        after_txt = "预计处理后 %s 条" % report.get("candidate_count_projected", "-")
    else:
        after_txt = "处理后 %s 条" % report.get("candidate_count_after", "-")
    lines = ["# 默契候选池清理预览（%s）" % report.get("now", ""), "",
             "> 模式：%s · 模型：%s · 候选 %s 条 → %s"
             % (mode, report.get("provider_model") or "-",
                report.get("candidate_count", "-"), after_txt),
             ""]
    st = report.get("stats") or {}
    lines += ["## 统计", "",
              "- 输入的默契文件：`%s`" % report.get("habits", ""),
              "- 候选池：%s" % (st.get("stats_text") or "-"),
              "- 校验通过：归并 %d · 标待固化 %d · 归档 %d · 相处默契抽象化建议 %d"
              % (len(report.get("consolidate_ops") or []), len(report.get("promote_ops") or []),
                 len(report.get("archive_ops") or []), len(report.get("base_generalize_suggestions") or [])),
              "- 错误 %d 条 · 警告 %d 条 · 剔除 %d 条"
              % (len(report.get("errors") or []), len(report.get("warnings") or []),
                 len(report.get("dropped") or [])),
              ""]

    lines += ["## 一、同主题归并（consolidate_ops，%d）" % len(report.get("consolidate_ops") or []), ""]
    cops = report.get("consolidate_ops") or []
    if not cops:
        lines += ["（无）", ""]
    for i, op in enumerate(cops, 1):
        lines.append("%d. 归并 %d 条碎片 → **%s**" % (i, len(op.get("matches") or []), op.get("text") or ""))
        lines.append("   - 候选类型：`%s` · 日期：%s（%d 个不同日期）· 标待固化：%s"
                     % (op.get("candidate_type"), "、".join(op.get("dates") or []) or "沿用原候选日期",
                        int(op.get("distinct_days") or 0), "是" if op.get("promote") else "否"))
        for m in (op.get("matches") or []):
            lines.append("   - 归并片段：%s" % m)
        lines.append("   - 原因：%s" % (op.get("reason") or "-"))
        lines.append("")
    lines += ["## 二、建议升级待固化（promote_ops，%d）" % len(report.get("promote_ops") or []), ""]
    pops = report.get("promote_ops") or []
    if not pops:
        lines += ["（无）", ""]
    for i, op in enumerate(pops, 1):
        lines.append("%d. %s" % (i, op.get("text") or op.get("matched_line") or op.get("match")))
        lines.append("   - 候选类型：`%s` · 日期：%s（%d 个不同日期）· 标待固化：%s"
                     % (op.get("candidate_type"), "、".join(op.get("dates") or []) or "沿用原候选日期",
                        int(op.get("distinct_days") or 0), "是" if op.get("promote") else "否（阈值不足，跳过）"))
        lines.append("   - 匹配原候选：%s" % (op.get("matched_line") or op.get("match")))
        lines.append("   - 原因：%s" % (op.get("reason") or "-"))
        lines.append("")
    lines += ["## 三、归档退场（archive_ops，%d）" % len(report.get("archive_ops") or []), ""]
    aops = report.get("archive_ops") or []
    if not aops:
        lines += ["（无）", ""]
    for i, op in enumerate(aops, 1):
        lines.append("%d. [%s] %s" % (i, op.get("reason_code"), op.get("text") or op.get("match")))
        lines.append("   - 原行：%s" % (op.get("matched_line") or ""))
        lines.append("   - 说明：%s" % (op.get("reason_detail") or "-"))
        lines.append("")
    lines += ["## 四、相处默契过细条目·抽象化建议（仅建议，不自动应用，%d）"
              % len(report.get("base_generalize_suggestions") or []), ""]
    sugs = report.get("base_generalize_suggestions") or []
    if not sugs:
        lines += ["（无）", ""]
    for i, s in enumerate(sugs, 1):
        lines.append("%d. 现有：%s" % (i, s.get("current") or ""))
        lines.append("   - 建议改成：%s" % (s.get("suggest") or ""))
        lines.append("   - 理由：%s" % (s.get("reason") or "-"))
        lines.append("")
    applied = report.get("applied")
    if applied:
        lines += ["## 五、落盘结果", "",
                  "- 归并成功：%d · 标待固化成功：%d · 归档成功：%d"
                  % (applied.get("consolidated_count", 0), applied.get("pending_count", 0),
                     applied.get("archived_count", 0)),
                  "- 跳过：%d 条 · 落盘错误：%d 条"
                  % (len(applied.get("skipped") or []), len(applied.get("errors") or [])), ""]
        for e in (applied.get("errors") or []):
            lines.append("- ⚠ %s" % e)
        for sk in (applied.get("skipped") or []):
            lines.append("- 跳过：%s" % sk)
        if applied.get("errors") or applied.get("skipped"):
            lines.append("")
    if report.get("warnings"):
        lines += ["## 警告", ""] + ["- %s" % w for w in report["warnings"]] + [""]
    if report.get("errors"):
        lines += ["## 校验提示", ""] + ["- %s" % e for e in report["errors"]] + [""]
    return "\n".join(lines).rstrip() + "\n"


# ---------------------------------------------------------------- 主流程

def run_curation(habits_path=HABITS_DEFAULT, *, provider_name: str = "aux",
                 apply: bool = False, out_dir=OUT_DIR_DEFAULT, now: datetime | None = None,
                 call_fn=None, log=print, archive_path=None, backup_dir=None) -> dict:
    """候选池清理主流程：默认 dry-run（只写预览文件）；apply=True 才落盘。"""
    now = now or local_now()
    habits_path = Path(habits_path)
    report = {
        "now": now.strftime("%Y-%m-%d %H:%M:%S"), "dry_run": not apply,
        "habits": str(habits_path), "provider": provider_name, "provider_model": "",
        "stats": {}, "candidate_count": 0, "candidate_count_after": 0,
        "candidate_count_projected": 0,
        "consolidate_ops": [], "promote_ops": [], "archive_ops": [],
        "base_generalize_suggestions": [], "raw_counts": {},
        "errors": [], "warnings": [], "dropped": [], "applied": None,
    }
    try:
        prompt, ctx = build_prompt(habits_path, now)
    except mh.HabitsError as e:
        report["errors"].append("读取默契文件失败(%s): %s" % (e.code, e.message))
        log("[默契清理] 读取默契文件失败: %s" % e.message)
        return report
    report["candidate_count"] = ctx["cand_count"]
    report["candidate_count_after"] = ctx["cand_count"]
    report["stats"] = {"base_count": ctx["base_count"], "candidate_count": ctx["cand_count"],
                       "stats_text": ctx["stats"]}
    if call_fn is None:
        try:
            provider = _provider(provider_name)
            report["provider_model"] = str(provider.get("model") or provider.get("name") or "")
            raw = _call_model(provider, prompt)
        except Exception as e:
            report["errors"].append("调用模型失败: %s: %s" % (type(e).__name__, e))
            log("[默契清理] 调用模型失败: %s" % e)
            return report
    else:
        report["provider_model"] = "fake"
        raw = call_fn(prompt, "habits-curation", ctx["cand_count"])
    report["raw_model_output"] = str(raw or "")[:60000]
    try:
        obj = _clean_json(raw)
    except Exception as e:
        report["errors"].append("模型输出不是合法 JSON: %s" % e)
        report["raw_preview"] = str(raw or "")[:1000]
        return report

    validated = validate_curation(obj, ctx["base_items"], ctx["cand_items"])
    report.update(validated)
    removed_merged = sum(max(0, len(op.get("matches") or []) - 1) for op in report["consolidate_ops"])
    report["candidate_count_projected"] = max(
        0, report["candidate_count"] - removed_merged - len(report["archive_ops"]))
    report["stats"]["merged_removed"] = removed_merged

    if apply:
        applied = {"consolidated": [], "pending": [], "archived": [], "skipped": [], "errors": []}
        for op in report["consolidate_ops"]:
            try:
                r = mh.consolidate_candidates(
                    habits_path, op["matches"], op["text"], dates=op["dates"],
                    promote=bool(op["promote"]), candidate_type=op["candidate_type"],
                    reason=op["reason"] or "候选池清理-归并", backup_dir=backup_dir, now=now)
            except Exception as e:
                r = {"ok": False, "status": "error", "error_code": "exception",
                     "error": "%s: %s" % (type(e).__name__, e)}
            if r.get("ok"):
                applied["consolidated"].append({
                    "status": r.get("status"), "text": r.get("text"), "dates": r.get("dates"),
                    "candidate_type": r.get("candidate_type"), "removed": r.get("removed"),
                    "line": r.get("line"), "backup_path": r.get("backup_path")})
            else:
                applied["errors"].append("归并失败(%s): %s — %s"
                                         % (r.get("error_code") or "error", op["text"][:24], r.get("error") or ""))
        for op in report["promote_ops"]:
            if not op.get("promote"):
                applied["skipped"].append("promote 阈值不足未标待固化：%s" % (op.get("text") or op.get("match"))[:40])
                continue
            try:
                r = mh.mark_candidate_pending(
                    habits_path, op["match"], text=op.get("text") or "", dates=op.get("dates") or [],
                    candidate_type=op.get("candidate_type"),
                    reason=op.get("reason") or "候选池清理-建议待固化", backup_dir=backup_dir, now=now)
            except Exception as e:
                r = {"ok": False, "status": "error", "error_code": "exception",
                     "error": "%s: %s" % (type(e).__name__, e)}
            if r.get("ok"):
                applied["pending"].append({"status": r.get("status"), "text": r.get("text"),
                                           "line": r.get("line"), "backup_path": r.get("backup_path")})
            else:
                applied["errors"].append("标待固化失败(%s): %s — %s"
                                         % (r.get("error_code") or "error", op["match"][:24], r.get("error") or ""))
        for op in report["archive_ops"]:
            reason_text = op["reason_code"]
            if op.get("reason_detail"):
                reason_text = "%s：%s" % (op["reason_code"], op["reason_detail"])
            try:
                r = mh.archive_candidate(
                    habits_path, op["match"], reason=reason_text,
                    reason_code=op["reason_code"], reason_detail=op.get("reason_detail") or "",
                    backup_dir=backup_dir, now=now, archive_path=archive_path)
            except Exception as e:
                r = {"ok": False, "status": "error", "error_code": "exception",
                     "error": "%s: %s" % (type(e).__name__, e)}
            if r.get("ok"):
                if r.get("archived"):
                    applied["archived"].append({"status": r.get("status"), "text": r.get("text"),
                                                "line": r.get("line"), "backup_path": r.get("backup_path"),
                                                "archive_path": r.get("archive_path")})
                else:
                    applied["skipped"].append("归档幂等跳过（%s）：%s"
                                              % (r.get("status"), (op.get("text") or "")[:36]))
            else:
                applied["errors"].append("归档失败(%s): %s — %s"
                                         % (r.get("error_code") or "error", op["match"][:24], r.get("error") or ""))
        applied["consolidated_count"] = sum(1 for x in applied["consolidated"] if x.get("status") == "consolidated")
        applied["pending_count"] = sum(1 for x in applied["pending"] if x.get("status") == "marked")
        applied["archived_count"] = len(applied["archived"])
        report["applied"] = applied
        report["errors"].extend(applied["errors"])
        try:
            report["candidate_count_after"] = len([x for x in mh.list_candidates(habits_path)
                                                   if not x.get("group")])
        except Exception:
            report["candidate_count_after"] = None

    if out_dir:
        try:
            od = Path(out_dir)
            od.mkdir(parents=True, exist_ok=True)
            stamp = now.strftime("%Y%m%d-%H%M%S")
            prefix = "默契清理应用" if apply else "默契清理预览"
            jp = od / ("%s-%s.json" % (prefix, stamp))
            mp = od / ("%s-%s.md" % (prefix, stamp))
            _atomic_write_json(jp, report)
            _atomic_write(mp, build_preview_md(report))
            report["preview_json"] = str(jp)
            report["preview_md"] = str(mp)
            log("[默契清理] 预览已写入 %s" % mp)
        except Exception as e:
            report["errors"].append("写预览失败: %s: %s" % (type(e).__name__, e))
            log("[默契清理] 写预览失败: %s" % e)

    ap = report.get("applied") or {}
    log("[默契清理] 候选 %d 条；归并 %d / 标待固化 %d / 归档 %d / 抽象化建议 %d；错误 %d；dry_run=%s"
        % (report["candidate_count"], len(report["consolidate_ops"]), len(report["promote_ops"]),
           len(report["archive_ops"]), len(report["base_generalize_suggestions"]),
           len(report["errors"]), report["dry_run"]))
    _ = ap
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(description="默契候选池清理（默认 dry-run，只写预览）")
    ap.add_argument("--habits", default=str(HABITS_DEFAULT))
    ap.add_argument("--provider", default="aux", choices=("main", "aux"))
    ap.add_argument("--apply", action="store_true", help="真正落盘（默认只出预览，不改任何真实文件）")
    ap.add_argument("--out-dir", default=str(OUT_DIR_DEFAULT))
    ap.add_argument("--archive-path", default="", help="归档 jsonl 路径（默认 记忆/默契候选归档.jsonl）")
    ap.add_argument("--backup-dir", default="", help="备份目录（默认 记忆/备份）")
    a = ap.parse_args(argv)
    r = run_curation(Path(a.habits), provider_name=a.provider, apply=bool(a.apply),
                     out_dir=Path(a.out_dir) if a.out_dir else None,
                     archive_path=Path(a.archive_path) if a.archive_path else None,
                     backup_dir=Path(a.backup_dir) if a.backup_dir else None)
    summary = {k: r.get(k) for k in (
        "now", "dry_run", "provider_model", "candidate_count", "candidate_count_projected",
        "candidate_count_after", "raw_counts", "errors", "warnings", "preview_md",
        "preview_json", "applied")}
    summary["consolidate_count"] = len(r.get("consolidate_ops") or [])
    summary["promote_count"] = len(r.get("promote_ops") or [])
    summary["archive_count"] = len(r.get("archive_ops") or [])
    summary["suggestion_count"] = len(r.get("base_generalize_suggestions") or [])
    if r.get("applied"):
        apd = r["applied"]
        summary["applied"] = {k: apd.get(k) for k in (
            "consolidated_count", "pending_count", "archived_count", "errors", "skipped")}
    print(json.dumps(summary, ensure_ascii=False, indent=1, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())