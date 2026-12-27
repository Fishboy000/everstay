# -*- coding: utf-8 -*-
"""board —— 记忆面板「待固化·拍板」消费端。

2026-10-18 从 `brain.py` 拆出（brain 拆分 · 批次 8）。

职责：主循环每 ≥5s 读一次 `.board_request.json`（记忆面板第五页点「搬移/删除」后入队），
逐个执行四类操作（固化习惯 / 固化印象 / 丢弃候选 / 丢弃印象），搬完清空 ops、
写 `.board_response.json`。brain 是**唯一写者**。

⛔ 边界：只做「消费入队请求 + 搬移文件」，不碰记忆面板的 RPC（那些在 sim_chat_web.pyw）。
⚠️ 本模块 import 时不得读配置、建目录（路径都在函数内算）。

⚠️ brain.py 用 `from board import ...` 重新导出，测试靠 `brain.xxx = fake` 打桩。
"""
import json
import re
import time
from datetime import datetime
from pathlib import Path

from memory_keeper import _write_habit_report
from xlib.common import BASE_DIR, log
from xlib.memory_io import parse_memory_blocks, render_memory_text
from xlib.xio import _atomic_write, _atomic_write_json


_BOARD_REQ_NAME = ".board_request.json"

_BOARD_RESP_NAME = ".board_response.json"

def _board_req_path() -> Path:
    return Path(__file__).parent / _BOARD_REQ_NAME

def _board_resp_path() -> Path:
    return Path(__file__).parent / _BOARD_RESP_NAME

def _board_backup(p: Path) -> Path:
    """搬移前 cp -p 备份：<文件>.bak-拍板搬移前_<YYYYMMDD_HHMMSS>"""
    import shutil
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    bak = p.with_name(p.name + ".bak-拍板搬移前_" + ts)
    shutil.copy2(str(p), str(bak))
    return bak

def _board_norm(s: str) -> str:
    """条目原文归一化（查重/定位用）：去空白、去前导 '- '、去 '[待固化]' 前缀、去尾部 (MM/DD) 日期。"""
    t = " ".join(str(s or "").split()).strip()
    if t.startswith("- "):
        t = t[2:].strip()
    if t.startswith("[待固化]"):
        t = t[len("[待固化]"):].strip()
    # 去尾部一次括号日期，如 （10/15） / (10/15)
    t = re.sub(r"[（(]\s*\d{1,2}[/-]\d{1,2}\s*[）)]\s*$", "", t).strip()
    return t

def _board_key_match(line: str, key: str) -> bool:
    """key = 条目原文前 20 字；按归一化前缀匹配定位一行。空 key 恒不匹配（防误伤第一条）。"""
    k = _board_norm(key)[:20]
    return bool(k) and _board_norm(line).startswith(k)

def _do_promote_habit(key: str, mem_path: Path) -> dict:
    """默契候选 → 相处默契。返回 {status: moved|skipped|error, detail}"""
    try:
        text = mem_path.read_text(encoding="utf-8", errors="ignore")
        header, blocks = parse_memory_blocks(text)
        cand_i = next((i for i, (t, b) in enumerate(blocks) if "默契候选" in t), None)
        base_i = next((i for i, (t, b) in enumerate(blocks) if "相处默契" in t), None)
        if cand_i is None or base_i is None:
            return {"status": "error", "detail": "未找到「默契候选」或「相处默契」区"}
        cand_body = blocks[cand_i][1]
        base_body = blocks[base_i][1]
        hit = next((i for i, l in enumerate(cand_body)
                    if l.startswith("- ") and _board_key_match(l, key)), None)
        if hit is None:
            # 候选区找不到：可能此前已搬过（目标区已有）→ skipped 幂等；否则才算 error
            if any(l.startswith("- ") and _board_key_match(l, key) for l in base_body):
                return {"status": "skipped", "detail": "目标区已存在（此前已搬）"}
            return {"status": "error", "detail": "候选区未找到该条: " + key[:20]}
        raw = cand_body[hit]
        norm = _board_norm(raw)
        # 幂等：按条目原文在目标区查重
        if any(_board_norm(l) == norm for l in base_body if l.startswith("- ")):
            _board_backup(mem_path)
            cand_body.pop(hit)
            _atomic_write(mem_path, render_memory_text(header, blocks))
            _write_habit_report(mem_path)
            return {"status": "skipped", "detail": "目标区已存在，仅从候选区移除"}
        # 搬移：去掉 [待固化] 前缀 + 尾部日期（norm 已做），追加到「相处默契」区末尾
        _board_backup(mem_path)
        while base_body and not base_body[-1].strip():
            base_body.pop()
        base_body.append("- " + norm)
        cand_body.pop(hit)
        _atomic_write(mem_path, render_memory_text(header, blocks))
        _write_habit_report(mem_path)
        return {"status": "moved", "detail": "已搬进「相处默契」区末尾"}
    except Exception as e:
        return {"status": "error", "detail": "promote_habit 异常: %r" % (e,)}

def _do_promote_impression(key: str, ic_path: Path, pf_path: Path = None) -> dict:
    """「待固化」（在 我们.md）→ 档案.md「我眼里的他」末尾（2026-12-04 两文件拆分）。

    追加到该节最末，不插队、不改别的行；两文件各自原子写。"""
    try:
        pf_path = Path(pf_path) if pf_path else (ic_path.parent / "档案.md")
        text = ic_path.read_text(encoding="utf-8", errors="ignore")
        lines = text.splitlines()
        # 「待固化」区（在 我们.md）
        i = next((idx for idx, l in enumerate(lines) if l.strip().startswith("## 待固化")), None)
        if i is None:
            return {"status": "error", "detail": "未找到「待固化」区"}
        j = next((idx for idx in range(i + 1, len(lines)) if lines[idx].startswith("## ")), len(lines))
        hit = next((k for k in range(i + 1, j)
                    if lines[k].startswith("- ") and _board_key_match(lines[k], key)), None)
        if hit is None:
            # 待固化区找不到：可能此前已搬过（「我眼里的他」已有）→ skipped 幂等；否则才算 error
            if pf_path.exists():
                pl = pf_path.read_text(encoding="utf-8", errors="ignore").splitlines()
                f0 = next((idx for idx, l in enumerate(pl) if l.strip().startswith("## 我眼里的他")), None)
                if f0 is not None:
                    g0 = next((idx for idx in range(f0 + 1, len(pl)) if pl[idx].startswith("## ")), len(pl))
                    if any(pl[k].startswith("- ") and _board_key_match(pl[k], key)
                           for k in range(f0 + 1, g0)):
                        return {"status": "skipped", "detail": "「我眼里的他」已存在（此前已搬）"}
            return {"status": "error", "detail": "待固化区未找到该条: " + key[:20]}
        raw = lines[hit]
        norm = _board_norm(raw)
        if not pf_path.exists():
            return {"status": "error", "detail": "未找到 档案.md"}
        pl = pf_path.read_text(encoding="utf-8", errors="ignore").splitlines()
        f = next((idx for idx, l in enumerate(pl) if l.strip().startswith("## 我眼里的他")), None)
        if f is None:
            return {"status": "error", "detail": "档案.md 未找到「我眼里的他」"}
        g = next((idx for idx in range(f + 1, len(pl)) if pl[idx].startswith("## ")), len(pl))
        # 幂等：该节查重（按条目原文）
        if any(_board_norm(l) == norm for l in pl[f + 1:g] if l.startswith("- ")):
            _board_backup(ic_path)
            lines.pop(hit)
            _atomic_write(ic_path, "\n".join(lines).rstrip("\n") + "\n")
            return {"status": "skipped", "detail": "「我眼里的他」已存在，仅从待固化区移除"}
        # 搬移：追加到该节末尾（= 节结束行 g 之前的最后一行非空行处）
        _board_backup(pf_path)
        _board_backup(ic_path)
        insert_at = g
        while insert_at > f + 1 and not pl[insert_at - 1].strip():
            insert_at -= 1
        pl.insert(insert_at, "- " + norm)
        _atomic_write(pf_path, "\n".join(pl).rstrip("\n") + "\n")
        lines.pop(hit)
        _atomic_write(ic_path, "\n".join(lines).rstrip("\n") + "\n")
        return {"status": "moved", "detail": "已搬进 档案.md「我眼里的他」末尾"}
    except Exception as e:
        return {"status": "error", "detail": "promote_impression 异常: %r" % (e,)}

def _do_drop_candidate(key: str, mem_path: Path) -> dict:
    """只从「默契候选」区删除该行（不采纳，不写任何地基区）。"""
    try:
        text = mem_path.read_text(encoding="utf-8", errors="ignore")
        header, blocks = parse_memory_blocks(text)
        cand_i = next((i for i, (t, b) in enumerate(blocks) if "默契候选" in t), None)
        if cand_i is None:
            return {"status": "error", "detail": "未找到「默契候选」区"}
        cand_body = blocks[cand_i][1]
        hit = next((i for i, l in enumerate(cand_body)
                    if l.startswith("- ") and _board_key_match(l, key)), None)
        if hit is None:
            return {"status": "skipped", "detail": "候选区已不存在"}
        _board_backup(mem_path)
        cand_body.pop(hit)
        _atomic_write(mem_path, render_memory_text(header, blocks))
        _write_habit_report(mem_path)
        return {"status": "moved", "detail": "已从候选区删除（不采纳）"}
    except Exception as e:
        return {"status": "error", "detail": "drop_candidate 异常: %r" % (e,)}

def _do_drop_impression(key: str, ic_path: Path) -> dict:
    """只从印象卡「待固化」区删除该行（不采纳，不进固定区）。"""
    try:
        text = ic_path.read_text(encoding="utf-8", errors="ignore")
        lines = text.splitlines()
        i = next((idx for idx, l in enumerate(lines) if l.strip().startswith("## 待固化")), None)
        if i is None:
            return {"status": "error", "detail": "未找到「待固化」区"}
        j = next((idx for idx in range(i + 1, len(lines)) if lines[idx].startswith("## ")), len(lines))
        hit = next((k for k in range(i + 1, j)
                    if lines[k].startswith("- ") and _board_key_match(lines[k], key)), None)
        if hit is None:
            return {"status": "skipped", "detail": "待固化区已不存在"}
        _board_backup(ic_path)
        lines.pop(hit)
        _atomic_write(ic_path, "\n".join(lines).rstrip("\n") + "\n")
        return {"status": "moved", "detail": "已从待固化区删除（不固化）"}
    except Exception as e:
        return {"status": "error", "detail": "drop_impression 异常: %r" % (e,)}

def _process_board_request(cfg):
    """主循环里周期调用：读 .board_request.json → 执行 ops → 清空 ops + 写 .board_response.json。

    容错拍死：文件不存在 / JSON 坏 / ops 非数组 ⇒ 什么都不做，落 WARNING，不抛异常、不挡回复。"""
    try:
        req_p = _board_req_path()
        if not req_p.exists():
            return
        try:
            req = json.loads(req_p.read_text(encoding="utf-8-sig"))
        except Exception as e:
            log.warning(f"[拍板] 请求文件 JSON 坏: {e}")
            return
        ops = req.get("ops") if isinstance(req, dict) else None
        if not isinstance(ops, list):
            if ops is not None:
                log.warning(f"[拍板] ops 非数组: {type(ops).__name__}")
            return
        if not ops:
            return
        mem_path = Path(str(((cfg or {}).get("memory") or {}).get("memory_file") or ""))
        # 2026-12-04：默契两区已独立到 他\默契.md —— 拍板搬移/丢弃要作用在它上面
        _mem_cfg = (cfg or {}).get("memory") or {}
        habit_path = Path(str(_mem_cfg.get("habits_file")
                             or (Path(mem_path).parent.parent / "他" / "默契.md" if str(mem_path) else "")))
        ic_path = Path(str(((cfg or {}).get("impression_card") or {}).get("path") or ""))
        # 2026-12-04：印象卡已拆——「待固化」在 我们.md（ic_path），拍板后进 他\档案.md「我眼里的他」
        _ic_cfg = (cfg or {}).get("impression_card") or {}
        _pf_raw = str(_ic_cfg.get("profile_path") or "")
        pf_path = Path(_pf_raw) if _pf_raw else (ic_path.parent / "档案.md")
        results = []
        for op in ops:
            if not isinstance(op, dict):
                results.append({"key": "", "status": "error", "detail": "op 非对象"})
                continue
            kind = str(op.get("op") or "").strip()
            key = str(op.get("key") or "").strip()
            if not key:
                results.append({"key": "", "status": "error", "detail": "缺 key"})
                continue
            if kind == "promote_habit":
                r = _do_promote_habit(key, habit_path)
            elif kind == "promote_impression":
                r = _do_promote_impression(key, ic_path, pf_path)
            elif kind == "drop_candidate":
                r = _do_drop_candidate(key, habit_path)
            elif kind == "drop_impression":
                r = _do_drop_impression(key, ic_path)
            else:
                r = {"status": "error", "detail": "未知 op: " + kind}
            results.append({"key": key, **r})
        # 清空 ops + 记 handled_ts
        req["ops"] = []
        req["handled_ts"] = datetime.now().isoformat(timespec="seconds")
        _atomic_write_json(req_p, req)
        # 写响应
        resp = {
            "ts": datetime.now().isoformat(timespec="seconds"),
            "ok": all(r["status"] != "error" for r in results),
            "results": results,
            "note": "已落盘 · 她下次重拼后生效",
        }
        _atomic_write_json(_board_resp_path(), resp)
        log.info(f"[拍板] 处理 {len(results)} 条: " + ",".join(r["status"] for r in results))
    except Exception as e:
        log.warning(f"[拍板] 请求处理异常: {e}")
