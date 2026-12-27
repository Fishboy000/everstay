# -*- coding: utf-8 -*-
"""角色手记（2026-12-25）——第一人称主观记录，只追加不改写，不自动改人格。

定位：
- 不是事实库（事实在记忆网络），不是设定（设定在 人格/设定.md）；
- 记的是她自己的观察、感受、对关系的判断，比如“我好像越来越会收尾了”；
- 只追加：每次只在文件末尾追加新条目，不覆盖旧条目；
- 默认只做“按需轻量召回”：只有对方话里提到手记 tag 时才带出一条到回忆前缀，
  不每轮全量注入，也不直接进 system prompt 人设区。

文件：companion-ui/记忆/手记.md
格式：
    ## 2026-12-25
    - [2026-12-25 11:20] 我好像越来越会收尾了。 <!-- hn=... | tags=收尾,相处 | basis=... -->
"""
from __future__ import annotations

import difflib
import json
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))

from memory_ingest import _clean_json, _norm_sim  # noqa: E402
from xlib.clock import local_now  # noqa: E402

# 开源解耦 W4：手记标题从配置读（缺省兜底示例角色）。
try:
    from xlib.llm import load_config
    _c0, _p0, _pe0 = load_config()
    _HANDNOTE_NAME = str((_p0 or {}).get("name") or "小满")
except Exception:
    _HANDNOTE_NAME = "小满"
from xlib.prompt_library import load_prompt_block, render_prompt  # noqa: E402

HEADER = (
    "# %s手记\n" % _HANDNOTE_NAME
    + "> 只追加，不改写；这是%s自己的主观记录，不是事实库，也不会自动改人格。\n\n" % _HANDNOTE_NAME
)
_LINE_RE = re.compile(
    r"^- \[(\d{4}-\d{2}-\d{2} \d{2}:\d{2})\]\s+(.*?)(?:\s+<!--\s*(.*?)\s*-->)?\s*$"
)


def handnote_path(persona_dir=None) -> Path:
    if persona_dir:
        p = Path(persona_dir)
        return p.parent / "记忆" / "手记.md"
    return BASE.parent / "companion-ui" / "记忆" / "手记.md"


def _parse_meta(comment: str) -> dict:
    meta = {}
    for part in str(comment or "").split("|"):
        if "=" in part:
            k, v = part.split("=", 1)
            meta[k.strip()] = v.strip()
    tags = [x.strip() for x in meta.get("tags", "").split(",") if x.strip()]
    basis = [x.strip() for x in meta.get("basis", "").split(",") if x.strip()]
    return {"id": meta.get("hn", ""), "tags": tags, "basis": basis}


def load_notes(path=None, persona_dir=None) -> list[dict]:
    p = Path(path) if path else handnote_path(persona_dir)
    if not p.exists():
        return []
    out = []
    try:
        for idx, ln in enumerate(p.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
            m = _LINE_RE.match(ln.strip())
            if not m:
                continue
            ts, text, comment = m.group(1), m.group(2).strip(), m.group(3) or ""
            meta = _parse_meta(comment)
            out.append({
                "id": meta.get("id") or "hn-%s-%d" % (ts.replace("-", "").replace(":", "").replace(" ", "-"), idx),
                "ts": ts, "date": ts[:10], "text": text,
                "tags": meta.get("tags") or [], "basis": meta.get("basis") or [],
            })
    except Exception:
        return []
    return out


def _clean_tags(tags) -> list[str]:
    if isinstance(tags, str):
        tags = re.split(r"[,，、\s]+", tags)
    out = []
    for t in (tags or []):
        s = str(t or "").strip()
        if len(s) >= 2 and s not in out:
            out.append(s[:16])
    return out[:4]


def append_notes(path, entries, *, now=None, log=print) -> list[dict]:
    """只在文件末尾追加；与已有条目高度相似/相同的跳过。返回实际追加的条目。"""
    p = Path(path)
    now = now or local_now()
    existing = load_notes(p)
    recent_texts = [str(x.get("text") or "") for x in existing[-80:]]
    have_ids = {str(x.get("id") or "") for x in existing}
    existing_dates = {str(x.get("date") or "") for x in existing}
    p.parent.mkdir(parents=True, exist_ok=True)
    if not p.exists():
        p.write_text(HEADER, encoding="utf-8")
    added = []
    lines_by_date: dict[str, list[str]] = {}
    seq = 1
    for row in (entries or []):
        if not isinstance(row, dict):
            continue
        text = re.sub(r"\s+", " ", str(row.get("text") or "").strip())
        text = re.sub(r"^[-*]\s*", "", text).strip()
        if not text:
            continue
        text = text[:160]
        norm = _norm_sim(text)
        if any(norm == _norm_sim(t) or difflib.SequenceMatcher(None, norm, _norm_sim(t)).ratio() >= 0.78
               for t in recent_texts):
            continue
        ts = str(row.get("ts") or "").strip()
        if not re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$", ts):
            ts = now.strftime("%Y-%m-%d %H:%M")
        date = ts[:10]
        tags = _clean_tags(row.get("tags"))
        basis = [str(x).strip() for x in (row.get("basis") or []) if str(x).strip()][:12]
        base_id = "hn-%s-%d" % (ts.replace("-", "").replace(":", "").replace(" ", "-"), seq)
        nid = base_id
        k = 2
        while nid in have_ids:
            nid = "%s-%d" % (base_id, k)
            k += 1
        seq += 1
        have_ids.add(nid)
        recent_texts.append(text)
        meta = "hn=%s | tags=%s | basis=%s" % (nid, ",".join(tags), ",".join(basis))
        line = "- [%s] %s <!-- %s -->" % (ts, text.replace("-->", "—>"), meta)
        lines_by_date.setdefault(date, []).append(line)
        added.append({"id": nid, "ts": ts, "date": date, "text": text,
                      "tags": tags, "basis": basis})
    if not added:
        return []
    with p.open("a", encoding="utf-8") as f:
        for date, lines in sorted(lines_by_date.items()):
            if date not in existing_dates:
                f.write("\n## %s\n" % date)
            f.write("\n".join(lines) + "\n")
    log("[手记] 追加 %d 条：%s" % (len(added), ", ".join(x["id"] for x in added)))
    return added


def _recent_candidates(net_path: Path, now: datetime, recent_days: int, limit: int = 30) -> list[dict]:
    try:
        data = json.loads(Path(net_path).read_text(encoding="utf-8"))
    except Exception:
        return []
    cutoff = (now - timedelta(days=max(1, int(recent_days)))).strftime("%Y-%m-%d")
    rows = []
    for m in (data.get("memories") or []):
        if not isinstance(m, dict) or not m.get("id"):
            continue
        if m.get("superseded_by") or m.get("disputed") is True:
            continue
        as_of = str(m.get("as_of") or "")[:10]
        if len(as_of) == 10 and as_of >= cutoff:
            rows.append(m)
    rows.sort(key=lambda x: (str(x.get("as_of") or ""), str(x.get("id") or "")), reverse=True)
    out = []
    for m in rows[:limit]:
        out.append({
            "id": str(m.get("id")), "title": str(m.get("title") or ""),
            "kind": str(m.get("kind") or ""), "who": str(m.get("who") or ""),
            "as_of": str(m.get("as_of") or ""), "note": str(m.get("note") or ""),
            "tags": list(m.get("tags") or [])[:6],
        })
    return out


def generate_handnotes(net_path, notes_path=None, *, call_fn=None, now=None,
                       recent_days: int = 14, max_notes: int = 2,
                       log=print) -> dict:
    """读最近记忆节点 → 让后台模型只写“她自己的看法” → 追加到手记。"""
    now = now or local_now()
    notes_path = Path(notes_path) if notes_path else handnote_path()
    candidates = _recent_candidates(Path(net_path), now, recent_days=recent_days)
    stats = {"candidates": len(candidates), "notes_written": 0, "ids": [],
             "skipped": 0, "error": ""}
    if not candidates:
        log("[手记] 最近 %d 天没有可参考的记忆节点，跳过" % int(recent_days))
        return stats
    if call_fn is None:
        stats["error"] = "无模型调用器"
        return stats
    prompt = render_prompt(
        load_prompt_block("手记·整理"),
        max_notes=int(max_notes),
        memories_json=json.dumps(candidates, ensure_ascii=False, indent=1),
    )
    raw = call_fn(prompt, "handnote", len(candidates))
    try:
        obj = _clean_json(raw)
    except Exception as e:
        stats["error"] = "模型输出不是合法 JSON: %s" % e
        return stats
    rows = obj.get("notes") if isinstance(obj, dict) else None
    if not isinstance(rows, list):
        stats["error"] = "模型输出缺 notes 数组"
        return stats
    valid_ids = {str(c["id"]) for c in candidates}
    by_id = {str(c["id"]): c for c in candidates}
    clean = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        text = str(row.get("text") or "").strip()
        if len(text) < 6:
            stats["skipped"] += 1
            continue
        basis = row.get("basis")
        if isinstance(basis, str):
            basis = [x.strip() for x in re.split(r"[,，\s]+", basis) if x.strip()]
        if not isinstance(basis, list):
            basis = []
        basis = [str(x).strip() for x in basis if str(x).strip() in valid_ids]
        if not basis:
            stats["skipped"] += 1
            continue
        tags = _clean_tags(row.get("tags"))
        if not tags:
            for bid in basis:
                for k in (by_id[bid].get("tags") or []):
                    if str(k).strip() and str(k).strip() not in tags:
                        tags.append(str(k).strip())
                if len(tags) >= 2:
                    break
        clean.append({"text": text, "tags": tags[:4], "basis": basis[:12]})
        if len(clean) >= int(max_notes):
            break
    if not clean:
        log("[手记] 本批没有可写的手记（候选 %d，跳过 %d）" % (len(candidates), stats["skipped"]))
        return stats
    added = append_notes(notes_path, clean, now=now, log=log)
    stats["notes_written"] = len(added)
    stats["ids"] = [x["id"] for x in added]
    return stats


def handnote_prefix(query: str, *, path=None, persona_dir=None, now=None, limit: int = 1) -> str:
    """按需轻量召回：只有 query 命中手记的 tag 才带出，最多 limit 条；不命中返回空串。"""
    q = str(query or "").strip()
    if len(q) < 2:
        return ""
    notes = load_notes(path=path, persona_dir=persona_dir) if path or persona_dir else load_notes()
    if not notes:
        return ""
    now = now or local_now()
    scored = []
    for n in notes:
        best = 0
        for t in (n.get("tags") or []):
            t = str(t).strip()
            if len(t) >= 2 and t in q:
                best = max(best, len(t))
        if not best:
            continue
        try:
            age = max(0.0, (now - datetime.strptime(n["date"], "%Y-%m-%d")).total_seconds() / 86400.0)
        except Exception:
            age = 9999.0
        scored.append((best, -age, n))
    if not scored:
        return ""
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    picked = []
    seen = set()
    for _, _, n in scored:
        if n["text"] in seen:
            continue
        seen.add(n["text"])
        picked.append(n)
        if len(picked) >= max(1, int(limit)):
            break
    if not picked:
        return ""
    lines = ["[手记·她私下自己的想法，不是客观事实；合适就自然带出，不必逐句复述]"]
    for n in picked:
        lines.append("- %s：%s" % (n["date"], n["text"]))
    return "\n".join(lines)