# RCA 评测：evalB

- 诊断器：rules；决策器：template
- 网络：1251 个小区；评测时刻 2026-12-08T00:00:00+00:00；检测窗口 24 小时
- 正在发生的故障 25 个：检出 22 个，根因判对 21 个（故障级召回 84%）
- 事件 22 个：与真实故障有关的 21 个，判对 21 个（100%）；没有注入故障的 1 个，其中 1 个回答合理，0 个给出了错误根因
- 方案：判对的事件里 21/21 个方案能修好故障；安全门放行写操作 21 个，其中错误下发 0 个
- 处置覆盖：放行的动作全部执行后，25 个故障里有 21 个能被修好或派对单（一个事件里叠了两个故障时，一个方案可以同时处置两个）

## 按故障类型

| 故障类型 | 故障数 | 检出 | 根因判对 |
|---|---|---|---|
| 突发话务拥塞（congestion） | 2 | 1 | 1 |
| 切换过晚（ho_late） | 2 | 1 | 1 |
| 乒乓切换（ho_pingpong） | 3 | 3 | 3 |
| 邻区漏配（missing_neighbor） | 2 | 2 | 2 |
| 越区覆盖（overshoot） | 3 | 2 | 2 |
| PCI 冲突（pci_conflict） | 1 | 1 | 1 |
| 射频单元故障（rf_unit_failure） | 1 | 1 | 1 |
| 睡眠小区（sleeping_cell） | 3 | 3 | 3 |
| GNSS 时钟失步（sync_loss） | 2 | 2 | 1 |
| 传输链路闪断（transport_flap） | 3 | 3 | 3 |
| 发射功率过低（tx_power_drop） | 1 | 1 | 1 |
| 上行外部干扰（ul_interference） | 1 | 1 | 1 |
| 天馈驻波比异常（vswr） | 1 | 1 | 1 |

## 逐个事件

| 事件 | 小区数 | 最严重小区 | 真值 | 诊断 | 置信度 | 结果 | 方案 | 安全门 |
|---|---|---|---|---|---|---|---|---|
| INC-120800-01 | 47 | S0001-NR-1 | sync_loss @ S0013-NR-1 | sync_loss @ S0013-NR-3 | 0.9 | 对 | 派单 field_maintenance | 放行 |
| INC-120800-02 | 3 | S0038-LTE-2 | transport_flap @ S0038-LTE-1 | transport_flap @ S0038-LTE-2 | 0.9 | 对 | 派单 transport | 放行 |
| INC-120800-03 | 3 | S0151-LTE-1 | transport_flap @ S0151-LTE-3 | transport_flap @ S0151-LTE-1 | 0.9 | 对 | 派单 transport | 放行 |
| INC-120800-04 | 3 | S0103-LTE-1 | transport_flap @ S0103-LTE-1 | transport_flap @ S0103-LTE-1 | 0.9 | 对 | 派单 transport | 放行 |
| INC-120800-05 | 5 | S0094-LTE-2 | pci_conflict @ S0105-LTE-3 | pci_conflict @ S0105-LTE-3 | 0.9 | 对 | S0105-LTE-3 pci=311 | 放行 |
| INC-120800-06 | 1 | S0139-NR-3 | rf_unit_failure @ S0139-NR-3 | rf_unit_failure @ S0139-NR-3 | 0.95 | 对 | 派单 field_maintenance | 放行 |
| INC-120800-07 | 1 | S0022-LTE-1 | congestion @ S0022-LTE-1 | congestion @ S0022-LTE-1 | 0.8 | 对 | S0022-LTE-1 mlb_enabled=True | 放行 |
| INC-120800-08 | 1 | S0057-UMTS-1 | sleeping_cell @ S0057-UMTS-1 | sleeping_cell @ S0057-UMTS-1 | 0.85 | 对 | 复位 S0057-UMTS-1 | 放行 |
| INC-120800-09 | 1 | S0118-NR-3 | sleeping_cell @ S0118-NR-3 | sleeping_cell @ S0118-NR-3 | 0.85 | 对 | 复位 S0118-NR-3 | 放行 |
| INC-120800-10 | 1 | S0112-LTE-3 | sleeping_cell @ S0112-LTE-3 | sleeping_cell @ S0112-LTE-3 | 0.85 | 对 | 复位 S0112-LTE-3 | 放行 |
| INC-120800-11 | 1 | S0097-NR-3 | tx_power_drop @ S0097-NR-3 | tx_power_drop @ S0097-NR-3 | 0.9 | 对 | S0097-NR-3 tx_power_dbm=49.0 | 放行 |
| INC-120800-12 | 1 | S0045-LTE-3 | ho_pingpong @ S0045-LTE-3 | ho_pingpong @ S0045-LTE-3 | 0.9 | 对 | S0045-LTE-3 a3_offset_db=3.0；S0045-LTE-3 hysteresis_db=1.0 | 放行；放行 |
| INC-120800-13 | 1 | S0082-NR-2 | ho_pingpong @ S0082-NR-2 | ho_pingpong @ S0082-NR-2 | 0.9 | 对 | S0082-NR-2 a3_offset_db=3.0；S0082-NR-2 hysteresis_db=1.0 | 放行；放行 |
| INC-120800-14 | 1 | S0079-LTE-2 | ho_pingpong @ S0079-LTE-2 | ho_pingpong @ S0079-LTE-2 | 0.9 | 对 | S0079-LTE-2 a3_offset_db=3.0；S0079-LTE-2 hysteresis_db=1.0 | 放行；放行 |
| INC-120800-15 | 1 | S0108-LTE-1 | ho_late @ S0108-LTE-1 | ho_late @ S0108-LTE-1 | 0.9 | 对 | S0108-LTE-1 a3_offset_db=3.0 | 放行 |
| INC-120800-16 | 1 | S0087-LTE-3 | vswr @ S0087-LTE-3 | vswr @ S0087-LTE-3 | 0.9 | 对 | 派单 field_maintenance | 放行 |
| INC-120800-17 | 1 | S0021-LTE-2 | 无注入故障 | unknown @ S0021-LTE-2 | 0.2 | 合理 | 派单 optimization | 放行 |
| INC-120800-18 | 1 | S0102-UMTS-2 | overshoot @ S0102-UMTS-2 | overshoot @ S0102-UMTS-2 | 0.9 | 对 | S0102-UMTS-2 e_tilt_deg=5.0 | 放行 |
| INC-120800-19 | 1 | S0124-UMTS-1 | missing_neighbor @ S0124-UMTS-1 | missing_neighbor @ S0124-UMTS-1 | 0.9 | 对 | S0124-UMTS-1 加邻区 S0116-UMTS-2；S0124-UMTS-1 加邻区 S0116-UMTS-1；S0124-UMTS-1 加邻区 S0192-UMTS-2 | 放行；放行；放行 |
| INC-120800-20 | 1 | S0129-LTE-3 | missing_neighbor @ S0129-LTE-3 | missing_neighbor @ S0129-LTE-3 | 0.9 | 对 | S0129-LTE-3 加邻区 S0138-LTE-2；S0129-LTE-3 加邻区 S0138-LTE-1；S0129-LTE-3 加邻区 S0092-LTE-2 | 放行；放行；放行 |
| INC-120800-21 | 1 | S0126-NR-3 | overshoot @ S0126-NR-3 | overshoot @ S0126-NR-3 | 0.9 | 对 | S0126-NR-3 e_tilt_deg=8.0 | 放行 |
| INC-120800-22 | 1 | S0041-UMTS-2 | ul_interference @ S0041-UMTS-2 | ul_interference @ S0041-UMTS-2 | 0.8 | 对 | 派单 interference_hunting | 放行 |

## 诊断说明

- **INC-120800-01**（sync_loss）：站点 S0013 GNSS 失步，干扰周边 NR 小区
  - 站点 S0013 有活动的时钟失步告警，首次出现于 2026-12-03T21:00:00+00:00
  - 周边 47 个 NR 小区同时出现 CQI 下降或底噪抬升
- **INC-120800-02**（transport_flap）：站点 S0038 传输链路闪断
  - 站点 S0038 传输链路告警反复出现 352 次（2026-12-05T18:05:18+00:00 至 2026-12-07T23:54:35+00:00）
  - 同站 3 个小区间歇性不可用
- **INC-120800-03**（transport_flap）：站点 S0151 传输链路闪断
  - 站点 S0151 传输链路告警反复出现 645 次（2026-12-03T22:06:50+00:00 至 2026-12-07T23:53:14+00:00）
  - 同站 3 个小区间歇性不可用
- **INC-120800-04**（transport_flap）：站点 S0103 传输链路闪断
  - 站点 S0103 传输链路告警反复出现 712 次（2026-12-03T07:30:11+00:00 至 2026-12-07T23:52:50+00:00）
  - 同站 3 个小区间歇性不可用
- **INC-120800-05**（pci_conflict）：S0105-LTE-3 PCI 冲突
  - S0094-LTE-2 与 S0105-LTE-3 使用相同 PCI 438
  - S0105-LTE-3 的 PCI 在 2026-12-03T06:15:00+00:00 被改为 438
- **INC-120800-06**（rf_unit_failure）：S0139-NR-3 射频单元故障，小区退服
  - S0139-NR-3 有活动的射频单元故障告警，首次出现于 2026-12-04T09:00:00+00:00
  - 小区可用率 0.0
- **INC-120800-07**（congestion）：S0022-LTE-1 突发话务拥塞
  - S0022-LTE-1 平均用户数从 38.4773 升到 101.3971
  - PRB 利用率从 34.7559 升到 76.1709，负载均衡 MLB 未开启
- **INC-120800-08**（sleeping_cell）：S0057-UMTS-1 睡眠小区
  - S0057-UMTS-1 平均用户数从 6.2507 降到 0.0
  - 可用率仍为 1.0，没有任何业务相关告警
- **INC-120800-09**（sleeping_cell）：S0118-NR-3 睡眠小区
  - S0118-NR-3 平均用户数从 12.4785 降到 0.0
  - 可用率仍为 1.0，没有任何业务相关告警
- **INC-120800-10**（sleeping_cell）：S0112-LTE-3 睡眠小区
  - S0112-LTE-3 平均用户数从 18.4889 降到 1.8167
  - 可用率仍为 1.0，没有任何业务相关告警
- **INC-120800-11**（tx_power_drop）：S0097-NR-3 发射功率过低
  - S0097-NR-3 发射功率 42.0 dBm，典型值 49.0 dBm
  - 该参数在 2026-12-06T14:00:00+00:00 被修改
- **INC-120800-12**（ho_pingpong）：S0045-LTE-3 切换门限过低，乒乓切换
  - S0045-LTE-3 A3 偏置加迟滞只有 -1.0 dB，典型值 4.0 dB
  - 该参数在 2026-12-06T07:30:00+00:00 被修改
- **INC-120800-13**（ho_pingpong）：S0082-NR-2 切换门限过低，乒乓切换
  - S0082-NR-2 A3 偏置加迟滞只有 -1.0 dB，典型值 4.0 dB
  - 该参数在 2026-12-03T20:00:00+00:00 被修改
- **INC-120800-14**（ho_pingpong）：S0079-LTE-2 切换门限过低，乒乓切换
  - S0079-LTE-2 A3 偏置加迟滞只有 -1.0 dB，典型值 4.0 dB
  - 该参数在 2026-12-04T16:15:00+00:00 被修改
- **INC-120800-15**（ho_late）：S0108-LTE-1 切换门限过高，切换过晚
  - S0108-LTE-1 A3 偏置加迟滞为 9.0 dB，典型值 4.0 dB
  - 该参数在 2026-12-06T17:15:00+00:00 被修改
- **INC-120800-16**（vswr）：S0087-LTE-3 天馈驻波比异常
  - S0087-LTE-3 有活动的驻波告警，首次出现于 2026-12-06T12:45:00+00:00
  - 覆盖收缩：RRC 成功率或 CQI 下降，功率参数没有变更
- **INC-120800-17**（unknown）：规则无法判断根因
  - 已有规则都不匹配
- **INC-120800-18**（overshoot）：S0102-UMTS-2 下倾角过小，越区覆盖
  - S0102-UMTS-2 下倾角 0.0 度，典型值 5.0 度
  - 该参数在 2026-12-06T09:45:00+00:00 被修改
- **INC-120800-19**（missing_neighbor）：S0124-UMTS-1 邻区漏配
  - S0124-UMTS-1 在 2026-12-04T19:30:00+00:00 被删除了 3 条邻区关系：S0116-UMTS-2、S0116-UMTS-1、S0192-UMTS-2
  - 之后出现劣化：drop_rate 0.0062→0.023
- **INC-120800-20**（missing_neighbor）：S0129-LTE-3 邻区漏配
  - S0129-LTE-3 在 2026-12-07T09:15:00+00:00 被删除了 3 条邻区关系：S0138-LTE-2、S0138-LTE-1、S0092-LTE-2
  - 之后出现劣化：drop_rate 0.0088→0.0217
- **INC-120800-21**（overshoot）：S0126-NR-3 下倾角过小，越区覆盖
  - S0126-NR-3 下倾角 4.0 度，典型值 8.0 度
  - 该参数在 2026-12-05T14:45:00+00:00 被修改
- **INC-120800-22**（ul_interference）：S0041-UMTS-2 上行外部干扰
  - S0041-UMTS-2 上行底噪从 -115.9792 dBm 抬升到 -106.6167 dBm
  - 没有告警，也没有相关配置变更
