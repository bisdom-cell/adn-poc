#!/usr/bin/env bash
# 第 6 步的前后对比：同一批全新种子，分别用第 5 步的流程（--compat step5）和第 6 步的缺省行为各跑一遍闭环。
#
#   scripts/step6_bench.sh loop rules|guided organic|stress <结果目录>   跑闭环：每个种子两组流程各一次
#   scripts/step6_bench.sh summary <结果目录>                           汇总成 <结果目录>/summary-<配置>-<系统>.md
#
# 两种配置：
#   organic  第 4、5 步用的困难配置：没见过的故障、故障叠加、无关的旧告警、巧合的变更、告警迟到 3 小时、30% 的变更没有记录
#   stress   在 organic 的基础上加两类由闭环自己的下发触发的考题（见 src/adn/stress.py）：
#            40% 的下发之后，附近再出一个与它无关的独立故障（这次下发不该被回滚）；
#            30% 的下发带来一个只有回滚才会消失的副作用（这次下发必须被回滚）
# 两组流程：
#   step5    --compat step5，第 5 步的验证规则
#   step6    缺省行为
#
# 种子：缺省用评测方案里写定的种子，规则基线跑全部 12 个，模型跑前 3 个；也可以用 SEEDS="83 97" 指定。
# JOBS=同时跑几次（缺省 1）。guided 需要环境变量 ADN_LLM_BASE_URL、ADN_LLM_MODEL、ADN_LLM_API_KEY。
# 已有结果的会跳过，中断后可以接着跑。每个配置只跑一次。
set -euo pipefail
what=${1:?用法见脚本开头}

ORGANIC_SEEDS="83 97 109 211 223 227 229 233 239 241 251 257"
STRESS_SEEDS="113 127 131 263 269 271 277 281 283 293 307 311"
HARD="--unseen 6 --overlap 4 --stale-alarms 0.4 --coincident-changes 0.4 --alarm-delay 3 --changelog-loss 0.3"
STRESS="--chained-faults 0.4 --side-effects 0.3"
JOBS=${JOBS:-1}

sys_args() { case $1 in
  rules) echo "--diagnoser rules --planner template";;
  guided) echo "--diagnoser llm --mode guided --planner llm";;
  *) echo "未知的系统 $1（rules 或 guided）" >&2; exit 1;;
esac; }

default_seeds() { # 配置 系统
  local all; case $1 in organic) all=$ORGANIC_SEEDS;; stress) all=$STRESS_SEEDS;; *) echo "未知的配置 $1（organic 或 stress）" >&2; exit 1;; esac
  if [ "$2" = guided ]; then echo "$all" | cut -d' ' -f1-3; else echo "$all"; fi; }

case $what in
  loop)
    sys=${2:?缺少系统}; cfg=${3:?缺少配置}; OUT=${4:?缺少结果目录}
    seeds=${SEEDS:-$(default_seeds "$cfg" "$sys")}
    sys_args "$sys" > /dev/null
    extra=""; [ "$cfg" = stress ] && extra=$STRESS
    mkdir -p "$OUT"
    for seed in $seeds; do for arm in step5 step6; do
      dir="$OUT/${cfg}${seed}__${arm}__${sys}"
      [ -f "$dir/scorecard.json" ] && { echo "跳过 $dir"; continue; }
      compat=""; [ "$arm" = step5 ] && compat="--compat step5"
      echo "=== 闭环 $cfg 种子 $seed $arm $sys $(date -u +%H:%M:%S)"
      # shellcheck disable=SC2046,SC2086
      ( adn-agent loop --sites 200 --faults 16 --seed "$seed" --hours 120 $HARD $extra $(sys_args "$sys") $compat \
          --workers 6 --label "$sys $arm" --out "$dir" > "$dir.log" 2>&1 || echo "失败：见 $dir.log" ) &
      while [ "$(jobs -rp | wc -l)" -ge "$JOBS" ]; do wait -n || true; done
    done; done
    wait
    echo "=== 完成 $(date -u +%H:%M:%S)";;
  summary)
    OUT=${2:?缺少结果目录}
    for sys in rules guided; do for cfg in organic stress; do
      runs=$(ls -d "$OUT/${cfg}"*"__step"*"__${sys}" 2>/dev/null || true)
      [ -z "$runs" ] && continue
      name="困难配置"; [ "$cfg" = stress ] && name="困难配置加两类考题"
      who="规则基线"; [ "$sys" = guided ] && who="模型"
      # shellcheck disable=SC2086
      adn-agent loops --runs $runs --title "第 6 步 闭环前后对比：$name，$who" --out "$OUT/summary-${cfg}-${sys}.md" > /dev/null
      echo "已写入 $OUT/summary-${cfg}-${sys}.md"
    done; done;;
  *) echo "未知的子命令 $what"; exit 1;;
esac
