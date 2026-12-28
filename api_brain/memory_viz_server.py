# -*- coding: utf-8 -*-
"""角色开发者管理平台（本地小服务 + 单页前端，零第三方依赖）
双击 记忆可视化.bat 启动，浏览器打开 http://localhost:28777（可用环境变量 AC_ADMIN_PORT 覆盖；避开稳定版 18977）
2026-12-08：新增 🧪 对话实测（网页逐句交互）。
2026-12-28：重构为「开发者管理平台」——顶级导航：记忆网络（二级页签）/ 模型服务 / 我的信息 /
             世界观 / 时间线 / 生活词表 / 人格与规则 / 玩法与插件（配置接口见 admin_config_api.py）。

主库 记忆网络.json 仅在「条目精修」页保存时写入（备份 + 原子写）。
对话实测走 probe_realflow 的沙箱：生产聊天流水/记忆/状态只读，测试记录单独落工程文档。
"""
import json
import os
import re
import shutil
import copy
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import urllib.error
import uuid
import webbrowser
from datetime import datetime
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse, parse_qs, unquote

BASE = Path(__file__).resolve().parent
ROOT = BASE.parent  # 项目根（可搬迁改造 §3）
sys.path.insert(0, str(BASE))
import memory_network as mn  # noqa: E402
from xlib.net_schema import mood_name, MOODS  # noqa: E402   # 情绪封闭表真源（2026-12-07 从 memory_candidate 迁出）
from xlib.prompt_library import load_prompt_block, render_prompt  # noqa: E402
import timeliness as tl  # noqa: E402   # 锚点体检/回写（2026-12-07）
from brain import load_config, load_aux_provider, resolve_api_key  # noqa: E402
from xlib.xio import _atomic_write_json as _xio_atomic_write_json, _atomic_write as _xio_atomic_write  # noqa: E402
from xlib.paths import PERSONA_DIR, MEM_DIR, NET_FILE, DISCARD_FILE  # noqa: E402
import memory_trace as mtrace  # noqa: E402
import memory_habits as mh  # noqa: E402
import memory_maint_records as mmr  # noqa: E402
import admin_config_api as admin_cfg  # noqa: E402   # 开发者管理平台 · 配置管理接口
import logging
log = logging.getLogger("memory_viz_server")

# 开源解耦 W4：称呼/uid 从配置读（缺省兜底示例角色/主人），页面与提示词不再硬编码实例名。
def _cfg_uid() -> str:
    """主号 uid（brain_config → user.qq_id）；读不到 → "10000"。（开源解耦 W4）"""
    try:
        _c, _p, _pe = load_config()
        return str((_c.get("user") or {}).get("qq_id") or "10000")
    except Exception:
        return "10000"

def _cfg_names():
    """(self_name, user_nick)。（开源解耦 W4）"""
    try:
        _c, _p, _pe = load_config()
        _sn = str((_p or {}).get("name") or "小满")
        _un = str((_c.get("impression_card") or {}).get("nick") or "主人")
        return _sn, _un
    except Exception:
        return "小满", "主人"

STATE_FILE = BASE / "memories" / ("network_state_%s.json" % _cfg_uid())
CHECK_SCRIPT = BASE / "tests" / "check_network.py"
BACKUP_DIR = MEM_DIR / "备份"
LAST_BACKUP_FILE = BASE / ".last_panel_backup.json"
# 2026-12-28：开源版管理平台默认使用独立端口段（28777 起），避免探测/复用稳定版的 18977/18997
PORT = int(os.environ.get("AC_ADMIN_PORT") or 28777)
LOCK_PORT = PORT - 1        # 单实例锁端口（先例：brain.py INSTANCE_LOCK_PORT）
DEV_TEST_SCRIPT = BASE / "tests" / "probe_realflow.py"
DEV_TEST_SCENE = BASE / "tests" / "scene_20261208_实时打趣.txt"
DEV_TEST_SESSIONS = {}
DEV_TEST_LOCK = threading.Lock()
HABITS_FILE = ROOT / "companion-ui" / "他" / "默契.md"
MAINT_RECORD_FILE = MEM_DIR / "记忆维护记录.json"
MAINT_LEDGER_FILE = MEM_DIR / "记忆维护台账.json"
AGENT_EDIT_LOG = MEM_DIR / "记忆精修记录.jsonl"
# 可选：设置环境变量 AC_VIZ_AGENT_TOKEN 后，外部 agent 接口需带 X-Agent-Token 或 Bearer
AGENT_TOKEN = str(os.environ.get("AC_VIZ_AGENT_TOKEN") or "").strip()
_FULL_RUN_LOCK = threading.Lock()
_FULL_RUN_STATE = {"running": False, "started_at": "", "finished_at": "", "success": None,
                   "mode": "full", "summary": "", "errors": [], "record_run_id": "",
                   "preview_md": "", "counts": {}}

AS_OF_RE = re.compile(r"\d{4}(-\d{2}(-\d{2})?)?")


def _stamp_as_of(entry):
    """写入口硬闸（2026-10-22）：新条目进 记忆网络.json 前必须过这一道。
    - type=A：一律剥掉 as_of（关系主线不设保质期）
    - type=B：必须有这格；拿不到值就写 None（=待定，check_network.py 会报红催补）
    - 值不合格式 → 降为 None，不静默丢弃
    缺字段与 None 语义不同：缺=本条无时效意义（常青/已成定局），None=待定。"""
    if not isinstance(entry, dict):
        return entry
    if entry.get("type") == "A":
        entry.pop("as_of", None)
    elif entry.get("type") == "B":
        ao = entry.get("as_of")
        if ao is not None and not (isinstance(ao, str) and AS_OF_RE.fullmatch(ao)):
            ao = None
        entry["as_of"] = ao
    return entry

_SHE, _HE = _cfg_names()
HTML = (BASE / "static" / "mem_viz.html").read_text(encoding="utf-8").replace("@@SHE@@", _SHE).replace("@@HE@@", _HE)   # 开源解耦 W4


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="text/html; charset=utf-8"):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _read_body(self):
        n = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(n) if n else b"{}"
        try:
            return json.loads(raw)
        except Exception:
            return {}

    def do_GET(self):
        p = urlparse(self.path).path
        if p.startswith("/api/admin/"):
            try:
                qs = parse_qs(urlparse(self.path).query)
                r = admin_cfg.handle_get(p, qs)
                if r is not None:
                    self._send(200, json.dumps(r, ensure_ascii=False), "application/json")
                    return
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False), "application/json")
                return
        if p == "/" or p == "/index.html":
            self._send(200, HTML)
        elif p == "/api/entries":
            self._send(200, json.dumps(_entries(), ensure_ascii=False),
                      "application/json")
        elif p == "/api/agent/memory":
            if not _agent_authorized(self.headers):
                self._send(401, json.dumps({"ok": False, "error": "缺少或错误的 agent token"},
                                           ensure_ascii=False), "application/json")
                return
            qs = parse_qs(urlparse(self.path).query)
            self._send(200, json.dumps(_agent_memory_view(qs), ensure_ascii=False),
                      "application/json")
        elif p == "/api/agent/memory/archived":
            if not _agent_authorized(self.headers):
                self._send(401, json.dumps({"ok": False, "error": "缺少或错误的 agent token"},
                                           ensure_ascii=False), "application/json")
                return
            qs = parse_qs(urlparse(self.path).query)
            self._send(200, json.dumps(_agent_memory_archive_view(qs), ensure_ascii=False),
                      "application/json")
        elif p.startswith("/api/agent/memory/"):
            if not _agent_authorized(self.headers):
                self._send(401, json.dumps({"ok": False, "error": "缺少或错误的 agent token"},
                                           ensure_ascii=False), "application/json")
                return
            qs = parse_qs(urlparse(self.path).query)
            qs["id"] = [unquote(p[len("/api/agent/memory/"):]).strip("/")]
            self._send(200, json.dumps(_agent_memory_view(qs), ensure_ascii=False),
                      "application/json")
        elif p == "/api/state":
            self._send(200, json.dumps(_state(), ensure_ascii=False),
                      "application/json")
        elif p == "/api/check":
            self._send(200, json.dumps(_check(), ensure_ascii=False),
                      "application/json")
        elif p == "/api/memory_admin":
            self._send(200, json.dumps(_memory_admin(), ensure_ascii=False),
                      "application/json")
        elif p == "/api/maint_records":
            self._send(200, json.dumps(_maint_records_view(), ensure_ascii=False),
                      "application/json")
        elif p == "/api/maint_run_status":
            self._send(200, json.dumps(_maint_run_status(), ensure_ascii=False),
                      "application/json")
        elif p == "/api/trace":
            nid = (parse_qs(urlparse(self.path).query).get("id") or [""])[0]
            r = _trace_node(nid)
            self._send(200, json.dumps(r, ensure_ascii=False),
                      "application/json")
        elif p == "/api/habits":
            r = _habits_view()
            self._send(200, json.dumps(r, ensure_ascii=False),
                      "application/json")
        elif p == "/api/anchor":
            # 2026-12-07：锚点体检（替代已删的待审/待固化两页）。
            # 数据来自 timeliness.audit_anchor()，与命令行同一份，面板只是渲染层。
            self._send(200, json.dumps(_anchor_audit(), ensure_ascii=False),
                      "application/json")
        elif p == "/api/devtest/scene":
            self._send(200, json.dumps(_dev_scene(), ensure_ascii=False),
                      "application/json")
        elif p == "/api/devtest/status":
            sid = (parse_qs(urlparse(self.path).query).get("id") or [""])[0]
            r = _dev_status({"id": sid})
            self._send(200 if not r.get("error") else 404,
                       json.dumps(r, ensure_ascii=False), "application/json")
        elif p == "/api/devtest/records":
            self._send(200, json.dumps(_dev_records(), ensure_ascii=False),
                      "application/json")
        else:
            self._send(404, "not found")

    def do_POST(self):
        p = urlparse(self.path).path
        if p.startswith("/api/admin/"):
            try:
                body = self._read_body()
                r = admin_cfg.handle_post(p, body)
                if r is not None:
                    self._send(200, json.dumps(r, ensure_ascii=False), "application/json")
                    return
                self._send(404, json.dumps({"ok": False, "error": "未知的管理接口"}, ensure_ascii=False), "application/json")
                return
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False), "application/json")
                return
        if p == "/api/recall":
            body = self._read_body()
            text = str(body.get("text", ""))
            r = mn.recall_detail(text, persona_dir=PERSONA_DIR)
            self._send(200, json.dumps(r, ensure_ascii=False),
                       "application/json")
        elif p == "/api/anchor_apply":
            body = self._read_body()
            r = _anchor_apply(body)
            self._send(200 if "error" not in r else 400,
                       json.dumps(r, ensure_ascii=False), "application/json")
        elif p == "/api/consult":
            body = self._read_body()
            r = _consult(body)
            self._send(200 if "error" not in r else 400,
                       json.dumps(r, ensure_ascii=False), "application/json")
        elif p == "/api/apply":
            body = self._read_body()
            r = _apply_ops(body)
            self._send(200 if "error" not in r else 400,
                       json.dumps(r, ensure_ascii=False), "application/json")
        elif p == "/api/rollback":
            body = self._read_body()
            r = _rollback(str(body.get("backup", "")))
            self._send(200 if "error" not in r else 400,
                       json.dumps(r, ensure_ascii=False), "application/json")
        elif p in ("/api/agent/memory", "/api/agent/memory/update"):
            if not _agent_authorized(self.headers):
                self._send(401, json.dumps({"ok": False, "error": "缺少或错误的 agent token"},
                                           ensure_ascii=False), "application/json")
                return
            body = self._read_body()
            r = _agent_memory_update(body)
            self._send(200 if r.get("ok") else 400,
                       json.dumps(r, ensure_ascii=False), "application/json")
        elif p in ("/api/agent/memory/merge", "/api/agent/memory/delete",
                   "/api/agent/memory/drop", "/api/agent/memory/restore",
                   "/api/agent/memory/rollback"):
            if not _agent_authorized(self.headers):
                self._send(401, json.dumps({"ok": False, "error": "缺少或错误的 agent token"},
                                           ensure_ascii=False), "application/json")
                return
            body = self._read_body()
            if p == "/api/agent/memory/merge":
                r = _agent_memory_merge(body)
            elif p in ("/api/agent/memory/delete", "/api/agent/memory/drop"):
                r = _agent_memory_delete(body)
            elif p == "/api/agent/memory/restore":
                r = _agent_memory_restore(body)
            else:
                r = _agent_memory_rollback(body)
            self._send(200 if r.get("ok") else 400,
                       json.dumps(r, ensure_ascii=False), "application/json")
        elif p == "/api/entry_edit":
            body = self._read_body()
            r = _entry_edit(str(body.get("id", "")), body.get("fields") or {})
            self._send(200 if "error" not in r else 400,
                       json.dumps(r, ensure_ascii=False), "application/json")
        elif p == "/api/entry_delete":
            body = self._read_body()
            r = _entry_delete(str(body.get("id", "")), str(body.get("reason", "")))
            self._send(200 if "error" not in r else 400,
                       json.dumps(r, ensure_ascii=False), "application/json")
        elif p == "/api/archive_restore":
            body = self._read_body()
            r = _archive_restore(str(body.get("id", "")))
            self._send(200 if "error" not in r else 400,
                       json.dumps(r, ensure_ascii=False), "application/json")
        elif p == "/api/archive_review":
            body = self._read_body()
            r = _archive_review(body)
            self._send(200 if r.get("ok") else 400,
                       json.dumps(r, ensure_ascii=False), "application/json")
        elif p == "/api/habits/promote":
            body = self._read_body()
            r = _habits_promote(body)
            self._send(200 if r.get("ok") else 400,
                       json.dumps(r, ensure_ascii=False), "application/json")
        elif p == "/api/habits/reject":
            body = self._read_body()
            r = _habits_reject(body)
            self._send(200 if r.get("ok") else 400,
                       json.dumps(r, ensure_ascii=False), "application/json")
        elif p == "/api/maint_op_edit":
            body = self._read_body()
            r = _maint_op_edit(body)
            self._send(200 if r.get("ok") else 400,
                       json.dumps(r, ensure_ascii=False), "application/json")
        elif p == "/api/maint_ops_review":
            body = self._read_body()
            r = _maint_ops_review(body)
            self._send(200 if r.get("ok") else 400,
                       json.dumps(r, ensure_ascii=False), "application/json")
        elif p == "/api/maint_run_full":
            r = _maint_run_full_start()
            self._send(200 if r.get("ok") else 400,
                       json.dumps(r, ensure_ascii=False), "application/json")
        elif p == "/api/habits/review":
            body = self._read_body()
            r = _habits_review(body)
            self._send(200 if r.get("ok") else 400,
                       json.dumps(r, ensure_ascii=False), "application/json")
        elif p == "/api/devtest/start":
            body = self._read_body()
            r = _dev_start(body)
            self._send(200 if "error" not in r else 400,
                       json.dumps(r, ensure_ascii=False), "application/json")
        elif p == "/api/devtest/send":
            body = self._read_body()
            r = _dev_send(body)
            self._send(200 if "error" not in r else 400,
                       json.dumps(r, ensure_ascii=False), "application/json")
        elif p == "/api/devtest/stop":
            body = self._read_body()
            r = _dev_stop(body)
            self._send(200 if "error" not in r else 400,
                       json.dumps(r, ensure_ascii=False), "application/json")
        else:
            self._send(404, "not found")


def _entries():
    try:
        data = json.loads(NET_FILE.read_text(encoding="utf-8"))
        items = data.get("memories") if isinstance(data, dict) else []
        # 词频统计
        freq = {}
        for m in items:
            for w in list(m.get("keys") or []) + list(m.get("tags") or []):
                freq[str(w)] = freq.get(str(w), 0) + 1
        return {"entries": items, "word_freq": freq}
    except Exception as e:
        return {"entries": [], "error": str(e)}


def _fmt_ts(ts):
    try:
        return datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return ""


def _recent_memory_jobs(limit=12):
    fp = BASE / "memories" / "jobs_health.jsonl"
    if not fp.exists():
        return []
    names = {"auto_ingest", "memory_maintenance", "memory_weekly", "handnote", "daily_lifecycle"}
    rows = []
    try:
        for ln in fp.read_text(encoding="utf-8", errors="ignore").splitlines()[-400:]:
            try:
                rec = json.loads(ln)
            except Exception:
                continue
            if str(rec.get("job") or "") in names:
                rows.append(rec)
    except Exception:
        return []
    return rows[-int(limit):]


def _memory_admin():
    """记忆维护页数据：主网统计 / 归档 / 手记 / 维护状态 / 最近任务。"""
    try:
        net = _load_json(NET_FILE, {"memories": []})
        memories = [m for m in (net.get("memories") or []) if isinstance(m, dict)]
        arch_data = _load_json(MEM_DIR / "记忆网络-archive.json", {"archived": []})
        archive_all = [m for m in (arch_data.get("archived") or []) if isinstance(m, dict)]
        archive_hidden = sum(1 for m in archive_all if m.get("reviewed"))
        archive = [m for m in archive_all if not m.get("reviewed")]
        archive.sort(key=lambda m: str(m.get("archived_at") or ""), reverse=True)
        state = _load_json(MEM_DIR / "memory_state.json", {})
        auto = _load_json(MEM_DIR / "auto_ingest_status.json", {})
        cfg = _load_json(BASE / "brain_config.json", {})
        mem_cfg = (cfg.get("memory") or {}) if isinstance(cfg, dict) else {}
        maint_cfg = dict(mem_cfg.get("maintenance") or {})
        auto_cfg = dict(mem_cfg.get("auto_ingest") or {})
        weekly_cfg = dict(mem_cfg.get("weekly") or {})
        hand_cfg = dict(mem_cfg.get("handnote") or {})
        llm_cfg = dict(mem_cfg.get("llm_maintain") or {})
        by_kind = {}
        for m in memories:
            k = str(m.get("kind") or "legacy")
            by_kind[k] = by_kind.get(k, 0) + 1
        bfiles = []
        if BACKUP_DIR.exists():
            bfiles = [p for p in BACKUP_DIR.glob("*.json") if p.is_file()]
            bfiles.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        managed = [p for p in bfiles if re.search(r"\.bak-(?:auto|daily|maint|weekly|conflict)-", p.name)]
        handnotes = []
        try:
            from memory_handnote import load_notes
            handnotes = load_notes()
        except Exception as e:
            log.warning("[memory_admin] 手记读取失败: %s", e)
        return {
            "stats": {
                "total": len(memories), "by_kind": by_kind,
                "archived": len(archive), "archive_hidden": archive_hidden, "backups": len(bfiles),
                "managed_backups": len(managed),
                "disputed": sum(1 for m in memories if m.get("disputed") is True),
                "superseded": sum(1 for m in memories if str(m.get("superseded_by") or "").strip()),
                "protected": sum(1 for m in memories if str(m.get("kind") or "") in ("shared", "fact", "milestone")
                                 or str(m.get("status") or "") == "pending"),
                "soft_cap": int(maint_cfg.get("soft_cap", 600) or 0),
                "daily_quota": int(auto_cfg.get("daily_node_quota", 0) or 0),
            },
            "config": {"maintenance": maint_cfg, "weekly": weekly_cfg, "handnote": hand_cfg,
                       "llm_maintain": llm_cfg, "auto_ingest": auto_cfg},
            "maintenance": {
                "last_maintenance_at": _fmt_ts(state.get("last_memory_maintenance_ts")),
                "last_weekly_compact_at": _fmt_ts(state.get("last_weekly_compact_ts")),
                "last_handnote_at": _fmt_ts(state.get("last_handnote_ts")),
                "last_llm_maintain_at": _fmt_ts(state.get("last_llm_maintain_ts")),
                "last_llm_full_maint_at": _fmt_ts(state.get("last_llm_full_maint_ts")),
                "state": state,
                "auto_ingest": {
                    "last_attempt_at": auto.get("last_attempt_at") or "",
                    "last_trigger": auto.get("last_trigger") or "",
                    "last_promoted": bool(auto.get("last_promoted")),
                    "last_error": auto.get("last_error") or "",
                    "last_stats": auto.get("last_stats") or {},
                },
            },
            "archive": archive[:300],
            "archive_total": len(archive),
            "handnotes": handnotes[-100:],
            "jobs": _recent_memory_jobs(12),
            "latest_backups": [p.name for p in bfiles[:8]],
        }
    except Exception as e:
        return {"error": str(e)}


def _habit_recent_records(record_path, limit=50):
    """读取默契固化记录 jsonl 的最近条目（坏行跳过，只读）。"""
    out = []
    try:
        p = Path(record_path)
        if not p.exists():
            return out
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()[-int(limit):]
        for ln in lines:
            ln = ln.strip()
            if not ln:
                continue
            try:
                rec = json.loads(ln)
                if isinstance(rec, dict):
                    out.append(rec)
            except Exception:
                continue
    except Exception as e:
        log.warning("[habits] 读取固化记录失败: %s", e)
    out.sort(key=lambda r: str(r.get("ts") or ""), reverse=True)
    return out


def _habits_view():
    """默契固化页数据：相处默契 / 默契候选 / 最近固化记录（只读）。"""
    try:
        data = mh.load_habits(HABITS_FILE)
        promoted = data.get(mh.SEC_BASE) or []
        candidates = data.get(mh.SEC_CAND) or []
        rec_path = mh.default_record_path(HABITS_FILE)
        records = _habit_recent_records(rec_path)
        return {
            "ok": True,
            "path": str(HABITS_FILE),
            "promoted": promoted,
            "candidates": candidates,
            "stats": {
                "promoted": sum(1 for x in promoted if not x.get("group")),
                "promoted_groups": sum(1 for x in promoted if x.get("group")),
                "candidates": len(candidates),
                "pending": sum(1 for x in candidates if x.get("pending")),
                "rejected": sum(1 for x in candidates if x.get("rejected")),
                "records": len(records),
            },
            "records": records,
            "record_path": str(rec_path),
        }
    except mh.HabitsError as e:
        return {"ok": False, "error_code": e.code, "error": e.message,
                "promoted": [], "candidates": [], "records": [],
                "stats": {"promoted": 0, "promoted_groups": 0, "candidates": 0,
                          "pending": 0, "rejected": 0, "records": 0}}
    except Exception as e:
        return {"ok": False, "error_code": "unexpected", "error": str(e),
                "promoted": [], "candidates": [], "records": [],
                "stats": {"promoted": 0, "promoted_groups": 0, "candidates": 0,
                          "pending": 0, "rejected": 0, "records": 0}}


def _habits_promote(body):
    """把一条默契候选固化为相处默契（写前备份 + 追加固化记录）。"""
    body = body if isinstance(body, dict) else {}
    match = str(body.get("match") or "").strip()
    reason = str(body.get("reason") or "")
    try:
        return mh.promote_candidate(HABITS_FILE, match, reason=reason)
    except Exception as e:
        return {"ok": False, "promoted": False, "status": "error",
                "error": str(e), "error_code": "unexpected"}


def _habits_reject(body):
    """把一条默契候选标记为继续观察（保留证据与候选行）。"""
    body = body if isinstance(body, dict) else {}
    match = str(body.get("match") or "").strip()
    reason = str(body.get("reason") or "")
    try:
        return mh.reject_candidate(HABITS_FILE, match, reason=reason)
    except Exception as e:
        return {"ok": False, "rejected": False, "status": "error",
                "error": str(e), "error_code": "unexpected"}


def _maint_records_view(limit=40):
    """模型维护审查记录（最新在前）；已审核 op 隐藏但留档，无未审核 op 的 run 也不展示。"""
    data = mmr.load_records(MAINT_RECORD_FILE)
    raw_runs = list(data.get("runs") or [])
    hidden_ops = 0
    visible = []
    for r in raw_runs:
        ops = [o for o in (r.get("ops") or []) if not o.get("reviewed")]
        hidden_ops += len(r.get("ops") or []) - len(ops)
        if ops:
            rr = copy.deepcopy(r)
            rr["ops"] = ops
            visible.append(rr)
    visible.reverse()
    return {"ok": data.get("_status") != "corrupt", "status": data.get("_status"),
            "path": str(MAINT_RECORD_FILE), "total": len(visible),
            "reviewed_hidden": hidden_ops, "runs": visible[:int(limit)]}


def _maint_ops_review(body):
    """批量/单条标记模型维护记录 op 为已审核（隐藏展示、记录留档）。"""
    body = body if isinstance(body, dict) else {}
    items = body.get("items")
    if items is None and body.get("run_id") and body.get("op_id"):
        items = [{"run_id": body.get("run_id"), "op_id": body.get("op_id")}]
    if not isinstance(items, list) or not items:
        return {"ok": False, "error": "缺少 items（run_id + op_id）"}
    if len(items) > 500:
        return {"ok": False, "error": "一次最多审核 500 条"}
    try:
        res = mmr.mark_reviewed(items, MAINT_RECORD_FILE, BACKUP_DIR, datetime.now())
    except Exception as e:
        return {"ok": False, "error": "审核失败: %s" % e}
    return res


def _habits_review(body):
    """批量/单条审核默契候选：归档移除并隐藏，保留归档库与固化记录。"""
    body = body if isinstance(body, dict) else {}
    matches = body.get("matches")
    if matches is None and body.get("match"):
        matches = [body.get("match")]
    if not isinstance(matches, list) or not matches:
        return {"ok": False, "error": "缺少 matches"}
    if len(matches) > 300:
        return {"ok": False, "error": "一次最多审核 300 条"}
    done, skipped, errors = [], [], []
    seen = set()
    now = datetime.now()
    for raw in matches:
        m = str(raw or "").strip()
        if not m or m in seen:
            continue
        seen.add(m)
        try:
            r = mh.archive_candidate(
                HABITS_FILE, m, reason="人工审核通过，隐藏留档", reason_code="reviewed",
                reason_detail="审核通过（留档，不再展示）", backup_dir=BACKUP_DIR, now=now)
        except Exception as e:
            errors.append({"match": m[:60], "error": str(e)})
            continue
        if r.get("ok") and r.get("archived"):
            done.append({"match": m[:80], "text": r.get("text") or ""})
        elif r.get("ok") and r.get("status") == "already_archived":
            skipped.append({"match": m[:80], "status": "already_archived"})
        else:
            errors.append({"match": m[:80], "error": r.get("error") or r.get("error_code") or "失败"})
    return {"ok": len(errors) == 0, "reviewed": len(done), "skipped": len(skipped),
            "done": done, "skipped_items": skipped, "errors": errors}


def _maint_run_status():
    with _FULL_RUN_LOCK:
        return {"ok": True, **copy.deepcopy(_FULL_RUN_STATE)}


def _maint_full_worker():
    res = None
    err = ""
    try:
        from memory_llm_maintain import run_maintenance, OUT_DIR_DEFAULT
        cfg = _load_json(BASE / "brain_config.json", {})
        llm_cfg = dict(((cfg.get("memory") or {}).get("llm_maintain") or {}))
        out_cfg = str(llm_cfg.get("out_dir") or "").strip()
        if out_cfg:
            op = Path(out_cfg)
            out_dir = op if op.is_absolute() else (ROOT / op)
        else:
            out_dir = OUT_DIR_DEFAULT
        res = run_maintenance(
            Path(NET_FILE), Path(HABITS_FILE), provider_name=str(llm_cfg.get("provider") or "main"),
            dry_run=False, out_dir=out_dir, now=datetime.now(),
            ledger_path=MAINT_LEDGER_FILE, record_path=MAINT_RECORD_FILE,
            trigger="manual_full", mode="full",
            log=lambda msg: log.info("[手动全量] %s", msg))
        # 同步 keeper 的调度时间戳：手动全量后不马上重复自动全量
        try:
            st = _load_json(MEM_DIR / "memory_state.json", {})
            now_ts = time.time()
            st["last_llm_maintain_ts"] = now_ts
            st["last_llm_full_maint_ts"] = now_ts
            _xio_atomic_write_json(MEM_DIR / "memory_state.json", st)
        except Exception as e:
            log.warning("[手动全量] 更新时间戳失败: %s", e)
    except Exception as e:
        err = "%s: %s" % (type(e).__name__, e)
        log.warning("[手动全量] 失败: %s", err, exc_info=True)
    counts = {}
    if isinstance(res, dict):
        mres = (res.get("applied") or {}).get("memory") or {}
        hres = (res.get("applied") or {}).get("habits") or {}
        counts = {"nodes": len(res.get("candidates") or []),
                  "merged": mres.get("merged", 0), "updated": mres.get("updated", 0),
                  "habits_added": hres.get("added", 0), "habits_promoted": hres.get("promoted", 0),
                  "habits_consolidated": hres.get("consolidated", 0), "errors": len(res.get("errors") or [])}
    with _FULL_RUN_LOCK:
        _FULL_RUN_STATE.update({
            "running": False,
            "finished_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "success": bool(res and res.get("applied") is not None and not err),
            "summary": str((res or {}).get("summary") or ""),
            "errors": list(((res or {}).get("errors") or []) + ([err] if err else []))[:20],
            "record_run_id": str((res or {}).get("record_run_id") or ""),
            "preview_md": str((res or {}).get("preview_md") or ""),
            "counts": counts,
        })


def _maint_run_full_start():
    with _FULL_RUN_LOCK:
        if _FULL_RUN_STATE.get("running"):
            return {"ok": True, "running": True, "already": True, **copy.deepcopy(_FULL_RUN_STATE)}
        _FULL_RUN_STATE.update({
            "running": True, "started_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "finished_at": "", "success": None, "summary": "", "errors": [],
            "record_run_id": "", "preview_md": "", "counts": {}, "mode": "full",
        })
        snap = copy.deepcopy(_FULL_RUN_STATE)
    threading.Thread(target=_maint_full_worker, daemon=True, name="maint-full-run").start()
    return {"ok": True, "running": True, **snap}


def _norm_service(s):
    return re.sub(r"[\s，。！？、,.!?：:；;“”\"'（）()《》<>·\-]+", "", str(s or "")).lower()


def _strip_tag(s):
    return re.sub(r"^\[[^\]]+\]\s*", "", str(s or "")).strip()


def _update_ledger_habit_anchor(old_text, new_text, now):
    """微调默契候选后同步台账里的 pattern 锚点（防下次维护拿旧文本另起一条）。"""
    try:
        if not MAINT_LEDGER_FILE.exists():
            return {"updated": 0}
        import memory_llm_maintain as mlm
        lg = json.loads(MAINT_LEDGER_FILE.read_text(encoding="utf-8"))
        old_norm = _norm_service(_strip_tag(old_text))
        new_clean = _strip_tag(new_text)
        new_norm = _norm_service(new_clean)
        if not old_norm:
            return {"updated": 0}
        old_canon = "habit:" + old_norm[:24]
        changed = 0
        stamp = now.strftime("%Y-%m-%d %H:%M:%S")
        for a in (lg.get("anchors") or []):
            if not isinstance(a, dict):
                continue
            atxt = _strip_tag(a.get("text") or "")
            if str(a.get("canon") or "") == old_canon or _norm_service(atxt) == old_norm:
                a["text"] = str(new_text)[:160]
                a["canon"] = "habit:" + new_norm[:24]
                a["updated_at"] = stamp
                changed += 1
        if changed:
            mlm._write_ledger(MAINT_LEDGER_FILE, lg, BACKUP_DIR, now)
        return {"updated": changed}
    except Exception as e:
        log.warning("[maint_edit] 更新台账锚点失败: %s", e)
        return {"updated": 0, "error": str(e)}


def _maint_op_edit(body):
    """微调一次已自动写入的合并/候选结果，并回写维护记录 + 真实数据 + 台账锚点。"""
    body = body if isinstance(body, dict) else {}
    run_id = str(body.get("run_id") or "").strip()
    op_id = str(body.get("op_id") or "").strip()
    new_text = str(body.get("text") or "").strip()
    if not run_id or not op_id:
        return {"ok": False, "error": "缺少 run_id / op_id"}
    if len(new_text) < 2:
        return {"ok": False, "error": "微调内容过短"}
    if len(new_text) > 1200:
        return {"ok": False, "error": "微调内容过长（>1200字）"}
    data = mmr.load_records(MAINT_RECORD_FILE)
    if data.get("_status") == "corrupt":
        return {"ok": False, "error": "维护记录文件损坏，无法读取"}
    run = mmr.find_run(data, run_id)
    if not run:
        return {"ok": False, "error": "找不到维护记录 run_id=%s" % run_id}
    op = mmr.find_op(run, op_id)
    if not op:
        return {"ok": False, "error": "找不到维护操作 op_id=%s" % op_id}
    kind = str(op.get("kind") or "")
    now = datetime.now()
    stamp = now.strftime("%Y-%m-%d %H:%M:%S")
    old_after = copy.deepcopy(op.get("after") or {})
    hist = list(op.get("edit_history") or [])
    if kind in ("memory_merge", "memory_update"):
        nid = str((op.get("target") or {}).get("node_id") or "")
        if not nid:
            return {"ok": False, "error": "维护记录缺少节点 id"}
        net = _load_json(NET_FILE, {"memories": []})
        memories = list(net.get("memories") or [])
        idx = next((i for i, m in enumerate(memories) if str(m.get("id") or "") == nid), -1)
        if idx < 0:
            return {"ok": False, "error": "主网已找不到节点 id=%s（可能被后续维护合并或归档）" % nid}
        old_note = str(memories[idx].get("note") or "")
        if old_note == new_text:
            return {"ok": False, "error": "内容没有变化"}
        ok, err = _validate_fieldset({"note": new_text}, "network", "maint_op_edit")
        if not ok:
            return {"ok": False, "error": err}
        _backup_files("维护记录微调")
        memories[idx]["note"] = new_text
        memories[idx]["updated_at"] = stamp
        net["memories"] = memories
        _xio_atomic_write_json(NET_FILE, net)
        if "auto_after" not in op:
            op["auto_after"] = copy.deepcopy(old_after)
        op["after"]["note"] = new_text
        hist.append({"at": stamp, "field": "note", "old": old_note, "new": new_text})
        op["edit_history"] = hist
        op["status"] = "edited"
        op["edited_at"] = stamp
        mmr.save_records(data, MAINT_RECORD_FILE, BACKUP_DIR, now)
        return {"ok": True, "kind": kind, "run_id": run_id, "op_id": op_id,
                "target": {"node_id": nid}, "after": op["after"],
                "edit_history": hist, "entry": memories[idx]}
    if kind in ("habit_add", "habit_promote", "habit_consolidate"):
        match = str((op.get("target") or {}).get("habit_line") or "")
        if not match:
            match = str(old_after.get("line") or "")
        if not match:
            return {"ok": False, "error": "维护记录缺少候选行定位"}
        old_text = str(old_after.get("text") or "")
        r = mh.edit_candidate(HABITS_FILE, match, new_text, reason="维护记录微调",
                              backup_dir=BACKUP_DIR, now=now)
        if not r.get("ok"):
            return {"ok": False, "error": r.get("error") or "微调默契候选失败",
                    "error_code": r.get("error_code") or ""}
        new_line = r.get("line") or ""
        new_body = r.get("text") or ""
        if r.get("status") == "unchanged" or new_body == old_text:
            return {"ok": False, "error": "内容没有变化"}
        if "auto_after" not in op:
            op["auto_after"] = copy.deepcopy(old_after)
        op.setdefault("target", {})
        op["target"]["habit_line"] = new_line
        op["target"]["habit_text"] = new_body
        op["after"]["text"] = new_body
        op["after"]["line"] = new_line
        hist.append({"at": stamp, "field": "text", "old": old_text, "new": new_body})
        op["edit_history"] = hist
        op["status"] = "edited"
        op["edited_at"] = stamp
        lg_res = _update_ledger_habit_anchor(old_text, new_body, now)
        mmr.save_records(data, MAINT_RECORD_FILE, BACKUP_DIR, now)
        return {"ok": True, "kind": kind, "run_id": run_id, "op_id": op_id,
                "target": op.get("target"), "after": op["after"],
                "edit_history": hist, "backup_path": r.get("backup_path") or "",
                "ledger": lg_res}
    return {"ok": False, "error": "该维护记录类型不支持微调: %s" % kind}


def _trace_node(nid):
    """节点 → 原始事件 → 原始聊天消息 溯源（主网/归档/合并节点通用；只读）。"""
    try:
        return mtrace.trace_node(
            str(nid or ""),
            net_path=NET_FILE,
            archive_path=MEM_DIR / "记忆网络-archive.json",
            mem_dir=MEM_DIR,
            pool_path=MEM_DIR / "原始事件.md",
            chat_dir=MEM_DIR.parent / "聊天记录",
        )
    except Exception as e:
        return {"node_id": str(nid or ""), "found": False, "found_in": "",
                "node": None, "merged_sources": [], "events": [],
                "unlinked_reason": "溯源读取失败: %s" % e,
                "summary": {"events": 0, "linked": 0, "messages": 0}}


def _archive_restore(cid):
    """把归档节点恢复到主网（写前备份；清除归档/取代元数据）。"""
    cid = str(cid or "").strip()
    if not cid:
        return {"error": "缺少 id"}
    arch_path = MEM_DIR / "记忆网络-archive.json"
    arch = _load_json(arch_path, {"archived": []})
    archived = list(arch.get("archived") or [])
    idx = next((i for i, m in enumerate(archived) if str(m.get("id") or "") == cid), -1)
    if idx < 0:
        return {"error": f"归档里没有 id={cid}"}
    net = _load_json(NET_FILE, {"memories": []})
    memories = list(net.get("memories") or [])
    if any(str(m.get("id") or "") == cid for m in memories):
        return {"error": f"主网已有 id={cid}，不能恢复重复"}
    item = dict(archived.pop(idx))
    for k in ("archive_reason", "archived_at", "archived_by", "archive_priority", "superseded_by",
              "reviewed", "reviewed_at", "reviewed_by"):
        item.pop(k, None)
    _backup_files("恢复归档")
    memories.append(item)
    net["memories"] = memories
    net["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    arch["archived"] = archived
    arch["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    _xio_atomic_write_json(NET_FILE, net)
    _xio_atomic_write_json(arch_path, arch)
    return {"ok": True, "id": cid, "title": item.get("title", ""), "net_left": len(memories)}


def _archive_review(body):
    """标记归档节点为已审核（不再在归档列表展示，仍保留在归档文件里留档）。"""
    body = body if isinstance(body, dict) else {}
    ids = body.get("ids")
    if ids is None and body.get("id"):
        ids = [body.get("id")]
    if not isinstance(ids, list) or not ids:
        return {"ok": False, "error": "缺少 ids"}
    if len(ids) > 500:
        return {"ok": False, "error": "一次最多审核 500 条"}
    want = []
    for x in ids:
        s = str(x or "").strip()
        if s and s not in want:
            want.append(s)
    arch_path = MEM_DIR / "记忆网络-archive.json"
    arch = _load_json(arch_path, {"archived": []})
    archived = list(arch.get("archived") or [])
    now_s = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    done, skipped = [], []
    for cid in want:
        item = next((m for m in archived if isinstance(m, dict) and str(m.get("id") or "") == cid), None)
        if item is None:
            skipped.append({"id": cid, "reason": "not_found"})
            continue
        if item.get("reviewed"):
            skipped.append({"id": cid, "reason": "already_reviewed"})
            continue
        item["reviewed"] = True
        item["reviewed_at"] = now_s
        item["reviewed_by"] = "viz_review"
        done.append(cid)
    if done:
        _backup_files("归档审核")
        arch["archived"] = archived
        arch["updated_at"] = now_s
        _xio_atomic_write_json(arch_path, arch)
    remaining = sum(1 for m in archived if isinstance(m, dict) and not m.get("reviewed"))
    return {"ok": True, "reviewed": len(done), "reviewed_ids": done,
            "skipped": skipped, "remaining": remaining}


def _state():
    try:
        if STATE_FILE.exists():
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        return {}
    except Exception as e:
        return {"error": str(e)}








def _check():
    try:
        out = subprocess.run(
            [sys.executable, str(CHECK_SCRIPT), str(NET_FILE)],
            capture_output=True, text=True, encoding="utf-8",
            cwd=str(BASE), timeout=15)
        lines = (out.stdout or "").strip().splitlines()
        issues = []
        for line in lines:
            line = line.strip()
            if not line:
                continue
            if "✅" in line or line.startswith("共"):
                continue
            # 格式: (id, 描述) 或 id: 描述
            if line.startswith("("):
                try:
                    mid, msg = line[1:].split(")", 1)
                    issues.append({"id": mid.strip(), "msg": msg.strip()})
                except Exception:
                    issues.append({"id": "?", "msg": line})
            elif ":" in line:
                mid, msg = line.split(":", 1)
                issues.append({"id": mid.strip(), "msg": msg.strip()})
            else:
                issues.append({"id": "?", "msg": line})
        return {"issues": issues, "raw": out.stdout}
    except Exception as e:
        return {"error": str(e)}


def _dev_test_scene_text():
    try:
        return DEV_TEST_SCENE.read_text(encoding="utf-8")
    except Exception:
        return (
            "# 开发者实测 · 线上开场\n"
            "@mode:online\n@hist:0\n@cross:0\n@preplot:0\n"
            "@clock:2026-12-08 14:37\n@clock-step:3\n"
            "@set:位置=教室\n@set:正在做=上课，土壤学\n@set:心情=松快\n\n"
            "打趣|我下午在上自习 可以悄悄摸鱼 你呢\n"
        )


def _dev_public(sid, s):
    return {"ok": True, "session_id": sid, "status": s.get("status"),
            "dry": bool(s.get("dry")), "scene": s.get("scene"),
            "record": s.get("record") or "", "error": s.get("error") or "",
            "provider": s.get("provider") or "", "thinking": s.get("thinking"),
            "transcript": list(s.get("transcript") or []),
            "logs": list(s.get("logs") or [])[-8:]}


def _dev_reader(sid, proc):
    """把子进程 stdout 里的 JSON 事件搬进会话；非 JSON 行只留最近几条做报错线索。"""
    try:
        for raw in proc.stdout:
            line = raw.rstrip("\r\n")
            if not line:
                continue
            try:
                evt = json.loads(line)
            except Exception:
                if any(x in line for x in ("[WARNING]", "[ERROR]", "Traceback", "ERROR:")):
                    with DEV_TEST_LOCK:
                        s = DEV_TEST_SESSIONS.get(sid)
                        if not s:
                            break
                        s["logs"].append(line[:300])
                        s["logs"] = s["logs"][-12:]
                continue
            if not isinstance(evt, dict):
                continue
            with DEV_TEST_LOCK:
                s = DEV_TEST_SESSIONS.get(sid)
                if not s:
                    break
                typ = str(evt.get("type") or "")
                if typ == "ready":
                    s["status"] = "ready"
                    s["provider"] = str(evt.get("provider") or "")
                    s["thinking"] = evt.get("thinking")
                    s["dry"] = bool(evt.get("dry"))
                elif typ == "turn":
                    s["status"] = "running"
                    s["transcript"].append({"role": "him", "text": str(evt.get("q") or ""),
                                            "i": evt.get("i")})
                    s["transcript"].append({"role": "her",
                                            "text": "\n".join(str(x) for x in (evt.get("her") or [])),
                                            "raw": str(evt.get("raw") or ""),
                                            "i": evt.get("i")})
                elif typ == "need_input":
                    s["status"] = "waiting"
                elif typ == "done":
                    s["status"] = "done"
                    s["record"] = str(evt.get("record") or "")
                elif typ == "error":
                    s["status"] = "error"
                    s["error"] = str(evt.get("error") or evt.get("message") or "子进程报错")
    except Exception as e:
        with DEV_TEST_LOCK:
            s = DEV_TEST_SESSIONS.get(sid)
            if s:
                s["status"] = "error"
                s["error"] = "%s: %s" % (type(e).__name__, e)
    finally:
        try:
            rc = proc.wait(timeout=10)
        except Exception:
            rc = None
        with DEV_TEST_LOCK:
            s = DEV_TEST_SESSIONS.get(sid)
            if s:
                if s.get("status") not in ("done", "stopped", "error"):
                    s["status"] = "done" if rc == 0 else "error"
                if rc not in (None, 0) and not s.get("error"):
                    s["error"] = "子进程退出码 %s" % rc
                s["returncode"] = rc
                _tmp = s.get("tmpdir")
            else:
                _tmp = None
        if _tmp:
            shutil.rmtree(_tmp, ignore_errors=True)


def _dev_gc():
    """清掉一小时前已结束的会话；还跑着的超过两小时就收掉，避免残留。"""
    now = time.time()
    drop, stop = [], []
    with DEV_TEST_LOCK:
        for sid, s in list(DEV_TEST_SESSIONS.items()):
            age = now - float(s.get("created") or now)
            if s.get("status") in ("done", "error", "stopped") and age > 3600:
                drop.append(sid)
            elif s.get("status") not in ("done", "error", "stopped") and age > 7200:
                stop.append(sid)
        dropped = []
        for sid in drop:
            s = DEV_TEST_SESSIONS.pop(sid, None)
            if s:
                dropped.append(s.get("tmpdir"))
    for tmpdir in dropped:
        if tmpdir:
            shutil.rmtree(tmpdir, ignore_errors=True)
    for sid in stop:
        _dev_stop({"session_id": sid})


def _dev_start(body):
    scene_text = str(body.get("scene_text") or "").strip()
    if not scene_text:
        return {"error": "场景为空：至少放控制行 + 一句开场"}
    if len(scene_text) > 200000:
        return {"error": "场景太长（超过 200000 字符）"}
    _dev_gc()
    tmpdir = Path(tempfile.mkdtemp(prefix="devtest_"))
    scene_path = tmpdir / "scene.txt"
    scene_path.write_text(scene_text, encoding="utf-8", newline="\n")
    dry = bool(body.get("dry"))
    mode = str(body.get("mode") or "").strip()
    cmd = [sys.executable, "-u", str(DEV_TEST_SCRIPT), str(scene_path), "--web-json"]
    if dry:
        cmd.append("--dry")
    if mode in ("online", "sim_face", "sim_phone"):
        cmd.extend(["--mode", mode])
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    try:
        proc = subprocess.Popen(
            cmd, cwd=str(BASE), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
            bufsize=1, env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception as e:
        shutil.rmtree(tmpdir, ignore_errors=True)
        return {"error": "启动实测子进程失败：%s: %s" % (type(e).__name__, e)}
    sid = uuid.uuid4().hex[:12]
    with DEV_TEST_LOCK:
        DEV_TEST_SESSIONS[sid] = {
            "proc": proc, "scene_path": scene_path, "tmpdir": tmpdir,
            "scene": scene_path.name, "dry": dry, "status": "starting",
            "transcript": [], "logs": [], "record": "", "error": "",
            "provider": "", "thinking": None, "created": time.time(),
            "last_active": time.time()}
    threading.Thread(target=_dev_reader, args=(sid, proc), daemon=True).start()
    return {"ok": True, "session_id": sid, "dry": dry,
            "note": "已启动；等 ready/waiting 后即可逐句发送"}


def _dev_send(body):
    sid = str(body.get("session_id") or "")
    text = str(body.get("text") or "").strip()
    if not sid:
        return {"error": "缺 session_id"}
    if not text:
        return {"error": "空行不发送"}
    with DEV_TEST_LOCK:
        s = DEV_TEST_SESSIONS.get(sid)
        if not s:
            return {"error": "会话不存在或已清理"}
        if s.get("status") not in ("waiting", "ready"):
            return {"error": "她还没回完，当前状态=%s" % s.get("status")}
        proc = s.get("proc")
    try:
        proc.stdin.write(json.dumps({"text": text}, ensure_ascii=False) + "\n")
        proc.stdin.flush()
    except Exception as e:
        return {"error": "写入子进程失败：%s: %s" % (type(e).__name__, e)}
    with DEV_TEST_LOCK:
        s = DEV_TEST_SESSIONS.get(sid)
        if s:
            s["status"] = "running"
            s["last_active"] = time.time()
    return {"ok": True}


def _dev_stop(body):
    sid = str(body.get("session_id") or "")
    if not sid:
        return {"error": "缺 session_id"}
    with DEV_TEST_LOCK:
        s = DEV_TEST_SESSIONS.get(sid)
        if not s:
            return {"error": "会话不存在或已清理"}
        proc = s.get("proc")
        if s.get("status") in ("done", "error", "stopped"):
            return {"ok": True, "status": s.get("status")}
        s["status"] = "stopping"
    try:
        proc.stdin.write(json.dumps({"text": "/end", "end": True}, ensure_ascii=False) + "\n")
        proc.stdin.flush()
    except Exception:
        try:
            proc.terminate()
        except Exception:
            pass
    return {"ok": True, "status": "stopping"}


def _dev_status(body):
    sid = str(body.get("id") or "")
    with DEV_TEST_LOCK:
        s = DEV_TEST_SESSIONS.get(sid)
        if not s:
            return {"error": "会话不存在或已清理"}
        return _dev_public(sid, s)


def _dev_scene():
    return {"ok": True, "scene": _dev_test_scene_text(), "name": DEV_TEST_SCENE.name}


def _dev_records():
    """最近 10 份实测记录（只列，不读正文）。"""
    try:
        root = ROOT / "工程文档"
        files = sorted(root.glob("对话实测-*/*.txt"),
                       key=lambda p: p.stat().st_mtime, reverse=True)[:10]
        return {"ok": True, "records": [
            {"name": p.name, "path": str(p), "mtime": datetime.fromtimestamp(
                p.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")} for p in files]}
    except Exception as e:
        return {"error": str(e)}


def _anchor_backup(path):
    """动手前的后手：memories/备份/<原文件名>.bak_<ts>_anchor"""
    try:
        if not path.exists():
            return None
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        bk = BACKUP_DIR / ("%s.bak_%s_anchor" % (path.name, ts))
        bk.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
        return str(bk)
    except Exception:
        return None


def _anchor_audit():
    """锚点体检：直接调 timeliness.audit_anchor()，与 `python -m timeliness --audit` 同一份。"""
    try:
        return tl.audit_anchor()
    except Exception as e:
        return {"error": "%s: %s" % (type(e).__name__, e)}


def _anchor_apply(body):
    """锚点体检页的四个处置动作。每个都先留后手，再原子写。

    - write_file  以台账为准：全量回写锚点文件（sync_anchor_file apply=True）
    - drop_ledger 以文件为准：删掉该槽在台账里的行（下次有新的 chain.state 才会再出现）
    - retire      退役槽：不再回写，别名保留（防止 bootstrap 再建出第二个槽）
    - merge_alias 合并同槽：把 b 的别名并进 a，b 标 retired
    """
    op = str(body.get("op") or "")
    try:
        reg = tl.load_registry()
        led = tl.load_ledger(tl.LEDGER_PATH)
        if op == "write_file":
            r = tl.sync_anchor_file(ledger=led, registry=reg, apply=True)
            if r.get("errors"):
                return {"error": "；".join(r["errors"])}
            return {"ok": True, "written": r.get("written", 0),
                    "msg": "已回写 %d 行%s" % (r.get("written", 0),
                                            "" if not r.get("skipped") else "（跳过 %d 条）" % len(r["skipped"])),
                    "planned": r.get("planned"), "skipped": r.get("skipped")}

        aid = str(body.get("id") or "")
        asp = next((a for a in (reg.get("aspects") or []) if str(a.get("id")) == aid), None)
        if op in ("drop_ledger", "retire") and asp is None:
            return {"error": "注册表里没有槽 %s" % aid}
        if op == "drop_ledger":
            removed = 0
            for k, row in list((led.get("durable") or {}).items()):
                if isinstance(row, dict) and str(row.get("aspect_id")) == aid:
                    del led["durable"][k]
                    removed += 1
            if not removed:
                return {"error": "台账里没有 %s 的行（这个槽还是空转的）" % aid}
            _anchor_backup(tl.LEDGER_PATH)
            tl._atomic_write_json(tl.LEDGER_PATH, led)
            return {"ok": True, "msg": "从台账删掉 %d 行；下次入网若又出现 chain.state 会重新写入" % removed}
        if op == "retire":
            if not asp.get("anchor_slot"):
                return {"error": "只有锚点槽能退役"}
            asp["retired"] = True
            _anchor_backup(tl.REGISTRY_PATH)
            tl._atomic_write_json(tl.REGISTRY_PATH, reg)
            return {"ok": True, "msg": "槽 %s 已退役（不再回写，别名保留防重建）" % aid}
        if op == "merge_alias":
            a, b = str(body.get("a") or ""), str(body.get("b") or "")
            keep = next((x for x in (reg.get("aspects") or []) if str(x.get("id")) == a), None)
            drop = next((x for x in (reg.get("aspects") or []) if str(x.get("id")) == b), None)
            if keep is None or drop is None:
                return {"error": "槽不存在：%s / %s" % (a, b)}
            got = 0
            for al in (drop.get("aliases") or []):
                if al not in keep.setdefault("aliases", []):
                    keep["aliases"].append(al)
                    got += 1
            if keep.get("anchor_line") is None and drop.get("anchor_line"):
                keep["anchor_line"] = drop["anchor_line"]
            drop["retired"] = True
            drop["merged_into"] = a
            _anchor_backup(tl.REGISTRY_PATH)
            tl._atomic_write_json(tl.REGISTRY_PATH, reg)
            return {"ok": True, "msg": "并入 %d 个别名到 %s，%s 已退役" % (got, a, b)}
        return {"error": "未知 op: %s" % op}
    except Exception as e:
        return {"error": "%s: %s" % (type(e).__name__, e)}


def _load_json(path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default
















def _entry_edit(cid, fields, *, dry_run=False):
    """编辑【主库】条目（网络图节点直接改）。

    与 /api/apply 重流水线的区别：单条改、只备份+原子写，不跑体检/回归
    （那套在精修对话「确认执行」里走）；改完 memory_network 热重载即生效。
    status 传空串/None = 清除该字段（约定已完结时用）。
    dry_run=True 只返回 before/after/changed，不备份不写盘。"""
    if not isinstance(fields, dict):
        return {"error": "fields 必须是对象"}
    fields = dict(fields)
    drop_fields = {k for k in ("status", "valid_from", "valid_to", "dispute_reason",
                               "as_of", "expire_at", "due", "event_key")
                   if k in fields and fields[k] in ("", None)}
    for k in drop_fields:
        fields.pop(k, None)
    ok, err = _validate_fieldset(fields, "network", "entry_edit")
    if not ok:
        return {"error": err}
    net = _load_json(NET_FILE, {"memories": []})
    memories = list(net.get("memories") or [])
    idx = next((i for i, m in enumerate(memories) if m.get("id") == cid), -1)
    if idx < 0:
        return {"error": f"主库没有 id={cid}"}
    before = copy.deepcopy(memories[idx])
    changed = []
    for k, v in fields.items():
        if k == "id":
            continue
        if k == "disputed" and v is False and memories[idx].get("disputed") is not True:
            continue
        if memories[idx].get(k) != v:
            memories[idx][k] = v
            changed.append(k)
    for k in sorted(drop_fields):
        if k in memories[idx]:
            del memories[idx][k]
            changed.append(f"{k}(清除)")
    if dry_run:
        return {"ok": True, "dry_run": True, "id": cid, "changed": changed,
                "before": before, "entry": memories[idx]}
    backup_paths = _backup_files("viz编辑")
    net["memories"] = memories
    _xio_atomic_write_json(NET_FILE, net)
    return {"ok": True, "id": cid, "changed": changed, "entry": memories[idx],
            "before": before, "dry_run": False, "backup": backup_paths}


def _agent_authorized(headers):
    """外部 agent 接口鉴权：未设置 AC_VIZ_AGENT_TOKEN 时仅本机可用（服务只绑 127.0.0.1）。"""
    if not AGENT_TOKEN:
        return True
    tok = str((headers or {}).get("X-Agent-Token") or "").strip()
    if not tok:
        auth = str((headers or {}).get("Authorization") or "")
        if auth.lower().startswith("bearer "):
            tok = auth[7:].strip()
    return bool(tok) and tok == AGENT_TOKEN


def _agent_memory_view(qs):
    """GET /api/agent/memory：给外部 agent 读取主网记忆条目（只读）。
    qs 为 parse_qs 结果（值为 list）。支持 id/q/kind/who/status/origin/tag/limit/offset/fields。"""
    def _first(k, default=""):
        v = (qs or {}).get(k)
        if isinstance(v, (list, tuple)):
            return str(v[0]) if v else default
        return str(v) if v is not None else default
    try:
        net = _load_json(NET_FILE, {"memories": []})
        rows = [copy.deepcopy(m) for m in (net.get("memories") or []) if isinstance(m, dict)]
        total_all = len(rows)
        mid = _first("id").strip()
        if mid:
            rows = [m for m in rows if str(m.get("id") or "") == mid]
        for k in ("kind", "who", "status", "origin"):
            val = _first(k).strip()
            if val:
                rows = [m for m in rows if str(m.get(k) or "") == val]
        tag = _first("tag").strip()
        if tag:
            rows = [m for m in rows if tag in (m.get("tags") or [])]
        q = _first("q").strip().lower()
        if q:
            def _blob(m):
                return " ".join([str(m.get("id") or ""), str(m.get("title") or ""),
                                 str(m.get("note") or ""), " ".join(map(str, m.get("keys") or [])),
                                 " ".join(map(str, m.get("tags") or []))]).lower()
            rows = [m for m in rows if q in _blob(m)]
        total = len(rows)
        try:
            limit = int(_first("limit", "50") or 50)
        except Exception:
            limit = 50
        limit = max(1, min(500, limit))
        try:
            offset = int(_first("offset", "0") or 0)
        except Exception:
            offset = 0
        offset = max(0, offset)
        page = rows[offset:offset + limit]
        fields = [x.strip() for x in _first("fields").split(",") if x.strip()]
        if fields:
            page = [{k: m.get(k) for k in fields if k in m} for m in page]
        return {"ok": True, "total_all": total_all, "total": total, "count": len(page),
                "offset": offset, "limit": limit,
                "editable_fields": sorted(_ALLOWED_FIELDS), "entries": page}
    except Exception as e:
        return {"ok": False, "error": f"读取记忆条目失败: {e}", "entries": []}


def _agent_memory_update(body):
    """POST /api/agent/memory：给外部 agent 精修主网单条记忆（备份 + 原子写 + 精修留档）。
    body: {"id": "...", "fields": {...}, "reason": "可选", "dry_run": false}"""
    if not isinstance(body, dict):
        return {"ok": False, "error": "请求体必须是 JSON 对象"}
    cid = str(body.get("id") or "").strip()
    if not cid:
        return {"ok": False, "error": "缺少 id"}
    fields = body.get("fields")
    if not isinstance(fields, dict) or not fields:
        return {"ok": False, "error": "fields 必须是非空对象"}
    dry = bool(body.get("dry_run", False))
    reason = str(body.get("reason") or "").strip()[:500]
    r = _entry_edit(cid, fields, dry_run=dry)
    if r.get("error") or not r.get("ok"):
        return {"ok": False, "id": cid, "error": r.get("error") or "编辑失败"}
    if not dry and r.get("changed"):
        rec = {"ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
               "source": "external_agent", "id": cid, "changed": r.get("changed"),
               "fields": fields, "reason": reason, "before": r.get("before"),
               "after": r.get("entry"), "backup": r.get("backup") or {}}
        try:
            AGENT_EDIT_LOG.parent.mkdir(parents=True, exist_ok=True)
            with open(AGENT_EDIT_LOG, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception as e:
            r["audit_error"] = str(e)
    r["reason"] = reason
    r["audit_log"] = str(AGENT_EDIT_LOG)
    return r


def _agent_append_audit(rec):
    """追加外部 agent 精修记录；失败只返回错误字符串，不影响已完成的写盘。"""
    try:
        AGENT_EDIT_LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(AGENT_EDIT_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return ""
    except Exception as e:
        return str(e)


def _agent_memory_archive_view(qs):
    """GET /api/agent/memory/archived：查看 归档库 与 已丢弃 清单（只读）。"""
    def _first(k, default=""):
        v = (qs or {}).get(k)
        if isinstance(v, (list, tuple)):
            return str(v[0]) if v else default
        return str(v) if v is not None else default
    try:
        arch = _load_json(MEM_DIR / "记忆网络-archive.json", {"archived": []})
        disc = _load_json(DISCARD_FILE, {"discarded": []})
        rows_a = [copy.deepcopy(m) for m in (arch.get("archived") or []) if isinstance(m, dict)]
        rows_d = [copy.deepcopy(m) for m in (disc.get("discarded") or []) if isinstance(m, dict)]
        mid = _first("id").strip()
        if mid:
            rows_a = [m for m in rows_a if str(m.get("id") or "") == mid]
            rows_d = [m for m in rows_d if str(m.get("id") or "") == mid]
        try:
            limit = max(1, min(500, int(_first("limit", "100") or 100)))
        except Exception:
            limit = 100
        try:
            offset = max(0, int(_first("offset", "0") or 0))
        except Exception:
            offset = 0
        fields = [x.strip() for x in _first("fields").split(",") if x.strip()]
        def _page(rows):
            page = rows[offset:offset + limit]
            if fields:
                return [{k: m.get(k) for k in fields if k in m} for m in page]
            return page
        return {"ok": True, "counts": {"archived": len(rows_a), "discarded": len(rows_d)},
                "total": len(rows_a) + len(rows_d), "limit": limit, "offset": offset,
                "archived": _page(rows_a), "discarded": _page(rows_d)}
    except Exception as e:
        return {"ok": False, "error": f"读取归档失败: {e}", "archived": [], "discarded": []}


def _agent_memory_merge(body):
    """POST /api/agent/memory/merge：合并节点（keep 保留并改字段，absorb 归档到已丢弃）。
    body: {"keep":"...", "absorb":["..."], "fields":{...}, "reason":"...", "dry_run":false}
    写入走 _apply_ops 流水线（备份→原子写→体检→探针），并追加精修记录。"""
    if not isinstance(body, dict):
        return {"ok": False, "error": "请求体必须是 JSON 对象"}
    keep = str(body.get("keep") or "").strip()
    if not keep:
        return {"ok": False, "error": "缺少 keep"}
    abl = body.get("absorb")
    if not isinstance(abl, list) or not abl:
        return {"ok": False, "error": "absorb 必须是非空数组"}
    absorb = []
    for x in abl:
        s = str(x or "").strip()
        if not s:
            return {"ok": False, "error": "absorb 含空 id"}
        if s == keep:
            return {"ok": False, "error": f"keep 与 absorb 重叠（{keep}）"}
        if s not in absorb:
            absorb.append(s)
    fields = body.get("fields") or {}
    if not isinstance(fields, dict):
        return {"ok": False, "error": "fields 必须是对象"}
    dry = bool(body.get("dry_run", False))
    reason = str(body.get("reason") or "").strip()[:500]
    net = _load_json(NET_FILE, {"memories": []})
    rows = [m for m in (net.get("memories") or []) if isinstance(m, dict)]
    by_id = {str(m.get("id") or ""): m for m in rows}
    if keep not in by_id:
        return {"ok": False, "error": f"主库没有 keep={keep}"}
    missing = [a for a in absorb if a not in by_id]
    if missing:
        return {"ok": False, "error": f"主库没有 absorb={missing}"}
    if fields:
        ok, err = _validate_fieldset(fields, "network", "agent_merge")
        if not ok:
            return {"ok": False, "error": err}
    before = copy.deepcopy(by_id[keep])
    new_entry = copy.deepcopy(before)
    changed = []
    for k, v in fields.items():
        if k == "id":
            continue
        if new_entry.get(k) != v:
            new_entry[k] = v
            changed.append(k)
    absorbed = [{"id": a, "title": by_id[a].get("title") or ""} for a in absorb]
    if dry:
        return {"ok": True, "dry_run": True, "keep": keep, "absorb": absorb,
                "changed": changed, "before": before, "entry": new_entry, "absorbed": absorbed,
                "reason": reason}
    r = _apply_ops({"ops": [{"op": "merge", "keep": keep, "absorb": absorb,
                             "fields": fields, "why": reason}],
                    "label": "agent合并", "source": "external_agent"})
    if "error" in r:
        return {"ok": False, "error": r["error"], "keep": keep, "absorb": absorb}
    rec = {"ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "source": "external_agent",
           "action": "merge", "keep": keep, "absorb": absorb, "fields": fields,
           "reason": reason, "before": before, "diff": r.get("diff"),
           "backup": r.get("backup") or {}, "check_ok": bool((r.get("check") or {}).get("ok"))}
    audit_err = _agent_append_audit(rec)
    out = {"ok": bool(r.get("ok")), "applied": True, "dry_run": False, "keep": keep,
           "absorb": absorb, "changed": changed, "diff": r.get("diff"), "check": r.get("check"),
           "probes": r.get("probes"), "backup": r.get("backup"), "counts": r.get("counts"),
           "note": r.get("note"), "reason": reason, "audit_log": str(AGENT_EDIT_LOG)}
    if audit_err:
        out["audit_error"] = audit_err
    return out


def _agent_memory_delete(body):
    """POST /api/agent/memory/delete：删除节点（不物理删，归档到 记忆网络_已丢弃.json）。
    body: {"id":"..."} 或 {"ids":["..."], ...}; 可选 reason / dry_run。"""
    if not isinstance(body, dict):
        return {"ok": False, "error": "请求体必须是 JSON 对象"}
    ids0 = body.get("ids")
    if ids0 is None and body.get("id"):
        ids0 = [body.get("id")]
    if not isinstance(ids0, list) or not ids0:
        return {"ok": False, "error": "缺少 id 或 ids"}
    ids = []
    for x in ids0:
        s = str(x or "").strip()
        if not s:
            return {"ok": False, "error": "ids 含空 id"}
        if s not in ids:
            ids.append(s)
    if len(ids) > 100:
        return {"ok": False, "error": "一次最多删除 100 条"}
    dry = bool(body.get("dry_run", False))
    reason = str(body.get("reason") or "").strip()[:500]
    net = _load_json(NET_FILE, {"memories": []})
    by_id = {str(m.get("id") or ""): m for m in (net.get("memories") or []) if isinstance(m, dict)}
    missing = [i for i in ids if i not in by_id]
    if missing:
        return {"ok": False, "error": f"主库没有 id={missing}"}
    entries = [{"id": i, "title": by_id[i].get("title") or ""} for i in ids]
    if dry:
        return {"ok": True, "dry_run": True, "ids": ids, "entries": entries,
                "reason": reason}
    ops = [{"op": "drop", "id": i, "why": reason or "agent 删除"} for i in ids]
    r = _apply_ops({"ops": ops, "label": "agent删除", "source": "external_agent"})
    if "error" in r:
        return {"ok": False, "error": r["error"], "ids": ids}
    rec = {"ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "source": "external_agent",
           "action": "delete", "ids": ids, "entries": entries, "reason": reason,
           "diff": r.get("diff"), "backup": r.get("backup") or {},
           "check_ok": bool((r.get("check") or {}).get("ok"))}
    audit_err = _agent_append_audit(rec)
    out = {"ok": bool(r.get("ok")), "applied": True, "dry_run": False, "ids": ids,
           "entries": entries, "diff": r.get("diff"), "check": r.get("check"),
           "probes": r.get("probes"), "backup": r.get("backup"), "counts": r.get("counts"),
           "note": r.get("note"), "reason": reason, "audit_log": str(AGENT_EDIT_LOG)}
    if audit_err:
        out["audit_error"] = audit_err
    return out


def _agent_memory_restore(body):
    """POST /api/agent/memory/restore：把 记忆网络-archive.json 里的归档节点恢复到主网。
    body: {"id":"...", "dry_run":false}；已丢弃清单的恢复请用 rollback。"""
    if not isinstance(body, dict):
        return {"ok": False, "error": "请求体必须是 JSON 对象"}
    cid = str(body.get("id") or "").strip()
    if not cid:
        return {"ok": False, "error": "缺少 id"}
    dry = bool(body.get("dry_run", False))
    reason = str(body.get("reason") or "").strip()[:500]
    arch = _load_json(MEM_DIR / "记忆网络-archive.json", {"archived": []})
    item = next((m for m in (arch.get("archived") or []) if isinstance(m, dict)
                 and str(m.get("id") or "") == cid), None)
    if item is None:
        disc = _load_json(DISCARD_FILE, {"discarded": []})
        in_disc = any(isinstance(m, dict) and str(m.get("id") or "") == cid for m in (disc.get("discarded") or []))
        hint = "（该 id 在已丢弃清单里，请用 rollback 恢复上次备份）" if in_disc else ""
        return {"ok": False, "error": f"归档库没有 id={cid}{hint}"}
    if dry:
        return {"ok": True, "dry_run": True, "id": cid, "from": "archive",
                "entry": copy.deepcopy(item), "reason": reason}
    r = _archive_restore(cid)
    if r.get("error"):
        return {"ok": False, "error": r["error"]}
    rec = {"ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "source": "external_agent",
           "action": "restore", "id": cid, "reason": reason}
    audit_err = _agent_append_audit(rec)
    out = {"ok": True, "applied": True, "dry_run": False, "from": "archive",
           "id": cid, "title": r.get("title", ""), "net_left": r.get("net_left"),
           "reason": reason, "audit_log": str(AGENT_EDIT_LOG)}
    if audit_err:
        out["audit_error"] = audit_err
    return out


def _agent_memory_rollback(body):
    """POST /api/agent/memory/rollback：回滚到上次备份（或备份目录内的指定备份文件名）。
    body: {"backup":"可选 记忆网络.json.bak_...", "reason":"..."}"""
    if not isinstance(body, dict):
        return {"ok": False, "error": "请求体必须是 JSON 对象"}
    backup = str(body.get("backup") or "").strip()
    if backup:
        p = Path(backup)
        if p.is_absolute() or ".." in p.parts:
            return {"ok": False, "error": "backup 只接受备份目录内的文件名"}
        if not (BACKUP_DIR / p.name).exists():
            return {"ok": False, "error": f"备份不存在: {backup}"}
        backup = p.name
    reason = str(body.get("reason") or "").strip()[:500]
    r = _rollback(backup)
    if r.get("error"):
        return {"ok": False, "error": r["error"]}
    rec = {"ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "source": "external_agent",
           "action": "rollback", "backup": backup, "restored_to": r.get("restored_to"),
           "restored": r.get("restored"), "reason": reason}
    audit_err = _agent_append_audit(rec)
    out = {"ok": True, **r, "reason": reason, "audit_log": str(AGENT_EDIT_LOG)}
    if audit_err:
        out["audit_error"] = audit_err
    return out


def _entry_delete(cid, reason=""):
    """删除【主库】条目：归档到 记忆网络_已丢弃.json（不物理删除），可回滚。

    备份 net+discard → 从 memories 移除 → 带原因/时间/source=viz 入 discarded。"""
    net = _load_json(NET_FILE, {"memories": []})
    memories = list(net.get("memories") or [])
    idx = next((i for i, m in enumerate(memories) if m.get("id") == cid), -1)
    if idx < 0:
        return {"error": f"主库没有 id={cid}"}
    item = memories.pop(idx)
    disc = _load_json(DISCARD_FILE, {"discarded": []})
    discarded = list(disc.get("discarded") or [])
    _archive(discarded, item, str(reason or ""), source="viz节点删除")
    _backup_files("viz删除")
    net["memories"] = memories
    _xio_atomic_write_json(NET_FILE, net)
    disc["discarded"] = discarded
    _xio_atomic_write_json(DISCARD_FILE, disc)
    return {"ok": True, "id": cid, "title": item.get("title", ""),
            "net_left": len(memories)}


# ================= 对话式精修面板（consult / apply / rollback） =================

_ALLOWED_FIELDS = {"title", "note", "keys", "tags", "who", "type", "kind", "mood", "status",
                   "valid_from", "valid_to", "disputed", "dispute_reason",
                   "as_of", "expire_at", "due", "event_key"}


def _call_api_usage(provider, messages, temperature, max_tokens):
    """同 brain.call_api 语义，但额外返回 usage（输入/输出 token）。"""
    base = provider["base_url"].rstrip("/")
    api_key = resolve_api_key(provider)
    headers = {"Content-Type": "application/json",
               "Authorization": f"Bearer {api_key}"}
    model = provider.get("model") or "deepseek-chat"
    payload = {"model": model, "messages": messages,
               "temperature": temperature, "max_tokens": max_tokens,
               "stream": False}
    if provider.get("json_mode"):
        payload["response_format"] = {"type": "json_object"}
    last_err = None
    for attempt in range(3):
        body = dict(payload)
        if attempt > 0 and provider.get("json_mode"):
            body.pop("response_format", None)
        to = (60, 90, 150)[min(attempt, 2)]
        req = urllib.request.Request(
            url=f"{base}/chat/completions",
            data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=to) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            content = data["choices"][0]["message"]["content"].strip()
            if not content:
                raise RuntimeError("空回复")
            usage = data.get("usage") or {}
            return content, usage
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="ignore")[:300]
            if e.code < 500 and e.code != 429:
                raise RuntimeError(f"HTTP {e.code}: {err_body}")
            last_err = f"HTTP {e.code}: {err_body}"
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            last_err = str(e)
    raise RuntimeError(f"LLM 调用失败（重试3次）: {last_err}")


def _est_cost(usage, provider):
    """按公开费率粗估费用（元）。deepseek-chat: 输入 ¥2/百万token、输出 ¥8/百万token。"""
    model = (provider.get("model") or "").lower()
    if "deepseek" in model or "deep" in model:
        in_rate, out_rate = 2.0, 8.0
    else:
        in_rate, out_rate = 5.0, 15.0
    p_in = usage.get("prompt_tokens") or 0
    p_out = usage.get("completion_tokens") or 0
    return round(p_in / 1e6 * in_rate + p_out / 1e6 * out_rate, 5)


def _summarize_entry(m):
    keys = ",".join(m.get("keys") or [])
    tags = ",".join(m.get("tags") or [])
    st = f" status={m.get('status')}" if m.get("status") else ""
    who = m.get("who") or "?"
    typ = m.get("kind") or m.get("type") or "?"
    return f"- [{m.get('id')}] 《{m.get('title') or '(无标题)'}》 keys=[{keys}] tags=[{tags}] {typ}/{who}{st}"


def _all_maps():
    net = _load_json(NET_FILE, {"memories": []})
    return {
        "network": {m.get("id"): m for m in (net.get("memories") or []) if m.get("id")},
    }


def _parse_consult(raw):
    """容错解析 consult 的 LLM 输出 → (reply 文本, ops 列表)。LLM 输出形态是 {"reply","ops"}。"""
    if not raw:
        return "", []
    text = raw.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text).strip()
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return "", []
    try:
        obj = json.loads(m.group(0))
    except Exception:
        return "", []
    if not isinstance(obj, dict):
        return "", []
    reply = obj.get("reply") or ""
    ops = obj.get("ops")
    return (str(reply).strip(), ops if isinstance(ops, list) else [])


def _consult(body):
    """讨论：调 LLM 出操作提议。绝不写文件。返回 {reply, ops, usage, cost}。"""
    message = str(body.get("message") or "").strip()
    if not message:
        return {"error": "消息为空"}
    refs = body.get("refs") or []
    if not isinstance(refs, list):
        refs = []
    maps = _all_maps()
    net_count = len(maps["network"])
    # 全库摘要行
    net = _load_json(NET_FILE, {"memories": []})
    summary = "\n".join(_summarize_entry(m) for m in (net.get("memories") or []))
    # 引用条目 → 完整 note
    ref_lines = []
    for r in refs:
        where = "network"
        rid = str(r.get("id") or "")
        m = maps.get(where, {}).get(rid)
        if m:
            ref_lines.append(f"- [{where}] {rid} 《{m.get('title') or ''}》\n    note: {m.get('note') or ''}")
    ref_block = "\n\n".join(ref_lines) if ref_lines else "（无引用——自由讨论，可只答不动手；若要动手必须先引用目标条目）"
    user_prompt = render_prompt(
        load_prompt_block("记忆精修·用户段"),
        net_count=net_count,
        summary=summary,
        ref_block=ref_block,
        message=message,
    )
    try:
        cfg, provider, persona = load_config()
        provider = load_aux_provider(cfg)   # 2026-12-22：记忆精修属后台写侧，走 aux_provider
        if not provider.get("base_url"):
            return {"error": "brain 未配置 LLM provider"}
        raw, usage = _call_api_usage(provider, [
            {"role": "system",
             "content": render_prompt(load_prompt_block("记忆精修·咨询"),
                                      moods=" ".join(sorted(MOODS)))},
            {"role": "user", "content": user_prompt},
        ], 0.3, 1500)
    except Exception as e:
        return {"error": f"LLM 调用失败: {e}"}
    reply_text, ops = _parse_consult(raw)
    parse_err = None
    # 结构清洗：只保留合法 op 形态（id 存在性在 apply 时再校验）
    clean = []
    for op in ops:
        if not isinstance(op, dict):
            continue
        if op.get("op") not in ("modify", "merge", "drop"):
            continue
        if op.get("where") not in (None, "network"):
            continue
        fields = op.get("fields")
        if fields is not None and not isinstance(fields, dict):
            op = dict(op)
            op["fields"] = {}
        clean.append(op)
    return {"reply": reply_text or raw, "ops": clean, "usage": usage, "cost": _est_cost(usage, provider),
            "prompt_chars": len(user_prompt), "parse_error": parse_err}


def _archive(discarded, item, reason, source="panel"):
    """归档到已丢弃清单（不物理删除）"""
    item = dict(item)
    item["discarded_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    item["discard_reason"] = reason
    item["source"] = source
    discarded.append(item)


def _validate_fieldset(fields, where, context):
    """校验 fields 子集 → (ok, err)。只查用户要改的字段。"""
    if not isinstance(fields, dict):
        return False, "fields 必须是对象"
    bad = set(fields) - _ALLOWED_FIELDS
    if bad:
        return False, f"非法字段: {sorted(bad)}（只允许 {sorted(_ALLOWED_FIELDS)}）"
    if "id" in fields:
        return False, "id 不可改"
    if "keys" in fields:
        ks = fields["keys"]
        if not isinstance(ks, list) or len(ks) > 2:
            return False, "keys 必须是数组且 ≤ 2 个"
        for k in ks:
            if not isinstance(k, str) or not k.strip():
                return False, "keys 含空项"
    if "note" in fields and (not isinstance(fields["note"], str) or not fields["note"].strip()):
        return False, "note 不能为空"
    if "title" in fields and (not isinstance(fields["title"], str) or not fields["title"].strip()):
        return False, "title 不能为空"
    if "as_of" in fields and fields["as_of"] not in ("", None):
        if not isinstance(fields["as_of"], str) or not re.fullmatch(r"\d{4}(-\d{2}(-\d{2})?)?", fields["as_of"]):
            return False, "as_of 格式应为 YYYY 或 YYYY-MM 或 YYYY-MM-DD"
    for f in ("expire_at", "due"):
        if f in fields and fields[f] not in ("", None):
            if not isinstance(fields[f], str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}([ T]\d{2}:\d{2}:\d{2})?", fields[f]):
                return False, f"{f} 格式应为 YYYY-MM-DD 或 YYYY-MM-DD HH:MM:SS"
    if "event_key" in fields and fields["event_key"] not in ("", None):
        if not isinstance(fields["event_key"], str) or not fields["event_key"].strip() or len(fields["event_key"]) > 80:
            return False, "event_key 必须是 1~80 字字符串"
    if "tags" in fields:
        ts = fields["tags"]
        if not isinstance(ts, list) or not (1 <= len(ts) <= 8):
            return False, "tags 必须是数组且 1~8 个"
        for t in ts:
            if not isinstance(t, str) or not t.strip():
                return False, "tags 含空项"
    if "mood" in fields:
        ms = fields["mood"]
        if not isinstance(ms, list):
            return False, "mood 必须是数组"
        for mv in ms:
            name = mood_name(mv)
            if name not in MOODS:
                return False, f"mood 越界: {name}"
    if "who" in fields and fields["who"] not in ("she", "he", "both"):
        return False, f"who 非法: {fields['who']}"
    if "type" in fields and fields["type"] not in ("A", "B"):
        return False, f"type 非法: {fields['type']}"
    if "kind" in fields and fields["kind"] not in ("milestone", "shared", "daily", "trivia", "fact"):
        return False, f"kind 非法: {fields['kind']}"
    if "status" in fields and fields["status"] not in ("pending", "done", "expired", "cancelled"):
        return False, f"status 非法: {fields['status']}"
    for f in ("valid_from", "valid_to"):
        if f in fields and fields[f] not in ("", None):
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(fields[f])):
                return False, f"{f} 格式应为 YYYY-MM-DD"
    if fields.get("valid_from") and fields.get("valid_to") and str(fields["valid_to"]) < str(fields["valid_from"]):
        return False, "valid_to 不能早于 valid_from"
    if "disputed" in fields and not isinstance(fields["disputed"], bool):
        return False, "disputed 必须是布尔值"
    if "dispute_reason" in fields and fields["dispute_reason"] not in ("", None) \
            and len(str(fields["dispute_reason"])) > 200:
        return False, "dispute_reason 太长（>200）"
    if "who" in fields and "kind" in fields:
        k, w = fields["kind"], fields["who"]
        if k in ("milestone", "shared") and w != "both":
            return False, f"{k} 只能 who=both"
        if k == "daily" and w == "both":
            return False, "daily 只能 who=she/he"
    return True, None


def _backup_files(label):
    """备份 记忆网络.json（+候选/已丢弃若有改动）。返回 dict 路径映射。"""
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    lab = re.sub(r"[^\w\u4e00-\u9fff-]", "_", (label or "panel"))[:24] or "panel"
    paths = {}
    for key, f in (("net", NET_FILE), ("discard", DISCARD_FILE)):
        if f.exists():
            bk = BACKUP_DIR / f"{f.name}.bak_{ts}_{lab}"
            bk.write_text(f.read_text(encoding="utf-8"), encoding="utf-8")
            paths[key] = str(bk)
    LAST_BACKUP_FILE.write_text(json.dumps({
        "paths": paths, "label": lab, "ts": ts,
        "created": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    return paths


def _apply_ops(body):
    """执行操作流水线：备份 → 校验 → 内存应用 → 原子写 → 体检 → 回归 → 探针。

    2026-12-07：候选池（待审区）已删，where 只剩 network。
    """
    ops = body.get("ops") or []
    label = str(body.get("label") or "panel")
    source = str(body.get("source") or "panel")
    if not isinstance(ops, list) or not ops:
        return {"error": "ops 为空（没有要执行的操作）"}
    # 读文件 → 内存副本
    net = _load_json(NET_FILE, {"memories": []})
    disc = _load_json(DISCARD_FILE, {"discarded": []})
    memories = list(net.get("memories") or [])
    discarded = list(disc.get("discarded") or [])
    touched = {"net": False, "disc": False}

    def find(items, fid):
        for i, it in enumerate(items):
            if it.get("id") == fid:
                return i
        return -1

    # ---- 1. 逐条校验 ----
    for i, op in enumerate(ops):
        if not isinstance(op, dict):
            return {"error": f"第 {i+1} 条 op 不是对象"}
        opname = op.get("op")
        where = op.get("where")
        if opname not in ("modify", "merge", "drop"):
            return {"error": f"第 {i+1} 条 op 非法: {opname}（只支持 modify/merge/drop）"}
        if where not in (None, "network"):
            return {"error": f"第 {i+1} 条 where 非法: {where}（只支持 network）"}
        ctx = f"第 {i+1} 条({opname})"
        if opname == "modify":
            fid = op.get("id")
            if find(memories, fid) < 0:
                return {"error": f"{ctx}: 网络里没有 id={fid}"}
            ok, err = _validate_fieldset(op.get("fields"), "network", ctx)
            if not ok:
                return {"error": f"{ctx}: {err}"}
        elif opname == "merge":
            keep = op.get("keep")
            absorb = op.get("absorb") or []
            if not isinstance(absorb, list) or not absorb:
                return {"error": f"{ctx}: merge 需要非空 absorb 数组"}
            if keep in absorb:
                return {"error": f"{ctx}: keep 与 absorb 重叠（{keep}）"}
            if find(memories, keep) < 0:
                return {"error": f"{ctx}: keep={keep} 不存在"}
            for a in absorb:
                if find(memories, a) < 0:
                    return {"error": f"{ctx}: absorb 条目 {a} 不存在"}
            if op.get("fields"):
                ok, err = _validate_fieldset(op.get("fields"), "network", ctx)
                if not ok:
                    return {"error": f"{ctx}: {err}"}
        elif opname == "drop":
            fid = op.get("id")
            if find(memories, fid) < 0:
                return {"error": f"{ctx}: 网络里没有 id={fid}"}

    # ---- 2. 备份（改前原样）----
    backups = _backup_files(label)

    # ---- 3. 内存应用（modify → merge → drop）----
    diffs = []
    for op in ops:
        opname = op.get("op")
        why = str(op.get("why") or "")
        if opname == "modify":
            fid = op.get("id")
            idx = find(memories, fid)
            if idx < 0:
                diffs.append(f"modify {fid}: 已不存在，跳过")
                continue
            changed = []
            for k, v in (op.get("fields") or {}).items():
                if k == "id":
                    continue
                if memories[idx].get(k) != v:
                    memories[idx][k] = v
                    changed.append(k)
            touched["net"] = True
            diffs.append(f"modify {fid}: 改 {','.join(changed) or '无'}" + (f"（{why}）" if why else ""))
        elif opname == "merge":
            keep, absorb = op.get("keep"), list(op.get("absorb") or [])
            kidx = find(memories, keep)
            if kidx < 0:
                diffs.append(f"merge {keep}: keep 已不存在，跳过")
                continue
            for k, v in (op.get("fields") or {}).items():
                if k == "id":
                    continue
                memories[kidx][k] = v
            merged = []
            for a in absorb:
                ai = find(memories, a)
                if ai >= 0:
                    _archive(discarded, memories.pop(ai), why or f"merge 进 {keep}", source=source)
                    merged.append(a)
                    touched["net"] = True
                    touched["disc"] = True
            touched["net"] = True
            diffs.append(f"merge {keep} ← {','.join(merged) or '无'}（absorb 已归档）"
                         + (f"（{why}）" if why else ""))
        elif opname == "drop":
            fid = op.get("id")
            idx = find(memories, fid)
            if idx >= 0:
                _archive(discarded, memories.pop(idx), why or "面板移除", source=source)
                touched["net"] = True
                touched["disc"] = True
            else:
                diffs.append(f"drop {fid}: 已不存在，跳过")
                continue
            diffs.append(f"drop {fid} → 已丢弃" + (f"（{why}）" if why else ""))

    # ---- 4. 一次性原子写（全成或全不成）----
    try:
        if touched["net"]:
            _xio_atomic_write_json(NET_FILE, {"memories": memories})
        if touched["disc"]:
            _xio_atomic_write_json(DISCARD_FILE, {"discarded": discarded})
    except Exception as e:
        return {"error": f"写文件失败（已备份可回滚）: {e}", "backup": backups}

    # ---- 5. 体检 ----
    try:
        py = sys.executable if sys.executable and Path(sys.executable).exists() else str(ROOT / "python311" / "python.exe")
        out = subprocess.run([py, "-u", str(CHECK_SCRIPT), str(NET_FILE)],
                             capture_output=True, text=True, encoding="utf-8",
                             cwd=str(BASE), timeout=60)
        ck_lines = [l.strip() for l in (out.stdout or "").splitlines() if l.strip()]
        ck_issues = []
        for line in ck_lines:
            if line.startswith("共 ") or "✅" in line or "(提示)" in line:
                continue
            m = re.match(r"\[([^\]]+)\]\s*(.*)", line)
            if m:
                ck_issues.append({"id": m.group(1), "msg": m.group(2)})
            else:
                ck_issues.append({"id": "?", "msg": line})
        check = {"issues": ck_issues, "ok": not ck_issues, "raw": out.stdout}
    except Exception as e:
        check = {"error": str(e), "ok": False}

    # ---- 6. 探针：对本次涉及的 keys 跑 recall_detail（隔离 uid）----
    probe_keys = []
    for op in ops:
        for k in (op.get("fields") or {}).get("keys") or []:
            if k not in probe_keys:
                probe_keys.append(k)
        if op.get("op") == "merge":
            km = None
            for it in memories:
                if it.get("id") == op.get("keep"):
                    km = it
                    break
            if km:
                for k in km.get("keys") or []:
                    if k not in probe_keys:
                        probe_keys.append(k)
    probes = []
    for k in probe_keys[:8]:
        try:
            r = mn.recall_detail(k, persona_dir=PERSONA_DIR)
            picked = [x.get("id") for x in (r.get("picked") or [])]
            probes.append({"key": k, "picked": picked})
        except Exception as e:
            probes.append({"key": k, "picked": [], "error": str(e)})

    ok = not check.get("issues")
    return {"ok": ok, "diff": diffs, "check": check,
            "probes": probes, "backup": backups,
            "counts": {"net": len(memories), "disc": len(discarded)},
            "note": "" if ok else "验证未全过：请用面板底部「回滚上次执行」恢复，再调整操作。"}


def _rollback(backup):
    """回滚到指定备份（绝对路径或上次备份记录）。"""
    info = None
    bk = None
    if backup:
        p = Path(backup)
        if not p.is_absolute():
            p = BACKUP_DIR / p
        if p.exists():
            bk = p
    if bk is None and LAST_BACKUP_FILE.exists():
        try:
            info = json.loads(LAST_BACKUP_FILE.read_text(encoding="utf-8"))
            first = (info.get("paths") or {}).get("net")
            if first and Path(first).exists():
                bk = Path(first)
        except Exception:
            log.warning("[_rollback] 静默异常（原 except: pass）", exc_info=True)
    if bk is None:
        return {"error": "没有可用备份"}
    if "记忆网络" not in bk.name:
        return {"error": f"备份文件名不符合约定: {bk.name}"}
    name2file = {"记忆网络.json": NET_FILE, "记忆网络_已丢弃.json": DISCARD_FILE}
    restored = []
    try:
        if info and info.get("paths"):
            for key, f in (("net", NET_FILE), ("discard", DISCARD_FILE)):
                pth = (info.get("paths") or {}).get(key)
                if pth and Path(pth).exists():
                    _xio_atomic_write(f, Path(pth).read_text(encoding="utf-8"))
                    restored.append(f.name)
        else:
            for name, f in name2file.items():
                if name in bk.name:
                    _xio_atomic_write(f, bk.read_text(encoding="utf-8"))
                    restored.append(f.name)
    except Exception as e:
        return {"error": f"回滚失败: {e}"}
    return {"ok": True, "restored_to": bk.name, "restored": restored,
            "counts": {"net": len(_load_json(NET_FILE, {"memories": []}).get("memories") or [])}}


def _acquire_singleton():
    """单实例锁（先例：brain.py INSTANCE_LOCK_PORT）。
    抢到 → 返回持有中的 socket（必须活到进程结束，别让 GC 收掉）；抢不到 → None。"""
    import socket as _socket
    _s = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
    try:
        _s.bind(("127.0.0.1", LOCK_PORT))
        _s.listen(1)
        return _s
    except OSError:
        try:
            _s.close()
        except Exception:
            pass
        return None


def _viz_serving(port=PORT, timeout=1.0):
    """探服务端口上是否已有我们自己的实例在服务：
    用来区分「确实已有实例」与「锁端口被别的程序占」（后者不该拒绝启动）。"""
    try:
        urllib.request.urlopen(
            f"http://127.0.0.1:{port}/api/state", timeout=timeout).read()
        return True
    except Exception:
        return False


def _has_console_window():
    """是否带可见控制台窗口（人工双击 .bat = 有；sim 懒启动 pythonw + CREATE_NO_WINDOW = 无）。
    用来区分「自动弹浏览器」只对人工启动生效，懒启动不弹（2026-10-16 问题1修复）。"""
    try:
        import ctypes
        return ctypes.windll.kernel32.GetConsoleWindow() != 0
    except Exception:
        return True   # 拿不准就当人工（保守：维持旧行为，弹）


def main():
    interactive = _has_console_window()
    guard = _acquire_singleton()
    if guard is None:
        if _viz_serving():
            # 已有实例在服务：人工启动就再开一个浏览器页，懒启动静默退出
            if interactive:
                webbrowser.open(f"http://127.0.0.1:{PORT}/")
                print(f"开发者管理台已在运行 —— 已为你打开页面（未重复起实例）。")
            return
        # 锁被占但 PORT 无应答 = 旧实例 hang 死 / 锁端口被别的程序误占
        msg = (f"警告：单实例锁端口 {LOCK_PORT} 被占但 {PORT} 无服务应答。")
        if interactive:
            print(msg + " 可能存在 hang 死的残留实例；继续启动（本次无锁保护）。")
        else:
            # 懒启动场景下不制造更多僵尸：直接退出，让上层下次重试或人工清理
            print(msg + " 懒启动放弃（避免堆积残留实例）。")
            return
    port = PORT
    while True:
        try:
            srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
            break
        except OSError:
            print(f"端口 {port} 被占用，尝试 {port+1} ...")
            port += 1
            if port > PORT + 20:
                print("找不到可用端口，退出")
                return
    url = f"http://127.0.0.1:{port}/"
    print(f"开发者管理台已启动: {url}")
    if interactive:
        print("按 Ctrl+C 退出")
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已退出")
        srv.server_close()


if __name__ == "__main__":
    main()
