"""网络环境：Agent 工具层看到的唯一数据与执行接口。

两种模式：
- 离线（from_dataset）：读取各厂商原始文件并归一化，只读；用于批量评测 RCA。
- 在线（live）：背后是一个正在运行的仿真器，可以下发参数、推进时间、观察效果；用于 L4 闭环。

两种模式对上层暴露同样的方法，工具和 Agent 不需要关心底层是哪一种。
"""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from .ingest import load_raw
from .simulator import STEP_MIN, NetworkSimulator
from .params import validate_param
from .topology import facing, parse_cell_id


class ReadOnlyError(RuntimeError):
    pass


class NetworkEnv:
    def __init__(self, topology: pd.DataFrame, pm: pd.DataFrame, cm: dict, changes: list[dict],
                 alarms: list[dict], sim: NetworkSimulator | None = None, labels: list[dict] | None = None):
        self.topology = topology.set_index("cell_id", drop=False)
        self._pm_parts = [pm]
        self._pm_cache: pd.DataFrame | None = None
        self._cm = cm
        self._changes = changes
        self._alarms = alarms
        self.sim = sim
        self._labels = labels  # 仅供评测脚本使用，工具层不读取
        self.tickets: list[dict] = []
        self.on_ticket = None  # 仿真里“现场处理”的钩子（见 fieldops.py），Agent 不可见
        self.on_write = None   # 仿真里“闭环下发之后世界怎么反应”的钩子（见 stress.py，只有评测考题用），Agent 不可见
        self.perturb = None          # 观测扰动（见 perturb.py）：只影响 Agent 侧看到的告警和变更日志
        self.scheduled: dict = {}    # 在线环境实际排上的基础故障和难题数量（见 generate.build_scenario）
        self._nearby_cache: dict[str, list[dict]] = {}
        self._typical_cache: dict = {}

    # ------------------------------------------------------------------ 构造
    @classmethod
    def from_dataset(cls, dataset_dir: str | Path) -> "NetworkEnv":
        nd = load_raw(dataset_dir)
        cm = copy.deepcopy(nd.cm_snapshot)
        changes = nd.cm_changes.to_dict("records") if len(nd.cm_changes) else []
        for r in changes:  # 由起始快照 + 变更日志回放出当前配置
            for k, v in list(r.items()):
                if isinstance(v, float) and np.isnan(v):
                    r[k] = None
            cfg = cm[r["cell_id"]]
            if r["param"] == "neighbor_add" and r["new"] not in cfg["neighbors"]:
                cfg["neighbors"].append(r["new"])
            elif r["param"] == "neighbor_remove" and r["old"] in cfg["neighbors"]:
                cfg["neighbors"].remove(r["old"])
            elif r["param"] not in ("neighbor_add", "neighbor_remove", "cell_reset"):
                r["new"] = validate_param(parse_cell_id(r["cell_id"])[1], r["param"], r["new"])
                if r.get("old") is not None:
                    r["old"] = validate_param(parse_cell_id(r["cell_id"])[1], r["param"], r["old"])
                cfg["params"][r["param"]] = r["new"]
        alarms = nd.alarms.to_dict("records") if len(nd.alarms) else []
        for a in alarms:
            if isinstance(a.get("cleared_utc"), float):
                a["cleared_utc"] = None
        return cls(nd.topology, nd.pm, cm, changes, alarms)

    @classmethod
    def live(cls, n_sites: int = 200, history_days: int = 4, n_faults: int = 10, seed: int = 42,
             warmup_days: int = 2, start: datetime = datetime(2026, 12, 1, tzinfo=timezone.utc),
             verbose: bool = False, horizon_days: int | None = None, persistent: bool = False,
             variant=None) -> "NetworkEnv":
        """在线环境。先仿真 history_days 天作为历史；horizon_days 大于 history_days 时，
        故障排在整个 horizon 内，历史之后的故障会在 advance() 推进时间时陆续发生。
        variant 见 generate.Variant（第 4 步的难题：没见过的故障、故障叠加、误导性的告警和变更）。"""
        from .generate import build_scenario  # 避免循环导入

        sc = build_scenario(n_sites, max(horizon_days or 0, history_days), n_faults, seed, warmup_days, start,
                            persistent, variant)
        frames = []
        for i in range(history_days * 24 * 60 // STEP_MIN):
            frames.append(sc.sim.step())
            if verbose and (i + 1) % 96 == 0:
                print(f"  simulated day {(i + 1) // 96}/{history_days}")
        topo = pd.DataFrame(sc.sim.topo.to_records())
        env = cls(topo, pd.concat(frames, ignore_index=True), {}, [], [], sim=sc.sim, labels=sc.labels)
        env.scheduled = sc.placed      # 实际排上的基础故障和难题数量，只用于运行报告
        return env

    # ------------------------------------------------------------------ 基础属性
    @property
    def is_live(self) -> bool:
        return self.sim is not None

    @property
    def pm(self) -> pd.DataFrame:
        if self._pm_cache is None or len(self._pm_parts) > 1:
            df = pd.concat(self._pm_parts, ignore_index=True)
            df["time_utc"] = pd.to_datetime(df["time_utc"], utc=True)
            self._pm_parts = [df]
            self._pm_cache = df
        return self._pm_cache

    @property
    def now(self) -> pd.Timestamp:
        """数据最新时刻（最后一个统计周期的结束时间）。"""
        return self.pm["time_utc"].max() + pd.Timedelta(minutes=STEP_MIN)

    def cell_ids(self) -> list[str]:
        return list(self.topology.index)

    def has_cell(self, cell_id: str) -> bool:
        return cell_id in self.topology.index

    def config(self, cell_id: str) -> dict:
        if self.sim:
            c = self.sim.cell(cell_id)
            return dict(params=dict(c.params), neighbors=list(c.neighbors))
        return copy.deepcopy(self._cm[cell_id])

    def changes(self, raw: bool = False) -> list[dict]:
        """变更日志。raw=True 返回没有观测扰动的原始日志，只给评测和仿真世界用，Agent 侧一律用缺省值。"""
        out = list(self.sim.cm_log) if self.sim else list(self._changes)
        if self.perturb is not None and not raw:
            out = self.perturb.filter_changes(out)
        return out

    def alarms(self, raw: bool = False) -> list[dict]:
        """告警。raw 的含义同 changes()。"""
        if self.sim:
            now = self.now.isoformat()
            out = []
            for a in self.sim.alarm_log:
                a = dict(a)
                if a["raised_utc"] > now:  # 周期内的瞬时告警可能落在当前时刻之后
                    continue
                if a["cleared_utc"] and a["cleared_utc"] > now:
                    a["cleared_utc"] = None
                out.append(a)
        else:
            out = list(self._alarms)
        if self.perturb is not None and not raw:
            out = self.perturb.filter_alarms(out, self.now)
        return out

    # ------------------------------------------------------------------ 几何
    def distance_km(self, a: str, b: str) -> float:
        ta, tb = self.topology.loc[a], self.topology.loc[b]
        return float(np.hypot(ta.x_km - tb.x_km, ta.y_km - tb.y_km))

    def nearby_cells(self, cell_id: str, k: int = 8) -> list[dict]:
        """按距离和天线朝向排序的同制式候选邻区（来自规划库，与 CM 无关）。"""
        cached = self._nearby_cache.get(cell_id)
        if cached is None:
            me = self.topology.loc[cell_id]
            same = self.topology[(self.topology.rat == me.rat) & (self.topology.site_id != me.site_id)]
            dx = same.x_km.to_numpy() - me.x_km
            dy = same.y_km.to_numpy() - me.y_km
            d = np.hypot(dx, dy)
            near = np.argsort(d)[:40]  # 只对最近的 40 个算朝向
            cached = []
            for i in near:
                o = same.iloc[i]
                f = facing(me.azimuth, dx[i], dy[i]) * facing(o.azimuth, -dx[i], -dy[i])
                cached.append(dict(cell_id=o.cell_id, distance_km=round(float(d[i]), 3), facing=round(f, 2),
                                   score=float(d[i]) / (0.3 + f)))
            cached.sort(key=lambda r: r["score"])
            for r in cached:
                r.pop("score")
            self._nearby_cache[cell_id] = cached
        return [dict(r) for r in cached[:k]]

    def site_key(self, cell_id: str):
        """小区所在的（站点, 制式）。工单按这个范围判断是不是重复；不认识的小区返回它自己。"""
        if not self.has_cell(cell_id):
            return cell_id
        row = self.topology.loc[cell_id]
        return (row.site_id, row.rat)

    def site_cells(self, site_id: str, rat: str | None = None) -> list[str]:
        t = self.topology
        sel = t[t.site_id == site_id]
        if rat:
            sel = sel[sel.rat == rat]
        return list(sel.index)

    def typical_params(self, rat: str) -> dict:
        """同制式全网的典型参数值（数值取中位数，枚举取众数），即“黄金参数”的近似。"""
        key = (rat, len(self.changes(raw=True)))
        if key not in self._typical_cache:
            vals: dict[str, list] = {}
            for cid in self.topology.index[self.topology.rat == rat]:
                for p, v in self.config(cid)["params"].items():
                    if v is not None and p != "pci":
                        vals.setdefault(p, []).append(v)
            out = {}
            for p, vs in vals.items():
                if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in vs):
                    m = float(np.median(vs))
                    out[p] = int(m) if p == "ttt_ms" else m
                else:
                    out[p] = max(set(vs), key=vs.count)
            self._typical_cache = {k: v for k, v in self._typical_cache.items() if k[1] == key[1]}
            self._typical_cache[key] = out
        return dict(self._typical_cache[key])

    def cosite_cells(self, cell_id: str) -> list[str]:
        me = self.topology.loc[cell_id]
        t = self.topology
        return list(t[(t.site_id == me.site_id) & (t.rat == me.rat) & (t.index != cell_id)].index)

    # ------------------------------------------------------------------ 执行面（仅在线模式）
    def _need_live(self):
        if not self.sim:
            raise ReadOnlyError("当前是离线数据集模式，不能下发配置")

    def _wrote(self, rec: dict) -> dict:
        if self.on_write:
            self.on_write(rec)
        return rec

    def apply_cm_change(self, cell_id, param, value, operator="adn-agent", reason=""):
        self._need_live()
        return self._wrote(self.sim.apply_cm_change(cell_id, param, value, operator, reason))

    def add_neighbor(self, cell_id, target, operator="adn-agent", reason=""):
        self._need_live()
        return self._wrote(self.sim.add_neighbor(cell_id, target, operator, reason))

    def remove_neighbor(self, cell_id, target, operator="adn-agent", reason=""):
        self._need_live()
        return self._wrote(self.sim.remove_neighbor(cell_id, target, operator, reason))

    def reset_cell(self, cell_id, operator="adn-agent", reason=""):
        self._need_live()
        return self._wrote(self.sim.reset_cell(cell_id, operator, reason))

    def rollback(self, change_id, operator="adn-agent"):
        self._need_live()
        return self._wrote(self.sim.rollback(change_id, operator))

    def create_ticket(self, cell_id: str, team: str, summary: str, evidence: str = "") -> dict:
        t = dict(ticket_id=f"TT{len(self.tickets) + 1:05d}", time_utc=self.now.isoformat(), cell_id=cell_id,
                 team=team, summary=summary, evidence=evidence, status="open")
        self.tickets.append(t)
        if self.on_ticket:
            self.on_ticket(t)
        return t

    def advance(self, steps: int) -> pd.Timestamp:
        """在线模式：推进仿真时间，产生新的 PM/告警。"""
        self._need_live()
        frames = [self.sim.step() for _ in range(steps)]
        self._pm_parts.append(pd.concat(frames, ignore_index=True))
        return self.now

    def time_window(self, hours: float, end: pd.Timestamp | None = None) -> tuple[pd.Timestamp, pd.Timestamp]:
        end = end or self.now
        return end - timedelta(hours=hours), end
