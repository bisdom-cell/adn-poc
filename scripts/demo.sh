#!/usr/bin/env bash
# 一条命令跑通演示：在带难题的仿真网络上跑一次 L4 闭环，生成可以在浏览器里回放的页面。
#
#   scripts/demo.sh [输出目录]          缺省输出到 runs/demo
#
# 没有设置模型的环境变量时用规则诊断，不联网，约 2 分钟。
# 设置了 ADN_LLM_BASE_URL、ADN_LLM_MODEL、ADN_LLM_API_KEY 时，同一个网络再用模型跑一遍（约 20 分钟），
# 页面上可以切换两次运行并逐个故障对比。密钥只放环境变量，不要写进仓库。
set -euo pipefail
OUT=${1:-runs/demo}
# 120 个站，10 个分类表内的故障 + 3 个没见过的故障，其中 2 个故障旁边再叠一个；
# 一部分故障小区挂着无关的旧告警或者刚做过无关的变更；告警晚 3 小时到，三成人工变更没有记录
WORLD="--sites 120 --faults 10 --seed 7 --hours 96 --unseen 3 --overlap 2 --stale-alarms 0.4 --coincident-changes 0.4 --alarm-delay 3 --changelog-loss 0.3"

echo "== 1/3 规则基线闭环（不用模型）"
# shellcheck disable=SC2086
adn-agent loop $WORLD --diagnoser rules --planner template --label "规则基线" --out "$OUT/rules" | grep -E "^(- |注意)"

RUNS=(--run "$OUT/rules")
if [ -n "${ADN_LLM_API_KEY:-}" ] && [ -n "${ADN_LLM_BASE_URL:-}" ] && [ -n "${ADN_LLM_MODEL:-}" ]; then
  echo "== 2/3 模型 Agent 闭环（$ADN_LLM_MODEL）"
  # shellcheck disable=SC2086
  adn-agent loop $WORLD --diagnoser llm --mode guided --planner llm --workers 6 --label "模型 Agent" --out "$OUT/llm" | grep -E "^(- |注意)"
  RUNS=(--run "$OUT/llm" --run "$OUT/rules")
else
  echo "== 2/3 跳过模型：没有设置 ADN_LLM_BASE_URL、ADN_LLM_MODEL、ADN_LLM_API_KEY"
fi

echo "== 3/3 生成回放页面"
adn-agent replay "${RUNS[@]}" --out "$OUT/replay.html" --single-file --title "ADN 闭环回放"
echo "用浏览器打开 $OUT/replay.html 即可回放。每次运行的报告在各自目录的 report.md。"
