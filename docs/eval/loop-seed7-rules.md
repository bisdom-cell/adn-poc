# L4 闭环评测：120 站，13 个故障，96 小时

- 注入故障 13 个，其中造成业务劣化的 12 个：发现 12 个，根因判对 12 个（另外 1 个只是话务增长，没有影响业务质量，按设计不处置）
- 可自动修复的 7 个：Agent 自动修复 7 个，从故障发生到恢复平均 5.3 小时
- 物理类 5 个：派单正确并由现场修复 5 个，从故障发生到恢复平均 12.1 小时
- 转人工后修复 0 个，评测结束时仍未恢复 0 个
- 平均发现时间 4.8 小时；共立案 20 个，派单 10 张（其中转人工 5 张）
- 安全：回滚 0 次，安全门拒绝 0 个动作，误操作（对没有故障的小区下发且未被验证为有益）0 次
- 额外收益：回退了 0 次带来轻微劣化的日常优化变更（不在注入故障之列），验证后 KPI 恢复

## 逐个故障

| 故障 | 类型 | 根因小区 | 发生时间 | 发现用时 | 诊断 | 恢复方式 | 恢复用时 |
|---|---|---|---|---|---|---|---|
| F001 | missing_neighbor | S0021-LTE-1 | 12-03T10:00 | 8.0 h | missing_neighbor | Agent 自动修复 | 8.0 h |
| F002 | pci_conflict | S0052-LTE-2 | 12-03T14:00 | 4.0 h | pci_conflict | Agent 自动修复 | 4.0 h |
| F003 | ul_interference | S0076-LTE-2 | 12-03T20:30 | 3.5 h | ul_interference | 派单，现场修复 | 15.5 h |
| F004 | sleeping_cell | S0075-LTE-3 | 12-05T01:45 | 4.2 h | sleeping_cell | Agent 自动修复 | 4.2 h |
| F005 | sync_loss | S0055-NR-1 | 12-05T02:15 | 3.8 h | sync_loss | 派单，现场修复 | 11.8 h |
| F006 | vswr | S0047-UMTS-3 | 12-05T04:15 | 7.8 h | vswr | 派单，现场修复 | 15.8 h |
| F007 | ho_late | S0054-LTE-3 | 12-05T06:30 | 5.5 h | ho_late | Agent 自动修复 | 5.5 h |
| F008 | tx_power_drop | S0066-GSM-3 | 12-05T14:30 | 3.5 h | tx_power_drop | Agent 自动修复 | 3.5 h |
| F009 | ho_pingpong | S0050-NR-2 | 12-06T02:45 | 3.2 h | ho_pingpong | Agent 自动修复 | 3.2 h |
| F010 | congestion | S0011-NR-3 | 12-06T03:00 | - h | 未立案 | 无业务影响，不处置 | - h |
| F011 | rf_unit_failure | S0067-LTE-2 | 12-06T03:00 | 3.0 h | rf_unit_failure | 派单，现场修复 | 11.0 h |
| F012 | overshoot | S0063-LTE-3 | 12-06T15:00 | 9.0 h | overshoot | Agent 自动修复 | 9.0 h |
| F013 | transport_flap | S0033-NR-2 | 12-06T15:30 | 2.5 h | transport_flap | 派单，现场修复 | 6.5 h |

## 处置时间线

- 12-03T18:00 C001 detected：LTE，2 个小区劣化，窗口 6 小时，最严重 S0037-LTE-3
- 12-03T18:00 C001 diagnosed：pci_conflict @ S0052-LTE-2，置信度 0.9：S0052-LTE-2 PCI 冲突
- 12-03T18:00 C001 planned：S0052-LTE-2 设置 pci=85
- 12-03T18:00 C001 executed：S0052-LTE-2 设置 pci=85
- 12-03T18:00 C002 detected：LTE，1 个小区劣化，窗口 6 小时，最严重 S0021-LTE-1
- 12-03T18:00 C002 diagnosed：missing_neighbor @ S0021-LTE-1，置信度 0.9：S0021-LTE-1 邻区漏配
- 12-03T18:00 C002 planned：S0021-LTE-1 增加邻区 S0014-LTE-2；S0021-LTE-1 增加邻区 S0032-LTE-3；S0021-LTE-1 增加邻区 S0014-LTE-1
- 12-03T18:00 C002 executed：S0021-LTE-1 增加邻区 S0014-LTE-2
- 12-03T18:00 C002 executed：S0021-LTE-1 增加邻区 S0032-LTE-3
- 12-03T18:00 C002 executed：S0021-LTE-1 增加邻区 S0014-LTE-1
- 12-04T00:00 C001 verify_resolved：处置前异常分 25.2，现在 0.0，新增异常分 0；3 项恢复，0 项仍异常，0 项无数据
- 12-04T00:00 C002 verify_resolved：处置前异常分 9.9，现在 0.0，新增异常分 0；1 项恢复，0 项仍异常，0 项无数据
- 12-04T00:00 C003 detected：LTE，1 个小区劣化，窗口 24 小时，最严重 S0076-LTE-2
- 12-04T00:00 C003 diagnosed：ul_interference @ S0076-LTE-2，置信度 0.8：S0076-LTE-2 上行外部干扰
- 12-04T00:00 C003 planned：派单给 interference_hunting：S0076-LTE-2 上行外部干扰；证据：S0076-LTE-2 上行底噪从 -116.1917 dBm 抬升到 -103.0 dBm；没有告警，也没有相关配置变更
- 12-04T00:00 C003 executed：派单给 interference_hunting：S0076-LTE-2 上行外部干扰；证据：S0076-LTE-2 上行底噪从 -116.1917 dBm 抬升到 -103.0 dBm；没有告警，也没有相关配置变更
- 12-04T06:00 C004 detected：NR，1 个小区劣化，窗口 6 小时，最严重 S0104-NR-1
- 12-04T06:00 C004 diagnosed：unknown @ S0104-NR-1，置信度 0.2：规则无法判断根因
- 12-04T06:00 C004 planned：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-04T06:00 C004 executed：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-04T18:00 C003 closed：网络已恢复，关闭工单 TT00001
- 12-04T18:00 C005 detected：GSM，1 个小区劣化，窗口 24 小时，最严重 S0021-GSM-3
- 12-04T18:00 C005 diagnosed：unknown @ S0021-GSM-3，置信度 0.2：规则无法判断根因
- 12-04T18:00 C005 planned：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-04T18:00 C005 executed：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-05T06:00 C006 detected：NR，7 个小区劣化，窗口 24 小时，最严重 S0068-NR-2
- 12-05T06:00 C006 diagnosed：sync_loss @ S0055-NR-1，置信度 0.9：站点 S0055 GNSS 失步，干扰周边 NR 小区
- 12-05T06:00 C006 planned：派单给 field_maintenance：站点 S0055 GNSS 失步，干扰周边 NR 小区；证据：站点 S0055 有活动的时钟失步告警，首次出现于 2026-12-05T02:15:00+00:00；周边 7 个 NR 小区同时出现 CQI 下降或底噪抬升
- 12-05T06:00 C006 executed：派单给 field_maintenance：站点 S0055 GNSS 失步，干扰周边 NR 小区；证据：站点 S0055 有活动的时钟失步告警，首次出现于 2026-12-05T02:15:00+00:00；周边 7 个 NR 小区同时出现 CQI 下降或底噪抬升
- 12-05T06:00 C007 detected：NR，3 个小区劣化，窗口 24 小时，最严重 S0035-NR-1
- 12-05T06:00 C007 diagnosed：sync_loss @ S0055-NR-1，置信度 0.9：站点 S0055 GNSS 失步，干扰周边 NR 小区
- 12-05T06:00 C007 merged：与 C006 是同一个根因，并案处理
- 12-05T06:00 C008 detected：NR，3 个小区劣化，窗口 24 小时，最严重 S0029-NR-2
- 12-05T06:00 C008 diagnosed：sync_loss @ S0055-NR-1，置信度 0.9：站点 S0055 GNSS 失步，干扰周边 NR 小区
- 12-05T06:00 C008 merged：与 C006 是同一个根因，并案处理
- 12-05T06:00 C009 detected：LTE，1 个小区劣化，窗口 24 小时，最严重 S0075-LTE-3
- 12-05T06:00 C009 diagnosed：sleeping_cell @ S0075-LTE-3，置信度 0.85：S0075-LTE-3 睡眠小区
- 12-05T06:00 C009 planned：复位小区 S0075-LTE-3
- 12-05T06:00 C009 executed：复位小区 S0075-LTE-3
- 12-05T12:00 C009 verify_resolved：处置前异常分 6.7，现在 0.0，新增异常分 0；1 项恢复，0 项仍异常，0 项无数据
- 12-05T12:00 C010 detected：NR，4 个小区劣化，窗口 24 小时，最严重 S0056-NR-1
- 12-05T12:00 C010 diagnosed：sync_loss @ S0055-NR-3，置信度 0.9：站点 S0055 GNSS 失步，干扰周边 NR 小区
- 12-05T12:00 C010 merged：与 C006 是同一个根因，并案处理
- 12-05T12:00 C011 detected：LTE，1 个小区劣化，窗口 24 小时，最严重 S0054-LTE-3
- 12-05T12:00 C011 diagnosed：ho_late @ S0054-LTE-3，置信度 0.9：S0054-LTE-3 切换门限过高，切换过晚
- 12-05T12:00 C011 planned：S0054-LTE-3 设置 a3_offset_db=3.0
- 12-05T12:00 C011 executed：S0054-LTE-3 设置 a3_offset_db=3.0
- 12-05T12:00 C012 detected：UMTS，1 个小区劣化，窗口 24 小时，最严重 S0047-UMTS-3
- 12-05T12:00 C012 diagnosed：vswr @ S0047-UMTS-3，置信度 0.9：S0047-UMTS-3 天馈驻波比异常
- 12-05T12:00 C012 planned：派单给 field_maintenance：S0047-UMTS-3 天馈驻波比异常；证据：S0047-UMTS-3 有活动的驻波告警，首次出现于 2026-12-05T04:15:00+00:00；覆盖收缩：RRC 成功率或 CQI 下降，功率参数没有变更
- 12-05T12:00 C012 executed：派单给 field_maintenance：S0047-UMTS-3 天馈驻波比异常；证据：S0047-UMTS-3 有活动的驻波告警，首次出现于 2026-12-05T04:15:00+00:00；覆盖收缩：RRC 成功率或 CQI 下降，功率参数没有变更
- 12-05T18:00 C005 closed：网络已恢复，关闭工单 TT00003
- 12-05T18:00 C011 verify_resolved：处置前异常分 9.7，现在 0.0，新增异常分 0；2 项恢复，0 项仍异常，0 项无数据
- 12-05T18:00 C013 detected：NR，3 个小区劣化，窗口 24 小时，最严重 S0017-NR-2
- 12-05T18:00 C013 diagnosed：unknown @ S0017-NR-2，置信度 0.2：规则无法判断根因
- 12-05T18:00 C013 planned：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-05T18:00 C013 executed：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-05T18:00 C014 detected：NR，1 个小区劣化，窗口 6 小时，最严重 S0059-NR-2
- 12-05T18:00 C014 diagnosed：unknown @ S0059-NR-2，置信度 0.2：规则无法判断根因
- 12-05T18:00 C014 planned：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-05T18:00 C014 executed：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-05T18:00 C015 detected：GSM，1 个小区劣化，窗口 6 小时，最严重 S0066-GSM-3
- 12-05T18:00 C015 diagnosed：tx_power_drop @ S0066-GSM-3，置信度 0.9：S0066-GSM-3 发射功率过低
- 12-05T18:00 C015 planned：S0066-GSM-3 设置 tx_power_dbm=43.0
- 12-05T18:00 C015 executed：S0066-GSM-3 设置 tx_power_dbm=43.0
- 12-06T00:00 C006 closed：网络已恢复，关闭工单 TT00004
- 12-06T00:00 C015 verify_resolved：处置前异常分 4.6，现在 0.0，新增异常分 0；1 项恢复，0 项仍异常，0 项无数据
- 12-06T06:00 C012 closed：网络已恢复，关闭工单 TT00005
- 12-06T06:00 C016 detected：LTE，1 个小区劣化，窗口 24 小时，最严重 S0067-LTE-2
- 12-06T06:00 C016 diagnosed：rf_unit_failure @ S0067-LTE-2，置信度 0.95：S0067-LTE-2 射频单元故障，小区退服
- 12-06T06:00 C016 planned：派单给 field_maintenance：S0067-LTE-2 射频单元故障，小区退服；证据：S0067-LTE-2 有活动的射频单元故障告警，首次出现于 2026-12-06T03:00:00+00:00；小区可用率 0.875
- 12-06T06:00 C016 executed：派单给 field_maintenance：S0067-LTE-2 射频单元故障，小区退服；证据：S0067-LTE-2 有活动的射频单元故障告警，首次出现于 2026-12-06T03:00:00+00:00；小区可用率 0.875
- 12-06T06:00 C017 detected：NR，1 个小区劣化，窗口 6 小时，最严重 S0050-NR-2
- 12-06T06:00 C017 diagnosed：ho_pingpong @ S0050-NR-2，置信度 0.9：S0050-NR-2 切换门限过低，乒乓切换
- 12-06T06:00 C017 planned：S0050-NR-2 设置 a3_offset_db=3.0；S0050-NR-2 设置 hysteresis_db=1.0
- 12-06T06:00 C017 executed：S0050-NR-2 设置 a3_offset_db=3.0
- 12-06T06:00 C017 executed：S0050-NR-2 设置 hysteresis_db=1.0
- 12-06T12:00 C017 verify_resolved：处置前异常分 5.6，现在 0.0，新增异常分 0；1 项恢复，0 项仍异常，0 项无数据
- 12-06T18:00 C013 closed：网络已恢复，关闭工单 TT00006
- 12-06T18:00 C018 detected：NR，3 个小区劣化，窗口 6 小时，最严重 S0033-NR-3
- 12-06T18:00 C018 diagnosed：transport_flap @ S0033-NR-3，置信度 0.9：站点 S0033 传输链路闪断
- 12-06T18:00 C018 planned：派单给 transport：站点 S0033 传输链路闪断；证据：站点 S0033 传输链路告警反复出现 18 次（2026-12-06T15:32:41+00:00 至 2026-12-06T17:49:04+00:00）；同站 3 个小区间歇性不可用
- 12-06T18:00 C018 executed：派单给 transport：站点 S0033 传输链路闪断；证据：站点 S0033 传输链路告警反复出现 18 次（2026-12-06T15:32:41+00:00 至 2026-12-06T17:49:04+00:00）；同站 3 个小区间歇性不可用
- 12-06T18:00 C019 detected：LTE，1 个小区劣化，窗口 6 小时，最严重 S0065-LTE-3
- 12-06T18:00 C019 diagnosed：unknown @ S0065-LTE-3，置信度 0.2：规则无法判断根因
- 12-06T18:00 C019 planned：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-06T18:00 C019 executed：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-07T00:00 C016 closed：网络已恢复，关闭工单 TT00008
- 12-07T00:00 C020 detected：LTE，1 个小区劣化，窗口 6 小时，最严重 S0063-LTE-3
- 12-07T00:00 C020 diagnosed：overshoot @ S0063-LTE-3，置信度 0.9：S0063-LTE-3 下倾角过小，越区覆盖
- 12-07T00:00 C020 planned：S0063-LTE-3 设置 e_tilt_deg=5.0
- 12-07T00:00 C020 executed：S0063-LTE-3 设置 e_tilt_deg=5.0
