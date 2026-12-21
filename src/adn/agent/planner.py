"""决策 Agent：把诊断结论变成处置方案（一组动作）。

两种实现，接口相同（plan(env, incident, diagnosis, evidence) -> (Plan, AgentTrace | None)）：
- TemplatePlanner  按根因类别套用标准处置，不用模型。
- LLMPlanner       模型根据诊断结论和相关事实生成方案；方案先过一遍安全门，被拒绝的话把原因交还模型修订。

无论哪种实现，方案都只是“提议”，真正能不能执行由安全门（safety.py）决定。
"""
from __future__ import annotations

from typing import Any, Callable

import pandas as pd

from .. import tools
from ..env import NetworkEnv
from ..llm import AgentTrace, run_tool_loop
from ..params import PCI_MAX
from ..render import compact, render_tool_result
from .diagnoser import read_tools
from .incidents import Incident
from ..flow import revisable_reason
from .prompts import PLANNER_SYSTEM, PLANNER_SYSTEM_V2, planner_user
from .schema import PLAN_TOOL, TICKET_TEAM, Action, Diagnosis, Plan, category_of, validate_plan

PLAN_TOOLS = ("get_cell_info", "get_cm_changes", "check_param_baseline", "check_pci", "get_neighbor_analysis",
              "search_knowledge")
LOOKBACK_HOURS = 168


def recent_changes(env: NetworkEnv, cell: str, param: str | None = None, hours: float = LOOKBACK_HOURS) -> list[dict]:
    since = (env.now - pd.Timedelta(hours=hours)).isoformat()
    return [c for c in env.changes() if c["cell_id"] == cell and c["time_utc"] >= since
            and (param is None or c["param"] == param)]


def restore_value(env: NetworkEnv, cell: str, param: str) -> tuple[Any, str]:
    """参数应该恢复到什么值：优先取变更日志里的旧值，没有旧值时取同制式典型值。返回 (值, 依据)。"""
    for c in reversed(recent_changes(env, cell, param)):
        if c.get("old") is not None:
            return c["old"], f"变更日志旧值（{c['time_utc']}）"
    typ = env.typical_params(env.topology.loc[cell].rat)
    return typ.get(param), "同制式典型值"


def free_pcis(env: NetworkEnv, cell: str, n: int = 3) -> list[int]:
    """附近没有使用的 PCI，优先保持与当前 PCI 相同的模 3 值（避免引入 PSS 干扰）。"""
    info = tools.check_pci(env, cell)
    used = set(info.get("pcis_in_use_nearby") or [])
    cur = info.get("pci") or 0
    top = PCI_MAX.get(env.topology.loc[cell].rat, 503)
    cands = [p for p in range(top + 1) if p not in used and p != cur]
    cands.sort(key=lambda p: (p % 3 != cur % 3, abs(p - cur)))
    return cands[:n]


def removed_neighbors(env: NetworkEnv, cell: str) -> list[str]:
    configured = set(env.config(cell)["neighbors"])
    out = []
    for c in recent_changes(env, cell, "neighbor_remove"):
        if c.get("old") and c["old"] not in configured and c["old"] not in out and env.has_cell(c["old"]):
            out.append(c["old"])
    return out


def planning_facts(env: NetworkEnv, diag: Diagnosis, ev: dict | None = None) -> dict:
    """决策需要的事实：根因小区的现状、应该恢复到的值、可选项。模型和模板用同一份。"""
    cell = diag.root_cause_cell
    if not env.has_cell(cell):
        return {}
    rat = env.topology.loc[cell].rat
    cur = env.config(cell)["params"]
    facts: dict[str, Any] = dict(
        root_cell=cell, rat=rat, vendor=env.topology.loc[cell].vendor,
        current_params=cur, typical_params=env.typical_params(rat),
        deviations=tools.param_deviations(env, cell),
        recent_changes_on_root_cell=[{k: c.get(k) for k in ("time_utc", "param", "old", "new", "operator", "reason")}
                                     for c in recent_changes(env, cell)])
    t = diag.root_cause_type
    if t == "pci_conflict" and "pci" in cur:
        info = tools.check_pci(env, cell)
        old, _ = restore_value(env, cell, "pci") if recent_changes(env, cell, "pci") else (None, "")
        facts["pci"] = dict(current=info["pci"], conflicts_with=info["conflicts"], old_value=old,
                            old_value_is_free=old is not None and old not in info["pcis_in_use_nearby"],
                            free_candidates=free_pcis(env, cell))
    if t == "missing_neighbor":
        gaps = next((g["missing"] for g in (ev or {}).get("neighbor_gaps", []) if g["cell_id"] == cell), None)
        if gaps is None:
            configured = set(env.config(cell)["neighbors"])
            gaps = [dict(cell_id=r["cell_id"], distance_km=r["distance_km"], rank=i + 1)
                    for i, r in enumerate(env.nearby_cells(cell, 6)) if r["cell_id"] not in configured]
        facts["neighbors"] = dict(removed_recently=removed_neighbors(env, cell), planning_gaps=gaps)
    return facts


# ---------------------------------------------------------------- 模板决策
def _ticket(diag: Diagnosis, team: str, prefix: str = "") -> Action:
    cell = diag.root_cause_cell
    summary = f"{prefix}{diag.summary or diag.root_cause_type}；证据：" + "；".join(diag.evidence[:3])
    return Action("create_ticket", cell, team=team, summary=summary[:400])


def plan_template(env: NetworkEnv, inc: Incident, diag: Diagnosis, ev: dict | None = None) -> Plan:
    t, cell = diag.root_cause_type, diag.root_cause_cell
    plan = Plan(inc.incident_id, [], source="template")
    if t == "no_fault":
        plan.rationale = "无故障，不操作"
        return plan
    if not env.has_cell(cell):
        cell = diag.root_cause_cell = inc.cell_ids[0]
    if t == "unknown":
        plan.actions = [_ticket(diag, "optimization", "自动诊断未能确定根因，请人工分析。")]
        plan.rationale = "根因不明，转人工"
        return plan
    if category_of(t) == "physical":
        plan.actions = [_ticket(diag, TICKET_TEAM[t])]
        plan.rationale = "物理类故障参数无法修复，派单处理"
        return plan

    cur = env.config(cell)["params"]
    typ = env.typical_params(env.topology.loc[cell].rat)
    acts: list[Action] = []
    why: list[str] = []

    def restore(param: str):
        v, basis = restore_value(env, cell, param)
        if v is not None and v != cur.get(param):
            acts.append(Action("set_param", cell, param=param, value=v))
            why.append(f"{param} 由 {cur.get(param)} 恢复到 {v}（{basis}）")

    if t == "overshoot":
        restore("e_tilt_deg")
    elif t == "tx_power_drop":
        restore("tx_power_dbm")
    elif t in ("ho_late", "ho_pingpong"):
        for p in ("a3_offset_db", "hysteresis_db"):
            off = abs(float(cur.get(p, 0)) - float(typ.get(p, 0))) >= tools.PARAM_DEVIATION[p]
            if off or recent_changes(env, cell, p):
                restore(p)
    elif t == "pci_conflict":
        info = tools.check_pci(env, cell)
        old = restore_value(env, cell, "pci")[0] if recent_changes(env, cell, "pci") else None
        if old is not None and old != info.get("pci") and old not in (info.get("pcis_in_use_nearby") or []):
            acts.append(Action("set_param", cell, param="pci", value=old))
            why.append(f"PCI 恢复到变更前的 {old}")
        else:
            cands = free_pcis(env, cell, 1)
            if cands:
                acts.append(Action("set_param", cell, param="pci", value=cands[0]))
                why.append(f"PCI 改为附近未使用的 {cands[0]}")
    elif t == "missing_neighbor":
        targets = removed_neighbors(env, cell)
        if not targets:
            gaps = next((g["missing"] for g in (ev or {}).get("neighbor_gaps", []) if g["cell_id"] == cell), [])
            targets = [m["cell_id"] for m in gaps if m["rank"] <= 3]
        for n in targets:
            acts.append(Action("add_neighbor", cell, target=n))
        why.append(f"补回邻区 {'、'.join(targets)}")
    elif t == "congestion":
        if not cur.get("mlb_enabled"):
            acts.append(Action("set_param", cell, param="mlb_enabled", value=True))
            why.append("开启负载均衡 MLB")
    elif t == "sleeping_cell":
        acts.append(Action("reset_cell", cell))
        why.append("复位小区")
    elif t == "other_config":
        for c in reversed(recent_changes(env, cell)):
            if c["param"] in cur and c.get("old") is not None and c["old"] != cur[c["param"]]:
                acts.append(Action("set_param", cell, param=c["param"], value=c["old"]))
                why.append(f"回退 {c['time_utc']} 的变更：{c['param']} 恢复到 {c['old']}")
                break
    if not acts:  # 没有可执行的标准处置：转人工
        acts = [_ticket(diag, "optimization", "没有可自动执行的标准处置，请人工处理。")]
        why = ["没有可自动执行的标准处置，转人工"]
    plan.actions, plan.rationale = acts, "；".join(why)
    return plan


class TemplatePlanner:
    name = "template"

    def plan(self, env: NetworkEnv, inc: Incident, diag: Diagnosis, ev: dict | None = None) -> tuple[Plan, None]:
        return plan_template(env, inc, diag, ev), None


# ---------------------------------------------------------------- 模型决策
class LLMPlanner:
    name = "llm"

    def __init__(self, chat: Callable[..., dict], gate=None, max_steps: int = 6, max_revisions: int = 2,
                 version: int = 2):
        """version=2（缺省，第 5 步）：安全门预检只把“改一下方案就能过”的问题退给模型修订；被策略拦下的动作
        保留在方案里，由程序转人工（见 flow.route）。version=1 与第 4 步一致：任何拒绝都退给模型自己改。"""
        self.chat, self.gate, self.max_steps, self.max_revisions = chat, gate, max_steps, max_revisions
        self.version = version

    def plan(self, env: NetworkEnv, inc: Incident, diag: Diagnosis, ev: dict | None = None) -> tuple[Plan, AgentTrace]:
        if diag.root_cause_type == "no_fault":
            return Plan(inc.incident_id, [], "无故障，不操作", source=self.name), AgentTrace()
        rejected: list[str] = []

        def submit(args: dict):
            ok, plan = validate_plan(env, inc.incident_id, args)
            if not ok:
                return False, plan
            if self.gate is not None and len(rejected) < self.max_revisions:
                verdicts = self.gate.review(env, diag, plan, record=False)
                if self.version >= 2:
                    bad = [(v, revisable_reason(v)) for v in verdicts]
                    bad = [(v, why) for v, why in bad if why]
                    if bad:
                        rejected.append("；".join(f"{v.action.describe()}：{why}" for v, why in bad))
                        return False, ("安全门退回了以下动作，请只修订这些动作后重新提交（去掉或改正；其余动作不用动）："
                                       + rejected[-1])
                    return True, plan
                bad = [v for v in verdicts if v.decision == "reject"]
                if bad:
                    rejected.append("；".join(f"{v.action.describe()}：{v.reason}" for v in bad))
                    return False, "安全门拒绝了以下动作，请修订后重新提交：" + rejected[-1]
            return True, plan

        facts = compact(planning_facts(env, diag, ev))
        trace = run_tool_loop(
            self.chat, env, PLANNER_SYSTEM_V2 if self.version >= 2 else PLANNER_SYSTEM,
            planner_user(diag.to_dict(), facts), max_steps=self.max_steps,
            tools=read_tools(PLAN_TOOLS) + [PLAN_TOOL], terminal={"submit_plan": submit},
            render=render_tool_result, force_final="submit_plan")
        plan = trace.result
        if not isinstance(plan, Plan):  # 模型没有给出合法方案：转人工
            plan = Plan(inc.incident_id, [_ticket(diag, "optimization", "决策模型未给出合法方案，请人工处理。")],
                        trace.error or "决策失败，转人工")
        plan.source = self.name
        plan.usage = trace.usage()
        plan.revisions = rejected
        return plan, trace
