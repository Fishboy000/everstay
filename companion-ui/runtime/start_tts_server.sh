#!/bin/bash
# TTS 常驻服务启动器（WSL 侧 · cosy 环境）
set -e
source ~/miniconda3/etc/profile.d/conda.sh
conda activate cosy
# 自定位（2026-10-12 路径相对化）：不再写死 /mnt/c/...，项目搬到任何盘都成立
SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SELF_DIR"
exec python "$SELF_DIR/tts_server.py"
