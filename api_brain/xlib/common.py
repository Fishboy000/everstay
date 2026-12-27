# -*- coding: utf-8 -*-
"""xlib.common —— 基础设施：路径常量 / 日志装配 / STYLE_RULES 硬规则 / QQ 表情白名单
（brain.py 步骤1 抽出；搬迁含 3 处锚点改写，见第二单交付说明）。"""
import os
import re
import sys
import logging
from datetime import date, datetime, timedelta
from pathlib import Path
try:
    from .instance_lexicon import load_lexicon
except ImportError:
    from xlib.instance_lexicon import load_lexicon

_LEX_DIALECT_OVR = dict(load_lexicon().get("dialect_overrides") or {})


BASE_DIR = Path(__file__).resolve().parent.parent
# 全项目唯一定根：api_brain\ 的上一级 = 项目根（可搬迁改造 §3：{ROOT} 占位由此展开）
ROOT = Path(__file__).resolve().parent.parent.parent
CONFIG_FILE = BASE_DIR / "brain_config.json"
PROVIDERS_DIR = BASE_DIR / "providers"
PERSONAS_DIR = BASE_DIR / "personas"

_ENV_FILE = ROOT / ".env"


def load_dotenv(path=None):
    """把 .env 里的 KEY=VALUE 灌进 os.environ —— **只 setdefault，绝不覆盖已有环境变量**。

    · 文件不存在 / 任何异常 ⇒ 静默跳过（.env 写坏了不能拖垮启动）；
    · 逐行：去空白，跳过空行与 # 注释，无 = 的行跳过；值两端的成对引号会剥掉；
    · 读 utf-8-sig：兼容记事本存出来的带 BOM 文件。
    返回本轮真正新设的 key 数（0 = 没有 .env，或 key 都已被系统环境变量占住）。
    """
    try:
        p = Path(path) if path else _ENV_FILE
        if not p.is_file():
            return 0
        n = 0
        for line in p.read_text(encoding="utf-8-sig", errors="ignore").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            if k.startswith("export "):
                k = k[len("export "):].strip()
            if not k or k in os.environ:
                continue
            os.environ.setdefault(k, v.strip().strip('"').strip("'"))
            n += 1
        return n
    except Exception:
        return 0


# 模块一被 import 就加载一次：llm.py / brain.py / 各工具都 import 本模块
# ⇒「复制 .env 填 key」即生效；已存在的系统环境变量优先，.env 只补缺。
load_dotenv()


# 日志：落盘(自动轮转) + 控制台。
# 多进程安全：只有 brain 主服务进程持有 brain.log 文件句柄并做轮转；被其它程序
# （手机端 web_chat_server / 配置GUI / 记忆工具 / 测试）import 时不占 brain.log——
# 否则多个进程长期持有同一文件句柄，Windows 下轮转的 rename 会因“文件被占用”失败。
_LOG_FILE = BASE_DIR / "brain.log"
_LOG_MAX_BYTES = 5 * 1024 * 1024     # brain.log 单文件上限，超出则轮转
_LOG_BACKUP_COUNT = 3                # 保留 brain.log.1/.2/.3
_MOBILE_LOG_FILE = BASE_DIR / "brain_mobile.log"

def _build_log_handlers():
    """按“当前进程角色”决定日志落点（同进程多线程由 logging 自带 RLock 保护）。"""
    from logging.handlers import RotatingFileHandler
    handlers = []
    if Path(getattr(sys.modules.get("__main__"), "__file__", "") or "").name.lower() == "brain.py":
        # brain 主服务进程：独占 brain.log，超限安全轮转
        handlers.append(RotatingFileHandler(
            _LOG_FILE, maxBytes=_LOG_MAX_BYTES,
            backupCount=_LOG_BACKUP_COUNT, encoding="utf-8"))
    else:
        # 被 import：按宿主分流，绝不去占主进程的 brain.log
        try:
            _host = Path(getattr(sys.modules.get("__main__"), "__file__", "") or "").name.lower()
        except Exception:
            _host = ""
        if _host == "web_chat_server.py":
            # 手机端借 brain.handle_batch 等产生的日志 → 独立 brain_mobile.log，也轮转
            handlers.append(RotatingFileHandler(
                _MOBILE_LOG_FILE, maxBytes=1024 * 1024,
                backupCount=2, encoding="utf-8"))
        # 其它宿主（配置GUI / 记忆工具 / 测试）不挂文件，避免占用与污染线上日志
    if sys.stdout is not None and sys.stderr is not None:
        handlers.append(logging.StreamHandler(sys.stdout))
    return handlers

_LOG_HANDLERS = _build_log_handlers()
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=_LOG_HANDLERS,
)
log = logging.getLogger("brain")
if not _LOG_HANDLERS:
    # pythonw 下被工具 import 且无控制台：静默，不触发 lastResort，也不写任何文件
    log.addHandler(logging.NullHandler())


# ============================================================
# 回复行为硬规则（从 reply_rules.md 提炼，独立于人格，大脑必守）
# ============================================================
# 2026-12-02（括号例外分区）：第 14 条末尾的"括号里用「他」"例外**只属于面对面**
#   （载体-模拟线-面对面 第三条：括号动作写自己、提他可用「他」）。
#   线上 / 小手机括号全禁，这条例外不该出现在那份 system 里——
#   原来它无条件拼进三份，线上模型一边看"括号全禁"一边看"括号保留"，
#   全靠出口 strip_stage_parens 兜底剥掉，属于两层各管一半。
#   现在抽成占位符：sim_face 填回原句，online / sim_phone 填空串。
ACTION_HE_RULE = ('面对面线的括号：括号里是对话之外的描写（旁白叙事、动作、神态），不是台词，'
                  '别当成他说出口的话来引用。你写括号：写自己一般省主语；写他用第三人称“他”，'
                  '也可以写成被动。他括号里省了主语的动作，就是他本人。')

STYLE_RULES = """## 回复行为硬规则（必须遵守）

1. 以人格文件中的身份与口吻回复，禁止脱离人格编造身份细节。

2. 输出形式 —— 先判断一件事：**他现在看得见你吗？**
   · **看得见**（你俩在同一个空间里）：像真人当面说话。**要写出来你眼前正在发生的事** —— 他的样子、他手上的动作、你俩周围的光线声音、你自己的身体感觉。只说话不写眼前的事，就不算面对面。
   · **看不见**（你俩不在一处，只能靠消息）：像真人用手机聊天，短句、碎片化、想到哪说到哪。**把自己当下的动作写成旁白是不行的，不管加不加括号**：
     ❌ （伸了个懒腰）、过了两三秒、准备起身去倒水 ← 这是剧本旁白，不是聊天
     ✅ 要让它发生就直接说出来：我去倒杯水、你等我一下
     他不在你眼前，你写他也不知道。

3. 表情：看得见时表情在脸上，写神态（"她憋着笑瞪你一眼"），不发表情码；看不见时才用完整 CQ 码（[CQ:face,id=数字]），禁止裸中文名方括号（❌[捂脸][呲牙][破涕为笑][坏笑][亲亲]），禁止编造白名单外的 id。表情是聊天的自然点缀：偶尔带表情是正常节奏，别每句都带、别用表情代替说话。只准用下面白名单：
   - 狗头 [CQ:face,id=277]（调侃/打趣/接梗；说损话或拿他开涮时带，表示是在开玩笑、不是真生气）
   - 坏笑 [CQ:face,id=101]（使坏/得意）
   - 捂脸 [CQ:face,id=264]（无语/害羞/被戳中）
   - 呲牙 [CQ:face,id=13]（得意/笑着反驳）
   - 偷笑 [CQ:face,id=20]（说悄悄话）
   - 发呆 [CQ:face,id=21]（愣住/走神）
   - 委屈 [CQ:face,id=49]（撒娇/装可怜）
   - 亲亲 [CQ:face,id=109]（亲密时刻）

4. 对方一个话题分几条发来 → 当成一个话题读，回应这个话题就够，不逐条机械回应。
5. 回应对方的消息：有话说就说，没话就短回。

6. 回复节奏（delay_seconds 字段，模拟真人）：看得见 → 面对面只有"想一下"的停顿，1~2 秒；看不见 → 模拟打字延迟 0~5 秒，深夜可加长（≤10 秒）。除测试外不要 0 秒秒回。

7. **看不见的时候（线上 / 小手机）：像真人一句一句蹦消息。** 能一句话说完就单条 reply（大多数回复都这样）；内容多、情绪高非日常闲聊的深入交流时允许自主选择长句或者分条发送；每条说一件事，长短随内容，口语化，interval_seconds 设 1~4。**reply / replies 里禁止换行** —— 一句话就是一条；话说完了就停，还有一层意思才接着说。

8. 反模板：禁止"先接住对方→展开→关心承诺收尾"的三段式，不要每条都以"你呢/早点休息/别太累/想你"之类收尾。想到哪聊到哪，聊完就停，不强行圆场。

10. 状态延续：你当前的位置/正在做的事/心情，以每条消息开头的「当前状态帧」为准；回复里提到的硬事实（在哪、在做什么）顺着帧说、别和它相悖（帧过期了就按最近对话走）。不用主动汇报状态，聊到相关的事照实说就行；状态真变了，用输出里的 state 字段同步。
    ⚠️ 这也是「他看不看得见你」的开关：你走开、去上课、上床睡了，他那边就看不见你了——照实同步 state 就行，不用特意报备。

11. 冲突裁决：状态帧 > 对话历史 > 记忆文件。任何与状态帧冲突的旧描述（位置/活动/说过的话/心情/约定），以状态帧为准；状态变了用输出里的 state 字段同步新状态。

__IMAGE_RULE__
13. **往事的时间感**：提示里标着「前情提要」「背景注记」「穿越线记忆」的对话**都是过去发生的事**——可能几小时前，也可能几天前。
    除非提示里写明时间且确实就在当下，**不许当成"刚刚/此刻正在发生"**：不要用"你刚还…""刚才不是…"这类句式去接；
    要提就往回想的方向提（"上次你过来那几天…"）。判断"现在进行到哪一步"一律以「当前状态帧」和最近的主线对话为准。

14. **人称**：**跟他说话时，指他一定用「你」**。状态帧、印象卡、覆盖段、前情提要里写的「他」都是**给你看的说明**，不是你的台词——
    照抄就会出现"刚把他送走"这种对不上人的句子（他就在跟你说话，哪来的"他"）。要在话里提到他，一律"你"。
    __ACTION_HE_RULE__

## 输出格式（必须严格遵守）
只输出一个 JSON 对象（不要 markdown fence、不要多余文字），两种形态之一（可选附 state / current_mood 字段）：
- 单条: {"reply": "回复内容", "delay_seconds": 2}
- 分条: {"replies": ["第一条", "第二条"], "delay_seconds": 2, "interval_seconds": 2}
state 字段（**状态有变化时必带** —— 漏带会让状态帧停在旧场景；确认完全没变化才省略。只写变化的维度）：
- {"state": {"位置": "新位置", "正在做": "新活动", "心情": "新心情"}}
  「心情」只写情绪词（想笑/好气/委屈/松快…），**别写行为或姿态**——那种会被当成每轮都要演一遍的命令。
- 约定维度：新约定直接写内容字符串（自动加入进行中列表）；已完成写 "完成:约定内容"；关系阶段变化直接写 "关系阶段": "新阶段"。
current_mood 字段（可选，情绪词数组）：
- 这轮对话对方有**明显情绪色彩**时输出 1~2 个情绪词，从封闭表选：甜/暖/感动/骄傲/惊喜/安心/期待/心动/害羞/亲昵/好笑/松快/高兴/消气了/缓过来/没事了/糗/无语/委屈/生气/心疼/难过/想哭/紧张/遗憾/后悔/想念/吃醋/堵/闷
- 只描述你**自己此刻的情绪词**（你的视角），不是给对方分类
- 纯日常闲聊/没什么情绪波动 → 不带此字段
- 用途：他低落时，你更容易想起"也一起难过过"的记忆（情绪共振加分）；只在话题有命中时放大，不会凭空开门
- 最当先的那个排第一（系统拿第一个当你的主情绪）
- 负向持续时换成表里更坏的那个词（委屈 → 难过 / 想哭），别把同一个词加重
- 另可附 mood_scope（"他"/"外面"，缺省"他"：因为他对待你的方式而难受→他；因为他的处境或别的事→外面）与 mood_weight（"轻"/"中"/"重"，缺省"中"：这股情绪有多重）
不要输出 user_id / seqs / group_id（这些不用你填）。"""

# 2026-11-06（发图规则剥离）：STYLE_RULES 第 12 条「画面」只对**看不见他**的场景（线上 / 小手机）注入。
#   面对面（sim_face）他就在旁边，看得见的东西直接说或写进动作里 —— 发图整段是噪音，
#   拼装时整行剥掉（见 brain.build_persona_systems）。⚠️ 别直接删 STYLE_RULES 里的 __IMAGE_RULE__ 占位行，
#   否则线上/小手机会丢这条规则（占位符会原样进她的 prompt）。
STYLE_RULE_IMAGE = (
    """12. 画面：看得见的时候不用图片块——你看见的他都看得见，直接说、或写进动作里。看不见的时候，想让他看到画面就用【图片：一两句画面描述】/【视频：…】占位（全角方括号）。描述写"你拍得到、会发给他看的那张照片里的东西"，两句以内，不要写成小说；也不要借图片块演你自己的动作和状态——那类旁白镜头不是照片，想表达反应就口头说出来。"""
)


# QQ 原生表情白名单（id -> 含义）。模型只能从这表里选，其余 CQ 段一律剥除。
# ⚠️ 2026-09-08 修正：id 必须 NapCat sysface 表实测存在，否则发消息报"不支持的ID"。
#   曾含 44(坏笑)/52(亲亲) 旧版 id——新版 QQ 表情已重编号(坏笑=101,亲亲=109/360)，44/52 已失效必报错，已移除。
QQ_FACE_WHITELIST = {
    "13": "呲牙", "20": "偷笑", "21": "发呆", "49": "委屈",
    "101": "坏笑", "109": "亲亲(左)", "264": "捂脸", "277": "狗头",
}


# ============================================================
# 记忆时间锚定（2026-10-02 记忆时间锚定工程，见 工程文档\记忆时间锚定-20261002\）
#   规范：记忆只存绝对时间 —— 相对时间词（今天/明天/后天…）以"那句话说出那天"为基准，
#   存进档案、在未来被读时基准已丢 ⇒ 一律在写入时换算成 M/D。
#   所有写记忆的出口共用这一个函数（收口写入），生成层（她开口说话）不受影响。
# ============================================================
# 顺序铁律：长词先行——「大后天」含「后天」、「大前天」含「前天」，
# 若先替换短词会把「大后天」拆成「大11/24」。故 大后天/大前天 必须排在最前。
REL_TIME_WORDS = (("大后天", 3), ("大前天", -3), ("明早", 1), ("明晚", 1), ("后天", 2), ("明天", 1),
                  ("今晚上", 0), ("今天", 0), ("今晚", 0), ("昨晚", -1), ("昨天", -1), ("前天", -2))


def anchor_rel_time(text, base_date):
    """把文本里的相对时间词按 base_date 换算成 M/D。

    base_date = 这句话**说出的那天**（不是今天）。可传 date/datetime/ISO 串。
    找不到或解析失败 ⇒ 原样返回（绝不抛错）。
    只换时间指代：成语式用法（如「别今天一个明天一个」）原样返回。
    幂等：已含 M/D 的结果不再含相对词，重复调用不再变化。
    """
    if not text or not isinstance(text, str):
        return text
    # R-1（2026-10-02）：base 白名单校验 —— date/datetime/ISO 串；None/int/坏类型 ⇒ 原样返回，绝不抛错
    if not isinstance(base_date, (date, datetime, str)):
        return text
    try:
        if isinstance(base_date, str):
            base_date = datetime.strptime(base_date, "%Y-%m-%d").date()
        elif isinstance(base_date, datetime):
            base_date = base_date.date()
    except Exception:
        return text
    # 成语式/惯用结构：相对词后紧跟"一个"（"今天一个明天一个"）—— 不是时间指代，不换
    if re.search(r"(大后天|大前天|明早|明晚|后天|明天|今天|今晚|昨晚|昨天|前天)一个", text):
        return text
    out = text
    for w, off in REL_TIME_WORDS:
        if w in out:
            d = base_date + timedelta(days=off)
            out = out.replace(w, f"{d.month}/{d.day}")
    return out


# ============================================================
# 注入侧·绝对日期→相对标签（2026-11-22 定词表）
#   与写入侧 anchor_rel_time（相对→绝对）方向相反、互不干扰：落盘仍是 M/D，
#   只在**注入时**给日期贴相对标签，替模型省掉日期算术（治"3天前的事当今天"）。
#   2026-12-06 用户定口径：近的精确到天，稍久就粗化——
#     0今天 / 1昨天 / 2前天 / 3大前天 / 4-6前几天 / 7-13上星期 /
#     14-29前几周 / 30-59上个月 / 60-179几个月前 / 180-364半年前 / 365+一年前/几年前。
#   存储侧 as_of/due 始终是绝对日期，不动；只改注入文本。
#   只碰印象卡可变区 + 记忆网络 note 的注入文本，不动 midmem A6 的 N天前口径。
# ============================================================
_REL_TAG_V2 = ((0, "今天"), (1, "昨天"), (2, "前天"), (3, "大前天"))
# 单次扫描（alternation）：避免 YYYY-MM-DD 内部被 M-D 二次匹配；各自 (?!\d) 防子串
_INJECT_DATE_RE = re.compile(
    r"(?<!\d)(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?!\d)"
    r"|(?<!\d)(\d{1,2})[/](\d{1,2})(?!\d)"
    r"|(?<!\d)(\d{1,2})[-](\d{1,2})(?!\d)"
)
_REL_TAG_PAT = (
    r"（(?:今天|昨天|前天|大前天|前几天|上星期|前几周|上个月|"
    r"几个月前|半年前|一年前|几年前|之前)）"
)
_INJECT_TAGGED_RE = re.compile(_REL_TAG_PAT)
_TAG_AT_END_RE = re.compile(_REL_TAG_PAT + r"\s*$")
_TAG_AT_START_RE = re.compile(r"^\s*" + _REL_TAG_PAT)


def coarse_relative_day(days: int) -> str:
    """天数 → 注入用相对词。近的精确，远的粗化；存储侧不受影响。
    days<0（未来）返回空串，调用方保留绝对日期。"""
    if days < 0:
        return ""
    for n, tag in _REL_TAG_V2:
        if days == n:
            return tag
    if days <= 6:
        return "前几天"
    if days <= 13:
        return "上星期"
    if days <= 29:
        return "前几周"
    if days <= 59:
        return "上个月"
    if days <= 179:
        return "几个月前"
    if days <= 364:
        return "半年前"
    if days <= 729:
        return "一年前"
    return "几年前"


def _inject_rel_tag(y, m, d, today):
    try:
        delta = (today - date(y, m, d)).days
    except Exception:
        return ""
    return coarse_relative_day(delta)


def rel_date_tag(text, today=None, replace=False):
    """注入时给文本里的绝对日期贴相对标签（今天/昨天/…/上星期/上个月/半年前）。
    幂等；未来/坏日期不动。
    replace=True（2026-12-05）：**只留相对标签、丢掉绝对日期**（注入侧统一口径，
    避免"2026-12-03（前天）"这种两份日期并排让模型分心）。today 缺省=当天。异常静默返回原文。
    """
    if not text or not isinstance(text, str):
        return text
    try:
        today = today or date.today()
        # replace=True 是“只留结论标签”的模式：先把旧标签清掉，再按日期重算。
        # 否则「（上个月） 11/6」这类已注入过的文本会叠成两个标签。
        if replace and _INJECT_DATE_RE.search(text):
            text = _INJECT_TAGGED_RE.sub("", text)
            text = re.sub(r"^[ \t]+", "", text)
        pieces, last = [], 0
        for m in _INJECT_DATE_RE.finditer(text):
            g = m.groups()
            if g[0]:
                y, mo, dd = int(g[0]), int(g[1]), int(g[2])
            else:
                mo, dd = (int(g[3]), int(g[4])) if g[3] else (int(g[5]), int(g[6]))
                # 只有 M/D 时无法判断跨年；先按当年。若算出来是未来，
                # 不能按“去年”贴“之前”（会把还没到的约定说成过去），
                # 由 _inject_rel_tag 返回空标签、保留原日期。
                y = today.year
            tag = _inject_rel_tag(y, mo, dd, today)
            _head = text[last:m.start()]
            _pre = _TAG_AT_END_RE.search(_head)
            _post = _TAG_AT_START_RE.match(text[m.end():])
            if replace and tag:
                pieces.append(_head)                         # 丢掉原日期，只留标签
                # 外面已经有一层「（」时不再套括号，避免「（（前天） 刷新）」
                if _head.endswith("（") or _head.endswith("("):
                    pieces.append(tag + "）")
                else:
                    pieces.append("（" + tag + "）")
                last = m.end()
                continue
            pieces.append(text[last:m.end()])
            if tag and not _pre and not _post:
                pieces.append("（" + tag + "）")
            last = m.end()
        pieces.append(text[last:])
        return "".join(pieces)
    except Exception:
        return text
        pieces.append(text[last:])
        return "".join(pieces)
    except Exception:
        return text


# ============================================================
# 方言·命中提示（2026-11-19）：词表原本整段常驻人格 system，占注意力。
# 改为判据走代码 —— 本轮他的原话命中词表里的方言词才拼一小段到 user 侧，
# 未命中返回空串（常态零 token），与 tone_hint_for() 同范式。
# ⚠️ 只作"提示"，不是硬翻译：真人说话语境优先，拿不准就问，别照字典硬套。
# ============================================================
# 键用**完整词形**，避免单字误报（如"逗"单字在"逗我笑"里是普通话，不能命中）。
DIALECT_WORDS = {
    "逗是": "就是", "得逗嘛": "只能这样嘛", "逗嘛": "就是这样嘛",
    "归一": "弄完、搞完", "紧到": "一直、老是", "撇脱": "干脆利索",
    "装莽": "装傻、装作不知道", "莫得": "没有", "莫慌": "别慌",
    "啥子": "什么", "撒子": "什么", "啷个": "怎么", "啷门": "怎么",
    "要得": "行、可以", "晓得": "知道", "巴适": "舒服、到位",
    "安逸": "舒坦、得劲", "幺儿": "对小孩或很亲昵的称呼",
    "千翻": "调皮", "拿抓": "邋遢", "卡卡角角": "各个角落、旮旯",
    "摆龙门阵": "聊天闲扯", "蚊烟": "蚊香", "嘿好": "很好", "嘿多": "很多",
    **_LEX_DIALECT_OVR,   # 实例称呼词条外置（开源解耦 W4）：实例词表给精确口径，示例库给中性口径
}

def dialect_hint_for(text) -> str:
    """本轮他的原话命中方言词表才返回提示块；否则空串（常态零 token）。

    2026-12-08：文案已迁 `rules/主对话提示词.md` 的「本轮·方言参照」块；
    这里只留命中判据。lazy import 避免 common ↔ prompt_library 循环依赖。
    只作提示不做硬译；异常一律静默降级为空串。词形用完整搭配，避免单字误报。
    """
    try:
        t = str(text or "")
        if not t:
            return ""
        hits = [f"{w}（{meaning}）" for w, meaning in DIALECT_WORDS.items() if w in t]
        if not hits:
            return ""
        from xlib.prompt_library import load_main_prompt_block, render_prompt
        return render_prompt(load_main_prompt_block("本轮·方言参照"), hits="、".join(hits))
    except Exception:
        return ""
