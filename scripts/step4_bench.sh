#!/usr/bin/env bash
# 第 4 步的 RCA 鲁棒性评测矩阵：生成数据、逐个条件评测、汇总成对比表。
#
#   scripts/step4_bench.sh data  <数据目录>                 生成 6 份数据（全新的种子，各约 2 分钟）
#   scripts/step4_bench.sh rules <数据目录> <结果目录>      规则 + 模板（不用模型）
#   scripts/step4_bench.sh guided <数据目录> <结果目录>     模型引导式诊断 + 模型决策
#   scripts/step4_bench.sh autonomous <数据目录> <结果目录> 模型自主式诊断 + 模型决策（只跑一部分条件）
#   scripts/step4_bench.sh matrix <数据目录> <结果目录>     汇总成 <结果目录>/matrix.md
#
# 用模型的两项需要环境变量 ADN_LLM_BASE_URL、ADN_LLM_MODEL、ADN_LLM_API_KEY。
# 已有 results.json 的评测会跳过，中断后可以接着跑。
set -euo pipefail
what=${1:?用法见脚本开头}; DS=${2:?缺少数据目录}; OUT=${3:-}

gen() { local name=$1; shift
  [ -f "$DS/$name/manifest.json" ] || adn-sim generate --out "$DS/$name" --sites 200 --days 7 --persistent "$@" > /dev/null
  echo "数据 $name 就绪"; }

# 条件名 -> 数据集后缀 和 观测扰动参数
cond_args() { case $1 in
  clean) echo "";;
  alarm_loss) echo "--alarm-loss 1";;
  changelog_loss) echo "--changelog-loss 1";;
  both) echo "--alarm-loss 1 --changelog-loss 1";;
  distractors) echo "";;
esac; }

run() { local ds=$1 cond=$2 sys=$3; shift 3
  local data=$ds; [ "$cond" = distractors ] && data=$ds-distract
  local dir="$OUT/${ds}__${cond}__${sys}"
  [ -f "$dir/results.json" ] && { echo "跳过 $dir"; return; }
  echo "=== $ds $cond $sys $(date -u +%H:%M:%S)"
  # shellcheck disable=SC2046
  adn-agent rca --dataset "$DS/$data" --condition "$cond" $(cond_args "$cond") "$@" --out "$dir" > "$dir.log" 2>&1 \
    || echo "失败：见 $dir.log"; }

CONDS="clean alarm_loss changelog_loss both distractors"
case $what in
  data)
    gen s4a --faults 26 --seed 303
    gen s4a-distract --faults 26 --seed 303 --stale-alarms 0.5 --coincident-changes 0.5
    gen s4b --faults 26 --seed 404
    gen s4b-distract --faults 26 --seed 404 --stale-alarms 0.5 --coincident-changes 0.5
    gen s4c-unseen --faults 16 --seed 505 --unseen 9
    gen s4d-overlap --faults 20 --seed 606 --overlap 8;;
  rules|guided|autonomous)
    mkdir -p "${OUT:?缺少结果目录}"
    case $what in
      rules) sys=(--diagnoser rules --planner template);;
      guided) sys=(--diagnoser llm --mode guided --planner llm);;
      autonomous) sys=(--diagnoser llm --mode autonomous --planner llm);;
    esac
    for c in $CONDS; do run s4a "$c" "$what" "${sys[@]}"; done
    run s4c-unseen clean "$what" "${sys[@]}"
    run s4d-overlap clean "$what" "${sys[@]}"
    if [ "$what" != autonomous ]; then   # 自主式最贵，第二份数据只跑规则和引导式
      for c in $CONDS; do run s4b "$c" "$what" "${sys[@]}"; done
    fi;;
  matrix)
    adn-agent matrix --runs "${OUT:?缺少结果目录}"/*__*/ --title "第 4 步 RCA 评测矩阵" --out "$OUT/matrix.md" > /dev/null
    echo "已写入 $OUT/matrix.md";;
  *) echo "未知的子命令 $what"; exit 1;;
esac
