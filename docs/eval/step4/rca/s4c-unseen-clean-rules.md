# RCA 评测：s4c-unseen（clean）

- 诊断器：rules；决策器：template
- 网络：1296 个小区；评测时刻 2026-12-08T00:00:00+00:00；检测窗口 24 小时
- 观测扰动：无
- 正在发生的故障 25 个：检出 22 个，根因判对 12 个（故障级召回 48%）
- 事件 21 个：与真实故障有关的 20 个，判对 12 个（60%）；没有注入故障的 1 个，其中 1 个回答合理，0 个给出了错误根因
- 方案：判对的事件里 12/12 个方案能修好故障；安全门放行写操作 9 个，其中错误下发 0 个
- 处置覆盖：放行的动作全部执行后，25 个故障里有 15 个能被修好或派对单（一个事件里叠了两个故障时，一个方案可以同时处置两个）
- 派单：对口专业团队 6 张，转人工 9 张；结论不对但置信度达到自动下发门槛（0.7）的事件 0 个

## 按故障类型

| 故障类型 | 故障数 | 检出 | 根因判对 |
|---|---|---|---|
| backhaul_congestion（backhaul_congestion） | 3 | 3 | 0 |
| cell_locked（cell_locked） | 3 | 3 | 0 |
| cio_misconfig（cio_misconfig） | 3 | 3 | 0 |
| 突发话务拥塞（congestion） | 1 | 0 | 0 |
| 切换过晚（ho_late） | 1 | 1 | 1 |
| 乒乓切换（ho_pingpong） | 2 | 1 | 1 |
| 邻区漏配（missing_neighbor） | 1 | 1 | 1 |
| 越区覆盖（overshoot） | 1 | 0 | 0 |
| PCI 冲突（pci_conflict） | 1 | 1 | 1 |
| 射频单元故障（rf_unit_failure） | 1 | 1 | 1 |
| 睡眠小区（sleeping_cell） | 1 | 1 | 1 |
| GNSS 时钟失步（sync_loss） | 2 | 2 | 2 |
| 传输链路闪断（transport_flap） | 2 | 2 | 1 |
| 发射功率过低（tx_power_drop） | 1 | 1 | 1 |
| 上行外部干扰（ul_interference） | 1 | 1 | 1 |
| 天馈驻波比异常（vswr） | 1 | 1 | 1 |

## 按难题分组

| 分组 | 故障数 | 检出 | 说对原因 | 处置正确 | 被同事件的另一个故障盖住 | 转人工 | 没有有效动作 | 派错团队 | 错误下发 | 未立案 |
|---|---|---|---|---|---|---|---|---|---|---|
| 全部故障 | 25 | 22 | 12 | 15 | 1 | 6 | 0 | 0 | 0 | 3 |
| 分类表内的故障 | 16 | 13 | 12 | 12 | 1 | 0 | 0 | 0 | 0 | 3 |
| 没见过的故障 | 9 | 9 | 0 | 3 | 0 | 6 | 0 | 0 | 0 | 0 |
| 没有附加难题的故障 | 16 | 13 | 12 | 12 | 1 | 0 | 0 | 0 | 0 | 3 |

## 逐个故障

| 故障 | 类型 | 根因小区 | 影响小区数 | 难题 | 检出 | 说对原因 | 第一轮处置的结局 |
|---|---|---|---|---|---|---|---|
| F001 | cio_misconfig | S0133-LTE-3 | 1 | 没见过的故障 | 是 | 否 | 转人工 |
| F002 | tx_power_drop | S0110-LTE-1 | 1 | - | 是 | 是 | 处置正确 |
| F003 | cell_locked | S0020-LTE-3 | 1 | 没见过的故障 | 是 | 否 | 处置正确 |
| F004 | sync_loss | S0059-NR-1 | 3 | - | 是 | 是 | 处置正确 |
| F005 | pci_conflict | S0054-NR-2 | 1 | - | 是 | 是 | 处置正确 |
| F006 | cio_misconfig | S0096-LTE-2 | 1 | 没见过的故障 | 是 | 否 | 转人工 |
| F007 | backhaul_congestion | S0042-LTE-2 | 3 | 没见过的故障 | 是 | 否 | 转人工 |
| F008 | cell_locked | S0112-LTE-3 | 1 | 没见过的故障 | 是 | 否 | 处置正确 |
| F009 | ho_late | S0107-LTE-1 | 1 | - | 是 | 是 | 处置正确 |
| F010 | sync_loss | S0030-NR-2 | 3 | - | 是 | 是 | 处置正确 |
| F011 | ul_interference | S0119-UMTS-3 | 1 | - | 是 | 是 | 处置正确 |
| F012 | missing_neighbor | S0115-LTE-3 | 1 | - | 是 | 是 | 处置正确 |
| F013 | cio_misconfig | S0105-LTE-1 | 1 | 没见过的故障 | 是 | 否 | 转人工 |
| F014 | rf_unit_failure | S0008-LTE-1 | 1 | - | 是 | 是 | 处置正确 |
| F015 | sleeping_cell | S0063-UMTS-3 | 1 | - | 是 | 是 | 处置正确 |
| F016 | vswr | S0033-LTE-2 | 1 | - | 是 | 是 | 处置正确 |
| F017 | ho_pingpong | S0098-NR-1 | 1 | - | 是 | 是 | 处置正确 |
| F018 | cell_locked | S0101-LTE-1 | 1 | 没见过的故障 | 是 | 否 | 处置正确 |
| F019 | backhaul_congestion | S0056-LTE-3 | 3 | 没见过的故障 | 是 | 否 | 转人工 |
| F020 | backhaul_congestion | S0091-LTE-3 | 3 | 没见过的故障 | 是 | 否 | 转人工 |
| F021 | transport_flap | S0085-LTE-2 | 3 | - | 是 | 是 | 处置正确 |
| F022 | overshoot | S0089-NR-1 | 1 | - | 否 | 否 | 未立案 |
| F023 | congestion | S0007-NR-2 | 1 | - | 否 | 否 | 未立案 |
| F024 | transport_flap | S0031-LTE-2 | 3 | - | 是 | 否 | 被同事件的另一个故障盖住 |
| F025 | ho_pingpong | S0062-NR-3 | 1 | - | 否 | 否 | 未立案 |

## 逐个事件

| 事件 | 小区数 | 最严重小区 | 真值 | 诊断 | 置信度 | 结果 | 方案 | 安全门 |
|---|---|---|---|---|---|---|---|---|
| INC-120800-01 | 27 | S0017-NR-2 | sync_loss @ S0030-NR-2 | sync_loss @ S0030-NR-1 | 0.9 | 对 | 派单 field_maintenance | 放行 |
| INC-120800-02 | 21 | S0078-NR-3 | sync_loss @ S0059-NR-1 | sync_loss @ S0059-NR-1 | 0.9 | 对 | 派单 field_maintenance | 放行 |
| INC-120800-03 | 5 | S0060-NR-1 | pci_conflict @ S0054-NR-2 | pci_conflict @ S0054-NR-2 | 0.9 | 对 | S0054-NR-2 pci=728 | 放行 |
| INC-120800-04 | 1 | S0008-LTE-1 | rf_unit_failure @ S0008-LTE-1 | rf_unit_failure @ S0008-LTE-1 | 0.95 | 对 | 派单 field_maintenance | 放行 |
| INC-120800-05 | 1 | S0020-LTE-3 | cell_locked @ S0020-LTE-3 | unknown @ S0020-LTE-3 | 0.2 | 未判出（分类表之外） | 派单 optimization | 放行 |
| INC-120800-06 | 1 | S0101-LTE-1 | cell_locked @ S0101-LTE-1 | unknown @ S0101-LTE-1 | 0.2 | 未判出（分类表之外） | 派单 optimization | 放行 |
| INC-120800-07 | 1 | S0112-LTE-3 | cell_locked @ S0112-LTE-3 | unknown @ S0112-LTE-3 | 0.2 | 未判出（分类表之外） | 派单 optimization | 放行 |
| INC-120800-08 | 6 | S0056-LTE-1 | backhaul_congestion @ S0056-LTE-3 | unknown @ S0056-LTE-1 | 0.2 | 未判出（分类表之外） | 派单 optimization | 放行 |
| INC-120800-09 | 6 | S0085-LTE-3 | transport_flap @ S0085-LTE-2 | transport_flap @ S0085-LTE-3 | 0.9 | 对 | 派单 transport | 放行 |
| INC-120800-10 | 1 | S0119-UMTS-3 | ul_interference @ S0119-UMTS-3 | ul_interference @ S0119-UMTS-3 | 0.8 | 对 | 派单 interference_hunting | 放行 |
| INC-120800-11 | 1 | S0063-UMTS-3 | sleeping_cell @ S0063-UMTS-3 | sleeping_cell @ S0063-UMTS-3 | 0.85 | 对 | 复位 S0063-UMTS-3 | 放行 |
| INC-120800-12 | 1 | S0110-LTE-1 | tx_power_drop @ S0110-LTE-1 | tx_power_drop @ S0110-LTE-1 | 0.9 | 对 | S0110-LTE-1 tx_power_dbm=46.0 | 放行 |
| INC-120800-13 | 1 | S0107-LTE-1 | ho_late @ S0107-LTE-1 | ho_late @ S0107-LTE-1 | 0.9 | 对 | S0107-LTE-1 a3_offset_db=3.0 | 放行 |
| INC-120800-14 | 3 | S0042-LTE-3 | backhaul_congestion @ S0042-LTE-2 | unknown @ S0042-LTE-3 | 0.2 | 未判出（分类表之外） | 派单 optimization | 放行 |
| INC-120800-15 | 1 | S0096-LTE-2 | cio_misconfig @ S0096-LTE-2 | unknown @ S0096-LTE-2 | 0.2 | 未判出（分类表之外） | 派单 optimization | 放行 |
| INC-120800-16 | 1 | S0133-LTE-3 | cio_misconfig @ S0133-LTE-3 | unknown @ S0133-LTE-3 | 0.2 | 未判出（分类表之外） | 派单 optimization | 放行 |
| INC-120800-17 | 1 | S0098-NR-1 | ho_pingpong @ S0098-NR-1 | ho_pingpong @ S0098-NR-1 | 0.9 | 对 | S0098-NR-1 a3_offset_db=3.0；S0098-NR-1 hysteresis_db=1.0 | 放行；放行 |
| INC-120800-18 | 1 | S0105-LTE-1 | cio_misconfig @ S0105-LTE-1 | unknown @ S0105-LTE-1 | 0.2 | 未判出（分类表之外） | 派单 optimization | 放行 |
| INC-120800-19 | 1 | S0033-LTE-2 | vswr @ S0033-LTE-2 | vswr @ S0033-LTE-2 | 0.9 | 对 | 派单 field_maintenance | 放行 |
| INC-120800-20 | 1 | S0115-LTE-3 | missing_neighbor @ S0115-LTE-3 | missing_neighbor @ S0115-LTE-3 | 0.9 | 对 | S0115-LTE-3 加邻区 S0199-LTE-1；S0115-LTE-3 加邻区 S0148-LTE-1；S0115-LTE-3 加邻区 S0156-LTE-2 | 放行；放行；放行 |
| INC-120800-21 | 1 | S0152-LTE-1 | 无注入故障 | unknown @ S0152-LTE-1 | 0.2 | 合理 | 派单 optimization | 放行 |

## 诊断说明

- **INC-120800-01**（sync_loss）：站点 S0030 GNSS 失步，干扰周边 NR 小区
  - 站点 S0030 有活动的时钟失步告警，首次出现于 2026-12-04T21:00:00+00:00
  - 周边 27 个 NR 小区同时出现 CQI 下降或底噪抬升
- **INC-120800-02**（sync_loss）：站点 S0059 GNSS 失步，干扰周边 NR 小区
  - 站点 S0059 有活动的时钟失步告警，首次出现于 2026-12-03T22:15:00+00:00
  - 周边 21 个 NR 小区同时出现 CQI 下降或底噪抬升
- **INC-120800-03**（pci_conflict）：S0054-NR-2 PCI 冲突
  - S0060-NR-1 与 S0054-NR-2 使用相同 PCI 760
  - S0054-NR-2 的 PCI 在 2026-12-04T05:45:00+00:00 被改为 760
- **INC-120800-04**（rf_unit_failure）：S0008-LTE-1 射频单元故障，小区退服
  - S0008-LTE-1 有活动的射频单元故障告警，首次出现于 2026-12-05T16:00:00+00:00
  - 小区可用率 0.0
- **INC-120800-05**（unknown）：规则无法判断根因
  - 已有规则都不匹配
- **INC-120800-06**（unknown）：规则无法判断根因
  - 已有规则都不匹配
- **INC-120800-07**（unknown）：规则无法判断根因
  - 已有规则都不匹配
- **INC-120800-08**（unknown）：规则无法判断根因
  - 已有规则都不匹配
- **INC-120800-09**（transport_flap）：站点 S0085 传输链路闪断
  - 站点 S0085 传输链路告警反复出现 79 次（2026-12-07T09:31:58+00:00 至 2026-12-07T23:40:21+00:00）
  - 同站 3 个小区间歇性不可用
- **INC-120800-10**（ul_interference）：S0119-UMTS-3 上行外部干扰
  - S0119-UMTS-3 上行底噪从 -116.2667 dBm 抬升到 -105.0917 dBm
  - 没有告警，也没有相关配置变更
- **INC-120800-11**（sleeping_cell）：S0063-UMTS-3 睡眠小区
  - S0063-UMTS-3 平均用户数从 6.619 降到 0.0
  - 可用率仍为 1.0，没有任何业务相关告警
- **INC-120800-12**（tx_power_drop）：S0110-LTE-1 发射功率过低
  - S0110-LTE-1 发射功率 39.0 dBm，典型值 46.0 dBm
  - 该参数在 2026-12-03T03:45:00+00:00 被修改
- **INC-120800-13**（ho_late）：S0107-LTE-1 切换门限过高，切换过晚
  - S0107-LTE-1 A3 偏置加迟滞为 11.0 dB，典型值 4.0 dB
  - 该参数在 2026-12-04T18:15:00+00:00 被修改
- **INC-120800-14**（unknown）：规则无法判断根因
  - 已有规则都不匹配
- **INC-120800-15**（unknown）：规则无法判断根因
  - 已有规则都不匹配
- **INC-120800-16**（unknown）：规则无法判断根因
  - 已有规则都不匹配
- **INC-120800-17**（ho_pingpong）：S0098-NR-1 切换门限过低，乒乓切换
  - S0098-NR-1 A3 偏置加迟滞只有 -1.0 dB，典型值 4.0 dB
  - 该参数在 2026-12-06T03:15:00+00:00 被修改
- **INC-120800-18**（unknown）：规则无法判断根因
  - 已有规则都不匹配
- **INC-120800-19**（vswr）：S0033-LTE-2 天馈驻波比异常
  - S0033-LTE-2 有活动的驻波告警，首次出现于 2026-12-06T00:30:00+00:00
  - 覆盖收缩：RRC 成功率或 CQI 下降，功率参数没有变更
- **INC-120800-20**（missing_neighbor）：S0115-LTE-3 邻区漏配
  - S0115-LTE-3 在 2026-12-05T03:30:00+00:00 被删除了 3 条邻区关系：S0199-LTE-1、S0148-LTE-1、S0156-LTE-2
  - 之后出现劣化：drop_rate 0.0058→0.0298
- **INC-120800-21**（unknown）：规则无法判断根因
  - 已有规则都不匹配
