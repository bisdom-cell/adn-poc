#!/usr/bin/env bash
# 云上私有化部署（自己租的 GPU 实例，数据不出实例）：官方 FP8 版 Qwen3.8-27B。
# FP8 权重约 27~30 GB，单张 48 GB 显卡（L40S / A6000 Ada）可跑 64K 上下文；
# 80 GB 显卡（A100/H100）可以把 MAX_LEN 提到 128K 以上并提高并发。
set -euo pipefail
MODEL="${MODEL:-Qwen/Qwen3.8-27B-FP8}"
MAX_LEN="${MAX_LEN:-65536}"
TP="${TP:-1}"
PORT="${PORT:-8000}"
: "${ADN_LLM_API_KEY:?请设置 ADN_LLM_API_KEY，云上实例必须开启鉴权}"

exec vllm serve "$MODEL" \
  --served-model-name adn-llm \
  --host 0.0.0.0 --port "$PORT" \
  --api-key "$ADN_LLM_API_KEY" \
  --tensor-parallel-size "$TP" \
  --max-model-len "$MAX_LEN" \
  --kv-cache-dtype fp8 \
  --enable-auto-tool-choice \
  --tool-call-parser qwen3_coder \
  --reasoning-parser qwen3
