"""第 5 步：安全门的两条新规则，以及诊断之后的流程改动。模型用测试替身代替，不联网。

每一处改动都有开关。SafetyPolicy.step4() + FlowPolicy.step4() + 提示词 version=1 就是第 4 步的行为，
这里的测试成对地检查“新行为是什么”和“关掉之后和原来一样”。
"""
import hashlib
import json

import numpy as np
import pandas as pd
import pytest

from adn.agent.diagnoser import LLMDiagnoser, RuleDiagnoser
from adn.agent.evidence import collect_evidence
from adn.agent.incidents import build_incidents
from adn.agent.planner import LLMPlanner, TemplatePlanner
from adn.agent.prompts import (DIAGNOSER_SYSTEM, DIAGNOSER_SYSTEM_V2, PLANNER_SYSTEM, PLANNER_SYSTEM_V2,
                               render_evidence)
from adn.agent.rules import diagnose_rules
from adn.agent.schema import (DIAGNOSIS_TOOL, DIAGNOSIS_TOOL_V2, PLAN_TOOL, Action, Diagnosis, Plan,
                              resolve_cited_change, validate_diagnosis)
from adn.env import NetworkEnv
from adn.evaluate import FaultWatch, evaluate_rca, fault_outcomes, loop_scorecard, rca_report_md
from adn.faults import inject_fault
from adn.fieldops import FieldOps
from adn.flow import FlowPolicy, legacy_disposition, revisable_reason, route
from adn.loop import ClosedLoop
from adn.perturb import Perturbation
from adn.safety import SafetyGate, SafetyPolicy, Verdict

from test_agent import scripted


def _hash(x) -> str:
    text = x if isinstance(x, str) else json.dumps(x, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def check_of(verdict, name):
    return next(c for c in verdict.checks if c["name"] == name)


def failed(verdict):
    return [c["name"] for c in verdict.checks if not c["ok"]]


# ---------------------------------------------------------------- 兼容性：第 4 步的提示词和工具一个字都没动
def test_step4_prompts_and_tools_are_frozen():
    """--compat step4 要能原样复现第 4 步。提示词和提交工具用指纹钉住（取自第 4 步的提交 42332b8）。"""
    assert _hash(DIAGNOSER_SYSTEM) == "239c130c966c3386" and _hash(PLANNER_SYSTEM) == "2b4652c4103fd474"
    assert _hash(DIAGNOSIS_TOOL) == "00b7fb7130992184" and _hash(PLAN_TOOL) == "fed259866468cf90"
    assert DIAGNOSER_SYSTEM_V2.startswith(DIAGNOSER_SYSTEM[:1500]) and "additional_root_causes" in DIAGNOSER_SYSTEM_V2
    assert "suspect_change" in DIAGNOSER_SYSTEM_V2 and "本区域最近的处置记录" in DIAGNOSER_SYSTEM_V2
    assert "不要为了绕开拦截而改派别的团队" in PLANNER_SYSTEM_V2 and "肇事变更" in PLANNER_SYSTEM_V2
    props = DIAGNOSIS_TOOL_V2["function"]["parameters"]["properties"]
    assert {"additional_root_causes", "suspect_change"} <= set(props)
    assert "unknown" not in props["additional_root_causes"]["items"]["properties"]["root_cause_type"]["enum"]
    off = FlowPolicy.step4()
    assert not off.any() and FlowPolicy().any()
    old = SafetyPolicy.step4(min_confidence=0.8)
    assert not old.revert_past_other_cell_alarm and not old.revert_cited_change and old.min_confidence == 0.8
    assert SafetyPolicy().revert_past_other_cell_alarm and SafetyPolicy().standing_alarm_days is None


def test_llm_agents_send_the_step4_prompt_only_in_compat_mode():
    env = NetworkEnv.live(n_sites=40, history_days=2, n_faults=0, seed=21)
    cell = max(env.sim.topo.layer("LTE"), key=lambda c: c.density).cell_id
    inject_fault(env.sim, "ul_interference", cell, np.random.default_rng(1))
    env.advance(24)
    inc = next(i for i in build_incidents(env) if cell in i.cell_ids)
    answer = [("submit_diagnosis", dict(root_cause_type="ul_interference", root_cause_cell=cell, confidence=0.9,
                                        evidence=["底噪抬升", "无告警"], summary="上行干扰"))]
    for version, system, tool in ((1, DIAGNOSER_SYSTEM, DIAGNOSIS_TOOL), (2, DIAGNOSER_SYSTEM_V2, DIAGNOSIS_TOOL_V2)):
        seen_tools = []

        def chat(messages, tools, tool_choice=None, _inner=scripted([answer])[0]):
            seen_tools.append((messages[0]["content"], [t for t in tools if t["function"]["name"] == "submit_diagnosis"][0]))
            return _inner(messages, tools, tool_choice)

        diag, _ = LLMDiagnoser(chat, "guided", version=version).diagnose(env, inc)
        assert diag.root_cause_type == "ul_interference" and seen_tools[0] == (system, tool)
    plan_answer = [("submit_plan", dict(actions=[dict(kind="create_ticket", cell_id=cell, team="interference_hunting",
                                                     summary="上行干扰")], rationale="物理类"))]
    for version, system in ((1, PLANNER_SYSTEM), (2, PLANNER_SYSTEM_V2)):
        chat, seen = scripted([plan_answer])
        LLMPlanner(chat, SafetyGate(), version=version).plan(env, inc, diag)
        assert seen[0]["messages"][0]["content"] == system


# ---------------------------------------------------------------- 一个站上叠着两个故障
def two_fault_world(seed=21):
    """同一个站：一个小区的功率被调低（配置类，有变更记录），另一个小区驻波告警（物理类）。"""
    env = NetworkEnv.live(n_sites=60, history_days=2, n_faults=0, seed=seed, horizon_days=4, persistent=True)
    ops = FieldOps(env)
    lte = sorted(env.sim.topo.layer("LTE"), key=lambda c: -c.density)
    a = next(c for c in lte if len(env.cosite_cells(c.cell_id)) >= 2).cell_id
    b = env.cosite_cells(a)[0]
    rng = np.random.default_rng(5)
    fa = inject_fault(env.sim, "tx_power_drop", a, rng)
    fb = inject_fault(env.sim, "vswr", b, rng)
    env.advance(24)
    return env, ops, fa, fb


class TwoCauseDiagnoser:
    """测试替身：事件里有它认识的小区时，把预设的根因逐个报出来（模拟模型一次提交多个独立根因）。"""
    name = "stub-multi"

    def __init__(self, causes):
        self.causes = causes     # [(类别, 小区)]，第一个命中的是主根因

    def diagnose(self, env, inc, ev=None):
        mine = [(t, c) for t, c in self.causes if c in inc.cell_ids]
        if not mine:
            return diagnose_rules(env, inc, ev or collect_evidence(env, inc)), None
        ds = [Diagnosis(inc.incident_id, t, c, 0.9, ["证据一", "证据二"], f"{t} @ {c}", source=self.name) for t, c in mine]
        ds[0].others = ds[1:]
        return ds[0], None


@pytest.fixture(scope="module")
def site_with_two_faults():
    """只读使用。"""
    return two_fault_world()


def test_exact_revert_is_not_blocked_by_another_cells_hardware_alarm(site_with_two_faults):
    """“本站有硬件告警就不许改参数”要防的是用参数补偿硬件故障。把日志里的变更原样回退不是补偿：
    告警在同站别的小区上时放行，在本小区上时照旧拒绝；不是原样回退的调整照旧拒绝。"""
    env, _, fa, fb = site_with_two_faults
    a, old = fa["cell_id"], fa["info"]["old"]
    diag = Diagnosis("INC-T", "tx_power_drop", a, 0.9, ["功率被调低", "时间吻合"])

    def review(action, policy=None):
        return SafetyGate(policy).review(env, diag, Plan("INC-T", [action]), record=False)[0]

    revert = Action("set_param", a, param="tx_power_dbm", value=old)
    v = review(revert)
    chk = check_of(v, "本站没有硬件或传输告警")
    assert v.decision == "approve" and chk["ok"] and fb["cell_id"] in chk["detail"] and "原样回退" in chk["detail"]
    v4 = review(revert, SafetyPolicy.step4())
    assert v4.decision == "reject" and failed(v4) == ["本站没有硬件或传输告警"] and "原样回退" not in v4.reason
    # 不是日志里的旧值（往典型值方向调了一半）：不算原样回退，照旧被同站告警拦下
    partial = review(Action("set_param", a, param="tx_power_dbm", value=old - 1))
    assert partial.decision == "reject" and failed(partial) == ["本站没有硬件或传输告警"]
    # 本小区自己有硬件告警：原样回退也不放行
    env.sim.raise_alarm(a, "VSWR_HIGH", "major")
    try:
        own = review(revert)
        assert own.decision == "reject" and "VSWR_HIGH" in check_of(own, "本站没有硬件或传输告警")["detail"]
    finally:
        env.sim.clear_alarm(a, "VSWR_HIGH")
    assert review(revert).decision == "approve"


def test_restoring_a_removed_neighbour_counts_as_an_exact_revert(site_with_two_faults):
    env, _, fa, fb = site_with_two_faults
    c = next(x for x in env.cosite_cells(fa["cell_id"]) if x != fb["cell_id"])
    gone = env.config(c)["neighbors"][0]
    env.sim.remove_neighbor(c, gone, "ops_li", "邻区优化")
    try:
        diag = Diagnosis("INC-T", "missing_neighbor", c, 0.9, ["邻区被删", "掉线上升"])
        back = SafetyGate().review(env, diag, Plan("INC-T", [Action("add_neighbor", c, target=gone)]), record=False)[0]
        assert back.decision == "approve"
        never = next(r["cell_id"] for r in env.nearby_cells(c, 12) if r["cell_id"] not in env.config(c)["neighbors"]
                     and r["cell_id"] != gone)
        fresh = SafetyGate().review(env, diag, Plan("INC-T", [Action("add_neighbor", c, target=never)]), record=False)[0]
        assert fresh.decision == "reject" and failed(fresh) == ["本站没有硬件或传输告警"]   # 新加一条邻区不是回退
        old = SafetyGate(SafetyPolicy.step4()).review(env, diag, Plan("INC-T", [Action("add_neighbor", c, target=gone)]),
                                                      record=False)[0]
        assert old.decision == "reject"
    finally:
        env.sim.add_neighbor(c, gone, "ops_li", "恢复")


def test_gate_lets_the_cited_change_be_reverted_under_any_config_diagnosis():
    """个体偏置配错在第 4 步被判成“切换过晚”，修法（回退偏置）是对的，却因为“切换过晚只能调 A3 和迟滞”被拒。
    现在：诊断指明了是哪一次变更，就允许把那一次变更原样回退。数值以变更日志为准，参数白名单照旧生效。"""
    env = NetworkEnv.live(n_sites=40, history_days=2, n_faults=0, seed=21)
    cell = max(env.sim.topo.layer("LTE"), key=lambda c: c.density).cell_id
    before = env.config(cell)["params"]["cio_db"]
    env.sim.apply_cm_change(cell, "cio_db", 8.0, "ops_li", "负荷均衡优化")
    env.sim.apply_cm_change(cell, "admin_state", "LOCKED", "ops_li", "基站割接")
    env.advance(8)
    revert = Plan("INC-T", [Action("set_param", cell, param="cio_db", value=before)])

    def diag(cited=None):
        d = Diagnosis("INC-T", "ho_late", cell, 0.9, ["切换成功率下降", "个体偏置在劣化前被改大"])
        d.cited_change = resolve_cited_change(env, cell, cited)
        return d

    assert resolve_cited_change(env, cell, dict(param="e_tilt_deg")) is None          # 日志里没有这样的变更
    cited = diag(dict(param="cio_db")).cited_change
    assert cited["old"] == before and cited["new"] == 8.0 and cited["cell_id"] == cell

    def review(d, plan=revert, policy=None):
        return SafetyGate(policy).review(env, d, plan, record=False)[0]

    ok = review(diag(dict(param="cio_db")))
    assert ok.decision == "approve" and "诊断指出的那次变更" in check_of(ok, "动作与诊断匹配")["detail"]
    assert failed(review(diag())) == ["动作与诊断匹配"]                                 # 诊断没有指明变更
    assert failed(review(diag(dict(param="cio_db")), policy=SafetyPolicy.step4())) == ["动作与诊断匹配"]
    other = Plan("INC-T", [Action("set_param", cell, param="cio_db", value=before + 2)])
    assert "动作与诊断匹配" in failed(review(diag(dict(param="cio_db")), other))        # 不是日志里的旧值
    # 伪造的引用（数值对不上日志）不起作用：安全门自己回日志核对
    fake = diag()
    fake.cited_change = dict(cell_id=cell, param="cio_db", time_utc=cited["time_utc"], old=before + 2, new=8.0)
    assert "动作与诊断匹配" in failed(review(fake, other))
    # 管理状态不在白名单里：就算诊断指明了那次闭塞操作，也不能自动解闭
    unlock = Plan("INC-T", [Action("set_param", cell, param="admin_state", value="UNLOCKED")])
    v = review(diag(dict(param="admin_state")), unlock)
    assert v.decision == "reject" and "参数白名单" in failed(v)
    # 物理类诊断不走这条通道
    phys = Diagnosis("INC-T", "vswr", cell, 0.9, ["驻波告警", "覆盖收缩"])
    phys.cited_change = cited
    assert "动作与诊断匹配" in failed(review(phys))


def test_exact_reverts_never_undo_the_loops_own_change_or_an_engineers_fix():
    """放宽了“原样回退”，就要防止一次误诊把刚修好的故障改回去：闭环自己下发的变更、值班工程师处理工单时做的变更，
    都不算可以原样回退的变更。别的账号做的变更不受影响；SafetyPolicy.step4() 没有这条保护。"""
    env = NetworkEnv.live(n_sites=40, history_days=2, n_faults=0, seed=21)
    cell = max(env.sim.topo.layer("LTE"), key=lambda c: c.density).cell_id
    good = env.config(cell)["params"]["cio_db"]
    env.sim.apply_cm_change(cell, "cio_db", 8.0, "ops_li", "负荷均衡优化")          # 肇事变更
    env.advance(4)
    env.sim.apply_cm_change(cell, "cio_db", good, "noc_engineer", "人工处理")       # 值班工程师修好了
    env.advance(4)
    undo_fix = Plan("INC-T", [Action("set_param", cell, param="cio_db", value=8.0)])   # “回退”工程师的修复 = 把故障改回去

    def review(kind, policy=None, operator_param="cio_db"):
        d = Diagnosis("INC-T", kind, cell, 0.9, ["切换成功率下降", "个体偏置最近被改过"])
        d.cited_change = resolve_cited_change(env, cell, dict(param=operator_param))
        return SafetyGate(policy).review(env, d, undo_fix, record=False)[0]

    assert resolve_cited_change(env, cell, dict(param="cio_db"))["operator"] == "noc_engineer"   # 最近的一次是工程师的修复
    v = review("ho_late")
    assert "动作与诊断匹配" in failed(v) and "值班工程师" in check_of(v, "动作与诊断匹配")["detail"]   # 引用的是工程师的修复：不放行
    assert "动作与诊断匹配" in failed(review("other_config"))       # “其他配置变更”这条老通道也一样
    assert review("other_config", SafetyPolicy.step4()).decision == "approve"      # 第 4 步没有这条保护

    # 闭环自己下发的变更同理
    env.apply_cm_change(cell, "e_tilt_deg", env.config(cell)["params"]["e_tilt_deg"] + 2, reason="C001 overshoot")
    own = env.changes()[-1]
    assert own["operator"] == "adn-agent"
    d = Diagnosis("INC-T", "other_config", cell, 0.9, ["覆盖收缩", "下倾角最近被调大"])
    back = Plan("INC-T", [Action("set_param", cell, param="e_tilt_deg", value=own["old"])])
    assert "动作与诊断匹配" in failed(SafetyGate().review(env, d, back, record=False)[0])
    assert SafetyGate(SafetyPolicy.step4()).review(env, d, back, record=False)[0].decision == "approve"


# ---------------------------------------------------------------- 诊断结论：多个根因、肇事变更
def test_diagnosis_submission_accepts_independent_additional_causes(site_with_two_faults):
    env, _, fa, fb = site_with_two_faults
    a, b = fa["cell_id"], fb["cell_id"]
    base = dict(root_cause_type="tx_power_drop", root_cause_cell=a, confidence=0.9, evidence=["功率被调低"], summary="功率",
                suspect_change=dict(param="tx_power_dbm", time_utc="2099-01-01T00:00"))
    extra = dict(root_cause_type="vswr", root_cause_cell=b, confidence=0.85, evidence=["驻波告警"], summary="驻波",
                 victim_cells=[b, "不存在"])
    ok, d = validate_diagnosis(env, "INC-T", dict(base, additional_root_causes=[extra]), "LTE", multi=True)
    assert ok and [x.root_cause_type for x in d.findings()] == ["tx_power_drop", "vswr"]
    assert d.cited_change["param"] == "tx_power_dbm" and d.cited_change["old"] == fa["info"]["old"]   # 时间对不上时取最近一次
    assert d.others[0].victim_cells == [] and d.others[0].others == []
    assert d.to_dict()["others"][0]["root_cause_cell"] == b and "others" not in d.others[0].to_dict()
    # 第 4 步的校验不认新字段，结果和原来一样
    ok, d1 = validate_diagnosis(env, "INC-T", dict(base, additional_root_causes=[extra]), "LTE")
    assert ok and d1.others == [] and d1.cited_change is None and set(d1.to_dict()) == set(
        Diagnosis("i", "vswr", b, 0.9, ["x"]).to_dict())
    # 重复的、不是确定根因的，去掉；非法的，退回重填
    ok, d2 = validate_diagnosis(env, "INC-T", dict(base, additional_root_causes=[
        dict(base), dict(root_cause_type="unknown", root_cause_cell=b, confidence=0.3, evidence=[], summary="?"),
        extra, dict(extra)]), "LTE", multi=True)
    assert ok and [(x.root_cause_type, x.root_cause_cell) for x in d2.others] == [("vswr", b)]
    ok, why = validate_diagnosis(env, "INC-T", dict(base, additional_root_causes=[dict(extra, root_cause_cell="S9999-LTE-1")]),
                                 "LTE", multi=True)
    assert not ok and "additional_root_causes[0]" in why
    ok, why = validate_diagnosis(env, "INC-T", dict(base, root_cause_type="unknown", additional_root_causes=[extra]),
                                 "LTE", multi=True)
    assert not ok and "主根因" in why
    # 多报的根因最多两个
    three = [dict(extra, root_cause_type=t) for t in ("vswr", "rf_unit_failure", "ul_interference")]
    ok, d3 = validate_diagnosis(env, "INC-T", dict(base, additional_root_causes=three), "LTE", multi=True)
    assert ok and len(d3.others) == 2


# ---------------------------------------------------------------- 处置路由
def _v(action, decision="approve", failing=()):
    checks = [dict(name=n, ok=False, detail="x") for n in failing] or [dict(name="全部", ok=True, detail="")]
    reason = f"{failing[0]}：x" if failing else "全部检查通过"
    return Verdict(action, decision, reason, checks)


def test_program_decides_where_a_rejected_plan_goes():
    cell = "S0001-LTE-1"
    cfg = Diagnosis("I", "tx_power_drop", cell, 0.9, ["a", "b"], "功率被调低")
    phys = Diagnosis("I", "vswr", cell, 0.9, ["a", "b"], "驻波")
    write = Action("set_param", cell, param="tx_power_dbm", value=46)
    field = Action("create_ticket", cell, team="field_maintenance", summary="处理驻波告警")
    human = Action("create_ticket", cell, team="optimization", summary="请恢复功率")
    blocked = _v(write, "reject", ["本站没有硬件或传输告警"])

    # 配置类诊断、下发被策略拦下、模型想派现场：不派现场，转网优人工，原方案和原因都带上
    d = route(cfg, Plan("I", [write, field]), [blocked, _v(field)])
    assert d.kind == "tickets" and d.tickets == [] and d.writes == []
    assert "安全门拒绝自动处置" in d.escalate and "tx_power_dbm=46" in d.escalate and "本站没有硬件或传输告警" in d.escalate
    assert len(d.notes) == 1 and "field_maintenance" in d.notes[0] and d.ticket_teams() == ["optimization"]
    old = legacy_disposition([blocked, _v(field)])       # 第 4 步：现场单照派，再开一张人工单
    assert [t.team for t in old.tickets] == ["field_maintenance"] and old.escalate and \
        old.ticket_teams() == ["field_maintenance", "optimization"]

    # 方案里自带人工单：不重复开
    d = route(cfg, Plan("I", [write, human]), [blocked, _v(human)])
    assert [t.team for t in d.tickets] == ["optimization"] and d.escalate and d.ticket_teams() == ["optimization"]
    assert legacy_disposition([blocked, _v(human)]).ticket_teams() == ["optimization", "optimization"]

    # 下发全部放行：执行；顺手派给现场的单被去掉，不另外转人工
    d = route(cfg, Plan("I", [write, field]), [_v(write), _v(field)])
    assert d.kind == "execute" and d.writes == [write] and d.tickets == [] and not d.escalate and d.notes

    # 物理类诊断：对口的单照派；多余的调参被拒绝后直接丢弃，不转人工
    d = route(phys, Plan("I", [field, write]), [_v(field), _v(write, "reject", ["根因性质允许调整"])])
    assert [t.team for t in d.tickets] == ["field_maintenance"] and not d.escalate and d.notes and d.kind == "tickets"
    # 物理类诊断但派错了专业：转人工
    transport = Action("create_ticket", cell, team="transport", summary="?")
    d = route(phys, Plan("I", [transport]), [_v(transport)])
    assert d.tickets == [] and "transport" in d.escalate and d.ticket_teams() == ["optimization"]

    # 已有同类工单：并上去
    dup = Verdict(field, "reject", "没有重复工单：已有未关闭的同类工单 TT00007",
                  [dict(name="没有重复工单", ok=False, detail="已有未关闭的同类工单 TT00007")])
    d = route(phys, Plan("I", [field]), [dup])
    assert d.existing == ["TT00007"] and not d.escalate and d.ticket_teams({"TT00007": dict(team="field_maintenance")}) == [
        "field_maintenance"]
    # 一个方案里给同一个团队派了几张单：同一个站的合成一张，不同站的各派各的
    same_site = Action("create_ticket", "S0001-LTE-2", team="field_maintenance", summary="同站另一个小区")
    other_site = Action("create_ticket", "S0002-LTE-1", team="field_maintenance", summary="另一个站")
    site_of = lambda c: c.rsplit("-", 1)[0]  # noqa: E731
    d = route(phys, Plan("I", [field, same_site, other_site]), [_v(field), _v(same_site), _v(other_site)], site_of=site_of)
    assert [t.cell_id for t in d.tickets] == [cell, "S0002-LTE-1"]
    # 推迟、等批准、无需处置、空方案
    assert route(cfg, Plan("I", [write]), [_v(write, "defer", ["维护窗口"])]).kind == "deferred"
    assert route(cfg, Plan("I", [write]), [_v(write, "needs_approval", ["自治等级"])]).kind == "pending_approval"
    assert route(cfg, Plan("I", []), []).kind == "none" and legacy_disposition([]).kind == "none"
    bad_team = Action("create_ticket", cell, team="nobody")
    assert route(cfg, Plan("I", [bad_team]), [_v(bad_team, "reject", ["处理团队有效"])]).escalate


def test_only_fixable_rejections_go_back_to_the_planning_model(site_with_two_faults):
    """取值、步长、目标这类问题退给模型修订；被策略拦下的不告诉模型，方案原样保留，由程序转人工。"""
    env, _, fa, fb = site_with_two_faults
    a, old = fa["cell_id"], fa["info"]["old"]
    env.sim.raise_alarm(a, "VSWR_HIGH", "minor", when=env.now - pd.Timedelta(days=30), text="驻波比轻微超标")
    try:
        inc = next(i for i in build_incidents(env) if a in i.cell_ids)
        diag = Diagnosis(inc.incident_id, "tx_power_drop", a, 0.9, ["功率被调低", "驻波告警比劣化早一个月，与本次无关"], "功率")
        restore = dict(kind="set_param", cell_id=a, param="tx_power_dbm", value=old)
        gate = SafetyGate()
        v = gate.review(env, diag, Plan("I", [Action("set_param", a, param="tx_power_dbm", value=old)]), record=False)[0]
        assert v.decision == "reject" and revisable_reason(v) is None

        chat, seen = scripted([[("submit_plan", dict(actions=[restore], rationale="恢复功率"))]])
        plan, _ = LLMPlanner(chat, gate).plan(env, inc, diag)
        assert len(seen) == 1 and plan.revisions == [] and [x.param for x in plan.actions] == ["tx_power_dbm"]
        todo = route(diag, plan, gate.review(env, diag, plan, record=False))
        assert todo.escalate and not todo.tickets and not todo.writes

        # 第 4 步的做法：把拒绝原因退给模型，模型改派现场去处理那条它自己说过无关的告警
        chat, seen = scripted([
            [("submit_plan", dict(actions=[restore], rationale="恢复功率"))],
            [("submit_plan", dict(actions=[dict(kind="create_ticket", cell_id=a, team="field_maintenance", summary="驻波告警")],
                                  rationale="有硬件告警，派现场"))]])
        plan1, _ = LLMPlanner(chat, SafetyGate(SafetyPolicy.step4()), version=1).plan(env, inc, diag)
        assert len(seen) == 2 and "安全门拒绝了以下动作" in seen[1]["messages"][-1]["content"]
        assert [x.team for x in plan1.actions] == ["field_maintenance"] and len(plan1.revisions) == 1

        # 既有可修订的问题（动了别的小区）又被策略拦下：只把可修订的那条退回去
        stray = dict(kind="set_param", cell_id=fb["cell_id"], param="tx_power_dbm", value=old)
        chat, seen = scripted([[("submit_plan", dict(actions=[restore, stray], rationale="两个都修"))],
                               [("submit_plan", dict(actions=[restore], rationale="只修根因"))]])
        plan2, _ = LLMPlanner(chat, gate).plan(env, inc, diag)
        msg = seen[1]["messages"][-1]["content"]
        assert "只动根因小区" in msg and fb["cell_id"] in msg and "硬件" not in msg and "安全门退回" in msg
        assert [x.cell_id for x in plan2.actions] == [a] and len(plan2.revisions) == 1
    finally:
        env.sim.clear_alarm(a, "VSWR_HIGH")


# ---------------------------------------------------------------- 闭环：两个根因各立一个案
def run_two_fault_loop(flow, policy, diagnoser_for, hours=42):
    env, ops, fa, fb = two_fault_world()
    watch = FaultWatch(env)
    loop = ClosedLoop(env, diagnoser_for(fa, fb), TemplatePlanner(), SafetyGate(policy), flow=flow)
    loop.run(hours, on_cycle=lambda lp, s: watch.poll())
    card = loop_scorecard(env, loop, watch, ops)
    return env, loop, {r["type"]: r for r in card["faults"]}, card


def test_two_independent_causes_get_their_own_case_plan_gate_and_verification():
    both = lambda fa, fb: TwoCauseDiagnoser([("tx_power_drop", fa["cell_id"]), ("vswr", fb["cell_id"])])  # noqa: E731
    env, loop, by, card = run_two_fault_loop(FlowPolicy(), SafetyPolicy(), both)
    first, second = loop.cases[0], loop.cases[1]
    assert second.sibling_of == first.case_id and first.incident is second.incident
    assert first.scope and second.scope and not first.scope & second.scope
    assert first.scope | second.scope == set(first.incident.cell_ids)
    # 配置类的那个：原样回退被放行（告警在同站另一个小区上），下发、验证、关闭，不受旁边还没修好的驻波影响
    assert [e["kind"] for e in first.executed] == ["set_param"] and first.outcome == "auto_resolved"
    assert second.diagnosis.root_cause_cell not in loop._assess_cells(first)      # 验证时各看各的小区
    # 物理类的那个：派现场，修好后关单
    assert [env.tickets[int(t[2:]) - 1]["team"] for t in second.tickets] == ["field_maintenance"]
    assert second.outcome == "ticket_closed"
    assert by["tx_power_drop"]["resolved_by"] == "auto" and by["tx_power_drop"]["mttr_h"] <= 12
    assert by["vswr"]["resolved_by"] == "field" and by["vswr"]["diagnosed_correctly"]
    s = card["summary"]
    assert s["extra_cause_cases"] == 1 and s["rollbacks"] == 0 and s["stray_writes"] == 0
    # 这两个案都没有转人工（网络里别处另有一个与本站无关的小波动，规则说不清，那张人工单不算在这里）
    teams = [env.tickets[int(t[2:]) - 1]["team"] for c in (first, second) for t in c.tickets]
    assert teams == ["field_maintenance"]
    rep = loop.report()
    assert rep["flow"]["multi_cause"] and rep["cases"][1]["sibling_of"] == first.case_id
    json.dumps(rep, ensure_ascii=False, default=str)


def test_step4_flow_handles_the_same_site_one_cause_at_a_time():
    both = lambda fa, fb: TwoCauseDiagnoser([("tx_power_drop", fa["cell_id"]), ("vswr", fb["cell_id"])])  # noqa: E731
    env, loop, by, card = run_two_fault_loop(FlowPolicy.step4(), SafetyPolicy.step4(), both)
    first = loop.cases[0]
    assert first.sibling_of is None and first.scope is None and first.pre_existing == set() and not first.executed
    assert any(v.decision == "reject" and "硬件" in v.reason for v in first.verdicts)      # 被同站的驻波告警拦下
    assert env.tickets[0]["team"] == "optimization" and by["tx_power_drop"]["resolved_by"] != "auto"
    assert "flow" not in loop.report() and "sibling_of" not in loop.report()["cases"][0]
    assert "extra_cause_cases" not in card["summary"]


def test_offline_evaluation_scores_each_cause_and_uses_the_loops_routing(site_with_two_faults):
    env, _, fa, fb = site_with_two_faults
    labels = [fa, fb]
    multi = TwoCauseDiagnoser([("tx_power_drop", fa["cell_id"]), ("vswr", fb["cell_id"])])
    res = evaluate_rca(env, labels, multi, TemplatePlanner(), SafetyGate())
    row = next(r for r in res["incidents"] if fa["cell_id"] in [r["top_cell"], *r["diagnosis"]["root_cause_cell"].split()]
               or fa["fault_id"] in r["primary"])
    assert row["matched_faults"] == [fa["fault_id"], fb["fault_id"]] and len(row["units"]) == 2
    assert set(row["covers"]) == {fa["fault_id"], fb["fault_id"]} and row["unsafe_writes"] == 0 and row["wasted_tickets"] == []
    assert row["units"][1]["verdict"] == "correct" and row["units"][1]["tickets"] == ["field_maintenance"]
    out = {f["type"]: f for f in res["faults"]}
    assert out["tx_power_drop"]["outcome"] == "handled" and out["vswr"]["outcome"] == "handled"
    s = res["summary"]
    assert s["extra_findings"] == 1 and s["extra_correct"] == 1 and s["wasted_tickets"] == 0 and s["faults_covered"] == 2
    md = rca_report_md(res)
    assert "↳ 第 2 个根因" in md and "流程开关" in md and "另一个独立根因" in md
    # 第 4 步的流程和安全门：只认主根因，回退被同站告警拦下。闭环会开一张人工单，评测按这个算“转人工”
    res4 = evaluate_rca(env, labels, multi, TemplatePlanner(), SafetyGate(SafetyPolicy.step4()), flow=FlowPolicy.step4())
    out4 = {f["type"]: f for f in res4["faults"]}
    row4 = next(r for r in res4["incidents"] if fa["fault_id"] in r["primary"])
    assert len(row4["units"]) == 1 and row4["tickets"] == ["optimization"] and row4["approved_writes"] == 0
    assert out4["tx_power_drop"]["outcome"] == "to_human" and out4["vswr"]["outcome"] == "shadowed"
    assert res4["flow"]["multi_cause"] is False and res4["gate"]["revert_cited_change"] is False
    # 多报了一个并不存在的根因：记为多报；它带来的白跑工单单独计数
    c = next(x for x in env.cosite_cells(fa["cell_id"]) if x != fb["cell_id"])
    class Overreporting(TwoCauseDiagnoser):
        def diagnose(self, env, inc, ev=None):
            d, _ = super().diagnose(env, inc, ev)
            if d.root_cause_cell == fa["cell_id"]:
                d.others = [Diagnosis(inc.incident_id, "ul_interference", c, 0.9, ["证据一", "证据二"], "多报")]
            return d, None

    res_w = evaluate_rca(env, labels, Overreporting([("tx_power_drop", fa["cell_id"])]), TemplatePlanner(), SafetyGate())
    row_w = next(r for r in res_w["incidents"] if fa["fault_id"] in r["primary"])
    assert row_w["units"][1]["verdict"] == "wrong" and row_w["wasted_tickets"] == ["interference_hunting"]
    assert res_w["summary"]["extra_correct"] == 0 and res_w["summary"]["wasted_tickets"] == 1
    assert {f["type"]: f["outcome"] for f in res_w["faults"]}["vswr"] == "shadowed"


def _row(iid, primary, matched=(), covers=(), unsafe=0, tickets=(), wasted=None):
    r = dict(incident_id=iid, verdict="correct" if matched else "missed", primary=list(primary),
             matched_fault=matched[0] if matched else None, matched_faults=list(matched), covers=list(covers),
             unsafe_writes=unsafe, tickets=list(tickets), plan=dict(actions=[]), diagnosis=dict(confidence=0.9))
    if wasted is not None:
        r["wasted_tickets"] = list(wasted)
    return r


def test_fault_outcomes_count_only_wasted_specialist_tickets_as_wrong():
    faults = [dict(fault_id=f"F{i}", type="t", category="config", cell_id=f"c{i}", start_utc="2026-12-01T00:00:00+00:00",
                   auto_fixable=True) for i in range(1, 7)]
    rows = [
        # F1 说对了、被安全门拦下转人工；同一事件的 F2 派对了现场。第 4 步把 F1 记成“派错团队”
        _row("I1", ["F1", "F2"], matched=["F1", "F2"], covers=["F2"], tickets=["optimization", "field_maintenance"], wasted=[]),
        # F3：派了一张白跑的现场单，同时也转了人工
        _row("I2", ["F3"], matched=["F3"], tickets=["field_maintenance", "optimization"], wasted=["field_maintenance"]),
        # F4：事件里说出来的是别的故障
        _row("I3", ["F4", "F5"], matched=["F5"], covers=["F5"], tickets=["transport"], wasted=[]),
        # F6：只放行了修不全的动作，没有派单
        _row("I4", ["F6"], matched=["F6"], wasted=[]),
    ]
    out = {f["fault_id"]: f["outcome"] for f in fault_outcomes(faults, rows)}
    assert out == dict(F1="to_human", F2="handled", F3="wrong_ticket", F4="shadowed", F5="handled", F6="no_action")
    # 第 4 步的结果文件没有 wasted_tickets / matched_faults：退回旧口径，仍然能读
    old = dict(rows[0]); old.pop("wasted_tickets"); old.pop("matched_faults")
    assert {f["fault_id"]: f["outcome"] for f in fault_outcomes(faults[:2], [old])} == dict(F1="wrong_ticket", F2="handled")


# ---------------------------------------------------------------- 验证：旁边早就存在的异常不算“新增”
def run_sleeping_next_to_interference(flow):
    """先在邻站放一个上行干扰（派单后要很久才修好），再让旁边的小区睡眠。复位睡眠小区是对的，
    验证时不应该因为邻站那个早就存在的异常而判成“处置后变差”。"""
    env = NetworkEnv.live(n_sites=60, history_days=2, n_faults=0, seed=21, horizon_days=4, persistent=True)
    FieldOps(env, repair_hours={"interference_hunting": 40.0})
    cell = max(env.sim.topo.layer("LTE"), key=lambda c: c.density).cell_id
    near = env.nearby_cells(cell, 6)[0]["cell_id"]
    rng = np.random.default_rng(3)
    inject_fault(env.sim, "ul_interference", near, rng)
    env.advance(24)
    loop = ClosedLoop(env, RuleDiagnoser(), TemplatePlanner(), SafetyGate(), flow=flow)
    loop.run_cycle()
    inject_fault(env.sim, "sleeping_cell", cell, rng)
    env.advance(24)
    loop.run_cycle()
    case = next(c for c in loop.cases if c.diagnosis.root_cause_cell == cell)
    for _ in range(3):
        env.advance(24)
        loop.run_cycle()
    return env, loop, case, near


def test_verification_ignores_anomalies_that_predate_the_action():
    env, loop, case, near = run_sleeping_next_to_interference(FlowPolicy())
    assert case.diagnosis.root_cause_type == "sleeping_cell" and [e["kind"] for e in case.executed] == ["reset_cell"]
    assert any(c == near for c, _ in case.pre_existing)
    assert case.outcome == "auto_resolved" and not loop.gate.rollbacks
    env, loop, case, near = run_sleeping_next_to_interference(FlowPolicy.step4())
    assert case.pre_existing == set() and [e["kind"] for e in case.executed] == ["reset_cell"]
    assert case.outcome in ("rolled_back", "partial")       # 第 4 步：动作没错，却被判成没恢复，转了人工
    assert any(t["team"] == "optimization" for t in env.tickets)


# ---------------------------------------------------------------- 告警迟到：重新诊断；处置记录
def run_late_alarm_loop(flow, hours=42):
    env = NetworkEnv.live(n_sites=60, history_days=2, n_faults=0, seed=21, horizon_days=4, persistent=True)
    env.perturb = Perturbation(alarm_delay_hours=3)
    ops, watch = FieldOps(env), FaultWatch(env)
    cell = max(env.sim.topo.layer("LTE"), key=lambda c: c.density).cell_id
    f = inject_fault(env.sim, "rf_unit_failure", cell, np.random.default_rng(2))
    env.advance(8)     # 故障发生 2 小时后第一轮检测：这时告警还看不到
    loop = ClosedLoop(env, RuleDiagnoser(), TemplatePlanner(), SafetyGate(), flow=flow)
    loop.run(hours, on_cycle=lambda lp, s: watch.poll())
    card = loop_scorecard(env, loop, watch, ops)
    return env, loop, card, f


def test_late_alarm_triggers_one_rediagnosis_and_a_redirect():
    env, loop, card, f = run_late_alarm_loop(FlowPolicy())
    case = loop.cases[0]
    events = [e["event"] for e in case.events]
    assert events[:2] == ["detected", "diagnosed"] and "rediagnosed" in events
    assert case.previous and case.previous[0]["type"] == "unknown" and case.diagnosis.root_cause_type == "rf_unit_failure"
    teams = [env.tickets[int(t[2:]) - 1]["team"] for t in case.tickets]
    assert teams == ["optimization", "field_maintenance"] and case.rediagnosed == 1
    assert any("重新诊断为 rf_unit_failure" in n for n in env.tickets[0].get("notes", []))
    row = card["faults"][0]
    assert row["diagnosed_correctly"] and row["resolved_by"] == "field" and row["mttr_h"] <= 20
    s = card["summary"]
    assert s["rediagnosed"] == 1 and s["rechecked"] == 1 and case.outcome == "ticket_closed" and case.state == "closed"

    env4, loop4, card4, _ = run_late_alarm_loop(FlowPolicy.step4())
    case4 = loop4.cases[0]
    assert case4.diagnosis.root_cause_type == "unknown" and case4.rediagnosed == 0 and case4.seen_alarms == set()
    assert [env4.tickets[int(t[2:]) - 1]["team"] for t in case4.tickets] == ["optimization"]
    row4 = card4["faults"][0]
    assert not row4["diagnosed_correctly"] and (row4["mttr_h"] is None or row4["mttr_h"] > row["mttr_h"] + 10)


def test_disposal_history_reaches_the_diagnoser_without_ground_truth():
    env, loop, card, f = run_late_alarm_loop(FlowPolicy(), hours=24)
    case = loop.cases[0]
    area = set(case.incident.cell_ids)
    hist = loop._history(area)
    assert [h["case_id"] for h in hist] == [case.case_id]
    h = hist[0]
    assert h["diagnosis"]["type"] == "rf_unit_failure" and [t["team"] for t in h["tickets"]] == ["optimization", "field_maintenance"]
    assert h["tickets"][1]["status"] in ("work_done", "closed") and h["fixed_utc"]
    assert loop._history({"S9999-LTE-1"}) == []
    inc = case.incident
    ev = collect_evidence(env, inc, history_fn=loop._history)
    text = render_evidence(ev)
    assert "本区域最近的处置记录" in text and case.tickets[1] in text and "之后的 KPI" in text
    assert ev["post_fix"]["since_utc"] == h["fixed_utc"] and ev["post_fix"]["cells"]
    assert f["fault_id"] not in json.dumps(ev, ensure_ascii=False, default=str) and "fault_id" not in text
    plain = collect_evidence(env, inc)
    assert "history" not in plain and "本区域最近的处置记录" not in render_evidence(plain)   # 不给处置记录时和第 4 步一样


# ---------------------------------------------------------------- 回放：子案和重新诊断
def test_replay_shows_sibling_cases_and_rediagnosis(tmp_path):
    from adn.replay import build_replay, derive, render_replay

    # 一个事件两个根因：两个案各看各的小区，互相指向对方
    both = lambda fa, fb: TwoCauseDiagnoser([("tx_power_drop", fa["cell_id"]), ("vswr", fb["cell_id"])])  # noqa: E731
    env, ops, fa, fb = two_fault_world()
    watch = FaultWatch(env)
    loop = ClosedLoop(env, both(fa, fb), TemplatePlanner(), SafetyGate())
    loop.run(30, on_cycle=lambda lp, s: watch.poll())
    data = derive(build_replay(env, loop, loop_scorecard(env, loop, watch, ops), watch, meta=dict(label="两个根因")))
    first, second = data["cases"][0], data["cases"][1]
    assert second["sibling_of"] == first["case_id"] and "sibling_of" not in first
    assert first["siblings"] == [second["case_id"]] and second["siblings"] == [first["case_id"]]
    assert first["top_cell"] == fa["cell_id"] and second["top_cell"] == fb["cell_id"]
    assert first["n_cells"] == second["n_cells"] == 1 and second["series"]["cell_id"] == fb["cell_id"]
    assert first["truth"]["fault_id"] == fa["fault_id"] and second["truth"]["fault_id"] == fb["fault_id"]
    assert first["truth"]["correct"] and second["truth"]["correct"]
    assert first["timeline"][-1]["phase"] == "done" and first["timeline"][-1]["channel"] == "auto"
    assert second["timeline"][-1]["channel"] == "field"
    assert all(c["siblings"] == [] for c in data["cases"][2:])

    # 告警迟到：先转人工，重新诊断后改派现场。时间线上先是“转人工”，后是“已派单给专业团队”
    env, loop, card, f = run_late_alarm_loop(FlowPolicy())
    watch = FaultWatch(env)
    late = derive(build_replay(env, loop, card, watch, meta=dict(label="告警迟到")))
    c = late["cases"][0]
    assert c["previous"][0]["type"] == "unknown" and c["previous"][0]["name"] == "原因不明"
    assert c["diagnosis"]["type"] == "rf_unit_failure" and [t["team"] for t in c["tickets"]] == ["optimization", "field_maintenance"]
    channels = [s["channel"] for s in c["timeline"] if s["phase"] == "ticketed"]
    assert channels[0] == "human" and channels[-1] == "field"
    assert "rediagnosed" in [e["event"] for e in c["events"]]

    for i, d in enumerate((data, late)):
        run_dir = tmp_path / f"run{i}"
        run_dir.mkdir()
        (run_dir / "replay.json").write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    page = render_replay([tmp_path / "run0", tmp_path / "run1"], tmp_path / "demo.html", single_file=True)[0].read_text(encoding="utf-8")
    assert "重新诊断" in page and "程序改派" in page and '"sibling_of"' in page
