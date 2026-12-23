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

第 7 步修的还是验证环节（开关 FlowPolicy.onset_check / probation_by_cell / trial_rollback，全部关掉后与第 6 步
逐条一致）：
- 判断无关之前，逐个小区核对异常开始的时间。正好从下发那一刻开始的，别的原因解释不了，直接回滚；下发之前就已经
  是这样的，单凭时间就能排除这次动作。
- 观察期跟到那些小区自己恢复为止。当初的解释站不住了而小区还在异常，才需要再动这次下发。
- 因为周边异常而回滚是一次试验：再看一个观察窗口，周边随着回滚好转，坐实是副作用，留给人工；没有好转，说明不是
  这次动作造成的，把原来的修复重新下发、重新验证。每个案最多一次。同一时刻有几个案都动过、都可能影响同一个小区时，
  一个一个地试。

第 8 步减少误回滚（开关见 flow.FlowPolicy，全部关掉后与第 7 步逐条一致）。以前只要本案的症状没有恢复就回滚；现在把
“下发有没有好处”和“有没有坏处”分开看，各要各的证据：
- 症状没有恢复，但数据上看得见这次下发有好处（merit 模块：该好转的曲线在下发那一刻明显好转；只有日志记录不算），
  也没有小区从下发那一刻变差：保留修复，以“参数已纠正，症状另有原因”（corrected）结案，仍然异常的小区放回检测，
  本周期就重新立案、重新诊断。
- 立案前就异常、本来不算新增的周边小区，如果正好从下发那一刻又变差了，照样算副作用。
- 负载均衡之后，周边的异常也先归因，不再单靠分数决定保留还是回滚。
- 回滚时好转过、分不清是谁的作用而重新下发的，验证通过之后继续跟着看，再变差就撤掉；试验证明与下发无关的回滚不计入熔断。

第 9 步改掉第 8 步的评测在自己身上查出来的三处问题（开关见 flow.FlowPolicy，全部关掉后与第 8 步逐条一致）：
- “同一时刻这个小区自己的参数也被别人改过”不再把本次下发要纠正的那次改动算进去（_touched）。
- 归因不成立、但剩下的异常都很轻微时，不再先保留、跟着看（_attribute）：照第 7 步的做法回滚，由回滚试验来回答。
- 回滚试验：回滚之后看不到周边有好转的，也按与本次下发无关处理，把修复重新下发（_check_trials）。
"""
from __future__ import annotations

import math
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Callable

import pandas as pd

from . import anomaly, merit
from .agent.evidence import collect_evidence
from .agent.incidents import Incident, build_incidents
from .agent.schema import ROOT_CAUSES, Action, Diagnosis, Plan, category_of
from .env import NetworkEnv
from .flow import HUMAN_TEAM, FlowPolicy, beyond_signature, independent_cause, is_idle, own_fault_signature, route
from .onset import (MIN_SHARE, onset_class, onset_text, regained, relief_at, relief_text, relieved, resolvable,
                    rollback_class, rollback_text, shift_at)
from .safety import FLAP_ALARM, HARD_ALARMS, WRITE_KINDS, SafetyGate, Verdict
from .tools import call_tool

ACTIVE = ("observing", "ticketed", "pending_approval", "deferred")
# 业务质量类指标：验证处置有没有把周边小区带坏时只看这些
SERVICE_KPIS = ("rrc_sr", "drop_rate", "ho_sr", "availability", "cqi", "dl_user_thp", "ul_noise")
# 负载均衡把话务分给周边小区，周边的速率随之下降是正常结果；接入、掉线、切换、CQI 变差不是
SPILL_KPIS = frozenset({"dl_user_thp"})
SPILL_LIMIT = 20.0       # 但速率下降的异常分合起来超过这个数，就不再当作正常结果
MILD_SCORE = 10.0        # 新增异常分不到这个数，算轻微（与 _assess 判“恢复”的门槛一致）
WORK_DONE = "已处理"      # 工单系统里，处理团队反馈“处理完了”的说法（退单不是）
# 第 7 步的观察期里，一个小区怎么了结的
_SETTLED = dict(recovered="已恢复", before="下发之前就已经异常", trial="是别的案的副作用", other="异常与本次动作的时间对不上")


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
    outcome: str = ""             # auto_resolved / corrected / rolled_back / partial / ticket_closed / escalated / duplicate ...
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
    # ---- 第 7 步新增
    trial: dict | None = None                            # 因为周边异常而回滚：当作一次试验，看周边是不是随之好转
    own_ok: bool = False                                 # 最近一次验证时，动作目标自己的指标是不是恢复了
    undone: set[str] = field(default_factory=set)        # 已经回滚掉的变更
    suspects: dict[str, dict] = field(default_factory=dict)  # 找不到“与本次动作无关”依据的小区 -> 当时异常的指标
    # ---- 第 9 步新增
    spared: set[str] = field(default_factory=set)        # 本案的下发纠正的那次改动：离下发不到半小时，核对证据时没有当成别人的干扰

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
            **({"spawned_from": self.spawned_from} if self.spawned_from else {}),
            **({"trial": self.trial} if self.trial else {}),
            **({"spared": sorted(self.spared)} if self.spared else {}))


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
        if self.flow.trial_rollback:
            self._check_trials(summary)      # 放在最前面：别的案验证时要用到试验的结论
        self._verify(summary)
        self._check_tickets(summary)
        if self.flow.verify_attribution:
            (self._check_probation_by_cell if self.flow.probation_by_cell else self._check_probation)(summary)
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
            unrelated = origin is None or any(c.case_id == origin and c.attribution and c.attribution["independent"]
                                              and not c.trial for c in self.cases)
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
                             + (f"；{self._origin_text(origin, unrelated)}" if origin else ""))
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

    def _origin_text(self, origin: str, unrelated: bool) -> str:
        """本案的小区是验证 origin 时放回检测的：一句话说明来历。"""
        if any(c.case_id == origin and c.outcome == "corrected" for c in self.cases):
            return f"{origin} 改正了一个真实的参数错误，但这些小区的异常没有随之消失，说明另有原因，重新立案"
        return f"这些异常是验证 {origin} 时在它的动作目标之外发现的，{'判定与那次动作无关，' if unrelated else ''}另行立案"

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

    def _execute(self, case: Case, a: Action, redo: str | None = None):
        """redo：这次是把之前回滚掉的哪一条变更重新下发（第 7 步）。"""
        env, now = self.env, self.env.now
        reason = (f"reapply {redo} " if redo else "") + f"{case.case_id} {case.diagnosis.root_cause_type}"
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
        mine = self._open_human_ticket(case) if case.trial is not None else None
        if mine is not None:           # 第 7 步：回滚那时开的人工单还在，不重复开
            mine.setdefault("notes", []).append(f"{now:%m-%d %H:%M} {why}")
            case.state, case.outcome = "ticketed", case.outcome or "escalated"
            case.log(now, "escalated", f"{why}（补充到已开的人工单 {mine['ticket_id']}）")
            self._say(now, f"{case.case_id} 转人工（补充到 {mine['ticket_id']}）：{why}")
            return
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
            # 第 8 步：立案前就异常、不算新增的周边小区，是不是下发之后又变差了
            hidden = self._hidden_worse(case, hours) if self.flow.on8("check_preexisting") and v != "inconclusive" else {}
            # 重新下发之后再看一次的：就算总体上算恢复，也要看当初分不清的那些小区是不是又变差了
            unsettled = (self.flow.verify_attribution and v != "inconclusive"
                         and (v != "resolved" or bool(self._second_look(case)) or bool(hidden)))
            left = self._after_reset(case, hours) if unsettled and self.flow.trial_rollback else None
            if left is not None:
                case.log(now, "released", left["text"])
                case.log(now, "verify_resolved", f"{text}；复位要解决的问题已经恢复")
                summary["verified"].append(dict(dict(case_id=case.case_id, **res), verdict="resolved", assessed=v))
                case.state, case.outcome, case.closed_at, case.own_ok = "resolved", "auto_resolved", now, True
                self._mark_fixed(case, case.acted_at, skip=set(left["cells"]))
                self._say(now, f"{case.case_id} 验证通过：{left['text']}")
                continue
            # 第 6 步：动作目标自己恢复了、别的小区却有异常时，先分清这些异常是不是本次动作带来的
            att = self._attribute(case, hours, hidden, v) if unsettled else None
            if att is not None and att.get("waiting"):
                case.log(now, "verify_waiting", att["text"])
                self._say(now, f"{case.case_id} {att['text']}")
                continue
            own_ok = case.own_ok = v == "resolved" or (att is not None and att.get("own_ok", True))
            load_related = category_of(case.diagnosis.root_cause_type) == "traffic"
            independent = att is not None and att["independent"]
            # 第 8 步：周边的异常都与本次动作无关，但动作目标自己还没恢复，也证明不了改对了（负载均衡、“部分改善”）：
            # 没有坏处的证据，也没有好处的证据，仍按原来的规则决定
            kept = independent and (own_ok or "proof" in att)
            # 第 7 步：有小区正好从下发那一刻变差，这是副作用的直接证据，不再按“部分改善”保留或者继续观察。
            # 负载均衡例外：把话务分给周边小区是它的本意，周边因此变差多少算过分，仍按原来的分数规则
            # （第 8 步起不再例外：只有速率下降的周边小区在归因时已经按正常结果排除了）
            by_cause = self.flow.on8("keep_by_cause")
            caused = att is not None and not independent and bool(att.get("at_action")) and (by_cause or not load_related)
            # 第 8 步：周边的异常说不清来历、又不算轻微。再观察一轮仍然这样，就回滚一次作为试验，不再含糊地保留
            doubtful = by_cause and att is not None and not independent and self._severity(case.suspects) >= MILD_SCORE
            if kept and own_ok:
                case.log(now, "attributed", att["text"])
                case.log(now, "verify_resolved", f"{text}；动作目标的指标已恢复，目标之外的异常另案处理")
                res = dict(res, verdict="resolved", assessed=v)
            elif kept:
                case.log(now, "corrected", f"{text}；{att['text']}")
                res = dict(res, verdict="corrected", assessed=v)
            else:
                case.log(now, "verify_" + v, text)
                if att is not None:
                    case.log(now, "attributed" if independent else "not_attributed", att["text"])
            if att is not None:
                case.attribution = att
                res = dict(res, attribution=dict(independent=att["independent"], cells=att["cells"]))
            summary["verified"].append(dict(case_id=case.case_id, **res))
            if kept:
                case.state, case.outcome, case.closed_at = "resolved", "auto_resolved" if own_ok else "corrected", now
                self._mark_fixed(case, case.acted_at, skip=set(att["cells"]))
                if own_ok:
                    self._say(now, f"{case.case_id} 验证通过：动作目标已恢复，周边 {len(att['cells'])} 个小区的异常与本次动作无关，"
                                   f"保留变更，另案处理")
                else:
                    for a in self._writes(case):    # 刚改过的小区：放回检测，但只看下发之后的数据
                        self._fixed_at[a.cell_id] = case.acted_at
                    self._say(now, f"{case.case_id} 参数错误已改正并保留；{len(att['cells'])} 个小区的症状另有原因，重新诊断")
                self._withdraw_tickets(case)
                self._watch_again(case)
            elif v == "resolved" and not caused and not doubtful:
                case.state, case.outcome, case.closed_at = "resolved", "auto_resolved", now
                self._mark_fixed(case, case.acted_at)
                self._say(now, f"{case.case_id} 验证通过，KPI 已恢复，闭环完成")
                self._withdraw_tickets(case)
                minor = (self._minor(case, hours) if self.flow.probation_by_cell and self.flow.trial_rollback
                         and res["score_new"] > 0 else None)
                if minor is not None:
                    case.attribution = minor
                    case.log(now, "minor_watch", minor["text"])
                self._watch_again(case)
            elif v in ("improved", "inconclusive") and not caused and case.observe_round + 1 < cfg.max_observe_rounds:
                case.observe_round += 1
                self._say(now, f"{case.case_id} {'有改善' if v == 'improved' else '数据不足'}，继续观察")
            elif v in ("improved", "inconclusive") and not caused and not doubtful:
                case.outcome = "partial"
                self._mark_fixed(case, case.acted_at, skip=set(att["cells"]) if independent else set())
                self._escalate(case, f"自动处置后没有完全恢复（{text}），保留变更，请人工跟进")
                self._watch_mild(case, hours, att)
            elif load_related and ((not caused and not doubtful) if by_cause else res["score_new"] < 20):
                # 拥塞随话务潮汐变化，下发前后的异常分不可比；负载均衡对拥塞小区只有好处，
                # 只要没有把周边小区带坏就保留，剩下的问题是容量不够，交给人工
                case.outcome = "partial"
                self._mark_fixed(case, case.acted_at, skip=set(att["cells"]) if independent else set())
                self._escalate(case, f"已开启负载均衡但拥塞仍在（{text}），保留变更，需要扩容或分流")
                self._watch_mild(case, hours, att)
            else:
                undone = self._rollback(case)
                case.outcome = "rolled_back"
                note = f"。{att['text']}" if att is not None else ""
                if self.flow.trial_rollback and att is not None:
                    note += self._start_trial(case, undone, att["suspects"], att["at_action"], "verify")
                what = {"no_effect": "无效", "improved": "后目标已恢复，但有周边小区随之变差",
                        "resolved": "后目标已恢复，但有周边小区随之变差"}.get(v, "后 KPI 变差")
                if self.flow.on8("keep_proven_fix") and att is not None:
                    what = "后有小区随之变差" if caused else "后周边出现了说不清来历的异常"
                self._escalate(case, f"自动处置{what}（{text}），已回滚{note}")

    # ------------------------------------------------------------------ 第 6 步：验证归因
    def _writes(self, case: Case) -> list[Action]:
        """本案实际下发成功、还没有回滚掉的写操作。"""
        return [Action(e["kind"], e["cell_id"], e.get("param"), e.get("value"), e.get("target"))
                for e in case.executed if e["ok"] and e["kind"] in WRITE_KINDS and e["change_id"] not in case.undone]

    def _undoable(self, case: Case, only_current: bool = False) -> list[dict]:
        """本案的下发里可以回滚的（复位没有可以回滚的内容）。only_current：只算现在仍在生效的。"""
        return [e for e in case.executed if e["ok"] and e["change_id"] and e["kind"] != "reset_cell"
                and e["kind"] in WRITE_KINDS and e["change_id"] not in case.undone
                and (not only_current or self._still_in_effect(e))]

    def _onset(self, cell: str, kpis: dict[str, dict], at: pd.Timestamp) -> dict:
        """第 7 步：这个小区现在的异常相对下发时刻 at 是什么时候开始的（onset.onset_class）。"""
        use = {k: v for k, v in kpis.items() if k in SERVICE_KPIS} or kpis
        test = shift_at(self.env.pm, cell, use, at, self.env.now)
        when = onset_class(test)
        return dict(when=when, text=onset_text(test, when), clear=resolvable(test))

    def _own_and_others(self, case: Case, window_hours: float, targets: set[str]) -> dict:
        """把验证范围里的异常分成两部分：动作目标小区自己的，和目标之外的小区上还在的、新出的。

        own_ok：动作目标自己恢复了（立案时目标小区上的异常全部消失、没有新的异常，并且全案至少有一项指标恢复）。
        others：{小区: {指标: {current, baseline, z, new}}}，new=False 表示立案时就有、现在还在。
        own：动作目标自己还在的、新出的异常，格式同 others（第 8 步用）。
        hits：others、own 里每个小区当前全部的异常指标（包括立案之前就有的），用来看症状特征。
        """
        env = self.env
        before = self._before(case)
        tab = anomaly.detect(env.pm, env.now, window_hours, cells=sorted(self._assess_cells(case)), all_rows=True)
        rows = {(r.cell_id, r.kpi): r for r in tab.itertuples()}
        recovered = own_still = own_nodata = 0
        own_new = 0.0
        others: dict[str, dict] = {}
        own: dict[str, dict] = {}

        def note(key, r, new):
            (own if key[0] in targets else others).setdefault(key[0], {})[key[1]] = dict(
                current=float(r.current), baseline=float(r.baseline), z=round(float(r.z), 1), new=new)

        for key in before:
            r = rows.get(key)
            missing = r is None or r.current != r.current
            if key[0] in targets:
                own_nodata += missing
                own_still += (not missing) and bool(r.hit)
            if not missing and r.hit:
                note(key, r, False)
            recovered += (not missing) and not r.hit
        for key, r in rows.items():
            if r.hit and key not in before and key not in case.pre_existing and r.kpi in SERVICE_KPIS:
                if key[0] in targets:
                    own_new += min(abs(r.z), 30.0)
                note(key, r, True)
        hits = {c: {k: dict(current=float(r.current), baseline=float(r.baseline), z=round(float(r.z), 1))
                    for (cc, k), r in rows.items() if cc == c and r.hit} for c in [*others, *own]}
        own_back = recovered > 0 and own_still == 0 and own_nodata == 0     # 立案时目标小区上的异常都恢复了
        return dict(own_ok=own_back and own_new < 10, own_back=own_back, recovered=recovered, others=others, own=own, hits=hits)

    def _hidden_worse(self, case: Case, window_hours: float) -> dict[str, dict]:
        """第 8 步：立案前就异常的小区里，下发之后又变差的：{小区: 当前全部的异常指标}。

        验证不把立案前就有的异常算作“本次新增”，这是对的，但会漏掉两种情况：
        - 这个小区本来就有点问题，正好从下发那一刻起更差了。
        - 立案时长窗口里的那次异常，到下发时其实已经好了；现在的异常是下发之后才开始的，和当初不是一回事。
        起始时间说不清的一律不算；带着自己出了问题的症状的，只看那个症状解释不了的指标有没有从下发那一刻变差；
        同一时刻别的处置也够得着它的，不能当成本次动作的直接证据，也不算。
        """
        env = self.env
        writes = self._writes(case)
        if not writes or not case.pre_existing or not self._undoable(case):
            return {}
        load = category_of(case.diagnosis.root_cause_type) == "traffic"
        skip = {a.cell_id for a in writes} if load else set()
        before, idle = self._before(case), self.flow.on8("finer_evidence")
        cells: dict[str, dict] = {}
        for r in anomaly.detect(env.pm, env.now, window_hours, cells=sorted(self._assess_cells(case) - skip)).itertuples():
            cells.setdefault(r.cell_id, {})[r.kpi] = dict(current=float(r.current), baseline=float(r.baseline), z=round(float(r.z), 1))
        out = {}
        for cell, hits in cells.items():
            seen = {k for k in hits if k in SERVICE_KPIS}
            if any((cell, k) in before for k in seen) or not any((cell, k) in case.pre_existing for k in seen):
                continue                    # 本案自己负责的异常由验证结论管；全是新出的异常本来就计入新增
            sig = own_fault_signature(hits, idle)
            use = beyond_signature(hits, idle) if sig else hits
            use = self._not_spill(use) if load else use
            when = self._onset(cell, use, case.acted_at)["when"] if use else None
            if (when == "at" and self._moved_together(case, cell, case.acted_at) is None) or (when == "after" and not sig):
                out[cell] = hits
        return out

    @staticmethod
    def _not_spill(kpis: dict[str, dict]) -> dict[str, dict]:
        """负载均衡会让周边的速率从下发那一刻起下降，这是正常结果：核对起始时间时只看别的指标。"""
        return {k: v for k, v in kpis.items() if k in SERVICE_KPIS and k not in SPILL_KPIS}

    @staticmethod
    def _severity(cells: dict[str, dict]) -> float:
        """这些小区上业务质量异常的总分，算法和 _assess 一致。"""
        return sum(min(abs(h["z"]), 30.0) for hits in cells.values() for k, h in hits.items() if k in SERVICE_KPIS)

    def _drop_spill(self, others: dict[str, dict]) -> dict[str, dict]:
        """负载均衡把话务分给了周边，那里的用户速率随之下降是正常结果：只有速率下降的周边小区不用归因。
        但合起来超过 SPILL_LIMIT 就不再当作正常结果。"""
        spill = {c: kp for c, kp in others.items() if set(kp) <= SPILL_KPIS}
        return others if self._severity(spill) >= SPILL_LIMIT else {c: kp for c, kp in others.items() if c not in spill}

    def _proof(self, case: Case) -> dict | None:
        """第 8 步：本案的症状没有恢复时，能不能证明这次下发本身改对了（merit 模块）。能就返回 {how, text}。

        两种情况都要求数据上看得见好处：该好转的那几条曲线正好在下发那一刻明显好转，而且同一时刻没有别的处置够得着它们。
        relief：合起来消掉了一半以上的异常（RELIEF_SHARE）。
        log：每一条下发都是把明显不正常的配置改回正常，其中至少有一条，日志里查得到是谁什么时候改错的；这时消掉三成
             （MIN_SHARE）就算，剩下的症状另有原因。
        只有日志、数据上看不出好转的不算：那条记录也可能是别人有意做的调整，日志本身分不出来。
        """
        env, pol = self.env, self.gate.policy
        by_id = {c.get("change_id"): c for c in env.changes()}
        mine = self._undoable(case)
        recs = [by_id[e["change_id"]] for e in mine if e["change_id"] in by_id]
        if not recs or len(recs) < len(mine):
            return None
        series = merit.relief_series(env, recs, case.acted_at, skip=lambda c: self._moved_together(case, c, case.acted_at) is not None)
        test, own = relief_at(env.pm, series, case.acted_at, env.now), {r["cell_id"] for r in recs}
        logged = [merit.logged_mistake(env, r, pol.protected_operators, pol.restore_lookback_hours) for r in recs]
        if any(logged) and all(w or merit.back_to_normal(env, r) for w, r in zip(logged, recs)) and relieved(test, own, MIN_SHARE):
            return dict(how="log", text="；".join([*dict.fromkeys(w for w in logged if w), relief_text(test)]))
        return dict(how="relief", text=relief_text(test)) if relieved(test, own) else None

    def _after_reset(self, case: Case, window_hours: float) -> dict | None:
        """第 7 步：本次动作只有小区复位，没有可以回滚的内容。

        复位要解决的异常都恢复了，剩下的异常是不是它造成的都不改变处置：按恢复结案，还异常的小区放回检测，另案处理。
        不再走“回滚”（什么也撤不了）、转人工那条路。其余情况返回 None，按原来的规则处理。
        """
        writes = self._writes(case)
        if not writes or self._undoable(case):
            return None
        split = self._own_and_others(case, window_hours, {a.cell_id for a in writes})
        if not split["own_back"]:
            return None
        cells = sorted(split["others"])
        for cell in cells:
            if self._holder(case, cell) is None:
                self._released.setdefault(cell, case.case_id)
        where = (f"另外 {len(cells)} 个小区（{'、'.join(cells[:6])}{'等' if len(cells) > 6 else ''}）还有异常" if cells
                 else "目标小区上另有新的异常")
        return dict(cells=cells, text=f"本次动作只有小区复位，没有可以回滚的内容；它要解决的异常已经恢复。{where}，放回检测，另案处理")

    @staticmethod
    def _second_look(case: Case) -> set[str]:
        """回滚试验分不清是谁的作用、已经重新下发的案：要再看一次的那些小区。"""
        t = case.trial
        return {c for c, e in t["effects"].items() if e["effect"] == "confounded"} if t and t.get("reapplied") else set()

    def _minor(self, case: Case, window_hours: float) -> dict | None:
        """第 7 步：验证通过了，但周边有小区新出现了轻微的异常，还到不了判为“变差”的程度。

        可能是噪声、是别处的小毛病，也可能是本次动作的副作用刚刚开始：过几个小时才出现的，在验证窗口里只占一小段，看着很轻。
        变更照样保留、照样结案，这些小区进观察期（_check_probation_by_cell）：恢复了、或者有了别的解释，就没有事；
        一直不恢复又说不出原因，再拿回滚试一次。带着自己出问题的症状的小区不用跟，检测会照常给它立案。
        """
        load = category_of(case.diagnosis.root_cause_type) == "traffic"
        if case.trial is not None or not self._undoable(case) or (load and not self.flow.on8("keep_by_cause")):
            return None
        split = self._own_and_others(case, window_hours, {a.cell_id for a in self._writes(case)})
        others = self._drop_spill(split["others"]) if load else split["others"]
        cells = [c for c in sorted(others) if not own_fault_signature(split["hits"][c], self.flow.on8("finer_evidence"))]
        if not cells:
            return None
        return dict(time_utc=self.env.now.isoformat(), independent=True, minor=True, cells=cells, failed=[], linked=[], incidents=[],
                    basis=[dict(cells=[c], how="minor", detail=f"{c} 只有轻微的异常") for c in cells],
                    probation=True, settled=None, onsets={}, suspects=[], at_action=[],
                    text=f"周边 {len(cells)} 个小区新出现了轻微的异常（{'、'.join(cells[:6])}），不影响这次验证通过。先跟着看："
                         "一直不恢复又找不到别的原因时，把本次动作回滚一次作为试验")

    def _watch_mild(self, case: Case, window_hours: float, att: dict | None):
        """第 8 步：变更保留、转人工跟进的案（负载均衡、“部分改善”），周边还有说不清来历的轻微异常：同样进观察期。"""
        if not self.flow.on8("keep_by_cause") or att is None or att["independent"]:
            return
        minor = self._minor(case, window_hours)
        if minor is not None:
            case.attribution = minor
            case.log(self.env.now, "minor_watch", minor["text"].replace("不影响这次验证通过", "变更先保留"))

    def _watch_again(self, case: Case):
        """第 8 步：回滚时好转过、分不清是谁的作用而重新下发的案，验证通过之后，那些小区继续跟着看。

        验证只看下发之后的一个观察窗口。副作用要过几个小时才出现、或者忙时才出现的，那时还看不到；以前到这里就结束了，
        会把它一直留下去。再变差一次就是第二次了，直接撤掉，不再试（_check_probation_by_cell）。"""
        again = self._second_look(case) if self.flow.on8("watch_reapplied") else set()
        if not again:
            return
        now, att = self.env.now, case.attribution
        if not att or att["time_utc"] != now.isoformat() or not att["independent"]:
            att = case.attribution = dict(time_utc=now.isoformat(), independent=True, minor=True, cells=[], failed=[], linked=[],
                                          incidents=[], basis=[], probation=True, settled=None, onsets={}, suspects=[], at_action=[], text="")
        known = {c for b in att["basis"] for c in b["cells"]}
        att["basis"] += [dict(cells=[c], how="again", detail=f"{c} 在回滚时好转过") for c in sorted(again - known)]
        att.update(cells=sorted({*att["cells"], *again}), again=sorted(again), probation=True)
        text = f"{'、'.join(sorted(again))} 在回滚时好转过，当时分不清是谁的作用。重新下发之后验证通过，继续跟着看：再变差就撤掉本次动作"
        att["text"] = f"{att['text']}；{text}" if att["text"] else text
        case.log(now, "watch_again", text)

    def _holder(self, case: Case, cell: str) -> Case | None:
        """正在处理这个小区的另一个在办的案。"""
        return next((o for o in self.cases if o is not case and o.state in ACTIVE and cell in o.watch), None)

    def _judge(self, writes: list[Action]) -> Callable[[Diagnosis], tuple[bool, str]]:
        """一个诊断结论能不能说明周边的异常与这些下发无关（flow.independent_cause），门槛和受保护的账号跟着安全门走。"""
        pol = self.gate.policy
        operators = tuple({"adn-agent", *pol.protected_operators})
        return lambda d: independent_cause(d, writes, pol.min_confidence, operators)

    def _attribute(self, case: Case, window_hours: float, hidden: dict[str, dict] | None = None, verdict: str = "") -> dict | None:
        """动作目标之外的小区上还在的、新出的异常，是不是这次动作带来的。

        只在动作目标自己的指标已经恢复时才判断；不满足这个前提返回 None，完全按原来的规则处理。
        逐个小区找“与本次动作无关”的依据，三种依据任意一种成立即可：
        1. 小区带着只能是它自己出了问题的症状（flow.own_fault_signature）。
        2. 小区已经在另一个在办事件的处理范围里，那个事件的结论通过 flow.independent_cause。
        3. 把其余的小区放开、就地聚合成事件、另行诊断一次，结论通过 flow.independent_cause。
        所有小区都有依据才算无关（independent=True）：保留变更，第 3 种情况下诊断过的事件直接立案。
        有一个小区没有依据就返回 independent=False，交回原来的规则（通常是回滚）。

        第 7 步（flow.onset_check）在第 1 种和后两种之间加了时间核对：下发之前就已经是这样的，直接算有依据；
        正好从下发那一刻开始的，直接算没有依据，不再找别的解释，也不再花一次诊断。带着第 1 种症状的小区，
        那个症状解释不了的指标（flow.beyond_signature）同样要核对。
        同一时刻可能有几个案都下发过，都够得着同一个小区。这时一个一个地试（flow.trial_rollback）：别的案为这个小区
        做的回滚试验还没有结论，就先等着（返回 waiting）；试验坐实了是那个案的副作用，就算有依据。

        第 8 步放宽了“动作目标已经恢复”这个前提，返回里的 own_ok=False 表示没有恢复：
        - 能证明这次下发本身改对了（_proof）：照样往下归因，动作目标自己还在的异常也一起看。都与本次动作无关，说明症状
          另有原因，修复保留。
        - 负载均衡，或者整体“部分改善”（verdict 是 _assess 的结论）：动作目标自己不归因，周边的异常照样归因。
        - 剩下说不清来历的异常都很轻微时，和验证通过之后出现轻微异常一样处理：先保留，进观察期（how="minor"）。
          第 9 步拿掉了这一条（flow.strict_leftovers）：归因不成立就交回原来的规则。
        hidden 是立案前就异常、下发之后又变差的周边小区（_hidden_worse），也要归因。
        “正好从下发那一刻变差”是直接证据，但同一时刻这个小区自己的参数也被改过的（例如别的案正好在这时回滚了它），不能
        单凭时间算在本次动作头上：照常找别的解释。
        """
        env, now = self.env, self.env.now
        writes = self._writes(case)
        targets = {a.cell_id for a in writes}
        if not writes:
            return None
        split = self._own_and_others(case, window_hours, targets)
        others, all_hits, proof = split["others"], split["hits"], None
        own_ok = split["own_ok"] or (verdict == "resolved" and self.flow.on8("check_preexisting"))
        by_cause = self.flow.on8("keep_by_cause")
        load = category_of(case.diagnosis.root_cause_type) == "traffic" and by_cause
        if not own_ok and not load:
            proof = self._proof(case) if self.flow.on8("keep_proven_fix") else None
            if proof is not None:
                others = {**others, **split["own"]}
            elif verdict != "improved" or not by_cause:
                return None
        if load:
            others = self._drop_spill(others)
        for cell, hits in (hidden or {}).items():
            others.setdefault(cell, {k: dict(v, new=True) for k, v in hits.items() if k in SERVICE_KPIS})
            all_hits.setdefault(cell, hits)
        if not others:
            return None
        idle = self.flow.on8("finer_evidence")
        judge = self._judge(writes)
        basis: list[dict] = []
        failed: list[str] = []
        linked: list[str] = []
        rest: set[str] = set()
        free: set[str] = set()          # 放回检测的小区
        reused: set[str] = set()        # 用到的、本周期前面的验证已经另行诊断过的事件
        pending = {c: item for item in self._prediagnosed for c in item[0].cell_ids}
        again = self._second_look(case)  # 第 7 步：回滚之后好转、当时分不清是谁的作用的小区
        onsets: dict[str, dict] = {}    # 第 7 步：各小区的异常是什么时候开始的
        waiting: dict[str, str] = {}    # 第 7 步：别的案正在为这个小区做回滚试验
        for cell in sorted(others):
            hits = all_hits[cell]
            mine = cell in targets      # 第 8 步：刚改过的小区自己。改它的参数能带坏它的任何指标，症状特征不能单独作数
            sig = own_fault_signature(hits, idle)
            holder = self._holder(case, cell)
            beyond = hits if mine else beyond_signature(hits, idle)
            timed = (self._not_spill(hits) or hits) if load else hits       # 核对起始时间用的指标
            if self.flow.onset_check and sig and beyond:
                # 它自己确实有问题，但有的指标不是那个问题能带坏的。这些指标正好从下发那一刻变差，就是叠了两件事
                onset = self._onset(cell, beyond, case.acted_at)
                if onset["when"] == "at" and not (idle and self._touched(case, cell, case.acted_at)):
                    onsets[cell] = onset if mine else dict(onset, text=f"{onset['text']}；它自己{sig}，解释不了这一项")
                    sig = None
            tried = self._other_trial(case, cell) if not sig else None
            if tried is not None:
                if tried.trial["result"] is None:
                    waiting[cell] = tried.case_id
                else:
                    basis.append(dict(cells=[cell], how="trial", case_id=tried.case_id,
                                      detail=f"{cell} 的异常是 {tried.case_id} 的副作用，那次下发回滚之后它就好转了"))
                continue
            if self.flow.onset_check and not sig and cell not in onsets:
                onsets[cell] = self._onset(cell, timed, case.acted_at)
            when = onsets.get(cell, {}).get("when")
            touched = self._touched(case, cell, case.acted_at) if idle and when == "at" and not sig else None
            if touched:
                when = "mixed"
                onsets[cell] = dict(onsets[cell], when=when, text=f"{onsets[cell]['text']}，但同一时刻{touched}，分不清是谁的作用")
            if sig:
                why = "也不是从下发那一刻开始的" if mine else "对别的小区调整参数造成不了"
                basis.append(dict(cells=[cell], how="signature", detail=f"{cell} {sig}，{why}"))
                if holder is None:
                    free.add(cell)
            elif cell in again and when != "before":
                failed.append(f"{cell} 回滚之后好转了，重新下发之后又变差（{onsets[cell]['text']}），就是本次动作造成的")
            elif when == "at":
                failed.append(f"{cell} 正好从下发那一刻变差（{onsets[cell]['text']}），别处的故障解释不了")
            elif when == "before":
                basis.append(dict(cells=[cell], how="timing", detail=f"{cell} 在下发之前就已经异常，下发之后没有再变差（{onsets[cell]['text']}）"))
                if holder is None:
                    free.add(cell)
            elif proof is not None and when == "unclear" and not any(k["new"] for k in others[cell].values()):
                # 立案时就有的异常，不可能是后来的下发造成的；要防的是下发让它更差，那会是 at
                basis.append(dict(cells=[cell], how="timing", detail=f"{cell} 立案时就已经异常，下发那一刻没有明显变差"))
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
        if waiting and not failed:
            who = "、".join(sorted(set(waiting.values())))
            done = "动作目标的指标已恢复" if own_ok else "这次下发改的是真实的错误" if proof else "已开启负载均衡" if load else "本案有改善"
            return dict(waiting=waiting, text=f"{done}。{'、'.join(waiting)} 仍有异常，{who} 也可能是原因，"
                                              f"已经先把它回滚了，等那边有了结论再判断本次动作")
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
                mine = [changes[e["change_id"]] for e in case.executed
                        if e["ok"] and e.get("change_id") in changes and e["change_id"] not in case.undone]
                for inc in incs:
                    self._vseq += 1
                    inc.incident_id = f"INC-{pd.Timestamp(now):%m%d%H}-V{self._vseq:02d}"
                    ev = collect_evidence(env, inc, history_fn=self._history if self.flow.reopen_history else None)
                    ev["verification"] = dict(
                        case_id=case.case_id, acted_utc=case.acted_at.isoformat(), cells=sorted(targets),
                        actions=[a.describe() for a in writes],
                        changes=[{k: c.get(k) for k in ("time_utc", "cell_id", "param", "old", "new", "operator")} for c in mine],
                        **({} if own_ok else {"own_ok": False, "proof": proof["text"] if proof else ""}),
                        **({"onsets": {c: onsets[c]["text"] for c in sorted(rest & set(inc.cell_ids))}} if onsets else {}))
                    diag, trace = self.diagnoser.diagnose(env, inc, ev)
                    spent.append((inc, diag, trace))
                    for cell in sorted(rest & set(inc.cell_ids)):
                        ok, why = judge(self._finding_for(inc, diag, cell))
                        if ok:
                            basis.append(dict(cells=[cell], how="diagnosis", incident_id=inc.incident_id, detail=f"{cell}：{why}"))
                        else:
                            failed.append(f"{cell}：{why}")
                    queued.append((inc, ev, diag, trace))
        mild_left: list[str] = []
        if failed and by_cause and (own_ok or proof):
            vague = {c: all_hits[c] for c in set(others) - {c for b in basis for c in b["cells"]}}
            if self._severity(vague) < MILD_SCORE and not any(onsets.get(c, {}).get("when") == "at" or c in again for c in vague):
                if self.flow.on9("strict_leftovers"):
                    # 第 8 步在这里先保留、跟着看。评测里这条子规则用了 5 次，5 次都是真的副作用，每次多留 6 小时：
                    # 第 9 步拿掉了，只记一笔，交回原来的规则
                    mild_left = sorted(vague)
                else:
                    basis += [dict(cells=[c], how="minor", detail=f"{c} 只有轻微的异常，先保留变更、跟着看") for c in sorted(vague)]
                    failed = []
        head = (f"动作目标（{'、'.join(sorted(targets))}）的指标已恢复。目标之外" if own_ok
                else f"本案的症状没有恢复，但这次下发改的是真实的错误：{proof['text']}。还" if proof
                else f"已开启负载均衡，{'、'.join(sorted(targets))} 的拥塞还没有完全消除。目标之外" if load
                else f"动作目标（{'、'.join(sorted(targets))}）有改善，但没有完全恢复。目标之外")
        head += f"有 {len(others)} 个小区存在异常：{'、'.join(sorted(others)[:6])}{'等' if len(others) > 6 else ''}。"
        out = dict(time_utc=now.isoformat(), independent=not failed, cells=sorted(others), basis=basis, failed=failed,
                   linked=linked, incidents=[], probation=False, settled=None)
        if self.flow.onset_check or self.flow.probation_by_cell or self.flow.trial_rollback:      # 第 7 步
            explained = {c for b in basis for c in b["cells"]} | set(waiting)
            suspects = sorted(set(others) - explained) if failed else []
            out.update(onsets=onsets, suspects=suspects,
                       at_action=[c for c in suspects if onsets.get(c, {}).get("when") == "at" or c in again])
            case.suspects = {c: all_hits[c] for c in suspects}
        if not own_ok:                      # 第 8 步
            out.update(own_ok=False, **({"proof": proof} if proof else {}))
        if hidden:
            out["hidden"] = sorted(hidden)
        if mild_left:
            out["mild_leftovers"] = mild_left
        if failed:
            # 没有成立：另行诊断花掉的用量记在本案上，诊断过程留在案卷里
            for n, (inc, diag, trace) in enumerate(spent, 1):
                case.diagnosis.usage = _add_usage(case.diagnosis.usage, diag.usage)
                case.traces[f"attribution{n}"] = trace
            out["text"] = head + "不能证明与本次动作无关：" + "；".join(dict.fromkeys(failed)) + "。按原来的规则处理"
            return out
        # 靠诊断结论保留的进观察期（靠症状特征的不进）：这些事件立案之后，案的结局决定观察期怎么结束。
        # 第 7 步的观察期跟到每个小区自己恢复为止，只有时间或者别的案的试验已经排除了的小区不用跟
        done = ("timing", "trial") if self.flow.probation_by_cell else ("signature", "timing", "trial")
        out["probation"] = any(b["how"] not in done for b in basis)
        out["incidents"] = sorted(reused | {inc.incident_id for inc, *_ in queued})
        self._prediagnosed += queued
        for cell in free:
            self._released.setdefault(cell, case.case_id)
        out["text"] = (head + "判定与本次动作无关：" + "；".join(dict.fromkeys(b["detail"] for b in basis))
                       + ("。修复保留，症状另有原因，放回检测重新诊断" if proof else "。保留变更，这些小区另案处理")
                       + ("" if not out["probation"] else "；观察期跟到这些小区恢复为止" if self.flow.probation_by_cell
                          else "；另案的结论之后被推翻时，把本次动作补回滚"))
        return out

    def _other_trial(self, case: Case, cell: str) -> Case | None:
        """别的案为这个小区做的回滚试验：已经坐实是它的副作用（本案下发之后才回滚的），或者还没有结论。"""
        running = None
        for o in self.cases:
            t = o.trial
            if o is case or not t or cell not in t["cells"]:
                continue
            if t["effects"].get(cell, {}).get("effect") == "recovered" and pd.Timestamp(t["started_utc"]) > case.acted_at:
                return o
            if t["result"] is None:
                running = o
        return running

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
        return sorted(self._anomalies_now(cells))

    def _anomalies_now(self, cells: list[str]) -> dict[str, dict]:
        """这些小区最近一个观察窗口内的业务质量异常：{小区: {指标: {current, baseline, z}}}，没有异常的小区不出现。"""
        out: dict[str, dict] = {}
        for r in anomaly.detect(self.env.pm, self.env.now, self.cfg.observe_hours, cells=sorted(cells)).itertuples():
            if r.kpi in SERVICE_KPIS:
                out.setdefault(r.cell_id, {})[r.kpi] = dict(current=float(r.current), baseline=float(r.baseline), z=round(float(r.z), 1))
        return out

    def _asleep(self, cells: list[str]) -> set[str]:
        """第 8 步：这些小区里，最近一个观察窗口内几乎没有话务、可用率却正常的（flow.is_idle）。"""
        out: dict[str, dict] = {}
        for r in anomaly.detect(self.env.pm, self.env.now, self.cfg.observe_hours, cells=sorted(cells)).itertuples():
            out.setdefault(r.cell_id, {})[r.kpi] = dict(current=float(r.current), baseline=float(r.baseline))
        return {c for c, kp in out.items() if is_idle(kp)}

    def _check_probation_by_cell(self, summary: dict):
        """第 7 步的观察期：判定“与本次动作无关”而保留下来的动作，跟到当初那些小区自己恢复为止。

        逐个小区看，它还在异常的话，现在有没有一个站得住的解释：
        - 不再异常，也没有案在处理它了：这个小区了结。
        - 有在办的案在处理它，那个案的诊断能说明与本次动作无关，也没有被推翻：等着。
        - 刚从别的案里放出来：等一个周期，检测会带着新的数据重新给它立案。
        - 没有站得住的解释（那个案的工单被退回、处置无效、说不出原因，或者根本没有案在处理它）：再核对一次时间。
          下发之前就已经是这样的，照样能排除这次动作；其余的，把这次下发回滚一次作为试验（_start_trial），由回滚有没有
          作用来回答。异常太轻微、试了也看不清的，先不动。没有可以回滚的内容、或者已经试过一次的，只记下结论，
          那个小区自己的案会处理它。

        当初那个另案是什么结局不直接作数：它的工单被退回只说明故障类型判错了，它正常结束也不等于每个小区都好了。

        第 8 步：重新下发过的案，回滚时好转过的那些小区（att["again"]）再变差，就是第二次了，直接撤掉，不再试。
        变更保留、转人工跟进的案（partial）还在办，同样要看。
        """
        now = self.env.now
        idle = self.flow.on8("finer_evidence")
        for case in self.cases:
            att = case.attribution
            if not att or not att.get("independent") or not att.get("probation") or att.get("settled"):
                continue
            if case.state in ACTIVE and not (self.flow.on8("keep_by_cause") and case.state == "ticketed" and case.outcome == "partial"):
                continue
            if att["time_utc"] == now.isoformat():
                continue                    # 本周期刚判定的：那些小区的另案要到本周期的最后才立
            settled, basis = att.setdefault("cell_status", {}), {c: b for b in att["basis"] for c in b["cells"]}
            again = set(att.get("again", []))
            settled.update({c: "before" if b["how"] == "timing" else "trial" for c, b in basis.items()
                            if b["how"] in ("timing", "trial") and c not in again})
            waiting = [c for c in att["cells"] if c not in settled]
            bad_now = self._anomalies_now(waiting) if waiting else {}
            asleep = self._asleep(waiting) if idle and waiting else set()
            doubts: dict[str, str] = {}
            for cell in waiting:
                tried = self._other_trial(case, cell)
                if tried is not None and tried.trial["result"] is None:
                    continue                # 别的案正在为它做回滚试验，一个一个来
                if cell not in bad_now:
                    if self._holder(case, cell) is None:
                        settled[cell] = "recovered"
                    continue
                if own_fault_signature(bad_now[cell]) or cell in asleep:
                    continue                # 带着只能是它自己出了问题的症状，检测会照常给它立案
                why = self._unexplained(case, att, cell)
                if why is None:
                    continue
                onset = self._onset(cell, bad_now[cell], case.acted_at)
                if onset["when"] == "before" or (basis[cell]["how"] == "signature" and onset["when"] != "at"):
                    settled[cell] = "other"
                    case.log(now, "attribution_checked", f"{cell} 仍然异常，{why}。但{onset['text']}，与本次动作无关")
                    continue
                if not onset["clear"]:
                    continue                # 太轻微，回滚了也看不出有没有作用：先不动，继续跟着看
                doubts[cell] = f"{why}；{onset['text']}"
                case.suspects[cell] = bad_now[cell]
                if onset["when"] == "at":
                    att["at_action"] = sorted({*att["at_action"], cell})
            if not doubts:
                if all(c in settled for c in att["cells"]):
                    att["settled"] = "confirmed"
                    case.log(now, "attribution_confirmed", "当初那些小区都有了着落（" + "、".join(
                        f"{c} {_SETTLED[settled[c]]}" for c in att["cells"]) + "），观察期结束，变更保留")
                continue
            why = "；".join(f"{c}：{w}" for c, w in doubts.items())
            second = sorted(again & set(doubts))
            if second and self._undoable(case, only_current=True):
                att["settled"] = "refuted"
                case.log(now, "attribution_refuted", f"{'、'.join(second)} 回滚时好转过，重新下发之后又变差了（{why}）。同样的情形第二次出现，"
                                                     "按本次动作的副作用处理，撤掉，不再试")
                self._rollback(case, only_current=True)
                case.outcome, case.closed_at = "rolled_back", None
                summary.setdefault("deferred_rollbacks", []).append(case.case_id)
                self._escalate(case, f"重新下发之后，{'、'.join(second)} 又变差了，回滚时它们好转过，按本次动作的副作用处理，已撤掉，请人工换一种改法")
                continue
            if case.trial is not None or not self._undoable(case, only_current=True):
                att["settled"] = "untested"
                case.log(now, "attribution_untested", f"当初的判断站不住了（{why}），但本次下发{'已经试过一次' if case.trial else '已经没有可以回滚的内容'}，"
                                                      "不再处置，这些小区由它们自己的案处理")
                continue
            att["settled"] = "refuted"
            case.log(now, "attribution_refuted", f"当初的判断站不住了（{why}）。把本次动作回滚一次，看这些小区是不是随之好转")
            undone = self._rollback(case, only_current=True)
            case.outcome, case.closed_at = "rolled_back", None
            summary.setdefault("deferred_rollbacks", []).append(case.case_id)
            note = (self._start_trial(case, undone, sorted(doubts), [c for c in doubts if c in att["at_action"]], "probation")
                    if self.flow.trial_rollback else "")
            was = "只有轻微的异常、没有回滚" if att.get("minor") else "判定与本次动作无关"
            self._escalate(case, f"下发后周边出现的异常当时{was}，现在这个判断站不住了（{why}），已把本次动作回滚{note}")

    def _unexplained(self, case: Case, att: dict, cell: str) -> str | None:
        """这个还在异常的小区，现在有没有一个站得住的、与本次动作无关的解释。有（或者马上会有）返回 None，没有就返回一句说明。

        处理它的案回滚如果是因为周边、它自己的目标当时是恢复了的（own_ok），不能说明它的诊断错了。
        """
        now = self.env.now
        judge = self._judge(self._writes(case))
        holders = [o for o in self.cases if o is not case and o.state in ACTIVE and cell in o.watch]
        reasons = []
        for o in holders:
            d = o.diagnosis
            who = f"{o.case_id}（{d.root_cause_type} @ {d.root_cause_cell or '-'}）"
            if o.outcome == "rolled_back" and not o.own_ok:
                reasons.append(f"处理它的 {who} 处置无效、已回滚")
            elif o.reviewed:
                reasons.append(f"处理它的 {who} 工单被退回，或者处理完之后没有恢复")
            else:
                ok, why = judge(d)
                if ok:
                    att.get("unheld_since", {}).pop(cell, None)
                    return None
                reasons.append(f"处理它的 {o.case_id} {why}")
        free = att.setdefault("unheld_since", {})
        if reasons:
            free.pop(cell, None)
            return reasons[0]
        # 没有在办的案。刚从别的案里放出来的，本周期的检测会重新给它立案，先等一个周期
        return None if free.setdefault(cell, now.isoformat()) == now.isoformat() else "没有在办的案在处理它"

    # ------------------------------------------------------------------ 第 7 步：把回滚当作一次试验
    def _start_trial(self, case: Case, undone: list[dict], cells: list[str], hold: list[str], source: str) -> str:
        """因为周边异常而回滚之后，再看一个观察窗口：cells 是要看的小区。返回写进人工单的一句说明，没有开始试验时是空的。

        hold 是正好从下发那一刻变差的小区：多半会随着回滚恢复，试验期间不另外立案，免得白派一张单。
        其余的小区照常检测、立案，不耽误处理。每个案最多试一次。
        """
        if case.trial is not None or not undone or not cells:
            return ""
        now = self.env.now
        case.trial = dict(started_utc=now.isoformat(), source=source, cells=list(cells), held=sorted(set(hold) - case.watch),
                          change_ids=[e["change_id"] for e in undone], result=None, effects={}, text="")
        case.watch |= set(hold)
        case.log(now, "trial_started", f"这次回滚当作一次试验，再看 {self.cfg.observe_hours:g} 小时：{'、'.join(cells[:6])} 随着回滚好转，"
                                       "说明是本次动作造成的；没有好转，说明不是，把原来的修复重新下发")
        return (f"。系统会再看 {self.cfg.observe_hours:g} 小时：周边随着回滚好转，就坐实是这次下发的副作用，请换一种改法；"
                "没有好转，系统会把原来的修复重新下发，并在这张单上注明")

    def _check_trials(self, summary: dict):
        """回滚满一个观察窗口之后下结论。判断用的是回滚那一刻前后 15 分钟粒度的变化，不是窗口均值，
        所以那些小区之后被自己的工单修好，不会被误当成回滚的作用。

        - 有小区随着回滚好转：坐实是副作用，不再重新下发。
        - 都没有好转：不是本次动作造成的，重新下发。第 9 步起，看不到好转、排除得了“好了一半以上”、只是还排除不了
          “好了三成以上”的（onset.rollback_class 的 flat）也算在这里：轻微的异常达不到原来的要求，试验没有结论，
          一个验证通过的修复就一直撤着。
        - 有小区好转了，但同一时刻还有别的案也动过它（例如正好在修它自己的故障），分不清是谁的作用：也重新下发，
          是谁的作用再看一次就知道，再变差，验证环节会把它回滚，并且不再试。
        - 数据分辨不出来：留给人工。
        """
        env, now = self.env, self.env.now
        for case in self.cases:
            t = case.trial
            if not t or t["result"] is not None:
                continue
            started = pd.Timestamp(t["started_utc"])
            if now - started < pd.Timedelta(hours=self.cfg.observe_hours):
                continue
            case.watch -= set(t["held"])       # 试验结束，这些小区放回检测
            for cell in t["held"]:
                self._released.setdefault(cell, case.case_id)
            if case.state != "ticketed" or case.outcome != "rolled_back" or any(x["time_utc"] >= t["started_utc"] for x in case.previous):
                self._end_trial(case, "superseded", "试验期间本案已经按新的结论处置，试验作废", summary)
                continue
            for cell in t["cells"]:
                # 当初下发时从“比平时还好”回到平时水平的那一部分，回滚之后会原样好回去，不能算作异常随着回滚好转
                kpis = self._service_only(case.suspects[cell])
                benign = regained(shift_at(env.pm, cell, kpis, case.acted_at, started))
                test = shift_at(env.pm, cell, kpis, started, now, expected=benign)
                effect = rollback_class(test, flat=self.flow.on9("flat_is_unrelated"))
                text = rollback_text(test, effect)
                other = self._moved_together(case, cell, started) if effect == "recovered" else None
                if other:
                    effect, text = "confounded", f"{text}，但 {other} 在同一时刻也做了处置，分不清是谁的作用"
                elif effect == "recovered":        # 检测窗口里还有回滚之前的数据，不要因此给它立案
                    self._fixed_at[cell] = max(self._fixed_at.get(cell, started), started)
                t["effects"][cell] = dict(effect=effect, text=text)
            seen = {e["effect"] for e in t["effects"].values()}
            detail = "；".join(f"{c}：{e['text']}" for c, e in t["effects"].items())
            if "recovered" in seen:
                self._end_trial(case, "confirmed", f"周边随着回滚好转，坐实是本次动作的副作用（{detail}）。修复不再重新下发，请人工换一种改法", summary)
            elif seen == {"unchanged"}:
                self._end_trial(case, "exonerated", f"回滚对周边没有作用，那些异常不是本次动作造成的（{detail}）。把原来的修复重新下发", summary)
                self._reapply(case, summary)
            elif seen <= {"unchanged", "flat"}:
                # 第 9 步：看不到好转，也排除得了“好了一半以上”，只是还排除不了“好了三成以上”。主要原因不在本次动作上
                t["flat"] = sorted(c for c, e in t["effects"].items() if e["effect"] == "flat")
                self._end_trial(case, "exonerated", f"回滚之后看不到周边有好转，那些异常主要不是本次动作造成的（{detail}）。把原来的修复重新下发", summary)
                self._reapply(case, summary)
            elif seen <= {"unchanged", "confounded", "flat"}:
                self._end_trial(case, "confounded", f"没有小区只随着回滚好转（{detail}）。把原来的修复重新下发再看一次：再变差就说明是本次动作造成的", summary)
                self._reapply(case, summary)
            else:
                self._end_trial(case, "unclear", f"看不出回滚对周边有没有作用（{detail}），留给人工判断", summary)

    def _moved_together(self, case: Case, cell: str, when: pd.Timestamp) -> str | None:
        """同一时刻还有哪个案也下发或者回滚过、并且够得着这个小区。试验已经说明对这个小区没有作用的案不算。
        返回案号（第 8 步起，也可能是同一时刻处理完的工单号）。"""
        for o in self.cases:
            if o is case or cell not in o.watch or (o.trial or {}).get("effects", {}).get(cell, {}).get("effect") == "unchanged":
                continue
            if o.acted_at == when or any(e["event"] == "rolled_back" and pd.Timestamp(e["time_utc"]) == when for e in o.events):
                return o.case_id
        if self.flow.on8("finer_evidence"):
            # 现场或人工处理完的工单也会让小区好转。工单系统里的完成时间正好是这一刻的，同样分不清是谁的作用
            for t in self.env.tickets:
                if not (t.get("feedback") or "").startswith(WORK_DONE) or abs(pd.Timestamp(t["done_utc"]) - when) > pd.Timedelta(minutes=15):
                    continue
                if self.env.site_key(t["cell_id"]) == self.env.site_key(cell) or any(
                        t["ticket_id"] in o.tickets and cell in o.watch for o in self.cases):
                    return f"工单 {t['ticket_id']}"
            return self._touched(case, cell, when)
        return None

    def _touched(self, case: Case, cell: str, when: pd.Timestamp) -> str | None:
        """第 8 步：when 那一刻（前后半小时），这个小区自己的参数是不是也被改过，而且不是本案改的：别的案的下发或者回滚，
        日志里别的账号的变更。是就返回一句说明。

        第 9 步：本案的下发正是把它改回去的那一次改动不算（merit.corrects）。误改发生不到半小时就被修掉时，它正好落在这个
        时间窗里，以前被当成“别人同时也在改”，这个小区的曲线就不看了，恰恰丢掉了改对了的证据。它的影响比下发早一两个
        统计周期开始，台阶检验分得开；它和本案的下发是一改一还，好转不可能是它带来的。"""
        mine = {e["change_id"] for e in case.executed}
        fixes: list[dict] = []
        if self.flow.on9("own_correction"):
            by_id = {c.get("change_id"): c for c in self.env.changes()}
            fixes = [by_id[i] for i in mine if i and i in by_id]
        for c in reversed(self.env.changes()):
            if c["cell_id"] == cell and c.get("change_id") not in mine and abs(pd.Timestamp(c["time_utc"]) - when) <= pd.Timedelta(minutes=30):
                if any(merit.corrects(w, c) for w in fixes):
                    case.spared.add(c.get("change_id") or c["time_utc"])
                    continue
                back = (c.get("reason") or "").startswith("rollback ")
                return f"{cell} 自己的 {c['param']} 也被{'回滚' if back else '修改'}（{c.get('old')} 改为 {c.get('new')}）"
        return None

    @staticmethod
    def _service_only(kpis: dict[str, dict]) -> dict[str, dict]:
        return {k: v for k, v in kpis.items() if k in SERVICE_KPIS} or kpis

    def _end_trial(self, case: Case, result: str, text: str, summary: dict):
        now = self.env.now
        case.trial.update(result=result, text=text, ended_utc=now.isoformat())
        if result == "exonerated" and self.flow.on8("forgive_exonerated") and self.gate.forgive_rollback(pd.Timestamp(case.trial["started_utc"])):
            case.trial["forgiven"] = True          # 不计入回滚熔断，免得恰恰拦住接下来的重新下发
        case.log(now, f"trial_{result}", text)
        summary.setdefault("trials", []).append(dict(case_id=case.case_id, result=result))
        self._say(now, f"{case.case_id} 回滚试验：{text}")
        ticket = self._open_human_ticket(case)
        if ticket is not None:
            ticket.setdefault("notes", []).append(f"{now:%m-%d %H:%M} {text}")

    def _reapply(self, case: Case, summary: dict):
        """试验说明周边的异常与本次动作无关：把回滚掉的修复原样重新下发，重新过安全门，重新观察验证。"""
        env, now, t = self.env, self.env.now, case.trial
        again = [e for e in case.executed if e["change_id"] in t["change_ids"]]
        moved = [e["action"] for e in again if not self._still_undone(e)]
        plan = Plan(case.incident.incident_id, [Action(e["kind"], e["cell_id"], e.get("param"), e.get("value"), e.get("target")) for e in again],
                    rationale="回滚试验没有发现这次修复影响周边，原样重新下发", source="reapply")
        verdicts = [] if moved else self.gate.review(env, case.diagnosis, plan)
        stop = next((v for v in verdicts if v.decision != "approve"), None)
        if moved or stop:
            why = (f"{'；'.join(moved)} 在回滚之后又被改过" if moved else f"安全门没有放行（{stop.action.describe()}：{stop.reason}）")
            t["reapplied"] = False
            case.log(now, "reapply_blocked", f"没有重新下发：{why}，留给人工")
            ticket = self._open_human_ticket(case)
            if ticket is not None:
                ticket.setdefault("notes", []).append(f"{now:%m-%d %H:%M} 没有自动重新下发：{why}。建议人工恢复原来的修复")
            self._say(now, f"{case.case_id} 没有重新下发：{why}")
            return
        first = len(case.executed)
        for e, a in zip(again, plan.actions):
            self._execute(case, a, redo=e["change_id"])
        new = case.executed[first:]
        if not all(e["ok"] for e in new):
            self._rollback(case)            # 只下发成功了一部分：撤掉，保持回滚之后的状态，仍由人工处理
            t["reapplied"] = False
            case.log(now, "reapply_blocked", "重新下发没有全部成功，已撤掉，留给人工")
            return
        t["reapplied"] = True
        case.state, case.outcome, case.acted_at, case.observe_round = "observing", "", now, 0
        if self.flow.verify_snapshot:
            # 分不清是谁的作用的那些小区，现在已经好转了：检测窗口里看到的是回滚之前的异常，不能算“本来就有的”，
            # 否则它们在重新下发之后又变差时，验证会视而不见
            again = self._second_look(case)
            case.pre_existing = {k for k in self._snapshot(case) if k[0] not in again}
        case.log(now, "reapplied", "；".join(e["action"] for e in new))
        summary.setdefault("reapplied", []).append(case.case_id)
        self._say(now, f"{case.case_id} 重新下发：" + "；".join(e["action"] for e in new))

    def _still_undone(self, e: dict) -> bool:
        """回滚掉的这一条，现在是不是还停在回滚之后的样子（没有被人改过）。"""
        env = self.env
        rec = next((c for c in env.changes() if c.get("change_id") == e["change_id"]), None)
        if rec is None:
            return False
        cfg = env.config(rec["cell_id"])
        if rec["param"] == "neighbor_add":
            return rec["new"] not in cfg["neighbors"]
        if rec["param"] == "neighbor_remove":
            return rec["old"] in cfg["neighbors"]
        return cfg["params"].get(rec["param"]) == rec["old"]

    def _open_human_ticket(self, case: Case) -> dict | None:
        return next((t for t in reversed(self.env.tickets) if t["ticket_id"] in case.tickets
                     and t["team"] == HUMAN_TEAM and t["status"] == "open"), None)

    def _withdraw_tickets(self, case: Case):
        """重新下发之后验证通过：回滚时开的人工单不再需要，撤回。别的案也在用这张单时只记一笔，不关。"""
        ticket = self._open_human_ticket(case) if case.trial is not None else None
        if ticket is None:
            return
        now = self.env.now
        shared = [o.case_id for o in self.cases if o is not case and o.state in ACTIVE and ticket["ticket_id"] in o.tickets]
        ticket.setdefault("notes", []).append(f"{now:%m-%d %H:%M} {case.case_id} 原来的修复已重新下发并验证通过，"
                                              + (f"这张单只剩 {'、'.join(shared)} 需要处理" if shared else "撤回这张单"))
        if not shared:
            ticket.update(status="closed", closed_utc=now.isoformat(), withdrawn=True)
            case.log(now, "ticket_withdrawn", f"原来的修复已重新下发并验证通过，撤回人工单 {ticket['ticket_id']}")

    def _rollback(self, case: Case, only_current: bool = False) -> list[dict]:
        """only_current=True（补回滚）：参数在这之后又被别人改过的，不动它。返回实际回滚掉的下发。"""
        env, now = self.env, self.env.now
        undone = []
        for e in reversed(case.executed):
            if not e["ok"] or not e["change_id"] or e["kind"] == "reset_cell" or e["change_id"] in case.undone:
                continue
            if only_current and not self._still_in_effect(e):
                case.log(now, "rollback_skipped", f"{e['action']}：这个参数之后又被改过，不回滚")
                continue
            r = call_tool(env, "rollback_change", dict(change_id=e["change_id"], dry_run=False))
            case.log(now, "rolled_back" if "error" not in r else "rollback_failed", e["action"] + (f"：{r.get('error')}" if "error" in r else ""))
            if "error" not in r:
                undone.append(e)
                if self.flow.trial_rollback:        # 记下来，之后再验证、再回滚时不会把同一条又算一遍
                    case.undone.add(e["change_id"])
        self.gate.record_rollback(env)
        self._say(now, f"{case.case_id} 处置无效，已回滚")
        return undone[::-1]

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
            writes = [e for e in c.executed if e["kind"] in WRITE_KINDS]
            if c.trial and c.trial.get("reapplied"):       # 重新下发过：只列现在这一次，时间也是这一次的
                writes = writes[-len(c.trial["change_ids"]):]
            acts = [dict(time_utc=iso(c.acted_at or c.opened_at), text=e["action"], ok=e["ok"]) for e in writes]
            closed = f"{c.closed_at:%m-%d %H:%M} " if c.closed_at is not None else ""
            last_close = next((e["detail"] for e in reversed(c.events) if e["event"] == "closed"), "")
            if c.state == "observing" and c.trial:
                status = "下发后因为周边有小区变差回滚过一次，回滚没有让它们好转，已重新下发，正在观察效果"
            elif c.state == "observing":
                status = "已下发，正在观察效果"
            elif c.outcome == "corrected":
                status = f"{closed}参数错误已改正并保留，但本案的症状没有随之消失，另有原因"
            elif c.state == "resolved":
                status = f"{closed}验证通过，KPI 已恢复"
            elif c.state == "closed":
                status = f"{closed}关闭：{last_close}"
            elif c.state == "no_action":
                status = "当时判为无需处置"
            elif c.outcome == "rolled_back" and c.trial and c.trial["result"] is None:
                status = "下发后周边有小区变差，已回滚，正在看它们是不是随着回滚好转"
            elif c.outcome == "rolled_back" and c.attribution and set(c.attribution.get("again", [])) and c.attribution.get("settled") == "refuted":
                status = "下发两次，周边同一个小区两次变差，按那次下发的副作用处理，已回滚并转人工，仍在处理"
            elif c.outcome == "rolled_back" and c.trial and c.trial["result"] == "confirmed":
                status = "下发后周边有小区变差，回滚之后它们随之好转，是那次下发的副作用，已转人工，仍在处理"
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
