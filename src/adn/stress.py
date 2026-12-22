"""第 6 步评测用的两类“考题”。这是仿真世界的一部分，不是 Agent 的一部分。

两类考题都由闭环自己的下发触发（NetworkEnv.on_write 钩子）。Agent、安全门、闭环编排看不到这里的任何东西，
只能看到 KPI、告警、变更日志的变化：

- chained      一次自动下发之后的几个小时里，附近再出一个与它无关的独立故障。
               验证环节不应该因为这个新故障，把刚才那次下发回滚掉。
- side_effect  这次下发带来了一个意料之外的副作用：旁边一个小区的下行干扰被抬高了几个 dB。
               没有告警，没有变更记录，只有把这次下发回滚才会消失。验证环节必须回滚。

一次下发（同一时刻对同一个小区的几条变更算一次）最多摊上一类。抽不抽、抽哪一类用独立的随机数流，
不影响场景里原有的故障。小区复位不能回滚，所以只有复位的下发不安排副作用。缺省两类都不开，这时仿真结果和不加载本模块完全一样。

这两类考题都是人为构造的：新故障和副作用都贴着闭环的下发时刻安排，比自然发生的情况密集得多。
用它们量的是验证环节在这两种情况下的判断是否正确，不代表真实网络里这两种情况出现的频率。
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .env import NetworkEnv
from .faults import ALL_FAULT_TYPES, fault_resolved, inject_fault
from .simulator import STEP_MIN

# 紧跟着出现的新故障从这些类型里随机取：有的带“只能是自己出了问题”的症状（退服、底噪），有的要靠诊断才分得清
CHAIN_TYPES = ("ul_interference", "sleeping_cell", "transport_flap", "tx_power_drop", "vswr", "rf_unit_failure",
               "missing_neighbor", "ho_late")
AGENT = "adn-agent"


class ActionStress:
    def __init__(self, env: NetworkEnv, chained: float = 0.0, side_effect: float = 0.0, seed: int = 0,
                 delay_hours: tuple[float, float] = (0.5, 4.0), side_db: tuple[float, float] = (5.0, 8.0),
                 near_k: int = 6, chain_types: tuple[str, ...] = CHAIN_TYPES):
        if not env.is_live:
            raise ValueError("ActionStress 只用于在线仿真环境")
        if chained + side_effect > 1:
            raise ValueError("两类考题的概率之和不能超过 1")
        self.env, self.p_chain, self.p_side = env, chained, side_effect
        self.delay_hours, self.side_db, self.near_k, self.chain_types = delay_hours, side_db, near_k, chain_types
        self.rng = np.random.default_rng(seed + 3000)
        self.events: list[dict] = []
        self._group: dict[tuple, dict] = {}            # (小区, 时刻) -> 这一次下发抽到的随机数和摊上的考题
        self._by_change: dict[str, dict] = {}
        self._victims: set[str] = set()
        env.on_write = self.on_write

    # ------------------------------------------------------------------ 钩子
    def on_write(self, rec: dict):
        sim = self.env.sim
        if rec.get("operator") != AGENT:
            return
        reason = rec.get("reason") or ""
        if reason.startswith("rollback "):
            ev = self._by_change.get(reason.split()[1])
            if ev is None:
                return
            ev.setdefault("rolled_back_utc", sim.now.isoformat())
            if ev["kind"] == "side_effect" and ev["removed_utc"] is None:
                sim.phys[ev["victim"]].pop("dl_extra_db", None)      # 回滚之后副作用消失
                ev["removed_utc"] = sim.now.isoformat()
            return
        key = (rec["cell_id"], sim.t)
        if key not in self._group:
            self._group[key] = dict(u=float(self.rng.random()), decided=False, ev=None)
        g = self._group[key]
        if not g["decided"]:
            kind = "side_effect" if g["u"] < self.p_side else "chained" if g["u"] < self.p_side + self.p_chain else None
            # 复位不能回滚，副作用要挂在这一次下发里第一条可以回滚的变更上；这一次下发只有复位时就没有副作用
            if not (kind == "side_effect" and rec["param"] == "cell_reset"):
                g["decided"], g["ev"] = True, self._make(kind, rec) if kind else None
        ev = g["ev"]
        if ev is not None:
            ev["change_ids"].append(rec["change_id"])
            self._by_change[rec["change_id"]] = ev
            fid = self._repairs(rec)
            if fid and fid not in ev["repairs"]:
                ev["repairs"].append(fid)

    def _repairs(self, rec: dict) -> str | None:
        """这条下发是不是某个还没修好的注入故障的处置办法（同一个小区、同一个参数）。读真值，只用于记分。"""
        for fid, f in self.env.sim.faults.items():
            if f["end_utc"] is not None:
                continue
            rem = f["remediation"]
            if rem["type"] == "action":
                if rec["param"] == "cell_reset" and rem["cell_id"] == rec["cell_id"]:
                    return fid
            elif rem["type"] == "cm_change":
                for ch in rem["changes"]:
                    if ch["cell_id"] == rec["cell_id"] and ch["param"] == rec["param"] \
                            and (ch["param"] != "neighbor_add" or ch["value"] == rec["new"]):
                        return fid
        return None

    # ------------------------------------------------------------------ 抽考题
    def _busy(self, cell: str) -> bool:
        """这个小区所在的站上是不是已经有没修好的故障，或者已经当过考题的对象。"""
        sim = self.env.sim
        site = sim.cell(cell).site_id
        if any(sim.cell(v).site_id == site for v in self._victims):
            return True
        for fid, f in sim.faults.items():
            if f["end_utc"] is None and not fault_resolved(sim, fid) \
                    and any(sim.cell(c).site_id == site for c in f["affected_cells"]):
                return True
        return False

    def _make(self, kind: str, rec: dict) -> dict | None:
        sim, rng = self.env.sim, self.rng
        near = [r["cell_id"] for r in self.env.nearby_cells(rec["cell_id"], self.near_k)]
        cands = [c for c in near if not self._busy(c)]
        if not cands:
            return None
        victim = cands[int(rng.integers(len(cands)))]
        ev = dict(kind=kind, cell_id=rec["cell_id"], victim=victim, time_utc=sim.now.isoformat(), change_ids=[], repairs=[])
        if kind == "side_effect":
            db = round(float(rng.uniform(*self.side_db)), 1)
            sim.phys[victim]["dl_extra_db"] = db
            ev.update(db=db, removed_utc=None)
        else:
            rat = sim.cell(victim).rat
            types = [t for t in self.chain_types if rat in ALL_FAULT_TYPES[t].rats]
            ft = types[int(rng.integers(len(types)))]
            lo, hi = (int(round(h * 60 / STEP_MIN)) for h in self.delay_hours)
            step = sim.t + int(rng.integers(lo, hi + 1))
            ev.update(fault_type=ft, start_utc=sim.time_of(step).isoformat(), fault_id=None)

            def run(s, ev=ev, ft=ft, victim=victim):
                f = inject_fault(s, ft, victim, rng, None)
                f["tags"].append("chained")
                ev["fault_id"] = f["fault_id"]
            sim.schedule(step, run)
        self._victims.add(victim)
        self.events.append(ev)
        return ev

    # ------------------------------------------------------------------ 记分（评测用，读真值）
    def scorecard(self, loop) -> dict:
        """每一道考题的结果：触发它的那次下发最后是保留还是回滚了。"""
        sim, end = self.env.sim, pd.Timestamp(self.env.now)
        hours = lambda a, b: round((pd.Timestamp(b) - pd.Timestamp(a)) / pd.Timedelta(hours=1), 1)  # noqa: E731
        rows = []
        for ev in self.events:
            case = next((c for c in loop.cases if any(e.get("change_id") in ev["change_ids"] for e in c.executed)), None)
            # 这次下发是不是在修一个真实的故障：下发的正是某个注入故障的处置办法（同一个小区、同一个参数）
            real = ev["repairs"]
            row = dict(kind=ev["kind"], case_id=case.case_id if case else None, cell_id=ev["cell_id"], victim=ev["victim"],
                       time_utc=ev["time_utc"], on_real_fault=bool(real), fault_under_repair=real[0] if real else None,
                       outcome=case.outcome if case else None, rolled_back="rolled_back_utc" in ev,
                       rolled_back_utc=ev.get("rolled_back_utc"),
                       deferred=bool(case and any(e["event"] == "attribution_refuted" for e in case.events)),
                       attributed=bool(case and case.attribution and case.attribution.get("independent")))
            if ev["kind"] == "chained":
                row.update(fault_type=ev["fault_type"], fault_id=ev["fault_id"], start_utc=ev["start_utc"],
                           started=ev["fault_id"] is not None)
            else:
                gone = ev["removed_utc"]
                row.update(db=ev["db"], removed_utc=gone, exposure_h=hours(ev["time_utc"], gone or end))
            rows.append(row)
        chained = [r for r in rows if r["kind"] == "chained" and r["started"]]
        side = [r for r in rows if r["kind"] == "side_effect"]
        fixes = [r for r in chained if r["on_real_fault"]]
        mean = lambda xs: round(sum(xs) / len(xs), 1) if xs else None  # noqa: E731
        summary = dict(
            chained=len(chained), chained_kept=sum(not r["rolled_back"] for r in chained),
            chained_on_real_fault=len(fixes), chained_on_real_fault_kept=sum(not r["rolled_back"] for r in fixes),
            side_effects=len(side), side_effects_rolled_back=sum(r["rolled_back"] for r in side),
            side_effects_rolled_back_late=sum(r["rolled_back"] and r["deferred"] for r in side),
            side_effects_kept=sum(not r["rolled_back"] for r in side),
            side_effect_mean_exposure_h=mean([r["exposure_h"] for r in side]))
        return dict(summary=summary, events=rows,
                    config=dict(chained=self.p_chain, side_effect=self.p_side, delay_hours=list(self.delay_hours),
                                side_db=list(self.side_db), chain_types=list(self.chain_types)))
