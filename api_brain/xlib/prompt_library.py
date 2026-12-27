# -*- coding: utf-8 -*-
"""提示词库读取（2026-12-08）

- `api_brain/rules/后台提示词库.md`：后台模型（沉淀 / 刷新 / 提炼 / 审计 / 判别）的指令；
- `api_brain/rules/主对话提示词.md`：主对话链路（每轮聊天）的动态文案。

设计约定见各库文件头部：

- 块名即键：`load_prompt_block("印象卡·刷新")` / `load_main_prompt_block("本轮·怎么接")`；
- 每块 `## 标题` 开始，到下一个 `## ` 为止；
- 块内 `>` 开头的行是块头说明，不进 prompt；
- 缺块抛错，绝不返回空串（空 prompt 会让模型裸跑）；
- 读取用 mtime 缓存，不在 import 时加载；改完下一趟即生效。

⛔ 本模块只读规则；设定、生活素材、记忆内容、卡片正文都不进这里。
"""
import threading
from pathlib import Path

from xlib.common import BASE_DIR

LIB_PATH = BASE_DIR / "rules" / "后台提示词库.md"
MAIN_LIB_PATH = BASE_DIR / "rules" / "主对话提示词.md"

_LOCK = threading.Lock()
_CACHE = {}  # str(path) -> {"mtime": float, "blocks": dict}


def _parse_blocks(text):
    blocks, cur, lines = {}, None, []
    for line in str(text or "").splitlines():
        if line.startswith("## "):
            if cur is not None:
                blocks[cur] = "\n".join(lines).strip("\n")
            cur = line[3:].strip()
            lines = []
        elif cur is not None:
            lines.append(line)
    if cur is not None:
        blocks[cur] = "\n".join(lines).strip("\n")
    # 块头说明（> 开头）不进 prompt
    return {k: "\n".join(l for l in v.splitlines() if not l.lstrip().startswith(">")).strip()
            for k, v in blocks.items()}


def _load_all(path=LIB_PATH):
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"提示词库不存在: {p}")
    mtime = p.stat().st_mtime
    key = str(p)
    with _LOCK:
        cached = _CACHE.get(key)
        if cached and cached["mtime"] == mtime and cached["blocks"]:
            return cached["blocks"]
    text = p.read_text(encoding="utf-8", errors="ignore")
    blocks = _parse_blocks(text)
    with _LOCK:
        _CACHE[key] = {"mtime": mtime, "blocks": blocks}
    return blocks


def load_prompt_block(name, path=None):
    """按块名取 prompt 正文；缺块抛 KeyError，空块抛 ValueError。

    `path` 不传时读后台提示词库；主对话请用 `load_main_prompt_block()`。
    """
    key = str(name or "").strip()
    blocks = _load_all(path or LIB_PATH)
    if key not in blocks:
        raise KeyError(f"提示词库缺块: {key}")
    text = blocks[key].strip()
    if not text:
        raise ValueError(f"提示词库块为空: {key}")
    return text


def load_main_prompt_block(name):
    """主对话动态文案；缺块/空块同样抛错。"""
    return load_prompt_block(name, MAIN_LIB_PATH)


def render_prompt(text, **kwargs):
    """把块里的 `{{name}}` 或 `{name}` 占位替换成实际值。

    只替换调用方明确传入的键，**不碰 JSON 里的普通花括号**；替换后仍残留
    `{{` 说明有占位没给值，抛错而不是让模型看到模板。
    """
    out = str(text or "")
    for k, v in kwargs.items():
        out = out.replace("{{" + str(k) + "}}", str(v))
        out = out.replace("{" + str(k) + "}", str(v))
    if "{{" in out:
        raise ValueError("后台提示词块仍有未替换的 {{…}} 占位")
    return out
