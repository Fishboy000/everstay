# -*- coding: utf-8 -*-
"""
QQ 分身 API 大脑 v1 (api_brain)
================================
替代「旧轮询窗口」的插件式 API 大脑：
  收: bridge 写 .reply_request.json  →  本进程轮询发现新消息
  想: 人格插件(personas/) + 联系人历史 jsonl  → 调 provider 插件(providers/) 的 OpenAI 兼容 API
  发: 覆写 .reply_response.json  →  bridge 发 QQ 并标记已回复

零第三方依赖（仅标准库 urllib）。协议 100% 兼容现有 bridge v9。
"""
import json
import os
import sys
import difflib
import queue
import random
import threading
import time
from difflib import SequenceMatcher
import logging
import re
import atexit
import urllib.request
import urllib.error
from pathlib import Path
from datetime import datetime, timedelta
from xlib.clock import local_now


# 记忆网络检索（独立模块 memory_network.py；其内部已全异常兜底，导入再兜一层）
try:
    from memory_network import recall_prefix, recall_consumed, sanitize_unknown_location, recent_events_note, crossline_recent_note
except Exception as _e:
    def recall_prefix(*_a, **_k):
        return ""

    def recall_consumed(*_a, **_k):
        return {}

    def sanitize_unknown_location(_prefix, text):
        return text

    def recent_events_note(*_a, **_k):
        return ""

    def crossline_recent_note(*_a, **_k):
        return []

# 印象卡（独立模块 impression_card.py；内部全异常兜底：异常→不注入/不刷新）
try:
    import impression_card
except Exception:
    impression_card = None

from xlib.common import (
    BASE_DIR,
    ROOT,
    CONFIG_FILE,
    PROVIDERS_DIR,
    PERSONAS_DIR,
    _LOG_FILE,
    _LOG_MAX_BYTES,
    _LOG_BACKUP_COUNT,
    _MOBILE_LOG_FILE,
    _build_log_handlers,
    _LOG_HANDLERS,
    log,
    STYLE_RULES,
    STYLE_RULE_IMAGE,
    ACTION_HE_RULE,
    QQ_FACE_WHITELIST,
    anchor_rel_time, dialect_hint_for,  # 时间锚定 / 方言命中提示（命中才注入 user 侧）
)

# ---- 2026-10-18 brain 拆分·批次 0：LLM 基础设施搬到 xlib/llm.py ----
# 这里 from-import 重新导出，既有 `from brain import load_config` 全部照旧可用。
# ⚠️ 不要改成 `import xlib.llm` + 前缀调用：测试靠 brain.call_api = fake 打桩。
from xlib.llm import (
    _API_MAX_ATTEMPTS,
    _expand_root,
    call_api,
    load_config,
    load_aux_provider,
    load_provider_by_name,
    resolve_api_key,
    _https_urlopen,
)

# ---- 2026-10-18 brain 拆分·批次 1：出口清洗搬到 xlib/outbound.py ----
# 消 Z01↔Z12 循环：本文件只留三行组合器 _clean_outbound_text（它要用解析侧的守卫）。
from xlib.outbound import (
    IMAGE_EXTS,
    IMAGE_FEATURE_ENABLED,
    _CQ_ANY_SEG_RE,
    _CQ_SEG_RE,
    _img_in_lib,
    list_image_lib,
    merge_face_replies,
    sanitize_face_cq,
    strip_official_face_tags,
    strip_yo_opener,
)

# ---- 2026-10-18 brain 拆分·批次 2 配套：长文本拆条下沉（纯函数）----
from xlib.text_split import sim_ratio, smart_split_text, split_sentence_pack

# ---- 2026-10-18 brain 拆分·批次 5 第一层：时间格式化下沉 ----
from xlib.timefmt import WEEK_CN, _iter_ts, _parse_ts, fmt_ago_precise, fmt_span, fmt_last_self_note

# ---- 2026-10-18 brain 拆分·批次 5 第二层前置：环境注记的「料」下沉 ----
# 主动消息要问「今天什么节/天气/快到的纪念日」，下沉后两个消费者都只依赖 xlib。
from xlib.env_notes import (
    IMPORTANT_DATES_FILE,
    IMPORTANT_DATES_WINDOW,
    _CAL_FEST_KEEP,
    _CAL_MEMO,
    _CAL_NEXT_DAYS,
    _CAL_PREV_DAYS,
    _WEATHER_CACHE,
    _WEATHER_T,
    _WEATHER_URL,
    _WEEKDAY_CN,
    WX_HARD_RULE,
    WX_FACT_RULE,
    _cal_day,
    _cal_fest_at,
    calendar_brief,
    calendar_near_event,
    get_calendar_note,
    get_today_facts_note,
    get_weather_note,
    weather_sig,
    important_date_note,
    load_important_dates,
    pick_important_date,
    refresh_weather_bg,
)

# ---- 2026-10-21：「他此刻」的事实源（手动维护 + 读取时判新鲜度，治「拿往事当现在」）----
from xlib.his_facts import get_his_facts_note

# ---- 2026-10-22：链条事件与日期固化（她随口编的时间 → 之后不能自相矛盾的事实）----
# 链条件只进 user 侧 notes（见 build_env_note 调用点），⛔ 不碰 system（废前缀缓存）。
from xlib.chain_events import chain_event_note, mark_mentioned

# ---- 2026-10-18 brain 拆分·批次 5 主体：主动消息的「想」搬到 proactive.py ----
# 发送编排（_send_via_note / _proactive_send / maybe_proactive）留在本文件。
# ---- 2026-10-18 brain 拆分·批次 6：记忆/人格文件读取工具并入 xlib/memory_io.py ----
from xlib.memory_io import (
    ARCHIVE_SECTIONS,
    _MIDMEM_NOTE_HEADER,
    _history_window,
    _midmem_note_cache,
    _ts_to_dt,
    load_persona_files,
    sections_smart,
)

# ---- 2026-10-18 brain 拆分·批次 7：读侧（历史/归一/折叠/时间锚点）搬到 history.py ----
# ---- 2026-10-18 brain 拆分·批次 8：记忆面板拍板消费端搬到 board.py ----
# ---- 2026-10-18 brain 拆分·批次 9：配角的一轮（判定/门禁/落盘）搬到 side_turn.py ----
# 2026-12-21：配角引擎整块已砍（见 旧备份/配角机制归档-20261221/），此处不再导入 side_turn。
# ---- 2026-10-18 brain 拆分·批次 10：语音闸门/TTS 搬到 voice.py（语音侧改造完工后）----
# ---- 2026-10-18 brain 拆分·批次 11：mode / 括号纪律 / 单实例锁 / 设定前缀 四块小件 ----
from setting_prefix import (memory_prompt, SETTING_PREFIX_CAP, SETTING_PREFIX_ON,
                           _PREFIX_LEAD, build_memory_setting_prefix)
from xlib.prompt_library import load_prompt_block, load_main_prompt_block, render_prompt
from xlib.lock import INSTANCE_LOCK_PORT, _acquire_instance_lock
from xlib.stage_parens import (IMAGINE_PAREN_RE, STAGE_PAREN_RE,
                               strip_stage_parens)
from xlib.ui_mode import (RULES_DIR, UI_STATE_TTL_SECONDS, _PREV_MODE_FILE, _load_prev_mode,
                          _save_prev_mode, read_ui_mode)

from voice import (
    VOICE_SCENE_BLOCK_KEYWORDS,
    VOICE_SCENE_HIGH_KEYWORDS,
    _strip_for_tts,
    load_voice_state,
    prepare_tts_text,
    save_voice_state,
    tts_synthesize,
    voice_gate,
    voice_gate_cfg,
    voice_gate_decide,
    voice_gate_scene_weight,
    voice_gate_time_weight,
    wsl_path_to_windows,
)

from board import (
    _BOARD_REQ_NAME,
    _BOARD_RESP_NAME,
    _board_backup,
    _board_key_match,
    _board_norm,
    _board_req_path,
    _board_resp_path,
    _do_drop_candidate,
    _do_drop_impression,
    _do_promote_habit,
    _do_promote_impression,
    _process_board_request,
)

from history import (
    DIALOG_STAMP_MIN,
    _CQ_FACE_SEG_RE,
    _CQ_REPLY_SEG_RE,
    _SELF_FOLD_MARK,
    _hist_json_on,
    _load_time_anchors,
    _mm_line_followed_up,
    _norm_face_seg,
    _qq_msg_text_by_id,
    _sim_world_ok,
    _split_short_sents,
    _tl_grade,
    build_midmem_note,
    fold_own_repeats,
    fmt_gap,
    fmt_past_chat,
    load_history_tail,
    load_sim_history_split,
    normalize_incoming_text,
    patch_history_records,
    split_window_recs,
    to_dialogue,
)

from proactive import (
    _proactive_cfg,
    _pro_state_path,
    _load_pro_state,
    _save_pro_state,
    _pro_user_state,
    _in_pro_window,
    PRESENCE_FILE_NAME,
    PRESENCE_TTL_SECONDS,
    _presence_alive,
    _has_unreplied,
    _hook_cn_grams,
    _HOOK_STOP3,
    _HOOK_STOP34,
    _HOOK_FUNC_CHARS,
    _hook_event_features,
    _memory_hook_note,
    _cool_state_frame,
    _pro_filter_persona_for_proactive,
    _proactive_note,
    _last_turn_is_bye,
    _PRO_LEAVE_HINT,
    _PRO_RETURN_HINT,
    _pro_in_leaving,
    _pro_norm,
    _pro_is_dup,
    _pro_record_attempt,
    _followup_note,
    _dedupe_batch_replies,
)

# ---- 2026-10-18 brain 拆分·批次 4 前置：记忆文件读写纯工具搬到 xlib/memory_io.py ----
# 先下沉这一个面：MemoryKeeper 依赖 _md / _read_jsonl_tail / parse_memory_blocks / render_memory_text，
# 不先搬它们，memory_keeper.py 就得反向 import brain（成环）。
from xlib.memory_io import (
    _TAIL_BYTE_BUDGET,
    _md,
    _read_jsonl_tail,
    _tail_starts_full_line,
    parse_memory_blocks,
    render_memory_text,
)

# ---- 2026-10-18 brain 拆分·批次 2：容错解析搬到 reply_parse.py（纯解析，不碰网络）----
# resolve_brain_reply 故意留在本文件：它要调 call_api，搬走会让 brain.call_api = fake 打桩失效。
# ---- 2026-10-18 brain 拆分·批次 3：状态帧下沉 ----
# 2026-12-21：配角机制已砍，xlib.side_cards 不再存在；状态帧也去掉了「在场的人」维度。
from state_frame import (
    SELF_DIMS,
    STATE_FRAME_DIMS,
    STATE_FRAME_DIR,
    STATE_FRAME_FILE,
    apply_state_update,
    load_state_frame,
    mark_state_miss,
    save_state_frame,
    state_frame_note,
)

# ---- 2026-10-24 情绪机制一期（交办单 §6 A3）：情绪状态机 ----
#   真源 api_brain/mood_state.py；落盘 memories/mood_state.json（代码独占写，见 AGENTS.md）。
#   用模块名导入：测试可 brain.mood_state = fake 打桩，不占函数名空间。
import mood_state
# 2026-12-26 看图（vision.py：纯工具——配置/媒体/转码/配额/重看计数；不调 LLM）
import vision as vision_mod

from reply_parse import (
    BAD_REPLY_PLACEHOLDER,
    _REPLY_REJECT_RETRY_MAX,
    _SYS_LEAK_RE,
    _api_attempts_left,
    _clean_reply_seg,
    _downgrade_chain,
    _escape_inner_quotes,
    _guard_raw_json_line,
    _is_shape_hard_error,
    _is_system_leak,
    _looks_like_brain_json,
    _match_bracket,
    _salvage_brain_json,
    _salvage_replies_text,
    _salvage_state,
    mood_meta,
    parse_brain_reply,
)





# ── 官方通道（QQ Bot API v2）的表情文本：<faceType=1,faceId=13> / <faceType=3,faceId="344",ext="…"> ──
# ⛔ 这不是 CQ 码 —— sanitize_face_cq 与各处 CQ 正则都认不出来，必须在出口单独剥。
# ⛔ 只删不该出现的表情文本，不碰 [CQ:face,id=N]（大号/线上发表情靠它）、不碰【…】（意念块语法）。


def _clean_outbound_text(x: str) -> str:
    """出口统一清洗：白名单 CQ 归一 → 删官方表情标签 → 原始行守卫。顺序不许调换。"""
    return _guard_raw_json_line(strip_official_face_tags(sanitize_face_cq(str(x))))


# ============================================================
# mode 机制（穿越模式）：现实线 online / 模拟线 sim_face / 模拟线-小手机 sim_phone
# 唯一来源 = bridge_dir/.ui_state.json；缺失/非法/超时一律回 online（fail-safe）
# ============================================================
# 上一次处理过的 mode（只用于"离场检测"：模拟线 → online 那一轮要给她一个交代）。
# 2026-09-20 修：原为进程内单值，brain 重启即丢 —— 实测踩过：重启后切回线上，
#   该注入的离场覆盖段没注入，她继续按"他就在跟前"演（"坐下说""松开一下"）。
#   改为落盘 + 12 小时时效：既不因重启丢失，也不会拿很久以前的记录凭空空注入。


def _strip_world_mode_blocks(text: str, mode: str = "") -> str:
    """规则文件里的世界形态条件块：`{{#two}}...{{/two}}` / `{{#one}}...{{/one}}`。
    按当前 world.json.mode 只保留对应块、整块删掉另一种形态的句子；
    没有条件块的规则文件原样返回。异常时按 two 处理。"""
    if not text or "{{#" not in text:
        return text
    if not mode:
        try:
            mode = str(_load_world().get("mode") or "two")
        except Exception:
            mode = "two"
    for _m in ("two", "one"):
        _pat = r"\{\{#" + _m + r"\}\}(.*?)\{\{/" + _m + r"\}\}"
        text = re.sub(_pat, (lambda mm: mm.group(1)) if _m == mode else (lambda mm: ""), text, flags=re.S)
    return text


def _read_rule_file(name: str) -> str:
    """读 rules/ 下的规则文件（载体声明等）；缺失/异常返回空串。

    2026-12-04：支持 `文件名.md#节名1,节名2` —— 按 `## 节名` 取正文后拼接。
    世界与载体.md 要"通用节 + 该 mode 那一节"，整份读会把另外两条线的规则一起塞进来。
    不带 `#` 的老写法行为不变（整份读）。
    2026-12-27：支持 `{{#two}}...{{/two}}` / `{{#one}}...{{/one}}` 条件块，按 world.json.mode 裁掉
    另一形态的句子（权威.md / 协议.md 等公共规则文件用它适配世界形态）。"""
    try:
        fname, _, sec = name.partition("#")
        p = RULES_DIR / fname
        if not p.exists():
            return ""
        text = p.read_text(encoding="utf-8").strip()
        if not sec:
            return _strip_world_mode_blocks(text)
        parts = []
        for s in [x.strip() for x in sec.split(",") if x.strip()]:
            m = re.search(r"^## " + re.escape(s) + r"[^\n]*\n(.*?)(?=^## |\Z)", text, re.M | re.S)
            if m:
                parts.append(m.group(1).strip())
            else:
                log.warning("[_read_rule_file] 找不到节：%s in %s", s, fname)
        return _strip_world_mode_blocks("\n\n".join(parts))
    except Exception:
        log.warning("[_read_rule_file] 静默异常（原 except: pass）", exc_info=True)
    return ""


# 输出格式·硬要求（2026-09-20）：把格式约束放到**紧邻生成位置**（本轮 user 消息末尾）。
# 实测背景：格式要求原先只在 system 中部（15K 字符里）被淹没 → 模型 0/5 次不守 JSON；
#   而 json_object 模式下非 JSON 输出会被 API 层整条丢弃（content 空、token 照扣）
#   → 触发"第 1 次返回空白，重试"（历史累计 745 次 ≈ 每次聊天白付一份 prompt）。
#   把这段挪到 user 末尾后实测 3/3 输出合法 JSON（含 state），重试那趟即可省掉。
JSON_HARD_HINT = load_main_prompt_block("本轮·输出格式")
# 2026-12-26 看图附加块（文案在 rules/主对话提示词.md；缺块启动即抛错，故意不兜底）
PHOTO_HINT = load_main_prompt_block("本轮·照片附加")
PHOTO_STICKER_HINT = load_main_prompt_block("本轮·照片表情")
PHOTO_CAN_LOOK_HINT = load_main_prompt_block("本轮·可重看")
PHOTO_REWATCH_HINT = load_main_prompt_block("本轮·照片重看")
# 2026-12-08：文案已迁 rules/主对话提示词.md；这里只留块名。
# 历史背景：格式要求原先只在 system 中部（15K 字符里）被淹没 → 模型 0/5 次不守 JSON；
#   而 json_object 模式下非 JSON 输出会被 API 层整条丢弃（content 空、token 照扣）
#   → 触发"第 1 次返回空白，重试"（历史累计 745 次 ≈ 每次聊天白付一份 prompt）。
#   把这段挪到 user 末尾后实测 3/3 输出合法 JSON（含 state），重试那趟即可省掉。





# 情绪轮「怎么接」条件注入（2026-11-03）
# 背景：原规则里「禁止说教/人生建议」是一句禁令，实测拦不住 —— 他一句"有点慌了"，
#   她连发四条复习方法论。SillyTavern 生态文档的原话是「模型更容易执行"要做什么"，
#   而不是"不要做什么"」，且关键约束要贴近生成位置才压得过 system 中部的硬规则。
# 做法：判据走代码（不增加模型负担），只在本轮他的原话命中情绪词时追加一小段；
#   未命中返回空串 ⇒ 常态零 token 增量。
_TONE_WORDS = ("慌了", "好慌", "有点慌", "紧张", "焦虑", "累", "困", "烦", "难受",
               "郁闷", "委屈", "愧疚", "睡不着", "崩溃", "想哭", "摆烂", "没劲",
               "低落", "压力", "考砸", "不想考", "撑不住", "头大", "木了")
# 2026-11-29 修：原表全是双字精确词（"好累/太累/累死"），而真实语料里他说的是
#   「困」「累」「有点累」「今天累得脑子都木了」「困死了」——实测含情绪词 91 条里漏判 66 条 = 73%。
#   等于这个闸门基本没装。改成"短词 + 排除表"：先剔书面词/中性词再判，单字才敢用。
_TONE_EXCL = ("积累", "累积", "累加", "连累", "牵累", "困难", "困惑", "困境", "困扰",
              "围困", "贫困", "困住", "麻烦您", "烦请", "不烦")
_TONE_HINT = load_main_prompt_block("本轮·怎么接")
# 2026-12-08：文案已迁 rules/主对话提示词.md；判据仍在本文件下方。




# 说教刹车（2026-11-29 加，2026-12-24 退役）：详见 规则变更记录.md。
#   实测面对面亲昵里「别乱动/不准伸进去」会被关键词误判成安排他，已整体清理；
#   同类顾虑交给 风格脊柱「聊完可以收」与 行为.md「同一个叮嘱」。


def tone_hint_for(text) -> str:
    """本轮他的原话命中情绪词才返回注入块；否则空串（零 token）。

    2026-11-29：判据从"双字精确词"改为"短词 + 排除表"。原实现漏判 73%（91 条含情绪词
    的真实消息里 66 条没命中），因为他说「困」「累」「有点累」而不是「好累」「太累」。"""
    try:
        t = str(text or "")
        for e in _TONE_EXCL:          # 先剔书面词/中性词，"困难/积累/麻烦您"不算情绪
            t = t.replace(e, "\u3000")
        return _TONE_HINT if any(w in t for w in _TONE_WORDS) else ""
    except Exception:
        return ""




# 语音闸门（阶段4 · 2026-10-10 砍间隔+想听声音）：模型判断"对方是否想听声音"的附加字段提示。
# 仅在 voice.enabled=true 时注入（见 handle_batch 拼接处），关闭时零 token、零 schema 影响。
WANT_VOICE_HINT = load_main_prompt_block("本轮·语音附加")
# 2026-12-08：文案已迁 rules/主对话提示词.md；仅 voice.enabled=true 时注入。



# 语音情绪锚点（2026-10-18 多锚点）：本轮的语音基调。
# ⚠️ 白名单必须与 tts_config.json 的 anchors 的 key **逐字一致**；对不上的一律回落默认锚点（不猜、不同义词）。
# 2026-10-18 定稿锚点集（8 个）。原「疲惫」= 累+困 合一的旧设定已废弃：
#   实测困与累同句合成差 0.7~1 秒、盲听可辨；且「疲惫」与「劳累」语义重复。
# ⚠️ 特征表只是粗略近似，韵律细节（停顿/拖音/气口）不在表里，别拿它代替试听。
#
# 判定方式（2026-10-18 改版）：**不再让主模型顺带输出 emotion 字段**（省掉每轮约 60 token 的注入），
#   改成闸门**放行之后**调一次独立的 judge_emotion()。只有约 25% 的轮次会真放行 ⇒ 成本只有 1/4。
#   为什么独立调：同一轮里"边写台词边判语气"会把注意力分掉，且「！」这类二义必须结合对方上一句才判得准。
EMOTION_WHITELIST = ("平淡", "撒娇", "生气", "劳累", "开心", "惊讶", "愧疚", "困")

# 情绪判断的兜底：判断失败/关闭时回落这里（见 voice.emotion_judge.fallback_anchor；非法/缺省回落「平淡」）
EMOTION_FALLBACK = "平淡"


def emotion_fallback_anchor(cfg) -> str:
    """语气锚点兜底：读 voice.emotion_judge.fallback_anchor；不在 EMOTION_WHITELIST 或缺省 → EMOTION_FALLBACK。"""
    try:
        jc = (voice_gate_cfg(cfg) or {}).get("emotion_judge") or {}
        fb = str(jc.get("fallback_anchor") or "").strip()
        if fb in EMOTION_WHITELIST:
            return fb
    except Exception:
        pass
    return EMOTION_FALLBACK


def judge_emotion(cfg, provider, user_text, reply_text, timeout=None):
    """独立判断本轮语气锚点（2026-10-18）。

    ⛔ **不走 call_api**：它把超时写死 25/45/90s 且自动重试，最坏 70s 才返回，
       会把语音链路拖死（而语音本来就只等十几秒）。这里单次、硬超时、失败即放弃。
    ✅ 只看「对方上一句 + 她这一轮」：语气是回应性的，只看回复会把「！」判反。
    ⚙️ 读 voice.emotion_judge：enabled=false → 不判（返回 None，由调用方回落兜底锚点）；
       timeout_seconds → 单次超时；fallback_anchor → 调用方 emotion_fallback_anchor(cfg) 用。

    返回：EMOTION_WHITELIST 内的词；任何失败（无 provider / 超时 / 解析不出 / 词越界）→ None，
          调用方据此回落 emotion_fallback_anchor(cfg)，**绝不因此丢语音**。"""
    try:
        jc = (voice_gate_cfg(cfg) or {}).get("emotion_judge") or {}
        if not jc.get("enabled", True):
            return None
        if timeout is None:
            timeout = float(jc.get("timeout_seconds", 5))
        if not provider:
            return None
        base = str(provider.get("base_url") or "").rstrip("/")
        model = provider.get("model") or ""
        if not base or not model:
            return None

        try:
            sys_p = render_prompt(load_prompt_block("判别·语气"),
                                  emotion_whitelist="、".join(EMOTION_WHITELIST))
        except Exception as e:
            log.warning("[语气] 提示词库缺块 判别·语气，本轮不判: %s", e)
            return None
        usr_p = "对方刚才说：%s\n她这一轮说：%s" % (
            str(user_text or "")[-200:], str(reply_text or "")[:400])
        # 2026-11-01（glm-5.3-flash 接入）：关不掉思考的 provider（json 里 thinking_always=true）
        #   ① 不发 thinking 字段（发了 → 400/1210）；② max_tokens 抬到 800 给思考留余量
        #   （200 会被思考吃光 ⇒ content 空串 ⇒ 恒回落"平淡"）；③ 超时放宽到 12s
        #   （常开思考实测 2.6~6.4s，原 5s 会频繁超时）。
        _no_off = bool(provider.get("thinking_always"))
        if _no_off:
            timeout = max(timeout, 12.0)
        body = {
            "model": model,
            "messages": [{"role": "system", "content": sys_p},
                         {"role": "user", "content": usr_p}],
            "temperature": 0.1,
            "max_tokens": 800 if _no_off else 200,
            "stream": False,
            # ⛔ 必须显式关思考：deepseek-flash 默认开思考，实测 reasoning_tokens 会吃满 max_tokens
            #    ⇒ finish_reason=length、content 返回空串（6/6 全空，且白付思考费）。
            #    关掉后 0.7~1.2s 稳定出 JSON。max_tokens 200 是给关思考后的余量，32 太小。
        }
        if not _no_off:
            body["thinking"] = {"type": "disabled"}
        with _https_urlopen(base + "/chat/completions",
                            {"Content-Type": "application/json",
                             "Authorization": "Bearer " + resolve_api_key(provider)},
                            json.dumps(body, ensure_ascii=False).encode("utf-8"),
                            timeout, urllib.request.urlparse(base).hostname) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        ch = (data.get("choices") or [{}])[0]
        txt = str(((ch.get("message") or {}).get("content")) or "").strip()
        m = re.search(r"\{[^{}]*\}", txt)
        if not m:
            return None
        e = str((json.loads(m.group(0)) or {}).get("emotion") or "").strip()
        return e if e in EMOTION_WHITELIST else None
    except Exception as _je:
        log.info("[情绪判断] 失败（回落 %s）: %r", emotion_fallback_anchor(cfg), _je)
        return None


def build_persona_systems(persona) -> dict:
    """预拼三份 system：online / sim_face / sim_phone。
    body（设定+行为+权威+协议）三份共用，载体声明按 mode 切换。
    启动与记忆沉淀后各调一次（两处刷新点，只改一处会出"沉淀后退回线上"的隐蔽 bug）。
    2026-10-20（W1）：载体文件名改读 world.json.carriers[*].rule（缺失回落内置默认）；
      拼好后统一做一次世界词替换——W2 起规则文件正文是 {near}/{far}/{gate} 占位符。"""
    body = load_persona_files(persona)
    world = _load_world()
    # 2026-12-27 世界形态：carriers 由 world.json 决定 —— 两界=online/sim_face/sim_phone 三态；
    #   一界=sim_face/sim_phone 两态（没有 online）。这里只按 world.carriers 里实际有的载体预拼，
    #   不再硬编码三个键（否则一界模式会多拼一份没有载体规则的 online，还让 fallback 掉进它）。
    carriers = {}
    for _m, _meta in (world.get("carriers") or {}).items():
        _rule = str((_meta or {}).get("rule") or "")
        carriers[_m] = _read_rule_file(_rule) if _rule else ""
    out = {}
    for m, cr in carriers.items():
        # 2026-12-04（规则分层接线）：STYLE_RULES 已整体拆走 ——
        #   行为 → rules\行为.md ／ 权威 → rules\权威.md ／ 输出格式 → rules\协议.md
        #   形式（括号/表情/延迟/分条）→ 载体节 ／ 第 12 条画面 → 协议.md「画面块」
        #   所以这里不再拼 STYLE_RULES；__IMAGE_RULE__ 与 __ACTION_HE_RULE__ 两个占位符随之作废
        #   （常量仍保留在 xlib\common.py，仅作回滚参照，不进 prompt）。
        _spine = _read_rule_file("风格脊柱.md")
        if not _spine:
            raise RuntimeError("规则文件缺失: 风格脊柱.md")
        # 2026-12-27：把拆出去的规则层接回来。之前注释写着"行为→行为.md / 权威→权威.md / 协议→协议.md"，
        #   但没有任何地方读它们 ⇒ 主对话 system 里只有人格+一致性+载体+脊柱，协议里的
        #   state 只在变化时带 / reply 禁止换行 / 分条规则、行为里的"一个话题当一条读""不编常驻朋友"、
        #   权威里的优先级全部没进 prompt → 模型每轮照 JSON 示例填 state、越写越文艺，就是"人机/报状态"的来源。
        #   ⚠️ 行为.md 正文用 {{他}} 占位，必须按 persona.user_pronoun 替换（load_persona_files 只处理 body）。
        _pron = str((persona or {}).get("user_pronoun") or "他")
        _layers = []
        for _fn in ("行为.md", "权威.md", "协议.md"):
            _t = _read_rule_file(_fn)
            if _t:
                _layers.append(_t.replace("{{他}}", _pron))
            else:
                log.warning("[规则] 缺少 %s，对应规则层未注入 system prompt", _fn)
        out[m] = _apply_world_words("\n\n".join([body] + _layers + ([cr] if cr else []) + [_spine]), world, persona)
    return out


def _load_override(mode: str, persona=None) -> str:
    """读"临时事实覆盖"段：sim_face→变体A / sim_phone→变体B / online_leave→变体C；其余→''。
    覆盖段压住状态帧/印象卡/真实历史/记忆网络四层的"线上"表述（完整框架实测结论）。

    2026-12-04：覆盖段已并入 `rules\\世界与载体.md` 末尾（文件头"末尾覆盖段"的承诺原来没落地，
    整份 rules\\模拟线-临时事实覆盖.md 在 v2 缺失 ⇒ 模拟线补丁从未注入过）。
    先读新位置，读不到再回落旧文件（生产仍是旧布局）。"""
    if mode not in ("sim_face", "sim_phone", "online_leave"):
        return ""
    world = _load_world()
    key = str((world.get("overrides") or {}).get(mode) or "")
    if not key:
        return ""
    # 2026-12-27：覆盖段所在文件跟世界形态走（两界=世界与载体.md / 一界=世界与载体-同世界.md）。
    #   world.json overrides 的值也允许写成 "文件名.md#变体 A" 直接指定。
    if "#" in key:
        _ov_path, _, key = key.partition("#")
    else:
        _ov_path = str(world.get("rule_file") or "世界与载体.md")
    text = _read_rule_file(_ov_path + "#" + key)
    if not text and _ov_path != "世界与载体.md":
        text = _read_rule_file("世界与载体.md#" + key)
    if text:
        return _apply_world_words(text.strip(), world, persona)
    try:
        text = (RULES_DIR / "模拟线-临时事实覆盖.md").read_text(encoding="utf-8")
    except Exception:
        return ""
    m = re.search(r"^## " + re.escape(key) + r"[^\n]*\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    if not m:
        return ""
    # 只返回标题**之后**的正文（2026-09-19 扫描修正）：
    # 标题行形如 `## 变体 A · sim_face（…）`，含 sim_face/sim_phone/online_leave 这些
    # **代码标识符** —— 那是墙外的东西，不能进她的 prompt。标题只给文件阅读者看。
    body = m.group(0).split("\n", 1)
    # 2026-10-20（W1/W2）：覆盖段正文也是模板，同样过一遍世界词替换，
    #   否则 {gate}/{far}/{user_background}/{user_place} 会原样进她的 prompt。
    return _apply_world_words((body[1] if len(body) > 1 else "").strip(), world, persona)


# ============================================================
# 禁舞台括号（QQ 打字场景硬规则 + 发送前清洗）
# 意念块误用圆括号的兜底识别: （图片：…）（视频：…）等应规范为【…】而非剥除


# ============================================================
# 语音闸门（阶段4 · T1）
# 2026-10-09 · 语音闸门设计定稿（留档见工程文档）
#   形态：一次话轮 = 一个事件（全语音 或 全文字，一次掷骰，不逐条）
#   决策点：生成完 replies 之后、写 .reply_response.json / .send_request.json 之前
#   ★ 纯函数：输入(场合, 上次语音时间, P) → bool，不碰全局状态，便于单测
#   ★ 模型侧零决策、零 schema 增量（不加任何字段、不进 prompt 一个数字）
# ============================================================

# 硬拦「场合不适合出声」的关键词表（初值；设计 §六.3 说取值表要靠实测补，先保守只拦明确禁声的）
# ⚠️ 只在「正在做」命中这些词时才硬拦；宁可少拦（漏拦最多偶尔在安静场合出声），不要误拦。

# 软权重 w_scene 的高权关键词（独处/户外/床上 = 说话自在）


# ============================================================
# T3/T4：剥台词 + 调常驻 tts_server 合成语音（阶段4）
#   T3 复用既有 strip_stage_parens + sanitize_face_cq（不重造）
#   T4 POST /tts 拿 wav 路径；服务不在 → 退回纯文字且不报错（红线 §0.5）
# ============================================================

# ============================================================
# 参数面板热重载（2026-09-18 方案 §3.1）：mtime 检测 + 白名单原地覆盖
# ============================================================
STATUS_FILE = BASE_DIR / ".brain_status.json"
# 可热更键（直接覆盖内存副本；引用不变，所有消费者自动生效）
HOT_KEYS_CFG = ("provider", "aux_provider", "history_tail", "side_history_tail", "reply_style_rules",
                "poll_interval_idle", "poll_interval_active", "proactive",
                "voice",    # 2026-10-11：voice 段原地热更（闸门每话轮重读，纯读配置，无需重启）
                "vision")   # 2026-12-26：看图开关/上限热更
                # 2026-12-22：aux_provider（后台/写侧模型，与主回复分开计费）可热更
HOT_KEYS_PROVIDER = ("name", "label", "type", "base_url", "api_key",
                     "api_key_env", "model", "temperature", "max_tokens", "json_mode",
                     "thinking", "reasoning_effort", "thinking_always",
                     "vision")
                     # 2026-11-01：补 thinking 三项 —— 换思考强度/开关不必重启 brain
# 需重启键（改了只标 need_restart，不热更）
NEED_RESTART_KEYS = ("memory", "impression_card", "persona",
                     "bridge_dir", "history_dir", "log_file")

def _file_mtime(path: Path):
    try:
        return path.stat().st_mtime_ns
    except Exception:
        return 0

PID_FILE = BASE_DIR / "brain.pid"   # 启动脚本/窗口快路径检测（避免全进程枚举）

def _write_pid_file():
    try:
        _atomic_write(PID_FILE, json.dumps({
            "pid": os.getpid(), "ts": local_now().isoformat(timespec="seconds")
        }, ensure_ascii=False))
    except Exception:
        log.warning("[_write_pid_file] 静默异常（原 except: pass）", exc_info=True)

def _remove_pid_file():
    try:
        if PID_FILE.exists():
            PID_FILE.unlink()
    except Exception:
        log.warning("[_remove_pid_file] 静默异常（原 except: pass）", exc_info=True)

def _write_brain_status(cfg, provider, extra=None, aux_provider=None):
    """写 .brain_status.json：面板「当前生效」只读区的数据源"""
    st = {
        "pid": os.getpid(),
        "started_at": local_now().isoformat(timespec="seconds"),
        "model": provider.get("model") or "auto",
        "temperature": provider.get("temperature"),
        "max_tokens": provider.get("max_tokens"),
        "aux_provider": (aux_provider or {}).get("name") or "",
        "aux_model": (aux_provider or {}).get("model") or "auto",
        "history_tail": cfg.get("history_tail"),
        "proactive_enabled": bool((cfg.get("proactive") or {}).get("enabled", False)),
        "need_restart": False,
    }
    if extra:
        st.update(extra)
    try:
        _atomic_write(STATUS_FILE, json.dumps(st, ensure_ascii=False, indent=1))
    except Exception:
        log.warning("[_write_brain_status] 静默异常（原 except: pass）", exc_info=True)

def _aux_provider_file(cfg):
    """aux provider 对应的 providers/*.json（未配置时与主 provider 同文件）。"""
    return PROVIDERS_DIR / f"{str(cfg.get('aux_provider') or '').strip() or cfg.get('provider', 'deepseek')}.json"

def _reload_config_hot(cfg, provider, persona, aux_provider=None):
    """按 mtime 变化热重载：白名单键原地覆盖内存副本；需重启键只标位不动值。
    返回 (need_restart, applied_keys)。
    ⚠️ 2026-10-11 修正：旧版只返回 need_restart，调用方日志写死「配置已刷新」——
    mtime 一变就打印，即使没有任何键进白名单（voice 就是这样被静默吞掉的）。现在回报真正生效的键。"""
    try:
        new_cfg, new_prov, _ = load_config()
    except Exception:
        return False, []
    need_restart = False
    applied = []
    for k in NEED_RESTART_KEYS:
        if new_cfg.get(k) != cfg.get(k):
            need_restart = True
    if new_cfg.get("provider") != cfg.get("provider"):
        # provider 切换：整体替换（新文件全部字段生效）
        cfg["provider"] = new_cfg["provider"]
        provider.clear()
        provider.update(new_prov)
        applied.append("provider")
    else:
        for k in HOT_KEYS_PROVIDER:
            if k in new_prov:
                if provider.get(k) != new_prov[k]:
                    applied.append("provider." + k)
                provider[k] = new_prov[k]
    for k in HOT_KEYS_CFG:
        if k != "provider" and k in new_cfg:
            if cfg.get(k) != new_cfg[k]:
                applied.append(k)
            cfg[k] = new_cfg[k]
    # 2026-12-22：后台/写侧 provider 同样原地热更（消费者持有同一 dict 引用）
    if aux_provider is not None:
        try:
            new_aux = load_aux_provider(new_cfg)
        except Exception:
            new_aux = None
        if new_aux is not None and new_aux != aux_provider:
            aux_provider.clear()
            aux_provider.update(new_aux)
            if "aux_provider" not in applied:
                applied.append("aux_provider")
    return need_restart, applied

_live_cfg = None
_live_cfg_mtimes = (0, 0)
def get_live_config():
    """带 mtime 缓存的实况配置（brain_config + 当前 provider 文件）。
    供 web_chat_server 等进程内消费者每轮取，避免「启动时参数」问题。"""
    global _live_cfg, _live_cfg_mtimes
    try:
        pn = _live_cfg[0].get("provider") if _live_cfg else None
        if pn is None:
            pn = json.loads(CONFIG_FILE.read_text(encoding="utf-8")).get("provider", "deepseek")
        mt = (_file_mtime(CONFIG_FILE), _file_mtime(PROVIDERS_DIR / f"{pn}.json"))
    except Exception:
        mt = (0, 0)
    if _live_cfg is None or mt != _live_cfg_mtimes:
        try:
            _live_cfg = load_config()
            _live_cfg_mtimes = mt
        except Exception:
            log.warning("[get_live_config] 静默异常（原 except: pass）", exc_info=True)
    return _live_cfg if _live_cfg is not None else load_config()


# 记忆主库「事件归档区」：事件类记忆已迁记忆网络（命中才按需召回），
# 这些分区只保留落档职责（MemoryKeeper 沉淀落地 / 人工精修底稿 /
# 主动消息由头 _memory_hook_note / 里程碑日历提醒读取），不再每轮注入上下文。
# 工作台分区（当前状态 / 我的生活碎片 / 相处默契）照常注入。

# 情绪共振：按联系人存"上一轮 LLM 推断的 current_mood"，下轮 recall_prefix 用它加分
# 设计：LLM 本轮输出 current_mood → 覆盖；不输出 → 清空（情绪是当下的，不带=当下无色彩）
_last_mood = {}  # (user_id, group_id or "") -> [mood, ...]


# ============================================================
# 记忆文件结构工具（brain 独占读写 memories/ 下的记忆库文件）
#   格式:  # 大标题\n\n  > 说明(可选)  \n\n  ## 分区名\n  - 条目\n ...
#   条目 = "- " 开头的行;分区内其余行(说明文字)原样保留
#   "当前状态" 区 = 时间线快照区(每次总结整体覆写条目)
#   "[往事]" 行 = 该区超限压缩出的历史梗概(放区顶)
# ============================================================




# 主窗口时间刻度（2026-09-29 新增）：历史里相邻消息间隔 ≥ 这个分钟数时，
# 在**后一条**前面标出它发出的时刻 [月-日 时:分]（例：[09-28 23:55] 他：…）。
# 目的：治 #10 那类"把 20 分钟前刚说过的话当当前／把闭合的事当未闭合"——此前她看到的历史
#   是一坨**没有时间刻度**的连续文本，只有顺序、没有远近。
# 只标"断点"（实测最近 40 条里只有 6 处，相邻间隔中位数 0.1 分钟）⇒ 连聊时完全静默、零噪音。
# 格式与副线/前情提要一致（那边早就是 [09-27 12:58]）。调这个数即可调松紧。


# ---------------------------------------------------------------------------
# 读侧折叠（2026-10-06 定稿）：她每轮都会读到自己最近说过的话；同一个叮嘱被
#   复述多轮后，历史窗口里会堆出 N 条同款 ⇒ 形成"对着自己的回声说话"的正反馈
#   （实测：昨晚"四点半"在她可见的 22 条里出现 9 次）。
#   处理：把她**自己**消息里"窗口内更早已经出现过"的短句原文换成占位，**不碰存档**。
#   只折叠短句（4~35 字）、只认窗口内更早那一处（信息不丢）、相似度或公共片段任一命中即算。


# ============================================================
# 当前状态帧: 每轮注入的权威自我状态, 根治场景/时间线无声漂移
# 冲突裁决: 状态帧 > 对话历史 > 记忆文件
# 隔离设计(2026-09-06): 默认帧 memories/state_frame.json 只存自我状态
#   (位置/正在做/心情, 对任何联系人都成立); 关系类维度(进行中约定/
#   关系阶段)按联系人存专属帧 memories/state_frame_{uid}.json /
#   state_frame_group_{gid}.json —— 妈妈/小卢等无专属帧时回退默认帧,
#   不泄漏只属于用户的亲密维度; 对方第一次带 state 更新时懒创建专属帧。
# ============================================================


from xlib.jobs import JOBS_HEALTH_FILE, _ts_epoch, job_record


# ── 变化维度 v1（2026-10-04，S1 定稿）──────────────────────────────
# 判据：把「状态没变」从【字面全等】升级为【结构化键】(活动类目 × 位置类目)。
#   实测语料（brain.log 里 217 条真实状态值、相邻 216 对）：
#     字面全等 29% / 归一化 29% / 相似度≥0.6 52% / ★粗类目键 70%
#   处置：仍沿用既有「标注」（回复线不撤字段 —— 撤字段是主动线的 e）。零 token 增量。
#   注：类目表是「事后从自由文本归类」的第一版；源头结构化（模型直接输出类目）留给 S2。
#   表要粗、要互斥、要有「其他」兜底（项目实测硬名单遵守率 ~56%，表越细越会丢）。


# ---------- 重要日子表（2026-10-05；口径：只挑最近一条、≤7 天才注、名词+内容同轮给）----------


# ---------- 时间线变量替换（2026-10-14 · 工程文档\时间线变量替换-20261014）----------
# 把「会随时间变的量」从注入文本里挪出来：文件写占位符，代码每轮填值。
#   ⛔ 替换点必须在「每轮拼 system 之后的入口」（handle_batch / _send_via_note），
#      绝不能放 build_persona_systems / persona_state —— 那是启动时拼一次的缓存，
#      放那儿 = 值冻结在启动日，且不报错（详见交办单 §0 坑 1）。


def time_values(now=None) -> dict:
    """纯函数，算当轮 4 个变量的值；now 可注入（探针用假时钟）。

    ⛔ 值规范（交办单 §3 P0-B 表，别改）：

    | 变量 | 算法 | 样例 |
    |---|---|---|
    | {{年龄}} | 今年 - 出生年，生日未到再 -1 | 20 |
    | {{年级}} | 学年锚 9/1（见 _tl_grade）；7~8 月加「（暑假）」，>4 学年 ⇒「已毕业」 | 大二 ／ 大二（暑假） |
    | {{在一起}} | 整月数（⚠️ 必须出「X 年 Y 个月」，不许出「天」—— 出天就每天打穿一次 prompt 缓存） | 1 年 1 个月 |
    | {{他的年级}} | 同 {{年级}}，用 他.enroll_year（与她的**不同步**，别复用她的值） | 大二 |
    """
    now = now or local_now()
    a = _load_time_anchors()
    me = a.get("我") or {}
    him = a.get("他") or {}
    out = {}

    def _dt(s):
        try:
            return datetime.strptime(str(s).strip(), "%Y-%m-%d")
        except Exception:
            return None

    # 年龄：今年 - 出生年，生日未到再 -1
    b = _dt(me.get("birth"))
    if b is not None:
        age = now.year - b.year - (1 if (now.month, now.day) < (b.month, b.day) else 0)
        out["年龄"] = str(age)

    # 年级（她的）
    try:
        out["年级"] = _tl_grade(int(me.get("enroll_year")), now, "她")
    except Exception as e:
        log.warning(f"[时间线变量] 算她的年级失败: {e}")

    # 他的年级（用他.enroll_year，不同步）
    try:
        out["他的年级"] = _tl_grade(int(him.get("enroll_year")), now, "他")
    except Exception as e:
        log.warning(f"[时间线变量] 算他的年级失败: {e}")

    # 在一起：整月数
    t0 = _dt(a.get("在一起"))
    if t0 is not None:
        months = (now.year - t0.year) * 12 + (now.month - t0.month)
        if now.day < t0.day:
            months -= 1
        if months < 0:
            months = 0
        y, m = divmod(months, 12)
        if months < 1:
            out["在一起"] = "不满 1 个月"
        elif y == 0:
            out["在一起"] = f"{m} 个月"
        elif m == 0:
            out["在一起"] = f"{y} 年"
        else:
            out["在一起"] = f"{y} 年 {m} 个月"

    return out


def subst_time_placeholders(text, now=None) -> str:
    """把 {{X}} 逐个换成当轮值。

    ⛔ 没登记的占位符（例如 {{年令}} 打错）⇒ **原样保留 ＋ log.warning ＋ 计数**：
       留一句「年龄：{{年令}}」给她读，比写死一个旧值更难查 —— 不报错、不崩、不阻塞，
       只是她开始说怪话（交办单 §3 P0-B「兜底报警」）。
    """
    if not text or "{{" not in text:
        return text
    vals = time_values(now=now)
    unknown = []

    def _rep(m):
        k = m.group(1).strip()
        if k in vals:
            return vals[k]
        unknown.append(k)
        return m.group(0)          # 原样保留

    out = re.sub(r"\{\{\s*([^{}]+?)\s*\}\}", _rep, text)
    if unknown:
        log.warning(f"[时间线变量] 未登记的时间占位符（原样保留）: {sorted(set(unknown))}")
    return out


# ── 天气/日历按需注入（2026-12-02 首版 → 2026-12-03 改彻底不留常驻）────────
# 病因：天色每轮摆在眼前 ⇒ 她反复拿「灰蒙蒙/星看不着」起话；只留温度又变成念仪表。
# 处方：不常驻，二选一——**给整段**（实况＋感知句＋两条硬规则）或**什么都不给**。
#   判定全用代码可算的条件：他话里有天气词 / 昼夜段变了 / 实况变了 / 隔了 6 小时以上。
#   没给的那些轮，她手里没有天色词可抄，也就不会硬提；真被他问起（星、雨、冷）必中。
_WX_FULL_WORDS = ("天气", "天色", "冷", "热", "凉", "暖", "雨", "雪", "风", "雾", "霾",
                  "星", "太阳", "晒", "出门", "跑步", "伞", "窗外", "外头", "潮")
_WX_STATE = Path(BASE_DIR) / "memories" / "wx_inject_state.json"
_WX_FULL_GAP_H = 6       # 距上次给整段超过 6 小时 ⇒ 重新看一眼
_WX_TEMP_DIFF = 3        # 气温差 3℃ 以上 ⇒ 重新看一眼

# 日历：常驻只给一行「今天：12-03 周四」；农历/节气/节日只有「临近三天」或他提起日子才展开。
_CAL_FULL_WORDS = ("节日", "节气", "农历", "几号", "周几", "星期", "日子", "过几天",
                   "圣诞", "元旦", "过年", "放假", "还有几天")


def _wx_seg(now):
    """昼夜段：19:00–06:00 记「夜」，其余「日」。跨段自然该重新看一眼窗外。"""
    return "夜" if (now.hour >= 19 or now.hour < 6) else "日"


def _wx_last_user(messages_in):
    """取本轮他那句话（兼容两种字段：direction=in / role=user）。"""
    for m in reversed(list(messages_in or [])):
        if str(m.get("direction") or "") == "in" or m.get("role") == "user":
            return str(m.get("message") or m.get("content") or "")
    return ""


def _wx_pick_tier(now, q, sig):
    """full=整段实况；off=这轮什么都不给。拿不到实况时给 full（宁可多给，不可让天色出错）。"""
    if not sig:
        return "full"
    q = str(q or "")
    if any(w in q for w in _WX_FULL_WORDS):
        return "full"
    try:
        st = json.loads(_WX_STATE.read_text(encoding="utf-8"))
    except Exception:
        st = {}
    if st.get("seg") != _wx_seg(now):
        return "full"
    if st.get("desc") and sig.get("desc") and str(st["desc"]) != str(sig["desc"]):
        return "full"
    try:
        if abs(float(st.get("temp")) - float(sig.get("temp"))) >= _WX_TEMP_DIFF:
            return "full"
    except Exception:
        pass
    try:
        if st.get("ts"):
            _last = datetime.fromisoformat(str(st["ts"]))
            if now.replace(tzinfo=None) - _last.replace(tzinfo=None) >= timedelta(hours=_WX_FULL_GAP_H):
                return "full"
    except Exception:
        pass
    return "off"


def _wx_mark_full(now, sig):
    """记下这次整段的时刻与实况，供下次判「变了没、隔多久」。"""
    try:
        _WX_STATE.parent.mkdir(parents=True, exist_ok=True)
        _WX_STATE.write_text(json.dumps({"ts": now.isoformat(timespec="seconds"),
                                         "seg": _wx_seg(now),
                                         "desc": sig.get("desc") or "",
                                         "temp": sig.get("temp") or ""},
                                        ensure_ascii=False), encoding="utf-8")
    except Exception:
        log.warning("[_wx_mark_full] 静默异常", exc_info=True)


def _local_tz_label(now: datetime) -> str:
    """本机时区偏移（只用于让时间行可审计，不参与任何日期计算）。
    naive now 按本机时区解释；aware now 用它自带的 offset。"""
    try:
        off = now.utcoffset() if now.tzinfo is not None else now.astimezone().utcoffset()
        if off is None:
            return "本机本地时区"
        total = int(off.total_seconds())
        sign = "+" if total >= 0 else "-"
        hh, mm = divmod(abs(total) // 60, 60)
        return f"UTC{sign}{hh:02d}:{mm:02d}"
    except Exception:
        return "本机本地时区"


def build_env_note(messages_in, hist_recs, now=None, mode=None, time_only: bool = False) -> str:
    """实时时间 + 消息感知：让模型知道现在几点、上一轮消息距今多久、对方连发节奏。
    只作语气参考，明确要求不报时不复述。
    """
    now = now or local_now()
    in_ts = [t for t, d, m in _iter_ts(messages_in) if d != "out"] or [t for t, d, m in _iter_ts(messages_in)]
    hist_all = _iter_ts(hist_recs)
    hist_out = [t for t, d, m in hist_all if d == "out"]
    hist_in = [t for t, d, m in hist_all if d != "out"]

    now_str = f"{now:%Y-%m-%d} {WEEK_CN[now.weekday()]} {now:%H:%M}"
    # A2（2026-11-13）：措辞必须跟 to_dialogue 的实际打戳规则一致。
    #   XCH_HIST_JSON 开（生产 single）时，他的每条消息都无条件带 [月-日 时:分]；
    #   关着时才是「隔着 3 分钟以上才标」。原来写死后者 ⇒ 模型以为"没戳=刚说的"。
    _stamp_rule = ("每条他的消息都带发出时刻" if _hist_json_on()
                   else "只有隔了 3 分钟以上才会标")
    lines = [
        "## 当前真实时间（权威信息，优先级最高）",
        f"现在真实时间：{now_str}（绝对准确）",
        f"时区：{_local_tz_label(now)}（本机本地时间，不是推测）",
        # 2026-12-05：原措辞「说明当时说错了」太绝对——历史里说"下午/傍晚/天亮了"是那条消息
        #   发出时的实况，在当时是对的。改成：历史时刻不判错，只约束"本轮描述现在"必须用这行。
        "对话历史里出现的「下午/傍晚/太阳晒/天亮了」等，是那条消息发出时的实况，在当时是对的——"
        "不要因为现在不是那个时段，就说它当时说错了。",
        "但本轮你要描述「现在」的时间与天色，一律以上面这行为准："
        "不许把旧时段、旧天色搬到现在，也不许顺着旧时刻往下编。",
        "他提到的钟点/日期（如“我一点五十午休”“还有几天”）是他那边的安排，何时发生以他的话为准；此刻只认上面这行真实时间。",
        "",
        "## 实时环境感知（仅供语气参考：不要复述时间、不要刻意报时）",
        f"- 现在：{now_str}",
        f"- 对话历史里以 [月-日 时:分] 开头的消息：那是它发出的时刻（{_stamp_rule}）",
        "- 记忆和历史里的「今天/明天/昨天」，是那句话说出当天的说法，不是你现在这一天："
        "见到「明天过来」，先按那条记录的日期算出具体是哪天；算出来已经过去，就当既定事实，别再当「明天」说。",
    ]
    _imp = important_date_note(now)          # 重要日子表：窗口外零增量
    if time_only:
        # 2026-12-05：旁白/事件轮只给时间，不给天气/日历/图片素材，避免她把清单逐条抄。
        return "\n".join(lines)
    if _imp:
        lines.append(_imp)

    batch_min = min(in_ts) if in_ts else now
    batch_max = max(in_ts) if in_ts else now
    # 我在这轮对方说话之前的上一条已发回复
    last_self = max([t for t in hist_out if t < batch_min], default=None)

    if last_self is not None:
        # 对方消息发来后我迟迟没回（brain 掉线/没看到）需要圆场
        stale = (now - batch_max).total_seconds()
        if stale > 2 * 60:
            lines.append(f"- 对方这条是{fmt_gap(batch_max, now)}发出的，你到现在才看到/才回："
                         "先自然圆一句场（刚在忙/没看手机/手机静音了），再正常聊，别装成秒回")
    else:
        lines.append("- 你还没有回过对方（本轮是开场/首回）")

    # 1b) 你自己上一条消息距今多久（2026-10-05）
    #    治"时间跳变"：历史窗口的时间刻度有 3 分钟盲区（隔 <3 分钟不标时刻），
    #    于是"我先去吃饭"(16:52:08) → 11 秒后"刚吃完"(16:52:21) 在她眼里是一片无刻度的连续文本。
    #    与"日期类结论由代码算好递过去"同一原则——间隔也由代码算，别让模型自己比。
    if last_self is not None:
        since_self = (now - last_self).total_seconds()
        if since_self >= 10:
            lines.append(fmt_last_self_note(last_self, now))

    # 3) 对方本轮连发节奏：刷屏式 vs 挤牙膏式
    if len(in_ts) > 1:
        span = (batch_max - batch_min).total_seconds()
        if span <= 15:
            lines.append("- 对方刚连续发了好几条（几秒内）：语气比较上头/有话想说，可以逐条接住，别只回最后一条")

    # 图片素材清单（真实发图唯一素材来源，每次动态扫描素材库；受发图总开关控制）
    lines.append("")
    # 2026-11-06：面对面（sim_face）他就在旁边 —— 发图整块都不注入
    #   （占位许可与真实素材清单，对"他就在眼前"这个场景都是错的输入）。
    #   ⚠️ 必须写成 elif 链：若并进上面的 if 条件，sim_face 会掉进 else 拿到素材清单。
    if mode == "sim_face":
        pass
    elif not IMAGE_FEATURE_ENABLED:
        lines.append("## 想让他看画面的时候")
        lines.append("- 用【图片：一两句画面描述】/【视频：…】占位；聊到画面、动静、眼前的东西，想发就随手发，别硬凑。")
    else:
        lines.append("## 当前可发送图片（真实发图唯一素材来源）")
        imgs = list_image_lib()
        if not imgs:
            lines.append("素材库当前为空：没有任何可发送的图片，禁止声称发图/发照片/发图片。")
        else:
            for rel, abs_posix in imgs:
                lines.append(f"- {rel} → {abs_posix}")
            lines.append("想发图时把上述路径原样放进 [CQ:image,file=<路径>]（路径保持正斜杠）；只准从这里选，禁止编造。")

    # 所在地实时天气（2026-09-09 新增：让角色感知所在地天气，聊天可自然带出）
    # 2026-11-01 改：此刻注记一句带过；「今日降水」只在「下过且已停」时补一句括号背景，
    #   防「此刻没下 → 以为今天没下」。天气只是环境的一角，不单独成权威大块。
    try:
        wx = get_weather_note(now, allow_fetch=False)  # 只读缓存，绝不阻塞本次回复
        _facts = get_today_facts_note(now)             # 括号背景，仅「下过且已停」非空
        _sig = weather_sig(now)
        _tier = _wx_pick_tier(now, _wx_last_user(messages_in), _sig) if (wx or _facts) else "off"
        if not wx and _facts:      # 缓存过期：只剩「今日降水」背景，给整段（也顺带记一次时刻）
            _tier = "full"
        if _tier == "full":
            lines.append("")
            lines.append("## 环境·天气（你自己所在地，只管你自己）")
            if wx:
                lines.append(wx)
            if _facts:
                lines.append(_facts)
            lines.append(WX_FACT_RULE)   # 2026-12-02：天气是窗外实况，不是可选建议（实测：霾天说星清楚）
            lines.append(WX_HARD_RULE)   # A7（2026-11-13）：注记不授权她把「远处有雨」说成正在下
            _wx_mark_full(now, _sig)
            log.info("[天气] 整段：%s", (wx + " " + _facts).replace("\n", " ")[:80])
        # _tier == "off"：这轮不给她任何天色信息，没有词可抄
    except Exception:
        log.warning("[build_env_note] 静默异常（原 except: pass）", exc_info=True)
    # 日历（2026-09-29 新增：农历/节气/节日 —— 见 get_calendar_note；治"节日当未来"）
    # 2026-12-03：常驻只给一行日期；临近三天的节日/节气或他提起日子，才展开整块。
    try:
        _q = _wx_last_user(messages_in)
        _near = calendar_near_event(now, days=3)
        _hit = _near or any(w in str(_q or "") for w in _CAL_FULL_WORDS)
        if _hit:
            _cal = get_calendar_note(now)
            if _cal:
                lines.append("")
                lines.append("## 日历（自然参考：可随口带出也可不提）")
                lines.append(_cal)
                log.info("[日历] 整块：%s", _cal.replace("\n", " ")[:80])
        else:
            lines.append("")
            lines.append(calendar_brief(now))
    except Exception:
        log.warning("[build_env_note] 静默异常（原 except: pass）", exc_info=True)
    return "\n".join(lines)

# ── 日历（农历 / 节气 / 节日）─────────────────────────────────────────────
# 2026-09-29 新增：治"把已过去的节日当未来"这类时序怪话（#10 实例2：09-28 说"中秋要是…"）。
# 设计原则：**结论递到嘴边** —— 不只给"中秋 = 09-25"，而是直接给"已过 4 天 / 还有 2 天"，
#   别让模型自己比日期（坑 3：别让模型做算术）。
# 依赖：cnlunar（农历+节气+节日，纯算法、无网络无 key）、lunardate。缺包/异常一律静默返回 ''。
# 成本：一次扫 40 天实测约 4ms；进程内按天记忆，不落盘、不新增缓存文件。

# 只认这些节日 —— cnlunar 的"其他节日/其他农历节日"里混着诸神诞、佛诞、政治纪念日，必须过滤
# ⚠️ 故意不含 建军节 / 建党节 —— 涉军红线，不主动往她的话头里递



# ============================================================
# API 调用总封顶（工程「审核函数-20261013」 · 阶段三 T14）
#   一次话轮内，所有会真正发出 HTTP 请求的调用路径「合计」不得超过此上限。
#   共用方：
#     ① call_api 内的网络层重试（断网/超时/5xx/429/空白/截断），最多 _API_MAX_ATTEMPTS 次；
#     ② 主回复线的 JSON 形态硬错打回重试（T13），由调用方按「剩余额度」决定是否再调一次。
#   历史背景：2026-10-05 曾因各自重试互不知情，一夜 32 次、记忆零沉淀 ⇒ 必须全局合计封顶。
#   ⛔ 不得在别处再写独立的 range(3)；任何真实 API 调用都要走这里定义的配额。
# ============================================================


# 2026-10-06：系统注入行外发拦截。实测她把状态帧注入行当台词发了出去（真故障原文）：
#   「state: 正在做：在家吃早饭，他刚过来（已持续2小时50分钟）」
#   _looks_like_brain_json 只管"疑似未解析 JSON"，这行不像 JSON ⇒ 被放行。这里补特征黑名单。


# ============================================================
# 阶段三 T13：JSON/形态硬错 → 打回重试（限 1 次）+ 降级链
#   判定：模型输出"像 JSON"但解析/抢救都拿不出任何台词（parse_brain_reply 返回 {}），
#        或返回被 max_tokens 截断的未闭合 JSON 且抢救无果 —— 归为「形态硬错」。
#   处置：打回重试**最多 1 次**（再调一次模型）；第 2 次仍硬错 ⇒ 降级链：
#        _salvage_brain_json（抢救版）→ 仍无 ⇒ 退纯文字（smart_split_text 拆条）
#        → 仍无 ⇒ 本轮不发（返回 {}，调用方丢弃，绝不外发系统文本）。
#   ⛔ 绝不循环：重试上限 1 次是硬编码常量，且受 T14 的 _API_MAX_ATTEMPTS 合计封顶约束。
#   历史血案：2026-10-05 一夜 32 次重试、记忆零沉淀 ⇒ 本函数只允许一次打回。
# ============================================================


def resolve_brain_reply(raw: str, provider=None, messages=None, temperature=None,
                        max_tokens=None, used_attempts=0, timeouts=None) -> dict:
    """T13 主入口：解析 + 形态硬错打回重试（限 1 次）+ 降级链，返回最终 brain dict。
    · 首次解析拿到台词 ⇒ 直接返回（零额外 API 调用）。
    · 硬错且 T14 仍有剩余额度 ⇒ 打回重试 1 次（真实再调一次 API）。
    · 重试后仍硬错 ⇒ _downgrade_chain（抢救 → 纯文字 → 不发）。
    · 无剩余额度（used_attempts 已达封顶）⇒ 直接走降级链，不再发请求。
    · 2026-12-26 看图：timeouts 透传给打回重试那次 call_api（带图轮要放宽，否则 25s 必超时）。
    ⛔ 绝不循环：重试最多 1 次；重试调用同样受 _API_MAX_ATTEMPTS 合计封顶。"""
    parsed = parse_brain_reply(raw)
    if not _is_shape_hard_error(raw, parsed):
        return parsed
    # —— 形态硬错：判断能否打回 ——
    _left = _api_attempts_left(_API_MAX_ATTEMPTS, used_attempts)
    if provider is None or messages is None or _left < _REPLY_REJECT_RETRY_MAX:
        log.warning("[T13] 形态硬错但无重试额度（剩余 %d）⇒ 直接走降级链", _left)
        return _downgrade_chain(raw)
    log.warning("[T13] 形态硬错，打回重试 1 次（剩余额度 %d）: %s", _left, str(raw)[:120])
    _retry_used = []
    try:
        # ⛔ T14 合计封顶：打回调用内部的网络重试不得超过「剩余额度」
        #   （否则首次 1 次 + 打回 3 次 = 4 次，突破 _API_MAX_ATTEMPTS）
        _rw_kw = {"max_attempts": _left, "attempts_out": _retry_used}
        if timeouts is not None:
            _rw_kw["timeouts"] = timeouts      # 2026-12-26 看图：仅带图轮才传（旧打桩函数无此形参）
        raw2 = call_api(provider, messages,
                        temperature if temperature is not None else provider.get("temperature", 0.9),
                        max_tokens if max_tokens is not None else provider.get("max_tokens", 600),
                        **_rw_kw)
    except Exception as e:
        log.warning("[T13] 打回重试调用失败(%s) ⇒ 降级链", type(e).__name__)
        return _downgrade_chain(raw)
    parsed2 = parse_brain_reply(raw2)
    if not _is_shape_hard_error(raw2, parsed2):
        log.info("[T13] 打回重试成功，取得台词")
        return parsed2
    log.warning("[T13] 打回重试仍形态硬错 ⇒ 降级链: %s", str(raw2)[:120])
    return _downgrade_chain(raw2)


# ============================================================
# 审核函数（产出侧格式审核 · 工程「审核函数-20261013」，2026-10-14）
# 阶段一（T1~T5）：只判定 + 只记，零行为影响（reply_audit.mode="log"）。
#   唯一入口 audit_reply(payload, mode, ctx) —— 纯读 payload、返回问题清单、不改任何东西；
#   每条问题落 brain.log，格式固定 [审核] <stage> <规则id> <处置> <片段>。
#   ⛔ 本块不改 prompt / 规则文本 / smart_split_text / 模型档；fix/reject 由阶段二/三启用。
# ============================================================
REPLY_AUDIT_MODES = ("off", "log", "fix", "reject")

# current_mood 封闭表（T4）—— 与 STYLE_RULES 的 current_mood 词表**一致**。
#   来源 api_brain/xlib/common.py 的 STYLE_RULES（只读镜像）。
#   2026-10-24（定稿 §12 / D34）：STYLE_RULES 的「⛔ 本工程不改」已降级为**可改**，
#   三条约束：①只加可选字段/规则，不删不改现有硬规则 ②改前写清理由与影响 ③改完跑 probe
#   自检（system 长度变化符合预期 + 输出格式仍能被 reply_parse 解出）。见 AGENTS.md。
# 2026-10-24 方案 E：扩表 23 → 30（+7）。新增词全部走现有 pos/neg 分支，**不设第三类**
#   （"结果态只清 floor 不挂 v" 已实测驳回：会造成 floor=0 但 v 冻住、档位仍挂生气）。
#   ⚠️ 三处副本必须同步：本表 / STYLE_RULES 的 current_mood 行 / mood_state 的两个集合。
MOOD_WHITELIST = ("甜", "暖", "感动", "骄傲", "惊喜", "安心", "期待", "心动", "害羞", "亲昵",
                  "好笑", "松快", "高兴", "消气了", "缓过来", "没事了",
                  "糗", "无语", "委屈", "生气", "心疼", "难过", "想哭", "紧张",
                  "遗憾", "后悔", "想念", "吃醋", "堵", "闷")

# 2026-12-23：Gemini 常把 current_mood 写成字符串 "好笑"，或把双字词拆成 ["好","笑"] / "好、笑"。
#   字符串在旧 sanitize（只认 list）里整条被丢，情绪状态机长期收到 判定=无；
#   拆分/带顿号的单字则因白名单查不到整条被当表外词丢掉（日志 T4-MOOD-UNKNOWN「好、笑」）。
#   这里统一归一：按分隔符拆片，再把相邻单字贪心拼回白名单词（最多拼 3 字），去重保序；表外词保留供 T4 记录。
_MOOD_TOKEN_SPLIT_RE = re.compile(r"[、,，/|\\\s]+")


def normalize_mood_tokens(mood):
    """current_mood → 归一后的 list[str]（可吃 list 或 str；非 list/str 返回 []）。"""
    if isinstance(mood, str):
        raws = [mood]
    elif isinstance(mood, (list, tuple)):
        raws = [str(x) for x in mood if str(x).strip()]
    else:
        return []
    parts = []
    for r in raws:
        parts.extend(p for p in _MOOD_TOKEN_SPLIT_RE.split(r.strip()) if p)
    out, i = [], 0
    while i < len(parts):
        merged = None
        for span in (3, 2):
            seg = parts[i:i + span]
            if len(seg) == span and all(len(p) == 1 for p in seg):
                cand = "".join(seg)
                if cand in MOOD_WHITELIST:
                    merged = cand
                    i += span
                    break
        if merged is not None:
            out.append(merged)
        else:
            out.append(parts[i])
            i += 1
    seen, dedup = set(), []
    for w in out:
        if w not in seen:
            seen.add(w)
            dedup.append(w)
    return dedup

# 图片/视频块「旁白镜头」词表（T5 · 只记不拦）。只认第三人称自述镜头（"她…"）：
#   不收"他…"（偷拍男友是合法画面）、不收"我…"（合法画面主语）——见 strip_stage_parens 注释。
IMG_BLOCK_RE = re.compile(r"【(?:图片|视频|音频|文件|照片)[:：]([^】]{0,120})】")
NARRATION_PERSON_RE = re.compile(r"她")
NARRATION_CUE = ("低头", "抬头", "偏头", "回头", "靠", "躺", "坐", "站", "走", "看", "盯", "望",
                 "笑", "眨", "翻", "拿", "抱", "伸", "点", "叹", "哼", "弯", "抿", "托", "摸",
                 "揉", "嘴角", "眼神", "神情", "侧脸", "背影", "镜头", "画面", "裹", "蜷", "趴")

# 状态报告模板（T3 · 规则"repo"）—— 她把注入块的字段标签当台词念出来。
#   实测样本 2026-10-13 22:41:42「今天的状态：还在书房，图谱摊着，猫压着书页。」：
#   与当刻真帧值（22:38:51 帧 = 位置:家里/正在做:晚饭后摊着图谱发呆）的公共片段只有
#   「图谱」「摊着」各 2 字，相似度约 0.16 ⇒ 纯 0.6/8 阈值抓不住，故按"标签+冒号"形态单列一规则。
_STATE_REPORT_RE = re.compile(
    r"(?:今天的状态|的状态|状态帧|正在做|最近话题|进行中约定|关系阶段|位置|心情)\s*[:：]"
)


def _audit_mode(cfg) -> str:
    """读审核总开关 reply_audit.mode；缺失/非法一律 off（fail-safe）。"""
    a = (cfg or {}).get("reply_audit") or {}
    m = str(a.get("mode") or "off").strip().lower()
    return m if m in REPLY_AUDIT_MODES else "off"


def _audit_norm(s) -> str:
    """归一：去 CQ 段、去空白与标点，只留字。用于相似度 / 公共片段比对。"""
    t = re.sub(r"\[[cC][qQ]:[^\[\]]*\]", "", str(s or ""))
    return re.sub(r"[\s，。！？；：、,.!?;:~～…—\-（）()【】\[\]「」\"'“”‘’]", "", t)


def _audit_lcs_len(a: str, b: str) -> int:
    """最长公共**连续**片段长度（a/b 均为归一文本）。"""
    if not a or not b:
        return 0
    if a in b or b in a:
        return min(len(a), len(b))
    best = 0
    la = len(a)
    for i in range(la):
        j = i + best + 1
        while j <= la and a[i:j] in b:
            best = j - i
            j += 1
    return best


def _audit_material_frags(materials):
    """注入素材 → 行/句级短片段（泄漏是按行/句整段搬的，不是整块）。"""
    frags = []
    for m in materials or []:
        for ln in re.split(r"[\n｜|]+", str(m or "")):
            ln = ln.strip()
            if len(_audit_norm(ln)) >= 6:
                frags.append(ln)
    return frags


def _audit_scan_bad_cq(text):
    """T2：会被 sanitize_face_cq 剥掉的 CQ 段（按 CQ 段数前后对比；只判不剥）。"""
    t = str(text or "")
    pre = re.findall(r"\[[cC][qQ]:[^\[\]]*\]", t)
    if not pre:
        return []
    post = re.findall(r"\[[cC][qQ]:[^\[\]]*\]", sanitize_face_cq(t))
    n = len(pre) - len(post)
    return pre[:n] if n > 0 else []


def _audit_scan_stage_parens(text, mode="online"):
    """T2：会被 strip_stage_parens 剥掉的舞台说明括号（扣除意念块）。"""
    if mode == "sim_face":
        return []
    out = []
    for m in STAGE_PAREN_RE.finditer(str(text or "")):
        inner = m.group(0)[1:-1].strip()
        if IMAGINE_PAREN_RE.match(inner):
            continue
        # 括号白名单（原"（发你了）"等）已撤销：QQ 线一律剥括号，裸文"发你了"照常能发。
        # 撤销于 2026-11-19，与规则侧 QQ打字线括号纪律.md 第5条同口径。
        out.append(m.group(0))
    return out


def _audit_scan_dupes(replies, sim_th=0.82):
    """T2：_dedupe_batch_replies 会丢的批内重复条。"""
    seen, dropped = [], []
    for x in replies or []:
        n = re.sub(r"\s+", "", str(x))
        if any(n == y or (len(n) > 3 and sim_ratio(n, y) >= float(sim_th)) for y in seen):
            dropped.append(x)
            continue
        seen.append(n)
    return dropped


def _audit_scan_selfrepeat(texts, materials):
    """T3：本轮回复 与 本轮注入素材 的自述/复述重合（只记）。返回 [(规则, 片段), ...]。"""
    norm_frags = [_audit_norm(f) for f in _audit_material_frags(materials)]
    hits = []
    for t in texts or []:
        n = _audit_norm(t)
        if len(n) < 6:
            continue
        got = None
        for m in norm_frags:
            if not m:
                continue
            if SequenceMatcher(None, n, m).ratio() >= 0.6:
                got = ("sim", t)
                break
            if _audit_lcs_len(n, m) >= 8:
                got = ("substr", t)
                break
        if got is None and _STATE_REPORT_RE.search(str(t)):
            got = ("repo", t)
        if got:
            hits.append(got)
    return hits


def _audit_scan_mood(moods):
    """T4：current_mood 表外词（只记）。2026-12-23：先归一再校验（字符串/拆字不再误报）。"""
    out = []
    for w in normalize_mood_tokens(moods):
        w = str(w).strip()
        if w and w not in MOOD_WHITELIST:
            out.append(w)
    return out


# ===== T4-MOOD-FROZEN：模板固化信号（方案 E · 只记不拦）=====
#   固化不是"词相同"就算 —— 模板固化一定是 **mood/weight/scope 三元组一起僵住**。
#   只盯词会把"连续几轮都是委屈、但强度从轻走到重"误判成固化。
MOOD_FROZEN_N = 5
_MOOD_TRI_HIST = {}          # key="uid|group" -> 最近 N 个三元组（内存态，重启清零）


def _audit_scan_mood_frozen(moods, weight, scope, key):
    """三元组连续 N 轮全同 → 返回该三元组，否则 None。

    无 mood 的轮次**不计入、也不清历史**：她真没情绪是"稀疏"，不是"固化"；
    清历史反而会让稀疏分布的对话永远凑不满 N 轮。
    它是纯观测（不参与任何判定），进程重启清零完全够用 —— 只服务"近 N 轮"窗口。
    """
    if not moods:
        return None
    tri = (str(moods[0]), str(weight or ""), str(scope or ""))
    hist = _MOOD_TRI_HIST.setdefault(key, [])
    hist.append(tri)
    if len(hist) > MOOD_FROZEN_N:
        del hist[0:len(hist) - MOOD_FROZEN_N]
    if len(hist) >= MOOD_FROZEN_N and len(set(hist)) == 1:
        return tri
    return None


def _audit_scan_image_narration(texts):
    """T5：图片块"旁白镜头"（人称词 + 神态/场景词）—— 只记不拦。"""
    out = []
    for t in texts or []:
        for m in IMG_BLOCK_RE.finditer(str(t or "")):
            body = m.group(1)
            if NARRATION_PERSON_RE.search(body) and any(c in body for c in NARRATION_CUE):
                out.append(m.group(0))
    return out


def audit_reply(payload, mode, ctx=None):
    """审核唯一入口（阶段一：只判定 + 只记）。纯读 payload，返回问题清单 list[dict]，**不改任何东西**。

    mode = 世界模式（online / sim_face / sim_phone；按它决定括号类判据）。
    ctx（可选 dict，缺省全空，缺项自动跳过对应检查）：
      cfg          配置（读 reply_audit.mode；缺失 → off，直接返回 []）
      raw_replies  本轮模型原始台词（清洗前，list）→ T2 各项清理计数
      raw_single   单条形态原文（清洗前，str）      → T2
      folded       fold_own_repeats 折叠数（int）   → T2
      materials    本轮注入素材文本（list）          → T3
      current_mood 本轮 LLM 的 current_mood（list） → T4
    问题 dict: {"stage", "rule", "action", "frag"}；同时按固定格式落 brain.log。
    """
    issues = []
    if not isinstance(payload, dict):
        return issues
    ctx = ctx or {}
    if _audit_mode(ctx.get("cfg")) == "off":
        return issues

    texts = list(payload.get("replies") or [])
    if payload.get("reply"):
        texts.append(payload["reply"])
    raw = list(ctx.get("raw_replies") or [])
    if ctx.get("raw_single"):
        raw.append(ctx["raw_single"])

    def _add(stage, rule, action, frag):
        d = {"stage": stage, "rule": rule, "action": action,
             "frag": str(frag)[:80].replace("\n", " ")}
        issues.append(d)
        try:
            log.info("[审核] %s %s %s %s" % (stage, rule, action, d["frag"]))
        except Exception:
            pass

    # ===== T2：已有清理项计数可见化（5 处）=====
    if raw:
        _nl = sum(str(x).count("\n") for x in raw)
        if _nl:
            _add("出口", "T2-NEWLINE", "清洗", "换行拆条 %d 处" % _nl)
        _bcq = [c for x in raw for c in _audit_scan_bad_cq(x)]
        if _bcq:
            _add("出口", "T2-BAD-CQ", "剥离", "非法CQ %d 段 首段=%s" % (len(_bcq), _bcq[0]))
        _sp = [c for x in raw for c in _audit_scan_stage_parens(x, mode)]
        if _sp:
            _add("出口", "T2-STAGE-PAREN", "剥离", "舞台括号 %d 处 首个=%s" % (len(_sp), _sp[0]))
        _dp = _audit_scan_dupes(raw)
        if _dp:
            _add("出口", "T2-BATCH-DUP", "丢弃", "批内重复 %d 条 首条=%s" % (len(_dp), _dp[0]))
    _folded = int(ctx.get("folded") or 0)
    if _folded:
        _add("读侧", "T2-FOLD-REPEAT", "折叠", "她自己的重复短句 %d 处" % _folded)

    # ===== T3：自述/复述重合（只记）=====
    for kind, frag in _audit_scan_selfrepeat(texts, ctx.get("materials")):
        _add("出口", "T3-SELF-REPEAT", "记为自述重合(%s)" % kind, frag)

    # ===== T4：current_mood 封闭表校验（只记）=====
    # 方案 E（2026-10-24）：表外词口径改名 T4-MOOD-UNKNOWN（候选池用）。
    #   历史日志里的 T4-MOOD-OOT 保持原样不动 —— 候选池脚本两个名字都认，历史可续。
    _bad_mood = _audit_scan_mood(ctx.get("current_mood"))
    if _bad_mood:
        _add("状态", "T4-MOOD-UNKNOWN", "记为表外候选", "、".join(_bad_mood))
    # 模板固化：三元组连续 N 轮全同（只记，零行为）
    _frozen = _audit_scan_mood_frozen(
        ctx.get("current_mood"), ctx.get("mood_weight"), ctx.get("mood_scope"),
        "%s|%s" % (ctx.get("uid"), ctx.get("group_id") or ""))
    if _frozen:
        _add("状态", "T4-MOOD-FROZEN", "三元组连续 %d 轮全同" % MOOD_FROZEN_N,
             "%s/%s/%s" % _frozen)

    # ===== T5：图片块旁白镜头（只记）=====
    for frag in _audit_scan_image_narration(texts):
        _add("出口", "T5-IMG-NARRATION", "记为旁白镜头", frag)

    return issues


# ============================================================
# 就地归一（产出侧 · 工程「审核函数-20261013」 · 2026-10-14 阶段二 T6~T9）
#   T6 意念块括号归一：半角方括号 [图片：x] / 全角圆括号（图片：x）/ 半角圆括号 (图片：x)
#      → 一律归一为全角【图片：x】（视频/音频/文件/照片同理）；已成立的【…】不二次匹配。
#   T7/T8（剥发图声称）已于 2026-11-06 **撤销**：口径「她就算说'发你了'也没问题」，
#      出口不再剥「发你了/刚发你/照片发你」，括号内外一视同仁、原样发出。
#   T9 current_mood 越界（表外词）→ 该字段不落库。
#   以上均为纯函数，对不含命中形态的文本恒等 ⇒ 不破坏 mode=log 的既有"零影响"回归。
#   ⛔ 不改 prompt / 规则文本 / smart_split_text / 语音闸门阈值 / 模型档。
# ============================================================
_IMAGINE_PAREN_RE = re.compile(
    r"[\[\(（]\s*(图片|视频|音频|文件|照片)\s*[:：]\s*([^\[\]\(\)（）【】]{1,100}?)\s*[\]\)）]"
)


def normalize_imagine_blocks(text: str) -> str:
    """T6：意念块括号归一 → 全角【kind：内容】。三种输入同一输出；其余文本逐字不变。"""
    if not text:
        return text
    return _IMAGINE_PAREN_RE.sub(lambda m: "【" + m.group(1) + "：" + m.group(2).strip() + "】", text)


def normalize_reply_text(text: str) -> str:
    """出口链统一归一：T6 意念块规矩化。对未命中文本恒等。"""
    return normalize_imagine_blocks(text)


def sanitize_mood_list_ex(mood):
    """T9（方案 E，2026-10-24）：**逐项过滤**，返回 (kept, dropped)。

    旧行为是"全有或全无"——数组里出现一个表外词就把整条丢成 []，
    ["好笑","好奇"] 会把"好笑"一起扔掉。实测这是项目 7 套白名单里唯一的孤例
    （其余 6 套都是局部降级：降级/剥离/回落/不写入）。改成逐项：
    表内保留、表外丢弃并由调用方记日志 —— 信号不丢（T4 照旧记表外），数据不被连坐。

    ⚠️ 旧名 sanitize_mood_list 保留（返回 list）：tests/ 下两个探针
       （probe_json_compliance / probe_realflow）直接把它传给 mood_state.update。
    """
    if not isinstance(mood, (list, tuple, str)):
        return [], []
    kept, dropped = [], []
    for m in normalize_mood_tokens(mood):
        s = str(m)
        (kept if s in MOOD_WHITELIST else dropped).append(s)
    return kept, dropped


def sanitize_mood_list(mood):
    """T9 兼容壳：只要 kept（旧签名返回 list）。判定逻辑见 sanitize_mood_list_ex。"""
    return sanitize_mood_list_ex(mood)[0]


def write_response_file(resp_file: Path, payload: dict):
    """覆写 .reply_response.json（写临时文件 + 原子替换，bridge 永远读到完整文件）"""
    # 2026-12-04：信箱目录（bridge_dir）任一文件缺失时目录也可能整个没有（新环境/影子目录
    # 首次起来就是这么死的：窗口写 request 先抛 FileNotFoundError，回复永远发不出去）。
    # 兜底建目录，不改任何既有文件语义。
    resp_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = resp_file.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    tmp.replace(resp_file)  # 原子替换，bridge 永远读到完整文件


# ============================================================
# 记忆整理的「设定前缀」（2026-09-30）
#   ⚠️ 2026-09-30 更正：实测发现 _do_summarize 连「既有记忆」都没喂进去 ——
#   MEMORY_PROMPT 里既没有 {existing} 也没有 {section_names} 占位符（0 个花括号），
#   两处 .replace() 全部空转；system 实测 = 919 字符（= 模板原长）。
#   ⇒ 沉淀实际只看到「通用规则 + 当天对话」，它在盲写。见 工程步骤文件 P0。
#   病根（原描述，指设计的意图）：只喂「通用规则 + 自己以前写的记忆 + 当天对话」，
#   模型不知道他俩是什么关系、她住哪儿、他的作息/门禁 —— 只能按通用常识概括，
#   于是把恋人间的日常甜话读成「表白」、把催睡记成「约定」。
#   对策：把「事实层设定」（人格\设定.md + 世界申明 + 印象卡固定区）当 system 前缀。
#   ⚠️ 只给事实层，不给 STYLE_RULES/载体/输出格式（那是"怎么说话"，与总结无关，会稀释注意力）。
#   ⚠️ 前缀稳定 ⇒ 命中 DeepSeek 前缀缓存（原 system 是"模板+既有记忆"，后者天天变 ⇒ 命中差）。
#   ⚠️ 边界写在前缀里：设定只用于判断背景与重要性；料只能来自当天记录（防"照设定编近况"）。
# ============================================================

# 【已启用】2026-09-30 定稿：随「暂存区 v2 改造」一并启用（回修单-暂存区改造 §4）。
#   验证证据（A/B 实测）见 桌面预览/中期记忆-梗概式-工程步骤-20260929.md 的「设定前缀实验」节。
#   只动这个常量，不动函数体。


def build_memory_system_prompt(blocks, with_setting=True, persona_dir=None, card_path=""):
    """记忆整理的 system 字符串：设定前缀(可选) + memory_prompt() + 既有记忆。
    返回 (prompt, 既有记忆字符数)。with_setting=False = 旧行为（A/B 对照用）。"""
    ctx_parts, used = [], 0
    for title, body in blocks:
        items = [l.rstrip() for l in body
                 if l.lstrip().startswith("- ") and not l.lstrip().startswith("- [往事]")]
        if not items:
            continue
        blk = f"【{title}】\n" + "\n".join(items)
        if used + len(blk) > 3000 and ctx_parts:
            continue   # 2026-10-05：原为 break —— 一个区超限就把后面所有区整块丢（实测「约定/你告诉我的事/相处默契」全丢）
        ctx_parts.append(blk)
        used += len(blk)
    section_names = "、".join(t for t, _ in blocks)
    # 2026-09-30 P0（工程步骤 §12）：MEMORY_PROMPT 里没有 {existing}/{section_names} 占位符
    #   （0 个花括号），原两处 .replace() 全部空转 ⇒ 沉淀看不到自己写过的记忆 = 盲写。
    #   改法 b：代码里直接拼接【已有记忆】，删空转 replace（section_names 保留作日志/备用）。
    _existing = "\n\n".join(ctx_parts) if ctx_parts else "（无既有记忆）"
    prompt = memory_prompt() + "\n\n【已有记忆】\n" + _existing
    if with_setting:
        prefix = build_memory_setting_prefix(persona_dir, card_path)
        if prefix:
            prompt = subst_time_placeholders(prefix) + "\n\n" + prompt   # 2026-11-29：前缀含印象卡固定区的 {{他的年级}}，原来从没替换
    return prompt, used


# ================= 待固化 · 拍板（记忆面板第五页 · 2026-10-15） =================
# brain 是唯一写者：前端/桥写 .board_request.json → brain 在主循环里读出、
# 执行 ops、写 .board_response.json、清空 ops。任何异常只 WARNING，绝不中断主循环。
# ⛔ 与 NapCat bridge 的 .reply_request.json / .reply_response.json 完全无关。


from xlib.xio import _atomic_write, _atomic_write_json

from xlib.life_refresh import (
    LIFE_SECTION,
    _LIFE_LABELS,
    _LIFE_LEVEL,
    _LIFE_INV,
    _LIFE_TREE,
    _LIFE_DAILY,
    _LIFE_BIG,
    _LIFE_CLASSES,
    _LIFE_SUB_OF,
    _LIFE_QUEUE_MAX,
    _LIFE_PER_DAY,
    _LIFE_BIG_TIERS,
    _LIFE_TIER_BIG_P,
    _LIFE_BIG_DAYS,
    _LIFE_FACE_WORDS,
    _LIFE_PLACES,
    _LIFE_USED_N,
    _LIFE_USED_MAX,
    _LIFE_TAG_RE,
    _LIFE_BIG_RE,
    _life_q_path,
    _life_q_load,
    _life_q_save,
    _life_face_days,
    _life_place_warn,
    _life_tier_line,
    _life_pending_line,
    _life_pending_tick,
    _life_roll_faces,
    _life_guess_faces,
    _life_mark_faces,
    _life_class_table,
    _life_strip_props,
    _life_q_update,
    _life_split,
    _life_roll,
    roll_and_merge,
    _life_mark_date,
    _life_norm_mark,
    load_contacts_nick,
)



# ============================================================
# 配角接线（仅穿越线·面对面 sim_face；设计定稿见 工程文档\记忆设计\配角AI-设计讨论留档.md）
# ============================================================


# P0-6：当面称呼长辈的面称表 + P2-9c 独立呼语分隔符（硬决策与 P0-7 注记共用，全链路只判这一次）
# 后边界放宽：句首呼妈后可直接接代词（妈我们走了/妈妈我回来了）；前边界仍要求句首或分隔符，
# 故 姨妈/姑妈/干妈/妈宝男/老妈/好想妈妈 的「妈」前是汉字，天然挡死，无需另列亲属排除表。


def handle_batch(req: dict, cfg, provider, persona_system: str, memory=None, persona_state=None, persona=None, aux_provider=None):
    """处理一批消息：组上下文 → 调 API → 写响应。返回写入的回复文本列表
    mode 从 .ui_state.json 读（唯一来源，不随请求体传）：清洗层按 mode 决定剥不剥括号，
    注记区按 mode 决定是否注入模拟线覆盖段。
    provider = 主回复模型；aux_provider = 后台写侧模型（情绪判断等，缺省回退主 provider）。"""
    aux_provider = aux_provider or provider
    # 2026-12-06：每轮只取一次 now，时间占位符 / 环境注记 / 记忆召回共用同一个时刻。
    #   否则跨午夜时，环境行说 23:59、记忆日期标签按次日算，同一轮出现两个“今天”。
    now = local_now()  # 固定 Asia/Shanghai，不跟随宿主机时区
    # P0-C（2026-10-14 时间线变量替换）：每轮填时间占位符。
    #   ⛔ 放函数入口（不是 :5609 那行）：入口一行覆盖本函数内所有后续用法（含打回重试的同一份 messages）。
    #   ⛔ 绝不能放 build_persona_systems / persona_state —— 那是启动时拼一次的缓存（值会冻结在启动日）。
    persona_system = subst_time_placeholders(persona_system, now=now)
    mode = read_ui_mode(cfg)
    # 2026-12-27 一界模式：QQ 链路归到「小手机（sim_phone）」这一态 —— 不管界面此刻停在哪个态，
    #   从 QQ 来的这一批一律按 sim_phone 处理（req.via == "qq" 由 qq_bridge_v2 写入）。
    _wcfg_batch = _load_world()
    if _wcfg_batch.get("mode") == "one" and str(req.get("via") or "").strip().lower() == "qq":
        mode = "sim_phone"      # 只影响本轮，不覆写界面世界状态
    elif mode not in (_wcfg_batch.get("allowed_modes") or []):
        mode = _wcfg_batch.get("default_mode") or mode
    # 生活事件刷新检测（2026-09-27，不新增定时器）：每轮对话开头轻量检测，
    # 按「上次成功写到的段 → 现在」补段（同段不刷，跨段才入队），串行进记忆队列，与沉淀互斥写。
    if memory is not None and getattr(memory, "enabled", True):
        try:
            memory.maybe_queue_life_refresh()
        except Exception as _e:
            log.warning(f"[生活] 刷新检测异常: {_e}")
    # 离场检测（2026-09-19）：上一轮在模拟线、这一轮回到 online → 那边要有交代，
    # 否则上一轮"他就在旁边"，这一轮 system 直接变成"他在那边"，中间空着会撞出矛盾。
    prev_mode, prev_at = _load_prev_mode()
    leaving = (prev_mode in ("sim_face", "sim_phone") and mode == "online"
               and (time.time() - prev_at) <= 12 * 3600)
    if mode != prev_mode:
        _save_prev_mode(mode)
    user_id = req.get("user_id")
    group_id = req.get("group_id")
    messages_in = req.get("messages") or []
    if not messages_in:
        single = req.get("message")
        if single:
            messages_in = [{"seq": req.get("seq", ""), "message": single, "ts": ""}]
    if not user_id or not messages_in:
        log.warning("[跳过] 请求缺少 user_id 或消息")
        return []

    # 当前批文本（聚合多条的合并成一条 user）
    cur_text = "\n".join(str(m.get("message", "")).strip() for m in messages_in if str(m.get("message", "")).strip())
    seqs = [str(m.get("seq")) for m in messages_in if m.get("seq")]

    # ---- 看图（2026-12-26）：本轮批内照片 → 多模态 ----
    #   门：vision.enabled + mode==online + provider.vision（切纯文本模型 / 面对面/小手机 → 一律不看）
    _vcfg = vision_mod.vision_cfg(cfg)
    _send_imgs, _img_meta = vision_mod.collect_images(messages_in, cfg, mode, provider)
    _vision_on = bool(_img_meta.get("on"))
    _batch_has_images = any(isinstance(m, dict) and bool(m.get("images")) for m in messages_in)
    _img_by_msg = {}
    for _si in _send_imgs:
        _img_by_msg.setdefault(_si["msg_index"], []).append(_si)
    if _send_imgs:
        try:
            vision_mod.note_viewed(len(_send_imgs))
        except Exception:
            log.warning("[看图] 记日配额失败（忽略）", exc_info=True)
        log.info("[看图] 本批送图 %d 张（跳过：重复%d 超量%d 日限%d 缺失%d）",
                 len(_send_imgs), _img_meta.get("skipped_dup", 0), _img_meta.get("skipped_limit", 0),
                 _img_meta.get("skipped_daily", 0), _img_meta.get("missing", 0))

    # 离场那一轮：状态帧里"他就在跟前"的痕迹由代码清掉（不能指望模型自觉同步）。
    if leaving:
        try:
            _fr = load_state_frame(user_id, group_id)
            _fr["正在做"] = "刚回到屋里"    # 只清"他还在跟前"的痕迹，且不带第三人称（带了会被她照抄进台词）
            save_state_frame(_fr, user_id, group_id)
            log.info("[状态帧] 离场接管：正在做 → 刚回到屋里（留白，细节由模型补）")
        except Exception as e:
            log.warning(f"[状态帧] 离场接管失败: {e}")

    # 历史尾部 → 对话（to_dialogue 已剔除当前未回复批）
    # 三层记忆权重（2026-09-19）：主线=当前场景对话（完整） / 穿越线记忆=另一世界的同线对话（中权重） /
    #   前情提要=另一线对话（低权重，压缩注入）。条数均可在参数面板调（0=关闭对应层）。
    sim_mode = mode in ("sim_face", "sim_phone")
    hdir = Path(cfg["history_dir"])
    main_tail = int(cfg.get("history_tail", 40) or 40)
    hist_window_h = int(cfg.get("history_window_h", 0) or 0)   # P0-A 主线历史时间闸（0=不过滤=老行为）
    main_min_keep = int(cfg.get("main_min_keep", 6) or 0)      # 闸后不足此数 ⇒ 补回最近的 N 条（§0-④）
    side_tail = int(cfg.get("side_history_tail", 6) or 0)
    cross_tail = int(cfg.get("cross_world_tail", 8) or 0)
    main_fname = None
    side_fname = None
    cross_recs = []
    if sim_mode:
        main_fname = f"{user_id}_sim.jsonl"
        side_fname = f"{user_id}.jsonl"
        if cross_tail > 0:
            # 一次读模拟线档案，分主线（当前世界）+ 穿越线记忆（另一世界）
            hist_recs, cross_recs = load_sim_history_split(hdir, user_id, mode, main_tail, cross_tail)
        else:
            hist_recs = load_history_tail(user_id, group_id, hdir, main_tail, fname=main_fname, mode=mode)
    else:
        side_fname = f"{user_id}_sim.jsonl"
        hist_recs = load_history_tail(user_id, group_id, hdir, main_tail, fname=main_fname, mode=mode)
    hpath = hdir / (main_fname or (f"group_{group_id}.jsonl" if group_id else f"{user_id}.jsonl"))
    # 当前批逐条做引用/表情规范化（引用原文优先在同批与历史 tail 内反查）
    all_recs = messages_in + hist_recs
    norm_msgs = []
    _batch_parts = []          # 2026-12-26 看图：按消息顺序的 [{text, images:[{data_url,sticker}]}]
    for _mi, _m in enumerate(messages_in):
        _t = str(_m.get("message", "")).strip()
        _has_img = bool(_m.get("images"))
        if not _t and not _has_img:
            continue
        if _t:
            _t = normalize_incoming_text(_t, all_recs, hpath)
            _rt = _m.get("reply_to")
            if _rt and isinstance(_rt, dict) and str(_rt.get("text") or "").strip():
                _rtt = normalize_incoming_text(str(_rt["text"]).strip(), all_recs, hpath)
                _t = "对方引用了「%s」，然后说：\n%s" % (_rtt, _t)
        else:
            # 纯图无文字：给一句占位文本（带图轮不算旁白——_pure_narr 下方已排除）
            _got = _img_by_msg.get(_mi) or []
            if _got:
                _t = "（他发来一张表情图）" if all(x.get("sticker") for x in _got) else "（他发来一张照片）"
            else:
                _t = "（他发来一张照片，你现在看不到这张图）"
        norm_msgs.append(_t)
        _batch_parts.append({"text": _t, "images": _img_by_msg.get(_mi) or []})
    cur_text = "\n".join(t for t in norm_msgs if t)
    # 2026-12-05：纯旁白轮（他那边整条都是（动作/动静），没有对她说的话）。
    #   这类轮不再塞印象卡/最近几天/记忆召回/前情提要/天气日历——素材给得越全，她越会逐条念状态。
    # 2026-12-26 看图：带图轮的占位文本形似旁白，必须排除（否则看图轮会把记忆/印象卡都关掉）。
    _pure_narr = (bool(re.fullmatch(r"(（[^（）]*）\s*)+", cur_text.strip()))
                  and not _batch_has_images)
    # 2026-09-27：面对面/小手机 = 穿越线的线下，旧台账里可能还留着配角独立气泡（speaker 字段）。
    #   2026-12-21 配角机制已砍：新对话不再有配角气泡，历史里旧的也不喂进她的对话史
    #   （免得她照着旧例以为别人能独立开口）；旧记录仅在 UI 回看/穿越线记忆里保留署名。
    # P0-A 注入点①（回复线）：主线历史加时间闸。只闸"喂给 to_dialogue 的这一份"；
    #   all_recs(L4831) 仍用**全量** hist_recs —— 引用原文反查依赖全量（§0-①/T5）。
    # 2026-11-13 修 A1：兜底补回的窗外旧记录**不许混进 dialogue** —— 单列成「上次聊天」块。
    #   原来它们原样接在 dialogue 末尾，模型把昨夜 23:13 的对话当眼前，时间感直接错位。
    _win_recs = _history_window(hist_recs, hist_window_h, main_min_keep)
    _dlg_recs, _past_recs = split_window_recs(_win_recs)
    dialogue = to_dialogue(_dlg_recs, hpath, include_speaker=False,
                         stamp_min=DIALOG_STAMP_MIN, scrub_yo=True)
    _folded = fold_own_repeats(dialogue)
    if _folded:
        log.info(f"[去重] 读侧折叠她自己的重复短句 {_folded} 处")

    # 组装 messages：
    #   - system = 静态人格+规则（跨轮不变 → DeepSeek 前缀缓存命中，成本≈输出价）
    #   - dialogue = 逐轮增长的历史（前缀缓存随轮次自然复用）
    #   - 动态时间/间隔注记并入当前 user 消息首段（每轮必变的内容放最尾，不断缓存前缀）
    # 注记自带"仅供语气参考/勿复述"约束，模型不会把它当对话内容回复。
    raw_cur = cur_text
    env_note = build_env_note(messages_in, [r for r in hist_recs if not r.get("speaker")], mode=mode,
                              now=now, time_only=_pure_narr)
    notes = []
    if env_note:
        _env_head = ("[环境注记·仅供语气参考，不要复述]\n" if _pure_narr else
                     "[环境注记·时间与日历仅供语气参考，不要复述、不要当成对方说的话来回应；"
                     "其中「环境·天气」一段是你窗外的实况，说到的天色要与它一致]\n")
        notes.append(_env_head + env_note)
    if _pure_narr:
        notes.append("[他那边的动静·旁白，不是对你说的话]\n"
                     "（这是他那边已经发生的事，不是问话；你知道就行，别当成他在问你。）")
    # A1（2026-11-13）：时间闸兜底补回的窗外旧记录 —— 单独成块，绝不混进 dialogue。
    #   零成本：只有窗内为空/不足时才有内容（正常对话永远是空串）。
    try:
        _past_note = "" if _pure_narr else fmt_past_chat(_past_recs, scrub_yo=True)
        if _past_note:
            notes.append(_past_note)
            log.info("[历史] 时间闸兜底 %d 条旧对话 ⇒ 上次聊天块（不进眼前 dialogue）",
                     len(_past_recs))
    except Exception:
        log.warning("[历史] 上次聊天块构造失败（已跳过）", exc_info=True)
    # 链条事件（2026-10-22，交办单-链条事件与日期固化）：紧跟环境注记之后、仍属 user 侧 notes。
    #   N=0 必提 / 他发问必答 / 每日放行的 prep；没放行 ⇒ 返回空串，零增量。
    #   内部全静默（库坏/异常都返回 ''），这里再兜一层 except。
    try:
        _ce_note = "" if _pure_narr else chain_event_note(raw_cur)
        if _ce_note:
            notes.append(_ce_note)
    except Exception:
        log.warning("[链条事件] 注记失败", exc_info=True)
    # 他此刻的事实源（2026-10-21 新增）：排在状态帧之前 —— 位置/天气类问题先看这段。
    try:
        _hf_note = "" if _pure_narr else get_his_facts_note()
        if _hf_note:
            notes.append(_hf_note)
    except Exception:
        log.warning("[他事实] 注记失败", exc_info=True)
    # 事实覆盖：紧挨状态帧之前注入。
    #   sim_face→变体A / sim_phone→变体B（平时的 online 严禁）
    #   online_leave→变体C（只在"上一轮在模拟线、这一轮回到 online"的那一轮，注完即止）
    _ov_key = (mode if mode in ("sim_face", "sim_phone")
               else ("online_leave" if leaving else None))
    # 2026-12-05：纯旁白里他已经走了 —— sim_face 的「他就在旁边」变体不能上，否则等于把她按回旧场面。
    if _pure_narr and re.search(r"离开|走了|回去|出门", cur_text):
        _ov_key = None
    if _ov_key:
        _ov = _load_override(_ov_key, persona)
        if _ov:
            notes.append(_ov)
    try:
        # 2026-10-24 情绪机制一期：渲染前传入判定生成的情绪状态（档·时长 / 指向 / hold）。
        #   只读视图（不写盘）；开关关 / 无记录 ⇒ None ⇒ 回落裸标签（旧行为）。
        _sf = load_state_frame(user_id, group_id)
        sf_note = state_frame_note(_sf, user_id, group_id,
                                   mood_state.view(user_id, group_id))
        if sf_note:
            notes.append(sf_note)
    except Exception as e:
        log.warning(f"[状态帧] 注记失败: {e}")
    # 2026-12-21：配角注记块已随配角机制一并移除（不再有在场配角/长辈自己的气泡）。
    # 印象卡：角色对主号的内心印象（mtime 缓存；异常/非目标联系人→空串跳过）
    if impression_card is not None:
        try:
            ic_note = "" if _pure_narr else impression_card.get_card_note(cfg, user_id)
            if ic_note:
                # 2026-11-29 修：卡片里的 {{他的年级}} 从未被替换 —— get_card_note 是独立读取链，
                #   不过 load_persona_files / _apply_world_words，而 subst_time_placeholders 原先只作用于
                #   persona_system（本文件 1623/2203）。于是每轮 user 侧注入的是字面量「{{他的年级}}在读」。
                #   幂等：卡里没有登记过的占位符原样保留（该函数自带 warning），不影响其它注记。
                ic_note = subst_time_placeholders(ic_note)
                notes.append(ic_note)
        except Exception:
            log.warning("[handle_batch] 静默异常（原 except: pass）", exc_info=True)
    # P0-C-1③（2026-10-13 历史注入时间分层）：最近几天（受控块，每轮动态、只取近 N 天）
    try:
        # 2026-10-14 跟进降权：把她的最近回复拼进去，内容已被她提过的暂存条目本轮不注入。
        # 2026-11-13 修 A3：原来喂的是**未过窗的整条 tail**（实测 913 字），中文二元组只要
        #   命中 3 个就降权 ⇒ 长文本下几乎每条都命中，生产 12:42 把 `最近几天` 23 条滤到 1 条。
        #   改成：只取**窗内**（`_dlg_recs`，已排除兜底旧记录）她最近 8 条，长度有界、判据才有意义。
        _her_lines = [str(r.get("message") or "").strip() for r in (_dlg_recs or [])
                      if str(r.get("direction")) == "out" and not r.get("speaker")]
        _her_recent = "\n".join([x for x in _her_lines if x][-8:])
        # 2026-11-29：另给「今天这条讲没讲过」一份**当天全量**（不受 8 条窗口限制）——
        #   上下午各被问一次「你今天咋过的」时，上午那条已滚出 8 条，只喂最近 8 条会判成没讲过。
        _her_today = "\n".join([x for x in _her_lines if x])[-3000:]
        _mm_note = "" if _pure_narr else build_midmem_note(cfg, user_id, her_text=_her_recent, her_today=_her_today)
        if _mm_note:
            notes.append(_mm_note)
    except Exception:
        log.warning("[handle_batch] 静默异常（原 except: pass）", exc_info=True)
    # 记忆网络：命中的往事回忆拼进前缀（独立模块，异常/零命中均返回空串）
    # 情绪共振：用上一轮 LLM 推断的 current_mood 给同效价条目加分（本轮 LLM 还没回复）
    mn_prefix = ""
    try:
        mood_key = (str(user_id), str(group_id or ""))
        last_mood = _last_mood.get(mood_key)
        # 2026-10-24 情绪机制一期 D9/D44：召回 +1 只在 weight≥中 时给（轻档不给分，与底盘同一个门）。
        #   开关关 = 回旧行为（不门）；开了但无记录/轻档 ⇒ 本轮不传 mood。
        if last_mood and mood_state.enabled():
            _mv = mood_state.view(user_id, group_id)
            if not (_mv and str(_mv.get("weight") or "") in ("中", "重")):
                last_mood = None
        _sf_env = locals().get("_sf") or {}
        _cur_env = " ".join(str(_sf_env.get(k) or "") for k in ("位置", "正在做")).strip()
        mn_prefix = "" if _pure_narr else recall_prefix(cur_text, uid=user_id, group_id=group_id,
                                                        persona_dir=(persona or {}).get("dir"),
                                                        current_mood=last_mood, now=now,
                                                        current_env=_cur_env or None)
        if mn_prefix:
            notes.append(mn_prefix)
    except Exception:
        log.warning("[handle_batch] 静默异常（原 except: pass）", exc_info=True)
    # 穿越线记忆层（中权重）：sim 模式另一世界的同线对话，她记得但不当眼前
    if cross_recs and not _pure_narr:
        try:
            cross_dlg = to_dialogue(cross_recs, hpath, include_speaker=True, scrub_yo=True)
            if cross_dlg:
                cross_label = ("你俩在手机上说过的话" if mode == "sim_face"
                               else "你俩面对面时说过的话")
                # 2026-09-27：旧配角条目以【名字】开头 —— 优先按它署名，别把配角的长辈标成「他」。
                # 2026-12-21：配角机制已砍，这里只做**旧记录兼容**（老档案里还有 speaker 气泡），名字列表不再读配置。
                _legacy_speakers = ()   # 旧配角称呼已随实例外置（开源解耦 W4）：本列表仅兼容老档案，中性库无旧配角
                cross_lines = []
                for d in cross_dlg:
                    _c = str(d.get("content") or "")
                    _mm = re.match(r"^【([^】]{1,8})】", _c)
                    if _mm and _mm.group(1) in _legacy_speakers:
                        # 落盘消息自带【名字】前缀，剥掉再署名，避免【名字】重复署名
                        cross_lines.append(_mm.group(1) + "：" + _c[_mm.end():])
                    else:
                        cross_lines.append(("他：" if d.get("role") == "user" else "她：") + _c)
                _cross_tag = ("穿越线记忆" if str(_load_world().get("mode") or "two") == "two" else "另一条线记忆")
                notes.append("[%s·她记得的事，供她回忆；不是眼前正在发生的对话，勿当成对方当前的话｜「他：」只是标注谁在说话，跟他说话一律用「你」]\n【%s】\n%s"
                             % (_cross_tag, cross_label, "\n".join(cross_lines)))
        except Exception as e:
            log.warning(f"[穿越线记忆] 注入失败: {e}")
    # 前情提要层（低权重）：另一线旧对话，压缩注入（逐条带时间 + 更早概况；0=关闭）
    side_n = int(cfg.get("side_history_tail", 6) or 0)
    _side_cutoff = None
    _side_added = False
    if side_n > 0 and side_fname and not _pure_narr:
        try:
            # 多读一些（side_n*3）用于"更早概况"；展示只取尾部 side_n 条
            side_all = load_history_tail(user_id, None, hdir, side_n * 3, fname=side_fname)
            if side_all:
                show = side_all[-side_n:]
                earlier = side_all[:-side_n]
                _side_cutoff = _ts_to_dt(show[0].get("ts")) if show else None
                def _clip(s, n=40):
                    s = str(s or "").strip().replace("\n", " ")
                    return s if len(s) <= n else s[:n] + "…"
                # 2026-09-20 修复：原先误用对话格式的 role/content 键取值（load_history_tail 返回的是
                #   原始 jsonl 记录，键为 direction/message）→ 渲染成 6 行空壳"她："，白占 token。
                #   同时给每条加时间戳：此前逐条无时间信息，她容易把几天前的穿越线当成"刚发生"。
                def _stamp(d):
                    # 2026-12-05：注入侧只给相对日期，绝对日期不再拼（原 [%m-%d %H:%M]）
                    _dt = _ts_to_dt(d.get("ts"))
                    if not _dt:
                        return ""
                    _days = (local_now().date() - _dt.date()).days
                    if _days == 0:
                        _lab = "今天"
                    elif _days == 1:
                        _lab = "昨天"
                    elif _days == 2:
                        _lab = "前天"
                    elif _days > 2:
                        _lab = "%d 天前" % _days
                    else:
                        _lab = _dt.strftime("%m-%d")
                    return "[%s %s] " % (_lab, _dt.strftime("%H:%M"))
                def _who(d):
                    if d.get("speaker"):
                        return "%s：" % d.get("speaker")
                    return "他：" if d.get("direction") == "in" else "她："
                def _body(d):
                    _t = str(d.get("message") or "")
                    if d.get("speaker"):
                        # 落盘消息自带「【名字】」前缀，名字标签渲染后剥掉，避免重复
                        _t = re.sub(r"^【" + re.escape(str(d.get("speaker"))) + r"】", "", _t)
                    _t = _CQ_ANY_SEG_RE.sub("", _t)
                    if not d.get("speaker") and str(d.get("direction")) == "out":
                        # 历史断根（2026-12-07）：她自己的句首「哟 / 哦哟」不回放；配角台词不动。
                        _t = strip_yo_opener(_t)
                    return _clip(anchor_rel_time(_t, _ts_to_dt(d.get("ts"))))  # 2026-11-22 前情提要正文锚定：基准=该条 ts，钉 M/D 再截断（治「昨天傍晚」原样注入）
                lines = [_stamp(d) + _who(d) + _body(d) for d in show]
                # 标签带日期：她据此知道这些是哪天的事
                _dts = [x for x in (_ts_to_dt(d.get("ts")) for d in show) if x]
                side_day = ""
                if _dts:
                    _d0, _d1 = min(_dts), max(_dts)
                    side_day = ("（%s）" % _d0.strftime("%m-%d")) if _d0.date() == _d1.date() \
                               else ("（%s ~ %s）" % (_d0.strftime("%m-%d"), _d1.strftime("%m-%d")))
                side_label = (("他上次穿过来的时候%s，你俩说过的话" % side_day) if not sim_mode
                              else ("更早之前%s，你们在线上发消息说过的话" % side_day))
                head = ("[前情提要·更早的事，仅供她理解前后关系，勿当成眼前对话]\n"
                        "（下列对话是**过去**发生的，可能是几小时前也可能是几天前——不是刚刚，更不是此刻正在发生）\n"
                        "（其中「他：」只是标注谁在说话 —— 跟他说话一律用「你」）\n"
                        "【%s】\n" % side_label)
                if earlier:
                    # 概况句：更早的条数 + 时间跨度（ts 可解析时）
                    tss = [str(d.get("ts")) for d in earlier if d.get("ts")]
                    span = ""
                    if tss:
                        try:
                            _t0 = _ts_to_dt(tss[0]); _t1 = _ts_to_dt(tss[-1])
                            if _t0 and _t1:
                                _days = (_t1 - _t0).days
                                span = f"（跨度约 {max(_days, 0)} 天）" if _days else "（同日）"
                        except Exception:
                            log.warning("[handle_batch] 静默异常（原 except: pass）", exc_info=True)
                    head += f"（更早还有 {len(earlier)} 条{span}，不逐条展开）\n"
                notes.append(head + "\n".join(lines))
                _side_added = True
        except Exception as e:
            log.warning(f"[前情提要] 注入失败: {e}")
    # 跨线近期事件摘要（中权重，只在切换线路时触发）：前情提要只覆盖最近 20 条，
    # 更早但仍属于近 12 小时的具体事件由记忆网络按 source 时刻补上；日常流水归「最近几天」。
    try:
        _cl = [] if _pure_narr else crossline_recent_note(
            cfg, user_id, group_id, (persona or {}).get("dir"), mode, prev_mode,
            _side_cutoff, now, with_header=not _side_added, exclude_text=mn_prefix)
        if _cl:
            if _side_added and notes:
                notes[-1] += "\n" + _cl[0]
            else:
                notes.append(_cl[0])
    except Exception as e:
        log.warning(f"[跨线近期事件] 注入失败: {e}")
    _notes_head = ("\n\n".join(notes) + "\n\n---\n对方发来的消息：\n") if notes else ""
    if voice_gate_cfg(cfg)["enabled"]:
        _voice_hint = WANT_VOICE_HINT   # 语音开时才注入「想听声音」字段提示
        # 2026-10-18：情绪基调不再让主模型顺带输出（省 60 token/轮），改由闸门放行后 judge_emotion() 独立判。
    else:
        _voice_hint = ""
    # 2026-11-29：两闸并列——情绪（他说不好受）/ 方言（他这句有方言词）。（说教刹车 2026-12-24 已退役）
    #   都走"命中才注入、常态零 token"，且都贴在 user 末尾（贴近生成位置才能压过 system 中部）。
    _th_tone = tone_hint_for(raw_cur)
    _th_dia = dialect_hint_for(raw_cur)
    _th = _th_tone + _th_dia
    if _th:
        log.info("[怎么接/方言] 命中注入 %d 字符（情绪 %d / 方言 %d）"
                 % (len(_th), len(_th_tone), len(_th_dia)))
    # ---- 2026-12-26 看图附加提示（一律放硬要求之前；硬要求永远最末）----
    _vision_hint = ""
    _recent_img = None
    if _send_imgs:
        _only_sticker = all(x.get("sticker") for x in _send_imgs)
        _vision_hint = PHOTO_STICKER_HINT if _only_sticker else PHOTO_HINT
        if _img_meta.get("skipped_limit"):
            _vision_hint += "\n（另外还有 %d 张照片这轮先没看。）" % int(_img_meta.get("skipped_limit") or 0)
        if _img_meta.get("skipped_daily"):
            _vision_hint += "\n（今天看照片的次数到上限了，剩下 %d 张先没看。）" % int(_img_meta.get("skipped_daily") or 0)
    elif _vision_on:
        try:
            _recent_img = vision_mod.find_recent_image(hist_recs, now, cfg)
        except Exception:
            _recent_img = None
        if _recent_img:
            _vision_hint = PHOTO_CAN_LOOK_HINT
    _tail_text = _voice_hint + _th + _vision_hint + JSON_HARD_HINT   # 格式硬要求放最末（紧邻生成位置）
    cur_text = _notes_head + cur_text + _tail_text
    messages = [{"role": "system", "content": persona_system}]
    messages.extend(dialogue)
    if _send_imgs:
        # 多模态（2026-12-26）：文字在前、图紧随（多图按消息到达顺序交替）；注记/收尾文字各占一块
        _blocks = []
        if _notes_head:
            _blocks.append({"type": "text", "text": _notes_head})
        for _part in _batch_parts:
            if _part["text"]:
                _blocks.append({"type": "text", "text": _part["text"]})
            for _im in _part["images"]:
                _blocks.append({"type": "image_url", "image_url": {"url": _im["data_url"]}})
        _blocks.append({"type": "text", "text": _tail_text})
        messages.append({"role": "user", "content": _blocks})
    else:
        messages.append({"role": "user", "content": cur_text})

    log.info(f"[想] {user_id} 消息「{raw_cur[:40]}」 历史{len(dialogue)}轮 图{len(_send_imgs)}张 调 {provider.get('name')}/{provider.get('model') or 'auto'}")
    t0 = time.time()
    # T14：首次调用的真实请求次数记入 used_attempts，供 T13 打回重试按剩余额度决策
    _api_used = []
    # 2026-12-26 看图：带图轮超时放宽（原图实测约 28s，默认首档 25s 必超时重试＝白烧双倍图 token + 双倍等待）
    _vision_timeouts = (120, 180, 240) if _send_imgs else None
    _capi_kw = {"attempts_out": _api_used}
    if _vision_timeouts is not None:
        _capi_kw["timeouts"] = _vision_timeouts     # 仅带图轮传（兼容旧测试桩 call_api 无此形参）
    raw = call_api(provider, messages, provider.get("temperature", 0.9),
                   provider.get("max_tokens", 600), **_capi_kw)
    dt = time.time() - t0
    # T13：解析 + 形态硬错打回重试（限 1 次，受 T14 合计封顶约束）+ 降级链
    brain = resolve_brain_reply(
        raw, provider=provider, messages=messages,
        temperature=provider.get("temperature", 0.9),
        max_tokens=provider.get("max_tokens", 600),
        used_attempts=(_api_used[0] if _api_used else 0), timeouts=_vision_timeouts)
    log.info(f"[API] {dt:.1f}s 返回: {raw[:80]}")

    # ---- 2026-12-26 看图收尾：saw 摘要回写 + 重看（look）----
    _saw_first = str(brain.get("saw") or "").strip()[:300] if brain.get("saw") is not None else ""
    if _vision_on and not _send_imgs and brain.get("look"):
        try:
            _rw = _recent_img or vision_mod.find_recent_image(hist_recs, now, cfg)
            if _rw and vision_mod.can_rewatch(_rw["hash"], cfg):
                _rw_url = vision_mod.image_data_url(_rw["abs"], _vcfg["max_file_mb"])
                if _rw_url:
                    # 同一轮重发一次、把重看的图贴在末尾（文字+图），产出替换为最终回复
                    _m2 = [dict(m) for m in messages]
                    _last = dict(_m2[-1])
                    _last_txt = _last.get("content") if isinstance(_last.get("content"), str) else ""
                    _last["content"] = [
                        {"type": "text", "text": _last_txt + "\n\n" + PHOTO_REWATCH_HINT},
                        {"type": "image_url", "image_url": {"url": _rw_url}},
                    ]
                    _m2[-1] = _last
                    _rw_used = []
                    _rw_raw = call_api(provider, _m2, provider.get("temperature", 0.9),
                                       provider.get("max_tokens", 600),
                                       attempts_out=_rw_used, timeouts=(120, 180, 240))
                    _rw_brain = resolve_brain_reply(
                        _rw_raw, provider=provider, messages=_m2,
                        temperature=provider.get("temperature", 0.9),
                        max_tokens=provider.get("max_tokens", 600),
                        used_attempts=(_rw_used[0] if _rw_used else 0), timeouts=(120, 180, 240))
                    if _rw_brain.get("replies") or _rw_brain.get("reply"):
                        brain = _rw_brain
                        vision_mod.note_rewatch(_rw["hash"], cfg)
                        log.info("[看图] 重看一次 %s（窗口内第 %d 次）",
                                 Path(_rw["path"]).name, vision_mod.rewatch_count(_rw["hash"], cfg))
                    else:
                        log.warning("[看图] 重看请求返回无台词 → 沿用原回复")
                else:
                    log.warning("[看图] 重看失败：图片读不出来（沿用原回复）")
            else:
                log.info("[看图] look 被忽略：没有可重看的图（超时/次数用尽/文件不在）")
        except Exception as _rwe:
            log.warning("[看图] 重看异常（忽略，用原回复）: %r", _rwe)

    if _send_imgs:
        try:
            _first_img_seq = None
            for _m in messages_in:
                if isinstance(_m, dict) and _m.get("images") and _m.get("seq"):
                    _first_img_seq = str(_m.get("seq"))
                    break
            if _first_img_seq and _saw_first:
                _nhit = patch_history_records(hpath, {_first_img_seq: {"saw": _saw_first}})
                log.info("[看图] saw 回写历史 %d 条（seq=%s，%d 字）", _nhit, _first_img_seq, len(_saw_first))
            elif _first_img_seq:
                log.info("[看图] 本轮无 saw 字段（历史只显示「（他发来一张照片）」）")
        except Exception as _swe:
            log.warning("[看图] saw 回写异常（不影响本轮）: %r", _swe)

    # 2026-12-04：raw 里**写了** state、但解析/抢救没拿到 ⇒ 记一次 miss。
    #   连续 miss 会让下一轮的状态帧从「权威」降级为「可能已过期」（见 state_frame_note）。
    #   ⚠️ 只在"原文确实写了 state"时记 —— 本轮没改状态、模型本来就不带 state，是正常态，不算 miss。
    if not isinstance(brain.get("state"), dict) and \
            re.search(r'"(?:state|状态|状态帧)"\s*[:：]', str(raw or "")):
        try:
            _miss = mark_state_miss(user_id, group_id)
            log.warning(f"[状态帧] 本轮 raw 有 state 但没解析出来 ⇒ parse_miss={_miss}"
                        f"（连续≥2 会让帧降级为「可能已过期」）")
        except Exception as _e:
            log.warning(f"[状态帧] miss 记账异常（忽略）: {_e}")

    # 组装 bridge 响应
    payload = {"user_id": user_id, "seqs": seqs}
    if group_id:
        payload["group_id"] = group_id
        payload["message_type"] = "group"
    else:
        payload["message_type"] = "private"
    for k in ("reply", "replies", "delay_seconds", "interval_seconds"):
        if k in brain:
            payload[k] = brain[k]
    # 审核（阶段一 只记）：清洗前原文快照，供 T2 计数；mode=off 时零影响（不取快照）
    _audit_on = (_audit_mode(cfg) != "off")
    _audit_raw = list(payload.get("replies") or []) if _audit_on else []
    _audit_raw_single = (payload.get("reply") or "") if _audit_on else ""
    # 表情白名单清洗：剥掉模型乱编/越权的 CQ 段（非白名单 face / 其他类型）
    if isinstance(payload.get("replies"), list):
        payload["replies"] = [_clean_outbound_text(str(x)) for x in payload["replies"] if str(x).strip()]
        payload["replies"] = [x for x in payload["replies"] if x]  # 剥空的条目丢弃
        # 括号舞台说明清洗(QQ 打字线禁括号)
        payload["replies"] = [strip_stage_parens(x, mode) for x in payload["replies"]]
        payload["replies"] = [x for x in payload["replies"] if x]
        # 面对面：并成一段（当面说话不该是"发了几条消息"）
        payload["replies"] = merge_face_replies(payload["replies"], mode)
        payload["replies"] = _dedupe_batch_replies(payload["replies"])   # 2026-09-30 批内自去重
        if not payload["replies"]:
            payload.pop("replies", None)
    if "reply" in payload:
        payload["reply"] = _clean_outbound_text(str(payload["reply"]))
        payload["reply"] = strip_stage_parens(payload["reply"], mode)
        if not payload["reply"]:
            payload.pop("reply", None)  # 整条被剥空（如只有乱编表情/纯括号动作）→ 本轮不发
    # 阶段二 T6：出口链统一就地归一（意念块括号 → 【】）；T7/T8 剥发图声称已于 2026-11-06 撤销
    #   仍在 tts_synthesize / 审核之前；对未命中文本恒等，不破坏既有"零影响"。
    if isinstance(payload.get("replies"), list):
        payload["replies"] = [normalize_reply_text(x) for x in payload["replies"]]
        payload["replies"] = [x for x in payload["replies"] if x]
        if not payload["replies"]:
            payload.pop("replies", None)
    if "reply" in payload:
        payload["reply"] = normalize_reply_text(payload["reply"])
        if not payload["reply"]:
            payload.pop("reply", None)

    # 出口硬闸（2026-12-07）：句首「哟 / 哦哟」不留 —— 历史侧已断根，出口再兜一层，
    #   防止新回复把词又写回历史（只削句首，句中/引号/图片块/配角台词不动）。
    _yo_hits = 0
    if isinstance(payload.get("replies"), list):
        _yo_out = []
        for _x in payload["replies"]:
            _y = strip_yo_opener(_x)
            if _y != _x:
                _yo_hits += 1
            if _y.strip():
                _yo_out.append(_y)
        payload["replies"] = _yo_out
        if not payload["replies"]:
            payload.pop("replies", None)
    if "reply" in payload:
        _y = strip_yo_opener(payload["reply"])
        if _y != payload["reply"]:
            _yo_hits += 1
        payload["reply"] = _y
        if not payload["reply"].strip():
            payload.pop("reply", None)
    if _yo_hits:
        log.info(f"[出口] 去「哟」开头 {_yo_hits} 处")

    # 2026-12-06 记忆质量出口硬闸：块头标了“位置:未知”的物件，模型不许编存放地。
    # 只在该物件确实出现在回复里时改一句；已知位置/没提该物件的回复不动。
    if mn_prefix:
        if isinstance(payload.get("replies"), list):
            payload["replies"] = [sanitize_unknown_location(mn_prefix, x)
                                  for x in payload["replies"]]
        if payload.get("reply"):
            payload["reply"] = sanitize_unknown_location(mn_prefix, payload["reply"])
    # 审核（阶段一 只判定 + 只记；零行为影响）：在语音闸门/写响应文件之前跑完。
    if _audit_on:
        try:
            # 方案 E：补 uid/group + 三元组的另两维（weight/scope）——FROZEN 要用
            _a_scope, _a_weight = mood_meta(payload)
            audit_reply(payload, mode, {
                "cfg": cfg,
                "raw_replies": _audit_raw,
                "raw_single": _audit_raw_single,
                "folded": _folded,
                "materials": notes,
                "current_mood": brain.get("current_mood"),
                "uid": user_id,
                "group_id": group_id,
                "mood_weight": _a_weight,
                "mood_scope": _a_scope,
            })
        except Exception as _ae:
            log.warning(f"[审核] 异常（不影响本轮）: {_ae}")
    # 2026-09-27：删掉「（大脑空回复）」兜底 —— 无 reply/replies 时 bridge/手机端会静默跳过，
    #   不再把系统文本发进聊天（见 桌面预览\空回复兜底-修正-交办单.md）

    # ===== 语音闸门（阶段4 · T2/T3/T4 · 4a：只落日志不真发）=====
    # 决策点：生成完 replies 之后、写 .reply_response.json 之前；事件级二分（一次话轮全语音或全文字）
    _voice_decision = None
    try:
        _out_texts_now = payload.get("replies") or ([payload.get("reply")] if payload.get("reply") else [])
        _vcfg = voice_gate_cfg(cfg)
        if _vcfg["enabled"] and _out_texts_now:
            _allow, _reason, _p = voice_gate_decide(cfg, user_id, group_id, want_voice=bool(brain.get("want_voice")), world=mode)
            _voice_decision = (_allow, _reason, _p)
            if not _allow:
                log.info(f"[语音闸门] 本轮语音闸门=拦下({_reason}) P={_p:.3f} world={getattr(voice_gate_decide, '_world', '?')} w={getattr(voice_gate_decide, '_w', '?')} → 照常文字")
            else:
                # T3+T4：剥台词 → 送合成（4a 只试合成并落日志，不替换 payload）
                _join = "\n".join(str(t) for t in _out_texts_now)
                # 情绪基调（2026-10-18 改版）：放行之后独立判一次；关闭/失败回落配置的 fallback_anchor，⛔ 绝不因此丢语音
                _emo = judge_emotion(cfg, aux_provider, raw_cur, _join) or emotion_fallback_anchor(cfg)
                log.info(f"[语音闸门] 本轮语音闸门=放行({_reason}) P={_p:.3f} world={getattr(voice_gate_decide, '_world', '?')} w={getattr(voice_gate_decide, '_w', '?')} emotion={_emo}")
                _tts_text = prepare_tts_text(_join, mode)
                if _tts_text:
                    _mk = Path(cfg["bridge_dir"]) / ".voice_synth"
                    try:
                        _mk.write_text(local_now().isoformat(timespec="seconds"), encoding="utf-8")
                        _ok, _wav, _info = tts_synthesize(cfg, _tts_text, anchor=_emo)
                    finally:
                        try: _mk.unlink()
                        except Exception: log.warning("[handle_batch] 静默异常（原 except: pass）", exc_info=True)
                    if _ok:
                        log.info(f"[语音闸门] TTS 合成成功 wav={_wav} duration={(_info or {}).get('duration')} rtf={(_info or {}).get('rtf')} 文本「{_tts_text[:30]}」")
                        payload["audio"] = _wav   # T4 实装(2026-10-11)：塞进响应文件，前端读它渲染语音
                    else:
                        log.info(f"[语音闸门] TTS 不可用，退回纯文字（不失败）: {_info}")
                else:
                    log.info("[语音闸门] 剥台词后为空，退回纯文字")
        else:
            log.info(f"[语音闸门] 本轮语音闸门=拦下(disabled/无内容) → 照常文字")
    except Exception as _ve:
        log.warning(f"[语音闸门] 判定异常（不影响本轮）: {_ve}")

    resp_file = Path(cfg["bridge_dir"]) / ".reply_response.json"
    write_response_file(resp_file, payload)
    log.info(f"[发] 已覆写响应文件 {len(json.dumps(payload, ensure_ascii=False))} 字节")

    # E1 consumed 回流（2026-11-10 记忆优化批次1）：本轮真正发出去的话，用上了刚注入的哪几条记忆。
    #   纯观测——只往 network_trace 追加一行 kind="used"，不改分数、不改发送、异常吞掉。
    if recall_consumed is not None:
        try:
            recall_consumed(list(payload.get("replies") or []), uid=user_id, group_id=group_id,
                            persona_dir=(persona or {}).get("dir"))
        except Exception as e:
            log.warning(f"[consumed] 回写失败（不影响本轮）: {e}")

    # 状态帧同步: 模型回复中带的 state 字段 → 更新权威状态(按联系人隔离)
    if isinstance(brain.get("state"), dict) and brain["state"]:
        try:
            apply_state_update(load_state_frame(user_id, group_id), brain["state"], user_id, group_id)
            log.info(f"[状态帧] 已更新: {json.dumps(brain['state'], ensure_ascii=False)[:120]}")
        except Exception as e:
            log.warning(f"[状态帧] 更新失败: {e}")

    # 记忆模块: 归档同步执行, 总结已异步化(worker 线程), 不阻塞回复
    out_texts = payload.get("replies") or ([payload.get("reply")] if payload.get("reply") else [])
    out_texts = [str(t) for t in out_texts if str(t).strip()]
    # 链条事件⑦（2026-10-23）：她真的说出口之后才回填 last_mentioned（_damp 衰减的唯一入口）。
    #   位置：out_texts 已定稿（清洗/去重/规范化之后）、且在任何耗时动作之前。
    #   失败只告警，绝不影响她这一轮。
    try:
        _ce_mentioned = mark_mentioned(out_texts)
        if _ce_mentioned:
            log.info("[链条事件] 本轮她提及：%s", _ce_mentioned)
    except Exception:
        log.warning("[链条事件] mark_mentioned 失败（不影响回复）", exc_info=True)
    if memory:
        try:
            memorable = brain.get("memorable") is True
            # 2026-12-07：给沉淀判据（xlib/importance）补两格信号 —— 状态帧变更 / 情绪档。
            #   这两个值本轮解析结果里本来就有，不必再让模型多吐一个字段。
            #   注意用**原始字段**而非 mood_meta 的降级值：缺字段时 mood_meta 会给"中"，
            #   那会把"没判情绪"误当成"情绪中档"，直接把阈值冲垮。
            _sf_chg = isinstance(brain.get("state"), dict) and bool(brain["state"])
            _mood_present = bool(brain.get("current_mood"))
            _mood_w = str(brain.get("mood_weight") or "").strip()
            # 2026-12-26 看图：纯图入站没有 message，记忆沉淀会当空条 —— 用 saw 摘要补一句文本底稿
            _feed_msgs = []
            for _m in messages_in:
                _cm = dict(_m) if isinstance(_m, dict) else _m
                if isinstance(_cm, dict) and _cm.get("images") and not str(_cm.get("message") or "").strip():
                    _cm["message"] = ("（他发来一张照片：%s）" % _saw_first) if _saw_first else "（他发来一张照片）"
                _feed_msgs.append(_cm)
            memory.feed(user_id, _feed_msgs, out_texts, memorable=memorable,
                        state_changed=_sf_chg, mood_present=_mood_present, mood_weight=_mood_w)
        except Exception as e:
            log.warning(f"[记忆] feed 异常: {e}")
    # 情绪共振：保存本轮 LLM 推断的 current_mood，供下轮 recall_prefix 加分用
    try:
        mood_key = (str(user_id), str(group_id or ""))
        # T9（插入点=apply_state_update 状态校验旁）：current_mood 越界(表外词) → 整字段丢弃、不落库
        # T9（方案 E）：逐项过滤 —— 表外词只丢自己，表内词不再被连坐；丢掉的写日志。
        _mood_ok, _mood_dropped = sanitize_mood_list_ex(brain.get("current_mood"))
        if _mood_dropped:
            log.info("[T9] drop=mood %s keep=%s", "、".join(_mood_dropped),
                     "、".join(_mood_ok) if _mood_ok else "(空)")
        # 2026-10-24 情绪机制一期：判定后推一次状态机（无 mood 也推 —— 第 1 步时间推进、第 2 步只衰减）。
        #   越界/缺字段由 mood_meta 降级（scope→他、weight→中），不抛错。
        #   每轮 diag 一行在 mood_state 内部落（[mm] 判定/旧值/新值/档/hold）。
        _m_scope, _m_weight = mood_meta(brain)
        mood_state.update(user_id, group_id, _mood_ok, scope=_m_scope, weight=_m_weight)
        if _mood_ok:
            _last_mood[mood_key] = _mood_ok
        else:
            _last_mood.pop(mood_key, None)  # 本轮无 mood / 越界(T9) → 清空，避免旧情绪持续影响
    except Exception as e:
        log.warning(f"[情绪] 状态机异常（不影响本轮）: {e}")
    # 2026-12-21：配角收尾整块（_run_side_character）已砍。
    return out_texts


# ============================================================
# 主动消息心跳：用户久未说话时，分身按条件主动开启话题（可配置开关）
# 2026-09-20：新增启动冷却（_BOOT_TS）——brain 随窗口启停，若不做冷却，
#   "一打开软件"就会因 idle 早已满足而立刻弹出主动消息，看起来像定时脚本。
_BOOT_TS = time.time()
# 机制：brain 本地定时判断（空闲时不调 API），条件满足才调一次 API
#       生成内容，写 .send_request.json，由 bridge 的 poll_send_requests 主动发送
# ============================================================


# ============================================================
# 优雅退出（2026-10-05 定稿）
#   语义：所有前端（模拟窗口 / 手机端 / QQ 链）都关闭了 ⇒ brain 不再空转，
#         退出前把内存缓冲补一次沉淀，再落盘。
#   为什么不是"窗口一关就杀"：
#     ① brain 内存里攥着 today_buf（未沉淀的对话），硬杀会漏掉记忆提炼；
#     ② 前端有三个共用一个 brain，关一个不代表都关了（会被误杀）。
#   为什么安全：watchdog v4(2026-09-26) 已不再守护 api_brain，自己退不会被拉回。
#   为什么不会自杀：启动后没见过任何前端 ⇒ 永不判死（见 _seen_frontend 闩锁）。
# ============================================================
IDLE_EXIT_ENABLED = True
IDLE_EXIT_CHECK_SEC = 30     # 每 30 秒检查一次前端
IDLE_EXIT_GRACE_SEC = 45     # 连续缺席这么久才退（容忍窗口重启的几秒间隙）
# 2026-10-06：关窗全下线（模式 A）——窗口关闭时写这个文件，brain 立刻优雅退出。
_STOP_REQUEST = Path(__file__).resolve().parent / ".stop_request"
FRONTEND_PORTS = {"手机端": int(os.environ.get("AC_MOBILE_PORT") or 19078),
                  "QQ链(NapCat)": 3002}


def _port_open(port: int, host: str = "127.0.0.1", timeout: float = 0.4) -> bool:
    """本地端口能不能连上（前端存活判据；异常一律当"不在"）。"""
    import socket
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except Exception:
        return False


def frontend_status(cfg) -> dict:
    """前端在场表：窗口（presence 心跳）/ 手机端（19078）/ QQ 链（NapCat 3002）。"""
    st = {}
    try:
        st["窗口"] = _presence_alive(cfg, local_now())
    except Exception:
        st["窗口"] = False
    for _name, _port in FRONTEND_PORTS.items():
        try:
            st[_name] = _port_open(_port)
        except Exception:
            st[_name] = False
    return st


def _shutdown_graceful(memory, cfg, provider, reason=""):
    """退出前收尾：缓冲非空 → 补一次沉淀；存状态；在状态文件里标停止时间。"""
    try:
        if memory is not None and getattr(memory, "today_buf", None):
            log.info(f"[退出] 退出前补一次沉淀（缓冲 {len(memory.today_buf)} 行）")
            memory._do_summarize("full", None)
    except Exception as e:
        log.warning(f"[退出] 补沉淀失败: {e}")
    try:
        if memory is not None:
            memory._save_state()
    except Exception as e:
        log.warning(f"[退出] 存状态失败: {e}")
    try:
        _write_brain_status(cfg, provider, {
            "stopped_at": local_now().isoformat(timespec="seconds"),
            "stopped_reason": reason or "graceful"},
            aux_provider=getattr(memory, "provider", None))
    except Exception:
        log.warning("[_shutdown_graceful] 静默异常（原 except: pass）", exc_info=True)


# 簇连接用的通用片段停用表（零分词：避免'一起/我们/那天'这类把不相干条目误连成一簇；
# 宁可不聚也不误聚——漏聚顶多冷却弱一点，误聚会把不相干的事也封掉十几小时）。
# ── 事件簇片段停用（v2，按真实记忆语料标定；随沉淀持续维护）─────────────
# 纯词频挡不住"反复出现的人名/地名/关系词"：跨多个不同事件的高频专名，
# 一旦拿来连簇会把全年不相干的记忆并成一大簇（实测 13 条误聚）。这些通用实体不算事件名。
# 簇片段含这些高频虚字/代字/动助字时不参与连簇（事件专名几乎不含；挡偶合碎片）


# ===== 2026-09-24 主动消息三道闸门辅助（离场抑制/无回应预算/内容去重；纯本地，不调模型）=====


def _send_via_note(uid, nick, hist_recs, cfg, provider, persona_system, pc, now, note, log_tag="[主动]", recent_norm=None, sim_th=None):
    """给定场景注记 note，调 API 生成回复并写 .send_request.json。成功返回回复列表。
    久别主动与对话内续话共用此发送内核，差异只在注记内容。"""
    if not note:
        return False
    # P0-C（2026-10-14 时间线变量替换）：主动线 ＋ 对话内续话每轮填时间占位符。
    #   ⛔ 别放进 maybe_proactive / _proactive_send —— 续话那条不经它们（直连本函数）。
    persona_system = subst_time_placeholders(persona_system, now=now)
    # P0-C-1④（2026-10-13 历史注入时间分层）：主动线无 notes 机制 ⇒ 把同一受控块拼进去
    #   ⛔ 必须调同一个 build_midmem_note（不许复制逻辑）；异常兜底为空串。
    # A4（2026-11-13）：原实现不传 her_text ⇒ 跟进降权在主动线完全不生效，她刚说过的事
    #   还会被当成"未完结"再提一次。这里按与回复线同一口径取窗内她的近 8 条。
    try:
        _her_lines = []
        for _r in (hist_recs or []):
            if str(_r.get("direction")) != "out" or _r.get("speaker"):
                continue
            _t = str(_r.get("message") or "").strip()
            if not _t:
                continue
            # 历史断根（2026-12-07）：主动线回看她的近几句时，也不带句首「哟 / 哦哟」。
            _t = strip_yo_opener(_t)
            if not _t:
                continue
            _her_lines.append(_t)
        _mm_note = build_midmem_note(cfg, uid, her_text="\n".join(_her_lines[-8:]),
                                     recent_only=True)   # 主动线只拿「今天/昨天」两层，前天及更早不提
    except Exception:
        _mm_note = ""
    # A1 配套（2026-11-13）：主动线同样把窗外兜底记录摘出来单列，别混进眼前 dialogue。
    _win_recs = _history_window(hist_recs, int(cfg.get("history_window_h", 0) or 0),
                               int(cfg.get("main_min_keep", 6) or 0))
    _dlg_recs, _past_recs = split_window_recs(_win_recs)
    try:
        _past_note = fmt_past_chat(_past_recs, scrub_yo=True)
        if _past_note:
            _mm_note = (_mm_note + "\n\n" if _mm_note else "") + _past_note
    except Exception:
        log.warning("[主动] 上次聊天块构造失败（已跳过）", exc_info=True)
    system_content = ((_mm_note + "\n\n") if _mm_note else "") + note + "\n\n" + persona_system
    hpath = Path(cfg["history_dir"]) / f"{uid}.jsonl"
    # P0-A 注入点②（主动线）：主线历史同样加时间闸；hist_recs 是传入参数，本身不动。
    # A4（2026-11-13）：补 stamp_min —— 主动线原来整段历史无时刻，久别后她分不清
    #   "两分钟前刚说" 与 "昨天半夜说的"，容易把旧话题当刚才的续聊。
    dialogue = to_dialogue(_dlg_recs, hpath, stamp_min=DIALOG_STAMP_MIN, scrub_yo=True)
    _folded = fold_own_repeats(dialogue)
    if _folded:
        log.info(f"[去重] 读侧折叠她自己的重复短句 {_folded} 处")
    messages = [{"role": "system", "content": system_content}]
    messages.extend(dialogue)
    messages.append({"role": "user",
                     "content": f"（{nick} 还没发消息，你现在主动给 ta 发一条。按上面的场景与要求开口，直接输出要发的话。）" + JSON_HARD_HINT})
    log.info(f"{log_tag} {uid} 上下文 {len(dialogue)} 轮，调用 {provider.get('name')}/{provider.get('model') or 'auto'}")
    t0 = time.time()
    # T14：首次调用真实次数入账；T13：形态硬错打回限 1 次（同一封顶）
    _api_used = []
    raw = call_api(provider, messages, provider.get("temperature", 0.9),
                   provider.get("max_tokens", 400), attempts_out=_api_used)
    log.info(f"{log_tag}[API] {time.time()-t0:.1f}s 返回: {raw[:80]}")
    brain = resolve_brain_reply(
        raw, provider=provider, messages=messages,
        temperature=provider.get("temperature", 0.9),
        max_tokens=provider.get("max_tokens", 400),
        used_attempts=(_api_used[0] if _api_used else 0))
    # 审核（阶段一 只记 · 主动线）：清洗前原文快照，供 T2 计数；mode=off 时零影响
    _audit_on = (_audit_mode(cfg) != "off")
    _audit_raw = list(brain.get("replies") or []) if _audit_on else []
    _audit_raw_single = (brain.get("reply") or "") if _audit_on else ""
    replies = [_clean_outbound_text(str(x)) for x in (brain.get("replies") or []) if str(x).strip()]
    if not replies and brain.get("reply"):
        replies = [_clean_outbound_text(str(brain["reply"]).strip())]
    # 括号舞台说明清洗 + 面对面合并（与 handle_batch 同一条规则；mode 只读一次）
    _mode = read_ui_mode(cfg)
    replies = [strip_stage_parens(x, _mode) for x in replies]
    replies = [x for x in replies if x][: int(pc["max_replies"])]
    replies = merge_face_replies(replies, _mode)
    # 审核（阶段一 只判定 + 只记 · 主动线；零行为影响）：在语音闸门/写文件之前
    if _audit_on:
        try:
            audit_reply({"replies": replies}, _mode, {
                "cfg": cfg,
                "raw_replies": _audit_raw,
                "raw_single": _audit_raw_single,
                "folded": _folded,
                "materials": [_mm_note, note],
                "current_mood": brain.get("current_mood"),
            })
        except Exception as _ae:
            log.warning(f"[审核] 异常（不影响本轮）: {_ae}")
    if not replies:
        log.warning(f"{log_tag} 生成内容为空，放弃发送")
        return False

    # —— 闸门3 内容去重（2026-09-24）：与最近已发比对，撞车条丢弃；全撞则本轮不发送（不计数/不发空炮）——
    if recent_norm is not None:
        _sim = float(sim_th if sim_th is not None else pc.get("dedup_similarity", 0.82))
        _kept, _seen = [], set()
        for _r in replies:
            _n = _pro_norm(_r)
            if _n and (_n in _seen or _pro_is_dup(_n, recent_norm, _sim)):
                log.info(f"{log_tag} 去重命中，丢弃重复条: {_r[:30]}")
                continue
            _seen.add(_n)
            _kept.append(_r)
        replies = _kept
        if not replies:
            log.info(f"{log_tag} 本批与近期主动消息重复，已全部去重，本轮不发送（不计数/不发空炮）")
            return False

    # 状态帧同步: 消息里模型带的 state 字段同样回写权威状态(按联系人隔离)
    if isinstance(brain.get("state"), dict) and brain["state"]:
        try:
            apply_state_update(load_state_frame(uid), brain["state"], uid)
            log.info(f"[状态帧] 同步: {json.dumps(brain['state'], ensure_ascii=False)[:120]}")
        except Exception as e:
            log.warning(f"[状态帧] 更新失败: {e}")
    payload = {
        "user_id": int(uid),
        "replies": replies,
        "delay_seconds": max(0, min(int(brain.get("delay_seconds") or 0), 30)),
        "interval_seconds": max(1, min(int(brain.get("interval_seconds") or 0), 10)),
    }
    send_file = Path(cfg["bridge_dir"]) / ".send_request.json"
    # ===== 语音闸门（阶段4 · T2 · 4a：只落日志不真发）=====
    try:
        _vcfg = voice_gate_cfg(cfg)
        if _vcfg["enabled"] and replies:
            _allow, _reason, _p = voice_gate_decide(cfg, uid, None, world=_mode)
            if not _allow:
                log.info(f"[语音闸门]{log_tag} 本轮语音闸门=拦下({_reason}) P={_p:.3f} world={getattr(voice_gate_decide, '_world', '?')} w={getattr(voice_gate_decide, '_w', '?')} → 照常文字")
            else:
                log.info(f"[语音闸门]{log_tag} 本轮语音闸门=放行({_reason}) P={_p:.3f} world={getattr(voice_gate_decide, '_world', '?')} w={getattr(voice_gate_decide, '_w', '?')}")
                _tts_text = prepare_tts_text("\n".join(str(t) for t in replies), _mode)
                if _tts_text:
                    _ok, _wav, _info = tts_synthesize(cfg, _tts_text)
                    log.info(f"[语音闸门]{log_tag} " + (f"TTS 合成成功 wav={_wav}" if _ok
                             else f"TTS 不可用，退回纯文字（不失败）: {_info}"))
        else:
            log.info(f"[语音闸门]{log_tag} 本轮语音闸门=拦下(disabled/无内容) → 照常文字")
    except Exception as _ve:
        log.warning(f"[语音闸门]{log_tag} 判定异常（不影响本轮）: {_ve}")

    # 2026-09-29 续话防积压守卫：队列里已有未消费请求 → 本次不发（丢新的保旧的）。
    #   旧条已生成好且在等投递，tmp.replace 会把旧条顶掉 ⇒ 白烧一次 API 且她少说一句。
    #   （久别主动的防积压在调用方生成前已查，这里是续话通道的兜底，双保险无害）
    if send_file.exists():
        log.info(f"{log_tag} 队列已有未消费请求（.send_request.json），本次续话不发，保留旧条")
        return False
    tmp = send_file.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    tmp.replace(send_file)
    log.info(f"{log_tag} 已写 .send_request.json → {uid} {len(replies)} 条")
    return replies


def _proactive_send(uid, nick, hist_recs, cfg, provider, persona_system, pc, now,
                    recent_raw=(), recent_norm=None, hook_used=(), hook_pick=None):
    """久别主动：调 API 生成主动消息并写 .send_request.json；成功返回回复列表"""
    persona_system = _pro_filter_persona_for_proactive(persona_system)   # f(2026-10-01)：主动线只用这两天的素材
    note = _proactive_note(uid, nick, hist_recs, pc, now, cfg, recent_raw=recent_raw,
                           hook_used=hook_used, hook_pick=hook_pick)
    return _send_via_note(uid, nick, hist_recs, cfg, provider, persona_system, pc, now, note, "[主动]",
                          recent_norm=recent_norm, sim_th=pc.get("dedup_similarity", 0.82))


def maybe_proactive(cfg, provider, persona_system, contacts_nick, memory=None):
    """主动心跳入口：被 main 空闲循环定时调用；满足条件才触发一次"""
    pc = _proactive_cfg(cfg)
    if not pc["enabled"] or not pc["targets"]:
        return
    # 穿越模式（sim_face/sim_phone）：禁主动消息，防止模拟线的话真发 QQ
    mode = read_ui_mode(cfg)
    if mode in ("sim_face", "sim_phone"):
        log.info(f"[主动] 穿越模式（{mode}）下跳过主动消息")
        return
    now = local_now()
    # 在场闸门（2026-10-02）：窗口活着才在线陪伴。放在两条路径分岔之前 ——
    # 久别主动与续话一起被管住；窗口关着时零生成、零 API、零积压。
    if not _presence_alive(cfg, now):
        return
    # 启动冷却（2026-09-20）：刚起来的头 N 分钟完全不主动（连概率都不算）。
    if (time.time() - _BOOT_TS) < pc["boot_cooldown_minutes"] * 60:
        return
    if not _in_pro_window(now, pc):
        return
    send_file = Path(cfg["bridge_dir"]) / ".send_request.json"
    if send_file.exists():
        # 上一条主动消息尚未被 bridge 消费（发送中/失败重试），跳过，避免积压
        return
    state = _load_pro_state(pc["state_file"])
    today = now.strftime("%Y-%m-%d")
    changed = False
    for uid in pc["targets"]:
        st = _pro_user_state(state, uid)
        # nick 解析提前到循环顶（2026-09-09 修复）：续话分支原在 1973 引用 nick，
        # 但 nick 只在久别主动分支 1998 赋值 → UnboundLocalError 整个心跳崩。
        # 解析=本地字典/内存操作零成本，所有分支共用。
        nick = ""
        if memory is not None:
            try:
                nick = memory.nick_of(uid)
            except Exception:
                nick = ""
        if not nick:
            nick = contacts_nick.get(int(uid)) or contacts_nick.get(uid) or uid
        if st.get("day") != today:
            # 跨天只重置日计数；离场态/无回应计数/最近文本/last_in_ts 保留（他没回来就是没回来）
            st = {**st, "day": today, "sent_today": 0, "last_ts": None}
        if int(st.get("sent_today", 0)) >= pc["max_per_day"]:
            continue
        if st.get("last_ts"):
            try:
                last = datetime.fromisoformat(st["last_ts"])
                if (now - last).total_seconds() < pc["min_gap_minutes"] * 60:
                    continue
            except Exception:
                log.warning("[maybe_proactive] 静默异常（原 except: pass）", exc_info=True)
        if _has_unreplied(uid, Path(cfg["bridge_dir"])):
            log.info(f"[主动] {uid} 有未回复消息，跳过")
            continue
        hist_recs = load_history_tail(uid, None, Path(cfg["history_dir"]), pc["history_tail"])
        in_ts = [t for t, d, m in _iter_ts(hist_recs) if d != "out"]
        if not in_ts:
            continue
        idle_min = (now - max(in_ts)).total_seconds() / 60.0

        # ===== 2026-09-24 闸门1/2：据他最新一条 in 更新离场态与无回应计数，再决定能不能发 =====
        try:
            _in_pairs = [(t, m) for (t, d, m) in _iter_ts(hist_recs) if d != "out"]
            if _in_pairs:
                _last_in_t, _last_in_m = max(_in_pairs, key=lambda x: x[0])
                _is_new = True
                _prev_in = st.get("last_in_ts")
                if _prev_in:
                    try:
                        _is_new = _last_in_t > datetime.fromisoformat(_prev_in)
                    except Exception:
                        _is_new = True
                if _is_new:
                    st["left"] = bool(_pro_in_leaving(_last_in_m))
                    st["unreplied_out"] = 0
                    changed = True
                st["last_in_ts"] = _last_in_t.isoformat()
        except Exception as _e:
            log.warning(f"[主动] {uid} 离场/回应状态更新失败(按未离场放行): {_e}")
        state[uid] = st  # 即使本轮静默(离场/超预算)也要把离场态/无回应计数/last_in_ts 落盘
        if st.get("left"):
            log.info(f"[主动] {uid} 对方已声明离场（最近一句在道别/去忙），他再发消息前静默")
            continue
        if int(st.get("unreplied_out", 0)) >= int(pc["unreplied_max_out"]):
            log.info(f"[主动] {uid} 已主动 {st.get('unreplied_out')} 条无回应，先不打扰")
            continue

        if idle_min < pc["min_idle_minutes"]:
            # ===== 对话内续话路径（2026-09-09）：热聊后对方沉默 3~15 分钟且无道别 → 补话 =====
            # 不满足"久别主动"的 45min 空闲，但可能处于"刚聊完话头掉了"的窗口。
            # 判定：最后一条是我方(out)发出（已回过对方）、且我方最后一条不是道别收尾、对方沉默在 followup 窗口内
            if not pc.get("followup_enabled"):
                continue
            # 与久别主动共享日限/最小间隔（避免双通道叠加轰炸）
            if int(st.get("sent_today", 0)) >= pc["max_per_day"]:
                continue
            if st.get("last_ts"):
                try:
                    last = datetime.fromisoformat(st["last_ts"])
                    if (now - last).total_seconds() < pc["min_gap_minutes"] * 60:
                        continue
                except Exception:
                    log.warning("[maybe_proactive] 静默异常（原 except: pass）", exc_info=True)
            # 找最后一条记录（含 out/in 全量）
            rec_all = list(_iter_ts(hist_recs))
            if not rec_all:
                continue
            last_t, last_d, last_m = max(rec_all, key=lambda x: x[0])  # 按时间取最新（不依赖文件顺序）
            if last_d != "out":
                continue  # 最后一条是对方发的 = 我方还没回,属于待回复,不续话
            if _last_turn_is_bye(last_m):
                continue  # 我方已经道别收尾,不追着续
            sil_min = (now - last_t).total_seconds() / 60.0
            if sil_min < pc.get("followup_min_silence", 3) or sil_min > pc.get("followup_max_silence", 15):
                continue  # 太短=对方可能还在打字; 太长=对方已走,归久别主动管
            # 对方未回复检测（最后一条是我方说明已无 pending,但保守再查一次）
            if _has_unreplied(uid, Path(cfg["bridge_dir"])):
                continue
            nick2 = nick or (contacts_nick.get(int(uid)) or contacts_nick.get(uid) or uid)  # nick 已循环顶解析，此处兜底保留
            chance_f = float(pc.get("followup_chance", 0.5))
            if chance_f < 1.0 and random.random() > chance_f:
                log.info(f"[续话] {uid} 窗口命中, 随机未命中(机率 {chance_f:.0%}), 本次不续")
                continue
            _recent_raw = list(st.get("recent_raw") or [])
            _recent_norm = [_pro_norm(x) for x in _recent_raw]
            _hook_used = list(st.get("hook_recent") or [])
            _hook_pick = {}
            try:
                f_note = _followup_note(uid, nick2, hist_recs, pc, now, cfg, recent_raw=_recent_raw,
                                        hook_used=_hook_used, hook_pick=_hook_pick)
                f_ok = _send_via_note(uid, nick2, hist_recs, cfg, provider, persona_system, pc, now, f_note, "[续话]",
                                      recent_norm=_recent_norm, sim_th=pc.get("dedup_similarity", 0.82))
            except Exception as e:
                log.error(f"[续话] {uid} 生成失败: {e}")
                continue
            st = _pro_record_attempt(st, today, f_ok, pc, now, hook_pick=_hook_pick)
            state[uid] = st
            changed = True
            if f_ok and memory is not None:
                try:
                    memory.archive_outbound(uid, f_ok)
                except Exception:
                    log.warning("[maybe_proactive] 静默异常（原 except: pass）", exc_info=True)
            continue
        if idle_min < pc["min_idle_minutes"]:
            continue
        # 概率层（2026-09-20 改）：不再是固定概率、也不设"必发"。
        #   概率随沉默时长渐近爬升：越久越可能开口，但永远留着"这次不说"的余地。
        import math as _math
        _p = pc["p_floor"] + (pc["p_ceil"] - pc["p_floor"]) * (
            1.0 - _math.exp(-max(0.0, idle_min - pc["min_idle_minutes"]) / max(1e-6, pc["ramp_tau"])))
        _p = max(0.0, min(pc["p_ceil"], _p))
        if random.random() > _p:
            log.info(f"[主动] {uid} 概率未命中(p={_p:.2f}, 沉默{idle_min:.0f}分), 本次不发")
            continue
        _recent_raw = list(st.get("recent_raw") or [])
        _recent_norm = [_pro_norm(x) for x in _recent_raw]
        _hook_used = list(st.get("hook_recent") or [])
        _hook_pick = {}
        try:
            ok = _proactive_send(uid, nick, hist_recs, cfg, provider, persona_system, pc, now,
                                 recent_raw=_recent_raw, recent_norm=_recent_norm,
                                 hook_used=_hook_used, hook_pick=_hook_pick)
        except Exception as e:
            log.error(f"[主动] {uid} 生成失败: {e}")
            continue
        st = _pro_record_attempt(st, today, ok, pc, now, hook_pick=_hook_pick)
        state[uid] = st
        changed = True
        if ok and memory is not None:
            # 主动说的话也留痕到存档（只存档、不触发总结计数）
            try:
                memory.archive_outbound(uid, ok)
            except Exception:
                log.warning("[maybe_proactive] 静默异常（原 except: pass）", exc_info=True)
    if changed:
        _save_pro_state(pc["state_file"], state)


def main():
    lock_sock = _acquire_instance_lock()
    if lock_sock is None:
        log.error(f"已有 brain 实例在运行（端口 {INSTANCE_LOCK_PORT} 被占），本次启动退出。"
                  "若确认没有实例，先跑 stop_bot.bat 清场再启动。")
        return
    _write_pid_file()
    atexit.register(_remove_pid_file)
    cfg, provider, persona = load_config()
    aux_provider = load_aux_provider(cfg)   # 2026-12-22：后台/写侧模型（cfg.aux_provider，缺省=主模型）
    _cfg_mtime = _file_mtime(CONFIG_FILE)
    _prov_mtime = _file_mtime(PROVIDERS_DIR / f"{cfg.get('provider', 'deepseek')}.json")
    _aux_mtime = _file_mtime(_aux_provider_file(cfg))
    _write_brain_status(cfg, provider, aux_provider=aux_provider)
    log.info("=" * 50)
    log.info(f"QQ 分身 API 大脑 v1 启动")
    log.info(f"  provider : {provider.get('name')} ({provider.get('label','')})")
    log.info(f"  model    : {provider.get('model') or 'auto'}")
    log.info(f"  aux      : {aux_provider.get('name')} ({aux_provider.get('label','')})")
    log.info(f"  aux model: {aux_provider.get('model') or 'auto'}")
    log.info(f"  persona  : {persona.get('name')} ({persona.get('label','')})")
    log.info(f"  bridge   : {cfg['bridge_dir']}")

    persona_state = {"system": build_persona_systems(persona)}
    _wsys = persona_state["system"]
    log.info(f"  system prompt 人格区 {len(next(iter(_wsys.values()), ''))} 字符（{len(_wsys)} 个载体：{','.join(_wsys.keys())}；world mode={_load_world().get('mode')}）")

    bridge_dir = Path(cfg["bridge_dir"])
    req_file = bridge_dir / ".reply_request.json"
    resp_file = bridge_dir / ".reply_response.json"
    interval_idle = float(cfg.get("poll_interval_idle", 2.0))

    # 记忆模块
    contacts_nick = load_contacts_nick(bridge_dir / "contacts.json")
    mem_cfg = cfg.get("memory") or {}
    memory = None
    if mem_cfg.get("enabled", True):
        def _reload_persona_ctx():
            try:
                persona_state["system"] = build_persona_systems(persona)
                log.info("[记忆] 人格上下文已刷新（记忆更新后，按 mode 预拼三份）")
            except Exception as e:
                log.warning(f"[记忆] 人格刷新失败: {e}")
            # 印象卡可变区刷新：与记忆沉淀同频（模块内限频 6h 对齐大总结节律；异常静默）
            if impression_card is not None:
                try:
                    # 料源（2026-10-04 修）：优先【流水档】（持久/跨天，不被大总结清空），
                    # 回退"大总结清空前的快照"，最后才用当前缓冲
                    buf = impression_card.recent_lines_from_history(cfg)
                    if not buf:
                        buf = (getattr(memory, "_summary_buf", None)
                               or (list(memory.today_buf) if memory is not None else []))[-80:]
                    # 2026-12-08：她的相关原话（身体/伤口类）只作事实核对，不进印象区
                    her = []
                    try:
                        her = impression_card.her_context_from_history(cfg)
                    except Exception:
                        log.warning("[印象卡] 她的核对料源读取失败（降级为只用他的发言）", exc_info=True)
                    kfacts = subst_time_placeholders(impression_card.known_facts_from_memory(cfg))
                    ok = impression_card.refresh_variable(
                        cfg, lambda s, u, t, m: call_api(
                            aux_provider, [{"role": "system", "content": s},
                                           {"role": "user", "content": u}], t, m, thinking=False), buf, kfacts,
                        her_lines=her)
                    if ok:
                        log.info("[印象卡] 可变区已刷新（料源 %d 条＋她的核对 %d 条%s）"
                                 % (len(buf), len(her), "＋权威事实" if kfacts else ""))
                        # R6（2026-10-04）：刷新后校验混合行（只记 warning，不改内容）
                        try:
                            _mx = impression_card.last_mixed_warns()
                            if _mx:
                                job_record("refresh_mixed_line", True, len(_mx), False,
                                           "混合行: " + " | ".join(_mx)[:200])
                        except Exception:
                            log.warning("[_reload_persona_ctx] 静默异常（原 except: pass）", exc_info=True)
                    # 2026-12-08：守卫拦截（主语倒置/无来源）记日志＋台账，不静默
                    try:
                        _gr = impression_card.last_guard_rejects()
                        if _gr:
                            log.warning("[印象卡] 守卫拦截 %d 条: %s"
                                        % (len(_gr), " | ".join(r.get("bullet", "") for r in _gr)[:220]))
                            job_record("impression_card_guard", True, len(_gr), False,
                                       "拦截: " + " | ".join(r.get("bullet", "") for r in _gr)[:200])
                    except Exception:
                        log.warning("[_reload_persona_ctx] 守卫日志异常", exc_info=True)
                    try:
                        # A9（2026-11-13）：把原因码写进台账。原来所有 False 都是同一句
                        #   「refresh 返回 False」，83 次 wrote:false 里绝大多数其实是限频
                        #   （throttled_6h，设计内），却当成故障在排查。
                        try:
                            _skip = impression_card.last_skip_reason()
                        except Exception:
                            _skip = ""
                        job_record("impression_card", True, len(buf), bool(ok),
                                   "ok" if ok else ("料源为空" if not buf else (_skip or "refresh 返回 False")))
                    except Exception:
                        log.warning("[_reload_persona_ctx] 静默异常（原 except: pass）", exc_info=True)
                except Exception as e:
                    log.warning(f"[印象卡] 刷新失败: {e}")
            # 时效层·台账重建（2026-10-04 接线）：从流水档＋状态帧档重算派生索引（幂等、锁内原子替换）。
            # 与记忆沉淀同频（本 hook 只在沉淀/生活刷新后被调用）⇒ 不在每轮回复路径上。
            try:
                import timeliness as _tl
                _led = _tl.rebuild_ledger(cfg, out_path=_tl.LEDGER_PATH)
                # 2026-12-07：锚点槽当前值回写 人格\生活锚点.md（只改冒号后的值）。
                # 放在 rebuild 之后、与台账同频；失败只是不更新锚点，绝不阻断后续。
                _sy = _tl.sync_anchor_file(ledger=_led, apply=True)
                if (_sy or {}).get("written"):
                    job_record("anchor_sync", True, _sy["written"], True,
                               "回写锚点 %d 行：%s" % (
                                   _sy["written"],
                                   "；".join(p["line"] for p in _sy["planned"])[:120]))
                _st = (_led or {}).get("stats") or {}
                job_record("ledger_rebuild", True, _st.get("fired_rows"), True,
                           "durable=%d candidates=%d" % (len((_led or {}).get("durable") or {}),
                                                         len((_led or {}).get("candidates") or [])))
                # R4甲③（2026-10-04 拍板）：台账缺行体检 → job_record 软告警（不报警到 GUI）
                try:
                    _cov = _tl.ledger_coverage_check(_led)
                    if _cov:
                        job_record("ledger_coverage", True, len(_cov), False,
                                   "缺行: " + "; ".join(_cov)[:200])
                except Exception:
                    log.warning("[_reload_persona_ctx] 静默异常（原 except: pass）", exc_info=True)
                # 2026-12-07：锚点体检跟着 rebuild 一起跑（零 API、纯本地读）。
                # 只有 bad（台账有值但文件没跟上 / 文件缺行 / 映射断裂）才算失败；
                # info「槽还没有数据」是正常空转，不能当失败 —— 否则上线头几天全是红。
                try:
                    _au = _tl.audit_anchor(ledger=_led)
                    _iss = _au.get("issues") or []
                    _bad = [x for x in _iss if x.get("level") == "bad"]
                    _warn = [x for x in _iss if x.get("level") == "warn"]
                    _sl = len(_au.get("slots") or [])
                    job_record("anchor_audit", True, _sl or None,
                               not _bad,
                               "bad=%d warn=%d%s" % (
                                   len(_bad), len(_warn),
                                   ("：" + _bad[0].get("detail", ""))[:150] if _bad else ""))
                except Exception:
                    log.warning("[_reload_persona_ctx] 静默异常（原 except: pass）", exc_info=True)
            except Exception as _e:
                log.warning(f"[时效层] 台账重建失败: {_e}")
                try:
                    job_record("ledger_rebuild", True, 0, False, "异常: %s" % _e)
                except Exception:
                    log.warning("[_reload_persona_ctx] 静默异常（原 except: pass）", exc_info=True)
        # 2026-10-18 批次 4：MemoryKeeper 已搬到 memory_keeper.py；函数内导入避免模块级环
        from memory_keeper import MemoryKeeper
        memory = MemoryKeeper(cfg, persona, aux_provider, contacts_nick, reload_hook=_reload_persona_ctx)
        log.info(f"  记忆: 存档={memory.archive_file or '关'} 沉淀={memory.memory_file or '关'} "
                 f"(触发 {memory.trigger_msgs}条/{memory.trigger_hours}h)")
    # persona_state 已在上方提前定义（必须在 MemoryKeeper 之前，拆"定义滞后"雷）

    last_ts = None
    # 启动时记录当前 request timestamp，避免重放旧消息
    try:
        if req_file.exists():
            last_ts = json.loads(req_file.read_text(encoding="utf-8-sig")).get("timestamp")
            log.info(f"  基线 timestamp: {last_ts}")
    except Exception:
        log.warning("[main] 静默异常（原 except: pass）", exc_info=True)

    # 2026-10-06：启动时清掉遗留的停止标记 —— 关窗全下线写下的标记若没被上个进程消费，
    #   会让"窗口刚拉起来的 brain"一启动就自杀（实测 23:39:41 起来、同一秒就退）。
    try:
        if _STOP_REQUEST.exists():
            _STOP_REQUEST.unlink()
            log.info("[启动] 清掉遗留的停止标记（上次关窗留下的）")
    except Exception as _e:
        log.warning(f"[启动] 清理停止标记失败: {_e}")
    log.info("开始轮询（Ctrl+C 退出）...")
    pro_check_int = float(_proactive_cfg(cfg).get("check_interval_seconds", 60))
    last_pro_check = 0.0
    # 天气后台刷新（2026-09-09）：启动先抓一次预热，之后每 20 分钟后台刷新；
    # 消息路径只用只读缓存（allow_fetch=False），避免缓存过期时阻塞回复。
    refresh_weather_bg()
    wx_check_int = 1200.0
    last_wx_check = time.monotonic()
    last_mobile_check = time.monotonic()   # 手机端补喂节流
    last_board_check = time.monotonic()    # 待固化拍板请求节流（≥5s，与 last_mobile_check 同风格）
    last_media_clean = 0.0                  # 2026-12-26 看图：媒体原图过期清理（每小时一次，启动即跑）
    _idle_last = time.monotonic()          # 优雅退出：上次检查前端的时间
    _idle_since = None                     # 连续缺席的起点（None=有前端）
    _seen_frontend = False                 # 启动后是否见过任一前端（没见过 → 不判死）
    while True:
        try:
            # 0) 热重载检查（参数面板：mtime 变了 → 白名单原地覆盖）
            try:
                cm = _file_mtime(CONFIG_FILE)
                pm = _file_mtime(PROVIDERS_DIR / f"{cfg.get('provider', 'deepseek')}.json")
                am = _file_mtime(_aux_provider_file(cfg))
                if cm != _cfg_mtime or pm != _prov_mtime or am != _aux_mtime:
                    need, _applied = _reload_config_hot(cfg, provider, persona, aux_provider)
                    _cfg_mtime, _prov_mtime = cm, pm
                    _aux_mtime = _file_mtime(_aux_provider_file(cfg))
                    interval_idle = float(cfg.get("poll_interval_idle", 2.0))
                    pro_check_int = float(_proactive_cfg(cfg).get("check_interval_seconds", 60))
                    _write_brain_status(cfg, provider, {
                        "last_reload_at": local_now().isoformat(timespec="seconds"),
                        "need_restart": need,
                        "hot_applied": _applied,
                    }, aux_provider=aux_provider)
                    log.info(f"[热重载] 生效键={_applied or '无'}（need_restart={need}）")
            except Exception as e:
                log.warning(f"[热重载] 失败: {e}")
            # 1) 收请求：.reply_request.json 常驻不删，靠 timestamp 变化判定新批
            #    （原 bug：主动心跳挂在"请求文件不存在"分支上，而文件从不删除 →
            #      心跳永不执行，主动功能形同虚设。现在请求与心跳完全解耦）
            req_data, new_ts = None, None
            try:
                if req_file.exists():
                    req_data = json.loads(req_file.read_text(encoding="utf-8-sig"))
                    new_ts = req_data.get("timestamp")
            except Exception:
                req_data, new_ts = None, None
            if new_ts is not None and new_ts != last_ts:
                last_ts = new_ts  # 先记账再处理：即使处理抛错也不会死循环重放
                if req_data and (req_data.get("messages") or req_data.get("message")):
                    log.info(f"[收] 新请求 {req_data.get('user_id')} batch={len(req_data.get('messages') or [])}")
                    try:
                        _mode = read_ui_mode(cfg)
                        _sys_map = persona_state["system"]
                        _w = _load_world()
                        _fallback_sys = _sys_map.get(_w.get("default_mode") or "") or next(iter(_sys_map.values()))
                        handle_batch(req_data, cfg, provider, _sys_map.get(_mode) or _fallback_sys, memory, persona_state, persona, aux_provider=aux_provider)
                    except Exception as e:
                        log.error(f"[处理失败] {e}")
            # 2) 主动心跳：无论有无新请求都按周期检查（maybe_proactive 内部自带全部闸门：
            #    时间窗/日限/最小间隔/空闲时长/未回复检测，条件不满足时零 API 零副作用）
            if pro_check_int > 0 and (time.monotonic() - last_pro_check) >= pro_check_int:
                last_pro_check = time.monotonic()
                try:
                    _mode = read_ui_mode(cfg)
                    _sys_map = persona_state["system"]
                    _w = _load_world()
                    _fallback_sys = _sys_map.get(_w.get("default_mode") or "") or next(iter(_sys_map.values()))
                    maybe_proactive(cfg, provider, _sys_map.get(_mode) or _fallback_sys, contacts_nick, memory)
                except Exception as e:
                    log.error(f"[主动心跳] 异常: {e}")
            # 3) 天气后台刷新（每 20 分钟，异步不阻塞；消息路径只读缓存）
            if (time.monotonic() - last_wx_check) >= wx_check_int:
                last_wx_check = time.monotonic()
                refresh_weather_bg()
            # 3.5) 看图媒体清理（2026-12-26）：超 keep_days 的原图删除 + 清过期重看计数
            if (time.monotonic() - last_media_clean) >= 3600:
                last_media_clean = time.monotonic()
                try:
                    _cleaned = vision_mod.cleanup_media(cfg)
                    if _cleaned:
                        log.info("[看图] 清理过期媒体原图 %d 个", _cleaned)
                except Exception as e:
                    log.warning(f"[看图] 媒体清理异常: {e}")
            # 4) 手机端补喂（2026-09-20 B 方案）：19078 是第二套引擎，只写档案不调 feed
            #    → 它聊的内容进不了沉淀缓冲/流水档。这里按游标定期补喂（幂等，60s 节流）。
            if memory is not None and (time.monotonic() - last_mobile_check) >= 60:
                last_mobile_check = time.monotonic()
                try:
                    _hdir = Path(cfg["history_dir"])
                    for _uid in (list(contacts_nick.keys()) if isinstance(contacts_nick, dict) else []):
                        _u = str(_uid)
                        memory.feed_mobile_backlog(_u, [_hdir / (_u + ".jsonl"), _hdir / (_u + "_sim.jsonl")])
                except Exception as e:
                    log.warning(f"[记忆] 手机端补喂异常: {e}")
            # 4.5) 待固化拍板请求处理（记忆面板第五页 · 2026-10-15）：前端/桥写
            #      .board_request.json，brain 是唯一写者。≥5s 节流，异常只落日志不中断主循环。
            if (time.monotonic() - last_board_check) >= 5:
                last_board_check = time.monotonic()
                try:
                    _process_board_request(cfg)
                except Exception as e:
                    log.warning(f"[拍板] 主循环调用异常: {e}")
            # 5) 优雅退出：所有前端都关了 → 落盘后自己退出（2026-10-05）
            # 5a) 关窗全下线（2026-10-06 定稿 A）：窗口关闭时写 .stop_request
            #     → 立刻优雅退出（补沉淀 → 落状态 → 退），不必等"所有前端缺席 45s"。
            try:
                if _STOP_REQUEST.exists():
                    _STOP_REQUEST.unlink()
                    log.info("[退出] 收到停止标记（关窗全下线）→ 优雅退出")
                    _shutdown_graceful(memory, cfg, provider, "stop_request")
                    break
            except Exception as e:
                log.warning(f"[退出] 停止标记处理失败: {e}")
            if IDLE_EXIT_ENABLED and (time.monotonic() - _idle_last) >= IDLE_EXIT_CHECK_SEC:
                _idle_last = time.monotonic()
                _fe = frontend_status(cfg)
                if any(_fe.values()):
                    _seen_frontend, _idle_since = True, None
                elif _seen_frontend:
                    if _idle_since is None:
                        _idle_since = time.monotonic()
                        log.info(f"[退出] 前端全部关闭 {_fe} → {IDLE_EXIT_GRACE_SEC}s 后自动退出")
                    elif (time.monotonic() - _idle_since) >= IDLE_EXIT_GRACE_SEC:
                        log.info(f"[退出] 前端已全部关闭（{_fe}）→ 优雅退出")
                        _shutdown_graceful(memory, cfg, provider, "no_frontend")
                        break
            time.sleep(interval_idle)
        except KeyboardInterrupt:
            log.info("退出")
            break
        except Exception as e:
            log.error(f"[轮询异常] {e}")
            time.sleep(3)


# ============================================================
# world.json（全局框架层 · 2026-10-20 开源解耦 W1）
#   把「世界词 + 载体结构 + 覆盖段映射」从代码里抽成配置：换角色不动它，换世界观才动它。
#   本块只读；缺失 / JSON 坏 / 结构不对 → 回落 _WORLD_DEFAULT（= 改造前的硬编码），不抛异常。
#   ⚠️ 位置说明：本不该在文件尾——放在这儿是为了不把 PROJECT_MAP.md 里 brain.py 的
#      行号锚点整体推后（地图本轮不在改动范围）。锚点收口时再挪回 _read_rule_file 旁边。
# ============================================================
_WORLD_FILE = BASE_DIR / "world.json"

# 2026-12-27 世界形态（mode）：世界.json 的顶层 mode 决定这个世界是「两个世界」还是「同一个世界」。
#   two：两个世界 + 一扇门 —— 三态 online / sim_face / sim_phone（默认 online）。
#   one：同一个世界（各自过日子，平时用手机联系）—— 没有线上线，只剩 sim_face / sim_phone（默认 sim_phone）。
#   载体结构（三份规则文案 + 覆盖段）全部跟着 mode 走；调用方一律读 _load_world() 的归一化结果。
_WORLD_TWO = {
    "mode": "two",
    "rule_file": "世界与载体.md",
    "worlds": {"near": "这边", "far": "那边", "gate": "门"},
    "carriers": {
        "online": {"label": "线上", "rule": "世界与载体.md#世界申明（通用）,线上线",
                   "visible": False, "time_jump": False, "media": True},
        "sim_face": {"label": "这边 · 在场", "rule": "世界与载体.md#世界申明（通用）,面对面",
                     "visible": True, "time_jump": True, "media": False},
        "sim_phone": {"label": "这边 · 异地", "rule": "世界与载体.md#世界申明（通用）,手机",
                      "visible": False, "time_jump": True, "media": True},
    },
    "overrides": {"sim_face": "变体 A", "sim_phone": "变体 B", "online_leave": "变体 C"},
}
_WORLD_ONE = {
    "mode": "one",
    "rule_file": "世界与载体-同世界.md",
    # 同一个世界默认给同城两个片区（不用两界味的「这边/你那边」）
    "worlds": {"near": "城西", "far": "城东", "gate": "门"},
    # 地理关系（同城/异地）：same_city 同城不同片区 / close 同城住得近 / nearby 异地1~2小时 / far 异地较远
    "geo": "same_city",
    "carriers": {
        "sim_face": {"label": "线下 · 见面", "rule": "世界与载体-同世界.md#世界申明（通用·同世界）,面对面",
                     "visible": True, "time_jump": True, "media": False},
        "sim_phone": {"label": "线上 · 手机", "rule": "世界与载体-同世界.md#世界申明（通用·同世界）,手机",
                      "visible": False, "time_jump": True, "media": True},
    },
    "overrides": {"sim_face": "变体 A", "sim_phone": "变体 B"},
}
_WORLD_DEFAULT = _WORLD_TWO

_WORLD_CACHE = {"mtime": None, "data": None}
_WORLD_WARNED = set()      # 占位符缺失只告警一次（_apply_world_words 每轮都会跑）


def _world_normalize(raw_w) -> dict:
    """world.json 原始 dict → 归一化世界配置（mode / allowed_modes / default_mode / worlds / carriers / overrides / rule_file）。"""
    if not isinstance(raw_w, dict):
        raise ValueError("world.json 顶层不是对象")
    _mode_raw = str(raw_w.get("mode") or "two").strip().lower()
    mode = "one" if _mode_raw in ("one", "same", "single", "1") else "two"
    tpl = _WORLD_ONE if mode == "one" else _WORLD_TWO
    worlds = dict(tpl["worlds"])
    _gw = raw_w.get("worlds") if isinstance(raw_w.get("worlds"), dict) else {}
    for k, v in _gw.items():
        if isinstance(v, str) and v.strip():
            worlds[k] = v.strip()
    carriers = {}
    _gc = raw_w.get("carriers") if isinstance(raw_w.get("carriers"), dict) else {}
    for _m, _dflt in tpl["carriers"].items():
        _got = _gc.get(_m) if isinstance(_gc.get(_m), dict) else {}
        _merged = dict(_dflt)
        for _k, _v in _got.items():
            if _v not in (None, ""):
                _merged[_k] = _v
        carriers[_m] = _merged
    overrides = {}
    _go = raw_w.get("overrides") if isinstance(raw_w.get("overrides"), dict) else {}
    for k, v in tpl["overrides"].items():
        overrides[k] = v
    for k, v in _go.items():
        if str(k) in tpl["overrides"] and str(v or "").strip():
            overrides[str(k)] = str(v).strip()
    allowed = list(carriers.keys())
    default_mode = "sim_phone" if mode == "one" else "online"
    if default_mode not in allowed:
        default_mode = allowed[0]
    geo = ""
    if mode == "one":
        _g = str(raw_w.get("geo") or "").strip().lower()
        geo = _g if _g in ("same_city", "close", "nearby", "far") else "same_city"
    return {
        "mode": mode,
        "rule_file": tpl["rule_file"],
        "allowed_modes": allowed,
        "default_mode": default_mode,
        "worlds": worlds,
        "geo": geo,
        "carriers": carriers,
        "overrides": overrides,
    }


def _load_world() -> dict:
    """读 world.json（按 mtime 缓存，改配置不必重启）。任何异常 → 内置默认（两界），绝不抛。"""
    try:
        st = _WORLD_FILE.stat()
        if _WORLD_CACHE["mtime"] == st.st_mtime_ns and _WORLD_CACHE["data"] is not None:
            return _WORLD_CACHE["data"]
        raw_w = json.loads(_WORLD_FILE.read_text(encoding="utf-8"))
        world = _world_normalize(raw_w)
        _WORLD_CACHE["mtime"] = st.st_mtime_ns
        _WORLD_CACHE["data"] = world
        _WORLD_CACHE["warn"] = None
        return world
    except Exception as e:
        _msg = "[_load_world] 回落内置默认（%r）" % (e,)
        if _WORLD_CACHE.get("warn") != _msg:    # 同一错误只告警一次，别每轮刷屏
            _WORLD_CACHE["warn"] = _msg
            log.warning("%s", _msg)
        return _WORLD_TWO


def _apply_world_words(text: str, world=None, persona=None) -> str:
    """世界词替换：单花括号 `{near}/{far}/{gate}` ← world.json.worlds；
    `{user_background}` / `{user_place}` ← persona.user.background / persona.user.place
    （W4；字段按**消费方需要的粒度**定义：规则里"工作地"是地点名词，故单列 place 短词）。
    未配则占位符原样保留 + 告警一次——绝不静默抹成空串。
    与双花括号 `{{他}}`（load_persona_files 已换）互不干扰；{ALLOW_BIG} 等其它单括号占位不动。"""
    if not text:
        return text
    w = (world or _WORLD_DEFAULT).get("worlds") or _WORLD_DEFAULT["worlds"]
    for _k in ("near", "far", "gate"):
        text = text.replace("{%s}" % _k, str(w.get(_k) or _WORLD_DEFAULT["worlds"][_k]))
    try:
        _u = (persona or {}).get("user") or {}
    except Exception:
        _u = {}
    for _fk, _ph in (("user_background", "background"), ("user_place", "place")):
        _tok = "{%s}" % _fk
        if _tok not in text:
            continue
        _v = str(_u.get(_ph) or "").strip()
        if _v:
            text = text.replace(_tok, _v)
        else:
            _msg = "[_apply_world_words] persona.user.%s 为空，%s 原样保留" % (_ph, _tok)
            if _msg not in _WORLD_WARNED:      # 同一缺失只告警一次，别每轮刷屏
                _WORLD_WARNED.add(_msg)
                log.warning("%s", _msg)
    return text


if __name__ == "__main__":
    main()

