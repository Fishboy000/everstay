# -*- coding: utf-8 -*-
"""xlib.xio —— 文件 IO 基础工具（brain.py 步骤2 抽出，原样搬迁）。"""
import json
import os
from pathlib import Path


def _atomic_write(path: Path, text: str):
    """原子覆写: tmp + os.replace, 进程被杀也不留半截文件"""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(str(tmp), str(path))


def _atomic_write_json(path: Path, data):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
