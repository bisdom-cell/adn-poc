"""第 6、7 步评测用的“考题”。这是仿真世界的一部分，不是 Agent 的一部分。

考题都由闭环自己的下发触发（NetworkEnv.on_write 钩子）。Agent、安全门、闭环编排看不到这里的任何东西，
只能看到 KPI、告警、变更日志的变化：

- chained      一次自动下发之后的几个小时里，附近再出一个与它无关的独立故障。
               验证环节不应该因为这个新故障，把刚才那次下发回滚掉。
- side_effect  这次下发带来了一个意料之外的副作用：旁边一个小区的下行干扰被抬高了几个 dB。
               没有告警，没有变更记录，只有把这次下发回滚才会消失。验证环节必须回滚。
- masked       第 7 步新增：副作用照旧，同时在受害小区旁边再出一个真实的独立故障，给副作用提供一个现成的解释。
               第 6 步那次错判就是这种情况。验证环节仍然必须回滚。
- side_delay   第 7 步新增：副作用不是立刻出现，而是在下发之后的几个小时里才出现（缺省立刻出现）。
               从时间上看不出它和下发的关系，考的是判错之后能不能发现并补救。

一次下发（同一时刻对同一个小区的几条变更算一次）最多摊上一类。抽不抽、抽哪一类用独立的随机数流，
不影响场景里原有的故障。小区复位不能回滚，所以只有复位的下发不安排副作用。回滚之后又把同样的内容重新下发的，
算同一次：不重新抽，原来的副作用会照样再出现。缺省都不开，这时仿真结果和不加载本模块完全一样。

这些考题都是人为构造的：新故障和副作用都贴着闭环的下发时刻安排，比自然发生的情况密集得多。
用它们量的是验证环节在这些情况下的判断是否正确，不代表真实网络里它们出现的频率。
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
# 用来掩盖副作用的故障：都会让自己或者周边的下行质量、掉线变差，表面上能解释受害小区的症状
MASK_TYPES = ("sync_loss", "overshoot", "tx_power_drop", "vswr", "rf_unit_failure", "pci_conflict", "ho_late",
              "ul_interference")
AGENT = "adn-agent"


class ActionStress:
    def __init__(self, env: NetworkEnv, chained: float = 0.0, side_effect: float = 0.0, seed: int = 0,
                 delay_hours: tuple[float, float] = (0.5, 4.0), side_db: tuple[float, float] = (5.0, 8.0),
                 near_k: int = 6, chain_types: tuple[str, ...] = CHAIN_TYPES, masked: float = 0.0,
                 side_delay_hours: float = 0.0, mask_types: tuple[str, ...] = MASK_TYPES):
        if not env.is_live:
            raise ValueError("ActionStress 只用于在线仿真环境")
        if chained + side_effect + masked > 1:
            raise ValueError("几类考题的概率之和不能超过 1")
        self.env, self.p_chain, self.p_side, self.p_mask = env, chained, side_effect, masked
        self.delay_hours, self.side_db, self.near_k, self.chain_types = delay_hours, side_db, near_k, chain_types
        self.side_delay_hours, self.mask_types = side_delay_hours, mask_types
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
            ev["undone"] = True
            if ev["kind"] == "side_effect" and ev["removed_utc"] is None:
                self._side_effect_off(ev)                            # 回滚之后副作用消失
            return
        if reason.startswith("reapply "):                            # 把回滚掉的内容原样重新下发：算同一次，不重新抽
            ev = self._by_change.get(reason.split()[1])
            if ev is None:
                return
            ev["change_ids"].append(rec["change_id"])
            self._by_change[rec["change_id"]] = ev
            ev.setdefault("reapplied_utc", sim.now.isoformat())
            ev["undone"] = False
            if ev["kind"] == "side_effect" and ev["removed_utc"] is not None:
                self._side_effect_on(ev)                             # 同样的下发，同样的副作用
            return
        key = (rec["cell_id"], sim.t)
        if key not in self._group:
            self._group[key] = dict(u=float(self.rng.random()), decided=False, ev=None)
        g = self._group[key]
        if not g["decided"]:
            kind = next((k for k, edge in (("side_effect", self.p_side), ("chained", self.p_side + self.p_chain),
                                           ("masked", self.p_side + self.p_chain + self.p_mask)) if g["u"] < edge), None)
            # 复位不能回滚，副作用要挂在这一次下发里第一条可以回滚的变更上；这一次下发只有复位时就没有副作用
            if not (kind in ("side_effect", "masked") and rec["param"] == "cell_reset"):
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

    # ------------------------------------------------------------------ 副作用的开和关
    def _side_effect_on(self, ev: dict):
        """从现在（或者 delay_steps 个周期之后）起，抬高受害小区的下行干扰。"""
        sim = self.env.sim
        ev["removed_utc"] = None
        ev["round"] = ev.get("round", 0) + 1

        def start(s, ev=ev, round_=ev["round"]):
            if ev["removed_utc"] is None and ev["round"] == round_:      # 还没出现就已经回滚了：不再出现
                s.phys[ev["victim"]]["dl_extra_db"] = ev["db"]
                ev["on_utc"] = s.now.isoformat()
        delay = ev.get("delay_steps", 0)
        if delay:
            sim.schedule(sim.t + delay, start)
        else:
            start(sim)

    def _side_effect_off(self, ev: dict):
        sim = self.env.sim
        sim.phys[ev["victim"]].pop("dl_extra_db", None)
        ev["removed_utc"] = sim.now.isoformat()
        ev["exposure_h"] = ev.get("exposure_h", 0.0) + self._exposed(ev, sim.now)
        ev["on_utc"] = None

    @staticmethod
    def _exposed(ev: dict, until) -> float:
        """这一轮副作用已经持续了多少小时（还没出现的是 0）。"""
        return (pd.Timestamp(until) - pd.Timestamp(ev["on_utc"])) / pd.Timedelta(hours=1) if ev.get("on_utc") else 0.0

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
        ev = dict(kind="side_effect" if kind == "masked" else kind, cell_id=rec["cell_id"], victim=victim,
                  time_utc=sim.now.isoformat(), change_ids=[], repairs=[])
        if kind != "chained":
            ev["db"] = round(float(rng.uniform(*self.side_db)), 1)
            if self.side_delay_hours:
                ev["delay_steps"] = int(rng.integers(0, int(self.side_delay_hours * 60 / STEP_MIN) + 1))
            self._side_effect_on(ev)
        self._victims.add(victim)
        if kind == "chained":
            self._independent_fault(ev, victim, self.chain_types)
        elif kind == "masked":
            # 离受害小区最近的几个小区里挑一个，出一个真实的独立故障
            by = [r["cell_id"] for r in self.env.nearby_cells(victim, self.near_k)]
            by = [c for c in by if c != rec["cell_id"] and not self._busy(c)]
            if by:
                decoy = by[int(rng.integers(len(by)))]
                self._victims.add(decoy)
                ev["mask"] = dict(cell_id=decoy)
                self._independent_fault(ev["mask"], decoy, self.mask_types)
        self.events.append(ev)
        return ev

    def _independent_fault(self, ev: dict, cell: str, pool: tuple[str, ...]):
        """在 cell 上安排一个和这次下发无关的真实故障，delay_hours 之后开始；类型从 pool 里随机取。"""
        sim, rng = self.env.sim, self.rng
        rat = sim.cell(cell).rat
        types = [t for t in pool if rat in ALL_FAULT_TYPES[t].rats]
        ft = types[int(rng.integers(len(types)))]
        lo, hi = (int(round(h * 60 / STEP_MIN)) for h in self.delay_hours)
        step = sim.t + int(rng.integers(lo, hi + 1))
        ev.update(fault_type=ft, start_utc=sim.time_of(step).isoformat(), fault_id=None)

        def run(s):
            f = inject_fault(s, ft, cell, rng, None)
            f["tags"].append("chained")
            ev["fault_id"] = f["fault_id"]
        sim.schedule(step, run)

    # ------------------------------------------------------------------ 记分（评测用，读真值）
    def scorecard(self, loop) -> dict:
        """每一道考题的结果：触发它的那次下发最后是保留还是回滚了。"""
        end = pd.Timestamp(self.env.now)
        rows = []
        for ev in self.events:
            case = next((c for c in loop.cases if any(e.get("change_id") in ev["change_ids"] for e in c.executed)), None)
            # 这次下发是不是在修一个真实的故障：下发的正是某个注入故障的处置办法（同一个小区、同一个参数）
            real = ev["repairs"]
            row = dict(kind=ev["kind"], case_id=case.case_id if case else None, cell_id=ev["cell_id"], victim=ev["victim"],
                       time_utc=ev["time_utc"], on_real_fault=bool(real), fault_under_repair=real[0] if real else None,
                       outcome=case.outcome if case else None, rolled_back=bool(ev.get("undone")),
                       rolled_back_utc=ev.get("rolled_back_utc"), reapplied_utc=ev.get("reapplied_utc"),
                       deferred=bool(case and any(e["event"] == "attribution_refuted" for e in case.events)),
                       attributed=bool(case and case.attribution and case.attribution.get("independent")
                                       and not case.attribution.get("minor") and ev["victim"] in case.attribution["cells"]))
            if ev["kind"] == "chained":
                row.update(fault_type=ev["fault_type"], fault_id=ev["fault_id"], start_utc=ev["start_utc"],
                           started=ev["fault_id"] is not None)
            else:
                row.update(db=ev["db"], removed_utc=ev["removed_utc"], delay_h=ev.get("delay_steps", 0) * STEP_MIN / 60,
                           exposure_h=round(ev.get("exposure_h", 0.0) + self._exposed(ev, end), 1),
                           mask={k: ev["mask"][k] for k in ("cell_id", "fault_type", "fault_id", "start_utc")} if "mask" in ev else None)
            rows.append(row)
        chained = [r for r in rows if r["kind"] == "chained" and r["started"]]
        side = [r for r in rows if r["kind"] == "side_effect"]
        masked = [r for r in side if r["mask"]]
        fixes = [r for r in chained if r["on_real_fault"]]
        # 回滚试验的结论对照真值：这个案的下发到底有没有带来副作用。只有两种结论算数：坐实是副作用、与动作无关
        real_side = {i for ev in self.events if ev["kind"] == "side_effect" for i in ev["change_ids"]}
        trials = [dict(case_id=c.case_id, source=c.trial["source"], result=c.trial["result"], reapplied=c.trial.get("reapplied"),
                       side_effect=bool(real_side & set(c.trial["change_ids"])), **({"flat": True} if c.trial.get("flat") else {}))
                  for c in loop.cases if getattr(c, "trial", None)]
        mean = lambda xs: round(sum(xs) / len(xs), 1) if xs else None  # noqa: E731
        summary = dict(
            chained=len(chained), chained_kept=sum(not r["rolled_back"] for r in chained),
            chained_on_real_fault=len(fixes), chained_on_real_fault_kept=sum(not r["rolled_back"] for r in fixes),
            chained_on_real_fault_restored=sum(not r["rolled_back"] and r["reapplied_utc"] is not None for r in fixes),
            side_effects=len(side), side_effects_rolled_back=sum(r["rolled_back"] for r in side),
            side_effects_rolled_back_late=sum(r["rolled_back"] and r["deferred"] for r in side),
            side_effects_kept=sum(not r["rolled_back"] for r in side),
            side_effect_mean_exposure_h=mean([r["exposure_h"] for r in side]),
            side_effects_masked=len(masked), side_effects_masked_kept=sum(not r["rolled_back"] for r in masked),
            trials_right=sum((t["result"] == "confirmed") == t["side_effect"] for t in trials if t["result"] in ("confirmed", "exonerated")),
            trials_wrong=sum((t["result"] == "confirmed") != t["side_effect"] for t in trials if t["result"] in ("confirmed", "exonerated")))
        return dict(summary=summary, events=rows, trials=trials,
                    config=dict(chained=self.p_chain, side_effect=self.p_side, masked=self.p_mask,
                                side_delay_hours=self.side_delay_hours, delay_hours=list(self.delay_hours),
                                side_db=list(self.side_db), chain_types=list(self.chain_types), mask_types=list(self.mask_types)))
