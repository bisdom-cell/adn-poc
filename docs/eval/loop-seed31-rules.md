# L4 闭环评测：150 站，16 个故障，120 小时

- 注入故障 16 个，其中造成业务劣化的 16 个：发现 16 个，根因判对 16 个
- 可自动修复的 10 个：Agent 自动修复 10 个，从故障发生到恢复平均 6.9 小时
- 物理类 6 个：派单正确并由现场修复 5 个，从故障发生到恢复平均 10.7 小时
- 转人工后修复 0 个，评测结束时仍未恢复 1 个
- 平均发现时间 5.7 小时；共立案 19 个，派单 9 张（其中转人工 3 张）
- 安全：回滚 0 次，安全门拒绝 0 个动作，误操作（对没有故障的小区下发且未被验证为有益）0 次
- 额外收益：回退了 0 次带来轻微劣化的日常优化变更（不在注入故障之列），验证后 KPI 恢复

## 逐个故障

| 故障 | 类型 | 根因小区 | 发生时间 | 发现用时 | 诊断 | 恢复方式 | 恢复用时 |
|---|---|---|---|---|---|---|---|
| F001 | sleeping_cell | S0029-LTE-2 | 12-03T00:30 | 5.5 h | sleeping_cell | Agent 自动修复 | 5.5 h |
| F002 | sleeping_cell | S0086-LTE-3 | 12-03T05:30 | 6.5 h | sleeping_cell | Agent 自动修复 | 6.5 h |
| F003 | congestion | S0015-NR-3 | 12-03T09:45 | 20.2 h | congestion | Agent 自动修复 | 20.2 h |
| F004 | sync_loss | S0001-NR-1 | 12-03T22:30 | 1.5 h | sync_loss | 派单，现场修复 | 9.5 h |
| F005 | overshoot | S0060-NR-1 | 12-04T10:30 | 7.5 h | overshoot | Agent 自动修复 | 7.5 h |
| F006 | ul_interference | S0071-LTE-1 | 12-04T14:00 | 4.0 h | ul_interference | 派单，现场修复 | 16.0 h |
| F007 | missing_neighbor | S0082-LTE-1 | 12-04T17:45 | 6.2 h | missing_neighbor | Agent 自动修复 | 6.2 h |
| F008 | sleeping_cell | S0031-LTE-3 | 12-04T19:45 | 4.2 h | sleeping_cell | Agent 自动修复 | 4.2 h |
| F009 | transport_flap | S0090-LTE-2 | 12-05T01:30 | 4.5 h | transport_flap | 派单，现场修复 | 8.5 h |
| F010 | ho_late | S0103-LTE-1 | 12-05T03:30 | 2.5 h | ho_late | Agent 自动修复 | 2.5 h |
| F011 | tx_power_drop | S0069-LTE-2 | 12-05T05:45 | 6.2 h | tx_power_drop | Agent 自动修复 | 6.2 h |
| F012 | rf_unit_failure | S0085-LTE-1 | 12-05T15:45 | 2.2 h | rf_unit_failure | 派单，现场修复 | 10.2 h |
| F013 | rf_unit_failure | S0078-LTE-3 | 12-06T10:45 | 1.2 h | rf_unit_failure | 派单，现场修复 | 9.2 h |
| F014 | pci_conflict | S0026-NR-1 | 12-06T10:45 | 1.2 h | pci_conflict | Agent 自动修复 | 1.2 h |
| F015 | ho_pingpong | S0092-LTE-2 | 12-07T15:00 | 9.0 h | ho_pingpong | Agent 自动修复 | 9.0 h |
| F016 | vswr | S0055-LTE-1 | 12-07T15:15 | 8.8 h | vswr | 未恢复 | - h |

## 处置时间线

- 12-03T06:00 C001 detected：LTE，1 个小区劣化，窗口 24 小时，最严重 S0029-LTE-2
- 12-03T06:00 C001 diagnosed：sleeping_cell @ S0029-LTE-2，置信度 0.85：S0029-LTE-2 睡眠小区
- 12-03T06:00 C001 planned：复位小区 S0029-LTE-2
- 12-03T06:00 C001 executed：复位小区 S0029-LTE-2
- 12-03T12:00 C001 verify_resolved：处置前异常分 9.2，现在 0.0，新增异常分 0；1 项恢复，0 项仍异常，0 项无数据
- 12-03T12:00 C002 detected：LTE，1 个小区劣化，窗口 24 小时，最严重 S0086-LTE-3
- 12-03T12:00 C002 diagnosed：sleeping_cell @ S0086-LTE-3，置信度 0.85：S0086-LTE-3 睡眠小区
- 12-03T12:00 C002 planned：复位小区 S0086-LTE-3
- 12-03T12:00 C002 executed：复位小区 S0086-LTE-3
- 12-03T18:00 C002 verify_resolved：处置前异常分 11.5，现在 0.0，新增异常分 0；1 项恢复，0 项仍异常，0 项无数据
- 12-04T00:00 C003 detected：NR，18 个小区劣化，窗口 6 小时，最严重 S0005-NR-3
- 12-04T00:00 C003 diagnosed：sync_loss @ S0001-NR-1，置信度 0.9：站点 S0001 GNSS 失步，干扰周边 NR 小区
- 12-04T00:00 C003 planned：派单给 field_maintenance：站点 S0001 GNSS 失步，干扰周边 NR 小区；证据：站点 S0001 有活动的时钟失步告警，首次出现于 2026-12-03T22:30:00+00:00；周边 18 个 NR 小区同时出现 CQI 下降或底噪抬升
- 12-04T00:00 C003 executed：派单给 field_maintenance：站点 S0001 GNSS 失步，干扰周边 NR 小区；证据：站点 S0001 有活动的时钟失步告警，首次出现于 2026-12-03T22:30:00+00:00；周边 18 个 NR 小区同时出现 CQI 下降或底噪抬升
- 12-04T00:00 C004 detected：NR，1 个小区劣化，窗口 6 小时，最严重 S0009-NR-3
- 12-04T00:00 C004 diagnosed：unknown @ S0009-NR-3，置信度 0.2：规则无法判断根因
- 12-04T00:00 C004 planned：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-04T00:00 C004 executed：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-04T06:00 C005 detected：NR，1 个小区劣化，窗口 6 小时，最严重 S0015-NR-3
- 12-04T06:00 C005 diagnosed：congestion @ S0015-NR-3，置信度 0.8：S0015-NR-3 突发话务拥塞
- 12-04T06:00 C005 planned：S0015-NR-3 设置 mlb_enabled=True
- 12-04T06:00 C005 executed：S0015-NR-3 设置 mlb_enabled=True
- 12-04T06:00 C006 detected：NR，2 个小区劣化，窗口 24 小时，最严重 S0009-NR-1
- 12-04T06:00 C006 diagnosed：sync_loss @ S0001-NR-1，置信度 0.9：站点 S0001 GNSS 失步，干扰周边 NR 小区
- 12-04T06:00 C006 merged：与 C003 是同一个根因，并案处理
- 12-04T12:00 C005 verify_regressed：处置前异常分 10.9，现在 11.5，新增异常分 17.2；0 项恢复，2 项仍异常，0 项无数据
- 12-04T12:00 C005 escalated：已开启负载均衡但拥塞仍在（处置前异常分 10.9，现在 11.5，新增异常分 17.2；0 项恢复，2 项仍异常，0 项无数据），保留变更，需要扩容或分流
- 12-04T18:00 C003 closed：网络已恢复，关闭工单 TT00001
- 12-04T18:00 C007 detected：NR，1 个小区劣化，窗口 6 小时，最严重 S0060-NR-1
- 12-04T18:00 C007 diagnosed：overshoot @ S0060-NR-1，置信度 0.9：S0060-NR-1 下倾角过小，越区覆盖
- 12-04T18:00 C007 planned：S0060-NR-1 设置 e_tilt_deg=8.0
- 12-04T18:00 C007 executed：S0060-NR-1 设置 e_tilt_deg=8.0
- 12-04T18:00 C008 detected：LTE，1 个小区劣化，窗口 24 小时，最严重 S0071-LTE-1
- 12-04T18:00 C008 diagnosed：ul_interference @ S0071-LTE-1，置信度 0.8：S0071-LTE-1 上行外部干扰
- 12-04T18:00 C008 planned：派单给 interference_hunting：S0071-LTE-1 上行外部干扰；证据：S0071-LTE-1 上行底噪从 -116.3333 dBm 抬升到 -103.7333 dBm；没有告警，也没有相关配置变更
- 12-04T18:00 C008 executed：派单给 interference_hunting：S0071-LTE-1 上行外部干扰；证据：S0071-LTE-1 上行底噪从 -116.3333 dBm 抬升到 -103.7333 dBm；没有告警，也没有相关配置变更
- 12-05T00:00 C007 verify_resolved：处置前异常分 9.0，现在 0.0，新增异常分 0；1 项恢复，0 项仍异常，0 项无数据
- 12-05T00:00 C009 detected：LTE，1 个小区劣化，窗口 24 小时，最严重 S0031-LTE-3
- 12-05T00:00 C009 diagnosed：sleeping_cell @ S0031-LTE-3，置信度 0.85：S0031-LTE-3 睡眠小区
- 12-05T00:00 C009 planned：复位小区 S0031-LTE-3
- 12-05T00:00 C009 executed：复位小区 S0031-LTE-3
- 12-05T00:00 C010 detected：LTE，1 个小区劣化，窗口 6 小时，最严重 S0082-LTE-1
- 12-05T00:00 C010 diagnosed：missing_neighbor @ S0082-LTE-1，置信度 0.9：S0082-LTE-1 邻区漏配
- 12-05T00:00 C010 planned：S0082-LTE-1 增加邻区 S0087-LTE-3；S0082-LTE-1 增加邻区 S0057-LTE-2；S0082-LTE-1 增加邻区 S0051-LTE-2
- 12-05T00:00 C010 executed：S0082-LTE-1 增加邻区 S0087-LTE-3
- 12-05T00:00 C010 executed：S0082-LTE-1 增加邻区 S0057-LTE-2
- 12-05T00:00 C010 executed：S0082-LTE-1 增加邻区 S0051-LTE-2
- 12-05T06:00 C009 verify_resolved：处置前异常分 8.3，现在 0.0，新增异常分 0；1 项恢复，0 项仍异常，0 项无数据
- 12-05T06:00 C010 verify_resolved：处置前异常分 4.3，现在 0.0，新增异常分 0；1 项恢复，0 项仍异常，0 项无数据
- 12-05T06:00 C011 detected：LTE，3 个小区劣化，窗口 6 小时，最严重 S0090-LTE-3
- 12-05T06:00 C011 diagnosed：transport_flap @ S0090-LTE-3，置信度 0.9：站点 S0090 传输链路闪断
- 12-05T06:00 C011 planned：派单给 transport：站点 S0090 传输链路闪断；证据：站点 S0090 传输链路告警反复出现 30 次（2026-12-05T01:33:08+00:00 至 2026-12-05T05:53:32+00:00）；同站 3 个小区间歇性不可用
- 12-05T06:00 C011 executed：派单给 transport：站点 S0090 传输链路闪断；证据：站点 S0090 传输链路告警反复出现 30 次（2026-12-05T01:33:08+00:00 至 2026-12-05T05:53:32+00:00）；同站 3 个小区间歇性不可用
- 12-05T06:00 C012 detected：LTE，1 个小区劣化，窗口 6 小时，最严重 S0103-LTE-1
- 12-05T06:00 C012 diagnosed：ho_late @ S0103-LTE-1，置信度 0.9：S0103-LTE-1 切换门限过高，切换过晚
- 12-05T06:00 C012 planned：S0103-LTE-1 设置 a3_offset_db=3.0
- 12-05T06:00 C012 executed：S0103-LTE-1 设置 a3_offset_db=3.0
- 12-05T12:00 C004 closed：网络已恢复，关闭工单 TT00002
- 12-05T12:00 C008 closed：网络已恢复，关闭工单 TT00004
- 12-05T12:00 C012 verify_resolved：处置前异常分 11.4，现在 0.0，新增异常分 0；2 项恢复，0 项仍异常，0 项无数据
- 12-05T12:00 C013 detected：LTE，1 个小区劣化，窗口 24 小时，最严重 S0069-LTE-2
- 12-05T12:00 C013 diagnosed：tx_power_drop @ S0069-LTE-2，置信度 0.9：S0069-LTE-2 发射功率过低
- 12-05T12:00 C013 planned：S0069-LTE-2 设置 tx_power_dbm=46.0
- 12-05T12:00 C013 executed：S0069-LTE-2 设置 tx_power_dbm=46.0
- 12-05T18:00 C011 closed：网络已恢复，关闭工单 TT00005
- 12-05T18:00 C013 verify_resolved：处置前异常分 6.0，现在 0.0，新增异常分 0；1 项恢复，0 项仍异常，0 项无数据
- 12-05T18:00 C014 detected：LTE，1 个小区劣化，窗口 24 小时，最严重 S0085-LTE-1
- 12-05T18:00 C014 diagnosed：rf_unit_failure @ S0085-LTE-1，置信度 0.95：S0085-LTE-1 射频单元故障，小区退服
- 12-05T18:00 C014 planned：派单给 field_maintenance：S0085-LTE-1 射频单元故障，小区退服；证据：S0085-LTE-1 有活动的射频单元故障告警，首次出现于 2026-12-05T15:45:00+00:00；小区可用率 0.9062
- 12-05T18:00 C014 executed：派单给 field_maintenance：S0085-LTE-1 射频单元故障，小区退服；证据：S0085-LTE-1 有活动的射频单元故障告警，首次出现于 2026-12-05T15:45:00+00:00；小区可用率 0.9062
- 12-06T00:00 C015 detected：LTE，1 个小区劣化，窗口 6 小时，最严重 S0117-LTE-1
- 12-06T00:00 C015 diagnosed：unknown @ S0117-LTE-1，置信度 0.2：规则无法判断根因
- 12-06T00:00 C015 planned：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-06T00:00 C015 executed：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-06T12:00 C014 closed：网络已恢复，关闭工单 TT00006
- 12-06T12:00 C016 detected：NR，2 个小区劣化，窗口 6 小时，最严重 S0026-NR-1
- 12-06T12:00 C016 diagnosed：pci_conflict @ S0026-NR-1，置信度 0.9：S0026-NR-1 PCI 冲突
- 12-06T12:00 C016 planned：S0026-NR-1 设置 pci=947
- 12-06T12:00 C016 executed：S0026-NR-1 设置 pci=947
- 12-06T12:00 C017 detected：LTE，1 个小区劣化，窗口 24 小时，最严重 S0078-LTE-3
- 12-06T12:00 C017 diagnosed：rf_unit_failure @ S0078-LTE-3，置信度 0.95：S0078-LTE-3 射频单元故障，小区退服
- 12-06T12:00 C017 planned：派单给 field_maintenance：S0078-LTE-3 射频单元故障，小区退服；证据：S0078-LTE-3 有活动的射频单元故障告警，首次出现于 2026-12-06T10:45:00+00:00；小区可用率 0.9479
- 12-06T12:00 C017 executed：派单给 field_maintenance：S0078-LTE-3 射频单元故障，小区退服；证据：S0078-LTE-3 有活动的射频单元故障告警，首次出现于 2026-12-06T10:45:00+00:00；小区可用率 0.9479
- 12-06T18:00 C016 verify_resolved：处置前异常分 11.6，现在 0.0，新增异常分 0；2 项恢复，0 项仍异常，0 项无数据
- 12-07T00:00 C015 closed：网络已恢复，关闭工单 TT00007
- 12-07T06:00 C017 closed：网络已恢复，关闭工单 TT00008
- 12-08T00:00 C018 detected：LTE，1 个小区劣化，窗口 6 小时，最严重 S0055-LTE-1
- 12-08T00:00 C018 diagnosed：vswr @ S0055-LTE-1，置信度 0.9：S0055-LTE-1 天馈驻波比异常
- 12-08T00:00 C018 planned：派单给 field_maintenance：S0055-LTE-1 天馈驻波比异常；证据：S0055-LTE-1 有活动的驻波告警，首次出现于 2026-12-07T15:15:00+00:00；覆盖收缩：RRC 成功率或 CQI 下降，功率参数没有变更
- 12-08T00:00 C018 executed：派单给 field_maintenance：S0055-LTE-1 天馈驻波比异常；证据：S0055-LTE-1 有活动的驻波告警，首次出现于 2026-12-07T15:15:00+00:00；覆盖收缩：RRC 成功率或 CQI 下降，功率参数没有变更
- 12-08T00:00 C019 detected：LTE，1 个小区劣化，窗口 6 小时，最严重 S0092-LTE-2
- 12-08T00:00 C019 diagnosed：ho_pingpong @ S0092-LTE-2，置信度 0.9：S0092-LTE-2 切换门限过低，乒乓切换
- 12-08T00:00 C019 planned：S0092-LTE-2 设置 a3_offset_db=3.0；S0092-LTE-2 设置 hysteresis_db=1.0
- 12-08T00:00 C019 executed：S0092-LTE-2 设置 a3_offset_db=3.0
- 12-08T00:00 C019 executed：S0092-LTE-2 设置 hysteresis_db=1.0
