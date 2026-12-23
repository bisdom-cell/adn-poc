"""因果式网络仿真器（简化的数字孪生）。

核心要求：参数变更、硬件故障、话务变化都要“因果地”影响 KPI，
这样 L4 闭环下发参数后，仿真网络能给出真实可验证的反馈，
而不是回放一段事先录好的数据。

模型是经验公式级别的近似（覆盖半径、重叠干扰、SINR、负载、切换），
目标是“方向正确、幅度合理”，不是链路级精度。
"""
from __future__ import annotations

import itertools
from collections import defaultdict
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

from .params import RAT_DEFAULTS, RATS, validate_param
from .topology import Topology, facing

STEP_MIN = 15
STEP_S = STEP_MIN * 60
LOCAL_TZ_OFFSET_H = 8  # 话务潮汐按本地时间（UTC+8）

COUNTERS = [
    "rrc_att", "rrc_succ",          # RRC 连接建立
    "sess_att", "sess_succ",        # 业务承载建立（LTE E-RAB / NR QoS Flow / 2G3G 呼叫或 RAB）
    "sess_drop", "sess_rel",        # 异常释放（掉话） / 总释放
    "ho_att", "ho_succ",            # 出切换执行
    "prb_util_pct", "users_avg",
    "dl_vol_mb", "ul_vol_mb", "dl_user_thp_mbps",
    "cqi_avg", "ul_noise_dbm", "unavail_s",
]

HOURLY = np.array([0.30, 0.22, 0.17, 0.15, 0.15, 0.18, 0.30, 0.50, 0.70, 0.80, 0.85, 0.88,
                   0.85, 0.82, 0.83, 0.85, 0.88, 0.90, 0.92, 0.97, 1.00, 0.95, 0.75, 0.50])

RAT_CFG = {
    #        峰值用户  容量(用户@CQI10)  带宽MHz  峰值频谱效率  每用户15min流量MB  移动性
    "GSM": dict(users=8, cap=30, bw=0.6, se=0.5, vol=0.3, mob=0.25),
    "UMTS": dict(users=12, cap=40, bw=5, se=1.5, vol=5, mob=0.28),
    "LTE": dict(users=45, cap=110, bw=20, se=4.5, vol=25, mob=0.30),
    "NR": dict(users=30, cap=160, bw=100, se=5.5, vol=60, mob=0.35),
}

PHYS_KEYS = ("ul_extra_db", "flap", "hw_down", "sleeping", "vswr_db", "sync_loss", "traffic_mult", "bh_limit",
             "dl_extra_db")   # dl_extra_db：额外的下行干扰（dB）。只有第 6 步的评测考题会设置它，见 stress.py
# 小区个体偏置在这个范围内属于日常调整，落在切换迟滞的余量里，不影响切换时机；超出的部分才会改变切换早晚
CIO_HO_DEADBAND_DB = 3.0


def _sigmoid(x):
    return 1.0 / (1.0 + np.exp(-x))


class LayerModel:
    """同一制式（同频层）内的几何关系，预计算一次。"""

    def __init__(self, topo: Topology, rat: str):
        cells = topo.layer(rat)
        self.rat = rat
        self.ids = [c.cell_id for c in cells]
        self.idx = {cid: i for i, cid in enumerate(self.ids)}
        n = len(cells)
        self.n = n
        x = np.array([c.x_km for c in cells])
        y = np.array([c.y_km for c in cells])
        self.isd = np.array([topo.isd_km[c.site_id] for c in cells])
        self.base_users = np.array([RAT_CFG[rat]["users"] * c.density for c in cells])
        site = np.array([c.site_num for c in cells])
        self.D = np.hypot(x[:, None] - x[None, :], y[:, None] - y[None, :])
        self.same_site = site[:, None] == site[None, :]
        self.F = np.empty((n, n))
        for i, c in enumerate(cells):
            for j, o in enumerate(cells):
                self.F[i, j] = 1.0 if i == j else facing(c.azimuth, o.x_km - c.x_km, o.y_km - c.y_km)
        # 几何邻区矩阵（真值），用于话务迁移、移动性分摊
        self.G = np.zeros((n, n))
        for i, cid in enumerate(self.ids):
            for nb in topo.geo_neighbors[cid]:
                self.G[i, self.idx[nb]] = 1.0
        self.geo_lists = {cid: list(topo.geo_neighbors[cid]) for cid in self.ids}


class NetworkSimulator:
    def __init__(self, topo: Topology, seed: int = 0,
                 start: datetime = datetime(2026, 12, 1, tzinfo=timezone.utc)):
        self.topo = topo
        self.rng = np.random.default_rng(seed)
        self.start = start
        self.t = 0  # 当前步序号（下一步要计算的时段）
        self.layers = {rat: LayerModel(topo, rat) for rat in RATS if topo.layer(rat)}
        self.phys: dict[str, dict] = defaultdict(dict)
        self.prev_load = {rat: np.full(m.n, 0.4) for rat, m in self.layers.items()}
        self.prev_cqi = {rat: np.full(m.n, 10.0) for rat, m in self.layers.items()}
        self.cm_log: list[dict] = []
        self.alarm_log: list[dict] = []
        self.active_alarms: dict[tuple, dict] = {}
        self.faults: dict[str, dict] = {}
        self._scheduled: dict[int, list] = defaultdict(list)
        self._ids = itertools.count(1)

    # ------------------------------------------------------------------ 时间
    def time_of(self, step: int) -> datetime:
        return self.start + timedelta(minutes=STEP_MIN * step)

    @property
    def now(self) -> datetime:
        return self.time_of(self.t)

    def schedule(self, step: int, fn):
        self._scheduled[step].append(fn)

    # ------------------------------------------------------------------ CM 操作（L4 闭环的执行面）
    def cell(self, cell_id: str):
        try:
            return self.topo.cells[cell_id]
        except KeyError:
            raise KeyError(f"unknown cell: {cell_id}") from None

    def apply_cm_change(self, cell_id: str, param: str, value, operator: str = "agent",
                        reason: str = "", when: datetime | None = None) -> dict:
        c = self.cell(cell_id)
        new = validate_param(c.rat, param, value)
        old = c.params.get(param)
        c.params[param] = new
        return self._log_cm(cell_id, param, old, new, operator, reason, when)

    def add_neighbor(self, cell_id: str, target: str, operator: str = "agent", reason: str = "",
                     when: datetime | None = None) -> dict:
        c, t = self.cell(cell_id), self.cell(target)
        if t.rat != c.rat or target == cell_id:
            raise ValueError("neighbor must be another cell of the same RAT")
        if target not in c.neighbors:
            c.neighbors.append(target)
        return self._log_cm(cell_id, "neighbor_add", None, target, operator, reason, when)

    def remove_neighbor(self, cell_id: str, target: str, operator: str = "agent", reason: str = "",
                        when: datetime | None = None) -> dict:
        c = self.cell(cell_id)
        if target in c.neighbors:
            c.neighbors.remove(target)
        return self._log_cm(cell_id, "neighbor_remove", target, None, operator, reason, when)

    def rollback(self, change_id: str, operator: str = "agent") -> dict:
        rec = next(r for r in self.cm_log if r["change_id"] == change_id)
        if rec["param"] == "neighbor_add":
            return self.remove_neighbor(rec["cell_id"], rec["new"], operator, f"rollback {change_id}")
        if rec["param"] == "neighbor_remove":
            return self.add_neighbor(rec["cell_id"], rec["old"], operator, f"rollback {change_id}")
        return self.apply_cm_change(rec["cell_id"], rec["param"], rec["old"], operator, f"rollback {change_id}")

    def reset_cell(self, cell_id: str, operator: str = "agent", reason: str = "") -> dict:
        """小区复位：可恢复“睡眠小区”，复位期间本时段有短暂不可用。"""
        self.cell(cell_id)
        self.phys[cell_id].pop("sleeping", None)
        self.phys[cell_id]["reset_outage_s"] = 120
        return self._log_cm(cell_id, "cell_reset", None, None, operator, reason, None)

    def _log_cm(self, cell_id, param, old, new, operator, reason, when):
        rec = dict(change_id=f"CHG{next(self._ids):06d}", time_utc=(when or self.now).isoformat(),
                   cell_id=cell_id, param=param, old=old, new=new, operator=operator, reason=reason)
        self.cm_log.append(rec)
        return rec

    def cm_snapshot(self) -> dict:
        return {cid: dict(params=dict(c.params), neighbors=list(c.neighbors))
                for cid, c in self.topo.cells.items()}

    # ------------------------------------------------------------------ 告警
    def raise_alarm(self, cell_id, alarm_type, severity, when=None, text=""):
        key = (cell_id, alarm_type)
        if key in self.active_alarms:
            return self.active_alarms[key]
        rec = dict(alarm_id=f"ALM{next(self._ids):06d}", cell_id=cell_id, alarm_type=alarm_type,
                   severity=severity, raised_utc=(when or self.now).isoformat(), cleared_utc=None, text=text)
        self.alarm_log.append(rec)
        self.active_alarms[key] = rec
        return rec

    def clear_alarm(self, cell_id, alarm_type, when=None):
        rec = self.active_alarms.pop((cell_id, alarm_type), None)
        if rec:
            rec["cleared_utc"] = (when or self.now).isoformat()

    def _transient_alarm(self, cell_id, alarm_type, severity, t0, dur_s):
        rec = dict(alarm_id=f"ALM{next(self._ids):06d}", cell_id=cell_id, alarm_type=alarm_type,
                   severity=severity, raised_utc=t0.isoformat(),
                   cleared_utc=(t0 + timedelta(seconds=int(dur_s))).isoformat(), text="")
        self.alarm_log.append(rec)

    # ------------------------------------------------------------------ 仿真主循环
    def step(self) -> pd.DataFrame:
        for fn in self._scheduled.pop(self.t, []):
            fn(self)
        t0 = self.now
        local = t0 + timedelta(hours=LOCAL_TZ_OFFSET_H)
        h = local.hour + local.minute / 60
        diurnal = np.interp(h, np.arange(25), np.append(HOURLY, HOURLY[0]))
        if local.weekday() >= 5:
            diurnal *= 0.9
        frames = [self._step_layer(rat, m, diurnal, t0) for rat, m in self.layers.items()]
        for st in self.phys.values():
            st.pop("reset_outage_s", None)
        self.t += 1
        return pd.concat(frames, ignore_index=True)

    def run(self, n_steps: int) -> pd.DataFrame:
        return pd.concat([self.step() for _ in range(n_steps)], ignore_index=True)

    def _gather(self, m: LayerModel):
        cells = [self.topo.cells[c] for c in m.ids]
        p = {k: np.array([c.params[k] for c in cells], dtype=float)
             for k in ("e_tilt_deg", "tx_power_dbm", "a3_offset_db", "hysteresis_db", "cio_db")}
        p["mlb"] = np.array([bool(c.params["mlb_enabled"]) for c in cells])
        p["locked"] = np.array([c.params["admin_state"] == "LOCKED" for c in cells])
        p["pci"] = np.array([c.params.get("pci", -1) for c in cells])
        d = RAT_DEFAULTS[m.rat]      # 每个小区规划的功率和下倾角：覆盖是按它设计的，偏离它才会出问题
        for k in ("tx_power_dbm", "e_tilt_deg"):
            p["plan_" + k] = np.array([c.plan.get(k, d[k]) for c in cells], dtype=float)
        ph = {k: np.array([float(self.phys[cid].get(k, 1.0 if k == "traffic_mult" else 0.0)) for cid in m.ids])
              for k in PHYS_KEYS}
        ph["reset_outage_s"] = np.array([float(self.phys[cid].get("reset_outage_s", 0)) for cid in m.ids])
        # 漏配邻区占比：几何邻区中未出现在 CM 邻区列表里的比例
        miss = np.array([sum(nb not in set(c.neighbors) for nb in m.geo_lists[c.cell_id]) /
                         max(1, len(m.geo_lists[c.cell_id])) for c in cells])
        return p, ph, miss

    def _pci_conflict(self, m: LayerModel, pci):
        """PCI 冲突/混淆程度：与几何邻区同 PCI（冲突）或两个邻区同 PCI（混淆）。"""
        n = m.n
        out = np.zeros(n)
        if pci[0] < 0:
            return out
        for i in range(n):
            nbs = np.nonzero(m.G[i])[0]
            if len(nbs) == 0:
                continue
            same = np.sum(pci[nbs] == pci[i])
            _, counts = np.unique(pci[nbs], return_counts=True)
            confusion = np.sum(counts[counts > 1])
            out[i] = min(1.0, 0.5 * same + 0.5 * confusion / len(nbs))
        return out

    def _step_layer(self, rat, m: LayerModel, diurnal, t0) -> pd.DataFrame:
        rng, cfg = self.rng, RAT_CFG[rat]
        p, ph, miss = self._gather(m)
        n = m.n
        hw = ph["hw_down"] > 0
        sleeping = ph["sleeping"] > 0
        off = hw | sleeping | p["locked"]

        # --- 覆盖：功率、下倾角决定覆盖半径
        p_eff = p["tx_power_dbm"] - ph["vswr_db"]
        reach = m.isd * 0.75 * 10 ** ((p_eff - p["plan_tx_power_dbm"]) / 35) * (1 + 0.12 * (p["plan_e_tilt_deg"] - p["e_tilt_deg"]))
        reach = np.clip(reach, 0.05, None)
        reach[off] = 0.0
        cov_def = np.clip(1 - reach / (0.7 * m.isd), 0, 1)
        cov_def[off] = 0.0
        overshoot = np.clip(reach / m.isd - 0.85, 0, None)

        # --- 话务需求与迁移
        dem = m.base_users * diurnal * ph["traffic_mult"] * rng.lognormal(0, 0.12, n)
        dem *= np.clip(1 + 0.05 * p["cio_db"], 0.5, 1.5) * (1 + 0.6 * overshoot)
        shift = np.where(off, 0.7, 0.5 * cov_def)
        lost = np.where(off, 0.3, 0.3 * cov_def)
        keep = dem * np.clip(1 - shift - lost, 0, 1)
        util0 = keep / cfg["cap"] * (10 / self.prev_cqi[rat]) ** 0.6
        mlb_frac = np.where(p["mlb"] & ~off, np.clip((util0 - 0.7) * 0.8, 0, 0.35), 0.0)
        moved = dem * shift + keep * mlb_frac
        keep = keep * (1 - mlb_frac)
        W = m.G * (~off)[None, :]
        rs = W.sum(axis=1, keepdims=True)
        W = np.divide(W, rs, out=np.zeros_like(W), where=rs > 0)
        users = keep + W.T @ moved
        users[off] = 0.0

        # --- 干扰与信道质量
        Z = (reach[:, None] * m.F - m.D) / (0.12 * m.isd[None, :])
        O = _sigmoid(Z)
        O[m.same_site] = 0.0
        O[off, :] = 0.0
        I = O.T @ self.prev_load[rat]
        sync = ph["sync_loss"] > 0
        sync_nb = np.zeros(n)
        for s in np.nonzero(sync & ~off)[0]:
            sync_nb += _sigmoid((1.6 * m.isd[s] - m.D[s]) / (0.2 * m.isd[s]))
        sync_nb[sync] = 0
        I = I + 1.0 * sync_nb
        sinr = 16 - 10 * np.log10(1 + 6 * I) - 10 * cov_def - 8 * sync - ph["dl_extra_db"]
        cqi = np.clip(2 + 0.55 * (sinr + 2) + rng.normal(0, 0.3, n), 1, 15)
        util_raw = users / cfg["cap"] * (10 / cqi) ** 0.6
        util = np.minimum(util_raw, 1.0)
        ul = -116.5 + 3 * util + ph["ul_extra_db"] + 6 * np.minimum(sync_nb, 1) + rng.normal(0, 0.6, n)

        # --- 传输闪断
        flap_now = (ph["flap"] > 0) & (rng.random(n) < 0.55)
        unavail = np.where(flap_now, rng.integers(30, 240, n), 0).astype(float)
        flap_frac = unavail / STEP_S
        unavail = np.maximum(unavail, ph["reset_outage_s"])
        unavail[hw | p["locked"]] = STEP_S
        for i in np.nonzero(flap_now)[0]:
            off_s = int(rng.integers(0, STEP_S - 240))
            self._transient_alarm(m.ids[i], "TRANSPORT_LINK_FAILURE", "major",
                                  t0 + timedelta(seconds=off_s), unavail[i])

        # --- 移动性与切换
        pci_c = self._pci_conflict(m, p["pci"].astype(int))
        a3 = p["a3_offset_db"] + p["hysteresis_db"]
        # 个体偏置过大等效于整体抬高切换门限（正值：用户被“粘”在本小区，切换过晚）或压低门限（负值：过早切出）
        a3 = a3 + np.sign(p["cio_db"]) * np.clip(np.abs(p["cio_db"]) - CIO_HO_DEADBAND_DB, 0, None)
        late = np.clip(a3 - 5, 0, None) ** 2
        early = np.clip(2 - a3, 0, None)
        ulterm = _sigmoid((ul + 106) / 2.5)
        lowsinr = _sigmoid(-sinr / 2)
        mobk = cfg["mob"] / 0.3

        p_rrc = (0.004 + 0.6 * np.clip(util_raw - 0.95, 0, None) + 0.35 * ulterm + 0.3 * cov_def
                 + 0.08 * lowsinr + 0.3 * flap_frac + 0.03 * (ph["flap"] > 0))
        p_sess = (0.003 + 0.4 * np.clip(util_raw - 1.0, 0, None) + 0.25 * flap_frac + 0.02 * (ph["flap"] > 0)
                  + 0.05 * ulterm)
        p_drop = (0.003 + 0.06 * np.exp(-(sinr - 3) / 2.5) + 0.10 * ulterm + 0.06 * miss * mobk
                  + 0.0012 * late + 0.004 * early + 0.04 * pci_c + 0.12 * flap_frac + 0.01 * (ph["flap"] > 0)
                  + 0.06 * cov_def + 0.04 * overshoot)
        p_ho = 0.012 + 0.004 * late + 0.012 * early + 0.35 * pci_c + 0.03 * ulterm + 0.03 * lowsinr
        clip = lambda a: np.clip(a, 0, 0.95)  # noqa: E731

        rrc_att = rng.poisson(users * 8)
        rrc_succ = rng.binomial(rrc_att, 1 - clip(p_rrc))
        sess_att = rng.binomial(rrc_succ, 0.96)
        sess_succ = rng.binomial(sess_att, 1 - clip(p_sess))
        sess_drop = rng.binomial(sess_succ, clip(p_drop))
        ho_att = rng.poisson(sess_succ * cfg["mob"] * (1 - miss) * (1 + 0.6 * early))
        ho_succ = rng.binomial(ho_att, 1 - clip(p_ho))

        served = 1 - np.clip(util_raw - 1, 0, 0.6)
        dl_vol = users * cfg["vol"] * served * rng.lognormal(0, 0.1, n)
        peak = cfg["bw"] * cfg["se"] * cqi / 15
        thp = peak * np.clip(1 - 0.85 * util, 0.03, 1) ** 0.8 * (1 - 0.5 * ulterm * 0.3)
        # 回传带宽受限（bh_limit 是剩余带宽占基站峰值容量的比例）：空口一切正常，但数据送不过来，
        # 用户速率被回传卡住，越忙越明显；空口资源反而用不满
        bh = ph["bh_limit"]
        limited = (bh > 0) & ~off
        if limited.any():
            rho = np.minimum(util[limited] / bh[limited], 1.1)
            cap_thp = bh[limited] * cfg["bw"] * cfg["se"] * np.clip(1 - 0.85 * rho, 0.03, 1) ** 0.8
            thp[limited] = np.minimum(thp[limited], cap_thp)
            dl_vol[limited] = np.minimum(dl_vol[limited], bh[limited] * cfg["cap"] * cfg["vol"])
        ul_vol = dl_vol * 0.12 * (1 - 0.5 * ulterm)

        # 睡眠小区：无告警、可用率 100%，但几乎没有业务
        if sleeping.any():
            k = int(sleeping.sum())
            rrc_att[sleeping] = rng.poisson(0.3, k)
            rrc_succ[sleeping] = rrc_att[sleeping]
            for arr in (sess_att, sess_succ, sess_drop, ho_att, ho_succ):
                arr[sleeping] = 0
        for arr in (dl_vol, ul_vol, thp):
            arr[off] = 0.0
        cqi = np.where(off, 0.0, cqi)
        util_pct = np.where(off, 0.0, np.clip(util * 100 + rng.normal(0, 1.0, n), 0, 100))
        if limited.any():
            util_pct[limited] = np.minimum(util_pct[limited], 110 * bh[limited])
        ul = np.where(hw | p["locked"], np.nan, ul)

        self.prev_load[rat] = np.where(off, 0.0, util)
        self.prev_cqi[rat] = np.where(off, 10.0, cqi)

        return pd.DataFrame(dict(
            time_utc=t0, cell_id=m.ids, rrc_att=rrc_att, rrc_succ=rrc_succ, sess_att=sess_att,
            sess_succ=sess_succ, sess_drop=sess_drop, sess_rel=sess_succ, ho_att=ho_att, ho_succ=ho_succ,
            prb_util_pct=util_pct.round(2), users_avg=users.round(2), dl_vol_mb=dl_vol.round(2),
            ul_vol_mb=ul_vol.round(2), dl_user_thp_mbps=thp.round(2), cqi_avg=cqi.round(2),
            ul_noise_dbm=np.round(ul, 1), unavail_s=unavail.astype(int)))
