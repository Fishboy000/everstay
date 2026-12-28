# -*- coding: utf-8 -*-
"""xlib.life_refresh —— 生活事件刷新：类目常量 + _life_* 纯函数 + 联系人昵称读取
（brain.py 步骤15 抽出，函数体原样搬迁；设计留档见工程文档）。"""
import json
import random
import re
import logging
from pathlib import Path
try:
    from .instance_lexicon import load_lexicon
except ImportError:
    from xlib.instance_lexicon import load_lexicon

_LEX = load_lexicon()
from datetime import datetime, timedelta

from .xio import _atomic_write

log = logging.getLogger("brain")


# ============================================================
# 生活事件刷新（独立机制，设计见工程文档）
#   纯函数部分：滚动记账（旧条目下移 / 合并 / 裁量）——无模型参与，可单测
# ============================================================
LIFE_SECTION = "最近的事"
_LIFE_LABELS = ("今天", "昨天", "前天", "[前几天]", "[更早]")
_LIFE_LEVEL = {"今天": 0, "昨天": 1, "前天": 2, "[前几天]": 3, "[更早]": 4}
_LIFE_INV = ["今天", "昨天", "前天", "[前几天]", "[更早]"]

# ============================================================
# 「物象队列」防重复（2026-09-28 定稿，见 桌面预览\生活事件刷新-物象队列机制-设计留档.md）
#   两层类目：第一层=生活的面（定份额/轮转）；第二层=方向（防同一方向反复写）；第三层=物象（防同内容重复）
#   物象由**模型自己报**（条目行尾 〔子类·物象〕），不由代码维护词表 —— 她的世界一变词表就漏。
#   面间：用「距上次写几天」排序（永不饱和）；面内：子类 FIFO（subs_recent）+ 物象 FIFO 禁最近写过的。
#   队列只禁「物象/方向」不禁「面」→ 面永远可写（换新方向/物象），不会卡死。
# ============================================================
# 生活面/子类树已外置（开源解耦 W4）：instance_lexicon.json → life_tree（换角色=换树）。
_LIFE_TREE = {k: tuple(v) for k, v in (_LEX.get("life_tree") or {
    "吃":     ("家里做饭", "馆子", "零食水果", "买菜"),
    "身体":   ("睡眠", "疲惫", "小病", "运动", "着凉"),
    "工作":   ("编目", "贴标签", "补书脊", "旧书库", "借还"),
    "爱好":   ("看云", "旧书市", "骑车", "听广播"),
    "家里":   ("家务杂事", "家里环境"),
    "社交":   ("同事", "读者", "邻居", "朋友"),
    "城市":   ("街上", "店里", "公园", "路上见闻"),
    "网络":   ("刷手机", "看视频", "网购", "听歌"),
    "天气季节": ("降温", "下雨", "放晴", "花开叶落", "季节变化"),
    "心里":   ("想事", "犹豫", "回忆", "情绪"),
    "突发":   ("东西坏了", "磕碰", "工作意外", "意外收获", "家里变故", "身体不适"),
}).items()}
# 10 个日常面 + 突发（大事专用面，不参与日常轮转）。
# 日常面名单从词表 life_tree 的键派生（换角色=换树：学生角色可以把「工作」面改成「学业」），
# 缺词表时退回标准 10 面。旧的四面子类/物象标注已废弃，保留子类仅供旧队列兼容与大事兜底。
_LIFE_BIG = "突发"                                        # 大事专用面：不参与日常轮转，只在大事轮独占一条
_LIFE_DAILY = tuple(k for k in _LIFE_TREE if k != _LIFE_BIG) or (
    "吃", "身体", "工作", "爱好", "家里", "社交", "城市", "网络", "天气季节", "心里")
_LIFE_CLASSES = tuple(c for _v in _LIFE_TREE.values() for c in _v)   # 全部子类（校验用）
_LIFE_SUB_OF = {c: p for p, v in _LIFE_TREE.items() for c in v}      # 子类 → 大类
_LIFE_QUEUE_MAX = 5           # 每个子类保留最近 5 个物象：同一物象约 20 天解禁
# 2026-11-29：2 → 3。起因（实测）：一天只有 2 条「今天」，他隔几小时又问一次
#   「你今天咋过的」时，她手上关于"今天"只有那一个答案 ⇒ 把 6.5 小时前讲过的细节链
#   逐字再讲一遍（实测相似度 0.46）。加厚到 3 条，同一天才有第二个话题可换。
#   ⚠️ 必须与 roll_and_merge 的每层保留数（也用本常量）同改，否则生成 3 条仍被裁成 2。
_LIFE_PER_DAY = 3              # 每天写几条日常（面层骰子按它算每层要几个面）
# 突发小插曲两档（2026-09-28 口径）：小突发当天翻篇；大事情得缓一两天、还要跟 2 天后续
_LIFE_BIG_TIERS = ("小突发", "大事情")
_LIFE_TIER_BIG_P = 0.3         # 骰子命中"这一轮有突发"之后，再丢定档：小 7 : 大 3
_LIFE_BIG_DAYS = 2             # 大事情跟几天后续（发生那次 + 之后 2 次刷新各带一次收尾）
# 面级关键词兜底表（⚠️ 只在【零标注轮】用：替模型记 tree[面]["last"]，不碰方向/物象层）
#   存在理由：加权骰子依赖 days、days 依赖 last，而 last 原本靠模型标注 ⇒ 零标注轮会漏记账。
#   判法：每行数各面命中词个数、取最多者（并列按本表顺序）。只求「猜得到」，不追求准。
#   ⚠️ 不吃单字（"叶"/"花" 会和天气的"落叶"打架），且跳过带大事标记的行。
# 面级关键词兜底表已外置（开源解耦 W4）：instance_lexicon.json → life_face_words。
_LIFE_FACE_WORDS = tuple(
    (k, tuple(v)) for k, v in (_LEX.get("life_face_words") or {
        "工作":     ("编目", "贴标签", "补书脊", "旧书", "图书馆", "借还", "整理", "书库", "上班"),
        "爱好":     ("云", "旧书市", "水库", "骑车", "广播", "旧书", "天空", "相册", "茶"),
        "家里":     ("家务", "晾", "收拾", "阳台", "窗", "茶壶", "杯子", "屋里", "家里"),
        "天气季节": ("降温", "下雨", "放晴", "雨", "风", "云", "落叶", "季节"),
    }).items()
)
# 地点/场景词表（**只**用于「地点密度警示」：最近 window 条里 ≥th 条命中 → 提示本次换地方）
#   ⚠️ 只收真正的地点/场景。「缸」「沉木」「图谱」这类是"物"，已由物象层管，别混进来。
#   地点是「情境」，用户口径是「情境可重复」—— 所以这里不做轮转、不落队列文件，
#   只治「密到不正常」（实测「阳台」占了 34 条里的 12 条 = 35%）。
_LIFE_PLACES = ("阳台", "柜", "厨房", "书房", "小区", "路口", "街角", "超市", "菜场",
                "公园", "河边", "楼道", "窗边", "台阶", "店里")
_LIFE_USED_N = 10             # 「最近用过的事」清单取【最近】10 条（归档是旧→新追加写 ⇒ 取尾部）
_LIFE_USED_MAX = 1200         # 该清单的字符安全阀（注入量上限 3000，留足余量）
_LIFE_TAG_RE = re.compile(r"[〔【]\s*([^〕】]{1,40}?)\s*[〕】]")
_LIFE_BIG_RE = re.compile(r"[（(]还没跟他讲过")


def _life_q_path(mem_path):
    return Path(mem_path).parent / "最近的事-物象队列.json"


def _life_q_load(mem_path):
    """读队列；坏文件/顶层不对按空队列重建（旧一层格式自然被丢弃，别让坏文件把刷新永久卡死）。"""
    p = _life_q_path(mem_path)
    try:
        if p.exists():
            d = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(d, dict) and isinstance(d.get("tree"), dict):
                return d
            log.warning("[生活] 物象队列顶层不是 tree 对象，按空队列重建")
    except Exception as e:
        log.warning("[生活] 物象队列读取失败，按空队列重建: %s", e)
    return {"updated": None, "tree": {}}


def _life_q_save(mem_path, q):
    try:
        _atomic_write(_life_q_path(mem_path), json.dumps(q, ensure_ascii=False, indent=1))
    except Exception as e:
        log.warning("[生活] 物象队列保存失败: %s", e)


def _life_face_days(q, face):
    """该面距上次写几天；没写过 → 999（排最前）。"""
    e = ((q.get("tree") or {}).get(face) or {})
    last = e.get("last")
    try:
        return (datetime.now().date() - datetime.strptime(last, "%Y-%m-%d").date()).days if last else 999
    except Exception:
        return 999


def _life_place_warn(lines, window=10, th=3):
    """地点密度警示（2026-09-28 选 A）：代码从最近条目现算地点命中数，
    密到不正常的（最近 window 条里 ≥ th 条）写一行提示，逼模型换场景。

    ⚠️ 只统计、不记账、不落文件、不靠模型标注。阈值不满足时**整块不出现**（不刷屏）。
       为什么不做成队列/轮转：地点是「情境」，用户口径是「情境可重复」；
       这里只治「密到不正常」（实测「阳台」占了 34 条里的 12 条）。"""
    recent = [str(l) for l in lines[-window:]]
    if not recent:
        return ""
    hit = sorted(((sum(1 for l in recent if w in l), w) for w in _LIFE_PLACES), reverse=True)
    hit = [(n, w) for n, w in hit if n >= th]
    if not hit:
        return ""
    return ("【最近用过的地方】" + " · ".join("%s %d 条" % (w, n) for n, w in hit)
            + "\n本次换个地方 —— 上面这些最近太密了，别再当这次的场景；用附近别的去处，别只在同一个点打转。")
def _life_tier_line(tier):
    """两档口径（2026-09-28）：小突发当天翻篇；大事情重一档、得缓一两天、并跟 2 次后续。"""
    if tier == _LIFE_BIG_TIERS[1]:
        return ("· 这一档要【重一档】：她得缓一两天，第三天照常；但不许写成收不住的那类（住院、要长期复查…）\n")
    return "· 这一档是【轻的】：当天就翻篇，第二天照常，别写成要缓好几天的事\n"


def _life_pending_line(q, daily_count=_LIFE_PER_DAY):
    """大事情后续（2026-09-28）：上一次的大事情还没收尾 ⇒ 让本次刷新带上收尾，别让它凭空消失。
    独立于 allow_big —— 收尾那几轮可能根本没抽中突发。daily_count = 本次要补的段数。"""
    p = q.get("pending") or {}
    if not p.get("sub"):
        return ""
    _n = int(daily_count or _LIFE_PER_DAY)
    return ("【她这几天还没过去的事】%s 那次「%s」还没收尾 ——\n"
            "本次除了上面那 %d 条日常，**额外再写 1 条**它的收尾（不占上面那 %d 条的名额，"
            "归「突发」面，行尾照旧加标记）。写「缓过来没有、现在什么状态」；"
            "别让它凭空消失，也别把原样再写一遍。\n"
            % (p.get("date", ""), p["sub"], _n, _n))


def _life_pending_tick(q):
    """每次刷新后把待收尾的大事情剩余次数 -1；归零就清（否则她永远在病着）。"""
    p = q.get("pending")
    if not p:
        return q
    p["left"] = int(p.get("left", 0)) - 1
    if p["left"] <= 0:
        q.pop("pending", None)
        log.info("[生活] 大事情后续：已收尾，清掉 pending")
    return q


def _life_roll_faces(q, n):
    """面层骰子（2026-12-04 10 面定稿）：10 个日常面【全池】按 (距上次写天数 + 1) 加权、无放回抽 n 个。
    结果交给提示词当【硬名单】（模型不再「挑」面，只在该面里选具体事）。

    ⚠️ 为什么废掉旧的「候选面 + 让模型挑」：
       ① days>0 那条过滤 + 每天写 2 面 / 共 4 面 ⇒ 恒只有 2 面 days>0 ⇒ 候选恒=2，
          窗口 k 取几都没用 ⇒【必然退化成 2 天交替循环】（模拟实测周期 = 2）；
       ② k=4 时正好给全部面 = 空转，模型自由挑 ⇒ 实测偏科（某一面写了 4 天 / 天气季节只 1 天）。
    权重 days+1 的用意：刚写过的面权重=1（非 0 ⇒ 小概率被连写，保留「一两天重复没关系」的自然感），
       最久没写的权重最大 ⇒ 大概率被选中。模拟 60 天：面次数极差 3、无固定周期、相邻重复 2/60 ✓
    n > 面数（离线 ≥3 天）时：前 10 个走骰子，其余按 _LIFE_DAILY 顺序循环补。"""
    k = min(n, len(_LIFE_DAILY))
    pool, out = list(_LIFE_DAILY), []
    while len(out) < k and pool:
        tot = sum(_life_face_days(q, f) + 1 for f in pool)
        r, acc = random.random() * tot, 0.0
        for f in pool:
            acc += _life_face_days(q, f) + 1
            if r <= acc:
                out.append(f); pool.remove(f); break
        else:
            out.append(pool.pop())
    i = 0
    while len(out) < n:
        out.append(_LIFE_DAILY[i % len(_LIFE_DAILY)]); i += 1
    return out


def _life_guess_faces(lines):
    """零标注兜底：按面级关键词给每行猜一个面（**只**用于更新 last，不进方向/物象层）。"""
    out = []
    for l in lines:
        s = str(l)
        if _LIFE_BIG_RE.search(s):
            continue                      # 大事行不进面层（突发面不参与骰子）
        best, bn = None, 0
        for face, words in _LIFE_FACE_WORDS:
            n = sum(1 for w in words if w in s)
            if n > bn:
                best, bn = face, n
        if best:
            out.append(best)
    return out


def _life_mark_faces(q, faces, day=None):
    """零标注兜底：只更新 tree[面]["last"]（面层骰子的依据）；方向/物象层一律不动。
    day 由按段刷新传入（该段所属日期）；不传则用今天（兼容旧调用）。"""
    day = day or datetime.now().strftime("%Y-%m-%d")
    tree = q.setdefault("tree", {})
    for f in faces:
        tree.setdefault(f, {"last": None, "subs_recent": [], "props": {}})["last"] = day
    q["updated"] = day
    return q


def _life_class_table(q, faces):
    """注入用：两级 —— 只展开本次要写的面（其余面不列，控注入量）。
    每面列出 subs_recent 之外的可用方向（"还有这些方向没写过"）+ 各方向已写物象。"""
    tree = q.get("tree") or {}
    out = [f"【本次要写的面（分面表见上面 ④）】{'、'.join(faces)}"]
    dsc = []
    for f in faces:
        d = _life_face_days(q, f)
        dsc.append(f"{f} " + ("还没写过" if d >= 999 else ("今天" if d == 0 else "%d 天前" % d)))
    out.append("【各面距上次写】" + " · ".join(dsc))
    out.append("【这几个面下面已经写过的 —— 同一方向、同一物象都别再重复】")
    for f in faces:
        e = tree.get(f) or {}
        subs = _LIFE_TREE.get(f) or ()
        recent = e.get("subs_recent") or []
        avail = [s for s in subs if s not in recent]
        head = f"- {f}" + (f"（还有这些方向没写过：{'、'.join(avail)}）" if avail else "（方向都用过了）")
        out.append(head)
        props_all = e.get("props") or {}
        for s in subs:
            pl = props_all.get(s) or []
            if pl:
                out.append(f"  - {s}：{'、'.join(pl)}")
    return "\n".join(out)


def _life_strip_props(lines):
    """把行尾『〔子类·物象〕』剥掉 → (干净行, [(面, 子类, 物象), ...])。
    子类不在 _LIFE_CLASSES 里、物象为空或过长(>8字) → 丢弃（防模型自创类目/写整句）。
    2026-09-28 补三处校验（真因：『下雨』是天气季节的合法子类，本就能过 in body 匹配；
       真正脏的是 ① 大事行 face 强制=突发但 sub 未验必须属突发面 → 面-子类错配
       （突发·下雨·桂花）；② 物象=面名/子类名 → 伪物象（突发·磕碰·突发））：
       ① 子类精确匹配（取分隔段首段，逐字 ∈ _LIFE_CLASSES，不再 in body 子串包含）
       ② 子类归属校验（_LIFE_SUB_OF 反查；大事行子类必须属于「突发」面，否则丢弃）
       ③ 物象不许是面名或子类名
    ⚠️ 带（还没跟他讲过）标记的行归「突发」面（大事独立通道，代码按标记判定，不靠模型报）。"""
    clean, got = [], []
    for l in lines:
        for m in _LIFE_TAG_RE.finditer(l):
            body = m.group(1)
            # ① 子类精确匹配：取分隔段第一段；不再用 in body（包含判断）——
            #    防「body 里恰好含某个合法子类字面」时把非首段文字当子类
            _segs = [p.strip(" 　-—·") for p in re.split(r"[·・|/／、,，:：]", body)]
            sub = _segs[0] if _segs and _segs[0] in _LIFE_CLASSES else None
            if not sub:
                continue
            # ② 子类归属校验：反查子类真面；大事行（带标记）的子类必须属于「突发」面，
            #    否则丢弃 —— 防面-子类错配（face 强制=突发，sub 却是别的面合法子类）
            _face_of = _LIFE_SUB_OF.get(sub)
            if not _face_of:
                continue
            if _LIFE_BIG_RE.search(l):
                if _face_of != _LIFE_BIG:
                    continue
                face = _LIFE_BIG
            else:
                face = _face_of
            # ③ 物象：取子类之后的第一个非空段；不许是面名/子类名（防〔磕碰·突发〕伪物象）
            prop = next((p for p in _segs[1:] if p), "")
            if 1 <= len(prop) <= 8 and prop not in _LIFE_TREE and prop not in _LIFE_CLASSES:
                got.append((face, sub, prop))
        s = _LIFE_TAG_RE.sub("", l).rstrip()
        if s.strip() and s.strip() != "-":
            clean.append(s)
    return clean, got

def _life_q_update(q, got):
    """本轮新写的 (面, 子类, 物象) 入队：
    面.last=今天（轮转用）；子类进 subs_recent（FIFO，上限=该面子类数-1，永远留≥1 个没用过的方向）；
    物象插该子类队列头部，超上限裁尾部（= 先入栈的慢慢沉到底部，到上限之外被剔除 = 解禁，既定口径）。"""
    today = datetime.now().strftime("%Y-%m-%d")
    tree = q.setdefault("tree", {})
    for face, sub, prop in got:
        e = tree.setdefault(face, {"last": None, "subs_recent": [], "props": {}})
        e["last"] = today
        recent = [x for x in (e.get("subs_recent") or []) if x != sub]
        recent.insert(0, sub)
        maxsub = max(1, len(_LIFE_TREE.get(face) or ()) - 1)
        e["subs_recent"] = recent[:maxsub]
        props = e.setdefault("props", {})
        pl = [x for x in (props.get(sub) or []) if x != prop]
        pl.insert(0, prop)
        props[sub] = pl[:_LIFE_QUEUE_MAX]
    q["updated"] = today
    return q


def _life_split(line):
    """条目行 → (label, text)。'- ' 前缀可有可无（模型容错）；无标签按今天。"""
    s = line.strip()
    if s.startswith("- "):
        s = s[2:].strip()
    for lab in _LIFE_LABELS:
        if s == lab:
            return lab, ""
        if s.startswith(lab + "：") or s.startswith(lab + ":"):
            return lab, s[len(lab):].lstrip("：:").strip()
    return "", s


def _life_roll(lines, w):
    """旧条目整体下移 w 层：今天→昨天→前天→[前几天]→[更早]（[更早]封顶）。
    返回 [(label, text), ...]；无标签行按今天下移。"""
    w = max(1, int(w))
    out = []
    for l in lines:
        lab, txt = _life_split(l)
        if not txt:
            continue
        lv = _LIFE_LEVEL.get(lab, 0)
        out.append((_LIFE_INV[min(lv + w, 4)], txt))
    return out


def roll_and_merge(old_lines, new_lines, w, cap=12, tail_max=60):
    """生活事件刷新核心记账（纯函数）：
    ① 旧条目整体下移 w 层  ② 新条目插到最上面  ③ 超 cap 从最老层裁（绝不牺牲今天/昨天）
    ④ [更早] 合并成一行、限 tail_max 字（超了丢最早的=保留最近的）。
    cap 2026-11-29：10 → 12（_LIFE_PER_DAY 提到 3 后，今天/昨天/前天 3 层各 3 条 +
      [前几天]/[更早] 各 1 条 = 11，原 10 会白裁掉聚合行）。
    返回 (merged, dropped)：merged=最终条目行（统一 '- 标签：文本'）；dropped=被裁旧条目 [(label, text)] 供归档。"""
    rest = [(_LIFE_LEVEL[lab], lab, txt) for (lab, txt) in _life_roll(old_lines, w)]
    fresh = []
    for l in new_lines:
        lab, txt = _life_split(l)
        if not txt:
            continue
        fresh.append((_LIFE_LEVEL.get(lab, 0), lab, txt))
    all_ = rest + fresh
    # [更早] 合并成一行（限长；保留最近的）；被挤掉的进 dropped 供归档，不许凭空消失
    older = [(lv, lab, txt) for (lv, lab, txt) in all_ if lab == "[更早]"]
    others = [(lv, lab, txt) for (lv, lab, txt) in all_ if lab != "[更早]"]
    dropped = []
    if older:
        buf = ""
        for (_, _, t) in reversed(older):
            cand = (t + "；" + buf) if buf else t
            if len(cand) > tail_max and buf:
                dropped.append(("[更早]", t))
                continue
            buf = cand
        others.append((4, "[更早]", buf))
    others.sort(key=lambda x: x[0])            # 层小的在前（今天最顶），稳定排序保原顺序
    # ★ 每层最多「_LIFE_PER_DAY 条日常 + 1 条大事」（2026-11-29：2→_LIFE_PER_DAY，
    #   与生成端同源，避免"生成 3 条、保留 2 条"两边口径打架；大事独立成条，不占日常名额）
    #   判断依据：这条带不带（还没跟他讲过）标记 —— （2026-09-28 口径）
    _per_layer, _kept = {}, []
    for e in others:
        _isbig = bool(re.search(r"[（(]还没跟他讲过", e[2]))
        _k2 = (e[0], _isbig)
        _n = _per_layer.get(_k2, 0)
        if _n < (1 if _isbig else _LIFE_PER_DAY):
            _per_layer[_k2] = _n + 1
            _kept.append(e)
        else:
            dropped.append((e[1], e[2]))
    others = _kept
    # 超 cap 从最老层裁，绝不牺牲今天/昨天（lv 0/1 不裁）
    while len(others) > cap:
        victim = None
        for lv in range(4, 1, -1):
            idx = next((i for i, e in enumerate(others) if e[0] == lv), None)
            if idx is not None:
                victim = others.pop(idx)
                break
        if victim is None:
            break
        dropped.append((victim[1], victim[2]))
    merged = [f"- {lab}：{txt}" for (_, lab, txt) in others]
    return merged, dropped


# ============================================================
# 产出审核判据 + 批头日期锚（交办单 生活刷新产出审核-20261024，2026-10-25 落地）
#   判据纯形态（长度 / 分句数 / 第一人称主语），不判内容、不用「含心情词」。
#   校准依据（「最近的事」滚动历史全量 9 条，tests/probe_life_audit_20261025.py，32/32 绿）：
#     素材点 len ∈ [44, 97]、segs ∈ [5, 10]、主语我全 0；唯一讲稿 :11 仅在长度上独占
#     （111 vs 次高 97）——segs/主语与讲稿不相关，两票制会把 :11 漏放 ⇒ 单票制，
#     LEN=105 落在可行窗口 (97, 111] 内、双侧留余量。
#   误伤代价可控：单票命中只是送去归一压短，只有归一后复查仍不过才降级丢弃。
#   「我」排除 我妈/我们/我的/我家 复合词（那是合法人物提及，不是主语叙事）。
# ⛔ 日期只许半角 []：全角【】/〔〕会被 _LIFE_TAG_RE 当物象标注整段剥除（_life_strip_props 直接 sub）。
# ============================================================
_LIFE_LECTURE_LEN = 160    # 正文字符阈值（2026-12-05：原始事件上限 150 字，判据留 10 字余量）
_LIFE_LECTURE_SEG = 16     # 分句数阈值（，；。！？计）——150 字叙事允许更多分句，只挡连写流
_LIFE_LECTURE_WO = 4       # 主语「我」次数阈值（排除复合词）——叙事可以有人称，不再按素材点卡 3
_LIFE_LECTURE_EXEMPT = ("今天是特别的", "补一条昨天")   # 链条事件 today/catchup 联动块豁免


def _life_lecture_bad(line):
    """讲稿形态判据（纯函数）：True = 像讲稿、该拒收送归一。
    内部先剥行尾〔子类·物象〕与（还没跟他讲过…）标注再量形态；链条块豁免。
    单票制（任一信号命中即拒）——归一是可回环的，误伤代价只是压短重写。"""
    s = str(line)
    if any(k in s for k in _LIFE_LECTURE_EXEMPT):
        return False
    _lab, txt = _life_split(s)
    txt = _LIFE_TAG_RE.sub("", txt)                     # 剥全角〔〕标注（半角日期不受影响）
    txt = re.sub(r"[（(]还没跟他讲过[^）)]*[）)]", "", txt).strip()
    # 2026-12-05：池子新格式的日期/时刻/主体/情绪/载体前缀不算正文，先剥掉再量长度。
    txt = re.sub(r"^-?\s*(\d{4}-\d{2}-\d{2}\s+)?(\d{2}:\d{2}\s+)?\[[^\]]+\]\s*", "", txt)
    txt = re.sub(r"(\s#[^\s#]+)+\s*$", "", txt)
    txt = re.sub(r"\s@(线上|当面)\s*$", "", txt).strip()
    if not txt:
        return False
    if len(txt) >= _LIFE_LECTURE_LEN:
        return True
    if len(re.findall(r"[，；。！？]", txt)) >= _LIFE_LECTURE_SEG:
        return True
    if len(re.findall(r"我(?![妈们的])", txt)) >= _LIFE_LECTURE_WO:
        return True
    return False


_LIFE_DATE_RE = re.compile(r"^\[\d{4}-\d{2}-\d{2}\]\s*")


def _life_stamp_dates(lines, today=None):
    """批头日期锚（写入时盖章）：新条目按标签落半角 [YYYY-MM-DD]。
    只盖 今天/昨天/前天 三层（[前几天]/[更早] 是区间、无标签行不补——硬写会造假）；
    已带日期的行幂等跳过；下移时标签变、日期不动（日期是绝对事实）。
    ⚠️ 存量旧条滚动下来没日期属合法态（日期只在新写时盖），别当失败。"""
    if today is None:
        today = datetime.now().date()
    _off = {"今天": 0, "昨天": 1, "前天": 2}
    out = []
    for l in lines:
        lab, txt = _life_split(l)
        if lab in _off and txt and not _LIFE_DATE_RE.match(txt):
            out.append(f"- {lab}：[{(today - timedelta(days=_off[lab])).isoformat()}] {txt}")
        else:
            out.append(l)
    return out


def _life_mark_date(line):
    """解析行内'（还没跟他讲过 MM/DD）'标记 → date 对象；无则 None。"""
    m = re.search(r"[（(]还没跟他讲过 (\d{2})/(\d{2})[）)]", line)
    if not m:
        return None
    try:
        return datetime(datetime.now().year, int(m.group(1)), int(m.group(2))).date()
    except Exception:
        return None


def _life_norm_mark(line, mmdd):
    """落盘前：裸标记 → 带日期标记（供 7 天兜底自动摘）"""
    if "还没跟他讲过" in line and not re.search(r"还没跟他讲过 \d{2}/\d{2}", line):
        return re.sub(r"[（(]还没跟他讲过[）)]", f"（还没跟他讲过 {mmdd}）", line)
    return line


def load_contacts_nick(contacts_file: Path) -> dict:
    """读 contacts.json → {uid: nickname}"""
    try:
        data = json.loads(contacts_file.read_text(encoding="utf-8-sig"))
        return {item.get("uid"): item.get("nickname") or item.get("name") for item in data}
    except Exception:
        return {}
