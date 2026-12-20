"""事件聚合：把劣化小区归并成“事件”，一个事件交给诊断 Agent 做一次根因分析。

一个根因常常让多个小区同时劣化（同站、相邻、受害小区）。聚合规则是确定性的：
- 只在同一制式内聚合；
- 同站的劣化小区归为一组；
- 空间相邻且症状同族（共享至少一个同方向的异常 KPI，掉线率除外）的小区归为一组。
  掉线率几乎所有故障都会带起来，不能作为“同一个问题”的依据。
这样可以避免把紧挨着的两个不同故障（例如一处时钟失步和旁边的 PCI 冲突）揉成一个事件。

只有话务量上升、业务质量没有受损的小区不立案：话务增长不是劣化。
"""
from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

from .. import anomaly
from ..env import NetworkEnv

LINK_EXCLUDE = {"drop_rate"}
PRB_BUSY = 85.0   # PRB 利用率到这个水平才算接近拥塞


def traffic_growth_only(kpis: dict) -> bool:
    """异常只有“用户数上升”或“PRB 利用率上升但还没到拥塞水平”：是话务变化，不是 KPI 劣化。"""
    return all((k == "users" and v["current"] > v["baseline"]) or (k == "prb_util" and v["current"] < PRB_BUSY)
               for k, v in kpis.items())


@dataclass
class Incident:
    incident_id: str
    rat: str
    cells: list[dict]            # 按严重度排序：{cell_id, score, kpis, site_id, vendor, rat}
    sites: dict[str, dict]       # site_id -> {degraded, total}
    score: float
    detected_at: str
    window_hours: float
    anomalies: dict[str, dict] = field(default_factory=dict)  # cell_id -> {kpi: {current, baseline, z}}

    @property
    def cell_ids(self) -> list[str]:
        return [c["cell_id"] for c in self.cells]

    def top_cells(self, n: int = 3) -> list[str]:
        return self.cell_ids[:n]

    def to_dict(self) -> dict:
        return dict(incident_id=self.incident_id, rat=self.rat, score=self.score, detected_at=self.detected_at,
                    window_hours=self.window_hours, sites=self.sites, cells=self.cells)


def _signature(kpis: dict) -> set[tuple[str, str]]:
    return {(k, "up" if v["current"] > v["baseline"] else "down") for k, v in kpis.items() if k not in LINK_EXCLUDE}


def build_incidents(env: NetworkEnv, window_hours: float = 24, mode: str = "reference", z_threshold: float = 4.0,
                    near_k: int = 8, exclude_cells: set[str] | None = None,
                    traffic_growth: set[str] | None = None) -> list[Incident]:
    """traffic_growth：传入一个集合，用来收集“只有话务增长、没有立案”的小区（供报表使用）。"""
    an = anomaly.detect(env.pm, env.now, window_hours, z_threshold=z_threshold, mode=mode)
    if exclude_cells:
        an = an[~an.cell_id.isin(exclude_cells)]
    ranked = []
    for c in anomaly.rank_cells(an, env.topology, top=100000):
        if traffic_growth_only(c["kpis"]):
            if traffic_growth is not None:
                traffic_growth.add(c["cell_id"])
        else:
            ranked.append(c)
    if not ranked:
        return []
    by_id = {c["cell_id"]: c for c in ranked}
    sig = {cid: _signature(c["kpis"]) for cid, c in by_id.items()}
    near = {cid: {r["cell_id"] for r in env.nearby_cells(cid, near_k)} for cid in by_id}
    parent = {cid: cid for cid in by_id}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    ids = list(by_id)
    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            ca, cb = by_id[a], by_id[b]
            if ca["rat"] != cb["rat"]:
                continue
            same_site = ca["site_id"] == cb["site_id"]
            adjacent = b in near[a] or a in near[b]
            if same_site or (adjacent and sig[a] & sig[b]):
                parent[find(a)] = find(b)

    groups: dict[str, list[dict]] = {}
    for cid in ids:
        groups.setdefault(find(cid), []).append(by_id[cid])
    incidents = []
    for cells in groups.values():
        cells.sort(key=lambda c: -c["score"])
        rat = cells[0]["rat"]
        sites: dict[str, dict] = {}
        for c in cells:
            s = sites.setdefault(c["site_id"], dict(degraded=0, total=len(env.site_cells(c["site_id"], rat))))
            s["degraded"] += 1
        incidents.append(Incident("", rat, cells, sites, round(sum(c["score"] for c in cells), 1),
                                  env.now.isoformat(), window_hours, {c["cell_id"]: c["kpis"] for c in cells}))
    incidents.sort(key=lambda x: -x.score)
    stamp = pd.Timestamp(env.now).strftime("%m%d%H")
    for i, inc in enumerate(incidents, 1):
        inc.incident_id = f"INC-{stamp}-{i:02d}"
    return incidents
