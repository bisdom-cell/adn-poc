"""L4 闭环编排：检测 → 聚合成事件 → 诊断 → 决策 → 安全门 → 下发 → 观察验证 → 关闭或回滚。

每个周期做四件事：
1. 验证：上一轮下发的动作观察期到了，看 KPI 是否恢复。恢复则关闭；没效果或变差则回滚并转人工。
2. 关单：已派单的事件，现场处理后 KPI 恢复了就关闭工单。
3. 检测：用长短两个窗口检测劣化（长窗口稳，短窗口快），聚合成事件。正在处理中的小区不重复立案。
4. 处置：逐个事件诊断、出方案、过安全门、执行。

诊断和决策可以换成规则/模板或模型的任意组合，编排逻辑和安全门不变。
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
from .agent.schema import Action, Diagnosis, Plan, category_of
from .env import NetworkEnv
from .safety import WRITE_KINDS, SafetyGate, Verdict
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

    def log(self, now: pd.Timestamp, event: str, detail: str = ""):
        self.events.append(dict(time_utc=now.isoformat(), event=event, detail=detail))

    def to_dict(self) -> dict:
        iso = lambda t: t.isoformat() if t is not None else None  # noqa: E731
        return dict(
            case_id=self.case_id, incident=self.incident.to_dict(), diagnosis=self.diagnosis.to_dict(),
            plan=self.plan.to_dict() if self.plan else None, verdicts=[v.to_dict() for v in self.verdicts],
            state=self.state, outcome=self.outcome, opened_at=iso(self.opened_at), acted_at=iso(self.acted_at),
            closed_at=iso(self.closed_at), executed=self.executed, tickets=self.tickets, merged_into=self.merged_into,
            events=self.events)


class ClosedLoop:
    def __init__(self, env: NetworkEnv, diagnoser, planner, gate: SafetyGate | None = None,
                 config: LoopConfig | None = None, log: Callable[[str], None] | None = None):
        self.env, self.diagnoser, self.planner = env, diagnoser, planner
        self.gate = gate or SafetyGate()
        self.cfg = config or LoopConfig()
        self.cases: list[Case] = []
        self.cycles: list[dict] = []
        self._fixed_at: dict[str, pd.Timestamp] = {}     # 小区 -> 最近一次修复时间
        self._quiet_until: dict[str, pd.Timestamp] = {}  # 小区 -> 在此之前不立案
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
        self._retry_deferred()
        growth: set[str] = set()
        incidents = self._detect(growth)
        summary["n_degraded_incidents"] = len(incidents)
        summary["traffic_growth_cells"] = sorted(growth)
        if incidents:
            self._handle(incidents, summary)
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
            ev = collect_evidence(env, inc)
            diag, trace = self.diagnoser.diagnose(env, inc, ev)
            return inc, ev, diag, trace

        if self.cfg.workers > 1 and len(incidents) > 1 and getattr(self.diagnoser, "name", "") != "rules":
            with ThreadPoolExecutor(self.cfg.workers) as ex:
                results = list(ex.map(diagnose, incidents))
        else:
            results = [diagnose(i) for i in incidents]

        for inc, ev, diag, trace in results:
            case = Case(f"C{len(self.cases) + 1:03d}", inc, ev, diag, opened_at=now,
                        watch=set(inc.cell_ids) | ({diag.root_cause_cell} if env.has_cell(diag.root_cause_cell) else set()))
            case.traces["diagnose"] = trace
            self.cases.append(case)
            summary["opened"].append(case.case_id)
            case.log(now, "detected", f"{inc.rat}，{len(inc.cells)} 个小区劣化，窗口 {inc.window_hours:g} 小时，最严重 {inc.cell_ids[0]}")
            case.log(now, "diagnosed", f"{diag.root_cause_type} @ {diag.root_cause_cell or '-'}，置信度 {diag.confidence}：{diag.summary}")
            self._say(now, f"{case.case_id} {inc.incident_id}：{len(inc.cells)} 个 {inc.rat} 小区劣化 → 诊断 "
                           f"{diag.root_cause_type} @ {diag.root_cause_cell or '-'}（置信度 {diag.confidence}）")
            if self._already_handled(case):
                continue
            plan, ptrace = self.planner.plan(env, inc, diag, ev)
            case.plan, case.traces["plan"] = plan, ptrace
            case.log(now, "planned", "；".join(a.describe() for a in plan.actions) or "不操作")
            case.verdicts = self.gate.review(env, diag, plan)
            self._act(case)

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
                                  detail=r.get("error", "")))
        case.log(now, "executed" if ok else "execute_failed", a.describe() + (f"：{r['error']}" if not ok else ""))

    def _escalate(self, case: Case, why: str):
        """转人工：派单给优化团队，事件保持在办直到网络恢复。"""
        env, now = self.env, self.env.now
        cell = case.diagnosis.root_cause_cell if env.has_cell(case.diagnosis.root_cause_cell) else case.incident.cell_ids[0]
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
        before = {(c, k): min(abs(v["z"]), 30.0) for c, kp in case.incident.anomalies.items() for k, v in kp.items()
                  if not (k == "users" and v["current"] > v["baseline"])}
        root = case.diagnosis.root_cause_cell
        watch = set(case.incident.cell_ids)
        if env.has_cell(root):
            watch |= {root} | {r["cell_id"] for r in env.nearby_cells(root, 6)}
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
        score_new = sum(min(abs(r.z), 30.0) for key, r in rows.items()
                        if r.hit and key not in before and r.kpi in SERVICE_KPIS)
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

    def _mark_fixed(self, case: Case, when: pd.Timestamp):
        for c in case.watch:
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
            case.log(now, "verify_" + v, text)
            summary["verified"].append(dict(case_id=case.case_id, **res))
            load_related = category_of(case.diagnosis.root_cause_type) == "traffic"
            if v == "resolved":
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
                self._escalate(case, f"自动处置{'无效' if v == 'no_effect' else '后 KPI 变差'}（{text}），已回滚")

    def _rollback(self, case: Case):
        env, now = self.env, self.env.now
        for e in reversed(case.executed):
            if not e["ok"] or not e["change_id"] or e["kind"] == "reset_cell":
                continue
            r = call_tool(env, "rollback_change", dict(change_id=e["change_id"], dry_run=False))
            case.log(now, "rolled_back" if "error" not in r else "rollback_failed", e["action"] + (f"：{r.get('error')}" if "error" in r else ""))
        self.gate.record_rollback(env)
        self._say(now, f"{case.case_id} 处置无效，已回滚")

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
                    audit=self.gate.audit, llm_usage=self.usage())
