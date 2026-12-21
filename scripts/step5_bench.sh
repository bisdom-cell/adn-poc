#!/usr/bin/env bash
# 第 5 步的前后对比：同一份全新数据，分别用第 4 步的安全门和流程（--compat step4）和第 5 步的缺省行为各跑一遍。
#
#   scripts/step5_bench.sh data <数据目录>                         生成 2 份全新数据（各约 2 分钟）
#   scripts/step5_bench.sh rca  rules|guided <数据目录> <结果目录>  单次 RCA：每份数据跑三组
#   scripts/step5_bench.sh loop rules|guided <结果目录>             闭环：2 个全新种子，每个跑三组
#   scripts/step5_bench.sh matrix <结果目录>                        把单次 RCA 的结果汇总成 <结果目录>/matrix.md
#
# 三组分别是：
#   step4      第 4 步的安全门、流程和提示词
#   step5      第 5 步的缺省行为
#   step5-sa7  第 5 步 + 实验性开关 --standing-alarm-days 7（缺省不开，单独列出）
#
# guided 需要环境变量 ADN_LLM_BASE_URL、ADN_LLM_MODEL、ADN_LLM_API_KEY。
# 已有结果的会跳过，中断后可以接着跑。每个配置只跑一次。
set -euo pipefail
what=${1:?用法见脚本开头}

DATASETS=${DATASETS:-"s5a s5b"}
LOOP_SEEDS=${LOOP_SEEDS:-"61 71"}
HARD="--unseen 6 --overlap 4 --stale-alarms 0.4 --coincident-changes 0.4 --alarm-delay 3 --changelog-loss 0.3"

arm_args() { case $1 in
  step4) echo "--compat step4";;
  step5) echo "";;
  step5-sa7) echo "--standing-alarm-days 7";;
esac; }

sys_args() { case $1 in
  rules) echo "--diagnoser rules --planner template";;
  guided) echo "--diagnoser llm --mode guided --planner llm";;
  *) echo "未知的系统 $1（rules 或 guided）" >&2; exit 1;;
esac; }

case $what in
  data)
    DS=${2:?缺少数据目录}
    gen() { local name=$1; shift
      [ -f "$DS/$name/manifest.json" ] || adn-sim generate --out "$DS/$name" --sites 200 --days 7 --persistent "$@" > /dev/null
      echo "数据 $name 就绪"; }
    # 每份数据都混合四种难点：没见过的故障、故障叠加、无关的旧告警、巧合的日常变更
    gen s5a --faults 20 --seed 808 --unseen 4 --overlap 8 --stale-alarms 0.4 --coincident-changes 0.4
    gen s5b --faults 20 --seed 909 --unseen 4 --overlap 8 --stale-alarms 0.4 --coincident-changes 0.4;;
  rca)
    sys=${2:?缺少系统}; DS=${3:?缺少数据目录}; OUT=${4:?缺少结果目录}
    mkdir -p "$OUT"
    for ds in $DATASETS; do for arm in step4 step5 step5-sa7; do
      dir="$OUT/${ds}__${arm}__${sys}"
      [ -f "$dir/results.json" ] && { echo "跳过 $dir"; continue; }
      echo "=== $ds $arm $sys $(date -u +%H:%M:%S)"
      # shellcheck disable=SC2046
      adn-agent rca --dataset "$DS/$ds" --condition "$arm" $(sys_args "$sys") $(arm_args "$arm") --out "$dir" > "$dir.log" 2>&1 \
        || echo "失败：见 $dir.log"
    done; done;;
  loop)
    sys=${2:?缺少系统}; OUT=${3:?缺少结果目录}
    mkdir -p "$OUT"
    for seed in $LOOP_SEEDS; do for arm in step4 step5 step5-sa7; do
      dir="$OUT/hard${seed}__${arm}__${sys}"
      [ -f "$dir/scorecard.json" ] && { echo "跳过 $dir"; continue; }
      echo "=== 闭环 种子 $seed $arm $sys $(date -u +%H:%M:%S)"
      # shellcheck disable=SC2046
      adn-agent loop --sites 200 --faults 16 --seed "$seed" --hours 120 $HARD $(sys_args "$sys") $(arm_args "$arm") \
        --workers 6 --label "$sys $arm" --out "$dir" > "$dir.log" 2>&1 || echo "失败：见 $dir.log"
    done; done;;
  matrix)
    OUT=${2:?缺少结果目录}
    adn-agent matrix --runs "$OUT"/s5*__*/ --title "第 5 步 单次 RCA：前后对比" --out "$OUT/matrix.md" > /dev/null
    echo "已写入 $OUT/matrix.md";;
  *) echo "未知的子命令 $what"; exit 1;;
esac
