# -*- coding: utf-8 -*-
"""instance_lexicon —— 实例词表加载器（开源解耦 W4）。

角色专属的召回/分状态/生活面/停用词/方言等"世界词表"全部外置到
`api_brain/instance_lexicon.json`（实例私密，不入库）；该文件缺失时回退到
`api_brain/instance_lexicon.example.json`（随库分发的中性示例词表，对应示例角色）。

各模块只在本文件取数，变量名与数据结构保持原样 —— 换角色 = 换一份 json，代码零改动。
"""
import json
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent   # api_brain 目录

_INSTANCE_FILE = BASE_DIR / "instance_lexicon.json"
_EXAMPLE_FILE = BASE_DIR / "instance_lexicon.example.json"
_CACHE = {"loaded": False, "data": {}}


def load_lexicon() -> dict:
    """读实例词表；实例文件缺失/坏 → 示例词表；两份都没有 → {}。永不抛。"""
    if _CACHE["loaded"]:
        return _CACHE["data"]
    for f in (_INSTANCE_FILE, _EXAMPLE_FILE):
        try:
            if f.exists():
                d = json.loads(f.read_text(encoding="utf-8"))
                if isinstance(d, dict):
                    _CACHE["data"] = d
                    break
        except Exception:
            continue
    _CACHE["loaded"] = True
    return _CACHE["data"]
