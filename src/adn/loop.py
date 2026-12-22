"""L4 闭环编排：检测 → 聚合成事件 → 诊断 → 决策 → 安全门 → 下发 → 观察验证 → 关闭或回滚。

每个周期做四件事：
1. 验证：上一轮下发的动作观察期到了，看 KPI 是否恢复。恢复则关闭；没效果或变差则回滚并转人工。
2. 关单：已派单的事件，现场处理后 KPI 恢复了就关闭工单。
3. 检测：用长短两个窗口检测劣化（长窗口稳，短窗口快），聚合成事件。正在处理中的小区不重复立案。
4. 处置：逐个事件诊断、出方案、过安全门、执行。

诊断和决策可以换成规则/模板或模型的任意组合，编排逻辑和安全门不变。

第 5 步在流程上加了五处改动，各有一个开关（flow.FlowPolicy），缺省打开；全部关掉时与第 4 步逐条一致：
一个事件可以拆成多个独立根因分别处置、被安全门拒绝后由程序决定转给谁、立案时参考本区域最近的处置记录、
验证时不把动作之前就有的异常算作新增、转人工之后才看到新告警时重新诊断。

第 6 步改的是验证环节（开关 FlowPolicy.verify_attribution，关掉后与第 5 步逐条一致）：动作目标自己的指标
恢复了、周边却有别的小区异常时，先分清这些异常是不是本次动作带来的。能证明无关的另外立案，原来的动作保留；
证明不了的照旧回滚。靠“另行诊断”保留下来的动作处在观察期：另立的案之后被证明判错了，就把原来的动作补回滚。
"""
from __future__ import annotations

import math
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Callable

import pandas as pd

from . import anomaly
from .agent.evidence import collect_evidence
from .agent.incidents import Incident, build_incidents
from .agent.schema import ROOT_CAUSES, Action, Diagnosis, Plan, category_of
from .env import NetworkEnv
from .flow import HUMAN_TEAM, FlowPolicy, independent_cause, own_fault_signature, route
from .safety import FLAP_ALARM, HARD_ALARMS, WRITE_KINDS, SafetyGate, Verdict
from .tools import call_tool

ACTIVE = ("observing", "ticketed", "pending_approval", "deferred")
# 业务质量类指标：验证处置有没有把周边小区带坏时只看这些
SERVICE_KPIS = ("rrc_sr", "drop_rate", "ho_sr", "availability", "cqi", "dl_user_thp", "ul_noise")


@dataclass
class LoopConfig:
    windows: tuple[float, ...] = (24.0, 6.0)   # 检测窗口（小时）：长窗口抗噪声，短窗口发现得快
    cycle_hours: float = 6.0                   # 多久跑一轮
    observe_hours: float = 6.0                 # 下发后观察多久再验证
    max_observe_rounds: int = 2                # “有改善但没完全恢复”时最多观察几轮
    max_incidents_per_cycle: int = 12
    quiet_hours: float = 12.0                  # 判为无故障的小区多久内不再重复立案
    min_coverage: float = 0.5                  # 验证时至少要有这个比例的指标有数据，否则继续观察
    workers: int = 4                           # 并行诊断的事件数（只对模型诊断器有意义）


@dataclass
class Case:
    case_id: str
    incident: Incident
    evidence: dict
    diagnosis: Diagnosis
    plan: Plan | None = None
    verdicts: list[Verdict] = field(default_factory=list)
    state: str = "new"            # observing / ticketed / pending_approval / deferred / resolved / closed / no_action / merged
    outcome: str = ""             # auto_resolved / rolled_back / partial / ticket_closed / escalated / duplicate ...
    opened_at: pd.Timestamp | None = None
    acted_at: pd.Timestamp | None = None
    closed_at: pd.Timestamp | None = None
    executed: list[dict] = field(default_factory=list)   # {action, change_id, ok, detail}
    tickets: list[str] = field(default_factory=list)
    observe_round: int = 0
    watch: set[str] = field(default_factory=set)         # 处理期间不重复立案的小区
    events: list[dict] = field(default_factory=list)
    merged_into: str | None = None
    reviewed: set[str] = field(default_factory=set)      # 已经因为退单或处理无效转过人工的工单
    traces: dict = field(default_factory=dict)
    # ---- 第 5 步新增
    scope: set[str] | None = None                        # 本案负责的小区；None 表示事件里的全部小区（一个事件只有一个根因时）
    sibling_of: str | None = None                        # 同一个事件拆出来的第 2、3 个根因：主案的编号
    pre_existing: set[tuple] = field(default_factory=set)  # 立案时周边已经存在、不属于本案的异常 (小区, KPI)
    seen_alarms: set[tuple] = field(default_factory=set)   # 诊断时已经看得到的告警特征
    rediagnosed: int = 0                                 # 因为迟到的告警重新诊断过几次
    previous: list[dict] = field(default_factory=list)   # 被重新诊断替换掉的旧结论
    fixed_at: pd.Timestamp | None = None                 # 问题实际被处理掉的时刻（处置记录里用）
    # ---- 第 6 步新增
    attribution: dict | None = None                      # 验证时对动作目标之外的异常做的归因：结论、依据、涉及的小区、另立的案
    spawned_from: str | None = None                      # 本案的小区是验证哪个案时发现的（它的动作目标之外的异常）

    def log(self, now: pd.Timestamp, event: str, detail: str = ""):
        self.events.append(dict(time_utc=now.isoformat(), event=event, detail=detail))

    def to_dict(self) -> dict:
        iso = lambda t: t.isoformat() if t is not None else None  # noqa: E731
        return dict(
            case_id=self.case_id, incident=self.incident.to_dict(), diagnosis=self.diagnosis.to_dict(),
            plan=self.plan.to_dict() if self.plan else None, verdicts=[v.to_dict() for v in self.verdicts],
            state=self.state, outcome=self.outcome, opened_at=iso(self.opened_at), acted_at=iso(self.acted_at),
            closed_at=iso(self.closed_at), executed=self.executed, tickets=self.tickets, merged_into=self.merged_into,
            events=self.events,
            **({"sibling_of": self.sibling_of} if self.sibling_of else {}),
            **({"scope": sorted(self.scope)} if self.scope is not None else {}),
            **({"previous_diagnoses": self.previous} if self.previous else {}),
            **({"attribution": self.attribution} if self.attribution else {}),
            **({"spawned_from": self.spawned_from} if self.spawned_from else {}))


class ClosedLoop:
    def __init__(self, env: NetworkEnv, diagnoser, planner, gate: SafetyGate | None = None,
                 config: LoopConfig | None = None, log: Callable[[str], None] | None = None,
                 flow: FlowPolicy | None = None):
        self.env, self.diagnoser, self.planner = env, diagnoser, planner
        self.gate = gate or SafetyGate()
        self.cfg = config or LoopConfig()
        self.flow = flow or FlowPolicy()
        self.cases: list[Case] = []
        self.cycles: list[dict] = []
        self._fixed_at: dict[str, pd.Timestamp] = {}     # 小区 -> 最近一次修复时间
        self._quiet_until: dict[str, pd.Timestamp] = {}  # 小区 -> 在此之前不立案
        # 第 6 步：验证环节已经诊断过、本周期要立案的事件；本周期从验证里放回检测的小区 -> 原案编号
        self._prediagnosed: list[tuple] = []
        self._released: dict[str, str] = {}
        self._vseq = 0
        self._log = log or (lambda s: None)

    # ------------------------------------------------------------------ 入口
    def run(self, hours: float, on_cycle: Callable[["ClosedLoop", dict], None] | None = None) -> list[dict]:
        """先在当前时刻跑一轮，然后每推进 cycle_hours 小时跑一轮，共推进 hours 小时。"""
        out = [self.run_cycle()]
        if on_cycle:
            on_cycle(self, out[-1])
        for _ in range(math.ceil(hours / self.cfg.cycle_hours)):
            self.env.advance(int(round(self.cfg.cycle_hours * 4)))
            out.append(self.run_cycle())
            if on_cycle:
                on_cycle(self, out[-1])
        return out

    def run_cycle(self) -> dict:
        now = self.env.now
        summary = dict(time_utc=now.isoformat(), verified=[], closed=[], opened=[], n_degraded_incidents=0)
        self._say(now, f"===== 周期开始，网络时间 {now:%m-%d %H:%M} UTC")
        self._verify(summary)
        self._check_tickets(summary)
        if self.flow.verify_attribution:
            self._check_probation(summary)
        self._retry_deferred()
        if self.flow.late_alarm_rediagnosis:
            self._recheck_alarms(summary)
        growth: set[str] = set()
        incidents = self._detect(growth)
        summary["n_degraded_incidents"] = len(incidents) + len(self._prediagnosed)
        summary["traffic_growth_cells"] = sorted(growth)
        if incidents or self._prediagnosed:
            self._handle(incidents, summary)
        self._released = {}
        self.cycles.append(summary)
        return summary

    def _say(self, now: pd.Timestamp, text: str):
        self._log(f"[{now:%m-%d %H:%M}] {text}")

    # ------------------------------------------------------------------ 检测
    def _excluded(self, window: float) -> set[str]:
        now = self.env.now
        cells: set[str] = set()
        for c in self.cases:
            if c.state in ACTIVE:
                cells |= c.watch
        w = pd.Timedelta(hours=window)
        cells |= {cid for cid, t in self._fixed_at.items() if now - t < w}  # 窗口里还含有修复前的数据
        cells |= {cid for cid, t in self._quiet_until.items() if now < t}
        return cells

    def _detect(self, growth: set[str] | None = None) -> list[Incident]:
        found: list[Incident] = []
        taken_cells: set[str] = set()
        taken_sites: set[tuple[str, str]] = set()
        for inc, *_ in self._prediagnosed:     # 验证环节已经诊断过的事件，本周期直接立案，不重复检测
            taken_cells |= set(inc.cell_ids)
            taken_sites |= {(s, inc.rat) for s in inc.sites}
        for w in self.cfg.windows:
            for inc in build_incidents(self.env, w, exclude_cells=self._excluded(w), traffic_growth=growth):
                sites = {(s, inc.rat) for s in inc.sites}
                if set(inc.cell_ids) & taken_cells or sites & taken_sites:
                    continue  # 长窗口已经立案
                found.append(inc)
                taken_cells |= set(inc.cell_ids)
                taken_sites |= sites
        found.sort(key=lambda i: -i.score)
        found = found[: self.cfg.max_incidents_per_cycle]
        stamp = pd.Timestamp(self.env.now).strftime("%m%d%H")
        for i, inc in enumerate(found, 1):
            inc.incident_id = f"INC-{stamp}-{i:02d}"
        return found

    # ------------------------------------------------------------------ 诊断、决策、执行
    def _handle(self, incidents: list[Incident], summary: dict):
        env, now = self.env, self.env.now

        def diagnose(inc: Incident):
            ev = collect_evidence(env, inc, history_fn=self._history if self.flow.reopen_history else None)
            diag, trace = self.diagnoser.diagnose(env, inc, ev)
            return inc, ev, diag, trace

        if self.cfg.workers > 1 and len(incidents) > 1 and getattr(self.diagnoser, "name", "") != "rules":
            with ThreadPoolExecutor(self.cfg.workers) as ex:
                results = list(ex.map(diagnose, incidents))
        else:
            results = [diagnose(i) for i in incidents]
        results = self._prediagnosed + results
        self._prediagnosed = []

        for inc, ev, diag, trace in results:
            origin = next((self._released[c] for c in inc.cell_ids if c in self._released), None)
            # 一个事件里的每个独立根因各立一个案：各出各的方案，各过各的安全门，各自验证
            findings = diag.findings() if self.flow.multi_cause else [diag]
            scopes = self._scopes(inc, findings) if len(findings) > 1 else [None]
            opened: list[Case] = []
            for k, (d, scope) in enumerate(zip(findings, scopes)):
                cells = set(inc.cell_ids) if scope is None else set(scope)
                case = Case(f"C{len(self.cases) + 1:03d}", inc, ev, d, opened_at=now, scope=scope,
                            watch=cells | ({d.root_cause_cell} if env.has_cell(d.root_cause_cell) else set()))
                if k == 0:
                    case.traces["diagnose"] = trace
                else:
                    case.sibling_of = opened[0].case_id
                self.cases.append(case)
                opened.append(case)
                summary["opened"].append(case.case_id)
                case.spawned_from = origin
                for parent in self.cases:      # 靠这个事件的诊断结论保留了变更的案：新案的结局决定它们的观察期
                    att = parent.attribution
                    if att and att["independent"] and inc.incident_id in att["incidents"]:
                        att["linked"].append(case.case_id)
                if k == 0:
                    case.log(now, "detected", f"{inc.rat}，{len(inc.cells)} 个小区劣化，窗口 {inc.window_hours:g} 小时，最严重 {inc.cell_ids[0]}"
                             + (f"；这些异常是验证 {origin} 时在它的动作目标之外发现的，判定与那次动作无关，另行立案" if origin else ""))
                else:
                    case.log(now, "detected", f"事件 {inc.incident_id} 里的第 {k + 1} 个独立根因（主案 {opened[0].case_id}），"
                                              f"涉及 {len(cells)} 个小区：{'、'.join(sorted(cells)[:6])}")
                case.log(now, "diagnosed", f"{d.root_cause_type} @ {d.root_cause_cell or '-'}，置信度 {d.confidence}：{d.summary}")
                if k == 0:
                    self._say(now, f"{case.case_id} {inc.incident_id}：{len(inc.cells)} 个 {inc.rat} 小区劣化 → 诊断 "
                                   f"{d.root_cause_type} @ {d.root_cause_cell or '-'}（置信度 {d.confidence}）")
                else:
                    self._say(now, f"{case.case_id} {inc.incident_id} 的第 {k + 1} 个独立根因 → 诊断 "
                                   f"{d.root_cause_type} @ {d.root_cause_cell or '-'}（置信度 {d.confidence}）")
            for case in opened:
                d = case.diagnosis
                if self.flow.verify_snapshot:
                    case.pre_existing = self._snapshot(case)
                if self.flow.late_alarm_rediagnosis:
                    case.seen_alarms = self._alarm_signature(case)
                if self._already_handled(case):
                    continue
                plan, ptrace = self.planner.plan(env, inc, d, ev)
                case.plan, case.traces["plan"] = plan, ptrace
                case.log(now, "planned", "；".join(a.describe() for a in plan.actions) or "不操作")
                case.verdicts = self.gate.review(env, d, plan)
                self._act(case)

    def _scopes(self, inc: Incident, findings: list[Diagnosis]) -> list[set[str]]:
        """事件里有多个根因时，每个根因负责哪些小区（验证时各看各的）。

        后面的根因先划：它自己的根因小区加上它声明波及的小区；主根因拿剩下的全部。
        划不出来（根因小区不在事件里、也没有声明波及小区）时退回到同站的小区，再不行就看整个事件。
        """
        topo = self.env.topology
        cells = set(inc.cell_ids)
        out: list[set[str]] = [set() for _ in findings]
        taken: set[str] = set()
        for k in range(1, len(findings)):
            d = findings[k]
            out[k] = (({d.root_cause_cell} | set(d.victim_cells)) & cells) - taken
            taken |= out[k]
        out[0] = cells - taken
        for k, d in enumerate(findings):
            if not out[k] and self.env.has_cell(d.root_cause_cell):
                site = topo.loc[d.root_cause_cell].site_id
                out[k] = {c for c in cells if topo.loc[c].site_id == site}
            if not out[k]:
                out[k] = set(cells)
        return out

    def _already_handled(self, case: Case) -> bool:
        """同一个根因已经有在办的事件，或者刚刚修复过：不重复处置。"""
        env, now, d = self.env, self.env.now, case.diagnosis
        if d.root_cause_type in ("unknown", "no_fault") or not env.has_cell(d.root_cause_cell):
            return False
        site_level = category_of(d.root_cause_type) == "physical"
        topo = env.topology
        for other in self.cases:
            if other is case or other.state not in ACTIVE:
                continue
            o = other.diagnosis
            if o.root_cause_type != d.root_cause_type or not env.has_cell(o.root_cause_cell):
                continue
            same = o.root_cause_cell == d.root_cause_cell or (
                site_level and topo.loc[o.root_cause_cell].site_id == topo.loc[d.root_cause_cell].site_id
                and topo.loc[o.root_cause_cell].rat == topo.loc[d.root_cause_cell].rat)
            if same:
                case.state, case.outcome, case.merged_into = "merged", "duplicate", other.case_id
                other.watch |= case.watch
                case.log(now, "merged", f"与 {other.case_id} 是同一个根因，并案处理")
                self._say(now, f"{case.case_id} 与 {other.case_id} 同根因，并案")
                return True
        fixed = self._fixed_at.get(d.root_cause_cell)
        if fixed is not None and now - fixed < pd.Timedelta(hours=case.incident.window_hours):
            case.state, case.outcome = "no_action", "already_fixed"
            until = fixed + pd.Timedelta(hours=case.incident.window_hours)
            for c in case.watch:
                self._quiet_until[c] = max(self._quiet_until.get(c, until), until)
            case.log(now, "skipped", f"根因小区已在 {fixed:%m-%d %H:%M} 处置，检测窗口里还有处置前的数据，等窗口滚动后再看")
            self._say(now, f"{case.case_id} 根因已处置，不重复操作")
            return True
        return False

    def _act(self, case: Case):
        if self.flow.program_routing:
            self._act_routed(case)
        else:
            self._act_legacy(case)

    def _act_routed(self, case: Case):
        """第 5 步：审核之后做什么、转给谁，由 flow.route 决定（确定性，离线评测用的是同一个函数）。"""
        env, now = self.env, self.env.now
        for v in case.verdicts:
            if v.decision != "approve":
                case.log(now, "gate_" + v.decision, f"{v.action.describe()}：{v.reason}")
                self._say(now, f"{case.case_id} 安全门{ {'reject': '拒绝', 'needs_approval': '要求人工批准', 'defer': '推迟'}[v.decision] }："
                               f"{v.action.describe()}（{v.reason}）")
        todo = route(case.diagnosis, case.plan, case.verdicts, site_of=env.site_key)
        for note in todo.notes:
            case.log(now, "rerouted", note)
            self._say(now, f"{case.case_id} 程序改派：{note}")
        if todo.kind == "none":
            case.state, case.outcome, case.closed_at = "no_action", "no_fault", now
            until = now + pd.Timedelta(hours=self.cfg.quiet_hours)
            for c in case.watch:
                self._quiet_until[c] = until
            case.log(now, "closed", "无需处置")
            return
        if todo.kind == "execute":
            for a in todo.writes:
                self._execute(case, a)
            if any(e["ok"] for e in case.executed):
                case.state, case.acted_at = "observing", now
                self._say(now, f"{case.case_id} 已下发：" + "；".join(e["action"] for e in case.executed if e["ok"]))
            else:
                self._escalate(case, "下发失败：" + "；".join(e["detail"] for e in case.executed))
        elif todo.kind == "deferred":
            case.state = "deferred"
        elif todo.kind == "pending_approval":
            case.state = "pending_approval"
            case.log(now, "pending_approval", "等待人工批准")
        for a in todo.tickets:
            self._execute(case, a)
        for tid in todo.existing:
            if tid not in case.tickets:
                case.tickets.append(tid)
        if todo.escalate:
            self._escalate(case, todo.escalate)
        if case.state == "new":
            if case.tickets:
                case.state = "ticketed"
                case.outcome = case.outcome or "ticketed"
                self._say(now, f"{case.case_id} 已派单 {', '.join(case.tickets)}")
            else:
                self._escalate(case, "方案里没有可执行的动作")

    def _act_legacy(self, case: Case):
        env, now = self.env, self.env.now
        writes = [v for v in case.verdicts if v.action.kind in WRITE_KINDS]
        tickets = [v for v in case.verdicts if v.action.kind == "create_ticket"]
        for v in case.verdicts:
            if v.decision != "approve":
                case.log(now, "gate_" + v.decision, f"{v.action.describe()}：{v.reason}")
                self._say(now, f"{case.case_id} 安全门{ {'reject': '拒绝', 'needs_approval': '要求人工批准', 'defer': '推迟'}[v.decision] }："
                               f"{v.action.describe()}（{v.reason}）")
        if not case.verdicts:
            case.state, case.outcome, case.closed_at = "no_action", "no_fault", now
            until = now + pd.Timedelta(hours=self.cfg.quiet_hours)
            for c in case.watch:
                self._quiet_until[c] = until
            case.log(now, "closed", "无需处置")
            return
        # 写操作要么全部执行，要么都不执行：只修一半可能比不修更糟
        if writes and all(v.decision == "approve" for v in writes):
            for v in writes:
                self._execute(case, v.action)
            if any(e["ok"] for e in case.executed):
                case.state, case.acted_at = "observing", now
                self._say(now, f"{case.case_id} 已下发：" + "；".join(e["action"] for e in case.executed if e["ok"]))
            else:
                self._escalate(case, "下发失败：" + "；".join(e["detail"] for e in case.executed))
        elif writes and any(v.decision == "reject" for v in writes):
            why = "；".join(f"{v.action.describe()}（{v.reason}）" for v in writes if v.decision == "reject")
            self._escalate(case, f"安全门拒绝自动处置：{why}")
        elif writes and any(v.decision == "defer" for v in writes):
            case.state = "deferred"
        elif writes:
            case.state = "pending_approval"
            case.log(now, "pending_approval", "等待人工批准")
        for v in tickets:
            if v.decision == "approve":
                self._execute(case, v.action)
            elif "重复工单" in v.reason or "同类工单" in v.reason:
                tid = v.reason.split()[-1]
                case.tickets.append(tid)
        if case.state == "new":
            if case.tickets:
                case.state = "ticketed"
                case.outcome = case.outcome or "ticketed"
                self._say(now, f"{case.case_id} 已派单 {', '.join(case.tickets)}")
            else:
                self._escalate(case, "方案里没有可执行的动作")

    def _execute(self, case: Case, a: Action):
        env, now = self.env, self.env.now
        reason = f"{case.case_id} {case.diagnosis.root_cause_type}"
        if a.kind == "set_param":
            r = call_tool(env, "apply_cm_change", dict(cell_id=a.cell_id, param=a.param, value=a.value, reason=reason, dry_run=False))
        elif a.kind in ("add_neighbor", "remove_neighbor"):
            r = call_tool(env, "manage_neighbor", dict(cell_id=a.cell_id, target=a.target, action=a.kind.split("_")[0],
                                                       reason=reason, dry_run=False))
        elif a.kind == "reset_cell":
            r = call_tool(env, "reset_cell", dict(cell_id=a.cell_id, reason=reason, dry_run=False))
        else:
            ev = "；".join(case.diagnosis.evidence[:3])
            r = call_tool(env, "create_ticket", dict(cell_id=a.cell_id, team=a.team, summary=a.summary or case.diagnosis.summary,
                                                     evidence=ev))
        ok = "error" not in r
        change_id = (r.get("executed") or {}).get("change_id") if ok else None
        if a.kind == "create_ticket" and ok:
            case.tickets.append(r["ticket"]["ticket_id"])
        elif ok:
            self.gate.record_execution(env, a, case.incident.incident_id, change_id)
        case.executed.append(dict(action=a.describe(), kind=a.kind, cell_id=a.cell_id, change_id=change_id, ok=ok,
                                  detail=r.get("error", ""),
                                  **{k: v for k, v in (("param", a.param), ("value", a.value), ("target", a.target))
                                     if v is not None and a.kind in WRITE_KINDS}))
        case.log(now, "executed" if ok else "execute_failed", a.describe() + (f"：{r['error']}" if not ok else ""))

    def _escalate(self, case: Case, why: str):
        """转人工：派单给优化团队，事件保持在办直到网络恢复。"""
        env, now = self.env, self.env.now
        cell = case.diagnosis.root_cause_cell if env.has_cell(case.diagnosis.root_cause_cell) else case.incident.cell_ids[0]
        if self.flow.program_routing:
            # 同一时刻、同一个站已经开了人工单（方案里自带的，或者同一事件的另一个根因刚开的）：并到那张单上，不重复开
            topo = env.topology
            site, rat = topo.loc[cell].site_id, topo.loc[cell].rat
            same = next((t for t in env.tickets if t["team"] == HUMAN_TEAM and t["status"] == "open"
                         and t["time_utc"] == now.isoformat() and topo.loc[t["cell_id"]].site_id == site
                         and topo.loc[t["cell_id"]].rat == rat), None)
            d = case.diagnosis
            writes = "；".join(a.describe() for a in case.plan.actions if a.kind in WRITE_KINDS) if case.plan else ""
            summary = (f"{why}。自动诊断：{d.root_cause_type} @ {d.root_cause_cell or '-'}，置信度 {d.confidence}，{d.summary}"
                       + (f"。原方案：{writes}" if writes and writes not in why else ""))[:600]
            if same is not None:
                same.setdefault("notes", []).append(f"{case.case_id}：{summary}")
                if same["ticket_id"] not in case.tickets:
                    case.tickets.append(same["ticket_id"])
                case.state, case.outcome = "ticketed", case.outcome or "escalated"
                case.log(now, "escalated", f"{why}（并入同一时刻已开的人工单 {same['ticket_id']}）")
                self._say(now, f"{case.case_id} 转人工（并入 {same['ticket_id']}）：{why}")
                return
        else:
            summary = f"{why}。自动诊断：{case.diagnosis.root_cause_type}，{case.diagnosis.summary}"[:400]
        r = call_tool(env, "create_ticket", dict(cell_id=cell, team="optimization", summary=summary,
                                                 evidence="；".join(case.diagnosis.evidence[:3])))
        if "ticket" in r:
            case.tickets.append(r["ticket"]["ticket_id"])
        case.state, case.outcome = "ticketed", case.outcome or "escalated"
        case.log(now, "escalated", why)
        self._say(now, f"{case.case_id} 转人工：{why}")

    # ------------------------------------------------------------------ 验证
    def _assess(self, case: Case, window_hours: float) -> dict:
        """处置前异常的那些（小区, KPI），现在怎么样了。

        话务量上升本身不是故障（突发话务是外部原因，开了负载均衡用户数也不会回落），所以不计入；
        周边小区只看业务质量类指标有没有被带坏，负荷上升是负载均衡的正常结果。
        """
        env = self.env
        before = self._before(case)
        watch = self._assess_cells(case)
        tab = anomaly.detect(env.pm, env.now, window_hours, cells=sorted(watch), all_rows=True)
        rows = {(r.cell_id, r.kpi): r for r in tab.itertuples()}
        still = recovered = nodata = 0
        score_before = score_after = 0.0
        still_cells: set[str] = set()
        for key, zb in before.items():
            r = rows.get(key)
            if r is None or r.current != r.current:
                nodata += 1
                continue
            score_before += zb
            if r.hit:
                still += 1
                still_cells.add(key[0])
                score_after += min(abs(r.z), 30.0)
            else:
                recovered += 1
        # 立案时周边就已经存在的异常（别的事件、同一事件的另一个根因）不算这次处置带来的“新增”
        score_new = sum(min(abs(r.z), 30.0) for key, r in rows.items()
                        if r.hit and key not in before and key not in case.pre_existing and r.kpi in SERVICE_KPIS)
        coverage = (still + recovered) / max(1, len(before))
        if before and coverage < self.cfg.min_coverage:
            verdict = "inconclusive"
        elif score_after + score_new >= 1.3 * score_before + 10:
            verdict = "regressed"
        elif still == 0 and score_new < 10:
            verdict = "resolved"
        elif score_after + score_new <= 0.6 * score_before:
            verdict = "improved"
        else:
            verdict = "no_effect"
        return dict(verdict=verdict, still=still, recovered=recovered, nodata=nodata, coverage=round(coverage, 2),
                    score_before=round(score_before, 1), score_after=round(score_after, 1), score_new=round(score_new, 1),
                    still_cells=sorted(still_cells))

    def _before(self, case: Case) -> dict[tuple, float]:
        """立案时本案负责的那些（小区, KPI）异常及其严重度。"""
        return {(c, k): min(abs(v["z"]), 30.0) for c, kp in case.incident.anomalies.items() for k, v in kp.items()
                if (case.scope is None or c in case.scope) and not (k == "users" and v["current"] > v["baseline"])}

    def _assess_cells(self, case: Case) -> set[str]:
        """验证时要看的小区：本案负责的小区，加上根因小区和它周边的 6 个小区。"""
        env, root = self.env, case.diagnosis.root_cause_cell
        watch = set(case.incident.cell_ids) if case.scope is None else set(case.scope)
        if env.has_cell(root):
            watch |= {root} | {r["cell_id"] for r in env.nearby_cells(root, 6)}
        return watch

    def _snapshot(self, case: Case) -> set[tuple]:
        """立案这一刻，验证范围里已经存在、但不属于本案的异常。"""
        env = self.env
        cells = sorted(self._assess_cells(case))
        keys: set[tuple] = set()
        for w in self.cfg.windows:
            tab = anomaly.detect(env.pm, env.now, w, cells=cells)
            keys |= {(r.cell_id, r.kpi) for r in tab.itertuples()}
        return keys - set(self._before(case))

    def _mark_fixed(self, case: Case, when: pd.Timestamp, skip: frozenset | set = frozenset()):
        case.fixed_at = when
        for c in case.watch:
            if c not in skip:      # skip：另有问题、要放回检测的小区（第 6 步）
                self._fixed_at[c] = when

    def _verify(self, summary: dict):
        env, now, cfg = self.env, self.env.now, self.cfg
        for case in self.cases:
            if case.state != "observing":
                continue
            due = case.acted_at + pd.Timedelta(hours=cfg.observe_hours * (case.observe_round + 1))
            if now < due:
                continue
            hours = (now - case.acted_at) / pd.Timedelta(hours=1)
            res = self._assess(case, hours)
            v = res["verdict"]
            text = (f"处置前异常分 {res['score_before']}，现在 {res['score_after']}，新增异常分 {res['score_new']}；"
                    f"{res['recovered']} 项恢复，{res['still']} 项仍异常，{res['nodata']} 项无数据")
            # 第 6 步：动作目标自己恢复了、别的小区却有异常时，先分清这些异常是不是本次动作带来的
            att = self._attribute(case, hours) if self.flow.verify_attribution and v not in ("resolved", "inconclusive") else None
            kept = att is not None and att["independent"]
            if kept:
                case.log(now, "attributed", att["text"])
                case.log(now, "verify_resolved", f"{text}；动作目标的指标已恢复，目标之外的异常另案处理")
                res = dict(res, verdict="resolved", assessed=v)
            else:
                case.log(now, "verify_" + v, text)
                if att is not None:
                    case.log(now, "not_attributed", att["text"])
            if att is not None:
                case.attribution = att
                res = dict(res, attribution=dict(independent=att["independent"], cells=att["cells"]))
            summary["verified"].append(dict(case_id=case.case_id, **res))
            load_related = category_of(case.diagnosis.root_cause_type) == "traffic"
            if kept:
                case.state, case.outcome, case.closed_at = "resolved", "auto_resolved", now
                self._mark_fixed(case, case.acted_at, skip=set(att["cells"]))
                self._say(now, f"{case.case_id} 验证通过：动作目标已恢复，周边 {len(att['cells'])} 个小区的异常与本次动作无关，"
                               f"保留变更，另案处理")
            elif v == "resolved":
                case.state, case.outcome, case.closed_at = "resolved", "auto_resolved", now
                self._mark_fixed(case, case.acted_at)
                self._say(now, f"{case.case_id} 验证通过，KPI 已恢复，闭环完成")
            elif v in ("improved", "inconclusive") and case.observe_round + 1 < cfg.max_observe_rounds:
                case.observe_round += 1
                self._say(now, f"{case.case_id} {'有改善' if v == 'improved' else '数据不足'}，继续观察")
            elif v in ("improved", "inconclusive"):
                case.outcome = "partial"
                self._mark_fixed(case, case.acted_at)
                self._escalate(case, f"自动处置后没有完全恢复（{text}），保留变更，请人工跟进")
            elif load_related and res["score_new"] < 20:
                # 拥塞随话务潮汐变化，下发前后的异常分不可比；负载均衡对拥塞小区只有好处，
                # 只要没有把周边小区带坏就保留，剩下的问题是容量不够，交给人工
                case.outcome = "partial"
                self._mark_fixed(case, case.acted_at)
                self._escalate(case, f"已开启负载均衡但拥塞仍在（{text}），保留变更，需要扩容或分流")
            else:
                self._rollback(case)
                case.outcome = "rolled_back"
                note = f"。{att['text']}" if att is not None else ""
                self._escalate(case, f"自动处置{'无效' if v == 'no_effect' else '后 KPI 变差'}（{text}），已回滚{note}")

    # ------------------------------------------------------------------ 第 6 步：验证归因
    def _writes(self, case: Case) -> list[Action]:
        """本案实际下发成功的写操作。"""
        return [Action(e["kind"], e["cell_id"], e.get("param"), e.get("value"), e.get("target"))
                for e in case.executed if e["ok"] and e["kind"] in WRITE_KINDS]

    def _own_and_others(self, case: Case, window_hours: float, targets: set[str]) -> dict:
        """把验证范围里的异常分成两部分：动作目标小区自己的，和目标之外的小区上还在的、新出的。

        own_ok：动作目标自己恢复了（立案时目标小区上的异常全部消失、没有新的异常，并且全案至少有一项指标恢复）。
        others：{小区: {指标: {current, baseline, z, new}}}，new=False 表示立案时就有、现在还在。
        hits：others 里每个小区当前全部的异常指标（包括立案之前就有的），用来看症状特征。
        """
        env = self.env
        before = self._before(case)
        tab = anomaly.detect(env.pm, env.now, window_hours, cells=sorted(self._assess_cells(case)), all_rows=True)
        rows = {(r.cell_id, r.kpi): r for r in tab.itertuples()}
        recovered = own_still = own_nodata = 0
        own_new = 0.0
        others: dict[str, dict] = {}

        def note(key, r, new):
            others.setdefault(key[0], {})[key[1]] = dict(current=float(r.current), baseline=float(r.baseline),
                                                         z=round(float(r.z), 1), new=new)

        for key in before:
            r = rows.get(key)
            missing = r is None or r.current != r.current
            if key[0] in targets:
                own_nodata += missing
                own_still += (not missing) and bool(r.hit)
            elif not missing and r.hit:
                note(key, r, False)
            recovered += (not missing) and not r.hit
        for key, r in rows.items():
            if r.hit and key not in before and key not in case.pre_existing and r.kpi in SERVICE_KPIS:
                if key[0] in targets:
                    own_new += min(abs(r.z), 30.0)
                else:
                    note(key, r, True)
        hits = {c: {k: dict(current=float(r.current), baseline=float(r.baseline), z=round(float(r.z), 1))
                    for (cc, k), r in rows.items() if cc == c and r.hit} for c in others}
        return dict(own_ok=recovered > 0 and own_still == 0 and own_nodata == 0 and own_new < 10,
                    recovered=recovered, others=others, hits=hits)

    def _attribute(self, case: Case, window_hours: float) -> dict | None:
        """动作目标之外的小区上还在的、新出的异常，是不是这次动作带来的。

        只在动作目标自己的指标已经恢复时才判断；不满足这个前提返回 None，完全按原来的规则处理。
        逐个小区找“与本次动作无关”的依据，三种依据任意一种成立即可：
        1. 小区带着只能是它自己出了问题的症状（flow.own_fault_signature）。
        2. 小区已经在另一个在办事件的处理范围里，那个事件的结论通过 flow.independent_cause。
        3. 把其余的小区放开、就地聚合成事件、另行诊断一次，结论通过 flow.independent_cause。
        所有小区都有依据才算无关（independent=True）：保留变更，第 3 种情况下诊断过的事件直接立案。
        有一个小区没有依据就返回 independent=False，交回原来的规则（通常是回滚）。
        """
        env, now = self.env, self.env.now
        writes = self._writes(case)
        targets = {a.cell_id for a in writes}
        if not writes:
            return None
        split = self._own_and_others(case, window_hours, targets)
        others = split["others"]
        if not split["own_ok"] or not others:
            return None
        pol = self.gate.policy
        judge = lambda d: independent_cause(d, writes, pol.min_confidence,   # noqa: E731
                                            tuple({"adn-agent", *pol.protected_operators}))
        basis: list[dict] = []
        failed: list[str] = []
        linked: list[str] = []
        rest: set[str] = set()
        free: set[str] = set()          # 放回检测的小区
        reused: set[str] = set()        # 用到的、本周期前面的验证已经另行诊断过的事件
        pending = {c: item for item in self._prediagnosed for c in item[0].cell_ids}
        for cell in sorted(others):
            sig = own_fault_signature(split["hits"][cell])
            holder = next((o for o in self.cases if o is not case and o.state in ACTIVE and cell in o.watch), None)
            if sig:
                basis.append(dict(cells=[cell], how="signature", detail=f"{cell} {sig}，对别的小区调整参数造成不了"))
                if holder is None:
                    free.add(cell)
            elif holder is not None:
                ok, why = judge(holder.diagnosis)
                if ok:
                    basis.append(dict(cells=[cell], how="covered", case_id=holder.case_id,
                                      detail=f"{cell} 已经在 {holder.case_id} 的处理范围里：{why}"))
                    if holder.case_id not in linked:
                        linked.append(holder.case_id)
                else:
                    failed.append(f"{cell} 在 {holder.case_id} 的处理范围里，但{why}")
            elif cell in pending:
                # 同一个周期里前一个案的验证刚为这个小区另行诊断过：用同一个结论，不重复诊断
                inc, _, diag, _ = pending[cell]
                ok, why = judge(self._finding_for(inc, diag, cell))
                if ok:
                    basis.append(dict(cells=[cell], how="diagnosis", incident_id=inc.incident_id, detail=f"{cell}：{why}"))
                    reused.add(inc.incident_id)
                else:
                    failed.append(f"{cell}：{why}")
            else:
                rest.add(cell)
                free.add(cell)
        queued: list[tuple] = []
        spent: list[tuple] = []
        if rest and not failed:
            excl = self._excluded(window_hours) - free
            incs = [i for i in build_incidents(env, window_hours, exclude_cells=excl) if set(i.cell_ids) & rest]
            loose = rest - {c for i in incs for c in i.cell_ids}
            if loose:
                failed.append(f"{'、'.join(sorted(loose))} 的异常没有形成可以诊断的事件")
            elif len(incs) > self.flow.max_attribution_incidents:
                failed.append(f"周边的异常分成了 {len(incs)} 个事件，超过一次验证另行诊断的上限")
            else:
                changes = {c.get("change_id"): c for c in env.changes()}
                mine = [changes[e["change_id"]] for e in case.executed if e["ok"] and e.get("change_id") in changes]
                for inc in incs:
                    self._vseq += 1
                    inc.incident_id = f"INC-{pd.Timestamp(now):%m%d%H}-V{self._vseq:02d}"
                    ev = collect_evidence(env, inc, history_fn=self._history if self.flow.reopen_history else None)
                    ev["verification"] = dict(
                        case_id=case.case_id, acted_utc=case.acted_at.isoformat(), cells=sorted(targets),
                        actions=[a.describe() for a in writes],
                        changes=[{k: c.get(k) for k in ("time_utc", "cell_id", "param", "old", "new", "operator")} for c in mine])
                    diag, trace = self.diagnoser.diagnose(env, inc, ev)
                    spent.append((inc, diag, trace))
                    for cell in sorted(rest & set(inc.cell_ids)):
                        ok, why = judge(self._finding_for(inc, diag, cell))
                        if ok:
                            basis.append(dict(cells=[cell], how="diagnosis", incident_id=inc.incident_id, detail=f"{cell}：{why}"))
                        else:
                            failed.append(f"{cell}：{why}")
                    queued.append((inc, ev, diag, trace))
        head = (f"动作目标（{'、'.join(sorted(targets))}）的指标已恢复。目标之外有 {len(others)} 个小区存在异常："
                f"{'、'.join(sorted(others)[:6])}{'等' if len(others) > 6 else ''}。")
        out = dict(time_utc=now.isoformat(), independent=not failed, cells=sorted(others), basis=basis, failed=failed,
                   linked=linked, incidents=[], probation=False, settled=None)
        if failed:
            # 没有成立：另行诊断花掉的用量记在本案上，诊断过程留在案卷里
            for n, (inc, diag, trace) in enumerate(spent, 1):
                case.diagnosis.usage = _add_usage(case.diagnosis.usage, diag.usage)
                case.traces[f"attribution{n}"] = trace
            out["text"] = head + "不能证明与本次动作无关：" + "；".join(dict.fromkeys(failed)) + "。按原来的规则处理"
            return out
        # 靠诊断结论保留的进观察期（靠症状特征的不进）：这些事件立案之后，案的结局决定观察期怎么结束
        out["probation"] = any(b["how"] != "signature" for b in basis)
        out["incidents"] = sorted(reused | {inc.incident_id for inc, *_ in queued})
        self._prediagnosed += queued
        for cell in free:
            self._released.setdefault(cell, case.case_id)
        out["text"] = (head + "判定与本次动作无关：" + "；".join(dict.fromkeys(b["detail"] for b in basis))
                       + "。保留变更，这些小区另案处理"
                       + ("；另案的结论之后被推翻时，把本次动作补回滚" if out["probation"] else ""))
        return out

    def _finding_for(self, inc: Incident, diag: Diagnosis, cell: str) -> Diagnosis:
        """一个事件的诊断里，负责这个小区的是哪一个根因（一个事件可以报多个独立根因）。"""
        findings = diag.findings() if self.flow.multi_cause else [diag]
        if len(findings) == 1:
            return findings[0]
        scopes = self._scopes(inc, findings)
        return findings[next((i for i, sc in enumerate(scopes) if cell in sc), 0)]

    def _check_probation(self, summary: dict):
        """靠诊断结论判定“与本次动作无关”而保留下来的动作：那个结论之后被证明不对，就把动作补回滚。

        推翻的标志只认明确的反馈：另立的案自己的处置无效被回滚了，或者它的工单被专业团队退回、处理完也没有恢复。
        被推翻时，当初那些小区如果已经没有异常，就不必再动；仍然异常才补回滚并转人工。
        另立的案全部正常结束，观察期结束。
        """
        now = self.env.now
        by_id = {c.case_id: c for c in self.cases}
        for case in self.cases:
            att = case.attribution
            if not att or not att.get("independent") or not att.get("probation") or att.get("settled"):
                continue
            linked = []
            for cid in att["linked"]:
                c = by_id[cid]
                while c.merged_into and c.merged_into in by_id:
                    c = by_id[c.merged_into]
                linked.append(c)
            bad = next((c for c in linked if c.outcome == "rolled_back" or c.reviewed), None)
            if bad is None:
                if linked and all(c.state not in ACTIVE and c.state != "new" for c in linked):
                    att["settled"] = "confirmed"
                    case.log(now, "attribution_confirmed", f"另案（{'、'.join(c.case_id for c in linked)}）已经正常结束，观察期结束，变更保留")
                continue
            d = bad.diagnosis
            why = (f"另案 {bad.case_id}（{d.root_cause_type} @ {d.root_cause_cell or '-'}）"
                   + ("的自动处置无效、已回滚" if bad.outcome == "rolled_back" else "的工单被退回，或者处理完之后没有恢复"))
            still = self._still_anomalous(att["cells"])
            if not still:
                att["settled"] = "refuted_but_recovered"
                case.log(now, "attribution_confirmed", f"{why}，但当初那 {len(att['cells'])} 个小区现在已经没有异常，变更保留")
                continue
            att["settled"] = "refuted"
            case.log(now, "attribution_refuted", f"{why}；当初判定与本次动作无关的 {len(att['cells'])} 个小区里还有 {len(still)} 个仍然异常"
                                                 f"（{'、'.join(still[:4])}）。判定的依据不成立，把本次动作补回滚")
            self._rollback(case, only_current=True)
            case.outcome, case.closed_at = "rolled_back", None
            summary.setdefault("deferred_rollbacks", []).append(case.case_id)
            self._escalate(case, f"下发后周边出现的异常当时判定与本次动作无关，现在依据被推翻（{why}），已把本次动作补回滚，请人工复核")

    def _still_anomalous(self, cells: list[str]) -> list[str]:
        """这些小区里，最近一个观察窗口内业务质量指标仍然异常的。"""
        tab = anomaly.detect(self.env.pm, self.env.now, self.cfg.observe_hours, cells=sorted(cells))
        return sorted({r.cell_id for r in tab.itertuples() if r.kpi in SERVICE_KPIS})

    def _rollback(self, case: Case, only_current: bool = False):
        """only_current=True（补回滚）：参数在这之后又被别人改过的，不动它。"""
        env, now = self.env, self.env.now
        for e in reversed(case.executed):
            if not e["ok"] or not e["change_id"] or e["kind"] == "reset_cell":
                continue
            if only_current and not self._still_in_effect(e):
                case.log(now, "rollback_skipped", f"{e['action']}：这个参数之后又被改过，不回滚")
                continue
            r = call_tool(env, "rollback_change", dict(change_id=e["change_id"], dry_run=False))
            case.log(now, "rolled_back" if "error" not in r else "rollback_failed", e["action"] + (f"：{r.get('error')}" if "error" in r else ""))
        self.gate.record_rollback(env)
        self._say(now, f"{case.case_id} 处置无效，已回滚")

    def _still_in_effect(self, e: dict) -> bool:
        """这一次下发的值现在是不是还在生效（之后没有被别的变更覆盖）。"""
        env = self.env
        rec = next((c for c in env.changes() if c.get("change_id") == e["change_id"]), None)
        if rec is None:
            return False
        cfg = env.config(rec["cell_id"])
        if rec["param"] == "neighbor_add":
            return rec["new"] in cfg["neighbors"]
        if rec["param"] == "neighbor_remove":
            return rec["old"] not in cfg["neighbors"]
        return cfg["params"].get(rec["param"]) == rec["new"]

    def _check_tickets(self, summary: dict):
        """已派单的事件：KPI 恢复了就关单；没恢复就看工单系统里处理团队的反馈。

        - 团队退单（不是本专业的问题）：诊断可能有误，转人工复核。
        - 团队反馈已处理完，根因站点恢复了但别处还有异常：一个事件里叠了不止一个问题，
          关掉这张单，把剩下的小区放回检测，下个周期按新的证据重新立案。
        - 团队反馈已处理完，根因站点却没恢复：处理无效，转人工复核。
        """
        env, now, cfg = self.env, self.env.now, self.cfg
        by_id = {t["ticket_id"]: t for t in env.tickets}
        topo = env.topology

        def close(case: Case, fixed_at: pd.Timestamp, text: str):
            for tid in case.tickets:
                if tid in by_id and by_id[tid]["status"] != "closed":
                    by_id[tid].update(status="closed", closed_utc=now.isoformat())
            case.state, case.closed_at = "closed", now
            case.outcome = {"ticketed": "ticket_closed"}.get(case.outcome, case.outcome)
            self._mark_fixed(case, fixed_at)
            case.log(now, "closed", text)
            summary["closed"].append(case.case_id)
            self._say(now, f"{case.case_id} {text}")

        for case in self.cases:
            if case.state != "ticketed":
                continue
            since = max((pd.Timestamp(e["time_utc"]) for e in case.events if e["event"] in ("executed", "escalated")),
                        default=case.opened_at)
            tickets = ", ".join(case.tickets)
            last = by_id.get(case.tickets[-1]) if case.tickets else None
            status = last["status"] if last else "open"
            if status == "returned" and last["ticket_id"] not in case.reviewed:
                case.reviewed.add(last["ticket_id"])
                self._escalate(case, f"工单 {last['ticket_id']} 被 {last['team']} 团队退回（{last.get('feedback', '')}），请人工复核诊断")
                continue
            if status != "work_done":
                # 没有“已处理”的反馈：要看满一整天都正常才认为是自己恢复了。
                # 半夜话务少，短窗口看不出轻微劣化，只看几小时会把还没好的问题关掉，第二天又重新立案。
                need = max(24.0, cfg.observe_hours)
                if now - since >= pd.Timedelta(hours=need) and self._assess(case, need)["verdict"] == "resolved":
                    close(case, now, f"网络已恢复，关闭工单 {tickets}")
                continue
            # 处理团队反馈已处理完：再观察一个窗口（负载类问题白天重、夜里轻，要看满一整天）
            done = pd.Timestamp(last["done_utc"])
            need = 24.0 if category_of(case.diagnosis.root_cause_type) == "traffic" else cfg.observe_hours
            if now - done < pd.Timedelta(hours=need):
                continue
            res = self._assess(case, need)
            if res["verdict"] == "resolved":
                close(case, done, f"网络已恢复，关闭工单 {tickets}")
                continue
            if last["ticket_id"] in case.reviewed:
                continue
            root = case.diagnosis.root_cause_cell
            at_root = set(env.site_cells(topo.loc[root].site_id, topo.loc[root].rat)) if env.has_cell(root) else set()
            residual = [c for c in res["still_cells"] if c not in at_root]
            if at_root and res["recovered"] > 0 and len(residual) == len(res["still_cells"]):
                close(case, done, f"工单 {tickets} 已处理完，根因站点恢复；另有 {len(residual)} 个小区仍然异常，"
                                  f"应该是别的问题，放回检测重新立案")
            elif last["team"] != "optimization":
                case.reviewed.add(last["ticket_id"])
                self._escalate(case, f"工单 {last['ticket_id']} 反馈已处理完，但网络没有恢复"
                                     f"（{res['still']} 项仍异常），请人工复核诊断")
            else:
                case.reviewed.add(last["ticket_id"])
                case.log(now, "still_degraded", f"人工工单 {last['ticket_id']} 反馈已处理完，仍有 {res['still']} 项异常，保持在办")

    def _retry_deferred(self):
        for case in self.cases:
            if case.state == "deferred":
                case.verdicts = self.gate.review(self.env, case.diagnosis, case.plan)
                case.state = "new"
                self._act(case)

    # ------------------------------------------------------------------ 第 5 步：处置记录、迟到的告警
    def _history(self, area: set[str]) -> list[dict]:
        """本区域最近的处置记录，交给诊断 Agent 参考。只用闭环自己的案卷和工单系统里的状态，不含任何真值。"""
        env, now = self.env, self.env.now
        since = now - pd.Timedelta(hours=self.flow.history_hours)
        by_id = {t["ticket_id"]: t for t in env.tickets}
        iso = lambda t: t.isoformat() if t is not None else None  # noqa: E731
        out = []
        for c in self.cases:
            if c.state == "merged" or c.outcome == "already_fixed":
                continue
            if (c.closed_at or now) < since:
                continue
            d = c.diagnosis
            cells = (set(c.incident.cell_ids) if c.scope is None else set(c.scope)) | \
                    ({d.root_cause_cell} if env.has_cell(d.root_cause_cell) else set())
            if not cells & area:
                continue
            tickets = [dict(ticket_id=t, team=by_id[t]["team"], status=by_id[t]["status"], done_utc=by_id[t].get("done_utc"),
                            feedback=by_id[t].get("feedback")) for t in dict.fromkeys(c.tickets) if t in by_id]
            acts = [dict(time_utc=iso(c.acted_at or c.opened_at), text=e["action"], ok=e["ok"])
                    for e in c.executed if e["kind"] in WRITE_KINDS]
            closed = f"{c.closed_at:%m-%d %H:%M} " if c.closed_at is not None else ""
            last_close = next((e["detail"] for e in reversed(c.events) if e["event"] == "closed"), "")
            if c.state == "observing":
                status = "已下发，正在观察效果"
            elif c.state == "resolved":
                status = f"{closed}验证通过，KPI 已恢复"
            elif c.state == "closed":
                status = f"{closed}关闭：{last_close}"
            elif c.state == "no_action":
                status = "当时判为无需处置"
            elif c.outcome == "rolled_back":
                status = "下发后验证无效，已回滚并转人工，仍在处理"
            elif c.outcome == "partial":
                status = "下发后没有完全恢复，变更保留，已转人工，仍在处理"
            elif c.state in ("pending_approval", "deferred"):
                status = "方案等待批准或推迟执行"
            else:
                status = "仍在处理"
            fixed = c.fixed_at if c.state in ("resolved", "closed") else None
            out.append(dict(case_id=c.case_id, opened_utc=iso(c.opened_at),
                            diagnosis=dict(type=d.root_cause_type, name=ROOT_CAUSES.get(d.root_cause_type, (d.root_cause_type,))[0],
                                           cell=d.root_cause_cell, confidence=d.confidence),
                            actions=acts, tickets=tickets, state=c.state, status_text=status, fixed_utc=iso(fixed)))
        return out[-6:]

    def _alarm_signature(self, case: Case) -> set[tuple]:
        """本案所在站点现在能看到的诊断类告警特征：活动的硬件告警 (小区, 类型)，以及传输告警是否已经成串。"""
        env, topo = self.env, self.env.topology
        root = case.diagnosis.root_cause_cell
        cells = set(case.incident.cell_ids) | ({root} if env.has_cell(root) else set())
        sites = {(topo.loc[c].site_id, topo.loc[c].rat) for c in cells}
        since = (env.now - pd.Timedelta(hours=24)).isoformat()
        sig: set[tuple] = set()
        flaps: dict[tuple, int] = {}
        for a in env.alarms():
            key = (topo.loc[a["cell_id"]].site_id, topo.loc[a["cell_id"]].rat)
            if key not in sites:
                continue
            if a["alarm_type"] in HARD_ALARMS and not a.get("cleared_utc"):
                sig.add((a["cell_id"], a["alarm_type"]))
            elif a["alarm_type"] == FLAP_ALARM and a["raised_utc"] >= since:
                flaps[key] = flaps.get(key, 0) + 1
        sig |= {(f"{site}/{rat}", FLAP_ALARM) for (site, rat), n in flaps.items() if n >= 5}
        return sig

    def _refresh_incident(self, case: Case) -> Incident | None:
        """用现在的数据重新生成本案的事件（小区范围不变），重新诊断时用。这些小区已经没有异常时返回 None。"""
        keep = set(case.incident.cell_ids)
        others = set(self.env.cell_ids()) - keep
        for w in dict.fromkeys((case.incident.window_hours, *self.cfg.windows)):
            incs = build_incidents(self.env, w, exclude_cells=others)
            if incs:
                inc = max(incs, key=lambda i: len(i.cells))
                inc.incident_id = case.incident.incident_id + "R"
                return inc
        return None

    def _recheck_alarms(self, summary: dict):
        """已经转给人工、还在排队的事件：之后才看到新的硬件或传输告警（告警迟到、故障升级）时，重新诊断一次。

        新结论和原来不同、并且是一个确定的根因时，按新结论重新出方案、过安全门、处置（通常是改派给对口的专业团队），
        原来的人工单上记一笔。每个事件最多重新诊断 flow.max_rediagnoses 次。
        """
        env, now = self.env, self.env.now
        by_id = {t["ticket_id"]: t for t in env.tickets}
        for case in list(self.cases):
            if case.state != "ticketed" or case.rediagnosed >= self.flow.max_rediagnoses or not case.tickets:
                continue
            last = by_id.get(case.tickets[-1])
            if last is None or last["team"] != HUMAN_TEAM or last["status"] != "open":
                continue
            new = self._alarm_signature(case) - case.seen_alarms
            if not new:
                continue
            case.seen_alarms |= new
            case.rediagnosed += 1
            what = "、".join(sorted(f"{c} {t}" for c, t in new))
            inc = self._refresh_incident(case)
            if inc is None:
                case.log(now, "rechecked", f"立案之后出现了新的告警（{what}），但这些小区现在已经没有异常，不重新诊断")
                continue
            ev = collect_evidence(env, inc, history_fn=self._history if self.flow.reopen_history else None)
            diag, trace = self.diagnoser.diagnose(env, inc, ev)
            old = case.diagnosis
            case.traces["rediagnose"] = trace
            same = (diag.root_cause_type, diag.root_cause_cell) == (old.root_cause_type, old.root_cause_cell)
            if same or diag.root_cause_type in ("unknown", "no_fault"):
                case.log(now, "rechecked", f"立案之后出现了新的告警（{what}），重新诊断的结论是 {diag.root_cause_type} @ "
                                           f"{diag.root_cause_cell or '-'}（置信度 {diag.confidence}），不改变处置，继续等人工")
                self._say(now, f"{case.case_id} 出现新告警后重新诊断，结论不变")
                old.usage = _add_usage(old.usage, diag.usage)
                continue
            diag.others = []            # 重新诊断只更新本案的结论
            diag.usage = _add_usage(old.usage, diag.usage)
            case.previous.append(dict(time_utc=now.isoformat(), type=old.root_cause_type, cell=old.root_cause_cell,
                                      confidence=old.confidence, summary=old.summary))
            case.incident, case.evidence, case.diagnosis = inc, ev, diag
            if env.has_cell(diag.root_cause_cell):
                case.watch.add(diag.root_cause_cell)
            case.log(now, "rediagnosed", f"立案之后出现了新的告警（{what}）。重新诊断：{diag.root_cause_type} @ "
                                         f"{diag.root_cause_cell or '-'}，置信度 {diag.confidence}：{diag.summary}"
                                         f"（原结论 {old.root_cause_type} @ {old.root_cause_cell or '-'}）")
            self._say(now, f"{case.case_id} 出现新告警（{what}），重新诊断为 {diag.root_cause_type} @ {diag.root_cause_cell or '-'}")
            summary.setdefault("rediagnosed", []).append(case.case_id)
            waiting = list(case.tickets)
            case.state = "new"
            if self._already_handled(case):
                continue
            plan, ptrace = self.planner.plan(env, inc, diag, ev)
            if case.plan is not None:
                plan.usage = _add_usage(case.plan.usage, plan.usage)
            case.plan, case.traces["replan"] = plan, ptrace
            case.log(now, "planned", "；".join(a.describe() for a in plan.actions) or "不操作")
            case.verdicts = self.gate.review(env, diag, plan)
            self._act(case)
            if case.state == "no_action":      # 新结论是无需处置：人工单还开着，保持在办
                case.state, case.closed_at = "ticketed", None
            new_tickets = [t for t in case.tickets if t not in waiting]
            for tid in waiting:
                if tid in by_id and by_id[tid]["status"] == "open" and new_tickets:
                    by_id[tid].setdefault("notes", []).append(
                        f"{now:%m-%d %H:%M} 出现新告警后重新诊断为 {diag.root_cause_type}，已另派 {', '.join(new_tickets)}")

    def approve(self, case_id: str) -> bool:
        """人工批准一个等待批准的事件（L3 模式），立即执行其中的写操作。"""
        case = next((c for c in self.cases if c.case_id == case_id and c.state == "pending_approval"), None)
        if case is None:
            return False
        now = self.env.now
        case.log(now, "approved", "人工批准")
        for v in case.verdicts:
            if v.action.kind in WRITE_KINDS and v.decision == "needs_approval":
                self._execute(case, v.action)
        case.state, case.acted_at = "observing", now
        return True

    # ------------------------------------------------------------------ 汇总
    def usage(self) -> dict:
        tot = dict(llm_calls=0, tool_calls=0, prompt_tokens=0, completion_tokens=0, cached_tokens=0, reasoning_tokens=0)
        for c in self.cases:
            for u in (c.diagnosis.usage, c.plan.usage if c.plan else {}):
                for k in tot:
                    tot[k] += (u or {}).get(k, 0)
        return tot

    def report(self) -> dict:
        states: dict[str, int] = {}
        for c in self.cases:
            states[c.state] = states.get(c.state, 0) + 1
        return dict(now_utc=self.env.now.isoformat(), n_cases=len(self.cases), states=states,
                    cases=[c.to_dict() for c in self.cases], cycles=self.cycles, tickets=self.env.tickets,
                    audit=self.gate.audit, llm_usage=self.usage(),
                    **({"flow": self.flow.to_dict()} if self.flow.any() else {}))


def _add_usage(a: dict | None, b: dict | None) -> dict:
    out = dict(a or {})
    for k, v in (b or {}).items():
        if isinstance(v, (int, float)):
            out[k] = out.get(k, 0) + v
    return out
