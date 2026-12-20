#!/usr/bin/env bash
# 本地单卡 RTX 4090（24 GB）：跑 27B 级模型的 4-bit 量化版，用于开发联调。
#
# 用法：MODEL=<HuggingFace 上的 AWQ 4-bit 量化仓库> ./deploy/serve_local_4090.sh
#
# 说明：
# - Qwen3.8-27B 原始权重（BF16）约 54 GB，24 GB 显卡放不下，必须量化。
# - NVFP4/MXFP4 量化需要 50 系（Blackwell）显卡，4090 请用 AWQ 4-bit。
# - 官方目前只发布了 FP8 版；AWQ 4-bit 是社区量化，使用前请自行核对来源和校验值，
#   或者用 llm-compressor 从官方权重自行量化（见 docs/models.md）。
# - 上下文长度先设 16K。显存不够时先降 MAX_LEN，再降 GPU_UTIL。本配置尚未在真实 4090 上实测。
set -euo pipefail
: "${MODEL:?请设置 MODEL，例如某个 Qwen3.8-27B 的 AWQ 4-bit 量化仓库}"
MAX_LEN="${MAX_LEN:-16384}"
GPU_UTIL="${GPU_UTIL:-0.93}"
PORT="${PORT:-8000}"

exec vllm serve "$MODEL" \
  --served-model-name adn-llm \
  --host 127.0.0.1 --port "$PORT" \
  --max-model-len "$MAX_LEN" \
  --gpu-memory-utilization "$GPU_UTIL" \
  --kv-cache-dtype fp8 \
  --enable-auto-tool-choice \
  --tool-call-parser qwen3_coder \
  --reasoning-parser qwen3
