"""现场维护和人工处理的仿真。这是“世界”的一部分，不是 Agent 的一部分。

Agent 派出工单后，现实里会有人去处理。这里用故障真值模拟这个过程，让闭环能走到“验证恢复、关单”：
- 物理类故障：工单派对了团队、派到了故障所在的站，过若干小时后故障被修复；派错团队则没人修。
- 转人工的工单（optimization 团队）：工程师过更长的时间后按标准处置修复配置类故障。
Agent 和安全门看不到这里的任何状态，只能通过 KPI 和告警的变化知道网络恢复了没有。
"""
from __future__ import annotations

from .env import NetworkEnv
from .faults import end_fault, fault_resolved
from .simulator import STEP_MIN

REPAIR_HOURS = {"field_maintenance": 8.0, "transport": 4.0, "interference_hunting": 12.0}
HUMAN_FIX_HOURS = 24.0


class FieldOps:
    def __init__(self, env: NetworkEnv, repair_hours: dict[str, float] | None = None,
                 human_fix_hours: float = HUMAN_FIX_HOURS):
        if not env.is_live:
            raise ValueError("FieldOps 只用于在线仿真环境")
        self.env = env
        self.repair_hours = {**REPAIR_HOURS, **(repair_hours or {})}
        self.human_fix_hours = human_fix_hours
        self.jobs: list[dict] = []          # 已安排的处理：{ticket_id, fault_id, how, due_step}
        env.on_ticket = self.on_ticket

    def _same_site(self, a: str, b: str) -> bool:
        t = self.env.topology
        return t.loc[a].site_id == t.loc[b].site_id and t.loc[a].rat == t.loc[b].rat

    def on_ticket(self, ticket: dict):
        sim = self.env.sim
        for fid, f in sim.faults.items():
            if f["end_utc"] is not None or fault_resolved(sim, fid) or any(j["fault_id"] == fid for j in self.jobs):
                continue
            if not any(self._same_site(ticket["cell_id"], c) for c in f["affected_cells"]):
                continue
            rem = f["remediation"]
            if rem["type"] == "ticket" and rem["team"] == ticket["team"]:
                hours, how = self.repair_hours.get(ticket["team"], 8.0), "field"
                fn = lambda s, fid=fid: end_fault(s, fid)  # noqa: E731
            elif ticket["team"] == "optimization" and rem["type"] in ("cm_change", "action"):
                hours, how = self.human_fix_hours, "human"
                fn = lambda s, fid=fid: self._human_fix(fid)  # noqa: E731
            else:
                continue  # 派错了团队：没人处理
            due = sim.t + int(hours * 60 / STEP_MIN)
            sim.schedule(due, fn)
            self.jobs.append(dict(ticket_id=ticket["ticket_id"], fault_id=fid, how=how, due_step=due))

    def _human_fix(self, fid: str):
        sim = self.env.sim
        f = sim.faults[fid]
        if fault_resolved(sim, fid):
            return
        rem = f["remediation"]
        if rem["type"] == "action":
            sim.reset_cell(rem["cell_id"], "noc_engineer", "人工处理")
            return
        for ch in rem["changes"]:
            if ch["param"] == "neighbor_add":
                sim.add_neighbor(ch["cell_id"], ch["value"], "noc_engineer", "人工处理")
            else:
                sim.apply_cm_change(ch["cell_id"], ch["param"], ch["value"], "noc_engineer", "人工处理")

    def handled_by(self, fid: str) -> str | None:
        return next((j["how"] for j in self.jobs if j["fault_id"] == fid), None)
