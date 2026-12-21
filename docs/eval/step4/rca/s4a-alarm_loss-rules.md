# RCA 评测：s4a（alarm_loss）

- 诊断器：rules；决策器：template
- 网络：1332 个小区；评测时刻 2026-12-08T00:00:00+00:00；检测窗口 24 小时
- 观测扰动：100% 的站点硬件、传输、时钟告警采集不到
- 正在发生的故障 20 个：检出 20 个，根因判对 13 个（故障级召回 65%）
- 事件 17 个：与真实故障有关的 17 个，判对 13 个（76%）；没有注入故障的 0 个，其中 0 个回答合理，0 个给出了错误根因
- 方案：判对的事件里 13/13 个方案能修好故障；安全门放行写操作 15 个，其中错误下发 0 个
- 处置覆盖：放行的动作全部执行后，20 个故障里有 13 个能被修好或派对单（一个事件里叠了两个故障时，一个方案可以同时处置两个）
- 派单：对口专业团队 2 张，转人工 4 张；结论不对但置信度达到自动下发门槛（0.7）的事件 0 个

## 按故障类型

| 故障类型 | 故障数 | 检出 | 根因判对 |
|---|---|---|---|
| 突发话务拥塞（congestion） | 1 | 1 | 1 |
| 切换过晚（ho_late） | 2 | 2 | 2 |
| 邻区漏配（missing_neighbor） | 2 | 2 | 2 |
| 越区覆盖（overshoot） | 1 | 1 | 1 |
| PCI 冲突（pci_conflict） | 1 | 1 | 1 |
| 射频单元故障（rf_unit_failure） | 1 | 1 | 0 |
| 睡眠小区（sleeping_cell） | 1 | 1 | 1 |
| GNSS 时钟失步（sync_loss） | 1 | 1 | 0 |
| 传输链路闪断（transport_flap） | 2 | 2 | 0 |
| 发射功率过低（tx_power_drop） | 3 | 3 | 3 |
| 上行外部干扰（ul_interference） | 3 | 3 | 2 |
| 天馈驻波比异常（vswr） | 2 | 2 | 0 |

## 逐个故障

| 故障 | 类型 | 根因小区 | 影响小区数 | 难题 | 检出 | 说对原因 | 第一轮处置的结局 |
|---|---|---|---|---|---|---|---|
| F001 | rf_unit_failure | S0143-UMTS-3 | 1 | - | 是 | 否 | 转人工 |
| F002 | sync_loss | S0050-NR-1 | 3 | - | 是 | 否 | 被同事件的另一个故障盖住 |
| F003 | overshoot | S0090-LTE-1 | 1 | - | 是 | 是 | 处置正确 |
| F004 | pci_conflict | S0042-LTE-2 | 1 | - | 是 | 是 | 处置正确 |
| F005 | vswr | S0144-LTE-3 | 1 | - | 是 | 否 | 转人工 |
| F006 | tx_power_drop | S0070-LTE-2 | 1 | - | 是 | 是 | 处置正确 |
| F007 | vswr | S0052-UMTS-3 | 1 | - | 是 | 否 | 转人工 |
| F008 | ul_interference | S0013-NR-3 | 1 | - | 是 | 否 | 被同事件的另一个故障盖住 |
| F009 | ho_late | S0077-LTE-3 | 1 | - | 是 | 是 | 处置正确 |
| F010 | sleeping_cell | S0087-NR-2 | 1 | - | 是 | 是 | 处置正确 |
| F011 | missing_neighbor | S0076-UMTS-1 | 1 | - | 是 | 是 | 处置正确 |
| F012 | ul_interference | S0065-NR-1 | 1 | - | 是 | 是 | 处置正确 |
| F013 | missing_neighbor | S0051-LTE-3 | 1 | - | 是 | 是 | 处置正确 |
| F014 | tx_power_drop | S0129-NR-3 | 1 | - | 是 | 是 | 处置正确 |
| F015 | transport_flap | S0006-NR-1 | 3 | - | 是 | 否 | 被同事件的另一个故障盖住 |
| F016 | ho_late | S0095-LTE-2 | 1 | - | 是 | 是 | 处置正确 |
| F017 | congestion | S0012-LTE-2 | 1 | - | 是 | 是 | 处置正确 |
| F018 | tx_power_drop | S0071-NR-3 | 1 | - | 是 | 是 | 处置正确 |
| F019 | transport_flap | S0101-LTE-1 | 3 | - | 是 | 否 | 转人工 |
| F020 | ul_interference | S0130-LTE-1 | 1 | - | 是 | 是 | 处置正确 |

## 逐个事件

| 事件 | 小区数 | 最严重小区 | 真值 | 诊断 | 置信度 | 结果 | 方案 | 安全门 |
|---|---|---|---|---|---|---|---|---|
| INC-120800-01 | 32 | S0023-NR-3 | tx_power_drop @ S0071-NR-3 | tx_power_drop @ S0071-NR-3 | 0.9 | 对 | S0071-NR-3 tx_power_dbm=49.0 | 放行 |
| INC-120800-02 | 9 | S0042-LTE-2 | pci_conflict @ S0042-LTE-2 | pci_conflict @ S0042-LTE-2 | 0.9 | 对 | S0042-LTE-2 pci=198 | 放行 |
| INC-120800-03 | 1 | S0143-UMTS-3 | rf_unit_failure @ S0143-UMTS-3 | unknown @ S0143-UMTS-3 | 0.2 | 未判出 | 派单 optimization | 放行 |
| INC-120800-04 | 3 | S0101-LTE-2 | transport_flap @ S0101-LTE-1 | unknown @ S0101-LTE-2 | 0.2 | 未判出 | 派单 optimization | 放行 |
| INC-120800-05 | 1 | S0012-LTE-2 | congestion @ S0012-LTE-2 | congestion @ S0012-LTE-2 | 0.8 | 对 | S0012-LTE-2 mlb_enabled=True | 放行 |
| INC-120800-06 | 1 | S0065-NR-1 | ul_interference @ S0065-NR-1 | ul_interference @ S0065-NR-1 | 0.8 | 对 | 派单 interference_hunting | 放行 |
| INC-120800-07 | 1 | S0087-NR-2 | sleeping_cell @ S0087-NR-2 | sleeping_cell @ S0087-NR-2 | 0.85 | 对 | 复位 S0087-NR-2 | 放行 |
| INC-120800-08 | 1 | S0129-NR-3 | tx_power_drop @ S0129-NR-3 | tx_power_drop @ S0129-NR-3 | 0.9 | 对 | S0129-NR-3 tx_power_dbm=49.0 | 放行 |
| INC-120800-09 | 1 | S0130-LTE-1 | ul_interference @ S0130-LTE-1 | ul_interference @ S0130-LTE-1 | 0.8 | 对 | 派单 interference_hunting | 放行 |
| INC-120800-10 | 1 | S0095-LTE-2 | ho_late @ S0095-LTE-2 | ho_late @ S0095-LTE-2 | 0.9 | 对 | S0095-LTE-2 a3_offset_db=3.0 | 放行 |
| INC-120800-11 | 1 | S0070-LTE-2 | tx_power_drop @ S0070-LTE-2 | tx_power_drop @ S0070-LTE-2 | 0.9 | 对 | S0070-LTE-2 tx_power_dbm=46.0 | 放行 |
| INC-120800-12 | 1 | S0052-UMTS-3 | vswr @ S0052-UMTS-3 | unknown @ S0052-UMTS-3 | 0.2 | 未判出 | 派单 optimization | 放行 |
| INC-120800-13 | 1 | S0144-LTE-3 | vswr @ S0144-LTE-3 | unknown @ S0144-LTE-3 | 0.2 | 未判出 | 派单 optimization | 放行 |
| INC-120800-14 | 1 | S0077-LTE-3 | ho_late @ S0077-LTE-3 | ho_late @ S0077-LTE-3 | 0.9 | 对 | S0077-LTE-3 a3_offset_db=3.0 | 放行 |
| INC-120800-15 | 1 | S0076-UMTS-1 | missing_neighbor @ S0076-UMTS-1 | missing_neighbor @ S0076-UMTS-1 | 0.9 | 对 | S0076-UMTS-1 加邻区 S0048-UMTS-3；S0076-UMTS-1 加邻区 S0048-UMTS-2；S0076-UMTS-1 加邻区 S0033-UMTS-3 | 放行；放行；放行 |
| INC-120800-16 | 1 | S0051-LTE-3 | missing_neighbor @ S0051-LTE-3 | missing_neighbor @ S0051-LTE-3 | 0.9 | 对 | S0051-LTE-3 加邻区 S0031-LTE-3；S0051-LTE-3 加邻区 S0061-LTE-1；S0051-LTE-3 加邻区 S0032-LTE-1 | 放行；放行；放行 |
| INC-120800-17 | 1 | S0090-LTE-1 | overshoot @ S0090-LTE-1 | overshoot @ S0090-LTE-1 | 0.9 | 对 | S0090-LTE-1 e_tilt_deg=6.0 | 放行 |

## 诊断说明

- **INC-120800-01**（tx_power_drop）：S0071-NR-3 发射功率过低
  - S0071-NR-3 发射功率 43.0 dBm，典型值 49.0 dBm
  - 该参数在 2026-12-07T00:00:00+00:00 被修改
- **INC-120800-02**（pci_conflict）：S0042-LTE-2 PCI 冲突
  - S0042-LTE-2 与 S0055-LTE-3 使用相同 PCI 63
  - S0042-LTE-2 的 PCI 在 2026-12-04T23:45:00+00:00 被改为 63
- **INC-120800-03**（unknown）：规则无法判断根因
  - 已有规则都不匹配
- **INC-120800-04**（unknown）：规则无法判断根因
  - 已有规则都不匹配
- **INC-120800-05**（congestion）：S0012-LTE-2 突发话务拥塞
  - S0012-LTE-2 平均用户数从 42.0039 升到 134.0696
  - PRB 利用率从 38.7022 升到 80.8188，负载均衡 MLB 未开启
- **INC-120800-06**（ul_interference）：S0065-NR-1 上行外部干扰
  - S0065-NR-1 上行底噪从 -116.2542 dBm 抬升到 -107.2167 dBm
  - 没有告警，也没有相关配置变更
- **INC-120800-07**（sleeping_cell）：S0087-NR-2 睡眠小区
  - S0087-NR-2 平均用户数从 13.8659 降到 0.0
  - 可用率仍为 1.0，没有任何业务相关告警
- **INC-120800-08**（tx_power_drop）：S0129-NR-3 发射功率过低
  - S0129-NR-3 发射功率 41.0 dBm，典型值 49.0 dBm
  - 该参数在 2026-12-06T07:45:00+00:00 被修改
- **INC-120800-09**（ul_interference）：S0130-LTE-1 上行外部干扰
  - S0130-LTE-1 上行底噪从 -116.275 dBm 抬升到 -102.4 dBm
  - 没有告警，也没有相关配置变更
- **INC-120800-10**（ho_late）：S0095-LTE-2 切换门限过高，切换过晚
  - S0095-LTE-2 A3 偏置加迟滞为 11.0 dB，典型值 4.0 dB
  - 该参数在 2026-12-06T19:30:00+00:00 被修改
- **INC-120800-11**（tx_power_drop）：S0070-LTE-2 发射功率过低
  - S0070-LTE-2 发射功率 40.0 dBm，典型值 46.0 dBm
  - 该参数在 2026-12-05T07:15:00+00:00 被修改
- **INC-120800-12**（unknown）：规则无法判断根因
  - 已有规则都不匹配
- **INC-120800-13**（unknown）：规则无法判断根因
  - 已有规则都不匹配
- **INC-120800-14**（ho_late）：S0077-LTE-3 切换门限过高，切换过晚
  - S0077-LTE-3 A3 偏置加迟滞为 9.0 dB，典型值 4.0 dB
  - 该参数在 2026-12-05T17:00:00+00:00 被修改
- **INC-120800-15**（missing_neighbor）：S0076-UMTS-1 邻区漏配
  - S0076-UMTS-1 在 2026-12-05T20:15:00+00:00 被删除了 3 条邻区关系：S0048-UMTS-3、S0048-UMTS-2、S0033-UMTS-3
  - 之后出现劣化：drop_rate 0.0052→0.0303
- **INC-120800-16**（missing_neighbor）：S0051-LTE-3 邻区漏配
  - S0051-LTE-3 在 2026-12-06T03:45:00+00:00 被删除了 3 条邻区关系：S0031-LTE-3、S0061-LTE-1、S0032-LTE-1
  - 之后出现劣化：drop_rate 0.0067→0.0279
- **INC-120800-17**（overshoot）：S0090-LTE-1 下倾角过小，越区覆盖
  - S0090-LTE-1 下倾角 0.0 度，典型值 6.0 度
  - 该参数在 2026-12-04T16:00:00+00:00 被修改
