"""多厂商导出 -> 解析 的往返一致性：归一化必须无损（除厂商单位导致的舍入）。"""
import json

import numpy as np
import pandas as pd

from adn.ingest import load_raw
from adn.simulator import COUNTERS
from adn.vendors import ADAPTERS


def test_dn_roundtrip():
    for ad in ADAPTERS.values():
        for cid in ("S0001-LTE-1", "S0123-NR-3", "S0042-UMTS-2", "S0200-GSM-1"):
            assert ad.parse_dn(ad.dn(cid)) == cid


def test_pm_roundtrip(small_dataset):
    out, _ = small_dataset
    nd = load_raw(out)
    can = pd.read_csv(out / "canonical/pm.csv.gz")
    can["time_utc"] = pd.to_datetime(can["time_utc"], utc=True)
    m = can.merge(nd.pm, on=["time_utc", "cell_id"], suffixes=("_c", "_r"))
    assert len(m) == len(can) == len(nd.pm)
    for c in COUNTERS:
        a, b = m[c + "_c"].astype(float), m[c + "_r"].astype(float)
        assert (a.isna() == b.isna()).all(), c
        tol = 0.051 if c == "prb_util_pct" else 1e-6  # 爱立信千分比精度
        assert np.nanmax(np.abs(a - b)) <= tol, c


def test_cm_fm_roundtrip(small_dataset):
    out, _ = small_dataset
    nd = load_raw(out)
    cm = json.load(open(out / "canonical/cm_start.json"))
    assert set(cm) == set(nd.cm_snapshot)
    for cid, cfg in cm.items():
        got = nd.cm_snapshot[cid]
        for k, v in cfg["params"].items():
            if v is not None:
                assert got["params"][k] == v, (cid, k)
        assert sorted(got["neighbors"]) == sorted(cfg["neighbors"])
    changes = pd.read_csv(out / "canonical/cm_changes.csv")
    assert len(changes) == len(nd.cm_changes)
    alarms = pd.read_csv(out / "canonical/alarms.csv")
    assert len(alarms) == len(nd.alarms)
    assert set(alarms["alarm_type"]) == set(nd.alarms["alarm_type"])


def test_vendor_files_are_heterogeneous(small_dataset):
    out, _ = small_dataset
    raw = out / "raw"
    assert list((raw / "ericsson/pm").glob("A*.pm.csv.gz"))
    assert "MOD RET:" in (raw / "huawei/cm/cm_snapshot_start.mml").read_text()
    assert "<raml" in (raw / "nokia/cm/cm_snapshot_start.xml").read_text()
    assert "告警ID" in (raw / "huawei/fm/alarms.csv").read_text(encoding="utf-8")
