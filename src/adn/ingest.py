"""从各厂商原始文件加载并归一化为统一模型。这是后续 Agent 工具层读取数据的唯一入口。"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from .simulator import COUNTERS
from .vendors import ADAPTERS


@dataclass
class NetworkData:
    topology: pd.DataFrame
    pm: pd.DataFrame
    cm_snapshot: dict
    cm_changes: pd.DataFrame
    alarms: pd.DataFrame


def load_raw(dataset_dir: str | Path) -> NetworkData:
    root = Path(dataset_dir)
    pms, snap, changes, alarms = [], {}, [], []
    for name, ad in ADAPTERS.items():
        base = root / "raw" / name
        if not base.exists():
            continue
        pms.append(ad.parse_pm(base / "pm"))
        cm_file = next((base / "cm").glob("cm_snapshot_start.*"))
        snap.update(ad.parse_cm(cm_file))
        log_file = next((base / "cm").glob("change_log.*"))
        changes += [dict(r, vendor=name) for r in ad.parse_cm_log(log_file)]
        alarms += [dict(a, vendor=name) for a in ad.parse_fm(base / "fm" / "alarms.csv")]
    pm = pd.concat(pms, ignore_index=True).sort_values(["time_utc", "cell_id"]).reset_index(drop=True)
    for c in COUNTERS:
        if c not in ("users_avg", "cqi_avg", "ul_noise_dbm", "dl_user_thp_mbps", "prb_util_pct", "dl_vol_mb", "ul_vol_mb"):
            pm[c] = pm[c].round(0).astype("Int64")
    cm_changes = pd.DataFrame(changes)
    if len(cm_changes):
        cm_changes = cm_changes.sort_values("time_utc").reset_index(drop=True)
    al = pd.DataFrame(alarms)
    if len(al):
        al = al.sort_values("raised_utc").reset_index(drop=True)
    topo = pd.read_csv(root / "inventory" / "topology.csv")
    return NetworkData(topo, pm, snap, cm_changes, al)
