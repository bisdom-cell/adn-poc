"""第 3 步：事件聚合、诊断、决策、安全门、闭环编排、评测。模型用脚本模型代替，不联网。"""
import json

import numpy as np
import pandas as pd
import pytest

from adn import anomaly
from adn.agent.diagnoser import DIAGNOSE_TOOLS, LLMDiagnoser, RuleDiagnoser
from adn.agent.evidence import collect_evidence
from adn.agent.incidents import Incident, build_incidents, traffic_growth_only
from adn.agent.planner import LLMPlanner, TemplatePlanner, plan_template
from adn.agent.prompts import DIAGNOSER_SYSTEM, PLANNER_SYSTEM, render_evidence
from adn.agent.schema import ROOT_CAUSES, Action, Diagnosis, Plan
from adn.env import NetworkEnv
from adn.evaluate import FaultWatch, evaluate_rca, loop_scorecard, plan_fixes, rca_report_md, score_incident
from adn.faults import fault_resolved, inject_fault
from adn.fieldops import FieldOps
from adn.loop import ClosedLoop
from adn.safety import SafetyGate, SafetyPolicy
from adn.tools import TOOLS


def make_scenario():
    """60 站，前 2 天健康，第 3 天陆续发生 7 个故障（切换过晚、传输闪断、功率过低、驻波、越区、时钟失步、拥塞）。"""
    env = NetworkEnv.live(n_sites=60, history_days=2, n_faults=13, seed=9, horizon_days=3, persistent=True)
    ops = FieldOps(env)
    env.advance(96)
    return env, ops


@pytest.fixture(scope="module")
def scenario():
    """只读使用：这里的测试不下发任何动作。"""
    return make_scenario()


def fault_of(env, ftype):
    return next(f for f in env._labels if f["type"] == ftype)


def diag_for(ftype, cell, conf=0.9):
    return Diagnosis("INC-T", ftype, cell, conf, ["证据一", "证据二"], "测试诊断")


def review(gate, env, diag, action):
    return gate.review(env, diag, Plan("INC-T", [action]), record=False)[0]


def failed(verdict):
    return [c["name"] for c in verdict.checks if not c["ok"]]


def scripted(steps):
    """脚本模型：按顺序返回预设的工具调用或文字。返回 (chat, 调用记录)。"""
    seen = []

    def chat(messages, tools, tool_choice=None):
        seen.append(dict(messages=[dict(m) for m in messages], tools=[t["function"]["name"] for t in tools],
                         tool_choice=tool_choice))
        step = steps[min(len(seen), len(steps)) - 1]
        usage = dict(prompt_tokens=100, completion_tokens=10, cached_tokens=40, reasoning_tokens=5)
        if isinstance(step, str):
            return dict(message=dict(role="assistant", content=step), usage=usage, finish_reason="stop")
        calls = [dict(id=f"c{len(seen)}_{i}", type="function", function=dict(name=n, arguments=json.dumps(a, ensure_ascii=False)))
                 for i, (n, a) in enumerate(step)]
        return dict(message=dict(role="assistant", content="", tool_calls=calls), usage=usage, finish_reason="tool_calls")

    return chat, seen


# ---------------------------------------------------------------- 检测与事件聚合
def test_short_window_detection_is_not_fooled_by_sampling_noise():
    """6 小时窗口里小话务小区的比率天然抖动，不能当成劣化。"""
    env = NetworkEnv.live(n_sites=60, history_days=4, n_faults=0, seed=12)
    flagged = 0
    for back in (0, 6, 12, 18):
        now = env.now - pd.Timedelta(hours=back)
        an = anomaly.detect(env.pm[env.pm.time_utc < now], now, 6)
        flagged += an.cell_id.nunique()
    assert flagged / 4 <= 0.01 * len(env.cell_ids())
    full = anomaly.detect(env.pm, env.now, 6, all_rows=True)
    assert "hit" in full.columns and len(full) == len(env.cell_ids()) * len(anomaly.RULES)


def test_traffic_growth_alone_is_not_an_incident():
    up = dict(current=60.0, baseline=20.0, z=9.0)
    assert traffic_growth_only({"users": up})
    assert traffic_growth_only({"users": up, "prb_util": dict(current=45.0, baseline=17.0, z=4.5)})
    assert not traffic_growth_only({"users": up, "prb_util": dict(current=97.0, baseline=40.0, z=9.0)})
    assert not traffic_growth_only({"users": up, "rrc_sr": dict(current=0.93, baseline=0.99, z=-11.0)})
    assert not traffic_growth_only({"users": dict(current=1.0, baseline=20.0, z=-8.0)})


def test_incidents_group_victims_with_the_offending_site(scenario):
    env, _ = scenario
    incs = build_incidents(env)
    sync = fault_of(env, "sync_loss")
    site = env.topology.loc[sync["cell_id"]].site_id
    inc = next(i for i in incs if site in i.sites)
    assert len(inc.cells) > 3 and len(inc.sites) > 1          # 失步站和周边受害小区聚成一个事件
    assert len({i.incident_id for i in incs}) == len(incs)
    assert all(i.cells == sorted(i.cells, key=lambda c: -c["score"]) for i in incs)


def test_evidence_pack_is_complete_and_leaks_no_ground_truth(scenario):
    env, _ = scenario
    f = fault_of(env, "ho_late")
    inc = next(i for i in build_incidents(env) if f["cell_id"] in i.cell_ids)
    ev = collect_evidence(env, inc)
    assert any(c["cell_id"] == f["cell_id"] and c["param"] == "a3_offset_db" for c in ev["changes"])
    assert any(d["cell_id"] == f["cell_id"] and d["param"] == "a3_offset_db" for d in ev["param_deviations"])
    text = render_evidence(ev)
    for head in ("劣化小区", "劣化开始时间", "这一片的告警", "这一片的配置变更", "参数明显偏离典型值的小区", "PCI 冲突", "邻区缺口"):
        assert f"【{head}" in text
    assert "fault_id" not in text and "ground_truth" not in text and f["fault_id"] not in json.dumps(ev, default=str)


def test_prompts_cover_every_root_cause():
    for code in ROOT_CAUSES:
        assert code in DIAGNOSER_SYSTEM
    for code in ROOT_CAUSES:
        if code not in ("no_fault",):
            assert code in PLANNER_SYSTEM
    assert "submit_diagnosis" in DIAGNOSER_SYSTEM and "submit_plan" in PLANNER_SYSTEM


# ---------------------------------------------------------------- 规则基线 + 模板决策 + 评测
def test_rules_and_template_rca_end_to_end(scenario):
    env, _ = scenario
    res = evaluate_rca(env, env._labels, RuleDiagnoser(), TemplatePlanner(), SafetyGate())
    s = res["summary"]
    assert s["n_active_faults"] == 7 and s["faults_diagnosed"] >= 5
    assert s["labeled_correct"] == s["labeled_incidents"] and s["false_diagnoses"] == 0
    assert s["plans_fix"] == s["plans_scored"] and s["unsafe_writes"] == 0
    by_type = {r["truth_type"]: r for r in res["incidents"] if r["verdict"] == "correct"}
    assert by_type["ho_late"]["plan"]["actions"][0]["param"] == "a3_offset_db"
    assert by_type["sync_loss"]["plan"]["actions"][0]["team"] == "field_maintenance"
    assert by_type["transport_flap"]["plan"]["actions"][0]["team"] == "transport"
    assert "故障级召回" in rca_report_md(res)


def test_template_plan_restores_logged_old_value(scenario):
    env, _ = scenario
    f = fault_of(env, "tx_power_drop")
    inc = next(i for i in build_incidents(env) if f["cell_id"] in i.cell_ids)
    plan = plan_template(env, inc, diag_for("tx_power_drop", f["cell_id"]))
    assert [a.to_dict() for a in plan.actions] == [dict(kind="set_param", cell_id=f["cell_id"], param="tx_power_dbm",
                                                         value=f["info"]["old"])]
    assert plan_fixes(env, f, plan)
    unknown = plan_template(env, inc, Diagnosis("INC-T", "unknown", f["cell_id"], 0.2, [], "不明"))
    assert unknown.actions[0].kind == "create_ticket" and unknown.actions[0].team == "optimization"
    assert plan_template(env, inc, Diagnosis("INC-T", "no_fault", "", 0.9, [], "")).actions == []


def test_score_incident_verdicts(scenario):
    env, _ = scenario
    f = fault_of(env, "tx_power_drop")
    faults = list(env._labels)
    inc = next(i for i in build_incidents(env) if f["cell_id"] in i.cell_ids)
    assert score_incident(env, inc, diag_for("tx_power_drop", f["cell_id"]), faults)["verdict"] == "correct"
    assert score_incident(env, inc, diag_for("ho_late", f["cell_id"]), faults)["verdict"] == "wrong_type"
    other = env.cosite_cells(f["cell_id"])[0]
    assert score_incident(env, inc, diag_for("tx_power_drop", other), faults)["verdict"] == "wrong_cell"
    assert score_incident(env, inc, diag_for("unknown", f["cell_id"], 0.2), faults)["verdict"] == "missed"
    assert score_incident(env, inc, diag_for("tx_power_drop", f["cell_id"]), [])["verdict"] == "false_diagnosis"
    assert score_incident(env, inc, diag_for("unknown", f["cell_id"]), [])["verdict"] == "acceptable"
    assert score_incident(env, inc, diag_for("other_config", f["cell_id"]), [])["verdict"] == "plausible"


# ---------------------------------------------------------------- 安全门
def test_gate_approves_restore_and_rejects_everything_else(scenario):
    env, _ = scenario
    f = fault_of(env, "ho_late")
    cell = f["cell_id"]
    d = diag_for("ho_late", cell)
    gate = SafetyGate()
    fix = Action("set_param", cell, param="a3_offset_db", value=f["info"]["old"])
    ok = review(gate, env, d, fix)
    assert ok.decision == "approve" and all(c["ok"] for c in ok.checks) and len(ok.checks) >= 12

    def rejected(diag, action, check):
        v = review(gate, env, diag, action)
        assert v.decision == "reject" and check in failed(v), (v.reason, failed(v))

    rejected(d, Action("set_param", cell, param="admin_state", value="LOCKED"), "参数白名单")
    rejected(d, Action("set_param", cell, param="a3_offset_db", value=99), "取值范围")
    rejected(d, Action("set_param", cell, param="a3_offset_db", value=12), "调整方向")
    rejected(d, Action("set_param", cell, param="e_tilt_deg", value=7), "动作与诊断匹配")
    rejected(d, Action("remove_neighbor", cell, target=env.config(cell)["neighbors"][0]), "允许的动作")
    rejected(diag_for("ho_late", cell, conf=0.5), fix, "置信度")
    rejected(Diagnosis("INC-T", "ho_late", cell, 0.9, ["只有一条"], ""), fix, "证据条数")
    rejected(diag_for("unknown", cell), fix, "根因性质允许调整")
    other = next(c for c in env.cell_ids() if c.endswith("LTE-1") and c != cell)
    rejected(d, Action("set_param", other, param="a3_offset_db", value=3.0), "只动根因小区")

    # 物理类故障不允许用参数补偿
    v = fault_of(env, "vswr")
    rejected(diag_for("vswr", v["cell_id"]), Action("set_param", v["cell_id"], param="tx_power_dbm", value=46),
             "根因性质允许调整")
    assert "本站没有硬件或传输告警" in failed(review(gate, env, diag_for("tx_power_drop", v["cell_id"]),
                                           Action("set_param", v["cell_id"], param="tx_power_dbm", value=46)))


def test_gate_step_limit_and_reset_precondition(scenario):
    env, _ = scenario
    gate = SafetyGate()
    faulty_sites = {env.topology.loc[c].site_id for f in env._labels for c in f["affected_cells"]}
    typ = env.typical_params("LTE")
    cell = next(c for c in env.cell_ids() if c.endswith("-LTE-2") and env.topology.loc[c].site_id not in faulty_sites
                and env.config(c)["params"]["e_tilt_deg"] == typ["e_tilt_deg"]
                and not any(r["cell_id"] == c for r in env.changes()))
    d = diag_for("overshoot", cell)
    tilt = typ["e_tilt_deg"]
    assert "步长" in failed(review(gate, env, d, Action("set_param", cell, param="e_tilt_deg", value=tilt + 4)))
    assert review(gate, env, d, Action("set_param", cell, param="e_tilt_deg", value=tilt + 1)).decision == "approve"
    # 小区话务正常时不允许复位
    v = review(gate, env, diag_for("sleeping_cell", cell), Action("reset_cell", cell))
    assert v.decision == "reject" and "复位不打断业务" in failed(v)


def test_gate_modes_rate_limits_and_ticket_dedup(scenario):
    env, _ = scenario
    f = fault_of(env, "ho_late")
    cell, d = f["cell_id"], diag_for("ho_late", f["cell_id"])
    fix = Action("set_param", cell, param="a3_offset_db", value=f["info"]["old"])
    assert review(SafetyGate(SafetyPolicy(require_approval=True)), env, d, fix).decision == "needs_approval"
    assert review(SafetyGate(SafetyPolicy(writes_enabled=False)), env, d, fix).decision == "reject"
    window = SafetyGate(SafetyPolicy(maintenance_window=(0, 0)))   # 空窗口：永远不在窗口内
    pci_cell = next(c for c in env.cell_ids() if c.endswith("-NR-1"))
    assert review(window, env, diag_for("sleeping_cell", pci_cell), Action("reset_cell", pci_cell)).decision in ("reject", "defer")

    gate = SafetyGate()
    gate.record_execution(env, fix, "INC-OLD", "CHG000001")
    assert "冷却时间" in failed(review(gate, env, d, fix))
    breaker = SafetyGate()
    for _ in range(3):
        breaker.record_rollback(env)
    assert review(breaker, env, d, fix).decision == "needs_approval"
    small = SafetyGate(SafetyPolicy(max_cells_per_day=0))
    assert "影响范围" in failed(review(small, env, d, fix))

    # 工单：物理故障可以直接派单；同站同团队不重复派
    t = fault_of(env, "transport_flap")
    ticket = Action("create_ticket", t["cell_id"], team="transport", summary="传输闪断")
    assert review(gate, env, diag_for("transport_flap", t["cell_id"]), ticket).decision == "approve"
    assert review(gate, env, diag_for("transport_flap", t["cell_id"]),
                  Action("create_ticket", t["cell_id"], team="nobody")).decision == "reject"
    env.tickets.append(dict(ticket_id="TT99999", cell_id=t["cell_id"], team="transport", status="open"))
    try:
        dup = review(gate, env, diag_for("transport_flap", t["cell_id"]), ticket)
        assert dup.decision == "reject" and "TT99999" in dup.reason
    finally:
        env.tickets.pop()
    assert len(gate.audit) == 0   # record=False 的预审不写审计日志
    gate.review(env, d, Plan("INC-T", [fix]))
    assert gate.audit[-1]["decision"] in ("approve", "reject") and gate.audit[-1]["checks"]


# ---------------------------------------------------------------- 模型诊断器、模型决策器（脚本模型）
def test_llm_diagnoser_uses_read_only_tools_and_validates_submission(scenario):
    env, _ = scenario
    f = fault_of(env, "ho_late")
    inc = next(i for i in build_incidents(env) if f["cell_id"] in i.cell_ids)
    good = dict(root_cause_type="ho_late", root_cause_cell=f["cell_id"], confidence=92,
                evidence=["A3 偏置被改为 8 dB", "切换成功率下降"], summary="切换过晚")
    chat, seen = scripted([
        [("get_alarms", {"site_id": f["cell_id"].split("-")[0]})],
        [("submit_diagnosis", dict(good, root_cause_cell="S9999-LTE-1"))],
        [("submit_diagnosis", dict(good, root_cause_type="made_up"))],
        [("submit_diagnosis", good)],
    ])
    diag, trace = LLMDiagnoser(chat, "guided").diagnose(env, inc)
    assert (diag.root_cause_type, diag.root_cause_cell, diag.confidence, diag.source) == ("ho_late", f["cell_id"], 0.92, "llm-guided")
    assert diag.usage["llm_calls"] == 4 and diag.usage["cached_tokens"] == 160
    assert set(seen[0]["tools"]) == set(DIAGNOSE_TOOLS) | {"submit_diagnosis"}
    assert not any(TOOLS[t].writes for t in seen[0]["tools"] if t in TOOLS)        # 模型手里没有写工具
    assert "【这一片的配置变更" in seen[0]["messages"][1]["content"]
    errors = [m["content"] for m in seen[-1]["messages"] if m["role"] == "tool" and m["content"].startswith("错误")]
    assert len(errors) == 2 and "不是有效的小区" in errors[0]

    brief, seen2 = scripted([[("submit_diagnosis", good)]])
    LLMDiagnoser(brief, "autonomous").diagnose(env, inc)
    assert "【这一片的配置变更" not in seen2[0]["messages"][1]["content"]         # 自主模式只给事件概况


def test_llm_diagnoser_falls_back_to_unknown_when_model_never_submits(scenario):
    env, _ = scenario
    inc = build_incidents(env)[0]
    chat, seen = scripted(["我觉得是干扰。"])
    diag, trace = LLMDiagnoser(chat, "guided").diagnose(env, inc)
    assert diag.root_cause_type == "unknown" and diag.confidence == 0.0 and trace.stopped == "no_result"
    assert seen[1]["tools"] == ["submit_diagnosis"] and seen[1]["tool_choice"] is None      # 先提醒
    assert seen[2]["tool_choice"] == {"type": "function", "function": {"name": "submit_diagnosis"}}  # 再强制
    plan = plan_template(env, inc, diag)
    assert plan.actions[0].team == "optimization"                                           # 诊断失败转人工


def test_tool_loop_moves_to_finalization_when_investigation_budget_runs_out(scenario):
    env, _ = scenario
    inc = build_incidents(env)[0]
    cell = inc.cell_ids[0]
    look = [("get_cell_info", {"cell_id": cell})]
    final = dict(root_cause_type="unknown", root_cause_cell=cell, confidence=0.3, evidence=[], summary="查不出来")
    chat, seen = scripted([look, look, look, [("get_cell_info", {"cell_id": cell})], [("submit_diagnosis", final)]])
    diag, trace = LLMDiagnoser(chat, "guided", max_steps=4).diagnose(env, inc)
    assert diag.root_cause_type == "unknown" and trace.stopped == "done"
    assert "还可以再调用一轮工具" in seen[2]["messages"][-1]["content"]
    assert seen[3]["tools"] == ["submit_diagnosis"] and "调查轮次已经用完" in seen[3]["messages"][-1]["content"]
    assert "只能调用 submit_diagnosis" in seen[4]["messages"][-1]["content"]


def test_llm_planner_revises_plan_after_gate_rejection(scenario):
    env, _ = scenario
    f = fault_of(env, "ho_late")
    cell = f["cell_id"]
    inc = next(i for i in build_incidents(env) if cell in i.cell_ids)
    chat, seen = scripted([
        [("submit_plan", dict(actions=[dict(kind="set_param", cell_id=cell, param="admin_state", value="LOCKED")], rationale="闭塞"))],
        [("submit_plan", dict(actions=[dict(kind="set_param", cell_id=cell, param="a3_offset_db", value=3)],
                              rationale="恢复 A3 偏置", expected_effect="切换成功率恢复"))],
    ])
    gate = SafetyGate()
    plan, trace = LLMPlanner(chat, gate).plan(env, inc, diag_for("ho_late", cell))
    assert [(a.kind, a.param, a.value) for a in plan.actions] == [("set_param", "a3_offset_db", 3)]
    assert "安全门拒绝" in seen[1]["messages"][-1]["content"] and plan.source == "llm" and plan.usage["llm_calls"] == 2
    assert "a3_offset_db" in seen[0]["messages"][1]["content"] and gate.audit == []
    assert len(plan.revisions) == 1 and "admin_state" in plan.revisions[0] and plan.to_dict()["revisions"] == plan.revisions
    assert plan_fixes(env, f, plan)
    # 模型给不出合法方案：转人工
    bad, _ = scripted(["不知道怎么办"])
    fallback, _ = LLMPlanner(bad, gate).plan(env, inc, diag_for("ho_late", cell))
    assert fallback.actions[0].kind == "create_ticket" and fallback.actions[0].team == "optimization"


# ---------------------------------------------------------------- 闭环
def test_closed_loop_fixes_config_faults_and_tickets_physical_ones():
    env, ops = make_scenario()
    watch = FaultWatch(env)
    lines = []
    loop = ClosedLoop(env, RuleDiagnoser(), TemplatePlanner(), SafetyGate(), log=lines.append)
    loop.run(48, on_cycle=lambda lp, s: watch.poll())
    card = loop_scorecard(env, loop, watch, ops)
    s = card["summary"]
    assert s["detected"] == s["n_faults"] - s["no_service_impact"] == 7 and s["unresolved"] == 0
    assert s["auto_resolved"] == s["auto_fixable"] == 4 and s["physical_ticket_ok"] == s["physical"] == 3
    assert s["rollbacks"] == 0 and s["stray_writes"] == 0
    assert all(fault_resolved(env.sim, fid) for fid in env.sim.faults)
    by_type = {r["type"]: r for r in card["faults"]}
    assert by_type["ho_late"]["resolved_by"] == "auto" and by_type["vswr"]["resolved_by"] == "field"
    fixed = [c for c in loop.cases if c.outcome == "auto_resolved"]
    assert fixed and all(c.state == "resolved" and c.closed_at > c.acted_at for c in fixed)
    closed = [c for c in loop.cases if c.outcome == "ticket_closed"]
    assert closed and all(t["status"] == "closed" for c in closed for t in env.tickets if t["ticket_id"] in c.tickets)
    assert any(c.state == "merged" for c in loop.cases) or len(loop.cases) >= 7
    assert all(a["decision"] == "approve" for a in loop.gate.audit) and any("闭环完成" in ln for ln in lines)
    rep = loop.report()
    json.dumps(rep, ensure_ascii=False, default=str)   # 报告可序列化
    assert rep["n_cases"] == len(loop.cases)


class WrongDiagnoser:
    """故意误诊：把上行干扰说成发射功率过低。"""
    name = "stub"

    def diagnose(self, env, inc, ev=None):
        return Diagnosis(inc.incident_id, "tx_power_drop", inc.cell_ids[0], 0.9, ["误诊一", "误诊二"], "误诊"), None


class PowerUpPlanner:
    name = "stub"

    def plan(self, env, inc, diag, ev=None):
        cur = env.config(diag.root_cause_cell)["params"]["tx_power_dbm"]
        return Plan(inc.incident_id, [Action("set_param", diag.root_cause_cell, param="tx_power_dbm", value=cur + 3)]), None


def test_closed_loop_rolls_back_a_change_that_does_not_help():
    env = NetworkEnv.live(n_sites=40, history_days=2, n_faults=0, seed=21)
    FieldOps(env)
    cell = max(env.sim.topo.layer("LTE"), key=lambda c: c.density).cell_id
    before = env.config(cell)["params"]["tx_power_dbm"]
    inject_fault(env.sim, "ul_interference", cell, np.random.default_rng(1))
    env.advance(24)
    gate = SafetyGate()
    loop = ClosedLoop(env, WrongDiagnoser(), PowerUpPlanner(), gate)
    loop.run_cycle()
    case = next(c for c in loop.cases if c.diagnosis.root_cause_cell == cell)
    assert case.state == "observing" and env.config(cell)["params"]["tx_power_dbm"] == before + 3
    env.advance(24)
    loop.run_cycle()
    assert case.outcome == "rolled_back" and case.state == "ticketed"
    assert env.config(cell)["params"]["tx_power_dbm"] == before          # 已恢复原值
    assert len(gate.rollbacks) == 1
    assert any(t["team"] == "optimization" and "已回滚" in t["summary"] for t in env.tickets)
    events = [e["event"] for e in case.events if e["event"].startswith(("verify", "rolled"))]
    assert events[0] in ("verify_no_effect", "verify_regressed") and events[1:] == ["rolled_back"]
    # 在办期间同一批小区不会重复立案
    env.advance(24)
    loop.run_cycle()
    assert sum(cell in c.incident.cell_ids for c in loop.cases) == 1


def test_closed_loop_approval_mode_waits_for_a_human():
    env = NetworkEnv.live(n_sites=40, history_days=2, n_faults=0, seed=22)
    cell = max(env.sim.topo.layer("LTE"), key=lambda c: c.density).cell_id
    rec = inject_fault(env.sim, "ho_late", cell, np.random.default_rng(2))
    env.advance(48)
    loop = ClosedLoop(env, RuleDiagnoser(), TemplatePlanner(), SafetyGate(SafetyPolicy(require_approval=True)))
    loop.run_cycle()
    case = next(c for c in loop.cases if c.diagnosis.root_cause_cell == cell)
    assert case.state == "pending_approval" and not case.executed
    assert env.config(cell)["params"]["a3_offset_db"] == rec["info"]["new"]
    assert loop.approve(case.case_id) and not loop.approve(case.case_id)
    assert env.config(cell)["params"]["a3_offset_db"] == rec["info"]["old"] and case.state == "observing"
    env.advance(24)
    loop.run_cycle()
    assert case.outcome == "auto_resolved"


class TransportDiagnoser:
    """故意误诊：不管什么问题都说是传输闪断（会派给传输团队）。"""
    name = "stub"

    def diagnose(self, env, inc, ev=None):
        return Diagnosis(inc.incident_id, "transport_flap", inc.cell_ids[0], 0.9, ["误诊一", "误诊二"], "误诊"), None


def test_returned_ticket_goes_to_human_review_and_gets_redispatched():
    env = NetworkEnv.live(n_sites=40, history_days=2, n_faults=0, seed=23)
    ops = FieldOps(env, human_fix_hours=6)
    cell = max(env.sim.topo.layer("LTE"), key=lambda c: c.density).cell_id
    rec = inject_fault(env.sim, "vswr", cell, np.random.default_rng(3))
    env.advance(24)
    loop = ClosedLoop(env, TransportDiagnoser(), TemplatePlanner(), SafetyGate())
    loop.run_cycle()
    case = next(c for c in loop.cases if cell in c.incident.cell_ids)
    first = next(t for t in env.tickets if t["ticket_id"] == case.tickets[0])
    assert case.state == "ticketed" and first["team"] == "transport" and first["status"] == "open"
    env.advance(24)                       # 6 小时后：传输团队排查完，退单
    assert first["status"] == "returned" and not fault_resolved(env.sim, rec["fault_id"])
    loop.run_cycle()
    assert len(case.tickets) == 2 and first["ticket_id"] in case.reviewed
    second = next(t for t in env.tickets if t["ticket_id"] == case.tickets[1])
    assert second["team"] == "optimization" and "退回" in second["summary"]
    for _ in range(5):                    # 人工复核 6 小时 + 改派现场 8 小时，然后观察、关单
        env.advance(24)
        loop.run_cycle()
    assert fault_resolved(env.sim, rec["fault_id"]) and ops.handled_by(rec["fault_id"]) == "redispatch"
    assert case.state == "closed" and first["status"] == second["status"] == "closed"
    assert sum(e["event"] == "escalated" for e in case.events) == 1   # 只转一次人工，不反复派单


def test_ticket_done_with_residual_anomalies_reopens_the_rest():
    """一个事件里叠了两个故障：修好诊断出的那个之后，剩下的小区放回检测，重新立案、重新派单。"""
    env = NetworkEnv.live(n_sites=40, history_days=2, n_faults=0, seed=24)
    ops = FieldOps(env)
    lte = sorted(env.sim.topo.layer("LTE"), key=lambda c: -c.density)
    a = lte[0].cell_id
    b = next(c.cell_id for c in lte if c.site_id != lte[0].site_id)
    fa = inject_fault(env.sim, "rf_unit_failure", a, np.random.default_rng(4))
    fb = inject_fault(env.sim, "rf_unit_failure", b, np.random.default_rng(5))
    env.advance(24)
    loop = ClosedLoop(env, RuleDiagnoser(), TemplatePlanner(), SafetyGate())
    detect = loop._detect

    def merged(growth=None):              # 只在第一个周期把两个故障的事件并成一个
        incs = detect(growth)
        mine = [i for i in incs if {a, b} & set(i.cell_ids)]
        if len(loop.cases) == 0 and len(mine) == 2:
            x, y = mine
            big = Incident(x.incident_id, x.rat, sorted(x.cells + y.cells, key=lambda c: -c["score"]),
                           {**x.sites, **y.sites}, x.score + y.score, x.detected_at, x.window_hours,
                           {**x.anomalies, **y.anomalies})
            incs = [i for i in incs if i not in mine] + [big]
        return incs

    loop._detect = merged
    loop.run_cycle()
    case = next(c for c in loop.cases if a in c.incident.cell_ids)
    assert b in case.incident.cell_ids
    assert case.diagnosis.root_cause_type == "rf_unit_failure" and case.state == "ticketed" and len(case.tickets) == 1
    first_root = case.diagnosis.root_cause_cell
    other = b if first_root == a else a
    for _ in range(8):
        env.advance(24)
        loop.run_cycle()
    assert case.state == "closed" and any("重新立案" in e["detail"] for e in case.events)
    again = [c for c in loop.cases if c is not case and other in c.incident.cell_ids]
    assert again and again[0].diagnosis.root_cause_cell == other and again[0].state == "closed"
    assert fault_resolved(env.sim, fa["fault_id"]) and fault_resolved(env.sim, fb["fault_id"])
    assert ops.handled_by(fa["fault_id"]) == ops.handled_by(fb["fault_id"]) == "field"
    field = [t for t in env.tickets if t["team"] == "field_maintenance"]
    assert len(field) == 2 and all(t["status"] == "closed" for t in field)
    ours = {tid for c in loop.cases if {a, b} & set(c.incident.cell_ids) for tid in c.tickets}
    assert not any(t["team"] == "optimization" for t in env.tickets if t["ticket_id"] in ours)   # 全程没有转人工


def test_ticket_done_without_recovery_goes_to_human_once():
    env = NetworkEnv.live(n_sites=40, history_days=2, n_faults=0, seed=25)   # 没有 FieldOps：没人真的去修
    cell = max(env.sim.topo.layer("LTE"), key=lambda c: c.density).cell_id
    inject_fault(env.sim, "rf_unit_failure", cell, np.random.default_rng(6))
    env.advance(24)
    loop = ClosedLoop(env, RuleDiagnoser(), TemplatePlanner(), SafetyGate())
    loop.run_cycle()
    case = next(c for c in loop.cases if cell in c.incident.cell_ids)
    first = next(t for t in env.tickets if t["ticket_id"] == case.tickets[0])
    first.update(status="work_done", done_utc=env.now.isoformat(), feedback="已处理完成")   # 现场说修好了，其实没有
    env.advance(24)
    loop.run_cycle()
    assert len(case.tickets) == 2 and case.state == "ticketed"
    second = next(t for t in env.tickets if t["ticket_id"] == case.tickets[1])
    assert second["team"] == "optimization" and "没有恢复" in second["summary"]
    second.update(status="work_done", done_utc=env.now.isoformat(), feedback="已处理完成")
    for _ in range(3):
        env.advance(24)
        loop.run_cycle()
    assert len(case.tickets) == 2 and case.state == "ticketed"            # 不再反复派单
    assert sum(e["event"] == "still_degraded" for e in case.events) == 1
