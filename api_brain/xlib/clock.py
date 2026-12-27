# -*- coding: utf-8 -*-
"""统一本地时钟：固定 Asia/Shanghai，返回 naive datetime（兼容现有存储格式）。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo("Asia/Shanghai")
except Exception:  # Windows 自带 Python 可能没有 tzdata；中国无夏令时，固定 +08:00 等价
    TZ = timezone(timedelta(hours=8))


def local_now() -> datetime:
    """上海时区的当前本地时间；去掉 tzinfo，保持现有 YYYY-MM-DD HH:MM:SS 存储。"""
    return datetime.now(TZ).replace(tzinfo=None)
