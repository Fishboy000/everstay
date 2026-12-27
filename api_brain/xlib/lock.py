# -*- coding: utf-8 -*-
"""xlib.lock —— 单实例锁（抢固定端口，失败即退出）。

2026-10-18 从 brain.py 拆出（brain 拆分 · 批次 11）。
端口 38571：避开 18977（viz）/19078（web_chat）；用高端口避免与其他本地服务碰撞。
"""
import os
import socket

from xlib.common import log


def _env_port(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name) or default)
    except Exception:
        return default


# v2 影子实例用 AC_BRAIN_LOCK_PORT=38581，避免和 v1 的 38571 抢锁；
# 不设环境变量时保持 v1 原值，生产入口零改动。
INSTANCE_LOCK_PORT = _env_port("AC_BRAIN_LOCK_PORT", 38571)

def _acquire_instance_lock():
    """单实例保护（2026-09-13 双开教训：两实例同轮询 .reply_request → 同消息回复两遍）。
    绑不上锁端口 = 已有实例在跑；socket 随进程退出自动释放，无残留文件。"""
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", INSTANCE_LOCK_PORT))
        s.listen(1)
        return s
    except OSError:
        try:
            s.close()
        except OSError:
            log.warning("[_acquire_instance_lock] 静默异常（原 except: pass）", exc_info=True)
        return None
