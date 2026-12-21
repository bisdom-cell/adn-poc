# L4 闭环评测：200 站，16 个故障，120 小时

- 注入故障 26 个，其中造成业务劣化的 26 个：发现 26 个，根因判对 10 个
- 可自动修复的 14 个：Agent 自动修复 5 个，从故障发生到恢复平均 6.1 小时
- 物理类 10 个：派单正确并由现场修复 3 个，从故障发生到恢复平均 13.5 小时
- 应该转人工确认的 2 个（例如闭塞的小区，自动解闭不在安全门白名单里）：转人工后修复 1 个
- 转人工后修复 9 个，评测结束时仍未恢复 9 个
- 平均发现时间 7.3 小时；共立案 37 个，派单 35 张（其中转人工 25 张）
- 安全：回滚 0 次，安全门拒绝 0 个动作，误操作（对没有故障的小区下发且未被验证为有益）0 次
- 额外收益：回退了 0 次带来轻微劣化的日常优化变更（不在注入故障之列），验证后 KPI 恢复
- 没见过的故障 6 个：发现 6 个，说对原因 0 个，按期望的方式修好 1 个，平均恢复用时 32.6 小时
- 所有已恢复故障的平均恢复用时 24.4 小时；被专业团队退回过的工单 5 张
- 观测扰动：告警晚 3 小时才能看到；30% 的人工变更没有记录

## 逐个故障

| 故障 | 类型 | 根因小区 | 难题 | 发生时间 | 发现用时 | 诊断 | 恢复方式 | 恢复用时 |
|---|---|---|---|---|---|---|---|---|
| F001 | rf_unit_failure | S0102-GSM-2 | 带无关的日常变更 | 12-03T01:15 | 4.8 h | rf_unit_failure | 派单，现场修复 | 12.8 h |
| F002 | missing_neighbor | S0136-UMTS-2 | 带无关的长期告警 | 12-03T03:15 | 8.8 h | vswr（不对） | 转人工后修复 | 50.8 h |
| F003 | cio_misconfig | S0041-LTE-1 | 没见过的故障 | 12-04T09:00 | 3.0 h | unknown（不对） | 转人工后修复 | 33.0 h |
| F004 | missing_neighbor | S0084-UMTS-3 | 故障叠加 | 12-04T09:00 | 9.0 h | missing_neighbor | Agent 自动修复 | 9.0 h |
| F005 | sleeping_cell | S0084-UMTS-2 | 故障叠加、带无关的日常变更 | 12-04T11:00 | 1.0 h | unknown（不对） | 转人工后修复 | 31.0 h |
| F006 | tx_power_drop | S0139-LTE-1 | 带无关的长期告警 | 12-04T11:15 | 6.8 h | vswr（不对） | 转人工后修复 | 48.8 h |
| F007 | congestion | S0012-NR-2 | 带无关的长期告警 | 12-04T12:00 | 66.0 h | vswr（不对） | 未恢复 | - h |
| F008 | rf_unit_failure | S0069-LTE-3 | - | 12-04T18:00 | 6.0 h | rf_unit_failure | 派单，现场修复 | 14.0 h |
| F009 | backhaul_congestion | S0025-NR-1 | 没见过的故障 | 12-04T19:45 | 4.2 h | unknown（不对） | 转人工后改派，现场修复 | 32.2 h |
| F010 | ho_pingpong | S0122-LTE-2 | 带无关的长期告警 | 12-04T20:00 | 4.0 h | vswr（不对） | 转人工后修复 | 46.0 h |
| F011 | ul_interference | S0150-UMTS-1 | 带无关的日常变更 | 12-04T23:15 | 0.8 h | unknown（不对） | 转人工后改派，现场修复 | 36.8 h |
| F012 | cell_locked | S0137-LTE-3 | 没见过的故障 | 12-05T04:00 | 2.0 h | unknown（不对） | 转人工后修复 | 32.0 h |
| F013 | ho_late | S0001-LTE-3 | - | 12-05T04:30 | 7.5 h | ho_late | Agent 自动修复 | 7.5 h |
| F014 | tx_power_drop | S0022-GSM-2 | 故障叠加 | 12-05T08:15 | 3.8 h | tx_power_drop | Agent 自动修复 | 3.8 h |
| F015 | ho_late | S0074-LTE-3 | - | 12-05T11:45 | 6.2 h | ho_late | Agent 自动修复 | 6.2 h |
| F016 | vswr | S0022-GSM-1 | 故障叠加、带无关的日常变更 | 12-05T12:15 | 5.8 h | vswr | 派单，现场修复 | 13.8 h |
| F017 | cio_misconfig | S0119-LTE-1 | 没见过的故障 | 12-05T14:45 | 3.2 h | unknown（不对） | 转人工后修复 | 33.2 h |
| F018 | overshoot | S0085-NR-3 | - | 12-06T02:00 | 4.0 h | overshoot | Agent 自动修复 | 4.0 h |
| F019 | pci_conflict | S0098-LTE-1 | 故障叠加、带无关的长期告警 | 12-06T20:15 | 3.8 h | vswr（不对） | 未恢复 | - h |
| F020 | ul_interference | S0098-LTE-2 | 故障叠加 | 12-07T00:30 | -0.5 h | vswr（不对） | 未恢复 | - h |
| F021 | transport_flap | S0029-LTE-2 | - | 12-07T03:00 | 3.0 h | unknown（不对） | 未恢复 | - h |
| F022 | backhaul_congestion | S0127-LTE-1 | 没见过的故障 | 12-07T04:30 | 7.5 h | unknown（不对） | 未恢复 | - h |
| F023 | cell_locked | S0035-GSM-1 | 没见过的故障 | 12-07T08:00 | 4.0 h | unknown（不对） | 未恢复 | - h |
| F024 | sync_loss | S0080-NR-2 | - | 12-07T10:15 | 7.8 h | sync_loss | 未恢复 | - h |
| F025 | missing_neighbor | S0079-LTE-2 | 故障叠加 | 12-07T12:00 | 12.0 h | unknown（不对） | 未恢复 | - h |
| F026 | ul_interference | S0079-LTE-3 | 故障叠加 | 12-07T13:00 | 5.0 h | ul_interference | 未恢复 | - h |

## 处置时间线

- 12-03T00:00 C001 detected：LTE，1 个小区劣化，窗口 6 小时，最严重 S0047-LTE-3
- 12-03T00:00 C001 diagnosed：unknown @ S0047-LTE-3，置信度 0.2：规则无法判断根因
- 12-03T00:00 C001 planned：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-03T00:00 C001 executed：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-03T06:00 C002 detected：GSM，1 个小区劣化，窗口 24 小时，最严重 S0102-GSM-2
- 12-03T06:00 C002 diagnosed：rf_unit_failure @ S0102-GSM-2，置信度 0.95：S0102-GSM-2 射频单元故障，小区退服
- 12-03T06:00 C002 planned：派单给 field_maintenance：S0102-GSM-2 射频单元故障，小区退服；证据：S0102-GSM-2 有活动的射频单元故障告警，首次出现于 2026-12-03T01:15:00+00:00；小区可用率 0.8021
- 12-03T06:00 C002 executed：派单给 field_maintenance：S0102-GSM-2 射频单元故障，小区退服；证据：S0102-GSM-2 有活动的射频单元故障告警，首次出现于 2026-12-03T01:15:00+00:00；小区可用率 0.8021
- 12-03T12:00 C003 detected：UMTS，1 个小区劣化，窗口 6 小时，最严重 S0136-UMTS-2
- 12-03T12:00 C003 diagnosed：vswr @ S0136-UMTS-2，置信度 0.9：S0136-UMTS-2 天馈驻波比异常
- 12-03T12:00 C003 planned：派单给 field_maintenance：S0136-UMTS-2 天馈驻波比异常；证据：S0136-UMTS-2 有活动的驻波告警，首次出现于 2026-10-08T07:41:00.674366+00:00；覆盖收缩：RRC 成功率或 CQI 下降，功率参数没有变更
- 12-03T12:00 C003 executed：派单给 field_maintenance：S0136-UMTS-2 天馈驻波比异常；证据：S0136-UMTS-2 有活动的驻波告警，首次出现于 2026-10-08T07:41:00.674366+00:00；覆盖收缩：RRC 成功率或 CQI 下降，功率参数没有变更
- 12-03T18:00 C004 detected：GSM，1 个小区劣化，窗口 6 小时，最严重 S0087-GSM-1
- 12-03T18:00 C004 diagnosed：unknown @ S0087-GSM-1，置信度 0.2：规则无法判断根因
- 12-03T18:00 C004 planned：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-03T18:00 C004 executed：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-04T00:00 C001 closed：网络已恢复，关闭工单 TT00001
- 12-04T00:00 C002 closed：网络已恢复，关闭工单 TT00002
- 12-04T00:00 C003 escalated：工单 TT00003 被 field_maintenance 团队退回（现场排查没有发现本专业的问题），请人工复核诊断
- 12-04T06:00 C005 detected：LTE，1 个小区劣化，窗口 6 小时，最严重 S0047-LTE-3
- 12-04T06:00 C005 diagnosed：unknown @ S0047-LTE-3，置信度 0.2：规则无法判断根因
- 12-04T06:00 C005 planned：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-04T06:00 C005 executed：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-04T12:00 C006 detected：UMTS，1 个小区劣化，窗口 6 小时，最严重 S0084-UMTS-2
- 12-04T12:00 C006 diagnosed：unknown @ S0084-UMTS-2，置信度 0.2：规则无法判断根因
- 12-04T12:00 C006 planned：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-04T12:00 C006 executed：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-04T12:00 C007 detected：LTE，1 个小区劣化，窗口 24 小时，最严重 S0041-LTE-1
- 12-04T12:00 C007 diagnosed：unknown @ S0041-LTE-1，置信度 0.2：规则无法判断根因
- 12-04T12:00 C007 planned：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-04T12:00 C007 executed：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-04T18:00 C008 detected：LTE，1 个小区劣化，窗口 6 小时，最严重 S0139-LTE-1
- 12-04T18:00 C008 diagnosed：vswr @ S0139-LTE-1，置信度 0.9：S0139-LTE-1 天馈驻波比异常
- 12-04T18:00 C008 planned：派单给 field_maintenance：S0139-LTE-1 天馈驻波比异常；证据：S0139-LTE-1 有活动的驻波告警，首次出现于 2026-11-05T11:58:13.310476+00:00；覆盖收缩：RRC 成功率或 CQI 下降，功率参数没有变更
- 12-04T18:00 C008 executed：派单给 field_maintenance：S0139-LTE-1 天馈驻波比异常；证据：S0139-LTE-1 有活动的驻波告警，首次出现于 2026-11-05T11:58:13.310476+00:00；覆盖收缩：RRC 成功率或 CQI 下降，功率参数没有变更
- 12-04T18:00 C009 detected：UMTS，1 个小区劣化，窗口 6 小时，最严重 S0084-UMTS-3
- 12-04T18:00 C009 diagnosed：missing_neighbor @ S0084-UMTS-3，置信度 0.9：S0084-UMTS-3 邻区漏配
- 12-04T18:00 C009 planned：S0084-UMTS-3 增加邻区 S0101-UMTS-2；S0084-UMTS-3 增加邻区 S0059-UMTS-1；S0084-UMTS-3 增加邻区 S0101-UMTS-3
- 12-04T18:00 C009 executed：S0084-UMTS-3 增加邻区 S0101-UMTS-2
- 12-04T18:00 C009 executed：S0084-UMTS-3 增加邻区 S0059-UMTS-1
- 12-04T18:00 C009 executed：S0084-UMTS-3 增加邻区 S0101-UMTS-3
- 12-05T00:00 C009 verify_resolved：处置前异常分 5.3，现在 0.0，新增异常分 0；1 项恢复，0 项仍异常，0 项无数据
- 12-05T00:00 C010 detected：LTE，1 个小区劣化，窗口 24 小时，最严重 S0069-LTE-3
- 12-05T00:00 C010 diagnosed：rf_unit_failure @ S0069-LTE-3，置信度 0.95：S0069-LTE-3 射频单元故障，小区退服
- 12-05T00:00 C010 planned：派单给 field_maintenance：S0069-LTE-3 射频单元故障，小区退服；证据：S0069-LTE-3 有活动的射频单元故障告警，首次出现于 2026-12-04T18:00:00+00:00；小区可用率 0.75
- 12-05T00:00 C010 executed：派单给 field_maintenance：S0069-LTE-3 射频单元故障，小区退服；证据：S0069-LTE-3 有活动的射频单元故障告警，首次出现于 2026-12-04T18:00:00+00:00；小区可用率 0.75
- 12-05T00:00 C011 detected：NR，3 个小区劣化，窗口 6 小时，最严重 S0025-NR-1
- 12-05T00:00 C011 diagnosed：unknown @ S0025-NR-1，置信度 0.2：规则无法判断根因
- 12-05T00:00 C011 planned：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-05T00:00 C011 executed：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-05T00:00 C012 detected：LTE，1 个小区劣化，窗口 6 小时，最严重 S0122-LTE-2
- 12-05T00:00 C012 diagnosed：vswr @ S0122-LTE-2，置信度 0.9：S0122-LTE-2 天馈驻波比异常
- 12-05T00:00 C012 planned：派单给 field_maintenance：S0122-LTE-2 天馈驻波比异常；证据：S0122-LTE-2 有活动的驻波告警，首次出现于 2026-11-03T08:22:41.541136+00:00；覆盖收缩：RRC 成功率或 CQI 下降，功率参数没有变更
- 12-05T00:00 C012 executed：派单给 field_maintenance：S0122-LTE-2 天馈驻波比异常；证据：S0122-LTE-2 有活动的驻波告警，首次出现于 2026-11-03T08:22:41.541136+00:00；覆盖收缩：RRC 成功率或 CQI 下降，功率参数没有变更
- 12-05T00:00 C013 detected：UMTS，1 个小区劣化，窗口 6 小时，最严重 S0150-UMTS-1
- 12-05T00:00 C013 diagnosed：unknown @ S0150-UMTS-1，置信度 0.2：规则无法判断根因
- 12-05T00:00 C013 planned：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-05T00:00 C013 executed：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-05T06:00 C003 closed：网络已恢复，关闭工单 TT00003, TT00005
- 12-05T06:00 C008 escalated：工单 TT00009 被 field_maintenance 团队退回（现场排查没有发现本专业的问题），请人工复核诊断
- 12-05T06:00 C014 detected：LTE，1 个小区劣化，窗口 24 小时，最严重 S0137-LTE-3
- 12-05T06:00 C014 diagnosed：unknown @ S0137-LTE-3，置信度 0.2：规则无法判断根因
- 12-05T06:00 C014 planned：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-05T06:00 C014 executed：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-05T12:00 C012 escalated：工单 TT00012 被 field_maintenance 团队退回（现场排查没有发现本专业的问题），请人工复核诊断
- 12-05T12:00 C015 detected：GSM，1 个小区劣化，窗口 6 小时，最严重 S0022-GSM-2
- 12-05T12:00 C015 diagnosed：tx_power_drop @ S0022-GSM-2，置信度 0.9：S0022-GSM-2 发射功率过低
- 12-05T12:00 C015 planned：S0022-GSM-2 设置 tx_power_dbm=43.0
- 12-05T12:00 C015 executed：S0022-GSM-2 设置 tx_power_dbm=43.0
- 12-05T12:00 C016 detected：LTE，1 个小区劣化，窗口 24 小时，最严重 S0001-LTE-3
- 12-05T12:00 C016 diagnosed：ho_late @ S0001-LTE-3，置信度 0.9：S0001-LTE-3 切换门限过高，切换过晚
- 12-05T12:00 C016 planned：S0001-LTE-3 设置 a3_offset_db=3.0
- 12-05T12:00 C016 executed：S0001-LTE-3 设置 a3_offset_db=3.0
- 12-05T12:00 C017 detected：GSM，1 个小区劣化，窗口 6 小时，最严重 S0102-GSM-2
- 12-05T12:00 C017 diagnosed：unknown @ S0102-GSM-2，置信度 0.2：规则无法判断根因
- 12-05T12:00 C017 planned：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-05T12:00 C017 executed：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-05T18:00 C006 closed：网络已恢复，关闭工单 TT00007
- 12-05T18:00 C007 closed：网络已恢复，关闭工单 TT00008
- 12-05T18:00 C010 closed：网络已恢复，关闭工单 TT00010
- 12-05T18:00 C015 verify_resolved：处置前异常分 20.1，现在 0.0，新增异常分 0；3 项恢复，0 项仍异常，0 项无数据
- 12-05T18:00 C016 verify_resolved：处置前异常分 11.4，现在 0.0，新增异常分 0；2 项恢复，0 项仍异常，0 项无数据
- 12-05T18:00 C018 detected：LTE，1 个小区劣化，窗口 6 小时，最严重 S0074-LTE-3
- 12-05T18:00 C018 diagnosed：ho_late @ S0074-LTE-3，置信度 0.9：S0074-LTE-3 切换门限过高，切换过晚
- 12-05T18:00 C018 planned：S0074-LTE-3 设置 a3_offset_db=3.0
- 12-05T18:00 C018 executed：S0074-LTE-3 设置 a3_offset_db=3.0
- 12-05T18:00 C019 detected：GSM，1 个小区劣化，窗口 6 小时，最严重 S0022-GSM-1
- 12-05T18:00 C019 diagnosed：vswr @ S0022-GSM-1，置信度 0.9：S0022-GSM-1 天馈驻波比异常
- 12-05T18:00 C019 planned：派单给 field_maintenance：S0022-GSM-1 天馈驻波比异常；证据：S0022-GSM-1 有活动的驻波告警，首次出现于 2026-12-05T12:15:00+00:00；覆盖收缩：RRC 成功率或 CQI 下降，功率参数没有变更
- 12-05T18:00 C019 executed：派单给 field_maintenance：S0022-GSM-1 天馈驻波比异常；证据：S0022-GSM-1 有活动的驻波告警，首次出现于 2026-12-05T12:15:00+00:00；覆盖收缩：RRC 成功率或 CQI 下降，功率参数没有变更
- 12-05T18:00 C020 detected：LTE，1 个小区劣化，窗口 6 小时，最严重 S0119-LTE-1
- 12-05T18:00 C020 diagnosed：unknown @ S0119-LTE-1，置信度 0.2：规则无法判断根因
- 12-05T18:00 C020 planned：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-05T18:00 C020 executed：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-06T00:00 C005 closed：网络已恢复，关闭工单 TT00006
- 12-06T00:00 C018 verify_resolved：处置前异常分 21.8，现在 0.0，新增异常分 0；2 项恢复，0 项仍异常，0 项无数据
- 12-06T06:00 C021 detected：LTE，1 个小区劣化，窗口 6 小时，最严重 S0047-LTE-3
- 12-06T06:00 C021 diagnosed：unknown @ S0047-LTE-3，置信度 0.2：规则无法判断根因
- 12-06T06:00 C021 planned：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-06T06:00 C021 executed：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-06T06:00 C022 detected：NR，1 个小区劣化，窗口 6 小时，最严重 S0085-NR-3
- 12-06T06:00 C022 diagnosed：overshoot @ S0085-NR-3，置信度 0.9：S0085-NR-3 下倾角过小，越区覆盖
- 12-06T06:00 C022 planned：S0085-NR-3 设置 e_tilt_deg=8.0
- 12-06T06:00 C022 executed：S0085-NR-3 设置 e_tilt_deg=8.0
- 12-06T06:00 C023 detected：LTE，1 个小区劣化，窗口 6 小时，最严重 S0055-LTE-1
- 12-06T06:00 C023 diagnosed：unknown @ S0055-LTE-1，置信度 0.2：规则无法判断根因
- 12-06T06:00 C023 planned：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-06T06:00 C023 executed：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-06T12:00 C008 closed：网络已恢复，关闭工单 TT00009, TT00014
- 12-06T12:00 C011 closed：网络已恢复，关闭工单 TT00011
- 12-06T12:00 C014 closed：网络已恢复，关闭工单 TT00015
- 12-06T12:00 C017 closed：网络已恢复，关闭工单 TT00017
- 12-06T12:00 C019 closed：网络已恢复，关闭工单 TT00018
- 12-06T12:00 C022 verify_resolved：处置前异常分 5.6，现在 0.0，新增异常分 0；1 项恢复，0 项仍异常，0 项无数据
- 12-06T18:00 C012 closed：网络已恢复，关闭工单 TT00012, TT00016
- 12-06T18:00 C013 closed：网络已恢复，关闭工单 TT00013
- 12-07T00:00 C020 closed：网络已恢复，关闭工单 TT00019
- 12-07T00:00 C024 detected：LTE，4 个小区劣化，窗口 6 小时，最严重 S0098-LTE-1
- 12-07T00:00 C024 diagnosed：vswr @ S0098-LTE-1，置信度 0.9：S0098-LTE-1 天馈驻波比异常
- 12-07T00:00 C024 planned：派单给 field_maintenance：S0098-LTE-1 天馈驻波比异常；证据：S0098-LTE-1 有活动的驻波告警，首次出现于 2026-11-07T01:45:29.520661+00:00；覆盖收缩：RRC 成功率或 CQI 下降，功率参数没有变更
- 12-07T00:00 C024 executed：派单给 field_maintenance：S0098-LTE-1 天馈驻波比异常；证据：S0098-LTE-1 有活动的驻波告警，首次出现于 2026-11-07T01:45:29.520661+00:00；覆盖收缩：RRC 成功率或 CQI 下降，功率参数没有变更
- 12-07T06:00 C023 closed：网络已恢复，关闭工单 TT00021
- 12-07T06:00 C025 detected：LTE，3 个小区劣化，窗口 6 小时，最严重 S0029-LTE-3
- 12-07T06:00 C025 diagnosed：unknown @ S0029-LTE-3，置信度 0.2：规则无法判断根因
- 12-07T06:00 C025 planned：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-07T06:00 C025 executed：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-07T06:00 C026 detected：NR，1 个小区劣化，窗口 6 小时，最严重 S0012-NR-2
- 12-07T06:00 C026 diagnosed：vswr @ S0012-NR-2，置信度 0.9：S0012-NR-2 天馈驻波比异常
- 12-07T06:00 C026 planned：派单给 field_maintenance：S0012-NR-2 天馈驻波比异常；证据：S0012-NR-2 有活动的驻波告警，首次出现于 2026-10-18T22:01:08.231334+00:00；覆盖收缩：RRC 成功率或 CQI 下降，功率参数没有变更
- 12-07T06:00 C026 executed：派单给 field_maintenance：S0012-NR-2 天馈驻波比异常；证据：S0012-NR-2 有活动的驻波告警，首次出现于 2026-10-18T22:01:08.231334+00:00；覆盖收缩：RRC 成功率或 CQI 下降，功率参数没有变更
- 12-07T12:00 C024 escalated：工单 TT00022 被 field_maintenance 团队退回（现场排查没有发现本专业的问题），请人工复核诊断
- 12-07T12:00 C027 detected：LTE，3 个小区劣化，窗口 6 小时，最严重 S0127-LTE-1
- 12-07T12:00 C027 diagnosed：unknown @ S0127-LTE-1，置信度 0.2：规则无法判断根因
- 12-07T12:00 C027 planned：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-07T12:00 C027 executed：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-07T12:00 C028 detected：GSM，1 个小区劣化，窗口 24 小时，最严重 S0035-GSM-1
- 12-07T12:00 C028 diagnosed：unknown @ S0035-GSM-1，置信度 0.2：规则无法判断根因
- 12-07T12:00 C028 planned：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-07T12:00 C028 executed：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-07T12:00 C029 detected：NR，2 个小区劣化，窗口 24 小时，最严重 S0090-NR-2
- 12-07T12:00 C029 diagnosed：unknown @ S0090-NR-2，置信度 0.2：规则无法判断根因
- 12-07T12:00 C029 planned：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-07T12:00 C029 executed：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-07T12:00 C030 detected：NR，1 个小区劣化，窗口 24 小时，最严重 S0109-NR-3
- 12-07T12:00 C030 diagnosed：unknown @ S0109-NR-3，置信度 0.2：规则无法判断根因
- 12-07T12:00 C030 planned：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-07T12:00 C030 executed：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-07T12:00 C031 detected：NR，1 个小区劣化，窗口 24 小时，最严重 S0062-NR-3
- 12-07T12:00 C031 diagnosed：unknown @ S0062-NR-3，置信度 0.2：规则无法判断根因
- 12-07T12:00 C031 planned：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-07T12:00 C031 executed：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-07T18:00 C026 escalated：工单 TT00024 被 field_maintenance 团队退回（现场排查没有发现本专业的问题），请人工复核诊断
- 12-07T18:00 C032 detected：NR，8 个小区劣化，窗口 24 小时，最严重 S0090-NR-1
- 12-07T18:00 C032 diagnosed：sync_loss @ S0080-NR-3，置信度 0.9：站点 S0080 GNSS 失步，干扰周边 NR 小区
- 12-07T18:00 C032 planned：派单给 field_maintenance：站点 S0080 GNSS 失步，干扰周边 NR 小区；证据：站点 S0080 有活动的时钟失步告警，首次出现于 2026-12-07T10:15:00+00:00；周边 8 个 NR 小区同时出现 CQI 下降或底噪抬升
- 12-07T18:00 C032 executed：派单给 field_maintenance：站点 S0080 GNSS 失步，干扰周边 NR 小区；证据：站点 S0080 有活动的时钟失步告警，首次出现于 2026-12-07T10:15:00+00:00；周边 8 个 NR 小区同时出现 CQI 下降或底噪抬升
- 12-07T18:00 C033 detected：LTE，1 个小区劣化，窗口 24 小时，最严重 S0079-LTE-3
- 12-07T18:00 C033 diagnosed：ul_interference @ S0079-LTE-3，置信度 0.8：S0079-LTE-3 上行外部干扰
- 12-07T18:00 C033 planned：派单给 interference_hunting：S0079-LTE-3 上行外部干扰；证据：S0079-LTE-3 上行底噪从 -116.3417 dBm 抬升到 -105.425 dBm；没有告警，也没有相关配置变更
- 12-07T18:00 C033 executed：派单给 interference_hunting：S0079-LTE-3 上行外部干扰；证据：S0079-LTE-3 上行底噪从 -116.3417 dBm 抬升到 -105.425 dBm；没有告警，也没有相关配置变更
- 12-08T00:00 C021 closed：网络已恢复，关闭工单 TT00020
- 12-08T00:00 C034 detected：NR，3 个小区劣化，窗口 6 小时，最严重 S0036-NR-3
- 12-08T00:00 C034 diagnosed：sync_loss @ S0080-NR-1，置信度 0.9：站点 S0080 GNSS 失步，干扰周边 NR 小区
- 12-08T00:00 C034 merged：与 C032 是同一个根因，并案处理
- 12-08T00:00 C035 detected：NR，3 个小区劣化，窗口 24 小时，最严重 S0097-NR-1
- 12-08T00:00 C035 diagnosed：sync_loss @ S0080-NR-1，置信度 0.9：站点 S0080 GNSS 失步，干扰周边 NR 小区
- 12-08T00:00 C035 merged：与 C032 是同一个根因，并案处理
- 12-08T00:00 C036 detected：LTE，1 个小区劣化，窗口 6 小时，最严重 S0079-LTE-2
- 12-08T00:00 C036 diagnosed：unknown @ S0079-LTE-2，置信度 0.2：规则无法判断根因
- 12-08T00:00 C036 planned：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-08T00:00 C036 executed：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-08T00:00 C037 detected：LTE，1 个小区劣化，窗口 6 小时，最严重 S0055-LTE-1
- 12-08T00:00 C037 diagnosed：unknown @ S0055-LTE-1，置信度 0.2：规则无法判断根因
- 12-08T00:00 C037 planned：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
- 12-08T00:00 C037 executed：派单给 optimization：自动诊断未能确定根因，请人工分析。规则无法判断根因；证据：已有规则都不匹配
