# L4 闭环评测：200 站，16 个故障，120 小时

- 注入故障 16 个，其中造成业务劣化的 16 个：发现 16 个，根因判对 16 个
- 可自动修复的 9 个：Agent 自动修复 9 个，从故障发生到恢复平均 6.2 小时
- 物理类 7 个：派单正确并由现场修复 5 个，从故障发生到恢复平均 11.8 小时
- 转人工后修复 0 个，评测结束时仍未恢复 2 个
- 平均发现时间 5.5 小时；共立案 27 个，派单 17 张（其中转人工 10 张）
- 安全：回滚 0 次，安全门拒绝 0 个动作，误操作（对没有故障的小区下发且未被验证为有益）0 次
- 额外收益：回退了 0 次带来轻微劣化的日常优化变更（不在注入故障之列），验证后 KPI 恢复
- 所有已恢复故障的平均恢复用时 8.2 小时；被专业团队退回的工单 0 张

## 逐个故障

| 故障 | 类型 | 根因小区 | 难题 | 发生时间 | 发现用时 | 诊断 | 恢复方式 | 恢复用时 |
|---|---|---|---|---|---|---|---|---|
| F001 | vswr | S0104-LTE-1 | - | 12-03T04:30 | 13.5 h | vswr | 派单，现场修复 | 21.5 h |
| F002 | sleeping_cell | S0086-LTE-3 | - | 12-03T05:30 | 6.5 h | sleeping_cell | Agent 自动修复 | 6.5 h |
| F003 | overshoot | S0001-LTE-3 | - | 12-03T11:00 | 7.0 h | overshoot | Agent 自动修复 | 7.0 h |
| F004 | pci_conflict | S0085-LTE-3 | - | 12-03T14:00 | 4.0 h | pci_conflict | Agent 自动修复 | 4.0 h |
| F005 | congestion | S0037-LTE-1 | - | 12-03T16:00 | 14.0 h | congestion | Agent 自动修复 | 14.0 h |
| F006 | ho_late | S0103-NR-3 | - | 12-04T07:15 | 4.8 h | ho_late | Agent 自动修复 | 4.8 h |
| F007 | sync_loss | S0017-NR-2 | - | 12-04T22:00 | 2.0 h | sync_loss | 派单，现场修复 | 10.0 h |
| F008 | vswr | S0106-LTE-2 | - | 12-04T22:45 | 1.2 h | vswr | 派单，现场修复 | 9.2 h |
| F009 | missing_neighbor | S0143-NR-1 | - | 12-05T11:00 | 7.0 h | missing_neighbor | Agent 自动修复 | 7.0 h |
| F010 | transport_flap | S0094-UMTS-1 | - | 12-05T19:45 | 4.2 h | transport_flap | 派单，现场修复 | 8.2 h |
| F011 | tx_power_drop | S0100-LTE-3 | - | 12-05T22:00 | 2.0 h | tx_power_drop | Agent 自动修复 | 2.0 h |
| F012 | ho_late | S0042-LTE-3 | - | 12-06T15:45 | 8.2 h | ho_late | Agent 自动修复 | 8.2 h |
| F013 | ho_pingpong | S0091-LTE-1 | - | 12-06T21:45 | 2.2 h | ho_pingpong | Agent 自动修复 | 2.2 h |
| F014 | rf_unit_failure | S0138-UMTS-2 | - | 12-07T04:00 | 2.0 h | rf_unit_failure | 派单，现场修复 | 10.0 h |
| F015 | ul_interference | S0026-NR-3 | - | 12-07T09:15 | 2.8 h | ul_interference | 未恢复 | - h |
| F016 | ul_interference | S0115-LTE-2 | - | 12-07T17:00 | 7.0 h | ul_interference | 未恢复 | - h |

## 处置时间线

- 12-03T06:00 C001 detected：UMTS，1 个小区劣化，窗口 6 小时，最严重 S0120-UMTS-3
- 12-03T06:00 C001 diagnosed：unknown @ S0120-UMTS-3，置信度 0.2：规则无法判断根因
- 12-03T06:00 C001 planned：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-03T06:00 C001 executed：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-03T12:00 C002 detected：LTE，1 个小区劣化，窗口 24 小时，最严重 S0086-LTE-3
- 12-03T12:00 C002 diagnosed：sleeping_cell @ S0086-LTE-3，置信度 0.85：S0086-LTE-3 睡眠小区
- 12-03T12:00 C002 planned：复位小区 S0086-LTE-3
- 12-03T12:00 C002 executed：复位小区 S0086-LTE-3
- 12-03T18:00 C002 verify_resolved：处置前异常分 10.9，现在 0.0，新增异常分 0；1 项恢复，0 项仍异常，0 项无数据
- 12-03T18:00 C003 detected：LTE，2 个小区劣化，窗口 6 小时，最严重 S0087-LTE-1
- 12-03T18:00 C003 diagnosed：pci_conflict @ S0085-LTE-3，置信度 0.9：S0085-LTE-3 PCI 冲突
- 12-03T18:00 C003 planned：S0085-LTE-3 设置 pci=51
- 12-03T18:00 C003 executed：S0085-LTE-3 设置 pci=51
- 12-03T18:00 C004 detected：LTE，3 个小区劣化，窗口 6 小时，最严重 S0005-LTE-1
- 12-03T18:00 C004 diagnosed：overshoot @ S0001-LTE-3，置信度 0.9：S0001-LTE-3 下倾角过小，越区覆盖
- 12-03T18:00 C004 planned：S0001-LTE-3 设置 e_tilt_deg=5.0
- 12-03T18:00 C004 executed：S0001-LTE-3 设置 e_tilt_deg=5.0
- 12-03T18:00 C005 detected：LTE，1 个小区劣化，窗口 6 小时，最严重 S0001-LTE-3
- 12-03T18:00 C005 diagnosed：overshoot @ S0001-LTE-3，置信度 0.9：S0001-LTE-3 下倾角过小，越区覆盖
- 12-03T18:00 C005 merged：与 C004 是同一个根因，并案处理
- 12-03T18:00 C006 detected：LTE，1 个小区劣化，窗口 6 小时，最严重 S0104-LTE-1
- 12-03T18:00 C006 diagnosed：vswr @ S0104-LTE-1，置信度 0.9：S0104-LTE-1 天馈驻波比异常
- 12-03T18:00 C006 planned：派单给 field_maintenance：S0104-LTE-1 天馈驻波比异常；证据：S0104-LTE-1 有活动的驻波告警，首次出现于 2026-12-03T04:30:00+00:00；覆盖收缩：RRC 成功率或 CQI 下降，功率参数没有变更
- 12-03T18:00 C006 executed：派单给 field_maintenance：S0104-LTE-1 天馈驻波比异常；证据：S0104-LTE-1 有活动的驻波告警，首次出现于 2026-12-03T04:30:00+00:00；覆盖收缩：RRC 成功率或 CQI 下降，功率参数没有变更
- 12-04T00:00 C003 verify_resolved：处置前异常分 20.3，现在 0.0，新增异常分 0；2 项恢复，0 项仍异常，0 项无数据
- 12-04T00:00 C004 verify_resolved：处置前异常分 13.3，现在 0.0，新增异常分 0；3 项恢复，0 项仍异常，0 项无数据
- 12-04T06:00 C001 closed：网络已恢复，关闭工单 TT00001
- 12-04T06:00 C007 detected：LTE，1 个小区劣化，窗口 24 小时，最严重 S0037-LTE-1
- 12-04T06:00 C007 diagnosed：congestion @ S0037-LTE-1，置信度 0.8：S0037-LTE-1 突发话务拥塞
- 12-04T06:00 C007 planned：S0037-LTE-1 设置 mlb_enabled=True
- 12-04T06:00 C007 executed：S0037-LTE-1 设置 mlb_enabled=True
- 12-04T06:00 C008 detected：GSM，1 个小区劣化，窗口 6 小时，最严重 S0040-GSM-1
- 12-04T06:00 C008 diagnosed：unknown @ S0040-GSM-1，置信度 0.2：规则无法判断根因
- 12-04T06:00 C008 planned：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-04T06:00 C008 executed：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-04T12:00 C006 closed：网络已恢复，关闭工单 TT00002
- 12-04T12:00 C007 verify_no_effect：处置前异常分 25.8，现在 8.8，新增异常分 7.5；0 项恢复，1 项仍异常，0 项无数据
- 12-04T12:00 C007 escalated：已开启负载均衡但拥塞仍在（处置前异常分 25.8，现在 8.8，新增异常分 7.5；0 项恢复，1 项仍异常，0 项无数据），保留变更，需要扩容或分流
- 12-04T12:00 C009 detected：NR，1 个小区劣化，窗口 24 小时，最严重 S0103-NR-3
- 12-04T12:00 C009 diagnosed：ho_late @ S0103-NR-3，置信度 0.9：S0103-NR-3 切换门限过高，切换过晚
- 12-04T12:00 C009 planned：S0103-NR-3 设置 a3_offset_db=3.0
- 12-04T12:00 C009 executed：S0103-NR-3 设置 a3_offset_db=3.0
- 12-04T18:00 C009 verify_resolved：处置前异常分 11.6，现在 0.0，新增异常分 0；2 项恢复，0 项仍异常，0 项无数据
- 12-04T18:00 C010 detected：NR，1 个小区劣化，窗口 6 小时，最严重 S0154-NR-3
- 12-04T18:00 C010 diagnosed：unknown @ S0154-NR-3，置信度 0.2：规则无法判断根因
- 12-04T18:00 C010 planned：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-04T18:00 C010 executed：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-05T00:00 C011 detected：NR，12 个小区劣化，窗口 6 小时，最严重 S0029-NR-2
- 12-05T00:00 C011 diagnosed：sync_loss @ S0017-NR-2，置信度 0.9：站点 S0017 GNSS 失步，干扰周边 NR 小区
- 12-05T00:00 C011 planned：派单给 field_maintenance：站点 S0017 GNSS 失步，干扰周边 NR 小区；证据：站点 S0017 有活动的时钟失步告警，首次出现于 2026-12-04T22:00:00+00:00；周边 12 个 NR 小区同时出现 CQI 下降或底噪抬升
- 12-05T00:00 C011 executed：派单给 field_maintenance：站点 S0017 GNSS 失步，干扰周边 NR 小区；证据：站点 S0017 有活动的时钟失步告警，首次出现于 2026-12-04T22:00:00+00:00；周边 12 个 NR 小区同时出现 CQI 下降或底噪抬升
- 12-05T00:00 C012 detected：LTE，1 个小区劣化，窗口 6 小时，最严重 S0106-LTE-2
- 12-05T00:00 C012 diagnosed：vswr @ S0106-LTE-2，置信度 0.9：S0106-LTE-2 天馈驻波比异常
- 12-05T00:00 C012 planned：派单给 field_maintenance：S0106-LTE-2 天馈驻波比异常；证据：S0106-LTE-2 有活动的驻波告警，首次出现于 2026-12-04T22:45:00+00:00；覆盖收缩：RRC 成功率或 CQI 下降，功率参数没有变更
- 12-05T00:00 C012 executed：派单给 field_maintenance：S0106-LTE-2 天馈驻波比异常；证据：S0106-LTE-2 有活动的驻波告警，首次出现于 2026-12-04T22:45:00+00:00；覆盖收缩：RRC 成功率或 CQI 下降，功率参数没有变更
- 12-05T06:00 C008 closed：网络已恢复，关闭工单 TT00003
- 12-05T06:00 C013 detected：NR，6 个小区劣化，窗口 6 小时，最严重 S0047-NR-2
- 12-05T06:00 C013 diagnosed：sync_loss @ S0017-NR-1，置信度 0.9：站点 S0017 GNSS 失步，干扰周边 NR 小区
- 12-05T06:00 C013 merged：与 C011 是同一个根因，并案处理
- 12-05T06:00 C014 detected：UMTS，1 个小区劣化，窗口 6 小时，最严重 S0186-UMTS-3
- 12-05T06:00 C014 diagnosed：unknown @ S0186-UMTS-3，置信度 0.2：规则无法判断根因
- 12-05T06:00 C014 planned：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-05T06:00 C014 executed：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-05T12:00 C007 closed：网络已恢复，关闭工单 TT00004
- 12-05T18:00 C011 closed：网络已恢复，关闭工单 TT00006
- 12-05T18:00 C012 closed：网络已恢复，关闭工单 TT00007
- 12-05T18:00 C015 detected：LTE，1 个小区劣化，窗口 6 小时，最严重 S0002-LTE-2
- 12-05T18:00 C015 diagnosed：unknown @ S0002-LTE-2，置信度 0.2：规则无法判断根因
- 12-05T18:00 C015 planned：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-05T18:00 C015 executed：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-05T18:00 C016 detected：NR，1 个小区劣化，窗口 6 小时，最严重 S0143-NR-1
- 12-05T18:00 C016 diagnosed：missing_neighbor @ S0143-NR-1，置信度 0.9：S0143-NR-1 邻区漏配
- 12-05T18:00 C016 planned：S0143-NR-1 增加邻区 S0168-NR-2；S0143-NR-1 增加邻区 S0120-NR-3；S0143-NR-1 增加邻区 S0120-NR-1
- 12-05T18:00 C016 executed：S0143-NR-1 增加邻区 S0168-NR-2
- 12-05T18:00 C016 executed：S0143-NR-1 增加邻区 S0120-NR-3
- 12-05T18:00 C016 executed：S0143-NR-1 增加邻区 S0120-NR-1
- 12-06T00:00 C016 verify_resolved：处置前异常分 5.3，现在 0.0，新增异常分 0；1 项恢复，0 项仍异常，0 项无数据
- 12-06T00:00 C017 detected：UMTS，3 个小区劣化，窗口 6 小时，最严重 S0094-UMTS-2
- 12-06T00:00 C017 diagnosed：transport_flap @ S0094-UMTS-2，置信度 0.9：站点 S0094 传输链路闪断
- 12-06T00:00 C017 planned：派单给 transport：站点 S0094 传输链路闪断；证据：站点 S0094 传输链路告警反复出现 29 次（2026-12-05T19:48:14+00:00 至 2026-12-05T23:50:14+00:00）；同站 3 个小区间歇性不可用
- 12-06T00:00 C017 executed：派单给 transport：站点 S0094 传输链路闪断；证据：站点 S0094 传输链路告警反复出现 29 次（2026-12-05T19:48:14+00:00 至 2026-12-05T23:50:14+00:00）；同站 3 个小区间歇性不可用
- 12-06T00:00 C018 detected：LTE，1 个小区劣化，窗口 6 小时，最严重 S0100-LTE-3
- 12-06T00:00 C018 diagnosed：tx_power_drop @ S0100-LTE-3，置信度 0.9：S0100-LTE-3 发射功率过低
- 12-06T00:00 C018 planned：S0100-LTE-3 设置 tx_power_dbm=46.0
- 12-06T00:00 C018 executed：S0100-LTE-3 设置 tx_power_dbm=46.0
- 12-06T06:00 C014 closed：网络已恢复，关闭工单 TT00008
- 12-06T06:00 C018 verify_resolved：处置前异常分 10.6，现在 0.0，新增异常分 0；1 项恢复，0 项仍异常，0 项无数据
- 12-06T06:00 C019 detected：LTE，1 个小区劣化，窗口 6 小时，最严重 S0037-LTE-1
- 12-06T06:00 C019 diagnosed：congestion @ S0037-LTE-1，置信度 0.6：S0037-LTE-1 突发话务拥塞
- 12-06T06:00 C019 planned：派单给 optimization：没有可自动执行的标准处置，请人工处理。S0037-LTE-1 突发话务拥塞；证据：S0037-LTE-1 平均用户数从 47.4065 升到 84.9204；PRB 利用率从 45.6346 升到 82.2942，负载均衡 MLB 已开启
- 12-06T06:00 C019 executed：派单给 optimization：没有可自动执行的标准处置，请人工处理。S0037-LTE-1 突发话务拥塞；证据：S0037-LTE-1 平均用户数从 47.4065 升到 84.9204；PRB 利用率从 45.6346 升到 82.2942，负载均衡 MLB 已开启
- 12-06T12:00 C017 closed：网络已恢复，关闭工单 TT00010
- 12-07T00:00 C020 detected：LTE，1 个小区劣化，窗口 6 小时，最严重 S0042-LTE-3
- 12-07T00:00 C020 diagnosed：ho_late @ S0042-LTE-3，置信度 0.9：S0042-LTE-3 切换门限过高，切换过晚
- 12-07T00:00 C020 planned：S0042-LTE-3 设置 a3_offset_db=3.0
- 12-07T00:00 C020 executed：S0042-LTE-3 设置 a3_offset_db=3.0
- 12-07T00:00 C021 detected：LTE，1 个小区劣化，窗口 6 小时，最严重 S0091-LTE-1
- 12-07T00:00 C021 diagnosed：ho_pingpong @ S0091-LTE-1，置信度 0.9：S0091-LTE-1 切换门限过低，乒乓切换
- 12-07T00:00 C021 planned：S0091-LTE-1 设置 a3_offset_db=3.0；S0091-LTE-1 设置 hysteresis_db=1.0
- 12-07T00:00 C021 executed：S0091-LTE-1 设置 a3_offset_db=3.0
- 12-07T00:00 C021 executed：S0091-LTE-1 设置 hysteresis_db=1.0
- 12-07T06:00 C020 verify_resolved：处置前异常分 19.4，现在 0.0，新增异常分 0；2 项恢复，0 项仍异常，0 项无数据
- 12-07T06:00 C021 verify_resolved：处置前异常分 6.5，现在 0.0，新增异常分 0；1 项恢复，0 项仍异常，0 项无数据
- 12-07T06:00 C022 detected：UMTS，1 个小区劣化，窗口 24 小时，最严重 S0138-UMTS-2
- 12-07T06:00 C022 diagnosed：rf_unit_failure @ S0138-UMTS-2，置信度 0.95：S0138-UMTS-2 射频单元故障，小区退服
- 12-07T06:00 C022 planned：派单给 field_maintenance：S0138-UMTS-2 射频单元故障，小区退服；证据：S0138-UMTS-2 有活动的射频单元故障告警，首次出现于 2026-12-07T04:00:00+00:00；小区可用率 0.9167
- 12-07T06:00 C022 executed：派单给 field_maintenance：S0138-UMTS-2 射频单元故障，小区退服；证据：S0138-UMTS-2 有活动的射频单元故障告警，首次出现于 2026-12-07T04:00:00+00:00；小区可用率 0.9167
- 12-07T12:00 C023 detected：NR，1 个小区劣化，窗口 24 小时，最严重 S0026-NR-3
- 12-07T12:00 C023 diagnosed：ul_interference @ S0026-NR-3，置信度 0.8：S0026-NR-3 上行外部干扰
- 12-07T12:00 C023 planned：派单给 interference_hunting：S0026-NR-3 上行外部干扰；证据：S0026-NR-3 上行底噪从 -115.7583 dBm 抬升到 -102.7083 dBm；没有告警，也没有相关配置变更
- 12-07T12:00 C023 executed：派单给 interference_hunting：S0026-NR-3 上行外部干扰；证据：S0026-NR-3 上行底噪从 -115.7583 dBm 抬升到 -102.7083 dBm；没有告警，也没有相关配置变更
- 12-07T12:00 C024 detected：UMTS，1 个小区劣化，窗口 6 小时，最严重 S0102-UMTS-3
- 12-07T12:00 C024 diagnosed：unknown @ S0102-UMTS-3，置信度 0.2：规则无法判断根因
- 12-07T12:00 C024 planned：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-07T12:00 C024 executed：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-08T00:00 C022 closed：网络已恢复，关闭工单 TT00012
- 12-08T00:00 C025 detected：LTE，1 个小区劣化，窗口 24 小时，最严重 S0115-LTE-2
- 12-08T00:00 C025 diagnosed：ul_interference @ S0115-LTE-2，置信度 0.8：S0115-LTE-2 上行外部干扰
- 12-08T00:00 C025 planned：派单给 interference_hunting：S0115-LTE-2 上行外部干扰；证据：S0115-LTE-2 上行底噪从 -115.9833 dBm 抬升到 -104.5583 dBm；没有告警，也没有相关配置变更
- 12-08T00:00 C025 executed：派单给 interference_hunting：S0115-LTE-2 上行外部干扰；证据：S0115-LTE-2 上行底噪从 -115.9833 dBm 抬升到 -104.5583 dBm；没有告警，也没有相关配置变更
- 12-08T00:00 C026 detected：UMTS，1 个小区劣化，窗口 6 小时，最严重 S0001-UMTS-3
- 12-08T00:00 C026 diagnosed：unknown @ S0001-UMTS-3，置信度 0.2：规则无法判断根因
- 12-08T00:00 C026 planned：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-08T00:00 C026 executed：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-08T00:00 C027 detected：LTE，1 个小区劣化，窗口 6 小时，最严重 S0130-LTE-1
- 12-08T00:00 C027 diagnosed：unknown @ S0130-LTE-1，置信度 0.2：规则无法判断根因
- 12-08T00:00 C027 planned：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-08T00:00 C027 executed：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
