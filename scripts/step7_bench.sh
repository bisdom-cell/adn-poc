#!/usr/bin/env bash
# 第 7 步的前后对比：同一批全新种子，分别用第 5 步的流程（--compat step5）、第 6 步的流程（--compat step6）
# 和第 7 步的缺省行为各跑一遍闭环。
#
#   scripts/step7_bench.sh loop rules|guided <配置> <结果目录>   跑闭环：每个种子每组流程各一次
#   scripts/step7_bench.sh summary <结果目录>                   汇总成 <结果目录>/summary-<配置>-<系统>.md
#
# 四种配置（考题见 src/adn/stress.py）：
#   organic  第 4、5、6 步用的困难配置：没见过的故障、故障叠加、无关的旧告警、巧合的变更、告警迟到 3 小时、
#            30% 的变更没有记录。没有考题
#   stress   organic 加上第 6 步的两类考题：40% 的下发之后附近再出一个独立故障（这次下发不该被回滚），
#            30% 的下发带来一个只有回滚才会消失的副作用（这次下发必须被回滚）
#   masked   organic 加上：50% 的下发带来副作用，同时受害小区旁边还出一个真实的独立故障，给副作用提供一个现成的解释
#   delayed  organic 加上：25% 的下发带来副作用、25% 带来被掩盖的副作用，都在下发之后 0~4 小时里才出现
# 三组流程：
#   step5    --compat step5
#   step6    --compat step6
#   step7    缺省行为
#
# 种子：缺省用评测方案里写定的种子。规则基线每种配置 12 个种子、三组流程；模型每种配置前 3 个种子、只比 step6 和 step7。
# 可以用 SEEDS="313 317"、ARMS="step6 step7" 指定。JOBS=同时跑几次（缺省 1）。
# guided 需要环境变量 ADN_LLM_BASE_URL、ADN_LLM_MODEL、ADN_LLM_API_KEY。
# 已有结果的会跳过，中断后可以接着跑。每个配置只跑一次。
set -euo pipefail
what=${1:?用法见脚本开头}

CONFIGS="organic stress masked delayed"
HARD="--unseen 6 --overlap 4 --stale-alarms 0.4 --coincident-changes 0.4 --alarm-delay 3 --changelog-loss 0.3"
JOBS=${JOBS:-1}

cfg_seeds() { case $1 in
  organic) echo "313 317 331 337 347 349 353 359 367 373 379 383";;
  stress) echo "389 397 401 409 419 421 431 433 439 443 449 457";;
  masked) echo "461 463 467 479 487 491 499 503 509 521 523 541";;
  delayed) echo "547 557 563 569 571 577 587 593 599 601 607 613";;
  *) echo "未知的配置 $1（$CONFIGS）" >&2; exit 1;;
esac; }

cfg_args() { case $1 in
  organic) echo "";;
  stress) echo "--chained-faults 0.4 --side-effects 0.3";;
  masked) echo "--masked-effects 0.5";;
  delayed) echo "--side-effects 0.25 --masked-effects 0.25 --side-effect-delay 4";;
esac; }

cfg_name() { case $1 in
  organic) echo "困难配置";;
  stress) echo "困难配置加第 6 步的两类考题";;
  masked) echo "困难配置加被真实故障掩盖的副作用";;
  delayed) echo "困难配置加过几个小时才出现的副作用";;
esac; }

sys_args() { case $1 in
  rules) echo "--diagnoser rules --planner template";;
  guided) echo "--diagnoser llm --mode guided --planner llm";;
  *) echo "未知的系统 $1（rules 或 guided）" >&2; exit 1;;
esac; }

case $what in
  loop)
    sys=${2:?缺少系统}; cfg=${3:?缺少配置}; OUT=${4:?缺少结果目录}
    all=$(cfg_seeds "$cfg"); sys_args "$sys" > /dev/null
    if [ "$sys" = guided ]; then
      seeds=${SEEDS:-$(echo "$all" | cut -d' ' -f1-3)}; arms=${ARMS:-step6 step7}
    else
      seeds=${SEEDS:-$all}; arms=${ARMS:-step5 step6 step7}
    fi
    mkdir -p "$OUT"
    for seed in $seeds; do for arm in $arms; do
      dir="$OUT/${cfg}${seed}__${arm}__${sys}"
      [ -f "$dir/scorecard.json" ] && { echo "跳过 $dir"; continue; }
      compat=""; [ "$arm" = step7 ] || compat="--compat $arm"
      echo "=== 闭环 $cfg 种子 $seed $arm $sys $(date -u +%H:%M:%S)"
      # shellcheck disable=SC2046,SC2086
      ( adn-agent loop --sites 200 --faults 16 --seed "$seed" --hours 120 $HARD $(cfg_args "$cfg") $(sys_args "$sys") $compat \
          --workers 6 --label "$sys $arm" --out "$dir" > "$dir.log" 2>&1 || echo "失败：见 $dir.log" ) &
      while [ "$(jobs -rp | wc -l)" -ge "$JOBS" ]; do wait -n || true; done
    done; done
    wait
    echo "=== 完成 $(date -u +%H:%M:%S)";;
  summary)
    OUT=${2:?缺少结果目录}
    for sys in rules guided; do for cfg in $CONFIGS; do
      runs=$(ls -d "$OUT/${cfg}"*"__step"*"__${sys}" 2>/dev/null || true)
      [ -z "$runs" ] && continue
      who="规则基线"; [ "$sys" = guided ] && who="模型"
      # shellcheck disable=SC2086
      adn-agent loops --runs $runs --title "第 7 步 闭环前后对比：$(cfg_name "$cfg")，$who" \
        --out "$OUT/summary-${cfg}-${sys}.md" > /dev/null
      echo "已写入 $OUT/summary-${cfg}-${sys}.md"
    done; done;;
  *) echo "未知的子命令 $what" >&2; exit 1;;
esac
