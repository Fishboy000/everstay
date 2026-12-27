# -*- coding: utf-8 -*-
"""xlib.ui_mode —— 世界开关（两界：online / sim_face / sim_phone；一界：sim_face / sim_phone）。

2026-10-18 从 brain.py 拆出（brain 拆分 · 批次 11）。
唯一来源 = bridge_dir/.ui_state.json；缺失/非法/超时一律回当前世界形态的默认态
（两界 → online；一界 → sim_phone，因为一界没有线上线）。
⛔ 本模块只管「读当前世界」，不含情绪判断（那是 voice.py 的事）、不含人格组装。
"""
import json
import os
import time
from datetime import datetime
from pathlib import Path

from xlib.common import BASE_DIR, log


RULES_DIR = BASE_DIR / "rules"
_WORLD_FILE = BASE_DIR / "world.json"

UI_STATE_TTL_SECONDS = 120

_PREV_MODE_FILE = BASE_DIR / "memories" / "ui_prev_mode.json"

_ALL_THREE = ("online", "sim_face", "sim_phone")
_ONE_MODES = ("sim_face", "sim_phone")


def world_policy():
    """读 world.json → (mode, allowed_modes, default_mode)。异常一律按两界默认（向后兼容）。"""
    try:
        raw = json.loads(_WORLD_FILE.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and str(raw.get("mode") or "").strip().lower() in ("one", "same", "single"):
            return "one", _ONE_MODES, "sim_phone"
    except Exception:
        pass
    return "two", _ALL_THREE, "online"


def allowed_modes():
    return world_policy()[1]


def default_mode():
    return world_policy()[2]


def _load_prev_mode():
    """读上次记录的 mode + 记录时间 → (mode|None, epoch)。"""
    try:
        d = json.loads(_PREV_MODE_FILE.read_text(encoding="utf-8"))
        return (str(d.get("mode") or "").strip() or None), float(d.get("at") or 0.0)
    except Exception:
        return None, 0.0

def _save_prev_mode(mode: str):
    try:
        _PREV_MODE_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = _PREV_MODE_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({"mode": mode, "at": time.time()},
                                  ensure_ascii=False), encoding="utf-8")
        os.replace(str(tmp), str(_PREV_MODE_FILE))
    except Exception as e:
        log.warning(f"[mode] 上次 mode 落盘失败: {e}")

def read_ui_mode(cfg) -> str:
    """读当前 mode。以下一律回当前世界形态的默认态（两界=online / 一界=sim_phone）：
    文件不存在 / mode 非法 / 不在当前世界形态允许的态里 / updated_at 缺失或解析失败 /
    距今超过 UI_STATE_TTL_SECONDS 秒（窗口可能已关/崩/被杀）。"""
    _mode, _allowed, _dflt = world_policy()
    try:
        p = Path(cfg["bridge_dir"]) / ".ui_state.json"
        if not p.exists():
            return _dflt
        d = json.loads(p.read_text(encoding="utf-8-sig"))
        mode = str(d.get("mode") or "").strip()
        if mode not in _allowed:
            return _dflt
        if str(d.get("writer") or "").strip() == "pc":
            return mode     # PC 主动保存的世界：不因 TTL 过期丢失（窗口关闭后重开仍保持人格一致）
        up = d.get("updated_at")
        if not up:
            return _dflt
        ts = datetime.fromisoformat(str(up))
        age = (datetime.now() - ts).total_seconds()
        if age > UI_STATE_TTL_SECONDS or age < -5:   # 未来戳（时钟回拨/手改）按失效处理
            return _dflt
        return mode
    except Exception:
        return _dflt