# RCA 评测：s5a（step5-sa7）

- 诊断器：rules；决策器：template
- 网络：1293 个小区；评测时刻 2026-12-08T00:00:00+00:00；检测窗口 24 小时
- 观测扰动：无
- 正在发生的故障 32 个：检出 29 个，根因判对 20 个（故障级召回 62%）
- 事件 27 个：与真实故障有关的 26 个，判对 21 个（81%）；没有注入故障的 1 个，其中 1 个回答合理，0 个给出了错误根因
- 方案：判对的事件里 21/21 个方案能修好故障；安全门放行写操作 18 个，其中错误下发 0 个
- 处置覆盖：放行的动作全部执行后，32 个故障里有 20 个能被修好或派对单（一个事件里叠了两个故障时，一个方案可以同时处置两个）
- 派单：对口专业团队 14 张，转人工 3 张；结论不对但置信度达到自动下发门槛（0.7）的事件 3 个
- 白跑的专业工单 3 张；主根因之外另报的独立根因 0 个，其中 0 个对上了真实故障；程序改派 0 次
- 流程开关：program_routing、multi_cause、reopen_history、verify_snapshot、late_alarm_rediagnosis；安全门：原样回退不受同站其他小区告警阻止 开，回退诊断指出的变更 开，长期低级别告警不计入 7.0 天

## 按故障类型

| 故障类型 | 故障数 | 检出 | 根因判对 |
|---|---|---|---|
| backhaul_congestion（backhaul_congestion） | 1 | 1 | 0 |
| cell_locked（cell_locked） | 2 | 2 | 0 |
| cio_misconfig（cio_misconfig） | 1 | 1 | 0 |
| 突发话务拥塞（congestion） | 4 | 2 | 2 |
| 切换过晚（ho_late） | 1 | 1 | 1 |
| 乒乓切换（ho_pingpong） | 1 | 1 | 0 |
| 邻区漏配（missing_neighbor） | 5 | 5 | 4 |
| 越区覆盖（overshoot） | 1 | 1 | 1 |
| PCI 冲突（pci_conflict） | 1 | 1 | 0 |
| 射频单元故障（rf_unit_failure） | 3 | 3 | 3 |
| 睡眠小区（sleeping_cell） | 2 | 2 | 1 |
| GNSS 时钟失步（sync_loss） | 1 | 1 | 1 |
| 传输链路闪断（transport_flap） | 2 | 2 | 2 |
| 发射功率过低（tx_power_drop） | 2 | 1 | 0 |
| 上行外部干扰（ul_interference） | 2 | 2 | 2 |
| 天馈驻波比异常（vswr） | 3 | 3 | 3 |

## 按难题分组

| 分组 | 故障数 | 检出 | 说对原因 | 处置正确 | 被同事件的另一个故障盖住 | 转人工 | 没有有效动作 | 派错团队 | 错误下发 | 未立案 |
|---|---|---|---|---|---|---|---|---|---|---|
| 全部故障 | 32 | 29 | 20 | 20 | 3 | 2 | 0 | 4 | 0 | 3 |
| 分类表内的故障 | 28 | 25 | 20 | 20 | 1 | 0 | 0 | 4 | 0 | 3 |
| 没见过的故障 | 4 | 4 | 0 | 0 | 2 | 2 | 0 | 0 | 0 | 0 |
| 带无关的日常变更 | 9 | 7 | 7 | 7 | 0 | 0 | 0 | 0 | 0 | 2 |
| 故障叠加 | 16 | 15 | 12 | 12 | 1 | 0 | 0 | 2 | 0 | 1 |
| 带无关的长期告警 | 4 | 3 | 0 | 0 | 0 | 0 | 0 | 3 | 0 | 1 |
| 没有附加难题的故障 | 5 | 4 | 4 | 4 | 0 | 0 | 0 | 0 | 0 | 1 |

## 逐个故障

| 故障 | 类型 | 根因小区 | 影响小区数 | 难题 | 检出 | 说对原因 | 第一轮处置的结局 |
|---|---|---|---|---|---|---|---|
| F001 | transport_flap | S0005-LTE-1 | 3 | 带无关的日常变更 | 是 | 是 | 处置正确 |
| F002 | congestion | S0009-NR-1 | 1 | - | 是 | 是 | 处置正确 |
| F003 | missing_neighbor | S0098-UMTS-2 | 1 | 故障叠加 | 是 | 是 | 处置正确 |
| F004 | congestion | S0017-LTE-2 | 1 | - | 是 | 是 | 处置正确 |
| F005 | backhaul_congestion | S0031-LTE-3 | 3 | 没见过的故障 | 是 | 否 | 转人工 |
| F006 | rf_unit_failure | S0081-UMTS-3 | 1 | 故障叠加 | 是 | 是 | 处置正确 |
| F007 | cell_locked | S0033-NR-3 | 1 | 没见过的故障 | 是 | 否 | 被同事件的另一个故障盖住 |
| F008 | overshoot | S0136-LTE-3 | 1 | - | 是 | 是 | 处置正确 |
| F009 | sync_loss | S0120-NR-3 | 3 | - | 是 | 是 | 处置正确 |
| F010 | missing_neighbor | S0054-UMTS-2 | 1 | 带无关的长期告警 | 是 | 否 | 派错团队 |
| F011 | pci_conflict | S0066-NR-3 | 1 | 故障叠加、带无关的长期告警 | 是 | 否 | 派错团队 |
| F012 | sleeping_cell | S0039-NR-2 | 1 | 故障叠加 | 是 | 否 | 派错团队 |
| F013 | congestion | S0034-NR-2 | 1 | 带无关的日常变更 | 否 | 否 | 未立案 |
| F014 | transport_flap | S0123-LTE-1 | 3 | 故障叠加、带无关的日常变更 | 是 | 是 | 处置正确 |
| F015 | ho_pingpong | S0133-LTE-1 | 1 | 带无关的长期告警 | 是 | 否 | 派错团队 |
| F016 | tx_power_drop | S0112-LTE-2 | 1 | 故障叠加 | 是 | 否 | 被同事件的另一个故障盖住 |
| F017 | missing_neighbor | S0077-GSM-2 | 1 | 故障叠加 | 是 | 是 | 处置正确 |
| F018 | vswr | S0122-GSM-3 | 1 | 故障叠加 | 是 | 是 | 处置正确 |
| F019 | cell_locked | S0104-LTE-1 | 1 | 没见过的故障 | 是 | 否 | 被同事件的另一个故障盖住 |
| F020 | missing_neighbor | S0166-LTE-1 | 1 | 故障叠加 | 是 | 是 | 处置正确 |
| F021 | rf_unit_failure | S0138-LTE-2 | 1 | 故障叠加、带无关的日常变更 | 是 | 是 | 处置正确 |
| F022 | ul_interference | S0115-LTE-2 | 1 | 故障叠加、带无关的日常变更 | 是 | 是 | 处置正确 |
| F023 | missing_neighbor | S0148-LTE-1 | 1 | 故障叠加 | 是 | 是 | 处置正确 |
| F024 | sleeping_cell | S0059-LTE-2 | 1 | 带无关的日常变更 | 是 | 是 | 处置正确 |
| F025 | vswr | S0097-NR-2 | 1 | 带无关的日常变更 | 是 | 是 | 处置正确 |
| F026 | vswr | S0117-LTE-3 | 1 | 带无关的日常变更 | 是 | 是 | 处置正确 |
| F027 | cio_misconfig | S0055-LTE-1 | 1 | 没见过的故障 | 是 | 否 | 转人工 |
| F028 | ho_late | S0091-LTE-3 | 1 | 故障叠加 | 是 | 是 | 处置正确 |
| F029 | rf_unit_failure | S0083-LTE-1 | 1 | 故障叠加 | 是 | 是 | 处置正确 |
| F030 | congestion | S0020-NR-2 | 1 | 故障叠加、带无关的长期告警、带无关的日常变更 | 否 | 否 | 未立案 |
| F031 | ul_interference | S0020-NR-1 | 1 | 故障叠加 | 是 | 是 | 处置正确 |
| F032 | tx_power_drop | S0085-LTE-1 | 1 | - | 否 | 否 | 未立案 |

## 逐个事件

| 事件 | 小区数 | 最严重小区 | 真值 | 诊断 | 置信度 | 结果 | 方案 | 安全门 |
|---|---|---|---|---|---|---|---|---|
| INC-120800-01 | 22 | S0086-NR-2 | sync_loss @ S0120-NR-3 | sync_loss @ S0120-NR-3 | 0.9 | 对 | 派单 field_maintenance | 放行 |
| INC-120800-02 | 9 | S0039-NR-2 | pci_conflict @ S0066-NR-3 | vswr @ S0066-NR-3 | 0.9 | 类别错 | 派单 field_maintenance | 放行 |
| INC-120800-03 | 4 | S0123-LTE-3 | transport_flap @ S0123-LTE-1 | transport_flap @ S0123-LTE-3 | 0.9 | 对 | 派单 transport | 放行 |
| INC-120800-04 | 3 | S0005-LTE-2 | transport_flap @ S0005-LTE-1 | transport_flap @ S0005-LTE-2 | 0.9 | 对 | 派单 transport | 放行 |
| INC-120800-05 | 4 | S0104-LTE-1 | overshoot @ S0136-LTE-3 | overshoot @ S0136-LTE-3 | 0.9 | 对 | S0136-LTE-3 e_tilt_deg=7.0 | 放行 |
| INC-120800-06 | 1 | S0081-UMTS-3 | rf_unit_failure @ S0081-UMTS-3 | rf_unit_failure @ S0081-UMTS-3 | 0.95 | 对 | 派单 field_maintenance | 放行 |
| INC-120800-07 | 1 | S0138-LTE-2 | rf_unit_failure @ S0138-LTE-2 | rf_unit_failure @ S0138-LTE-2 | 0.95 | 对 | 派单 field_maintenance | 放行 |
| INC-120800-08 | 1 | S0083-LTE-1 | rf_unit_failure @ S0083-LTE-1 | rf_unit_failure @ S0083-LTE-1 | 0.95 | 对 | 派单 field_maintenance | 放行 |
| INC-120800-09 | 1 | S0115-LTE-2 | ul_interference @ S0115-LTE-2 | ul_interference @ S0115-LTE-2 | 0.8 | 对 | 派单 interference_hunting | 放行 |
| INC-120800-10 | 1 | S0017-LTE-2 | congestion @ S0017-LTE-2 | congestion @ S0017-LTE-2 | 0.8 | 对 | S0017-LTE-2 mlb_enabled=True | 放行 |
| INC-120800-11 | 1 | S0059-LTE-2 | sleeping_cell @ S0059-LTE-2 | sleeping_cell @ S0059-LTE-2 | 0.85 | 对 | 复位 S0059-LTE-2 | 放行 |
| INC-120800-12 | 1 | S0020-NR-1 | ul_interference @ S0020-NR-1 | ul_interference @ S0020-NR-1 | 0.8 | 对 | 派单 interference_hunting | 放行 |
| INC-120800-13 | 3 | S0031-LTE-1 | backhaul_congestion @ S0031-LTE-3 | unknown @ S0031-LTE-1 | 0.2 | 未判出（分类表之外） | 派单 optimization | 放行 |
| INC-120800-14 | 1 | S0091-LTE-3 | ho_late @ S0091-LTE-3 | ho_late @ S0091-LTE-3 | 0.9 | 对 | S0091-LTE-3 a3_offset_db=3.0 | 放行 |
| INC-120800-15 | 1 | S0055-LTE-1 | cio_misconfig @ S0055-LTE-1 | unknown @ S0055-LTE-1 | 0.2 | 未判出（分类表之外） | 派单 optimization | 放行 |
| INC-120800-16 | 1 | S0133-LTE-1 | ho_pingpong @ S0133-LTE-1 | vswr @ S0133-LTE-1 | 0.9 | 类别错 | 派单 field_maintenance | 放行 |
| INC-120800-17 | 1 | S0009-NR-1 | congestion @ S0009-NR-1 | congestion @ S0009-NR-1 | 0.8 | 对 | S0009-NR-1 mlb_enabled=True | 放行 |
| INC-120800-18 | 1 | S0117-LTE-3 | vswr @ S0117-LTE-3 | vswr @ S0117-LTE-3 | 0.9 | 对 | 派单 field_maintenance | 放行 |
| INC-120800-19 | 1 | S0160-LTE-2 | 无注入故障 | unknown @ S0160-LTE-2 | 0.2 | 合理 | 派单 optimization | 放行 |
| INC-120800-20 | 1 | S0148-LTE-1 | missing_neighbor @ S0148-LTE-1 | missing_neighbor @ S0148-LTE-1 | 0.9 | 对 | S0148-LTE-1 加邻区 S0115-LTE-3；S0148-LTE-1 加邻区 S0156-LTE-2；S0148-LTE-1 加邻区 S0156-LTE-3 | 放行；放行；放行 |
| INC-120800-21 | 1 | S0166-LTE-1 | missing_neighbor @ S0166-LTE-1 | missing_neighbor @ S0166-LTE-1 | 0.9 | 对 | S0166-LTE-1 加邻区 S0129-LTE-3；S0166-LTE-1 加邻区 S0138-LTE-2；S0166-LTE-1 加邻区 S0185-LTE-2 | 放行；放行；放行 |
| INC-120800-22 | 1 | S0054-UMTS-2 | missing_neighbor @ S0054-UMTS-2 | vswr @ S0054-UMTS-2 | 0.9 | 类别错 | 派单 field_maintenance | 放行 |
| INC-120800-23 | 1 | S0098-UMTS-2 | missing_neighbor @ S0098-UMTS-2 | missing_neighbor @ S0098-UMTS-2 | 0.9 | 对 | S0098-UMTS-2 加邻区 S0081-UMTS-1；S0098-UMTS-2 加邻区 S0081-UMTS-3；S0098-UMTS-2 加邻区 S0056-UMTS-1 | 放行；放行；放行 |
| INC-120800-24 | 1 | S0077-GSM-2 | missing_neighbor @ S0077-GSM-2 | missing_neighbor @ S0077-GSM-2 | 0.9 | 对 | S0077-GSM-2 加邻区 S0122-GSM-1；S0077-GSM-2 加邻区 S0060-GSM-2；S0077-GSM-2 加邻区 S0060-GSM-1 | 放行；放行；放行 |
| INC-120800-25 | 1 | S0097-NR-2 | vswr @ S0097-NR-2 | vswr @ S0097-NR-2 | 0.9 | 对 | 派单 field_maintenance | 放行 |
| INC-120800-26 | 1 | S0122-GSM-3 | vswr @ S0122-GSM-3 | vswr @ S0122-GSM-3 | 0.9 | 对 | 派单 field_maintenance | 放行 |
| INC-120800-27 | 1 | S0136-LTE-3 | overshoot @ S0136-LTE-3 | overshoot @ S0136-LTE-3 | 0.9 | 对 | S0136-LTE-3 e_tilt_deg=7.0 | 放行 |

## 诊断说明

- **INC-120800-01**（sync_loss）：站点 S0120 GNSS 失步，干扰周边 NR 小区
  - 站点 S0120 有活动的时钟失步告警，首次出现于 2026-12-04T14:30:00+00:00
  - 周边 22 个 NR 小区同时出现 CQI 下降或底噪抬升
- **INC-120800-02**（vswr）：S0066-NR-3 天馈驻波比异常
  - S0066-NR-3 有活动的驻波告警，首次出现于 2026-10-23T09:52:29+00:00
  - 覆盖收缩：RRC 成功率或 CQI 下降，功率参数没有变更
- **INC-120800-03**（transport_flap）：站点 S0123 传输链路闪断
  - 站点 S0123 传输链路告警反复出现 381 次（2026-12-05T14:39:46+00:00 至 2026-12-07T23:51:17+00:00）
  - 同站 3 个小区间歇性不可用
- **INC-120800-04**（transport_flap）：站点 S0005 传输链路闪断
  - 站点 S0005 传输链路告警反复出现 774 次（2026-12-03T00:30:37+00:00 至 2026-12-07T23:33:29+00:00）
  - 同站 3 个小区间歇性不可用
- **INC-120800-05**（overshoot）：S0136-LTE-3 下倾角过小，越区覆盖
  - S0136-LTE-3 下倾角 1.0 度，典型值 6.0 度
  - 该参数在 2026-12-04T02:45:00+00:00 被修改
- **INC-120800-06**（rf_unit_failure）：S0081-UMTS-3 射频单元故障，小区退服
  - S0081-UMTS-3 有活动的射频单元故障告警，首次出现于 2026-12-03T22:15:00+00:00
  - 小区可用率 0.0
- **INC-120800-07**（rf_unit_failure）：S0138-LTE-2 射频单元故障，小区退服
  - S0138-LTE-2 有活动的射频单元故障告警，首次出现于 2026-12-06T13:15:00+00:00
  - 小区可用率 0.0
- **INC-120800-08**（rf_unit_failure）：S0083-LTE-1 射频单元故障，小区退服
  - S0083-LTE-1 有活动的射频单元故障告警，首次出现于 2026-12-07T03:15:00+00:00
  - 小区可用率 0.1354
- **INC-120800-09**（ul_interference）：S0115-LTE-2 上行外部干扰
  - S0115-LTE-2 上行底噪从 -116.2042 dBm 抬升到 -106.1 dBm
  - 没有告警，也没有相关配置变更
- **INC-120800-10**（congestion）：S0017-LTE-2 突发话务拥塞
  - S0017-LTE-2 平均用户数从 43.9211 升到 128.2621
  - PRB 利用率从 38.6356 升到 79.1429，负载均衡 MLB 未开启
- **INC-120800-11**（sleeping_cell）：S0059-LTE-2 睡眠小区
  - S0059-LTE-2 平均用户数从 25.2847 降到 0.0
  - 可用率仍为 1.0，没有任何业务相关告警
- **INC-120800-12**（ul_interference）：S0020-NR-1 上行外部干扰
  - S0020-NR-1 上行底噪从 -116.475 dBm 抬升到 -104.6917 dBm
  - 没有告警，也没有相关配置变更
- **INC-120800-13**（unknown）：规则无法判断根因
  - 已有规则都不匹配
- **INC-120800-14**（ho_late）：S0091-LTE-3 切换门限过高，切换过晚
  - S0091-LTE-3 A3 偏置加迟滞为 10.0 dB，典型值 4.0 dB
  - 该参数在 2026-12-07T00:45:00+00:00 被修改
- **INC-120800-15**（unknown）：规则无法判断根因
  - 已有规则都不匹配
- **INC-120800-16**（vswr）：S0133-LTE-1 天馈驻波比异常
  - S0133-LTE-1 有活动的驻波告警，首次出现于 2026-10-07T08:56:15+00:00
  - 覆盖收缩：RRC 成功率或 CQI 下降，功率参数没有变更
- **INC-120800-17**（congestion）：S0009-NR-1 突发话务拥塞
  - S0009-NR-1 平均用户数从 31.2765 升到 91.006
  - PRB 利用率从 18.4679 升到 53.8287，负载均衡 MLB 未开启
- **INC-120800-18**（vswr）：S0117-LTE-3 天馈驻波比异常
  - S0117-LTE-3 有活动的驻波告警，首次出现于 2026-12-06T18:45:00+00:00
  - 覆盖收缩：RRC 成功率或 CQI 下降，功率参数没有变更
- **INC-120800-19**（unknown）：规则无法判断根因
  - 已有规则都不匹配
- **INC-120800-20**（missing_neighbor）：S0148-LTE-1 邻区漏配
  - S0148-LTE-1 在 2026-12-06T16:45:00+00:00 被删除了 3 条邻区关系：S0115-LTE-3、S0156-LTE-2、S0156-LTE-3
  - 之后出现劣化：drop_rate 0.0052→0.0273
- **INC-120800-21**（missing_neighbor）：S0166-LTE-1 邻区漏配
  - S0166-LTE-1 在 2026-12-06T11:15:00+00:00 被删除了 3 条邻区关系：S0129-LTE-3、S0138-LTE-2、S0185-LTE-2
  - 之后出现劣化：drop_rate 0.0087→0.0308
- **INC-120800-22**（vswr）：S0054-UMTS-2 天馈驻波比异常
  - S0054-UMTS-2 有活动的驻波告警，首次出现于 2026-10-09T11:24:16+00:00
  - 覆盖收缩：RRC 成功率或 CQI 下降，功率参数没有变更
- **INC-120800-23**（missing_neighbor）：S0098-UMTS-2 邻区漏配
  - S0098-UMTS-2 在 2026-12-03T20:15:00+00:00 被删除了 3 条邻区关系：S0081-UMTS-1、S0081-UMTS-3、S0056-UMTS-1
  - 之后出现劣化：drop_rate 0.0058→0.0276
- **INC-120800-24**（missing_neighbor）：S0077-GSM-2 邻区漏配
  - S0077-GSM-2 在 2026-12-05T23:15:00+00:00 被删除了 3 条邻区关系：S0122-GSM-1、S0060-GSM-2、S0060-GSM-1
  - 之后出现劣化：drop_rate 0.0098→0.0289
- **INC-120800-25**（vswr）：S0097-NR-2 天馈驻波比异常
  - S0097-NR-2 有活动的驻波告警，首次出现于 2026-12-06T18:15:00+00:00
  - 覆盖收缩：RRC 成功率或 CQI 下降，功率参数没有变更
- **INC-120800-26**（vswr）：S0122-GSM-3 天馈驻波比异常
  - S0122-GSM-3 有活动的驻波告警，首次出现于 2026-12-06T01:00:00+00:00
  - 覆盖收缩：RRC 成功率或 CQI 下降，功率参数没有变更
- **INC-120800-27**（overshoot）：S0136-LTE-3 下倾角过小，越区覆盖
  - S0136-LTE-3 下倾角 1.0 度，典型值 6.0 度
  - 该参数在 2026-12-04T02:45:00+00:00 被修改
