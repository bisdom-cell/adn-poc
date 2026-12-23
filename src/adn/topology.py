"""仿真网络拓扑：站点、多制式小区、厂商分区、邻区和 PCI 规划。

规模缺省约 200 站。厂商按地理分区（西爱立信、中华为、东诺基亚），
分区边界处的跨厂商切换是真实网络里最常见的痛点之一，这里刻意保留。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from .params import PCI_MAX, RAT_BAND, RAT_DEFAULTS, RATS

VENDORS = ("ericsson", "huawei", "nokia")
REF_LAT, REF_LON = 30.0, 120.0  # 虚构参考点
N_GEO_NEIGHBORS = 6


@dataclass
class Cell:
    cell_id: str
    site_id: str
    site_num: int
    vendor: str
    rat: str
    sector: int
    x_km: float
    y_km: float
    azimuth: float
    band: str
    density: float
    params: dict = field(default_factory=dict)
    neighbors: list[str] = field(default_factory=list)  # CM 中配置的邻区关系
    # 按规划就和同制式缺省值不同的参数（例如高站的下倾角）。覆盖以它为准；缺省是空的。Agent 看不到这一项
    plan: dict = field(default_factory=dict)


@dataclass
class Topology:
    sites: list[dict]
    cells: dict[str, Cell]
    geo_neighbors: dict[str, list[str]]  # 几何意义上“应该存在”的邻区（真值）
    isd_km: dict[str, float]  # 站点平均站间距

    def layer(self, rat: str) -> list[Cell]:
        return [c for c in self.cells.values() if c.rat == rat]

    def to_records(self) -> list[dict]:
        out = []
        for c in self.cells.values():
            lat = REF_LAT + c.y_km / 111.0
            lon = REF_LON + c.x_km / (111.0 * math.cos(math.radians(REF_LAT)))
            out.append(dict(cell_id=c.cell_id, site_id=c.site_id, vendor=c.vendor, rat=c.rat,
                            sector=c.sector, band=c.band, x_km=round(c.x_km, 3), y_km=round(c.y_km, 3),
                            lat=round(lat, 6), lon=round(lon, 6), azimuth=c.azimuth))
        return out


def cell_id_of(site_num: int, rat: str, sector: int) -> str:
    return f"S{site_num:04d}-{rat}-{sector}"


def parse_cell_id(cell_id: str) -> tuple[int, str, int]:
    s, rat, sec = cell_id.split("-")
    return int(s[1:]), rat, int(sec)


def facing(az_deg: float, dx: float, dy: float) -> float:
    """天线方位角朝向 (dx,dy) 方向的增益因子，0.1~1。"""
    bearing = math.degrees(math.atan2(dx, dy)) % 360
    diff = abs((bearing - az_deg + 180) % 360 - 180)
    return max(0.1, 0.5 * (1 + math.cos(math.radians(min(diff, 180)))))


def build_topology(n_sites: int = 200, seed: int = 0, spacing_km: float = 0.9) -> Topology:
    rng = np.random.default_rng(seed)
    # 六边形网格 + 抖动，取离中心最近的 n_sites 个点
    side = int(math.ceil(math.sqrt(n_sites * 1.6))) + 2
    pts = []
    for r in range(-side, side + 1):
        for q in range(-side, side + 1):
            x = spacing_km * (q + 0.5 * (r % 2))
            y = spacing_km * r * math.sqrt(3) / 2
            pts.append((x, y))
    pts = np.array(pts)
    pts = pts[np.argsort(np.hypot(pts[:, 0], pts[:, 1]))][:n_sites]
    pts = pts + rng.normal(0, spacing_km * 0.18, pts.shape)
    radius = np.hypot(pts[:, 0], pts[:, 1]).max()
    xq1, xq2 = np.quantile(pts[:, 0], [1 / 3, 2 / 3])

    # 站间距：到最近 3 个站的平均距离
    d = np.hypot(pts[:, None, 0] - pts[None, :, 0], pts[:, None, 1] - pts[None, :, 1])
    np.fill_diagonal(d, np.inf)
    isd = np.sort(d, axis=1)[:, :3].mean(axis=1)

    sites, cells, isd_map = [], {}, {}
    for i, (x, y) in enumerate(pts):
        num = i + 1
        site_id = f"S{num:04d}"
        r = math.hypot(x, y) / radius
        density = float(0.5 + 1.3 * math.exp(-(r ** 2) / (2 * 0.35 ** 2)))
        vendor = VENDORS[0] if x < xq1 else VENDORS[1] if x < xq2 else VENDORS[2]
        rats = ["LTE"]
        if rng.random() < 0.3 + 0.55 * (density - 0.5) / 1.3:
            rats.append("NR")
        if rng.random() < 0.4:
            rats.append("UMTS")
        if rng.random() < 0.3:
            rats.append("GSM")
        rats.sort(key=RATS.index)
        az0 = float(rng.integers(0, 120))
        sites.append(dict(site_id=site_id, site_num=num, vendor=vendor, x_km=float(x), y_km=float(y),
                          density=round(density, 3), rats=rats))
        isd_map[site_id] = float(isd[i])
        for rat in rats:
            for sec in (1, 2, 3):
                p = dict(RAT_DEFAULTS[rat])
                p["e_tilt_deg"] = round(p["e_tilt_deg"] + float(rng.integers(-1, 2)), 1)
                p["mlb_enabled"] = bool(rng.random() < 0.6)
                p["admin_state"] = "UNLOCKED"
                cid = cell_id_of(num, rat, sec)
                cells[cid] = Cell(cid, site_id, num, vendor, rat, sec, float(x), float(y),
                                  (az0 + 120 * (sec - 1)) % 360, RAT_BAND[rat], density, p)

    topo = Topology(sites, cells, {}, isd_map)
    _plan_neighbors(topo)
    _plan_pci(topo, rng)
    return topo


def _plan_neighbors(topo: Topology):
    for rat in RATS:
        layer = topo.layer(rat)
        for c in layer:
            scored = []
            for o in layer:
                if o.site_id == c.site_id:
                    continue
                dx, dy = o.x_km - c.x_km, o.y_km - c.y_km
                dist = math.hypot(dx, dy)
                # 双向朝向：本小区朝向对方，对方也朝向本小区
                f = facing(c.azimuth, dx, dy) * facing(o.azimuth, -dx, -dy)
                scored.append((dist / (0.3 + f), o.cell_id))
            scored.sort()
            geo = [cid for _, cid in scored[:N_GEO_NEIGHBORS]]
            cosite = [o.cell_id for o in layer if o.site_id == c.site_id and o.cell_id != c.cell_id]
            topo.geo_neighbors[c.cell_id] = cosite + geo
            c.neighbors = list(cosite + geo)


def _plan_pci(topo: Topology, rng):
    reverse: dict[str, set] = {}
    for cid, ns in topo.geo_neighbors.items():
        for n in ns:
            reverse.setdefault(n, set()).add(cid)
    for rat in ("LTE", "NR"):
        for c in topo.layer(rat):
            banned = set()
            for n in set(topo.geo_neighbors[c.cell_id]) | reverse.get(c.cell_id, set()):
                banned.add(topo.cells[n].params.get("pci"))
                for nn in topo.geo_neighbors[n]:
                    banned.add(topo.cells[nn].params.get("pci"))
            while True:
                pci = int(rng.integers(0, PCI_MAX[rat] + 1))
                if pci not in banned:
                    c.params["pci"] = pci
                    break
