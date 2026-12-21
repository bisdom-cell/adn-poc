"""确定性的取证 playbook：对一个事件收集标准证据。

这是资深工程师排障时固定会做的几件事：看范围、定时间、查这一片“最近变了什么”（告警和配置变更）、
核对参数基线、查 PCI 和邻区。规则诊断器直接用它；LLM 诊断器在“引导模式”下把它作为起始材料，
再按需调用工具补充取证。
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .. import tools
from ..env import NetworkEnv
from .incidents import Incident

NOISE_ALARMS = {"FAN_FAILURE", "HIGH_TEMPERATURE", "DOOR_OPEN", "POWER_SUPPLY_WARN"}


def collect_evidence(env: NetworkEnv, inc: Incident, max_focus: int = 3, lookback_hours: int = 120,
                     max_cells: int = 12, recent_hours: float = 3, history_fn=None) -> dict:
    """history_fn(area_cells) -> 本区域最近的处置记录（闭环自己的工单和下发记录，见 loop.ClosedLoop._history）。
    不给时证据包和第 4 步完全一样。"""
    topo = env.topology
    focus = inc.top_cells(max_focus)
    in_inc = set(inc.cell_ids)
    area = set(in_inc)
    for c in inc.cell_ids:
        area.update(env.cosite_cells(c))
    for c in focus:
        area.update(r["cell_id"] for r in env.nearby_cells(c, 8))
    area_sites = {topo.loc[c].site_id for c in area}
    since = (env.now - pd.Timedelta(hours=lookback_hours)).isoformat()

    # 1. 劣化开始时间
    onset = []
    for c in focus:
        kpis = inc.anomalies[c]
        k = max(kpis, key=lambda x: abs(kpis[x]["z"]))
        o = tools.estimate_onset(env, c, k, lookback_hours)
        onset.append(dict(cell_id=c, kpi=k, onset_utc=o["onset_utc"]))
    onsets = sorted(o["onset_utc"] for o in onset if o["onset_utc"])
    onset_utc = onsets[0] if onsets else None

    # 2. 这一片的告警（按站、告警类型汇总）
    alarms: dict[tuple, dict] = {}
    for a in env.alarms():
        if a["cell_id"] not in area and topo.loc[a["cell_id"]].site_id not in area_sites:
            continue
        if topo.loc[a["cell_id"]].rat != inc.rat:
            continue
        if a["raised_utc"] < since and a.get("cleared_utc") and a["cleared_utc"] < since:
            continue
        site = topo.loc[a["cell_id"]].site_id
        s = alarms.setdefault((site, a["alarm_type"]), dict(
            site_id=site, alarm_type=a["alarm_type"], severity=a["severity"], cells=set(), count=0,
            first=a["raised_utc"], last=a["raised_utc"], active=False))
        s["cells"].add(a["cell_id"])
        s["count"] += 1
        s["first"], s["last"] = min(s["first"], a["raised_utc"]), max(s["last"], a["raised_utc"])
        s["active"] = s["active"] or not a.get("cleared_utc")
    alarm_list = []
    for s in alarms.values():
        s["in_incident"] = bool(s["cells"] & in_inc)
        s["cells"] = sorted(s["cells"])
        s["noise_type"] = s["alarm_type"] in NOISE_ALARMS
        alarm_list.append(s)
    alarm_list.sort(key=lambda s: (s["noise_type"], -s["count"]))

    # 3. 这一片的配置变更
    changes = []
    for r in env.changes():
        if r["time_utc"] < since or r["cell_id"] not in area:
            continue
        changes.append(dict(time_utc=r["time_utc"], cell_id=r["cell_id"], param=r["param"], old=r.get("old"),
                            new=r.get("new"), operator=r.get("operator"), reason=r.get("reason") or None,
                            in_incident=r["cell_id"] in in_inc))
    changes.sort(key=lambda r: r["time_utc"])

    # 4. 参数偏离典型值
    deviations = []
    for c in sorted(area):
        for d in tools.param_deviations(env, c):
            deviations.append(dict(cell_id=c, **d, in_incident=c in in_inc))

    # 5. PCI 冲突
    pci = []
    if inc.rat in ("LTE", "NR"):
        for c in inc.cell_ids[:max_cells]:
            r = tools.check_pci(env, c)
            if r.get("conflicts"):
                pci.append(dict(cell_id=c, pci=r["pci"], conflicts=r["conflicts"]))

    # 6. 邻区缺口：规划上最该配的前 6 个邻区里有没有没配的
    gaps = []
    for c in focus:
        configured = set(env.config(c)["neighbors"])
        missing = [dict(cell_id=r["cell_id"], distance_km=r["distance_km"], facing=r["facing"], rank=i + 1)
                   for i, r in enumerate(env.nearby_cells(c, 6)) if r["cell_id"] not in configured]
        if missing:
            gaps.append(dict(cell_id=c, n_configured=len(configured), missing=missing))

    # 7. 重点小区的全量 KPI 对比和当前关键参数
    summary = tools.get_kpi_summary(env, focus, inc.window_hours)["cells"]
    # 最近几小时的状态：故障刚发生时，长窗口的均值会被故障前的正常时段稀释
    recent = tools.get_kpi_summary(env, focus, recent_hours)["cells"] if inc.window_hours > recent_hours else []
    params = []
    for c in focus:
        p = env.config(c)["params"]
        params.append(dict(cell_id=c, **{k: p.get(k) for k in ("e_tilt_deg", "tx_power_dbm", "a3_offset_db",
                                                              "hysteresis_db", "pci", "mlb_enabled", "admin_state")}))

    # 8. 更远范围内下倾角明显偏小的小区：越区覆盖可以干扰到两三圈之外，肇事小区不一定在“这一片”里
    far: dict[str, dict] = {}
    for c in focus:
        for r in env.nearby_cells(c, 40):
            if r["cell_id"] not in area and r["distance_km"] < far.get(r["cell_id"], r)["distance_km"] + 1e-9:
                far[r["cell_id"]] = r
    typ = env.typical_params(inc.rat)
    all_changes = env.changes()
    overshooters = []
    for cid, r in far.items():
        tilt = env.config(cid)["params"].get("e_tilt_deg")
        if tilt is None or float(typ["e_tilt_deg"]) - float(tilt) < tools.PARAM_DEVIATION["e_tilt_deg"]:
            continue
        ch = [x for x in all_changes if x["cell_id"] == cid and x["param"] == "e_tilt_deg" and x["time_utc"] >= since]
        overshooters.append(dict(cell_id=cid, distance_km=r["distance_km"], e_tilt_deg=tilt,
                                 typical=typ["e_tilt_deg"], changed_utc=ch[-1]["time_utc"] if ch else None,
                                 old=ch[-1].get("old") if ch else None))
    overshooters.sort(key=lambda r: r["distance_km"])

    # 9. 本区域最近的处置记录，以及最近一次处理完成之后的 KPI（只在闭环里、打开 reopen_history 时有）
    extra: dict = {}
    history = history_fn(area) if history_fn else []
    if history:
        extra["history"] = history
        fixed = [pd.Timestamp(h["fixed_utc"]) for h in history if h.get("fixed_utc")]
        if fixed:
            since = max(fixed)
            hours = float(np.clip((env.now - since) / pd.Timedelta(hours=1), 1.0, 24.0))
            cells_pf = list(dict.fromkeys([*focus, *[h["diagnosis"]["cell"] for h in history
                                                    if h.get("fixed_utc") and env.has_cell(h["diagnosis"]["cell"])]]))[:6]
            extra["post_fix"] = dict(since_utc=since.isoformat(), hours=round(hours, 1),
                                     cells=tools.get_kpi_summary(env, cells_pf, hours)["cells"])

    cells = [dict(cell_id=c["cell_id"], vendor=c["vendor"], score=c["score"], kpis=c["kpis"])
             for c in inc.cells[:max_cells]]
    return dict(
        **extra,
        incident_id=inc.incident_id, rat=inc.rat, detected_at=inc.detected_at, window_hours=inc.window_hours,
        n_cells=len(inc.cells), sites=inc.sites, focus_cells=focus, cells=cells,
        more_cells=inc.cell_ids[max_cells:], onset=onset, onset_utc=onset_utc, kpi_summary=summary,
        recent_hours=recent_hours, kpi_recent=recent,
        focus_params=params, typical_params=env.typical_params(inc.rat), alarms=alarm_list, changes=changes,
        param_deviations=deviations, pci_conflicts=pci, neighbor_gaps=gaps, far_overshooters=overshooters)
