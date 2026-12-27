# -*- coding: utf-8 -*-
"""xlib.stage_parens —— 舞台括号纪律（QQ 打字场景禁括号，按 mode 决定）。

2026-10-18 从 brain.py 拆出（brain 拆分 · 批次 11）。纯正则 + 纯函数。
⛔ 产出侧审核也用这几个正则，但它从本模块 import（单向，不成环）。
"""
import re

STAGE_PAREN_RE = re.compile(r"（[^（）]{1,80}）")

IMAGINE_PAREN_RE = re.compile(r"^(?:图片|视频|音频|文件|照片)[:：].{1,100}$")

def strip_stage_parens(text: str, mode: str = "online") -> str:
    """剥除舞台说明括号: 全角（…）中非意念块的段一律移除。
    QQ 打字线设定禁括号, 剥离即符合设定; 真发了照片/文件就写裸文"发你了", 不写括号。
    mode == "sim_face"（面对面）：不剥括号——动作/神态/环境/转场括号必须保留，
    但仍做其余清理（意念块规范化 / 她+动作旁白剥除 / 空壳与标点整理）。"""
    # 半角意念块 [图片：…]/[视频：…] 等先规范成全角【…】，避免绕开括号清洗通道
    text = re.sub(
        r"\[(图片|视频|音频|文件|照片)[:：]([^\[\]]{1,100})\]",
        lambda m: "【" + m.group(1) + "：" + m.group(2) + "】",
        text,
    )
    # 走私动作兜底: 意念块以"她+当下动作/神态"开头 = 第三人称旁白镜头(上帝视角), 剥除整块。
    # QQ 线不可能第三人称直播自己当下状态(她低头看照片/她靠在床头); 合法画面用"我/我们/外婆…"或省略主语。
    # 故意不拦"他…"开头: 偷拍男友(他低头看手机)是合法画面; 也不拦"穿着/站在"类静态自拍描述。
    text = re.sub(
        r"【(?:图片|视频|音频|文件|照片)[:：]她(?:低头|抬头|偏头|回头|靠|躺|坐|站|走|看|盯|望|笑|眨|翻|拿|抱|伸|点|叹|哼|弯|抿|托|摸|揉)[^】]{0,60}】",
        "",
        text,
    )
    if mode == "sim_face":
        # 面对面：括号舞台说明合法（动作/神态/环境/转场），全部保留；只做空壳与标点清理
        out = text.replace("（）", "").replace("( )", "").replace("（ ）", "")
        out = re.sub(r" {2,}", " ", out)
        out = re.sub(r"[，,]{2,}", lambda m: m.group(0)[-1], out)
        out = re.sub(r"[，,、]+$", "", out.strip())
        return out.strip()
    if "（" not in text or "）" not in text:
        return text

    def _m(m):
        inner = m.group(0)[1:-1].strip()
        if IMAGINE_PAREN_RE.match(inner):   # 意念块误用圆括号 → 规范成【…】保住内容
            return "【" + inner + "】"
        return ""

    out = STAGE_PAREN_RE.sub(_m, text)
    out = out.replace("（）", "").replace("( )", "").replace("（ ）", "")
    out = re.sub(r" {2,}", " ", out)
    out = re.sub(r"[，,]{2,}", lambda m: m.group(0)[-1], out)  # 剥除处重复标点合并
    out = re.sub(r"[，,、]+$", "", out.strip())   # 剥除后句尾残留标点
    return out.strip()
