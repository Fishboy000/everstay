# -*- coding: utf-8 -*-
"""
记忆网络检索模块（记忆网络方案 路线图①：框架先行，2026-09-10）
================================================================
只读：companion-ui\记忆\记忆网络.json（与人格并列；召回不写主网络）
自管：memories/network_state[_uid].json（热度窗口 + 命中统计 + 会话号）
旁路：记忆/daily_sessions.json（daily 强命中的会话账本，供 memory_daily_lifecycle 延长 expire_at；不改主网络）

运行模型（方案第四节 + 2026-09-10 P1/P3/P4 决策）：
  对方消息
    → 静态凑分（keys=3分；tags 中锚词/系列主词=3分[泛召回]、普通词=1分；
                口语变体先折算再与原文双路匹配）
    → 门槛 ≥3 分 = 强候选（钥匙词/撞主词直接开门）
    → 会话热度（最近 10 轮对方消息中同一条目弱命中累积 ≥3）= 升温候选，陆续载入
    → 词缘扩散（强命中条目沿共享 keys/tags 找邻居；邻居当轮自身须 ≥1 分；
                按共享稀有度 Σ1/挂载条目数 排序，平级随机；至多 2 条）
    → 每轮总载入 ≤3 条（强+升温+邻居合计）；每条目会话内只载一次（防复读）
    → 块级注入当轮 user 消息前缀（[回忆·标题]；pending 约定标 [约定·未完成]）

纪律：
  - 热度统计只算对方消息（防自激：模型回复/注入素材不进窗口）
  - 命中 = "想起"（预读取），不是"这轮必须提"；用不用由模型自主编织
  - 载入的回忆不进分区、不回流；随 40 条历史窗口自然滑出

铁律（方案补遗 1）：任何异常——网络文件损坏 / JSON 解析失败 / 匹配出错 /
  状态读写失败——一律静默降级为"不注入"，绝不拖累或中断正常聊天。

参数（2026-09-10 定，观察期可在本文件顶部直接调）：
  门槛 3 分 / 热度 10 轮 / 载入 cap 3 / 词缘邻居 2 / 跨会话衰减先关

brain.py 唯一接入点：
  from memory_network import recall_prefix
  prefix = recall_prefix(cur_text, uid=user_id, group_id=group_id,
                         persona_dir=persona.get("dir"))
"""
import json
import logging
import random
import re
import time
from pathlib import Path
from xlib.instance_lexicon import load_lexicon

_LEX = load_lexicon()
from datetime import datetime, timedelta
from collections import deque
from xlib.paths import STATE_DIR; from xlib.common import rel_date_tag, coarse_relative_day   # 注入时贴相对标签（2026-11-22）
from xlib.net_schema import mood_name, mood_weight, mood_brief, derive_type
from xlib.clock import local_now
from xlib.xio import _atomic_write_json
try:
    from xlib.chain_events import lifecycle_snapshot, query_intent, state_phase
except Exception:   # 链条模块损坏时记忆召回仍要能跑
    lifecycle_snapshot = None
    query_intent = None
    state_phase = None

try:                 # 2026-12-25 混合召回 Phase1（纯标准库；失败静默降级回旧词表逻辑）
    from memory_hybrid import HybridRecall as _HybridRecall
except Exception:
    _HybridRecall = None

# 事件 id：evt:YYYY-MM-DD:HH:MM:序号。同日记忆靠它补回“今天几点”。
_SOURCE_EVT_RE = re.compile(r"evt:(\d{4}-\d{2}-\d{2})[:T](\d{2}):(\d{2})")

BASE_DIR = Path(__file__).parent
NET_FILENAME = "记忆网络.json"
MEM_SUBDIR = "记忆"   # 记忆目录与人格并列（2026-12-04 从人格下提出；2026-09-13 起记忆类数据统一收在该子目录）

# ---------------- 检索参数（观察期实测可调） ----------------
THRESH = 3          # 凑分门槛：一个钥匙词/锚词直接开门；纯普通 tags 宽词需叠加
KEY_W = 3           # keys 单词分值
TAG_W = 1           # 普通 tags 单词分值
ANCHOR_W = 3        # 锚词（系列主词）分值：撞主词=泛召回（2026-09-10 P1 决策C）
HEAT_WINDOW = 10    # 会话热度窗口：最近 N 轮对方消息
LOAD_CAP = 3        # 每轮注入条目总上限（强命中+升温+邻居合计，P3）
NEIGHBOR_CAP = 2    # 每轮词缘邻居条数上限（P3：邻居不得挤爆总 cap）
GROUP_CAP = 2       # 同系列（共享同一把钥匙词/同一个锚词）每轮最多占几席（2026-10-18 席位去冗余）

# ---------------- 情绪共振加分（2026-09-12 立） ----------------
# 规则：brain 侧把上一轮 LLM 推断的 current_mood（封闭表内 1~2 个）传入；
#       条目 mood 与 current_mood 同效价（正/负）时，按 mood.weight 加 0~1 分。
#       旧字符串 mood 无参数，按 1.0；`current_mood` 对象可带 weight（轻/中/重也可）。
# 限制：只在已有 base score > 0 的条目上叠加——情绪共振是"放大器"不是"开门器"，
#       防低落时凭空召回所有难过记忆变抑郁循环。
# 效价分组（基于 check_network.py 的 23 词封闭表；想念归负向=低落时更易想起对方）：
MOOD_POSITIVE = {"甜", "暖", "感动", "骄傲", "惊喜", "安心", "期待",
                 "心动", "害羞", "亲昵", "好笑"}
MOOD_NEGATIVE = {"无语", "委屈", "生气", "心疼", "难过", "想哭",
                 "紧张", "遗憾", "后悔", "想念", "吃醋", "糗"}
MOOD_BOOST = 1      # 同效价加分上限（实际 = MOOD_BOOST × 匹配强度）


# ---------------- 时效衰减 tiebreaker（2026-09-12 立） ----------------
# 问题：hit_rounds 只增不减；半年前聊1次 vs 昨天聊10次，同分时排序无差别。
# 方案：同分（当轮 keys/tags 命中分相同）时，按"频次×时效衰减"权重做 tiebreaker：
#       weight = hit_rounds × 0.5^(距上次命中的天数 / 半衰期)
#       昨天10次→10.0  半年前10次→2.5  昨天1次→1.0  半年前1次→0.25
# 边界：旧 state 无 last_hit_ts → 权重 0（等同现状=纯随机）；不删条目（人工维护）
HALF_LIFE_DAYS = 30  # 半衰期：30天前的命中权重折半

# ---------------- 记忆优化批次 1 · 逐项开关（2026-11-10 支线） ----------------
# 五件各自可关：关掉即回旧行为，用于单项归因与回退。
# ⛔ 红线不变：这里的 decay/cooldown/links 只影响「谁排前面、谁补位」，绝不给 THRESH=3 门槛加分开门。
OPT = {
    "consumed": True,           # E1 consumed 回流（纯观测，回复定稿后回写 trace）
    "cooldown": True,           # D3-② 跨会话冷却：刚注入过的条目短期内不再重复注入
    "silent": True,             # D3-③ silent 条目只影响语气、不作为话头
    "links": True,              # C4 沿 links 做一跳扩散（补位，不挤占强命中）
    "half_life_by_type": True,  # B4 类型化半衰期（过渡口径：约定 / A / B 三档）
    # ---- v4 四项：2026-12-06 决策只开 weights+inverted ----
    # weights+inverted 在 49 正/30 负金标上与旧路径 Hit 40/44/44、负样本 Top5 全空一致；
    # weights 让 current_env/objects/actions 真正参与评分。gate/heat4 仍关，等单独验收。
    "inverted": True,           # 倒排索引扩到 anchors/places/objects/actions/cues
    "weights": True,            # v4 权重表（keys/anchors/专属 3；objects/actions 2；places/普通 tags 1）
    "gate": False,              # speakable/silent 闸门
    "heat4": False,             # 4 轮热度窗口，1.0/0.7/0.5/0.3 衰减
    # ---- 2026-12-06 外部方案调研后的“严出”护栏，默认开；关掉可逐字回旧行为 ----
    "generic_guard": True,       # 单字 key 只 1 分；高频泛 tag 不享受“只挂一条=3分”
    "auto_guard": True,          # 自动入网节点：只有泛词命中时不开门
    "all_specific_guard": True,  # 2026-12-06：特异性闸门对所有节点生效，不再只拦 origin=auto
    "event_cap": True,           # 2026-12-06：同一 event_key 每轮最多占 1 席
    "event_frame": True,         # 2026-12-06：渲染 who/物件归属/动机帧（关闭=旧格式）
    "temporal_frame": True,      # 2026-12-06：渲染记忆日期/约定日，防止把当时状态当现在
    # ---- 2026-12-21 借小鲸鱼记忆框架 V2.0.2「只强化直接命中」 ----
    "hit_on_pick": True,         # 只给当轮直接命中且真正递出去的条目记 hit_rounds / last_hit_ts；
                                 # 弱撞分未入选、词缘/links 补位、冷却压住的都不记（关=旧行为：凡 cur 都记）
    # ---- 2026-12-25 热度只算实际使用（consumed） ----
    "heat_on_use": True,         # 默认：注入时不记 hit_rounds/last_hit_ts；回复定稿后 mark_consumed
                                 # 判定真用上的条目才记账（关=回退到 hit_on_pick/旧行为）
    # ---- 2026-12-25 混合召回 Phase1（BM25 正文 + 旧词表通道 + 锚词直通）----
    "hybrid": True,              # 总开关：关掉=完全回退旧词表逻辑（用于对照/回滚）
    # ---- 2026-12-25 注入块头瘦身（配合 note 人称统一：我=角色 / 他=对方）----
    "compact_frame": True,       # 默认短版块头（约 1/4 字数额）；False=回到旧长版规则（已同步他/我口径）
}
COOLDOWN_HOURS = 24             # D3-② 冷却时长
LINK_SLOT_CAP = 1               # C4 每轮最多补几条 links 邻居（防联想漫游）
# B4：约定（pending）最不易淡、A 类共同经历次之、B 类单方日常最快过时
HALF_LIFE_BY_CLASS = {"pending": 60, "A": 45, "B": 21}

# ---------------- v4 权重/闸门/热度（默认关闭时旧路径不读这些常量） ----------------
V4_KEY_W = 3                 # keys / anchors / 专属词
V4_OBJECT_W = 2              # objects / actions
V4_WEAK_W = 1                # places / 普通 tags
V4_BONUS = 1                 # 情绪同频 / 环境匹配 / cues 重叠，各 +1
V4_OBJECT_GENERIC_W = 1      # 泛词 / 单字 / 挂载 ≥5 条时降为 1
V4_SILENT_CAP = 1            # 1~2 分 silent 每轮最多 1 条
V4_SPEAK_CAP = 3             # speakable 每轮最多 3 条
V4_HEAT_WINDOW = 4
V4_HEAT_WEIGHTS = (1.0, 0.7, 0.5, 0.3)
SILENT_COOLDOWN_ROUNDS = 2   # silent 独立短冷却（轮）
KIND_PRIOR = {"daily": 1, "shared": 0, "milestone": 0, "fact": 0, "trivia": 0}

# ---------------- 锚词表（外置：instance_lexicon.json → anchor_words） ----------------
# 一说必指的专属主词——撞主词=泛召回（与 keys 同分 3）。换角色=换词表；
# 下面是词表缺失时的中性兜底（对应示例角色）。
ANCHOR_WORDS = set(_LEX.get("anchor_words") or ("看云", "旧书市", "水库"))

# ---------------- 稀有度加成：普通 tag 也分档（2026-10-18 立） ----------------
# 问题（2026-10-18 词表体检）：普通 tag 一律 1 分，于是"只此一条挂载的专属词"
#   （专有名词、特定物件、特定说法…）与"挂 6~8 条的宽词"（暑假/工作）
#   同权 ⇒ 14 条没有 keys 的记忆永远进不了 3 分门槛（"跟着召不回"）。
# 方案：普通 tag 按**全网挂载数**分档——只此一条挂载的按 3 分算（与 keys/锚词同权）。
#   挂载数 ≥2 的一律维持 1 分不动，所以宽词不会被抬高，不加剧"一次召一堆"。
# 安全阀：
#   ① 单字词恒 1 分（"鱼"撞"钓鱼"、"背"/"雪"/"吻"都是高危单字）
#   ② GENERIC_TAGS 里的高频泛词恒 1 分（判据见下）
# 挂载数取自 word_index（keys+tags 合并计），数据热重载后自动重算，无需另建索引。
TAG_RARE_W = 3      # 只此一条挂载的普通 tag 分值

# 高频泛词：**单独出现时可能指别的人/别的事**，或本身是称呼、时间、日常动作。
# 判据双轨：① 流水出现 ≥10 次且只挂 1 条（高频却不指涉唯一事件）；
#           ② 语义上明显泛用（我家/你家/以前/名字/洗澡…），照收免得"一次召一堆"。
# 注：有些词虽是高频，但语义专指某件事，**不入表**——它们该享受稀有度加成。
GENERIC_TAGS = {
    # 称呼类
    "我妈", *(_LEX.get("generic_tags_extra") or ()),   # 实例称呼词外置（开源解耦 W4）
    # 时间/泛用名词类
    "以前", "名字", "约定", "洗澡", "放假", "起床",
    # 场所/身份类
    "我家", "你家", "宿舍", "厨房", "楼下",
    # 天气/泛体验类
    "下雨", "月亮", "爬山", "日记", "教育", "项目",
    # 器物类：单独出现时常指别的东西，按高频泛词处理。
    "鱼缸",
}

# 2026-12-06 外部调研后的补充泛词：来自 11 月自动入网节点的负样本误召。
# 这些词单独出现时通常不是“只有这一条记忆才有的专属线索”，若按“全网只挂 1 条=3 分”
# 会把「回寝室洗漱睡了」「这么早就睡了啊」这类日常话头硬接到某条事件上。
# 只影响普通 tag 的稀有度分；keys 仍按钥匙词处理（单字 key 另有 1 分保护）。
STRICT_GENERIC_TAGS = {
    "回宿舍", "睡了", "寝室", "冷", "外套", "天气", "降温", "冬天",
    "电脑", "手机", "照片", "头发", "现在", "时候", "洗漱",
    "睡觉", "早睡", "晚睡", "吃饭", "回寝", "上班", "下班", "上课", "下课",
    "晚点聊", "时间", "有经验", "自习",
    # 2026-12-06 增长实验：历史对话自动入网后，这些“日常泛线索”各自把无关新节点拉进来。
    # 它们本身不是事件指涉，单条命中不应开门；和上面的 STRICT 表同权（1 分 + 不再算专属）。
    "晚上", "弄一块", "抱紧", "耍", "被子", "笑意", "零食", "安排",
    "洗完", "锻炼", "吐槽", "幸福", "好吃", "上自习",
}

# 2026-12-06 记忆质量改造：泛动作词。它们经常在一句话里出现，但不是“这件事”的指涉。
# “教你”不带上“包饺子/擀皮/馅”时，不应把包饺子课召回到钓鱼场景。
GENERIC_ACTION_TAGS = {
    "教", "教你", "教他", "带", "带我", "带他", "买", "买给", "给",
    "一起", "陪", "陪他", "陪我", "帮", "帮忙", "看", "弄", "做",
    "说", "问", "聊", "玩", "来", "去", "走", "回", "吃", "喝",
    "睡", "醒", "洗", "穿", "戴", "放", "拿", "送", "等", "找",
}
STRICT_GENERIC_TAGS |= GENERIC_ACTION_TAGS

# 多字但仍属“日常泛线索”的 key：它们是真实话语里的常用搭配，不是唯一事件指涉；
# 2026-12-06 真实 12 月消息冒烟里「你妈/有经验/时间/晚点聊」把无关节点拉进来。
GENERIC_MULTI_KEYS = {"你妈", "有经验", "时间", "晚点聊", "自习", "抱紧", "上自习"}

# 单字 key 里，真正属于“日常泛感受/泛动作”的高危字；其余单字（如代码/测试里的
# “甲/乙/丙/丁”）仍按钥匙词 3 分，避免把短标识误伤成泛词。
GENERIC_SINGLE_CHAR_KEYS = {
    "冷", "热", "饿", "困", "累", "疼", "怕", "爱", "恨", "想",
    "看", "说", "走", "来", "去", "睡", "吃", "喝", "玩", "买",
    "卖", "给", "要", "有", "无", "人", "天", "地", "水", "火",
    "风", "雨", "云", "山", "花", "草", "猫", "狗", "鱼", "背",
    "雪", "吻",
}

# ---------------- 口语变体 → 标准词（议题 7 方案 B；种子=手册 A2.5 第四列） ----------------
# 只收【无歧义 + 当前网络有条目受益】的映射。
# 折算仅作"加分路径"：匹配同时在原文与折算文本上进行，任一命中即可，不破坏原生 tag。
# 口语变体 → 标准词映射（外置：instance_lexicon.json → aliases；换角色=换映射）。
ALIASES = dict(_LEX.get("aliases") or {"看云彩": "看云"})
# 长变体优先替换，防短变体吃掉长变体（排序保留；新增互为子串的变体对时生效）
_ALIAS_ITEMS = sorted(ALIASES.items(), key=lambda kv: -len(kv[0]))

log = logging.getLogger("memory_network")


def _now():
    return local_now().strftime("%m-%d %H:%M")


def _state_path(uid=None, group_id=None) -> Path:
    """状态文件按联系人隔离（命名与 state_frame 一致）"""
    if group_id:
        return STATE_DIR / f"network_state_group_{group_id}.json"
    if uid is not None:
        return STATE_DIR / f"network_state_{uid}.json"
    return STATE_DIR / "network_state.json"


class MemoryNetwork:
    """单联系人的记忆网络检索器（进程内按 uid/group 缓存复用）"""

    def __init__(self, persona_dir, uid=None, group_id=None):
        self.uid = uid
        self.group_id = group_id
        self.enabled = False
        self.items = []
        self.by_id = {}
        self.word_index = {}     # 标准词 -> set(id)，词缘扩散用
        self.field_index = {}    # v4 倒排：keys/tags/anchors/places/objects/actions/cues
        self.loaded = set()      # 本会话已载入条目（仅内存；重启=新会话可再想起）
        self.window = deque(maxlen=(V4_HEAT_WINDOW if OPT["heat4"] else HEAT_WINDOW))  # 只存对方消息
        self.stats = {}          # id -> {hit_rounds, loaded, last_words}
        self.round_seq = 0       # 本轮召回序号（E1 用它把回复与注入对上）
        self.silent_round = 0    # v4 silent 独立短冷却用；与 loaded 分开
        self.last_round = []     # 上一轮实际注入的条目 id（供 mark_consumed 回写）
        self._life = {}          # mid -> 链条生命周期（只读快照；不写回记忆网络）
        self._hybrid = None      # 混合召回引擎（BM25 正文 + 锚词 + 旧词表强命中）
        # P1 daily 回流：按消息间隔划分会话（相邻消息 >6h 或跨天算新会话）
        self._daily_session_id = ""
        self._daily_seq = 0
        self._last_msg_at = None
        self._session_dirty = False
        self._daily_recorded = set()

        # 记忆网络文件路径 + 初始加载（失败 → 空网络继续跑，绝不抛）
        self.net_path = (Path(persona_dir).parent / MEM_SUBDIR / NET_FILENAME) if persona_dir else None   # 2026-12-04：记忆与人格并列
        self._net_mtime = None
        self._load_net_file(initial=True)

        # 恢复热度/统计（跨会话衰减先关：窗口原样恢复；读不出就空状态）
        try:
            sp = _state_path(uid, group_id)
            if sp.exists():
                st = json.loads(sp.read_text(encoding="utf-8"))
                if isinstance(st, dict):
                    win = st.get("window")
                    if isinstance(win, list):
                        _wmax = V4_HEAT_WINDOW if OPT["heat4"] else HEAT_WINDOW
                        for row in win[-_wmax:]:
                            if isinstance(row, dict) and isinstance(row.get("hits"), dict):
                                hits = {}
                                for k, v in row["hits"].items():
                                    try:
                                        hits[str(k)] = int(v)
                                    except (TypeError, ValueError):
                                        continue
                                self.window.append({"t": str(row.get("t", "")), "hits": hits})
                    if isinstance(st.get("stats"), dict):
                        self.stats = st["stats"]
                    # daily 回流：进程重启不自动算新会话；沿用上次消息间隔判断
                    self._daily_session_id = str(st.get("daily_session_id") or "")
                    self._daily_seq = int(st.get("daily_seq") or 0)
                    _lm = str(st.get("last_message_at") or "").strip()
                    if _lm:
                        try:
                            self._last_msg_at = datetime.strptime(_lm, "%Y-%m-%d %H:%M:%S")
                        except Exception:
                            self._last_msg_at = None
        except Exception as e:
            log.warning(f"[记忆网络] 状态读取失败，按空状态开始: {e}")
            self.window, self.stats = deque(maxlen=(V4_HEAT_WINDOW if OPT["heat4"] else HEAT_WINDOW)), {}

    # ------------------------------------------------------------------
    def _load_net_file(self, initial=False):
        """加载/重载网络文件（全部解析成功后才整体替换，杜绝半成功状态）。
        首次加载失败 → 空网络继续跑；运行期重载失败（如文件写一半）→ 保留旧数据。"""
        try:
            if not self.net_path or not self.net_path.exists():
                if initial:
                    log.warning(f"[记忆网络] 网络文件不存在（{self.net_path}）→ 空网络运行")
                return False
            data = json.loads(self.net_path.read_text(encoding="utf-8"))
            items = data.get("memories") if isinstance(data, dict) else None
            if not isinstance(items, list):
                if initial:
                    log.warning("[记忆网络] 网络文件缺少 memories 数组 → 空网络运行")
                return False
            clean = [m for m in items if isinstance(m, dict) and m.get("id")]
            by_id = {m["id"]: m for m in clean}
            index = {}
            full_index = {}
            for m in clean:
                for w in list(m.get("keys") or []) + list(m.get("tags") or []):
                    if w:
                        index.setdefault(str(w), set()).add(m["id"])
                if OPT["inverted"]:
                    for f in ("keys", "tags", "anchors", "places", "objects", "actions", "cues"):
                        for w in (m.get(f) or []):
                            if w:
                                full_index.setdefault(str(w), set()).add(m["id"])
            self.items, self.by_id, self.word_index = clean, by_id, index
            self.field_index = full_index if OPT["inverted"] else index
            # 2026-12-25 混合召回索引：正文 BM25 + 锚词/词表特征；构建失败只降级不阻断
            _hyb = None
            if OPT.get("hybrid", True) and _HybridRecall is not None:
                try:
                    _hyb = _HybridRecall(clean)
                except Exception as e:
                    log.warning(f"[记忆网络] 混合索引构建失败，降级旧词表召回: {e}")
                    _hyb = None
            self._hybrid = _hyb
            self.enabled = True
            self._refresh_life()
            try:
                self._net_mtime = self.net_path.stat().st_mtime
            except OSError:
                log.warning("[_load_net_file] 静默异常（原 except: pass）", exc_info=True)
            log.info(f"[记忆网络] {'加载' if initial else '热重载'} {len(clean)} 条（{self.net_path}）")
            return True
        except Exception as e:
            if initial:
                log.warning(f"[记忆网络] 加载失败，静默降级为不注入: {e}")
                self.enabled = False
                self.items, self.by_id, self.word_index = [], {}, {}
                self.field_index = {}
                self._hybrid = None
            else:
                log.warning(f"[记忆网络] 热重载失败，继续使用旧数据: {e}")
            return False

    def _refresh_life(self):
        """把 chain_events 的阶段贴到本轮召回视图。

        ⛔ 不改记忆网络节点本身：记忆事实仍留在网络里；
        这里只提供“这条现在是否已经走完、该不该按历史说”的只读标注。
        """
        self._life = {}
        try:
            snap = lifecycle_snapshot() if callable(lifecycle_snapshot) else {}
            by_mid = (snap or {}).get("by_memory") or {}
            by_state = (snap or {}).get("by_state") or {}
            for m in self.items:
                mid = str(m.get("id") or "")
                if not mid:
                    continue
                key = str(m.get("state_key") or (m.get("chain") or {}).get("state_key") or "")
                entry = by_mid.get(mid) or (by_state.get(key) if key else None)
                if entry is None:
                    entry = self._derive_life(m)
                if entry:
                    self._life[mid] = entry
        except Exception as e:
            log.warning(f"[记忆网络] 链条生命周期读取失败（按无链处理）: {e}")

    @staticmethod
    def _derive_life(m: dict):
        """链条事件还没同步/已归档时，从节点自己的 chain 推一个保守阶段。"""
        chain = m.get("chain")
        if not isinstance(chain, dict):
            return None
        ctype = str(chain.get("type") or "").strip().lower()
        if ctype not in ("state", "scheduled"):
            return None
        try:
            if ctype == "state":
                resolved = str(chain.get("resolved_at") or "")
                if str(chain.get("transition") or "") == "resolve" and not resolved:
                    resolved = str(chain.get("started_at") or m.get("as_of") or "")
                st = dict(chain)
                if resolved:
                    st["resolved_at"] = resolved
                ev = {"type": "state", "state": st}
                phase = state_phase(ev) if callable(state_phase) else (
                    "resolved" if resolved else "active")
                return {"type": "state", "phase": phase,
                        "resolved_at": resolved,
                        "closed_at": str(chain.get("closed_at") or ""),
                        "status_render": str((chain.get("render") or {}).get("resolved") or ""),
                        "when": str(chain.get("started_at") or m.get("as_of") or "")[:10]}
            due = str(chain.get("due") or "").strip()
            if not due:
                return None
            d = datetime.strptime(due[:10], "%Y-%m-%d").date()
            n = (local_now().date() - d).days
            after_days = max(1, min(3, int(chain.get("after_days") or 1)))
            if str(chain.get("repeat") or "") == "yearly":
                phase = "upcoming"
            elif n > 0:
                phase = "upcoming"
            elif n == 0:
                phase = "due"
            elif -after_days <= n < 0:
                phase = "after"
            else:
                phase = "closed"
            return {"type": "scheduled", "phase": phase,
                    "when": due, "status_render": str(chain.get("after") or ""),
                    "closed_at": "", "resolved_at": ""}
        except Exception:
            return None

    def _maybe_reload(self):
        """每轮廉价检查 mtime（stat 微秒级）；外部改完数据即时生效，免重启 brain。
        启动时文件不存在的，后来补上了也能自动拾起。"""
        try:
            if self.net_path and self.net_path.exists():
                mt = self.net_path.stat().st_mtime
                if self._net_mtime is not None and mt != self._net_mtime:
                    if self._load_net_file(initial=False):
                        self._prune_stats()
                elif self._net_mtime is None and not self.enabled:
                    if self._load_net_file(initial=False):
                        self._prune_stats()
        except Exception as e:
            log.warning(f"[记忆网络] mtime 检查失败（跳过本轮重载）: {e}")
        # 链条事件可能只更新 chain_events.json、不动记忆网络；每轮廉价重贴阶段，
        # 否则 auto-ingest 把状态改成 resolved 后，缓存里的 _life 会一直是旧的。
        self._refresh_life()

    def _prune_stats(self):
        """重载后同步清理：已删除条目的命中统计/已载入残留（键空间=当前条目集）。"""
        try:
            known = set(self.by_id)
            self.stats = {k: v for k, v in self.stats.items() if k in known}
            self.loaded &= known
        except Exception:
            log.warning("[_prune_stats] 静默异常（原 except: pass）", exc_info=True)

    def _canonical(self, text: str) -> str:
        """口语变体折算为标准词（只做加分路径，原文仍独立参与匹配）"""
        out = text
        for variant, std in _ALIAS_ITEMS:
            if variant in out:
                out = out.replace(variant, std)
        return out

    def _mood_match(self, entry_moods, current_moods):
        """同效价匹配，返回 0~1 的共振强度；不再只是 bool。

        - 条目 mood 支持旧字符串和 {"name","weight"} 对象；
        - current_mood 也兼容字符串/对象；对象可带 weight（轻/中/重也可）；
        - 取同效价配对里 min(条目强度, 当前强度) 的最大值；无参数按 1.0。
        """
        if not entry_moods or not current_moods:
            return 0.0
        if isinstance(entry_moods, dict):
            entry_moods = [entry_moods]
        if isinstance(current_moods, dict):
            current_moods = [current_moods]
        e_val = []
        for em in entry_moods:
            name = mood_name(em)
            w = mood_weight(em)
            if w is None:
                continue
            if name in MOOD_POSITIVE:
                e_val.append(("pos", w))
            elif name in MOOD_NEGATIVE:
                e_val.append(("neg", w))
        if not e_val:
            return 0.0
        c_val = []
        for cm in current_moods:
            name = mood_name(cm)
            w = mood_weight(cm)
            if w is None:
                continue
            if name in MOOD_POSITIVE:
                c_val.append(("pos", w))
            elif name in MOOD_NEGATIVE:
                c_val.append(("neg", w))
        if not c_val:
            return 0.0
        matches = [min(ew, cw) for ev, ew in e_val for cv, cw in c_val if ev == cv]
        return round(max(matches), 2) if matches else 0.0

    def _group_map(self, mids, hit_words):
        """按"共享同一把钥匙词 / 同一个锚词"把候选并成一族（并查集），返回 {id: 族代表}。
        2026-10-18 席位去冗余用：同一族（如某地标下 7 条）不许多占席位。
        只认本轮命中的高权重词（命中串里的 `钥匙·` / `锚词·`），普通 tag 不并族——
        否则"暑假/工作"这类宽词会把无关条目强行并成一大族。"""
        parent = {m: m for m in mids}

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        owner = {}
        for m in mids:
            for w in hit_words.get(m, ()) or ():
                if w.startswith("钥匙·") or w.startswith("锚词·"):
                    tok = w.split("·", 1)[1]
                    a = owner.setdefault(tok, m)
                    ra, rb = find(a), find(m)
                    if ra != rb:
                        parent[rb] = ra
        return {m: find(m) for m in mids}

    def _seat_plan(self, ordered, hit_words, all_mids):
        """排好序的候选 → 最终席位（2026-10-18 席位去冗余）。

        规则：同一族每轮最多占 GROUP_CAP 席，族满后让位给别的族；固定 cap 不回填，
        宁可留空位交给词缘邻居（邻居同样受族上限约束）。
        ⇒ 治「提一个词想起一串」；把 GROUP_CAP 调到 LOAD_CAP 即回到"允许同族占满"的旧行为。
        """
        gmap = self._group_map(all_mids, hit_words)
        used, picked = {}, []
        used_events = {}
        for m, _s in ordered:
            if len(picked) >= LOAD_CAP:
                break
            item = self.by_id.get(m) or {}
            ek = str(item.get("event_key") or "").strip()
            if OPT.get("event_cap", True) and ek and used_events.get(ek):
                continue
            g = gmap.get(m, m)
            if used.get(g, 0) >= GROUP_CAP:
                continue
            used[g] = used.get(g, 0) + 1
            if ek:
                used_events[ek] = True
            picked.append(m)
        return picked, gmap, used

    def _tag_weight(self, t: str) -> int:
        """普通 tag 分值（2026-10-18 稀有度加成）：
        单字词 / 高频泛词 / 挂载 ≥2 条 → 1 分；只此一条挂载 → 3 分（与 keys 同权）。
        挂载数来自 word_index（keys+tags 合并计），热重载后自动跟着变。"""
        try:
            if not t or len(t) < 2:
                return TAG_W
            generic = GENERIC_TAGS | STRICT_GENERIC_TAGS if OPT.get("generic_guard", True) else GENERIC_TAGS
            if t in generic:
                return TAG_W
            n = len(self.word_index.get(t, ()))
            return TAG_RARE_W if n <= 1 else TAG_W
        except Exception:
            log.warning("[_tag_weight] 静默异常（原 except: pass）", exc_info=True)
            return TAG_W

    # ---------------- v4 辅助（默认关闭时旧路径不调用） ----------------

    @staticmethod
    def _asof_dt(as_of=None) -> datetime:
        if isinstance(as_of, datetime):
            return as_of
        s = str(as_of or "").strip()
        if not s:
            return local_now()
        for fmt, n in (("%Y-%m-%d %H:%M:%S", 19), ("%Y-%m-%d", 10), ("%Y-%m", 7)):
            try:
                return datetime.strptime(s[:n], fmt)
            except Exception:
                continue
        return local_now()

    @staticmethod
    def _parse_dt(v):
        s = str(v or "").strip()
        if not s:
            return None
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
            try:
                return datetime.strptime(s[:19], fmt)
            except Exception:
                continue
        return None

    def _is_active(self, m: dict, as_of=None, intent="current") -> bool:
        """过期 / 已完成 / pending 到期 / as_of 不符 → 不参与。

        2026-12-07：完成态分意图。
        - current：done/expired/已 resolved/日程已过窗口 → 不召回，防止旧事当现在；
        - status：允许完成态进来，由 _render 只给一句“已结束/已恢复”；
        - history：允许完成态进来，按往事讲来龙去脉。
        """
        now = self._asof_dt(as_of)
        st = str(m.get("status") or "").strip().lower()
        mid = str(m.get("id") or "")
        # 第二阶段：冲突/取代/有效期口径（不改变打分与既有 expire/due 规则）
        if m.get("disputed") is True:
            return False
        if str(m.get("superseded_by") or "").strip():
            return intent == "history"
        _qdate = now.strftime("%Y-%m-%d") if hasattr(now, "strftime") else str(now)[:10]
        _vf = str(m.get("valid_from") or "").strip()
        if _vf and len(_vf) >= 10 and _qdate < _vf[:10]:
            return False
        _vt = str(m.get("valid_to") or "").strip()
        if _vt and len(_vt) >= 10 and _qdate > _vt[:10]:
            return intent in ("history", "status")
        life = self._life.get(mid) or {}
        completed, comp_at = False, None
        life_completed = False
        # 1) 链条阶段优先：resolved / closed / 日程 after 之后
        phase = str(life.get("phase") or "")
        if phase == "resolved" or (phase == "closed"
                                   and str(life.get("type") or "") == "state"):
            completed = life_completed = True
            comp_at = (self._parse_dt(life.get("resolved_at"))
                       or self._parse_dt(life.get("closed_at")))
        elif phase in ("after", "closed") and str(life.get("type") or "") == "scheduled":
            completed = life_completed = True
            try:
                d = datetime.strptime(str(life.get("when") or "")[:10], "%Y-%m-%d")
                comp_at = d + timedelta(days=1)
            except Exception:
                comp_at = None
        # 2) 节点自己的 status / expire / pending 到期
        if st in ("done", "cancelled", "完成", "已完成"):
            completed = True
        if st == "expired":
            settled = str(m.get("settled_at") or "").strip()
            if settled:
                comp_at = self._parse_dt(settled)
                completed = True
                if comp_at is not None and now < comp_at:
                    # 结算前仍按 pending 看；但 pending 自己的 due 已经过去，就仍不活跃。
                    due = str(m.get("due") or "").strip()
                    try:
                        completed = bool(due) and datetime.strptime(
                            due[:10], "%Y-%m-%d").date() < now.date()
                    except Exception:
                        completed = False
            else:
                completed = True
        exp = str(m.get("expire_at") or "").strip()
        if exp:
            try:
                exp_at = datetime.strptime(exp, "%Y-%m-%d %H:%M:%S")
                if exp_at <= now:
                    completed = True
                    comp_at = comp_at or exp_at
            except Exception:
                pass
        if st == "pending" and m.get("due"):
            try:
                due_d = datetime.strptime(str(m.get("due"))[:10], "%Y-%m-%d").date()
                if due_d < now.date():
                    completed = True
                    comp_at = comp_at or datetime.combine(due_d, datetime.min.time())
            except Exception:
                pass
        # 完成时间晚于 as_of = 当时还没完成，按历史视图放行
        if completed and life_completed and comp_at is not None and now < comp_at:
            completed = False
        if completed:
            return intent in ("history", "status")
        # 3) 原有 as_of 过滤：未来才发生的条目不能提前召回
        a = str(m.get("as_of") or "").strip()
        q = now.strftime("%Y-%m-%d")
        if a:
            if len(a) == 4 and q[:4] < a:
                return False
            if len(a) == 7 and q[:7] < a:
                return False
            if len(a) >= 10 and q < a[:10]:
                return False
        return True

    def _live_field_index(self, as_of=None, intent="current"):
        """倒排的“当前活跃”视图：daily 过期 / 已完成 / pending 到期 → 不进候选。
        不直接改 self.field_index，保证 recall_detail(as_of=历史日期) 还能用全量索引。"""
        if not OPT["inverted"]:
            return self.field_index
        dead = {str(m.get("id")) for m in self.items
                if not self._is_active(m, as_of=as_of, intent=intent)}
        if not dead:
            return self.field_index
        out = {}
        for w, mids in self.field_index.items():
            keep = {mid for mid in mids if mid not in dead}
            if keep:
                out[w] = keep
        return out

    def _candidate_items(self, text: str, canon: str, as_of=None, intent="current"):
        """v4 倒排粗捞；inverted 关时等价于全表。"""
        if not OPT["inverted"]:
            return list(self.items)
        idx = self._live_field_index(as_of=as_of, intent=intent)
        ids = set()
        for term, mids in idx.items():
            if term and (term in text or term in canon):
                ids |= mids
        return [m for m in self.items if m.get("id") in ids]

    def _shared_factor(self, m: dict, as_of=None) -> float:
        """shared 的时间降权：只乘弱线索，不碰 keys/anchors。"""
        if str(m.get("kind") or "") != "shared" and str(m.get("type") or "") != "A":
            return 1.0
        a = str(m.get("as_of") or "").strip()
        if not a:
            return 1.0
        try:
            if len(a) == 4:
                d = datetime(int(a), 1, 1)
            elif len(a) == 7:
                d = datetime.strptime(a, "%Y-%m")
            else:
                d = datetime.strptime(a[:10], "%Y-%m-%d")
        except Exception:
            return 1.0
        days = max(0.0, (self._asof_dt(as_of) - d).total_seconds() / 86400.0)
        return 0.5 ** (days / float(HALF_LIFE_DAYS))

    def _kind_prior(self, mid: str, as_of=None) -> int:
        """kind 先验只用于同分排序，不加分；刚发生的 daily 同分优先。"""
        m = self.by_id.get(mid) or {}
        if str(m.get("kind") or "") != "daily":
            return 0
        a = str(m.get("as_of") or "").strip()
        if not a:
            return KIND_PRIOR["daily"]
        try:
            d = datetime.strptime(a[:10], "%Y-%m-%d")
            if (self._asof_dt(as_of) - d).days <= 7:
                return 2
        except Exception:
            pass
        return KIND_PRIOR["daily"]

    @staticmethod
    def _owner_query_compatible(item, text) -> bool:
        """粗粒度主客过滤：他明确问“你买的/你戴的那顶”，不要把她的同名帽子补进来。
        只处理最清楚的一种口型；带“给我/送我”时不动，避免把“你买给我的”误杀。"""
        owners = item.get("object_owners") or {}
        low = str(text or "")
        if not low or not owners:
            return True
        if "给我" in low or "送我" in low:
            return True
        for obj, owner in owners.items():
            o = str(obj or "").strip()
            if o and o in low and str(owner) == "she":
                if re.search(r"你(?:自己)?(?:买|戴|挑|选|拿|弄)(?:的|了|那)", low):
                    return False
        return True

    def _has_specific_hit(self, item, text, canon) -> bool:
        """自动入网节点专用：是否存在钥匙/锚词/非泛 tag 的内容线索。

        2026-12-06 增长实验：历史对话批量入网后，``origin=auto`` 的节点常带
        “晚上/抱紧/零食/安排”这类日常泛 tag；单靠这些泛词命中不应开门，
        否则记忆越多，闲聊越容易被旧事抢占。旧手工节点不走这条限制。
        """
        if not OPT.get("auto_guard", True):
            return True
        if not OPT.get("all_specific_guard", True):
            if str(item.get("origin") or "") != "auto":
                return True
        for k in item.get("keys") or []:
            k = str(k or "")
            if not k or not (k in text or k in canon):
                continue
            weak = (OPT.get("generic_guard", True)
                    and ((len(k) == 1 and k in GENERIC_SINGLE_CHAR_KEYS)
                         or k in GENERIC_MULTI_KEYS))
            if not weak:
                return True
        for a in item.get("anchors") or []:
            a = str(a or "")
            if a and (a in text or a in canon):
                return True
        generic = GENERIC_TAGS | (STRICT_GENERIC_TAGS if OPT.get("generic_guard", True) else set())
        for o in item.get("objects") or []:
            o = str(o or "")
            if o and o not in generic and (o in text or o in canon):
                return True
        for p in item.get("places") or []:
            p = str(p or "")
            if p and len(p) >= 2 and p not in generic and (p in text or p in canon):
                return True
        for t in item.get("tags") or []:
            t = str(t or "")
            if (len(t) >= 2 and t not in generic
                    and len(self.word_index.get(t, ())) <= 2
                    and (t in text or t in canon)):
                return True
        return False

    def _score_v4(self, item: dict, text: str, canon: str, current_mood=None,
                  as_of=None, current_env=None):
        """v4 权重表：keys/anchors/专属 3；objects/actions 2（保护降 1）；
        places/普通 tags 1；环境/cue 各 +1；情绪按匹配强度 +0~1，只在已有分数上叠加。"""
        score = 0.0
        hits = []
        seen = set()

        def add(term, points, prefix):
            nonlocal score
            if not term or term in seen:
                return
            seen.add(term)
            score += points
            hits.append(prefix + term)

        for k in item.get("keys") or []:
            k = str(k or "")
            if k and (k in text or k in canon):
                weak_key = (OPT.get("generic_guard", True)
                            and ((len(k) == 1 and k in GENERIC_SINGLE_CHAR_KEYS)
                                 or k in GENERIC_MULTI_KEYS))
                add(k, TAG_W if weak_key else V4_KEY_W, "钥匙·")
        for a in item.get("anchors") or []:
            a = str(a or "")
            if a and (a in text or a in canon):
                add(a, V4_KEY_W, "锚词·")
        weak_factor = self._shared_factor(item, as_of)
        for t in item.get("tags") or []:
            t = str(t or "")
            if not t or not (t in text or t in canon):
                continue
            if t in ANCHOR_WORDS:
                add(t, V4_KEY_W, "锚词·")
            elif len(t) >= 2 and t not in GENERIC_TAGS and t not in (STRICT_GENERIC_TAGS if OPT.get("generic_guard", True) else set()) and len(self.word_index.get(t, ())) <= 1:
                add(t, V4_KEY_W, "专属·")
            else:
                add(t, V4_WEAK_W * weak_factor, "联想·")

        def object_weight(t):
            if not t or len(t) < 2 or t in GENERIC_TAGS:
                return V4_OBJECT_GENERIC_W
            n = len((self.field_index if OPT["inverted"] else self.word_index).get(t, ()))
            return V4_OBJECT_GENERIC_W if n >= 5 else V4_OBJECT_W

        for field, prefix in (("objects", "物件·"), ("actions", "动作·")):
            for t in item.get(field) or []:
                t = str(t or "")
                if t and (t in text or t in canon):
                    add(t, object_weight(t) * weak_factor, prefix)
        for t in item.get("places") or []:
            t = str(t or "")
            if t and (t in text or t in canon):
                add(t, V4_WEAK_W * weak_factor, "地点·")

        # cues / 环境：只在已有分数上 +1，且每类每轮最多一次
        cue_hit = False
        for c in item.get("cues") or []:
            c = str(c or "").strip()
            if c and (c in text or c in canon):
                cue_hit = True
                break
        if cue_hit and score > 0:
            score += V4_BONUS
            hits.append("cue·重叠")
        env_hit = False
        if current_env:
            envs = item.get("environments") or []
            for e in envs:
                e = str(e or "")
                if e and e in str(current_env):
                    env_hit = True
                    break
        if env_hit and score > 0:
            score += V4_BONUS
            hits.append("环境·匹配")
        mood_match = self._mood_match(item.get("mood") or [], current_mood or [])
        if score > 0 and mood_match > 0:
            score += V4_BONUS * mood_match
            hits.append("情绪·同频")
        return round(score, 2), hits

    def _score(self, item: dict, text: str, canon: str, current_mood=None,
               as_of=None, current_env=None):
        """单条凑分。返回 (score, 命中词展示列表)。原文/折算文本任一命中即计分。
        keys 固定 3 分；tags 中锚词（系列主词）3 分=泛召回，专属词（只挂 1 条）3 分，
        其余 1 分。情绪共振：current_mood 非空且与条目 mood 同效价时按 weight 加 0~1 分（仅在 base>0 上叠加）。"""
        if OPT["weights"]:
            return self._score_v4(item, text, canon, current_mood=current_mood,
                                  as_of=as_of, current_env=current_env)
        score, hits = 0, []
        for k in item.get("keys") or []:
            k = str(k) if k else ""
            if k and (k in text or k in canon):
                # 单字 key 里只有“冷/鱼/背/雪”等泛感受高危字收紧为 1 分；
                # 普通短标识（测试/代码里的甲乙丙丁）仍是钥匙词 3 分。
                weak_key = (OPT.get("generic_guard", True)
                            and ((len(k) == 1 and k in GENERIC_SINGLE_CHAR_KEYS)
                                 or k in GENERIC_MULTI_KEYS))
                score += TAG_W if weak_key else KEY_W
                hits.append("钥匙·" + k)
        for t in item.get("tags") or []:
            t = str(t) if t else ""
            if t and (t in text or t in canon):
                if t in ANCHOR_WORDS:
                    score += ANCHOR_W
                    hits.append("锚词·" + t)
                else:
                    w = self._tag_weight(t)
                    score += w
                    hits.append(("专属·" if w == TAG_RARE_W else "联想·") + t)
        # 情绪共振：仅在有命中（score>0）时叠加，不凭空开门
        mood_match = self._mood_match(item.get("mood") or [], current_mood or [])
        if score > 0 and mood_match > 0:
            score += MOOD_BOOST * mood_match
            hits.append("情绪·同频")
        return round(score, 2), hits

    def _window_sum(self, mem_id: str) -> int:
        if OPT["heat4"]:
            rows = list(self.window)[-V4_HEAT_WINDOW:]
            total = 0.0
            for i, row in enumerate(reversed(rows)):
                w = V4_HEAT_WEIGHTS[i] if i < len(V4_HEAT_WEIGHTS) else V4_HEAT_WEIGHTS[-1]
                total += float(row["hits"].get(mem_id, 0)) * w
            return round(total, 2)
        return sum(row["hits"].get(mem_id, 0) for row in self.window)

    def _class_half_life(self, mem_id: str) -> float:
        """B4：按条目类别取半衰期。约定(pending) > A 类共同经历 > B 类单方日常。
        只喂给 _recency_weight 做排序，不参与门槛。"""
        if not OPT["half_life_by_type"]:
            return HALF_LIFE_DAYS
        m = self.by_id.get(mem_id) or {}
        cls = ("pending" if m.get("status") == "pending"
               else (str(m.get("type") or "") or derive_type(m.get("kind")) or "A"))
        return HALF_LIFE_BY_CLASS.get(cls, HALF_LIFE_DAYS)

    def _in_cooldown(self, mem_id: str) -> bool:
        """D3-②：这条记忆是否在冷却期内（距上次注入 < COOLDOWN_HOURS 小时）。"""
        st = self.stats.get(mem_id) or {}
        ts = st.get("last_loaded_ts")
        if not ts:
            return False
        try:
            return (time.time() - float(ts)) < COOLDOWN_HOURS * 3600.0
        except (TypeError, ValueError):
            return False

    def _links_of(self, mem_id: str) -> list:
        """C4：取条目的 links 邻居 id（兼容 [{rel,to}] 与 [id,...] 两种写法）。"""
        out = []
        for l in (self.by_id.get(mem_id) or {}).get("links") or []:
            if isinstance(l, dict):
                tid = str(l.get("to") or "")
            else:
                tid = str(l or "")
            if tid and tid in self.by_id and tid != mem_id:
                out.append(tid)
        return out

    def _reinforce_hit(self, mid: str, words) -> None:
        """命中强化记账（唯一入口：hit_rounds +1、last_hit_ts 刷新、last_words 留痕）。
        2026-12-25 起默认 heat_on_use=True：只有回复实际用上（mark_consumed）才调用这里；
        注入候选但没用上不计热度。words 兼容 "key·词" 与裸词两种格式。"""
        st = self.stats.setdefault(mid, {"hit_rounds": 0, "loaded": 0, "last_words": []})
        st["hit_rounds"] = int(st.get("hit_rounds", 0)) + 1
        st["last_hit_ts"] = time.time()
        _parsed = []
        for w in (words or []):
            s = str(w)
            _parsed.append(s.split("·", 1)[1] if "·" in s else s)
        st["last_words"] = (list(st.get("last_words") or []) + _parsed)[-8:]

    def _recency_weight(self, mem_id: str) -> float:
        """时效衰减权重：hit_rounds × 0.5^(距上次命中天数/半衰期)。
        旧 state 无 last_hit_ts → 0（等同现状=纯随机 tiebreaker）。
        仅作同分 tiebreaker，不改变门槛/打分本身。"""
        st = self.stats.get(mem_id)
        if not st:
            return 0.0
        rounds = int(st.get("hit_rounds", 0))
        if rounds <= 0:
            return 0.0
        ts = st.get("last_hit_ts")
        if not ts:
            return 0.0
        try:
            days = (time.time() - float(ts)) / 86400.0
        except (TypeError, ValueError):
            return 0.0
        if days < 0:
            days = 0  # 时钟回拨保护
        return rounds * (0.5 ** (days / self._class_half_life(mem_id)))

    def _touch_session(self, when: datetime):
        """按“相邻消息 >6 小时或跨天”切会话；进程重启沿用 state 里的会话号。"""
        try:
            if not self._daily_session_id:
                self._daily_session_id = f"{when:%Y%m%d%H%M%S}-{self._daily_seq}"
            elif self._last_msg_at is not None:
                gap = (when - self._last_msg_at).total_seconds()
                if gap > 6 * 3600 or when.date() != self._last_msg_at.date():
                    self._daily_seq += 1
                    self._daily_session_id = f"{when:%Y%m%d%H%M%S}-{self._daily_seq}"
                    self._daily_recorded.clear()
            self._last_msg_at = when
            self._session_dirty = True
        except Exception:
            log.warning("[记忆网络] 会话切分失败（不影响聊天）", exc_info=True)

    def _daily_ledger_path(self) -> Path | None:
        try:
            if self.net_path:
                return Path(self.net_path).parent / "daily_sessions.json"
        except Exception:
            return None
        return None

    def _record_daily_session(self, mid: str, words):
        """daily 强命中且 ≥2 类独立线索 → 记一次“会话强命中”，供生命周期延长 expire_at。"""
        try:
            if not self._daily_session_id:
                return
            kinds = {str(w).split("·", 1)[0] for w in (words or []) if str(w).strip()}
            if len(kinds) < 2:
                return
            key = (mid, self._daily_session_id)
            if key in self._daily_recorded:
                return
            lp = self._daily_ledger_path()
            if not lp:
                return
            data = {}
            if lp.exists():
                try:
                    data = json.loads(lp.read_text(encoding="utf-8"))
                except Exception:
                    data = {}
            if not isinstance(data, dict):
                data = {}
            rec = data.setdefault(mid, {})
            sessions = list(rec.get("sessions") or [])
            if self._daily_session_id not in sessions:
                sessions.append(self._daily_session_id)
            rec["sessions"] = sessions[-30:]
            rec["last_at"] = local_now().strftime("%Y-%m-%d %H:%M:%S")
            _atomic_write_json(lp, data)
            self._daily_recorded.add(key)
        except Exception:
            log.warning("[记忆网络] daily 会话记录失败（不影响聊天）", exc_info=True)

    # ---------------- 2026-12-25 混合召回 Phase1（BM25 正文 + 旧词表 + 锚词） ----------------
    def _hybrid_evaluate(self, text, cur, when, intent):
        """在活跃且归属兼容的条目上跑混合召回；未开启/引擎缺失/异常 → None（调用方回旧逻辑）。"""
        if not OPT.get("hybrid", True) or getattr(self, "_hybrid", None) is None:
            return None
        try:
            eligible = [m["id"] for m in self.items
                        if self._is_active(m, as_of=when, intent=intent)
                        and self._owner_query_compatible(m, text)]
            kw_strong = {mid for mid, s in cur.items() if s >= THRESH}
            return self._hybrid.evaluate(text, kw_scores=cur, kw_strong=kw_strong,
                                         eligible_ids=eligible)
        except Exception as e:
            log.warning(f"[记忆网络] 混合召回计算失败，回退旧词表: {e}")
            return None

    def _on_user_message_hybrid(self, hres, cur, hit_words, when, intent):
        """混合召回的正式聊天路径：只由混合结果决定 picked，其余 loaded/冷却/统计/渲染沿用旧逻辑。"""
        try:
            cooled = []

            def _is_explicit_hit(c):
                """只有明确点了 key / 锚词（钥匙·、锚词·）才豁免跨会话冷却。
                2026-12-25 修：原先按 cur 分数 ≥ THRESH+2 豁免，但“被窝/心跳”这类
                场景专属 tag + 情绪同频也能凑到 9 分以上，导致昨晚同类场景的回忆
                绕过冷却再次注入、被模型当成当前刚发生。"""
                mid = c["id"]
                if c.get("anchor"):
                    return True
                for w in (hit_words.get(mid) or []):
                    sw = str(w)
                    if sw.startswith("钥匙·") or sw.startswith("锚词·"):
                        return True
                return False

            def _skip(c):
                mid = c["id"]
                if mid in self.loaded:
                    return True
                if OPT["cooldown"] and self._in_cooldown(mid) and not _is_explicit_hit(c):
                    cooled.append(mid)
                    return True
                return False

            chosen = self._hybrid.pick(hres["ordered"], hres["cap"], skip_fn=_skip)
            if not chosen:
                self._append_trace(self._trace_record(cur, hit_words, [], [], [], cooled))
                self._save_state_if_dirty()
                return ""
            picked = []
            for c in chosen:
                mid = c["id"]
                picked.append(mid)
                # 融合分映射到 3~10 的“展示/追溯分”，仅用于 trace/window 记录，不参与下一轮打分
                s = round(THRESH + float(c["score"]) * 10.0, 2)
                cur[mid] = max(float(cur.get(mid, 0) or 0), s)
                if not hit_words.get(mid):
                    hit_words[mid] = self._hybrid.matched_labels(c)
                m = self.by_id.get(mid) or {}
                if str(m.get("kind") or "") == "daily" and cur[mid] >= THRESH:
                    self._record_daily_session(mid, hit_words.get(mid) or [])
            out_items = []
            for mid in picked:
                self.loaded.add(mid)
                st = self.stats.setdefault(mid, {"hit_rounds": 0, "loaded": 0, "last_words": []})
                st["loaded"] = int(st.get("loaded", 0)) + 1
                st["last_loaded_ts"] = time.time()
                out_items.append(self.by_id[mid])
                log.info(f"[记忆网络·混合] 载入 {mid}（融合分{cur.get(mid)}）命中:{'+'.join(hit_words.get(mid, []))}")
            self._save_state_if_dirty(force=True)
            self.round_seq += 1
            self.last_round = list(picked)
            strong = [(m, cur.get(m, 0)) for m in picked]
            self._append_trace(self._trace_record(cur, hit_words, strong, [], picked, cooled))
            return self._render(out_items, now=when, intent=intent, life=self._life)
        except Exception as e:
            log.warning(f"[记忆网络] 混合召回渲染异常，本轮不注入: {e}")
            return ""

    def _recall_detail_hybrid(self, result, text, cur, hit_words, hres, when, intent):
        """可视化/召回测试专用：把混合候选并入 all_scored，并按混合结果给 picked/prefix。只读不改状态。"""
        try:
            byid = {e["id"]: e for e in result["all_scored"]}
            for c in hres["ordered"]:
                mid = c["id"]
                if mid in byid:
                    e = byid[mid]
                    e["hybrid_admitted"] = True
                    e["hybrid_score"] = round(float(c["score"]) * 100, 1)
                    e["admitted"] = True
                    e["channels"] = c.get("reasons") or []
                else:
                    m = self.by_id.get(mid) or {}
                    e = {
                        "id": mid, "title": m.get("title"), "note": m.get("note"),
                        "who": m.get("who"), "mood": m.get("mood"), "status": m.get("status"),
                        "type": m.get("type"), "score": round(THRESH + float(c["score"]) * 10.0, 2),
                        "hybrid_score": round(float(c["score"]) * 100, 1),
                        "hybrid_admitted": True, "admitted": True,
                        "phase": (self._life.get(mid) or {}).get("phase", ""),
                        "matched": self._hybrid.matched_labels(c),
                        "window_sum": self._window_sum(mid),
                        "channels": c.get("reasons") or [],
                    }
                    result["all_scored"].append(e)
                    byid[mid] = e
            for e in result["all_scored"]:
                if "hybrid_admitted" not in e:
                    e["hybrid_admitted"] = False
                    e["hybrid_score"] = 0.0
                    e["admitted"] = False
            chosen = self._hybrid.pick(hres["ordered"], hres["cap"])
            picked = [c["id"] for c in chosen]
            cmap = {c["id"]: c for c in chosen}
            result["picked"] = [{"id": mid, "title": self.by_id[mid].get("title")} for mid in picked]
            result["strong"] = [{"id": mid, "score": round(float(cmap[mid]["score"]) * 100, 1),
                                 "title": self.by_id[mid].get("title")} for mid in picked]
            result["warmed"] = []
            result["neighbors"] = []
            result["hybrid"] = {
                "enabled": True, "mode": hres.get("mode") or "lexical_bm25_phase1",
                "cap": hres["cap"], "anchors": hres.get("anchors") or [],
                "dense": hres.get("dense", False), "dense_error": hres.get("dense_error", ""),
                "candidates": [{
                    "id": c["id"], "score": round(float(c["score"]) * 100, 1),
                    "bm25": c["bm25"], "bm25_norm": c["bm25_norm"], "bm25_cov": c["bm25_cov"],
                    "strong": c["strong"], "anchor": c["anchor"], "reasons": c["reasons"],
                } for c in hres["ordered"][:15]],
            }
            result["all_scored"].sort(key=lambda e: (
                0 if e["id"] in picked else 1, -float(e.get("hybrid_score") or 0), -float(e.get("score") or 0)))
            out_items = [self.by_id[mid] for mid in picked]
            result["prefix_text"] = self._render(out_items, now=when, intent=intent, life=self._life) if out_items else ""
            return result
        except Exception as e:
            log.warning(f"[记忆网络] 混合召回明细渲染异常，回退旧明细: {e}")
            return result

    def on_user_message(self, text, current_mood=None, now=None, current_env=None) -> str:
        """处理一轮对方消息 → 返回注入前缀文本（无召回/禁用/异常均返回 ''）
        current_mood: 上一轮 LLM 推断的情绪（封闭表内 list）；用于情绪共振加分。
        now: 本轮统一时刻（datetime/date）；不传才回退 local_now()。
             日期标签、pending 到期、as_of 过滤必须共用它，避免跨午夜各取各的。
        """
        try:
            self._maybe_reload()
            if not self.enabled or not self.items:
                return ""
            text = str(text or "").strip()
            if not text:
                return ""
            when = self._asof_dt(now)
            canon = self._canonical(text)
            intent = query_intent(text) if callable(query_intent) else "current"
            self._touch_session(when)

            # 1) 当轮静态凑分
            cur, hit_words = {}, {}
            for m in self._candidate_items(text, canon, as_of=when, intent=intent):
                if not self._is_active(m, as_of=when, intent=intent):
                    continue
                s, words = self._score(m, text, canon, current_mood=current_mood,
                                       as_of=when, current_env=current_env)
                if s > 0 and not self._owner_query_compatible(m, text):
                    continue
                if s > 0 and OPT.get("all_specific_guard", True) and \
                        not self._has_specific_hit(m, text, canon):
                    continue
                if s > 0:
                    cur[m["id"]] = s
                    hit_words[m["id"]] = words

            # P1 daily 回流：强命中（≥门槛）且 ≥2 类独立线索才记会话
            for _mid, _s in cur.items():
                _m = self.by_id.get(_mid) or {}
                if _s >= THRESH and str(_m.get("kind") or "") == "daily":
                    self._record_daily_session(_mid, hit_words.get(_mid) or [])

            # 2) 推进热度窗口（只含对方消息；空轮也推进，让旧热度随轮次自然冷却）
            self.window.append({"t": when.strftime("%m-%d %H:%M"), "hits": dict(cur)})

            # 2b) 2026-12-25 混合召回：BM25 正文 + 旧词表 + 锚词。成功则整条交给混合路径，
            #     关开关/引擎缺失/计算异常 → 返回 None 走下面旧逻辑（逐字回退）。
            hres = self._hybrid_evaluate(text, cur, when, intent)
            if hres is not None:
                return self._on_user_message_hybrid(hres, cur, hit_words, when, intent)

            if OPT["gate"]:
                return self._gate_path(cur, hit_words, current_mood=current_mood,
                                       when=when, intent=intent)

            if not cur:
                self._append_trace(self._trace_record(cur, hit_words, [], [], []))
                self._save_state_if_dirty()
                return ""

            # 命中统计（②联动的使用回流数据：高命中=常青，反复撞不中=新事物候选）
            # last_hit_ts：时效衰减 tiebreaker 用（同分时最近常聊的优先）
            # 2026-12-21 hit_on_pick=True（默认）：不在这一步记账——只记录「当轮直接命中且真正
            # 递出去」的条目（见第 5 步）；弱撞分未入选、词缘/links 补位都不强化。
            # 关掉开关则逐字回旧行为：凡 cur 里有分就记。
            if not OPT.get("heat_on_use", True) and not OPT.get("hit_on_pick", True):
                for mid, words in hit_words.items():
                    self._reinforce_hit(mid, words)

            # 3) 候选：强（当轮 ≥ 门槛）优先；升温（当轮有分但不足，窗口累计 ≥ 门槛）随后
            #    同分平级随机抖动（P4 精神：防总取同一条；同序列条目不固定偏向谁）
            strong, warm, cooled = [], [], []
            for mid, s in cur.items():
                if mid in self.loaded:
                    continue
                # D3-② 跨会话冷却：刚注入过的条目短期内不再当话头递上去。
                # 豁免：当轮分数 ≥ THRESH+2（他指名道姓在提这件事）——冷却不许挡住明确追问。
                if OPT["cooldown"] and s < THRESH + 2 and self._in_cooldown(mid):
                    cooled.append(mid)
                    continue
                if s >= THRESH:
                    strong.append((mid, s))
                elif self._window_sum(mid) >= THRESH:
                    warm.append((mid, self._window_sum(mid)))
            strong.sort(key=lambda x: (-x[1], -self._recency_weight(x[0]), random.random()))
            warm.sort(key=lambda x: (-x[1], -self._recency_weight(x[0]), random.random()))
            if OPT["weights"]:
                strong.sort(key=lambda x: (-x[1], -self._kind_prior(x[0]),
                                           -self._recency_weight(x[0]), x[0]))
                warm.sort(key=lambda x: (-x[1], -self._kind_prior(x[0]),
                                         -self._recency_weight(x[0]), x[0]))
            # 席位去冗余（2026-10-18）：同族不许多占，见 _seat_plan
            _ordered = list(strong)
            _seen = {m for m, _ in _ordered}
            _ordered += [(m, s) for m, s in warm if m not in _seen]
            picked, _gmap, _gused = self._seat_plan(_ordered, hit_words, list(cur))
            _used_events = set()
            for mid in picked:
                ek = str((self.by_id.get(mid) or {}).get("event_key") or "").strip()
                if ek:
                    _used_events.add(ek)

            # 4) 词缘扩散（P4）：仅从强命中条目出发，沿共享 keys/tags 找邻居。
            #    - 邻居当轮自身须 ≥1 分（他话里确实蹭到了该词），防纯话题链漫游硬 cue
            #    - 排序按「共享稀有词数」：稀有度=1/挂载该词的条目数（区分度高的词连边更可信）
            #    - 完全平级时随机；总数受 NEIGHBOR_CAP 与总 cap 剩余位双重约束（P3）
            if len(picked) < LOAD_CAP and strong:
                strong_words = set()
                for mid, _ in strong:
                    for w in list(self.by_id[mid].get("keys") or []) + \
                              list(self.by_id[mid].get("tags") or []):
                        if w:
                            strong_words.add(str(w))
                neighbor_rank = {}  # id -> [稀有度累加, 当轮分]
                for nb in cur:
                    if nb in self.loaded or nb in picked:
                        continue
                    nb_words = {str(w) for w in
                                (list(self.by_id[nb].get("keys") or []) +
                                 list(self.by_id[nb].get("tags") or [])) if w}
                    shared = nb_words & strong_words
                    if not shared:
                        continue
                    rare = sum(1.0 / max(1, len(self.word_index.get(w, ())))
                               for w in shared)
                    neighbor_rank[nb] = [rare, cur[nb]]
                room = LOAD_CAP - len(picked)
                nbs = sorted(neighbor_rank.items(),
                             key=lambda kv: (-kv[1][0], -kv[1][1], random.random()))
                # 邻居也受族上限约束：族已满的不再补位（2026-10-18 席位去冗余）
                _nb_n = 0
                for nb, _ in nbs:
                    if _nb_n >= min(NEIGHBOR_CAP, room):
                        break
                    nb_ek = str((self.by_id.get(nb) or {}).get("event_key") or "").strip()
                    if OPT.get("event_cap", True) and nb_ek and nb_ek in _used_events:
                        continue
                    _g = _gmap.get(nb, nb)
                    if _gused.get(_g, 0) >= GROUP_CAP:
                        continue
                    _gused[_g] = _gused.get(_g, 0) + 1
                    if nb_ek:
                        _used_events.add(nb_ek)
                    _nb_n += 1
                    picked.append(nb)

            # 4b) links 一跳扩散（C4，2026-11-10）：沿人工/联想批处理建立的显式关系补位。
            #     - 只从本轮已入选的条目出发，只补剩余席位，单轮上限 LINK_SLOT_CAP
            #     - ⛔ 不给门槛加分：links 是"补位通道"，不是"开门通道"
            #     - 邻居当轮自身须 ≥1 分（nb in cur，他话里确实蹭到该条目的词）才补，
            #       对齐 P4 词缘扩散纪律，防纯关系链漫游硬 cue（2026-11-11 修：
            #       防晒对话沿某事件链把无关的旧事补进第 3 席）。
            if OPT["links"] and picked:
                room = LOAD_CAP - len(picked)
                linked = []
                for mid in list(picked):
                    for nb in self._links_of(mid):
                        if nb in self.loaded or nb in picked or nb in cooled:
                            continue
                        if nb not in cur:
                            continue
                        if OPT["cooldown"] and self._in_cooldown(nb):
                            cooled.append(nb)
                            continue
                        nb_ek = str((self.by_id.get(nb) or {}).get("event_key") or "").strip()
                        if OPT.get("event_cap", True) and nb_ek and nb_ek in _used_events:
                            continue
                        if nb not in linked:
                            linked.append(nb)
                for nb in linked[:max(0, min(LINK_SLOT_CAP, room))]:
                    nb_ek = str((self.by_id.get(nb) or {}).get("event_key") or "").strip()
                    if OPT.get("event_cap", True) and nb_ek and nb_ek in _used_events:
                        continue
                    if nb_ek:
                        _used_events.add(nb_ek)
                    picked.append(nb)
                    log.info(f"[记忆网络] links 补位 {nb}（自 {list(picked)[-2] if len(picked) > 1 else '-'}）")

            # 5) 登记"本会话已载"+ 载入统计，落盘
            if not picked:
                self._append_trace(self._trace_record(cur, hit_words, strong, warm, [], cooled))
                self._save_state_if_dirty()
                return ""
            out_items = []
            # 2026-12-21 hit_on_pick：只给「直接命中（strong/warm）且真正递出去」的条目记命中；
            # 词缘/links 补位进来的只是顺手想起，不算命中（防误强化越召越牢）。
            _direct_ids = {m for m, _ in strong} | {m for m, _ in warm}
            for mid in picked:
                self.loaded.add(mid)
                st = self.stats.setdefault(mid, {"hit_rounds": 0, "loaded": 0, "last_words": []})
                st["loaded"] = int(st.get("loaded", 0)) + 1
                st["last_loaded_ts"] = time.time()   # D3-② 冷却起算点
                # 2026-12-25 heat_on_use=True（默认）：注入时一律不记热度，等回复定稿后由 mark_consumed
                # 只给真用上的条目记 hit_rounds / last_hit_ts；关掉 heat_on_use 才走旧 hit_on_pick 口径。
                if not OPT.get("heat_on_use", True) and OPT.get("hit_on_pick", True) and mid in _direct_ids:
                    self._reinforce_hit(mid, hit_words.get(mid))
                out_items.append(self.by_id[mid])
                log.info(f"[记忆网络] 载入 {mid}（当轮{cur.get(mid, 0)}分/"
                         f"窗口{self._window_sum(mid)}分）命中:{'+'.join(hit_words.get(mid, []))}")
            self._save_state_if_dirty(force=True)

            # 6) 渲染注入块
            self.round_seq += 1
            self.last_round = list(picked)
            self._append_trace(self._trace_record(cur, hit_words, strong, warm, picked, cooled))
            return self._render(out_items, now=when, intent=intent, life=self._life)
        except Exception as e:
            log.warning(f"[记忆网络] 检索异常，本轮静默不注入: {e}")
            return ""

    def _gate_path(self, cur, hit_words, current_mood=None, when=None, intent="current"):
        """v4 闸门：≥3 speakable（≤3 条）；1~2 silent（≤1 条，不登记 loaded，
        独立短冷却）；只有环境词/cue 时 cur 为空，返回 none。
        when: 本轮统一时刻；日期标签用它，避免跨午夜漂移。"""
        if not isinstance(when, datetime):
            when = self._asof_dt(when)
        self.silent_round += 1
        strong, cooled = [], []
        for mid, s in cur.items():
            if mid in self.loaded:
                continue
            if OPT["cooldown"] and s < THRESH + 2 and self._in_cooldown(mid):
                cooled.append(mid)
                continue
            if s >= THRESH:
                strong.append((mid, s))
        strong.sort(key=lambda x: (-x[1], -self._kind_prior(x[0]), x[0]))
        picked = []
        if strong:
            picked, _gmap, _gused = self._seat_plan(strong, hit_words, [m for m, _ in strong])
            picked = picked[:V4_SPEAK_CAP]
        if picked:
            out_items = []
            for mid in picked:
                self.loaded.add(mid)
                st = self.stats.setdefault(mid, {"hit_rounds": 0, "loaded": 0, "last_words": []})
                st["loaded"] = int(st.get("loaded", 0)) + 1
                st["last_loaded_ts"] = time.time()
                if not OPT.get("heat_on_use", True) and OPT.get("hit_on_pick", True):
                    self._reinforce_hit(mid, hit_words.get(mid))   # 闸门路径：旧口径回退
                out_items.append(self.by_id[mid])
            self.round_seq += 1
            self.last_round = list(picked)
            self._save_state_if_dirty(force=True)
            self._append_trace(self._trace_record(cur, hit_words, strong, [], picked, cooled))
            return self._render(out_items, now=when, intent=intent, life=self._life)

        # 无 speakable：1~2 分最多挑 1 条 silent；不登记 loaded。
        silent_cands = []
        for mid, s in cur.items():
            if mid in self.loaded or s < 0 or s >= THRESH:
                continue
            if mid in cooled:
                continue
            st = self.stats.get(mid) or {}
            last = st.get("last_silent_round")
            if last is not None and (self.silent_round - int(last)) < SILENT_COOLDOWN_ROUNDS:
                continue
            silent_cands.append((mid, s))
        silent_cands.sort(key=lambda x: (-x[1], x[0]))
        silent = silent_cands[:V4_SILENT_CAP]
        if not silent:
            self._append_trace(self._trace_record(cur, hit_words, [], [], [], cooled))
            self._save_state_if_dirty()
            return ""
        for mid, _ in silent:
            st = self.stats.setdefault(mid, {"hit_rounds": 0, "loaded": 0, "last_words": []})
            st["last_silent_round"] = self.silent_round
        self.round_seq += 1
        self._append_trace(self._trace_record(cur, hit_words, [], [], [], cooled, silent=silent))
        self._save_state_if_dirty(force=True)
        return self._render_silent([self.by_id[mid] for mid, _ in silent])

    @staticmethod
    def _render_silent(items) -> str:
        """silent 只给语气标签，不给内容；不作为话头。"""
        lines = ["[回忆备用·她想起的往事｜只按这个语气说话，别提这件事本身]"]
        for m in items:
            mo = mood_brief(m.get("mood") or []) or "平"
            lines.append(f"[仅语气·{m.get('title') or m.get('id')}｜语气:{mo}]"
                         "（只按这个语气说话，别提这件事本身）")
        return rel_date_tag("\n".join(lines), replace=True)

    @staticmethod
    def _event_datetime(m: dict):
        """从 source 的事件 id 里取回发生时刻；没有就返回 None。
        source 形如 evt:2026-12-02:19:47:1。老条目可能只有日期，不硬造时间。"""
        srcs = m.get("source") or []
        if isinstance(srcs, str):
            srcs = [srcs]
        cands = []
        for s in srcs:
            hit = _SOURCE_EVT_RE.search(str(s))
            if not hit:
                continue
            try:
                cands.append(datetime.strptime(
                    f"{hit.group(1)} {hit.group(2)}:{hit.group(3)}", "%Y-%m-%d %H:%M"))
            except Exception:
                continue
        if not cands:
            return None
        a = str(m.get("as_of") or "").strip()[:10]
        same_day = [d for d in cands if not a or d.date().isoformat() == a]
        return max(same_day or cands)

    @staticmethod
    def _time_period(hour: int) -> str:
        return ("凌晨" if hour < 5 else
                "早上" if hour < 9 else
                "上午" if hour < 12 else
                "中午" if hour < 14 else
                "下午" if hour < 18 else
                "晚上")

    @staticmethod
    def _relative_elapsed(secs: int) -> str:
        if secs < 60:
            return "刚刚"
        if secs < 3600:
            return f"{max(1, secs // 60)}分钟前"
        return f"约{int(secs / 3600 + 0.5)}小时前"

    @staticmethod
    def _temporal_label(m: dict, today=None, now=None) -> str:
        """把 as_of 变成相对词：今天/昨天/前天/大前天/前几天/上星期/前几周/
        上个月/几个月前/半年前/一年前/几年前；只给非 pending 的往事用。
        同一天额外给“今天下午 15:00（约6小时前）”，靠 source 事件 id 的原始时刻；
        跨午夜但过去不超过 6 小时的，也给“昨晚 23:40（50分钟前）”；
        source 只有日期就不补时刻。存储侧 as_of 仍是绝对日期。
        today/now 可传 date/datetime；不传才回退本机当前时间。"""
        a = str(m.get("as_of") or "").strip()
        if len(a) < 10:
            return ""
        try:
            d = datetime.strptime(a[:10], "%Y-%m-%d").date()
        except Exception:
            return ""
        if now is None:
            now = local_now()
        elif not isinstance(now, datetime):
            now = datetime.combine(now, local_now().time())
        if today is None:
            today = now.date()
        elif isinstance(today, datetime):
            today = today.date()
        days = (today - d).days
        ev = MemoryNetwork._event_datetime(m)
        if ev is not None and ev.date() == d:
            hm = ev.strftime("%H:%M")
            period = MemoryNetwork._time_period(ev.hour)
            if days == 0:
                if ev > now:
                    return f"今天{period} {hm}"
                secs = int((now - ev).total_seconds())
                # 同一天但已超过 12 小时，不再硬算“约N小时前”；时段+钟点已够清楚
                rel = MemoryNetwork._relative_elapsed(secs) if secs <= 12 * 3600 else ""
                return f"今天{period} {hm}" + (f"（{rel}）" if rel else "")
            if days == 1 and ev <= now:
                secs = int((now - ev).total_seconds())
                # 跨午夜但实际只过去几小时：仍按“昨晚/昨天+时段”给精确时刻
                if secs <= 6 * 3600:
                    day_label = "昨晚" if period == "晚上" else "昨天" + period
                    return f"{day_label} {hm}（{MemoryNetwork._relative_elapsed(secs)}）"
        return coarse_relative_day(days)

    @staticmethod
    def _render(items, today=None, now=None, intent="current", life=None) -> str:
        """块级注入：统一块头 + 每条 [回忆·标题] / [约定·未完成·标题] / [已结束·标题] + note
        today/now: 本轮统一时刻；日期标签必须用它，不能各条各取当前日。
        now 同时用于同日回忆的“今天下午 15:00（约6小时前）”。
        intent: current/status/history；life: 链条生命周期快照，用于标“已结束”而不改事实。
        块头（2026-09-10 Q5 加"当下优先"：检索分不清邀约vs怀旧，把出口判断交给主模型——
        他在约/说当下事时先接住当下，旧地重游或他主动提起往事才带一句；治某地标/某活动式泛召回硬cue）。
        pending 脚注（Q2）：提醒约定没成行→给准话/态度，但别说成已发生（守时态）。
        """
        life = life or {}
        lines = ["[回忆备用·她想起的往事｜有由头才自然带出，别照念；"
                 "他在约你或聊当下要做的事时先接住当下，只有旧地重游、或他主动提起往事，才一句带过]"]
        if OPT.get("compact_frame", True):
            # 2026-12-25：note 已统一为「我=角色 / 他=对方」，块头压成短版（原长版保留在 else 分支）
            if OPT.get("event_frame", True):
                lines.append("（块里“我”是角色、“他”是他；只取因果和态度，别复述原句；"
                             "他把自己的事说成他做的，先纠正再答；物件按括号归属；"
                             "他问哪一件就答哪一件；没写的位置、东西在哪别编）")
            if OPT.get("temporal_frame", True):
                lines.append("（日期/约定日是事发或约定的时间，不是现在；"
                             "标了时段/几分钟前的是最近几小时的事，按时段说；"
                             "同日几条按各自时段分开答，他问两件就都接；"
                             "没给的钟点、没说的当前状态别补）")
        else:
            if OPT.get("event_frame", True):
                lines.append("（回忆只取因果和态度，别复述 note 原句；块里的“我”是角色、“他”是他，"
                             "不要把“他教我/他带我去/他给我”说成“我教他/我带他去/我给他”；"
                             "他把你做的事说成他做的，先用一句把主客纠正，再答；"
                             "物件按括号里的归属说，别把她的说成他的；他问哪一件就只答哪一件，不要把同名的另一件也说出来；"
                             "回忆没写他此刻/东西放在哪，就不要替他编“搁屋里/在家/在宿舍”，只说没戴/没见着或反问）")
            if OPT.get("temporal_frame", True):
                lines.append("（每条前面的“日期/约定日”是那件事发生或约定的时间，不是当前这一刻；"
                             "标“今天+时段 HH:MM（约N小时前）”或“昨晚 HH:MM（N分钟前）”的是最近几小时的事，"
                             "按时段说，别当成现在，也别推成前几天；"
                             "同日有几条、时刻不同的，按各自时段分开答；他问哪件答哪件，别把下午的事并到晚上；"
                             "他一句话里问两件（比如下午落没落、晚上拿没拿），就两件都接，先答下午再答晚上，不能只答最近一件；"
                             "同日只写“今天”的没有给时刻，不要补具体钟点；"
                             "回忆里的“汤温着/在家/在宿舍”等是当时状态，"
                             "除非他这轮明确说现在也这样，不要直接说成现在）")
        has_pending = False
        has_completed = False
        for m in items:
            # 2026-12-06：只跳过“约定类”的已完成/已过期；shared/daily/fact 即使已经发生完，
            # 仍是可回忆的往事。此前按 status 一刀切会让这类条目只出一个空块头。
            # 2026-12-07：历史/状态问句不跳过，交给下面的“已结束”帧；current 仍跳过。
            status = str(m.get("status") or "").strip().lower()
            if (str(m.get("kind") or "") == "pending"
                    and status in ("expired", "done", "cancelled", "完成", "已完成")
                    and intent == "current"):
                continue
            pending = m.get("status") == "pending"
            has_pending = has_pending or pending
            lf = life.get(str(m.get("id") or "")) or {}
            phase = str(lf.get("phase") or "")
            completed = (phase in ("resolved", "closed", "after")
                         or status in ("done", "cancelled", "完成", "已完成"))
            has_completed = has_completed or completed
            if completed:
                tag = "已结束·"
            elif pending:
                tag = "约定·未完成·"
            else:
                tag = "回忆·"
            head = f"[{tag}{m.get('title') or m.get('id')}"
            mo = mood_brief(m.get("mood") or [])
            if OPT.get("event_frame", True):
                who_label = {"she": "我", "he": "他", "both": "我们"}.get(
                    str(m.get("who") or "").strip(), "")
                if who_label:
                    head += "｜视角:" + who_label
                owners = m.get("object_owners") or {}
                if owners:
                    parts = [f"{o}({ {'she':'我','he':'他','both':'我们'}.get(str(v), str(v)) })"
                             for o, v in owners.items()]
                    head += "｜物件:" + "、".join(parts)
                motive = m.get("motive") or {}
                mt = str(motive.get("text") or "").strip()
                if mt:
                    mark = "推测" if str(motive.get("status") or "") == "inferred" else "因"
                    head += f"｜{mark}:" + mt
                if m.get("location_known") is False:
                    head += "｜位置:未知（别编存放地）"
            if OPT.get("temporal_frame", True):
                if pending:
                    if m.get("due"):
                        head += "｜约定日:" + str(m.get("due"))[:10]
                else:
                    tl = MemoryNetwork._temporal_label(m, today=today, now=now)
                    if tl:
                        head += "｜日期:" + tl
            if mo:
                head += "｜语气:" + mo
            if completed:
                head += "｜状态:已结束"
            head += "]"
            note = str(m.get("note") or "").strip()
            # 已结束条目：状态问句优先给链条里的“已恢复/已结束”短句，避免把旧 note 当现在；
            # 历史问句保留完整 note，只在末尾追加“已结束”时态，供她讲来龙去脉。
            if completed:
                status_render = str(lf.get("status_render") or "").strip()
                if intent == "status" and status_render:
                    note = status_render
                elif note:
                    note = note + "（已结束）"
                elif status_render:
                    note = status_render
            # D3-③ silent：这条只许改语气、不许当话头提起 —— 只给情绪标签，不给内容
            if OPT["silent"] and m.get("silent"):
                lines.append(f"[仅语气·{m.get('title') or m.get('id')}｜语气:{mo or '平'}]"
                             "（只按这个语气说话，别提这件事本身）")
                continue
            if note:
                lines.append(head + " " + note)
        if has_pending:
            lines.append("（标「约定·未完成」的是你们说好但还没成行的事——他提起时，"
                         "给个准话或态度；这是将来的安排，别说成已经发生过）")
        if has_completed:
            lines.append("（标「已结束」的是已经走完的事：只作历史事实，不要当成正在发生、"
                         "还没完成或还需要他处理的事；他问“好了没/考完了吗”就按已结束回答。）")
        return rel_date_tag("\n".join(lines), replace=True)

    # ------------------------------------------------------------------
    def _save_state_if_dirty(self, force: bool = False):
        """热度窗口/统计落盘（原子写）。窗口全空且非强制时不写，减少无谓 IO。"""
        try:
            has_heat = any(row["hits"] for row in self.window)
            if not force and not has_heat and not self.stats and not self._session_dirty:
                return
            sp = _state_path(self.uid, self.group_id)
            sp.parent.mkdir(parents=True, exist_ok=True)
            obj = {
                # 2026-12-05：机器时刻统一为 YYYY-MM-DD HH:MM:SS（不再用 ISO 的 T）
                "updated_at": local_now().strftime("%Y-%m-%d %H:%M:%S"),
                "window": list(self.window),
                "stats": self.stats,
                "daily_session_id": self._daily_session_id,
                "daily_seq": self._daily_seq,
                "last_message_at": (self._last_msg_at.strftime("%Y-%m-%d %H:%M:%S")
                                    if self._last_msg_at else ""),
            }
            tmp = sp.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(sp)
            self._session_dirty = False
        except Exception as e:
            log.warning(f"[记忆网络] 状态保存失败（不影响本轮聊天）: {e}")

    def _append_trace(self, record):
        """【trace 落盘 · 纯观测】每轮召回追加一行 jsonl。只记命中词/条目 id/得分/注入 id，
        ⛔ 无任何用户消息原文字段。写失败一律吞掉，绝不影响聊天。文件恒 ≤200 行。"""
        try:
            if self.group_id:
                tp = STATE_DIR / f"network_trace_group_{self.group_id}.jsonl"
            elif self.uid is not None:
                tp = STATE_DIR / f"network_trace_{self.uid}.jsonl"
            else:
                tp = STATE_DIR / "network_trace.jsonl"
            tp.parent.mkdir(parents=True, exist_ok=True)
            with open(tp, "a", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
            lines = tp.read_text(encoding="utf-8").splitlines()
            if len(lines) > 200:
                tmp = tp.with_name(tp.name + ".tmp")
                tmp.write_text("\n".join(lines[-200:]) + "\n", encoding="utf-8")
                tmp.replace(tp)
        except Exception as e:  # noqa: BLE001 —— trace 是纯观测，绝不允许拖垮聊天
            log.warning(f"[记忆网络] trace 落盘失败（不影响聊天）: {e}")

    def _trace_record(self, cur, hit_words, strong, warm, picked, cooled=None, silent=None):
        """组装本轮召回观测 dict。strong/warm 是 (mid, score) 列表，picked 是 id 列表。"""
        rec = {
            "kind": "recall",
            "rid": self.round_seq + 1,
            "at": _now(),
            "hit": [{"id": mid, "score": cur.get(mid, 0), "words": hit_words.get(mid, [])}
                    for mid in cur],
            "strong": [mid for mid, _ in strong],
            "warmed": [mid for mid, _ in warm],
            "picked": list(picked),
            "missed": [mid for mid in cur if mid not in picked],
            "cooled": sorted(set(cooled or [])),   # D3-② 因冷却被压住的条目
        }
        if silent is not None:
            rec["silent"] = [mid for mid, _ in silent]
        return rec

    def mark_consumed(self, reply_texts) -> dict:
        """E1 consumed 回流：本轮回复定稿后回写——上一轮注入的记忆到底有没有真被用上。
        判据与实测器一致：命中 ≥1 个专属钥匙词（keys）即算用上；否则命中检索词 ≥2 个
        （词少时 ≥1）且占其检索词 1/3 以上。2026-11-11 加 keys 命中 OR 分支：
        原比例闸对多 tag 条目过严（“黑白配”2/7=28.6%<1/3 被误判没用上）。
        2026-12-25：heat_on_use=True 时，这里才是热度唯一入口——只给真用上的条目
        `_reinforce_hit`（hit_rounds +1 / last_hit_ts 刷新），只用候选没用于回复的不算。
        ⛔ 不改分数/排序/发送，失败一律吞。"""
        rec = {}
        try:
            if not OPT["consumed"] or not self.last_round:
                return rec
            text = "\n".join(str(t or "") for t in (reply_texts or []))
            if not text:
                return rec
            used = []
            for mid in self.last_round:
                m = self.by_id.get(mid) or {}
                keys = [str(w) for w in (m.get("keys") or []) if w and str(w) not in GENERIC_TAGS]
                words = [str(w) for w in list(m.get("keys") or []) + list(m.get("tags") or [])
                         if w and str(w) not in GENERIC_TAGS]
                hit = [w for w in words if w and w in text]
                key_hit = [w for w in keys if w in text]
                need = min(2, len(words)) or 1
                if key_hit or (len(hit) >= need and len(hit) / max(1, len(words)) >= 1 / 3):
                    used.append({"id": mid, "words": hit})
            heat_on_use = bool(OPT.get("heat_on_use", True))
            if heat_on_use and used:
                for u in used:
                    self._reinforce_hit(u["id"], u.get("words") or [])
                self._save_state_if_dirty(force=True)
            rec = {"kind": "used", "rid": self.round_seq, "at": _now(),
                   "picked": list(self.last_round),
                   "used": [u["id"] for u in used],
                   "used_words": {u["id"]: u["words"] for u in used},
                   "heat_on_use": heat_on_use,
                   "reinforced": [u["id"] for u in used] if heat_on_use else []}
            self._append_trace(rec)
            self.last_round = []
            log.info(f"[记忆网络] consumed {rec['used'] or '-'} / 注入 {len(rec['picked'])} 条"
                     + ("（已记热度）" if heat_on_use and used else ""))
        except Exception as e:
            log.warning(f"[记忆网络] consumed 回写失败（不影响聊天）: {e}")
        return rec

    # ------------------------------------------------------------------
    def recall_detail(self, text, current_mood=None, as_of=None, now=None,
                      current_env=None) -> dict:
        """【调试/可视化专用】返回检索全过程明细，**不修改任何状态**
        （不推进热度窗口、不改命中统计、不登记 loaded），供记忆可视化工具展示。
        复用 _score/_canonical/_window_sum/_render 等同一份逻辑，确保模拟结果可信。
        as_of: 按指定日期评估（YYYY-MM-DD / datetime）；只载入 source/as_of 不晚于该日期的节点，
        过期与 pending 到期也按该日期判断。日期标签也按 as_of 渲染，不再用今天。
        now: as_of 为空时的统一当下时刻；不传回退 local_now()。"""
        result = {
            "text": text, "current_mood": current_mood or [],
            "threshold": THRESH, "cap": LOAD_CAP,
            "as_of": str(as_of or now or ""),
            "neighbor_cap": NEIGHBOR_CAP,
            "intent": "",
            "all_scored": [], "strong": [], "warmed": [],
            "neighbors": [], "picked": [], "prefix_text": "",
        }
        try:
            self._maybe_reload()
            if not self.enabled or not self.items:
                return result
            text = str(text or "").strip()
            if not text:
                return result
            canon = self._canonical(text)
            when = self._asof_dt(as_of or now)
            intent = query_intent(text) if callable(query_intent) else "current"
            result["intent"] = intent

            # 1) 静态凑分（不改状态）
            cur, hit_words = {}, {}
            for m in self._candidate_items(text, canon, as_of=when, intent=intent):
                if not self._is_active(m, as_of=when, intent=intent):
                    continue
                s, words = self._score(m, text, canon, current_mood=current_mood,
                                       as_of=when, current_env=current_env)
                if s > 0 and not self._owner_query_compatible(m, text):
                    continue
                if s > 0 and OPT.get("all_specific_guard", True) and \
                        not self._has_specific_hit(m, text, canon):
                    continue
                if s > 0:
                    cur[m["id"]] = s
                    hit_words[m["id"]] = words
                    result["all_scored"].append({
                        "id": m["id"], "title": m.get("title"),
                        "note": m.get("note"), "who": m.get("who"),
                        "mood": m.get("mood"), "status": m.get("status"),
                        "type": m.get("type"), "score": s,
                        "phase": (self._life.get(m["id"]) or {}).get("phase", ""),
                        "matched": words,
                        "window_sum": self._window_sum(m["id"]),
                    })
            # 2026-12-25 混合召回（可视化/召回测试）：cur 为空也要让 BM25/锚词候选进来
            hres = self._hybrid_evaluate(text, cur, when, intent)
            if hres is not None:
                return self._recall_detail_hybrid(result, text, cur, hit_words, hres, when, intent)
            if not cur:
                return result

            # 2) 候选（不推进 window、不改 stats、不登记 loaded）
            strong, warm = [], []
            for mid, s in cur.items():
                if s >= THRESH:
                    strong.append((mid, s))
                elif self._window_sum(mid) >= THRESH:
                    warm.append((mid, self._window_sum(mid)))
            strong.sort(key=lambda x: (-x[1], -self._recency_weight(x[0]), random.random()))
            warm.sort(key=lambda x: (-x[1], -self._recency_weight(x[0]), random.random()))
            if OPT["weights"]:
                strong.sort(key=lambda x: (-x[1], -self._kind_prior(x[0], when),
                                           -self._recency_weight(x[0]), x[0]))
                warm.sort(key=lambda x: (-x[1], -self._kind_prior(x[0], when),
                                         -self._recency_weight(x[0]), x[0]))
            # 席位去冗余（2026-10-18）：同族不许多占，见 _seat_plan
            _ordered = list(strong)
            _seen = {m for m, _ in _ordered}
            _ordered += [(m, s) for m, s in warm if m not in _seen]
            picked, _gmap, _gused = self._seat_plan(_ordered, hit_words, list(cur))
            _used_events = set()
            for mid in picked:
                ek = str((self.by_id.get(mid) or {}).get("event_key") or "").strip()
                if ek:
                    _used_events.add(ek)
            result["strong"] = [{"id": m, "score": s,
                                 "title": self.by_id[m].get("title")}
                                for m, s in strong]
            result["warmed"] = [{"id": m, "score": s,
                                 "title": self.by_id[m].get("title")}
                                for m, s in warm]

            # 3) 词缘扩散
            if len(picked) < LOAD_CAP and strong:
                strong_words = set()
                for mid, _ in strong:
                    for w in (list(self.by_id[mid].get("keys") or []) +
                              list(self.by_id[mid].get("tags") or [])):
                        if w:
                            strong_words.add(str(w))
                neighbor_rank = {}
                for nb in cur:
                    if nb in picked:
                        continue
                    nb_words = {str(w) for w in
                                (list(self.by_id[nb].get("keys") or []) +
                                 list(self.by_id[nb].get("tags") or [])) if w}
                    shared = nb_words & strong_words
                    if not shared:
                        continue
                    rare = sum(1.0 / max(1, len(self.word_index.get(w, ())))
                               for w in shared)
                    neighbor_rank[nb] = [rare, cur[nb]]
                room = LOAD_CAP - len(picked)
                nbs = sorted(neighbor_rank.items(),
                             key=lambda kv: (-kv[1][0], -kv[1][1],
                                             random.random()))
                # 邻居也受族上限约束（2026-10-18 席位去冗余）
                _nb_n = 0
                for nb, _ in nbs:
                    if _nb_n >= min(NEIGHBOR_CAP, room):
                        break
                    nb_ek = str((self.by_id.get(nb) or {}).get("event_key") or "").strip()
                    if OPT.get("event_cap", True) and nb_ek and nb_ek in _used_events:
                        continue
                    _g = _gmap.get(nb, nb)
                    if _gused.get(_g, 0) >= GROUP_CAP:
                        continue
                    _gused[_g] = _gused.get(_g, 0) + 1
                    if nb_ek:
                        _used_events.add(nb_ek)
                    _nb_n += 1
                    picked.append(nb)
                    result["neighbors"].append({
                        "id": nb, "score": cur[nb],
                        "title": self.by_id[nb].get("title"),
                        "rare_score": neighbor_rank[nb][0]})

            # 4) 渲染注入文本（不登记 loaded）
            out_items = [self.by_id[mid] for mid in picked]
            result["picked"] = [{"id": mid,
                                 "title": self.by_id[mid].get("title")}
                                for mid in picked]
            result["prefix_text"] = self._render(
                out_items, now=when, intent=intent, life=self._life) if out_items else ""
            result["all_scored"].sort(key=lambda x: -x["score"])
        except Exception as e:
            result["error"] = str(e)
        return result

    def recent_events_note(self, now=None, within_h=12, limit=5, cutoff=None,
                           trivia_only=False, exclude_text="", with_header=True) -> str:
        """跨线切换时的近期事件摘要：只取有 source 时刻、窗口内、仍在生命周期的条目。

        和 recall_prefix 的区别：这里不按当前句子检索，而是按「最近发生过/聊过什么」
        取 3–5 条事件，压成短行，供切换线路时接上近期事实。只读，不写热度/状态。
        cutoff: 已有前情提要的最早时刻；早于它的才算「前情没覆盖到」的事件。
        trivia_only: 只取具体事件，日常流水交给「最近几天」块，避免同一件事双注入。
        exclude_text: 已经由召回块覆盖的标题（同标题跳过），避免撞包这类事出现两次。
        with_header: False 时只返回正文行，供前情提要块复用块头。
        """
        try:
            self._maybe_reload()
            if not self.enabled or not self.items:
                return ""
            if now is None:
                now = local_now()
            elif not isinstance(now, datetime):
                now = datetime.combine(now, local_now().time())
            within = float(within_h or 0)
            lim = int(limit or 0)
            if within <= 0 or lim <= 0:
                return ""
            rows = []
            for m in self.items:
                if str(m.get("kind") or "") == "pending" or str(m.get("status") or "") == "pending":
                    continue
                kind = str(m.get("kind") or "")
                if trivia_only and kind != "trivia":
                    continue
                ev = self._event_datetime(m)
                if ev is None:
                    continue
                age = (now - ev).total_seconds()
                if age < 0 or age > within * 3600:
                    continue
                if cutoff is not None:
                    try:
                        if ev >= cutoff:
                            continue
                    except Exception:
                        pass
                if not self._is_active(m, as_of=now, intent="current"):
                    continue
                raw_text = str(m.get("title") or m.get("note") or "").strip()
                if not raw_text:
                    continue
                if exclude_text and raw_text in str(exclude_text):
                    continue
                text = re.sub(r"\s+", " ", raw_text)
                if len(text) > 90:
                    text = text[:90] + "…"
                # 摘要席位优先给具体事件（trivia），再给日常流水；否则近期 daily
                # 条数一多，像“撞了包”这种具体事会被挤出 5 条窗口。
                _rank = 0 if kind == "trivia" else 1
                rows.append((_rank, ev, text))
            if not rows:
                return ""
            rows.sort(key=lambda x: (x[0], -x[1].timestamp()))
            lines = []
            for _rank, ev, text in rows[:lim]:
                days = (now.date() - ev.date()).days
                if days == 0:
                    lab = "今天"
                elif days == 1:
                    lab = "昨天"
                elif days == 2:
                    lab = "前天"
                else:
                    lab = "%d天前" % days
                lines.append("- %s %s：%s" % (lab, ev.strftime("%H:%M"), text))
            body = "\n".join(lines)
            if not with_header:
                return body
            return ("[近期事件·仅供她记得，不是眼前正在发生的对话]\n"
                    "（下面这些是最近发生或聊过的事，供她自然想起；不是他此刻刚说的话）\n"
                    + body)
        except Exception as e:
            log.warning(f"[记忆网络] recent_events_note 计算异常，降级不注入: {e}")
            return ""


# ---------------- brain.py 唯一调用入口（进程内按联系人缓存实例） ----------------
_cache = {}


def sanitize_unknown_location(prefix: str, text: str) -> str:
    """出口硬闸：块头写了“位置:未知”时，模型仍可能编“搁家里/挂门后”。
    只在这类块被注入、且回复确实提到该物件时，把“具体存放位置”改成“我哪晓得搁哪儿”。
    不碰已知位置、不碰没提该物件的回复。"""
    if not prefix or "位置:未知" not in prefix or not text:
        return text
    unknown_words = set()
    for line in str(prefix).splitlines():
        if "位置:未知" not in line:
            continue
        for raw in re.findall(r"物件:([^｜\]]+)", line):
            for token in re.split(r"[、,，]", raw):
                obj = re.sub(r"[（(].*$", "", token).strip()
                if obj:
                    unknown_words.add(obj)
    if not unknown_words:
        return text
    low = str(text)
    hit_obj = any(o in low or (o.endswith("帽") and "帽子" in low) for o in unknown_words)
    # 模型常省略“帽子”二字，只说“戴起/戴它”；只要是未知位置的帽子且提到戴，就算命中。
    if not hit_obj and any(o.endswith("帽") for o in unknown_words) and "戴" in low:
        hit_obj = True
    if not hit_obj:
        return text

    # 具体存放地/悬挂处：只认“搁/放/挂…+明确存放地词”或“帽子在+明确存放地词”。
    # 2026-12-25 修：旧正则第二条把任意“在…”都当存放地（“指尖软软落在他侧颈上”
    # 被替换成“没戴，我哪晓得搁哪儿”），只要召回块带位置:未知且回复提到被窝等
    # 场景物件就会误伤整句。这里要求真实存放动词 + 明确地点词，姿态介词不再命中。
    place = (r"(?:家里|家里头|宿舍|宿舍里|屋里|屋里头|房间|房间里|门后|门后头|玄关|柜子|柜里|"
             r"抽屉|抽屉里|阳台|桌上|桌子上|床上|床头|包里|书包里|办公室|教室|教室里|学校|学校里|"
             r"书房|书房里|客厅|客厅里|楼下|哪儿|哪里|什么地方)")
    loc_re = re.compile(
        r"(?:帽子|帽)?(?:还)?(?:搁|放|挂|收|塞|丢|摆|藏)(?:在|到|去|进|回)?"
        + place + r"[^，。！？；\n]{0,6}(?=[，。！？；\n]|$)"
        r"|(?:帽子|帽)(?:还)?(?:在|位于)"
        + place + r"[^，。！？；\n]{0,6}(?=[，。！？；\n]|$)"
    )
    repl = "我哪晓得搁哪儿" if "没戴" in low else "没戴，我哪晓得搁哪儿"
    return loc_re.sub(repl, text, count=1)


def recent_events_note(text=None, uid=None, group_id=None, persona_dir=None,
                      now=None, within_h=12, limit=5, cutoff=None,
                      trivia_only=False, exclude_text="", with_header=True) -> str:
    """跨线切换时的近期事件摘要：只取有 source 时刻、窗口内、仍在生命周期的条目。

    和 recall_prefix 的区别：这里不按当前句子检索，而是按「最近发生过/聊过什么」
    取 3–5 条事件，压成短行，供切换线路时接上近期事实。只读，不写热度/状态。
    cutoff: 已有前情提要的最早时刻；早于它的才算「前情没覆盖到」的事件。
    trivia_only: 只取具体事件，日常流水交给「最近几天」块。
    exclude_text: 召回块已经覆盖的标题，同标题跳过。
    with_header: False 时只返回正文行，供前情提要块复用块头。
    """
    try:
        key = (str(uid or ""), str(group_id or ""), str(persona_dir or ""))
        net = _cache.get(key)
        if net is None:
            net = MemoryNetwork(persona_dir, uid, group_id)
            _cache[key] = net
        return net.recent_events_note(
            now=now, within_h=within_h, limit=limit, cutoff=cutoff,
            trivia_only=trivia_only, exclude_text=exclude_text,
            with_header=with_header) or ""
    except Exception as e:
        log.warning(f"[记忆网络] recent_events_note 异常，降级不注入: {e}")
        return ""


def crossline_recent_note(cfg, uid=None, group_id=None, persona_dir=None,
                          mode=None, prev_mode=None, cutoff=None, now=None,
                          with_header=True, exclude_text="") -> list:
    """brain.handle_batch 的跨线摘要入口：只在切换线路时返回一个块（list[0]）。"""
    try:
        if not prev_mode or prev_mode == mode:
            return []
        h = float((cfg or {}).get("crossline_recent_h", 12) or 0)
        n = int((cfg or {}).get("crossline_recent_max", 5) or 0)
        if h <= 0 or n <= 0:
            return []
        note = recent_events_note(
            uid=uid, group_id=group_id, persona_dir=persona_dir,
            now=now, within_h=h, limit=n, cutoff=cutoff,
            trivia_only=True, exclude_text=exclude_text, with_header=with_header)
        if note:
            log.info("[跨线近期事件] 已注入 %d 字符（切换 %s→%s）" % (len(note), prev_mode, mode))
            return [note]
    except Exception as e:
        log.warning(f"[跨线近期事件] 计算失败，降级不注入: {e}")
    return []


def recall_prefix(text, uid=None, group_id=None, persona_dir=None,
                  current_mood=None, now=None, current_env=None) -> str:
    """每轮对方消息 → 回忆注入前缀；任何异常都吞掉返回 ''
    current_mood: 上一轮 LLM 推断的情绪（封闭表内 list），用于情绪共振加分。
    current_env: 当前环境串（位置/正在做等），与节点 environments 重叠时 +1。
    now: 本轮统一时刻，透传给 on_user_message。"""
    try:
        key = (str(uid or ""), str(group_id or ""), str(persona_dir or ""))
        net = _cache.get(key)
        if net is None:
            net = MemoryNetwork(persona_dir, uid, group_id)
            _cache[key] = net
        out = net.on_user_message(text, current_mood=current_mood, now=now,
                                  current_env=current_env) or ""
        try:
            from memory_handnote import handnote_prefix
            hn = handnote_prefix(str(text or ""), persona_dir=persona_dir, now=now)
            if hn:
                out = (out + "\n\n" + hn) if out else hn
        except Exception as e:
            log.warning(f"[手记] 召回失败，降级不注入: {e}")
        return out
    except Exception as e:
        log.warning(f"[记忆网络] recall_prefix 异常，降级不注入: {e}")
        return ""


def recall_consumed(reply_texts, uid=None, group_id=None, persona_dir=None) -> dict:
    """E1 的 brain 侧入口：回复定稿后回写「这轮注入的记忆用上了哪几条」。
    找不到本轮实例/没注入 ⇒ 返回空 dict；任何异常吞掉，绝不影响发送。"""
    try:
        key = (str(uid or ""), str(group_id or ""), str(persona_dir or ""))
        net = _cache.get(key)
        if net is None:
            return {}
        return net.mark_consumed(reply_texts)
    except Exception as e:
        log.warning(f"[记忆网络] recall_consumed 异常: {e}")
        return {}


def recall_detail(text, uid=None, group_id=None, persona_dir=None,
                  current_mood=None, as_of=None, now=None, current_env=None) -> dict:
    """【可视化专用】检索全过程明细，**不修改任何生产状态**。
    用独立 uid '__viz_debug__' 创建/复用实例，状态文件隔离，绝不污染
    生产联系人的热度窗口与命中统计。
    as_of: 历史回溯日期；now: 未指定 as_of 时的统一当下时刻。"""
    try:
        viz_uid = "__viz_debug__"
        key = (viz_uid, str(group_id or ""), str(persona_dir or ""))
        net = _cache.get(key)
        if net is None:
            net = MemoryNetwork(persona_dir, uid=viz_uid, group_id=group_id)
            _cache[key] = net
        return net.recall_detail(text, current_mood=current_mood, as_of=as_of, now=now,
                                 current_env=current_env)
    except Exception as e:
        log.warning(f"[记忆网络] recall_detail 异常: {e}")
        return {"error": str(e), "all_scored": [], "prefix_text": "",
                "strong": [], "warmed": [], "neighbors": [], "picked": []}


