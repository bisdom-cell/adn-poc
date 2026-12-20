# RCA 评测：evalA

- 诊断器：rules；决策器：template
- 网络：1296 个小区；评测时刻 2026-12-08T00:00:00+00:00；检测窗口 24 小时
- 正在发生的故障 22 个：检出 22 个，根因判对 21 个（故障级召回 96%）
- 事件 26 个：与真实故障有关的 24 个，判对 24 个（100%）；没有注入故障的 2 个，其中 2 个回答合理，0 个给出了错误根因
- 方案：判对的事件里 24/24 个方案能修好故障；安全门放行写操作 17 个，其中错误下发 0 个
- 处置覆盖：放行的动作全部执行后，22 个故障里有 21 个能被修好或派对单（一个事件里叠了两个故障时，一个方案可以同时处置两个）

## 按故障类型

| 故障类型 | 故障数 | 检出 | 根因判对 |
|---|---|---|---|
| 突发话务拥塞（congestion） | 4 | 4 | 3 |
| 切换过晚（ho_late） | 1 | 1 | 1 |
| 乒乓切换（ho_pingpong） | 1 | 1 | 1 |
| 邻区漏配（missing_neighbor） | 1 | 1 | 1 |
| 越区覆盖（overshoot） | 2 | 2 | 2 |
| PCI 冲突（pci_conflict） | 1 | 1 | 1 |
| 射频单元故障（rf_unit_failure） | 2 | 2 | 2 |
| 睡眠小区（sleeping_cell） | 3 | 3 | 3 |
| GNSS 时钟失步（sync_loss） | 2 | 2 | 2 |
| 发射功率过低（tx_power_drop） | 1 | 1 | 1 |
| 上行外部干扰（ul_interference） | 2 | 2 | 2 |
| 天馈驻波比异常（vswr） | 2 | 2 | 2 |

## 逐个事件

| 事件 | 小区数 | 最严重小区 | 真值 | 诊断 | 置信度 | 结果 | 方案 | 安全门 |
|---|---|---|---|---|---|---|---|---|
| INC-120800-01 | 24 | S0058-NR-1 | sync_loss @ S0082-NR-3 | sync_loss @ S0082-NR-2 | 0.9 | 对 | 派单 field_maintenance | 放行 |
| INC-120800-02 | 9 | S0069-NR-2 | sync_loss @ S0043-NR-3 | sync_loss @ S0043-NR-2 | 0.9 | 对 | 派单 field_maintenance | 放行 |
| INC-120800-03 | 7 | S0037-NR-1 | pci_conflict @ S0037-NR-1 | pci_conflict @ S0037-NR-1 | 0.9 | 对 | S0037-NR-1 pci=609 | 放行 |
| INC-120800-04 | 1 | S0049-UMTS-2 | rf_unit_failure @ S0049-UMTS-2 | rf_unit_failure @ S0049-UMTS-2 | 0.95 | 对 | 派单 field_maintenance | 放行 |
| INC-120800-05 | 1 | S0118-LTE-3 | rf_unit_failure @ S0118-LTE-3 | rf_unit_failure @ S0118-LTE-3 | 0.95 | 对 | 派单 field_maintenance | 放行 |
| INC-120800-06 | 1 | S0011-LTE-1 | congestion @ S0011-LTE-1 | congestion @ S0011-LTE-1 | 0.8 | 对 | S0011-LTE-1 mlb_enabled=True | 放行 |
| INC-120800-07 | 1 | S0026-LTE-3 | congestion @ S0026-LTE-3 | congestion @ S0026-LTE-3 | 0.8 | 对 | S0026-LTE-3 mlb_enabled=True | 放行 |
| INC-120800-08 | 1 | S0030-LTE-3 | sleeping_cell @ S0030-LTE-3 | sleeping_cell @ S0030-LTE-3 | 0.85 | 对 | 复位 S0030-LTE-3 | 放行 |
| INC-120800-09 | 1 | S0121-NR-1 | sleeping_cell @ S0121-NR-1 | sleeping_cell @ S0121-NR-1 | 0.85 | 对 | 复位 S0121-NR-1 | 放行 |
| INC-120800-10 | 1 | S0117-NR-3 | tx_power_drop @ S0117-NR-3 | tx_power_drop @ S0117-NR-3 | 0.9 | 对 | S0117-NR-3 tx_power_dbm=49.0 | 放行 |
| INC-120800-11 | 1 | S0051-LTE-2 | sleeping_cell @ S0051-LTE-2 | sleeping_cell @ S0051-LTE-2 | 0.85 | 对 | 复位 S0051-LTE-2 | 放行 |
| INC-120800-12 | 1 | S0115-NR-3 | ul_interference @ S0115-NR-3 | ul_interference @ S0115-NR-3 | 0.8 | 对 | 派单 interference_hunting | 放行 |
| INC-120800-13 | 1 | S0004-NR-2 | congestion @ S0004-NR-2 | congestion @ S0004-NR-2 | 0.8 | 对 | S0004-NR-2 mlb_enabled=True | 放行 |
| INC-120800-14 | 1 | S0107-LTE-3 | ho_late @ S0107-LTE-3 | ho_late @ S0107-LTE-3 | 0.9 | 对 | S0107-LTE-3 a3_offset_db=3.0 | 放行 |
| INC-120800-15 | 1 | S0120-LTE-3 | ho_pingpong @ S0120-LTE-3 | ho_pingpong @ S0120-LTE-3 | 0.9 | 对 | S0120-LTE-3 a3_offset_db=3.0；S0120-LTE-3 hysteresis_db=1.0 | 放行；放行 |
| INC-120800-16 | 3 | S0076-LTE-1 | overshoot @ S0099-LTE-1 | overshoot @ S0099-LTE-1 | 0.9 | 对 | S0099-LTE-1 e_tilt_deg=5.0 | 放行 |
| INC-120800-17 | 1 | S0097-LTE-3 | 无注入故障 | unknown @ S0097-LTE-3 | 0.2 | 合理 | 派单 optimization | 放行 |
| INC-120800-18 | 1 | S0118-UMTS-1 | 无注入故障 | unknown @ S0118-UMTS-1 | 0.2 | 合理 | 派单 optimization | 放行 |
| INC-120800-19 | 1 | S0080-LTE-2 | missing_neighbor @ S0080-LTE-2 | missing_neighbor @ S0080-LTE-2 | 0.9 | 对 | S0080-LTE-2 加邻区 S0112-LTE-1；S0080-LTE-2 加邻区 S0109-LTE-3；S0080-LTE-2 加邻区 S0109-LTE-1 | 放行；放行；放行 |
| INC-120800-20 | 1 | S0108-LTE-1 | overshoot @ S0108-LTE-1 | overshoot @ S0108-LTE-1 | 0.9 | 对 | S0108-LTE-1 e_tilt_deg=6.0 | 放行 |
| INC-120800-21 | 1 | S0099-LTE-1 | overshoot @ S0099-LTE-1 | overshoot @ S0099-LTE-1 | 0.9 | 对 | S0099-LTE-1 e_tilt_deg=5.0 | 放行 |
| INC-120800-22 | 1 | S0018-NR-2 | sync_loss @ S0043-NR-3 | sync_loss @ S0043-NR-1 | 0.9 | 对 | 派单 field_maintenance | 放行 |
| INC-120800-23 | 1 | S0139-UMTS-2 | ul_interference @ S0139-UMTS-2 | ul_interference @ S0139-UMTS-2 | 0.8 | 对 | 派单 interference_hunting | 放行 |
| INC-120800-24 | 1 | S0114-LTE-3 | vswr @ S0114-LTE-3 | vswr @ S0114-LTE-3 | 0.9 | 对 | 派单 field_maintenance | 放行 |
| INC-120800-25 | 1 | S0094-UMTS-1 | vswr @ S0094-UMTS-1 | vswr @ S0094-UMTS-1 | 0.9 | 对 | 派单 field_maintenance | 放行 |
| INC-120800-26 | 1 | S0110-LTE-3 | overshoot @ S0099-LTE-1 | overshoot @ S0099-LTE-1 | 0.6 | 对 | S0099-LTE-1 e_tilt_deg=5.0 | 拒绝 |

## 诊断说明

- **INC-120800-01**（sync_loss）：站点 S0082 GNSS 失步，干扰周边 NR 小区
  - 站点 S0082 有活动的时钟失步告警，首次出现于 2026-12-05T12:00:00+00:00
  - 周边 24 个 NR 小区同时出现 CQI 下降或底噪抬升
- **INC-120800-02**（sync_loss）：站点 S0043 GNSS 失步，干扰周边 NR 小区
  - 站点 S0043 有活动的时钟失步告警，首次出现于 2026-12-06T06:00:00+00:00
  - 周边 9 个 NR 小区同时出现 CQI 下降或底噪抬升
- **INC-120800-03**（pci_conflict）：S0037-NR-1 PCI 冲突
  - S0037-NR-1 与 S0023-NR-1 使用相同 PCI 163
  - S0037-NR-1 的 PCI 在 2026-12-06T03:45:00+00:00 被改为 163
- **INC-120800-04**（rf_unit_failure）：S0049-UMTS-2 射频单元故障，小区退服
  - S0049-UMTS-2 有活动的射频单元故障告警，首次出现于 2026-12-04T05:45:00+00:00
  - 小区可用率 0.0
- **INC-120800-05**（rf_unit_failure）：S0118-LTE-3 射频单元故障，小区退服
  - S0118-LTE-3 有活动的射频单元故障告警，首次出现于 2026-12-05T22:45:00+00:00
  - 小区可用率 0.0
- **INC-120800-06**（congestion）：S0011-LTE-1 突发话务拥塞
  - S0011-LTE-1 平均用户数从 41.7326 升到 124.6661
  - PRB 利用率从 36.4974 升到 79.8396，负载均衡 MLB 未开启
- **INC-120800-07**（congestion）：S0026-LTE-3 突发话务拥塞
  - S0026-LTE-3 平均用户数从 38.5039 升到 95.7304
  - PRB 利用率从 34.3792 升到 69.6646，负载均衡 MLB 未开启
- **INC-120800-08**（sleeping_cell）：S0030-LTE-3 睡眠小区
  - S0030-LTE-3 平均用户数从 36.5707 降到 0.0
  - 可用率仍为 1.0，没有任何业务相关告警
- **INC-120800-09**（sleeping_cell）：S0121-NR-1 睡眠小区
  - S0121-NR-1 平均用户数从 12.404 降到 0.0
  - 可用率仍为 1.0，没有任何业务相关告警
- **INC-120800-10**（tx_power_drop）：S0117-NR-3 发射功率过低
  - S0117-NR-3 发射功率 41.0 dBm，典型值 49.0 dBm
  - 该参数在 2026-12-04T16:45:00+00:00 被修改
- **INC-120800-11**（sleeping_cell）：S0051-LTE-2 睡眠小区
  - S0051-LTE-2 平均用户数从 29.6496 降到 10.4005
  - 可用率仍为 1.0，没有任何业务相关告警
- **INC-120800-12**（ul_interference）：S0115-NR-3 上行外部干扰
  - S0115-NR-3 上行底噪从 -116.375 dBm 抬升到 -101.8917 dBm
  - 没有告警，也没有相关配置变更
- **INC-120800-13**（congestion）：S0004-NR-2 突发话务拥塞
  - S0004-NR-2 平均用户数从 34.3585 升到 99.3284
  - PRB 利用率从 22.9379 升到 64.8496，负载均衡 MLB 未开启
- **INC-120800-14**（ho_late）：S0107-LTE-3 切换门限过高，切换过晚
  - S0107-LTE-3 A3 偏置加迟滞为 10.0 dB，典型值 4.0 dB
  - 该参数在 2026-12-04T18:30:00+00:00 被修改
- **INC-120800-15**（ho_pingpong）：S0120-LTE-3 切换门限过低，乒乓切换
  - S0120-LTE-3 A3 偏置加迟滞只有 -1.0 dB，典型值 4.0 dB
  - 该参数在 2026-12-04T07:30:00+00:00 被修改
- **INC-120800-16**（overshoot）：S0099-LTE-1 下倾角过小，越区覆盖
  - S0099-LTE-1 下倾角 0.0 度，典型值 6.0 度
  - 该参数在 2026-12-06T16:00:00+00:00 被修改
- **INC-120800-17**（unknown）：规则无法判断根因
  - 已有规则都不匹配
- **INC-120800-18**（unknown）：规则无法判断根因
  - 已有规则都不匹配
- **INC-120800-19**（missing_neighbor）：S0080-LTE-2 邻区漏配
  - S0080-LTE-2 在 2026-12-07T04:15:00+00:00 被删除了 3 条邻区关系：S0112-LTE-1、S0109-LTE-3、S0109-LTE-1
  - 之后出现劣化：drop_rate 0.0057→0.0246
- **INC-120800-20**（overshoot）：S0108-LTE-1 下倾角过小，越区覆盖
  - S0108-LTE-1 下倾角 0.0 度，典型值 6.0 度
  - 该参数在 2026-12-03T05:00:00+00:00 被修改
- **INC-120800-21**（overshoot）：S0099-LTE-1 下倾角过小，越区覆盖
  - S0099-LTE-1 下倾角 0.0 度，典型值 6.0 度
  - 该参数在 2026-12-06T16:00:00+00:00 被修改
- **INC-120800-22**（sync_loss）：站点 S0043 GNSS 失步，干扰周边 NR 小区
  - 站点 S0043 有活动的时钟失步告警，首次出现于 2026-12-06T06:00:00+00:00
  - 周边 1 个 NR 小区同时出现 CQI 下降或底噪抬升
- **INC-120800-23**（ul_interference）：S0139-UMTS-2 上行外部干扰
  - S0139-UMTS-2 上行底噪从 -116.3375 dBm 抬升到 -102.9417 dBm
  - 没有告警，也没有相关配置变更
- **INC-120800-24**（vswr）：S0114-LTE-3 天馈驻波比异常
  - S0114-LTE-3 有活动的驻波告警，首次出现于 2026-12-05T08:00:00+00:00
  - 覆盖收缩：RRC 成功率或 CQI 下降，功率参数没有变更
- **INC-120800-25**（vswr）：S0094-UMTS-1 天馈驻波比异常
  - S0094-UMTS-1 有活动的驻波告警，首次出现于 2026-12-04T04:00:00+00:00
  - 覆盖收缩：RRC 成功率或 CQI 下降，功率参数没有变更
- **INC-120800-26**（overshoot）：S0099-LTE-1 越区覆盖，干扰到 S0110-LTE-3
  - S0099-LTE-1（距离 0.869 km）下倾角 0.0 度，典型值 6.0 度；该参数在 2026-12-06T16:00:00+00:00 被修改
  - S0110-LTE-3 等小区 CQI 下降，本地没有告警、变更和参数异常
