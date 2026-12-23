#!/usr/bin/env bash
# 第 8 步的前后对比：同一批全新种子，分别用第 7 步的流程（--compat step7）和第 8 步的缺省行为各跑一遍闭环。
#
#   scripts/step8_bench.sh loop rules|guided <配置> <结果目录>   跑闭环：每个种子每组流程各一次
#   scripts/step8_bench.sh summary <结果目录>                   汇总成 <结果目录>/summary-<配置>-<系统>.md
#
# 六种配置（考题见 src/adn/stress.py 和 src/adn/generate.py）：
#   organic     第 4 到 7 步用的困难配置：没见过的故障、故障叠加、无关的旧告警、巧合的变更、告警迟到 3 小时、
#               30% 的变更没有记录。没有考题
#   stress      organic 加上第 6 步的两类考题：40% 的下发之后附近再出一个独立故障（这次下发不该被回滚），
#               30% 的下发带来一个只有回滚才会消失的副作用（这次下发必须被回滚）
#   masked      organic 加上：50% 的下发带来副作用，同时受害小区旁边还出一个真实的独立故障，给副作用提供一个现成的解释
#   delayed     organic 加上：25% 的下发带来副作用、25% 带来被掩盖的副作用，都在下发之后 0~4 小时里才出现
#   overlapped  organic，但叠加的故障从 4 组加到 12 组：同一个地方同时有两个原因的情况更多，
#               “参数改对了、症状却没有全好”正是这一步要处理的
#   planned     organic 加上反向考题：每个不是参数原因的故障旁边，都有一个小区的功率或下倾角按规划就偏离典型值
#               （一直正常）。其中一半从第一天起就是这样，日志里没有记录；另一半是故障之前 8 小时到 2 天才按规划
#               改的，日志里有人工账号的记录。把它“改回典型值”是改错了，不该被当成修复留下来
# 两组流程：
#   step7    --compat step7
#   step8    缺省行为
#
# 种子：缺省用评测方案里写定的种子。规则基线每种配置 12 个种子；模型只跑 organic、overlapped、planned 三种配置的前 3 个种子。
# 可以用 SEEDS="617 619"、ARMS="step8" 指定。JOBS=同时跑几次（缺省 1）。
# guided 需要环境变量 ADN_LLM_BASE_URL、ADN_LLM_MODEL、ADN_LLM_API_KEY。
# 已有结果的会跳过，中断后可以接着跑。每个配置只跑一次。
set -euo pipefail
what=${1:?用法见脚本开头}

CONFIGS="organic stress masked delayed overlapped planned"
HARD="--unseen 6 --stale-alarms 0.4 --coincident-changes 0.4 --alarm-delay 3 --changelog-loss 0.3"
JOBS=${JOBS:-1}

cfg_seeds() { case $1 in
  organic) echo "617 619 631 641 643 647 653 659 661 673 677 683";;
  stress) echo "691 701 709 719 727 733 739 743 751 757 761 769";;
  masked) echo "773 787 797 809 811 821 823 827 829 839 853 857";;
  delayed) echo "859 863 877 881 883 887 907 911 919 929 937 941";;
  overlapped) echo "947 953 967 971 977 983 991 997 1009 1013 1019 1021";;
  planned) echo "1031 1033 1039 1049 1051 1061 1063 1069 1087 1091 1093 1097";;
  *) echo "未知的配置 $1（$CONFIGS）" >&2; exit 1;;
esac; }

cfg_args() { case $1 in
  organic) echo "--overlap 4";;
  stress) echo "--overlap 4 --chained-faults 0.4 --side-effects 0.3";;
  masked) echo "--overlap 4 --masked-effects 0.5";;
  delayed) echo "--overlap 4 --side-effects 0.25 --masked-effects 0.25 --side-effect-delay 4";;
  overlapped) echo "--overlap 12";;
  planned) echo "--overlap 4 --planned-offsets 1.0";;
esac; }

cfg_name() { case $1 in
  organic) echo "困难配置";;
  stress) echo "困难配置加第 6 步的两类考题";;
  masked) echo "困难配置加被真实故障掩盖的副作用";;
  delayed) echo "困难配置加过几个小时才出现的副作用";;
  overlapped) echo "困难配置，叠加的故障加到 12 组";;
  planned) echo "困难配置加按规划就偏离典型值的小区";;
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
      seeds=${SEEDS:-$(echo "$all" | cut -d' ' -f1-3)}
    else
      seeds=${SEEDS:-$all}
    fi
    arms=${ARMS:-step7 step8}
    mkdir -p "$OUT"
    for seed in $seeds; do for arm in $arms; do
      dir="$OUT/${cfg}${seed}__${arm}__${sys}"
      [ -f "$dir/scorecard.json" ] && { echo "跳过 $dir"; continue; }
      compat=""; [ "$arm" = step8 ] || compat="--compat $arm"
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
      adn-agent loops --runs $runs --title "第 8 步 闭环前后对比：$(cfg_name "$cfg")，$who" \
        --out "$OUT/summary-${cfg}-${sys}.md" > /dev/null
      echo "已写入 $OUT/summary-${cfg}-${sys}.md"
    done; done;;
  *) echo "未知的子命令 $what" >&2; exit 1;;
esac
