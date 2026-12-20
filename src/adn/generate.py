"""生成一套完整的多厂商仿真数据集（含真值标签）。

输出目录结构：
  raw/<vendor>/pm|cm|fm/   各厂商风格的原始文件（Agent 只能看到这一层 + inventory）
  inventory/topology.csv    厂商无关的资源清单（来自规划库，现网通常也有）
  canonical/                仿真器内部的统一格式数据（用于开发调试和校验归一化）
  labels/ground_truth.json  故障真值（评测用，对 Agent 不可见）
"""
from __future__ import annotations

import copy
import json
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from .faults import FAULT_TYPES, inject_fault
from .simulator import STEP_MIN, NetworkSimulator
from .topology import build_topology
from .vendors import ADAPTERS

STEPS_PER_DAY = 24 * 60 // STEP_MIN
NOISE_ALARMS = [("FAN_FAILURE", "minor"), ("HIGH_TEMPERATURE", "warning"),
                ("DOOR_OPEN", "warning"), ("POWER_SUPPLY_WARN", "minor")]


def _pick_cells(topo, rng, n_faults):
    """为每个故障挑一个小区：各类故障轮流出现，故障之间至少隔开两跳邻区，避免真值混叠。"""
    types = list(FAULT_TYPES)
    order = types + [str(x) for x in rng.choice(types, max(0, n_faults - len(types)))]
    order = order[:n_faults]
    rng.shuffle(order)
    # 候选小区少的故障类型（仅 NR、需 MLB 关闭）先挑，避免被邻区屏蔽规则挤掉
    order.sort(key=lambda f: f not in ("sync_loss", "congestion"))
    blocked: set[str] = set()
    picks = []
    for ft in order:
        spec = FAULT_TYPES[ft]
        cands = [c for c in topo.cells.values() if c.rat in spec.rats and c.cell_id not in blocked
                 and c.density > 0.6]
        if ft == "congestion":
            cands = [c for c in cands if not c.params["mlb_enabled"] and c.density > 1.1]
        if not cands:
            continue
        c = cands[int(rng.integers(len(cands)))]
        picks.append((ft, c.cell_id))
        site_cells = [o.cell_id for o in topo.cells.values() if o.site_id == c.site_id]
        for sc in site_cells:
            blocked.add(sc)
            for n in topo.geo_neighbors[sc]:
                blocked.add(n)
                site_n = topo.cells[n].site_id
                blocked.update(o.cell_id for o in topo.cells.values() if o.site_id == site_n)
    return picks


@dataclass
class Scenario:
    sim: NetworkSimulator
    labels: list[dict]  # 故障注入后才会填充
    total_steps: int
    cm_start: dict


def build_scenario(n_sites: int = 200, days: int = 7, n_faults: int = 15, seed: int = 42, warmup_days: int = 2,
                   start: datetime = datetime(2026, 12, 1, tzinfo=timezone.utc),
                   persistent: bool = False) -> Scenario:
    """构建仿真场景并排好故障、干扰项的时间表，但不运行。离线数据集和在线环境共用。

    persistent=True 时所有故障都持续到被处理为止（不会自行结束），用于评测和闭环演示。
    """
    rng = np.random.default_rng(seed + 1000)
    topo = build_topology(n_sites, seed=seed)
    sim = NetworkSimulator(topo, seed=seed, start=start)
    cm_start = copy.deepcopy(sim.cm_snapshot())
    total = days * STEPS_PER_DAY
    labels: list[dict] = []

    # ---- 故障
    for ft, cid in _pick_cells(topo, rng, n_faults):
        step = int(rng.integers(min(warmup_days * STEPS_PER_DAY, total // 2), total - 24))
        spec = FAULT_TYPES[ft]
        if persistent:
            dur = None
        elif spec.category == "traffic":
            dur = int(rng.integers(16, 25))
        elif spec.category == "physical" and rng.random() < 0.4:
            dur = int(rng.integers(STEPS_PER_DAY // 2, 2 * STEPS_PER_DAY))
        else:
            dur = None  # 持续到数据集结束，等待 Agent 处理
        sim.schedule(step, lambda s, ft=ft, cid=cid, dur=dur: labels.append(inject_fault(s, ft, cid, rng, dur)))

    # ---- 干扰项 1：正常的日常优化变更（不应被误判为根因）
    all_cells = list(topo.cells)
    for _ in range(max(10, len(all_cells) // 50)):
        cid = all_cells[int(rng.integers(len(all_cells)))]
        step = int(rng.integers(0, total))
        choice = int(rng.integers(3))

        def benign(s, cid=cid, choice=choice):
            c = s.cell(cid)
            if choice == 0:
                s.apply_cm_change(cid, "ttt_ms", int(rng.choice([256, 480])), "ops_opt", "常规优化")
            elif choice == 1:
                s.apply_cm_change(cid, "cio_db", float(rng.choice([-1.0, 1.0])), "ops_opt", "常规优化")
            else:
                t = c.params["e_tilt_deg"] + float(rng.choice([-1.0, 1.0]))
                s.apply_cm_change(cid, "e_tilt_deg", min(15.0, max(0.0, t)), "ops_opt", "常规优化")
        sim.schedule(step, benign)

    # ---- 干扰项 2：与业务无关的噪声告警
    n_noise = int(len(all_cells) * days / 60)
    for _ in range(n_noise):
        cid = all_cells[int(rng.integers(len(all_cells)))]
        step = int(rng.integers(0, total))
        at, sev = NOISE_ALARMS[int(rng.integers(len(NOISE_ALARMS)))]
        dur_s = int(rng.integers(600, 6 * 3600))
        off = int(rng.integers(0, STEP_MIN * 60))
        sim.schedule(step, lambda s, cid=cid, at=at, sev=sev, dur_s=dur_s, off=off:
                     s._transient_alarm(cid, at, sev, s.now + timedelta(seconds=off), dur_s))

    return Scenario(sim, labels, total, cm_start)


def generate_dataset(out_dir: str | Path, n_sites: int = 200, days: int = 7, n_faults: int = 15,
                     seed: int = 42, warmup_days: int = 2,
                     start: datetime = datetime(2026, 12, 1, tzinfo=timezone.utc), verbose: bool = True,
                     persistent: bool = False) -> dict:
    out = Path(out_dir)
    sc = build_scenario(n_sites, days, n_faults, seed, warmup_days, start, persistent)
    sim, labels, total, cm_start, topo = sc.sim, sc.labels, sc.total_steps, sc.cm_start, sc.sim.topo

    # ---- 运行
    frames = []
    for i in range(total):
        frames.append(sim.step())
        if verbose and (i + 1) % STEPS_PER_DAY == 0:
            print(f"  simulated day {(i + 1) // STEPS_PER_DAY}/{days}")
    pm = pd.concat(frames, ignore_index=True)
    end_time = sim.now
    for a in sim.alarm_log:  # 数据集结束时尚未清除的告警
        if a["cleared_utc"] and datetime.fromisoformat(a["cleared_utc"]) > end_time:
            a["cleared_utc"] = None
    alarms = sorted(sim.alarm_log, key=lambda a: a["raised_utc"])
    cm_log = sorted(sim.cm_log, key=lambda r: r["time_utc"])

    # ---- 写 canonical / inventory / labels
    (out / "canonical").mkdir(parents=True, exist_ok=True)
    (out / "inventory").mkdir(parents=True, exist_ok=True)
    (out / "labels").mkdir(parents=True, exist_ok=True)
    pm.assign(time_utc=pm["time_utc"].map(lambda t: t.isoformat())).to_csv(out / "canonical/pm.csv.gz", index=False)
    pd.DataFrame(cm_log).to_csv(out / "canonical/cm_changes.csv", index=False)
    pd.DataFrame(alarms).to_csv(out / "canonical/alarms.csv", index=False)
    json.dump(cm_start, open(out / "canonical/cm_start.json", "w"), indent=1)
    json.dump(sim.cm_snapshot(), open(out / "canonical/cm_end.json", "w"), indent=1)
    pd.DataFrame(topo.to_records()).to_csv(out / "inventory/topology.csv", index=False)
    json.dump(labels, open(out / "labels/ground_truth.json", "w"), ensure_ascii=False, indent=1, default=str)

    # ---- 写各厂商原始文件
    vendor_of = {cid: c.vendor for cid, c in topo.cells.items()}
    rats = {cid: c.rat for cid, c in topo.cells.items()}
    for name, ad in ADAPTERS.items():
        base = out / "raw" / name
        mine = {cid for cid, v in vendor_of.items() if v == name}
        ad.export_pm(pm[pm["cell_id"].isin(mine)], base / "pm")
        ext = {"ericsson": "csv", "huawei": "mml", "nokia": "xml"}[name]
        ad.export_cm({k: v for k, v in cm_start.items() if k in mine}, rats, base / "cm" / f"cm_snapshot_start.{ext}")
        logext = {"ericsson": "csv", "huawei": "txt", "nokia": "csv"}[name]
        ad.export_cm_log([r for r in cm_log if r["cell_id"] in mine], rats, base / "cm" / f"change_log.{logext}")
        ad.export_fm([a for a in alarms if a["cell_id"] in mine], base / "fm" / "alarms.csv")

    manifest = dict(
        generated_by="adn.generate", seed=seed, n_sites=n_sites, n_cells=len(topo.cells), days=days,
        persistent_faults=persistent,
        start_utc=start.isoformat(), end_utc=end_time.isoformat(), step_minutes=STEP_MIN,
        cells_by_rat=dict(Counter(c.rat for c in topo.cells.values())),
        cells_by_vendor=dict(Counter(c.vendor for c in topo.cells.values())),
        n_faults=len(labels), faults_by_type=dict(Counter(lb["type"] for lb in labels)),
        n_cm_changes=len(cm_log), n_alarms=len(alarms), pm_rows=len(pm),
        note="厂商计数器名、告警号、MML/XML 结构均为风格化模拟，非官方清单。labels/ 仅供评测，不得暴露给 Agent。",
    )
    json.dump(manifest, open(out / "manifest.json", "w"), ensure_ascii=False, indent=1)
    return manifest
