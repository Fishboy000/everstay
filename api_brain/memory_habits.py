# -*- coding: utf-8 -*-
"""memory_habits —— 「默契候选 → 相处默契」固化核心模块（纯本地 / 零模型 / 可测试）。

2026-12-25 新建：把原先散落在 board.py / memory_keeper.py / 人工改 md 的「拍板固化」
收成一个独立模块（不 import brain、不调模型、只用标准库），便于后续接 /api/habits 与管理台面板。

文件结构（companion-ui/他/默契.md）：
    ## 相处默契        ← 已拍板、每轮注入的地基（可有分类子行 + 顶级 `- [他]/[我们]/[我] ...`）
    ## 默契候选        ← 观察池、不注入；条目形如 `- [待固化] [我们] ...（12/02）`

对外函数：
    load_habits(path)                 -> {"相处默契": [...], "默契候选": [...]}
    list_candidates(path)             -> 默契候选条目列表（给 UI）
    list_promoted(path)               -> 相处默契条目列表（给 UI）
    promote_candidate(path, match, *, reason="", backup_dir=None, now=None) -> dict
    reject_candidate(path, match, *, reason="", backup_dir=None, now=None)  -> dict
    consolidate_candidates(path, matches, text="", dates=None, promote=True, *,
                           candidate_type=None, reason="", backup_dir=None, now=None) -> dict
    edit_candidate(path, match, new_text, *, reason="", backup_dir=None, now=None) -> dict
    mark_candidate_pending(path, match, text="", dates=None, *, candidate_type=None,
                           reason="", backup_dir=None, now=None) -> dict
                                                # 只给候选行加 [待固化]（不搬进相处默契）
    archive_candidate(path, match, *, reason="", reason_code="", reason_detail="",
                      backup_dir=None, now=None, archive_path=None) -> dict
                                                # 从候选区移除单行 → 备份 + 固化记录 + 归档 jsonl
    append_habit_record(path, record) -> dict   # 往 记忆/默契固化记录.jsonl 追加（只追加不改写）
    default_record_path(habits_path=None) -> Path
    default_archive_path(habits_path=None) -> Path  # 记忆/默契候选归档.jsonl
    parse_candidate_type(value) -> (type|None, error)   # 空 → habit；非法 → error
    HabitsError(code, message)                  # load_habits 读不到/读坏文件时抛出

条目 dict 字段（load_habits / list_candidates / list_promoted 共用）：
    raw      原始整行（含缩进，不含换行符）
    body     正文：去掉 `- `、`[待固化]`、尾部日期括号、`〔继续观察…〕` 后的文本（保留 `[我们]` 等前缀）
    pending  是否带 `[待固化]`
    rejected 是否带 `〔继续观察 …〕` 标记
    marker   标记内容（如 "继续观察 2026-12-25：理由"），没有为 ""
    date     尾部日期括号内的内容（如 "12/23" / "12/02、12/03"），没有为 ""
    tag      正文开头的 [他]/[我]/[我们] 标签（没有为 ""）
    indent   行首空格数
    group    是否分类标题行（下一行缩进更深；相处默契区的 "- 说话" 之类）
    line_no  1 起的行号（解析时刻）

promote_candidate 规则：
  · match 对「默契候选」区条目行做子串匹配，必须唯一命中；0 条 / 多条 → ok=False 明确报错（error_code）：
      empty_match / file_not_found / read_error / decode_error / missing_section /
      no_match / ambiguous_match / empty_text / write_error
  · 命中后：备份原文件 → 从候选区移除该行 → 去掉 `- `、`[待固化]`、`〔继续观察…〕`、尾部日期括号
    得到干净正文 → 作为顶级 `- 正文` 行追加到「相处默契」区末尾（最后一个条目行之后），其余行原样不动；
  · 备份：<backup_dir 或默认 记忆/备份>/默契.md.bak-promote-YYYYMMDD-HHMMSS（重名自动加 -1/-2）；
  · 原子写回，保留原文件的 UTF-8 BOM 有无与换行风格（LF / CRLF）；
  · 幂等：
      - 候选没命中、但「相处默契」已有匹配行 → ok=True, promoted=False, status="already_promoted"
        （不写盘、不备份、不记日志）；
      - 候选命中、但去掉标记后的正文与「相处默契」已有条目相同 → 只移除候选行、不重复追加，
        ok=True, promoted=False, status="already_present_candidate_removed"（记 promote_dedup）；
  · 成功返回：{ok, promoted, status, line, text, removed, evidence_or_dates,
                backup_path, record_path, record, reason, error, error_code}；
    真追加时往 默契固化记录.jsonl 追加 action="promote" 一条。

reject_candidate 规则（继续观察 / 驳回）：
  · 不删证据、不删候选行：只把唯一命中的候选行移到「默契候选」区条目末尾，去掉行首 `[待固化]`，
    行尾追加 `〔继续观察 YYYY-MM-DD〕`（有 reason 时为 `〔继续观察 YYYY-MM-DD：reason〕`，reason 压成单行、限 80 字）；
  · 已带该标记 → 幂等返回 ok=True, rejected=False, status="already_rejected"，不写盘不备份；
  · 命中已在「相处默契」的条目 → ok=False, error_code="already_promoted"；
  · 备份：…/默契.md.bak-reject-YYYYMMDD-HHMMSS；成功时记录 action="reject"；
  · 返回：{ok, rejected, status, line, text, evidence_or_dates, backup_path, record_path, record, reason, error, error_code}。

默契固化记录.jsonl（只追加，不重写历史）：
    每行一个 JSON：ts / action / text / evidence_or_dates / match / backup_path / reason
    action ∈ {"promote", "promote_dedup", "reject", "consolidate", "consolidate_dedup",
              "edit", "mark_pending", "archive"}

candidate_type（2026-12-25 新增，参与 consolidate_candidates / add_candidate 校验）：
    rule   —— 明确约定 / 称呼 / 边界 / 命名类规则（≥1 个不同日期即可 promote=true）
    ritual —— 固定仪式 / 老规矩（≥1 个不同日期即可 promote=true）
    habit  —— 反复出现的相处习惯 / 行为模式（仍需 ≥3 个不同日期）
    没传 / 传空一律按 habit 处理；非法值 → error_code="invalid_candidate_type"。

archive_candidate（候选池清理-归档）：
    · 在「默契候选」区唯一匹配一行，删掉该行；写前备份 …/默契.md.bak-archive-YYYYMMDD-HHMMSS；
      原子写回并保留 BOM / CRLF；往 默契固化记录.jsonl 追加 action="archive"；
      追加归档库 记忆/默契候选归档.jsonl（保留原行、原因、日期、时间、备份路径，不丢证据）；
    · 重复归档幂等：候选已不在、但归档库有同 match/原行记录 → ok=True, archived=False,
      status="already_archived"（不写盘、不备份、不记日志）。
"""
from __future__ import annotations

import codecs
import json
import os
import re
import shutil
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BASE_DIR.parent
HABITS_DEFAULT = PROJECT_ROOT / "companion-ui" / "他" / "默契.md"
RECORD_DEFAULT = PROJECT_ROOT / "companion-ui" / "记忆" / "默契固化记录.jsonl"
ARCHIVE_NAME = "默契候选归档.jsonl"
ARCHIVE_DEFAULT = PROJECT_ROOT / "companion-ui" / "记忆" / ARCHIVE_NAME

SEC_BASE = "相处默契"
SEC_CAND = "默契候选"

RECORD_FIELDS = ("ts", "action", "text", "evidence_or_dates", "match", "backup_path", "reason")

# 候选类型与固化阈值（2026-12-25）
CANDIDATE_TYPES = ("habit", "rule", "ritual")
CANDIDATE_TYPE_DEFAULT = "habit"
PROMOTE_MIN_DATES = {"habit": 3, "rule": 1, "ritual": 1}
# 候选池清理的归档类目（archive_ops.reason）
ARCHIVE_REASONS = ("duplicate_of_promoted", "one_off_event", "superseded", "reviewed")

_ITEM_RE = re.compile(r"^(\s*)-\s+(.*)$")
_PENDING_PREFIX_RE = re.compile(r"^\[待固化\]\s*")
_TRAIL_MARK_RE = re.compile(r"〔\s*((?:继续观察|驳回)[^〕]*)〕\s*$")
_DATE_TOKEN = r"(?:\d{4}[-/年]\d{1,2}[-/月]\d{1,2}日?|\d{1,2}[/-]\d{1,2})"
_TRAIL_DATE_RE = re.compile(
    r"[（(]\s*(" + _DATE_TOKEN + r"(?:\s*[、,，]\s*" + _DATE_TOKEN + r")*)\s*[）)]\s*$")
_TAG_RE = re.compile(r"^\[(他|我们|我)\]\s*")


class HabitsError(Exception):
    """默契文件可预期错误（不存在 / 读失败 / 非 UTF-8）。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


# ---------------------------------------------------------------------------
# 读 / 写 / 解析
# ---------------------------------------------------------------------------

def _decode_doc(raw: bytes):
    """bytes → (text, had_bom, newline, ends_with_nl)。保留 BOM 与换行风格。"""
    had_bom = raw.startswith(codecs.BOM_UTF8)
    text = raw.decode("utf-8-sig")
    nl = "\r\n" if "\r\n" in text else "\n"
    ends_nl = text.endswith("\n") or text.endswith("\r")
    return text, had_bom, nl, ends_nl


def _encode_doc(lines, had_bom: bool, nl: str, ends_nl: bool) -> bytes:
    text = nl.join(lines)
    if ends_nl and lines:
        text += nl
    data = text.encode("utf-8")
    return (codecs.BOM_UTF8 + data) if had_bom else data


def _write_doc(path: Path, lines, had_bom: bool, nl: str, ends_nl: bool):
    """原子写回：同目录 tmp + os.replace；逐字节保留编码/BOM/换行。"""
    data = _encode_doc(lines, had_bom, nl, ends_nl)
    tmp = path.with_name(path.name + ".habits_%d.tmp" % os.getpid())
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(str(tmp), str(path))
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _section_bounds(lines, key: str):
    """返回 `## ...key...` 分区正文的 [start, end) 行索引；找不到返回 None。"""
    start = None
    for i, l in enumerate(lines):
        if l.startswith("## ") and key in l:
            start = i
            break
    if start is None:
        return None
    end = len(lines)
    for j in range(start + 1, len(lines)):
        if lines[j].startswith("## "):
            end = j
            break
    return start + 1, end


def _parse_item(line: str, line_no: int = 0):
    """解析一行 `- ...` 条目；不是条目返回 None。"""
    m = _ITEM_RE.match(line)
    if not m:
        return None
    indent = len(m.group(1))
    body = m.group(2).strip()
    pending = False
    rejected = False
    marker = ""
    date = ""
    mp = _PENDING_PREFIX_RE.match(body)
    if mp:
        pending = True
        body = body[mp.end():].strip()
    # 尾部可能同时有日期括号 / 〔继续观察…〕（任意顺序，循环剥净）
    for _ in range(4):
        changed = False
        mm = _TRAIL_MARK_RE.search(body)
        if mm:
            marker = marker or mm.group(1).strip()
            rejected = True
            body = body[:mm.start()].strip()
            changed = True
        dm = _TRAIL_DATE_RE.search(body)
        if dm:
            if not date:
                date = dm.group(1).strip()
            body = body[:dm.start()].strip()
            changed = True
        if not changed:
            break
    mt = _TAG_RE.match(body)
    tag = mt.group(1) if mt else ""
    return {
        "raw": line,
        "body": body,
        "pending": pending,
        "rejected": rejected,
        "marker": marker,
        "date": date,
        "tag": tag,
        "indent": indent,
        "group": False,
        "line_no": line_no,
    }


def _norm_text(s: str) -> str:
    return " ".join(str(s or "").split()).strip()


def parse_candidate_type(value):
    """规范化 candidate_type → (type|None, error)。

    空 / None → (habit, "")；rule / ritual / habit（忽略大小写和首尾空白）→ (本身, "")；
    其他值 → (None, 错误说明)。"""
    raw = str(value or "").strip().lower()
    if not raw:
        return CANDIDATE_TYPE_DEFAULT, ""
    if raw in CANDIDATE_TYPES:
        return raw, ""
    return None, "candidate_type 非法 %r（只允许 rule / ritual / habit）" % str(value)


def min_promote_dates(candidate_type) -> int:
    """该类型允许 promote=true 的最少不同日期数；非法值按 habit 处理。"""
    ct = str(candidate_type or "").strip().lower()
    return int(PROMOTE_MIN_DATES.get(ct, PROMOTE_MIN_DATES[CANDIDATE_TYPE_DEFAULT]))


def load_habits(path):
    """解析 他/默契.md → {"相处默契": [item...], "默契候选": [item...]}。

    文件不存在 / 读失败 / 非 UTF-8 抛 HabitsError；缺某一区则该区为 []。"""
    p = Path(path)
    try:
        raw = p.read_bytes()
    except FileNotFoundError:
        raise HabitsError("file_not_found", "默契文件不存在: %s" % p)
    except OSError as e:
        raise HabitsError("read_error", "读取默契文件失败: %s" % e)
    try:
        text, _bom, _nl, _end = _decode_doc(raw)
    except UnicodeDecodeError as e:
        raise HabitsError("decode_error", "默契文件不是合法 UTF-8: %s" % e)
    lines = text.splitlines()
    out = {SEC_BASE: [], SEC_CAND: []}
    for key in (SEC_BASE, SEC_CAND):
        b = _section_bounds(lines, key)
        if b is None:
            continue
        s, e = b
        items = []
        for i in range(s, e):
            it = _parse_item(lines[i], i + 1)
            if it is not None:
                items.append(it)
        for k in range(len(items) - 1):
            if items[k + 1]["indent"] > items[k]["indent"]:
                items[k]["group"] = True
        out[key] = items
    return out


def list_candidates(path):
    """默契候选区条目（给 UI 用）。"""
    return load_habits(path)[SEC_CAND]


def list_promoted(path):
    """相处默契区条目（给 UI 用）。"""
    return load_habits(path)[SEC_BASE]


# ---------------------------------------------------------------------------
# 路径 / 备份 / 留档
# ---------------------------------------------------------------------------

def _default_backup_dir(habits_path) -> Path:
    """默认备份目录：项目布局（他/默契.md）→ 记忆/备份；其他布局 → 同级 备份/。"""
    p = Path(habits_path).resolve()
    if p.parent.name == "他":
        return p.parent.parent / "记忆" / "备份"
    return p.parent / "备份"


def default_record_path(habits_path=None) -> Path:
    """默契固化记录.jsonl 的默认路径（项目布局 → 记忆/默契固化记录.jsonl）。"""
    if habits_path is None:
        return RECORD_DEFAULT
    p = Path(habits_path).resolve()
    if p.parent.name == "他":
        return p.parent.parent / "记忆" / "默契固化记录.jsonl"
    return p.parent / "默契固化记录.jsonl"


def default_archive_path(habits_path=None) -> Path:
    """默契候选归档.jsonl 的默认路径（项目布局 → 记忆/默契候选归档.jsonl）。"""
    if habits_path is None:
        return ARCHIVE_DEFAULT
    p = Path(habits_path).resolve()
    if p.parent.name == "他":
        return p.parent.parent / "记忆" / ARCHIVE_NAME
    return p.parent / ARCHIVE_NAME


def _make_backup(path: Path, backup_dir, kind: str, now: datetime) -> Path:
    bdir = Path(backup_dir) if backup_dir else _default_backup_dir(path)
    bdir.mkdir(parents=True, exist_ok=True)
    stamp = now.strftime("%Y%m%d-%H%M%S")
    bp = bdir / ("%s.bak-%s-%s" % (path.name, kind, stamp))
    n = 1
    while bp.exists():
        bp = bdir / ("%s.bak-%s-%s-%d" % (path.name, kind, stamp, n))
        n += 1
    shutil.copy2(str(path), str(bp))
    return bp


def _make_record(now: datetime, action: str, text: str, evidence_or_dates: str,
                 match: str, backup_path: str, reason: str) -> dict:
    return {
        "ts": now.isoformat(timespec="seconds"),
        "action": action,
        "text": text or "",
        "evidence_or_dates": evidence_or_dates or "",
        "match": match or "",
        "backup_path": backup_path or "",
        "reason": reason or "",
    }


def _append_jsonl(p: Path, rec: dict) -> dict:
    """往 jsonl 追加一行（只追加、不改写已有行；文件末尾缺换行先补）。"""
    p.parent.mkdir(parents=True, exist_ok=True)
    data = (json.dumps(rec, ensure_ascii=False) + "\n").encode("utf-8")
    with open(p, "ab+") as f:
        f.seek(0, os.SEEK_END)
        if f.tell() > 0:
            f.seek(-1, os.SEEK_END)
            if f.read(1) != b"\n":
                f.seek(0, os.SEEK_END)
                f.write(b"\n")
        f.seek(0, os.SEEK_END)
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    return {"ok": True, "path": str(p), "record": rec, "error": ""}


def _read_jsonl(p: Path) -> list[dict]:
    """读 jsonl（坏行跳过）；文件不存在返回 []。"""
    try:
        if not p.exists():
            return []
        out = []
        for ln in p.read_text(encoding="utf-8", errors="replace").splitlines():
            ln = ln.strip()
            if not ln:
                continue
            try:
                r = json.loads(ln)
                if isinstance(r, dict):
                    out.append(r)
            except Exception:
                continue
        return out
    except Exception:
        return []


def append_habit_record(path, record):
    """往 默契固化记录.jsonl 追加一条记录（只追加、不改写已有行）。

    path 传 jsonl 文件路径；若传的是 默契.md，则按 default_record_path 推导到 记忆/默契固化记录.jsonl。
    字段补齐：ts / action / text / evidence_or_dates / match / backup_path / reason（多余字段原样保留）。
    返回 {"ok": bool, "path": str, "record": dict|None, "error": str}。"""
    try:
        p = Path(path)
        if p.suffix.lower() != ".jsonl":
            p = default_record_path(p)
        src = dict(record or {})
        rec = {k: src.get(k, "") for k in RECORD_FIELDS}
        for k, v in src.items():
            if k not in rec:
                rec[k] = v
        if not rec.get("ts"):
            rec["ts"] = datetime.now().isoformat(timespec="seconds")
        return _append_jsonl(p, rec)
    except Exception as e:
        return {"ok": False, "path": str(path), "record": None, "error": "%s: %s" % (type(e).__name__, e)}


# ---------------------------------------------------------------------------
# 固化 / 驳回
# ---------------------------------------------------------------------------

def _promote_fail(code: str, msg: str, **extra):
    r = {"ok": False, "promoted": False, "status": "error", "line": "", "text": "",
         "removed": "", "evidence_or_dates": "", "backup_path": None,
         "record_path": "", "record": None, "error": msg, "error_code": code}
    r.update(extra)
    return r


def _reject_fail(code: str, msg: str, **extra):
    r = {"ok": False, "rejected": False, "status": "error", "line": "", "text": "",
         "evidence_or_dates": "", "backup_path": None,
         "record_path": "", "record": None, "error": msg, "error_code": code}
    r.update(extra)
    return r


def _read_for_edit(p: Path, fail):
    """读文件并解码；失败返回 (None, fail_result)。成功返回 ((lines, had_bom, nl, ends_nl), None)。"""
    try:
        raw = p.read_bytes()
    except FileNotFoundError:
        return None, fail("file_not_found", "默契文件不存在: %s" % p)
    except OSError as e:
        return None, fail("read_error", "读取默契文件失败: %s" % e)
    try:
        text, had_bom, nl, ends_nl = _decode_doc(raw)
    except UnicodeDecodeError as e:
        return None, fail("decode_error", "默契文件不是合法 UTF-8: %s" % e)
    return (text.splitlines(), had_bom, nl, ends_nl), None


def _find_hits(lines, bounds, match: str):
    """在分区内找 `- ` 条目行中包含 match 的行索引列表。"""
    s, e = bounds
    return [i for i in range(s, e) if _ITEM_RE.match(lines[i]) and match in lines[i]]


def promote_candidate(path, match, *, reason="", backup_dir=None, now=None):
    """把「默契候选」中唯一命中的一条固化为「相处默契」的顶级条目（规则见模块 docstring）。"""
    p = Path(path)
    match = str(match or "").strip()
    if not match:
        return _promote_fail("empty_match", "match 不能为空")
    loaded, err = _read_for_edit(p, _promote_fail)
    if err is not None:
        return err
    lines, had_bom, nl, ends_nl = loaded
    cand_b = _section_bounds(lines, SEC_CAND)
    if cand_b is None:
        return _promote_fail("missing_section", "未找到「默契候选」区")
    hits = _find_hits(lines, cand_b, match)
    if len(hits) > 1:
        ms = [lines[i].strip() for i in hits]
        return _promote_fail(
            "ambiguous_match",
            "匹配到 %d 条候选，请写得更具体: %s" % (len(hits), " | ".join(x[:40] for x in ms[:5])),
            matches=ms)
    base_b = _section_bounds(lines, SEC_BASE)
    if not hits:
        # 候选区找不到：若相处默契已有 → 幂等；否则 no_match
        if base_b is not None:
            bh = _find_hits(lines, base_b, match)
            if bh:
                it = _parse_item(lines[bh[0]], bh[0] + 1)
                return {
                    "ok": True, "promoted": False, "status": "already_promoted",
                    "line": lines[bh[0]].strip(), "text": it["body"], "removed": "",
                    "evidence_or_dates": it["date"], "backup_path": None,
                    "record_path": "", "record": None, "reason": reason or "",
                    "error": "", "error_code": "", "existing": True,
                }
        return _promote_fail("no_match", "候选区未找到匹配: %s" % match)
    if base_b is None:
        return _promote_fail("missing_section", "未找到「相处默契」区")

    hit = hits[0]
    raw_cand = lines[hit]
    item = _parse_item(raw_cand, hit + 1)
    clean = item["body"].strip()
    if not clean:
        return _promote_fail("empty_text", "候选行去掉标记后正文为空: %s" % raw_cand.strip())
    new_line = "- " + clean

    # 幂等查重：相处默契区是否已有同正文条目
    existing_raw = None
    bs, be = base_b
    for i in range(bs, be):
        it = _parse_item(lines[i], i + 1)
        if it is not None and _norm_text(it["body"]) == _norm_text(clean):
            existing_raw = lines[i]
            break

    now = now or datetime.now()
    rec_path = default_record_path(p)
    new_lines = list(lines)
    new_lines.pop(hit)

    if existing_raw is not None:
        # 已在相处默契：只移除候选行、不重复追加
        try:
            bak = _make_backup(p, backup_dir, "promote", now)
            _write_doc(p, new_lines, had_bom, nl, ends_nl)
        except Exception as e:
            return _promote_fail("write_error", "写入失败: %s: %s" % (type(e).__name__, e))
        rec = _make_record(now, "promote_dedup", clean, item["date"], match, str(bak), reason)
        rec_res = append_habit_record(rec_path, rec)
        return {
            "ok": True, "promoted": False, "status": "already_present_candidate_removed",
            "line": existing_raw.strip(), "text": clean, "removed": raw_cand.strip(),
            "evidence_or_dates": item["date"], "backup_path": str(bak),
            "record_path": rec_res.get("path") or str(rec_path), "record": rec_res,
            "reason": reason or "", "error": "", "error_code": "", "existing": True,
        }

    # 追加到「相处默契」区末尾（最后一个条目行之后；空区则紧跟标题行）
    nb = _section_bounds(new_lines, SEC_BASE)
    nbs, nbe = nb
    base_idx = [i for i in range(nbs, nbe) if _ITEM_RE.match(new_lines[i])]
    ins = (base_idx[-1] + 1) if base_idx else nbs
    new_lines.insert(ins, new_line)

    try:
        bak = _make_backup(p, backup_dir, "promote", now)
        _write_doc(p, new_lines, had_bom, nl, ends_nl)
    except Exception as e:
        return _promote_fail("write_error", "写入失败: %s: %s" % (type(e).__name__, e))
    rec = _make_record(now, "promote", clean, item["date"], match, str(bak), reason)
    rec_res = append_habit_record(rec_path, rec)
    return {
        "ok": True, "promoted": True, "status": "promoted",
        "line": new_line, "text": clean, "removed": raw_cand.strip(),
        "evidence_or_dates": item["date"], "backup_path": str(bak),
        "record_path": rec_res.get("path") or str(rec_path), "record": rec_res,
        "reason": reason or "", "error": "", "error_code": "",
    }


def reject_candidate(path, match, *, reason="", backup_dir=None, now=None):
    """标记一条候选「继续观察」（不删行、不删证据；规则见模块 docstring）。"""
    p = Path(path)
    match = str(match or "").strip()
    if not match:
        return _reject_fail("empty_match", "match 不能为空")
    loaded, err = _read_for_edit(p, _reject_fail)
    if err is not None:
        return err
    lines, had_bom, nl, ends_nl = loaded
    cand_b = _section_bounds(lines, SEC_CAND)
    if cand_b is None:
        return _reject_fail("missing_section", "未找到「默契候选」区")
    hits = _find_hits(lines, cand_b, match)
    if len(hits) > 1:
        ms = [lines[i].strip() for i in hits]
        return _reject_fail(
            "ambiguous_match",
            "匹配到 %d 条候选，请写得更具体: %s" % (len(hits), " | ".join(x[:40] for x in ms[:5])),
            matches=ms)
    if not hits:
        base_b = _section_bounds(lines, SEC_BASE)
        if base_b is not None and _find_hits(lines, base_b, match):
            return _reject_fail("already_promoted", "该条已在「相处默契」区，无需驳回: %s" % match)
        return _reject_fail("no_match", "候选区未找到匹配: %s" % match)

    hit = hits[0]
    raw_cand = lines[hit]
    item = _parse_item(raw_cand, hit + 1)
    if item["rejected"]:
        return {
            "ok": True, "rejected": False, "status": "already_rejected",
            "line": raw_cand.strip(), "text": item["body"], "evidence_or_dates": item["date"],
            "backup_path": None, "record_path": "", "record": None,
            "reason": reason or "", "error": "", "error_code": "", "already": True,
        }

    clean = item["body"].strip()
    now = now or datetime.now()
    note = " ".join(str(reason or "").split()).replace("〕", "]").strip()
    entry = "继续观察 %s" % now.strftime("%Y-%m-%d")
    if note:
        entry += "：" + note[:80]
    marker = "〔%s〕" % entry
    # 保留原行缩进/括号风格，只去掉 [待固化] 再在行尾打标记
    new_line = re.sub(r"^(\s*-\s+)(?:\[待固化\]\s*)+", r"\1", raw_cand).rstrip() + marker

    new_lines = list(lines)
    new_lines.pop(hit)
    nb = _section_bounds(new_lines, SEC_CAND)
    nbs, nbe = nb
    rem = [i for i in range(nbs, nbe) if _ITEM_RE.match(new_lines[i])]
    if rem:
        ins = rem[-1] + 1
    else:
        # 候选区已无其它条目：接在本区末尾空行之后；末尾没有空行就先补一个空行
        last_nb = nbe - 1
        while last_nb >= nbs and not new_lines[last_nb].strip():
            last_nb -= 1
        if last_nb + 1 < nbe:
            ins = nbe
        else:
            new_lines.insert(nbe, "")
            ins = nbe + 1
    new_lines.insert(ins, new_line)

    try:
        bak = _make_backup(p, backup_dir, "reject", now)
        _write_doc(p, new_lines, had_bom, nl, ends_nl)
    except Exception as e:
        return _reject_fail("write_error", "写入失败: %s: %s" % (type(e).__name__, e))
    rec_path = default_record_path(p)
    rec = _make_record(now, "reject", clean, item["date"], match, str(bak), reason)
    rec_res = append_habit_record(rec_path, rec)
    return {
        "ok": True, "rejected": True, "status": "rejected",
        "line": new_line.strip(), "text": clean, "evidence_or_dates": item["date"],
        "backup_path": str(bak), "record_path": rec_res.get("path") or str(rec_path),
        "record": rec_res, "reason": reason or "", "error": "", "error_code": "",
    }


def _consolidate_fail(code: str, msg: str, **extra):
    r = {"ok": False, "consolidated": False, "status": "error",
         "line": "", "text": "", "removed": [], "dates": [],
         "evidence_or_dates": "", "backup_path": None, "record_path": "",
         "record": None, "reason": "", "candidate_type": "", "error": msg, "error_code": code}
    r.update(extra)
    return r


def _split_date_tokens(s) -> list[str]:
    out = []
    for tok in re.split(r"[、,，\s]+", str(s or "").strip()):
        tok = tok.strip()
        if tok and tok not in out:
            out.append(tok)
    return out


def _loose_body(s: str) -> str:
    """去掉首尾 [待固化] / 尾部日期括号 / 〔…〕 标记，用于找重复正文。"""
    t = str(s or "").strip()
    for _ in range(4):
        old = t
        t = re.sub(r"^\[待固化\]\s*", "", t)
        t = re.sub(r"\s*\[待固化\]$", "", t).strip()
        t = _TRAIL_MARK_RE.sub("", t).strip()
        t = _TRAIL_DATE_RE.sub("", t).strip()
        if t == old:
            break
    return t


def consolidate_candidates(path, matches, text="", dates=None, promote=True, *,
                           candidate_type=None, reason="", backup_dir=None, now=None):
    """把多条「默契候选」碎片归并成一条候选（保留所有日期，默认标待固化）。

    matches: 2 条以上候选行内唯一子串；全部必须唯一命中候选区条目。
    candidate_type: habit / rule / ritual；没传按 habit；非法值 → error_code=invalid_candidate_type。
    归并后：用一条新候选替换最早命中行，其余命中行删除；若合并后正文已存在则只清理旧碎片。
    返回 dict；成功记录 action=consolidate / consolidate_dedup（记录里带 candidate_type）。
    """
    p = Path(path)
    ct, ct_err = parse_candidate_type(candidate_type)
    if ct is None:
        return _consolidate_fail("invalid_candidate_type", ct_err)
    if isinstance(matches, str):
        matches = [matches]
    ms = []
    for m in (matches or []):
        s = str(m or "").strip()
        if s and s not in ms:
            ms.append(s)
    if len(ms) < 2:
        return _consolidate_fail("need_multiple_matches", "归并至少需要 2 条候选片段")
    loaded, err = _read_for_edit(p, _consolidate_fail)
    if err is not None:
        return err
    lines, had_bom, nl, ends_nl = loaded
    cand_b = _section_bounds(lines, SEC_CAND)
    if cand_b is None:
        return _consolidate_fail("missing_section", "未找到「默契候选」区")
    hit_indices = []
    hit_set = set()
    for m in ms:
        hh = _find_hits(lines, cand_b, m)
        if len(hh) > 1:
            mm = [lines[i].strip() for i in hh]
            return _consolidate_fail(
                "ambiguous_match",
                "「%s」匹配到 %d 条候选，请写得更具体: %s" % (m, len(hh), " | ".join(x[:40] for x in mm[:5])),
                matches=mm)
        if not hh:
            base_b = _section_bounds(lines, SEC_BASE)
            if base_b is not None and _find_hits(lines, base_b, m):
                return _consolidate_fail("already_promoted", "该条已在「相处默契」区: %s" % m)
            return _consolidate_fail("no_match", "候选区未找到匹配: %s" % m)
        idx = hh[0]
        if idx not in hit_set:
            hit_set.add(idx)
            hit_indices.append(idx)
    if len(hit_indices) < 2:
        return _consolidate_fail("need_multiple_matches", "匹配只命中 1 条候选，无法归并")

    clean = _loose_body(text)
    if len(clean) < 4:
        return _consolidate_fail("empty_text", "归并后的候选正文为空或过短")
    if len(clean) > 160:
        return _consolidate_fail("text_too_long", "归并后的候选正文超过 160 字")

    all_dates = []
    for d in (dates or []):
        for tok in _split_date_tokens(d):
            if tok not in all_dates:
                all_dates.append(tok)
    removed = []
    for idx in sorted(hit_indices):
        it = _parse_item(lines[idx], idx + 1)
        if it is not None:
            removed.append(lines[idx].strip())
            for tok in _split_date_tokens(it.get("date") or ""):
                if tok not in all_dates:
                    all_dates.append(tok)
    all_dates = all_dates[:20]
    prefix = "- [待固化] " if promote else "- "
    suffix = ("（%s）" % "、".join(all_dates)) if all_dates else ""
    new_line = prefix + clean + suffix

    # 已存在同正文（其余候选/相处默契）则只清理旧碎片，不再重复插入
    existing_raw = None
    for i, ln in enumerate(lines):
        if i in hit_set:
            continue
        if not _ITEM_RE.match(ln):
            continue
        inside_cand = cand_b[0] <= i < cand_b[1]
        base_b = _section_bounds(lines, SEC_BASE)
        inside_base = bool(base_b and base_b[0] <= i < base_b[1])
        if not (inside_cand or inside_base):
            continue
        it = _parse_item(ln, i + 1)
        if it is not None and _norm_text(it["body"]) == _norm_text(clean):
            existing_raw = ln.strip()
            break

    now = now or datetime.now()
    rec_path = default_record_path(p)
    new_lines = list(lines)
    if existing_raw is not None:
        for idx in sorted(hit_indices, reverse=True):
            new_lines.pop(idx)
        status = "consolidated_dedup"
        action = "consolidate_dedup"
        inserted = False
        out_line = existing_raw
    else:
        first = min(hit_indices)
        new_lines[first] = new_line
        for idx in sorted(hit_indices, reverse=True):
            if idx != first:
                new_lines.pop(idx)
        status = "consolidated"
        action = "consolidate"
        inserted = True
        out_line = new_line

    try:
        bak = _make_backup(p, backup_dir, "consolidate", now)
        _write_doc(p, new_lines, had_bom, nl, ends_nl)
    except Exception as e:
        return _consolidate_fail("write_error", "写入失败: %s: %s" % (type(e).__name__, e))
    ev_dates = "、".join(all_dates)
    rec = _make_record(now, action, clean, ev_dates, " | ".join(ms), str(bak), reason)
    rec["candidate_type"] = ct
    rec_res = append_habit_record(rec_path, rec)
    return {
        "ok": True, "consolidated": inserted, "status": status,
        "line": out_line, "text": clean, "removed": removed,
        "dates": all_dates, "evidence_or_dates": ev_dates, "candidate_type": ct,
        "backup_path": str(bak), "record_path": rec_res.get("path") or str(rec_path),
        "record": rec_res, "reason": reason or "", "error": "", "error_code": "",
    }


def edit_candidate(path, match, new_text, *, reason="", backup_dir=None, now=None):
    """微调一条默契条目（候选区或相处默契区），保留标签/待固化/日期/→观察标记等元数据。

    match: 当前条目行的唯一子串（一般传记录里的 line 或正文）。
    new_text: 新正文；可带可不带 [我]/[他]/[我们] 标签（无标签时沿用旧标签）。
    """
    p = Path(path)
    mstr = str(match or "").strip()
    if not mstr:
        return {"ok": False, "edited": False, "status": "error", "line": "", "text": "",
                "old_line": "", "backup_path": None, "record_path": "", "record": None,
                "reason": "", "error": "缺少 match", "error_code": "empty_match"}
    clean = str(new_text or "").strip()
    clean = re.sub(r"^-\s+", "", clean)
    for _ in range(4):
        old = clean
        clean = re.sub(r"^\[待固化\]\s*", "", clean).strip()
        clean = _TRAIL_MARK_RE.sub("", clean).strip()
        clean = _TRAIL_DATE_RE.sub("", clean).strip()
        if clean == old:
            break
    if not clean:
        return {"ok": False, "edited": False, "status": "error", "line": "", "text": "",
                "old_line": "", "backup_path": None, "record_path": "", "record": None,
                "reason": "", "error": "新正文为空", "error_code": "empty_text"}
    loaded, err = _read_for_edit(p, lambda code, msg, **kw: {
        "ok": False, "edited": False, "status": "error", "line": "", "text": "",
        "old_line": "", "backup_path": None, "record_path": "", "record": None,
        "reason": "", "error": msg, "error_code": code, **kw})
    if err is not None:
        return err
    lines, had_bom, nl, ends_nl = loaded
    hits = []
    for key in (SEC_CAND, SEC_BASE):
        b = _section_bounds(lines, key)
        if b is None:
            continue
        for i in _find_hits(lines, b, mstr):
            if i not in hits:
                hits.append(i)
    if not hits:
        return {"ok": False, "edited": False, "status": "error", "line": "", "text": "",
                "old_line": "", "backup_path": None, "record_path": "", "record": None,
                "reason": "", "error": "未找到匹配条目: %s" % mstr[:40], "error_code": "no_match"}
    if len(hits) > 1:
        return {"ok": False, "edited": False, "status": "error", "line": "", "text": "",
                "old_line": "", "backup_path": None, "record_path": "", "record": None,
                "reason": "", "error": "匹配到 %d 条，无法确定改哪条" % len(hits),
                "error_code": "ambiguous_match"}
    idx = hits[0]
    raw = lines[idx]
    item = _parse_item(raw, idx + 1)
    if item is None:
        return {"ok": False, "edited": False, "status": "error", "line": "", "text": "",
                "old_line": "", "backup_path": None, "record_path": "", "record": None,
                "reason": "", "error": "匹配行不是条目", "error_code": "no_match"}
    old_body = item["body"]
    mt = _TAG_RE.match(clean)
    if mt:
        new_body = clean
    elif item["tag"]:
        new_body = "[%s] %s" % (item["tag"], clean)
    else:
        new_body = clean
    prefix = " " * int(item["indent"] or 0) + "- "
    if item["pending"]:
        prefix += "[待固化] "
    suffix = ""
    if item["rejected"] and item["marker"]:
        suffix += "〔%s〕" % item["marker"]
    if item["date"]:
        suffix += "（%s）" % item["date"]
    new_line = prefix + new_body + suffix
    if new_line == raw:
        return {"ok": True, "edited": False, "status": "unchanged", "line": raw.strip(),
                "text": new_body, "old_line": raw.strip(),
                "backup_path": None, "record_path": str(default_record_path(p)),
                "record": None, "reason": reason or "", "error": "", "error_code": ""}
    now = now or datetime.now()
    rec_path = default_record_path(p)
    new_lines = list(lines)
    new_lines[idx] = new_line
    try:
        bak = _make_backup(p, backup_dir, "edit", now)
        _write_doc(p, new_lines, had_bom, nl, ends_nl)
    except Exception as e:
        return {"ok": False, "edited": False, "status": "error", "line": "", "text": "",
                "old_line": raw.strip(), "backup_path": None, "record_path": "", "record": None,
                "reason": "", "error": "写入失败: %s: %s" % (type(e).__name__, e),
                "error_code": "write_error"}
    rec = _make_record(now, "edit", new_body, item.get("date") or "", mstr, str(bak), reason)
    rec_res = append_habit_record(rec_path, rec)
    return {"ok": True, "edited": True, "status": "edited", "line": new_line.strip(),
            "text": new_body, "old_line": raw.strip(), "backup_path": str(bak),
            "record_path": rec_res.get("path") or str(rec_path), "record": rec_res,
            "reason": reason or "", "error": "", "error_code": ""}


# ---------------------------------------------------------------------------
# 候选池清理：标待固化 / 归档
# ---------------------------------------------------------------------------

def _pending_fail(code: str, msg: str, **extra):
    r = {"ok": False, "marked": False, "status": "error", "line": "", "text": "",
         "evidence_or_dates": "", "backup_path": None, "record_path": "",
         "record": None, "reason": "", "candidate_type": "", "error": msg, "error_code": code}
    r.update(extra)
    return r


def mark_candidate_pending(path, match, text="", dates=None, *, candidate_type=None,
                           reason="", backup_dir=None, now=None):
    """只给「默契候选」里唯一命中的一条加 `[待固化]`（不搬进相处默契、不删候选）。

    text: 可选的新正文（无 [我]/[他]/[我们] 标签时沿用旧标签）；空则保留原正文。
    dates: 可选补充日期（与原有日期取并集，去重保序，最多 20 个）。
    已带 [待固化] 且正文/日期无变化 → 幂等返回 ok=True, marked=False, status="already_pending"。
    成功：备份 …/默契.md.bak-pending-YYYYMMDD-HHMMSS、记录 action="mark_pending"。
    """
    p = Path(path)
    mstr = str(match or "").strip()
    if not mstr:
        return _pending_fail("empty_match", "match 不能为空")
    ct, ct_err = parse_candidate_type(candidate_type)
    if ct is None:
        return _pending_fail("invalid_candidate_type", ct_err)
    loaded, err = _read_for_edit(p, _pending_fail)
    if err is not None:
        return err
    lines, had_bom, nl, ends_nl = loaded
    cand_b = _section_bounds(lines, SEC_CAND)
    if cand_b is None:
        return _pending_fail("missing_section", "未找到「默契候选」区")
    hits = _find_hits(lines, cand_b, mstr)
    if len(hits) > 1:
        ms = [lines[i].strip() for i in hits]
        return _pending_fail(
            "ambiguous_match",
            "匹配到 %d 条候选，请写得更具体: %s" % (len(hits), " | ".join(x[:40] for x in ms[:5])),
            matches=ms)
    if not hits:
        return _pending_fail("no_match", "候选区未找到匹配: %s" % mstr)

    hit = hits[0]
    raw = lines[hit]
    item = _parse_item(raw, hit + 1)
    if item is None:
        return _pending_fail("no_match", "匹配行不是条目: %s" % raw.strip())
    clean = _loose_body(text)
    if clean:
        if not _TAG_RE.match(clean) and item["tag"]:
            clean = "[%s] %s" % (item["tag"], clean)
    else:
        clean = item["body"].strip()
    if not clean:
        return _pending_fail("empty_text", "候选行正文为空: %s" % raw.strip())

    all_dates = []
    for d in (dates or []):
        for tok in _split_date_tokens(d):
            if tok not in all_dates:
                all_dates.append(tok)
    for tok in _split_date_tokens(item.get("date") or ""):
        if tok not in all_dates:
            all_dates.append(tok)
    all_dates = all_dates[:20]
    suffix = ("（%s）" % "、".join(all_dates)) if all_dates else ""
    new_line = " " * int(item["indent"] or 0) + "- [待固化] " + clean + suffix
    ev_dates = "、".join(all_dates)
    if new_line == raw:
        return {"ok": True, "marked": False, "status": "already_pending",
                "line": raw.strip(), "text": clean, "evidence_or_dates": ev_dates,
                "backup_path": None, "record_path": str(default_record_path(p)),
                "record": None, "reason": reason or "", "candidate_type": ct,
                "error": "", "error_code": ""}

    now = now or datetime.now()
    rec_path = default_record_path(p)
    new_lines = list(lines)
    new_lines[hit] = new_line
    try:
        bak = _make_backup(p, backup_dir, "pending", now)
        _write_doc(p, new_lines, had_bom, nl, ends_nl)
    except Exception as e:
        return _pending_fail("write_error", "写入失败: %s: %s" % (type(e).__name__, e))
    rec = _make_record(now, "mark_pending", clean, ev_dates, mstr, str(bak), reason)
    rec["candidate_type"] = ct
    rec_res = append_habit_record(rec_path, rec)
    return {"ok": True, "marked": True, "status": "marked",
            "line": new_line.strip(), "text": clean, "evidence_or_dates": ev_dates,
            "backup_path": str(bak), "record_path": rec_res.get("path") or str(rec_path),
            "record": rec_res, "reason": reason or "", "candidate_type": ct,
            "error": "", "error_code": ""}


def _archive_fail(code: str, msg: str, **extra):
    r = {"ok": False, "archived": False, "status": "error", "line": "", "text": "",
         "evidence_or_dates": "", "backup_path": None, "record_path": "",
         "record": None, "archive_path": "", "archive_record": None,
         "reason": "", "error": msg, "error_code": code}
    r.update(extra)
    return r


def _archive_reason_text(reason, reason_code, reason_detail) -> str:
    """归档原因的可读文本：优先显式 reason；否则由 reason_code + reason_detail 拼出。"""
    r = " ".join(str(reason or "").split()).strip()
    if r:
        return r
    code = str(reason_code or "").strip()
    detail = " ".join(str(reason_detail or "").split()).strip()
    if code and detail:
        return "%s：%s" % (code, detail)
    return code or detail


def _archive_seen(ap: Path, match: str):
    """归档库里是否已有同 match / 原行 / 正文的记录（幂等判断）。"""
    for rec in _read_jsonl(ap):
        if str(rec.get("action") or "") != "archive":
            continue
        if (match and (match == str(rec.get("match") or "")
                       or match in str(rec.get("line") or "")
                       or match in str(rec.get("text") or ""))):
            return rec
    return None


def archive_candidate(path, match, *, reason="", reason_code="", reason_detail="",
                      backup_dir=None, now=None, archive_path=None):
    """把「默契候选」里唯一命中的一行归档（删候选行 + 备份 + 固化记录 + 归档 jsonl）。

    · 0 条命中 → no_match；多条命中 → ambiguous_match（不写任何文件）；
    · 重复归档幂等：候选已不在、但归档库有同 match/原行记录 → ok=True, archived=False,
      status="already_archived"（不写盘、不备份、不记日志）；
    · 成功：备份 …/默契.md.bak-archive-YYYYMMDD-HHMMSS（内容=改前原文件），
      原子写回保留 BOM/CRLF，默契固化记录.jsonl 追加 action="archive"，
      归档库 记忆/默契候选归档.jsonl 追加一条（原行 / 原因 / 日期 / 时间 / 备份路径）。
    · 返回 {ok, archived, status, line, text, evidence_or_dates, backup_path,
            record_path, record, archive_path, archive_record, reason, error, error_code}。
    """
    p = Path(path)
    match = str(match or "").strip()
    reason_text = _archive_reason_text(reason, reason_code, reason_detail)
    if not match:
        return _archive_fail("empty_match", "match 不能为空", reason=reason_text)
    loaded, err = _read_for_edit(p, lambda c, m, **kw: _archive_fail(c, m, reason=reason_text, **kw))
    if err is not None:
        return err
    lines, had_bom, nl, ends_nl = loaded
    ap = Path(archive_path) if archive_path else default_archive_path(p)
    cand_b = _section_bounds(lines, SEC_CAND)
    if cand_b is None:
        return _archive_fail("missing_section", "未找到「默契候选」区", reason=reason_text)
    hits = _find_hits(lines, cand_b, match)
    if len(hits) > 1:
        ms = [lines[i].strip() for i in hits]
        return _archive_fail(
            "ambiguous_match",
            "匹配到 %d 条候选，请写得更具体: %s" % (len(hits), " | ".join(x[:40] for x in ms[:5])),
            matches=ms, reason=reason_text)
    if not hits:
        seen = _archive_seen(ap, match)
        if seen is not None:
            return {
                "ok": True, "archived": False, "status": "already_archived",
                "line": str(seen.get("line") or ""), "text": str(seen.get("text") or ""),
                "evidence_or_dates": str(seen.get("evidence_or_dates") or ""),
                "backup_path": None, "record_path": "", "record": None,
                "archive_path": str(ap), "archive_record": seen,
                "reason": reason_text, "error": "", "error_code": "", "already": True,
            }
        return _archive_fail("no_match", "候选区未找到匹配: %s" % match, reason=reason_text)

    hit = hits[0]
    raw_cand = lines[hit]
    item = _parse_item(raw_cand, hit + 1)
    if item is None:
        return _archive_fail("no_match", "匹配行不是条目: %s" % raw_cand.strip(), reason=reason_text)
    clean = item["body"].strip()
    if not clean:
        return _archive_fail("empty_text", "候选行正文为空: %s" % raw_cand.strip(), reason=reason_text)

    now = now or datetime.now()
    rec_path = default_record_path(p)
    new_lines = list(lines)
    new_lines.pop(hit)
    try:
        bak = _make_backup(p, backup_dir, "archive", now)
        _write_doc(p, new_lines, had_bom, nl, ends_nl)
    except Exception as e:
        return _archive_fail("write_error", "写入失败: %s: %s" % (type(e).__name__, e), reason=reason_text)

    rec = _make_record(now, "archive", clean, item["date"], match, str(bak), reason_text)
    rec["reason_code"] = str(reason_code or "")
    rec["reason_detail"] = " ".join(str(reason_detail or "").split()).strip()
    rec_res = append_habit_record(rec_path, rec)

    arc = {
        "ts": now.isoformat(timespec="seconds"),
        "action": "archive",
        "line": raw_cand.strip(),
        "text": clean,
        "tag": item.get("tag") or "",
        "pending": bool(item.get("pending")),
        "rejected": bool(item.get("rejected")),
        "evidence_or_dates": item["date"],
        "dates": _split_date_tokens(item["date"]),
        "match": match,
        "reason": reason_text,
        "reason_code": str(reason_code or ""),
        "reason_detail": " ".join(str(reason_detail or "").split()).strip(),
        "backup_path": str(bak),
        "habits_file": str(p),
    }
    arc_res = {"ok": False, "path": str(ap), "record": None, "error": "not written"}
    try:
        arc_res = _append_jsonl(ap, arc)
    except Exception as e:
        arc_res = {"ok": False, "path": str(ap), "record": None,
                   "error": "%s: %s" % (type(e).__name__, e)}
    out = {
        "ok": True, "archived": True, "status": "archived",
        "line": raw_cand.strip(), "text": clean, "removed": raw_cand.strip(),
        "evidence_or_dates": item["date"],
        "backup_path": str(bak),
        "record_path": rec_res.get("path") or str(rec_path), "record": rec_res,
        "archive_path": str(ap), "archive_record": arc_res,
        "reason": reason_text, "error": "", "error_code": "",
    }
    if not arc_res.get("ok"):
        # 候选行已删、固化记录已写；归档库写失败只告警不回滚（证据仍在备份与固化记录里）
        out["archive_error"] = arc_res.get("error") or ""
    return out