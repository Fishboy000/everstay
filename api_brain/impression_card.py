# -*- coding: utf-8 -*-
"""用户印象卡（角色视角）。

设计（2026-09-10 定）：人物卡 = 角色对用户的印象，从回忆与当下自然生长。
2026-12-04 拆分：
- 「固定区」并入 `他\档案.md` 的「我眼里的他」（人工拍板，模型无权写）；
- 「近期印象」（原可变区）搬到 `他\我们.md`，MemoryKeeper 沉淀节律上自动刷新（覆盖式，过时即换不累积）；
- 「待固化」也在 `他\我们.md`，模型可留一行"建议固化"，转正须人工。

铁律（同记忆网络）：任何异常 → 静默降级为"不注入/不刷新"，绝不拖累聊天主流程。
运行期注入走 mtime 缓存，零重复 IO。
"""
import json
import os
import re
import time
from datetime import date, datetime
from pathlib import Path

from xlib.common import anchor_rel_time, rel_date_tag, ROOT   # 锚定落盘 + 注入时贴相对日期标签（2026-11-22）
from xlib.prompt_library import load_prompt_block
import memory_guard
import logging
log = logging.getLogger("impression_card")

# 可变区两次刷新的最小间隔（小时）——挂 reload_hook（大小总结都触发），用限频对齐大总结节律
_last_refresh_ts = 0.0

# R6（2026-10-04）：最近一次刷新检出的"混合行"（事件与状态挤一行），供 brain 记 job_record warning（不改内容）
_last_mixed_warns = []

# A9（2026-11-13）：最近一次「没刷新」的原因码。
#   原来 refresh_variable 有 8 个 `return False`，调用方只能看到 bool ⇒ 台账上全是同一条
#   `wrote:false`，分不清「限频没到（设计内，占绝大多数）」与「真失败（解析不出/料不足）」。
#   实测 83 次 wrote:false 里绝大多数是 min_interval_h=6 的限频，却被当成异常反复排查。
_last_skip_reason = ""

# 2026-12-08：最近一次刷新被「记忆守卫」拦下的条目（主语倒置/无来源），供 brain 记日志。
_last_guard_rejects = []


def last_guard_rejects():
    """返回最近一次刷新被守卫拦下的条目（无则 []）。"""
    return list(_last_guard_rejects)


def last_skip_reason():
    """最近一次 refresh_variable 未刷新/未写入的原因码（成功 ⇒ ""）。"""
    return _last_skip_reason


def last_mixed_warns():
    """返回最近一次刷新检出的混合行列表（无则 []）。"""
    return list(_last_mixed_warns)


_MIX_DATE_RE = re.compile(r"\d{1,2}/\d{1,2}|\d{4}-\d{1,2}-\d{1,2}|\d{1,2}月\d{1,2}日")
_MIX_WORDS = ("倒是", "但是", "不过", "结果")


def mixed_lines(bullets):
    """R6：校验刷新产物——一行含 ≥2 个日期/时间锚，或 1 个日期且含状态转折词 ⇒ 疑似混合行。

    只报告、不改内容；由 brain 在刷新成功后记 job_record("refresh_mixed_line") 软告警。"""
    out = []
    for b in bullets or []:
        s = str(b).strip()
        dates = _MIX_DATE_RE.findall(s)
        if len(dates) >= 2 or (len(dates) >= 1 and any(w in s for w in _MIX_WORDS)):
            out.append(s)
    return out


# ---------------- 文件解析 ----------------
def _split_sections(text):
    """按 '## ' 标题切块。返回 {标题: [行]}，标题保留原文（含日期注记）。"""
    secs, cur, buf = {}, None, []
    for line in text.splitlines():
        if line.startswith("## "):
            if cur is not None:
                secs[cur] = buf
            cur, buf = line.strip(), []
        elif cur is not None:
            buf.append(line)
    if cur is not None:
        secs[cur] = buf
    return secs


def _body_lines(lines):
    """有效正文行：去空行、去 > 引导行。"""
    return [l for l in lines if l.strip() and not l.strip().startswith(">")]


# ---------------- 每轮注入 ----------------
_card_cache = {"path": None, "mtime": None, "note": ""}


_PERSONA_NAME_CACHE = ""

def _persona_name() -> str:
    """当前角色名（brain_config → personas/<x>.json 的 name）；读不到 → "小满"。（开源解耦 W4）"""
    global _PERSONA_NAME_CACHE
    if _PERSONA_NAME_CACHE:
        return _PERSONA_NAME_CACHE
    try:
        from xlib.llm import load_config
        _c, _p, _pe = load_config()
        _PERSONA_NAME_CACHE = str((_p or {}).get("name") or "小满")
    except Exception:
        _PERSONA_NAME_CACHE = "小满"
    return _PERSONA_NAME_CACHE

def _tag_prefix() -> str:
    """记忆/印象条目说话人标签前缀 [角色名]。（开源解耦 W4）"""
    return "[" + _persona_name() + "]"

def get_card_note(cfg, user_id):
    """注入用印象卡文本。非目标联系人/未启用/任何异常 → 返回 ''（不注入）。"""
    try:
        ic = (cfg or {}).get("impression_card") or {}
        if not ic.get("enabled", True) or str(user_id) != str(ic.get("uid", "")):
            return ""
        p = Path(ic["path"])
        if not p.exists():
            return ""
        mt = p.stat().st_mtime
        if _card_cache["path"] == str(p) and _card_cache["mtime"] == mt and _card_cache.get("day") == date.today().isoformat():
            return _card_cache["note"]
        secs = _split_sections(p.read_text(encoding="utf-8", errors="ignore"))
        # 2026-12-04：原「## 可变区」已改名「## 近期印象」（搬进 他\我们.md）；别名兼容旧文件
        var_key = next((k for k in secs if k.startswith("## 近期印象") or k.startswith("## 可变区")), None)
        var = _body_lines(secs.get(var_key, [])) if var_key else []
        # 2026-12-04：原「固定区」已并入 他\档案.md 的「我眼里的他」，而档案每轮整篇注入 ⇒
        #   这里不再拼固定区，否则同一段印象每轮进两遍。档案侧读不到也不影响本函数。
        # D5（默认关）：timeliness 视图分支 —— 开时用台账折叠替换可变区；关时与现状字节级相同
        try:
            tl = (cfg or {}).get("timeliness") or {}
            if tl.get("view_enabled", False):
                import timeliness
                ldg = timeliness.load_ledger(timeliness.LEDGER_PATH)
                if ldg:
                    v = timeliness.build_view(ic["path"], ldg, today=date.today())
                    # R5乙（2026-10-04 拍板）：锚点现算行追加在视图后（注册表有 anchor、台账未覆盖的 aspect）
                    a = timeliness.anchor_view_lines(ldg, None, date.today())
                    if v:
                        lines = v.splitlines() + a
                    elif a:
                        lines = a
                    else:
                        lines = []
                    if lines:
                        var = lines
                        try:
                            mt = (mt, timeliness.LEDGER_PATH.stat().st_mtime)   # 台账变动时缓存失效
                        except Exception:
                            log.warning("[get_card_note] 静默异常（原 except: pass）", exc_info=True)
        except Exception:
            log.warning("[get_card_note] 静默异常（原 except: pass）", exc_info=True)
        if not var:
            return ""
        parts = ["[印象卡·你心里对他的印象——私密内心认知，自然体现即可，别直接念出来]"]
        parts.append("（近期印象·最近攒下的观察，不是今天发生的事）\n" + rel_date_tag("\n".join(var), replace=True))
        note = "\n\n".join(parts)
        _card_cache.update(path=str(p), mtime=mt, note=note, day=date.today().isoformat())
        return note
    except Exception:
        return ""


# 提示词正文已迁到 api_brain\rules\后台提示词库.md：
#   「印象卡·刷新」（V1 基线）/「印象卡·刷新·V2」（分行硬约束版）。
#   本模块只按开关选块，不在代码里留第二份正文，避免改一处漏一处。
#   R6（2026-10-04）：V2 受 timeliness.refresh_split_enabled 控制，默认 false。


def _date_tag(ts):
    """ISO ts → `11/18 19:59`；解析不了就空。给刷新料源带日期，治“随手锚 12/6”。"""
    s = str(ts or "").strip()
    if not s:
        return ""
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).strftime("%m/%d %H:%M")
    except Exception:
        return ""


def _anchor_line(text, ts):
    """把这句话里的相对时间按【它说出的那天】换算，而不是按今天（治“今晚上→12/8”）。"""
    s = str(text or "")
    try:
        base = date.fromisoformat(str(ts or "")[:10])
    except Exception:
        return s
    try:
        return anchor_rel_time(s, base)
    except Exception:
        return s


def _bullet_base_date(text):
    """生成条目的相对时间基准：条目自带 M/D 就用它，否则用今天。"""
    s = str(text or "")
    m = re.match(r"^(\d{1,2})/(\d{1,2})", s.strip())
    if not m:
        m = re.search(r"(\d{1,2})/(\d{1,2})", s)
    if m:
        try:
            return date(date.today().year, int(m.group(1)), int(m.group(2)))
        except Exception:
            pass
    return date.today()


def recent_lines_from_history(cfg, uid=None, n=200):
    """从【流水档】取最近 n 条【他的发言】（2026-10-04，治"可变区该更新却一直不变"）。

    为什么不再用 today_buf：它是"当天 + 自上次大总结以来"的薄窗口，
      ① 每次 full 总结成功后会 `self.today_buf = []` 清空，而刷新 hook 是在清空之后才调的 ⇒ 恒拿到空缓冲；
      ② 就算没清空，它也常只有几行；而印象卡要的是"近期（跨天）"。
    为什么只取他的发言：实测——把他的+她的都喂进去，刷出来的可变区会混进"我自己的事"
      （"我这边雨下了一夜…"），而那一区只该写"他"（她自己的事归「最近的事」区）。
    2026-12-08：每条带上 `11/18 19:59` 日期前缀，模型不再把旧事随手锚成“12/6”。
    任何异常 → 返回 []（调用方回退 today_buf）。
    """
    try:
        ic = (cfg or {}).get("impression_card") or {}
        uid = uid or ic.get("uid")
        hd = str((cfg or {}).get("history_dir") or "")
        if not uid or not hd:
            return []
        p = Path(hd) / f"{uid}.jsonl"
        if not p.exists():
            return []
        nick = str(ic.get("nick") or "")
        out = []
        for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line or line[0] != "{":
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            if str(r.get("direction")) != "in":     # 只要他的发言
                continue
            m = str(r.get("message") or "").strip()
            if m:
                m = _anchor_line(m, r.get("ts"))     # 相对时间按这句话说出的那天换算
                dt = _date_tag(r.get("ts"))
                out.append(f"[{nick}] {dt} {m}" if dt else f"[{nick}] {m}")
        return out[-int(n):]
    except Exception:
        return []


def her_context_from_history(cfg, uid=None, n=80):
    """取【她的相关原话】给刷新做事实核对（2026-12-08）。

    只取两类，避免把“我自己的事”整段倒进印象区：
      ① 她自己发言里带身体/伤口词的；
      ② 他发言里带身体/伤口词（或“伤着我”）前后 ±2 条内她的回应。
    返回 `[角色] 11/18 19:52 …`；异常 → []。
    """
    try:
        ic = (cfg or {}).get("impression_card") or {}
        uid = uid or ic.get("uid")
        hd = str((cfg or {}).get("history_dir") or "")
        if not uid or not hd:
            return []
        p = Path(hd) / f"{uid}.jsonl"
        if not p.exists():
            return []
        rows = []
        for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line or line[0] != "{":
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            rows.append({
                "dir": str(r.get("direction") or ""),
                "msg": str(r.get("message") or "").strip(),
                "ts": r.get("ts"),
            })
        selected = set()
        for i, r in enumerate(rows):
            if r["dir"] == "out" and memory_guard.has_body_word(r["msg"]):
                selected.add(i)
        for i, r in enumerate(rows):
            if r["dir"] != "in":
                continue
            if not (memory_guard.has_body_word(r["msg"]) or "伤着我" in r["msg"]):
                continue
            for j in range(max(0, i - 2), min(len(rows), i + 3)):
                if rows[j]["dir"] == "out":
                    selected.add(j)
        out = []
        for i in sorted(selected):
            r = rows[i]
            if not r["msg"]:
                continue
            msg = _anchor_line(r["msg"], r["ts"])     # 相对时间按她说话那天换算
            dt = _date_tag(r["ts"])
            out.append(f"{_tag_prefix()} {dt} {msg}" if dt else f"{_tag_prefix()} {msg}")
        return out[-int(n):]
    except Exception:
        return []


def known_facts_from_memory(cfg, n=10):
    """记忆文件「你告诉我的事」区最近 n 条 —— 给刷新当【权威标尺】（2026-10-04）。

    治病：刷新原来的输入只有【近期对话】+【旧可变区】，规则说的"现状"就是那几十条对话；
    只要对话里没再提某件事，它就**没依据**舍弃旧条目 ⇒ 旧口径自我延续
    （实测：窗口里明明有"膝盖现在好了已经"，它照样写"膝盖阴天不老实"）。
    """
    try:
        mem_cfg = (cfg or {}).get("memory") or {}
        mf = str(mem_cfg.get("memory_file") or "")
        # 2026-12-04：主库已废弃，「你告诉我的事」搬到 他\他说的.md（节名「他说的」）。
        #   优先读它；读不到再退回 memory_file 的旧节解析（兼容旧布局）。
        _told = str(mem_cfg.get("told_file") or "")
        if not _told and mf:
            _told = str(Path(mf).parent.parent / "他" / "他说的.md")
        body = ""
        if _told and Path(_told).exists():
            _ts = _split_sections(Path(_told).read_text(encoding="utf-8", errors="ignore"))
            _k = next((k for k in _ts if "他说的" in k), None)
            if _k:
                body = "\n".join([l.strip() for l in _ts[_k]
                                  if l.strip().startswith("- ")][-int(n):])
        if not body and mf and Path(mf).exists():
            raw = Path(mf).read_bytes()
            for enc in ("utf-8", "utf-8-sig", "utf-16"):
                try:
                    txt = raw.decode(enc)
                    break
                except Exception:
                    txt = ""
            if txt:
                secs = _split_sections(txt)
                key = next((k for k in secs if "你告诉我的事" in k), None)
                if key:
                    body = "\n".join([l.strip() for l in secs[key]
                                      if l.strip().startswith("- ")][-int(n):])
        # 2026-12-04：标尺里的「固定区」已并入 他\档案.md 的「我眼里的他」（原逻辑读印象卡固定区）。
        #   固定区是人工拍板、每轮注入的那份，权威性高于沉淀记忆，故排在前面。
        try:
            ic = (cfg or {}).get("impression_card") or {}
            cp = str(ic.get("path") or "").replace("{ROOT}", str(ROOT))
            pp = str(ic.get("profile_path") or "").replace("{ROOT}", str(ROOT))
            if not pp and cp:
                pp = str(Path(cp).parent / "档案.md")
            _fixed = ""
            if pp and Path(pp).exists():
                _txt = Path(pp).read_text(encoding="utf-8", errors="ignore")
                _fixed = "\n".join(_body_lines(_split_sections(_txt).get("## 我眼里的他", []))).strip()
            if not _fixed and cp and Path(cp).exists():      # 旧布局兼容（固定区还在印象卡里）
                _fixed = "\n".join(_body_lines(_split_sections(
                    Path(cp).read_text(encoding="utf-8", errors="ignore")).get("## 固定区", []))).strip()
            if _fixed:
                return ("【他的印象·我眼里的他（人工拍板，优先级最高，冲突时以它为准）】\n" + _fixed
                        + (("\n\n【记忆·你告诉我的事】\n" + body) if body else ""))
        except Exception:
            log.warning("[known_facts] 档案「我眼里的他」并入失败（退回只用记忆条目）", exc_info=True)
        return body
    except Exception:
        return ""


def _guard_log_path(ic):
    p = str((ic or {}).get("guard_log_path") or "")
    if p:
        return Path(p.replace("{ROOT}", str(ROOT)))
    return Path(ic["path"]).parent.parent / "记忆" / "记忆守卫-待核.jsonl"


def _append_guard_log(ic, rejected, facts):
    """被守卫拦下的条目落 JSONL，不写进卡片、不注入；异常静默。"""
    try:
        p = _guard_log_path(ic)
        p.parent.mkdir(parents=True, exist_ok=True)
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(p, "a", encoding="utf-8") as f:
            for r in rejected or []:
                f.write(json.dumps({
                    "ts": ts, "bullet": r.get("bullet", ""),
                    "reason": r.get("reason", ""), "evidence": r.get("evidence", ""),
                    "facts": facts or [],
                }, ensure_ascii=False) + "\n")
    except Exception:
        log.warning("[印象卡] 守卫待核日志写入失败（不影响刷新）", exc_info=True)


def refresh_variable(cfg, call_fn, recent_lines, known_facts=None, her_lines=None):
    """刷新可变区。call_fn(system, user, temperature, max_tokens)->str。

    2026-12-08：`her_lines` 是她的相关原话（只作事实核对，不写她的私事）；
    和她/他的身体事实一起进 `memory_guard`，生成后先守卫再落盘。
    任何异常/信息不足/限频未到 → 文件不动，返回 False。
    A9（2026-11-13）：每个 False 分支都落一个原因码到 `_last_skip_reason`，调用方可分辨
    「限频没到（设计内）」与「真失败」；原因码经 last_skip_reason() 取。"""
    global _last_refresh_ts, _last_mixed_warns, _last_skip_reason, _last_guard_rejects
    _last_skip_reason = ""
    _last_guard_rejects = []
    try:
        ic = (cfg or {}).get("impression_card") or {}
        if not ic.get("enabled", True):
            _last_skip_reason = "switched_off"
            return False
        p = Path(ic["path"])
        if not p.exists():
            _last_skip_reason = "no_card_file"
            return False
        min_h = float(ic.get("min_interval_h", 6))
        if time.time() - _last_refresh_ts < min_h * 3600:
            _last_skip_reason = "throttled_%gh" % min_h    # 设计内：限频没到，不是故障
            return False
        # 近期对话过滤：只留他的发言和她的回复（today_buf 是全部联系人混流的）
        nick = str(ic.get("nick", ""))
        nick_tag = f"[{nick}]"
        lines = [str(l).rstrip() for l in (recent_lines or []) if str(l).strip()]
        lines = [l for l in lines if l.startswith(nick_tag)][-200:]   # 只喂他的发言；窗口 60→200（跨天事实会掉出窄窗口）
        if len(lines) < 5:
            _last_skip_reason = "few_lines_%d" % len(lines)
            return False
        # 2026-12-08：她的相关原话 + 程序抽取的身体事实表（治“他/你/我”主语倒置）
        her = [str(l).rstrip() for l in (her_lines or []) if str(l).strip()]
        her = [l for l in her if l.startswith(_tag_prefix())][-80:]
        facts = memory_guard.extract_body_facts(lines + her)
        fact_block = memory_guard.fact_table_text(facts)

        text = p.read_text(encoding="utf-8", errors="ignore")
        secs = _split_sections(text)
        # 2026-12-04：段名「## 可变区」→「## 近期印象」
        var_key = next((k for k in secs if k.startswith("## 近期印象") or k.startswith("## 可变区")), None)
        if var_key is None:
            _last_skip_reason = "no_variable_section"
            return False
        cur_var = "\n".join(_body_lines(secs[var_key])) or "（空）"

        # R6：刷新侧 prompt 开关（false=V1 基线；true=V2 分行硬约束，上线前须 A/B）
        _tl_cfg = (cfg or {}).get("timeliness") or {}
        _block = "印象卡·刷新·V2" if _tl_cfg.get("refresh_split_enabled", False) else "印象卡·刷新"
        try:
            prompt = load_prompt_block(_block)
        except Exception as e:
            # 提示词库缺块/读失败：本轮不刷，不拿旧常量兜底（避免两套正文悄悄分叉）
            log.error("[印象卡] 提示词库读取失败 %s: %s，本轮不刷新", _block, e)
            _last_skip_reason = "prompt_missing:" + _block
            return False
        _user = (
            f"【程序核对的事实·身体/伤口类（硬约束：主语以这里为准，冲突时不要写旧口径）】\n{fact_block}\n\n"
            f"【她已知的最新事实】（权威——与它冲突的旧条目一律舍弃，不许续写旧口径；"
            f"同一件事有多条时**以日期最新的那条为准**，更早的并列状态算已被覆盖）\n{known_facts or '（无）'}\n\n"
            f"【当前可变区】\n{cur_var}\n\n"
            f"【近期对话·他说的（已带日期）】\n" + "\n".join(lines)
        )
        if her:
            _user += "\n\n【她的相关原话·只作事实核对，不要写她的私事】\n" + "\n".join(her)
        raw = call_fn(prompt, _user, 0.3, 400)
        m = re.search(r"\{.*\}", re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.S), re.S)
        if not m:
            _last_skip_reason = "no_json"
            return False
        obj = json.loads(m.group(0))
        bullets = []
        for b in (obj.get("variable") or [])[:6]:
            t = re.sub(r"\s+", " ", str(b)).strip().lstrip("-·")
            t = re.sub(r"^[（(【]?(近期|最近)印象?[）)】]?[:：]?\s*", "", t).strip()
            if t and len(t) <= 80:
                t = anchor_rel_time(t, _bullet_base_date(t))   # 相对时间按条目自带日期换算，不是按今天
                bullets.append(t)
        if not bullets:
            _last_skip_reason = "no_bullets"
            return False
        # 2026-12-08：写前守卫——只拦“他+身体事实”但事实表没有他对应事实的条目
        safe, rejected = memory_guard.guard_bullets(bullets, facts, only_flip=False)
        _last_guard_rejects = rejected
        if rejected:
            _append_guard_log(ic, rejected, facts)
        if not safe:
            _last_skip_reason = "no_bullets_after_guard_%d" % len(rejected)
            return False
        bullets = safe
        promote = str(obj.get("promote") or "").strip()[:80]

        # 重写「近期印象」段（2026-12-04 原「可变区」）
        all_lines = text.splitlines()
        i = next(idx for idx, l in enumerate(all_lines)
                 if l.strip().startswith("## 近期印象") or l.strip().startswith("## 可变区"))
        j = next((idx for idx in range(i + 1, len(all_lines)) if all_lines[idx].startswith("## ")), len(all_lines))
        today = time.strftime("%Y-%m-%d")
        new_sec = [f"## 近期印象（{today} 刷新）", ""]
        new_sec += [f"- {b}" for b in bullets]
        new_sec += [""]
        all_lines[i:j] = new_sec

        # 待固化建议（转正须人工）：去重、最多留 3 条
        if promote:
            k = next((idx for idx, l in enumerate(all_lines) if l.strip().startswith("## 待固化")), None)
            if k is not None:
                old = [l[2:].strip() for l in all_lines[k + 1:] if l.strip().startswith("- ")]
                if not any(promote == o or promote in o or o in promote for o in old):
                    old.append(promote)
                tail = [f"- {o}" for o in old][-3:]
                end = next((idx for idx in range(k + 1, len(all_lines)) if all_lines[idx].startswith("## ")), len(all_lines))
                all_lines[k:end] = ["## 待固化（模型建议区，用户拍板后才进 档案.md 的「我眼里的他」）", ""] + tail

        tmp = str(p) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write("\n".join(all_lines).rstrip("\n") + "\n")
        os.replace(tmp, p)
        _last_refresh_ts = time.time()
        _last_skip_reason = ""      # 成功 ⇒ 清空原因码
        # R6：刷新成功后校验混合行（只留痕，不改内容）；brain 侧 job_record("refresh_mixed_line")
        _last_mixed_warns = mixed_lines(bullets)
        return True
    except Exception as e:
        _last_skip_reason = "exception: %s" % str(e)[:60]
        return False
