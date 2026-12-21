# 评测报告（第 3 步）

> 第 4 步（更难的网络：数据缺失、误导项、没见过的故障、故障叠加）的评测报告和全部结果在 [step4/](step4/README.md)。

这些报告由 `adn-agent rca` 和 `adn-agent loop` 直接生成，数据全部来自仿真。模型是线上的 DeepSeek V4.1 Flash，全程开着思考。
怎么读、有哪些局限，见仓库根目录 README 的“第 3 步”。

## 单次 RCA

| 报告 | 数据集 | 诊断 + 方案 |
|---|---|---|
| [rca-heldout-rules.md](rca-heldout-rules.md) | 留出集 evalB（种子 202） | 规则 + 模板 |
| [rca-heldout-llm-guided.md](rca-heldout-llm-guided.md) | 留出集 evalB | 模型引导式 + 模型方案 |
| [rca-heldout-llm-autonomous.md](rca-heldout-llm-autonomous.md) | 留出集 evalB | 模型自主式 + 模型方案 |
| [rca-dev-rules.md](rca-dev-rules.md) | 开发集 evalA（种子 101） | 规则 + 模板 |
| [rca-dev-llm-guided.md](rca-dev-llm-guided.md) | 开发集 evalA | 模型引导式 + 模型方案 |

每份报告最后的“诊断说明”是诊断器给出的结论和证据原文。模型的证据链可以直接对照规则的看。

## L4 闭环

| 报告 | 场景 | 诊断 + 方案 |
|---|---|---|
| [loop-seed7-rules.md](loop-seed7-rules.md) | 120 站，13 个故障，96 小时（开发时用过） | 规则 + 模板 |
| [loop-seed7-llm.md](loop-seed7-llm.md) | 同上 | 模型引导式 + 模型方案（两遍里的第二遍） |
| [loop-seed31-rules.md](loop-seed31-rules.md) | 150 站，16 个故障，120 小时（定稿后第一次跑） | 规则 + 模板 |
| [loop-seed31-llm.md](loop-seed31-llm.md) | 同上 | 模型引导式 + 模型方案 |

每份报告最后的“处置时间线”按时间列出每个事件的立案、诊断、方案、执行、验证、关单。

## 复现

```bash
adn-sim generate --out data/evalB --seed 202 --faults 26 --persistent
adn-agent rca --dataset data/evalB --diagnoser llm --mode guided --planner llm --workers 6 --out runs/rca-llm
adn-agent loop --sites 150 --faults 16 --seed 31 --hours 120 --diagnoser llm --planner llm --workers 6 --out runs/loop-llm
```

规则版的结果可以完全复现。模型版每次运行在边界事件上会有出入（见 README 的“已知局限”）。
