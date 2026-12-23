"""第 6 步：验证环节先分清“动作的副作用”和“另一个独立的故障”。模型用测试替身代替，不联网。

每个场景都成对地检查：第 6 步的行为是什么（FlowPolicy.step6()，第 7 步的改动关掉），FlowPolicy.step5() 再关掉之后
是不是和原来一样。第 7 步的缺省行为见 test_step7.py。场景都是同一个小网络：一个小区的功率被误调低，闭环把它改回去（正确的修复），然后看验证环节怎么判。
"""
import argparse
import hashlib
import json
import re
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from adn import agent_cli
from adn.agent.diagnoser import RuleDiagnoser
from adn.agent.evidence import collect_evidence
from adn.agent.planner import TemplatePlanner
from adn.agent.prompts import DIAGNOSER_SYSTEM_V2, PLANNER_SYSTEM_V2, render_brief, render_evidence
from adn.agent.schema import DIAGNOSIS_TOOL_V2, PLAN_TOOL, Action, Diagnosis
from adn.env import NetworkEnv
from adn.evaluate import FaultWatch, loop_report_md, loop_scorecard
from adn.faults import fault_resolved, inject_fault
from adn.fieldops import HUMAN_FIX_HOURS, FieldOps
from adn.flow import UL_NOISE_RISE_DB, FlowPolicy, independent_cause, own_fault_signature
from adn.loop import ClosedLoop
from adn.replay import build_replay, derive, render_replay
from adn.safety import SafetyGate
from adn.stress import CHAIN_TYPES, ActionStress


def _hash(x) -> str:
    text = x if isinstance(x, str) else json.dumps(x, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def events(case) -> list[str]:
    return [e["event"] for e in case.events]


# ---------------------------------------------------------------- 场景
class Recording:
    """包在规则诊断器外面：记下每次诊断看到的事件；claim 不为空时，对“验证时另行诊断”的事件报出预设的结论
    （模拟模型给出一个错误的或者不该被采信的归因）。"""
    name = "rules"

    def __init__(self, claim=None):
        self.inner, self.claim, self.calls = RuleDiagnoser(), claim, []

    def diagnose(self, env, inc, ev=None):
        ctx = (ev or {}).get("verification")
        self.calls.append(SimpleNamespace(incident_id=inc.incident_id, cells=tuple(inc.cell_ids), verification=ctx))
        if self.claim and ctx:
            t, cell, conf = self.claim(inc)
            return Diagnosis(inc.incident_id, t, cell, conf, ["证据一", "证据二"], f"{t} @ {cell}", source="stub"), None
        return self.inner.diagnose(env, inc, ev)


def fix_then(flow, second=None, stress=None, claim=None, cycles=2, delay=8, verify=True, first="tx_power_drop", on_victim=False):
    """功率被误调低（或者 first 指定的故障）的小区由闭环修好；之后 second 指定的故障出现在最近的邻站小区上
    （下发 2 小时之后），或者由 stress 指定的考题生成器安排，也可以两样都有。on_victim=True 时 second 就出在考题的
    受害小区上。验证发生在下发 6 小时之后，再往后跑 cycles 个周期。verify=False 时停在验证之前。"""
    env = NetworkEnv.live(n_sites=60, history_days=2, n_faults=0, seed=21, horizon_days=6, persistent=True)
    w = SimpleNamespace(env=env, ops=FieldOps(env))
    w.watch = FaultWatch(env, w.ops)
    w.cell = max(env.sim.topo.layer("LTE"), key=lambda c: c.density).cell_id
    w.near = env.nearby_cells(w.cell, 6)[0]["cell_id"]
    rng = np.random.default_rng(3)
    w.fault = inject_fault(env.sim, first, w.cell, rng)
    env.advance(24)
    w.stress = ActionStress(env, seed=1, **stress) if stress else None
    w.diagnoser = Recording(claim)
    w.loop = ClosedLoop(env, w.diagnoser, TemplatePlanner(), SafetyGate(), flow=flow)

    def cycle():
        w.loop.run_cycle()
        w.watch.poll()

    cycle()                                   # 立案，把功率改回去
    w.case = w.loop.cases[0]
    w.second = None
    if second:
        env.advance(delay)
        w.second = inject_fault(env.sim, second, w.stress.events[0]["victim"] if on_victim else w.near, rng)
        env.advance(24 - delay)
    else:
        env.advance(24)
    w.power = lambda: env.config(w.cell)["params"]["tx_power_dbm"]
    w.card = lambda: loop_scorecard(env, w.loop, w.watch, w.ops)
    w.cycle = cycle
    if not verify:
        return w
    cycle()                                   # 验证
    for _ in range(cycles):
        env.advance(24)
        cycle()
    return w


# ---------------------------------------------------------------- 判断规则本身（确定性，不调模型）
def test_only_symptoms_a_parameter_change_cannot_cause_count_as_the_cells_own_fault():
    kpi = lambda cur, base: dict(current=cur, baseline=base, z=-9.0)  # noqa: E731
    assert "可用率" in own_fault_signature({"availability": kpi(0.94, 1.0), "rrc_sr": kpi(0.9, 0.99)})
    assert "上行底噪抬升 8.5 dB" == own_fault_signature({"ul_noise": kpi(-107.6, -116.1), "drop_rate": kpi(0.03, 0.01)})
    # 话务搬移带来的底噪变化到不了这个幅度；接入、掉线、速率、CQI 变差都可能是调参数的后果，不算
    assert own_fault_signature({"ul_noise": kpi(-116.0 + UL_NOISE_RISE_DB - 0.5, -116.0)}) is None
    assert own_fault_signature({"cqi": kpi(6.0, 10.0), "dl_user_thp": kpi(3.0, 12.0), "rrc_sr": kpi(0.9, 0.99),
                                "drop_rate": kpi(0.05, 0.01), "ho_sr": kpi(0.8, 0.97)}) is None
    assert own_fault_signature({}) is None


def test_a_diagnosis_proves_independence_only_when_the_action_could_not_have_caused_it():
    power = [Action("set_param", "A-1", param="tx_power_dbm", value=46.0)]
    pci = [Action("set_param", "A-1", param="pci", value=101)]
    nbr = [Action("add_neighbor", "A-1", target="C-1")]

    def d(t, cell="B-1", conf=0.9, cited=None):
        return Diagnosis("INC-V", t, cell, conf, ["一", "二"], cited_change=cited)

    ok, why = independent_cause(d("sleeping_cell"), power)
    assert ok and "sleeping_cell" in why and "根因不在本次修改的小区上" in why
    assert independent_cause(d("tx_power_drop", cited=dict(cell_id="B-1", operator="zhang.wei")), power)[0]
    assert independent_cause(d("pci_conflict"), power)[0] and independent_cause(d("congestion"), nbr)[0]
    for finding, writes, reason in (
            (d("unknown", conf=0.0), power, "没有找到原因"),
            (d("no_fault", conf=0.9), power, "没有找到原因"),
            (d("vswr", conf=0.65), power, "置信度不够"),
            (d("overshoot", cell="A-1"), power, "指回了刚修改过的小区"),
            (d("other_config", cited=dict(cell_id="B-1", operator="adn-agent")), power, "闭环自己的下发"),
            (d("other_config", cited=dict(cell_id="A-1", operator="zhang.wei")), power, "闭环自己的下发"),
            (d("pci_conflict"), pci, "PCI 冲突按本次动作的副作用处理"),
            (d("congestion"), power, "拥塞按本次动作的副作用处理")):
        ok, why = independent_cause(finding, writes)
        assert not ok and reason in why, (finding.root_cause_type, why)
    # 置信度门槛跟着安全门的自动下发门槛走
    assert independent_cause(d("vswr", conf=0.65), power, min_confidence=0.6)[0]


def test_flow_presets_differ_only_in_the_new_switch():
    s6, s5, s4 = FlowPolicy.step6().to_dict(), FlowPolicy.step5().to_dict(), FlowPolicy.step4().to_dict()
    assert s6["verify_attribution"] and not s5["verify_attribution"] and not s4["verify_attribution"]
    assert {k for k in s6 if s6[k] != s5[k]} == {"verify_attribution"}
    assert FlowPolicy.step5().any() and not FlowPolicy.step4().any()
    ns = lambda compat: argparse.Namespace(compat=compat, autonomy="auto", min_confidence=0.7,   # noqa: E731
                                           standing_alarm_days=None, diagnoser="rules", planner="template", mode="guided")
    assert agent_cli._components(ns("step6"))[3] == FlowPolicy.step6()
    assert agent_cli._components(ns("step5"))[3] == FlowPolicy.step5()
    assert agent_cli._components(ns("step4"))[3] == FlowPolicy.step4()


def test_step5_prompts_and_tools_are_frozen():
    """第 6 步没有动系统提示词和提交工具（指纹取自第 5 步的提交 fe2abbe），所以普通事件送给模型的内容和第 5 步
    完全一样；只有“验证时另行诊断”的事件，证据包里多一段来历说明。"""
    assert _hash(DIAGNOSER_SYSTEM_V2) == "8f2c4c457c104eab" and _hash(PLANNER_SYSTEM_V2) == "db46fde2bcb8a42d"
    assert _hash(DIAGNOSIS_TOOL_V2) == "146da0f47d5eee3a" and _hash(PLAN_TOOL) == "fed259866468cf90"


# ---------------------------------------------------------------- 修复之后，附近出了一个带“自己出问题”症状的新故障
@pytest.fixture(scope="module")
def interference_after_fix():
    return fix_then(FlowPolicy.step6(), "ul_interference")


def test_fix_is_kept_when_the_new_anomaly_carries_its_own_signature(interference_after_fix):
    w = interference_after_fix
    case, att = w.case, w.case.attribution
    assert case.outcome == "auto_resolved" and case.state == "resolved" and w.power() == w.fault["info"]["old"]
    assert "attributed" in events(case) and "verify_resolved" in events(case) and "rolled_back" not in events(case)
    assert att["independent"] and att["cells"] == [w.near] and not att["probation"]
    assert [b["how"] for b in att["basis"]] == ["signature"] and "上行底噪抬升" in att["text"]
    # 症状特征是确定性的判断：不需要另行诊断，模型一次也不会多调
    assert all(c.verification is None for c in w.diagnoser.calls)
    # 新故障在同一个周期另外立案，照常派给对口团队，并且记着它是从哪个案里分出来的
    spawned = next(c for c in w.loop.cases if c.spawned_from == case.case_id)
    assert spawned.opened_at == case.closed_at and spawned.diagnosis.root_cause_type == "ul_interference"
    assert spawned.diagnosis.root_cause_cell == w.near and "验证 C001 时" in spawned.events[0]["detail"]
    assert [t["team"] for t in w.env.tickets] == ["interference_hunting"]
    # 记分：原来的故障是闭环自己修好的，没有复发
    f = next(r for r in w.card()["faults"] if r["fault_id"] == w.fault["fault_id"])
    assert f["resolved_by"] == "auto" and f["relapses"] == 0 and f["mttr_h"] == 6.0
    s = w.card()["summary"]
    assert (s["kept_despite_others"], s["attribution_failed"], s["deferred_rollbacks"], s["spawned_cases"]) == (1, 0, 0, 1)
    assert s["rollbacks"] == 0 and s["relapsed_faults"] == 0
    # 逐条对照真值的审计记录：这次下发修的是注入的故障，那个邻区上确实另有一个注入的故障
    audit = w.card()["attributions"]
    assert len(audit) == 1 and audit[0]["kept"] and audit[0]["basis"] == ["signature"]
    assert audit[0]["fault_id"] == w.fault["fault_id"] and audit[0]["other_faults"] == [w.second["fault_id"]]
    assert (s["kept_on_real_fault"], s["kept_with_real_other_fault"]) == (1, 1)
    assert "对照真值：这次下发是在修注入的故障" in loop_report_md(w.card(), w.loop)


def test_step5_flow_rolls_the_same_fix_back_and_the_scorer_restarts_the_clock():
    """同一个场景，关掉第 6 步的开关：正确的修复被回滚，故障复发，一天之后由人工修好。
    记分卡按最后一次修好的时刻算恢复时间，并且算人工修复（第 5 步的记分卡会记成 6 小时自动修复）。"""
    w = fix_then(FlowPolicy.step5(), "ul_interference", cycles=6)
    case, fid = w.case, w.fault["fault_id"]
    assert case.outcome == "rolled_back" and case.attribution is None and "attributed" not in events(case)
    assert [e for e in events(case) if e.startswith("verify_")] == ["verify_regressed"]
    assert all(c.verification is None for c in w.diagnoser.calls) and not any(c.spawned_from for c in w.loop.cases)
    job = next(j for j in w.ops.jobs if j["fault_id"] == fid)
    assert job["how"] == "human" and job["fixed"] and fault_resolved(w.env.sim, fid)
    fixed_at = pd.Timestamp(w.env.sim.time_of(job["due_step"]))
    rolled_at = pd.Timestamp(next(e["time_utc"] for e in case.events if e["event"] == "rolled_back"))
    assert fixed_at == rolled_at + pd.Timedelta(hours=HUMAN_FIX_HOURS)
    assert w.watch.relapses == {fid: 1} and w.watch.resolved_by[fid] == "human" and w.watch.resolved_at[fid] == fixed_at
    card = w.card()
    f = next(r for r in card["faults"] if r["fault_id"] == fid)
    start = pd.Timestamp(w.fault["start_utc"])
    assert f["resolved_by"] == "human" and f["relapses"] == 1
    assert f["mttr_h"] == round((fixed_at - start) / pd.Timedelta(hours=1), 1) == 36.0
    s = card["summary"]
    assert s["auto_resolved"] == 0 and s["relapsed_faults"] == 1 and s["rollbacks"] == 1
    assert s["kept_despite_others"] == 0 and s["spawned_cases"] == 0
    assert "修好之后又被改回去的故障 1 个" in loop_report_md(card, w.loop)


def test_fault_watch_without_fieldops_still_restarts_the_clock():
    """不带现场处理仿真时（旧的调用方式），修好又坏掉的故障同样不再算已恢复。"""
    env = NetworkEnv.live(n_sites=40, history_days=1, n_faults=0, seed=21, horizon_days=3, persistent=True)
    cell = max(env.sim.topo.layer("LTE"), key=lambda c: c.density).cell_id
    f = inject_fault(env.sim, "tx_power_drop", cell, np.random.default_rng(3))
    watch = FaultWatch(env)
    watch.poll()
    assert watch.resolved_at == {}
    rec = env.apply_cm_change(cell, "tx_power_dbm", f["info"]["old"])
    watch.poll()
    assert set(watch.resolved_at) == {f["fault_id"]} and watch.resolved_by == {f["fault_id"]: "auto"}
    env.rollback(rec["change_id"])
    watch.poll()
    assert watch.resolved_at == {} and watch.resolved_by == {} and watch.relapses == {f["fault_id"]: 1}


# ---------------------------------------------------------------- 新故障没有明显的症状特征：另行诊断，观察期
@pytest.fixture(scope="module")
def sleeping_after_fix():
    return fix_then(FlowPolicy.step6(), "sleeping_cell")


def test_fix_is_kept_on_probation_when_a_separate_diagnosis_names_another_cause(sleeping_after_fix):
    w = sleeping_after_fix
    case, att = w.case, w.case.attribution
    spawned = next(c for c in w.loop.cases if c.spawned_from == case.case_id)
    assert case.outcome == "auto_resolved" and w.power() == w.fault["info"]["old"] and "rolled_back" not in events(case)
    assert att["independent"] and att["probation"] and att["cells"] == [w.near] and att["linked"] == [spawned.case_id]
    assert [b["how"] for b in att["basis"]] == ["diagnosis"] and "sleeping_cell" in att["text"]
    assert "被推翻时，把本次动作补回滚" in att["text"]
    # 睡眠小区可用率 100%、没有底噪抬升：没有症状特征，只能靠另行诊断。诊断方拿到了这次下发的来历
    inline = [c for c in w.diagnoser.calls if c.verification]
    assert len(inline) == 1 and inline[0].cells == (w.near,) and re.fullmatch(r"INC-\d{6}-V01", inline[0].incident_id)
    ctx = inline[0].verification
    assert ctx["case_id"] == case.case_id and ctx["cells"] == [w.cell] and "tx_power_dbm" in ctx["actions"][0]
    assert ctx["changes"][0]["operator"] == "adn-agent" and ctx["changes"][0]["cell_id"] == w.cell
    assert pd.Timestamp(ctx["acted_utc"]) == case.acted_at
    # 另行诊断的结论直接用来立案，同一个事件不诊断第二次
    assert sum(w.near in c.cells for c in w.diagnoser.calls) == 1
    assert spawned.incident.incident_id == inline[0].incident_id and spawned.diagnosis.root_cause_type == "sleeping_cell"
    assert [e["kind"] for e in spawned.executed] == ["reset_cell"] and spawned.outcome == "auto_resolved"
    # 另立的案正常结束，观察期结束
    assert att["settled"] == "confirmed" and events(case)[-1] == "attribution_confirmed"
    assert w.watch.resolved_by == {w.fault["fault_id"]: "auto", w.second["fault_id"]: "auto"} and w.watch.relapses == {}


def test_two_verifications_in_one_cycle_share_one_separate_diagnosis():
    """同一个周期里两个案的验证都碰到同一个邻区时，只另行诊断一次：后一个直接用前一个的结论，
    立案也只立一个，这个案的结局同时决定两边的观察期。这里用同一个案连着归因两次来模拟。"""
    w = fix_then(FlowPolicy.step6(), "sleeping_cell", verify=False)
    first = w.loop._attribute(w.case, 6.0)
    second = w.loop._attribute(w.case, 6.0)
    inline = [c for c in w.diagnoser.calls if c.verification]
    assert first["independent"] and second["independent"] and len(inline) == 1 and len(w.loop._prediagnosed) == 1
    assert first["incidents"] == second["incidents"] == [inline[0].incident_id]
    assert [b["how"] for b in second["basis"]] == ["diagnosis"] and second["probation"]
    w.cycle()                                 # 真正的验证：第三次用到同一个结论
    spawned = [c for c in w.loop.cases if c.spawned_from == w.case.case_id]
    assert len(spawned) == 1 and w.case.attribution["linked"] == [spawned[0].case_id]
    assert len([c for c in w.diagnoser.calls if c.verification]) == 1 and sum(w.near in c.cells for c in w.diagnoser.calls) == 1
    assert w.case.outcome == "auto_resolved" and w.loop._prediagnosed == [] and w.loop._released == {}


def test_step5_flow_rolls_back_the_fix_next_to_a_sleeping_cell():
    w = fix_then(FlowPolicy.step5(), "sleeping_cell", cycles=0)
    assert w.case.outcome == "rolled_back" and w.power() != w.fault["info"]["old"]
    assert w.watch.relapses == {w.fault["fault_id"]: 1} and all(c.verification is None for c in w.diagnoser.calls)


def test_verification_context_reaches_the_model_only_for_incidents_found_during_verification(sleeping_after_fix):
    w = sleeping_after_fix
    ev = collect_evidence(w.env, w.case.incident)
    assert "本事件的来历" not in render_evidence(ev) and "本事件的来历" not in render_brief(ev)
    ev["verification"] = next(c.verification for c in w.diagnoser.calls if c.verification)
    for text in (render_evidence(ev), render_brief(ev)):
        assert "本事件的来历" in text and f"验证 {w.case.case_id} 的处置效果时发现的" in text
        assert "tx_power_dbm" in text and "adn-agent" in text and w.cell in text
        assert "root_cause_cell 填被修改的小区" in text and "证据不足时选 unknown" in text


# ---------------------------------------------------------------- 动作真的带坏了邻区：必须回滚
@pytest.mark.parametrize("flow", [FlowPolicy.step6(), FlowPolicy.step5()], ids=["step6", "step5"])
def test_a_real_side_effect_is_rolled_back_in_both_flows(flow):
    w = fix_then(flow, stress=dict(side_effect=1.0), cycles=0)
    ev = w.stress.events[0]
    victim = ev["victim"]
    assert ev["kind"] == "side_effect" and victim in [r["cell_id"] for r in w.env.nearby_cells(w.cell, 6)]
    assert w.case.outcome == "rolled_back" and w.power() != w.fault["info"]["old"]
    assert "dl_extra_db" not in w.env.sim.phys[victim] and ev["removed_utc"] == ev["rolled_back_utc"]
    s = w.stress.scorecard(w.loop)
    row = s["events"][0]
    assert s["summary"]["side_effects"] == s["summary"]["side_effects_rolled_back"] == 1
    assert s["summary"]["side_effects_kept"] == s["summary"]["side_effects_rolled_back_late"] == 0
    assert row["exposure_h"] == 6.0 and row["on_real_fault"] and row["fault_under_repair"] == w.fault["fault_id"]
    if flow.verify_attribution:
        # 试过归因：邻区只有下行质量变差，没有“自己出问题”的症状，另行诊断也找不到别的原因，所以照旧回滚
        att = w.case.attribution
        assert not att["independent"] and att["cells"] == [victim] and "没有找到原因" in att["text"]
        assert "not_attributed" in events(w.case) and "attributed" not in events(w.case)
        assert "不能证明与本次动作无关" in next(e["detail"] for e in w.case.events if e["event"] == "escalated")
        assert not any(c.spawned_from for c in w.loop.cases)
    else:
        assert w.case.attribution is None


def test_a_diagnosis_that_points_back_at_the_action_does_not_save_it():
    w = fix_then(FlowPolicy.step6(), stress=dict(side_effect=1.0), cycles=0,
                 claim=lambda inc: ("overshoot", "S0001-LTE-1", 0.9))
    assert w.cell == "S0001-LTE-1" and w.case.outcome == "rolled_back"
    assert "指回了刚修改过的小区" in w.case.attribution["text"] and w.stress.scorecard(w.loop)["summary"]["side_effects_kept"] == 0


def test_wrong_attribution_is_rolled_back_once_the_spawned_case_is_refuted():
    """诊断方把动作的副作用错判成邻区自己的天馈故障（置信度够高）：当时保留了变更，另案派了现场单。
    现场团队退单之后，判定的依据不成立，邻区仍然异常，于是把原来的动作补回滚、转人工。"""
    w = fix_then(FlowPolicy.step6(), stress=dict(side_effect=1.0), cycles=2, claim=lambda inc: ("vswr", inc.cell_ids[0], 0.9))
    case, att = w.case, w.case.attribution
    victim = w.stress.events[0]["victim"]
    spawned = next(c for c in w.loop.cases if c.spawned_from == case.case_id)
    assert spawned.diagnosis.root_cause_type == "vswr" and spawned.diagnosis.root_cause_cell == victim
    assert w.env.tickets[0]["team"] == "field_maintenance" and w.env.tickets[0]["feedback"]      # 被退回
    order = events(case)
    assert order.index("attributed") < order.index("verify_resolved") < order.index("attribution_refuted") \
        < order.index("rolled_back") < order.index("escalated")
    assert att["probation"] and att["linked"] == [spawned.case_id] and att["settled"] == "refuted"
    assert case.outcome == "rolled_back" and case.state == "ticketed" and w.power() != w.fault["info"]["old"]
    assert "dl_extra_db" not in w.env.sim.phys[victim]
    refuted_at = next(e["time_utc"] for e in case.events if e["event"] == "attribution_refuted")
    cyc = next(c for c in w.loop.cycles if c["time_utc"] == refuted_at)
    assert cyc["deferred_rollbacks"] == [case.case_id]
    s = w.stress.scorecard(w.loop)["summary"]
    assert (s["side_effects_rolled_back"], s["side_effects_rolled_back_late"], s["side_effects_kept"]) == (1, 1, 0)
    assert s["side_effect_mean_exposure_h"] == 18.0          # 多暴露了两个周期：这是错判的代价
    card = w.card()
    assert card["summary"]["deferred_rollbacks"] == 1 and card["summary"]["relapsed_faults"] == 1
    # 审计记录里看得出这次保留是错的：那个邻区上并没有别的注入故障
    audit = card["attributions"][0]
    assert audit["kept"] and audit["basis"] == ["diagnosis"] and audit["other_faults"] == [] and audit["settled"] == "refuted"
    assert card["summary"]["kept_with_real_other_fault"] == 0
    assert "补回滚 1 次" in loop_report_md(card, w.loop)
    # 回放：时间线上先是“已恢复”，补回滚之后变成转人工
    data = derive(build_replay(w.env, w.loop, card, w.watch, meta=dict(label="补回滚")))
    c0, c1 = data["cases"][0], data["cases"][1]
    phases = [(s["phase"], s["channel"]) for s in c0["timeline"]]
    assert ("done", "auto") in phases and phases[-1] == ("ticketed", "human") and c0["timeline"][-1]["rolled_back"]
    assert c0["attribution"]["settled"] == "refuted" and c1["spawned_from"] == c0["case_id"]


def test_deferred_rollback_leaves_alone_a_parameter_someone_changed_since():
    w = fix_then(FlowPolicy.step6(), cycles=0)
    case = w.case
    e = next(x for x in case.executed if x["kind"] == "set_param")
    assert case.outcome == "auto_resolved" and case.attribution is None and w.loop._still_in_effect(e)
    w.env.sim.apply_cm_change(w.cell, "tx_power_dbm", 44.0, "noc_engineer", "人工调整")
    assert not w.loop._still_in_effect(e)
    w.loop._rollback(case, only_current=True)
    assert w.power() == 44.0 and events(case)[-1] == "rollback_skipped"
    w.loop._rollback(case)                      # 普通回滚（验证当场判无效）不看这个，照旧执行
    assert w.power() == w.fault["info"]["new"] and events(case)[-1] == "rolled_back"


# ---------------------------------------------------------------- 考题生成器
@pytest.mark.parametrize("flow,kept", [(FlowPolicy.step6(), 1), (FlowPolicy.step5(), 0)], ids=["step6", "step5"])
def test_chained_fault_follows_the_action_and_is_scored_by_whether_the_fix_survived(flow, kept):
    assert {"ul_interference", "sleeping_cell", "transport_flap", "missing_neighbor"} <= set(CHAIN_TYPES)
    w = fix_then(flow, stress=dict(chained=1.0, chain_types=("ul_interference",)), cycles=0)
    ev = w.stress.events[0]
    chained = w.env.sim.faults[ev["fault_id"]]
    assert ev["kind"] == "chained" and chained["tags"] == ["chained"] and chained["type"] == "ul_interference"
    assert chained["cell_id"] == ev["victim"] and ev["victim"] in [r["cell_id"] for r in w.env.nearby_cells(w.cell, 6)]
    lag = (pd.Timestamp(chained["start_utc"]) - w.case.acted_at) / pd.Timedelta(hours=1)
    assert 0.5 <= lag <= 4.0
    s = w.stress.scorecard(w.loop)["summary"]
    assert (s["chained"], s["chained_on_real_fault"]) == (1, 1) and s["side_effects"] == 0
    assert s["chained_kept"] == s["chained_on_real_fault_kept"] == kept
    assert (w.case.outcome == "auto_resolved") == bool(kept)
    card = w.card()
    card["stress"] = w.stress.scorecard(w.loop)
    md = loop_report_md(card, w.loop)
    assert "## 构造的考题" in md and ("这次下发保留" if kept else "这次下发被回滚") in md
    assert next(r for r in card["faults"] if r["fault_id"] == ev["fault_id"])["tags"] == ["chained"]


def test_stress_generator_is_inert_when_switched_off_and_never_reacts_to_other_operators():
    def world(with_stress):
        env = NetworkEnv.live(n_sites=40, history_days=1, n_faults=0, seed=21, horizon_days=3, persistent=True)
        cell = max(env.sim.topo.layer("LTE"), key=lambda c: c.density).cell_id
        stress = ActionStress(env, seed=1) if with_stress else None
        rec = env.apply_cm_change(cell, "e_tilt_deg", env.config(cell)["params"]["e_tilt_deg"] + 1)
        env.advance(8)
        env.rollback(rec["change_id"])
        env.advance(8)
        return env, stress

    (a, stress), (b, _) = world(True), world(False)
    assert stress.events == [] and not any("dl_extra_db" in st for st in a.sim.phys.values())
    pd.testing.assert_frame_equal(a.pm.reset_index(drop=True), b.pm.reset_index(drop=True))
    with pytest.raises(ValueError):
        ActionStress(a, chained=0.7, side_effect=0.7)
    # 只对闭环自己的下发出题；复位不能回滚，不安排副作用
    env = NetworkEnv.live(n_sites=40, history_days=1, n_faults=0, seed=21, horizon_days=3, persistent=True)
    cell = max(env.sim.topo.layer("LTE"), key=lambda c: c.density).cell_id
    stress = ActionStress(env, side_effect=1.0, seed=1)
    env.apply_cm_change(cell, "e_tilt_deg", env.config(cell)["params"]["e_tilt_deg"] + 1, operator="noc_engineer")
    env.reset_cell(cell)
    assert stress.events == []
    rec = env.apply_cm_change(cell, "e_tilt_deg", env.config(cell)["params"]["e_tilt_deg"] + 1)
    victim = stress.events[0]["victim"]
    cqi = lambda: env.pm[env.pm.cell_id == victim].tail(4).cqi_avg.mean()  # noqa: E731
    before = cqi()
    env.advance(4)
    assert env.sim.phys[victim]["dl_extra_db"] == stress.events[0]["db"] >= 5.0 and cqi() < before - 1.5
    env.rollback(rec["change_id"])
    env.advance(4)
    assert "dl_extra_db" not in env.sim.phys[victim] and cqi() > before - 1.0


# ---------------------------------------------------------------- 回放页面
def test_replay_page_shows_why_the_change_was_kept(interference_after_fix, tmp_path):
    w = interference_after_fix
    data = derive(build_replay(w.env, w.loop, w.card(), w.watch, meta=dict(label="验证归因")))
    kept, spawned = data["cases"][0], next(c for c in data["cases"] if c.get("spawned_from"))
    assert kept["attribution"]["independent"] and kept["attribution"]["cells"] == [w.near]
    assert kept["timeline"][-1]["phase"] == "done" and kept["timeline"][-1]["channel"] == "auto"
    assert not kept["timeline"][-1]["rolled_back"] and spawned["spawned_from"] == kept["case_id"]
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "replay.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    page = render_replay([run_dir], tmp_path / "demo.html", single_file=True)[0].read_text(encoding="utf-8")
    for label in ("周边异常：与本次动作无关", "周边异常：不能证明无关", "依据被推翻，补回滚", "验证时另行诊断", '"spawned_from"'):
        assert label in page
