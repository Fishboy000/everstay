# -*- coding: utf-8 -*-
"""
setup.py · 首次运行初始化向导（分板块引导）

按板块引导新用户完成初始化，生成能直接启动的本地配置：
  ① 模型服务      选一个大模型 Provider + 填 API Key（可选独立 aux provider）
  ② 你的信息      你的名字（TA 怎么称呼你）/ 人称 / 简介 / QQ / 所在地 / 身份背景
  ③ 世界观        世界形态（两个世界+门 / 同一个世界）+ 称呼 {near}/{far}/{gate}
  ④ 角色设定      角色是谁：名字、昵称、一句话人设、性格、日常、喜好、说话方式、关系、边界
  ⑤ 时间线        角色/你的生日、入学年份、重要的关系日子（用于自动算年龄/年级/关系日子过了多久，可留空）
  ⑥ 生活词表      角色的专属锚词（一说必指的日常主词，可留空）
  ⑦ 偏好与玩法    主动消息开关/时段、启用哪些插件（去那边 / QQ / 手机端 / 开发者管理 / 聊天背景）

运行：
    python setup.py              # 交互式引导（命令行版）
    python setup.py --json a.json # 从 a.json 读答案（非交互，便于自动化/CI）

产出（全部落在本地，且均已被 .gitignore 忽略，不会随代码泄露）：
    api_brain/providers/<provider>.json      # 填入了 api_key（若提供）
    api_brain/personas/<角色名>.json          # 新角色声明
    companion-ui/人格/                        # 当前人格：设定.md / 生活锚点.md / 生活素材.md + 头像（gitignore）
companion-ui/记忆/                        # 记忆模板（与人格并列，gitignore）
    companion-ui/他/                         # 用户侧记忆空模板
    api_brain/brain_config.json              # 主配置（缺失时从 example 复制）
    api_brain/world.json                     # 世界观用词（{near}/{far}/{gate}）
    api_brain/time_anchors.json              # 时间线锚点
    api_brain/instance_lexicon.json          # 生活词表（仅填了锚词时生成）

--json 答案文件字段（均可缺省，缺省走默认值）：
    {
      "provider": "deepseek",           # 主 provider 名（providers/ 下除 _ 开头外的文件名）
      "api_key": "sk-xxx",              # API Key；留空则依赖 api_key_env 环境变量
      "aux_provider": "",               # 后台记忆维护 provider（空 = 跟随主 provider）

      "user_name": "我",                # 你的名字（TA 怎么称呼你）
      "user_gender": "男",              # 你的性别（男/女；后台自动对应 user_pronoun 他/她）
      "user_pronoun": "他",             # 规则里的他/她（不填 user_gender 时兼容旧写法；默认 他）
      "user_profile_line": "",          # 你的一句话简介（可选）
      "user_qq_id": 10000,              # 你的 QQ 号（可选）
      "user_place": "",                 # 你所在的地方 / 城市（可选，供 {user_place}）
      "user_background": "",            # 你的身份 / 背景一句话（可选，供 {user_background}）

      "persona_name": "小满",           # 角色名
      "short_name": "满满",             # 昵称（空 = 同角色名）
      "identity_line": "你是小满，…",    # 一句话人设
      "call_user": "",                  # TA 怎么称呼你（空 = user_name）
      "persona_age_text": "",           # 年龄 / 阶段（写进人格设定，如「24 岁」）
      "persona_job": "",                # 做什么的（写进人格设定）
      "persona_traits": "",             # 性格（多行，空 = 模板默认）
      "persona_daily": "",              # 日常（多行，空 = 模板默认）
      "persona_likes": "",              # 喜欢
      "persona_dislikes": "",           # 不喜欢
      "persona_speech": "",             # 说话方式
      "persona_relation": "",           # 和你的关系 / 怎么认识
      "persona_boundaries": "",         # 边界 / 雷区 / 不聊的话题

      "world_near": "这边",             # 角色这边叫什么
      "world_far": "那边",              # 对方那边叫什么
      "world_gate": "门",               # 连接两边的门叫什么

      "persona_birth": "2002-05-21",    # 角色生日 YYYY-MM-DD（可空）
      "persona_enroll_year": 2024,      # 角色入学年份（学生才填，可空）
      "user_birth": "",                 # 你的生日（可空）
      "user_enroll_year": null,         # 你的入学年份（可空）
      "together_date": "",              # 重要的关系日子（可空；不一定是恋爱关系起点）

      "anchor_words": ["看云", "旧书市"],  # 角色专属锚词（可空 / 也可传逗号分隔字符串）

      "proactive_enabled": true,        # 主动消息总开关
      "proactive_window_start": "08:00",# 主动消息可发时段起
      "proactive_window_end": "23:00",  # 主动消息可发时段止
      "proactive_max_per_day": 5,       # 每日上限
      "plugin_warp": true,              # 去那边（世界切换）
      "plugin_qq": true,                # QQ 链路
      "plugin_phone": true,             # 手机端
      "plugin_memory": true,            # 记忆网络
      "plugin_background": true         # 聊天背景
    }
"""
import difflib
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent

API_DIR = ROOT / "api_brain"
BRAIN_CONFIG = API_DIR / "brain_config.json"
BRAIN_CONFIG_EXAMPLE = API_DIR / "brain_config.example.json"
PROVIDERS_DIR = API_DIR / "providers"
PERSONAS_DIR = API_DIR / "personas"
PERSONA_EXAMPLE = PERSONAS_DIR / "_example.json"
WORLD_FILE = API_DIR / "world.json"
TIME_ANCHORS_FILE = API_DIR / "time_anchors.json"
LEXICON_EXAMPLE = API_DIR / "instance_lexicon.example.json"
LEXICON_FILE = API_DIR / "instance_lexicon.json"
DIALECT_PACKS_FILE = API_DIR / "rules" / "dialect_packs.json"   # 内置方言包（按地区自适应）
LIFE_EXAMPLE = ROOT / "companion-ui" / "人格示例" / "生活素材.md"

PERSONA_ROOT = ROOT / "companion-ui" / "人格"      # 当前人格目录（与稳定版一致：设定.md / 生活锚点.md / 生活素材.md 直接放这里，gitignore）
PERSONA_MEM_ROOT = ROOT / "companion-ui" / "记忆"  # 记忆目录（与人格并列，对应 runtime 的 MEM_DIR，gitignore）
AVATAR_DIR = ROOT / "companion-ui" / "ui" / "avatar"
DEFAULT_AVATAR = AVATAR_DIR / "default_avatar.png"                 # 旧中性默认（兜底）
DEFAULT_AVATAR_FEMALE = AVATAR_DIR / "default_avatar_female.png"  # 默认头像 · 女版（星夜月光剪影）
DEFAULT_AVATAR_MALE = AVATAR_DIR / "default_avatar_male.png"      # 默认头像 · 男版（极光黎明剪影）
HIM_ROOT = ROOT / "companion-ui" / "他"            # 用户侧记忆（gitignore）

RULE_CONSISTENCY = "{ROOT}/api_brain/rules/core/角色一致性.md"

PLUGIN_KEYS = ("warp", "qq", "phone", "memory", "background")

# 2026-12-27 世界形态两套模板（world.json.mode）：
#   two = 两个世界 + 一扇门（三态 online / sim_face / sim_phone）
#   one = 同一个世界（没有两界线上线；两条线：sim_phone 线上·手机聊天 / sim_face 线下·见面互动；QQ 归到小手机）
WORLD_TWO = {
    "mode": "two",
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
WORLD_ONE = {
    "mode": "one",
    # 同一个世界的默认地名：给同城两个片区（不能再用两界味的「这边/你那边」，否则引导 AI 会照抄成两个世界）
    "worlds": {"near": "城西", "far": "城东"},
    "carriers": {
        "sim_face": {"label": "线下 · 见面", "rule": "世界与载体-同世界.md#世界申明（通用·同世界）,面对面",
                     "visible": True, "time_jump": True, "media": False},
        "sim_phone": {"label": "线上 · 手机", "rule": "世界与载体-同世界.md#世界申明（通用·同世界）,手机",
                      "visible": False, "time_jump": True, "media": True},
    },
    "overrides": {"sim_face": "变体 A", "sim_phone": "变体 B"},
}
WORLD_DEFAULT = WORLD_TWO

# 2026-12-27 同世界（one）的地理关系：同城还是异地，是 persona / world 两边 prompt 共享的硬信息
WORLD_GEOS = {
    "same_city": {
        "label": "同城·不同片区",
        "short": "同城不同片区",
        "hint": "同一座城市里的两个片区，坐车或地铁半小时到一小时能见",
        "near": "城西", "far": "城东",
        "summary": "同一个世界，两个人在同一座城、各住一头（TA 在城西，你在城东），各自过日子。平时不在一块儿就用手机发消息，想见面坐趟车半小时就能到。",
    },
    "close": {
        "label": "同城·住得近",
        "short": "同城住得近",
        "hint": "同一座城、住得很近（同小区或就隔几条街），走几分钟或十几分钟就到",
        "near": "梧桐里", "far": "河滨路",
        "summary": "同一个世界，两个人都住在城里、离得很近（TA 在梧桐里，你在河滨路），走几步路就能到。平时不在一块儿就用手机发消息，想见面随时能过来。",
    },
    "nearby": {
        "label": "异地·1~2小时",
        "short": "异地一两小时",
        "hint": "两座邻近的城市，坐车或高铁一两个小时能见",
        "near": "临江市", "far": "云州市",
        "summary": "同一个世界，两个人在邻近的两座城市（TA 在临江市，你在云州市），坐车或高铁一两个小时能见。平时不在一块儿就用手机发消息，想见面周末坐趟车就过去。",
    },
    "far": {
        "label": "异地·较远",
        "short": "异地较远",
        "hint": "两座离得比较远的城市，见面要坐高铁或飞机好几个小时",
        "near": "北川", "far": "南屿",
        "summary": "同一个世界，两个人在离得比较远的两座城市（TA 在北川，你在南屿），见一面要坐好几个小时的高铁或飞机。平时靠手机发消息，见面得提前约好时间。",
    },
}
WORLD_GEO_ORDER = ("same_city", "close", "nearby", "far")


def _norm_world_geo(v, world_mode="one"):
    """地理关系归一化：same_city / close / nearby / far；两界模式返回空串。"""
    if _norm_world_mode(world_mode) != "one":
        return ""
    s = str(v or "").strip().lower()
    alias = {
        "同城": "same_city", "same": "same_city", "same_city": "same_city", "city": "same_city",
        "不同片区": "same_city", "同城不同片区": "same_city", "同城·不同片区": "same_city",
        "住得近": "close", "close": "close", "同城住得近": "close", "同城·住得近": "close", "near": "close", "nearby_same_city": "close",
        "异地": "nearby", "nearby": "nearby", "nearby_city": "nearby", "1~2小时": "nearby", "异地·1~2小时": "nearby", "异地一两小时": "nearby",
        "far": "far", "long": "far", "long_distance": "far", "异地较远": "far", "异地·较远": "far", "远方": "far",
    }
    return alias.get(s, "same_city")


def _geo_info(geo, world_mode="one"):
    g = _norm_world_geo(geo, world_mode)
    return WORLD_GEOS.get(g or "same_city") or WORLD_GEOS["same_city"]


def _clean_user_place(v):
    """用户在 ② 填写的真实所在地；空白/虚拟标记 → 空串（表示没填，用虚拟地名）。"""
    s = str(v or "").strip()
    return s if (s and s not in ("虚拟", "未填", "未知")) else ""


def _anchored_geo_defaults(geo, user_place=""):
    """同一世界默认地名：用户填了真实城市 → 锚定该城市（只用城市名+方位/街巷泛称，不编造行政区名）；
    没填 → 用固定的虚拟占位。返回 (near, far, summary)。"""
    g = _norm_world_geo(geo, "one")
    info = WORLD_GEOS[g]
    p = _clean_user_place(user_place)
    if not p:
        return info["near"], info["far"], info["summary"]
    if g == "same_city":
        return (f"{p}城西", f"{p}城东",
                f"同一个世界，两个人在{p}同城不同片区（TA 在{p}城西，你在{p}城东），各自过日子。"
                f"平时不在一块儿就用手机发消息，想见面坐趟车半小时就能到。")
    if g == "close":
        return (f"{p}·梧桐里", f"{p}·河滨路",
                f"同一个世界，两个人都住在{p}、离得很近（TA 在{p}·梧桐里，你在{p}·河滨路），走几步路就能到。"
                f"平时不在一块儿就用手机发消息，想见面随时能过来。")
    if g == "nearby":
        return (info["near"], p,
                f"同一个世界，你住在{p}，TA 住在邻近的{info['near']}，坐车或高铁一两个小时能见。"
                f"平时不在一块儿就用手机发消息，想见面周末坐趟车就过去。")
    return (info["near"], p,
            f"同一个世界，你住在{p}，TA 住在离得较远的{info['near']}，见一面要坐好几个小时的高铁或飞机。"
            f"平时靠手机发消息，见面得提前约好时间。")


def _world_place_block(user_place, geo="same_city"):
    """同一个世界的【用户所在地】规则块：真实城市锚定 vs 未填用虚拟占位。"""
    g = _norm_world_geo(geo, "one")
    p = _clean_user_place(user_place)
    if not p:
        return ("【用户所在地（未填）】用户没填真实城市：near/far 一律使用下方【地理关系】给出的虚拟默认地名"
                "（或用户方向里明确说出的地名），禁止自己引入真实城市名。\n")
    city_rule = {
        "same_city": (
            f"同城不同片区：near/far 必须锚定这个城市，默认写成「{p}城西」「{p}城东」"
            f"（用户方向里自己写了具体片区/区县就按用户的写）；summary 写明两人都在{p}、同城不同片区。"
        ),
        "close": (
            f"同城住得近：near/far 必须锚定这个城市，默认写成「{p}·梧桐里」「{p}·河滨路」"
            f"（用户方向里给了小区/街巷就按用户的写）；summary 写明两人都在{p}、住得很近。"
        ),
        "nearby": (
            f"异地·1~2小时：用户住 {p}；TA 住一座确实邻近 {p}、坐车/高铁一两个小时能到的城市（写真实城市名，near），"
            f"far 写用户所在的 {p}；summary 写清两城之间怎么走、大概多久。"
        ),
        "far": (
            f"异地·较远：用户住 {p}；TA 住一座离 {p} 较远的城市（高铁/飞机好几个小时，near），"
            f"far 写用户所在的 {p}；summary 写清距离和见面要提前约。"
        ),
    }[g]
    return (
        f"【用户所在地（用户填了真实城市：{p}）】{city_rule}\n"
        f"⚠️ 用户只给了城市名时，不要自己编造具体行政区名（如「武侯区」「锦江区」之类，除非用户自己写了）——"
        f"用「城市名 + 城东/城西/城南/城北/老城区/新区」或街巷泛称就够了。\n"
    )


def _world_template(mode, geo=None):
    if _norm_world_mode(mode) == "one":
        g = _norm_world_geo(geo, "one")
        info = WORLD_GEOS[g]
        d = dict(WORLD_ONE)
        d["worlds"] = {"near": info["near"], "far": info["far"]}
        d["geo"] = g
        return d
    return WORLD_TWO


def _norm_world_mode(v):
    return "one" if str(v or "").strip().lower() in ("one", "same", "single", "1", "同", "同一", "同一个") else "two"

TIME_ANCHORS_DOC = ("时间线锚点（不变量，由初始化引导填写）。代码据此算值，每轮替换注入文本里的 "
                    "{{年龄}}/{{年级}}/{{在一起}}/{{他的年级}}。改完不必重启 brain（按 mtime 重读）。"
                    "null = 未填，对应变量不注入。")

# 用户侧「他」目录的空模板（中性，不泄露任何实例内容）
HIM_TEMPLATES = {
    "默契.md": "# 默契\n\n> 相处默契的沉淀，由记忆系统维护。新装时为空。\n\n## 相处默契\n\n## 默契候选\n",
    "我们.md": "# 我们\n\n> 我们之间的里程碑与近期印象，由记忆系统维护。\n\n## 我们的里程碑\n\n## 近期印象\n\n## 待固化\n",
    "约定.md": "# 约定\n\n> 约定过的事，由记忆系统维护。\n\n## 约定\n",
    "他说的.md": "# 他说的\n\n> 对方说过的话，由记忆系统维护。\n\n## 他说的\n",
    "档案.md": "# 他\n\n> 我眼里的他，由记忆系统维护。\n\n## 身份\n\n## 家庭\n\n## 他怎么叫我\n\n## 其他\n",
}

MEMORY_NETWORK_EMPTY = {"memories": [], "aspects": {}}

# 记忆文件空模板（角色侧）
MEM_EXAMPLE = ("# 记忆\n\n"
               "> 自动沉淀的分区记忆。新装时为空；聊得多了，记忆系统会往下面追加 `## ` 分区。\n"
               "> 空着也能正常聊天——这是安装后的正常状态，不是坏了。\n")
IMPRESSION_EXAMPLE = ("# 印象卡\n\n"
                      "> 这里记录「对方是个什么样的人」的沉淀结论，由记忆系统维护。\n"
                      "> 新装时为空——空着也能正常聊天。\n\n## 待固化\n")
RECENT_EXAMPLE = ("# 最近几天\n\n"
                  "> 这几天的零碎，想起来就用，过两天自然就淡了。新装时为空。\n\n## 最近几天\n")


def eprint(*a):
    print(*a, file=sys.stderr)


def safe_input(prompt):
    """交互输入：剥首尾空白；EOF/中断返回空串（便于 Ctrl+C 退出）。"""
    try:
        return input(prompt).strip()
    except (EOFError, KeyboardInterrupt):
        print()
        sys.exit(130)


def ask_yes_no(prompt, default=True):
    hint = " [Y/n] " if default else " [y/N] "
    ans = safe_input(prompt + hint).strip().lower()
    if not ans:
        return default
    return ans in ("y", "yes", "是", "1", "true", "on")


def as_bool(v, default):
    """宽松转 bool：兼容 GUI 传 bool / CLI 传 'y'/'on'/'1'。"""
    if isinstance(v, bool):
        return v
    if v is None:
        return default
    if isinstance(v, (int, float)):
        return bool(v)
    s = str(v).strip().lower()
    if not s:
        return default
    return s in ("1", "true", "yes", "y", "on", "是", "开")


def normalize_date(s):
    """把用户输入的日期整理成 YYYY-MM-DD；空/非法返回 None。
    兼容 2002-5-21 / 2002/5/21 / 2002.5.21 / 2002年5月21日 / 20020521 / 全角数字等常见写法，
    并校验真实日历日期与 1900–2100 年份范围（防呆：别让格式差异导致写空或写失败）。"""
    s = str(s or "").strip()
    if not s:
        return None
    s = s.translate(str.maketrans("０１２３４５６７８９／－．", "0123456789/-.")).strip()
    m = (re.match(r"^(\d{4})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})\s*日?$", s)
         or re.match(r"^(\d{4})(\d{2})(\d{2})$", s)
         or re.match(r"^(\d{4})\s+(\d{1,2})\s+(\d{1,2})$", s))
    if not m:
        return None
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if not (1900 <= y <= 2100):
        return None
    try:
        return datetime(y, mo, d).strftime("%Y-%m-%d")
    except ValueError:
        return None


def normalize_year(v):
    """入学年份 → int；空/非法返回 None。兼容 '2024' / '2024年' / '2024.0' / 全角数字。"""
    s = str(v or "").strip().translate(str.maketrans("０１２３４５６７８９", "0123456789")).strip()
    if not s:
        return None
    if re.match(r"^\d{4}$", s):
        y = int(s)
    else:
        m = re.match(r"^(\d{4})(?:\.0+)?\s*年?$", s)
        if not m:
            return None
        y = int(m.group(1))
    return y if 1900 <= y <= 2100 else None


def list_providers():
    """列出可用的 provider（排除 _ 开头的模板文件），返回 [(name, dict), ...]。"""
    out = []
    for p in sorted(PROVIDERS_DIR.glob("*.json")):
        if p.stem.startswith("_"):
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        out.append((p.stem, data))
    return out


def pick_provider(providers, preset=""):
    """交互式选择 provider；preset 命中则直接返回。返回 provider 名。"""
    if preset:
        for name, _ in providers:
            if name == preset:
                return name
        eprint(f"[warn] 未找到 provider '{preset}'，回退到交互选择")
    print("\n可选的大模型 Provider：")
    for i, (name, data) in enumerate(providers, 1):
        label = data.get("label") or name
        model = data.get("model") or "auto"
        base = data.get("base_url") or ""
        env = data.get("api_key_env") or ""
        tag = f"（key 环境变量 {env}）" if env else ""
        print(f"  {i}. {name}  ·  {label}  ·  model={model}  ·  {base}{tag}")
    default_name = "deepseek" if any(n == "deepseek" for n, _ in providers) else providers[0][0]
    ans = safe_input(f"输入序号或名字（默认 {default_name}）：")
    if not ans:
        return default_name
    if ans.isdigit():
        idx = int(ans)
        if 1 <= idx <= len(providers):
            return providers[idx - 1][0]
    for name, _ in providers:
        if name == ans:
            return name
    eprint(f"[warn] 无法识别 '{ans}'，使用默认 {default_name}")
    return default_name


def write_provider_key(provider_name, api_key):
    """把 api_key 写进 providers/<name>.json 的 api_key 字段（保留其余字段）。"""
    path = PROVIDERS_DIR / f"{provider_name}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["api_key"] = api_key
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return data


AUX_PROVIDER_NAME = "aux"


def write_aux_provider(answers):
    """后台记忆/写侧独立辅助模型：
      · 前端/CLI 传了结构化字段（aux_enabled / aux_preset / aux_model / aux_api_key / aux_base_url）时走这里：
          - aux_enabled=False → 清空 answers["aux_provider"]（跟随主模型）
          - aux_enabled=True  → 以所选预设 provider 文件为底，覆盖 base_url/model/api_key，
                                另存为 api_brain/providers/aux.json，并把 answers["aux_provider"] 指向 "aux"
      · 没传结构化字段（老 CLI 直接填 provider 名）→ 不动，沿用旧逻辑（aux_provider=已有 provider 名）。
    返回 {"used","enabled","ok","written":[相对路径],"summary"/"error"}。"""
    a = answers if isinstance(answers, dict) else {}
    structured = any(k in a for k in ("aux_enabled", "aux_preset", "aux_model", "aux_api_key", "aux_base_url"))
    if not structured:
        return {"used": False, "enabled": bool(str(a.get("aux_provider") or "").strip()),
                "ok": True, "written": [], "summary": ""}
    enabled = as_bool(a.get("aux_enabled"), False)
    if not enabled:
        a["aux_provider"] = ""
        return {"used": True, "enabled": False, "ok": True, "written": [], "summary": "辅助模型：跟随主模型"}
    preset = str(a.get("aux_preset") or "").strip().lower()
    if not preset:
        ap = str(a.get("aux_provider") or "").strip().lower()
        preset = ap if (ap and ap != AUX_PROVIDER_NAME) else str(a.get("provider") or "deepseek").strip().lower()
    base_path = PROVIDERS_DIR / f"{preset}.json"
    if not base_path.exists():
        return {"used": True, "enabled": True, "ok": False, "written": [],
                "error": f"辅助模型选了未知的提供方「{preset}」"}
    try:
        data = json.loads(base_path.read_text(encoding="utf-8"))
    except Exception as e:
        return {"used": True, "enabled": True, "ok": False, "written": [],
                "error": f"读取提供方基准 {preset}.json 失败：{e}"}
    base_url = str(a.get("aux_base_url") or "").strip().rstrip("/")
    model = str(a.get("aux_model") or "").strip()
    api_key = str(a.get("aux_api_key") or "").strip()
    if preset == "custom":
        if not base_url or not model:
            return {"used": True, "enabled": True, "ok": False, "written": [],
                    "error": "辅助模型选了自定义接口：需要填 Base URL 和模型名"}
        if not (base_url.startswith("http://") or base_url.startswith("https://")):
            return {"used": True, "enabled": True, "ok": False, "written": [],
                    "error": "辅助模型的 Base URL 要以 http:// 或 https:// 开头"}
        data["base_url"] = base_url
        data["api_key_env"] = ""
        is_local = ("localhost" in base_url) or ("127.0.0.1" in base_url) or ("::1" in base_url)
        if not api_key and not is_local:
            return {"used": True, "enabled": True, "ok": False, "written": [],
                    "error": "辅助模型的自定义接口还需要填 API Key"}
    else:
        if base_url:
            data["base_url"] = base_url
        if not model:
            model = str(data.get("model") or "").strip()
    base_eff = str(data.get("base_url") or "")
    is_local = ("localhost" in base_eff) or ("127.0.0.1" in base_eff) or ("::1" in base_eff)
    if not model and not is_local:
        return {"used": True, "enabled": True, "ok": False, "written": [],
                "error": f"请填辅助模型的模型名（提供方：{preset} 的默认模型为空）"}
    if api_key:
        data["api_key"] = api_key
    data["name"] = AUX_PROVIDER_NAME
    data["label"] = f"辅助模型（后台记忆 · 来自 {preset}）"
    data["type"] = data.get("type") or "openai_compatible"
    data["preset"] = preset
    data["model"] = model
    data["notes"] = "初始化引导生成的独立辅助模型配置（后台记忆/写侧用）；可手动改 base_url / api_key / model。"
    path = PROVIDERS_DIR / f"{AUX_PROVIDER_NAME}.json"
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    a["aux_provider"] = AUX_PROVIDER_NAME
    return {"used": True, "enabled": True, "ok": True, "written": [f"api_brain/providers/{AUX_PROVIDER_NAME}.json"],
            "summary": f"辅助模型：{preset} · {model or 'auto'} → providers/{AUX_PROVIDER_NAME}.json"}


def sanitize_name(s):
    """把用户输入整理成安全的目录/文件名。"""
    s = (s or "").strip()
    for ch in '\\/:*?"<>|':
        s = s.replace(ch, "_")
    return s.strip("._ ") or "角色"


def persona_dir_name(persona_name):
    return sanitize_name(persona_name)


def parse_anchor_words(v):
    """锚词：接受 list 或逗号/顿号/空格分隔字符串；去重保序、去空。"""
    if v is None:
        return []
    if isinstance(v, str):
        raw = v.replace("，", ",").replace("、", ",").replace("\n", ",").split(",")
    else:
        raw = []
        for x in v:
            raw.extend(str(x).replace("，", ",").replace("、", ",").split(","))
    out = []
    for w in raw:
        w = w.strip()
        if w and w not in out:
            out.append(w)
    return out


def _multiline(v, default_text):
    """用户填的多行文本：剥首尾空白；空则用默认模板。"""
    s = str(v or "").strip()
    return s if s else default_text


# 2026-12-27 玩家信息默认补全：② 你的信息 留空时也不能让 TA 眼里「你」是空的
USER_DEFAULT_NAME = "你"
USER_DEFAULT_PROFILE = "一个普普通通的年轻人，过着寻常的日子"
USER_DEFAULT_BACKGROUND = "普通人，日子过得简单规律"
USER_DEFAULT_GENDER = "男"


def _user_default_place(answers):
    """所在地留空时的默认值：取对方在 world 里的位置（一界=地理关系里的你那边，两界=你那边）。"""
    a = answers or {}
    wm = _norm_world_mode(a.get("world_mode") or "two")
    if wm == "one":
        g = _norm_world_geo(a.get("world_geo"), "one")
        return WORLD_GEOS[g]["far"]
    return str(a.get("world_far") or "").strip() or "那边"


def fill_user_defaults(answers):
    """把「你的信息」里留空的字段补成普通默认值（并回写进 answers）。
    只在有任意玩家板块答案时调用；用户明确填了的字段原样保留。"""
    a = dict(answers or {})
    a["user_name"] = str(a.get("user_name") or "").strip() or USER_DEFAULT_NAME
    a["user_profile_line"] = str(a.get("user_profile_line") or "").strip() or USER_DEFAULT_PROFILE
    a["user_background"] = str(a.get("user_background") or "").strip() or USER_DEFAULT_BACKGROUND
    g = str(a.get("user_gender") or "").strip()
    if not g and not str(a.get("user_pronoun") or "").strip():
        a["user_gender"] = USER_DEFAULT_GENDER
    elif not g and str(a.get("user_pronoun") or "").strip() in ("他", "她"):
        a["user_gender"] = "男" if a["user_pronoun"] == "他" else "女"
    a["user_place"] = str(a.get("user_place") or "").strip() or _user_default_place(a)
    return a


def resolve_user_pronoun(answers):
    """你的性别 → 规则里的「他/她」：男→他，女→她；兼容直接传 user_pronoun（他/她）。"""
    g = str((answers or {}).get("user_gender") or "").strip()
    if g in ("男", "男生", "male", "Male", "m", "M"):
        return "他"
    if g in ("女", "女生", "female", "Female", "f", "F"):
        return "她"
    p = str((answers or {}).get("user_pronoun") or "").strip()
    return p if p in ("他", "她") else "他"


def build_persona_json(persona_name, answers):
    dname = persona_dir_name(persona_name)
    short_name = answers.get("short_name") or persona_name
    identity_line = (answers.get("identity_line") or "").strip() or \
        f"你是{persona_name}，一个温柔、真诚、记得住小事的人。"
    user_pronoun = resolve_user_pronoun(answers)
    d = {
        "name": persona_name,
        "label": f"{persona_name}（我的伴侣）",
        "dir": "{ROOT}/companion-ui/人格",
        "files": {
            "设定.md": "full",
            RULE_CONSISTENCY: "full",
            "生活锚点.md": "full:stripquote",
        },
        "policy": "all",
        "user_pronoun": user_pronoun,
        "life": "{ROOT}/companion-ui/人格/生活素材.md",
        "memory_file": "{ROOT}/companion-ui/记忆/示例记忆.md",
        "impression_file": "{ROOT}/companion-ui/记忆/印象卡.md",
        "identity_line": identity_line,
        "short_name": short_name,
    }
    _gender = str(answers.get("persona_gender") or "").strip()
    if _gender:
        d["gender"] = _gender   # 角色性别（默认头像按它选女版/男版剪影，运行期读）
    # 规则里的 {user_place} / {user_background} 从 persona.user 取（脑内 _apply_world_words）
    pu = {}
    if str(answers.get("user_name") or "").strip():
        pu["name"] = str(answers.get("user_name")).strip()
    if str(answers.get("user_place") or "").strip():
        pu["place"] = str(answers.get("user_place")).strip()
    if str(answers.get("user_background") or "").strip():
        pu["background"] = str(answers.get("user_background")).strip()
    if pu:
        d["user"] = pu
    return d


def render_persona_md(persona_name, answers):
    """把引导里定下的角色设定拼成 人格设定.md 正文（没填的板块留模板骨架）。"""
    a = answers or {}
    short_name = str(a.get("short_name") or "").strip()
    identity_line = str(a.get("identity_line") or "").strip() or \
        f"你是{persona_name}，一个温柔、真诚、记得住小事的人。"
    user_name = str(a.get("user_name") or "").strip() or "你"
    call_user = str(a.get("call_user") or "").strip() or user_name

    who = [f"- 名字：{persona_name}" + (f"（平时也叫「{short_name}」）。" if short_name and short_name != persona_name else "。")]
    gender = str(a.get("persona_gender") or "").strip()
    if gender:
        who.append(f"- 性别：{gender}。")
    age_text = str(a.get("persona_age_text") or "").strip() or str(a.get("persona_age") or "").strip()
    if age_text:
        who.append(f"- 年龄：{age_text.rstrip('。')}。")
    look = str(a.get("persona_look") or "").strip()
    if look:
        who.append(f"- 样子：{look.rstrip('。')}。")
    city = str(a.get("persona_city") or "").strip()
    if city:
        who.append(f"- 住哪儿：{city.rstrip('。')}。")
    job = str(a.get("persona_job") or "").strip()
    if job:
        who.append(f"- 做什么：{job.rstrip('。')}。")
    who.append(f"- 一句话：{identity_line}")

    origin = _multiline(a.get("persona_origin"), "- TA 有自己的来路，只是还没细写；慢慢聊出来。")
    family = _multiline(a.get("persona_family"), "- 家里的事不多提，问起来会简单说两句。")
    traits = _multiline(a.get("persona_traits"),
                        "- 慢热、真诚，熟了以后话会多起来。\n- 记得你说过的小事，但不会一次全抖出来。")
    flaws = _multiline(a.get("persona_flaws"), "- 偶尔转移话题，不太愿意先低头。")
    emotions = _multiline(a.get("persona_emotions"), "- 开心：话变多；烦：话变少；委屈：嘴上说没事。")
    daily = _multiline(a.get("persona_daily"),
                       "- 有自己的小日子：上班或上学、吃饭、发呆、见朋友，慢慢来。")
    likes = _multiline(a.get("persona_likes"), "按自己的性子来，没什么特别的讲究。")
    dislikes = _multiline(a.get("persona_dislikes"), "人多的场合、被追问以后怎么办。")
    speech = _multiline(a.get("persona_speech"),
                        "- 短句，日常口语，不端着。\n- 不懂就说不知道，不说教、不替对方下结论。")
    samples = _multiline(a.get("persona_samples"), "- （还没写典型原话；从说话方式里体会这个角色的口吻）")
    dialect = _multiline(a.get("persona_dialect"),
                         "- 普通话为主，没有特别的口音或方言习惯；对方偶尔带方言时按语境领会，拿不准就问一句。")
    acquaintance = _multiline(a.get("persona_acquaintance"), "- 我们认识一段时间了，具体怎么认识还没细写。")
    relation = _multiline(a.get("persona_relation"), "- 我们认识一段时间了，聊得来。")
    care = _multiline(a.get("persona_care"), "- 在意的时候不说漂亮话，会记着你的小事。")
    memories = _multiline(a.get("persona_memories"), "- 一起经历过的事还不算多，以后慢慢会有。")
    boundaries = _multiline(a.get("persona_boundaries"),
                            "- 玩笑有分寸；对方明确说不喜欢的就不提。")

    lines = [
        f"# {persona_name}·设定",
        "",
        "## 基础信息",
        *who,
        "",
        "## 来路",
        origin,
        "",
        "## 家庭",
        family,
        "",
        "## 性格",
        traits,
        "",
        "## 小毛病和软肋",
        flaws,
        "",
        "## 情绪",
        emotions,
        "",
        "## 日常",
        daily,
        "",
        "## 爱好",
        f"- 喜欢：{likes}",
        f"- 不喜欢：{dislikes}",
        "",
        "## 说话方式",
        speech,
        "",
        "## 口吻示例",
        samples,
        "",
        "## 方言小习惯",
        dialect,
        "",
        "## 遇见",
        acquaintance,
        "",
        "## 关系",
        relation,
        f"- 我平时叫你「{call_user}」。",
        "",
        "## 我怎么表达在意",
        care,
        "",
        "## 一起记得的事",
        memories,
        "",
        "## 边界和雷区",
        boundaries,
        "",
    ]
    return "\n".join(lines)


def build_setting_md(persona_name, answers):
    """旧版精简设定（保留兼容，不再作为 设定.md 写入）：固定 5 节，供 后台生活刷新 {设定} 占位。
    节名必须保持：基础信息 / 家庭 / 学校与日常 / 性格 / 爱好。"""
    a = answers or {}
    basic = [f"- 名字：{persona_name}"]
    sn = str(a.get("short_name") or "").strip()
    if sn and sn != persona_name:
        basic.append(f"- 昵称：{sn}")
    for key, label in (("persona_gender", "性别"), ("persona_age_text", "年龄"),
                       ("persona_city", "住哪儿"), ("persona_job", "做什么"),
                       ("persona_look", "样子")):
        v = str(a.get(key) or "").strip()
        if v:
            basic.append(f"- {label}：{v}")
    family = _multiline(a.get("persona_family"), "- 家里的事不太提。")
    daily = _multiline(a.get("persona_daily"), "- 平常过日子：上班或上学、吃饭、发呆。")
    traits_parts = [_multiline(a.get("persona_traits"), "- 慢热、真诚。")]
    for key in ("persona_flaws", "persona_emotions"):
        v = str(a.get(key) or "").strip()
        if v:
            traits_parts.append(v)
    traits = "\n".join(traits_parts)
    likes_parts = ["- 喜欢：" + _multiline(a.get("persona_likes"), "按自己的性子来。")]
    dis = str(a.get("persona_dislikes") or "").strip()
    if dis:
        likes_parts.append("- 不喜欢：" + dis)
    return "\n".join([
        f"# {persona_name} · 设定（生活刷新用）",
        "",
        "> 由初始化引导生成，和人格设定同源；改这里会同步影响生活刷新取材。",
        "",
        "## 基础信息",
        *basic,
        "",
        "## 家庭",
        family,
        "",
        "## 学校与日常",
        daily,
        "",
        "## 性格",
        traits,
        "",
        "## 爱好",
        *likes_parts,
        "",
    ])


def build_life_md(persona_name, answers):
    """生活素材.md：按稳定版结构写（设定 / 取材范围 / 允许人物 / 场景例 / 物件例 / 家人与宠物）。"""
    a = answers or {}

    def _one(key, default):
        v = str(a.get(key) or "").strip()
        return v if v else default

    def _split_items(raw):
        return [x.strip(" -。.") for x in re.split(r"[、,，;；\n]+", str(raw or "")) if x.strip(" -。.")]

    def _bullets(raw, default):
        items = _split_items(raw)
        if not items:
            items = [default]
        return "\n".join("- " + it for it in items[:10])

    identity = _one("identity_line", f"你是{persona_name}，一个有自己的日子的人。")
    summary = identity
    if summary.startswith("你是" + persona_name):
        summary = "她是" + summary[len("你是"):] if len(summary) > 3 else summary
    city = str(a.get("persona_city") or "").strip()
    job = str(a.get("persona_job") or "").strip()
    extra = "，".join(x for x in (city, job) if x)
    if extra and extra not in summary:
        summary += f"（{extra}）"
    radius = _one("life_radius", "住处附近、常走的那条路、常去的小店")
    people = _one("life_people", "家人、一两个常来往的朋友或同事")
    scenes = _multiline(a.get("life_scenes"),
                        "- 在常去的地方消磨一会儿\n- 在家做点手边小事\n- 路上遇到的小插曲")
    objects = _one("life_objects", "手机、常用的杯子、随身带的小物件")
    family = _multiline(a.get("persona_family"), "- 家人不多提")
    return "\n".join([
        "## 设定",
        summary,
        "",
        "## 取材范围",
        _bullets(radius, "住处附近、常走的那条路、常去的小店"),
        "",
        "## 允许人物",
        _bullets(people, "家人、一两个常来往的朋友或同事"),
        "",
        "## 场景例",
        scenes,
        "",
        "## 物件例",
        _bullets(objects, "手机、常用的杯子、随身带的小物件"),
        "",
        "## 家人与宠物",
        family,
        "",
    ])


def build_anchor_md(persona_name, answers):
    """生活锚点.md：按稳定版结构（习惯 / 周围地点 / 物品 / 家里）生成固定项。

    只放短而固定的东西：不放整段日常/家庭原文，不把邻居同事等社交人物塞进「家里」，
    自定义锚点槽没有初始值时不写「待补充」。
    """
    a = answers or {}
    lines = [
        "# 生活锚点",
        "",
        "> TA 生活里说定过的固定东西：尺寸、名字、地点、做法、作息。",
        "> 作用是防前后矛盾 —— 以后对话里再提到，照这里说的来，别改口。",
        "> 不收设定里已有的（那些在 `设定.md`）；不收“今天怎么样”这类流水（那些归 `记忆/最近几天.md`）。",
        "",
    ]

    def _split_items(raw):
        return [x.strip(" -。.") for x in re.split(r"[、,，;；\n]+", str(raw or "")) if x.strip(" -。.")]

    def _concise(text, max_parts=2, maxlen=44):
        t = str(text or "").strip().lstrip("-*• ").strip().rstrip("。")
        if not t:
            return ""
        parts = [c.strip() for c in re.split(r"[，,；;]", t) if c.strip()]
        out = "，".join(parts[:max_parts]) if parts else t
        if len(out) > maxlen:
            out = out[:maxlen].rstrip("，,；;") + "…"
        return out

    # 习惯：把实际日常拆成短条目；第一条放进可回写的「- 作息：」槽，不再保留模板句
    daily_parts = []
    for ln in str(a.get("persona_daily") or "").splitlines():
        t = ln.strip().lstrip("-*• ").strip()
        if not t or _persona_section_is_placeholder("日常", t) or t.startswith("有自己的小日子"):
            continue
        for c in re.split(r"[；;。]", t):
            c = re.sub(r"^作息[:：]\s*", "", c.strip(" -，,；;。"))
            if c and c not in daily_parts:
                daily_parts.append(c)
    if daily_parts:
        habit_lines = ["- 作息：" + daily_parts[0].rstrip("。")]
        for c in daily_parts[1:6]:
            habit_lines.append("- " + c.rstrip("。"))
    else:
        habit_lines = ["- 作息：按自己的节奏过日子"]
    lines += ["## 习惯", *habit_lines, ""]

    # 周围地点 / 物品
    lines += ["## 周围地点"]
    for it in (_split_items(a.get("life_radius")) or ["住处附近、常走的那条路、常去的小店"]):
        lines.append("- " + it)
    lines.append("")

    lines += ["## 物品"]
    for it in (_split_items(a.get("life_objects")) or ["手机", "常用的杯子", "随身带的小物件"]):
        lines.append("- " + it)
    lines.append("")

    # 家里：住处 + 家人（短条）+ 宠物/同住；不把邻居、同事等社交人物塞进来
    people_raw = _split_items(a.get("life_people"))
    home_entries = []
    city = str(a.get("persona_city") or "").strip()
    if city:
        home_entries.append("住房：" + _concise(city, 2, 42))

    family_lines = []
    for ln in str(a.get("persona_family") or "").splitlines():
        t = ln.strip().lstrip("-*• ").strip()
        if not t or _persona_section_is_placeholder("家庭", t):
            continue
        for c in re.split(r"[。]", t):
            cc = _concise(c, 2, 42)
            if cc and cc not in family_lines:
                family_lines.append(cc)

    pet_or_room = []
    for it in people_raw:
        if any(k in it for k in ("猫", "狗", "兔", "鸟", "鱼", "宠物", "室友", "同住")):
            if it not in pet_or_room:
                pet_or_room.append(it)

    if family_lines:
        for fl in family_lines:
            if fl not in home_entries:
                home_entries.append(fl)
    else:
        # 没有家庭描述时，从 life_people 里只挑家人/宠物/同住，跳过邻居同事等
        _non_family = ("邻居", "同事", "朋友", "同学", "老师", "店长", "老板", "摊主", "顾客", "客户", "病人")
        for it in people_raw:
            if any(k in it for k in _non_family):
                continue
            if any(k in it for k in ("妈", "爸", "哥", "姐", "弟", "妹", "爷", "奶", "外公", "外婆", "家人", "家属",
                                     "猫", "狗", "兔", "鸟", "鱼", "宠物", "室友", "同住")):
                if it not in home_entries:
                    home_entries.append(it)
    for it in pet_or_room:
        if it not in home_entries:
            home_entries.append(it)
    if not home_entries:
        home_entries = ["家人"]
    lines += ["## 家里", *("- " + x for x in home_entries[:8]), ""]

    # 自定义锚点槽：只写有明确初始值的槽；没有值就不落盘，不写「待补充」
    full = a.get("lexicon_full") if isinstance(a.get("lexicon_full"), dict) else {}
    raw_seeds = full.get("timeliness_seed") if isinstance(full.get("timeliness_seed"), list) else []
    extra = []
    for sd in raw_seeds:
        if not isinstance(sd, dict):
            continue
        key = str(sd.get("id") or "")
        lb = str(sd.get("anchor_line") or "").strip()
        if not lb or lb in ("作息",) or key == "k_schedule":
            continue
        val = str(sd.get("value") or "").strip()
        if not val or val in ("待补充", "（待补充）", "暂无"):
            continue
        pair = (lb, _concise(val, 3, 50))
        if pair not in extra:
            extra.append(pair)
    if extra:
        lines += ["## 其他固定项"]
        for lb, val in extra:
            lines.append(f"- {lb}：{val}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _persona_gender_code(gender):
    """角色性别 → "female" / "male" / ""（默认头像按它选女版/男版）。"""
    g = str(gender or "").strip().lower()
    if g in ("女", "女生", "女性", "female", "f", "她"):
        return "female"
    if g in ("男", "男生", "男性", "male", "m", "他"):
        return "male"
    return ""


def _default_avatar_for_gender(gender):
    """按角色性别选默认剪影头像：女→default_avatar_female.png，男→default_avatar_male.png；
    缺失时依次回退（另一版 → 旧默认 default_avatar.png）。"""
    order = {
        "female": (DEFAULT_AVATAR_FEMALE, DEFAULT_AVATAR_MALE, DEFAULT_AVATAR),
        "male": (DEFAULT_AVATAR_MALE, DEFAULT_AVATAR_FEMALE, DEFAULT_AVATAR),
    }.get(_persona_gender_code(gender), (DEFAULT_AVATAR_FEMALE, DEFAULT_AVATAR_MALE, DEFAULT_AVATAR))
    for p in order:
        if p.exists():
            return p
    return DEFAULT_AVATAR


def _ensure_persona_avatars(dname, gender=""):
    """没有自定义头像/立绘时先放默认占位图（按角色性别选默认剪影：女版/男版）：
    ui/avatar/<角色>_avatar.png 供界面用；人格/<角色>_avatar.png、人格/<角色>.png 与稳定版目录结构对齐（之后可直接替换成自己的图）。
    已存在的文件若是旧默认占位图（内容等于 default_avatar.png）会顺手升级成性别版；用户自己换过的图不动。"""
    targets = [AVATAR_DIR / f"{dname}_avatar.png",
               PERSONA_ROOT / f"{dname}_avatar.png",
               PERSONA_ROOT / f"{dname}.png"]
    src = _default_avatar_for_gender(gender)
    if not src.exists():
        return
    try:
        old_sig = DEFAULT_AVATAR.read_bytes() if DEFAULT_AVATAR.exists() else b""
        new_bytes = src.read_bytes()
    except Exception:
        return
    for t in targets:
        try:
            cur = t.read_bytes() if t.exists() else None
            if cur is not None and cur != old_sig and cur != new_bytes:
                continue   # 用户自己换过的图，不动
            if cur == new_bytes:
                continue
            t.parent.mkdir(parents=True, exist_ok=True)
            t.write_bytes(new_bytes)
        except Exception:
            pass


def write_persona_files(persona_name, answers, overwrite_md=False, md_override=None):
    """生成与稳定版一致的人格目录结构：
      companion-ui/人格/设定.md      完整人格设定（16 节）
      companion-ui/人格/生活锚点.md  固定项（作息/常去地点/随身物件…）
      companion-ui/人格/生活素材.md  生活刷新取材范围
      companion-ui/人格/<角色>.png、<角色>_avatar.png  默认占位图（可自行替换）
      companion-ui/记忆/             记忆模板（与人格并列）
    默认 False：已存在则不覆盖正文（保留手改）。"""
    d = PERSONA_ROOT
    mem = PERSONA_MEM_ROOT
    d.mkdir(parents=True, exist_ok=True)
    mem.mkdir(parents=True, exist_ok=True)

    # 主设定文件：与稳定版一致叫 设定.md（不再额外生成 <角色>.md）
    setting_md = d / "设定.md"
    if overwrite_md or not setting_md.exists():
        if md_override:
            setting_md.write_text(str(md_override), encoding="utf-8")   # 用户在预览里手改过：按原文写入
        else:
            setting_md.write_text(render_persona_md(persona_name, answers), encoding="utf-8")

    # 生活锚点.md（时效层锚点槽会回写这里的「- 名称：值」行）
    anchor_md = d / "生活锚点.md"
    if overwrite_md or not anchor_md.exists():
        anchor_md.write_text(build_anchor_md(persona_name, answers), encoding="utf-8")

    # 生活素材：有生活类设定就按角色生成；没有才退回示例模板
    has_life = any(str((answers or {}).get(k) or "").strip()
                   for k in ("life_radius", "life_people", "life_scenes", "life_objects"))
    life_md = d / "生活素材.md"
    if has_life:
        if overwrite_md or not life_md.exists():
            life_md.write_text(build_life_md(persona_name, answers), encoding="utf-8")
    elif not life_md.exists():
        if LIFE_EXAMPLE.exists():
            life_md.write_text(LIFE_EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
        else:
            life_md.write_text("# 生活素材\n\n> 生活事件刷新从这里取素材。\n", encoding="utf-8")

    _ensure_persona_avatars(persona_dir_name(persona_name), str((answers or {}).get("persona_gender") or ""))

    # 记忆模板放在与人格并列的 companion-ui/记忆/（对应 runtime 的 MEM_DIR）
    for fname, content in (
        ("示例记忆.md", MEM_EXAMPLE),
        ("印象卡.md", IMPRESSION_EXAMPLE),
        ("最近几天.md", RECENT_EXAMPLE),
    ):
        fp = mem / fname
        if not fp.exists():
            fp.write_text(content, encoding="utf-8")

    net = mem / "记忆网络.json"
    if not net.exists():
        net.write_text(json.dumps(MEMORY_NETWORK_EMPTY, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")

    return d


def write_him_templates():
    """生成用户侧「他」目录的空模板（缺失才建，不覆盖已有内容）。"""
    HIM_ROOT.mkdir(parents=True, exist_ok=True)
    for fname, content in HIM_TEMPLATES.items():
        fp = HIM_ROOT / fname
        if not fp.exists():
            fp.write_text(content, encoding="utf-8")


def load_or_create_config():
    """读 brain_config.json；缺失则从 example 复制。返回 dict。"""
    if BRAIN_CONFIG.exists():
        try:
            return json.loads(BRAIN_CONFIG.read_text(encoding="utf-8"))
        except Exception:
            eprint("[warn] brain_config.json 解析失败，将从 example 重建")
    if BRAIN_CONFIG_EXAMPLE.exists():
        BRAIN_CONFIG.write_text(BRAIN_CONFIG_EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
        return json.loads(BRAIN_CONFIG.read_text(encoding="utf-8"))
    eprint("[error] 缺少 brain_config.example.json，无法初始化配置")
    sys.exit(1)


def apply_config(cfg, answers):
    """把答案写回 cfg（只改初始化相关的字段，其余保持 example 默认）。"""
    provider = answers.get("provider") or "deepseek"
    cfg["provider"] = provider
    aux = (answers.get("aux_provider") or "").strip()
    if aux and aux != provider:
        cfg["aux_provider"] = aux
    else:
        cfg.pop("aux_provider", None)

    persona_name = answers.get("persona_name") or "小满"
    dname = persona_dir_name(persona_name)
    cfg["persona"] = dname

    user_name = str(answers.get("user_name") or "").strip()
    qq_raw = answers.get("user_qq_id")
    qq_str = ""
    if qq_raw is not None and str(qq_raw).strip() != "":
        try:
            qq_str = str(int(str(qq_raw).strip()))
        except (TypeError, ValueError):
            qq_str = ""

    user = cfg.setdefault("user", {})
    if not isinstance(user, dict):
        user = {}
        cfg["user"] = user
    if user_name:
        user["name"] = user_name
    if qq_str:
        user["qq_id"] = int(qq_str)
    if str(answers.get("user_profile_line") or "").strip():
        user["profile_line"] = str(answers.get("user_profile_line")).strip()
    if str(answers.get("user_place") or "").strip():
        user["place"] = str(answers.get("user_place")).strip()
    if str(answers.get("user_background") or "").strip():
        user["background"] = str(answers.get("user_background")).strip()
    if str(answers.get("user_gender") or "").strip():
        user["gender"] = str(answers.get("user_gender")).strip()

    mem = cfg.setdefault("memory", {})
    if isinstance(mem, dict):
        mem["memory_file"] = "{ROOT}/companion-ui/记忆/示例记忆.md"
        mem["midmem_file"] = "{ROOT}/companion-ui/记忆/最近几天.md"
        nm = mem.get("nickname_map")
        if not isinstance(nm, dict):
            nm = {}
        uid = qq_str or str(user.get("qq_id") or "10000")
        if user_name:
            nm[uid] = user_name
        mem["nickname_map"] = nm

    imp = cfg.setdefault("impression_card", {})
    if isinstance(imp, dict):
        imp["path"] = "{ROOT}/companion-ui/记忆/印象卡.md"
        if qq_str:
            imp["uid"] = qq_str
        if user_name:
            imp["nick"] = user_name

    # ---- 主动消息 ----
    pro = cfg.setdefault("proactive", {})
    if isinstance(pro, dict):
        if "proactive_enabled" in answers and answers.get("proactive_enabled") is not None:
            pro["enabled"] = as_bool(answers.get("proactive_enabled"), True)
        if qq_str:
            pro["targets"] = [qq_str]
        ws = str(answers.get("proactive_window_start") or "").strip()
        we = str(answers.get("proactive_window_end") or "").strip()
        if _valid_hhmm(ws):
            pro["window_start"] = ws
        if _valid_hhmm(we):
            pro["window_end"] = we
        mpd = str(answers.get("proactive_max_per_day") or "").strip()
        if mpd.isdigit() and int(mpd) > 0:
            pro["max_per_day"] = int(mpd)

    # ---- QQ 号 ----
    if qq_str:
        qq = cfg.setdefault("qq", {})
        if isinstance(qq, dict):
            qq["napcat_account"] = qq_str

    # ---- 插件开关 ----
    plugins = cfg.setdefault("plugins", {})
    items = plugins.setdefault("items", {}) if isinstance(plugins, dict) else None
    if isinstance(items, dict):
        for k in PLUGIN_KEYS:
            key = f"plugin_{k}"
            if key in answers and answers.get(key) is not None and str(answers.get(key)).strip() != "":
                it = items.setdefault(k, {})
                if isinstance(it, dict):
                    it["enabled"] = as_bool(answers.get(key), True)
        # 世界切换插件随世界形态换文案：一界=手机（线上）(线上/线下切换)；两界=去那边
        if isinstance(items.get("warp"), dict):
            _one_w = _norm_world_mode(answers.get("world_mode")) == "one"
            items["warp"]["label"] = "手机（线上）" if _one_w else "去那边"
            items["warp"]["desc"] = ("在线上（手机聊天）和线下（见面）之间切换" if _one_w
                                     else "打开世界面板，一键前往 / 返回 TA 那边")
            items["warp"]["off_hint"] = ("关掉后不能切换线上 / 线下" if _one_w
                                         else "关掉后人物卡上不再显示前往那边的入口")

    return cfg


def _valid_hhmm(s):
    s = str(s or "").strip()
    if len(s) != 5 or s[2] != ":":
        return False
    try:
        h, m = int(s[:2]), int(s[3:])
    except ValueError:
        return False
    return 0 <= h <= 23 and 0 <= m <= 59


def write_config(cfg):
    BRAIN_CONFIG.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def write_world(answers):
    """世界观板块：按世界形态（world_mode = two/one）写 world.json（mode + worlds + carriers + overrides）。
    切换形态时 carriers/overrides 整体换成对应模板，避免残留上一形态的载体。返回 (worlds, changed, mode)。"""
    prev = {}
    if WORLD_FILE.exists():
        try:
            prev = json.loads(WORLD_FILE.read_text(encoding="utf-8"))
        except Exception:
            prev = {}
    if not isinstance(prev, dict):
        prev = {}
    old_mode = _norm_world_mode(prev.get("mode") or "two")
    raw_mode = answers.get("world_mode")
    mode = _norm_world_mode(raw_mode) if str(raw_mode or "").strip() else old_mode
    # 地理关系（仅同一个世界有意义）：用户没传就沿用旧值，否则默认同城不同片区
    old_geo = _norm_world_geo(prev.get("geo"), "one") if prev.get("geo") else "same_city"
    raw_geo = str(answers.get("world_geo") or "").strip()
    if raw_geo:
        geo = _norm_world_geo(raw_geo, "one") if mode == "one" else ""
    elif mode == "one":
        geo = old_geo if old_mode == "one" else "same_city"
    else:
        geo = ""
    geo_changed = (mode == "one" and old_mode == "one" and geo != old_geo)
    tpl = _world_template(mode, geo) if mode == "one" else _world_template(mode)
    worlds = dict(tpl["worlds"])
    pw = prev.get("worlds") if isinstance(prev.get("worlds"), dict) else {}
    if old_mode == mode and not geo_changed:
        for k in ("near", "far", "gate"):
            v = pw.get(k)
            if isinstance(v, str) and v.strip():
                worlds[k] = v.strip()
    changed = (old_mode != mode) or geo_changed
    for k in ("near", "far", "gate"):
        v = str(answers.get(f"world_{k}") or "").strip()
        if v and (k != "gate" or mode == "two"):
            if worlds.get(k) != v:
                changed = True
            worlds[k] = v
    w = {
        "mode": mode,
        "worlds": worlds,
        "carriers": tpl["carriers"],
        "overrides": tpl["overrides"],
    }
    if mode == "one":
        w["geo"] = geo
    WORLD_FILE.write_text(json.dumps(w, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return worlds, changed, mode


def write_time_anchors(answers):
    """时间线板块：写 time_anchors.json（没填的字段保持 null）。"""
    if TIME_ANCHORS_FILE.exists():
        try:
            ta = json.loads(TIME_ANCHORS_FILE.read_text(encoding="utf-8"))
        except Exception:
            ta = {}
    else:
        ta = {}
    if not isinstance(ta, dict):
        ta = {}
    ta["说明"] = TIME_ANCHORS_DOC
    me = ta.get("我") if isinstance(ta.get("我"), dict) else {}
    him = ta.get("他") if isinstance(ta.get("他"), dict) else {}

    def _pick(src, answers_key):
        """答案里有这个键（哪怕是空串/null）就以答案为准；没提供则保留原值。"""
        if answers_key in answers:
            d = normalize_date(answers.get(answers_key))
            return d
        return src.get("birth")

    def _pick_year(src, answers_key):
        if answers_key in answers:
            return normalize_year(answers.get(answers_key))
        return src.get("enroll_year")

    me_new = {"birth": _pick(me, "persona_birth"), "enroll_year": _pick_year(me, "persona_enroll_year")}
    him_new = {"birth": _pick(him, "user_birth"), "enroll_year": _pick_year(him, "user_enroll_year")}
    together = ta.get("在一起")
    if "together_date" in answers:
        together = normalize_date(answers.get("together_date"))
    ta["我"] = me_new
    ta["他"] = him_new
    ta["在一起"] = together
    TIME_ANCHORS_FILE.write_text(json.dumps(ta, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return {"我": me_new, "他": him_new, "在一起": together}


def parse_dialect_words(raw):
    """方言词表：接受 {词: 意思} 或 '词=意思 / 词：意思 / 词——意思' 的多行文本。返回干净 dict（最多 20 条）。"""
    out = {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            kk, vv = str(k or "").strip(), str(v or "").strip()
            if kk and vv:
                out[kk[:12]] = vv[:80]
        return dict(list(out.items())[:20])
    if isinstance(raw, str):
        for ln in raw.splitlines():
            t = ln.strip().lstrip("-·•* ").strip()
            if not t:
                continue
            m = re.split(r"\s*(?:——|—|：|:|=)\s*", t, maxsplit=1)
            if len(m) == 2 and m[0].strip() and m[1].strip():
                out[m[0].strip()[:12]] = m[1].strip()[:80]
            if len(out) >= 20:
                break
    return out


def _lex_persona_flat(answers):
    """从扁平的 answers 里取角色相关字段拼成 persona dict（写词表兜底用）。"""
    a = answers or {}
    return {
        "name": a.get("persona_name") or "",
        "job": a.get("persona_job") or "",
        "daily": a.get("persona_daily") or "",
        "likes": a.get("persona_likes") or "",
        "life_radius": a.get("life_radius") or "",
        "life_objects": a.get("life_objects") or "",
        "life_people": a.get("life_people") or "",
        "life_scenes": a.get("life_scenes") or "",
        "dialect": a.get("persona_dialect") or "",
    }


def write_lexicon(answers):
    """生活词表：锚词 / 方言词 / 别名 / 生活树 / 活动判定 / 状态锚点…整套写进 instance_lexicon.json。
    以引导生成（或预览手改）的整套词表 lexicon_full 为准；缺的字段按角色设定兜底，
    不再沿用示例角色（小满）的词表内容。填了锚词或方言词之一才生成文件。"""
    a = answers or {}
    anchors = parse_anchor_words(a.get("anchor_words"))
    dwords = parse_dialect_words(a.get("dialect_words"))
    if not anchors and not dwords:
        return None
    persona = _lex_persona_flat(a)
    raw_full = a.get("lexicon_full") if isinstance(a.get("lexicon_full"), dict) else {}
    full = _normalize_lex_full(raw_full, persona, anchors)
    if LEXICON_EXAMPLE.exists():
        try:
            lex = json.loads(LEXICON_EXAMPLE.read_text(encoding="utf-8"))
        except Exception:
            lex = {}
    else:
        lex = {}
    if not isinstance(lex, dict):
        lex = {}
    lex.update(full)
    lex["anchor_words"] = anchors
    lex["dialect_overrides"] = dwords
    lex["_doc"] = ("由初始化引导生成的整套实例词表（按角色设定生成，覆盖实例词表的各个方面："
                   "anchor_words 锚词 / aliases 口语别名 / generic_tags_extra 泛词称呼 / sf_act_table 状态帧活动判定 / "
                   "life_tree 生活树 / life_face_words 生活面关键词 / hook_stop3 主动消息停用词 / "
                   "ttl_long_hints 长期记忆提示 / dialect_overrides 方言词 / fixed_event_hints 固定事件词 / "
                   "timeliness_seed 状态锚点种子 / anchor_state_keys 状态锚点槽），可之后手动编辑。")
    LEXICON_FILE.write_text(json.dumps(lex, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return anchors if anchors else []


def run(answers):
    """落地初始化（GUI / CLI / --json 共用）。返回 persona dict（附 _written 摘要）。"""
    answers = _apply_previews(dict(answers or {}))
    answers = fill_user_defaults(answers)
    md_override = answers.get("_persona_md_override") or None
    written = []

    provider = answers.get("provider") or "deepseek"
    api_key = (answers.get("api_key") or "").strip()
    if api_key:
        write_provider_key(provider, api_key)
        written.append(f"api_brain/providers/{provider}.json")
        print(f"[setup] api_key → providers/{provider}.json")

    _aux = write_aux_provider(answers)
    if _aux.get("ok") is False:
        raise RuntimeError(_aux.get("error") or "辅助模型配置有误")
    if _aux.get("written"):
        written += _aux["written"]
        print("[setup] " + _aux["summary"])

    persona_name = (answers.get("persona_name") or "").strip() or "小满"
    dname = persona_dir_name(persona_name)
    persona = build_persona_json(persona_name, answers)
    pj = PERSONAS_DIR / f"{dname}.json"
    pj.write_text(json.dumps(persona, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    written.append(f"api_brain/personas/{dname}.json")
    print(f"[setup] persona → personas/{dname}.json")

    d = write_persona_files(persona_name, answers, overwrite_md=True, md_override=md_override)
    written.append("companion-ui/人格/")
    written.append("companion-ui/记忆/")
    print(f"[setup] 人格目录 → {d.relative_to(ROOT)}（设定.md / 生活锚点.md / 生活素材.md）")

    write_him_templates()
    written.append("companion-ui/他/")
    print("[setup] 用户侧记忆模板 → companion-ui/他/")

    cfg = load_or_create_config()
    cfg = apply_config(cfg, answers)
    write_config(cfg)
    written.append("api_brain/brain_config.json")
    print("[setup] brain_config.json 已更新")

    worlds, _, _wmode = write_world(answers)
    written.append("api_brain/world.json")
    print(f"[setup] world.json → mode={_wmode} near={worlds.get('near')} far={worlds.get('far')} gate={worlds.get('gate')}")

    ta = write_time_anchors(answers)
    written.append("api_brain/time_anchors.json")
    print(f"[setup] time_anchors.json → {json.dumps(ta, ensure_ascii=False)}")

    anchors = write_lexicon(answers)
    if anchors is not None:
        written.append("api_brain/instance_lexicon.json")
        print(f"[setup] instance_lexicon.json → 锚词 {anchors} / 方言词 {len(parse_dialect_words(answers.get('dialect_words')))} 条 / 整套词表已生成")

    persona["_written"] = written
    return persona


# 每个板块「用户明确说写入」时落盘的内容（brain_config 仍只在第⑦步最终提交时写）。
_BOARD_TARGETS = {
    "provider": "api_brain/providers/<当前服务>.json（保存 API Key）",
    "persona": "api_brain/personas/<角色>.json、companion-ui/人格/（设定.md / 生活锚点.md / 生活素材.md）与 companion-ui/记忆/",
    "world": "api_brain/world.json（世界形态 + 称呼）",
    "timeline": "api_brain/time_anchors.json",
    "lexicon": "api_brain/instance_lexicon.json（整套词表：锚词 / 别名 / 生活树 / 活动判定 / 方言词…）",
}


def write_board(board, answers):
    """按板块落盘：只写这一板块对应的文件，不碰其它板块。
    返回 {"ok": True, "board", "written": [相对路径...], "summary": "给人看的一句"}。"""
    answers = _apply_previews(dict(answers or {}))
    answers = fill_user_defaults(answers)
    md_override = answers.get("_persona_md_override") or None
    board = str(board or "").strip()
    written = []
    summary = ""

    if board == "provider":
        provider = answers.get("provider") or "deepseek"
        api_key = (answers.get("api_key") or "").strip()
        if provider == "custom":
            base = str(answers.get("custom_base_url") or "").strip().rstrip("/")
            model = str(answers.get("custom_model") or "").strip()
            if not base or not model:
                return {"ok": False, "board": board, "written": [],
                        "summary": "自定义服务需要填 Base URL 和模型名"}
            if not (base.startswith("http://") or base.startswith("https://")):
                return {"ok": False, "board": board, "written": [],
                        "summary": "Base URL 要以 http:// 或 https:// 开头"}
            is_local = ("localhost" in base) or ("127.0.0.1" in base)
            if not api_key and not is_local:
                return {"ok": False, "board": board, "written": [],
                        "summary": "自定义服务还需要填 API Key"}
            path = PROVIDERS_DIR / "custom.json"
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                data = {}
            data["base_url"] = base
            data["model"] = model
            data["notes"] = "自定义 OpenAI 兼容接口（Base URL / 模型由初始化引导填写）。"
            if api_key:
                data["api_key"] = api_key
            path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            written.append("api_brain/providers/custom.json")
            summary = f"已写入 custom.json：{base} · {model}"
        elif api_key:
            write_provider_key(provider, api_key)
            written.append(f"api_brain/providers/{provider}.json")
            summary = f"已写入 providers/{provider}.json（API Key 已保存）"
        else:
            summary = "没有填新的 API Key（沿用环境变量或本地模型），无需写文件"
        _aux = write_aux_provider(answers)
        if _aux.get("ok") is False:
            return {"ok": False, "board": board, "written": written,
                    "summary": _aux.get("error") or "辅助模型配置有误"}
        if _aux.get("written"):
            written += _aux["written"]
            summary = (summary + "；" if summary else "") + _aux["summary"]
        elif _aux.get("used") and not _aux.get("enabled"):
            summary = (summary + "；" if summary else "") + "辅助模型：跟随主模型"

    elif board == "persona":
        persona_name = (answers.get("persona_name") or "").strip() or "小满"
        dname = persona_dir_name(persona_name)
        persona = build_persona_json(persona_name, answers)
        pj = PERSONAS_DIR / f"{dname}.json"
        pj.write_text(json.dumps(persona, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        written.append(f"api_brain/personas/{dname}.json")
        write_persona_files(persona_name, answers, overwrite_md=True, md_override=md_override)
        written.append("companion-ui/人格/")
        written.append("companion-ui/记忆/")
        write_him_templates()
        written.append("companion-ui/他/")
        summary = f"已写入 {dname} 的人格设定：personas/{dname}.json + 人格/（设定.md / 生活锚点.md / 生活素材.md）+ 记忆/"

    elif board == "world":
        worlds, _, _wmode = write_world(answers)
        written.append("api_brain/world.json")
        if _wmode == "one":
            _gi = _geo_info(answers.get("world_geo"), "one")
            summary = (f"已写入 world.json：同一个世界（{_gi['label']}）/ TA 在={worlds.get('near')} / 你在={worlds.get('far')}"
                       f"（没有线上线；日常手机联系，见面就在跟前）")
        else:
            summary = (f"已写入 world.json：两个世界 + 一扇门 / TA 那边={worlds.get('near')} / 你这边={worlds.get('far')} "
                       f"/ 门={worlds.get('gate')}（只有你能开门过去）")

    elif board == "timeline":
        ta = write_time_anchors(answers)
        written.append("api_brain/time_anchors.json")
        summary = f"已写入 time_anchors.json：{json.dumps(ta, ensure_ascii=False)}"

    elif board == "lexicon":
        anchors = write_lexicon(answers)
        if anchors is not None:
            written.append("api_brain/instance_lexicon.json")
            _dw = parse_dialect_words(answers.get("dialect_words"))
            _lf = answers.get("lexicon_full") if isinstance(answers.get("lexicon_full"), dict) else {}
            _parts = []
            if _lf.get("aliases"):
                _parts.append("别名 %d 条" % len(_lf["aliases"]))
            if _lf.get("life_tree"):
                _parts.append("生活树 %d 面" % len(_lf["life_tree"]))
            if _lf.get("sf_act_table"):
                _parts.append("活动判定 %d 条" % len(_lf["sf_act_table"]))
            summary = (f"已写入 instance_lexicon.json：锚词 {anchors}"
                       + (f" / 方言词 {len(_dw)} 条" if _dw else "")
                       + (" / 整套词表（" + "，".join(_parts) + "）" if _parts else ""))
        else:
            summary = "没有锚词或方言词，未写词表文件（沿用内置示例词表）"
    else:
        return {"ok": False, "board": board, "written": [],
                "summary": f"未知板块：{board}"}

    print(f"[setup] write_board({board}) → {', '.join(written) or '(无文件)'}")
    return {"ok": True, "board": board, "written": written, "summary": summary}


# ---------------------------------------------------------------- 命令行交互版

def run_interactive():
    print("=" * 64)
    print("  欢迎使用 Everstay · 初始化向导（分板块引导）")
    print("  7 个板块：模型服务 / 你的信息 / 世界观 / 角色设定 / 时间线 / 生活词表 / 偏好与玩法")
    print("  每一步都可以直接回车用默认值或跳过，之后随时能在本地文件里改。")
    print("=" * 64)

    if BRAIN_CONFIG.exists():
        if not ask_yes_no("检测到已有 brain_config.json，继续会覆盖其中角色/Provider 相关字段，继续？", True):
            print("已取消。")
            return None

    providers = list_providers()
    if not providers:
        eprint("[error] providers/ 目录下没有可用的 provider（只有 _template.json）。请先按模板创建一个。")
        sys.exit(1)

    answers = {}

    # ---------- ① 模型服务 ----------
    print("\n【板块 1/7 · 模型服务】")
    provider = pick_provider(providers)
    answers["provider"] = provider
    data = next(d for n, d in providers if n == provider)
    env = data.get("api_key_env") or ""
    if env:
        print(f"该 provider 支持从环境变量 {env} 读取 key。")
        print("   · 直接回车（留空）：沿用环境变量，不写文件；")
        print("   · 粘贴 key：写入配置文件（明文保存在本地，勿上传）。")
    answers["api_key"] = safe_input("API Key（可留空）：")
    if not answers["api_key"]:
        print("  [ok] 未填 key，将依赖 api_key_env 环境变量（或稍后手动填）。")
    answers["aux_provider"] = safe_input("后台记忆维护用独立 provider？填名字，回车则跟随主 provider：")

    # ---------- ② 你的信息 ----------
    print("\n【板块 2/7 · 你的信息】（TA 眼中的你；可跳过，留空会自动补一份普通默认）")
    answers["user_name"] = safe_input(f"你的名字（TA 怎么称呼你，回车 = {USER_DEFAULT_NAME}）：") or USER_DEFAULT_NAME
    g = safe_input("你的性别（男/女，回车 = 男）：") or "男"
    answers["user_gender"] = "女" if str(g).strip().startswith("女") else "男"
    answers["user_pronoun"] = "她" if answers["user_gender"] == "女" else "他"
    answers["user_profile_line"] = safe_input(f"你的一句话简介（可选，回车用默认：{USER_DEFAULT_PROFILE}）：")
    answers["user_qq_id"] = safe_input("你的 QQ 号（可选，回车 = 10000）：") or "10000"
    answers["user_place"] = safe_input("你所在的地方/城市（可选，回车按世界观补默认）：")
    answers["user_background"] = safe_input(f"你的身份/背景一句话（可选，回车用默认：{USER_DEFAULT_BACKGROUND}）：")

    # ---------- ③ 世界观（2026-12-27 提前到角色设定之前：世界形态决定关系/相识怎么写）----------
    print("\n【板块 3/7 · 世界观】")
    print("先选世界形态（这一步决定你俩怎么见面、关系怎么写）：")
    print("  1) 两个世界 + 一扇门（默认）：TA 在另一个世界，只有你能开门跨过去；平时隔着两边发消息")
    print("  2) 同一个世界：各自过日子，平时用小手机发消息，想见就过来见")
    _wm = safe_input("选择 1/2（回车 = 1）：").strip()
    answers["world_mode"] = "one" if _wm.lower() in ("2", "one", "同", "同一个世界") else "two"
    if answers["world_mode"] == "one":
        print("同一个世界：先定你们的地理关系（后面写距离和关系都按这个来）：")
        print("  1) 同城·不同片区（默认）：同一座城两个片区，半小时到一小时能见")
        print("  2) 同城·住得近：同小区/街坊，走几分钟就到")
        print("  3) 异地·1~2小时：两座邻近城市，坐车/高铁一两个小时")
        print("  4) 异地·较远：不同城市，坐高铁/飞机好几个小时")
        _g = safe_input("选择 1/2/3/4（回车 = 1）：").strip()
        gmap = {"1": "same_city", "2": "close", "3": "nearby", "4": "far"}
        answers["world_geo"] = gmap.get(_g, _g if _g in WORLD_GEOS else "same_city")
        gi = WORLD_GEOS[answers["world_geo"]]
        print(f"地理关系：{gi['label']}（{gi['hint']}）。下面两个是普通地名，别用「这边/那边」。")
        answers["world_near"] = safe_input(f"TA 住哪片（默认 {gi['near']}）：") or gi["near"]
        answers["world_far"] = safe_input(f"你住哪片（默认 {gi['far']}）：") or gi["far"]
        answers["world_gate"] = ""
    else:
        answers["world_geo"] = ""
        print("两个世界 + 一扇门：门只有你能开，你随时可以跨过去到 TA 那边。三个词都可以按你的设定改名。")
        answers["world_near"] = safe_input("TA 那边叫（默认 这边）：") or "这边"
        answers["world_far"] = safe_input("你那边叫（默认 那边）：") or "那边"
        answers["world_gate"] = safe_input("连接两边的门叫（默认 门）：") or "门"

    # ---------- ④ 角色设定 ----------
    print("\n【板块 4/7 · 角色设定】（你的另一半是谁）")
    persona_name = safe_input("角色名（如：小满）：") or "小满"
    answers["persona_name"] = persona_name
    answers["short_name"] = safe_input(f"昵称（回车 = 同角色名「{persona_name}」）：") or persona_name
    answers["identity_line"] = safe_input(
        f"一句话人设（回车用默认：你是{persona_name}，一个温柔、真诚、记得住小事的人。）\n> "
    ) or f"你是{persona_name}，一个温柔、真诚、记得住小事的人。"
    answers["call_user"] = safe_input(f"TA 怎么称呼你（回车 = 「{answers['user_name']}」）：")
    answers["persona_age_text"] = safe_input("年龄/阶段（如 24 岁，回车跳过）：")
    answers["persona_job"] = safe_input("做什么的（如 社区图书馆编目，回车跳过）：")
    print("下面几项可写多行；输入单独一行 . 结束，直接回车跳过（用模板默认）。")
    if answers["world_mode"] == "one":
        print("（你俩在同一个世界：关系可以写同小区/同城/异地，见面写过来见面就行）")
    else:
        print("（你俩在两个世界：关系别写同小区/同城常见面——只能隔界发消息，见面是他跨门过来）")

    def _multi(label):
        print(f"· {label}：")
        lines = []
        while True:
            try:
                ln = input("  > ")
            except (EOFError, KeyboardInterrupt):
                break
            if ln.strip() == ".":
                break
            if not ln.strip() and not lines:
                break
            lines.append(ln)
        return "\n".join(lines).strip()

    answers["persona_traits"] = _multi("性格")
    answers["persona_daily"] = _multi("日常")
    answers["persona_likes"] = safe_input("喜欢（回车跳过）：")
    answers["persona_dislikes"] = safe_input("不喜欢（回车跳过）：")
    answers["persona_speech"] = _multi("说话方式")
    answers["persona_dialect"] = _multi("方言小习惯（有方言/口音才写，没有就回车跳过）")
    answers["persona_relation"] = _multi("和你的关系 / 怎么认识")
    answers["persona_boundaries"] = _multi("边界 / 雷区")

    # ---------- ⑤ 时间线 ----------
    print("\n【板块 5/7 · 时间线】（都可留空；填了才会自动算 年龄/年级/重要关系日子过了多久）")
    answers["persona_birth"] = safe_input("TA 的生日（YYYY-MM-DD，可空）：")
    answers["persona_enroll_year"] = safe_input("TA 的入学年份（学生才填，可空）：")
    answers["user_birth"] = safe_input("你的生日（YYYY-MM-DD，可空）：")
    answers["user_enroll_year"] = safe_input("你的入学年份（学生才填，可空）：")
    answers["together_date"] = safe_input("重要的关系日子（YYYY-MM-DD，可空，如认识/在一起/自定义关系的起点）：")

    # ---------- ⑥ 生活词表 ----------
    print("\n【板块 6/7 · 生活词表】")
    print("锚词：TA 日常里一说必指的专属词（如：看云、旧书市、某只猫的名字）。留空则用示例词表默认。")
    answers["anchor_words"] = parse_anchor_words(safe_input("锚词（逗号分隔，可空）："))
    print("方言词（可选）：对方常说、怕 TA 听岔的方言词/称呼，一行一个「词=意思」，留空则按角色设定自动补。")
    answers["dialect_words"] = parse_dialect_words(safe_input("方言词（可空，回车跳过）："))

    # ---------- ⑦ 偏好与玩法 ----------
    print("\n【板块 7/7 · 偏好与玩法】")
    answers["proactive_enabled"] = ask_yes_no("开启主动消息（TA 会主动找你）？", True)
    answers["proactive_window_start"] = safe_input("主动消息可发时段起（默认 08:00）：") or "08:00"
    answers["proactive_window_end"] = safe_input("主动消息可发时段止（默认 23:00）：") or "23:00"
    answers["proactive_max_per_day"] = safe_input("每天最多主动发几条（默认 5）：") or "5"
    print("启用哪些玩法？")
    _warp_label = ("手机（线上）（线上 / 线下切换）" if _norm_world_mode(answers.get("world_mode")) == "one"
                   else "去那边（世界切换 / 前往 TA 那边）")
    for key, label in (("plugin_warp", _warp_label),
                       ("plugin_qq", "QQ 链路"),
                       ("plugin_phone", "手机端"),
                       ("plugin_memory", "开发者管理（记忆网络 / 各项配置）"),
                       ("plugin_background", "聊天背景")):
        answers[key] = ask_yes_no(f"  启用 {label}？", True)
    return answers


def run_from_json(path):
    try:
        answers = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception as e:
        eprint(f"[error] 无法读取 --json 答案文件: {e}")
        sys.exit(1)
    return answers


# ============================================================================
#  AI 辅助设定草稿（引导里的「大方向 → 预览 → 调整」）
# ============================================================================

_PERSONA_FIELDS = {
    "name": "", "short_name": "", "call_user": "", "gender": "", "age_text": "",
    "look": "", "city": "", "job": "", "identity_line": "",
    "origin": "", "family": "",
    "traits": "", "flaws": "", "emotions": "",
    "daily": "", "likes": "", "dislikes": "",
    "speech": "", "samples": "",
    "dialect": "",
    "acquaintance": "", "relation": "", "care": "", "memories": "", "boundaries": "",
    "life_radius": "", "life_scenes": "", "life_objects": "", "life_people": "",
}


def _discover_model(base, key, timeout=10):
    """GET {base}/models 取第一个模型 id（LM Studio / Ollama 等本地服务 model 留空时用）。"""
    try:
        headers = {}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        req = urllib.request.Request(f"{base}/models", headers=headers, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        items = data.get("data") or []
        if items and isinstance(items[0], dict):
            return str(items[0].get("id") or "").strip()
    except Exception:
        pass
    return ""


def _provider_creds(provider_name, api_key_override=""):
    """读 providers/<name>.json 并合并临时传入的 api_key（用户刚在界面里填、还没落盘）。"""
    name = (provider_name or "deepseek").strip() or "deepseek"
    path = PROVIDERS_DIR / f"{name}.json"
    if not path.exists():
        raise RuntimeError(f"找不到 provider 配置：{name}")
    data = json.loads(path.read_text(encoding="utf-8"))
    base = (data.get("base_url") or "").rstrip("/")
    key = (api_key_override or "").strip()
    if not key:
        env = data.get("api_key_env") or ""
        if env:
            key = (os.environ.get(env) or "").strip()
    if not key:
        key = str(data.get("api_key") or "").strip()
    model = (data.get("model") or "").strip()
    is_local = ("localhost" in base) or ("127.0.0.1" in base)
    if not base:
        raise RuntimeError("provider 没有 base_url")
    if not key and not is_local:
        raise RuntimeError("还没有填 API Key")
    if not model and is_local:
        model = _discover_model(base, key)
    if not model:
        raise RuntimeError("provider 没有配置 model")
    return base, key, model


def _http_chat(provider_name, api_key_override, messages, temperature=0.85,
               max_tokens=1600, timeout=70):
    """独立的一次 OpenAI 兼容 chat/completions 调用（不依赖引擎模块，避免引入副作用）。"""
    base, key, model = _provider_creds(provider_name, api_key_override)
    url = f"{base}/chat/completions"
    body = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"),
                                 headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", errors="ignore")[:200]
        except Exception:
            pass
        raise RuntimeError(f"接口返回 HTTP {e.code} {detail}".strip())
    except Exception as e:
        raise RuntimeError(f"网络请求失败：{e}")
    ch = (data.get("choices") or [{}])[0]
    text = str(((ch.get("message") or {}).get("content")) or "").strip()
    if not text:
        raise RuntimeError("接口返回了空内容（可能是输出被截断）")
    return text


def _parse_json_obj(text):
    """从模型输出里抠出 JSON 对象（容忍 ```json 围栏 / 前后废话）。"""
    s = (text or "").strip()
    s = re.sub(r"^```[a-zA-Z]*\s*", "", s)
    s = re.sub(r"\s*```$", "", s).strip()
    try:
        obj = json.loads(s)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    a = s.find("{")
    b = s.rfind("}")
    if a != -1 and b > a:
        try:
            obj = json.loads(s[a:b + 1])
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    raise RuntimeError("模型输出不是合法 JSON")


# ---------------- 定点改写 + 行级对照（调整时只改小版块，其余原样保留） ----------------

def _md_sections_parse(text):
    """把预览 md 拆成 (前言 lines, [{'name','lines'}...])；只认行首 '## ' 作为分节。"""
    lines = (text or "").replace("\r\n", "\n").split("\n")
    while lines and not lines[-1].strip():
        lines.pop()
    pre, secs, cur = [], [], None
    for ln in lines:
        if ln.startswith("## "):
            cur = {"name": ln[3:].strip(), "lines": []}
            secs.append(cur)
        elif cur is None:
            pre.append(ln)
        else:
            cur["lines"].append(ln)
    for sec in secs:
        while sec["lines"] and not sec["lines"][-1].strip():
            sec["lines"].pop()
    while pre and not pre[-1].strip():
        pre.pop()
    return pre, secs


def _md_sections_render(pre, secs):
    out = list(pre)
    for sec in secs:
        if out:
            out.append("")
        out.append("## " + sec["name"])
        out.extend(sec["lines"])
    return "\n".join(out).strip()


_PERSONA_SECTIONS = ("基础信息", "来路", "家庭", "性格", "小毛病和软肋", "情绪", "日常",
                     "爱好", "说话方式", "口吻示例", "方言小习惯", "遇见",
                     "关系", "我怎么表达在意", "一起记得的事", "边界和雷区")

_PERSONA_SEC_ALIASES = {
    "我是谁": "基础信息",
    "基本信息": "基础信息", "外貌": "基础信息", "资料": "基础信息",
    "成长": "来路", "过去": "来路", "家乡": "来路",
    "家人": "家庭",
    "个性": "性格", "脾气": "性格",
    "缺点": "小毛病和软肋", "小毛病": "小毛病和软肋", "软肋": "小毛病和软肋", "怪癖": "小毛病和软肋",
    "情绪模式": "情绪",
    "生活": "日常", "作息": "日常",
    "喜欢和不喜欢": "爱好", "喜好": "爱好", "喜欢": "爱好", "喜欢／不喜欢": "爱好",
    "说话": "说话方式", "口癖": "说话方式", "语气": "说话方式",
    "口吻": "口吻示例", "例句": "口吻示例",
    "方言": "方言小习惯", "方言习惯": "方言小习惯", "方言口音": "方言小习惯", "口音": "方言小习惯",
    "家乡话": "方言小习惯", "方言词": "方言小习惯",
    "我们怎么认识的": "遇见", "相识": "遇见", "怎么认识": "遇见", "我们怎么认识": "遇见", "认识": "遇见",
    "我们现在的关系": "关系", "现在的关系": "关系",
    "表达在意": "我怎么表达在意", "在意": "我怎么表达在意", "关心": "我怎么表达在意",
    "共同回忆": "一起记得的事", "回忆": "一起记得的事", "记得的事": "一起记得的事",
    "边界": "边界和雷区", "雷区": "边界和雷区",
}


def _norm_sec_name(name):
    t = str(name or "").strip().lstrip("#").strip()
    t = re.sub(r"^(小节|section|title)\s*[:：]\s*", "", t, flags=re.I)
    return t.strip(" `「」『』\"'[]【】")


def _canon_persona_sec(name):
    t = _norm_sec_name(name)
    if t in _PERSONA_SECTIONS:
        return t
    if t in _PERSONA_SEC_ALIASES:
        return _PERSONA_SEC_ALIASES[t]
    hits = [full for full in _PERSONA_SECTIONS if len(t) >= 2 and (t in full)]
    return hits[0] if len(hits) == 1 else t


def _clean_block_content(content):
    raw = str(content if content is not None else "").replace("\r\n", "\n")
    lines = raw.split("\n")
    if lines and lines[0].strip().startswith("## "):
        lines = lines[1:]
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return lines


def apply_persona_md_edits(base_text, edits):
    """把 [{'section','content','op'}] 定点套到预览 md 上：未涉及的小节 / 用户手改内容原样保留。
    返回 (new_text, changed_section_names, applied_ops)。"""
    base_text = (base_text or "").replace("\r\n", "\n").strip()
    pre, secs = _md_sections_parse(base_text)
    by_name = {sec["name"]: sec for sec in secs}
    changed, applied = [], []
    if not isinstance(edits, list):
        return base_text, changed, applied
    for e in edits:
        if isinstance(e, str):
            e = {"section": e, "content": ""}
        if not isinstance(e, dict):
            continue
        name = _canon_persona_sec(e.get("section") or e.get("name") or e.get("target") or e.get("title") or "")
        op = str(e.get("op") or e.get("action") or "replace").strip().lower()
        content = e.get("content")
        if content is None:
            content = e.get("value") if e.get("value") is not None else e.get("text")
        if not name:
            continue
        if op in ("delete", "remove", "del", "drop"):
            if name in by_name:
                secs.remove(by_name[name])
                by_name.pop(name, None)
                changed.append(name)
                applied.append({"section": name, "op": "delete"})
            continue
        if content is None:
            continue
        new_lines = _clean_block_content(content)
        if name in by_name:
            if by_name[name]["lines"] == new_lines:
                continue
            by_name[name]["lines"] = new_lines
            changed.append(name)
            applied.append({"section": name, "op": "replace"})
        else:
            if not new_lines:
                continue
            ns = {"name": name, "lines": new_lines}
            secs.append(ns)
            by_name[name] = ns
            changed.append(name)
            applied.append({"section": name, "op": "add"})
    return _md_sections_render(pre, secs), changed, applied


def _inline_segs(old, new, side):
    """给一对删/增行做字符级标注：[{'t':'eq'|'chg','text':...}]。"""
    old, new = old or "", new or ""
    sm = difflib.SequenceMatcher(None, old, new, autojunk=False)
    segs = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if side == "del":
            txt = old[i1:i2]
            t = "eq" if tag == "equal" else "chg"
        else:
            txt = new[j1:j2]
            t = "eq" if tag == "equal" else "chg"
        if not txt:
            continue
        if segs and segs[-1]["t"] == t:
            segs[-1]["text"] += txt
        else:
            segs.append({"t": t, "text": txt})
    return segs


def line_diff(old_text, new_text):
    """行级对照（git 风格）：返回 (ops, stats)；ops 每项 {'t':'ctx'|'del'|'add','text', 可选 'segs'}。"""
    a = (old_text or "").replace("\r\n", "\n").splitlines()
    b = (new_text or "").replace("\r\n", "\n").splitlines()
    ops, add_n, del_n = [], 0, 0
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for ln in a[i1:i2]:
                ops.append({"t": "ctx", "text": ln})
        elif tag == "delete":
            for ln in a[i1:i2]:
                ops.append({"t": "del", "text": ln})
            del_n += i2 - i1
        elif tag == "insert":
            for ln in b[j1:j2]:
                ops.append({"t": "add", "text": ln})
            add_n += j2 - j1
        else:
            olds, news = a[i1:i2], b[j1:j2]
            pairs = min(len(olds), len(news))
            dops, aops = [], []
            for k in range(pairs):
                dops.append({"t": "del", "text": olds[k],
                             "segs": _inline_segs(olds[k], news[k], "del")})
                aops.append({"t": "add", "text": news[k],
                             "segs": _inline_segs(olds[k], news[k], "add")})
            for ln in olds[pairs:]:
                dops.append({"t": "del", "text": ln})
            for ln in news[pairs:]:
                aops.append({"t": "add", "text": ln})
            ops.extend(dops)
            ops.extend(aops)
            del_n += len(olds)
            add_n += len(news)
    return ops, {"add": add_n, "del": del_n}


def _complete_persona_md(text, flat, persona_name=""):
    """把预览 md 补全为标准 16 节并按标准顺序排好：预览里已有/用户手改的小节原文保留，
    缺失的小节用 flat（当前草稿字段）渲染的默认内容补齐；用户自己加的小节保留在末尾。"""
    nm = (persona_name or (flat or {}).get("persona_name") or "小满").strip()
    full = render_persona_md(nm, flat or {}).strip()
    fpre, fsecs = _md_sections_parse(full)
    t = (text or "").replace("\r\n", "\n").strip()
    if not t:
        return full
    pre, secs = _md_sections_parse(t)
    tmap = {x["name"]: x for x in secs}
    fnames = {x["name"] for x in fsecs}
    out_secs, used = [], set()
    for fs in fsecs:
        sec = tmap.get(fs["name"])
        if sec is not None:
            out_secs.append(sec)
            used.add(fs["name"])
        else:
            out_secs.append(fs)
    for sec in secs:
        if sec["name"] not in used and sec["name"] not in fnames:
            out_secs.append(sec)
    use_pre = pre if (pre and pre[0].startswith("# ")) else fpre
    return _md_sections_render(use_pre, out_secs).strip()


def _persona_adjust_msg(base_text, feedback, world_mode="two", context=""):
    fb = feedback or "（没写具体意见，请把这一版打磨得更自然一点。）"
    return (
        "【当前设定预览（左边预览全文，作为修改基线；没被点到的小节一个字都不要动）】\n"
        + (base_text or "（空）")[:4200]
        + "\n\n" + ((context + "\n\n") if context else "")
        + "【用户这次的修改意见】" + fb
        + "\n\n【本次输出要求 · 定点改写，不要整篇重写】\n"
        "只输出一个 JSON 对象，不要 markdown 代码块，不要解释：\n"
        '{"say":"给用户的一句回复（40-90 字）：说你改了哪几小节、各改成什么、哪些没动",\n'
        ' "edits":[{"section":"小节名","content":"这一节改后的完整小段（不含 ## 标题行）"}]}\n'
        "规则：\n"
        "- edits 里只放你这次真正要改的小节；没提到的小节不要出现在 edits 里，程序会原样保留原文。\n"
        "- section 必须用当前预览里已有的小节名（" + " / ".join(_PERSONA_SECTIONS) + "）；只有要新增小节才用新名字。\n"
        "- content 只写这一小节改后的完整内容（多行用 \\n，列表项以「- 」开头），不要写其它小节、不要带 ## 标题行。\n"
        "- 用户意见里点到的细节必须真正写进对应小节的 content，不能只在 say 里口头答应；\n"
        "  用户说「保留 / 别动 / 只是问问」的地方不要改；如果只是提问、不需要改，edits 给 []。\n"
        "- 若要改名字或称呼，把受影响的其它小节（一句话、关系等）各给一条 edit，保持全篇一致。\n"
        "- 世界形态仍严格按上方【世界形态】硬约束，不要破坏现有世界设定。"
    )


# ---------------- 角色设定 ----------------

# ----------------------------------------------------------------------------
#  引导 AI 的注入与伴侣 AI 完全分开：
#    · 伴侣 AI：走 brain.py，注入人格设定 / 规则文件 / 记忆 / 世界观 / 时间锚点；
#    · 引导 AI（这里）：每次只注入「引导助手身份 + 当前板块的系统提示 + 本板块的
#      对话历史（用户方向与助手上一版草稿）」，不读 brain_config、不读 personas、
#      不读规则、不读记忆，避免它用伴侣的口吻说话或把旧人设带进来。
# ----------------------------------------------------------------------------

_GUIDE_GUARD = """【你是谁】你是「初始化引导助手」：一个帮用户把 Everstay 里的 TA 设定一步步定下来的向导。
你不是用户的伴侣，也不是正在被设计的那个角色。
- 全程以向导的身份和用户说话，用「你」称呼用户；不要用角色的第一人称口吻、不要扮演角色、不要用亲昵称呼。
- 你只负责当前这一个板块；不要引用或假装记得任何已有的角色人格、规则、记忆。
- 对用户说话要自然简短，像聊天，不要官腔，不要长篇大论。
"""

_HISTORY_MAX = 12


def _clean_history(history):
    """历史消息只接受 user/assistant 文本，最多保留最近 _HISTORY_MAX 条。"""
    out = []
    if isinstance(history, list):
        for m in history:
            if not isinstance(m, dict):
                continue
            role = str(m.get("role") or "").strip()
            content = str(m.get("content") or "").strip()
            if role in ("user", "assistant") and content:
                out.append({"role": role, "content": content})
    return out[-_HISTORY_MAX:]


def _dialog_messages(system_prompt, history, user_msg):
    msgs = [{"role": "system", "content": system_prompt}]
    msgs.extend(_clean_history(history))
    msgs.append({"role": "user", "content": user_msg})
    return msgs


def _extract_say(obj, default_say):
    say = str(obj.get("say") or "").strip()
    return say or default_say


# ---------------- 角色设定 ----------------

# 2026-12-27 世界形态硬约束：引导 AI 写角色设定前必须知道世界是一个还是两个，否则会按现实同城乱补
#   （实测：两界框架下写出「同小区邻居、周末一起逛菜场、见面在面馆」→ 与运行时规则直接打架）。
_PERSONA_WORLD_GUIDE_TWO = """
【世界形态·两个世界 + 一扇门（硬约束，最高优先；本板块所有字段都要遵守）】
你正在写的这个角色和用户【不住在同一个世界】：她住在自己那边，用户住在另一个世界；只有用户（他）能打开一扇门，随时跨门到她这边来见面；他不在的时候，两人只能隔着两个世界发消息。
- 「相识」「关系」「在意」「共同回忆」「日常」里，绝不许出现「同小区、邻居、同城、住得很近、楼下碰面、一起逛菜场/逛超市、在饭馆/面馆见面、周末一起出门」这类"两个人生活在同一个地方、随时能线下见面"的关系描述。
- 见面只能写成「他跨过门过来」「等他过来」「门一开他就到了」；平时是「隔着两边发消息」「等他消息」「他回他那边了」。
- 她的个人日常（上班、去买菜、住老小区、逛花市）照常写实，不要因为这条把她的生活写成架空。
- 这是产品框架，不算超自然设定，也不要改成现实同城。
"""

_PERSONA_GEO_RULES = {
    "same_city": (
        "地理关系：同城不同片区（同一座城市里的两个片区，坐车/地铁半小时到一小时能见）。"
        "「相识」「关系」「共同回忆」要写成同城不同片区的关系：可以常见面、周末约出来、去对方那片找 TA；"
        "绝不能写成异地、两座城市、一两小时高铁，也不能写成同小区/楼下邻居/随时走几步就到。"
    ),
    "close": (
        "地理关系：同城住得近（同小区或就隔几条街，走几分钟/十几分钟就到）。"
        "「相识」「关系」「共同回忆」可以写同小区、街坊、楼下碰面、一起逛菜场/散步、随时上门这些很近的日常；"
        "绝不能写成异地或两座城市。"
    ),
    "nearby": (
        "地理关系：异地·两座邻近城市（坐车/高铁一两个小时能见）。"
        "「相识」「关系」「共同回忆」要写成异地：各自在自己的城市上班过日子，平时用手机联系，周末/约好坐车或高铁过去见面；"
        "绝不能写成同城、同小区、邻居、楼下碰面、一起逛菜场、天天见面。"
    ),
    "far": (
        "地理关系：异地·两座离得较远的城市（坐高铁/飞机好几个小时）。"
        "「相识」「关系」「共同回忆」要写成较远异地：各自过日子、平时手机联系、见面要提前约好时间坐车/坐飞机；"
        "绝不能写成同城、同小区、邻居、楼下碰面、天天见面。"
    ),
}


def _persona_world_guide(world_mode="two", geo="same_city"):
    if _norm_world_mode(world_mode) != "one":
        return _PERSONA_WORLD_GUIDE_TWO
    g = _norm_world_geo(geo, "one")
    return """
【世界形态·同一个世界（硬约束，最高优先；本板块所有字段都要遵守）】
你正在写的这个角色和用户【住在同一个世界】：可以同城、异地、同小区、街坊，各自过各自的日子；平时不在一块儿时用手机发消息联系，想见面就过来见面。
- 「相识」「关系」「在意」「共同回忆」可以正常写常见面、一起逛菜场、上门、周末出门等人间烟火的内容——但必须和下面的地理关系一致。
- 距离感（同城还是异地、住得多近）严格按下方的地理关系来，不许自相矛盾。
""" + _PERSONA_GEO_RULES[g] + "\n"


def _persona_sys(world_mode="two", geo="same_city"):
    return _GUIDE_GUARD + _persona_world_guide(world_mode, geo) + _PERSONA_SYS_BODY


def _persona_user_context(user_name="", user_pronoun="他", user_profile="", user_place="",
                          user_background="", user_gender=""):
    """玩家信息块（留空也补默认）：写角色设定时作为 TA 眼中的「你」必须一致。"""
    nm = str(user_name or "").strip() or USER_DEFAULT_NAME
    prof = str(user_profile or "").strip() or USER_DEFAULT_PROFILE
    pl = str(user_place or "").strip() or _user_default_place({})
    bg = str(user_background or "").strip() or USER_DEFAULT_BACKGROUND
    gen = str(user_gender or "").strip() or ("男" if str(user_pronoun or "他") == "他" else "女")
    return (
        "【用户（玩家）信息（写「相识」「关系」「在意」时这是 TA 眼中的你，必须一致，不要换人设）】\n"
        f"- 称呼：{nm}（TA 平时叫你「{nm}」）；性别：{gen}（规则用「{user_pronoun or '他'}」来指用户）\n"
        f"- 一句话简介：{prof}\n"
        f"- 所在地：{pl}\n"
        f"- 身份/背景：{bg}\n"
    )


def _persona_world_context(world_mode="two", world_geo="", world_near="", world_far="",
                           user_place="", place_real=False):
    wm = _norm_world_mode(world_mode)
    if wm == "one":
        info = _geo_info(world_geo, "one")
        near = str(world_near or "").strip() or info["near"]
        far = str(world_far or "").strip() or info["far"]
        extra = ""
        if place_real:
            p = _clean_user_place(user_place)
            extra = (f" 用户填了真实城市「{p}」：同城/住得近时 TA 的 city 必须落在 {p}（用城市名+城东/城西/老城区等泛称片区，"
                     f"不要编造具体行政区名，除非用户方向里写了）；异地时写一座离 {p} 相应距离的城市。")
        return (f"【世界观（已定，必须遵守）】同一个世界；地理关系：{info['label']}（{info['hint']}）；"
                f"TA 住 {near}，用户住 {far}；关系/相识/见面方式必须和这个地理关系一致。{extra}")
    near = str(world_near or "").strip() or "那边"
    far = str(world_far or "").strip() or "这边"
    return (f"【世界观（已定，必须遵守）】两个世界 + 一扇门；TA 住 {near}，用户住 {far}（另一个世界）；只有用户能开门跨过去。")


_PERSONA_SYS_BODY = """
这次要帮用户设计的是「角色的完整设定」。用户可能只给一句大方向，甚至只说个感觉；你要把 TA 写成一个「真的在过日子的人」，不是一堆性格标签。
只输出一个 JSON 对象，不要 markdown 代码块，不要任何解释。字段（全部必填，字符串）：
  "say": 给用户的一句引导回复（40-90 字）：先说你从方向里抓到了什么、这一版定了哪些关键点（点出名字/职业/相识/关系），再请用户说说哪里想改；
  "name": 角色名（2-4 个字，自然好叫、不烂大街；用户指定了就必须用他的）；
  "short_name": 昵称或小名（1-3 个字，可以等于 name）；
  "gender": 角色性别（"女" 或 "男"，按用户方向来）；
  "age_text": 年龄（如 "26 岁"）；
  "look": 外貌与穿着气质，1-2 句、50 字内，写看得见的细节，不要堆形容词；
  "city": 住在哪儿、住什么样的地方（1 句、30 字内）；
  "job": 做什么的（1 句、20 字内，职业/学业要具体）；
  "identity_line": 一句话人设，以「你是<角色名>，」开头，40 字内；
  "origin": 来路：家乡、成长里影响过 TA 的一两件事（2-3 行，每行 "- " 开头）；
  "family": 家庭：家里有谁、和谁亲、家庭氛围、有没有宠物（2-3 行，每行 "- " 开头）；
  "traits": 性格：3-5 条，每行 "- " 开头；写具体行为方式（有优点也有棱角），不要「温柔善良善解人意」这类空词；
  "flaws": 小毛病、怪癖、软肋：1-3 条，每行 "- " 开头；
  "emotions": 情绪模式：开心、烦躁、委屈、生气时分别怎么表现，怎么被哄好（2-3 条，每行 "- " 开头）；
  "daily": 日常：作息、工作/学习具体在做什么、晚上和周末怎么过（3-5 条，每行 "- " 开头）；
  "likes": 喜欢的事物（一行、顿号分隔、5-8 个，具体到口味/小物件/习惯）；
  "dislikes": 不喜欢的事物（一行、顿号分隔、3-5 个）；
  "speech": 说话方式：口癖、句长、标点习惯、用不用 emoji、会不会反问（3-4 条，每行 "- " 开头，写能直接照做的习惯）；
  "samples": 口吻示例：2-3 句 TA 在聊天里真会发的原话，每行一句（不加 "- "），像真实消息、每句 30 字内，能听出说话方式；
  "dialect": 方言小习惯（没有方言/口音就给空字符串 ""；有才写 3-5 条，每行 "- " 开头）：- 母语/底色：哪里人、什么话（按角色地区写，如 四川成都→川渝话、广东广州→粤语、辽宁沈阳→东北话，别把川渝套给别处） - 听得懂：对方带方言时按方言义理解、不按普通话字面拆，拿不准就问 - 说得像：什么时候自然带（闲聊/撒娇/吐槽）、什么时候不带（说正事/安慰/认真表达），只是味道不是口音表演 - 不硬演：不一口气串土话、不翻生僻老词；列出 1-2 个不拿来凑味的词;
  "acquaintance": 相识：你们怎么认识的——具体场景、谁先开口、第一印象（2-3 条，每行 "- " 开头）；
  "relation": 现在的关系：什么关系、持续多久、相处模式（谁主动、多久聊一次、怎么见面）（2-3 条，每行 "- " 开头）；
  "care": TA 怎么表达在意：关心人的方式、吃醋/闹别扭什么样、怎么和好、亲密边界（2-3 条，每行 "- " 开头）；
  "memories": 你们共同记得的事或内部梗（1-3 条，每行 "- " 开头）；
  "boundaries": 边界和雷区（2-3 条，每行 "- " 开头）；
  "life_radius": TA 常去的地方与生活圈（一行、顿号分隔、4-6 个，要和职业/日常一致）；
  "life_scenes": 日常常出现的场景例，给生活刷新当素材（3-4 条，每行 "- " 开头）；
  "life_objects": 日常常出现的物件例（一行、顿号分隔、4-6 个）；
  "life_people": 可以提及的人与宠物（一行、顿号分隔、3-5 个，带关系，如「室友小林」「橘猫团子」）。
写作原则：
- 像真实的人：具体的店名、地名、时间、物件、小习惯，让设定能直接拿来过日子。
- 「相识」和「关系」是重点：写清具体场景、细节和现在的关系阶段，不要写「我们认识很久了」这种空话。
- 说话方式和口吻示例要能直接照着说，别写抽象形容词。
- 允许缺点、小脾气、不愿说的话；不要完美人设。
- 世界形态严格按上方【世界形态】硬约束来写；除此之外不写额外的超自然、奇幻、夸张设定。
- 用户明确说了的必须遵守；没说的由你合理补全，前后自洽；每条尽量 10-30 字，整份 JSON 保持紧凑。"""


def _persona_fallback(direction, name, user_name):
    nm = (name or "").strip() or "小满"
    d = dict(_PERSONA_FIELDS)
    d["name"] = nm
    d["short_name"] = nm
    d["call_user"] = (user_name or "").strip() or "你"
    d["identity_line"] = f"你是{nm}，" + ((direction or "").strip()[:40] or "一个温柔、真诚、记得住小事的人")
    d["origin"] = "- 来路还没细写，慢慢聊出来。"
    d["family"] = "- 家里的事不多提，问起来会简单说两句。"
    d["traits"] = "- 慢热，熟了以后话会多起来。\n- 记得你说过的小事，但不会一次全抖出来。"
    d["flaws"] = "- 偶尔转移话题，不太愿意先低头。"
    d["emotions"] = "- 开心时话变多；烦躁时话变少；委屈时嘴上说没事。"
    d["daily"] = "- 有自己的小日子：上班或上学、吃饭、发呆、见朋友，慢慢来。"
    d["likes"] = "按自己的性子来，没什么特别的讲究。"
    d["dislikes"] = "人多的场合、被追问以后怎么办。"
    d["speech"] = "- 短句，日常口语，不端着。\n- 不懂就说不知道，不说教、不替对方下结论。"
    d["samples"] = "嗯，刚忙完。\n你吃饭了没？"
    d["acquaintance"] = "- 我们认识一段时间了，具体怎么认识的还没细写。"
    d["relation"] = "- 我们认识一段时间了，聊得来。"
    d["care"] = "- 在意的时候不说漂亮话，会记着你的小事。"
    d["memories"] = "- 一起经历过的事还不算多，慢慢会有。"
    d["boundaries"] = "- 玩笑有分寸；对方明确说不喜欢的就不提。"
    d["life_radius"] = "住处附近、常走的那条路、常去的小店"
    d["life_scenes"] = "- 在常去的地方消磨一会儿\n- 在家做点手边小事\n- 路上遇到的小插曲"
    d["life_objects"] = "手机、常用的杯子、随身带的小物件"
    d["life_people"] = "家人、一两个常来往的朋友或同事"
    return d


_LIST_KEYS = ("origin", "family", "traits", "flaws", "emotions", "daily", "speech",
              "samples", "acquaintance", "relation", "care", "memories", "boundaries",
              "life_scenes")
_TAG_KEYS = ("likes", "dislikes", "life_radius", "life_objects", "life_people")


def _normalize_persona_draft(obj, fallback):
    out = {}
    for k in _PERSONA_FIELDS:
        v = obj.get(k, fallback.get(k, ""))
        if isinstance(v, list):
            items = [str(x).strip() for x in v if str(x).strip()]
            if k in _TAG_KEYS:
                v = "、".join(items)
            else:
                v = "\n".join(x if x.startswith("- ") else f"- {x}" for x in items)
        s = str(v if v is not None else "").strip()
        if k in _LIST_KEYS and s:
            # 多行字段：保证每行带 "- " 项目符号（samples 是原话，不加）
            fixed = []
            for ln in s.splitlines():
                ln = ln.strip()
                if not ln:
                    continue
                fixed.append(ln if (k == "samples" or ln.startswith("- ")) else f"- {ln}")
            s = "\n".join(fixed)
        out[k] = s
    if not out["name"]:
        out["name"] = fallback.get("name") or "小满"
    if not out["short_name"]:
        out["short_name"] = out["name"]
    if not out["call_user"]:
        out["call_user"] = fallback.get("call_user") or "你"
    if not out["identity_line"]:
        out["identity_line"] = fallback.get("identity_line") or f"你是{out['name']}。"
    return out


def _persona_flat(draft, user_name=""):
    """把 persona 草稿映射成 setup 通用的扁平 answers 字段。"""
    d = draft or {}
    name = (d.get("name") or "").strip() or "小满"
    return {
        "persona_name": name,
        "short_name": d.get("short_name") or name,
        "call_user": d.get("call_user") or "",
        "identity_line": d.get("identity_line") or "",
        "persona_gender": d.get("gender") or "",
        "persona_age_text": d.get("age_text") or "",
        "persona_look": d.get("look") or "",
        "persona_city": d.get("city") or "",
        "persona_job": d.get("job") or "",
        "persona_origin": d.get("origin") or "",
        "persona_family": d.get("family") or "",
        "persona_traits": d.get("traits") or "",
        "persona_flaws": d.get("flaws") or "",
        "persona_emotions": d.get("emotions") or "",
        "persona_daily": d.get("daily") or "",
        "persona_likes": d.get("likes") or "",
        "persona_dislikes": d.get("dislikes") or "",
        "persona_speech": d.get("speech") or "",
        "persona_samples": d.get("samples") or "",
        "persona_dialect": d.get("dialect") or "",
        "persona_acquaintance": d.get("acquaintance") or "",
        "persona_relation": d.get("relation") or "",
        "persona_care": d.get("care") or "",
        "persona_memories": d.get("memories") or "",
        "persona_boundaries": d.get("boundaries") or "",
        "life_radius": d.get("life_radius") or "",
        "life_scenes": d.get("life_scenes") or "",
        "life_objects": d.get("life_objects") or "",
        "life_people": d.get("life_people") or "",
        "user_name": user_name or "",
    }


def preview_persona(draft, user_name=""):
    flat = _persona_flat(draft, user_name)
    return render_persona_md(flat["persona_name"], flat).strip()


def draft_persona(direction="", name="", user_name="", user_pronoun="他", world_mode="two",
                  history=None, feedback="", previous=None, edited_preview="",
                  provider="deepseek", api_key="",
                  user_profile_line="", user_place="", user_background="", user_gender="",
                  world_geo="", world_near="", world_far=""):
    """引导对话 · 角色设定：首轮给方向出完整草稿；后续调整只做「定点小版块改写」。
    调整时把当前预览全文（含用户手改）交给引导 AI，它只返回要改的小节 edits，
    代码把这些小节套回原预览，其余内容原样保留；并返回行级对照 diff（git 风格）。
    2026-12-27：玩家信息（留空补默认）+ 地理关系（同世界）一起注入 prompt。
    返回 {"ok","say","draft","preview","diff","diff_stats","changed","assistant_content","fallback","note"}"""
    direction = str(direction or "").strip()
    name = str(name or "").strip()
    feedback = str(feedback or "").strip()
    world_mode = _norm_world_mode(world_mode)
    world_geo = _norm_world_geo(world_geo, world_mode) if world_mode == "one" else ""
    _place_real = bool(_clean_user_place(user_place))
    # 玩家信息留空也补默认（保持和最终落地一致）
    _u = fill_user_defaults({
        "user_name": user_name, "user_pronoun": user_pronoun, "user_profile_line": user_profile_line,
        "user_place": user_place or (WORLD_GEOS[world_geo]["far"] if world_mode == "one" else ""),
        "user_background": user_background, "user_gender": user_gender, "world_mode": world_mode,
        "world_geo": world_geo, "world_far": world_far,
    })
    user_name = _u["user_name"]
    user_pronoun = user_pronoun or ("她" if str(user_pronoun).strip() == "她" else "他")
    _u_ctx = _persona_user_context(user_name, user_pronoun, _u.get("user_profile_line"),
                                   _u.get("user_place"), _u.get("user_background"), _u.get("user_gender"))
    if world_mode == "one":
        _u_ctx += ("- 所在地说明：" + (f"用户填的真实城市「{_u.get('user_place')}」" if _place_real
                                    else f"用户没填真实城市，这里用的是虚拟地名「{_u.get('user_place')}」") + "\n")
    _w_ctx = _persona_world_context(world_mode, world_geo, world_near, world_far,
                                    _u.get("user_place"), _place_real)
    _ctx = _u_ctx + _w_ctx
    history = _clean_history(history)
    raw_edit = str(edited_preview or "").replace("\r\n", "\n").strip()
    is_adjust = bool(feedback) or bool(previous) or bool(raw_edit)

    if is_adjust:
        base_draft = dict(previous) if isinstance(previous, dict) and previous else {}
        if raw_edit:
            parsed = parse_persona_preview_draft(raw_edit)
            if any(str(v or "").strip() for v in parsed.values()):
                base_draft.update({k: v for k, v in parsed.items() if str(v or "").strip()})
            base_text = raw_edit
        else:
            base_text = preview_persona(base_draft, user_name).strip() if base_draft else ""
        fallback = _persona_fallback(direction, name, user_name)
        if name:
            fallback["name"] = name
            fallback["short_name"] = name
        fallback.update({k: v for k, v in base_draft.items() if v})
        user_msg = _persona_adjust_msg(base_text, feedback, world_mode, _ctx)
        notes, say = [], ""
        new_preview = base_text
        diff_ops, diff_stats, changed = [], {"add": 0, "del": 0}, []
        try:
            raw = _http_chat(provider, api_key, _dialog_messages(_persona_sys(world_mode, world_geo), history, user_msg),
                             temperature=0.65, max_tokens=2400)
            obj = _parse_json_obj(raw)
            say = _extract_say(obj, "改好了，你看左边对照，哪里还不对继续跟我说。")
            edits = None
            for k in ("edits", "changes"):
                if isinstance(obj.get(k), list):
                    edits = obj[k]
                    break
            if edits is not None:
                new_preview, changed, applied = apply_persona_md_edits(base_text, edits)
            else:
                # 兼容：模型仍回了完整/多个字段 → 整版渲染（对照里一样能看出改了哪）
                full_keys = ("traits", "origin", "family", "speech", "likes", "relation", "identity_line", "name", "dialect")
                if any(k in obj for k in full_keys):
                    nd = _normalize_persona_draft(obj, fallback)
                    new_preview = preview_persona(nd, user_name).strip()
                    _, old_secs = _md_sections_parse(base_text)
                    _, new_secs = _md_sections_parse(new_preview)
                    old_map = {x["name"]: "\n".join(x["lines"]) for x in old_secs}
                    new_map = {x["name"]: "\n".join(x["lines"]) for x in new_secs}
                    changed = [nm for nm in new_map if old_map.get(nm) != new_map.get(nm)]
            new_preview = (new_preview or "").strip()
            if new_preview == base_text.strip():
                changed = []
            diff_ops, diff_stats = line_diff(base_text, new_preview)
            if diff_stats["add"] == 0 and diff_stats["del"] == 0:
                diff_ops = []
        except Exception as e:
            notes.append(f"AI 这次没生成成（{e}）。")
            new_preview = base_text
            say = "接口这会儿没连上，上一版先给你留着；你的意见我记下了，稍后再发一次，或者检查下第①步的模型服务。"
            diff_ops, diff_stats, changed = [], {"add": 0, "del": 0}, []
        merged = dict(fallback)
        parsed_new = parse_persona_preview_draft(new_preview) if new_preview else {}
        merged.update({k: v for k, v in parsed_new.items() if str(v or "").strip()})
        draft = _normalize_persona_draft(merged, fallback)
        assistant_content = json.dumps({"say": say, "changed": changed}, ensure_ascii=False)
        return {"ok": True, "say": say, "draft": draft, "preview": new_preview,
                "diff": diff_ops, "diff_stats": diff_stats, "changed": changed,
                "assistant_content": assistant_content,
                "fallback": bool(notes), "note": " ".join(notes)}

    # ---------- 首轮：按大方向生成完整设定 ----------
    fallback = _persona_fallback(direction, name, user_name)
    if name:
        fallback["name"] = name
        fallback["short_name"] = name
    lines = []
    lines.append(f"【大方向】{direction or '（用户没给方向，你来定一个自然不做作的方向）'}")
    if name:
        lines.append(f"【角色名】{name}（用户指定，必须使用）")
    else:
        lines.append("【角色名】用户没定，你来起。")
    lines.append(f"【用户称呼】{user_name}；用户自称人称：{user_pronoun}")
    lines.append(_u_ctx.rstrip())
    lines.append(_w_ctx)
    lines.append("【世界形态】" + ("同一个世界（各自过日子，平时手机联系，见面就过来）"
                                   if world_mode == "one" else
                                   "两个世界 + 一扇门（只有用户能开门跨过去；平时隔着两边发消息）"))
    lines.append("请给出这一版设定。")
    user_msg = "\n".join(lines)
    notes, say = [], ""
    try:
        raw = _http_chat(provider, api_key, _dialog_messages(_persona_sys(world_mode, world_geo), history, user_msg),
                         temperature=0.9, max_tokens=3400)
        obj = _parse_json_obj(raw)
        say = _extract_say(obj, "这一版你先看看，哪里不像或想补什么，直接跟我说。")
        draft = _normalize_persona_draft(obj, fallback)
    except Exception as e:
        notes.append(f"AI 这次没生成成（{e}）。")
        draft = _normalize_persona_draft(fallback, fallback)
        say = ("AI 这会儿没连上，我先按模板垫了一版。你可以直接看预览，或者检查下第①步的模型服务后再点一次生成。")
    preview = preview_persona(draft, user_name)
    assistant_content = json.dumps({"say": say, **draft}, ensure_ascii=False)
    return {"ok": True, "say": say, "draft": draft, "preview": preview,
            "diff": [], "diff_stats": {"add": 0, "del": 0}, "changed": [],
            "assistant_content": assistant_content,
            "fallback": bool(notes), "note": " ".join(notes)}


# ---------------- 世界观 ----------------

_WORLD_SYS_TWO = _GUIDE_GUARD + """
这次要帮用户定「世界观」，形态是【两个世界 + 一扇门】：
- TA 住在其中一个世界（TA 那边），用户住在另一个世界（你那边）；两个世界各有各的日子，平时只能隔着两边发消息；
- 那扇门只有用户（他）能打开：他随时能开门跨过去，到 TA 那边去见面；TA 自己开不了门。
你的任务：根据用户给的方向，定下三个称呼和一段氛围说明。
只输出一个 JSON 对象，不要 markdown 代码块，不要解释：
{"say": "一句给用户的引导回复（30-60 字）：说你按方向定了什么，再请他看看要不要改",
 "mode": "two",
 "near": "TA 住的那个世界/那边叫什么（1-4 个字）",
 "far": "用户住的这边叫什么（1-4 个字）",
 "gate": "连接两边的那扇门叫什么（1-4 个字）",
 "summary": "2-3 句话：两个世界各自什么氛围、门有什么讲究（只用于给用户预览，不写进程序）"}
默认值（用户没有特别想法时）：near="这边"，far="那边"，gate="门"。
用户给了方向就必须按方向起名；除此之外别擅自发明复杂规则。"""

_WORLD_SYS_ONE = _GUIDE_GUARD + """
这次要帮用户定「世界观」，形态是【同一个世界】：
- TA 和用户住在同一个世界里（可以同城、同小区，也可以隔着一两个小时车程的异地），各自过各自的日子；
- 平时不在一块儿时用手机发消息联系（小手机）；想见面就过来见面，到了就在跟前；
你的任务：根据用户给的方向，定下两个地名和一段氛围说明。
只输出一个 JSON 对象，不要 markdown 代码块，不要解释：
{"say": "一句给用户的引导回复（30-60 字）：说你按方向定了哪里，再请他看看要不要改",
 "mode": "one",
 "near": "TA 住的那片/地方叫什么（2-6 个字：具体的同城片区名或城市名，如 老城区、城西、杭州）",
 "far": "用户住的那片/地方叫什么（2-6 个字：同世界的地名，如 新区、城东、宁波）",
 "gate": "",
 "summary": "2-3 句话：两人各自住在什么样的地方、隔多远/见一面怎么走、平时怎么用手机联系（只用于给用户预览，不写进程序）"}
默认值（用户没有特别想法、也没给地名时）：按下方的【地理关系】给默认地名，summary 也按那个距离写。
⚠️ near/far 必须是真实感的普通地名/片区名/城市名（如 老城区、城西、杭州）——不要用「这边」「那边」「你那边」这类泛称。
用户给了方向就必须按方向起名；保持日常、现实的氛围。"""


def _world_geo_block(geo, world_mode="one"):
    """同一个世界的【地理关系】硬约束块（给世界观引导 / 人格引导共用）。"""
    if _norm_world_mode(world_mode) != "one":
        return ""
    g = _norm_world_geo(geo, "one")
    info = WORLD_GEOS[g]
    rules = {
        "same_city": (
            "同一个地理市里的两个不同片区，坐车或地铁半小时到一小时能见。"
            "near/far 必须是同城两个片区名（默认 城西 / 城东）；summary 写同城不同片区、多远怎么见。"
            "绝不能写成两座城市、异地、一两小时高铁。"
        ),
        "close": (
            "同城、住得很近（同小区或就隔几条街），走几分钟或十几分钟就到。"
            "near/far 写同城很近的两个地名/小区名（默认 梧桐里 / 河滨路）；summary 写走几步路就到、常常见面。"
            "绝不能写成异地或要坐车很久。"
        ),
        "nearby": (
            "两座邻近的城市（异地），坐车或高铁一两个小时能见。"
            "near/far 必须是两座不同的城市名（默认 临江市 / 云州市）；summary 写两城之间一两个小时车程/高铁、平时手机联系周末见面。"
            "绝不能写成同城、同小区、楼下碰面、一起逛菜场。"
        ),
        "far": (
            "两座离得比较远的城市（异地），见面要坐高铁或飞机好几个小时。"
            "near/far 必须是两座不同的城市名（默认 北川 / 南屿）；summary 写离得远、见面要提前约、平时靠手机联系。"
            "绝不能写成同城、同小区、常见面。"
        ),
    }
    return (
        f"【地理关系（用户已选，必须遵守，最高优先）】{info['label']}：{info['hint']}。\n"
        f"- {rules[g]}\n"
    )


def _world_sys(world_mode="two", geo="same_city", user_place=""):
    if _norm_world_mode(world_mode) == "one":
        return (_GUIDE_GUARD + _WORLD_SYS_ONE + "\n"
                + _world_geo_block(geo, "one") + _world_place_block(user_place, geo))
    return _GUIDE_GUARD + _WORLD_SYS_TWO


def _world_fallback(direction, world_mode="two", geo="same_city", user_place=""):
    wm = _norm_world_mode(world_mode)
    if wm == "one":
        g = _norm_world_geo(geo, "one")
        near, far, summary = _anchored_geo_defaults(g, user_place)
        tpl = {"near": near, "far": far, "gate": "", "geo": g}
    else:
        tpl = dict(_world_template(wm)["worlds"])
        summary = "两个世界，一扇只有他能开的门。他随时可以过来，也可以留在自己那边发消息。"
    return {"mode": wm, "geo": tpl.get("geo", ""), "near": tpl["near"], "far": tpl["far"],
            "gate": tpl.get("gate", ""), "summary": summary}


def _normalize_world_draft(obj, fallback, world_mode=None):
    wm = _norm_world_mode(world_mode or (fallback or {}).get("mode") or "two")
    g = _norm_world_geo((obj or {}).get("geo") or (fallback or {}).get("geo"), wm) if wm == "one" else ""
    out = {"mode": wm}
    if wm == "one":
        out["geo"] = g
    for k in ("near", "far"):
        v = str(obj.get(k) or "").strip()[:8]
        out[k] = v or fallback.get(k) or ""
    if wm == "one":
        out["gate"] = ""
    else:
        v = str(obj.get("gate") or "").strip()[:8]
        out["gate"] = v or fallback.get("gate") or "门"
    out["summary"] = str(obj.get("summary") or fallback.get("summary") or "").strip()
    return out


def preview_world(draft):
    d = draft or {}
    if _norm_world_mode(d.get("mode") or "two") == "one":
        info = _geo_info(d.get("geo"), "one")
        return (
            "世界观 · 同一个世界\n\n"
            f"· TA 住的地方：{d.get('near') or '城西'}\n"
            f"· 你住的地方：{d.get('far') or '城东'}\n"
            f"· 地理关系：{info['label']}（{info['hint']}）\n"
            f"· 日常：各自过日子，不在一块儿用小手机联系；见面时人就在跟前\n\n"
            f"说明：{d.get('summary') or ''}"
        ).strip()
    return (
        "世界观 · 两个世界 + 一扇门\n\n"
        f"· TA 住的世界：{d.get('near') or '这边'}\n"
        f"· 你住的世界：{d.get('far') or '那边'}\n"
        f"· 两边的门：{d.get('gate') or '门'}（只有你能开，你跨过去就到 TA 那边）\n\n"
        f"说明：{d.get('summary') or ''}"
    ).strip()


def _world_adjust_msg(base_text, feedback, wm):
    fb = feedback or "（没写具体意见，请微调得更顺口一点。）"
    fields = "near / far / summary" if wm == "one" else "near / far / gate / summary"
    return (
        "【当前世界观预览（左边预览全文，作为修改基线）】\n" + (base_text or "（空）")[:2000]
        + "\n\n【用户这次的修改意见】" + fb
        + "\n\n【本次输出要求 · 只回要改的字段，不要整份重写】\n"
        "只输出一个 JSON 对象，不要 markdown 代码块，不要解释：\n"
        '{"say":"给用户的一句回复（30-60 字）：说你改了哪个名字/哪段氛围，没改什么",\n'
        ' "changes":{"字段名":"改后的值"}}\n'
        "规则：\n"
        f"- changes 只能包含 {fields} 中你这次真正要改的键；没改的键不要出现。\n"
        "- 用户明确要的名字或氛围必须真正写进对应键，不能只在 say 里口头答应；只是提问、无需改动时 changes 给 {}。\n"
        "- 用户手动改过的其它内容不要动。"
    )


def draft_world(direction="", history=None, feedback="", previous=None, edited_preview="",
                provider="deepseek", api_key="", world_mode="two", geo="same_city", user_place=""):
    """引导对话 · 世界观：首轮出完整草稿；调整时只回发生变化的字段 changes，套回当前预览并返回对照 diff。
    world_mode=one 时 geo 为地理关系（same_city/close/nearby/far），会写进草稿 draft["geo"]；
    user_place 为 ② 里用户填的真实城市（空=没填，用虚拟地名）。"""
    direction = str(direction or "").strip()
    feedback = str(feedback or "").strip()
    history = _clean_history(history)
    raw_edit = str(edited_preview or "").replace("\r\n", "\n").strip()
    is_adjust = bool(feedback) or bool(previous) or bool(raw_edit)
    base_draft = dict(previous) if isinstance(previous, dict) and previous else {}
    if raw_edit:
        parsed_w = parse_world_preview(raw_edit)
        if any(parsed_w.get(k) for k in ("near", "far", "gate", "summary")) or ("同一个世界" in raw_edit or "两个世界" in raw_edit):
            for k in ("mode", "near", "far", "gate", "summary"):
                if str(parsed_w.get(k) or "").strip():
                    base_draft[k] = parsed_w[k]
            if not str(parsed_w.get("gate") or "").strip():
                base_draft["gate"] = ""
    wm = _norm_world_mode(base_draft.get("mode") or world_mode or "two")
    wgeo = _norm_world_geo(base_draft.get("geo") or geo, wm) if wm == "one" else ""

    if is_adjust:
        base_draft["mode"] = wm
        if wm == "one":
            base_draft["geo"] = wgeo
        base_text = raw_edit if raw_edit else (preview_world(base_draft).strip()
                                               if base_draft else preview_world(_world_fallback(direction, wm, wgeo, user_place)).strip())
        fallback = _world_fallback(direction, wm, wgeo, user_place)
        fallback.update({k: v for k, v in base_draft.items() if str(v or "").strip()})
        fallback["mode"] = wm
        if wm == "one":
            fallback["geo"] = wgeo
        user_msg = _world_adjust_msg(base_text, feedback, wm)
        notes, say = [], ""
        new_preview = base_text
        diff_ops, diff_stats, changed = [], {"add": 0, "del": 0}, []
        labels = {"near": ("TA 住的世界" if wm != "one" else "TA 住的地方"),
                  "far": ("你住的世界" if wm != "one" else "你住的地方"),
                  "gate": "两边的门", "summary": "说明"}
        try:
            raw = _http_chat(provider, api_key, _dialog_messages(_world_sys(wm, wgeo, user_place), history, user_msg),
                             temperature=0.6, max_tokens=700)
            obj = _parse_json_obj(raw)
            say = _extract_say(obj, "改好了，你看左边对照，还想改哪儿继续说。")
            changes = obj.get("changes") if isinstance(obj.get("changes"), dict) else None
            if changes is None:
                changes = {k: obj[k] for k in ("near", "far", "gate", "summary") if k in obj}
            nd = dict(base_draft)
            nd["mode"] = wm
            if wm == "one":
                nd["geo"] = wgeo
            for k in ("near", "far", "gate", "summary"):
                if k not in changes:
                    continue
                v = str(changes.get(k) if changes.get(k) is not None else "").strip()
                if k in ("near", "far", "gate"):
                    v = v[:8]
                if k == "gate" and wm == "one":
                    continue
                if v == str(nd.get(k) or "").strip():
                    continue
                nd[k] = v
                changed.append(labels[k])
            draft = _normalize_world_draft(nd, fallback, wm)
            new_preview = preview_world(draft).strip()
            if new_preview == base_text.strip():
                changed = []
            diff_ops, diff_stats = line_diff(base_text, new_preview)
            if diff_stats["add"] == 0 and diff_stats["del"] == 0:
                diff_ops = []
        except Exception as e:
            notes.append(f"AI 这次没生成成（{e}）。")
            draft = _normalize_world_draft(base_draft, fallback, wm)
            new_preview = base_text
            say = "接口这会儿没连上，上一版先留着；稍后再发一次，或者检查下第①步的模型服务。"
            diff_ops, diff_stats, changed = [], {"add": 0, "del": 0}, []
        assistant_content = json.dumps({"say": say, "changed": changed}, ensure_ascii=False)
        return {"ok": True, "say": say, "draft": draft, "preview": new_preview,
                "diff": diff_ops, "diff_stats": diff_stats, "changed": changed,
                "assistant_content": assistant_content,
                "fallback": bool(notes), "note": " ".join(notes)}

    # ---------- 首轮 ----------
    wgeo = _norm_world_geo(geo, wm) if wm == "one" else ""
    fallback = _world_fallback(direction, wm, wgeo, user_place)
    parts = []
    if wm == "one":
        gi = WORLD_GEOS[wgeo]
        parts.append(f"【地理关系（已选）】{gi['label']}：{gi['hint']}。near/far/summary 必须符合这个距离。")
        parts.append(_world_place_block(user_place, wgeo).strip())
        _n, _f, _ = _anchored_geo_defaults(wgeo, user_place)
    else:
        _n, _f = "这边", "那边"
    if direction:
        parts.append(f"【用户给的方向】{direction}")
    else:
        if wm == "one":
            gi = WORLD_GEOS[wgeo]
            parts.append(f"【用户没给方向】请用默认值（near=\"{_n}\"，far=\"{_f}\"，地理关系：{gi['label']}），summary 写默认氛围。")
        else:
            parts.append("【用户没给方向】请用默认值（这边 / 那边 / 门），summary 写默认氛围。")
    parts.append("请给出这一版世界观设定。")
    user_msg = "\n".join(parts)
    notes, say = [], ""
    try:
        raw = _http_chat(provider, api_key, _dialog_messages(_world_sys(wm, wgeo, user_place), history, user_msg),
                         temperature=0.8, max_tokens=700)
        obj = _parse_json_obj(raw)
        say = _extract_say(obj, "这一版世界观你看看，想改哪个名字或氛围都可以说。")
        draft = _normalize_world_draft(obj, fallback, wm)
    except Exception as e:
        notes.append(f"AI 这次没生成成（{e}）。")
        draft = _normalize_world_draft(fallback, fallback, wm)
        say = "AI 这会儿没连上，我先用模板出了默认设定。你也可以检查下第①步的模型服务后再点一次生成。"
    preview = preview_world(draft)
    assistant_content = json.dumps({"say": say, **draft}, ensure_ascii=False)
    return {"ok": True, "say": say, "draft": draft, "preview": preview,
            "diff": [], "diff_stats": {"add": 0, "del": 0}, "changed": [],
            "assistant_content": assistant_content,
            "fallback": bool(notes), "note": " ".join(notes)}


# ---------------- 生活锚词 ----------------

_LEX_SYS = _GUIDE_GUARD + """
这次要帮用户定「生活锚词」：3~5 个 TA 日常里一说就必指的专属主词。
要求：
- 每个词 2-5 个字，具体、有画面感、别人一看就知道说的是哪件事/哪个地方；
- 不要选「吃饭」「睡觉」「上班」这种人人都有的泛词；
- 尽量从角色的日常、喜欢、工作、关系里长出来，彼此不重复。
只输出一个 JSON 对象，不要 markdown 代码块，不要解释：
{"say": "一句给用户的引导回复（30-60 字）：说你挑了哪些、为什么，再问要不要换",
 "anchors": ["词1", "词2", "词3"],
 "dialect": {"方言词": "简短意思（没有方言/可选就给 {}）"},
 "why": "一句话说明为什么挑这几个（只用于预览）"}"""


def _lex_fallback(direction, persona=None):
    raw = str(direction or "")
    words = []
    for w in re.split(r"[,，、;；\n\s]+", raw):
        w = w.strip()
        if 1 < len(w) <= 8 and w not in words:
            words.append(w)
    if not words and isinstance(persona, dict):
        likes = str(persona.get("likes") or "")
        for w in re.split(r"[,，、;；\n]+", likes):
            w = w.strip(" -。.")
            if 1 < len(w) <= 6 and "没什么特别" not in w and w not in words:
                words.append(w)
    return {"anchors": words[:5], "dialect": {}, "why": "（接口暂时没生成成，先按你给的方向/角色喜好挑了这几个，可继续调整）"}


def _normalize_lex_dialect(raw):
    out = {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            kk, vv = str(k or "").strip()[:12], str(v or "").strip()[:80]
            if kk and vv:
                out[kk] = vv
    elif isinstance(raw, str):
        out = parse_dialect_words(raw)
    return dict(list(out.items())[:12])


def _normalize_lex_draft(obj, fallback):
    anchors = obj.get("anchors")
    if not isinstance(anchors, list):
        anchors = []
    out = []
    for w in anchors:
        w = str(w or "").strip()
        if w and w not in out:
            out.append(w[:12])
    if not out:
        out = list(fallback.get("anchors") or [])
    dialect = _normalize_lex_dialect(obj.get("dialect"))
    if not dialect and isinstance(fallback, dict):
        dialect = _normalize_lex_dialect(fallback.get("dialect"))
    return {"anchors": out[:6], "dialect": dialect, "why": str(obj.get("why") or fallback.get("why") or "").strip()}


# ---------------- 生活词表 · 整套字段（覆盖实例词表的各个方面） ----------------
# 一份完整的 instance_lexicon.json 覆盖 12 个方面（参照夏蝉实例词表的字段结构）：
#   anchor_words 锚词 / aliases 口语别名 / dialect_overrides 方言词 /
#   generic_tags_extra 泛词称呼 / sf_act_table 状态帧活动判定 /
#   life_tree 生活树 / life_face_words 生活面关键词 /
#   hook_stop3 主动消息停用词 / ttl_long_hints 长期记忆提示 /
#   fixed_event_hints 固定事件词 / timeliness_seed 状态锚点种子 / anchor_state_keys 状态锚点槽
# 引导只让用户定「锚词 + 方言词」；其余字段在收尾时由模型按角色设定一次补齐（_lex_expand_full），
# 模型不可用时用本地模板 _lex_default_full 兜底，写入时不再沿用示例角色（小满）的词表内容。
_LEX_FULL_KEYS = ("generic_tags_extra", "aliases", "sf_act_table", "life_tree", "life_face_words",
                  "hook_stop3", "ttl_long_hints", "fixed_event_hints", "timeliness_seed", "anchor_state_keys")
_LEX_DEFAULT_FACES = ("吃", "身体", "工作", "爱好", "家里", "社交", "城市", "网络", "天气季节", "心里")
_LEX_BIG_FACE = "突发"
_LEX_SLOT_KEY_RE = re.compile(r"^(?:object\.[a-z0-9_]+_pos|pet\.[a-z0-9_]+_count|habit\.schedule)$")


def _lex_words(raw, maxn=20, maxlen=8):
    """把 list / 分隔字符串整理成去重词表（保序、去空、截长）。"""
    if isinstance(raw, str):
        parts = re.split(r"[,，、;；/|｜\n]+", raw)
    elif isinstance(raw, (list, tuple)):
        parts = [str(x) for x in raw]
    else:
        parts = []
    out = []
    for x in parts:
        w = str(x or "").strip().strip("·•-*").strip()
        if not w or "（暂无" in w or w in out:
            continue
        out.append(w[:maxlen])
        if len(out) >= maxn:
            break
    return out


def _lex_slot_seed_id(key, used):
    if key == "habit.schedule":
        base = "k_schedule"
    elif key.startswith("object."):
        base = "k_" + key[len("object."):-len("_pos")]
    else:
        base = "k_" + key[len("pet."):-len("_count")]
    sid, i = base, 2
    while sid in used:
        sid = "%s_%d" % (base, i)
        i += 1
    return sid


def _lex_seeds_from_slots(slots):
    """状态锚点槽位 → (timeliness_seed, anchor_state_keys)。
    槽位 key 规范：habit.schedule / object.<小写名>_pos / pet.<小写名>_count；
    作息槽固定最前并兜底（没有就补一条默认作息）。"""
    items = slots if isinstance(slots, list) else []

    def _mk(key, canonical, aliases, ttl, anchor_line, used):
        sid = _lex_slot_seed_id(key, used)
        used.add(sid)
        return {
            "id": sid, "canonical": canonical, "aliases": aliases, "namespace": "durable",
            "who": "我", "merge_rule": "latest_wins", "default_ttl_hint": ttl,
            "anchor_slot": True, "anchor_line": anchor_line, "force_new": True,
            "built_from": "manual_seed", "reason": "初始化引导生成的生活锚点",
        }

    used, seeds, keys = set(), [], {}
    _habit = next((x for x in items if isinstance(x, dict)
                   and str(x.get("key") or "").strip() == "habit.schedule"), None)
    if _habit:
        _h_aliases = _lex_words(_habit.get("aliases"), maxn=4, maxlen=8) or ["出门", "回家", "午休"]
        _h_ttl = str(_habit.get("ttl") or _habit.get("default_ttl_hint") or "中").strip()
        if _h_ttl not in ("长", "中", "短"):
            _h_ttl = "中"
        _h_line = str(_habit.get("anchor_line") or "作息").strip()[:8] or "作息"
        _sched = _mk("habit.schedule", "作息", _h_aliases, _h_ttl, _h_line, used)
        _h_val = str(_habit.get("value") or "").strip()[:60]
        if _h_val:
            _sched["value"] = _h_val
    else:
        _sched = _mk("habit.schedule", "作息", ["出门", "回家", "午休"], "中", "作息", used)
    seeds.append(_sched)
    keys["habit.schedule"] = _sched["id"]
    for s in items[:6]:
        if not isinstance(s, dict):
            continue
        key = str(s.get("key") or "").strip()
        if not _LEX_SLOT_KEY_RE.match(key) or key in keys:
            continue
        canonical = str(s.get("canonical") or "").strip()[:8] or key
        aliases = _lex_words(s.get("aliases"), maxn=4, maxlen=8) or [canonical]
        ttl = str(s.get("ttl") or s.get("default_ttl_hint") or "中").strip()
        if ttl not in ("长", "中", "短"):
            ttl = "中"
        anchor_line = str(s.get("anchor_line") or canonical).strip()[:8] or canonical
        seed = _mk(key, canonical, aliases, ttl, anchor_line, used)
        val = str(s.get("value") or "").strip()[:60]
        if val:
            seed["value"] = val
        seeds.append(seed)
        keys[key] = seed["id"]
    return seeds, keys


def _lex_slots_from_seeds(seeds, keys):
    """timeliness_seed + anchor_state_keys → 收敛后的 (seed, keys)（用于校验预览手改/旧版数据）。"""
    key_by_id = {}
    if isinstance(keys, dict):
        for k, sid in keys.items():
            kk = str(k or "").strip()
            if _LEX_SLOT_KEY_RE.match(kk) and str(sid) not in key_by_id:
                key_by_id[str(sid)] = kk
    slots = []
    for s in (seeds if isinstance(seeds, list) else []):
        if not isinstance(s, dict):
            continue
        key = key_by_id.get(str(s.get("id") or ""))
        if not key:
            continue
        slots.append({"key": key, "canonical": s.get("canonical") or "",
                      "aliases": s.get("aliases") or [], "ttl": s.get("default_ttl_hint") or "中",
                      "anchor_line": s.get("anchor_line") or s.get("canonical") or "",
                      "value": s.get("value") or ""})
    return _lex_seeds_from_slots(slots)


def _lex_slot_preview_lines(full):
    """timeliness_seed + anchor_state_keys → 预览行（一行一个状态锚点，可手改）。"""
    seeds = full.get("timeliness_seed") if isinstance(full.get("timeliness_seed"), list) else []
    keys = full.get("anchor_state_keys") if isinstance(full.get("anchor_state_keys"), dict) else {}
    key_by_id = {}
    for k, sid in keys.items():
        key_by_id.setdefault(str(sid), str(k))
    lines = []
    for s in seeds:
        if not isinstance(s, dict):
            continue
        key = key_by_id.get(str(s.get("id") or ""), "")
        if not key:
            continue
        label = str(s.get("anchor_line") or s.get("canonical") or key).strip() or key
        canonical = str(s.get("canonical") or label).strip()
        aliases = " / ".join(str(x) for x in (s.get("aliases") or []) if str(x).strip())
        ttl = str(s.get("default_ttl_hint") or "中").strip() or "中"
        lines.append("· %s｜%s｜%s｜%s｜%s｜%s｜%s" % (
            label, key, canonical, aliases, ttl, label,
            str(s.get("value") or "").replace("｜", " ").replace("\n", " ")[:60]))
    return lines


def _lex_full_has_content(full):
    """判断一份「整套词表」有没有实质内容（空骨架视为没有）。"""
    return isinstance(full, dict) and any(
        full.get(k) for k in ("aliases", "life_tree", "life_face_words", "sf_act_table", "hook_stop3"))


def _lex_default_full(persona, anchors):
    """不调模型时的整套词表兜底：按角色设定拼一份通用但属于这个角色的词表（不含锚词/方言词）。"""
    p = persona if isinstance(persona, dict) else {}
    anchors = _lex_words(anchors, maxn=12, maxlen=12)
    name = str(p.get("name") or "").strip()[:12]
    likes = _lex_words(p.get("likes"), maxn=6, maxlen=6)
    radius = _lex_words(p.get("life_radius"), maxn=6, maxlen=6)
    objs = _lex_words(p.get("life_objects"), maxn=6, maxlen=8)
    people = _lex_words(p.get("life_people"), maxn=6, maxlen=8)

    life_tree = {
        "吃": ["家里做饭", "楼下小店", "零食水果", "买菜"],
        "身体": ["睡眠", "疲惫", "小病", "运动", "着凉"],
        "工作": ["上班", "忙手头的事", "同事相处", "下班路上"],
        "爱好": (likes[:3] + ["散步", "听歌", "看剧", "拍照"])[:5],
        "家里": ["家务杂事", "家里环境", "收拾屋子"],
        "社交": ["朋友", "同事", "群里", "约饭"],
        "城市": (radius[:2] + ["街上", "店里", "公园", "路上见闻"])[:6],
        "网络": ["刷手机", "看视频", "网购", "听歌"],
        "天气季节": ["降温", "下雨", "放晴", "花开叶落", "季节变化"],
        "心里": ["想事", "犹豫", "回忆", "情绪"],
        "突发": ["东西坏了", "磕碰", "工作意外", "意外收获", "家里变故", "身体不适"],
    }
    face_words = {
        "吃": ["吃", "饭", "菜", "汤", "零食", "水果", "胃口", "馆子", "买菜", "做饭", "碗", "锅"],
        "身体": ["睡", "困", "累", "疼", "酸", "感冒", "咳", "嗓子", "头晕", "运动", "跑步"],
        "工作": ["上班", "工作", "同事", "加班", "开会", "任务", "忙", "下班", "请假", "老板"],
        "爱好": (likes[:4] + ["照片", "拍照", "散步", "歌", "电影", "书", "画", "相机"])[:12],
        "家里": ["家务", "晾", "收拾", "阳台", "窗", "屋里", "家里", "柜", "扫帚"],
        "社交": ["朋友", "同事", "群里", "约好", "一起去", "聊天", "室友", "聚会"],
        "城市": (radius[:4] + ["街上", "路上", "公园", "店", "超市", "菜场", "小区", "公交", "地铁", "路边"])[:14],
        "网络": ["手机", "视频", "帖子", "网购", "快递", "耳机", "歌", "刷到"],
        "天气季节": ["降温", "下雨", "放晴", "雨", "风", "云", "落叶", "天阴", "天晴", "季节"],
        "心里": ["心里", "犹豫", "拿不定", "回忆", "想起", "烦", "闷", "开心", "难受", "惦记"],
    }
    extras = {"爱好": anchors + likes, "家里": objs, "社交": people, "城市": radius}
    for face, extra in extras.items():
        for w in extra:
            if w and w not in face_words[face] and len(w) <= 8 and len(face_words[face]) < 20:
                face_words[face].append(w)

    sf_act_table = [
        ["睡觉躺着", "睡|醒|床|眯|被窝|躺|赖|翻身"],
        ["洗漱", "洗漱|洗澡|吹头|头发没干"],
        ["吃饭", "吃|饭|汤|碗|菜|食堂|厨房|结账|洗碗|端菜"],
        ["工作", "上班|工作|开会|值班|课|教室|作业|报告|实验|复习|忙|下班"],
        ["家务", "收拾|打扫|晾|晒衣|晒被|挂|叠|柜|换季"],
        ["在途", "路上|走|散步|上楼|下楼|楼道|出门|回家|送|目送|门口|玄关|换鞋|回屋|避雨|接到|等"],
        ["户外", "公园|河|山|骑车|散步|路边|露营|钓"],
        ["歇着", "沙发|坐|歇|发呆|晒太阳|看天|站着|听|消息|聊天|斗嘴|商量|陪|手机"],
    ]
    stop = _lex_words(["在一起", "我家", "他家", "她家", "妈妈", "我妈", "他妈", "她妈",
                       "学校", "食堂", "公园", "那天", "周末", "第一次", "一整天"] + ([name] if name else []) + anchors,
                      maxn=40, maxlen=10)
    seeds, akeys = _lex_seeds_from_slots([])
    return {
        "generic_tags_extra": [],
        "aliases": {},
        "sf_act_table": sf_act_table,
        "life_tree": life_tree,
        "life_face_words": face_words,
        "hook_stop3": stop,
        "ttl_long_hints": ["关系", "阶段", "家庭", "妈", "纪念"],
        "fixed_event_hints": list(anchors),
        "timeliness_seed": seeds,
        "anchor_state_keys": akeys,
    }


_LEX_FULL_SYS = _GUIDE_GUARD + """
这次要把整套「生活词表」里除锚词/方言词外的其余方面一次补齐——全部从这个角色的设定里长出来，不要套通用模板，不要出现示例角色或其他人的信息。
【字段（全部输出，一个都不能少）】
- generic_tags_extra：0~4 个「单独出现时不指涉唯一事件」的称呼词（别人对 TA 的称呼、TA 常提到的家人朋友称呼）。
- aliases：6~20 条「口语变体 → 标准词」映射（标准词是锚词或设定里的称呼，如「白猫」→「月白」）；只收无歧义映射，键和值不能相同。
- sf_act_table：6~10 条状态帧活动判定（有序=互斥优先级，从上到下：睡觉→洗漱→吃饭→主业→家务→在途→户外→歇着→爱好）。每行 [活动名(2~4字), "关键词|关键词|…"]，关键词 3~15 个（会出现在这句话里的触发词）。
- life_tree：整棵生活树，必须 11 个面 = 10 个日常面 + 「突发」。10 个日常面默认是 吃 / 身体 / 工作 / 爱好 / 家里 / 社交 / 城市 / 网络 / 天气季节 / 心里；其中「工作」这一面按角色主业改名（学生→学业，上班族→工作，其他按实际；其余 9 个面名不动）。每个面 3~6 个子类（2~6 字，具体、有画面感、来自角色设定，跨面不重复）；「突发」写这个小世界里可能出的意外/变故。
- life_face_words：键 = 10 个日常面（不含突发），每面 8~20 个关键词（2~4 字，给生活事件分类兜底用）。
- hook_stop3：15~40 个「主动消息不该拿来当开头钩子」的高频词（角色名、身边人称呼、地名、在一起/周末/那天 这类）。
- ttl_long_hints：4~8 个提示「这条记忆是长期的」的词（如 关系/阶段/家庭/妈/纪念）。
- anchor_slots：1~3 条状态锚点，必须含一条作息（{"kind":"habit","key":"habit.schedule","canonical":"作息","aliases":["出门","回家","午休"],"anchor_line":"作息","ttl":"中"}）；锚词里若有一个会挪位置的固定物件、或养的宠物，再加 object（key 形如 object.<小写英文名>_pos）或 pet（key 形如 pet.<小写英文名>_count），aliases 给 2~4 个说法、ttl 用「长」或「中」；非作息槽必须带 "value" 字段 = 生活锚点文件里「- 名称：值」冒号后的初始具体短语（从角色设定/锚词合理补，如「放在书桌边架子上」「阳台上朝南那几盆」），不要写「待补充」/「暂无」；没有具体可写的就不加这个槽。作息槽 value 可留空（生活锚点里由日常设定自动填）。
【输出】只输出一个 JSON 对象，不要 markdown 代码块，不要解释：
{"generic_tags_extra":[],"aliases":{},"sf_act_table":[["活动名","词|词|词"]],"life_tree":{"吃":[]},"life_face_words":{"吃":[]},"hook_stop3":[],"ttl_long_hints":[],"anchor_slots":[{"kind":"habit","key":"habit.schedule","canonical":"作息","aliases":[],"anchor_line":"作息","ttl":"中"}]}
"""


def _lex_expand_full(persona_text, anchors, dialect, provider="deepseek", api_key=""):
    """收尾时一次性把词表其余方面补齐（一次模型调用）；失败返回 {}（调用方走上一版或本地模板）。"""
    try:
        dialect = dialect if isinstance(dialect, dict) else {}
        user_msg = (
            "【角色设定（刚定下的）】\n" + str(persona_text or "（没有角色设定）")[:2600]
            + "\n\n【已经定好的生活锚词】" + ("、".join(anchors) if anchors else "（没有）")
            + "\n【方言词】" + ("、".join(f"{k}={v}" for k, v in dialect.items()) or "（没有）")
            + "\n\n请按这个角色补齐全套生活词表的其余字段。"
        )
        raw = _http_chat(provider, api_key, _dialog_messages(_LEX_FULL_SYS, [], user_msg),
                         temperature=0.6, max_tokens=2600)
        obj = _parse_json_obj(raw)
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def _normalize_lex_full(raw, persona, anchors, base=None):
    """把模型/预览给的整套词表收敛成合法结构；缺的字段用上一版(base)或本地模板补齐。"""
    raw = raw if isinstance(raw, dict) else {}
    anchors = _lex_words(anchors, maxn=12, maxlen=12)
    default = _lex_default_full(persona, anchors)
    fb = {k: default.get(k) for k in _LEX_FULL_KEYS}
    if isinstance(base, dict):
        for k in _LEX_FULL_KEYS:
            if base.get(k):
                fb[k] = base.get(k)
    out = {}

    # ---- life_tree：10 个日常面 + 突发 ----
    lt, raw_lt = {}, raw.get("life_tree")
    if isinstance(raw_lt, dict):
        for face, subs in raw_lt.items():
            f = str(face or "").strip()[:8]
            ss = _lex_words(subs, maxn=8, maxlen=8)
            if f and ss:
                lt[f] = ss
    if len([f for f in lt if f != _LEX_BIG_FACE]) != 10:
        lt = {k: list(v) for k, v in (fb.get("life_tree") or default["life_tree"]).items()}
    if _LEX_BIG_FACE not in lt:
        lt[_LEX_BIG_FACE] = list((fb.get("life_tree") or default["life_tree"]).get(_LEX_BIG_FACE)
                                 or default["life_tree"][_LEX_BIG_FACE])
    seen_sub, lt2 = set(), {}
    for f, subs in lt.items():
        keep = [s for s in subs if s not in seen_sub]
        for s in keep:
            seen_sub.add(s)
        lt2[f] = keep or subs[:1]
    out["life_tree"] = lt2
    daily_faces = [f for f in lt2 if f != _LEX_BIG_FACE]

    # ---- life_face_words：对齐 10 个日常面 ----
    raw_fw = raw.get("life_face_words") if isinstance(raw.get("life_face_words"), dict) else {}
    fb_fw = fb.get("life_face_words") if isinstance(fb.get("life_face_words"), dict) else {}
    fw = {}
    for f in daily_faces:
        ws = _lex_words(raw_fw.get(f), maxn=24, maxlen=8)
        if not ws:
            ws = _lex_words(fb_fw.get(f), maxn=24, maxlen=8) or list(lt2.get(f) or [])[:12]
        fw[f] = ws
    out["life_face_words"] = fw

    # ---- sf_act_table：活动判定，从上到下优先 ----
    sf = []
    for row in (raw.get("sf_act_table") if isinstance(raw.get("sf_act_table"), list) else []):
        if not isinstance(row, (list, tuple)) or len(row) < 2:
            continue
        nm = str(row[0] or "").strip()[:6]
        ks = _lex_words(row[1], maxn=20, maxlen=8)
        if nm and ks:
            sf.append([nm, "|".join(ks)])
    if len(sf) < 3:
        sf = [[str(a), str(b)] for a, b in (fb.get("sf_act_table") or default["sf_act_table"])][:12]
    out["sf_act_table"] = sf[:12]

    # ---- aliases：口语变体 → 标准词 ----
    al = {}
    raw_al = raw.get("aliases") if isinstance(raw.get("aliases"), dict) else {}
    for k, v in list(raw_al.items())[:40]:
        kk, vv = str(k or "").strip()[:12], str(v or "").strip()[:12]
        if kk and vv and kk != vv and kk not in al:
            al[kk] = vv
    out["aliases"] = al or dict(fb.get("aliases") or {})

    # ---- 词表类列表 ----
    def pick_list(key, min_n, max_n, maxlen=10):
        v = _lex_words(raw.get(key), maxn=max_n, maxlen=maxlen)
        if len(v) < min_n:
            v = _lex_words(fb.get(key), maxn=max_n, maxlen=maxlen) or v
        return v

    out["generic_tags_extra"] = pick_list("generic_tags_extra", 0, 8, 8)
    out["hook_stop3"] = pick_list("hook_stop3", 5, 60, 10)
    out["ttl_long_hints"] = pick_list("ttl_long_hints", 2, 12, 8)
    out["fixed_event_hints"] = anchors or _lex_words(fb.get("fixed_event_hints"), maxn=12, maxlen=12)

    # ---- 状态锚点种子 / 槽位 ----
    if isinstance(raw.get("anchor_slots"), list):
        seeds, keys = _lex_seeds_from_slots(raw.get("anchor_slots"))
    elif raw.get("timeliness_seed") or raw.get("anchor_state_keys"):
        seeds, keys = _lex_slots_from_seeds(raw.get("timeliness_seed"), raw.get("anchor_state_keys"))
    elif fb.get("timeliness_seed"):
        seeds, keys = _lex_slots_from_seeds(fb.get("timeliness_seed"), fb.get("anchor_state_keys"))
    else:
        seeds, keys = _lex_seeds_from_slots([])
    out["timeliness_seed"] = seeds
    out["anchor_state_keys"] = keys
    return {k: out[k] for k in _LEX_FULL_KEYS}


def preview_lexicon(draft, persona=None):
    d = draft or {}
    anchors = d.get("anchors") or []
    dialect = d.get("dialect") if isinstance(d.get("dialect"), dict) else {}
    full = d.get("full") if isinstance(d.get("full"), dict) else {}
    lines = [f"生活锚词（{len(anchors)} 个）"]
    for w in anchors:
        lines.append(f"· {w}")
    if not anchors:
        lines.append("（还没有词）")
    if dialect:
        lines.append("")
        lines.append(f"方言词（TA 要听懂的，{len(dialect)} 条）")
        for k, v in dialect.items():
            lines.append(f"· {k} —— {v}")
    if full:
        al = full.get("aliases") if isinstance(full.get("aliases"), dict) else {}
        lines.append("")
        lines.append(f"口语变体（{len(al)} 条）")
        for k, v in al.items():
            lines.append(f"· {k} —— {v}")
        if not al:
            lines.append("（暂无）")
        lt = full.get("life_tree") if isinstance(full.get("life_tree"), dict) else {}
        lines.append("")
        lines.append(f"生活树 · 日常面与子类（{len(lt)} 个面）")
        for f, subs in lt.items():
            lines.append(f"· {f}：{' / '.join(str(x) for x in (subs or []))}")
        if not lt:
            lines.append("（暂无）")
        fw = full.get("life_face_words") if isinstance(full.get("life_face_words"), dict) else {}
        lines.append("")
        lines.append(f"生活面关键词（{len(fw)} 个面）")
        for f, ws in fw.items():
            lines.append(f"· {f}：{' / '.join(str(x) for x in (ws or []))}")
        if not fw:
            lines.append("（暂无）")
        sf = full.get("sf_act_table") or []
        lines.append("")
        lines.append(f"状态帧活动（{len(sf)} 条，从上到下优先判定）")
        for row in sf:
            if isinstance(row, (list, tuple)) and len(row) >= 2:
                lines.append(f"· {row[0]}：{row[1]}")
        if not sf:
            lines.append("（暂无）")
        lines.append("")
        slot_lines = _lex_slot_preview_lines(full)
        lines.append(f"状态锚点（{len(slot_lines)} 条）")
        lines.extend(slot_lines or ["（暂无）"])
        lines.append("")
        lines.append("其他词表项")
        lines.append("· 泛词称呼：" + (" / ".join(full.get("generic_tags_extra") or []) or "（暂无）"))
        lines.append("· 固定事件词：" + (" / ".join(full.get("fixed_event_hints") or []) or "（暂无）"))
        lines.append("· 长期记忆提示：" + (" / ".join(full.get("ttl_long_hints") or []) or "（暂无）"))
        lines.append("· 主动消息停用词：" + (" / ".join(full.get("hook_stop3") or []) or "（暂无）"))
    why = (d.get("why") or "").strip()
    if why:
        lines.append("")
        lines.append(f"说明：{why}")
    return "\n".join(lines).strip()


def _lex_adjust_msg(base_text, feedback):
    fb = feedback or "（没写具体意见，请微调得更准一点。）"
    return (
        "【当前生活锚词预览（左边预览全文，作为修改基线）】\n" + (base_text or "（空）")[:2000]
        + "\n\n【用户这次的修改意见】" + fb
        + "\n\n【本次输出要求 · 只回要增删的词，不要重写整份】\n"
        "只输出一个 JSON 对象，不要 markdown 代码块，不要解释：\n"
        '{"say":"给用户的一句回复（30-60 字）：说你删了/加了哪个词，没动哪些",\n'
        ' "changes":{"add":["要新增的词"],"remove":["要删掉的词"],"why":"改后的说明（不改就不要给这个键）"}}\n'
        "规则：\n"
        "- add 只放新增的词，remove 只放删除的词（必须和当前预览里的词一致）；没改就给空数组，不要重写整个 anchors。\n"
        "- 用户要求换掉/去掉/补一个词，必须真正写进 add / remove，不能只在 say 里口头答应；只是提问时两项都给 []。\n"
        "- 只有用户对「说明」有意见或增删后说明明显过时才给 why。"
    )


def draft_lexicon(direction="", persona=None, history=None, feedback="", previous=None,
                  edited_preview="", provider="deepseek", api_key=""):
    """引导对话 · 生活锚词：首轮出完整草稿；调整时只回 add/remove 变化，套回当前预览并返回对照 diff。"""
    direction = str(direction or "").strip()
    feedback = str(feedback or "").strip()
    history = _clean_history(history)
    raw_edit = str(edited_preview or "").replace("\r\n", "\n").strip()
    is_adjust = bool(feedback) or bool(previous) or bool(raw_edit)
    base_draft = dict(previous) if isinstance(previous, dict) and previous else {}
    if raw_edit:
        parsed_l = parse_lexicon_preview(raw_edit)
        if parsed_l.get("anchors"):
            base_draft["anchors"] = list(parsed_l["anchors"])
        if parsed_l.get("dialect"):
            base_draft["dialect"] = dict(parsed_l["dialect"])
        if parsed_l.get("why"):
            base_draft["why"] = parsed_l["why"]

    if is_adjust:
        fb_lex = _lex_fallback(direction, persona)
        if not base_draft:
            base_draft = {"anchors": list(fb_lex["anchors"]), "dialect": {}, "why": fb_lex["why"]}
        base_text = raw_edit if raw_edit else preview_lexicon(base_draft, persona).strip()
        user_msg = _lex_adjust_msg(base_text, feedback)
        notes, say = [], ""
        new_preview = base_text
        diff_ops, diff_stats, changed = [], {"add": 0, "del": 0}, []
        try:
            raw = _http_chat(provider, api_key, _dialog_messages(_LEX_SYS, history, user_msg),
                             temperature=0.6, max_tokens=700)
            obj = _parse_json_obj(raw)
            say = _extract_say(obj, "改好了，你看左边对照，还想换哪个词继续说。")
            anchors = list(base_draft.get("anchors") or [])
            dialect = _normalize_lex_dialect(base_draft.get("dialect"))
            why = str(base_draft.get("why") or "")
            changes = obj.get("changes") if isinstance(obj.get("changes"), dict) else None
            if changes is not None:
                if isinstance(changes.get("dialect"), dict):
                    new_d = _normalize_lex_dialect({**(dialect or {}), **changes["dialect"]})
                    if new_d != dialect:
                        dialect = new_d
                        changed.append("方言词")
                def _as_list(v):
                    if isinstance(v, list):
                        return [str(x or "").strip() for x in v if str(x or "").strip()]
                    if isinstance(v, str):
                        return [x.strip() for x in re.split(r"[,，、;；\n]+", v) if x.strip()]
                    return []
                rem = _as_list(changes.get("remove") if "remove" in changes else changes.get("del"))
                add = _as_list(changes.get("add") if "add" in changes else changes.get("insert"))
                for w in rem:
                    hit = [x for x in anchors if x == w[:12]]
                    if hit:
                        anchors = [x for x in anchors if x not in hit]
                        changed.append("删除「" + hit[0] + "」")
                for w in add:
                    w = w[:12]
                    if w and w not in anchors:
                        if len(anchors) >= 8:
                            continue
                        anchors.append(w)
                        changed.append("新增「" + w + "」")
                if str(changes.get("why") or "").strip() and str(changes.get("why")).strip() != why:
                    why = str(changes.get("why")).strip()
                    changed.append("说明")
                if isinstance(changes.get("anchors"), list):
                    old_set = list(base_draft.get("anchors") or [])
                    new_set = _normalize_lex_draft({"anchors": changes["anchors"], "why": why}, {"anchors": old_set, "why": why})["anchors"]
                    anchors = new_set
                    for w in old_set:
                        if w not in new_set:
                            changed.append("删除「" + w + "」")
                    for w in new_set:
                        if w not in old_set:
                            changed.append("新增「" + w + "」")
            else:
                # 兼容旧格式：模型直接回了完整 anchors 数组 → 算出增删
                if isinstance(obj.get("anchors"), list):
                    old_set = list(anchors)
                    new_set = _normalize_lex_draft(obj, {"anchors": old_set, "why": why})["anchors"]
                    anchors = new_set
                    for w in old_set:
                        if w not in new_set:
                            changed.append("删除「" + w + "」")
                    for w in new_set:
                        if w not in old_set:
                            changed.append("新增「" + w + "」")
                    if str(obj.get("why") or "").strip() and str(obj.get("why")).strip() != why:
                        why = str(obj.get("why")).strip()
                        changed.append("说明")
            draft = {"anchors": anchors[:8], "dialect": _normalize_lex_dialect(dialect), "why": why.strip()}
            new_preview = preview_lexicon(draft, persona).strip()
            if new_preview == base_text.strip():
                changed = []
            diff_ops, diff_stats = line_diff(base_text, new_preview)
            if diff_stats["add"] == 0 and diff_stats["del"] == 0:
                diff_ops = []
        except Exception as e:
            notes.append(f"AI 这次没生成成（{e}）。")
            draft = _normalize_lex_draft(base_draft, fb_lex)
            new_preview = base_text
            say = "接口这会儿没连上，上一版锚词先留着；稍后再发一次。"
            diff_ops, diff_stats, changed = [], {"add": 0, "del": 0}, []
        assistant_content = json.dumps({"say": say, "changed": changed}, ensure_ascii=False)
        return {"ok": True, "say": say, "draft": draft, "preview": new_preview,
                "diff": diff_ops, "diff_stats": diff_stats, "changed": changed,
                "assistant_content": assistant_content,
                "fallback": bool(notes), "note": " ".join(notes)}

    # ---------- 首轮 ----------
    fallback = _lex_fallback(direction, persona)
    parts = []
    if isinstance(persona, dict) and persona:
        parts.append("【角色设定 JSON（刚定下的，供你挑词）】\n" + json.dumps(persona, ensure_ascii=False, indent=1))
    if direction:
        parts.append(f"【用户给的方向】{direction}")
    else:
        parts.append("【用户没给方向】请直接根据角色设定挑 3~5 个。")
    parts.append("请给出这一版生活锚词。")
    user_msg = "\n".join(parts)
    notes, say = [], ""
    try:
        raw = _http_chat(provider, api_key, _dialog_messages(_LEX_SYS, history, user_msg),
                         temperature=0.8, max_tokens=700)
        obj = _parse_json_obj(raw)
        say = _extract_say(obj, "这一版锚词你看看，想换掉或补一个都可以说。")
        draft = _normalize_lex_draft(obj, fallback)
    except Exception as e:
        notes.append(f"AI 这次没生成成（{e}）。")
        draft = _normalize_lex_draft(fallback, fallback)
        say = "AI 这会儿没连上，我先按你给的方向/角色喜好挑了这几个，你可以直接看，或者检查下第①步的模型服务后再点一次。"
    preview = preview_lexicon(draft, persona)
    assistant_content = json.dumps({"say": say, **draft}, ensure_ascii=False)
    return {"ok": True, "say": say, "draft": draft, "preview": preview,
            "diff": [], "diff_stats": {"add": 0, "del": 0}, "changed": [],
            "assistant_content": assistant_content,
            "fallback": bool(notes), "note": " ".join(notes)}


# ======================================================================
# 一问一答式引导（边聊边写）：③世界观 / ④角色设定 / ⑥生活词表
#   mode="open"   ：返回引导助手的第一问 + 默认选项（本地生成，不调接口）
#   mode="answer" ：用户这一句回答 → 引导 AI 只把这一轮确定的小块写进预览
#                   （复用定点改写 edits/changes）+ 回复一句 + 下一问 + 默认选项
#   finish=True   ：用户不想继续聊，按已知信息+默认把剩下的补齐并结束
# 注入仍与伴侣 AI 完全隔离。
# ======================================================================

_PENDING_WORLD = "（待定）"


def _opt(text, default=False, hint=""):
    d = {"text": str(text or "").strip()[:60]}
    if default:
        d["default"] = True
    if hint:
        d["hint"] = str(hint).strip()[:60]
    return d


def _norm_options(raw, default_text="按默认来，你定", done=False):
    if done:
        return []
    out = []
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                t = str(item.get("text") or item.get("label") or item.get("value") or "").strip()
                if not t:
                    continue
                d = {"text": t[:60]}
                if item.get("default"):
                    d["default"] = True
                if item.get("hint"):
                    d["hint"] = str(item.get("hint")).strip()[:60]
                out.append(d)
            elif isinstance(item, str) and item.strip():
                out.append({"text": item.strip()[:60]})
    # 去重保持顺序
    seen, uniq = set(), []
    for o in out:
        if o["text"] not in seen:
            seen.add(o["text"])
            uniq.append(o)
    out = uniq[:4]
    if not any(o.get("default") for o in out):
        if len(out) < 4:
            out.append({"text": default_text, "default": True})
        elif out:
            out[-1] = dict(out[-1], default=True)
    return out


def _short(s, n):
    s = str(s or "").strip()
    return s if len(s) <= n else s[:n] + "…"


# ---------------- ④ 角色设定 · 一问一答 ----------------

# 角色设定按「块」推进：每次只把当前这一块的格式/任务注入给引导 AI，
# 已写完的块不再重复注入格式，避免把整份 16 节格式全堆给模型。
_PERSONA_PARTS = (
    {
        "id": "base",
        "title": "基础与性格",
        "sections": ("基础信息", "性格", "小毛病和软肋", "情绪"),
        "question": "你理想中的 TA 大概是什么样的人？（性别、比你大还是小、整体性格气质）",
        "formats": {
            "基础信息": (
                "逐行写（每行以 \"- \" 开头）：「- 名字：X。」「- 性别：X。」「- 年龄：X 岁。」"
                "「- 样子：…（具体到发型/眉眼/穿着/气质，不要只写「好看」）。」「- 一句话：你是X，…」。"
                "「- 名字：」这一行只写名字本身（2-4 个字），名字后面不许加括号说明、小名、性别年龄等任何补充；"
                "想写平时怎么叫 TA（小名/昵称），只能用固定格式「（平时也叫「Y」）」接在名字后，"
                "整行形如「- 名字：X（平时也叫「Y」）」；没有小名就只写「- 名字：X」，不要写括号。"
                "一句话里也只写名字本身（如「你是X，…」）。"
            ),
            "性格": "写 3-4 条，每条以 \"- \" 开头；写具体表现（怎么对人、遇到事情的第一反应、熟前熟后差别、软肋在哪），不要只堆形容词。",
            "小毛病和软肋": "写 2-3 条，每条以 \"- \" 开头；具体的毛病或软肋（比如拖延、嘴硬、怕麻烦人、在某类事上别扭），要能看出画面，不要泛泛而谈。",
            "情绪": "写 2-4 条，每条以 \"- \" 开头；分别写开心/烦躁/委屈/生气时具体会怎样（话变多还是变少、会做什么动作、怎么表达），不要只写「开心时话多」这种空话。",
        },
        "extra": (
            "如果用户这一句顺带说清了职业或住处，可以同时把「基础信息」里的「- 住哪儿：…」「- 做什么：…」也写上；"
            "改「基础信息」时 content 必须保留已有的名字/性别/年龄/样子/一句话等全部行，只是补上两行。"
            "如果用户这轮已经自然提到家庭、日常、爱好等后面的信息，不用现在展开写，记在上下文里，到对应块再写。"
        ),
    },
    {
        "id": "life",
        "title": "生活与喜好",
        "sections": ("日常", "来路", "家庭", "爱好"),
        "question": "TA 平时做什么、住在哪儿？（工作/上学、住处细节你直接编；可以结合你们已定的世界观和你的所在地）",
        "formats": {
            "日常": "写 3-4 条，每条以 \"- \" 开头；具体的日常节奏（几点起/出门、工作或上学做什么、路上怎么走、下班或放学后的习惯），要贴合 TA 的职业、住处和所在城市，不要写「上班或上学、吃饭、发呆」这种空模板。",
            "来路": "写 2-3 条，每条以 \"- \" 开头；TA 的家乡/成长经历/过去留下影响的事，具体到一个小地方、一个人或一个习惯，不要写「还没细写」「慢慢聊出来」。",
            "家庭": "写 2-3 条，每条以 \"- \" 开头；具体的家庭成员、住处和相处方式（跟谁住、家里谁做主、和谁最亲/最别扭），不要写「家里的事不多提」。",
            "爱好": "只写两行：「- 喜欢：…（3-5 个具体爱好/喜欢的事，可带一点小习惯）」「- 不喜欢：…（2-3 个具体讨厌的事）」。",
        },
        "extra": (
            "同时更新「基础信息」：保留原有的名字/性别/年龄/样子/一句话，补上「- 住哪儿：…」「- 做什么：…」（整节完整写进 edits，不要只给两行）。"
            "同时给 life 四个字段：radius（常去的地方/生活圈，顿号分隔）、scenes（2-3 条日常场景例，每行一条）、"
            "objects（常出现的物件，顿号分隔）、people（可提及的家人、朋友、同事或宠物，带关系，顿号分隔）。"
        ),
    },
    {
        "id": "bond",
        "title": "关系与相处",
        "sections": ("遇见", "关系", "我怎么表达在意", "一起记得的事", "边界和雷区"),
        "question": "你们现在是什么关系阶段、怎么认识的？（按已定的世界形态和地理关系来聊）",
        "formats": {
            "遇见": "写 2-3 条，每条以 \"- \" 开头；具体的认识经过（什么时候、在什么地方、因为什么事搭上话/熟起来），必须符合上方世界形态、地理关系和用户信息，不要写「认识一段时间了」。",
            "关系": "写 2-3 条，每条以 \"- \" 开头；现在的关系阶段、平时怎么相处、亲近程度和分寸；并在最后单独写一行「- 我平时叫你「{call}」。」。",
            "我怎么表达在意": "写 2-3 条，每条以 \"- \" 开头；具体会做的事（怎么关心、记住哪些小事、对方难受时会怎么做），不要写「不说漂亮话」这种空话。",
            "一起记得的事": "写 2-3 条，每条以 \"- \" 开头；具体的共同经历或小默契（就算是刚认识/刚在一起，也写具体发生过的小事），不要写「还不算多」。",
            "边界和雷区": "写 2-3 条，每条以 \"- \" 开头；具体边界（不喜欢被怎么对待、哪些话题不碰、生气时怎么处理），要能真的拿来遵守，不要写「玩笑有分寸」。",
        },
        "extra": "",
    },
    {
        "id": "voice",
        "title": "说话方式与方言",
        "sections": ("说话方式", "口吻示例", "方言小习惯"),
        "question": "TA 平时怎么说话？（口癖、句子长短、热不热络；顺便问一句：有没有方言/口音，哪里的、味道重不重？）",
        "formats": {
            "说话方式": "写 2-3 条，每条以 \"- \" 开头；具体的说话习惯（句子长短、用词、口头禅、什么时候话变多、会不会调侃、认真时怎么说话），要能直接照着回消息。",
            "口吻示例": "写 2-3 句 TA 真的会发的原话，每行一句，不加 \"- \"，要像日常聊天，不要写成旁白。",
            "方言小习惯": (
                "按 TA 的实际地区/方言来写（如 四川成都→川渝话、广东广州→粤语、辽宁沈阳→东北话、湖南长沙→湘语、上海→沪语、"
                "福建厦门→闽南语、陕西西安→关中话、湖北武汉→武汉话……不要张冠李戴，别把川渝习惯套给别处）。"
                "有方言/口音时写 4 条：「- 母语/底色：哪里人、什么话（是不是从小听到大）」「- 听得懂：对方会自然带方言；"
                "先判是不是方言、按方言义理解，绝不按普通话字面拆；拿不准就顺口问一句」「- 说得像：普通话打底，方言只是味道不是口音表演；"
                "什么时候自然带（闲聊/撒娇/吐槽/随口应答）、什么时候不带（说正事/安慰/认真表达）；线上打字以语气词应答词和少数常用方言词为主，"
                "见面聊家常可多一点」「- 不硬演：不一口气串土话、不翻生僻老词证明自己是哪里人；按角色自己的方言列出 1-2 个不拿来凑味的网络梗/刻板词"
                "（如川渝不拿「哟/哦哟」凑味、粤语不拿「猴赛雷」凑味、东北不刷「老铁」——只写所属方言的）」。这是说话风格，不是超自然设定。"
                "如果用户消息附了【方言包参考】，按那个方言包的常用词/说话要点/不凑味的词来写，不要套用别的地区方言；"
                "如果用户明确说 TA 说纯普通话、没有口音，就只写一条「- 普通话为主，没有特别口音；对方偶尔带方言时按语境领会，拿不准就问一句。」。"
            ),
        },
        "extra": "",
    },
)


# 这些是生成器兜底模板里的占位句；写进预览也不代表这一节已经真的写了，进度判定时排除。
_PERSONA_PLACEHOLDER_SNIPPETS = (
    "来路还没细写", "只是还没细写", "家里的事不多提", "偶尔转移话题",
    "开心时话变多；烦躁时话变少；委屈时嘴上说没事", "开心：话变多；烦：话变少；委屈：嘴上说没事",
    "有自己的小日子：上班或上学", "按自己的性子来，没什么特别的讲究", "按自己的性子来。",
    "人多的场合、被追问以后怎么办", "短句，日常口语，不端着", "不懂就说不知道，不说教、不替对方下结论",
    "还没写典型原话", "嗯，刚忙完。", "你吃饭了没？",
    "普通话为主，没有特别的口音或方言习惯",
    "我们认识一段时间了，具体怎么认识", "我们认识一段时间了，聊得来",
    "在意的时候不说漂亮话，会记着你的小事", "一起经历过的事还不算多", "玩笑有分寸；对方明确说不喜欢的就不提",
    "一个温柔、真诚、记得住小事的人",
)


def _persona_section_is_placeholder(name, body):
    """这一节的内容是否只是生成器兜底的占位句。"""
    t = re.sub(r"[\s\-*•]+", "", str(body or ""))
    if not t:
        return True
    for sn in _PERSONA_PLACEHOLDER_SNIPPETS:
        s = re.sub(r"[\s\-*•]+", "", sn)
        if s and t == s:
            return True
        if s and len(t) <= len(s) + 16 and s in t:
            return True
    return False


def _persona_preview_filled_sections(text):
    """从当前预览解析出已经写得像样的标准小节集合（占位句不算已写）。"""
    try:
        _, secs = _md_sections_parse(text or "")
    except Exception:
        return set()
    filled = set()
    for sec in secs:
        name = _canon_persona_sec(sec.get("name"))
        if name not in _PERSONA_SECTIONS:
            continue
        body = "\n".join(sec.get("lines") or []).strip()
        if not body:
            continue
        if name == "基础信息":
            if "名字：" not in body or len(body) < 15:
                continue
            if "一个温柔、真诚、记得住小事的人" in body and len(body) < 60:
                continue
            filled.add(name)
        elif name == "爱好":
            if "喜欢：" in body and "不喜欢：" in body:
                filled.add(name)
        elif name == "口吻示例":
            real_lines = [ln.strip() for ln in body.splitlines() if ln.strip()]
            if real_lines and not _persona_section_is_placeholder(name, body):
                filled.add(name)
        elif _persona_section_is_placeholder(name, body):
            continue
        else:
            filled.add(name)
    return filled


def _persona_interview_progress(text):
    """返回 (已写小节 set, 待写块列表 [(part, 缺失小节列表), ...])。"""
    filled = _persona_preview_filled_sections(text)
    pending = []
    for part in _PERSONA_PARTS:
        missing = [s for s in part["sections"] if s not in filled]
        if missing:
            pending.append((part, missing))
    return filled, pending


def _persona_interview_sys_prompt(progress_text="", finish=False, user_name=""):
    """按当前预览进度，只注入本轮要写那一块的格式与任务（不把整份格式全堆给 AI）。"""
    filled, pending = _persona_interview_progress(progress_text)
    filled_txt = "、".join(s for s in _PERSONA_SECTIONS if s in filled) or "（还没有）"
    pending_names = []
    for _part, missing in pending:
        for s in missing:
            if s not in pending_names:
                pending_names.append(s)
    pending_txt = "、".join(pending_names) or "（无）"
    call = (str(user_name or "").strip() or "你")
    lines = ["", f"【当前进度】已写：{filled_txt}；待写：{pending_txt}"]

    def _fmt_of(part, sec):
        return str((part.get("formats") or {}).get(sec) or "").replace("{call}", call)

    if finish:
        if not pending:
            lines += ["【本轮任务】用户要求按默认补齐并结束；所有小节已有内容，只需检查前后一致，done 设 true，say 请用户检查左边预览、可手改或点「确定，写入设定」，options 给 []。"]
        else:
            lines += [
                "【用户要求：剩下的按默认补齐并结束】不要再提问；把下面还没写的小节都按已知信息写具体（不要留占位/空话），一次写进本轮 edits（含需要时的 life 字段），done 设 true，options 给 []。",
            ]
            for part, missing in pending:
                lines.append(f"· {part['title']}（只写：{'、'.join(missing)}）")
                for sec in missing:
                    lines.append(f"- 「{sec}」：{_fmt_of(part, sec)}")
                if part.get("extra"):
                    lines.append("  （顺手一起做：" + str(part["extra"]).replace("{call}", call) + "）")
        return _PERSONA_INTERVIEW_SYS_BODY + "\n".join(lines)

    if not pending:
        lines += [
            "【本轮任务】所有小节都已写完：只做最后检查。如果用户没有提新修改，done 设 true，say 请用户检查左边预览、可手改或点「确定，写入设定」，options 给 []；如果用户提了修改，就按用户意见定点改对应小节，不要重写其它小节。",
        ]
        return _PERSONA_INTERVIEW_SYS_BODY + "\n".join(lines)

    part, missing = pending[0]
    lines += [
        f"【本轮只写这一块：{part['title']}】",
        f"本轮 edits 只写这些小节：{' / '.join(missing)}（用户如果明确要求改其它已写小节，可以额外改被点名的那一节）。",
        "【本轮小节格式】",
    ]
    for sec in missing:
        lines.append(f"- 「{sec}」：{_fmt_of(part, sec)}")
    if part.get("extra"):
        lines.append("【顺手一起做】" + str(part["extra"]).replace("{call}", call))
    later = [p for p, _m in pending[1:]]
    if later:
        q = str(later[0].get("question") or "").replace("{call}", call)
        lines.append(f"【写完后的下一问】{q}（只问这一句，不要一次问两个；用户之前已经答过就顺势确认，不要重复追问）")
    else:
        lines.append("【写完后的收尾】写完这一块后不要提问：done 设 true，say 请用户检查左边预览、可手改或点「确定，写入设定」，options 给 []。")
    return _PERSONA_INTERVIEW_SYS_BODY + "\n".join(lines)


_PERSONA_INTERVIEW_SYS_BODY = """
这次你要和用户「一问一答」地把角色设定聊出来，边聊边写进左边预览。
系统每轮只给你当前要写的一小块（见下方【本轮只写这一块】）；你只负责把这一块写具体、写完整，再问下一块的问题。

【输出】只输出一个 JSON 对象，不要 markdown 代码块，不要解释：
{"say":"给用户的话：先用一句说你这轮写了哪几小节（+半句提醒哪些细节是你顺手补的），再问下一个必要问题（只问一个问题，自然口语，整段 60-130 字）",
 "edits":[{"section":"本轮小节名","content":"写进预览的这一节内容（不含 ## 标题行；多行用 \\n，列表项以「- 」开头）"}],
 "life":{"radius":"TA 常去的地方/生活圈（顿号分隔）","scenes":"- 日常场景例，每行一条","objects":"常出现的物件（顿号分隔）","people":"可提及的人与宠物（顿号分隔，带关系）"},
 "options":[{"text":"给用户的快捷回答选项","hint":"可选小提示"},{"text":"按默认来，你定","default":true}],
 "done":false}

【规则】
- 只写本轮指定的小节；用户明确要求修改某个已写小节时，可以定点改那个被点名的小节，其它小节一个字都不要动。
- 本轮指定的小节必须全部写进 edits（不能只写其中一两个）；每节至少写 2-4 条具体内容（基础信息的逐行资料、口吻示例的原话除外）。
- 修改已有小节时，content 必须写这一节改后的完整内容（保留原有内容再增改），不能只写新增的半句。
- 写成像真实在过日子的人：要有具体动作、地点、习惯、反应和前后一致的细节，不要只丢形容词。
- 严禁兜底占位/回避式空话，例如「还没细写」「慢慢聊出来」「没什么特别的讲究」「按自己的节奏过日子」「偶尔转移话题」「认识一段时间了」「还不算多」「看情况」「普通平常」等；用户没给的细节按已知人设合理编具体，并在 say 里顺带提醒哪些是顺手补的。
- 用户回答里顺带提到的信息直接收下；其细分方向（工作具体类型、哪片街区、爱好从什么时候开始等）直接编，不要追问，只问下一个必要问题。
- 必须结合已知信息：用户信息（名字/性别/简介/所在地/背景）、已选世界观（世界形态/地理关系/称呼）、当前预览里已经写好的小节；保持全篇一致、不矛盾。
- 世界形态硬约束（上方）优先级最高：关系、住处和见面方式按上方已定的世界形态/地理关系写；用户填了真实城市时，TA 的住处必须落在该城市或对应的邻近/较远城市，不编造具体行政区名。
- 必要信息单独问，小细节直接编：一个问题只对应一个核心方向，得到回答后就把本轮这一块写全，不要逐项让用户填空。
- 每个问题都必须在 options 给 2-4 个快捷选项，并包含一个默认选项（"default": true，文字如「按默认来，你定」）：用户点默认时你按用户信息/世界观/TA 已有设定补一个自然合理的设定，不能要求用户必须自己回答。
- 用户只要求「按默认 / 剩下的按默认」但当前只注入了这一块的格式时，只把本轮这块按默认写具体，然后按【写完后的下一问】继续；不要跳块乱写没给格式的小节。
- done 只有在系统显示所有小节都已写完、或【写完后的收尾】明确让你收尾时才可设 true；还有待写小节时一律 false，继续问下一块。
"""


# 旧名字保留给外部引用/测试：拿到的是不含分块格式的公共提示部分。
_PERSONA_INTERVIEW_SYS_BASE = _PERSONA_INTERVIEW_SYS_BODY


def _persona_interview_msg(base_text, answer, finish, default_pick, context):
    cur = (base_text or "").strip() or "（还没写任何内容）"
    filled, pending = _persona_interview_progress(base_text)
    filled_txt = "、".join(s for s in _PERSONA_SECTIONS if s in filled) or "（还没有）"
    pending_names = []
    for _part, missing in pending:
        for s in missing:
            if s not in pending_names:
                pending_names.append(s)
    pending_txt = "、".join(pending_names) or "（无）"
    progress_line = f"【当前进度】已写：{filled_txt}；待写：{pending_txt}"
    if finish:
        ans_line = ("【用户操作】用户点了「剩下的按默认补齐并结束」：不要再问问题；请按已知信息、用户偏好与合理默认，"
                    "把预览里还没写的小节按本轮给出的格式补齐写进 edits（含 life 字段），done 设 true，options 给 []。")
    else:
        tag = "（用户点了默认选项，请按当前上下文给出自然具体的默认设定）" if default_pick else ""
        ans_line = "【用户这一句回答】" + tag + (answer or "（没写具体内容）")
    return (
        "【当前预览（左边预览全文，含之前聊出来的内容与用户手改；已写过的小节视为已定，不要重写）】\n"
        + cur[:4200]
        + "\n\n" + progress_line
        + "\n" + (context or "")
        + "\n" + ans_line
        + "\n\n（只输出 JSON：say / edits / life / options / done；只写系统【本轮只写这一块】指定的小节，没提到的小节一个字都不要动。）"
    )


def _persona_preview_fix_header(text, fallback_name=""):
    """确保预览开头有 '# 名字·设定' 标题（与稳定版 设定.md 一致）；名字变了同步标题；
    并把「- 名字：」行规范成纯名字（+ 固定格式昵称），避免括号说明被当成名字。"""
    t = (text or "").replace("\r\n", "\n").strip()
    if not t:
        return t
    parsed = parse_persona_preview_draft(t)
    nm = str(parsed.get("name") or "").strip() or str(fallback_name or "").strip() or "小满"
    sn = str(parsed.get("short_name") or "").strip() or nm
    canon_name_line = (f"- 名字：{nm}（平时也叫「{sn}」）。" if sn and sn != nm else f"- 名字：{nm}。")
    lines = t.split("\n")
    for i, ln in enumerate(lines):
        if ln.strip().startswith("- 名字："):
            lines[i] = canon_name_line
            break
    # 基础信息的逐行资料统一以「。」收尾（AI 有时写「- 性别：女」漏句号）
    _in_base = False
    for i, ln in enumerate(lines):
        _s = ln.strip()
        if _s.startswith("## "):
            _in_base = (_s == "## 基础信息")
            continue
        if _in_base and _s.startswith("- "):
            _cur = ln.rstrip()
            if _cur and not _cur.endswith(("。", "！", "？", ".", "!", "?")):
                lines[i] = _cur + "。"
    if lines and lines[0].startswith("# "):
        lines[0] = "# " + nm + "·设定"
        # 旧预览里的「这是某人的人格设定」引言不入库（稳定版 设定.md 没有这行）
        lines = [ln for i, ln in enumerate(lines) if not (0 < i < 6 and ln.lstrip().startswith("> 这是"))]
        return "\n".join(lines).strip()
    return f"# {nm}·设定\n\n" + "\n".join(lines).strip()


def _persona_sec_names(text):
    try:
        _, secs = _md_sections_parse(text)
    except Exception:
        return []
    return [x["name"] for x in secs]


def guide_persona(mode="answer", answer="", previous=None, edited_preview="", history=None,
                  user_name="", user_pronoun="他", user_gender="", user_profile_line="",
                  user_place="", user_background="", world_mode="two", world_geo="",
                  world_near="", world_far="", finish=False, default_pick=False, name="",
                  provider="deepseek", api_key=""):
    """④ 角色设定 · 一问一答引导（边聊边写）。"""
    world_mode = _norm_world_mode(world_mode)
    world_geo = _norm_world_geo(world_geo, world_mode) if world_mode == "one" else ""
    _place_real = bool(_clean_user_place(user_place))
    _u = fill_user_defaults({
        "user_name": user_name, "user_pronoun": user_pronoun, "user_profile_line": user_profile_line,
        "user_place": user_place or (WORLD_GEOS[world_geo]["far"] if world_mode == "one" else ""),
        "user_background": user_background, "user_gender": user_gender, "world_mode": world_mode,
        "world_geo": world_geo, "world_far": world_far,
    })
    uname = _u["user_name"]
    base_empty = {"ok": True, "say": "", "options": [], "done": False, "draft": previous or None,
                  "preview": str(edited_preview or "").strip(), "diff": [], "diff_stats": {"add": 0, "del": 0},
                  "changed": [], "assistant_content": "", "fallback": False, "note": ""}

    if mode == "manual":
        # 跳过对话直接手写：本地给一份完整默认模板（不调用模型），用户改完可直接写入
        fb_m = _persona_fallback("", name, uname)
        d_m = _normalize_persona_draft(fb_m, fb_m)
        pv_m = _persona_preview_fix_header(preview_persona(d_m, uname), (name or "").strip())
        return {**base_empty, "draft": d_m, "preview": pv_m, "changed": [], "done": True, "say": ""}

    if mode == "open":
        hi = f"你好，{str(user_name or '').strip()}！" if str(user_name or "").strip() else "你好！"
        say = (hi + "我来陪你一问一答，把 TA 的设定慢慢聊出来——你每答一句，我就把这一块写进左边预览；"
               "不想细想的话，每个问题都可以直接点下面的默认选项。\n"
               "先问第一件：你理想中的 TA 大概是什么样的人？（性别、比你大还是小、整体性格气质）")
        return {**base_empty, "say": say, "options": [
            _opt("女生，比我小一点，温柔细心慢热型"),
            _opt("女生，同龄，外向自来熟很会聊"),
            _opt("男生，比我大一点，沉稳话少靠谱型"),
            _opt("按默认来，你定", True),
        ]}

    answer = str(answer or "").strip()
    raw_edit = str(edited_preview or "").replace("\r\n", "\n").strip()
    base_draft = dict(previous) if isinstance(previous, dict) and previous else {}
    if raw_edit:
        parsed = parse_persona_preview_draft(raw_edit)
        if any(str(v or "").strip() for v in parsed.values()):
            base_draft.update({k: v for k, v in parsed.items() if str(v or "").strip()})
    base_text = raw_edit
    fb = _persona_fallback("", name, uname)
    fb.update({k: v for k, v in base_draft.items() if str(v or "").strip()})
    _u_ctx = _persona_user_context(uname, user_pronoun, _u.get("user_profile_line"),
                                   _u.get("user_place"), _u.get("user_background"), _u.get("user_gender"))
    if world_mode == "one":
        _u_ctx += ("- 所在地说明：" + (f"用户填的真实城市「{_u.get('user_place')}」" if _place_real
                                    else f"用户没填真实城市，这里用的是虚拟地名「{_u.get('user_place')}」") + "\n")
    _w_ctx = _persona_world_context(world_mode, world_geo, world_near, world_far,
                                    _u.get("user_place"), _place_real)
    sys_p = _GUIDE_GUARD + _persona_world_guide(world_mode, world_geo) + _persona_interview_sys_prompt(
        base_text, finish=finish, user_name=uname)
    user_msg = _persona_interview_msg(base_text, answer, finish, default_pick, _u_ctx + _w_ctx)
    _p_pack = (match_dialect_pack(answer) if answer else None) or match_dialect_pack(base_text)
    if _p_pack:
        user_msg += "\n\n" + dialect_pack_block(_p_pack, answer or base_text, for_persona=True)
    history = _clean_history(history)
    notes, say = [], ""
    model_done = False
    done, options = False, []
    options_raw = None
    new_preview = base_text
    edits = []
    life_in = {}
    changed = []
    try:
        raw = _http_chat(provider, api_key, _dialog_messages(sys_p, history, user_msg),
                         temperature=0.7, max_tokens=2600)
        obj = _parse_json_obj(raw)
        say = _extract_say(obj, "写进左边预览了，你看看对不对。")
        edits = obj.get("edits") if isinstance(obj.get("edits"), list) else (
            obj.get("changes") if isinstance(obj.get("changes"), list) else [])
        life_in = obj.get("life") if isinstance(obj.get("life"), dict) else {}
        new_preview, changed, applied = apply_persona_md_edits(base_text, edits)
        new_preview = _persona_preview_fix_header(new_preview, (name or "").strip() or uname)
        model_done = bool(obj.get("done"))
        done = model_done
        options_raw = obj.get("options")
    except Exception as e:
        notes.append(f"AI 这次没生成成（{e}）。")
        if finish or not base_text:
            fb_full = _normalize_persona_draft(fb, fb)
            new_preview = _persona_preview_fix_header(preview_persona(fb_full, uname), (name or "").strip())
            done = True
            options = []
            say = "接口这会儿没连上，我先按你的回答和默认模板把整份设定垫好了；你可以直接改左边，或稍后再试。"
            life_in = {k: fb_full.get(k) for k in ("life_radius", "life_scenes", "life_objects", "life_people")}
        else:
            new_preview = base_text
            done = False
            options = _norm_options(None)
            say = "接口这会儿没连上，左边先保持原样；稍后再答一次，或者直接手动改预览。"
        changed = []

    # —— 合并草稿（预览反解 + 上一版 + AI 给的 life 字段）——
    merged = dict(fb)
    parsed_new = parse_persona_preview_draft(new_preview) if new_preview else {}
    merged.update({k: v for k, v in parsed_new.items() if str(v or "").strip()})
    if isinstance(life_in, dict):
        for lk, fk in (("radius", "life_radius"), ("scenes", "life_scenes"),
                       ("objects", "life_objects"), ("people", "life_people"),
                       ("life_radius", "life_radius"), ("life_scenes", "life_scenes"),
                       ("life_objects", "life_objects"), ("life_people", "life_people")):
            v = str(life_in.get(lk) or "").strip()
            if v:
                merged[fk] = v
    draft = _normalize_persona_draft(merged, fb)

    filled_secs = [n for n in _persona_sec_names(new_preview) if n in _PERSONA_SECTIONS]
    _filled_progress, _pending_parts = _persona_interview_progress(new_preview)
    _all_done = not _pending_parts
    if not notes:
        if finish or _all_done:
            if not _all_done:
                full_md = _persona_preview_fix_header(
                    _complete_persona_md(new_preview, _persona_flat(draft, uname), draft.get("name") or name),
                    (name or "").strip())
                if full_md.strip() != (new_preview or "").strip():
                    missing = [n for n in _PERSONA_SECTIONS if n not in filled_secs]
                    changed = list(dict.fromkeys(list(changed) + missing))
                    new_preview = full_md
                    # 补齐后草稿再合并一次（补齐内容可能来自 fallback 默认，不覆盖已解析字段）
                    parsed_new2 = parse_persona_preview_draft(new_preview)
                    merged.update({k: v for k, v in parsed_new2.items() if str(v or "").strip()})
                    draft = _normalize_persona_draft(merged, fb)
            done, options = True, []
            if finish and "补齐" not in say:
                say = (say + " 剩下的小节我按默认补齐了，你检查下左边预览，满意就点「确定，写入设定」。").strip()
            elif (not finish) and (not model_done or not say.strip()):
                if "确定" not in say:
                    say = (say + " 所有小节都写完了，检查下左边预览，满意就点「确定，写入设定」。").strip()
        else:
            done = False
            options = _norm_options(options_raw, done=False)
            if model_done and "没补完" not in say:
                say = (say + " 还有小节没补完，继续答一句或点「按默认来，你定」，我接着写。").strip()
    else:
        done = bool(done and (_all_done or finish))
        options = [] if (done or finish) else _norm_options(None)

    new_preview = (new_preview or "").strip()
    if new_preview == base_text.strip():
        changed = []
    diff_ops, diff_stats = line_diff(base_text, new_preview)
    if diff_stats["add"] == 0 and diff_stats["del"] == 0:
        diff_ops = []
    assistant_content = json.dumps({"say": say, "filled": changed, "done": done}, ensure_ascii=False)
    _filled_final, _pending_final = _persona_interview_progress(new_preview)
    _filled_names = [n for n in _PERSONA_SECTIONS if n in _filled_final]
    _pending_names = [sec for _part, _missing in _pending_final for sec in _missing]
    return {"ok": True, "say": say, "options": options, "done": done,
            "draft": draft, "preview": new_preview,
            "diff": diff_ops, "diff_stats": diff_stats, "changed": changed,
            "filled_sections": _filled_names, "pending_sections": _pending_names,
            "complete": not _pending_final,
            "assistant_content": assistant_content,
            "fallback": bool(notes), "note": " ".join(notes)}


# ---------------- ③ 世界观 · 一问一答 ----------------

def _world_interview_sys(wm, wgeo, user_place=""):
    if wm == "one":
        g = _norm_world_geo(wgeo, "one")
        info = WORLD_GEOS[g]
        mode_txt = (f"【世界形态·同一个世界（已选）】地理关系：{info['label']}（{info['hint']}）。"
                    "TA 和用户住在同一个世界，可以同城或异地，各自过日子；不在一块儿用手机联系，想见就过来见。"
                    "near/far 必须是普通地名/片区名/城市名（不要用「这边/那边/你那边」这类泛称）。")
        place_txt = "\n" + _world_geo_block(wgeo, "one") + _world_place_block(user_place, wgeo)
        return _GUIDE_GUARD + "\n" + mode_txt + place_txt + """
这次你要和用户一问一答把「世界观」定下来，边聊边写进左边预览：每轮用户回答后，你只把这一轮定的字段写进预览，再问下一个还没定的必要项。
【输出】只输出一个 JSON 对象，不要 markdown 代码块，不要解释：
{"say":"给用户的话：先说这一轮写了什么（+半句提醒哪些是你顺手补的），再问下一个必要问题（只问一个问题，自然口语，50-110 字）",
 "changes":{"near":"TA 住的…","far":"你住的…","summary":"2-3 句氛围说明"},
 "options":[{"text":"快捷回答","hint":"可选"},{"text":"按默认来，你定","default":true}],
 "done":false}
【字段】near（TA 住的，1-8 字）、far（用户住的，1-8 字）、summary（2-3 句：两人各自住在什么样的地方、隔多远/见一面怎么走、平时怎么联系）
【核心原则：必要信息单独问，小细节直接编】
- 世界观里只有「地点锚点」是必要信息：用户住哪儿、TA 住哪边（同城/异地按上方【地理关系】和【用户所在地】）。
- 氛围、生活感、日常怎么联系、summary 的其余内容都不要单独问，直接按已选地理关系合理编，并在 say 里顺口提醒一句（如「氛围和过日子的细节我先按…补了，不对你改」）。
- 「你住哪、TA 住哪」属于同一个地理落点，合在一句里问一次就够；不要拆成连环追问区、街道、具体住址。
【提问路线（一次只问一个必要点；已定的不要重复问）】
- 1) 先问地理落点（一句）：按上方【用户所在地】——② 已填真实城市就锚定它（如「你在成都哪个区？TA 住成都哪边？」；用户只答城市名就用「城市+城东/城西」等泛称，禁止编造行政区名）；② 留空就问「你们住哪座城市/哪片？」，回答后写 near/far；
- 2) near/far 一定，直接把 summary 按地理关系编完整（氛围/日常/见面距离都你补），本轮或下一轮 done=true，不要再追问氛围。
【规则】
- changes 只放这一轮确定的字段；还没问到的必要项不要编造；summary 属于可顺手补的细节，可在名字齐了后直接写。
- 所有值遵守上面的地理关系/用户所在地规则（真实城市锚定、不编行政区名、未填用虚拟地名）。
- 每个提问必须在 options 给 2-4 个快捷选项，并包含一个默认选项（"default": true，文字如「按默认来，你定」）；用户点默认时按地理关系/用户所在地给自然默认值。
- 用户也可能直接提修改（如「把住处改成…」「换个地名」）：按意见定点改对应字段，再继续问还没定的必要项或请用户确认。
- 当必要项都定了（near/far+summary）时 done 设 true，say 请用户检查左边预览、可手改或点「确定，写入设定」，options 给 []。
- 用户要求「按默认补齐」时：把还没定的项一次性按地理关系/用户所在地补合理默认，done=true，options=[]。
"""
    mode_txt = ("【世界形态·两个世界 + 一扇门（已选）】TA 住在其中一个世界（TA 那边），用户住在另一个世界（你那边）；"
                "两个世界各有各的日子，平时只能隔着两边发消息；那扇门只有用户能开，跨过去就到 TA 那边。")
    return _GUIDE_GUARD + "\n" + mode_txt + """
这次你要和用户一问一答把「世界观」定下来，边聊边写进左边预览：每轮用户回答后，你只把这一轮定的字段写进预览，再问下一个还没定的必要项。
【输出】只输出一个 JSON 对象，不要 markdown 代码块，不要解释：
{"say":"给用户的话：先说这一轮写了什么（+半句提醒哪些是你顺手补的），再问下一个必要问题（只问一个问题，自然口语，50-110 字）",
 "changes":{"near":"TA 住的…","far":"你住的…","gate":"门叫什么","summary":"2-3 句氛围说明"},
 "options":[{"text":"快捷回答","hint":"可选"},{"text":"按默认来，你定","default":true}],
 "done":false}
【字段】near（TA 住的，1-8 字）、far（用户住的，1-8 字）、gate（连接两边的门，1-8 字）、summary（2-3 句：两边各什么氛围、平时怎么联系/见面、门有什么讲究）
【核心原则：必要信息单独问，小细节直接编】
- 世界观里只有「地点锚点」是必要信息：TA 那边叫什么、你这边叫什么、门叫什么。
- 氛围、生活感、日常怎么联系、门有什么讲究、summary 的其余内容都不要单独问，直接按已选形态合理编，并在 say 里顺口提醒一句（如「氛围和过日子的细节我先按…补了，不对你改」）。
【提问路线（一次只问一个必要点；已定的不要重复问）】
- 1) 先问 near：TA 住的那个世界叫什么？→ changes 写 near
- 2) 再问 far：你住的这边叫什么？→ changes 写 far
- 3) 再问 gate：那扇门叫什么？→ changes 写 gate；三个名字定完，summary 直接按设定编完整，done=true。
【规则】
- changes 只放这一轮确定的字段；还没问到的必要项不要编造；summary 属于可顺手补的细节，可在名字齐了后直接写。
- 所有值遵守上面的世界形态规则。
- 每个提问必须在 options 给 2-4 个快捷选项，并包含一个默认选项（"default": true，文字如「按默认来，你定」）；用户点默认时按已选形态给自然默认值。
- 用户也可能直接提修改（如「门改叫星门」「你那边叫雾城」）：按意见定点改对应字段，再继续问还没定的必要项或请用户确认。
- 当必要项都定了（near/far/gate+summary）时 done 设 true，say 请用户检查左边预览、可手改或点「确定，写入设定」，options 给 []。
- 用户要求「按默认补齐」时：把还没定的项一次性按已选形态补合理默认，done=true，options=[]。
"""


def _preview_world_interview(d, filled):
    """世界观面试版预览：还没定的字段显示（待定），已定的显示真值。"""
    d = d or {}
    filled = set(filled or [])
    wm = _norm_world_mode(d.get("mode") or "two")
    def val(k):
        v = str(d.get(k) or "").strip()
        return v if (k in filled and v) else _PENDING_WORLD
    if wm == "one":
        info = _geo_info(d.get("geo"), "one")
        return (
            "世界观 · 同一个世界\n\n"
            f"· TA 住的地方：{val('near')}\n"
            f"· 你住的地方：{val('far')}\n"
            f"· 地理关系：{info['label']}（{info['hint']}）\n"
            f"· 日常：各自过日子，不在一块儿用小手机联系；见面时人就在跟前\n\n"
            f"说明：{val('summary')}"
        ).strip()
    return (
        "世界观 · 两个世界 + 一扇门\n\n"
        f"· TA 住的世界：{val('near')}\n"
        f"· 你住的世界：{val('far')}\n"
        f"· 两边的门：{val('gate')}（只有你能开，你跨过去就到 TA 那边）\n\n"
        f"说明：{val('summary')}"
    ).strip()


def _world_interview_msg(display_text, answer, finish, default_pick, filled, required, wm, wgeo):
    need = [k for k in ("near", "far", "gate", "summary") if k in required and k not in filled]
    labels = {"near": "TA 住的世界/地方", "far": "你住的世界/地方", "gate": "两边的门", "summary": "说明（氛围/联系方式）"}
    done_txt = "、".join(labels[k] for k in required if k in filled) or "（还没有）"
    need_txt = "、".join(labels[k] for k in need) or "（全部已定，可以做收尾确认）"
    if finish:
        ans_line = ("【用户操作】用户点了「剩下的按默认补齐并结束」：不要再提问；缺的项按世界形态/地理关系用合理默认补全写进 changes，"
                    "done 设 true，options 给 []。")
    else:
        tag = "（用户点了默认选项，请按当前上下文给出自然默认）" if default_pick else ""
        ans_line = "【用户这一句回答】" + tag + (answer or "（没写具体内容）")
    return (
        "【当前世界观预览（左边预览全文；显示（待定）的就是还没定的项）】\n" + (display_text or "（还没写任何内容）")[:2000]
        + f"\n\n【已定】{done_txt}\n【还没定】{need_txt}"
        + "\n" + ans_line
        + "\n\n（只输出 JSON：say / changes / options / done；changes 只放这一轮确定或修改的字段。）"
    )


def _world_fill_required(nd, blank_fb, required):
    """把 required 里缺失/占位的字段用默认值补齐；返回补了哪些字段。"""
    filled_now = []
    for k in required:
        cur = str(nd.get(k) or "").strip()
        if (not cur) or cur in (_PENDING_WORLD, "待定", "（待定）"):
            v = str(blank_fb.get(k) or "").strip()
            nd[k] = v
            filled_now.append(k)
    return filled_now


def guide_world(mode="answer", answer="", previous=None, edited_preview="", history=None,
                world_mode="two", geo="same_city", world_geo="", world_near="", world_far="",
                user_name="", user_pronoun="他", user_gender="", user_profile_line="",
                user_place="", user_background="", finish=False, default_pick=False,
                provider="deepseek", api_key=""):
    """③ 世界观 · 一问一答引导（边聊边写）。"""
    wm = _norm_world_mode(world_mode)
    wgeo = _norm_world_geo(geo or world_geo, wm) if wm == "one" else ""
    required = ({"near", "far", "summary"} if wm == "one" else {"near", "far", "gate", "summary"})
    labels = {"near": ("TA 住的地方" if wm == "one" else "TA 住的世界"),
              "far": ("你住的地方" if wm == "one" else "你住的世界"),
              "gate": "两边的门", "summary": "说明"}
    blank_fb = _world_fallback("", wm, wgeo, user_place)
    empty = {"ok": True, "say": "", "options": [], "done": False, "draft": previous or None,
             "preview": str(edited_preview or "").strip(), "diff": [], "diff_stats": {"add": 0, "del": 0},
             "changed": [], "assistant_content": "", "fallback": False, "note": ""}

    if mode == "manual":
        # 跳过对话直接手写：本地给一份完整默认世界观（不调用模型），用户改完可直接写入
        d_m = _normalize_world_draft(blank_fb, blank_fb, wm)
        if wm == "one":
            d_m["geo"] = wgeo
        d_m["_filled"] = sorted(required)
        pv_m = _preview_world_interview(d_m, required)
        return {**empty, "draft": d_m, "preview": pv_m, "changed": [], "done": False, "say": ""}

    if mode == "open":
        hi = (f"{str(user_name or '').strip()}，" if str(user_name or "").strip() else "")
        if wm == "one":
            info = _geo_info(wgeo, "one")
            p = _clean_user_place(user_place)
            dn, df, _ = _anchored_geo_defaults(wgeo, p)
            if p:
                city_ask = {
                    "same_city": f"你在{p}哪个区或哪片？TA 住{p}哪边或哪个区？知道就一起说，不确定我先按 TA 住{dn}、你住{df}写。",
                    "close": f"你们都在{p}的话，住得近吗——同小区还是隔几条街？具体片区知道就一起说，不确定我先按 TA 住{dn}、你住{df}写。",
                    "nearby": f"你在{p}，那 TA 住在哪座城市？（离{p}坐车或高铁一两个小时能到的）不确定我先按默认写。",
                    "far": f"你在{p}，那 TA 住在哪座城市？（离{p}比较远、高铁或飞机好几个小时）不确定我先按默认写。",
                }[wgeo]
                say = (f"{hi}世界形态选好了：同一个世界（{info['label']}），你在{p}。接下来只问必要的：{city_ask}\n"
                       "你答一句，我就把地名和其余细节（氛围、平时怎么联系）一起写进左边预览；不想细想也可以点默认选项。")
                if wgeo in ("same_city", "close"):
                    opts = [_opt(f"TA 住{dn}，我住{df}，按这个默认来", True),
                            _opt(f"都在{p}，具体片区你按默认补")]
                else:
                    opts = [_opt(f"TA 住{dn}，我住{df}，按这个默认来", True),
                            _opt("按默认来，你定")]
            else:
                say = (f"{hi}世界形态选好了：同一个世界（{info['label']}）。接下来只问必要的：你们住在哪座城市/哪片？"
                       "你住哪边、TA 住哪边？\n"
                       "你答一句，我就把地名和其余细节（氛围、平时怎么联系）一起写进左边预览；不想细想可以直接点默认（用虚拟地名）。")
                opts = [_opt(f"用虚拟地名：TA 住{info['near']}，我住{info['far']}", True),
                        _opt("TA 住老城区，我住新区，各有各的日子")]
        else:
            say = (f"{hi}世界形态选好了：两个世界 + 一扇门。接下来只问必要的三个名字，氛围和过日子的细节我直接补；"
                   "你每答一句，我就写进左边预览，不想细想也可以点默认选项。\n"
                   "先问：TA 住的那个世界，你想叫什么？")
            opts = [_opt("叫「这边」，一个安静、节奏很慢的小城"),
                    _opt("叫「云港」，靠海、常年有雾的小城"),
                    _opt("按默认来，你定", True)]
        return {**empty, "say": say, "options": opts}

    answer = str(answer or "").strip()
    raw_edit = str(edited_preview or "").replace("\r\n", "\n").strip()
    base_draft = dict(blank_fb)
    filled = set()
    if isinstance(previous, dict) and previous:
        base_draft.update({k: v for k, v in previous.items() if k != "_filled"})
        filled = set(previous.get("_filled") or [])
    base_draft["mode"] = wm
    if wm == "one":
        base_draft["geo"] = wgeo
    else:
        base_draft["gate"] = str(base_draft.get("gate") or blank_fb.get("gate") or "门")
    filled = {k for k in filled if k in required}
    changed = []

    # 用户在预览里手改过？与上一版显示对比，捡出改动的字段
    prev_display = _preview_world_interview(base_draft, filled) if filled else ""
    if raw_edit and raw_edit.strip() != prev_display.strip():
        parsed_e = parse_world_preview(raw_edit)
        exp_e = parse_world_preview(prev_display) if prev_display else {}
        for k in ("near", "far", "gate", "summary"):
            v = str(parsed_e.get(k) or "").strip()
            if (not v) or v in (_PENDING_WORLD, "待定", "（待定）"):
                continue
            if k == "gate" and wm == "one":
                continue
            if v != str(exp_e.get(k) or "").strip():
                if k in ("near", "far", "gate"):
                    v = v[:8]
                base_draft[k] = v
                filled.add(k)
                if labels[k] not in changed:
                    changed.append(labels[k])
        if wm == "one" and parsed_e.get("geo") and parsed_e.get("geo") != wgeo:
            wgeo = _norm_world_geo(parsed_e.get("geo"), "one")
            base_draft["geo"] = wgeo
    display_text = raw_edit if raw_edit else (_preview_world_interview(base_draft, filled) if filled else "")

    history = _clean_history(history)
    sys_p = _world_interview_sys(wm, wgeo, user_place)
    user_msg = _world_interview_msg(display_text, answer, finish, default_pick, filled, required, wm, wgeo)
    notes, say = [], ""
    done, options = False, []
    changes = {}
    try:
        raw = _http_chat(provider, api_key, _dialog_messages(sys_p, history, user_msg),
                         temperature=0.7, max_tokens=800)
        obj = _parse_json_obj(raw)
        say = _extract_say(obj, "写进左边预览了，你看看对不对。")
        if isinstance(obj.get("changes"), dict):
            changes = obj["changes"]
        else:
            changes = {k: obj[k] for k in ("near", "far", "gate", "summary") if k in obj}
        done = bool(obj.get("done"))
        options = obj.get("options")
    except Exception as e:
        notes.append(f"AI 这次没生成成（{e}）。")
        obj = {}

    # 应用 AI 这一轮写的字段（只认这一轮 changes）
    for k in ("near", "far", "gate", "summary"):
        if k not in changes:
            continue
        v = str(changes.get(k) if changes.get(k) is not None else "").strip()
        if k in ("near", "far", "gate"):
            v = v[:8]
            if (not v) or v in (_PENDING_WORLD, "待定", "（待定）"):
                continue
        if k == "gate" and wm == "one":
            continue
        was_filled = k in filled
        old_v = str(base_draft.get(k) or "").strip()
        if v != old_v or not was_filled:
            if k in required and (not was_filled or v != old_v) and labels[k] not in changed:
                changed.append(labels[k])
        base_draft[k] = v
        if k in required and v:
            filled.add(k)

    new_preview = display_text
    if notes:
        if finish or not filled:
            nd = dict(base_draft)
            _world_fill_required(nd, blank_fb, required)
            filled = set(required)
            draft = _normalize_world_draft(nd, blank_fb, wm)
            if wm == "one":
                draft["geo"] = wgeo
            draft["_filled"] = sorted(filled)
            if not changed:
                changed = [labels[k] for k in ("near", "far", "gate", "summary") if k in required]
            new_preview = preview_world(draft)
            done, options = True, []
            say = "接口这会儿没连上，我先按默认把世界观补齐了；左边可以直接改字，或者稍后再试。"
        else:
            draft = _normalize_world_draft(base_draft, blank_fb, wm)
            if wm == "one":
                draft["geo"] = wgeo
            draft["_filled"] = sorted(filled)
            new_preview = display_text or _preview_world_interview(draft, filled)
            done = False
            options = _norm_options(None)
            say = "接口这会儿没连上，上一版先留着；稍后再答一次。"
    else:
        complete = bool(finish) or required.issubset(filled)
        if complete:
            nd = dict(base_draft)
            filled_now = _world_fill_required(nd, blank_fb, required)
            for k in filled_now:
                if labels[k] not in changed:
                    changed.append(labels[k])
            filled = set(required)
            draft = _normalize_world_draft(nd, blank_fb, wm)
            if wm == "one":
                draft["geo"] = wgeo
            draft["_filled"] = sorted(filled)
            new_preview = preview_world(draft)
            done, options = True, []
            if finish and "补齐" not in say:
                say = (say + " 剩下的我按默认补齐了，你检查下左边预览，满意就点「确定，写入设定」。").strip()
        else:
            draft = _normalize_world_draft(base_draft, blank_fb, wm)
            if wm == "one":
                draft["geo"] = wgeo
            draft["_filled"] = sorted(filled)
            new_preview = _preview_world_interview(draft, filled)
            done = False
            options = _norm_options(options, done=False)

    old_for_diff = display_text
    new_preview = (new_preview or "").strip()
    if new_preview == old_for_diff.strip():
        changed = []
    diff_ops, diff_stats = line_diff(old_for_diff, new_preview)
    if diff_stats["add"] == 0 and diff_stats["del"] == 0:
        diff_ops = []
    assistant_content = json.dumps({"say": say, "filled": changed, "done": done}, ensure_ascii=False)
    return {"ok": True, "say": say, "options": options, "done": done,
            "draft": draft, "preview": new_preview,
            "diff": diff_ops, "diff_stats": diff_stats, "changed": changed,
            "assistant_content": assistant_content,
            "fallback": bool(notes), "note": " ".join(notes)}


# ---------------- ⑥ 生活词表 · 一问一答 ----------------

_LEX_INTERVIEW_SYS = _GUIDE_GUARD + """
这次你要和用户一问一答把「生活锚词」定下来：3-5 个 TA 日常里一说就必指的专属主词（常去的地方、常做的事、身边的小物件/宠物/人），边聊边写进左边预览。
要求：每个词 2-6 个字，具体、有画面感；不要「吃饭」「睡觉」「上班」这种泛词；尽量从角色设定（职业、日常、喜欢、生活圈、身边的人与宠物）和用户偏好里长出来，彼此不重复。
【输出】只输出一个 JSON 对象，不要 markdown 代码块，不要解释：
{"say":"给用户的话（40-100 字）：说你写了/换了哪些词；如果还没到 3 个就接着问一个问题，够了就请用户检查/可换词/点确定写入",
 "changes":{"add":["新增的词"],"remove":["要删的词"],"dialect":{"方言词":"意思"},"why":"一句话说明为什么挑这些（可省略）"},
 "options":[{"text":"快捷回答","hint":"可选"},{"text":"按默认来，你定","default":true}],
 "done":false}
【规则】
- changes.add 只放新增的词，changes.remove 只放要删的词（必须和当前预览里的词一致）；没改就给空数组，不要重写整个 anchors。
- 方言词（可选、属于小细节，不要专门问）：先看角色设定的「方言小习惯」属于哪种地区/方言（如川渝话/粤语/东北话/湘语/吴语/闽南语/客家话/陕西关中/河南/山东/武汉/云贵等，以角色实际地区为准），并参考用户消息里的【方言包参考】（如果给了）：按那一种方言的真实用词，给 1-3 条对方可能说、TA 要听懂的方言词/称呼放进 changes.dialect（格式 {"词":"简短意思"}）；绝不要把别处的方言套过来（例如角色是广州人就不要写川渝的「嬢嬢/巴适/要得」，是东北人就不要写粤语词）。普通话/没方言就省略或给 {}。用户提到某个方言词/称呼也加进去。
- 第一轮：结合角色设定与用户这一句回答，挑 3-5 个词放进 changes.add（不要 remove），why 写一句挑的理由；如果这轮已经给出 3 个以上锚词，done 设 true，say 请用户看看、想换哪个直接说、满意点「确定，写入设定」，options 给 []；不足 3 个才继续问一个问题（options 含默认选项）。
- 用户后续说想加/换/去掉/不喜欢：只回对应的 add/remove 变化，不重写整份；如果用户只是提问或说挺好，add/remove 给空数组。
- 用户点默认（"default":true）或说「按默认来」：按角色设定与上下文给出合理词，缺的补到 3-5 个。
- 用户要求「剩下的按默认补齐」：一次性把词补到 3-5 个（add），done=true，options=[]。
- 每个还在提问的问题必须在 options 给 2-4 个快捷选项并包含默认选项（"default": true，文字如「按默认来，你定」）。
"""


def _lex_default_anchors(persona, answer=""):
    fb = _lex_fallback(answer, persona)
    words = list(fb.get("anchors") or [])
    if isinstance(persona, dict):
        for key in ("life_radius", "life_objects", "life_people", "likes"):
            raw = str(persona.get(key) or "")
            for w in re.split(r"[,，、;；\n]+", raw):
                w = w.strip(" -。.")
                if 1 < len(w) <= 8 and "没什么特别" not in w and w not in words:
                    words.append(w[:12])
                if len(words) >= 5:
                    break
            if len(words) >= 5:
                break
    for extra in ("常去的小店", "固定的小习惯", "随身的小物件"):
        if len(words) >= 3:
            break
        if extra not in words:
            words.append(extra)
    why = str(fb.get("why") or "").strip()
    return words[:5], why


_DIALECT_PACKS_CACHE = None


def load_dialect_packs():
    """读内置方言包（api_brain/rules/dialect_packs.json）；失败返回 []（不影响引导）。"""
    global _DIALECT_PACKS_CACHE
    if _DIALECT_PACKS_CACHE is not None:
        return _DIALECT_PACKS_CACHE
    packs = []
    try:
        data = json.loads(DIALECT_PACKS_FILE.read_text(encoding="utf-8"))
        raw = data.get("packs") if isinstance(data, dict) else data
        if isinstance(raw, list):
            packs = [x for x in raw if isinstance(x, dict) and x.get("id") and isinstance(x.get("words"), dict)]
    except Exception:
        packs = []
    _DIALECT_PACKS_CACHE = packs
    return packs


def match_dialect_pack(text):
    """从角色「方言小习惯 / 地区」文字里匹配最合适的方言包；匹配不到返回 None（不硬套别处方言）。"""
    t = str(text or "")
    if not t.strip():
        return None
    best, best_score = None, None
    for pack in load_dialect_packs():
        hits = [str(k).strip() for k in (pack.get("regions") or []) if str(k).strip() and str(k).strip() in t]
        if not hits:
            continue
        score = (len(hits), max(len(k) for k in hits), sum(len(k) for k in hits))
        if best_score is None or score > best_score:
            best, best_score = pack, score
    return best


def dialect_pack_block(pack, dialect_text="", for_persona=False):
    """把匹配到的方言包整理成引导 prompt 参考块（常用词 / 不凑味的词 / 说话要点）。"""
    if not isinstance(pack, dict):
        return ""
    words = pack.get("words") or {}
    w_txt = "；".join(f"{k}={v}" for k, v in list(words.items())[:8])
    avoid = "、".join(str(x) for x in (pack.get("avoid") or []) if str(x).strip())
    lines = [f"【方言包参考 · {pack.get('name') or pack.get('id')}（按角色地区/方言自动匹配）】"]
    if dialect_text:
        lines.append("- 角色方言依据：" + _short(dialect_text, 140))
    if for_persona:
        lines.append("- 写「方言小习惯」「说话方式」「口吻示例」时按这一方言来（母语/底色、听得懂、说得像、不硬演四块都按它的真实特征写）；"
                     "不要套用别的地区方言（角色不是川渝就别写嬢嬢/巴适/要得，不是东北就别刷老铁）。")
    if w_txt:
        lines.append(f"- 常用词（对方可能说、TA 要听懂的，可从中挑最自然的，也可按用户回答补充同地区其它词）：{w_txt}")
    if avoid:
        lines.append(f"- 不拿来凑味的词（网络梗/刻板词）：{avoid}")
    tips = str(pack.get("tips") or "").strip()
    if tips:
        lines.append("- 说话要点：" + tips)
    return "\n".join(lines)


def _persona_dialect_text(p, persona_text=""):
    """取角色的方言小习惯文本（草稿字段优先，其次从人格预览里反解）。"""
    d = str((p or {}).get("dialect") or "").strip()
    if not d and persona_text:
        try:
            d = str(parse_persona_preview_draft(persona_text).get("dialect") or "").strip()
        except Exception:
            d = ""
    return d


def _lex_default_dialect(persona):
    """收尾兜底：按角色「方言小习惯」匹配内置方言包，补 2-3 条方言词；
    没有方言 / 匹配不到地区就返回 {}（不乱套别处方言；其它地区由引导 AI 按方言包提示生成）。"""
    p = persona if isinstance(persona, dict) else {}
    d = str(p.get("dialect") or "").strip()
    if not d or "没有特别" in d:
        return {}
    pack = match_dialect_pack(d)
    if not pack:
        return {}
    out = {}
    for k, v in (pack.get("words") or {}).items():
        k, v = str(k or "").strip(), str(v or "").strip()
        if k and v and k not in out:
            out[k[:12]] = v[:80]
        if len(out) >= 3:
            break
    return out


def _persona_ctx_from_payload(persona, persona_preview):
    p = dict(persona) if isinstance(persona, dict) else {}
    txt = str(persona_preview or "").strip()
    if txt:
        parsed = parse_persona_preview_draft(txt)
        for k, v in parsed.items():
            if str(v or "").strip():
                p[k] = v
    return p


def _lex_interview_msg(display_text, answer, finish, default_pick, persona_text, user_ctx, dialect_block=""):
    if finish:
        ans_line = ("【用户操作】用户点了「剩下的按默认补齐并结束」：不要再提问；请把锚词一次性补齐到 3-5 个（用 changes.add），"
                    "并确认方言词 changes.dialect 已按角色方言补齐（没有方言就给 {}），done 设 true，options 给 []。")
    else:
        tag = "（用户点了默认选项，请按角色设定给出自然默认的词）" if default_pick else ""
        ans_line = "【用户这一句回答】" + tag + (answer or "（没写具体内容）")
    return (
        "【角色设定（刚定下的，供你挑词/保持一致）】\n" + (persona_text or "（没有角色设定）")[:2600]
        + ("\n\n" + dialect_block if dialect_block else "")
        + "\n\n" + (user_ctx or "")
        + "\n\n【当前生活锚词预览（左边预览全文，含用户手改）】\n" + ((display_text or "").strip() or "（还没写任何内容）")[:1200]
        + "\n" + ans_line
        + "\n\n（只输出 JSON：say / changes / options / done；changes 只放这一轮要增/删的词，方言词放 changes.dialect 且必须属于角色设定的那种方言。）"
    )


def guide_lexicon(mode="answer", answer="", previous=None, edited_preview="", history=None,
                  persona=None, persona_preview="", user_name="", user_pronoun="他",
                  user_gender="", user_profile_line="", finish=False, default_pick=False,
                  provider="deepseek", api_key=""):
    """⑥ 生活词表 · 一问一答引导（边聊边写）。"""
    p = _persona_ctx_from_payload(persona, persona_preview)
    pname = str(p.get("name") or "").strip()
    empty = {"ok": True, "say": "", "options": [], "done": False, "draft": previous or None,
             "preview": str(edited_preview or "").strip(), "diff": [], "diff_stats": {"add": 0, "del": 0},
             "changed": [], "assistant_content": "", "fallback": False, "note": ""}
    if mode == "manual":
        # 跳过对话直接手写：本地给一份按角色设定挑的默认词表（不调用模型），用户改完可直接写入
        anchors_m, _ = _lex_default_anchors(p, "")
        dialect_m = _lex_default_dialect(p)
        draft_m = {"anchors": list(anchors_m), "dialect": dialect_m, "why": "",
                   "full": _normalize_lex_full({}, p, anchors_m)}
        pv_m = preview_lexicon(draft_m, p)
        return {**empty, "draft": draft_m, "preview": pv_m, "changed": [], "done": False, "say": ""}

    if mode == "open":
        who = (pname or "TA")
        say = (f"最后一步，给 {who} 定几个只属于它的日常关键词——常去的地方、常做的事、身边的小物件或人。"
               f"定下来后，我会顺着这些词和前边的设定，把整份生活词表补齐（口语别名、生活树、状态判定、方言词等）。"
               f"我会从刚才定好的设定里挑，你也可以直接说想加的词。\n"
               f"先问：{who} 最有代表性的日常是什么？是常去的地方、小习惯，还是随身物件/身边的人？")
        opts = [_opt("直接从 TA 的设定里挑（推荐）", True),
                _opt("多挑几个 TA 常去的地方"),
                _opt("多挑几个 TA 的小习惯和随身物件")]
        return {**empty, "say": say, "options": opts}

    answer = str(answer or "").strip()
    raw_edit = str(edited_preview or "").replace("\r\n", "\n").strip()
    base_draft = dict(previous) if isinstance(previous, dict) and previous else {}
    if raw_edit:
        parsed_l = parse_lexicon_preview(raw_edit)
        if parsed_l.get("anchors"):
            base_draft["anchors"] = list(parsed_l["anchors"])
        if parsed_l.get("dialect"):
            base_draft["dialect"] = dict(parsed_l["dialect"])
        if parsed_l.get("why"):
            base_draft["why"] = parsed_l["why"]
        if _lex_full_has_content(parsed_l.get("full")):
            base_draft["full"] = parsed_l["full"]
    base_anchors = list(base_draft.get("anchors") or [])
    base_dialect = _normalize_lex_dialect(base_draft.get("dialect"))
    base_why = str(base_draft.get("why") or "")
    base_full = base_draft.get("full") if (isinstance(base_draft.get("full"), dict)
                                           and _lex_full_has_content(base_draft.get("full"))) else None
    display_text = raw_edit if raw_edit else (preview_lexicon({**base_draft, "dialect": base_dialect}, p).strip() if base_anchors else "")

    # 角色设定摘要文本（给 AI 当上下文）
    persona_text = str(persona_preview or "").strip() or (preview_persona(p, str(user_name or "")) if p else "")
    _u = fill_user_defaults({"user_name": user_name, "user_pronoun": user_pronoun,
                             "user_profile_line": user_profile_line, "user_gender": user_gender})
    user_ctx = (f"【用户信息】称呼：{_u.get('user_name')}；性别：{_u.get('user_gender')}；"
                f"简介：{_u.get('user_profile_line')}")

    _dia_text = _persona_dialect_text(p, persona_text)
    _dia_pack = match_dialect_pack(_dia_text)
    _dia_block = dialect_pack_block(_dia_pack, _dia_text) if _dia_pack else ""
    history = _clean_history(history)
    user_msg = _lex_interview_msg(display_text, answer, finish, default_pick, persona_text, user_ctx, _dia_block)
    notes, say = [], ""
    anchors = list(base_anchors)
    dialect = dict(base_dialect)
    why = base_why
    changed = []
    ai_done = False
    options_raw = None
    obj = {}
    try:
        raw = _http_chat(provider, api_key, _dialog_messages(_LEX_INTERVIEW_SYS, history, user_msg),
                         temperature=0.7, max_tokens=700)
        obj = _parse_json_obj(raw)
        say = _extract_say(obj, "写进左边预览了，你看看合不合适。")
        ai_done = bool(obj.get("done"))
        options_raw = obj.get("options")

        def _as_list(v):
            if isinstance(v, list):
                return [str(x or "").strip() for x in v if str(x or "").strip()]
            if isinstance(v, str):
                return [x.strip() for x in re.split(r"[,，、;；\n]+", v) if x.strip()]
            return []

        changes = obj.get("changes") if isinstance(obj.get("changes"), dict) else None
        if changes is not None:
            if isinstance(changes.get("dialect"), dict):
                mergedd = dict(dialect)
                for dk, dv in changes["dialect"].items():
                    dk, dv = str(dk or "").strip()[:12], str(dv or "").strip()[:80]
                    if dk and dv and mergedd.get(dk) != dv:
                        mergedd[dk] = dv
                        changed.append("方言词「" + dk + "」")
                dialect = _normalize_lex_dialect(mergedd)
            for w in _as_list(changes.get("remove") if "remove" in changes else changes.get("del")):
                hit = [x for x in anchors if x == w[:12]]
                if hit:
                    anchors = [x for x in anchors if x not in hit]
                    changed.append("删除「" + hit[0] + "」")
            for w in _as_list(changes.get("add") if "add" in changes else changes.get("insert")):
                w = w[:12]
                if w and w not in anchors:
                    if len(anchors) >= 8:
                        continue
                    anchors.append(w)
                    changed.append("新增「" + w + "」")
            if str(changes.get("why") or "").strip() and str(changes.get("why")).strip() != why:
                why = str(changes.get("why")).strip()
                changed.append("说明")
            if isinstance(changes.get("anchors"), list):
                old_set = list(base_anchors)
                new_set = _normalize_lex_draft({"anchors": changes["anchors"], "why": why}, {"anchors": old_set, "why": why})["anchors"]
                for w in old_set:
                    if w not in new_set:
                        changed.append("删除「" + w + "」")
                for w in new_set:
                    if w not in old_set:
                        changed.append("新增「" + w + "」")
                anchors = new_set
        elif isinstance(obj.get("anchors"), list):
            old_set = list(anchors)
            new_set = _normalize_lex_draft(obj, {"anchors": old_set, "dialect": dialect, "why": why})["anchors"]
            for w in old_set:
                if w not in new_set:
                    changed.append("删除「" + w + "」")
            for w in new_set:
                if w not in old_set:
                    changed.append("新增「" + w + "」")
            anchors = new_set
            if isinstance(obj.get("dialect"), dict):
                nd = _normalize_lex_dialect(obj.get("dialect"))
                if nd and nd != dialect:
                    dialect = nd
                    changed.append("方言词")
            if str(obj.get("why") or "").strip() and str(obj.get("why")).strip() != why:
                why = str(obj.get("why")).strip()
                changed.append("说明")
    except Exception as e:
        notes.append(f"AI 这次没生成成（{e}）。")

    if notes:
        if finish or not anchors:
            def_anchors, def_why = _lex_default_anchors(p, answer)
            for w in def_anchors:
                if w not in anchors:
                    anchors.append(w)
                    changed.append("新增「" + w + "」")
            if not why:
                why = def_why or "按角色设定和你的回答挑的几个日常专属词。"
            if not dialect:
                dialect = _lex_default_dialect(p)
            draft = {"anchors": anchors[:8], "dialect": _normalize_lex_dialect(dialect), "why": why,
                     "full": _normalize_lex_full({}, p, anchors[:8], base=base_full)}
            new_preview = preview_lexicon(draft, p).strip()
            done, options = True, []
            say = "接口这会儿没连上，我先按角色设定和你的回答挑了这几个词，整套生活词表是按设定模板兜底的；左边可以直接改字或稍后再试。"
        else:
            draft = {"anchors": anchors[:8], "dialect": _normalize_lex_dialect(dialect), "why": why}
            if base_full:
                draft["full"] = base_full
            new_preview = display_text or preview_lexicon(draft, p).strip()
            done, options = False, _norm_options(None)
            say = "接口这会儿没连上，左边先保持原样；稍后再发一次。"
    else:
        # 够了（>=3 个）或 AI 自己说完成：收尾；不足 3 个则继续问
        done = (len(anchors) >= 3) or ai_done
        if finish and len(anchors) < 3:
            def_anchors, def_why = _lex_default_anchors(p, answer)
            for w in def_anchors:
                if w not in anchors and len(anchors) < 5:
                    anchors.append(w)
                    changed.append("新增「" + w + "」")
            if not why:
                why = def_why or why
        done = done or finish or (len(anchors) >= 3)
        if not dialect:
            dialect = _lex_default_dialect(p)
        draft = {"anchors": anchors[:8], "dialect": _normalize_lex_dialect(dialect), "why": why.strip()}
        if done:
            _same = (bool(base_full) and list(base_anchors) == list(anchors[:8])
                     and base_dialect == draft["dialect"])
            if _same:
                full = base_full
            else:
                # 收尾：按角色设定 + 锚词把整套词表其余方面一次补齐（模型不可用 → 上一版 / 本地模板兜底）
                _ptext = persona_text or (preview_persona(p, str(user_name or "")) if p else "")
                raw_full = _lex_expand_full(_ptext, anchors[:8], draft["dialect"],
                                            provider=provider, api_key=api_key)
                full = _normalize_lex_full(raw_full, p, anchors[:8], base=base_full)
            draft["full"] = full
        elif base_full:
            draft["full"] = base_full
        new_preview = preview_lexicon(draft, p).strip()
        if done:
            options = []
            if finish and "补齐" not in say:
                say = (say + " 剩下的我按默认补齐了，你检查下左边预览，满意就点「确定，写入设定」。").strip()
            if draft.get("full") and "整套" not in say and "全套" not in say:
                say = (say + " 整套生活词表（口语别名、生活树、状态判定等）也一起写进左边了，满意就点「确定，写入设定」。").strip()
        else:
            options = _norm_options(options_raw, done=False)

    new_preview = (new_preview or "").strip()
    if new_preview == display_text.strip():
        changed = []
    diff_ops, diff_stats = line_diff(display_text, new_preview)
    if diff_stats["add"] == 0 and diff_stats["del"] == 0:
        diff_ops = []
    assistant_content = json.dumps({"say": say, "filled": changed, "done": done}, ensure_ascii=False)
    return {"ok": True, "say": say, "options": options, "done": done,
            "draft": draft, "preview": new_preview,
            "diff": diff_ops, "diff_stats": diff_stats, "changed": changed,
            "assistant_content": assistant_content,
            "fallback": bool(notes), "note": " ".join(notes)}


# ---------------- 预览文本反向解析（用户在预览里手改 / AI 调整时以预览为准） ----------------

def _split_persona_name(raw):
    """从「名字：」一行拆出 (名字, 昵称)：名字永远只取名字本身，括号里的补充说明拆成昵称。
    认这些写法：岑宁 / 岑宁（平时也叫「岑岑」）/ 岑宁（小名岑岑）/ 岑宁（小名岑岑，平时都叫岑岑）/ 岑宁（岑岑）。"""
    v = str(raw or "").strip().rstrip("。.，,；;")
    if not v:
        return "", ""
    m = re.match(r"^(.+?)（平时也叫[「『\"']?(.+?)[」』\"']?）$", v)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    m = re.match(r"^([^（(]+?)\s*[（(](.+?)[）)]\s*$", v)
    if not m:
        return v, v
    nm, note = m.group(1).strip(), m.group(2).strip()
    sn = ""
    mm = re.search(r"(?:小名|乳名|昵称|平时(?:都)?叫|平时也叫|也叫|都叫|常叫|大家叫|简称)\s*[：:=]?\s*[「『\"']?"
                   r"([^，,、；;：:／/\s「」『』\"'）()]+)", note)
    if mm:
        sn = mm.group(1).strip()
    if not sn:
        # 括号里只有一个短词（如「岑宁（岑岑）」）才当昵称
        cand = re.split(r"[，,、；;：:]", note)[0].strip("「」『』\"' ")
        if cand and len(cand) <= 4 and not re.search(r"[（(）)]", cand):
            sn = cand
    nm = nm or v
    return nm, sn or nm


def parse_persona_preview_draft(text):
    """把预览里的人格设定 md 反向解析成 persona 草稿字段（认本工具生成的 16 节格式，缺的节留空）。
    兼容旧版节名（我是谁 / 我们怎么认识的 / 我们现在的关系 / 喜欢和不喜欢）。"""
    lines = (text or "").replace("\r\n", "\n").splitlines()
    sections, cur = {}, None
    for ln in lines:
        if ln.startswith("## "):
            cur = ln[3:].strip()
            sections[cur] = []
        elif cur is not None:
            sections[cur].append(ln)

    def body(name):
        want = _canon_persona_sec(name)
        for k, v in sections.items():
            if k == name or _canon_persona_sec(k) == want:
                return "\n".join(v).strip()
        return ""

    def clean(v):
        return str(v or "").strip().rstrip("。")

    d = {k: "" for k in _PERSONA_FIELDS}
    for ln in body("基础信息").splitlines():
        t = ln.strip()
        if t.startswith("- "):
            t = t[2:].strip()
        if t.startswith("名字："):
            _nm, _sn = _split_persona_name(clean(t[3:]))
            if _nm:
                d["name"] = _nm
                d["short_name"] = _sn or _nm
        elif t.startswith("性别："):
            d["gender"] = clean(t[3:])
        elif t.startswith("年龄："):
            d["age_text"] = clean(t[3:])
        elif t.startswith("样子："):
            d["look"] = clean(t[3:])
        elif t.startswith("住哪儿："):
            d["city"] = clean(t[4:])
        elif t.startswith("做什么："):
            d["job"] = clean(t[4:])
        elif t.startswith("一句话："):
            d["identity_line"] = str(t[4:]).strip()
    mapping = {
        "来路": "origin", "家庭": "family", "性格": "traits", "小毛病和软肋": "flaws",
        "情绪": "emotions", "日常": "daily", "说话方式": "speech", "口吻示例": "samples",
        "方言小习惯": "dialect",
        "遇见": "acquaintance", "我怎么表达在意": "care",
        "一起记得的事": "memories", "边界和雷区": "boundaries",
    }
    for sec, key in mapping.items():
        d[key] = body(sec)
    for ln in body("爱好").splitlines():
        t = ln.strip()
        if t.startswith("- "):
            t = t[2:].strip()
        if t.startswith("喜欢："):
            d["likes"] = str(t[3:]).strip()
        elif t.startswith("不喜欢："):
            d["dislikes"] = str(t[4:]).strip()
    rel_lines = []
    for ln in body("关系").splitlines():
        m = re.search(r"我平时叫你「(.+?)」", ln)
        if m:
            d["call_user"] = m.group(1).strip()
        else:
            rel_lines.append(ln)
    d["relation"] = "\n".join(rel_lines).strip()
    return d


def parse_world_preview(text):
    """反向解析世界观预览文本 → {mode, near, far, gate, summary}（认不出的字段留空）。"""
    s_ = text or ""
    out = {"mode": "two", "geo": "", "near": "", "far": "", "gate": "", "summary": ""}
    if "同一个世界" in s_ or "各自过日子" in s_:
        out["mode"] = "one"

    def grab(label):
        m = re.search(label + r"[：:]\s*(.+)", s_)
        return m.group(1).strip() if m else ""

    near = grab(r"TA\s*住的(?:世界|地方|那头)") or grab(r"TA\s*那边")
    far = grab(r"你住的(?:世界|地方|那头)") or grab(r"你那边")
    gate = grab(r"两边的门")
    gate = re.sub(r"[（(].*$", "", gate).strip()
    if out["mode"] == "one":
        gate = ""
        geo_line = grab(r"地理关系")
        for k, info in WORLD_GEOS.items():
            if info["label"] in geo_line or info["short"] in geo_line or k in geo_line:
                out["geo"] = k
                break
        if not out["geo"]:
            if "住得近" in geo_line or "同小区" in geo_line or "街坊" in geo_line:
                out["geo"] = "close"
            elif "异地" in geo_line or "小时" in geo_line or "高铁" in geo_line:
                out["geo"] = "far" if ("飞机" in geo_line or "较远" in geo_line or "很远" in geo_line) else "nearby"
            elif "同城" in geo_line:
                out["geo"] = "same_city"
    out["near"], out["far"], out["gate"] = near[:12], far[:12], gate[:12]
    m = re.search(r"说明[：:]\s*([\s\S]+)$", s_)
    if m:
        out["summary"] = m.group(1).strip()
    return out


def parse_lexicon_preview(text):
    """反向解析生活词表预览 → {anchors, dialect, why, full}。
    full = 除锚词/方言词外的整套词表字段（口语变体/生活树/活动判定/状态锚点/其他词表项…）；
    只有锚词+方言词的旧版预览，full 为空骨架。"""
    s_ = text or ""
    why = ""
    m = re.search(r"说明[：:]\s*([\s\S]*)$", s_)
    head = s_
    if m:
        why = m.group(1).strip()
        head = s_[:m.start()]
    anchors, dialect, slots = [], {}, []
    full = {"generic_tags_extra": [], "aliases": {}, "sf_act_table": [], "life_tree": {},
            "life_face_words": {}, "hook_stop3": [], "ttl_long_hints": [],
            "fixed_event_hints": [], "timeliness_seed": [], "anchor_state_keys": {}}
    mode, seen_section = "anchors", False
    for ln in head.splitlines():
        t = ln.strip()
        if not t:
            continue
        if t.startswith("生活锚词"):
            mode = "anchors"
            continue
        if t.startswith("方言词"):
            mode = "dialect"
            seen_section = True
            continue
        if t.startswith(("口语变体", "别名")):
            mode = "aliases"
            seen_section = True
            continue
        if t.startswith("生活树"):
            mode = "life_tree"
            seen_section = True
            continue
        if t.startswith("生活面关键词"):
            mode = "facewords"
            seen_section = True
            continue
        if t.startswith("状态帧活动"):
            mode = "sf"
            seen_section = True
            continue
        if t.startswith("状态锚点"):
            mode = "slots"
            seen_section = True
            continue
        if t.startswith("其他词表项"):
            mode = "other"
            seen_section = True
            continue
        raw = t.lstrip("·•-* ").strip()
        if not raw or "（暂无" in raw:
            continue
        if mode == "dialect":
            mm = re.split(r"\s*(?:——|—|：|:|=)\s*", raw, maxsplit=1)
            if len(mm) == 2 and mm[0].strip() and mm[1].strip():
                dialect[mm[0].strip()[:12]] = mm[1].strip()[:80]
            continue
        if mode == "aliases":
            mm = re.split(r"\s*(?:→|——|->)\s*", raw, maxsplit=1)
            if len(mm) == 2 and mm[0].strip() and mm[1].strip():
                full["aliases"][mm[0].strip()[:12]] = mm[1].strip()[:12]
            continue
        if mode in ("life_tree", "facewords"):
            mm = re.split(r"[：:]", raw, maxsplit=1)
            if len(mm) == 2 and mm[0].strip():
                vals = [x.strip() for x in re.split(r"\s*[/、｜|]\s*", mm[1]) if x.strip()]
                k = mm[0].strip()[:8]
                if vals:
                    (full["life_tree"] if mode == "life_tree" else full["life_face_words"])[k] = vals[:24]
            continue
        if mode == "sf":
            mm = re.split(r"[：:]", raw, maxsplit=1)
            if len(mm) == 2 and mm[0].strip():
                ks = [x.strip() for x in re.split(r"[|｜]", mm[1]) if x.strip()]
                if ks:
                    full["sf_act_table"].append([mm[0].strip()[:6], "|".join(x[:8] for x in ks[:20])])
            continue
        if mode == "slots":
            parts = [x.strip() for x in raw.split("｜")]
            if len(parts) >= 6:
                slots.append({"key": parts[1], "canonical": parts[2],
                              "aliases": [x.strip() for x in re.split(r"\s*/\s*", parts[3]) if x.strip()],
                              "ttl": parts[4], "anchor_line": parts[5] or parts[0],
                              "value": (parts[6].strip() if len(parts) >= 7 else "")})
            continue
        if mode == "other":
            mm = re.split(r"[：:]", raw, maxsplit=1)
            if len(mm) == 2:
                label, val = mm[0].strip(), mm[1].strip()
                vals = [x.strip() for x in re.split(r"\s*/\s*", val) if x.strip() and "（暂无" not in x]
                if label.startswith("泛词称呼"):
                    full["generic_tags_extra"] = vals[:8]
                elif label.startswith("固定事件词"):
                    full["fixed_event_hints"] = vals[:12]
                elif label.startswith("长期记忆提示"):
                    full["ttl_long_hints"] = vals[:12]
                elif label.startswith("主动消息停用词"):
                    full["hook_stop3"] = vals[:60]
            continue
        # mode == anchors
        raw = raw.rstrip("，,、;；")
        if raw and raw not in anchors and "还没有词" not in raw:
            anchors.append(raw[:12])
    if not anchors and not seen_section:
        # 旧版纯列表兼容（没有「· 」前缀、也没有新分节时按逗号拆）
        for part in re.split(r"[,，、;；\n]+", head):
            w = part.strip()
            if w and not w.startswith("生活锚词") and w not in anchors and "（还没有词）" not in w:
                anchors.append(w[:12])
    if slots:
        seeds, akeys = _lex_seeds_from_slots(slots)
        full["timeliness_seed"] = seeds
        full["anchor_state_keys"] = akeys
    return {"anchors": anchors[:8], "dialect": dict(list(dialect.items())[:20]), "why": why, "full": full}


def _apply_previews(answers):
    """把前端（或用户手动编辑过）的预览文本合并进扁平 answers；persona 额外带 _persona_md_override 原样写入 md。"""
    a = dict(answers or {})
    ptext = str(a.get("persona_preview_text") or "").strip()
    if ptext:
        parsed = parse_persona_preview_draft(ptext)
        if any(str(v or "").strip() for v in parsed.values()):
            flat = _persona_flat(parsed, str(a.get("user_name") or ""))
            for k, v in flat.items():
                if str(v or "").strip():
                    a[k] = v
        _nm = str(a.get("persona_name") or parsed.get("name") or "小满").strip() or "小满"
        a["persona_name"] = _nm
        a["_persona_md_override"] = _complete_persona_md(ptext, a, _nm)
    wtext = str(a.get("world_preview_text") or "").strip()
    if wtext:
        w = parse_world_preview(wtext)
        if w.get("mode") and (w.get("near") or w.get("far") or w.get("gate") or w.get("summary")):
            a["world_mode"] = w["mode"]
        for k in ("near", "far", "gate"):
            if w.get(k):
                a[f"world_{k}"] = w[k]
        if w.get("mode") == "one":
            a["world_gate"] = ""
        if w.get("geo"):
            a["world_geo"] = w["geo"]
    ltext = str(a.get("lexicon_preview_text") or "").strip()
    if ltext:
        lx = parse_lexicon_preview(ltext)
        a["anchor_words"] = lx.get("anchors") or []
        if lx.get("dialect"):
            a["dialect_words"] = lx.get("dialect") or {}
        if _lex_full_has_content(lx.get("full")):
            a["lexicon_full"] = lx.get("full") or {}
    return a


def main():
    if "--json" in sys.argv:
        idx = sys.argv.index("--json")
        if idx + 1 >= len(sys.argv):
            eprint("[error] --json 需要跟一个文件路径")
            sys.exit(1)
        answers = run_from_json(sys.argv[idx + 1])
    else:
        answers = run_interactive()
        if answers is None:
            return

    print()
    persona = run(answers)
    name = persona.get("name")
    print()
    print("=" * 64)
    print("  初始化完成！")
    print(f"  角色：{name}")
    print(f"  Provider：{answers.get('provider')}")
    print(f"  已写入：{', '.join(persona.get('_written') or [])}")
    print()
    print("  启动方式：")
    print("    Windows 双击 启动.bat（brain + 桌面窗口一起起）")
    print("    或命令行：python api_brain/brain.py")
    print()
    print("  想改人设：直接编辑")
    print(f"    companion-ui/人格/设定.md")
    print("  想换模型/加 key：编辑")
    print(f"    api_brain/providers/{answers.get('provider')}.json")
    print("=" * 64)


if __name__ == "__main__":
    main()