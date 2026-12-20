"""规则基线诊断器：把故障树写成 if-else，作为 LLM 诊断器的对照组。

输入是 evidence.collect_evidence() 的标准证据包，不调用模型。它代表“传统专家系统”的做法：
在已知故障类型上又快又准，但遇到规则没覆盖的情况只能回答 unknown。
"""
from __future__ import annotations

from ..env import NetworkEnv
from .incidents import Incident
from .schema import Diagnosis

FLAP_MIN_COUNT = 5


def _kpi(ev: dict, cell: str, recent: bool = False) -> tuple[dict, dict]:
    """重点小区的 (当前, 基线)。recent=True 取最近几小时的窗口，没有时退回检测窗口。"""
    for r in (ev.get("kpi_recent") if recent else None) or ev["kpi_summary"]:
        if r["cell_id"] == cell:
            return r["current"], r["baseline"]
    return {}, {}


def _pick(cells: list[str], order: list[str]) -> str:
    """从候选小区里挑一个：优先取事件里排名靠前（最严重）的。"""
    for c in order:
        if c in cells:
            return c
    return sorted(cells)[0]


def _recent_change(ev: dict, cell: str, params: tuple[str, ...]) -> dict | None:
    hits = [c for c in ev["changes"] if c["cell_id"] == cell and c["param"] in params]
    return hits[-1] if hits else None


def diagnose_rules(env: NetworkEnv, inc: Incident, ev: dict) -> Diagnosis:
    order = inc.cell_ids
    top = order[0]
    alarms = [a for a in ev["alarms"] if not a["noise_type"]]

    def done(rtype, cell, conf, evidence, summary):
        victims = [c for c in order if c != cell][:20]
        return Diagnosis(inc.incident_id, rtype, cell, conf, evidence, summary, victims, source="rules")

    def alarm_of(kind, need_incident=True, active=True):
        for a in alarms:
            if a["alarm_type"] == kind and (a["active"] or not active) and (a["in_incident"] or not need_incident):
                return a
        return None

    # 1. 硬件类告警优先：有明确告警时不需要再猜
    a = alarm_of("RF_UNIT_FAILURE")
    if a:
        cell = _pick([c for c in a["cells"] if c in order] or a["cells"], order)
        cur, _ = _kpi(ev, cell)
        return done("rf_unit_failure", cell, 0.95,
                    [f"{cell} 有活动的射频单元故障告警，首次出现于 {a['first']}",
                     f"小区可用率 {cur.get('availability')}"], f"{cell} 射频单元故障，小区退服")
    a = alarm_of("SYNC_LOSS", need_incident=False)
    if a and inc.rat == "NR":
        cell = _pick(a["cells"], order)
        return done("sync_loss", cell, 0.9,
                    [f"站点 {a['site_id']} 有活动的时钟失步告警，首次出现于 {a['first']}",
                     f"周边 {ev['n_cells']} 个 NR 小区同时出现 CQI 下降或底噪抬升"],
                    f"站点 {a['site_id']} GNSS 失步，干扰周边 NR 小区")
    a = next((x for x in alarms if x["alarm_type"] == "TRANSPORT_LINK_FAILURE" and x["count"] >= FLAP_MIN_COUNT
              and x["in_incident"]), None)
    if a:
        cell = _pick([c for c in a["cells"] if c in order] or a["cells"], order)
        return done("transport_flap", cell, 0.9,
                    [f"站点 {a['site_id']} 传输链路告警反复出现 {a['count']} 次（{a['first']} 至 {a['last']}）",
                     f"同站 {len(a['cells'])} 个小区间歇性不可用"], f"站点 {a['site_id']} 传输链路闪断")
    a = alarm_of("VSWR_HIGH")
    if a:
        cell = _pick([c for c in a["cells"] if c in order] or a["cells"], order)
        return done("vswr", cell, 0.9, [f"{cell} 有活动的驻波告警，首次出现于 {a['first']}",
                                        "覆盖收缩：RRC 成功率或 CQI 下降，功率参数没有变更"],
                    f"{cell} 天馈驻波比异常")

    # 2. 睡眠小区：话务接近零但可用率正常，没有告警。看最近几小时，避免被故障前的正常时段稀释
    cur, base = _kpi(ev, top)
    rcur, rbase = _kpi(ev, top, recent=True)
    site_alarm = any(top in a["cells"] for a in alarms)
    if rbase.get("users") and (rcur.get("users") or 0) <= 0.15 * rbase["users"] \
            and (rcur.get("availability") or 0) >= 0.95 and not site_alarm:
        return done("sleeping_cell", top, 0.85,
                    [f"{top} 平均用户数从 {base['users']} 降到 {cur.get('users')}",
                     f"可用率仍为 {cur.get('availability')}，没有任何业务相关告警"], f"{top} 睡眠小区")

    # 3. PCI 冲突：根因是近期改过 PCI 的那个
    if ev["pci_conflicts"]:
        involved: list[str] = []
        for p in ev["pci_conflicts"]:
            for c in [p["cell_id"], *p["conflicts"]]:
                if c not in involved:
                    involved.append(c)
        changed = [c for c in involved if _recent_change(ev, c, ("pci",))]
        cell = changed[0] if changed else _pick(involved, order)
        p = ev["pci_conflicts"][0]
        evd = [f"{p['cell_id']} 与 {', '.join(p['conflicts'])} 使用相同 PCI {p['pci']}"]
        if changed:
            ch = _recent_change(ev, cell, ("pci",))
            evd.append(f"{cell} 的 PCI 在 {ch['time_utc']} 被改为 {ch['new']}")
        return done("pci_conflict", cell, 0.9 if changed else 0.6, evd, f"{cell} PCI 冲突")

    # 4. 参数明显偏离基线
    devs = sorted(ev["param_deviations"], key=lambda d: (not d["in_incident"],
                                                         order.index(d["cell_id"]) if d["cell_id"] in order else 999))
    for d in devs:
        cell, p = d["cell_id"], env.config(d["cell_id"])["params"]
        typ = ev["typical_params"]
        a3 = float(p.get("a3_offset_db", 3)) + float(p.get("hysteresis_db", 1))
        logged = _recent_change(ev, cell, (d["param"],))
        conf = 0.9 if logged else 0.75
        note = [f"该参数在 {logged['time_utc']} 被修改"] if logged else ["变更日志里没有对应记录，按参数基线判断"]
        if d["param"] in ("a3_offset_db", "hysteresis_db") and a3 >= 6:
            return done("ho_late", cell, conf, [f"{cell} A3 偏置加迟滞为 {a3} dB，典型值 "
                                                f"{typ['a3_offset_db'] + typ['hysteresis_db']} dB", *note],
                        f"{cell} 切换门限过高，切换过晚")
        if d["param"] in ("a3_offset_db", "hysteresis_db") and a3 <= 2:
            return done("ho_pingpong", cell, conf, [f"{cell} A3 偏置加迟滞只有 {a3} dB，典型值 "
                                                    f"{typ['a3_offset_db'] + typ['hysteresis_db']} dB", *note],
                        f"{cell} 切换门限过低，乒乓切换")
        if d["param"] == "e_tilt_deg" and float(d["current"]) <= float(d["typical"]) - 3:
            return done("overshoot", cell, conf, [f"{cell} 下倾角 {d['current']} 度，典型值 {d['typical']} 度", *note],
                        f"{cell} 下倾角过小，越区覆盖")
        if d["param"] == "tx_power_dbm" and float(d["current"]) <= float(d["typical"]) - 3:
            return done("tx_power_drop", cell, conf,
                        [f"{cell} 发射功率 {d['current']} dBm，典型值 {d['typical']} dBm", *note],
                        f"{cell} 发射功率过低")

    # 5. 邻区漏配
    removed = [c for c in ev["changes"] if c["param"] == "neighbor_remove" and c["in_incident"]]
    if removed:
        cell = _pick(sorted({c["cell_id"] for c in removed}), order)
        mine = [c for c in removed if c["cell_id"] == cell]
        sym = "、".join(f"{k} {v['baseline']}→{v['current']}" for k, v in inc.anomalies.get(cell, {}).items())
        return done("missing_neighbor", cell, 0.9,
                    [f"{cell} 在 {mine[0]['time_utc']} 被删除了 {len(mine)} 条邻区关系：" +
                     "、".join(str(c["old"]) for c in mine), f"之后出现劣化：{sym or '周边小区受影响'}"],
                    f"{cell} 邻区漏配")
    kp = inc.anomalies.get(top, {})
    gap = next((g for g in ev["neighbor_gaps"] if g["cell_id"] == top), None)
    hps = kp.get("ho_att_per_sess")
    if gap and "drop_rate" in kp and hps and hps["current"] < hps["baseline"]:
        miss = [m["cell_id"] for m in gap["missing"] if m["rank"] <= 3]
        if miss:
            return done("missing_neighbor", top, 0.6,
                        [f"{top} 最该配置的邻区里缺少 {'、'.join(miss)}",
                         f"每业务切换次数从 {hps['baseline']} 降到 {hps['current']}，掉线率上升"], f"{top} 邻区漏配")

    # 6. 突发话务拥塞：用户数成倍增长，PRB 利用率异常升高（夜间话务低时拥塞症状会消失，所以两个窗口都看）
    grew = any(b.get("users") and (c.get("users") or 0) >= 1.5 * b["users"] for c, b in ((cur, base), (rcur, rbase)))
    if grew and ("prb_util" in kp or (rcur.get("prb_util") or 0) >= 80):
        mlb = env.config(top)["params"].get("mlb_enabled")
        return done("congestion", top, 0.8 if not mlb else 0.6,
                    [f"{top} 平均用户数从 {base.get('users')} 升到 {cur.get('users')}",
                     f"PRB 利用率从 {base.get('prb_util')} 升到 {cur.get('prb_util')}，负载均衡 MLB "
                     f"{'已开启' if mlb else '未开启'}"], f"{top} 突发话务拥塞")

    # 7. 上行外部干扰
    cur, base = rcur, rbase
    if cur.get("ul_noise") is not None and base.get("ul_noise") is not None \
            and cur["ul_noise"] - base["ul_noise"] >= 5 and not site_alarm:
        return done("ul_interference", top, 0.8,
                    [f"{top} 上行底噪从 {base['ul_noise']} dBm 抬升到 {cur['ul_noise']} dBm",
                     "没有告警，也没有相关配置变更"], f"{top} 上行外部干扰")

    # 8. 远处的越区覆盖：本事件只有 CQI 或速率下降，更远处有小区下倾角明显偏小
    far = ev.get("far_overshooters") or []
    if far and set(kp) <= {"cqi", "dl_user_thp", "drop_rate"} and "cqi" in kp:
        f = far[0]
        note = f"该参数在 {f['changed_utc']} 被修改" if f["changed_utc"] else "变更日志里没有对应记录"
        return done("overshoot", f["cell_id"], 0.6,
                    [f"{f['cell_id']}（距离 {f['distance_km']} km）下倾角 {f['e_tilt_deg']} 度，典型值 {f['typical']} 度；{note}",
                     f"{top} 等小区 CQI 下降，本地没有告警、变更和参数异常"], f"{f['cell_id']} 越区覆盖，干扰到 {top}")

    return Diagnosis(inc.incident_id, "unknown", top, 0.2, ["已有规则都不匹配"], "规则无法判断根因", [],
                     source="rules")
