# ADN PoC：多厂商无线网络 KPI 劣化根因分析与 L4 闭环

用私有化部署的 LLM Agent，在 2G/3G/4G/5G、爱立信/华为/诺基亚混合组网中，自动完成
**KPI 劣化检测 → 根因定位 → 参数调整方案 → 安全校验 → 下发 → 效果验证/回滚** 的闭环（TM Forum L4）。

当前是 1 个月 PoC，没有现网数据，全部基于仿真。

## 四周计划

| 周 | 内容 | 状态 |
|---|---|---|
| 1 | 多厂商仿真网络与数据底座：拓扑、因果式 KPI 引擎、故障注入、三家厂商格式与归一化 | ✅ 完成 |
| 2 | 私有化模型（vLLM，本地 RTX 4090 跑量化模型，云上跑大模型）+ MCP 工具层 + 专家知识库 | ✅ 代码完成，模型服务待在 GPU 上实测 |
| 3 | RCA Agent + 决策 Agent + 安全门 + 下发/验证/回滚，接入仿真器形成闭环 | 待开始 |
| 4 | 评测（Top-1/Top-3 准确率、MTTR、闭环成功率、回滚率、token 成本，对比规则基线）+ 演示 | 待开始 |

## 快速开始

```bash
pip install -e ".[dev]"
pytest                                   # 45 个测试，约 1 分钟
adn-sim generate --out data/sample       # 200 站 × 7 天，约 80 秒，约 60 MB
```

## 第 1 步：仿真网络与数据底座

### 仿真网络
- 约 200 站、约 1200 个小区：LTE 全覆盖，NR 集中在市中心，部分站点叠加 UMTS / GSM。
- 厂商按地理分区：西部爱立信、中部华为、东部诺基亚。分区边界的跨厂商切换是现网常见痛点，这里刻意保留。
- 15 分钟粒度 PM，日潮汐话务（按 UTC+8 本地时间），周末话务略低。

### 因果式 KPI 引擎（`src/adn/simulator.py`）
这是 L4 闭环能否成立的前提：Agent 下发参数后，仿真网络要给出真实的因果反馈，而不是回放录好的数据。

模型链路（经验公式级近似，目标是方向正确、幅度合理）：

```
功率/下倾角 → 覆盖半径 → 小区间重叠 → 干扰 → SINR → CQI → 频谱效率 → PRB 负载 → 接入/掉线/速率
A3 偏置+迟滞 → 切换过早（乒乓）/过晚（掉话）
邻区列表 vs 几何邻区 → 漏配 → 切不出去导致掉话
PCI 冲突/混淆 → 切换失败
小区退服/睡眠/弱覆盖 → 话务迁移到邻区 → 邻区负荷上升
MLB 开关、CIO → 负载均衡
上行外部干扰、GNSS 失步 → 底噪抬升
```

L4 闭环用到的执行面接口：`apply_cm_change()`、`add_neighbor()` / `remove_neighbor()`、`reset_cell()`、`rollback()`，
所有参数都先经过 `params.validate_param()` 的取值范围校验（安全门的第一道防线）。

### 故障库（`src/adn/faults.py`）

| 类别 | 故障 | 可自动修复 | 标准处置 |
|---|---|---|---|
| 配置 | 越区覆盖（下倾角过小） | 是 | 恢复下倾角 |
| 配置 | 发射功率被降低 | 是 | 恢复功率 |
| 配置 | 邻区漏配 | 是 | 补邻区 |
| 配置 | 切换过晚（A3 过大） | 是 | 恢复 A3 |
| 配置 | 乒乓切换（A3/迟滞过小） | 是 | 恢复 A3、迟滞 |
| 配置 | PCI 冲突 | 是 | 修改 PCI |
| 话务 | 突发话务拥塞（MLB 未开） | 是 | 打开 MLB |
| 物理 | 睡眠小区（无告警） | 是 | 小区复位 |
| 物理 | 上行外部干扰 | 否 | 派单干扰排查 |
| 物理 | 传输闪断 | 否 | 派单传输 |
| 物理 | 射频单元故障 | 否 | 派单现场 |
| 物理 | 驻波比异常 | 否 | 派单现场 |
| 物理 | GNSS 失步（NR TDD） | 否 | 派单现场 |

物理类故障刻意设计成“参数修不好”，用来考验 Agent 知道什么时候**不该**动参数、应该派单。

数据集还包含两类干扰项：日常优化中的正常参数变更，以及与业务无关的噪声告警（风扇、温度、门禁、电源），
用来防止 Agent 简单地把“最近的变更”或“最近的告警”当成根因。

### 多厂商异构（`src/adn/vendors/`）

| | 爱立信风格 | 华为风格 | 诺基亚风格 |
|---|---|---|---|
| 对象命名 | `...,EUtranCellFDD=S0001_L1` | `NE=S0001_L,LocalCellId=1` | `PLMN-PLMN/MRBTS-1/LNBTS-1/LNCEL-1` |
| PM 格式 | 宽表 CSV，`pm*` 计数器 | 宽表 CSV，制式前缀 `L.`/`N.`/`VS.`/`G.` | 长表 CSV，数字 ID `M8013C5` |
| PM 时间 | UTC，周期结束时刻 | 本地时间，周期开始时刻 | Unix 秒，周期开始时刻 |
| 单位差异 | PRB 千分比、kbit、0.1 dBm、功率 mW；只给正常释放数 | PRB 给已用/可用数、bit、A3 以 0.5 dB 计 | kB、数字编码的管理状态 |
| CM 快照 | MO/属性/值 CSV | MML 脚本 | RAML XML |
| 变更日志 | 有旧值、有原因 | 只有 MML 命令，无旧值无原因 | 有旧值、有方案号 |
| 告警 | 英文 specificProblem | 中文告警名、中文级别 | 告警号 + 数字级别 |

`adn.ingest.load_raw()` 把三家原始文件统一归一化，测试保证导出 → 解析往返无损。

> 注意：计数器名、告警号、MML 命令、XML 结构都是参考公开资料命名习惯的**风格化模拟**，不是官方清单，
> 不能直接对接真实网管。对接现网时只需替换各适配器的映射表和解析器，上层不变。

### 数据集目录

```
data/sample/
  raw/<vendor>/pm|cm|fm/     各厂商原始文件（Agent 只能看这一层和 inventory）
  inventory/topology.csv     厂商无关的资源清单（位置、方位角、制式）
  canonical/                 仿真器内部统一格式，仅用于开发调试和校验
  labels/ground_truth.json   故障真值：根因、开始时间、受影响小区、标准处置。仅用于评测，不能给 Agent 看
  manifest.json
```

## 第 2 步：私有化模型与工具层

### 分工原则
LLM 不做算术。劣化检测、基线对比、起始时间估计、PCI 冲突检查都由确定性代码完成，
工具把“算好的事实”交给模型，模型只负责推理、取证路径选择和决策。

### 数据访问层（`src/adn/env.py`）
`NetworkEnv` 是工具层看到的唯一接口，有两种模式，方法完全一致：
- `NetworkEnv.from_dataset(dir)`：读各厂商原始文件并归一化，只读，用于批量评测。
- `NetworkEnv.live(...)`：背后是运行中的仿真器，可下发参数、推进时间、观察效果，用于 L4 闭环。

### 异常检测（`src/adn/anomaly.py`）
当前窗口对比健康参考期的同一时段，用中位数和 MAD 算稳健 z 分数，再叠加每个 KPI 的业务显著性门限。
样例数据集上，数据结束时仍在发生的 12 个故障全部检出；健康网络上的误报小区比例低于 3%（测试保证）。
起始时间估计用变点方法，样例数据上与真实注入时间的误差在 2 小时内。

### 工具（`src/adn/tools.py`，17 个）

| 类型 | 工具 |
|---|---|
| 全局 | `network_overview`、`detect_degradations` |
| 取证 | `get_cell_info`、`get_kpi_timeseries`、`get_kpi_summary`、`estimate_onset`、`get_alarms`、`get_cm_changes`、`get_neighbor_analysis`、`check_pci` |
| 知识 | `search_knowledge` |
| 执行（仅在线模式，缺省 dry_run） | `apply_cm_change`、`manage_neighbor`、`reset_cell`、`rollback_change`、`create_ticket`、`advance_time` |

同一套工具有两种接入方式：进程内 `openai_tools()` + `call_tool()`（vLLM 的 OpenAI 兼容接口直接可用），
以及 MCP 服务：

```bash
pip install -e ".[mcp]"
adn-mcp --dataset data/sample                 # 离线只读，写工具不会暴露
adn-mcp --live --sites 200 --faults 10        # 在线仿真，可下发
```

### 专家知识库（`src/adn/kb/`、`src/adn/knowledge.py`）
35 段 Markdown：13 类故障的症状、证据、处置，KPI 与计数器定义，参数安全取值，多厂商差异。
检索用 BM25（中文二元组 + 英文词），零依赖、离线可用；以后可以叠加私有化的向量模型，接口不变。

### 模型部署（`deploy/`、`src/adn/llm.py`、`docs/models.md`）
- 选型：Qwen3.8-27B（Apache 2.0）。本地 4090 跑 AWQ 4-bit 量化版做开发，云上自租 48 GB 显卡跑官方 FP8 版做评测。
- `deploy/serve_local_4090.sh`、`deploy/serve_cloud.sh`：vLLM 启动脚本。
- `adn.llm.LLMClient`：只用标准库的 OpenAI 兼容客户端。`run_tool_loop()` 是工具调用循环，带写操作安全门钩子。
- `adn-llm-check`：模型服务起来后，一条命令验证对话和工具调用是否正常。

> 尚未验证：这个开发环境没有 GPU，vLLM 启动脚本和真实模型的工具调用没有实跑过。
> 工具调用循环目前是用脚本模型做的测试。详见 `docs/models.md` 的“尚未验证的事项”。

## 代码结构

```
src/adn/
  params.py      统一参数模型与取值范围校验
  topology.py    站点、小区、邻区、PCI 规划
  simulator.py   因果式 KPI 引擎与 CM/告警执行面
  faults.py      13 类故障：注入、真值、处置、是否修复的判定
  kpi.py         标准 KPI 公式
  vendors/       三家厂商的导出与解析
  ingest.py      多厂商归一化入口
  generate.py    数据集生成
  cli.py         adn-sim 命令行
  env.py         数据访问层（离线 / 在线）
  anomaly.py     KPI 劣化检测与起始时间估计
  tools.py       17 个 Agent 工具
  knowledge.py   知识库检索；kb/ 是知识文档
  mcp_server.py  MCP 服务
  llm.py         私有化模型客户端与工具调用循环
deploy/          vLLM 启动脚本
docs/models.md   模型选型与未验证事项
tests/           往返一致性、因果性、故障可检测性、可修复性、工具与闭环
```
