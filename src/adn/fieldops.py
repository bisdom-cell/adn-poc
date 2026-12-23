"""现场维护和人工处理的仿真。这是“世界”的一部分，不是 Agent 的一部分。

Agent 派出工单后，现实里会有人去处理。这里用故障真值模拟这个过程，让闭环能走到“验证恢复、关单”：
- 物理类故障：工单派对了团队、派到了故障所在的站，过若干小时后故障被修复，工单状态变成 work_done。
- 派错了团队或站点：对口团队排查后退单，工单状态变成 returned。
- 转人工的工单（optimization 团队）：工程师过更长的时间后按标准处置修复配置类故障；
  如果实际是物理故障，工程师复核后改派给对口团队，耗时是两段相加。
- 转人工但这个站并没有注入故障（例如日常变更带来的轻微劣化）：工单留在人工队列里，不处理。
Agent 和安全门看不到故障真值，只能看到工单状态（和真实的工单系统一样）以及 KPI、告警的变化。
"""
from __future__ import annotations

from .env import NetworkEnv
from .faults import end_fault, fault_resolved
from .simulator import STEP_MIN

REPAIR_HOURS = {"field_maintenance": 8.0, "transport": 4.0, "interference_hunting": 12.0}
HUMAN_FIX_HOURS = 24.0
RETURNED_NOTE = "现场排查没有发现本专业的问题"     # 退单时写在工单上的反馈；评测靠它数“白跑的工单”


class FieldOps:
    def __init__(self, env: NetworkEnv, repair_hours: dict[str, float] | None = None,
                 human_fix_hours: float = HUMAN_FIX_HOURS):
        if not env.is_live:
            raise ValueError("FieldOps 只用于在线仿真环境")
        self.env = env
        self.repair_hours = {**REPAIR_HOURS, **(repair_hours or {})}
        self.human_fix_hours = human_fix_hours
        # 已安排的处理：{ticket_id, fault_id, how, due_step, tickets, fixed}
        self.jobs: list[dict] = []
        env.on_ticket = self.on_ticket

    def _same_site(self, a: str, b: str) -> bool:
        t = self.env.topology
        return t.loc[a].site_id == t.loc[b].site_id and t.loc[a].rat == t.loc[b].rat

    def _steps(self, hours: float) -> int:
        return max(1, int(hours * 60 / STEP_MIN))

    def on_ticket(self, ticket: dict):
        sim = self.env.sim
        team = ticket["team"]
        handled = False
        for fid, f in sim.faults.items():
            if f["end_utc"] is not None or fault_resolved(sim, fid):
                continue
            if not any(self._same_site(ticket["cell_id"], c) for c in f["affected_cells"]):
                continue
            rem = f["remediation"]
            if rem["type"] == "ticket" and rem["team"] == team:
                hours, how = self.repair_hours.get(team, 8.0), "field"
            elif team == "optimization" and rem["type"] in ("cm_change", "action"):
                hours, how = self.human_fix_hours, "human"
            elif team == "optimization" and rem["type"] == "ticket":
                # 优化工程师复核后改派给对口团队
                hours, how = self.human_fix_hours + self.repair_hours.get(rem["team"], 8.0), "redispatch"
            else:
                continue  # 派错了团队：这个团队处理不了这个故障
            due = sim.t + self._steps(hours)
            handled = True
            pending = [j for j in self.jobs if j["fault_id"] == fid and not j["done"]]
            if pending and min(j["due_step"] for j in pending) <= due:
                # 已经有人在处理而且会更早完成：新工单并到那个处理任务里
                min(pending, key=lambda j: j["due_step"])["tickets"].append(ticket)
                continue
            job = dict(ticket_id=ticket["ticket_id"], fault_id=fid, how=how, due_step=due, tickets=[ticket],
                       done=False, fixed=False)
            self.jobs.append(job)
            sim.schedule(due, lambda s, job=job: self._run(job))
        if not handled and team != "optimization":
            due = sim.t + self._steps(self.repair_hours.get(team, 8.0))
            sim.schedule(due, lambda s, t=ticket: self._feedback(t, "returned", RETURNED_NOTE))

    def _feedback(self, ticket: dict, status: str, note: str):
        """处理团队在工单系统里的反馈。Agent 能看到的只有这个。"""
        if ticket["status"] == "open":
            ticket.update(status=status, done_utc=self.env.sim.now.isoformat(), feedback=note)

    def _run(self, job: dict):
        sim = self.env.sim
        fid = job["fault_id"]
        f = sim.faults[fid]
        job["done"] = True
        if all(t.get("withdrawn") for t in job["tickets"]):
            return                      # 闭环已经把单子撤回了（第 7 步：重新下发之后验证通过），没有人会去处理
        if f["end_utc"] is None and not fault_resolved(sim, fid):
            if job["how"] == "human":
                self._human_fix(fid)
            else:
                end_fault(sim, fid)
            job["fixed"] = True
        for t in job["tickets"]:
            self._feedback(t, "work_done", "已处理完成")

    def _human_fix(self, fid: str):
        sim = self.env.sim
        f = sim.faults[fid]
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
        """真正修好这个故障的是哪种处理（field / human / redispatch）；不是人修好的返回 None。"""
        return next((j["how"] for j in self.jobs if j["fault_id"] == fid and j["fixed"]), None)
