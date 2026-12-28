# -*- coding: utf-8 -*-
"""memory_keeper —— 记忆库 v3：分区沉淀 / 去重 / 容量上限 / 异步总结 / 习惯固化。

2026-10-18 从 `brain.py` 拆出（brain 拆分 · 批次 4）。原样搬迁，**一行逻辑都没改**：

  · `MemoryKeeper`（1340 行）—— 记忆文件的唯一写者：feed / archive / summarize /
    _save_state / 生活事件刷新 / 默契候选统计
  · `_write_habit_report` + `HABIT_*` 三常量 + `promote_habits` —— 习惯固化层，
    与 MemoryKeeper 双向依赖（类调 promote_habits，promote_habits 回读 HABIT_* 与
    _write_habit_report），必须同批搬，否则循环。
  · `FORGET_PHRASES` / `DEFAULT_VALUE_KEYWORDS` / `ID_CARD_RE` / `MEMORY_TEMPLATE` ——
    ast 实测只被本文件的代码引用（brain 内其它位置 0 次、其它模块 0 次），
    留在 brain 就得做值代理或反向 import，故随记忆域一起搬。

⚠️ `build_memory_system_prompt` 仍留在 brain.py：它依赖 memory_prompt()（提示词库块）/ 设定前缀链
   （build_memory_setting_prefix / _PREFIX_LEAD / SETTING_PREFIX_CAP / _card_fixed_part /
   read_file_smart），整条链不在本批清单内。这里放一个**延迟转发壳**，调用时机不变、行为不变。

⚠️ `call_api` 是 `from xlib.llm import call_api` 的值拷贝（与 brain.py 同一对象）。
   即 `brain.call_api = fake` 这类打桩对本模块**不生效** —— 与批次 2 `resolve_brain_reply`
   留在 brain 的理由同源。本模块目前没有测试走 MemoryKeeper，若要打桩请改为 patch 本模块。

⛔ 本模块 import 时不读配置、不建目录、不起日志、不抢端口。
"""
import json
import os
import queue
import random
import re
import threading
import time
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from pathlib import Path

from xlib.common import ROOT, anchor_rel_time, log
import memory_guard
from xlib.prompt_library import load_prompt_block, render_prompt
from xlib.clock import local_now
from xlib.llm import call_api
from xlib.env_notes import get_today_facts_note, get_weather_note
from xlib.event_pool import slot_index, slot_key, slot_time_range, slots_between
from xlib.event_extract import generate_natural as generate_event_records
import memory_trace as mtrace
from memory_lifecycle import settle_overdue_pending
from xlib.memory_io import _md, _read_jsonl_tail, parse_memory_blocks, render_memory_text
from xlib.text_split import sim_ratio
from xlib.xio import _atomic_write
from xlib.jobs import JOBS_HEALTH_FILE, _ts_epoch, job_record
from xlib.importance import decide as _imp_decide, score_turn as _imp_score
from xlib.life_refresh import (
    _LIFE_BIG,
    _LIFE_BIG_DAYS,
    _LIFE_BIG_RE,
    _LIFE_BIG_TIERS,
    _LIFE_DAILY,
    _LIFE_PER_DAY,
    _LIFE_TAG_RE,
    _LIFE_TIER_BIG_P,
    _LIFE_TREE,
    _LIFE_USED_MAX,
    _LIFE_USED_N,
    _life_guess_faces,
    _life_lecture_bad,
    _life_mark_date,
    _life_mark_faces,
    _life_norm_mark,
    _life_pending_line,
    _life_pending_tick,
    _life_place_warn,
    _life_q_load,
    _life_q_save,
    _life_q_update,
    _life_roll,
    _life_roll_faces,
    _life_stamp_dates,
    _life_strip_props,
    _life_tier_line,
    roll_and_merge,
)
from state_frame import STATE_FRAME_DIR

# 2026-12-05：首启/长时间未聊后补段，一次只补 3 段（最多 3 天×3 段的跨天补写分两轮）。
_LIFE_MAX_SLOTS_PER_REFRESH = 3


def build_memory_system_prompt(*args, **kwargs):
    """转发到 brain 侧实现（见模块头说明）；延迟导入避开模块级环与 6000 行 import 成本。"""
    from brain import build_memory_system_prompt as _impl
    return _impl(*args, **kwargs)


FORGET_PHRASES = ("这句别记", "别记这个", "别记了", "这句不算", "不要记", "不用记",
                  "别写进记忆", "忘掉刚才", "别记", "当我没说", "这段别记")

DEFAULT_VALUE_KEYWORDS = ("考试", "生日", "体检", "复查", "约定", "答应", "承诺", "记得",
                          "别忘", "下周", "周末", "通知", "报名", "面试", "开学", "想你了")

ID_CARD_RE = re.compile(r"\b\d{17}[\dXx]\b")

MEMORY_TEMPLATE = """# 角色 · 对话记忆

> 双线共享记忆库：QQ 日常线自动沉淀 与 戏内线(假期) 读写同一份记忆，保持同一个角色。
> 只记录值得记住的事，流水账不记。沉淀由 brain.py 自动触发（分区归类，满 50 条或 6 小时兜底）。

## 当前状态（时间线，随真实日期自动推进）

## 我的生活碎片

## 高兴的事

## 烦心的事
"""

# 暂存区默认骨架（文件不存在 / 为空时用它建）。
# 「最近的事」2026-12-04 从记忆主库搬到这里，与 `## 最近几天`（对话轨迹）同文件不同节。
_MIDMEM_DEFAULT_TEXT = ("# 最近几天\n\n"
                        "> 行首 [我]/[他]/[我们] 说的是谁的事；这几天的零碎，想起来就用，过两天自然就淡了。\n")

# ---------------- 归档行格式归一（回修单 2026-10-24） ----------------
# 持久流水档按**人可读**格式写：`[18:22] 角色: 内容`；而 today_buf 是 `[角色] 内容`。
# 捕获侧原来只认后者 ⇒ 归档分支取出来的行全被过滤成空，`capture()` 一次都没跑过
# （生产 34 次判断、0 条入库）。归一放在归档出口，下游只见一种格式。
# ⛔ 不许为了它去改归档写入格式（`[HH:MM] 角色: 内容` 是给人看的）。
_ARCH_TIME_RE = re.compile(r"^\d{1,2}:\d{2}$")
_ARCH_LINE_RE = re.compile(r"^\[([^\]]*)\]\s*([^:：]+)[:：]\s*(.*)$")


def _norm_arch_line(line):
    """`[HH:MM] 角色: 内容` → `[角色] 内容`；不匹配的行原样返回（不丢内容）。

    只归一第一段括号确实是时刻的行 —— 免得把已经是 `[角色] 内容：更多` 的行
    误拆成 `[内容] 更多`。空正文返回空串（由调用方丢弃）。
    """
    s = str(line or "").strip()
    if not s:
        return ""
    m = _ARCH_LINE_RE.match(s)
    if not m or not _ARCH_TIME_RE.match(m.group(1).strip()):
        return s
    who, body = m.group(2).strip(), m.group(3).strip()
    return f"[{who}] {body}" if body else ""


def _keeper_flow_chat_dir(k):
    """流水档所在「聊天记录」目录：…/聊天记录/流水/QQ聊天记录.md → …/聊天记录。"""
    try:
        p = Path(getattr(k, "_archive_path", "") or "")
        return p.parent.parent if p.parent.name == "流水" else p.parent
    except Exception:
        return None


def _midmem_take_day_impl(k, date_str):
    """取流水档某天原文（每条截 60 字），每行前带稳定 `[ref=key:seq]` 消息引用标记。

    模块级实现：探针里用 SimpleNamespace 绑定类方法时也能工作（不依赖额外绑定方法）。
    引用来自旁路 meta；旧流水没有 meta 时按 日期+时刻+正文 兜底匹配；找不到不加标记。
    """
    archive_path = getattr(k, "_archive_path", "")
    if not archive_path:
        return None
    text, chosen = "", None
    try:
        candidates = [k._archive_path_now(), Path(archive_path)]
    except Exception:
        candidates = [Path(archive_path)]
    for _p in candidates:
        try:
            if _p.exists():
                text = _p.read_text(encoding="utf-8", errors="ignore")
                chosen = _p
                break
        except Exception:
            continue
    if not text or chosen is None:
        return None
    cut = int(getattr(k, "_MIDMEM_RAW_CUT", 60) or 60)
    try:
        entries = mtrace.flow_lines_with_refs(
            chosen, date_str,
            chat_dir=_keeper_flow_chat_dir(k),
            self_name=getattr(k, "self_name", "小满"))
    except Exception:
        log.warning("[_midmem_take_day] 引用解析失败，退回纯文本取料", exc_info=True)
        entries = None
    if entries is None:
        m = re.search(r"^## " + re.escape(str(date_str)) + r"\s*$.*?(?=^## \d{4}-\d{2}-\d{2}|\Z)",
                      text, re.M | re.S)
        if not m:
            return None
        _lines = [l.strip() for l in m.group(0).splitlines()
                  if l.strip() and not l.strip().startswith("##")]
        entries = [{"text": l, "ref": ""} for l in _lines]
    if not entries:
        return None
    out = []
    for e in entries:
        s = str(e.get("text") or "")
        if len(s) > cut:
            s = s[:cut]
        ref = str(e.get("ref") or "").strip()
        out.append(("[ref=%s] %s" % (ref, s)) if ref else s)
    return "\n".join(out) if out else None


class MemoryKeeper:
    """记忆库 v3：分区沉淀 + brain 层去重 + 容量上限 + 豁免/红线过滤 + 异步总结 + 状态落盘。

    与旧版差异：
    - 总结输出 {"sections": {...}}，brain 按分区写入（日期作条目后缀）；解析失败降级为日期章节追加
    - 「当前状态」区是时间线快照：每次总结用模型新内容整体覆写条目（说明行保留）
    - 同区条目用 difflib 相似度判重：≥0.85 跳过；0.55~0.85 覆盖；否则追加
    - 每区超限(默认15条)时最老条目压缩为 1 行 "[往事] ..." 放区顶，文件不再无限增长
    - feed() 只做归档与入队，总结在后台 worker 线程执行，不阻塞回复轮询
    - last_summary_ts / 小总结配额 持久化到 memory_state.json，重启恢复；跨天统一重置
    - 用户说"这句别记/别记这个" → 该条不进缓冲；红线词/身份证号 → 总结时丢弃
    """

    def __init__(self, cfg: dict, persona: dict, provider: dict, contacts_nick: dict, reload_hook=None):
        mem = cfg.get("memory") or {}
        self.enabled = mem.get("enabled", True)
        self.archive_file = str(mem.get("archive_file", "") or "")
        self.memory_file = str(mem.get("memory_file", "") or "")
        self.trigger_msgs = int(mem.get("trigger_msgs", 50))
        self.trigger_hours = float(mem.get("trigger_hours", 6))
        self.section_limit = int(mem.get("section_limit", 15))
        self.small_after_min = float(mem.get("small_after_minutes", 15))
        self.small_per_day = int(mem.get("small_per_day", 5))
        self.value_keywords = tuple(mem.get("value_keywords") or DEFAULT_VALUE_KEYWORDS)
        # 2026-12-07：沉淀触发改由代码判据（xlib/importance）——
        #   memorable 自评保留为其中一格信号，但不再靠"连续 2 轮"（实测 0 次触发）。
        self._imp_cfg = dict(mem.get("importance") or {})
        self._imp_enabled = bool(self._imp_cfg.get("enabled", True))
        self._small_cursor = 0     # 上次总结走到 today_buf 的哪一行（防小总结重复喂旧料）
        # 2026-12-07：强信号单独配额 —— 否则弱信号白天就把 5 次烧完，晚上真承诺反而排不上队
        self.strong_per_day = int(self._imp_cfg.get("strong_per_day", 3) or 0)
        self._strong_count = 0
        self.block_words = list(mem.get("block_words") or [])
        self.nick_overrides = {str(k): v for k, v in (mem.get("nickname_map") or {}).items()}
        self.self_name = persona.get("name", "小满")
        self.persona_dir = Path(persona["dir"])
        self.contacts_nick = contacts_nick
        self.provider = provider
        self.reload_hook = reload_hook
        self._life_path = persona.get("life", "")

        def _resolve(v):
            v = str(v or "")
            if not v:
                return ""
            pp = Path(v)
            return str(pp if pp.is_absolute() else self.persona_dir / pp)
        self._archive_path = _resolve(self.archive_file)
        self._mem_path = _resolve(self.memory_file)
        # 2026-12-04：默契两区（相处默契 / 默契候选）独立到 他\默契.md，与沉淀主文件分离
        self._habits_path = _resolve(mem.get("habits_file", "")) or (
            str(Path(self._mem_path).parent.parent / "他" / "默契.md") if self._mem_path else None)
        # 2026-12-04：「我们的里程碑」搬到 他\我们.md（只增不改的关系节点，与沉淀主文件分离）
        self._we_path = _resolve(mem.get("we_file", "")) or (
            str(Path(self._mem_path).parent.parent / "他" / "我们.md") if self._mem_path else None)
        # 2026-12-04：「约定」搬到 他\约定.md —— 只存**未兑现**的，兑现/过期即删并事件化进主库
        self._promise_path = _resolve(mem.get("promise_file", "")) or (
            str(Path(self._mem_path).parent.parent / "他" / "约定.md") if self._mem_path else None)
        # 2026-12-04：「你告诉我的事」也搬到 他\他说的.md —— 只存长期不变的身体/工作或学业/习惯，
        #   会过时的近况（上班/考试/忙什么）不往里写，交给 原始事件.md 与「近期印象」。
        self._told_path = _resolve(mem.get("told_file", "")) or (
            str(Path(self._mem_path).parent.parent / "他" / "他说的.md") if self._mem_path else None)
        # 暂存区 v2（2026-09-30）：「最近几天」搬去独立文件，与沉淀不共用文件、不互相转写
        self._midmem_path = _resolve(mem.get("midmem_file", "")) or str(Path(self.persona_dir).parent / "记忆" / "原始事件.md")   # 2026-12-04：记忆目录已与人格并列
        # 2026-12-07：约定入网的目标文件（默认生产网络；测试可指到临时目录，防假约定污染生产）
        self._net_path = _resolve(mem.get("network_file", "")) or str(
            Path(__file__).resolve().parent.parent / "companion-ui" / "记忆" / "记忆网络.json")
        self._state_path = Path(self._mem_path).parent / "memory_state.json" if self._mem_path else None
        # P0：自动入网（默认关闭；brain_config 的 memory.auto_ingest 开启后才进后台）
        self._auto_cfg = dict(mem.get("auto_ingest") or {})
        self._auto_runner = None
        self._auto_fail_at = 0.0
        # P1：daily 生命周期回流（≥3 个会话强命中后延长 expire_at）
        self._daily_cfg = dict(mem.get("daily_lifecycle") or {})
        self._daily_fail_at = 0.0
        # 第一阶段：记忆网络维护（软上限归档 + 备份轮转）
        self._maint_cfg = dict(mem.get("maintenance") or {})
        self._maint_last_ts = 0.0
        self._maint_fail_at = 0.0
        # 第二阶段：每周确定性合并/压缩（无 LLM）
        self._weekly_cfg = dict(mem.get("weekly") or {})
        self._weekly_last_ts = 0.0
        self._weekly_fail_at = 0.0
        # 手记：第一人称主观记录（只追加；每 7 天整理一次）
        self._hand_cfg = dict(mem.get("handnote") or {})
        self._hand_last_ts = 0.0
        self._hand_fail_at = 0.0
        # 模型定期维护：自动合并/归并 + 写维护记录（默认关闭，仅 llm_maintain.enabled=true 时启用）
        self._llm_cfg = dict(mem.get("llm_maintain") or {})
        self._llm_last_ts = 0.0
        self._llm_full_last_ts = 0.0
        self._llm_fail_at = 0.0
        # 首次自动维护前需要至少一次成功 midmem tick 后才跑（避免启动瞬间打模型）
        # 印象卡「固定区」路径（供记忆整理的设定前缀用；2026-09-30）
        self._card_path = str(((mem.get("impression_card") or {}).get("path")) or "")
        self.today_buf = []
        self._buf_meta = []          # 与 today_buf 平行的来源元信息（对齐；旧 state 无此键 → None 补齐）
        self._buf_lock = threading.Lock()   # M2：「快照→清空」与写方 append 互斥（只保护这两段，不保护读）
        self._mobile_cursor = None   # 手机端(19078)补喂游标：最后处理过的 mobile 记录 seq
        self._mobile_ingested = set()  # 手机入站 seq 已由 feed 或补喂任一路径处理过
        self._mobile_ingested_order = []  # 保留最近处理顺序，供 state 落盘与裁剪
        self._archive_day = None   # 存档分节:今天的分节头是否已确认写过(2026-09-19 追加化)
        self._archive_month_checked = None   # 已判断过归档月份的月份串(每月只回扫一次)
        self._archive_use_base = True        # 基名档是否就是当月档
        self.in_count = 0
        self.small_count = 0
        self._memorable_streak = 0
        self.last_summary_ts = time.time()
        self._today = local_now().strftime("%Y-%m-%d")
        self._settle_date = ""
        self.last_life_refresh_ts = time.time() - 86400   # 首次：24h 前 ⇒ 上线即首刷
        self.last_life_segment = ""                       # 上次成功写到哪一段（YYYY-MM-DD:idx）
        self._life_inflight = False                       # 同轮防重复入队
        self._life_fail_at = 0.0                          # 失败冷却，防每轮重试烧模型
        self.last_big_event_date = 0.0                    # 大事冷却（0 = 从未有，首刷即允许丢骰子）
        self._load_state()
        self._q = queue.Queue()
        self._worker = None
        if self._mem_path:
            self._worker = threading.Thread(target=self._sum_worker, daemon=True)
            self._worker.start()

    # ---------------- 状态持久化 ----------------
    def _save_state(self):
        if not self._state_path:
            return
        try:
            _tb_all = list(self.today_buf)
            _tm_all = self._aligned_buf_meta()
            st = {"last_summary_ts": self.last_summary_ts,
                  "small_count": self.small_count,
                  "memorable_streak": getattr(self, '_memorable_streak', 0),
                  "date": self._today,
                  "mobile_cursor": getattr(self, "_mobile_cursor", None),
                  "mobile_ingested": list(getattr(self, "_mobile_ingested_order", []))[-500:],
                  "today_buf": _tb_all[-500:],
                  "today_buf_meta": _tm_all[-500:],
                  "small_cursor": int(getattr(self, "_small_cursor", 0) or 0),
                  "strong_count": int(getattr(self, "_strong_count", 0) or 0),
                  "last_life_refresh_ts": getattr(self, "last_life_refresh_ts", time.time()),
                  "last_life_segment": getattr(self, "last_life_segment", ""),
                  "last_big_event_date": getattr(self, "last_big_event_date", 0.0),
                  "last_memory_maintenance_ts": getattr(self, "_maint_last_ts", 0.0),
                  "last_weekly_compact_ts": getattr(self, "_weekly_last_ts", 0.0),
                  "last_handnote_ts": getattr(self, "_hand_last_ts", 0.0),
                  "last_llm_maintain_ts": getattr(self, "_llm_last_ts", 0.0),
                  "last_llm_full_maint_ts": getattr(self, "_llm_full_last_ts", 0.0)}
            tmp = self._state_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self._state_path)
        except Exception as e:
            log.warning(f"[记忆] state 保存失败: {e}")

    def _load_state(self):
        if not self._state_path or not self._state_path.exists():
            return
        try:
            st = json.loads(self._state_path.read_text(encoding="utf-8"))
            self.last_summary_ts = float(st.get("last_summary_ts", time.time()))
            self.small_count = int(st.get("small_count", 0))
            self._memorable_streak = int(st.get("memorable_streak", 0))
            self._mobile_cursor = st.get("mobile_cursor")
            _mi = st.get("mobile_ingested")
            if isinstance(_mi, list):
                self._mobile_ingested_order = [str(x) for x in _mi if str(x).strip()][-500:]
                self._mobile_ingested = set(self._mobile_ingested_order)
            buf = st.get("today_buf")
            if isinstance(buf, list):
                mraw = st.get("today_buf_meta")
                kept_lines, kept_meta = [], []
                for i, x in enumerate(buf):
                    if not str(x).strip():
                        continue
                    kept_lines.append(str(x))
                    mt = None
                    if isinstance(mraw, list) and i < len(mraw) and isinstance(mraw[i], dict):
                        mt = mraw[i]
                    kept_meta.append(mt)
                self.today_buf = kept_lines
                self._buf_meta = kept_meta
            else:
                self._buf_meta = []
            # 2026-12-07：游标越界（旧 state 没有该键 / 缓冲被裁到 500）→ 归零，宁可重喂一次也不漏
            try:
                self._small_cursor = int(st.get("small_cursor", 0) or 0)
            except Exception:
                self._small_cursor = 0
            if self._small_cursor < 0 or self._small_cursor > len(self.today_buf):
                self._small_cursor = 0
            self.last_life_refresh_ts = float(st.get("last_life_refresh_ts", time.time() - 86400))
            self.last_life_segment = str(st.get("last_life_segment") or "")
            if not self.last_life_segment:
                # 旧状态迁移：旧刷新器一次写满当天 3 段，故把上次刷新日视为「晚段已写」，
                # 下一次只补之后的段，不重写上次刷新日。
                try:
                    _old_d = datetime.fromtimestamp(self.last_life_refresh_ts).strftime("%Y-%m-%d")
                    self.last_life_segment = _old_d + ":2"
                except Exception:
                    self.last_life_segment = ""
            self.last_big_event_date = float(st.get("last_big_event_date", 0.0) or 0.0)
            self._maint_last_ts = float(st.get("last_memory_maintenance_ts", 0.0) or 0.0)
            self._weekly_last_ts = float(st.get("last_weekly_compact_ts", 0.0) or 0.0)
            self._hand_last_ts = float(st.get("last_handnote_ts", 0.0) or 0.0)
            self._llm_last_ts = float(st.get("last_llm_maintain_ts", 0.0) or 0.0)
            self._llm_full_last_ts = float(st.get("last_llm_full_maint_ts", 0.0) or 0.0)
            try:
                self._strong_count = int(st.get("strong_count", 0) or 0)
            except Exception:
                self._strong_count = 0
            if st.get("date") != self._today:      # 跨天: 仅重置每日配额, 缓冲与计时器保留
                self.small_count = 0
                self._memorable_streak = 0
                self._strong_count = 0
        except Exception:
            log.warning("[_load_state] 静默异常（原 except: pass）", exc_info=True)

    # ---------------- 缓冲来源元信息（与 today_buf 平行对齐） ----------------
    def _aligned_buf_meta(self):
        """返回与 today_buf 等长的列表（旧 state / 旧缓冲缺项用 None 补齐）。"""
        meta = getattr(self, "_buf_meta", None)
        if not isinstance(meta, list):
            meta = []
            self._buf_meta = meta
        n = len(self.today_buf) - len(meta)
        if n > 0:
            meta = [None] * n + meta
            self._buf_meta = meta
        elif n < 0:
            meta = meta[-len(self.today_buf):] if self.today_buf else []
            self._buf_meta = meta
        return list(meta)

    def _chat_dir_for_flow(self):
        """流水档所在「聊天记录」目录：…/聊天记录/流水/QQ聊天记录.md → …/聊天记录。"""
        return _keeper_flow_chat_dir(self)

    def _in_buf_meta(self, m, user_id, date, nick=""):
        """入站消息 → 缓冲引用元信息（失败返回 None，不影响 feed）。"""
        try:
            text = str(m.get("message", ""))
            hhmm = str(m.get("ts", ""))[11:16] or local_now().strftime("%H:%M")
            info = mtrace.resolve_in_message_ref(
                m, date, hhmm, text,
                chat_dir=self._chat_dir_for_flow(), uid=str(user_id or ""))
            d = {"role": "in", "direction": "in", "ref": info.get("ref", ""),
                 "file_key": info.get("file_key", ""), "seq": info.get("seq", ""),
                 "ts": info.get("ts", "") or str(m.get("ts", "")),
                 "sender": nick or str(m.get("sender") or ""),
                 "message": text, "message_id": info.get("message_id", "") or str(m.get("message_id") or ""),
                 "recorded_at": local_now().isoformat(timespec="seconds")}
            return d
        except Exception:
            return None

    def _out_buf_meta(self, rec, text):
        """出站消息 → 缓冲引用元信息（feed 时通常还没落 jsonl，只留正文/时刻提示）。"""
        self_name = getattr(self, "self_name", "小满")
        d = {"role": "out", "direction": "out", "ref": "", "file_key": "", "seq": "",
             "ts": "", "sender": self_name, "message": str(text), "message_id": "",
             "recorded_at": local_now().isoformat(timespec="seconds")}
        if isinstance(rec, dict) and str(rec.get("seq") or "").strip():
            seq = str(rec.get("seq")).strip()
            prefer = None
            hf = str(rec.get("_hist_file") or "")
            if hf:
                prefer = "sim" if hf.endswith("_sim.jsonl") else "main"
            elif str(rec.get("world") or "") in ("sim_face", "sim_phone"):
                prefer = "sim"
            try:
                ref, key, found = mtrace.find_ref_by_seq(
                    seq, chat_dir=self._chat_dir_for_flow(), prefer_key=prefer, uid=None)
            except Exception:
                ref, key, found = None, "", None
            if not ref:
                key = prefer or "main"
                ref = mtrace.make_ref(key, seq)
            d.update({"ref": ref, "file_key": key, "seq": seq,
                      "ts": (found or rec).get("ts") or "",
                      "message_id": (found or rec).get("message_id") or ""})
        return d

    # ---------------- 昵称 ----------------
    def nick_of(self, user_id):
        uid = str(user_id)
        if uid in self.nick_overrides:
            return self.nick_overrides[uid]
        if user_id in self.contacts_nick:
            return self.contacts_nick[user_id]
        return uid

    # ---------------- 手机入站幂等键 ----------------
    @staticmethod
    def _mobile_key(rec):
        """手机入站的稳定幂等键：优先 seq；老记录没有 seq 时退化为时间/方向/正文。"""
        seq = str(rec.get("seq") or "").strip()
        if seq:
            return "seq:" + seq
        return "rec:%s|%s|%s" % (
            str(rec.get("ts") or ""), str(rec.get("direction") or ""),
            str(rec.get("message") or ""))

    def _remember_mobile_key(self, key):
        if not key:
            return
        if key in self._mobile_ingested:
            return
        self._mobile_ingested.add(key)
        self._mobile_ingested_order.append(key)
        if len(self._mobile_ingested_order) > 500:
            old = self._mobile_ingested_order[:-500]
            self._mobile_ingested_order = self._mobile_ingested_order[-500:]
            self._mobile_ingested.difference_update(old)

    # ---------------- 1) 对话存档(纯文本, 追加写) ----------------
    # 2026-09-19 改：原实现每轮 read_text 整文件 + 原子重写，IO 随档案大小线性增长
    # （306KB 时每轮读+写 600KB，而档案只会更大）。现改纯追加：单轮 IO = 本轮增量。
    # 并存档按月分档：当月档存在就用它；没建过则沿用基名（不迁移正在被写的文件）。
    def _archive_path_now(self, now=None) -> Path:
        """按月分档（真自动，不依赖定时任务）：
          · 当月档 `基名-YYYYMM.md` 已存在 → 用它
          · 否则看基名档最后一个 `## 日期` 是否属于本月：
              - 属于本月 → 继续写基名档（不迁移正在被写的文件）
              - 是历史月份（或基名档不存在）→ 用当月档，首次写入时自动新建
        每月只回扫判断一次（进程内缓存），不增加每轮开销。"""
        now = now or local_now()
        base = Path(self._archive_path)
        came = now.strftime("%Y%m")
        monthly = base.with_name(f"{base.stem}-{came}{base.suffix}")
        if monthly.exists():
            return monthly
        if self._archive_month_checked != came:
            self._archive_month_checked = came
            last = self._last_section_day(base)
            if last:
                self._archive_use_base = (last[:7] == now.strftime("%Y-%m"))
            else:
                # 回扫没能定位(超有界窗口/无日期头/文件为空)时退化看 mtime：
                # 否则"本月已写超 256KB"会被误判成上月档 → 当月的档被劈成两个文件。
                try:
                    mt = datetime.fromtimestamp(base.stat().st_mtime)
                    self._archive_use_base = (mt.strftime("%Y-%m") == now.strftime("%Y-%m"))
                except Exception:
                    self._archive_use_base = False
        return base if self._archive_use_base else monthly

    @staticmethod
    def _last_section_day(path: Path):
        """从尾部往前(有界回扫 256KB)找最后一个 `## YYYY-MM-DD` → 日期串或 None。"""
        try:
            pat = re.compile(rb"## (\d{4}-\d{2}-\d{2})")
            size = path.stat().st_size
            pos, buf, scanned = size, b"", 0
            with open(path, "rb") as f:
                while pos > 0 and scanned < 262144:
                    step = min(4096, pos)
                    pos -= step
                    scanned += step
                    f.seek(pos)
                    buf = f.read(step) + buf
                    m = pat.findall(buf)
                    if m:
                        return m[-1].decode("ascii", "ignore")
        except FileNotFoundError:
            return None
        except Exception:
            log.warning("[_last_section_day] 静默异常（原 except: pass）", exc_info=True)
        return None

    def archive_exchange(self, user_id, in_msgs, out_texts, out_refs=None):
        """写流水档，并在旁路 QQ聊天记录.meta.jsonl 记录「流水行 ↔ 原始消息引用」映射。

        out_refs（可选）：出站消息对应的 jsonl 记录（feed_mobile_backlog 补喂时拿得到 seq/ts）。
        流水 md 正文格式不变；行号/映射只写旁路索引，旧读取方完全无感。
        """
        if not self._archive_path:
            return
        now = local_now()
        base = Path(self._archive_path)
        path = self._archive_path_now(now)
        # 防呆：目录不存在说明路径配错 → 不写；派生出来的当月档允许首次自动创建
        if not path.parent.is_dir():
            return
        if path == base and not base.exists():
            return
        nick = self.nick_of(user_id)
        today = now.strftime("%Y-%m-%d")
        # 先按当前文件算好行号基线，再统一生成正文行与旁路映射（正文格式与旧实现逐字一致）
        try:
            lines, meta_recs = mtrace.build_flow_exchange(
                path, today, in_msgs, out_texts, nick, self.self_name,
                chat_dir=self._chat_dir_for_flow(), now_hhmm=now.strftime("%H:%M"),
                out_refs=out_refs, uid=str(user_id or ""))
        except Exception as e:
            log.warning(f"[记忆] 流水引用映射构建失败（退回纯正文写入）: {e}")
            lines, meta_recs = [], []
            for m in in_msgs:
                ts = str(m.get("ts", ""))[11:16] or now.strftime("%H:%M")
                lines.append(f"[{ts}] {nick}: {m.get('message','')}")
            for t in out_texts:
                ts = now.strftime("%H:%M")
                lines.append(f"[{ts}] {self.self_name}: {t}")
        if not lines:
            return
        head = ""
        # 仅"本进程当天首次写入"才探测分节头，避免每轮回扫
        if self._archive_day != today:
            if self._last_section_day(path) != today:
                try:
                    blank = (not path.exists()) or path.stat().st_size == 0
                except Exception:
                    blank = False
                head = ("" if blank else "\n") + f"## {today}\n\n"
            self._archive_day = today
        try:
            with open(path, "a", encoding="utf-8", newline="\r\n") as f:
                f.write(head + "\n".join(lines) + "\n")
        except Exception as e:
            log.warning(f"[记忆] 存档失败: {e}")
            return
        try:
            mtrace.append_flow_meta(path, meta_recs)
        except Exception as e:
            log.warning(f"[记忆] 流水引用映射写入失败（不影响正文）: {e}")

    def archive_outbound(self, user_id, out_texts):
        """主动消息存档: 只存档、不触发总结计数(对方没说话, 总结无新料)。"""
        if not out_texts:
            return
        try:
            self.archive_exchange(user_id, [], out_texts)
        except Exception as e:
            log.warning(f"[记忆] 主动消息存档失败: {e}")

    # ---------------- 手机端补喂（B 方案，2026-09-20）----------------
    def feed_mobile_backlog(self, user_id, hist_paths, tail=200):
        """补齐手机端(19078)写入的对话。

        背景：web_chat_server.py 只写档案、不直接调 feed；桌面 sim 会把未回复的
        src=mobile 消息代发并走 feed。补喂是兜底路径，用于桌面没接上/重启等场景。
        两条路径都处理同一 seq 会重复，因此用 memory_state.mobile_ingested 做跨路径幂等：
        feed 先处理过的 seq，补喂跳过；补喂先处理的 seq，feed 不再写入缓冲。
        游标找不到（档案轮转/换文件）时只重建游标、不补历史，避免把陈年记录灌进缓冲。
        """
        if not self._mem_path or not self.enabled:
            return 0
        recs = []
        for hp in hist_paths:
            try:
                _part = _read_jsonl_tail(Path(hp), tail * 3, tail) or []   # 多读点再截
                for _r in _part:
                    if isinstance(_r, dict):
                        _r["_hist_file"] = Path(hp).name          # 溯源用：记录来自哪份 jsonl
                recs.extend(_part)
            except Exception as e:
                log.warning(f"[记忆] 手机端补喂读取失败({Path(hp).name}): {e}")
        # 配角气泡（speaker 记录）永不进沉淀（留档 Q17）
        recs = [r for r in recs if not r.get("speaker")]
        if not recs:
            return 0
        recs.sort(key=lambda r: str(r.get("ts") or ""))
        mob = [r for r in recs if str(r.get("src") or "") == "mobile"]
        if not mob:
            return 0
        cur = getattr(self, "_mobile_cursor", None)
        idx = None
        if cur:
            for i, r in enumerate(mob):
                if str(r.get("seq") or "") == str(cur):
                    idx = i
        if cur is None or idx is None:
            self._mobile_cursor = str(mob[-1].get("seq") or "")
            self._save_state()
            log.info(f"[记忆] 手机端补喂: 重建游标（不补历史，防重复灌入；当前 mobile 记录 {len(mob)} 条）")
            return 0
        new = mob[idx + 1:]
        if not new:
            return 0
        ins, outs, outs_meta = [], [], []
        skipped = 0
        for r in new:
            key = self._mobile_key(r)
            if key in self._mobile_ingested:
                skipped += 1
                continue                      # feed 已经处理过这条手机入站，补喂只做兜底
            self._remember_mobile_key(key)
            text = str(r.get("message") or "").strip()
            if not text:
                continue
            if str(r.get("direction")) == "in":
                if self._is_forget(text):
                    log.info(f"[记忆] 手机端补喂: 豁免命中, 跳过 {text[:24]}")
                    continue
                ins.append({"message": text, "seq": r.get("seq"), "ts": r.get("ts"),
                            "message_id": r.get("message_id"), "world": r.get("world"),
                            "src": r.get("src"), "_hist_file": r.get("_hist_file")})
            else:
                outs.append(text)
                outs_meta.append({"message": text, "seq": r.get("seq"), "ts": r.get("ts"),
                                  "message_id": r.get("message_id"), "world": r.get("world"),
                                  "src": r.get("src"), "_hist_file": r.get("_hist_file")})
        if skipped:
            log.info(f"[记忆] 手机端补喂: 跳过已由 feed 处理的手机记录 {skipped} 条")
        if ins or outs:
            nick = self.nick_of(user_id)
            try:
                self.archive_exchange(user_id, ins, outs, out_refs=outs_meta)   # 补流水档
            except Exception as e:
                log.warning(f"[记忆] 手机端补喂存档失败: {e}")
            with self._buf_lock:                     # M2：append 与 in_count 进同一临界区（写方互斥）
                self._aligned_buf_meta()
                for m in ins:
                    self.today_buf.append(f"[{nick}] {m['message']}")
                    self._buf_meta.append(self._in_buf_meta(
                        m, user_id, local_now().strftime("%Y-%m-%d"), nick=nick))
                for i, x in enumerate(outs):
                    self.today_buf.append(f"[{self.self_name}] {x}")
                    self._buf_meta.append(self._out_buf_meta(
                        outs_meta[i] if i < len(outs_meta) else None, x))
                self.in_count += len(ins)
            log.info(f"[记忆] 手机端补喂: 入站 {len(ins)} / 出站 {len(outs)} 条（缓冲累计 {self.in_count} 条入站）")
            hours = (time.time() - self.last_summary_ts) / 3600
            _in_cd = (time.time() - getattr(self, "_sum_fail_at", 0)) < 600   # 失败冷却 10 分钟
            if not _in_cd and (self.in_count >= self.trigger_msgs or hours >= self.trigger_hours):
                log.info(f"[记忆] 触发大总结(含手机端补喂): {self.in_count}条入站 / {hours:.1f}h")
                self._q.put(("full", None))
        self._mobile_cursor = str(new[-1].get("seq") or "")
        self._save_state()
        return len(ins) + len(outs)   # 实际补喂条数（不含被豁免跳过的）

    # ---------------- 过滤 ----------------
    def _is_forget(self, text):
        return any(ph in text for ph in FORGET_PHRASES)

    def _is_blocked(self, text):
        if not text:
            return False
        if ID_CARD_RE.search(text):
            return True
        return any(w in text for w in self.block_words)

    def _is_valuable(self, text):
        return any(k in text for k in self.value_keywords)

    def _small_extra(self):
        """小总结要喂的料：自上次总结以来的**整段新窗口**。

        2026-12-07：以前只喂 `hot`（他命中关键词的那几句），上下文是残的 ——
        实测 12-06 20:59 / 23:40 两次高价值小总结都这么跑，沉淀拿到的不是对话、是几句话。
        这里改成按游标切 today_buf 的新增段（大总结清空缓冲时游标归零，不会重喂旧料）。
        """
        try:
            with self._buf_lock:
                start = max(0, min(int(getattr(self, "_small_cursor", 0) or 0), len(self.today_buf)))
                lines = list(self.today_buf[start:])
        except Exception:
            lines = []
        if not lines:
            lines = list(self.today_buf[-300:])
        return lines[-300:] or None

    # ---------------- 2) feed: 归档 + 入队(不阻塞) ----------------
    def _settle_overdue_pending(self):
        """跨天维护：把已过 due 的约定在数据层结算为 expired。

        召回层已无条件过滤过期节点（memory_network._is_active），
        这里补数据层状态，避免 pending 永远停留在“未完成”里。
        失败只记日志，不影响对话。
        """
        try:
            net_s = getattr(self, "_net_path", "") or ""
            net = Path(net_s) if net_s else (Path(self.persona_dir).parent / "记忆" / "记忆网络.json")
            if not net.exists():
                return
            r = settle_overdue_pending(net, dry_run=False)
            if r.get("changed"):
                log.info("[记忆] 过期约定结算: %s", r.get("ids"))
        except Exception as e:
            log.warning("[记忆] 过期约定结算失败: %s", e)

    def feed(self, user_id, in_msgs, out_texts, memorable=False,
             state_changed=False, mood_present=False, mood_weight=""):
        # 手机入站可能已经由 feed_mobile_backlog 补喂过；按 seq 先做一次跨路径幂等过滤，
        # 避免桌面代发路径与 60s 补喂路径各写一遍（2026-12-06）。
        keep_in = []
        mobile_keys = []
        for m in in_msgs:
            t = str(m.get("message", "")).strip()
            if str(m.get("src") or "") == "mobile":
                key = self._mobile_key(m)
                if key in self._mobile_ingested:
                    log.info(f"[记忆] feed: 跳过已补喂的手机消息 {key}")
                    continue
                mobile_keys.append(key)
            if t and self._is_forget(t):
                log.info(f"[记忆] 豁免命中, 本条不沉淀: {t[:30]}")
                continue
            keep_in.append(m)
        self.archive_exchange(user_id, keep_in, out_texts)
        today = local_now().strftime("%Y-%m-%d")
        if today != self._today:
            self.small_count = 0
            self._memorable_streak = 0
            self._strong_count = 0
            self._today = today
            self._save_state()
            log.info("[记忆] 跨天重置: 仅重置每日配额（缓冲与计时器保留，闸门自然滚动）")
        if not self._mem_path or not self.enabled:
            return None
        # 数据层结算每天只做一次；覆盖“进程启动当天”和“跨天”两种情况。
        # 召回层本身无条件过滤过期节点，这里只负责把 pending 状态落到数据里。
        if getattr(self, "_settle_date", "") != today:
            self._settle_date = today
            self._settle_overdue_pending()
        nick = self.nick_of(user_id)
        with self._buf_lock:                         # M2：append 与 in_count 进同一临界区（写方互斥）
            self._aligned_buf_meta()
            for m in keep_in:
                self.today_buf.append(f"[{nick}] {m.get('message','')}")
                self._buf_meta.append(self._in_buf_meta(m, user_id, today, nick=nick))
            self.in_count += len(keep_in)
            for t in out_texts:
                self.today_buf.append(f"[{self.self_name}] {t}")
                self._buf_meta.append(self._out_buf_meta(None, t))
        if mobile_keys:
            for key in mobile_keys:
                self._remember_mobile_key(key)
            self._save_state()                       # 持久化，防重启后补喂再把同一条灌进来
        now = time.time()
        hours = (now - self.last_summary_ts) / 3600
        # 2026-12-07：触发判据换成代码类目计数（见 xlib/importance 顶部说明）。
        #   memorable 自评保留为其中一格，但**取消"连续 2 轮"**：它把单轮命中率平方，
        #   实测 67 轮只吐 1 次 true ⇒ 该路径触发 0 次。streak 只留日志，不再当闸门。
        prev_streak = getattr(self, '_memorable_streak', 0)
        self._memorable_streak = (prev_streak + 1) if memorable else 0
        if memorable:
            log.info(f"[记忆] memorable=True (累计 {self._memorable_streak} 轮)")
        elif prev_streak > 0:  # streak 被重置时也持久化，防重启后恢复旧值误触
            self._save_state()

        _imp = None
        if self._imp_enabled:
            _imp = _imp_score(
                [str(m.get("message", "")) for m in keep_in], out_texts,
                memorable=memorable,
                state_changed=state_changed,
                mood_present=mood_present,
                mood_weight=mood_weight,
                cfg=self._imp_cfg,
            )
            log.info("[重要] n=%d cats=%s strong=%s detail=%s",
                     _imp["n"], "/".join(_imp["cats"]) or "-", _imp["strong"],
                     _imp["detail"] or "-")

        # 2026-10-06：总结失败后冷却 10 分钟 —— 否则缓冲没清 + 每条新消息都再触发一次，
        #   一夜连炸 32 次（10-05 22:00~24:00），钱烧了、记忆还是没沉淀。
        _in_cd = (time.time() - getattr(self, "_sum_fail_at", 0)) < 600
        if not _in_cd and (self.in_count >= self.trigger_msgs or hours >= self.trigger_hours):
            log.info(f"[记忆] 触发大总结: {self.in_count}条入站 / {hours:.1f}h")
            self._q.put(("full", None))
            return None
        # 小总结两条路径：代码判据（强信号 / 单轮类目达标）→ 判据关闭时的旧 memorable（兼容回滚）
        #   → 关键词兜底（覆盖无关键词重事）。窗口通道 2026-12-07 删除：回放 68 轮它没触发过一次。
        _quota_ok = self.small_count < self.small_per_day
        # 2026-12-07：强信号单独配额 —— 弱信号白天把 5 次烧完后，晚上的真承诺不能被名额挡在门外
        _strong_ok = bool(_imp and _imp.get("strong")) and self._strong_count < self.strong_per_day
        if _quota_ok or _strong_ok:
            _do, _why = (False, "")
            if _imp is not None:
                _do, _why = _imp_decide(_imp, cfg=self._imp_cfg)
                # 只有强信号可以不等 15 分钟（承诺必须当场落）；其余一律守闸门防连炸
                _weak = not _imp["strong"]
                if _do and _weak and (now - self.last_summary_ts) < self.small_after_min * 60:
                    _do, _why = False, ""
                if _do and not _quota_ok and not _imp["strong"]:
                    _do, _why = False, ""       # 配额用完时，只有强信号还能进门
                if _do:
                    _extra = self._small_extra()
                    self.small_count += 1
                    if _imp["strong"] and not _quota_ok:
                        # 只有"配额已用完、靠强信号破例进门"才占强配额；
                        # 否则 20 轮压测里强#5/3 这种越界数字只是没意义的日志噪音。
                        self._strong_count += 1
                    self._save_state()
                    log.info(f"[记忆] 判据触发小总结 #{self.small_count}/{self.small_per_day}"
                             f"（破例强#{self._strong_count}/{self.strong_per_day}）← {_why}")
                    self._q.put(("small", _extra))
                    return None
            # 判据关闭时的兼容路径（旧逻辑，便于 A/B 回滚）
            if (not self._imp_enabled) and memorable and self._memorable_streak >= 2:
                self.small_count += 1
                self._save_state()
                log.info(f"[记忆] memorable连续触发小总结 #{self.small_count}/{self.small_per_day}")
                self._q.put(("small", None))
                return None
            # 关键词兜底（原逻辑保留）：仍守 15 分钟闸门
            if (now - self.last_summary_ts) >= self.small_after_min * 60:
                hot = [f"[{nick}] {m.get('message','')}" for m in keep_in
                       if self._is_valuable(str(m.get('message','')))]
                if hot:
                    self.small_count += 1
                    self._save_state()
                    log.info(f"[记忆] 高价值小总结 #{self.small_count}/{self.small_per_day}")
                    self._q.put(("small", hot))
        return None

    # ---------------- 2.5) 中期记忆（甲·梗概式 v2.1, 2026-09-30） ----------------
    # 用途=语料不是报备：写「已闭合天」的碎片便签（谁说了啥/什么梗/说好啥），不是日报。
    # 只搭沉淀流程：不新增 API 调用；幂等（区里没有昨天日期才写）；代码拼日期、模型只写内容；
    # 代码滚动保留最近 5 天；原料=昨天整天流水档、每条截 60 字。
    # 见工程文档 · 中期记忆-梗概式-工程步骤-20260929 §4/§5。
    _MIDMEM_SECTION = "最近几天"
    _MIDMEM_DAYS = 5          # 保留最近 5 天（更早直接丢，交给记忆网络召回）
    _MIDMEM_PER_DAY = 3       # 每天 ≤3 条（昨天定稿用）
    _MIDMEM_PER_DAY_TODAY = 5 # “今天”层条数上限（今天一天多滚几次、兜“一下午”，比昨天宽）
    _MIDMEM_LINE_MAX = 150    # 每条 ≤150 字（2026-12-06：事件记录，保留事件要素，不抄聊天原话）
    _MIDMEM_RAW_CUT = 60      # 原料每条截 60 字（S2 已拍：全喂+截断）
    _MIDMEM_STRUCTURED = True # 2026-12-06：自然叙述事件抽取；失败时回退旧提示词

    def _midmem_take_day(self, date_str):
        """取流水档某天原文（每条截 60 字），每行前带稳定 `[ref=key:seq]` 消息引用标记。
        无该日分节 → None。"""
        return _midmem_take_day_impl(self, date_str)

    def _midmem_take_yesterday(self):
        """取昨天一整天流水档原文（每条截 60 字 + 引用标记）。无昨天节 → None。"""
        y = (local_now() - timedelta(days=1)).strftime("%Y-%m-%d")
        try:
            return _midmem_take_day_impl(self, y)
        except Exception as e:
            log.warning(f"[记忆] 中期记忆·流水档读取失败: {e}")
            return None

    def _midmem_take_today(self):
        """取今天到目前为止的流水档原文（每条截 60 字 + 引用标记）。无今天分节 → None。"""
        y = local_now().strftime("%Y-%m-%d")
        try:
            return _midmem_take_day_impl(self, y)
        except Exception as e:
            log.warning(f"[记忆] 中期记忆·今天流水读取失败: {e}")
            return None

    def _midmem_gen(self, y_full, weekday, raw, per_day=None, day_label="昨天", return_meta=False):
        """生成原始事件条目（≤N 条、每条 ≤150 字、保留事件要素、互动上下文与情绪值）。
        原始事件是后续记忆沉淀的原材料，不是最终记忆：先把对话还原成“发生了什么”，
        再围绕事件核心写成有细节的事件记录；不做逐句转写，但允许保留关键原话钩子。
        默认返回清洗后的内容列表（不含日期前缀）；模型没产出 → []。
        return_meta=True 时返回 [{"line": 事件行, "msg_refs": [合法消息引用]}]。
        参数化（2026-10-26 暂存区当天滚动）：per_day=今天层条数上限；day_label=今天/昨天。"""
        if per_day is None:
            per_day = self._MIDMEM_PER_DAY

        def _finish(lines, metas=None):
            if return_meta:
                return metas if metas is not None else [{"line": s, "msg_refs": []} for s in lines]
            return lines

        if getattr(self, "_MIDMEM_STRUCTURED", True):
            try:
                try:
                    _raw_items = generate_event_records(
                        self.provider, y_full, weekday, raw,
                        per_day=per_day, line_max=self._MIDMEM_LINE_MAX, return_meta=True)
                except TypeError as _te:
                    if "return_meta" not in str(_te):
                        raise
                    _raw_items = generate_event_records(
                        self.provider, y_full, weekday, raw,
                        per_day=per_day, line_max=self._MIDMEM_LINE_MAX)
                _out, _meta = [], []
                for it in (_raw_items or []):
                    if isinstance(it, dict):
                        t = it.get("line") or it.get("text") or ""
                        refs = mtrace.normalize_ref_list(it.get("msg_refs"),
                                                         allowed=set(mtrace.extract_refs(raw)))
                    else:
                        t, refs = it, []
                    s = str(t or "").strip().lstrip("-·*•\u3000").strip()
                    if not s or len(s) < 4:
                        continue
                    try:
                        s = anchor_rel_time(s, y_full)
                    except Exception:
                        log.warning("[_midmem_gen] 结构化事件时间锚定失败", exc_info=True)
                    if len(s) > self._MIDMEM_LINE_MAX:
                        s = s[:self._MIDMEM_LINE_MAX].rstrip("，。、；")
                    _out.append(s)
                    _meta.append({"line": s, "msg_refs": refs})
                return _finish(_out, _meta)
            except Exception as e:
                log.warning("[记忆] 结构化事件抽取失败，回退旧提示词: %s", e)
        sysp = render_prompt(load_prompt_block("原始事件·旧提示词"),
                             per_day=per_day, line_max=self._MIDMEM_LINE_MAX)
        userp = render_prompt(
            load_prompt_block("原始事件·中期用户段"),
            day_label=day_label,
            date=y_full,
            weekday=weekday,
            raw=raw,
            per_day=per_day,
            line_max=self._MIDMEM_LINE_MAX,
            raw_cut=self._MIDMEM_RAW_CUT,
        )
        try:
            raw_out = call_api(self.provider,
                               [{"role": "system", "content": sysp},
                                {"role": "user", "content": userp}],
                               0.7, 1200, json_mode=False, thinking=False)   # 纯文本产出，不走 json_object
        except Exception as e:
            log.warning(f"[记忆] 中期记忆·生成失败: {e}")
            return []
        lines = []
        for l in raw_out.splitlines():
            t = l.strip().lstrip("-·*•\u3000").strip()
            if not t or t.startswith("##") or len(t) < 4:
                continue
            t = re.sub(r"\s*（\d+\s*字）\s*$", "", t).strip()       # 剥样本里的（25 字）尾巴
            t = re.sub(r"^\d{2}-\d{2}\s*周[一二三四五六日]?\s*[：:]\s*", "", t).strip()  # 模型自作主张写日期
            # S4（2026-09-30）：清洗层兜底 —— 原话/产出里带的相对时间词换成具体日期，过一天也不失真
            # 2026-10-02 锚定收口：统一调 xlib.common.anchor_rel_time（行为不变，只统一来源；基准=y_full=昨天）
            try:
                t = anchor_rel_time(t, y_full)
            except Exception:
                log.warning("[_midmem_gen] 静默异常（原 except: pass）", exc_info=True)
            if len(t) > self._MIDMEM_LINE_MAX:
                t = t[:self._MIDMEM_LINE_MAX].rstrip("，。、；")
            lines.append(t)
            if len(lines) >= per_day:
                break
        return _finish(lines)

    @staticmethod
    def _midmem_dedup(new_items, existing_items):
        """P0-B（2026-10-13 历史注入时间分层）梗概写入前判重（在 _midmem_tick 调，此处读得到整个区）。
        新条目 vs 同区既有条目（去日期/星期/主体后比正文）：
          · 相似度≥0.85 或 公共片段≥8字 ⇒ 覆盖：用新条目替换那条既有条目
                                        （同样带信息保护：新更短则保旧正文、只换日期）
          · 相似度≥0.55 或 公共片段≥5字 ⇒ 中档并线：新正文≥旧正文则整行替换（含新日期）；
                                                            否则只把旧行日期前缀更新为新日期（保住旧正文）
          · 否则 ⇒ 追加
        返回 (final_items, n_over, n_mid)。
        ⛔ 相似度与公共片段**两条并用**（实测换个说法相似度会掉到 0.45<0.55，只靠相似度会漏）。
        ⚠️ P0-1（2026-10-13 回修单）：中档原为「跳过（不写）」⇒ 同模式条目日期永远停在首次那天、
           幂等守卫失效（每次沉淀重调 LLM）。改为「覆盖」后，新日期落盘 ⇒ 幂等恢复。"""
        def _body(s):
            s = str(s or "").strip().lstrip("-·*•\u3000").strip()
            s = re.sub(r"^\d{2}-\d{2}\s*", "", s)
            s = re.sub(r"^周[一二三四五六日]?\s*[：:]\s*", "", s)
            s = re.sub(r"^\[(?:我|他|我们)\]\s*", "", s)
            return s.strip()

        def _lcs(a, b):
            best = ""
            for i in range(len(a)):
                for j in range(i + len(best) + 1, len(a) + 1):
                    if a[i:j] in b:
                        best = a[i:j]
                    else:
                        break
            return best

        def _split_prefix(s):
            # P0-1：拆出「- MM-DD 周X：」日期前缀与正文（正文不匹配日期格式时前缀取空）。
            m = re.match(r"^(-\s*\d{2}-\d{2}[^：:]*[：:])\s*(.*)$", str(s or ""))
            if m:
                return m.group(1), m.group(2)
            return "", str(s or "").strip()

        final = list(existing_items)
        n_over = n_mid = 0
        for n in new_items:
            nb = _body(n)
            over_i = mid_i = None
            for idx, e in enumerate(final):
                eb = _body(e)
                if not eb or not nb:
                    continue
                _sim = SequenceMatcher(None, nb, eb).ratio()
                _sub = len(_lcs(nb, eb))
                if _sim >= 0.85 or _sub >= 8:
                    over_i = idx
                    break
                if mid_i is None and (_sim >= 0.55 or _sub >= 5):
                    mid_i = idx
            if over_i is not None:
                # P0-3（2026-10-13 回修单）：覆盖档与中档**共用同一段信息保护** ——
                #   新正文≥旧正文 ⇒ 整行替换成新条目（含新日期）；
                #   否则 ⇒ 只把旧行日期前缀更新为新日期（旧正文更全，保住）。
                _pn = _split_prefix(n)[0]
                _pe, _pe_body = _split_prefix(final[over_i])
                if len(nb) >= len(_body(final[over_i])):
                    final[over_i] = n
                else:
                    final[over_i] = (_pn or _pe) + _pe_body
                n_over += 1
            elif mid_i is not None:
                # P0-1（2026-10-13 回修单）：中档由「跳过」改「覆盖」，覆盖时保护信息量 ——
                #   新正文≥旧正文 ⇒ 整行替换成新条目（含新日期）；
                #   否则 ⇒ 只把旧行日期前缀更新为新日期（旧正文更全，保住）。
                _pn = _split_prefix(n)[0]
                _pe, _pe_body = _split_prefix(final[mid_i])
                if len(nb) >= len(_body(final[mid_i])):
                    final[mid_i] = n
                else:
                    final[mid_i] = (_pn or _pe) + _pe_body
                n_mid += 1
            else:
                final.append(n)            # 追加
        return final, n_over, n_mid

    def _current_carrier(self):
        """按 UI 当前模式给池子条目补载体：sim_face=当面，其余（online/sim_phone）=线上。"""
        try:
            p = Path(__file__).resolve().parent / "memories" / "ui_prev_mode.json"
            if p.exists():
                _m = str((json.loads(p.read_text(encoding="utf-8")) or {}).get("mode") or "")
                if _m == "sim_face":
                    return "当面"
        except Exception:
            log.warning("[记忆] 当前载体读取失败，按线上兜底", exc_info=True)
        return "线上"

    def _midmem_tick(self):
        """对话沉淀 → 原始事件池（2026-12-04 改造）。

        旧逻辑（按天滚动、整体覆盖 最近几天.md、5 天截尾）已废弃：
        池子是只增不改的原料层，滚动/归档交给入网后台。
        这里只做增量：当天流水已处理到第几行记在 .midmem_cursor（跨天自动归零），
        每次只取新增的行去抽条，抽出来直接追加进池子。
        """
        if not self._midmem_path:
            return False
        from xlib.event_pool import append as _pool_append
        from xlib.event_pool import coerce_entry as _coerce
        now = local_now()
        today = now.strftime("%Y-%m-%d")
        raw_all = self._midmem_take_today()
        if not raw_all:
            return False
        lines = [l for l in raw_all.splitlines() if l.strip()]
        cur_p = Path(self._midmem_path).parent / ".midmem_cursor"
        try:
            cur = json.loads(cur_p.read_text(encoding="utf-8"))
            if not isinstance(cur, dict):
                cur = {}
        except Exception:
            cur = {}
        n = int(cur.get(today) or 0)
        if len(lines) <= n:
            return False
        fresh = lines[n:][-80:]          # 一次最多喂 80 行，防 prompt 爆
        weekday = "周" + "一二三四五六日"[now.weekday()]
        try:
            out = self._midmem_gen(today, weekday, "\n".join(fresh),
                                   per_day=self._MIDMEM_PER_DAY_TODAY, day_label="今天",
                                   return_meta=True)
        except TypeError as _te:
            if "return_meta" not in str(_te):
                raise
            out = self._midmem_gen(today, weekday, "\n".join(fresh),
                                   per_day=self._MIDMEM_PER_DAY_TODAY, day_label="今天")
        if not out:
            return False
        _lines, _pairs = [], []
        _carrier = self._current_carrier() if hasattr(self, "_current_carrier") else "线上"
        for it in out:
            if isinstance(it, dict):
                t = it.get("line") or it.get("text") or ""
                refs = mtrace.normalize_ref_list(it.get("msg_refs"))
            else:
                t, refs = it, []
            _d, _l = _coerce(t, today, default_time=now.strftime("%H:%M"),
                             default_carrier=_carrier)
            if _l:
                _lines.append(_l)
                _pairs.append({"line": _l, "msg_refs": refs})
        if not _lines:
            return False
        _pool_append(self._midmem_path, today, _lines)
        try:
            mtrace.record_event_sources(self._midmem_path, today, _pairs, day_label="今天")
        except Exception as e:
            log.warning(f"[记忆] 原始事件来源索引写入失败（不影响入池）: {e}")
        cur[today] = len(lines)
        try:
            cur_p.write_text(json.dumps(cur, ensure_ascii=False), encoding="utf-8")
        except Exception as e:
            log.warning(f"[记忆] 沉淀游标写入失败: {e}")
        _linked = sum(1 for p in _pairs if p.get("msg_refs"))
        log.info("[记忆] 对话沉淀 → 池子 %d 条（%s 处理到第 %d 行，带消息引用 %d 条）",
                 len(_lines), today, len(lines), _linked)
        return True

    def _auto_ingest_tick(self):
        """P0：在沉淀 worker 里把新池子事件归一到记忆网络。
        默认不启用；开启后首次只记 baseline，不吞历史池；写 work 副本，校验通过才提升主网络。"""
        if not self._auto_cfg.get("enabled"):
            return False
        if not self._midmem_path:
            return False
        if time.time() - self._auto_fail_at < 300:
            return False
        try:
            from memory_auto_ingest import AutoIngest
            from memory_ingest import _call_default
            from xlib.api_budget import ApiBudget
            if self._auto_runner is None:
                def _p(key, default):
                    v = str(self._auto_cfg.get(key) or "").strip()
                    if not v:
                        return Path(default)
                    v = v.replace("{ROOT}", str(ROOT))
                    p = Path(v)
                    return p if p.is_absolute() else Path(self.persona_dir) / p

                pool = Path(self._midmem_path)
                main = _p("main_net", pool.parent / "记忆网络.json")
                work = _p("work_net", main.parent / "记忆网络_auto_work.json")
                arch = _p("archive_dir", pool.parent / "原始事件-归档")
                backup = _p("backup_dir", main.parent / "备份")
                status = _p("status_path", main.parent / "auto_ingest_status.json")
                budget = ApiBudget()
                def call_fn(prompt, purpose, item_count):
                    return _call_default(
                        self.provider, budget,
                        [{"role": "system",
                          "content": load_prompt_block("通用·严格JSON").replace(
                              "{role}", "记忆入网助手")},
                         {"role": "user", "content": prompt}],
                        purpose, item_count)
                self._auto_runner = AutoIngest(
                    main, pool, work, arch, backup, status,
                    call_fn=call_fn, budget=budget,
                    apply=bool(self._auto_cfg.get("apply", True)),
                    min_events=int(self._auto_cfg.get("min_events", 2)),
                    max_age_hours=float(self._auto_cfg.get("max_age_hours", 2.0)),
                    min_interval_seconds=int(self._auto_cfg.get("min_interval_minutes", 10)) * 60,
                    cap=int(self._auto_cfg.get("cap", 30)),
                    size=int(self._auto_cfg.get("size", 10)),
                    min_source_coverage=float(self._auto_cfg.get("min_source_coverage", 0.8)),
                    baseline_on_first=bool(self._auto_cfg.get("baseline_on_first", True)),
                    daily_quota=int(self._auto_cfg.get("daily_node_quota", 8) or 0),
                    log=lambda msg: log.info("%s", msg))
            result = self._auto_runner.tick()
            try:
                job_record("auto_ingest", True, None,
                           bool(result.get("promoted")), str(result.get("trigger") or ""))
            except Exception:
                log.warning("[自动入网] job_record 失败", exc_info=True)
            return bool(result.get("promoted"))
        except Exception as e:
            self._auto_fail_at = time.time()
            log.warning("[自动入网] tick 失败，5 分钟内不重试: %s", e, exc_info=True)
            return False

    def _daily_lifecycle_tick(self):
        """P1：daily 在 ≥3 个不同会话强命中后延长 expire_at（不改 kind/who）。"""
        if not self._daily_cfg.get("enabled", True):
            return False
        if not self._midmem_path:
            return False
        if time.time() - self._daily_fail_at < 300:
            return False
        try:
            from memory_daily_lifecycle import extend_daily_expire
            pool = Path(self._midmem_path)
            main = pool.parent / "记忆网络.json"
            ledger = pool.parent / "daily_sessions.json"
            backup = pool.parent / "备份"
            if not ledger.exists():
                return False
            stats = extend_daily_expire(
                main, ledger, backup_dir=backup,
                min_sessions=int(self._daily_cfg.get("min_sessions", 3)),
                extend_days=int(self._daily_cfg.get("extend_days", 30)),
                log=lambda msg: log.info("%s", msg))
            try:
                job_record("daily_lifecycle", True, None,
                           bool(stats.get("extended")), ",".join(stats.get("extended") or []))
            except Exception:
                log.warning("[daily回流] job_record 失败", exc_info=True)
            return bool(stats.get("extended"))
        except Exception as e:
            self._daily_fail_at = time.time()
            log.warning("[daily回流] tick 失败，5 分钟内不重试: %s", e, exc_info=True)
            return False

    def _memory_maintenance_tick(self, force=False):
        """第一阶段：主网软上限归档 + 备份轮转（默认每 24h 一次，异常不阻塞聊天）。"""
        if not self._maint_cfg.get("enabled", False):
            return False
        if not getattr(self, "_net_path", ""):
            return False
        net = Path(self._net_path)
        if not net.exists():
            return False
        if time.time() - getattr(self, "_maint_fail_at", 0.0) < 300:
            return False
        interval_h = float(self._maint_cfg.get("interval_hours", 24) or 0)
        if not force and interval_h > 0 and self._maint_last_ts \
                and (time.time() - self._maint_last_ts) < interval_h * 3600:
            return False
        try:
            from memory_lifecycle import run_maintenance
            res = run_maintenance(
                net,
                archive_path=net.parent / "记忆网络-archive.json",
                state_dir=Path(__file__).resolve().parent / "memories",
                backup_dir=net.parent / "备份",
                soft_cap=int(self._maint_cfg.get("soft_cap", 600) or 0),
                daily_grace=int(self._maint_cfg.get("daily_grace_days", 7) or 7),
                trivia_days=int(self._maint_cfg.get("trivia_days", 90) or 90),
                keep_recent=int(self._maint_cfg.get("backup_keep_recent", 30) or 30),
                keep_daily=int(self._maint_cfg.get("backup_keep_daily", 14) or 14),
                dry_run=False,
            )
            self._maint_last_ts = time.time()
            self._maint_fail_at = 0.0
            rot = res.get("backup_rotation") or {}
            detail = ("moved=%d cap=%d before=%d after=%d backups_kept=%s backups_deleted=%s"
                      % (res.get("moved", 0), res.get("moved_cap", 0),
                         res.get("before", 0), res.get("after", 0),
                         rot.get("kept", "-"), rot.get("deleted", "-")))
            try:
                job_record("memory_maintenance", True, None, True, detail)
            except Exception:
                log.warning("[记忆维护] job_record 失败", exc_info=True)
            log.info("[记忆维护] 归档 %d 条（%s），活跃 %d→%d，备份 kept=%s deleted=%s",
                     res.get("moved", 0), ",".join(res.get("reasons") or []) or "-",
                     res.get("before", 0), res.get("after", 0),
                     rot.get("kept", "-"), rot.get("deleted", "-"))
            return True
        except Exception as e:
            self._maint_fail_at = time.time()
            log.warning("[记忆维护] 失败，5 分钟内不重试: %s", e, exc_info=True)
            return False

    def _weekly_compact_tick(self, force=False):
        """第二阶段：每周确定性合并/压缩（只动 origin=auto 的重复节点，无 LLM）。"""
        if not self._weekly_cfg.get("enabled", False):
            return False
        if not getattr(self, "_net_path", ""):
            return False
        net = Path(self._net_path)
        if not net.exists():
            return False
        if time.time() - getattr(self, "_weekly_fail_at", 0.0) < 300:
            return False
        interval_d = float(self._weekly_cfg.get("interval_days", 7) or 0)
        if not force and interval_d > 0 and self._weekly_last_ts \
                and (time.time() - self._weekly_last_ts) < interval_d * 86400:
            return False
        try:
            from memory_weekly import run_weekly_compact
            res = run_weekly_compact(
                net,
                archive_path=net.parent / "记忆网络-archive.json",
                backup_dir=net.parent / "备份",
                dry_run=False,
                max_gap_days=int(self._weekly_cfg.get("max_gap_days", 7) or 7),
                min_note_sim=float(self._weekly_cfg.get("min_note_sim", 0.82)),
                min_title_sim=float(self._weekly_cfg.get("min_title_sim", 0.82)),
                log=lambda msg: log.info("%s", msg),
            )
            self._weekly_last_ts = time.time()
            self._weekly_fail_at = 0.0
            if res.get("merged"):
                try:
                    from xlib.chain_events import EVENTS_FILE, sync_from_net
                    sync_from_net(net, EVENTS_FILE)
                except Exception as e:
                    log.warning("[周合并] 链条同步失败（主网络已更新）: %s", e)
            detail = ("clusters=%d merged=%d before=%d after=%d errors=%d"
                      % (res.get("clusters", 0), res.get("merged", 0),
                         res.get("nodes_before", 0), res.get("nodes_after", 0),
                         len(res.get("errors") or [])))
            try:
                job_record("memory_weekly", True, None, bool(res.get("merged")), detail)
            except Exception:
                log.warning("[周合并] job_record 失败", exc_info=True)
            log.info("[周合并] %s", detail)
            return bool(res.get("merged"))
        except Exception as e:
            self._weekly_fail_at = time.time()
            log.warning("[周合并] 失败，5 分钟内不重试: %s", e, exc_info=True)
            return False

    def _handnote_tick(self, force=False):
        """手记整理：每 7 天用最近记忆生成 0~2 条第一人称主观记录，只追加不改写。"""
        if not self._hand_cfg.get("enabled", False):
            return False
        if not getattr(self, "_net_path", ""):
            return False
        net = Path(self._net_path)
        if not net.exists():
            return False
        if time.time() - getattr(self, "_hand_fail_at", 0.0) < 300:
            return False
        interval_d = float(self._hand_cfg.get("interval_days", 7) or 0)
        if not force and interval_d > 0 and self._hand_last_ts \
                and (time.time() - self._hand_last_ts) < interval_d * 86400:
            return False
        try:
            from memory_handnote import generate_handnotes
            from xlib.llm import load_aux_provider
            from xlib.api_budget import ApiBudget
            provider = load_aux_provider()
            budget = ApiBudget()
            def call_fn(prompt, purpose, item_count):
                return budget.call(
                    provider,
                    [{"role": "system",
                      "content": render_prompt(load_prompt_block("通用·严格JSON"),
                                               role="手记整理助手")},
                     {"role": "user", "content": prompt}],
                    0.35, 1200, purpose=purpose, item_count=item_count,
                    json_mode=True, thinking=False)
            res = generate_handnotes(
                net, net.parent / "手记.md", call_fn=call_fn, now=local_now(),
                recent_days=int(self._hand_cfg.get("recent_days", 14) or 14),
                max_notes=int(self._hand_cfg.get("max_notes", 2) or 2),
                log=lambda msg: log.info("%s", msg))
            if res.get("error"):
                raise RuntimeError(str(res.get("error")))
            self._hand_last_ts = time.time()
            self._hand_fail_at = 0.0
            detail = ("candidates=%d written=%d skipped=%d"
                      % (res.get("candidates", 0), res.get("notes_written", 0),
                         res.get("skipped", 0)))
            try:
                job_record("handnote", True, None, bool(res.get("notes_written")), detail)
            except Exception:
                log.warning("[手记] job_record 失败", exc_info=True)
            log.info("[手记] %s", detail)
            return bool(res.get("notes_written"))
        except Exception as e:
            self._hand_fail_at = time.time()
            log.warning("[手记] 整理失败，5 分钟内不重试: %s", e, exc_info=True)
            return False

    def _llm_maintain_tick(self, force=False):
        """模型维护调度：每天增量 + 每周全量；由 memory.llm_maintain 控制。

        - full_interval_days 到期（默认 7 天，或无全量记录）→ mode="full"（全部节点完整给模型）；
        - 否则 interval_hours 到期（默认 24 小时）→ mode="incremental"（delta + 相关旧节点）；
        - 与管理台手动全量共享 memory_state 时间戳：手动全量后不会马上重复自动全量。
        """
        cfg = getattr(self, "_llm_cfg", {}) or {}
        if not cfg.get("enabled", False):
            return False
        if not getattr(self, "_net_path", "") or not getattr(self, "_habits_path", ""):
            return False
        net_p = Path(self._net_path)
        habits_p = Path(self._habits_path)
        if not net_p.exists() or not habits_p.exists():
            return False
        now_ts = time.time()
        # 重新读一次 state 的时间戳（管理台手动全量/其他进程可能刚写入）
        try:
            sp = getattr(self, "_state_path", None)
            if sp and Path(sp).exists():
                st = json.loads(Path(sp).read_text(encoding="utf-8"))
                self._llm_last_ts = max(float(getattr(self, "_llm_last_ts", 0) or 0),
                                        float(st.get("last_llm_maintain_ts", 0) or 0))
                self._llm_full_last_ts = max(float(getattr(self, "_llm_full_last_ts", 0) or 0),
                                             float(st.get("last_llm_full_maint_ts", 0) or 0))
        except Exception:
            pass
        if now_ts - getattr(self, "_llm_fail_at", 0.0) < 1800:
            return False
        last_ts = float(getattr(self, "_llm_last_ts", 0) or 0)
        full_ts = float(getattr(self, "_llm_full_last_ts", 0) or 0)
        full_days = float(cfg.get("full_interval_days", 7) or 0)
        full_due = bool(full_days > 0 and (full_ts <= 0 or (now_ts - full_ts) >= full_days * 86400))
        if full_due:
            mode = "full"
        else:
            interval_h = float(cfg.get("interval_hours", 24) or 0)
            if not force and interval_h > 0 and last_ts and (now_ts - last_ts) < interval_h * 3600:
                return False
            mode = "incremental"
        try:
            from memory_llm_maintain import run_maintenance, LEDGER_NAME, OUT_DIR_DEFAULT, ROOT
            out_cfg = str(cfg.get("out_dir") or "").strip()
            if out_cfg:
                op = Path(out_cfg)
                out_dir = op if op.is_absolute() else (ROOT / op)
            else:
                out_dir = OUT_DIR_DEFAULT
            res = run_maintenance(
                net_p, habits_p,
                days=int(cfg.get("days", 30) or 30),
                max_nodes=int(cfg.get("max_nodes", 160) or 160),
                max_related=int(cfg.get("max_related", 30) or 30),
                provider_name=str(cfg.get("provider") or "main"),
                dry_run=not bool(cfg.get("apply", True)),
                out_dir=out_dir, now=local_now(),
                ledger_path=net_p.parent / LEDGER_NAME,
                record_path=net_p.parent / "记忆维护记录.json",
                trigger="auto_full" if mode == "full" else "auto",
                mode=mode, log=lambda msg: log.info("%s", msg))
            if res.get("applied") is None and res.get("errors"):
                _errs = [str(x) for x in res.get("errors")[:3]]
                if any("主网没有节点" in x for x in _errs):
                    # 新实例还没积累记忆节点：当作正常跳过，不记失败、不打 traceback
                    done_ts = time.time()
                    self._llm_last_ts = done_ts
                    if mode == "full":
                        self._llm_full_last_ts = done_ts
                    self._llm_fail_at = 0.0
                    log.info("[模型维护] 主网还没有节点，本次跳过（mode=%s）", mode)
                    return True
                raise RuntimeError("; ".join(_errs))
            done_ts = time.time()
            self._llm_last_ts = done_ts
            if mode == "full":
                self._llm_full_last_ts = done_ts
            self._llm_fail_at = 0.0
            mres = (res.get("applied") or {}).get("memory") or {}
            hres = (res.get("applied") or {}).get("habits") or {}
            detail = ("mode=%s snapshot=%d delta=%d related=%d merged=%d updated=%d habits_added=%d "
                      "habits_promoted=%d habits_consolidated=%d errors=%d run=%s"
                      % (mode, len(res.get("candidates") or []), res.get("delta_count", 0), res.get("related_count", 0),
                         mres.get("merged", 0), mres.get("updated", 0),
                         hres.get("added", 0), hres.get("promoted", 0),
                         hres.get("consolidated", 0), len(res.get("errors") or []),
                         res.get("record_run_id") or "-"))
            try:
                job_record("memory_llm_maintain", True, None,
                           bool(mres.get("merged") or mres.get("updated") or hres.get("added")
                                or hres.get("promoted") or hres.get("consolidated")),
                           detail)
            except Exception:
                log.warning("[模型维护] job_record 失败", exc_info=True)
            log.info("[模型维护] %s", detail)
            try:
                self._save_state()
            except Exception:
                log.warning("[模型维护] state 保存失败", exc_info=True)
            return True
        except Exception as e:
            self._llm_fail_at = time.time()
            log.warning("[模型维护] 失败，30 分钟内不重试: %s", e, exc_info=True)
            return False

    # ---------------- 3) 异步 worker ----------------
    def _sum_worker(self):
        while True:
            kind, extra = self._q.get()
            try:
                if kind == "life":
                    _extra = extra if isinstance(extra, dict) else {}
                    slots = _extra.get("slots")
                    if not slots:
                        # 兼容旧队列/测试：int w ⇒ 每天 3 段全写
                        w = int(_extra.get("w", 1))
                        slots = []
                        for _i in range(max(1, min(3, w))):
                            _d = (local_now() - timedelta(days=_i)).strftime("%Y-%m-%d")
                            for _j in range(3):
                                slots.append((_d, _j, ("早", "午", "晚")[_j]))
                    allow_big = bool(_extra.get("allow_big", False))
                    tier = str(_extra.get("tier") or "")
                    _lf_before = 0.0
                    try:
                        _lf_before = Path(self._midmem_path).stat().st_mtime if self._midmem_path else 0.0
                    except Exception:
                        _lf_before = 0.0
                    ok = self._do_life_refresh(slots, allow_big, tier or (_LIFE_BIG_TIERS[0] if allow_big else ""))
                    if ok:
                        self.last_life_refresh_ts = time.time()
                        self._life_fail_at = 0.0
                        self._save_state()
                    else:
                        self._life_fail_at = time.time()
                        log.warning("[生活] 本次未写盘，段不推进；10 分钟后可重试（slots=%d）", len(slots))
                    self._life_inflight = False
                    try:
                        job_record("life_refresh", True, None, None,
                                   "tier=%s slots=%s" % (tier or "-", len(slots)))
                    except Exception:
                        log.warning("[_sum_worker] 静默异常（原 except: pass）", exc_info=True)
                    if self.reload_hook:
                        try:
                            self.reload_hook()
                        except Exception as e:
                            log.warning(f"[生活] 人格刷新 hook 失败: {e}")
                else:
                    _conv_n = len(self.today_buf)          # 清空前先量（供体检判断"取料是否为空"）
                    ok = self._do_summarize(kind, extra)
                    try:
                        job_record("summarize", True, _conv_n, ok, "kind=%s" % kind)
                    except Exception:
                        log.warning("[_sum_worker] 静默异常（原 except: pass）", exc_info=True)
                    if ok and self.reload_hook:
                        try:
                            self.reload_hook()
                        except Exception as e:
                            log.warning(f"[记忆] 人格刷新 hook 失败: {e}")
                    # 中期记忆：搭沉淀流程做日切检查（幂等：区里没有昨天日期才写；不新增 API 调用量级）
                    try:
                        _mw = self._midmem_tick()
                        job_record("midmem", True, None, _mw, "" if _mw else "无昨天分节/昨天没聊")
                    except Exception as e:
                        log.warning(f"[记忆] 中期记忆 tick 异常: {e}")
                        try:
                            job_record("midmem", True, 0, False, "异常: %s" % e)
                        except Exception:
                            log.warning("[_sum_worker] 静默异常（原 except: pass）", exc_info=True)
                    # P0：新池子事件自动入网（内部有 baseline/间隔/预算/提升校验）
                    try:
                        self._auto_ingest_tick()
                    except Exception:
                        log.warning("[_sum_worker] 自动入网静默异常", exc_info=True)
                    # P1：daily 生命周期回流（≥3 个不同会话强命中才延长）
                    try:
                        self._daily_lifecycle_tick()
                    except Exception:
                        log.warning("[_sum_worker] daily 回流静默异常", exc_info=True)
                    # 第一阶段：主网软上限归档 + 备份轮转（24h 一次，失败不阻塞）
                    try:
                        self._memory_maintenance_tick()
                    except Exception:
                        log.warning("[_sum_worker] 记忆维护静默异常", exc_info=True)
                    # 第二阶段：每周确定性合并/压缩（7 天一次，无 LLM）
                    try:
                        self._weekly_compact_tick()
                    except Exception:
                        log.warning("[_sum_worker] 周合并静默异常", exc_info=True)
                    # 手记：每 7 天整理一次（只追加，不改人格）
                    try:
                        self._handnote_tick()
                    except Exception:
                        log.warning("[_sum_worker] 手记整理静默异常", exc_info=True)
                    # 模型定期维护：自动合并/归并 + 写维护记录（间隔由 memory.llm_maintain 控制）
                    try:
                        self._llm_maintain_tick()
                    except Exception:
                        log.warning("[_sum_worker] 模型维护静默异常", exc_info=True)
                    # 存活体检（2026-10-04 A4）：每小时最多跑一次，异常吞掉
                    try:
                        self._health_tick()
                    except Exception:
                        log.warning("[_sum_worker] 静默异常（原 except: pass）", exc_info=True)
            except Exception as e:
                if locals().get("kind") == "life":
                    self._life_inflight = False
                    self._life_fail_at = time.time()
                self._sum_fail_at = time.time()          # 2026-10-06：失败 → 冷却 10 分钟
                log.error(f"[记忆] 总结任务异常(冷却 10 分钟内不再触发): {e}")

    # ---------------- 4) 总结主逻辑 ----------------
    def _mk_item(self, txt):
        d = local_now().strftime("%m/%d")
        # 2026-09-30 修双日期：既有记忆注入后模型自己也会带日期尾巴 → 先剥再补，保证幂等
        t = re.sub(r"[（(]\s*\d{1,2}[/-]\d{1,2}\s*[）)]\s*$", "", str(txt)).strip()
        return f"- {t}（{d}）"

    def _parse_sections_json(self, raw):
        try:
            t = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.S).strip()
            m = re.search(r"\{.*\}", t, re.S)
            if not m:
                return None
            obj = json.loads(m.group(0))
            if not isinstance(obj, dict):
                return None
            if not obj:
                # 2026-12-24：合法空结果（模型认为本批无新条目）≠ 解析失败，返回 {} 让上层安静跳过
                return {}
            secs = obj.get("sections")
            if not isinstance(secs, dict):
                return None
            out = {}
            for k, v in secs.items():
                if isinstance(v, list):
                    clean = [str(x).strip() for x in v if str(x).strip()]
                    if clean:
                        out[str(k).strip()] = clean
            # 2026-12-24：sections 存在但为空（{"sections": {}}）也视为合法无新增，不再误报解析失败
            return out
        except Exception:
            return None

    def _match_block(self, blocks, key):
        for title, body in blocks:
            if key == title:
                return title, body
        for title, body in blocks:
            if len(key) >= 3 and (key in title or title in key):
                return title, body
        return None, None

    def _clean_bullet(self, b):
        txt = _md(b)
        if not txt:
            return None
        if self._is_blocked(txt):
            log.info(f"[记忆] 红线词命中, 丢弃: {txt[:24]}")
            return None
        return txt

    def _do_summarize(self, kind, extra):
        if not self._mem_path:
            return False
        today = local_now().strftime("%Y-%m-%d")
        # 2026-12-04 记忆主库废弃：本函数不再读写 memory_file（它现在指向 原始事件.md）。
        #   事件由对话沉淀/生活刷新直接写池子；这里只负责四路长期事实
        #   （默契 / 里程碑 / 约定 / 他说的）。主库那一份读写已整体移除——
        #   否则 memory_file 指向池子后，会把池子的日期节当块结构重写、格式报废。
        header, blocks = [], []
        # 2026-12-04：默契两区独立成 他\默契.md —— 模型吐的这两个 key 要写到那个文件
        h_path = Path(self._habits_path) if getattr(self, "_habits_path", None) else None
        h_header, h_blocks, h_dirty = None, [], False
        if h_path and h_path.exists():
            try:
                h_header, h_blocks = parse_memory_blocks(h_path.read_text(encoding="utf-8", errors="ignore"))
            except Exception as e:
                log.warning(f"[记忆] 默契文件解析失败: {e}")
        # 2026-12-04：里程碑独立到 他\我们.md —— 模型吐的 key 要写到那个文件，且既有条目要喂进 prompt（防重复写）
        w_path = Path(self._we_path) if getattr(self, "_we_path", None) else None
        w_header, w_blocks, w_dirty = None, [], False
        if w_path and w_path.exists():
            try:
                w_header, w_blocks = parse_memory_blocks(w_path.read_text(encoding="utf-8", errors="ignore"))
            except Exception as e:
                log.warning(f"[记忆] 我们.md 解析失败: {e}")
        # 2026-12-04：「约定」独立到 他\约定.md —— 模型吐的 key 写那个文件，且既有条目要喂进 prompt
        p_path = Path(self._promise_path) if getattr(self, "_promise_path", None) else None
        p_header, p_blocks, p_dirty = None, [], False
        if p_path and p_path.exists():
            try:
                p_header, p_blocks = parse_memory_blocks(p_path.read_text(encoding="utf-8", errors="ignore"))
            except Exception as e:
                log.warning(f"[记忆] 约定.md 解析失败: {e}")
        # 2026-12-04：「你告诉我的事」搬到 他\他说的.md —— 同型处理
        t_path = Path(self._told_path) if getattr(self, "_told_path", None) else None
        t_header, t_blocks, t_dirty = None, [], False
        if t_path and t_path.exists():
            try:
                t_header, t_blocks = parse_memory_blocks(t_path.read_text(encoding="utf-8", errors="ignore"))
            except Exception as e:
                log.warning(f"[记忆] 他说的.md 解析失败: {e}")
        if kind == "small" and extra:
            conv = [l for l in extra if not self._is_blocked(l)]
        else:
            conv = [l for l in self.today_buf[-300:] if not self._is_blocked(l)]
        conv = [l for l in conv if l.strip()]
        if not conv:
            log.info("[记忆] 无可用对话内容, 跳过总结")
            return False
        # 2026-12-04：里程碑已搬去 我们.md，主库看不到它 ⇒ 拼进 prompt，模型才知道已有哪几条（防重复追加）。
        #   必须排在**最前**：`build_memory_system_prompt` 有 3000 字总额，排后面会被 continue 掉（实测会被丢）。
        _prompt_blocks = []
        try:
            _prompt_blocks = [(t, b) for t, b in w_blocks if "里程碑" in t]
        except Exception:
            log.warning("[记忆] 里程碑并入 prompt 失败（沉淀将看不到既有里程碑）", exc_info=True)
        try:
            # 2026-12-04：约定文件已搬出主库，同样要喂进 prompt —— 否则模型看不到还欠着什么，
            #   会把已兑现的约定重新写一遍，或漏掉该删的那条。
            _prompt_blocks += [(t, b) for t, b in p_blocks]
        except Exception:
            log.warning("[记忆] 约定并入 prompt 失败（沉淀将看不到既有约定）", exc_info=True)
        try:
            # 2026-12-04：他说的事也搬出主库 ⇒ 既有事实要喂进去，避免重复写同一条
            _prompt_blocks += [(t, b) for t, b in t_blocks]
        except Exception:
            log.warning("[记忆] 他说的并入 prompt 失败（沉淀将看不到既有事实）", exc_info=True)
        _prompt_blocks += [(t, b) for t, b in blocks]
        prompt, used = build_memory_system_prompt(
            _prompt_blocks, persona_dir=self.persona_dir,
            card_path=getattr(self, "_card_path", ""))
        log.info(f"[记忆] 总结 kind={kind} 输入 {len(conv)} 行 / 既有记忆 {used} 字符 / "
                 f"system {len(prompt)} 字符（含设定前缀）")
        raw = call_api(self.provider,
                       [{"role": "system", "content": prompt},
                        {"role": "user", "content": "\n".join(conv)}],
                       0.3, 3000, thinking=False)   # 2026-09-30 P1：500 → 1200（实测 4 次 3 次被截断，completion=500 ⇒ JSON 不完整 ⇒ 走降级；历史 10% 降级率）
        parsed = self._parse_sections_json(raw)
        if parsed is None:
            # 2026-12-04：主库废弃后降级不再写盘（事件侧由池子接管），只记账并放弃本批
            # 2026-12-24：带上原始返回预览，便于区分真空返回 / 解析失败（旧日志只有 completion_tokens=1~6 看不出）
            _prev = " ".join(str(raw or "").split())[:120]
            log.warning("[记忆] JSON 解析失败，本批不入库（事件侧由 _midmem_gen 写池子） raw=%r" % _prev)
            self._after_summary(kind, today)
            return False
        if not parsed:
            # 2026-12-24：{"sections":{}}/{} 是“本批没有新条目”，不是解析失败；安静跳过即可
            log.info("[记忆] 本批无新增条目（JSON 合法但 sections 为空），跳过写入")
            self._after_summary(kind, today)
            return False
        # 2026-12-08：主记忆写入前也过「身体事实主语」守卫——和印象卡同一套 memory_guard。
        #   主记忆用保守档：只有原文里明确有她的同一身体事实时才拦；关心句（他记着我烫伤）不拦。
        try:
            _conv_facts = memory_guard.extract_body_facts(conv)
        except Exception:
            _conv_facts = []
        for key, bullets in parsed.items():
            try:
                _safe, _rej = memory_guard.guard_bullets(bullets, _conv_facts)
                if _rej:
                    log.warning("[记忆] 守卫拦截 %d 条（%s）: %s"
                                % (len(_rej), key, " | ".join(r.get("bullet", "") for r in _rej)[:220]))
                bullets = _safe
                if not bullets:
                    continue
            except Exception:
                log.warning("[记忆] 守卫执行异常（本区原样写入）", exc_info=True)
            _is_habit = "默契" in key
            _is_milestone = "里程碑" in key      # 2026-12-04：里程碑写 他\我们.md
            _is_promise = ("约定" in key) and not _is_milestone   # 2026-12-04：约定写 他\约定.md
            _is_told = ("你告诉我的事" in key) or ("告诉我的事" in key) or ("他说的" in key)   # 2026-12-04：写 他\他说的.md
            if _is_habit:
                if h_path is None or not h_blocks:
                    log.warning(f"[记忆] 默契文件不可用, 丢弃「{key}」{len(bullets)} 条")
                    continue
                _target, h_dirty = h_blocks, True
            elif _is_milestone:
                if w_path is None or not w_blocks:
                    log.warning(f"[记忆] 我们.md 不可用, 丢弃「{key}」{len(bullets)} 条")
                    continue
                _target, w_dirty = w_blocks, True
            elif _is_promise:
                # 2026-12-25：约定统一由自动入网（memory_ingest）生成带 due/source/kind 的 scheduled 节点；
                # 摘要区「约定」只作兜底：auto_ingest 开启时直接跳过，避免再产生 p_<md5> 裸 pending 重复节点。
                if bool(getattr(self, "_auto_cfg", {}).get("enabled", False)):
                    log.info("[记忆] 摘要区「%s」%d 条跳过入网（约定由自动入网统一处理）",
                             key, len(bullets))
                    continue
                # 兜底（auto_ingest 关闭）：约定.md 降级为暂存区 —— 先入网，成功即出队；失败才落 md 等重试
                _ok = _net_promise_add(bullets, getattr(self, "_net_path", None))
                if _ok:
                    log.info("[记忆] 约定 %d 条已入网（不进暂存区）", len(_ok))
                    continue
                if p_path is None or not p_blocks:
                    log.warning(f"[记忆] 约定文件不可用, 丢弃「{key}」{len(bullets)} 条")
                    continue
                _target, p_dirty = p_blocks, True
            elif _is_told:
                if t_path is None or not t_blocks:
                    log.warning(f"[记忆] 他说的.md 不可用, 丢弃「{key}」{len(bullets)} 条")
                    continue
                _target, t_dirty = t_blocks, True
            else:
                _target = blocks
            title, body = self._match_block(_target, key)
            # 2026-12-04：他说的.md 的节名是「他说的」，模型吐的 key 是「你告诉我的事」——
            #   `_match_block` 按 key 匹配必然失败，会把它当"未知分区"丢掉。这里按别名兜到该唯一分区。
            if title is None and _is_told and _target:
                title = next((x for x, _ in _target if ("他说的" in x or "告诉我的事" in x)), _target[0][0])
                body = next(b for x, b in _target if x == title)
            # 2026-12-04：同理，「默契」两个字是 <3 字，_match_block 的部分匹配闸（len(key)>=3）
            #   会直接判失败 ⇒ 条目被当未知分区丢掉。按"候选/非候选"兜到对应节。
            if title is None and _is_habit and _target:
                _want = "默契候选" if "候选" in key else "相处默契"
                title = next((x for x, _ in _target if _want in x), _target[0][0])
                body = next(b for x, b in _target if x == title)
            if title is None:
                log.warning(f"[记忆] 未知分区「{key}」, 丢弃 {len(bullets)} 条")
                continue
            # A5（2026-11-13）：MEMORY_PROMPT 写着「『最近的事』区只读不写…绝对不要往这个区写」，
            #   但此前**没有任何代码拦**：模型只要吐 {"sections": {"最近的事": [...]}} 就直接落盘。
            #   该区由 life_refresh 独立管理（_apply_caps 也跳过它 ⇒ 写进去只增不减），
            #   prompt 约束无兜底 = 真 bug。这里按拍板口径硬拒，并留痕供审计。
            if "最近的事" in title:
                log.warning(f"[记忆] 拒写系统独占区「{title}」（该区由 life_refresh 管理）, 丢弃 {len(bullets)} 条")
                continue
            is_snapshot = ("当前状态" in title)
            # A5（2026-11-13）：MEMORY_PROMPT 写着「我的生活碎片…**不收一次性的流动事件**」，
            #   但此前零兜底 —— 生产实测该区 16 条里 13 条是「10/18晚剥核桃」「10/19 中午一碗面」
            #   这类当天流水（本该归 life_refresh 管的「最近的事」）。prompt 只靠自觉＝漏。
            #   判据（刻意保守）：以日期/时段开头，**且不含长期性标记** ⇒ 算流水拒收。
            #   长期性标记（每天/每年/平常/一直/习惯/从来）是"这条会被反复读到"的信号，
            #   命中就不拒 —— 否则「每年寒衣节烧纸」这种写成日期开头的长期事实会被静默丢掉。
            _DURABLE_MARK = ("每天", "每年", "每周", "每月", "平常", "平时", "一直",
                             "习惯", "从来", "总会", "总是", "常年", "固定")
            if "生活碎片" in title:
                _dated, _kept = [], []
                for b in bullets:
                    _body = re.sub(r"^\s*[-*]?\s*(\[[^\]]{1,4}\])?\s*", "", str(b)).strip()
                    _is_flow = bool(re.match(
                        r"^(\d{1,2}[/-]\d{1,2}|\d{4}-\d{2}-\d{2}|今天|昨天|前天|昨晚|今早|上午|中午|下午|晚上|周[一二三四五六日])",
                        _body))
                    if _is_flow and not any(k in _body for k in _DURABLE_MARK):
                        _dated.append(str(b).strip()[:30])
                    else:
                        _kept.append(b)
                if _dated:
                    log.warning(f"[记忆] 「{title}」拒收 {len(_dated)} 条一次性流水（归「最近的事」区，沉淀不收）: "
                                + " | ".join(_dated[:3]))
                bullets = _kept
                if not bullets:
                    continue
            item_idx = {i for i, l in enumerate(body) if l.startswith("- ")}
            if is_snapshot:
                new_items = []
                for b in bullets:
                    txt = self._clean_bullet(b)
                    if txt:
                        new_items.append(self._mk_item(txt))
                if new_items:
                    keep = [l for i, l in enumerate(body) if i not in item_idx]
                    body[:] = [l for l in keep if l.strip()] + new_items
                    log.info(f"[记忆] 覆写「{title}」快照: {len(new_items)} 条")
            else:
                existing = [(i, l) for i, l in enumerate(body)
                            if l.startswith("- ") and not l.startswith("- [往事]")]
                for b in bullets:
                    txt = self._clean_bullet(b)
                    if not txt:
                        continue
                    txt = anchor_rel_time(txt, today)   # 2026-10-02 锚定：去重比较与落盘都用换算后文本
                    best_r, best_pos = 0.0, -1      # best_pos = existing 内下标
                    for pos, (_bi, ex) in enumerate(existing):
                        r = sim_ratio(txt, ex[2:])
                        if r > best_r:
                            best_r, best_pos = r, pos
                    if best_r >= 0.85:
                        log.info(f"[记忆] 去重跳过(≈{best_r:.2f}): {txt[:20]}")
                        continue
                    new_line = self._mk_item(txt)
                    if best_r >= 0.55:
                        bi, old_line = existing[best_pos]
                        body[bi] = new_line
                        existing[best_pos] = (bi, new_line)
                        log.info(f"[记忆] 覆盖旧条: {old_line[2:18]}… → {txt[:18]}")
                    else:
                        body.append(new_line)
                        existing.append((len(body) - 1, new_line))
        if h_dirty and h_path:
            _atomic_write(h_path, render_memory_text(h_header, h_blocks))
        if w_dirty and w_path:
            _atomic_write(w_path, render_memory_text(w_header, w_blocks))
        if p_dirty and p_path:
            _atomic_write(p_path, render_memory_text(p_header, p_blocks))
        if t_dirty and t_path:
            _atomic_write(t_path, render_memory_text(t_header, t_blocks))
        # 2026-12-04：主库写回已废除 —— memory_file 指向 原始事件.md，
        #   此处绝不能再 render_memory_text 写它（会把池子结构写成块结构）。
        self._after_summary(kind, today)
        return True

    def _apply_caps(self, blocks):
        for title, body in blocks:
            if "当前状态" in title or "最近的事" in title or "默契候选" in title:
                continue
            items = [l for l in body if l.startswith("- ")]
            past = [l for l in items if l.startswith("- [往事]")]
            # 纯类别名（下一行是缩进子项的结构节点）不参与压缩：
            # 否则会把"说话；称呼；出行"这种标签压成往事，语义全丢、结构散架
            normal = []
            for _i, _l in enumerate(body):
                if not _l.startswith("- ") or _l.startswith("- [往事]"):
                    continue
                _nxt = body[_i + 1] if _i + 1 < len(body) else ""
                if _nxt.startswith("  "):
                    continue
                normal.append((_i, _l))
            if len(normal) <= self.section_limit:
                continue
            over_items = normal[:len(normal) - self.section_limit]
            keep = normal[len(normal) - self.section_limit:]
            over_idx = {i for i, _ in over_items}   # 按下标判身份：两行文本相同的条目也不会误删
            over = [l for _, l in over_items]
            # §1.3 压缩按条目边界切：先剥条目自身结尾标点（避免 "…，；"），再逐条累加，
            # 放不下就停——宁可少收一条也不切半句（旧版每条 [:24] 硬截 + merged[:420] 都产残句）。
            _END_PUNCT = "，。！？、；;,.!?…~～:："
            old_past = past[0][len("- [往事] "):].rstrip(_END_PUNCT) if past else ""
            pieces = [old_past] if old_past else []
            for _x in over:
                _t = _x[2:].split("（")[0].strip().rstrip(_END_PUNCT)
                if not _t:
                    continue
                if len("；".join(pieces + [_t])) > 420:
                    break
                pieces.append(_t)
            merged = "；".join(pieces)
            if not merged:
                continue
            # ★ 原地替换：over 行 **+ 旧的 [往事] 行** 一起换成一行 [往事]，
            #   其余（说明行、缩进子项、keep）原位不动
            #   ⚠️ 必须连旧的 [往事] 行一起换 —— 旧行不在 over_idx 里，会被下面
            #      「原位保留」留下来，与新生成的那行并存 ⇒ 每压缩一次就多一条 [往事] 行，
            #      且 past[0] 只取第一条 ⇒ 中间那些往事内容永久丢失。
            #      （2026-09-28 探针 probe_memory_mechanism 3.3 抓到；当时生产只压过 1 次、
            #        首次 past 为空所以还没爆发，属潜伏 bug）
            #   新行插在 min(over_idx ∪ past_idx) 处 = 最靠区顶的那一行 ✓
            #   顺带自愈：若已污染成多条，会被一起收敛回一行
            past_idx = {i for i, _l in enumerate(body) if _l.startswith("- [往事]")}
            new_body, placed = [], False
            for _j, _l in enumerate(body):
                if _j in over_idx or _j in past_idx:
                    if not placed:
                        new_body.append("- [往事] " + merged)
                        placed = True
                    continue
                new_body.append(_l)     # 其余一切（说明行、缩进子项、keep）原位保留
            body[:] = new_body
            log.info(f"[记忆] 「{title}」超限压缩: {len(over)} 条 → [往事] (剩 {len(keep)} 条)")

    def _after_summary(self, kind, today):
        self.last_summary_ts = time.time()
        self._today = today
        if kind == "full":
            # 2026-10-04：清空前留一份快照 —— reload_hook 是在 _do_summarize 返回【之后】才调的，
            # 以前它拿到的 today_buf 恒为空 ⇒ 印象卡刷新 100% 静默失败（61 次 full 全白费）
            with self._buf_lock:                            # ★ M2：快照与清空必须原子 ——
                self._summary_buf = list(self.today_buf)    #   否则两步之间 append 的条目
                self.today_buf.clear()                      #   「不在快照、又被清空」⇒ 静默丢
                self._buf_meta = []
            self.in_count = 0
            self._small_cursor = 0                          # 2026-12-07：缓冲已清，游标归零
        else:
            # 2026-12-07：小总结不清缓冲（full 才清）⇒ 游标推到当前尾，下次只喂这一段的新增
            try:
                self._small_cursor = len(self.today_buf)
            except Exception:
                self._small_cursor = 0
        self._save_state()
        promote_habits(self._habits_path or self._mem_path)      # 2026-12-04：默契候选已独立到 他\默契.md
        log.info(f"[记忆] {kind}总结完成, 状态已落盘")

    # ---------------- 生活事件刷新（独立机制；任务串行进 self._q，与沉淀互斥写） ----------------
    def maybe_queue_life_refresh(self):
        """每轮对话开头轻量检测：按「上次成功写到的段 → 现在」补段，不新增定时器。

        2026-12-05 按段配额：
        - 同一段内不刷；跨段（早 05:00–11:30 / 午 11:30–17:30 / 晚 17:30–24:00）才入队。
        - 一次最多补 3 段（首批），跨天的 6 段分两轮补完；每段 1 条日常；0:00–5:00 不产生段。
        - 首刷只补今天已经过去的段，不翻旧账。
        - `last_life_segment` 只在写盘成功后由 worker 推进；失败不吞段，冷却 10 分钟后可重试。
        """
        now = local_now()
        if getattr(self, "_life_inflight", False):
            return
        if self._life_fail_at and (time.time() - self._life_fail_at) < 600:
            return
        slots = slots_between(getattr(self, "last_life_segment", ""), now,
                               max_slots=_LIFE_MAX_SLOTS_PER_REFRESH)
        if not slots:
            return
        allow_big = (time.time() - getattr(self, "last_big_event_date", 0.0) > 3 * 86400) \
            and (random.random() < 0.1)
        tier = ""
        if allow_big:                            # 命中"有突发"后再丢一次定档（骰子由代码丢）
            tier = _LIFE_BIG_TIERS[1] if random.random() < _LIFE_TIER_BIG_P else _LIFE_BIG_TIERS[0]
        self._life_inflight = True               # 防同轮重复入队；成功/失败由 worker 解除
        self._q.put(("life", {"slots": slots, "allow_big": allow_big, "tier": tier}))
        log.info("[生活] 触发刷新: slots=%s allow_big=%s tier=%s",
                 " | ".join("%s:%s" % (d, _n) for d, _i, _n in slots),
                 allow_big, tier or "—")

    def _life_rules_text(self):
        # 2026-12-08：生活刷新规则只认提示词库「生活刷新」块；缺块直接报错，不再读独立文件。
        try:
            return load_prompt_block("生活刷新")
        except Exception as e:
            log.error(f"[生活] 提示词库缺块 生活刷新，本次刷新跳过: {e}")
            return ""

    def _life_persona_text(self):
        """读生活素材文件，按 ## 分区返回 {区块名: 内容}。缺失返回 {}。

        2026-12-05：`{设定}` 不再用 `生活素材.md` 里那份摘要，改注入 `人格\\设定.md`
        的 5 节（基础信息 / 家庭 / 学校与日常 / 性格 / 爱好）——生活刷新与主对话共用
        同一份设定，避免两套口径打架。`取材范围` 等其余占位仍从 `生活素材.md` 取。
        """
        try:
            p = Path(self._life_path)
            blocks, cur = {}, None
            if p and p.exists():
                for ln in p.read_text(encoding="utf-8", errors="ignore").splitlines():
                    if ln.startswith("## "):
                        cur = ln[3:].strip(); blocks[cur] = []
                    elif cur is not None:
                        blocks[cur].append(ln)
            blocks = {k: "\n".join(v).strip() for k, v in blocks.items()}
            _set_p = Path(self.persona_dir) / "设定.md"
            if _set_p.exists():
                _want = ("基础信息", "家庭", "学校与日常", "性格", "爱好")
                _sections, _cur = {}, None
                for ln in _set_p.read_text(encoding="utf-8", errors="ignore").splitlines():
                    if ln.startswith("## "):
                        _cur = ln[3:].strip(); _sections[_cur] = []
                    elif _cur is not None:
                        _sections[_cur].append(ln)
                _parts = []
                for _name in _want:
                    _body = "\n".join(_sections.get(_name) or []).strip()
                    if _body:
                        _parts.append("## " + _name + "\n\n" + _body)
                if _parts:
                    blocks["设定"] = "\n\n".join(_parts)
            return blocks
        except Exception as e:
            log.warning(f"[生活] 生活素材读取失败: {e}")
            return {}

    def _life_recent_used(self):
        """归档里最近 14 天的条目 → 压缩成一行「最近用过的事」清单（防翻来覆去，只在刷新那次用）。"""
        # 2026-12-04：生活刷新已改写池子，不再往「最近的事-归档.md」追加 ⇒ 旧归档会越来越旧。
        #   改从池子取近 14 天条目（池子只增不减，口径永远新鲜）。
        from xlib.event_pool import recent_entries as _pool_recent_entries
        from xlib.event_pool import parse_item as _pool_parse
        if not self._midmem_path:
            return ""
        _cutoff = (local_now() - timedelta(days=14)).strftime("%Y-%m-%d")
        items = []
        # 2026-12-24：池子会被自动入网清空，必须读「活跃池 + 月档」合并结果；
        #   返回日期倒序（最新在前），直接取前 N 条即可（旧写法拿 items[-N:] 会取到最旧）。
        for _d, _l in _pool_recent_entries(self._midmem_path, since_date=_cutoff, who="我"):
            s = str(_l).strip()
            if s.startswith("- "):
                s = s[2:].strip()
            _info = _pool_parse(s)
            if not _info or _info.get("who") != "我":      # 只拿她自己的事去重；他/我们的事不占她的题材
                continue
            if s:
                items.append(s)
        if not items:
            return ""
        return "；".join(items[:_LIFE_USED_N])[:_LIFE_USED_MAX]

    def _life_present_window(self, since_ts):
        """扫两个档案，取 since_ts 之后 world=='sim_face' 的记录 → 他在场的时段。
        档案记录字段实测：{seq,user_id,message,direction,ts,world[,status,message_type,reply_time]}
        —— world ∈ {sim_face, online}（本地实跑两档案各取近 200 条确认）。
        判定口径：只有 world=='sim_face' 算他面对面在场；online 不算（他在自己那边）。
        返回 (present_desc, absent_desc)：present 进【已知信息】，absent 进【他不在场的时段】。"""
        def _read_tail(path, n=400):
            out = []
            try:
                if not path.exists():
                    return out
                lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()[-n:]
                for ln in lines:
                    ln = ln.strip()
                    if not ln:
                        continue
                    try:
                        rec = json.loads(ln)
                    except Exception:
                        continue
                    try:
                        t = datetime.fromisoformat(str(rec.get("ts", "")))
                    except Exception:
                        continue
                    if t.timestamp() < since_ts:
                        continue
                    out.append((t, str(rec.get("message", ""))))
            except Exception:
                log.warning("[_read_tail] 静默异常（原 except: pass）", exc_info=True)
            return out

        def _fmt(recs, with_text):
            groups = {}
            for t, msg in recs:
                key = t.strftime("%m-%d")
                groups.setdefault(key, []).append((t, msg))
            parts = []
            for key in sorted(groups):
                items = sorted(groups[key])
                s, e = items[0][0], items[-1][0]
                seg = "白天" if s.hour < 18 else "晚上"
                brief = ""
                if with_text:
                    texts = []
                    for _, msg in items:
                        msg = msg.replace("\n", " ").strip()
                        if msg:
                            texts.append(msg[:28])
                    if texts:
                        if len(texts) <= 4:
                            brief = "（" + "；".join(texts) + "）"
                        else:
                            brief = "（" + "；".join(texts[:2] + ["…"] + texts[-2:]) + "）"
                parts.append(f"{s.month}月{s.day}日{seg} {s.strftime('%H:%M')}~{e.strftime('%H:%M')}{brief}")
            return "、".join(parts) if parts else ""

        chat_dir = ROOT / "companion-ui" / "聊天记录"
        _uid = ""
        try:
            from xlib.llm import load_config
            _c2, _p2, _pe2 = load_config()
            _uid = str((_c2.get("user") or {}).get("qq_id") or "")
        except Exception:
            _uid = ""
        present = _fmt(_read_tail(chat_dir / ("%s_sim.jsonl" % _uid)), True)
        absent = _fmt(_read_tail(chat_dir / ("%s.jsonl" % _uid)), False)
        return present, absent

    def _life_parse(self, raw):
        """解析刷新输出 → (new_lines, remove_keys)。容错：'- ' 前缀可有可无。"""
        new_lines, remove_keys, in_new, in_rm = [], [], False, False
        for l in str(raw or "").splitlines():
            s = l.strip()
            if s.startswith("【新条目】"):
                in_new, in_rm = True, False
                continue
            if s.startswith("【摘除标记】"):
                in_new, in_rm = False, True
                continue
            if in_new and s:
                new_lines.append(s if s.startswith("- ") else "- " + s)
            elif in_rm and s and s != "无":
                remove_keys.append(s)
        return new_lines, remove_keys

    def _life_archive(self, dropped):
        """被裁的旧条目 → 归档文件（按日期分节追加；供「最近用过的事」取材）。"""
        path = Path(self._mem_path).parent / "最近的事-归档.md"
        today = local_now().strftime("%Y-%m-%d")
        chunk = "\n".join(f"- {lab}：{txt}" for lab, txt in dropped) + "\n"
        if path.exists():
            text = path.read_text(encoding="utf-8", errors="ignore")
            if f"## {today}" in text:
                idx = text.find(f"## {today}")
                nxt = text.find("\n## ", idx + 3)
                if nxt == -1:
                    text = text.rstrip("\n") + "\n" + chunk.rstrip("\n") + "\n"
                else:
                    text = text[:nxt] + chunk.rstrip("\n") + "\n" + text[nxt:]
            else:
                text = text.rstrip("\n") + f"\n\n## {today}\n\n" + chunk.rstrip("\n") + "\n"
        else:
            text = f"# 最近的事 · 归档（滚出 10 条窗口的旧条目，按日期另存）\n\n## {today}\n\n" + chunk.rstrip("\n") + "\n"
        _atomic_write(path, text)

    def _today_dialogue_lines(self, n=15):
        """今天已发生的对话尾巴（他＋她），取自【持久流水档】——2026-10-04 新增。

        为什么：生活刷新原来用 `self.today_buf[-15:]`，而 today_buf 会被大总结清空；
        prompt 里却写着"【最近对话尾部】（今天已发生的事的基准，别跟它矛盾）"——
        基准缺失却要求它比对 ⇒ 大总结后紧接着刷新就会拿到"（今天还没聊过）"的假象。
        异常一律返回 []（调用方回退 today_buf，保持旧行为兜底）。
        """
        try:
            if not self._archive_path:
                return []
            p = self._archive_path_now()
            if not p or not p.exists():
                return []
            text = p.read_text(encoding="utf-8", errors="ignore")
            today = local_now().strftime("%Y-%m-%d")
            m = re.search(r"^## " + today + r"\s*$.*?(?=^## \d{4}-\d{2}-\d{2}|\Z)", text, re.M | re.S)
            if not m:
                return []
            ls = [x.strip() for x in m.group(0).splitlines()
                  if x.strip() and not x.strip().startswith("#")]
            return ls[-int(n):]
        except Exception:
            return []

    def _recent_days_dialogue_lines(self, days=2):
        """最近 N 天（今天+昨天…）持久流水档的**全部行**，按日期分节取，不按条数
        ——回修单 P1-2 方案 A：旧 60 条窗口会把早些的话挤出捕获视野，改按时间窗。
        流水档粒度到天（## YYYY-MM-DD 分节），24h 窗口即今天+昨天两节。
        出口归一：`[HH:MM] 角色: 内容` → `[角色] 内容`（与 today_buf 同格式，
        回修单 2026-10-24；无时间前缀的续行归一不了，会被下游 `[她名]` 过滤挡掉）。
        异常一律返回 []（调用方回退 today_buf，保持旧行为兜底）。"""
        try:
            if not self._archive_path:
                return []
            p = self._archive_path_now()
            if not p or not p.exists():
                return []
            text = p.read_text(encoding="utf-8", errors="ignore")
            ds = [(local_now() - timedelta(days=i)).strftime("%Y-%m-%d")
                  for i in range(int(days))]
            # 回修单 R1：pat 里已经带了 "## "，外层只许 `^(?:...)` —— 旧版写成
            #   `^## (?:%s)` 拼成 `^## (?:## 2026-10-23|…)`，永不命中、恒返 []。
            pat = "|".join(re.escape("## " + d) for d in ds)
            out = []
            for m in re.finditer(r"^(?:%s)\s*$.*?(?=^## \d{4}-\d{2}-\d{2}|\Z)" % pat,
                                 text, re.M | re.S):
                for x in m.group(0).splitlines():
                    s = x.strip()
                    if not s or s.startswith("#"):
                        continue
                    # 回修单 2026-10-24：归档是 `[18:22] 角色: 内容`，today_buf 是
                    #   `[角色] 内容`。不在出口归一，调用方的 startswith 过滤会全丢。
                    s = _norm_arch_line(s)
                    if s:
                        out.append(s)
            return out
        except Exception:
            return []

    def _capture_chain_events(self):
        """链条事件捕获（B 批 + 回修单 R3）：扫她最近 24h+ 的话，提时间表述落定入库。

        输入口径：`_recent_days_dialogue_lines(2)`（今天+昨天两节全部行）取不到才回退
        `today_buf[-60:]`（老行为兜底）。只收 `[她名]` 前缀行。
        ⚠️ 与刷新成败**无关**：`_do_life_refresh` 在「模型没返回新条目」提前 return
        之前也调它（R3）。任何异常只告警，绝不影响刷新结果本身。"""
        try:
            lines = self._recent_days_dialogue_lines(2) or self.today_buf[-60:]
            mine = [x.split("]", 1)[1].strip() for x in lines
                    if x.startswith(f"[{self.self_name}]") and "]" in x]
            if not mine:
                return
            from xlib.chain_events import capture
            got = capture(mine)
            if got:
                log.info("[生活] 链条事件捕获入库: %s", got)
        except Exception as e:
            log.warning("[生活] 链条事件捕获失败（忽略）: %s", e)

    _HEALTH_JOBS = (("impression_card", 24), ("midmem", 48), ("life_refresh", 48), ("summarize", 12))

    def _health_tick(self, min_interval_h=1.0):
        """存活体检（2026-10-04 交办单 A4）：每小时最多一次，返回硬告警条数。

        ① 管线层（硬告警）：期望任务缺席 / attempted 且 source_rows==0 / 派生文件停滞。
           为什么这条最重要：印象卡 61 次大总结全败、暂存区停更 3 天，都是"静默停更"——
           内容规则要几天才看得出来，管线规则一个周期就能抓。
        ② 内容层（软告警）不在本函数 —— 见设计纪要 §3.5，带A/B 后再上。
        报告写到 <persona 上级目录>/桌面预览/时效体检.md（复用项目既有的"体检报告"交付形式）。
        异常一律吞掉：体检绝不允许影响主链路。
        """
        try:
            now = time.time()
            if now - getattr(self, "_health_ts", 0.0) < float(min_interval_h) * 3600:
                return getattr(self, "_health_warns", 0)
            self._health_ts = now
            warns, last, zeros = [], {}, []
            # ---- ① job 台账（近 400 行）----
            try:
                if JOBS_HEALTH_FILE.exists():
                    for ln in JOBS_HEALTH_FILE.read_text(encoding="utf-8", errors="ignore").splitlines()[-400:]:
                        try:
                            r = json.loads(ln)
                        except Exception:
                            continue
                        j = str(r.get("job") or "")
                        if j:
                            last[j] = max(last.get(j, 0.0), _ts_epoch(r.get("ts")))
                        if r.get("attempted") and r.get("source_rows") == 0:
                            zeros.append(r)
            except Exception:
                log.warning("[_health_tick] 静默异常（原 except: pass）", exc_info=True)
            for j, cad in self._HEALTH_JOBS:
                t = last.get(j)
                if t is None:
                    warns.append("管线无记录：%s（该跑的任务一次结果都没写过）" % j)
                elif (now - t) > cad * 3600:
                    warns.append("管线停更：%s 已 %.1fh 没写结果（预期 <=%dh）" % (j, (now - t) / 3600.0, cad))
            for r in zeros[-3:]:
                warns.append("取料为空：%s @ %s（source_rows=0 ⇒ 按失败计）" % (r.get("job"), r.get("ts")))
            # ---- ② 派生文件时效 ----
            try:
                cd = str(getattr(self, "_card_path", "") or "")
                if cd and Path(cd).exists():
                    txt = Path(cd).read_text(encoding="utf-8", errors="ignore")
                    # 2026-12-04：段名已从「可变区」改为「近期印象」（在 他\我们.md）；两者都认
                    m = re.search(r"## (?:近期印象|可变区)[^\n]*?(\d{4})-(\d{2})-(\d{2})", txt)
                    if m:
                        d = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
                        hrs = (local_now() - d).total_seconds() / 3600.0
                        if hrs > 48:
                            warns.append("印象卡近期印象停在 %s-%s-%s（%.1f 天没刷新）" % (m.group(1), m.group(2), m.group(3), hrs / 24.0))
                    else:
                        warns.append("印象卡近期印象标题里没有刷新日期（无法判定时效）")
                md = str(getattr(self, "_midmem_path", "") or "")
                if md and Path(md).exists():
                    hrs = (now - Path(md).stat().st_mtime) / 3600.0
                    if hrs > 48:
                        warns.append("暂存区「最近几天」已 %.1f 天未更新" % (hrs / 24.0))
            except Exception:
                log.warning("[_health_tick] 静默异常（原 except: pass）", exc_info=True)
            self._health_warns = len(warns)
            # ---- ③ 报告（可见面）----
            try:
                rp = Path(getattr(self, "persona_dir", Path("."))).parent / "桌面预览" / "时效体检.md"
                rp.parent.mkdir(parents=True, exist_ok=True)
                body = ["# 时效体检（自动生成，勿手改）", "",
                        "- 生成时间：%s" % local_now().strftime("%Y-%m-%d %H:%M:%S"),
                        "- **硬告警：%d 条**" % len(warns), "", "## 告警", ""]
                body += [("- ⚠️ " + w) for w in warns] if warns else ["无 —— 管线与派生文件都在节拍内。", ""]
                body += ["", "## 最近任务记录（末 12 条）", ""]
                try:
                    for ln in JOBS_HEALTH_FILE.read_text(encoding="utf-8", errors="ignore").splitlines()[-12:]:
                        body.append("- `" + ln.strip()[:180] + "`")
                except Exception:
                    log.warning("[_health_tick] 静默异常（原 except: pass）", exc_info=True)
                _atomic_write(rp, "\n".join(body) + "\n")
            except Exception:
                log.warning("[_health_tick] 静默异常（原 except: pass）", exc_info=True)
            # ---- ④ 告警小件（GUI 顶栏只读它；不解析 jsonl 日志，解耦）----
            try:
                _hs = STATE_FRAME_DIR / "health_status.json"
                _hst = _hs.with_name(_hs.name + ".tmp")
                _hst.write_text(json.dumps({"ts": local_now().isoformat(timespec="seconds"),
                                            "warn_count": len(warns), "warns": warns},
                                           ensure_ascii=False), encoding="utf-8")
                os.replace(str(_hst), str(_hs))
            except Exception:
                log.warning("[_health_tick] 静默异常（原 except: pass）", exc_info=True)
            return len(warns)
        except Exception:
            return getattr(self, "_health_warns", 0)

    def _do_life_refresh(self, w, allow_big, tier=""):
        """刷新任务主体：读池子 → 组装 → 模型生成+自查 → 写池子。
        w 兼容旧调用（int=补几天，每天 3 段）；worker 新调用传 slots=[(date, idx, 段名), ...]。"""
        # 2026-12-04 记忆主库废弃：memory_file 已指向 原始事件.md，
        #   这里绝不能再把它当"块结构"解析/写回（会把日期节 + 条目行写成 ## 节 + 正文）。
        #   旧条目（"最近写过什么"）直接从池子读。
        from xlib.event_pool import append as _pool_append
        from xlib.event_pool import coerce_entry as _coerce
        from xlib.event_pool import recent_entries as _pool_recent_entries
        from xlib.event_pool import parse_item as _pool_parse
        from xlib.event_pool import format_item as _pool_fmt
        if isinstance(w, (list, tuple)):
            slots = [(str(d), int(i), str(n)) for d, i, n in w]
        else:
            _w = max(1, min(3, int(w or 1)))
            slots = []
            for _i in range(_w):
                _d = (local_now() - timedelta(days=_i)).strftime("%Y-%m-%d")
                for _j in range(3):
                    slots.append((_d, _j, ("早", "午", "晚")[_j]))
        slots = sorted(slots, key=lambda x: (x[0], x[1]))
        if not slots:
            return False
        if not self._midmem_path:
            log.warning("[生活] 池子路径未配置，跳过刷新")
            return False
        mid_path = Path(self._midmem_path)
        old_lines = [l for _d, l in _pool_recent_entries(mid_path, days=3, who="我")]
        promises = []                     # 待兑现清单从 他\约定.md 读（下段）；当前状态区已废弃
        # 2026-12-04：约定已搬出主库，待兑现清单从 他\约定.md 读（读不到就空，不阻塞刷新）
        if getattr(self, "_promise_path", None):
            try:
                _pp = Path(self._promise_path)
                if _pp.exists():
                    _p_hdr, _p_blocks = parse_memory_blocks(_pp.read_text(encoding="utf-8", errors="ignore"))
                    for _t, _b in _p_blocks:
                        if "约定" in _t:
                            promises = [x.strip() for x in _b if x.strip().startswith("- ")]
                            break
            except Exception as e:
                log.warning(f"[生活] 约定文件读取失败: {e}")
        recent_chat = "\n".join(self._today_dialogue_lines(15) or self.today_buf[-15:])
        _slot_dates = sorted({str(d) for d, _i, _n in slots})
        try:
            _since_dt = datetime.strptime(_slot_dates[0], "%Y-%m-%d")
        except Exception:
            _since_dt = local_now().replace(hour=0, minute=0, second=0, microsecond=0)
        present, absent = self._life_present_window(_since_dt.timestamp())
        used = self._life_recent_used()
        rule = self._life_rules_text()
        if not rule:
            log.warning("[生活] 模型规则缺失，本次刷新跳过")
            return False
        rule = rule.replace("{ALLOW_BIG}", "必须安排一件" if allow_big else "一律只写小事")
        rule = rule.replace("{TIER}", tier or "—")
        _life = self._life_persona_text()
        _set_txt = _life.get("设定", "")
        try:
            from brain import subst_time_placeholders as _subst
            _set_txt = _subst(_set_txt)
        except Exception:
            log.warning("[生活] 设定时间占位替换失败（原样使用）", exc_info=True)
        rule = rule.replace("{角色名}", self.self_name)
        rule = rule.replace("{生活面}", " / ".join(_LIFE_DAILY))
        rule = rule.replace("{设定}", _set_txt)
        rule = rule.replace("{取材范围}", _life.get("取材范围", ""))
        rule = rule.replace("{允许人物}", _life.get("允许人物", ""))
        rule = rule.replace("{场景例}", _life.get("场景例", ""))
        rule = rule.replace("{物件例}", _life.get("物件例", ""))
        rule = rule.replace("{家人与宠物}", _life.get("家人与宠物", ""))
        prov = dict(self.provider)
        prov["json_mode"] = False          # 刷新输出是纯文本行不是 JSON（DeepSeek json_mode 下会 HTTP 400）
        now_str = local_now().strftime("%Y-%m-%d %H:%M")
        _now = local_now()
        try:
            from state_frame import load_state_frame as _load_sf
            from state_frame import state_frame_age_hours as _sf_age_h
            _sf = _load_sf() or {}
            _sf_age = _sf_age_h()
        except Exception:
            _sf = {}
            _sf_age = None
            log.warning("[生活] 状态帧读取失败（按空处理）", exc_info=True)
        _sf_items = []
        for _k in ("位置", "正在做"):
            _v = _sf.get(_k)
            if isinstance(_v, (list, tuple)):
                _v = "、".join(str(x) for x in _v if str(x).strip())
            if _v:
                _sf_items.append("%s：%s" % (_k, _v))
        _sf_state = "；".join(_sf_items) or ""
        # 2026-12-05：状态帧只对「今天当前段」做硬约束。
        #   补昨天/前天/今天早段时，此刻的位置不能拿来判过去行踪；
        #   帧超过 4h 未同步时也只作背景，不能当矛盾判据。
        _sf_stale = (_sf_age is not None and _sf_age >= 4.0)
        _cur_i = slot_index(_now)
        _cur_slot = ((_now.strftime("%Y-%m-%d"), _cur_i) if _cur_i is not None else None)
        _cur_name = next((n for (_d, _i, n) in slots if (_d, _i) == _cur_slot), "")
        _has_cur_slot = bool(_cur_slot) and bool(_cur_name)
        _sf_hard = bool(_sf_state) and _has_cur_slot and not _sf_stale
        if _sf_hard:
            _sf_block = (
                f"【当前状态帧（只对今天当前段 {_cur_slot[0]} {_cur_name} 有硬约束；"
                f"补旧段不要拿它当矛盾判据）】\n{_sf_state}"
            )
        elif _sf_stale:
            _sf_block = (
                "【此前状态帧（可能已过期，只作背景，不能当矛盾判据；"
                f"最后同步约 {int(_sf_age)} 小时前）】\n{_sf_state or '（未记录）'}"
            )
        elif _has_cur_slot and not _sf_state:
            _sf_block = (
                "【当前段状态帧未记录】\n（未记录——不要凭空假设她此刻在哪；"
                "以日期/时刻、【最近对话尾部】和已有条目为准）"
            )
        else:
            _sf_block = (
                "【此前状态帧（只作背景，不用于补旧段的矛盾判断）】\n"
                f"{_sf_state or '（未记录）'}"
            )
        if _sf_hard:
            _sf_rule = (
                f"①-3 只有今天当前段（{_cur_slot[0]} {_cur_name}）才用【当前状态帧】做硬约束："
                f"状态帧说她还在家/还没出门，就别写“已经出门/在街上/刚回来”；"
                f"状态帧说她已经出门，就别写“还蹲在家里”。补昨天/前天/今天早段时，"
                f"不要拿此刻状态去判过去行踪。\n"
            )
            _sf_check_note = (
                "状态帧只用于今天当前段的矛盾判断；补写的过去段以日期/时刻和对话为准，"
                "不要拿此刻状态去改过去段。"
            )
        elif _sf_stale:
            _sf_rule = (
                f"①-3 状态帧已约 {int(_sf_age)} 小时未同步，可能停在旧场景；只作背景，"
                f"不能当矛盾判据。以日期/时刻、【最近对话尾部】和已有条目为准。\n"
            )
            _sf_check_note = (
                f"状态帧已约 {int(_sf_age)} 小时未同步，只作背景，不能拿它判矛盾；"
                "只按日期/时刻、最近对话和条目自身前后时间线校对。"
            )
        elif _has_cur_slot and not _sf_state:
            _sf_rule = (
                "①-3 当前段状态帧未记录，不要凭空假设她此刻在哪；"
                "以日期/时刻、【最近对话尾部】和已有条目为准。\n"
            )
            _sf_check_note = (
                "当前段状态帧未记录，不能凭它判矛盾；只按日期/时刻、最近对话和条目自身前后时间线校对。"
            )
        else:
            _sf_rule = (
                "①-3 本次补的是过去段/没有当前段，状态帧只作背景，不能当矛盾判据；"
                "以日期/时刻、【最近对话尾部】和已有条目为准。\n"
            )
            _sf_check_note = (
                "状态帧本次只作背景，不能拿它判矛盾；只按日期/时刻、最近对话和条目自身前后时间线校对。"
            )
        _wx_facts = get_today_facts_note(_now)      # 今日降水兜底（括号背景，可空）
        _wx_now = get_weather_note(_now, allow_fetch=False) or "（未知，别具体写天气）"
        _place_warn = _life_place_warn(old_lines)          # 地点密度警示（近 10 条里 ≥3 条才出现）
        q = _life_q_load(self._mem_path)
        _rolled = _life_roll_faces(q, len(slots))          # 10 面骰子（硬名单，一段一个面）
        _slot_faces = []
        for (_d, _i, _n), _f in zip(slots, _rolled):
            _st, _en = slot_time_range(_d, _i, _now)
            _slot_faces.append(((_d, _i, _n), _f, _st, _en))
        _dates = list(_slot_dates)
        preview_lines = [l if l.startswith("- ") else "- " + l for l in old_lines[-20:]]
        old_block = "\n".join(preview_lines) if preview_lines else \
            "（池子里还没有旧条目——这是第一次写，请从今天往前铺）"
        _big_recent = (q.get("tree") or {}).get(_LIFE_BIG, {}).get("subs_recent") or []
        _pending_line = _life_pending_line(q, len(slots))   # 大事情后续提示（独立于 allow_big）
        # 链条事件联动查询（回修单 P2-1/P2-3，2026-10-23）：N==0 未刷 ⇒ today（跳面拼装
        #   +「今天是特别的」）；N==-1 未刷 ⇒ catchup（「补一条昨天」）。失败 ⇒ 空表零增量。
        try:
            from xlib.chain_events import refresh_targets
            _chain_targets = refresh_targets()
        except Exception as _e:
            _chain_targets = []
            log.warning("[生活] 链条事件查询失败（忽略）: %s", _e)
        _chain_today = [t for t in _chain_targets if t.get("kind") == "today"]
        _chain_catchup = [t for t in _chain_targets if t.get("kind") == "catchup"]
        # 回修单 R4：N=0 时面表**整块**跳过——只跳 ④ 里那行说明不够，class_table 开头
        #   还会列一遍「【本次要写的面】天气季节、爱好」，与「面轮转这次不抽」直接矛盾。
        #   ⛔ _life_roll_faces 照跑不动（按禁止做法不许改它），只是不把它列进提示词。
        # 2026-12-05：〔子类·物象〕标注体系已废弃，面表不再展开方向/物象；只发面名单。
        user_p = (
            f"今天是 {now_str}。\n\n"
            f"{_sf_block}\n\n"
            f"【已有条目（只供你看着用，不要动它们、不要复制它们）】\n{old_block}\n\n"
            f"【最近用过的事】（情境可重复，具体内容点不许与这些相同或近似）\n{used or '（无）'}\n"
            f"{_place_warn}\n\n"
            f"【今日真实天气（你自己所在地）】\n"
            + (f"{_wx_facts}\n" if _wx_facts else "")
            + f"{_wx_now}\n\n"
            f"【待兑现约定】（不许推翻）\n" + ("\n".join(promises) if promises else "（无）") + "\n\n"
            f"【最近对话尾部】（今天已发生的事的基准，别跟它矛盾）\n{recent_chat or '（今天还没聊过）'}\n\n"
            f"【已知信息 —— 这些他都知道，一律不要写进条目】\n{present or '（最近没有面对面在场时段）'}\n\n"
            f"【他不在场的时段】\n{absent or '（最近没有他不在场的时段记录）'}\n\n"
            f"【本次要补的段】共 {len(slots)} 段："
            + "、".join("%s %s" % (d, n) for d, _i, n in slots) + "\n"
            + (f"{_pending_line}\n" if _pending_line else "")
            + (f"【这次额外写 1 条「突发小插曲」——不占上面那 {len(slots)} 条日常的名额】【这一档是：{tier}】\n"
               f"· 放在 {'、'.join(_dates[-2:] if len(_dates) > 1 else _dates)} 里都行，但要在最近两天内\n"
               f"· 方向只能从「突发」下面选：{' / '.join(_LIFE_TREE[_LIFE_BIG])}\n"
               f"· 最近这类事已用过这些方向：{'、'.join(_big_recent) if _big_recent else '还没有'}——别重复用同一个小方向\n"
               f"· 行尾加标记：（还没跟他讲过）\n"
               + _life_tier_line(tier)
               + f"· 不许写会改变大盘的事（休学/转学/搬走/家里重大变故），也不许凭空多出新男友、新家人这类长期的设定\n"
                f"· 它不参与上面那 {len(slots)} 条的「分属不同面」要求，也不算进上面那 {len(slots)} 条\n\n" if allow_big else "") +
            f"【本次硬性要求 —— 必须逐条遵守】\n"
            f"① 本次正好写 {len(slots)} 条日常，一段一条，不多不少"
            + (f"；另有【她还没过去的事】那条收尾 1 条，归「突发」面，不占这 {len(slots)} 条名额。" if _pending_line else "")
            + (f"；另有突发小插曲时见上方那个块，是额外 1 条，不占这 {len(slots)} 条名额。" if allow_big else "")
            + "。不许少写一段，也不许漏掉 ④ 里点名的额外条。\n"
            f"①-1 每条的日期/时刻必须落在 ④ 表对应段内；今天这天的时刻不许晚于此刻（{_now.strftime('%H:%M')}），"
            f"已经过去的段才写。\n"
            f"①-2 每条只写一个事件焦点（一个召回单位，不是只写一个动作）：同一个焦点下的连续小动作可以写，"
            f"天气/环境/旁人反应只能当背景；不许并列两个他能分别追问的事件/两个独立收尾。"
            f"判断法：如果这条能自然拆成两个问题（如“你昨天下午做啥了”“你昨晚几点睡的”），就是两个事件，只留一个焦点，另一个压成半句背景。\n"
            f"{_sf_rule}"
            f"② ④ 表里每一段都要有内容：{'、'.join('%s %s' % (d, n) for d, _i, n in slots)}。空段就是没写完。\n"
            f"③ 同一天的不同段不许同面；不许和【最近用过的事】相同或近似；天气类条目必须与【今日真实天气】一致（晴就别写雨，未知就别写具体天气）。\n"
            f"④ 【本次要写的条目，全部按这张表 —— 不许写表外的面】\n"
        )
        _table_rows = []
        for (_d, _i, _n), _f, _st, _en in _slot_faces:
            if _chain_today and _d == _now.strftime("%Y-%m-%d"):
                continue
            _table_rows.append("\u3000%s %s %s–%s：%s" % (_d, _n, _st, _en, _f))
        user_p += ("\n".join(_table_rows) if _table_rows else "\u3000（今天只有特别事件，见下）") + "\n"
        if _pending_line:
            user_p += f"\u3000＋额外 1 条（不占上面名额）：她还没过去的那件事的收尾 —— 归「突发」面\n"
        user_p += ("\n"
                   f"⑤ 【每条行尾可带情绪标签】`#情绪词强度`（如 `#暖0.7`）；情绪词只能从规则里的封闭词表取，"
                   f"没有明显情绪就不写。已废弃的〔子类·物象〕标注不要再写。\n")
        # 链条事件联动提示词（回修单 P2-1/P2-3，2026-10-23）：查询已提前到 user_p 之前
        #   （跳面拼装要用）。⛔ _life_roll_faces / roll_and_merge 一行不动——只跳④的拼装。
        for _ct in _chain_today:
            user_p += ("【今天是特别的】今天就是「%s」那天。\n"
                       "今天这几段优先写这个：围绕它写 1~2 条，别写无关的日常；今天之外的段照④表写。\n"
                       "今天段的面轮转这次不抽（今天只有这一个面）。\n\n" % _ct["title"])
        for _cc in _chain_catchup:                 # P2-3：N==-1 补刷（昨天已过、没写过）
            _catchup_d = (local_now() - timedelta(days=1)).strftime("%Y-%m-%d")
            user_p += ("【补一条昨天】昨天就是「%s」那天，已经过去了——记忆里要有这个落差。\n"
                       "本次额外写 1 条 %s 的（行首用「- %s」），写那天怎么过的、现在的余味，"
                       "别写成今天。\n\n" % (_cc["title"], _catchup_d, _catchup_d))
        raw1 = call_api(prov,
                        [{"role": "system", "content": rule},
                         {"role": "user", "content": user_p}],
                        0.7, 1800, thinking=False)
        # ② 产出审核第一遍判据（2026-10-25，交办单 生活刷新产出审核-20261024）：
        #    纯形态不判内容；链条事件 today/catchup 块豁免。三态落账口径：
        #    拒收=第一遍命中条数；归一=是否触发归一职责（并入下面这遍校对调用，不新增调用）；
        #    降级=归一后复查仍不过、被丢弃的条数。
        _v1_lines, _ = self._life_parse(raw1)
        _bad1 = [l for l in _v1_lines if _life_lecture_bad(l)]
        _n_reject, _n_norm, _n_drop = len(_bad1), 0, 0
        for _l in _bad1:
            log.warning("[生活] 判据拒收（讲稿形态，送归一）: %s…", str(_l)[:24])
        # ③ 自查：只干一件事——对照最近对话/约定/状态帧，发现矛盾就改。
        #    拒收非空时同一遍调用追加归一职责（查矛盾职能与【新条目】输出通道不变）。
        check_p = (load_prompt_block("沉淀·校对") + _sf_check_note
                   + "改完原样输出【新条目】块，不要别的话。")
        if _bad1:
            _n_norm = 1
            check_p += ("\n\n另外：【刷新结果】里有几条写成了提纲/总结腔（就是下面这几条）：\n"
                        + "\n".join(str(l) for l in _bad1)
                        + "\n把它们改写成连贯的一件小事：只保留一个事件焦点，把两三个能追问的细节放在这条事件里；"
                          "不要并列第二个事件，也不要有分号堆点、总结点评；每条仍不超过 150 字。"
                          "其余没点名的条目保持原样。改完仍原样输出【新条目】块，不要别的话。")
        raw2 = call_api(prov,
                        [{"role": "system", "content": check_p},
                         {"role": "user", "content": (
                             f"【刷新结果】\n{raw1}\n\n【最近对话尾部】\n{recent_chat or '（无）'}\n\n"
                             f"【待兑现约定】\n" + ("\n".join(promises) if promises else "（无）") + "\n\n"
                             f"{_sf_block}"
                         )}],
                        0.3, 1200, thinking=False)
        new_lines, _remove_keys = self._life_parse(raw2)
        # 标记兜底（记账交给代码）：实测模型会给**普通条目也加**「（还没跟他讲过）」——
        #   allow_big=False 时规则明说"一条都不许有"，它照样加。所以代码兜：
        #   allow_big=False → 标记全剥；allow_big=True → 只留第一条（规则："有且仅有一条"）
        #   （先于 strip_props：大事面的判定依赖最终标记状态）
        #   2026-09-28 修：pending 存在时（大事情后续收尾），allow_big=False 也要保留 1 条标记 ——
        #   否则收尾条被剥标记 → 不算大事 → roll_and_merge 每层限 2 被裁进归档，收尾永远写不进去
        #   （实测复现：④ 额外条行已出现、模型也写了〔磕碰·痂〕带标记，但被剥掉后裁丢了）
        _mark_re = re.compile(r"[（(]还没跟他讲过[^）)]*[）)]")
        _mark_quota = (1 if allow_big else 0) + (1 if _pending_line else 0)
        _kept_mark, _fix = 0, []
        for _l in new_lines:
            if _mark_re.search(_l):
                if _kept_mark < _mark_quota:
                    _kept_mark += 1
                else:
                    _l = _mark_re.sub("", _l).rstrip()
                    log.info("[生活] 剥掉多余的突发标记（本条不该有）")
            _fix.append(_l)
        new_lines = [x for x in _fix if x.strip()]
        _raw_new = list(new_lines)   # strip 前（含〔〕标注）：pending 兜底要用标注，必须在剥标前取
        new_lines, got_props = _life_strip_props(new_lines)
        # 2026-12-05：〔子类·物象〕标注已废弃，不再要求模型写；旧标注若出现仍剥掉。
        #   面级记账走下面的关键词兜底，缺标注是正常态，不再每轮告警。
        if not new_lines:
            log.warning("[生活] 模型未返回新条目，本次放弃写回")
            if _n_reject:
                log.warning("[生活] 产出审核落账：拒收 %d / 归一 %d / 降级 0（未写回）", _n_reject, _n_norm)
            # 回修单 R3：捕获**不依赖** new_lines（它只扫聊天记录）——模型抽风一次
            #   也不能把她当天说的时间表述丢掉，所以 return 之前必须照跑一遍。
            self._capture_chain_events()
            return False
        # ④ 判据复查 + 降级（2026-10-25）：归一后仍是讲稿形态的条目直接丢（宁缺毋滥）。
        #    降级删光也**不新增早退路径**：照常走 merge（旧条目照滚、今天层空着，好过标签不滚），
        #    免得多一条要保 R3 捕获顺序的 return 分支。
        _flags = [_life_lecture_bad(l) for l in new_lines]
        if any(_flags):
            _n_drop = sum(_flags)
            for _l, _f in zip(new_lines, _flags):
                if _f:
                    log.warning("[生活] 判据降级：归一后仍是讲稿，丢弃: %s…", str(_l)[:24])
            new_lines = [l for l, f in zip(new_lines, _flags) if not f]
        if _n_reject or _n_drop:
            log.warning("[生活] 产出审核落账：拒收 %d / 归一 %d / 降级 %d", _n_reject, _n_norm, _n_drop)
        # ⑥ 写池子（2026-12-04）：不再"整体下移 + 截尾"滚动，新条目按自带日期追加进 原始事件.md。
        #   池子是只增不改的原料层，滚动/溢出归档的活交给入网后台（处理完整批移入月档）。
        #   2026-12-05：时刻由代码兜底——模型没写 HH:MM 时，按当天条目顺序补早/午/晚三个时段；
        #   今天只补到当前时刻，避免写出未来的事件。
        _today_s = local_now().strftime("%Y-%m-%d")
        _hm_now = local_now().strftime("%H:%M")
        _SEG_TIMES = ("08:00", "14:00", "19:30")
        _by_date, _bad = {}, 0
        _written_slots = set()
        for _l in new_lines:
            _d, _line = _coerce(_l, _today_s)
            if not _line:
                _bad += 1
                log.warning("[生活] 无法归一，丢弃: %s", str(_l)[:30])
                continue
            if _d > _today_s:
                _bad += 1
                log.warning("[生活] 未来日期，丢弃: %s", str(_l)[:40])
                continue
            _info = _pool_parse(_line)
            _t = str((_info or {}).get("time") or "").strip()
            if _t:
                try:
                    _hh, _mm = [int(x) for x in _t.split(":")[:2]]
                    if not (0 <= _hh <= 23 and 0 <= _mm <= 59):
                        raise ValueError
                except Exception:
                    _bad += 1
                    log.warning("[生活] 时刻非法，丢弃: %s", str(_l)[:40])
                    continue
                if _d == _today_s and _t > _hm_now:
                    _bad += 1
                    log.warning("[生活] 未来时刻 %s > %s，丢弃: %s", _t, _hm_now, str(_l)[:40])
                    continue
            if _info and not _t:
                _idx = len(_by_date.get(_d, []))
                _t = _SEG_TIMES[min(_idx, len(_SEG_TIMES) - 1)]
                if _d == _today_s and _t > _hm_now:
                    _t = _hm_now
                _line = "- " + _pool_fmt(_t, _info.get("who", ""), _info.get("body", ""),
                                         _info.get("mood", ""), _info.get("carrier", ""))
            try:
                if _t:
                    _slot_i = slot_index(datetime.strptime("%s %s" % (_d, _t), "%Y-%m-%d %H:%M"))
                    if _slot_i is not None:
                        _written_slots.add((_d, _slot_i))
            except Exception:
                pass
            _by_date.setdefault(_d, []).append(_line)
        if not _by_date:
            log.warning("[生活] 没有可写入条目（全部被未来日期/未来时刻/非法格式挡掉），本次不推进段")
            self._capture_chain_events()
            return False
        for _d in sorted(_by_date.keys()):
            _pool_append(mid_path, _d, _by_date[_d])
        log.info("[生活] 写入池子 %d 条（%s）%s",
                 sum(len(v) for v in _by_date.values()), "、".join(sorted(_by_date.keys())),
                 ("，丢弃 %d 条" % _bad) if _bad else "")
        # ── 队列写回：先收上一轮的后续，再入队本轮物象，最后决定要不要新记 pending ──
        q = _life_pending_tick(q)                # 上一轮的后续：剩余 -1，归零即清（否则她永远在病着）
        if got_props:
            q = _life_q_update(q, got_props)
        elif _chain_today:
            # 链条事件当天只写一个面，面轮转这次不抽；只能按关键词猜。
            _gf = _life_guess_faces(new_lines)
            if _gf:
                q = _life_mark_faces(q, _gf)
                log.info("[生活] 链条日：按关键词补面级记账 %s", "、".join(sorted(set(_gf))))
        else:
            # 2026-12-05：标注体系废弃后，面级记账按「这次实际要补的段」记；
            #   段跨天时 last 记到该段所属日期，不再一律记成今天。
            for (_d, _i, _n), _f, _st, _en in _slot_faces:
                q = _life_mark_faces(q, [_f], day=_d)
            log.info("[生活] 面级记账（按段硬名单）：%s",
                     " | ".join("%s %s=%s" % (d, n, f) for (d, _i, n), f, _st, _en in _slot_faces))
        if allow_big and tier == _LIFE_BIG_TIERS[1]:   # 大事情：记后续，让下一次刷新带上收尾
            _bs = next((s for f, s, _x in got_props if f == _LIFE_BIG), None)
            if not _bs:
                # 2026-09-28 pending 兜底：模型把面名当子类写（〔突发·相机摔坏〕）时，
                #   任务 A 会正确丢弃该标注 ⇒ got_props 无突发面条目 ⇒ pending 断链 ⇒
                #   后续收尾永不出现。改从【带标记行】的〔〕里再捞：取第一个不是面名的段
                #   （子类或物象皆可，用于收尾文案的"那次「X」"）。
                #   2026-09-28 23:1x 修：必须用 _raw_new（strip 前的原始行）——
                #   实测〔突发·意外收获〕的标注在 _life_strip_props 里已被剥掉，行文里找不到〔〕
                for _l in _raw_new:
                    if _LIFE_BIG_RE.search(_l):
                        _m = _LIFE_TAG_RE.search(_l)
                        if _m:
                            _segs = [x.strip(" 　-—·") for x in re.split(r"[·・|/／、,，:：]", _m.group(1))]
                            _bs = next((x for x in _segs if x and x != _LIFE_BIG and x not in _LIFE_TREE), None)
                            if _bs:
                                log.info("[生活] 大事标注子类不标准（%s），pending 用「%s」", _m.group(1), _bs)
                                break
                if not _bs:
                    # 2026-12-05：标注体系废弃后，大事行通常没有〔〕。从带标记的正文里取开头
                    #   一小段当 pending 的引子，保证"下一次刷新要收尾"这条链不断。
                    for _l in _raw_new:
                        if _LIFE_BIG_RE.search(_l):
                            _bs = _mark_re.sub("", _l).strip()
                            _bs = re.sub(r"^-\s*(\d{4}-\d{2}-\d{2}\s+)?(\d{2}:\d{2}\s+)?", "", _bs)
                            _bs = re.sub(r"^\[[^\]]+\]\s*", "", _bs).strip()[:12]
                            break
            if _bs:
                q["pending"] = {"sub": _bs, "date": local_now().strftime("%m/%d"), "left": _LIFE_BIG_DAYS}
                self.last_big_event_date = time.time()   # 冷却从"真的产出了一次"起算
                log.info("[生活] 大事情：记后续 pending「%s」，跟 %d 次刷新", _bs, _LIFE_BIG_DAYS)
        _life_q_save(self._mem_path, q)
        # 写盘成功后才推进 last_life_segment：只推进到真正写出了条目的最后一个段，
        # 模型漏掉的段不冒充已写（下次还会补）。
        _last_slot = max(_written_slots) if _written_slots else (slots[-1][0], slots[-1][1])
        self.last_life_segment = slot_key(_last_slot[0], _last_slot[1])
        self.last_life_refresh_ts = time.time()
        self._save_state()
        _missing = len(slots) - len(_written_slots)
        if _missing > 0:
            log.warning("[生活] 有 %d 个段没有写出条目；last_segment 只推进到有产出的最后一段 %s",
                        _missing, self.last_life_segment)
        # 回修单 P2-3：刷新成功落账后给链条事件盖 refreshed_for 章（记日期不记布尔，
        #   因为 when 会因 repeat 顺延而变）。失败只告警，不影响刷新。
        try:
            if _chain_targets:
                from xlib.chain_events import mark_refreshed
                mark_refreshed([_t["id"] for _t in _chain_targets])
        except Exception as _e:
            log.warning("[生活] 链条事件 refreshed_for 盖章失败（忽略）: %s", _e)
        _written_n = sum(len(v) for v in _by_date.values())
        log.info("[生活] 刷新完成: 本次写入 %d 条 / last_segment=%s / 旧标注 %s",
                 _written_n, self.last_life_segment,
                 " | ".join("%s·%s·%s" % x for x in got_props) if got_props else "无")
        # 链条事件捕获（B 批，回修单 P1-2 方案 A / R3 2026-10-23）：刷新完扫她最近 24h+
        #   的话（今天+昨天两节全部 she 行，按时间窗不按条数），提时间表述落定入库。
        self._capture_chain_events()
        return True

def _write_habit_report(mem_path, body=None):
    """把「默契候选」里已标 [待固化] 的条目写成拍板清单（桌面预览\默契-待固化.md）。

    路径规则：<记忆文件>/../../../桌面预览/；找不到目录就静默跳过。零 API。"""
    try:
        if body is None:
            h, blocks = parse_memory_blocks(Path(mem_path).read_text(encoding="utf-8", errors="ignore"))
            body = next((b for t_, b in blocks if "默契候选" in t_), [])
        items = [l[2:].replace("[待固化]", "").strip() for l in body if l.startswith("- [待固化]")]
        out_dir = Path(mem_path).parents[2] / "桌面预览"
        if not out_dir.is_dir():
            return
        lines = ["# 默契 · 待固化清单（拍板用）", "",
                 "> 来源：`他\\默契.md`（与 `记忆\\原始事件.md`（池子） 分开）的「默契候选」区。",
                 "> 门槛：同一行为 **跨 ≥%d 天、出现 ≥%d 次** 才被标进来（本地统计，零 API）。" % (HABIT_MIN_DAYS, HABIT_MIN_HITS),
                 "> 你勾中的 → 手动搬进「相处默契」区（它是每轮注入的地基）；没勾的留在候选区继续攒。", ""]
        if items:
            lines += ["## 待你拍板（%d 条）" % len(items), ""] + ["- [ ] " + x for x in items]
        else:
            lines += ["## 待你拍板（0 条）", "", "（候选区里还没有攒够门槛的行为）"]
        lines += ["", "---", "_由 brain.py 每次沉淀后自动刷新_" ]
        _atomic_write(out_dir / "默契-待固化.md", "\n".join(lines) + "\n")
    except Exception as e:
        log.warning(f"[记忆] 默契清单生成失败: {e}")

HABIT_MIN_DAYS = 3

HABIT_MIN_HITS = 3

HABIT_SIM_THR = 0.55

def _net_promise_add(texts, path=None):
    """2026-12-05：新抽出的约定写进记忆网络（status=pending），返回成功（含已存在）的文本列表。
    约定.md 是暂存区：本函数返回非空 ⇒ 调用方把条目出队、不进 md；返回空 ⇒ 留 md 下次重试。

    2026-12-07：路径可注入。此前写死 `<root>/companion-ui/记忆/记忆网络.json`，
    任何用临时 MemoryKeeper 跑 `_do_summarize` 的测试都会把假约定写进生产网络（已踩过一次）。"""
    ok = []
    try:
        import json, hashlib
        from pathlib import Path
        p = Path(path) if path else (
            Path(__file__).resolve().parent.parent / "companion-ui" / "记忆" / "记忆网络.json")
        if not p.exists():
            return []
        d = json.loads(p.read_text(encoding="utf-8"))
        ms = d.get("memories") or []
        have = {m.get("id") for m in ms}
        for t in (texts or []):
            t = str(t).strip()
            if not t:
                continue
            _id = "p_" + hashlib.md5(t.encode("utf-8")).hexdigest()[:8]
            if _id in have:
                ok.append(t)
                continue
            ms.append({"id": _id, "title": t[:14], "keys": [], "tags": ["约定", "新约定"],
                       "note": t, "mood": [], "who": "both", "type": "A",
                       "status": "pending", "due": None})
            have.add(_id)
            ok.append(t)
        d["memories"] = ms
        p.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        return ok
    except Exception as e:
        log.warning("[记忆] 约定入网失败（留在暂存区等重试）: %s", e)
        return []


def promote_habits(path, min_days=HABIT_MIN_DAYS, min_hits=HABIT_MIN_HITS, thr=HABIT_SIM_THR):
    """扫「默契候选」区：同一行为跨 ≥min_days 天、出现 ≥min_hits 次 ⇒ 标 `[待固化]`。

    纯本地计算、零 API。只有标了 [待固化] 的才值得拿给用户拍板。
    返回达门槛的组数。"""
    try:
        p = Path(path)
        if not p.exists():
            return 0
        text = p.read_text(encoding="utf-8", errors="ignore")
        header, blocks = parse_memory_blocks(text)
        target = None
        for title, body in blocks:
            if "默契候选" in title:
                target = (title, body)
                break
        if not target:
            return 0
        _title, body = target
        idx = [i for i, l in enumerate(body) if l.startswith("- ")]
        if not idx:
            _write_habit_report(p, body)      # 空候选区也要把清单刷成"0 条"
            return 0
        items = []
        for i in idx:
            marked = body[i].startswith("- [待固化]")
            core = re.sub(r"^-\s*(\[待固化\])?\s*", "", body[i]).strip()
            m = re.search(r"[（(]\s*(\d{1,2})[/-](\d{1,2})\s*[）)]\s*$", core)
            items.append({
                "i": i, "marked": marked,
                "txt": (core[:m.start()].strip() if m else core),
                "date": ("%s/%s" % (m.group(1), m.group(2))) if m else "",
            })
        clusters = []
        for it in items:
            for c in clusters:
                if sim_ratio(it["txt"], c["rep"]) >= thr:
                    c["items"].append(it)
                    break
            else:
                clusters.append({"rep": it["txt"], "items": [it]})
        promoted, changed = 0, False
        for c in clusters:
            days = {x["date"] for x in c["items"] if x["date"]}
            if len(c["items"]) >= min_hits and len(days) >= min_days:
                promoted += 1
                for x in c["items"]:
                    if not x["marked"]:
                        body[x["i"]] = "- [待固化] " + body[x["i"]][2:]
                        changed = True
        if changed:
            _atomic_write(p, render_memory_text(header, blocks))
            log.info(f"[记忆] 默契候选：{promoted} 组已达门槛（≥{min_days}天/≥{min_hits}次）→ 已标 [待固化]")
        _write_habit_report(p, body)      # 拍板清单（桌面预览，随时可看）
        return promoted
    except Exception as e:
        log.warning(f"[记忆] 默契候选统计失败: {e}")
        return 0
