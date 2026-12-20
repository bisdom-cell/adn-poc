"""因果性测试：同一随机种子的两套仿真做配对对比，只改一个变量，看 KPI 是否按预期方向变化。"""
import numpy as np
import pytest

from adn.faults import FAULT_TYPES, fault_resolved, inject_fault
from adn.kpi import compute_kpis
from adn.params import ParamError
from adn.simulator import NetworkSimulator
from adn.topology import build_topology

STEPS = 96


def _pair(seed=7):
    return (NetworkSimulator(build_topology(60, seed=seed), seed=seed),
            NetworkSimulator(build_topology(60, seed=seed), seed=seed))


def _center_cell(sim, rat="LTE", mlb=None):
    cands = [c for c in sim.topo.layer(rat) if mlb is None or c.params["mlb_enabled"] == mlb]
    return max(cands, key=lambda c: c.density).cell_id


def _agg(df, cells):
    s = df[df.cell_id.isin(cells)].sum(numeric_only=True)
    k = compute_kpis(s.to_frame().T)
    k["cqi"] = df[df.cell_id.isin(cells)]["cqi_avg"].mean()
    k["ho_att"] = s["ho_att"]
    k["ul_noise"] = df[df.cell_id.isin(cells)]["ul_noise_dbm"].mean()
    return k.iloc[0]


def test_topology_shape():
    topo = build_topology(200, seed=1)
    assert len(topo.sites) == 200
    assert {c.vendor for c in topo.cells.values()} == {"ericsson", "huawei", "nokia"}
    assert {c.rat for c in topo.cells.values()} == {"GSM", "UMTS", "LTE", "NR"}
    for c in topo.layer("LTE"):  # PCI 规划无冲突
        assert all(topo.cells[n].params["pci"] != c.params["pci"] for n in topo.geo_neighbors[c.cell_id])


def test_deterministic():
    a, b = _pair()
    assert a.run(4).equals(b.run(4))


def test_param_validation():
    sim, _ = _pair()
    cid = _center_cell(sim)
    with pytest.raises(ParamError):
        sim.apply_cm_change(cid, "e_tilt_deg", 30)
    with pytest.raises(ParamError):
        sim.apply_cm_change(cid, "ttt_ms", 333)
    gsm = sim.topo.layer("GSM")[0].cell_id
    with pytest.raises(ParamError):
        sim.apply_cm_change(gsm, "pci", 10)


def test_overshoot_hurts_neighbors_and_fix_recovers():
    base, test = _pair()
    cid = _center_cell(base)
    nbs = base.topo.geo_neighbors[cid]
    base.run(8), test.run(8)
    old = test.cell(cid).params["e_tilt_deg"]
    test.apply_cm_change(cid, "e_tilt_deg", max(0, old - 5))
    b, t = base.run(STEPS), test.run(STEPS)
    assert _agg(t, nbs)["cqi"] < _agg(b, nbs)["cqi"] - 0.3
    assert _agg(t, [cid])["drop_rate"] > 1.5 * _agg(b, [cid])["drop_rate"]
    # L4 闭环：恢复下倾角后，KPI 回到基线附近
    test.apply_cm_change(cid, "e_tilt_deg", old)
    b2, t2 = base.run(STEPS), test.run(STEPS)
    assert abs(_agg(t2, nbs)["cqi"] - _agg(b2, nbs)["cqi"]) < 0.15
    assert _agg(t2, [cid])["drop_rate"] < 1.3 * _agg(b2, [cid])["drop_rate"]


@pytest.mark.parametrize("ftype,metric,direction", [
    ("tx_power_drop", "rrc_sr", -1),
    ("missing_neighbor", "drop_rate", +1),
    ("ho_late", "ho_sr", -1),
    ("ho_pingpong", "ho_att", +1),
    ("pci_conflict", "ho_sr", -1),
    ("congestion", "prb_util", +1),
    ("ul_interference", "ul_noise", +1),
    ("transport_flap", "availability", -1),
    ("rf_unit_failure", "availability", -1),
    ("vswr", "rrc_sr", -1),
    ("sleeping_cell", "traffic_users", -1),
    ("sync_loss", "cqi", -1),
    ("overshoot", "drop_rate", +1),
])
def test_each_fault_moves_kpi(ftype, metric, direction):
    base, test = _pair()
    rat = "NR" if ftype == "sync_loss" else "LTE"
    cid = _center_cell(test, rat, mlb=False if ftype == "congestion" else None)
    base.run(4), test.run(4)
    rec = inject_fault(test, ftype, cid, np.random.default_rng(0))
    assert rec["remediation"]["type"] in ("cm_change", "ticket", "action")
    b, t = base.run(STEPS), test.run(STEPS)
    if metric == "prb_util":
        vb, vt = b[b.cell_id == cid]["prb_util_pct"].mean(), t[t.cell_id == cid]["prb_util_pct"].mean()
    elif metric == "traffic_users":
        vb, vt = b[b.cell_id == cid]["users_avg"].mean(), t[t.cell_id == cid]["users_avg"].mean()
    else:
        vb, vt = _agg(b, [cid])[metric], _agg(t, [cid])[metric]
    assert np.sign(vt - vb) == direction, (ftype, metric, vb, vt)
    assert abs(vt - vb) > 0.05 * abs(vb) + 1e-3, (ftype, metric, vb, vt)


@pytest.mark.parametrize("ftype", [k for k, v in FAULT_TYPES.items() if v.auto_fixable])
def test_auto_fixable_faults_are_resolved_by_remediation(ftype):
    sim, _ = _pair()
    rat = "LTE"
    cid = _center_cell(sim, rat, mlb=False if ftype == "congestion" else None)
    rec = inject_fault(sim, ftype, cid, np.random.default_rng(0))
    assert not fault_resolved(sim, rec["fault_id"])
    rem = rec["remediation"]
    if rem["type"] == "action":
        sim.reset_cell(rem["cell_id"])
    else:
        for ch in rem["changes"]:
            if ch["param"] == "neighbor_add":
                sim.add_neighbor(ch["cell_id"], ch["value"])
            else:
                sim.apply_cm_change(ch["cell_id"], ch["param"], ch["value"])
    assert fault_resolved(sim, rec["fault_id"])


def test_rollback():
    sim, _ = _pair()
    cid = _center_cell(sim)
    old = sim.cell(cid).params["a3_offset_db"]
    rec = sim.apply_cm_change(cid, "a3_offset_db", 9.0)
    sim.rollback(rec["change_id"])
    assert sim.cell(cid).params["a3_offset_db"] == old
    assert len(sim.cm_log) == 2
