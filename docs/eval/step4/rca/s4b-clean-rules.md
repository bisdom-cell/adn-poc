# RCA 评测：s4b（clean）

- 诊断器：rules；决策器：template
- 网络：1311 个小区；评测时刻 2026-12-08T00:00:00+00:00；检测窗口 24 小时
- 观测扰动：无
- 正在发生的故障 22 个：检出 19 个，根因判对 18 个（故障级召回 82%）
- 事件 20 个：与真实故障有关的 19 个，判对 18 个（95%）；没有注入故障的 1 个，其中 1 个回答合理，0 个给出了错误根因
- 方案：判对的事件里 18/18 个方案能修好故障；安全门放行写操作 19 个，其中错误下发 0 个
- 处置覆盖：放行的动作全部执行后，22 个故障里有 18 个能被修好或派对单（一个事件里叠了两个故障时，一个方案可以同时处置两个）
- 派单：对口专业团队 7 张，转人工 2 张；结论不对但置信度达到自动下发门槛（0.7）的事件 0 个

## 按故障类型

| 故障类型 | 故障数 | 检出 | 根因判对 |
|---|---|---|---|
| 突发话务拥塞（congestion） | 4 | 3 | 2 |
| 切换过晚（ho_late） | 1 | 1 | 1 |
| 乒乓切换（ho_pingpong） | 2 | 2 | 2 |
| 邻区漏配（missing_neighbor） | 4 | 3 | 3 |
| 越区覆盖（overshoot） | 1 | 0 | 0 |
| PCI 冲突（pci_conflict） | 2 | 2 | 2 |
| 射频单元故障（rf_unit_failure） | 2 | 2 | 2 |
| 睡眠小区（sleeping_cell） | 1 | 1 | 1 |
| GNSS 时钟失步（sync_loss） | 1 | 1 | 1 |
| 传输链路闪断（transport_flap） | 1 | 1 | 1 |
| 上行外部干扰（ul_interference） | 1 | 1 | 1 |
| 天馈驻波比异常（vswr） | 2 | 2 | 2 |

## 逐个故障

| 故障 | 类型 | 根因小区 | 影响小区数 | 难题 | 检出 | 说对原因 | 第一轮处置的结局 |
|---|---|---|---|---|---|---|---|
| F001 | vswr | S0123-LTE-2 | 1 | - | 是 | 是 | 处置正确 |
| F002 | rf_unit_failure | S0148-NR-1 | 1 | - | 是 | 是 | 处置正确 |
| F003 | transport_flap | S0132-GSM-3 | 3 | - | 是 | 是 | 处置正确 |
| F004 | missing_neighbor | S0144-GSM-3 | 1 | - | 是 | 是 | 处置正确 |
| F005 | ul_interference | S0062-UMTS-2 | 1 | - | 是 | 是 | 处置正确 |
| F006 | ho_late | S0053-LTE-3 | 1 | - | 是 | 是 | 处置正确 |
| F007 | vswr | S0068-LTE-3 | 1 | - | 是 | 是 | 处置正确 |
| F008 | sync_loss | S0146-NR-2 | 3 | - | 是 | 是 | 处置正确 |
| F009 | sleeping_cell | S0086-LTE-2 | 1 | - | 是 | 是 | 处置正确 |
| F010 | pci_conflict | S0136-LTE-2 | 1 | - | 是 | 是 | 处置正确 |
| F011 | missing_neighbor | S0049-LTE-1 | 1 | - | 是 | 是 | 处置正确 |
| F012 | ho_pingpong | S0091-LTE-1 | 1 | - | 是 | 是 | 处置正确 |
| F013 | missing_neighbor | S0101-NR-1 | 1 | - | 是 | 是 | 处置正确 |
| F014 | congestion | S0022-LTE-2 | 1 | - | 是 | 是 | 处置正确 |
| F015 | congestion | S0018-LTE-1 | 1 | - | 是 | 是 | 处置正确 |
| F016 | pci_conflict | S0140-LTE-1 | 1 | - | 是 | 是 | 处置正确 |
| F017 | ho_pingpong | S0071-LTE-3 | 1 | - | 是 | 是 | 处置正确 |
| F018 | overshoot | S0055-NR-2 | 1 | - | 否 | 否 | 未立案 |
| F019 | congestion | S0006-LTE-2 | 1 | - | 是 | 否 | 转人工 |
| F020 | rf_unit_failure | S0060-LTE-2 | 1 | - | 是 | 是 | 处置正确 |
| F021 | congestion | S0012-NR-2 | 1 | - | 否 | 否 | 未立案 |
| F022 | missing_neighbor | S0137-LTE-1 | 1 | - | 否 | 否 | 未立案 |

## 逐个事件

| 事件 | 小区数 | 最严重小区 | 真值 | 诊断 | 置信度 | 结果 | 方案 | 安全门 |
|---|---|---|---|---|---|---|---|---|
| INC-120800-01 | 12 | S0106-NR-1 | sync_loss @ S0146-NR-2 | sync_loss @ S0146-NR-3 | 0.9 | 对 | 派单 field_maintenance | 放行 |
| INC-120800-02 | 3 | S0132-GSM-3 | transport_flap @ S0132-GSM-3 | transport_flap @ S0132-GSM-3 | 0.9 | 对 | 派单 transport | 放行 |
| INC-120800-03 | 7 | S0110-LTE-2 | pci_conflict @ S0140-LTE-1 | pci_conflict @ S0140-LTE-1 | 0.9 | 对 | S0140-LTE-1 pci=53 | 放行 |
| INC-120800-04 | 6 | S0136-LTE-2 | pci_conflict @ S0136-LTE-2 | pci_conflict @ S0136-LTE-2 | 0.9 | 对 | S0136-LTE-2 pci=55 | 放行 |
| INC-120800-05 | 1 | S0148-NR-1 | rf_unit_failure @ S0148-NR-1 | rf_unit_failure @ S0148-NR-1 | 0.95 | 对 | 派单 field_maintenance | 放行 |
| INC-120800-06 | 1 | S0062-UMTS-2 | ul_interference @ S0062-UMTS-2 | ul_interference @ S0062-UMTS-2 | 0.8 | 对 | 派单 interference_hunting | 放行 |
| INC-120800-07 | 1 | S0060-LTE-2 | rf_unit_failure @ S0060-LTE-2 | rf_unit_failure @ S0060-LTE-2 | 0.95 | 对 | 派单 field_maintenance | 放行 |
| INC-120800-08 | 1 | S0018-LTE-1 | congestion @ S0018-LTE-1 | congestion @ S0018-LTE-1 | 0.8 | 对 | S0018-LTE-1 mlb_enabled=True | 放行 |
| INC-120800-09 | 1 | S0022-LTE-2 | congestion @ S0022-LTE-2 | congestion @ S0022-LTE-2 | 0.8 | 对 | S0022-LTE-2 mlb_enabled=True | 放行 |
| INC-120800-10 | 1 | S0086-LTE-2 | sleeping_cell @ S0086-LTE-2 | sleeping_cell @ S0086-LTE-2 | 0.85 | 对 | 复位 S0086-LTE-2 | 放行 |
| INC-120800-11 | 1 | S0053-LTE-3 | ho_late @ S0053-LTE-3 | ho_late @ S0053-LTE-3 | 0.9 | 对 | S0053-LTE-3 a3_offset_db=3.0 | 放行 |
| INC-120800-12 | 1 | S0006-LTE-2 | congestion @ S0006-LTE-2 | unknown @ S0006-LTE-2 | 0.2 | 未判出 | 派单 optimization | 放行 |
| INC-120800-13 | 1 | S0091-LTE-1 | ho_pingpong @ S0091-LTE-1 | ho_pingpong @ S0091-LTE-1 | 0.9 | 对 | S0091-LTE-1 a3_offset_db=3.0；S0091-LTE-1 hysteresis_db=1.0 | 放行；放行 |
| INC-120800-14 | 1 | S0071-LTE-3 | ho_pingpong @ S0071-LTE-3 | ho_pingpong @ S0071-LTE-3 | 0.9 | 对 | S0071-LTE-3 a3_offset_db=3.0；S0071-LTE-3 hysteresis_db=1.0 | 放行；放行 |
| INC-120800-15 | 1 | S0068-LTE-3 | vswr @ S0068-LTE-3 | vswr @ S0068-LTE-3 | 0.9 | 对 | 派单 field_maintenance | 放行 |
| INC-120800-16 | 1 | S0101-NR-1 | missing_neighbor @ S0101-NR-1 | missing_neighbor @ S0101-NR-1 | 0.9 | 对 | S0101-NR-1 加邻区 S0116-NR-1；S0101-NR-1 加邻区 S0139-NR-2；S0101-NR-1 加邻区 S0116-NR-3 | 放行；放行；放行 |
| INC-120800-17 | 1 | S0049-LTE-1 | missing_neighbor @ S0049-LTE-1 | missing_neighbor @ S0049-LTE-1 | 0.9 | 对 | S0049-LTE-1 加邻区 S0041-LTE-1；S0049-LTE-1 加邻区 S0063-LTE-2；S0049-LTE-1 加邻区 S0083-LTE-3 | 放行；放行；放行 |
| INC-120800-18 | 1 | S0163-LTE-1 | 无注入故障 | unknown @ S0163-LTE-1 | 0.2 | 合理 | 派单 optimization | 放行 |
| INC-120800-19 | 1 | S0144-GSM-3 | missing_neighbor @ S0144-GSM-3 | missing_neighbor @ S0144-GSM-3 | 0.9 | 对 | S0144-GSM-3 加邻区 S0111-GSM-3；S0144-GSM-3 加邻区 S0180-GSM-1；S0144-GSM-3 加邻区 S0180-GSM-3 | 放行；放行；放行 |
| INC-120800-20 | 1 | S0123-LTE-2 | vswr @ S0123-LTE-2 | vswr @ S0123-LTE-2 | 0.9 | 对 | 派单 field_maintenance | 放行 |

## 诊断说明

- **INC-120800-01**（sync_loss）：站点 S0146 GNSS 失步，干扰周边 NR 小区
  - 站点 S0146 有活动的时钟失步告警，首次出现于 2026-12-05T10:45:00+00:00
  - 周边 12 个 NR 小区同时出现 CQI 下降或底噪抬升
- **INC-120800-02**（transport_flap）：站点 S0132 传输链路闪断
  - 站点 S0132 传输链路告警反复出现 646 次（2026-12-04T00:02:39+00:00 至 2026-12-07T23:55:11+00:00）
  - 同站 3 个小区间歇性不可用
- **INC-120800-03**（pci_conflict）：S0140-LTE-1 PCI 冲突
  - S0110-LTE-2 与 S0140-LTE-1 使用相同 PCI 26
  - S0140-LTE-1 的 PCI 在 2026-12-06T09:30:00+00:00 被改为 26
- **INC-120800-04**（pci_conflict）：S0136-LTE-2 PCI 冲突
  - S0136-LTE-2 与 S0167-LTE-1 使用相同 PCI 315
  - S0136-LTE-2 的 PCI 在 2026-12-05T16:15:00+00:00 被改为 315
- **INC-120800-05**（rf_unit_failure）：S0148-NR-1 射频单元故障，小区退服
  - S0148-NR-1 有活动的射频单元故障告警，首次出现于 2026-12-03T19:30:00+00:00
  - 小区可用率 0.0
- **INC-120800-06**（ul_interference）：S0062-UMTS-2 上行外部干扰
  - S0062-UMTS-2 上行底噪从 -116.375 dBm 抬升到 -102.7833 dBm
  - 没有告警，也没有相关配置变更
- **INC-120800-07**（rf_unit_failure）：S0060-LTE-2 射频单元故障，小区退服
  - S0060-LTE-2 有活动的射频单元故障告警，首次出现于 2026-12-07T11:15:00+00:00
  - 小区可用率 0.4688
- **INC-120800-08**（congestion）：S0018-LTE-1 突发话务拥塞
  - S0018-LTE-1 平均用户数从 42.1395 升到 121.1174
  - PRB 利用率从 36.8961 升到 79.1887，负载均衡 MLB 未开启
- **INC-120800-09**（congestion）：S0022-LTE-2 突发话务拥塞
  - S0022-LTE-2 平均用户数从 35.6101 升到 101.2705
  - PRB 利用率从 34.3889 升到 76.8309，负载均衡 MLB 未开启
- **INC-120800-10**（sleeping_cell）：S0086-LTE-2 睡眠小区
  - S0086-LTE-2 平均用户数从 20.6183 降到 0.0
  - 可用率仍为 1.0，没有任何业务相关告警
- **INC-120800-11**（ho_late）：S0053-LTE-3 切换门限过高，切换过晚
  - S0053-LTE-3 A3 偏置加迟滞为 11.0 dB，典型值 4.0 dB
  - 该参数在 2026-12-04T23:45:00+00:00 被修改
- **INC-120800-12**（unknown）：规则无法判断根因
  - 已有规则都不匹配
- **INC-120800-13**（ho_pingpong）：S0091-LTE-1 切换门限过低，乒乓切换
  - S0091-LTE-1 A3 偏置加迟滞只有 -1.0 dB，典型值 4.0 dB
  - 该参数在 2026-12-05T22:45:00+00:00 被修改
- **INC-120800-14**（ho_pingpong）：S0071-LTE-3 切换门限过低，乒乓切换
  - S0071-LTE-3 A3 偏置加迟滞只有 -1.0 dB，典型值 4.0 dB
  - 该参数在 2026-12-06T18:00:00+00:00 被修改
- **INC-120800-15**（vswr）：S0068-LTE-3 天馈驻波比异常
  - S0068-LTE-3 有活动的驻波告警，首次出现于 2026-12-05T10:15:00+00:00
  - 覆盖收缩：RRC 成功率或 CQI 下降，功率参数没有变更
- **INC-120800-16**（missing_neighbor）：S0101-NR-1 邻区漏配
  - S0101-NR-1 在 2026-12-06T03:00:00+00:00 被删除了 3 条邻区关系：S0116-NR-1、S0139-NR-2、S0116-NR-3
  - 之后出现劣化：drop_rate 0.0047→0.0303
- **INC-120800-17**（missing_neighbor）：S0049-LTE-1 邻区漏配
  - S0049-LTE-1 在 2026-12-05T20:30:00+00:00 被删除了 3 条邻区关系：S0041-LTE-1、S0063-LTE-2、S0083-LTE-3
  - 之后出现劣化：drop_rate 0.0064→0.0279
- **INC-120800-18**（unknown）：规则无法判断根因
  - 已有规则都不匹配
- **INC-120800-19**（missing_neighbor）：S0144-GSM-3 邻区漏配
  - S0144-GSM-3 在 2026-12-04T05:30:00+00:00 被删除了 3 条邻区关系：S0111-GSM-3、S0180-GSM-1、S0180-GSM-3
  - 之后出现劣化：drop_rate 0.0093→0.0254
- **INC-120800-20**（vswr）：S0123-LTE-2 天馈驻波比异常
  - S0123-LTE-2 有活动的驻波告警，首次出现于 2026-12-03T08:30:00+00:00
  - 覆盖收缩：RRC 成功率或 CQI 下降，功率参数没有变更
