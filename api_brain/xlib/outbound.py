# -*- coding: utf-8 -*-
"""xlib.outbound —— 出口文本清洗：CQ 码白名单 / 官方表情标签 / 素材库白名单。

2026-10-18 从 `brain.py` 拆出（brain 拆分 · 批次 1）。边界划得很死：

  ✅ 本模块只有「把一段文本洗成能安全发出去的样子」的纯函数（+ 素材库白名单）
  ❌ 不含任何 JSON 概念（`_guard_raw_json_line` / `_is_system_leak` 留在 brain 的解析侧）

这条边界是为了消掉 `PROJECT_MAP` §一 里的 Z01↔Z12 循环依赖：
拆前 `_clean_outbound_text`（在 Z01）引用 `_guard_raw_json_line`（在 Z12），
而 `sanitize_face_cq`（在 Z01）又被 Z12 引用 —— 双向。
拆后 brain 侧只剩一个三行的组合器 `_clean_outbound_text`，它引用本模块 + 本地守卫，
依赖变成单向。

⚠️ 本模块 import 时不得读配置、建目录、起日志（从 brain.py 继承的纪律）。
⚠️ brain.py 用 `from xlib.outbound import ...` 重新导出，测试靠 `brain.xxx = fake` 打桩。
"""
import os
import re
from pathlib import Path

from xlib.common import BASE_DIR, QQ_FACE_WHITELIST, log

_CQ_SEG_RE = re.compile(r"\[CQ:([a-zA-Z]+)((?:,[a-zA-Z0-9_]+=[^,\]]*)*)\]")
# 任意 CQ 段（不解析参数）：拆句断点保护、入站文本归一、解析层剥段都用它。
# 2026-10-18 从 brain.py 下沉至此 —— 好让解析层（reply_parse）不必反向 import brain。
_CQ_ANY_SEG_RE = re.compile(r"\[CQ:[^\[\]]*?\]")

# 素材库：仅此目录内真实存在的图片允许以 CQ:image 发送（防模型乱指系统/私人路径）。
# 目录从 brain_config.json 的 assets.image_lib_dir 读（开源解耦 W4）；读不到 → api_brain/素材库。
def _image_lib_root() -> Path:
    try:
        from xlib.llm import load_config
        _cfg, _p, _pe = load_config()
        v = str((_cfg.get("assets") or {}).get("image_lib_dir") or "")
        if v:
            return Path(v.replace("{ROOT}", str(BASE_DIR.parent)))
    except Exception:
        pass
    return BASE_DIR / "素材库"
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp"}

# 发图总开关：False=封禁发图（不注入图片清单、清洗层剥除一切 image），渠道代码保留；置 True 即恢复。
IMAGE_FEATURE_ENABLED = False


def _img_in_lib(path_str: str):
    """校验路径真实存在且位于素材库内；通过返回绝对路径字符串（Windows 反斜杠），否则 None。"""
    try:
        p = Path(str(path_str).strip().strip('"'))
        if not p.is_absolute():
            p = _image_lib_root() / p
        p = p.resolve()
        if p.suffix.lower() in IMAGE_EXTS and p.is_file():
            lib = _image_lib_root().resolve()
            if str(p).lower().startswith(str(lib).lower() + os.sep):
                return str(p)
    except Exception:
        log.warning("[_img_in_lib] 静默异常（原 except: pass）", exc_info=True)
    return None


def list_image_lib():
    """扫描素材库（动态）：返回 [(相对路径, 绝对正斜杠路径), ...]，按路径排序，仅图片文件。"""
    out = []
    if not _image_lib_root().exists():
        return out
    for p in sorted(_image_lib_root().rglob("*")):
        if p.is_file() and p.suffix.lower() in IMAGE_EXTS:
            out.append((p.relative_to(_image_lib_root()).as_posix(), p.as_posix()))
    return out


def sanitize_face_cq(text: str) -> str:
    """CQ 码白名单清洗：face 仅放行白名单 id；image 仅放行素材库内真实存在的图片；
    其余 CQ 段（含乱编 id、乱指路径、非 face/image 类型）一律剥除。

    命中项按标准格式规范重写（去多余参数、路径统一为反斜杠绝对路径），防 NapCat 解析歧义。
    返回清洗后文本（首尾空白收净，剥除后残留的空括号清掉）。
    """
    # 小写 cq 前缀归一（2026-09-09）：模型偶发输出 [cq:face,id=13] 小写形态，
    # NapCat 只认大写 CQ 前缀；若不归一，小写段会绕过下方所有大写正则清洗，
    # 原样外发导致表情不解析。统一成大写后再走白名单逻辑。
    text = re.sub(r"\[cq:", "[CQ:", text)

    # 裸中文表情名兜底（2026-09-08）：模型偶尔输出形如 [捂脸] 的裸方括号表情名，
    # 不转 CQ 码会被 NapCat 当纯文本发出。白名单内的裸名统一转成标准 CQ 码；
    # 白名单外的裸 [xxx] 方括号文本保持原样不处理（保守，避免误删正常内容）。
    _FACE_NAME2ID = {"捂脸": "264", "呲牙": "13", "偷笑": "20", "发呆": "21",
                     "委屈": "49", "狗头": "277", "坏笑": "101", "亲亲": "109"}
    _BARE_FACE_RE = re.compile(
        r"\[(" + "|".join(sorted(_FACE_NAME2ID, key=len, reverse=True)) + r")\]"
    )
    text = _BARE_FACE_RE.sub(
        lambda m: f"[CQ:face,id={_FACE_NAME2ID[m.group(1)]}]", text
    )

    if "[CQ:" not in text:
        return text

    # 容错归一化：兼容模型常见笔误格式 [CQ:face=13]（缺 ",id="）→ 标准 [CQ:face,id=13]
    # 以及 [CQ:image=路径] → [CQ:image,file=路径]，保证后续白名单正则能命中
    text = re.sub(r"\[CQ:face=(\d+)\]", r"[CQ:face,id=\1]", text)
    text = re.sub(r"\[CQ:image=([^\]]+)\]", r"[CQ:image,file=\1]", text)
    # 抢救伪格式 [CQ:face=,id=264]（face= 空值再接参数，模型手滑产物）→ [CQ:face,id=264]
    text = re.sub(r"\[CQ:([a-zA-Z]+)=,([a-zA-Z0-9_]+=[^,\]]+)\]", r"[CQ:\1,\2]", text)
    # 仍畸形/无法被白名单正则解析的 CQ 段一律剥除——宁可丢表情，绝不把乱码发出去
    text = re.sub(r"\[CQ:[^\[\]]*\]",
                  lambda m: m.group(0) if _CQ_SEG_RE.fullmatch(m.group(0)) else "",
                  text)

    def _keep(m):
        typ = m.group(1).lower()
        params = dict(re.findall(r"([a-zA-Z0-9_]+)=([^,\]]+)", m.group(2)))
        if typ == "face":
            fid = params.get("id", "")
            if fid in QQ_FACE_WHITELIST:
                return f"[CQ:face,id={fid}]"
            return ""
        if typ == "image":
            if not IMAGE_FEATURE_ENABLED:
                return ""          # 封禁期：一律剥除 image（渠道保留但禁用）
            fpath = _img_in_lib(params.get("file", ""))
            if fpath:
                return f"[CQ:image,file={fpath}]"
            return ""
        return ""

    out = _CQ_SEG_RE.sub(_keep, text)
    out = out.replace("（）", "").replace("()", "")      # 剥除 CQ 后可能剩空括号壳
    out = re.sub(r"\s+", " ", out).strip()
    return out


# ── 官方通道（QQ Bot API v2）的表情文本：<faceType=1,faceId=13> / <faceType=3,faceId="344",ext="…"> ──
# ⛔ 这不是 CQ 码 —— sanitize_face_cq 与各处 CQ 正则都认不出来，必须在出口单独剥。
# ⛔ 只删不该出现的表情文本，不碰 [CQ:face,id=N]（大号/线上发表情靠它）、不碰【…】（意念块语法）。
_OFFICIAL_FACE_TAG_RE = re.compile(
    r'<\s*faceType\s*=\s*\d+\s*,\s*faceId\s*=\s*"?\d+"?[^<>]*?>', re.I)


def strip_official_face_tags(text: str) -> str:
    """删官方通道表情文本标签；对不含标签的文本恒等（阳性对照靠这条保证）。

    2026-10-17 实测：小号官方通道把表情写成 <faceType=1,faceId=13>（不是 CQ 码），
    语音侧被 TTS 念成「Face type=1，face I=13」、文字侧原样发到 QQ。出口剥净，三条线同时干净。
    faceId 有时带引号；ext 是 base64（含 = " &#44;）⇒ 用 [^<>]* 吞尾，不写参数白名单。
    """
    t = _OFFICIAL_FACE_TAG_RE.sub("", str(text or ""))
    t = re.sub(r"[ \t]{2,}", " ", t)
    return t.strip()


def merge_face_replies(replies, mode):
    """面对面（sim_face）：把多条回复并成**一段**（内部保留空行）。

    当面说话不该以"发了几条消息"的形式出现 —— 线上/小手机保持多条（那是打字习惯）。
    2026-09-19：聊天记录实测线上平均 2.74 条、面对面 3.67 条（最少 3 条、最多 7 条）。
    STYLE_RULES 第 7 条本意要区分（"看得见 → 一口气说几句"），但后半句"拆成 2~4 条"
    没加限定 → 模型把拆条当成了默认。代码兜底比 prompt 可靠。
    UI 侧 .bbl .txt 是 white-space:pre-wrap，段内空行会正常渲染成停顿。
    """
    if mode != "sim_face" or not isinstance(replies, list) or len(replies) <= 1:
        return replies
    merged = "\n\n".join(str(x).strip() for x in replies if str(x).strip())
    return [merged] if merged else replies


# ── 「哟 / 哦哟」句首语气词 · 出口与历史注入共用（2026-12-07）──────────────
# 背景：她 10–12 月的聊天记录里 82 次「哟」，他自己 0 次；不是方言词表，是模型
#   自己长出来的「本地妹子」装饰，再靠历史一遍遍复制。她本人这边不拿「哟」当语气词。
# 边界：只削每段/每行**开头**的「哟 / 哦哟」；句中、引号里、图片块里、配角台词不动。
#   「哎哟」不动——那是正常感叹，不是这个口头词。
_YO_OPEN_RE = re.compile(
    r"(?m)^([ \t]*(?:(?:\[CQ:[^\]]+\]|（[^（）]*）)[ \t]*)*)(?:哦)?哟[，,、：:。.!！?？ \t]*"
)


def strip_yo_opener(text: str) -> str:
    """删掉每段/每行开头的「哟 / 哦哟」；对不含该形态的文本恒等。"""
    if not text:
        return text
    return _YO_OPEN_RE.sub(lambda m: m.group(1), text)
