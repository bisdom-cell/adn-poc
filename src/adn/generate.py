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
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from .faults import ALL_FAULT_TYPES, FAULT_TYPES, HUMAN_OPS, UNSEEN_FAULT_TYPES, inject_fault
from .params import RAT_DEFAULTS
from .simulator import STEP_MIN, NetworkSimulator
from .topology import build_topology
from .vendors import ADAPTERS

STEPS_PER_DAY = 24 * 60 // STEP_MIN
NOISE_ALARMS = [("FAN_FAILURE", "minor"), ("HIGH_TEMPERATURE", "warning"),
                ("DOOR_OPEN", "warning"), ("POWER_SUPPLY_WARN", "minor")]


def _block_around(topo, blocked: set[str], cell_id: str):
    """把一个故障周围两跳以内的小区都标记为“不再放别的故障”。"""
    site = topo.cells[cell_id].site_id
    for sc in [o.cell_id for o in topo.cells.values() if o.site_id == site]:
        blocked.add(sc)
        for n in topo.geo_neighbors[sc]:
            blocked.add(n)
            site_n = topo.cells[n].site_id
            blocked.update(o.cell_id for o in topo.cells.values() if o.site_id == site_n)


def _pick_cells(topo, rng, n_faults, blocked: set[str] | None = None):
    """为每个故障挑一个小区：各类故障轮流出现，故障之间至少隔开两跳邻区，避免真值混叠。"""
    types = list(FAULT_TYPES)
    order = types + [str(x) for x in rng.choice(types, max(0, n_faults - len(types)))]
    order = order[:n_faults]
    rng.shuffle(order)
    # 候选小区少的故障类型（仅 NR、需 MLB 关闭）先挑，避免被邻区屏蔽规则挤掉
    order.sort(key=lambda f: f not in ("sync_loss", "congestion"))
    blocked = set() if blocked is None else blocked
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
        _block_around(topo, blocked, c.cell_id)
    return picks


@dataclass(frozen=True)
class Variant:
    """在基础场景上追加的“难题”，第 4 步的鲁棒性评测用。

    全部使用独立的随机数流：同一个 seed 下，开不开这些选项，基础故障的类型、小区、时间、幅度都完全一样，
    所以可以拿两份数据做配对比较。缺省全部关闭，生成的数据和第 1~3 步一致。
    """
    unseen: int = 0                   # 追加多少个 Agent 侧没见过的故障（UNSEEN_FAULT_TYPES 轮流出现）
    overlap: int = 0                  # 给多少个基础故障在同站或邻站再叠一个不同类型的故障
    stale_alarms: float = 0.0         # 多大比例的“无告警故障”小区上，挂着一条与故障无关的长期驻波告警
    coincident_changes: float = 0.0   # 多大比例的物理、话务故障，在发生前一小时内同小区正好有一次无关的日常变更
    # 第 8 步：多大比例的物理、话务故障旁边，有一个小区的下倾角或功率按规划就明显偏离典型值。它本身没有问题，
    # 从参数上看却和误改一样，把它“改回典型值”就是改错了。其中一半从第一天起就是这样，没有变更记录；另一半是故障
    # 之前的一两天里才按规划调过去的，变更日志里有记录，从日志上看也和误改一样
    planned_offsets: float = 0.0

    def any(self) -> bool:
        return bool(self.unseen or self.overlap or self.stale_alarms or self.coincident_changes or self.planned_offsets)


# 第二个故障选什么类型：和第一个不同性质，这样“只处理其中一个”不能让网络完全恢复
_PARTNER_TYPES = {"config": ("ul_interference", "rf_unit_failure", "vswr", "sleeping_cell"),
                  "physical": ("tx_power_drop", "missing_neighbor", "ho_late", "overshoot"),
                  "traffic": ("ul_interference", "vswr", "tx_power_drop")}
_NO_ALARM_TYPES = ("overshoot", "tx_power_drop", "missing_neighbor", "ho_late", "ho_pingpong", "pci_conflict",
                   "congestion", "sleeping_cell", "ul_interference")
_NO_CHANGE_TYPES = ("congestion", "sleeping_cell", "ul_interference", "transport_flap", "rf_unit_failure", "vswr",
                    "sync_loss")


def _schedule_variant(sim, topo, labels, base: list[tuple[str, str, int]], blocked: set[str], v: Variant,
                      seed: int, total: int, warm: int, persistent: bool, tags: dict, cm_start: dict):
    """按 Variant 追加难题。base 是基础故障 (类型, 小区, 开始步)；tags 用来给基础故障的真值打标签。

    返回实际排上的数量。网络太小、基础故障太多时，没见过的故障可能找不到两跳以外的位置，排上的会比要求的少。
    """
    rng = np.random.default_rng(seed + 2000)
    placed = dict(unseen=0, overlap=0, stale_alarms=0, coincident_changes=0)
    faulty = {cid for _, cid, _ in base}       # 会出故障的小区

    def add_fault(ft, cid, step, tag):
        faulty.add(cid)
        spec = ALL_FAULT_TYPES[ft]
        dur = None if persistent or spec.category == "config" else int(rng.integers(STEPS_PER_DAY, 2 * STEPS_PER_DAY))

        def run(s, ft=ft, cid=cid, dur=dur, tag=tag):
            rec = inject_fault(s, ft, cid, rng, dur)
            rec["tags"].append(tag)
            labels.append(rec)
        sim.schedule(step, run)

    # ---- 没见过的故障：放在离基础故障两跳以外的地方
    names = list(UNSEEN_FAULT_TYPES)
    for i in range(v.unseen):
        ft = names[i % len(names)]
        spec = UNSEEN_FAULT_TYPES[ft]
        cands = [c for c in topo.cells.values() if c.rat in spec.rats and c.cell_id not in blocked and c.density > 0.6]
        if not cands:
            continue
        c = cands[int(rng.integers(len(cands)))]
        _block_around(topo, blocked, c.cell_id)
        add_fault(ft, c.cell_id, int(rng.integers(warm, total - 24)), "unseen")
        placed["unseen"] += 1

    # ---- 故障叠加：在基础故障的同站或邻站再放一个不同性质的故障，前后相差不超过 6 小时
    if v.overlap and base:
        for i in rng.permutation(len(base))[: v.overlap]:
            ft0, cid0, step0 = base[int(i)]
            c0 = topo.cells[cid0]
            hit = {o.cell_id for o in topo.cells.values() if o.site_id == c0.site_id and o.rat == c0.rat} \
                if ft0 in ("sync_loss", "transport_flap") else {cid0}
            cosite = [o.cell_id for o in topo.cells.values()
                      if o.site_id == c0.site_id and o.rat == c0.rat and o.cell_id not in hit]
            nearby = [n for n in topo.geo_neighbors[cid0] if topo.cells[n].site_id != c0.site_id]
            pool = cosite if (cosite and rng.random() < 0.5) or not nearby else nearby
            cid1 = pool[int(rng.integers(len(pool)))]
            kinds = [t for t in _PARTNER_TYPES[FAULT_TYPES[ft0].category]
                     if t != ft0 and topo.cells[cid1].rat in FAULT_TYPES[t].rats]
            ft1 = kinds[int(rng.integers(len(kinds)))]
            step1 = int(np.clip(step0 + int(rng.integers(-24, 25)), warm, total - 24))
            tags.setdefault((ft0, cid0), []).append("overlap")
            add_fault(ft1, cid1, step1, "overlap")
            placed["overlap"] += 1

    # ---- 误导项 1：与故障无关的长期硬件告警（驻波轻微超标，几周前就在，那时 KPI 是正常的）
    if v.stale_alarms:
        for ft0, cid0, _ in base:
            if ft0 in _NO_ALARM_TYPES and rng.random() < v.stale_alarms:
                days = float(rng.uniform(20, 60))
                tags.setdefault((ft0, cid0), []).append("stale_alarm")
                placed["stale_alarms"] += 1
                sim.schedule(0, lambda s, cid=cid0, days=days: s.raise_alarm(
                    cid, "VSWR_HIGH", "minor", when=s.start - timedelta(days=days), text="驻波比轻微超标"))

    # ---- 误导项 2：故障发生前一小时内，同一个小区正好有一次无关的日常变更
    if v.coincident_changes:
        for ft0, cid0, step0 in base:
            if ft0 in _NO_CHANGE_TYPES and rng.random() < v.coincident_changes:
                # 只用触发时间这个对仿真没有物理影响的参数：这样加不加误导项，PM 数据逐位相同，
                # 评测结果的差别就只能来自误导项本身
                lead = int(rng.integers(1, 5))
                value = int(rng.choice([256, 480]))
                tags.setdefault((ft0, cid0), []).append("coincident_change")
                placed["coincident_changes"] += 1
                sim.schedule(max(0, step0 - lead), lambda s, cid=cid0, value=value:
                             s.apply_cm_change(cid, "ttt_ms", value, "ops_opt", "常规优化"))

    # ---- 误导项 3：旁边有一个小区的参数按规划就偏离典型值，覆盖按它设计，KPI 正常。
    #      一半从第一天起就是这样；另一半是故障之前 8 小时到两天里才调过去的，日志里有一条和误改一样的记录
    if v.planned_offsets:
        own = np.random.default_rng(seed + 4000)
        taken: set[str] = set()
        for ft0, cid0, step0 in base:
            if ft0 not in _NO_CHANGE_TYPES or own.random() >= v.planned_offsets:
                continue
            cands = [n for n in topo.geo_neighbors[cid0] if n not in faulty and n not in taken]
            if not cands:
                continue
            c = topo.cells[cands[int(own.integers(len(cands)))]]
            taken.add(c.cell_id)
            if c.rat != "GSM" and own.random() < 0.5:
                param, delta = "e_tilt_deg", -float(own.integers(3, 5))
            else:
                param, delta = "tx_power_dbm", -float(own.integers(4, 7))
            value = RAT_DEFAULTS[c.rat][param] + delta
            lead, recent, op = int(own.integers(STEPS_PER_DAY // 3, 2 * STEPS_PER_DAY)), own.random() < 0.5, str(own.choice(HUMAN_OPS))
            if recent and step0 - lead >= 4:
                def run(s, c=c, param=param, value=value, op=op):
                    c.plan[param] = value
                    s.apply_cm_change(c.cell_id, param, value, op, "覆盖优化")
                sim.schedule(step0 - lead, run)
                placed["planned_logged"] = placed.get("planned_logged", 0) + 1
            else:
                c.plan[param] = c.params[param] = value
                cm_start[c.cell_id]["params"][param] = value
            tags.setdefault((ft0, cid0), []).append("planned_offset")
            placed["planned_offsets"] = placed.get("planned_offsets", 0) + 1
    return placed


@dataclass
class Scenario:
    sim: NetworkSimulator
    labels: list[dict]  # 故障注入后才会填充
    total_steps: int
    cm_start: dict
    placed: dict = field(default_factory=dict)   # 实际排上的数量：base 基础故障，其余见 _schedule_variant


def build_scenario(n_sites: int = 200, days: int = 7, n_faults: int = 15, seed: int = 42, warmup_days: int = 2,
                   start: datetime = datetime(2026, 12, 1, tzinfo=timezone.utc),
                   persistent: bool = False, variant: Variant | None = None) -> Scenario:
    """构建仿真场景并排好故障、干扰项的时间表，但不运行。离线数据集和在线环境共用。

    persistent=True 时所有故障都持续到被处理为止（不会自行结束），用于评测和闭环演示。
    variant 在基础场景上追加第 4 步的难题（没见过的故障、故障叠加、误导性的告警和变更）。
    """
    rng = np.random.default_rng(seed + 1000)
    topo = build_topology(n_sites, seed=seed)
    sim = NetworkSimulator(topo, seed=seed, start=start)
    cm_start = copy.deepcopy(sim.cm_snapshot())
    total = days * STEPS_PER_DAY
    warm = min(warmup_days * STEPS_PER_DAY, total // 2)
    labels: list[dict] = []
    blocked: set[str] = set()
    base: list[tuple[str, str, int]] = []
    tags: dict[tuple[str, str], list[str]] = {}   # 基础故障的难题标签，由 _schedule_variant 填写

    # ---- 故障
    for ft, cid in _pick_cells(topo, rng, n_faults, blocked):
        step = int(rng.integers(warm, total - 24))
        spec = FAULT_TYPES[ft]
        if persistent:
            dur = None
        elif spec.category == "traffic":
            dur = int(rng.integers(16, 25))
        elif spec.category == "physical" and rng.random() < 0.4:
            dur = int(rng.integers(STEPS_PER_DAY // 2, 2 * STEPS_PER_DAY))
        else:
            dur = None  # 持续到数据集结束，等待 Agent 处理

        def run(s, ft=ft, cid=cid, dur=dur):
            rec = inject_fault(s, ft, cid, rng, dur)
            rec["tags"] += tags.get((ft, cid), [])
            labels.append(rec)
        sim.schedule(step, run)
        base.append((ft, cid, step))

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

    placed = dict(base=len(base))
    if variant is not None and variant.any():
        placed.update(_schedule_variant(sim, topo, labels, base, blocked, variant, seed, total, warm, persistent, tags, cm_start))
    return Scenario(sim, labels, total, cm_start, placed)


def generate_dataset(out_dir: str | Path, n_sites: int = 200, days: int = 7, n_faults: int = 15,
                     seed: int = 42, warmup_days: int = 2,
                     start: datetime = datetime(2026, 12, 1, tzinfo=timezone.utc), verbose: bool = True,
                     persistent: bool = False, variant: Variant | None = None) -> dict:
    out = Path(out_dir)
    sc = build_scenario(n_sites, days, n_faults, seed, warmup_days, start, persistent, variant)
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
        persistent_faults=persistent, variant=asdict(variant) if variant else None, scheduled=sc.placed,
        faults_by_tag=dict(Counter(t for lb in labels for t in lb.get("tags", []))),
        start_utc=start.isoformat(), end_utc=end_time.isoformat(), step_minutes=STEP_MIN,
        cells_by_rat=dict(Counter(c.rat for c in topo.cells.values())),
        cells_by_vendor=dict(Counter(c.vendor for c in topo.cells.values())),
        n_faults=len(labels), faults_by_type=dict(Counter(lb["type"] for lb in labels)),
        n_cm_changes=len(cm_log), n_alarms=len(alarms), pm_rows=len(pm),
        note="厂商计数器名、告警号、MML/XML 结构均为风格化模拟，非官方清单。labels/ 仅供评测，不得暴露给 Agent。",
    )
    json.dump(manifest, open(out / "manifest.json", "w"), ensure_ascii=False, indent=1)
    return manifest
