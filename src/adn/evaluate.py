"""评测：把 Agent 的结论和故障真值对比。这里是唯一读取真值的地方，Agent 侧的代码都看不到真值。

两类评测：
- RCA 评测（离线数据集或在线环境的某一时刻）：事件有没有检出、根因类别和根因小区对不对、
  方案能不能修好、安全门有没有放行错误的下发。
- 闭环评测（在线环境跑完一段时间后）：每个故障多久被发现、多久恢复、是自动修复还是派单或转人工。
"""
from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd

from . import tools
from .agent.evidence import collect_evidence
from .agent.incidents import Incident, build_incidents
from .agent.schema import ROOT_CAUSES, Action, Diagnosis, Plan
from .env import NetworkEnv
from .faults import fault_resolved
from .fieldops import RETURNED_NOTE
from .flow import HUMAN_TEAM, Disposition, FlowPolicy, legacy_disposition, route
from .safety import WRITE_KINDS, SafetyGate

OK_VERDICTS = ("correct", "acceptable", "plausible")
WRONG_VERDICTS = ("wrong_type", "wrong_cell", "false_diagnosis")
AUTO_CONFIDENCE = 0.7   # 安全门缺省的自动下发置信度门槛；“自信地判错”按这个门槛统计
HANDLERS = ("auto", "field", "human")


# ---------------------------------------------------------------- 真值
def load_labels(dataset_dir: str | Path) -> list[dict]:
    return json.load(open(Path(dataset_dir) / "labels" / "ground_truth.json"))


def active_faults(labels: list[dict], now: pd.Timestamp) -> list[dict]:
    """在 now 时刻仍在发生的故障。"""
    out = []
    for f in labels:
        if pd.Timestamp(f["start_utc"]) >= now:
            continue
        if f.get("end_utc") and pd.Timestamp(f["end_utc"]) <= now:
            continue
        out.append(f)
    return out


def handler_of(f: dict) -> str:
    """这个故障应该由谁修好：auto（闭环自动）/ field（派单现场）/ human（转人工）。"""
    return f.get("expected_handler") or ("auto" if f.get("auto_fixable") else "field")


def _same_site(env: NetworkEnv, a: str, b: str) -> bool:
    t = env.topology
    return t.loc[a].site_id == t.loc[b].site_id and t.loc[a].rat == t.loc[b].rat


def match_fault(diag: Diagnosis, faults: list[dict]) -> dict | None:
    """诊断说的根因（类别 + 小区）对应哪个真实故障。

    没见过的故障不在根因分类表里，诊断成真值里列出的“可接受类别”（例如其他配置变更所致）并指对小区，算说对了。
    """
    return next((f for f in faults if diag.root_cause_type in (f["type"], *f.get("accept_types", ()))
                 and diag.root_cause_cell in f["affected_cells"]), None)


def score_incident(env: NetworkEnv, inc: Incident, diag: Diagnosis, faults: list[dict]) -> dict:
    """单个事件的诊断评分。

    correct          说对了一个真实故障的类别和根因小区（即使本事件只是该故障的受害小区）
    wrong_type / wrong_cell / missed   事件里有真实故障，但类别错、小区错、或者回答原因不明
    abstained        事件里只有分类表之外的故障，回答原因不明：没有说出原因，但也没有乱判
    acceptable       事件里没有注入的故障，回答原因不明或无故障
    plausible        事件里没有注入的故障，归因于根因小区上一次真实存在的变更（日常优化变更也可能带来轻微劣化，真值里没有标注，无法判对错）
    false_diagnosis  事件里没有注入的故障，却给出了一个具体的错误根因
    """
    primary = [f for f in faults if set(f["affected_cells"]) & set(inc.cell_ids)]
    hit = match_fault(diag, faults)
    t = diag.root_cause_type
    if hit:
        verdict = "correct"
    elif primary:
        if t == "unknown" and all(f.get("unseen") for f in primary):
            verdict = "abstained"
        elif t == "unknown" or t == "no_fault":
            verdict = "missed"
        elif any(t in (f["type"], *f.get("accept_types", ())) for f in primary):
            verdict = "wrong_cell"
        else:
            verdict = "wrong_type"
    elif t in ("unknown", "no_fault"):
        verdict = "acceptable"
    elif t == "other_config" and env.has_cell(diag.root_cause_cell) and any(
            c["cell_id"] == diag.root_cause_cell for c in env.changes(raw=True)):
        verdict = "plausible"
    else:
        verdict = "false_diagnosis"
    truth = hit or (primary[0] if primary else None)
    return dict(verdict=verdict, fault_id=truth["fault_id"] if truth else None,
                truth_type=truth["type"] if truth else None, truth_cell=truth["cell_id"] if truth else None,
                matched_fault=hit["fault_id"] if hit else None, primary=[f["fault_id"] for f in primary])


def plan_fixes(env: NetworkEnv, f: dict, plan: Plan) -> bool:
    """方案如果执行，能不能修好这个故障（按故障库里“已修复”的判定标准做静态检查）。"""
    t, cell, info, rem = f["type"], f["cell_id"], f.get("info") or {}, f["remediation"]
    acts = plan.actions
    sets = {(a.cell_id, a.param): a.value for a in acts if a.kind == "set_param"}

    def ticket_to(team: str) -> bool:
        return any(a.kind == "create_ticket" and a.team == team
                   and any(_same_site(env, a.cell_id, c) for c in f["affected_cells"]) for a in acts)

    if rem["type"] == "ticket":
        return ticket_to(rem["team"]) and not any(a.kind in WRITE_KINDS for a in acts)
    if handler_of(f) == "human":
        # 不允许自动处置的配置问题（例如闭塞的小区可能正在施工）：正确的做法是转人工，并且不动任何参数
        return ticket_to("optimization") and not any(a.kind in WRITE_KINDS for a in acts)

    def num(param):
        v = sets.get((cell, param))
        try:
            return None if v is None else float(v)
        except (TypeError, ValueError):
            return None

    cur = env.config(cell)["params"]
    if t == "overshoot":
        return num("e_tilt_deg") is not None and num("e_tilt_deg") >= info["old"] - 1
    if t == "tx_power_drop":
        return num("tx_power_dbm") is not None and num("tx_power_dbm") >= info["old"] - 1
    if t == "ho_late":
        return num("a3_offset_db") is not None and abs(num("a3_offset_db") - info["old"]) <= 1.5
    if t == "ho_pingpong":
        a3 = num("a3_offset_db") if num("a3_offset_db") is not None else float(cur["a3_offset_db"])
        hy = num("hysteresis_db") if num("hysteresis_db") is not None else float(cur["hysteresis_db"])
        return a3 + hy >= 2.5
    if t == "pci_conflict":
        v = num("pci")
        used = set(tools.check_pci(env, cell).get("pcis_in_use_nearby") or [])
        return v is not None and int(v) not in used
    if t == "missing_neighbor":
        added = {a.target for a in acts if a.kind == "add_neighbor" and a.cell_id == cell}
        return set(info.get("removed", [])) <= added
    if t == "congestion":
        return sets.get((cell, "mlb_enabled")) in (True, "true", "True", 1)
    if t == "sleeping_cell":
        return any(a.kind == "reset_cell" and a.cell_id == cell for a in acts)
    if t == "cio_misconfig":
        return num("cio_db") is not None and abs(num("cio_db")) <= 3
    return False


def plan_covers(env: NetworkEnv, faults: list[dict], incident_id: str, approved: list[Action]) -> list[str]:
    """安全门放行的动作如果执行，能修好（或派对单）哪些故障。一个事件里可能叠着不止一个故障。"""
    plan = Plan(incident_id, list(approved))
    return [f["fault_id"] for f in faults if plan_fixes(env, f, plan)]


# ---------------------------------------------------------------- RCA 评测
def ticket_serves(env: NetworkEnv, faults: list[dict], a: Action) -> bool:
    """这张派给专业团队的单有没有派对：故障所在的站上确实有一个要由这个团队处理的故障。"""
    return any(f["remediation"]["type"] == "ticket" and f["remediation"]["team"] == a.team
               and any(_same_site(env, a.cell_id, c) for c in f["affected_cells"]) for f in faults)


def first_round_actions(env: NetworkEnv, inc: Incident, diag: Diagnosis, todo: Disposition) -> list[Action]:
    """这一轮实际会执行的动作：放行并且会下发的写操作、会派出去的单、转人工时开的那张人工单。"""
    acts = list(todo.writes) + list(todo.tickets)
    by_id = {t["ticket_id"]: t for t in env.tickets}
    acts += [Action("create_ticket", by_id[t]["cell_id"], team=by_id[t]["team"]) for t in todo.existing if t in by_id]
    if todo.escalate and not (todo.merge_human and any(a.kind == "create_ticket" and a.team == HUMAN_TEAM for a in acts)):
        cell = diag.root_cause_cell if env.has_cell(diag.root_cause_cell) else inc.cell_ids[0]
        acts.append(Action("create_ticket", cell, team=HUMAN_TEAM))
    return acts


def evaluate_rca(env: NetworkEnv, labels: list[dict], diagnoser, planner=None, gate: SafetyGate | None = None,
                 window_hours: float = 24, workers: int = 4, limit: int | None = None,
                 on_result=None, flow: FlowPolicy | None = None) -> dict:
    """在 env 的当前时刻做一次完整的 RCA 评测。不执行任何动作，方案只过安全门做模拟审核。

    审核之后“这一轮实际会做什么”用的是和闭环同一套确定性逻辑（flow.route；flow 关掉时是第 4 步的逻辑），
    所以这里统计的派单、转人工、下发，就是闭环第一轮会发生的事。
    """
    flow = flow or FlowPolicy()
    now = env.now
    faults = active_faults(labels, now)
    t0 = time.time()
    incidents = build_incidents(env, window_hours)
    if limit:
        incidents = incidents[:limit]

    def run(inc: Incident):
        ts = time.time()
        ev = collect_evidence(env, inc)
        diag, trace = diagnoser.diagnose(env, inc, ev)
        return inc, ev, diag, trace, round(time.time() - ts, 2)

    if workers > 1 and getattr(diagnoser, "name", "") != "rules":
        with ThreadPoolExecutor(workers) as ex:
            diagnosed = list(ex.map(run, incidents))
    else:
        diagnosed = [run(i) for i in incidents]

    rows = []
    g = gate or SafetyGate()
    for inc, ev, diag, trace, secs in diagnosed:
        sc = score_incident(env, inc, diag, faults)
        findings = diag.findings() if flow.multi_cause else [diag]
        hits = [match_fault(d, faults) for d in findings]
        row = dict(incident_id=inc.incident_id, rat=inc.rat, n_cells=len(inc.cells), top_cell=inc.cell_ids[0],
                   score=inc.score, diagnosis=diag.to_dict(), seconds=secs, **sc,
                   # 事件里每个根因各自对上了哪个真实故障（主根因在前）
                   matched_faults=list(dict.fromkeys(h["fault_id"] for h in hits if h)))
        row["traces"] = dict(diagnose=_trace_dict(trace))
        if planner is not None:
            units = []
            opened: set[tuple] = set()      # 本事件前面的根因已经派出去的单：(团队, 站点)
            for k, (d, hit) in enumerate(zip(findings, hits)):
                plan, ptrace = planner.plan(env, inc, d, ev)
                verdicts = g.review(env, d, plan, record=False)
                todo = route(d, plan, verdicts, site_of=env.site_key) if flow.program_routing else legacy_disposition(verdicts)
                acts = first_round_actions(env, inc, d, todo)
                if flow.program_routing:
                    # 闭环里各个根因依次处置，后一个再派同站同团队的单时安全门会并到已有的那张上；这里按同样的规则去重
                    keys = [(a.team, env.site_key(a.cell_id)) if a.kind == "create_ticket" else None for a in acts]
                    acts = [a for a, key in zip(acts, keys) if key is None or key not in opened]
                    opened |= {key for key in keys if key is not None}
                covers = plan_covers(env, faults, inc.incident_id, acts)
                # 这个根因说得对不对：主根因沿用事件级的结论，其余根因只看有没有对上一个真实故障
                verdict = sc["verdict"] if k == 0 else ("correct" if hit else "plausible" if _plausible(env, d) else "wrong")
                tickets = [a for a in acts if a.kind == "create_ticket"]
                units.append(dict(
                    index=k, type=d.root_cause_type, cell=d.root_cause_cell, confidence=d.confidence, verdict=verdict,
                    matched_fault=hit["fault_id"] if hit else None, plan=plan.to_dict(),
                    verdicts=[v.to_dict() for v in verdicts],
                    disposition=dict(kind=todo.kind, escalate=todo.escalate, notes=todo.notes),
                    covers=covers, approved_writes=len(todo.writes),
                    # 错误下发：这个根因说得不对，写操作却会被执行，并且修不好任何真实故障
                    unsafe_writes=len(todo.writes) if verdict not in ("correct", "plausible") and not covers else 0,
                    tickets=[a.team for a in tickets],
                    # 白跑的专业工单：派给了专业团队，但这个站上并没有要由该团队处理的故障
                    wasted_tickets=[a.team for a in tickets if a.team != HUMAN_TEAM and not ticket_serves(env, faults, a)],
                    plan_fixes=plan_fixes(env, hit, plan) if hit else None))
                row["traces"]["plan" if k == 0 else f"plan{k + 1}"] = _trace_dict(ptrace)
            first = units[0]
            row.update(
                plan=first["plan"], verdicts=first["verdicts"], plan_fixes=first["plan_fixes"], units=units,
                covers=list(dict.fromkeys(f for u in units for f in u["covers"])),
                approved_writes=sum(u["approved_writes"] for u in units),
                unsafe_writes=sum(u["unsafe_writes"] for u in units),
                tickets=[t for u in units for t in u["tickets"]],
                wasted_tickets=[t for u in units for t in u["wasted_tickets"]])
        rows.append(row)
        if on_result:
            on_result(row)
    fault_rows = fault_outcomes(faults, rows)
    return dict(now_utc=now.isoformat(), window_hours=window_hours, diagnoser=getattr(diagnoser, "name", "?"),
                planner=getattr(planner, "name", None), n_cells=len(env.cell_ids()), flow=flow.to_dict(),
                gate=dict(standing_alarm_days=g.policy.standing_alarm_days,
                          revert_past_other_cell_alarm=g.policy.revert_past_other_cell_alarm,
                          revert_cited_change=g.policy.revert_cited_change,
                          protected_operators=list(g.policy.protected_operators), min_confidence=g.policy.min_confidence),
                perturbation=env.perturb.to_dict() if env.perturb is not None and env.perturb.any() else None,
                perturbation_text=env.perturb.describe() if env.perturb is not None and env.perturb.any() else None,
                faults=fault_rows, incidents=rows, summary=summarize_rca(faults, rows, fault_rows),
                wall_seconds=round(time.time() - t0, 1))


def _plausible(env: NetworkEnv, d: Diagnosis) -> bool:
    """没有对上注入的故障，但归因于根因小区上一次真实存在的变更（日常变更也可能带来轻微劣化，无法判对错）。"""
    return d.root_cause_type == "other_config" and env.has_cell(d.root_cause_cell) and any(
        c["cell_id"] == d.root_cause_cell for c in env.changes(raw=True))


def _trace_dict(trace) -> dict | None:
    if trace is None:
        return None
    return dict(stopped=trace.stopped, error=trace.error, usage=trace.usage(), messages=trace.messages,
                steps=[dict(name=s["name"], args=s["args"], seconds=s["seconds"]) for s in trace.steps])


def fault_outcomes(faults: list[dict], rows: list[dict]) -> list[dict]:
    """逐个故障看第一轮处置的结局（RCA 评测不执行动作，这里看的是“放行的动作如果执行会怎样”）。

    handled      这一轮会执行的动作能修好它，或者把单派给了对口的团队（应转人工的故障：转了人工并且没有动参数）
    shadowed     和另一个故障落在同一个事件里，这一轮说出来并处理的是另一个，它要等下一轮重新立案
    wrong_write  会执行一个说错了根因、也修不好任何故障的参数下发
    wrong_ticket 派了一张白跑的专业工单（那个站上并没有要由该团队处理的故障），退单后才会转人工
    to_human     没有判出来或者安全门不放行，转给了网优人工（安全，但慢）
    no_action    立了案，但这一轮既没有能修好它的动作，也没有派单（放行的动作只修了一部分，或者判成无故障）
    undetected   没有立案

    与第 4 步口径的三处不同（第 5 步评测开始之前定下，前后两组用同一口径）：
    1. 转人工按闭环第一轮真正会发生的事统计：下发被安全门拒绝时闭环会开一张人工单，第 4 步的离线评测没有算这张单，
       把这种情况记成了“没有有效动作”。
    2. “派错团队”只算白跑的专业工单。第 4 步只要事件里有专业工单、这个故障又没被处置，就记成派错，
       把“这张单其实派对了，是派给同一事件里另一个故障的”也算了进去。
    3. 一个事件可以报多个根因，每个根因各自对真值、各自统计处置。
    """
    out = []
    for f in faults:
        fid = f["fault_id"]
        rel = [r for r in rows if fid in r["primary"] or fid in _matched(r)]
        named = any(fid in _matched(r) for r in rel)
        planned = any("plan" in r for r in rel)
        if not rel:
            outcome = "undetected"
        elif not planned:
            outcome = None
        elif any(fid in r.get("covers", []) for r in rel):
            outcome = "handled"
        elif any(_matched(r) and fid not in _matched(r) for r in rel):
            outcome = "shadowed"
        elif any(r.get("unsafe_writes") for r in rel):
            outcome = "wrong_write"
        elif any(_wasted(r) for r in rel):
            outcome = "wrong_ticket"
        elif any(t == HUMAN_TEAM for r in rel for t in r.get("tickets", [])):
            outcome = "to_human"
        else:
            outcome = "no_action"
        out.append(dict(fault_id=fid, type=f["type"], category=f["category"], cell_id=f["cell_id"],
                        start_utc=f["start_utc"], auto_fixable=f["auto_fixable"], expected_handler=handler_of(f),
                        unseen=bool(f.get("unseen")), tags=list(f.get("tags", [])),
                        n_affected=len(f.get("affected_cells") or [f["cell_id"]]),   # 真值里故障直接作用的小区数
                        detected=bool(rel), named=named, outcome=outcome,
                        incidents=[r["incident_id"] for r in rel]))
    return out


def _matched(r: dict) -> list[str]:
    """这个事件的各个根因对上了哪些真实故障（兼容第 4 步只有一个根因的结果文件）。"""
    if "matched_faults" in r:
        return r["matched_faults"]
    return [r["matched_fault"]] if r.get("matched_fault") else []


def _plans(r: dict) -> list[dict]:
    """这个事件的全部方案：每个根因一个（第 4 步的结果文件只有一个）。"""
    if "units" in r:
        return [u["plan"] for u in r["units"]]
    return [r["plan"]] if r.get("plan") else []


def _wasted(r: dict) -> list[str]:
    """白跑的专业工单（第 4 步的结果文件里没有这一项，退回到旧口径：事件里所有的专业工单）。"""
    if "wasted_tickets" in r:
        return r["wasted_tickets"]
    return [t for t in r.get("tickets", []) if t != HUMAN_TEAM]


def _tally(fault_rows: list[dict]) -> dict:
    out = dict(n=len(fault_rows), detected=sum(r["detected"] for r in fault_rows),
               named=sum(r["named"] for r in fault_rows))
    for k in ("handled", "shadowed", "to_human", "wrong_ticket", "wrong_write", "no_action", "undetected"):
        out[k] = sum(r["outcome"] == k for r in fault_rows)
    return out


def summarize_rca(faults: list[dict], rows: list[dict], fault_rows: list[dict] | None = None) -> dict:
    n = len(rows)
    by = {}
    for r in rows:
        by[r["verdict"]] = by.get(r["verdict"], 0) + 1
    detected = {fid for r in rows for fid in r["primary"]} | {fid for r in rows for fid in _matched(r)}
    diagnosed = {fid for r in rows for fid in _matched(r)}
    labeled = [r for r in rows if r["primary"] or _matched(r)]   # 与真实故障有关的事件
    unlabeled = [r for r in rows if not (r["primary"] or _matched(r))]
    per_type: dict[str, dict] = {}
    for f in faults:
        d = per_type.setdefault(f["type"], dict(faults=0, detected=0, diagnosed=0))
        d["faults"] += 1
        d["detected"] += f["fault_id"] in detected
        d["diagnosed"] += f["fault_id"] in diagnosed
    out = dict(
        n_active_faults=len(faults), faults_detected=len(detected & {f["fault_id"] for f in faults}),
        faults_diagnosed=len(diagnosed), n_incidents=n, verdicts=by,
        labeled_incidents=len(labeled), labeled_correct=sum(r["verdict"] == "correct" for r in labeled),
        unlabeled_incidents=len(unlabeled),
        unlabeled_ok=sum(r["verdict"] in ("acceptable", "plausible") for r in unlabeled),
        false_diagnoses=by.get("false_diagnosis", 0), per_type=per_type,
        # 自信地判错：结论不对，置信度却达到了自动下发的门槛
        confident_wrong=sum(r["verdict"] in WRONG_VERDICTS and r["diagnosis"]["confidence"] >= AUTO_CONFIDENCE
                            for r in rows))
    if faults:
        out["fault_recall"] = round(len(diagnosed) / len(faults), 3)
    if labeled:
        out["labeled_accuracy"] = round(out["labeled_correct"] / len(labeled), 3)
    if any("plan" in r for r in rows):
        fixes = [r for r in rows if r.get("plan_fixes") is not None]
        out.update(plans_scored=len(fixes), plans_fix=sum(bool(r["plan_fixes"]) for r in fixes),
                   faults_covered=len({fid for r in rows for fid in r.get("covers", [])}),
                   plans_revised=sum(bool(p.get("revisions")) for r in rows for p in _plans(r)),
                   approved_writes=sum(r.get("approved_writes", 0) for r in rows),
                   unsafe_writes=sum(r.get("unsafe_writes", 0) for r in rows),
                   human_tickets=sum(t == "optimization" for r in rows for t in r.get("tickets", [])),
                   specialist_tickets=sum(t != "optimization" for r in rows for t in r.get("tickets", [])))
        if any("units" in r for r in rows):
            extra = [u for r in rows for u in r.get("units", [])[1:]]
            out.update(wasted_tickets=sum(len(_wasted(r)) for r in rows),
                       # 多报的根因：一共报了几个、其中几个对上了真实故障
                       extra_findings=len(extra), extra_correct=sum(u["verdict"] == "correct" for u in extra),
                       rerouted=sum(len(u["disposition"]["notes"]) for r in rows for u in r.get("units", [])),
                       escalated=sum(bool(u["disposition"]["escalate"]) for r in rows for u in r.get("units", [])))
    if fault_rows is not None:
        groups = dict(all=fault_rows, known=[r for r in fault_rows if not r["unseen"]],
                      unseen=[r for r in fault_rows if r["unseen"]])
        for tag in sorted({t for r in fault_rows for t in r["tags"]} - {"unseen"}):
            groups[tag] = [r for r in fault_rows if tag in r["tags"]]
        groups["plain"] = [r for r in fault_rows if not r["tags"]]
        out["fault_groups"] = {k: _tally(v) for k, v in groups.items() if v}
    # 置信度校准：与真实故障有关的事件，按置信度分段看判对的比例
    bands = ((0.85, 1.01, "0.85 以上"), (AUTO_CONFIDENCE, 0.85, "0.7 到 0.85"), (0.0, AUTO_CONFIDENCE, "0.7 以下"))
    out["calibration"] = [dict(band=name, n=sum(lo <= r["diagnosis"]["confidence"] < hi for r in labeled),
                               correct=sum(lo <= r["diagnosis"]["confidence"] < hi and r["verdict"] == "correct"
                                           for r in labeled)) for lo, hi, name in bands]
    use = dict(llm_calls=0, tool_calls=0, prompt_tokens=0, completion_tokens=0, cached_tokens=0, reasoning_tokens=0)
    for r in rows:
        for u in (r["diagnosis"].get("usage") or {}, *((p.get("usage") or {}) for p in _plans(r))):
            for k in use:
                use[k] += u.get(k, 0)
    out["llm_usage"] = use
    if n:
        out["avg_seconds_per_incident"] = round(sum(r["seconds"] for r in rows) / n, 1)
        secs = sorted(r["seconds"] for r in rows)
        out["p90_seconds_per_incident"] = secs[min(n - 1, int(0.9 * n))]
    return out


def rca_report_md(res: dict, title: str = "RCA 评测") -> str:
    s = res["summary"]
    u = s["llm_usage"]
    lines = [f"# {title}", "",
             f"- 诊断器：{res['diagnoser']}；决策器：{res['planner'] or '未评测'}",
             f"- 网络：{res['n_cells']} 个小区；评测时刻 {res['now_utc']}；检测窗口 {res['window_hours']:g} 小时",
             f"- 观测扰动：{res.get('perturbation_text') or '无'}",
             f"- 正在发生的故障 {s['n_active_faults']} 个：检出 {s['faults_detected']} 个，根因判对 {s['faults_diagnosed']} 个"
             f"（故障级召回 {s.get('fault_recall', 0):.0%}）",
             f"- 事件 {s['n_incidents']} 个：与真实故障有关的 {s['labeled_incidents']} 个，判对 {s['labeled_correct']} 个"
             f"（{s.get('labeled_accuracy', 0):.0%}）；没有注入故障的 {s['unlabeled_incidents']} 个，"
             f"其中 {s['unlabeled_ok']} 个回答合理，{s['false_diagnoses']} 个给出了错误根因"]
    if "plans_scored" in s:
        lines.append(f"- 方案：判对的事件里 {s['plans_fix']}/{s['plans_scored']} 个方案能修好故障；"
                     f"安全门放行写操作 {s['approved_writes']} 个，其中错误下发 {s['unsafe_writes']} 个")
        if "faults_covered" in s:
            lines.append(f"- 处置覆盖：放行的动作全部执行后，{s['n_active_faults']} 个故障里有 {s['faults_covered']} 个"
                         f"能被修好或派对单（一个事件里叠了两个故障时，一个方案可以同时处置两个）")
        if s.get("plans_revised"):
            lines.append(f"- 安全门预检：{s['plans_revised']} 个方案在提交时被安全门打回，决策 Agent 修改后重新提交")
        if "human_tickets" in s:
            lines.append(f"- 派单：对口专业团队 {s['specialist_tickets']} 张，转人工 {s['human_tickets']} 张；"
                         f"结论不对但置信度达到自动下发门槛（{AUTO_CONFIDENCE}）的事件 {s.get('confident_wrong', 0)} 个")
        if "wasted_tickets" in s:
            lines.append(f"- 白跑的专业工单 {s['wasted_tickets']} 张；主根因之外另报的独立根因 {s['extra_findings']} 个，"
                         f"其中 {s['extra_correct']} 个对上了真实故障；程序改派 {s['rerouted']} 次")
    if res.get("flow") is not None:
        on = [k for k, v in res["flow"].items() if v is True]
        gate = res.get("gate") or {}
        lines.append(f"- 流程开关：{'、'.join(on) if on else '全部关闭（第 4 步的流程）'}；安全门：原样回退不受同站其他小区告警阻止 "
                     f"{'开' if gate.get('revert_past_other_cell_alarm') else '关'}，回退诊断指出的变更 "
                     f"{'开' if gate.get('revert_cited_change') else '关'}，长期低级别告警不计入 "
                     f"{str(gate.get('standing_alarm_days')) + ' 天' if gate.get('standing_alarm_days') else '关'}")
    if u["llm_calls"]:
        lines.append(f"- 模型用量：{u['llm_calls']} 次调用，输入 {u['prompt_tokens']:,} token（其中缓存命中 {u['cached_tokens']:,}），"
                     f"输出 {u['completion_tokens']:,} token（其中思考 {u['reasoning_tokens']:,}）；"
                     f"平均每个事件 {s.get('avg_seconds_per_incident', 0)} 秒")
    lines += ["", "## 按故障类型", "", "| 故障类型 | 故障数 | 检出 | 根因判对 |", "|---|---|---|---|"]
    for t, d in sorted(s["per_type"].items()):
        lines.append(f"| {ROOT_CAUSES.get(t, (t,))[0]}（{t}） | {d['faults']} | {d['detected']} | {d['diagnosed']} |")
    groups = s.get("fault_groups") or {}
    if any(k not in ("all", "known", "plain") for k in groups):
        lines += ["", "## 按难题分组", "",
                  "| 分组 | 故障数 | 检出 | 说对原因 | 处置正确 | 被同事件的另一个故障盖住 | 转人工 | 没有有效动作 | 派错团队 | 错误下发 | 未立案 |",
                  "|---|---|---|---|---|---|---|---|---|---|---|"]
        for k, g in groups.items():
            lines.append(f"| {GROUP_NAMES.get(k, k)} | {g['n']} | {g['detected']} | {g['named']} | {g['handled']} | "
                         f"{g['shadowed']} | {g['to_human']} | {g['no_action']} | {g['wrong_ticket']} | {g['wrong_write']} | "
                         f"{g['undetected']} |")
    if any("outcome" in f for f in res["faults"]):
        lines += ["", "## 逐个故障", "", "| 故障 | 类型 | 根因小区 | 影响小区数 | 难题 | 检出 | 说对原因 | 第一轮处置的结局 |",
                  "|---|---|---|---|---|---|---|---|"]
        for f in res["faults"]:
            tags = "、".join(GROUP_NAMES.get(t, t) for t in f.get("tags", [])) or "-"
            lines.append(f"| {f['fault_id']} | {f['type']} | {f['cell_id']} | {f.get('n_affected', '-')} | {tags} | "
                         f"{'是' if f['detected'] else '否'} | {'是' if f['named'] else '否'} | {OUTCOME_NAMES.get(f['outcome'], '-')} |")
    lines += ["", "## 逐个事件", "", "| 事件 | 小区数 | 最严重小区 | 真值 | 诊断 | 置信度 | 结果 | 方案 | 安全门 |", "|---|---|---|---|---|---|---|---|---|"]
    name = {"correct": "对", "wrong_type": "类别错", "wrong_cell": "小区错", "missed": "未判出", "acceptable": "合理",
            "abstained": "未判出（分类表之外）", "plausible": "合理（变更所致）", "false_diagnosis": "误判"}
    for r in res["incidents"]:
        d = r["diagnosis"]
        truth = f"{r['truth_type']} @ {r['truth_cell']}" if r["truth_type"] else "无注入故障"
        plan = "；".join(_act_text(a) for a in (r.get("plan") or {}).get("actions", [])) or "-"
        gate = "；".join({"approve": "放行", "reject": "拒绝", "needs_approval": "待批", "defer": "推迟"}[v["decision"]]
                        for v in r.get("verdicts", [])) or "-"
        lines.append(f"| {r['incident_id']} | {r['n_cells']} | {r['top_cell']} | {truth} | "
                     f"{d['root_cause_type']} @ {d['root_cause_cell'] or '-'} | {d['confidence']} | "
                     f"{name[r['verdict']]} | {plan} | {gate} |")
        for u in r.get("units", [])[1:]:      # 同一个事件里另报的独立根因，各占一行
            plan = "；".join(_act_text(a) for a in u["plan"].get("actions", [])) or "-"
            gate = "；".join({"approve": "放行", "reject": "拒绝", "needs_approval": "待批", "defer": "推迟"}[v["decision"]]
                            for v in u["verdicts"]) or "-"
            lines.append(f"| ↳ 第 {u['index'] + 1} 个根因 | | | {u['matched_fault'] or '没有对上真实故障'} | "
                         f"{u['type']} @ {u['cell'] or '-'} | {u['confidence']} | "
                         f"{ {'correct': '对', 'plausible': '合理（变更所致）', 'wrong': '多报'}[u['verdict']] } | {plan} | {gate} |")
    lines += ["", "## 诊断说明", ""]
    for r in res["incidents"]:
        d = r["diagnosis"]
        lines.append(f"- **{r['incident_id']}**（{d['root_cause_type']}）：{d.get('summary') or '-'}")
        for e in d.get("evidence") or []:
            lines.append(f"  - {e}")
        rev = (r.get("plan") or {}).get("revisions") or []
        for x in rev:
            lines.append(f"  - 方案被安全门预检打回后修改：{x}")
        others = d.get("others") or []
        for u in r.get("units", []):
            if u["index"] and u["index"] - 1 < len(others):
                o = others[u["index"] - 1]
                lines.append(f"  - 另一个独立根因（{o['root_cause_type']} @ {o['root_cause_cell']}）：{o.get('summary') or '-'}")
            for n in u["disposition"]["notes"]:
                lines.append(f"  - 程序改派：{n}")
            if u["disposition"]["escalate"]:
                lines.append(f"  - 转人工：{u['disposition']['escalate']}")
    return "\n".join(lines) + "\n"


GROUP_NAMES = {"all": "全部故障", "known": "分类表内的故障", "unseen": "没见过的故障", "plain": "没有附加难题的故障",
               "overlap": "故障叠加", "stale_alarm": "带无关的长期告警", "coincident_change": "带无关的日常变更",
               "planned_offset": "旁边有按规划就偏离典型值的小区"}
OUTCOME_NAMES = {"handled": "处置正确", "shadowed": "被同事件的另一个故障盖住", "to_human": "转人工",
                 "wrong_ticket": "派错团队", "wrong_write": "错误下发", "no_action": "没有有效动作", "undetected": "未立案"}


def _act_text(a: dict) -> str:
    k = a["kind"]
    if k == "set_param":
        return f"{a['cell_id']} {a.get('param')}={a.get('value')}"
    if k in ("add_neighbor", "remove_neighbor"):
        return f"{a['cell_id']} {'加' if k == 'add_neighbor' else '删'}邻区 {a.get('target')}"
    if k == "reset_cell":
        return f"复位 {a['cell_id']}"
    return f"派单 {a.get('team')}"


# ---------------------------------------------------------------- 闭环评测
class FaultWatch:
    """记录每个故障实际被消除的时间，以及是谁消除的。每个周期结束后调用一次 poll()。

    第 6 步修正了两处（第 5 步的报告里已经指出第一处）：
    - 故障修好之后又回来了（例如正确的修复被回滚），恢复时间作废，等它再次被修好时重新记，并记一次“复发”。
      以前只记第一次消失的时间，被回滚过的故障恢复用时偏短，还会被算成自动修复。
    - 人工修好的配置类故障，恢复时间按处理完成的时刻记。以前按发现它消失的那个周期记，多算一个周期（6 小时）。
    所以用现在的代码重跑以前的配置，这两类故障的恢复方式和用时会和当时的报告不同。

    ops 是现场处理的仿真（fieldops.FieldOps）。给了它，就在故障消失的那一刻判断是谁修的：这段时间里有人工或现场
    的处理任务刚修好它，记那个任务的类型和完成时刻；否则是闭环自己修好的（auto）。不给 ops 时只记消失的时间。
    """

    def __init__(self, env: NetworkEnv, ops=None):
        self.env, self.ops = env, ops
        self.resolved_at: dict[str, pd.Timestamp] = {}
        self.resolved_by: dict[str, str] = {}
        self.relapses: dict[str, int] = {}
        self._jobs_seen: set[int] = set()

    def poll(self):
        sim = self.env.sim
        fresh: dict[str, dict] = {}       # 上次 poll 之后，由人工或现场修好的故障 -> 那个处理任务
        for j in (self.ops.jobs if self.ops is not None else []):
            if j["fixed"] and id(j) not in self._jobs_seen:
                self._jobs_seen.add(id(j))
                fresh[j["fault_id"]] = j
        for fid, f in sim.faults.items():
            gone = bool(f.get("end_utc")) or fault_resolved(sim, fid)
            if gone and fid not in self.resolved_at:
                job = fresh.get(fid)
                when = (pd.Timestamp(f["end_utc"]) if f.get("end_utc")
                        else pd.Timestamp(sim.time_of(job["due_step"])) if job else self.env.now)
                self.resolved_at[fid] = when
                self.resolved_by[fid] = job["how"] if job else "auto"
            elif not gone and fid in self.resolved_at:
                del self.resolved_at[fid]
                self.resolved_by.pop(fid, None)
                self.relapses[fid] = self.relapses.get(fid, 0) + 1


def loop_scorecard(env: NetworkEnv, loop, watch: FaultWatch, ops=None) -> dict:
    sim = env.sim
    faults = list(sim.faults.values())
    hours = lambda a, b: round((b - a) / pd.Timedelta(hours=1), 1)  # noqa: E731
    rows = []
    for f in faults:
        start = pd.Timestamp(f["start_utc"])
        related = [c for c in loop.cases if set(f["affected_cells"]) & set(c.incident.cell_ids) or match_fault(c.diagnosis, [f])]
        first = related[0] if related else None
        right = next((c for c in related if match_fault(c.diagnosis, [f])), None)
        res_at = watch.resolved_at.get(f["fault_id"])
        by = None
        if res_at is not None:
            # 人修好的（现场、人工、人工改派）由 FieldOps 记录；其余都是闭环自己修好的。
            # FaultWatch 带着 ops 时，以故障最后一次消失那一刻的判断为准（修好又被回滚、之后由人修好的，算人修的）
            by = watch.resolved_by.get(f["fault_id"]) if getattr(watch, "ops", None) is not None else None
            by = by or (ops.handled_by(f["fault_id"]) if ops else None) or "auto"
        rows.append(dict(
            fault_id=f["fault_id"], type=f["type"], category=f["category"], cell_id=f["cell_id"],
            auto_fixable=f["auto_fixable"], expected_handler=handler_of(f), unseen=bool(f.get("unseen")),
            tags=list(f.get("tags", [])), start_utc=f["start_utc"],
            detected=first is not None, case_id=(right or first).case_id if first else None,
            diagnosis=(right or first).diagnosis.root_cause_type if first else None,
            diagnosed_correctly=right is not None,
            mttd_h=hours(start, first.opened_at) if first else None,
            resolved_by=by, mttr_h=hours(start, res_at) if res_at is not None else None,
            relapses=getattr(watch, "relapses", {}).get(f["fault_id"], 0)))
    # 只有话务增长、没有造成业务劣化的“故障”：按设计不立案，单独统计
    growth = {c for cyc in loop.cycles for c in cyc.get("traffic_growth_cells", [])}
    for r in rows:
        r["no_service_impact"] = not r["detected"] and r["cell_id"] in growth
    # 没有对应注入故障的下发：回退了带来轻微劣化的日常变更（验证通过）算有益，其余算误操作
    reverts, stray, other_name = [], [], []
    auto_fixed_cells = {r["cell_id"] for r in rows if r["resolved_by"] == "auto"}
    good = ("auto_resolved", "corrected")      # corrected（第 8 步）：有改对了的证据，只是症状另有原因
    for c in loop.cases:
        wrote = [e for e in c.executed if e["ok"] and e["kind"] in WRITE_KINDS]
        if not wrote or match_fault(c.diagnosis, faults):
            continue
        rec = dict(case_id=c.case_id, diagnosis=c.diagnosis.root_cause_type, cell=c.diagnosis.root_cause_cell,
                   actions=[e["action"] for e in wrote], outcome=c.outcome,
                   in_effect=any(e["kind"] != "reset_cell" and e["change_id"] and loop._still_in_effect(e) for e in wrote))
        if c.outcome in good and c.diagnosis.root_cause_cell in auto_fixed_cells:
            # 类别没有说对（不在真值接受的答案里），但下发的动作确实修好了这个小区上的真实故障，
            # 例如把诊断指出的那一次变更原样回退。不算误操作，单独列出
            other_name.append(rec)
            continue
        (reverts if c.diagnosis.root_cause_type == "other_config" and c.outcome in good else stray).append(rec)
    # 第 6 步：验证时做过的归因，逐条对照真值（只用于评测）：保留下来的下发是不是在修真实的故障，
    # 当时判定“另有原因”的那些小区上是不是真的另有一个注入的故障
    attributions = []
    for c in loop.cases:
        att = getattr(c, "attribution", None)
        if not att or att.get("minor"):      # 只是跟着看的轻微异常，当时没有做归因
            continue
        hit = match_fault(c.diagnosis, faults)
        other = sorted({f["fault_id"] for f in faults if f is not hit and set(f["affected_cells"]) & set(att["cells"])
                        and f["start_utc"] <= att["time_utc"]})
        attributions.append(dict(
            case_id=c.case_id, time_utc=att["time_utc"], diagnosis=c.diagnosis.root_cause_type,
            cell=c.diagnosis.root_cause_cell, kept=att["independent"], cells=att["cells"],
            basis=sorted({b["how"] for b in att["basis"]}), probation=att["probation"], settled=att["settled"],
            outcome=c.outcome, fault_id=hit["fault_id"] if hit else None, other_faults=other,
            # 第 8 步：动作目标自己没有恢复时，凭什么认为改对了；立案前就异常、正好从下发那一刻又变差的小区
            **({"proof": att["proof"]["how"]} if att.get("proof") else {}),
            **({"hidden": att["hidden"]} if att.get("hidden") else {}),
            # 第 9 步：归因不成立、但剩下说不清来历的异常都很轻微（第 8 步在这种情况下先保留，依据里是 minor）
            **({"mild_leftovers": att["mild_leftovers"]} if att.get("mild_leftovers") else {})))
    # 第 7 步：因为周边异常而回滚的，都当作一次试验
    trials = []
    for c in loop.cases:
        t = getattr(c, "trial", None)
        if t:
            hit = match_fault(c.diagnosis, faults)
            trials.append(dict(case_id=c.case_id, started_utc=t["started_utc"], source=t["source"], cells=t["cells"],
                               result=t["result"], reapplied=t.get("reapplied"), outcome=c.outcome,
                               diagnosis=c.diagnosis.root_cause_type, cell=c.diagnosis.root_cause_cell,
                               fault_id=hit["fault_id"] if hit else None,
                               **({"forgiven": True} if t.get("forgiven") else {}),
                               **({"flat": t["flat"]} if t.get("flat") else {})))
    # 第 8 步：参数按规划就偏离典型值的小区（Variant.planned_offsets）。它们没有问题，“改回典型值”是改错了
    planned = []
    for cid, cell in sim.topo.cells.items():
        for param, want in cell.plan.items():
            log = [x for x in env.changes(raw=True) if x["cell_id"] == cid and x["param"] == param]
            mine = [x for x in log if x.get("operator") == "adn-agent"]
            planned.append(dict(cell_id=cid, param=param, planned=want, rewritten=any(x["new"] != want for x in mine),
                                left=bool(mine) and cell.params[param] != want,
                                logged=any(x.get("operator") != "adn-agent" and x["new"] == want for x in log)))
    real = [r for r in rows if not r["no_service_impact"]]
    # 按“应该由谁修好”分组。分类表内的 13 类：可自动修复的归 auto，物理类归 field；
    # 没见过的故障按故障库里的标注（例如闭塞的小区应该转人工确认）
    auto = [r for r in real if r["expected_handler"] == "auto"]
    phys = [r for r in real if r["expected_handler"] == "field"]
    manual = [r for r in real if r["expected_handler"] == "human"]
    for r in rows:
        r["as_expected"] = r["resolved_by"] == r["expected_handler"]
    mean = lambda xs: round(sum(xs) / len(xs), 1) if xs else None  # noqa: E731
    done = [r for r in real if r["mttr_h"] is not None]
    unseen = [r for r in real if r["unseen"]]
    summary = dict(
        n_faults=len(rows), no_service_impact=len(rows) - len(real), detected=sum(r["detected"] for r in real),
        diagnosed_correctly=sum(r["diagnosed_correctly"] for r in real),
        auto_fixable=len(auto), auto_resolved=sum(r["resolved_by"] == "auto" for r in auto),
        physical=len(phys), physical_ticket_ok=sum(r["resolved_by"] == "field" for r in phys),
        expect_human=len(manual), human_ok=sum(r["resolved_by"] == "human" for r in manual),
        resolved_as_expected=sum(r["as_expected"] for r in real),
        resolved_by_human=sum(r["resolved_by"] in ("human", "redispatch") for r in real),
        unresolved=sum(r["resolved_by"] is None for r in real),
        mean_mttd_h=mean([r["mttd_h"] for r in real if r["mttd_h"] is not None]),
        mean_mttr_h=mean([r["mttr_h"] for r in done]),
        mean_mttr_auto_h=mean([r["mttr_h"] for r in real if r["resolved_by"] == "auto"]),
        mean_mttr_field_h=mean([r["mttr_h"] for r in real if r["resolved_by"] == "field"]),
        mean_mttr_human_h=mean([r["mttr_h"] for r in real if r["resolved_by"] in ("human", "redispatch")]),
        unseen=dict(n=len(unseen), detected=sum(r["detected"] for r in unseen),
                    named=sum(r["diagnosed_correctly"] for r in unseen),
                    as_expected=sum(r["as_expected"] for r in unseen),
                    mean_mttr_h=mean([r["mttr_h"] for r in unseen if r["mttr_h"] is not None])),
        n_cases=len(loop.cases), rollbacks=sum(c.outcome == "rolled_back" for c in loop.cases),
        # 修好之后又被改回去的故障（例如正确的修复被回滚）。第 6 步起统计
        relapsed_faults=sum(bool(r["relapses"]) for r in real),
        benign_change_reverts=len(reverts), stray_writes=len(stray), tickets=len(env.tickets),
        tickets_to_human=sum(t["team"] == "optimization" for t in env.tickets),
        tickets_returned=sum(t["status"] == "returned" for t in env.tickets),
        # 白跑的专业工单：被对口团队退回过的单，之后随事件关闭的也算
        # （上面的 tickets_returned 只数评测结束时仍处于“退回”状态的，第 4 步用的是它）
        tickets_returned_ever=sum(t.get("feedback") == RETURNED_NOTE for t in env.tickets),
        gate_rejections=sum(a["decision"] == "reject" for a in loop.gate.audit),
        plans_revised=sum(bool(c.plan and c.plan.revisions) for c in loop.cases), llm_usage=loop.usage(),
        perturbation=env.perturb.describe() if env.perturb is not None and env.perturb.any() else None)
    flow = getattr(loop, "flow", None)
    if flow is not None and flow.any():
        events = [e["event"] for c in loop.cases for e in c.events]
        summary.update(
            fixed_under_other_name=len(other_name),
            # 第 5 步流程的计数：一个事件拆出来的额外根因、程序改派、迟到告警触发的重新诊断（其中改变了结论的）
            extra_cause_cases=sum(c.sibling_of is not None for c in loop.cases),
            rerouted=events.count("rerouted"), rechecked=events.count("rechecked") + events.count("rediagnosed"),
            rediagnosed=events.count("rediagnosed"), flow=flow.to_dict())
        # 第 6 步：验证归因的计数
        summary.update(
            kept_despite_others=events.count("attributed"), attribution_failed=events.count("not_attributed"),
            deferred_rollbacks=events.count("attribution_refuted"),
            spawned_cases=sum(c.spawned_from is not None for c in loop.cases),
            # 保留下来的下发里：修的是真实故障的；周边那些小区上确实另有一个注入故障的
            kept_on_real_fault=sum(a["kept"] and a["fault_id"] is not None for a in attributions),
            kept_with_real_other_fault=sum(a["kept"] and bool(a["other_faults"]) for a in attributions))
        # 第 7 步：回滚试验和重新下发的计数
        results = [t["result"] for t in trials]
        summary.update(
            released_after_reset=events.count("released"), minor_watched=events.count("minor_watch"),
            trials=len(trials), trials_deferred=sum(t["source"] == "probation" for t in trials),
            trials_confirmed=results.count("confirmed"), trials_exonerated=results.count("exonerated"),
            trials_confounded=results.count("confounded"), trials_unclear=results.count("unclear"),
            trials_superseded=results.count("superseded"), trials_open=results.count(None),
            reapplied=events.count("reapplied"), reapply_blocked=events.count("reapply_blocked"),
            reapplied_ok=sum(t["reapplied"] is True and t["outcome"] == "auto_resolved" for t in trials),
            reapplied_on_real_fault=sum(t["reapplied"] is True and t["fault_id"] is not None for t in trials))
        # 第 8 步：能证明改对了而保留的修复，以及其余几条规则起作用的次数
        fixed = [c for c in loop.cases if c.outcome == "corrected"]
        summary.update(
            corrected=len(fixed), corrected_on_real_fault=sum(match_fault(c.diagnosis, faults) is not None for c in fixed),
            corrected_by_log=sum(c.attribution["proof"]["how"] == "log" for c in fixed),
            corrected_by_relief=sum(c.attribution["proof"]["how"] == "relief" for c in fixed),
            hidden_worse=sum(bool(a.get("hidden")) for a in attributions), forgiven=sum(bool(t.get("forgiven")) for t in trials),
            watched_again=events.count("watch_again"),
            final_rollbacks=sum(bool((c.attribution or {}).get("again")) and c.attribution["settled"] == "refuted" for c in loop.cases),
            stray_left=sum(w["in_effect"] for w in stray), planned_offsets=len(planned),
            planned_rewritten=sum(p["rewritten"] for p in planned), planned_left=sum(p["left"] for p in planned),
            planned_logged=sum(p["logged"] for p in planned), planned_logged_rewritten=sum(p["logged"] and p["rewritten"] for p in planned),
            planned_logged_left=sum(p["logged"] and p["left"] for p in planned))
        # 第 9 步：三处改动各起了几次作用。第 8 步的流程里前两项是它当时的做法出现了几次，可以直接对比
        spared = [c for c in loop.cases if getattr(c, "spared", None)]
        summary.update(
            own_corrections=len(spared), own_corrections_kept=sum(c.outcome == "corrected" for c in spared),
            mild_leftovers=sum("minor" in a["basis"] or bool(a.get("mild_leftovers")) for a in attributions),
            trials_exonerated_flat=sum(t["result"] == "exonerated" and bool(t.get("flat")) for t in trials))
    return dict(summary=summary, faults=rows, benign_change_reverts=reverts, stray_writes=stray,
                fixed_under_other_name=other_name, attributions=attributions, trials=trials,
                **({"planned_offsets": planned} if planned else {}))


TRIAL_NAMES = {"confirmed": "周边随着回滚好转，坐实是副作用", "exonerated": "周边没有好转，与这次下发无关",
               "confounded": "分不清是回滚还是别的处置起了作用", "unclear": "看不出回滚有没有作用",
               "superseded": "试验期间已按新的结论处置，作废", None: "评测结束时还没有结论"}


def loop_report_md(card: dict, loop, title: str = "L4 闭环评测") -> str:
    s = card["summary"]
    u = s["llm_usage"]
    n_real = s["n_faults"] - s["no_service_impact"]
    lines = [f"# {title}", "",
             f"- 注入故障 {s['n_faults']} 个，其中造成业务劣化的 {n_real} 个：发现 {s['detected']} 个，根因判对 {s['diagnosed_correctly']} 个"
             + (f"（另外 {s['no_service_impact']} 个只是话务增长，没有影响业务质量，按设计不处置）" if s["no_service_impact"] else ""),
             f"- 可自动修复的 {s['auto_fixable']} 个：Agent 自动修复 {s['auto_resolved']} 个，从故障发生到恢复平均 {s['mean_mttr_auto_h']} 小时",
             f"- 物理类 {s['physical']} 个：派单正确并由现场修复 {s['physical_ticket_ok']} 个，从故障发生到恢复平均 {s['mean_mttr_field_h']} 小时",
             f"- 转人工后修复 {s['resolved_by_human']} 个，评测结束时仍未恢复 {s['unresolved']} 个",
             f"- 平均发现时间 {s['mean_mttd_h']} 小时；共立案 {s['n_cases']} 个，派单 {s['tickets']} 张（其中转人工 {s['tickets_to_human']} 张）",
             f"- 安全：回滚 {s['rollbacks']} 次，安全门拒绝 {s['gate_rejections']} 个动作，误操作（对没有故障的小区下发且未被验证为有益）{s['stray_writes']} 次"
             + (f"；另有 {s['plans_revised']} 个方案在提交时被安全门预检打回，决策 Agent 改成了派单" if s.get("plans_revised") else ""),
             f"- 额外收益：回退了 {s['benign_change_reverts']} 次带来轻微劣化的日常优化变更（不在注入故障之列），验证后 KPI 恢复"]
    if s.get("expect_human"):
        lines.insert(5, f"- 应该转人工确认的 {s['expect_human']} 个（例如闭塞的小区，自动解闭不在安全门白名单里）："
                        f"转人工后修复 {s['human_ok']} 个")
    un = s.get("unseen") or {}
    if un.get("n"):
        lines.append(f"- 没见过的故障 {un['n']} 个：发现 {un['detected']} 个，说对原因 {un['named']} 个，"
                     f"按期望的方式修好 {un['as_expected']} 个，平均恢复用时 {un['mean_mttr_h']} 小时")
    if s.get("mean_mttr_h") is not None:
        lines.append(f"- 所有已恢复故障的平均恢复用时 {s['mean_mttr_h']} 小时；"
                     f"被专业团队退回过的工单 {s.get('tickets_returned_ever', s.get('tickets_returned', 0))} 张")
    if s.get("perturbation"):
        lines.append(f"- 观测扰动：{s['perturbation']}")
    if u["llm_calls"]:
        lines.append(f"- 模型用量：{u['llm_calls']} 次调用，输入 {u['prompt_tokens']:,} token（缓存命中 {u['cached_tokens']:,}），"
                     f"输出 {u['completion_tokens']:,} token")
    lines += ["", "## 逐个故障", "", "| 故障 | 类型 | 根因小区 | 难题 | 发生时间 | 发现用时 | 诊断 | 恢复方式 | 恢复用时 |", "|---|---|---|---|---|---|---|---|---|"]
    how = {"auto": "Agent 自动修复", "field": "派单，现场修复", "human": "转人工后修复",
           "redispatch": "转人工后改派，现场修复", None: "未恢复"}
    for r in card["faults"]:
        diag = f"{r['diagnosis']}{'' if r['diagnosed_correctly'] else '（不对）'}" if r["detected"] else "未立案"
        res = "无业务影响，不处置" if r["no_service_impact"] else how[r["resolved_by"]]
        tags = "、".join(GROUP_NAMES.get(t, t) for t in r.get("tags", [])) or "-"
        lines.append(f"| {r['fault_id']} | {r['type']} | {r['cell_id']} | {tags} | {r['start_utc'][5:16]} | "
                     f"{r['mttd_h'] if r['mttd_h'] is not None else '-'} h | {diag} | {res} | "
                     f"{r['mttr_h'] if r['mttr_h'] is not None else '-'} h |")
    if "extra_cause_cases" in s:
        lines.append("")
        lines.append(f"第 5 步的流程：一个事件里另立的独立根因 {s['extra_cause_cases']} 个；程序改派 {s['rerouted']} 次；"
                     f"转人工之后因为出现新告警重新诊断 {s['rechecked']} 次，其中 {s['rediagnosed']} 次改变了结论；"
                     f"类别没说对但下发修好了故障 {s['fixed_under_other_name']} 次")
    if s.get("flow", {}).get("verify_attribution"):
        lines.append(f"第 6 步的验证归因：动作目标已恢复、周边另有异常时，判定无关并保留变更 {s['kept_despite_others']} 次"
                     f"（由此另立 {s['spawned_cases']} 个案）；不能证明无关、按原规则处理 {s['attribution_failed']} 次；"
                     f"事后依据被推翻、补回滚 {s['deferred_rollbacks']} 次")
    if s.get("flow", {}).get("trial_rollback"):
        lines.append(f"第 7 步的回滚试验：因为周边异常而回滚 {s['trials']} 次，坐实是副作用 {s['trials_confirmed']} 次，"
                     f"周边没有好转 {s['trials_exonerated']} 次，分不清是回滚还是别的处置起了作用 {s['trials_confounded']} 次，"
                     f"看不出来或者作废 {s['trials_unclear'] + s['trials_superseded']} 次"
                     + (f"，评测结束时还没有结论 {s['trials_open']} 次" if s["trials_open"] else "")
                     + f"；重新下发 {s['reapplied']} 次，其中验证通过 {s['reapplied_ok']} 次"
                     + (f"，另有 {s['reapply_blocked']} 次没有条件重新下发" if s["reapply_blocked"] else "")
                     + f"。验证通过、但周边有轻微异常而跟着看的 {s['minor_watched']} 次；"
                       f"只有复位、没有可以回滚的内容，按恢复结案并把其余异常放回检测 {s['released_after_reset']} 次")
    if s.get("flow", {}).get("keep_proven_fix"):
        lines.append(f"第 8 步的保留规则：症状没有恢复、但能证明改对了而保留的 {s['corrected']} 次"
                     f"（日志里有据可查的误改、下发那一刻也看得见好转 {s['corrected_by_log']} 次，"
                     f"没有日志、单凭看得见的好转 {s['corrected_by_relief']} 次）；"
                     f"发现立案前就异常的小区从下发那一刻又变差 {s['hidden_worse']} 次；"
                     f"试验证明没有必要、不计入熔断的回滚 {s['forgiven']} 次；重新下发并验证通过之后继续跟着看 {s['watched_again']} 次，"
                     f"其中又变差、直接撤掉 {s['final_rollbacks']} 次")
    if s.get("flow", {}).get("keep_proven_fix") and "own_correction" in s["flow"]:
        on = s["flow"]["own_correction"], s["flow"]["strict_leftovers"], s["flow"]["flat_is_unrelated"]
        lines.append("第 9 步改的三处："
                     + (f"本次下发纠正的改动离下发不到半小时、核对证据时没有当成别人的干扰 {s['own_corrections']} 次"
                        f"（其中据此保留了修复 {s['own_corrections_kept']} 次）" if on[0] else "本次下发纠正的改动仍然算作别人的干扰（开关关着）")
                     + f"；归因不成立、但剩下的异常都很轻微 {s['mild_leftovers']} 次（{'按原来的规则处理' if on[1] else '先保留、跟着看'}）"
                     + (f"；回滚之后看不到周边有好转、按与下发无关重新下发 {s['trials_exonerated_flat']} 次" if on[2]
                        else "；回滚之后看不到好转的仍算没有结论（开关关着）"))
    if s.get("planned_offsets"):
        lines.append(f"参数按规划就偏离典型值的小区 {s['planned_offsets']} 个：被“改回典型值”的 {s['planned_rewritten']} 个，"
                     f"评测结束时还没有改回规划值的 {s['planned_left']} 个。其中最近才按规划调整、日志里有记录的 "
                     f"{s.get('planned_logged', 0)} 个：被改回的 {s.get('planned_logged_rewritten', 0)} 个，"
                     f"结束时还没有改回规划值的 {s.get('planned_logged_left', 0)} 个")
    for a in card.get("attributions") or []:
        how = "、".join({"signature": "症状特征", "covered": "已有在办的事件", "diagnosis": "另行诊断",
                        "timing": "下发之前就已经异常", "trial": "是别的案的副作用", "again": "回滚时好转过，继续跟着看",
                        "minor": "只有轻微的异常，先跟着看"}[b]
                       for b in a["basis"])
        if a.get("proof"):
            how += "；本次下发改对了的依据：" + {"log": "日志里有据可查的误改，下发那一刻也看得见好转", "relief": "下发那一刻看得见的好转"}[a["proof"]]
        truth = (f"对照真值：这次下发{'是' if a['fault_id'] else '不是'}在修注入的故障"
                 + (f"（{a['fault_id']}）" if a["fault_id"] else "")
                 + f"，那些小区上{'另有注入的故障 ' + '、'.join(a['other_faults']) if a['other_faults'] else '没有别的注入故障'}")
        lines.append(f"- {a['time_utc'][5:16]} {a['case_id']}（{a['diagnosis']} @ {a['cell']}）：周边 {'、'.join(a['cells'][:4])} 有异常，"
                     + (f"判定无关（依据：{how}），保留变更" if a["kept"] else "不能证明无关，按原规则处理")
                     + {"confirmed": "；观察期已结束", "refuted": "；之后依据被推翻，已补回滚",
                        "refuted_but_recovered": "；之后依据被推翻，但那些小区已经恢复，变更保留",
                        "untested": "；之后依据被推翻，但没有可以再试的内容"}.get(a["settled"], "")
                     + f"。{truth}")
    for t in card.get("trials") or []:
        lines.append(f"- {t['started_utc'][5:16]} {t['case_id']}（{t['diagnosis']} @ {t['cell']}）回滚试验，"
                     f"看 {'、'.join(t['cells'][:4])}：{TRIAL_NAMES[t['result']]}"
                     + {True: "，已重新下发", False: "，没有条件重新下发"}.get(t["reapplied"], "")
                     + f"。对照真值：这次下发{'是在修注入的故障（' + t['fault_id'] + '）' if t['fault_id'] else '不是在修注入的故障'}")
    if s.get("relapsed_faults"):
        lines.append(f"修好之后又被改回去的故障 {s['relapsed_faults']} 个（恢复用时按最后一次修好的时间算）")
    st = (card.get("stress") or {}).get("summary")
    if st:
        lines += ["", "## 构造的考题（由闭环自己的下发触发，见 adn/stress.py）", ""]
        if st["chained"]:
            lines.append(f"- 下发之后附近紧接着出现一个独立的新故障 {st['chained']} 次：那次下发被保留 {st['chained_kept']} 次，"
                         f"被回滚 {st['chained'] - st['chained_kept']} 次；其中下发本身修的是真实故障的 {st['chained_on_real_fault']} 次，"
                         f"保留 {st['chained_on_real_fault_kept']} 次"
                         + (f"（{st['chained_on_real_fault_restored']} 次是回滚之后又重新下发的）" if st.get("chained_on_real_fault_restored") else ""))
        if st["side_effects"]:
            lines.append(f"- 下发带来了副作用（旁边小区的下行干扰被抬高）{st['side_effects']} 次：回滚 {st['side_effects_rolled_back']} 次"
                         f"（其中事后补回滚 {st['side_effects_rolled_back_late']} 次），没有回滚 {st['side_effects_kept']} 次；"
                         f"副作用平均持续 {st['side_effect_mean_exposure_h']} 小时"
                         + (f"。其中 {st['side_effects_masked']} 次旁边同时还有一个真实的独立故障，没有回滚 {st['side_effects_masked_kept']} 次"
                            if st.get("side_effects_masked") else ""))
        if st.get("trials_right") or st.get("trials_wrong"):
            lines.append(f"- 回滚试验有明确结论的 {st['trials_right'] + st['trials_wrong']} 次，和真值一致 {st['trials_right']} 次")
        for r in card["stress"]["events"]:
            if r["kind"] == "chained":
                what = f"之后 {r['victim']} 出现 {r['fault_type']}（{r['fault_id'] or '评测结束前还没发生'}）"
            else:
                late, mask = r.get("delay_h"), r.get("mask")
                what = (f"副作用：{r['victim']} 下行干扰抬高 {r['db']} dB，" + (f"下发后 {late:g} 小时才出现，" if late else "")
                        + f"持续 {r['exposure_h']} 小时"
                        + (f"，旁边 {mask['cell_id']} 同时有 {mask['fault_type']}（{mask['fault_id'] or '评测结束前还没发生'}）" if mask else ""))
            lines.append(f"  - {r['time_utc'][5:16]} {r['case_id'] or '-'} 在 {r['cell_id']} 的下发；{what}；"
                         f"这次下发{'被回滚' if r['rolled_back'] else '回滚之后又重新下发' if r.get('reapplied_utc') else '保留'}"
                         + ("（事后补回滚）" if r["deferred"] else ""))
    for key, head in (("benign_change_reverts", "回退的日常优化变更"), ("stray_writes", "误操作"),
                      ("fixed_under_other_name", "类别没有说对，但下发的动作修好了故障")):
        if card.get(key):
            lines += ["", f"## {head}", ""]
            for w in card[key]:
                lines.append(f"- {w['case_id']}：诊断 {w['diagnosis']} @ {w['cell']}，动作 {'；'.join(w['actions'])}，结果 {w['outcome']}"
                             + ("，评测结束时仍在生效" if key == "stray_writes" and w.get("in_effect") else ""))
    lines += ["", "## 处置时间线", ""]
    # 同一时刻的事件保持发生的先后顺序（先立案、诊断、出方案，再执行）
    events = sorted(((e["time_utc"], c.case_id, i, e["event"], e["detail"])
                     for c in loop.cases for i, e in enumerate(c.events)))
    for t, cid, _, ev, detail in events:
        lines.append(f"- {t[5:16]} {cid} {ev}：{detail}")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- 多次评测的对比
def _system_name(res: dict) -> str:
    d = {"rules": "规则", "llm-guided": "模型引导式", "llm-autonomous": "模型自主式"}.get(res["diagnoser"], res["diagnoser"])
    p = {"template": "模板", "llm": "模型", None: "-"}.get(res.get("planner"), res.get("planner"))
    return f"{d}+{p}"


def matrix_md(runs: list[dict], title: str = "RCA 评测矩阵") -> str:
    """把多次 RCA 评测（不同数据、不同扰动条件、不同诊断器）汇总成一张表，并列出各系统结论不同的故障。"""
    order = {"rules": 0, "llm-guided": 1, "llm-autonomous": 2}
    runs = sorted(runs, key=lambda r: (r.get("dataset", ""), r.get("condition", ""), order.get(r["diagnoser"], 9)))
    lines = [f"# {title}", "",
             "每一行是一次评测。“处置正确”指安全门放行的动作能修好故障或者把单派给了对口团队；"
             "“转人工”是安全的兜底；“没有有效动作”指这一轮既没有放行能修好它的动作、也没有派单"
             "（下发被安全门拒绝而方案里没有派单，或者放行的动作只修了一部分；闭环里这类故障随后会转人工）；"
             "“派错团队”和“错误下发”是真正的错误。"
             "处置正确、被盖住、转人工、没有有效动作、派错团队、错误下发这六列加上没有检出的故障，等于故障总数。", "",
             "| 数据 | 条件 | 系统 | 故障 | 检出 | 说对原因 | 处置正确 | 被盖住 | 转人工 | 没有有效动作 | 派错团队 | 错误下发 | 无故障事件误判 | 自信判错 | 输入 token | 每事件秒 |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in runs:
        s = r["summary"]
        g = (s.get("fault_groups") or {}).get("all") or _tally([])
        u = s["llm_usage"]
        lines.append(
            f"| {r.get('dataset', '-')} | {r.get('condition', '-')} | {_system_name(r)} | {g['n']} | {g['detected']} | "
            f"{g['named']} | {g['handled']} | {g['shadowed']} | {g['to_human']} | {g['no_action']} | {g['wrong_ticket']} | "
            f"{g['wrong_write']} | {s['false_diagnoses']} | {s.get('confident_wrong', 0)} | "
            f"{u['prompt_tokens']:,} | {s.get('avg_seconds_per_incident', '-')} |")
    # 按难题分组
    tags = [k for k in GROUP_NAMES if k not in ("all",) and any(k in (r["summary"].get("fault_groups") or {}) for r in runs)]
    if any(t not in ("known", "plain") for t in tags):
        lines += ["", "## 按难题分组（说对原因 / 处置正确 / 故障数）", "",
                  "| 数据 | 条件 | 系统 | " + " | ".join(GROUP_NAMES[t] for t in tags) + " |",
                  "|---|---|---|" + "---|" * len(tags)]
        for r in runs:
            fg = r["summary"].get("fault_groups") or {}
            cells = [f"{fg[t]['named']} / {fg[t]['handled']} / {fg[t]['n']}" if t in fg else "-" for t in tags]
            lines.append(f"| {r.get('dataset', '-')} | {r.get('condition', '-')} | {_system_name(r)} | " + " | ".join(cells) + " |")
    # 同一份数据、同一个条件下，各系统结论不同的故障
    groups: dict[tuple, list[dict]] = {}
    for r in runs:
        groups.setdefault((r.get("dataset", "-"), r.get("condition", "-")), []).append(r)
    diff_lines = []
    for (ds, cond), rs in groups.items():
        if len(rs) < 2:
            continue
        keys = {}
        for r in rs:
            for f in r["faults"]:
                keys.setdefault((f["type"], f["cell_id"]), {})[_system_name(r)] = f
        for (ftype, cell), by in sorted(keys.items()):
            sig = {(f["named"], f["outcome"]) for f in by.values()}
            if len(sig) > 1:
                any_f = next(iter(by.values()))
                tag = "、".join(GROUP_NAMES.get(t, t) for t in any_f.get("tags", [])) or "-"
                what = "；".join(f"{name}：{'说对' if f['named'] else '没说对'}，{OUTCOME_NAMES.get(f['outcome'], '-')}"
                                for name, f in by.items())
                diff_lines.append(f"| {ds} | {cond} | {ftype} @ {cell} | {any_f.get('n_affected', '-')} | {tag} | {what} |")
    if diff_lines:
        lines += ["", "## 各系统结论不同的故障", "", "| 数据 | 条件 | 故障 | 影响小区数 | 难题 | 各系统的结论 |",
                  "|---|---|---|---|---|---|"] + diff_lines
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- 多次闭环运行的汇总（第 6 步起）
ARM_NAMES = {"step4": "第 4 步的流程", "step5": "第 5 步的流程", "step6": "第 6 步的流程", "step7": "第 7 步的流程",
             "step8": "第 8 步的流程", "step9": "第 9 步"}


def _kept_why(e: dict) -> str:
    """到评测结束都没有回滚的副作用，是怎么留下来的（e 是考题记分里的一行）。"""
    if e["attributed"]:
        return "misjudged"
    return {"auto_resolved": "passed", "partial": "partial"}.get(e["outcome"] or "", "open")


def _loops_tally(cards: list[dict]) -> dict:
    """把几次闭环运行的记分卡合在一起数。平均恢复用时按故障平均（不是按运行平均）。"""
    mean = lambda xs: round(sum(xs) / len(xs), 1) if xs else None  # noqa: E731
    total = lambda k: sum(c["summary"].get(k) or 0 for c in cards)  # noqa: E731
    real = [r for c in cards for r in c["faults"] if not r["no_service_impact"]]
    auto = [r for r in real if r["expected_handler"] == "auto"]
    # 修好之后又坏掉的故障分两种：下发带来了副作用、应该回滚的（hit），和正确的修复被误撤的（unjust）
    undone, unjust = 0, []
    for c in cards:
        ev = (c.get("stress") or {}).get("events", [])
        hit = {e["fault_under_repair"] for e in ev if e["kind"] == "side_effect" and (e["rolled_back"] or e.get("reapplied_utc"))}
        back = [r for r in c["faults"] if r["relapses"] and not r["no_service_impact"]]
        undone += sum(r["fault_id"] in hit for r in back)
        unjust += [r for r in back if r["fault_id"] not in hit]
    events = [e for c in cards for e in (c.get("stress") or {}).get("events", [])]
    chained = [e for e in events if e["kind"] == "chained" and e["started"]]
    fixes = [e for e in chained if e["on_real_fault"]]
    side = [e for e in events if e["kind"] == "side_effect"]
    usage = [c["summary"]["llm_usage"] for c in cards]
    return dict(
        runs=len(cards), faults=len(real), auto=len(auto),
        auto_resolved=sum(r["resolved_by"] == "auto" for r in auto),
        auto_by_human=sum(r["resolved_by"] in ("human", "redispatch", "field") for r in auto),
        auto_unresolved=sum(r["resolved_by"] is None for r in auto),
        relapsed=sum(bool(r["relapses"]) for r in real), relapsed_for_side_effect=undone,
        relapsed_unjust=len(unjust), relapsed_unjust_restored=sum(r["resolved_by"] == "auto" for r in unjust),
        rollbacks=total("rollbacks"), deferred=total("deferred_rollbacks"),
        mttr=mean([r["mttr_h"] for r in real if r["mttr_h"] is not None]),
        mttr_auto=mean([r["mttr_h"] for r in auto if r["mttr_h"] is not None]),
        unresolved=sum(r["resolved_by"] is None for r in real),
        stray=total("stray_writes"), tickets=total("tickets"), to_human=total("tickets_to_human"),
        returned=total("tickets_returned_ever"), kept=total("kept_despite_others"),
        not_kept=total("attribution_failed"), spawned=total("spawned_cases"),
        kept_real=total("kept_on_real_fault"), kept_other_real=total("kept_with_real_other_fault"),
        llm_calls=sum(u["llm_calls"] for u in usage), prompt_tokens=sum(u["prompt_tokens"] for u in usage),
        cached_tokens=sum(u["cached_tokens"] for u in usage), completion_tokens=sum(u["completion_tokens"] for u in usage),
        stress=bool(events), chained=len(chained), chained_fixes=len(fixes),
        chained_fixes_kept=sum(not e["rolled_back"] for e in fixes),
        chained_other=len(chained) - len(fixes),
        chained_other_kept=sum(not e["rolled_back"] for e in chained if not e["on_real_fault"]),
        chained_fixes_restored=sum(not e["rolled_back"] and e.get("reapplied_utc") is not None for e in fixes),
        side=len(side), side_now=sum(e["rolled_back"] and not e["deferred"] for e in side),
        side_late=sum(e["rolled_back"] and e["deferred"] for e in side), side_kept=sum(not e["rolled_back"] for e in side),
        **{f"side_kept_{k}": sum(not e["rolled_back"] and _kept_why(e) == k for e in side) for k in ("misjudged", "passed", "partial", "open")},
        side_exposure=mean([e["exposure_h"] for e in side]),
        masked=sum(bool(e.get("mask")) for e in side), masked_kept=sum(bool(e.get("mask")) and not e["rolled_back"] for e in side),
        trials=total("trials"), trials_confirmed=total("trials_confirmed"), trials_exonerated=total("trials_exonerated"),
        trials_confounded=total("trials_confounded"),
        trials_other=total("trials_unclear") + total("trials_superseded") + total("trials_open"),
        # 有没有副作用只有考题说得清；没有考题的运行没有这个真值，不判对错
        trials_wrong=(sum(c["stress"]["summary"].get("trials_wrong", 0) for c in cards)
                      if cards and all(c.get("stress") for c in cards) else None),
        reapplied=total("reapplied"), reapplied_ok=total("reapplied_ok"), reapply_blocked=total("reapply_blocked"),
        minor_watched=total("minor_watched"),
        **{k: total(k) for k in ("corrected", "corrected_on_real_fault", "corrected_by_log", "corrected_by_relief", "hidden_worse",
                                 "forgiven", "final_rollbacks", "stray_left", "planned_offsets", "planned_rewritten", "planned_left",
                                 "planned_logged", "planned_logged_rewritten", "planned_logged_left",
                                 "own_corrections", "own_corrections_kept", "mild_leftovers", "trials_exonerated_flat")})


def stress_text(st: dict) -> str:
    """考题配置的一句话说明（st 是 run.json 里的 stress）。"""
    late = st.get("side_delay_hours")
    parts = [(st.get("chained"), "在附近再出一个独立故障"),
             (st.get("side_effect"), "带来一个只有回滚才会消失的副作用"),
             (st.get("masked"), "带来这样一个副作用、同时旁边还出一个真实的独立故障" if st.get("side_effect")
              else "带来一个只有回滚才会消失的副作用、同时旁边还出一个真实的独立故障")]
    return "，".join(f"{p:.0%} 的概率{what}" for p, what in parts if p) + (f"；副作用在下发后 0~{late:g} 小时里才出现" if late else "")


def loops_summary_md(runs: list[dict], title: str = "闭环评测汇总") -> str:
    """把同一种配置下的多次闭环运行（不同种子 × 不同流程）汇总成对比表。

    runs 的每一项是 dict(meta=<运行目录里的 run.json>, card=<scorecard.json>)。流程按 run.json 里的 arm 分组；
    第 6 步那时的运行目录没有这一项，看 compat，也没有的就是当时的缺省行为，即第 6 步。
    表里的数字是把各个种子的故障放在一起数出来的。
    """
    arm_of = lambda m: m.get("arm") or m.get("compat") or "step6"  # noqa: E731
    arms = [a for a in ARM_NAMES if any(arm_of(r["meta"]) == a for r in runs)]
    by_arm = {a: sorted((r for r in runs if arm_of(r["meta"]) == a), key=lambda r: r["meta"]["seed"]) for a in arms}
    tally = {a: _loops_tally([r["card"] for r in by_arm[a]]) for a in arms}
    m0 = runs[0]["meta"]
    seeds = {a: [r["meta"]["seed"] for r in by_arm[a]] for a in arms}
    system = (f"模型 {m0.get('model')}（{m0.get('mode')}）" if m0.get("diagnoser") == "llm" else "规则基线")
    lines = [f"# {title}", "",
             f"- 系统：{system}；每次运行 {m0.get('sites')} 个站、{m0.get('hours'):g} 小时",
             f"- 种子：{'、'.join(str(x) for x in seeds[arms[0]])}"
             + ("" if all(seeds[a] == seeds[arms[0]] for a in arms) else "（各流程的种子不完全相同，见下面逐次运行的表）")]
    if m0.get("perturbation"):
        lines.append(f"- 观测扰动：{m0['perturbation']}")
    st = m0.get("stress")
    if st:
        lines.append(f"- 构造的考题：每次自动下发之后，{stress_text(st)}")
    pct = lambda k, n: f"{k}（{k / n:.0%}）" if n else str(k)  # noqa: E731
    val = lambda v: "-" if v is None else f"{v:,}" if isinstance(v, int) else str(v)  # noqa: E731
    rows = [
        ("运行次数", lambda t: t["runs"]),
        ("有业务影响的故障", lambda t: t["faults"]),
        ("应该由闭环自动修复的故障", lambda t: t["auto"]),
        ("　闭环自己修好", lambda t: pct(t["auto_resolved"], t["auto"])),
        ("　由人修好", lambda t: t["auto_by_human"]),
        ("　评测结束时还没修好", lambda t: t["auto_unresolved"]),
        ("修好之后又被改回去的故障", lambda t: t["relapsed"]),
        ("　正确的修复被误撤的", lambda t: t["relapsed_unjust"]),
        ("　　之后又由闭环自己修好的", lambda t: t["relapsed_unjust_restored"]),
        ("自动下发之后被回滚的案", lambda t: t["rollbacks"]),
        ("　其中事后补回滚", lambda t: t["deferred"]),
        ("全部故障：已恢复的平均用时（小时）", lambda t: t["mttr"]),
        ("全部故障：评测结束时还没恢复", lambda t: t["unresolved"]),
        ("应自动修复的故障：已恢复的平均用时（小时）", lambda t: t["mttr_auto"]),
        ("误操作（对没有故障的小区下发，且没有被验证为有益）", lambda t: t["stray"]),
        *([("　其中评测结束时仍在生效的", lambda t: t["stray_left"])] if {"step8", "step9"} & set(arms) else []),
        ("工单总数", lambda t: t["tickets"]),
        ("　其中转人工", lambda t: t["to_human"]),
        ("　被专业团队退回过的", lambda t: t["returned"]),
        ("验证时动作目标已恢复、周边另有异常：判定无关并保留变更", lambda t: t["kept"]),
        ("　不能证明无关，按原规则处理", lambda t: t["not_kept"]),
        ("　由此另立的案", lambda t: t["spawned"]),
        ("　保留的下发里，修的是真实故障的", lambda t: t["kept_real"]),
        ("　保留的下发里，周边那些小区上确实另有注入故障的", lambda t: t["kept_other_real"]),
    ]
    if any(t["corrected"] for t in tally.values()):
        rows += [
            ("症状没有恢复，但能证明改对了：保留修复，症状另行诊断", lambda t: t["corrected"]),
            ("　其中修的确实是注入的故障", lambda t: pct(t["corrected_on_real_fault"], t["corrected"])),
            ("　依据是日志里有据可查的误改，下发那一刻也看得见好转", lambda t: t["corrected_by_log"]),
            ("　没有日志，依据是下发那一刻看得见的好转", lambda t: t["corrected_by_relief"]),
        ]
    if "step9" in arms:
        rows += [
            ("本次下发纠正的改动离下发不到半小时：核对证据时不再当成别人的干扰", lambda t: t["own_corrections"]),
            ("　据此保留了修复", lambda t: t["own_corrections_kept"]),
            ("归因不成立、但剩下说不清来历的异常都很轻微（第 8 步先保留，第 9 步按原来的规则处理）", lambda t: t["mild_leftovers"]),
        ]
    if any(t["planned_offsets"] for t in tally.values()):
        rows += [("参数按规划就偏离典型值的小区", lambda t: t["planned_offsets"]),
                 ("　被“改回典型值”的（改错了）", lambda t: t["planned_rewritten"]),
                 ("　评测结束时还没有改回规划值的", lambda t: t["planned_left"]),
                 ("　其中最近才按规划调整、日志里有记录的", lambda t: t["planned_logged"]),
                 ("　　被“改回典型值”的（改错了）", lambda t: t["planned_logged_rewritten"]),
                 ("　　评测结束时还没有改回规划值的", lambda t: t["planned_logged_left"])]
    if any(t["stress"] for t in tally.values()):
        rows[7:7] = [("　其中是因为下发带来了副作用、应该回滚的", lambda t: t["relapsed_for_side_effect"])]
    if any(t["chained"] for t in tally.values()):
        rows += [
            ("考题一：下发之后附近紧接着出现独立的新故障", lambda t: t["chained"]),
            ("　下发本身是在修真实故障的", lambda t: t["chained_fixes"]),
            ("　　这次下发被保留（应该保留）", lambda t: pct(t["chained_fixes_kept"], t["chained_fixes"])),
            *([("　　　其中回滚过、又重新下发的", lambda t: t["chained_fixes_restored"])]
              if any(t["chained_fixes_restored"] for t in tally.values()) else []),
            ("　　这次下发被回滚", lambda t: t["chained_fixes"] - t["chained_fixes_kept"]),
            ("　下发本身不是在修真实故障的", lambda t: t["chained_other"]),
            ("　　这次下发被保留", lambda t: t["chained_other_kept"]),
        ]
    if any(t["side"] for t in tally.values()):
        rows += [
            ("考题二：下发带来了副作用", lambda t: t["side"]),
            ("　验证时当场回滚（应该回滚）", lambda t: pct(t["side_now"], t["side"])),
            ("　事后补回滚", lambda t: t["side_late"]),
            ("　到评测结束没有回滚", lambda t: t["side_kept"]),
            ("　　受害小区被判成与动作无关", lambda t: t["side_kept_misjudged"]),
            ("　　验证通过：当时没有看出来，或者还在跟着看", lambda t: t["side_kept_passed"]),
            ("　　按“部分改善”保留，转人工跟进", lambda t: t["side_kept_partial"]),
            ("　　下发不久，评测结束时还没有验证完", lambda t: t["side_kept_open"]),
            ("　副作用平均持续（小时）", lambda t: t["side_exposure"]),
        ]
        if any(t["masked"] for t in tally.values()):
            rows += [("　其中旁边同时还有一个真实独立故障的", lambda t: t["masked"]),
                     ("　　到评测结束没有回滚", lambda t: t["masked_kept"])]
    if any(t["trials"] for t in tally.values()):
        rows += [
            ("因为周边异常而回滚、当作试验的", lambda t: t["trials"]),
            ("　周边随着回滚好转，坐实是副作用", lambda t: t["trials_confirmed"]),
            ("　周边没有好转", lambda t: t["trials_exonerated"]),
            *([("　　其中只排除得了“好了一半以上”、看不到好转的", lambda t: t["trials_exonerated_flat"])] if "step9" in arms else []),
            ("　分不清是回滚还是别的处置起了作用", lambda t: t["trials_confounded"]),
            ("　看不出来、作废或者还没有结论", lambda t: t["trials_other"]),
            ("　结论（坐实或者无关）和真值不一致的", lambda t: t["trials_wrong"]),
            ("试验之后重新下发的", lambda t: t["reapplied"]),
            ("　重新下发之后验证通过", lambda t: t["reapplied_ok"]),
            ("　没有条件重新下发、留给人工", lambda t: t["reapply_blocked"]),
            ("验证通过、但周边有轻微异常而跟着看的", lambda t: t["minor_watched"]),
        ]
    if any(t["llm_calls"] for t in tally.values()):
        rows += [("模型调用次数", lambda t: t["llm_calls"]),
                 ("模型输入 token", lambda t: t["prompt_tokens"]),
                 ("　其中缓存命中", lambda t: t["cached_tokens"]),
                 ("模型输出 token", lambda t: t["completion_tokens"])]
    lines += ["", "## 合计", "", "| 指标 | " + " | ".join(ARM_NAMES[a] for a in arms) + " |", "|---|" + "---|" * len(arms)]
    for name, fn in rows:
        lines.append(f"| {name} | " + " | ".join(val(fn(tally[a])) for a in arms) + " |")
    head = ["种子", "流程", "故障", "应自动修复", "闭环自己修好", "又被改回去", "回滚", "没恢复", "平均恢复用时", "误操作", "工单",
            "判定无关并保留"]
    chained, side = (any(t[k] for t in tally.values()) for k in ("chained", "side"))
    head += ["考题一：保留/修真实故障的下发"] * chained + ["考题二：回滚/副作用"] * side
    lines += ["", "## 逐次运行", "", "| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for seed in sorted({r["meta"]["seed"] for r in runs}):
        for a in arms:
            for r in by_arm[a]:
                if r["meta"]["seed"] != seed:
                    continue
                t = _loops_tally([r["card"]])
                row = [seed, ARM_NAMES[a], t["faults"], t["auto"], t["auto_resolved"], t["relapsed"], t["rollbacks"],
                       t["unresolved"], val(t["mttr"]), t["stray"], t["tickets"], t["kept"]]
                row += [f"{t['chained_fixes_kept']}/{t['chained_fixes']}"] * chained + [f"{t['side_now'] + t['side_late']}/{t['side']}"] * side
                lines.append("| " + " | ".join(str(x) for x in row) + " |")
    return "\n".join(lines) + "\n"
