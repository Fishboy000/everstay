# -*- coding: utf-8 -*-
"""xlib.paths —— api_brain 侧共享路径与协议常量（单3 收敛产物）。

记忆网络 / 可视化 / 入网归一 共用的路径，以及条目去重的相似度阈值。
值完全相同的常量才收敛到此处；值不同（如 USER_ID int/str、PROMPT 任务文本）的不收敛，保持原位。

2026-12-07：候选/审计两条链已停用（面板两页与引擎脚本均已删），
CAND_FILE / AUDIT_FILE 随之移除，数据一并清除（不留归档）。
"""
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent   # api_brain 目录
ROOT = BASE_DIR.parent                              # 项目根

PERSONA_DIR = ROOT / "companion-ui" / "人格"
MEM_DIR = PERSONA_DIR.parent / "记忆"      # 2026-12-04：记忆从人格里提出来，与人格并列（人格=她是谁，记忆=她记得什么）
NET_FILE = MEM_DIR / "记忆网络.json"
DISCARD_FILE = MEM_DIR / "记忆网络_已丢弃.json"

STATE_DIR = BASE_DIR / "memories"

# 条目去重阈值（入网归一的重复判定，memory_ingest 用）
TITLE_SIM_DUP = 0.85
NOTE_SIM_DUP = 0.80
