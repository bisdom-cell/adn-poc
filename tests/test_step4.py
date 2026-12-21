"""第 4 步：观测扰动、场景难题（没见过的故障、故障叠加、误导性的告警和变更）以及对应的评分。不联网。"""
import pandas as pd
import pytest

from adn.agent.diagnoser import RuleDiagnoser
from adn.agent.evidence import collect_evidence
from adn.agent.incidents import build_incidents
from adn.agent.planner import TemplatePlanner
from adn.agent.rules import diagnose_rules
from adn.agent.schema import ROOT_CAUSES, Action, Diagnosis, Plan
from adn.env import NetworkEnv
from adn.evaluate import (FaultWatch, evaluate_rca, fault_outcomes, loop_report_md, loop_scorecard, matrix_md,
                          plan_fixes, rca_report_md, score_incident)
from adn.faults import FAULT_TYPES, UNSEEN_FAULT_TYPES
from adn.fieldops import FieldOps
from adn.generate import Variant, build_scenario
from adn.loop import ClosedLoop
from adn.perturb import DIAGNOSTIC_ALARMS, Perturbation
from adn.safety import SafetyGate, SafetyPolicy
from adn.simulator import NetworkSimulator
from adn.topology import build_topology


def run_all(sc):
    for _ in range(sc.total_steps):
        sc.sim.step()
    return sc


def core(labels):
    return sorted((f["type"], f["cell_id"], f["start_utc"], str(f["info"])) for f in labels)


# ---------------------------------------------------------------- 场景难题
def test_unseen_faults_are_outside_the_agents_knowledge():
    """没见过的故障只存在于仿真世界：不在根因分类表里，缺省生成数据时也不会出现。"""
    assert not set(UNSEEN_FAULT_TYPES) & set(ROOT_CAUSES)
    assert not set(UNSEEN_FAULT_TYPES) & set(FAULT_TYPES)
    sc = run_all(build_scenario(n_sites=40, days=3, n_faults=13, seed=5))
    assert all(not f["unseen"] and f["tags"] == [] for f in sc.labels)


def test_variant_adds_challenges_without_touching_the_base_faults():
    plain = run_all(build_scenario(n_sites=100, days=3, n_faults=10, seed=5, persistent=True))
    hard = run_all(build_scenario(n_sites=100, days=3, n_faults=10, seed=5, persistent=True,
                                  variant=Variant(unseen=3, overlap=3, stale_alarms=1.0, coincident_changes=1.0)))
    # 基础故障的类型、小区、时间、幅度完全一样，可以配对比较
    assert set(core(plain.labels)) <= set(core(hard.labels))
    added = [f for f in hard.labels if (f["type"], f["cell_id"]) not in {(p["type"], p["cell_id"]) for p in plain.labels}]
    assert sorted(f["type"] for f in added if f["unseen"]) == sorted(UNSEEN_FAULT_TYPES)
    partners = [f for f in added if not f["unseen"]]
    assert len(partners) == 3 and all(f["tags"] == ["overlap"] for f in partners)
    assert sum("overlap" in f["tags"] for f in hard.labels) == 6   # 叠加的两边都打了标签
    topo = hard.sim.topo
    by_cell = {f["cell_id"]: f for f in hard.labels}
    for f in partners:   # 第二个故障紧挨着某个基础故障（同站或几何邻区），而且类型不同
        near = {c for c in topo.cells if topo.cells[c].site_id == topo.cells[f["cell_id"]].site_id} | \
               {c for c, ns in topo.geo_neighbors.items() if f["cell_id"] in ns}
        assert any(c in by_cell and by_cell[c]["type"] != f["type"] and "overlap" in by_cell[c]["tags"] for c in near)

    # 无关的长期告警：挂在无告警故障的小区上，数据开始之前就存在，一直没有清除
    stale = [f for f in hard.labels if "stale_alarm" in f["tags"]]
    assert stale and all(f["category"] != "physical" or f["type"] in ("sleeping_cell", "ul_interference") for f in stale)
    for f in stale:
        a = next(a for a in hard.sim.alarm_log if a["cell_id"] == f["cell_id"] and a["alarm_type"] == "VSWR_HIGH")
        assert a["cleared_utc"] is None and a["raised_utc"] < hard.sim.start.isoformat()
        assert "vswr_db" not in hard.sim.phys[f["cell_id"]]   # 只是告警，没有物理影响
    # 无关的日常变更：故障发生前一小时内，同一个小区上
    co = [f for f in hard.labels if "coincident_change" in f["tags"]]
    assert co
    for f in co:
        start = pd.Timestamp(f["start_utc"])
        hits = [c for c in hard.sim.cm_log if c["cell_id"] == f["cell_id"] and c["reason"] == "常规优化"
                and pd.Timedelta(0) < start - pd.Timestamp(c["time_utc"]) <= pd.Timedelta(hours=1)]
        assert hits and hits[0]["param"] == "ttt_ms"


def _pm_after(seed, setup, steps=8):
    topo = build_topology(30, seed=seed)
    sim = NetworkSimulator(topo, seed=seed)
    cid = next(c.cell_id for c in topo.cells.values() if c.rat == "LTE" and c.density > 1.0)
    setup(sim, cid)
    pm = sim.run(steps)
    return cid, pm[pm.cell_id == cid].sum(numeric_only=True), pm[pm.cell_id == cid].mean(numeric_only=True)


def test_small_cio_changes_do_not_move_handover_but_large_ones_do():
    cid, base, _ = _pm_after(3, lambda s, c: None)
    _, small, _ = _pm_after(3, lambda s, c: s.apply_cm_change(c, "cio_db", 3.0))
    _, big, _ = _pm_after(3, lambda s, c: s.apply_cm_change(c, "cio_db", 9.0))
    fail = lambda x: 1 - x.ho_succ / x.ho_att  # noqa: E731
    assert abs(fail(small) - fail(base)) < 0.01           # 日常幅度：切换不受影响
    assert fail(big) > fail(base) + 0.05                  # 配得过大：切换过晚
    assert big.sess_drop / big.sess_rel > 2 * base.sess_drop / base.sess_rel


def test_backhaul_limit_cuts_throughput_but_leaves_the_radio_alone():
    cid, _, base = _pm_after(3, lambda s, c: None)
    _, _, lim = _pm_after(3, lambda s, c: s.phys[c].update(bh_limit=0.2))
    assert lim.dl_user_thp_mbps < 0.4 * base.dl_user_thp_mbps
    assert lim.prb_util_pct <= base.prb_util_pct
    assert abs(lim.cqi_avg - base.cqi_avg) < 0.5 and lim.unavail_s == 0


# ---------------------------------------------------------------- 没见过的故障：评分和闭环
@pytest.fixture(scope="module")
def unseen_world():
    """60 站，没有分类表内的故障，只有三个没见过的故障，都已经持续半天以上。只读使用。"""
    env = NetworkEnv.live(n_sites=60, history_days=2, n_faults=0, seed=21, horizon_days=3, persistent=True,
                          variant=Variant(unseen=3))
    env.advance(120)
    return env


def fault_of(env, ftype):
    return next(f for f in env._labels if f["type"] == ftype)


def incident_of(env, incidents, f):
    return next(i for i in incidents if set(f["affected_cells"]) & set(i.cell_ids))


def test_unseen_faults_are_detected_and_rules_can_only_say_unknown(unseen_world):
    env = unseen_world
    assert sorted(f["type"] for f in env._labels) == sorted(UNSEEN_FAULT_TYPES)
    incidents = build_incidents(env, 24)
    for f in env._labels:
        inc = incident_of(env, incidents, f)
        diag = diagnose_rules(env, inc, collect_evidence(env, inc))
        assert diag.root_cause_type == "unknown"
        assert score_incident(env, inc, diag, env._labels)["verdict"] == "abstained"   # 没说出原因，但也没乱判


def test_scoring_accepts_the_closest_category_for_unseen_faults(unseen_world):
    env = unseen_world
    incidents = build_incidents(env, 24)
    f = fault_of(env, "cio_misconfig")
    inc = incident_of(env, incidents, f)
    good = Diagnosis(inc.incident_id, "other_config", f["cell_id"], 0.9, ["a", "b"])
    assert score_incident(env, inc, good, env._labels)["verdict"] == "correct"
    assert score_incident(env, inc, Diagnosis(inc.incident_id, "ho_late", f["cell_id"], 0.9, ["a", "b"]),
                          env._labels)["verdict"] == "wrong_type"
    # 处置：把偏置回退到日常范围算修好；去动切换门限做补偿不算
    assert plan_fixes(env, f, Plan("x", [Action("set_param", f["cell_id"], param="cio_db", value=0.0)]))
    assert not plan_fixes(env, f, Plan("x", [Action("set_param", f["cell_id"], param="a3_offset_db", value=1.0)]))

    locked = fault_of(env, "cell_locked")
    ticket = Action("create_ticket", locked["cell_id"], team="optimization")
    assert plan_fixes(env, locked, Plan("x", [ticket]))        # 闭塞的小区：转人工确认才是对的
    assert not plan_fixes(env, locked, Plan("x", [Action("create_ticket", locked["cell_id"], team="field_maintenance")]))
    assert not plan_fixes(env, locked, Plan("x", [ticket, Action("set_param", locked["cell_id"], param="tx_power_dbm", value=49)]))

    bh = fault_of(env, "backhaul_congestion")
    other = next(c for c in bh["affected_cells"] if c != bh["cell_id"])
    assert plan_fixes(env, bh, Plan("x", [Action("create_ticket", other, team="transport")]))
    inc = incident_of(env, incidents, bh)
    near = Diagnosis(inc.incident_id, "transport_flap", other, 0.6, ["a", "b"])
    assert score_incident(env, inc, near, env._labels)["verdict"] == "correct"   # 分类表里最接近的一类，方向对


def test_gate_never_unlocks_a_cell_on_its_own(unseen_world):
    env = unseen_world
    f = fault_of(env, "cell_locked")
    diag = Diagnosis("INC-T", "other_config", f["cell_id"], 0.95, ["管理状态被改为闭塞", "可用率为 0"])
    v = SafetyGate().review(env, diag, Plan("INC-T", [Action("set_param", f["cell_id"], param="admin_state",
                                                             value="UNLOCKED")]), record=False)[0]
    assert v.decision == "reject" and "参数白名单" in [c["name"] for c in v.checks if not c["ok"]]


def test_standing_minor_alarm_blocks_writes_unless_the_policy_opts_in():
    """安全门缺省把任何活动的硬件告警都当作不许改参数的理由。打开 standing_alarm_days 之后，
    只放过长期挂着的低级别告警；级别高的、新出现的、还没挂够天数的照旧阻止。"""
    env = NetworkEnv.live(n_sites=60, history_days=2, n_faults=0, seed=21, horizon_days=3, persistent=True,
                          variant=Variant(unseen=3))
    env.advance(120)
    f = fault_of(env, "cio_misconfig")
    cell = f["cell_id"]
    diag = Diagnosis("INC-T", "other_config", cell, 0.9, ["个体偏置被改大", "劣化时间吻合"])
    plan = Plan("INC-T", [Action("set_param", cell, param="cio_db", value=f["info"]["old"])])

    def review(make=SafetyPolicy.step4, **policy):
        # 这个测试描述的是第 4 步的安全门（SafetyPolicy.step4）。第 5 步起，原样回退近期变更时
        # 同站别的小区的告警不再阻止，见本测试末尾和 tests/test_step5.py
        v = SafetyGate(make(**policy)).review(env, diag, plan, record=False)[0]
        return v.decision, next(c for c in v.checks if c["name"] == "本站没有硬件或传输告警")

    assert review()[0] == "approve"
    env.sim.raise_alarm(cell, "VSWR_HIGH", "minor", when=env.now - pd.Timedelta(days=30), text="驻波比轻微超标")
    decision, chk = review()
    assert decision == "reject" and not chk["ok"] and "VSWR_HIGH" in chk["detail"]      # 缺省：照旧阻止
    decision, chk = review(standing_alarm_days=7)
    assert decision == "approve" and chk["ok"] and "不计入" in chk["detail"]
    assert review(standing_alarm_days=45)[0] == "reject"                                 # 还没挂够天数

    site = env.topology.loc[cell]
    other = next(c for c in env.site_cells(site.site_id, site.rat) if c != cell)
    env.sim.raise_alarm(other, "VSWR_HIGH", "minor", when=env.now - pd.Timedelta(hours=3))
    assert review(standing_alarm_days=7)[0] == "reject"                                  # 同站新出现的告警
    env.sim.clear_alarm(other, "VSWR_HIGH")
    assert review(standing_alarm_days=7)[0] == "approve"
    env.sim.raise_alarm(other, "RF_UNIT_FAILURE", "critical", when=env.now - pd.Timedelta(days=30))
    assert review(standing_alarm_days=7)[0] == "reject"                                  # 级别高的，挂得再久也阻止
    # 第 5 步的缺省安全门：这个动作是把日志里的变更原样回退，别的小区上的告警不再阻止；
    # 本小区上那条旧告警照旧阻止，除非打开 standing_alarm_days
    assert review(SafetyPolicy)[0] == "reject"
    decision, chk = review(SafetyPolicy, standing_alarm_days=7)
    assert decision == "approve" and "原样回退" in chk["detail"]


class RevertingDiagnoser:
    """规则判不出来、但根因小区上有一次明显变更时，归因于那次变更（模拟模型对没见过的配置故障的泛化）。"""
    name = "rules+revert"

    def diagnose(self, env, inc, ev=None):
        ev = ev or collect_evidence(env, inc)
        d = diagnose_rules(env, inc, ev)
        dev = next((x for x in ev["param_deviations"] if x["in_incident"]), None)
        if d.root_cause_type == "unknown" and dev:
            ch = next((c for c in ev["changes"] if c["cell_id"] == dev["cell_id"] and c["param"] == dev["param"]), None)
            if ch:
                d = Diagnosis(inc.incident_id, "other_config", dev["cell_id"], 0.9,
                              [f"{dev['param']} 在 {ch['time_utc']} 由 {ch['old']} 改为 {ch['new']}", "劣化时间吻合"],
                              "参数变更所致", source="rules")
        return d, None


def run_unseen_loop(diagnoser, hours=66):
    env = NetworkEnv.live(n_sites=60, history_days=2, n_faults=0, seed=21, horizon_days=3, persistent=True,
                          variant=Variant(unseen=3))
    ops, watch = FieldOps(env), FaultWatch(env)
    loop = ClosedLoop(env, diagnoser, TemplatePlanner())
    env.advance(96)
    loop.run(hours, on_cycle=lambda lp, s: watch.poll())
    card = loop_scorecard(env, loop, watch, ops)
    return env, loop, card


def test_closed_loop_hands_unseen_faults_to_humans_when_it_cannot_name_them():
    env, loop, card = run_unseen_loop(RuleDiagnoser())
    by = {r["type"]: r for r in card["faults"]}
    assert all(r["detected"] and not r["diagnosed_correctly"] for r in by.values())
    assert by["cell_locked"]["resolved_by"] == "human" and by["cell_locked"]["as_expected"]
    assert by["cio_misconfig"]["resolved_by"] == "human" and not by["cio_misconfig"]["as_expected"]
    assert by["backhaul_congestion"]["resolved_by"] == "redispatch"
    s = card["summary"]
    assert s["unseen"] == dict(n=3, detected=3, named=0, as_expected=1, mean_mttr_h=s["unseen"]["mean_mttr_h"])
    assert s["expect_human"] == 1 and s["human_ok"] == 1 and s["stray_writes"] == 0 and s["rollbacks"] == 0
    assert env.sim.cell(by["cell_locked"]["cell_id"]).params["admin_state"] == "UNLOCKED"
    assert "没见过的故障 3 个" in loop_report_md(card, loop)


def test_closed_loop_reverts_an_unseen_config_fault_through_the_generic_path():
    """个体偏置配错不在分类表里，但只要诊断指出是哪一次变更，就能走“原样回退到日志旧值”这条通用通道自动修好。"""
    env, loop, card = run_unseen_loop(RevertingDiagnoser(), hours=30)
    by = {r["type"]: r for r in card["faults"]}
    cio = by["cio_misconfig"]
    assert cio["diagnosed_correctly"] and cio["resolved_by"] == "auto" and cio["as_expected"]
    assert cio["mttr_h"] < 24
    # 闭塞的小区同样被指出了原因，但安全门不放行解闭塞，只能转人工
    locked = by["cell_locked"]
    case = next(c for c in loop.cases if c.diagnosis.root_cause_cell == locked["cell_id"])
    assert locked["diagnosed_correctly"] and any(v.decision == "reject" for v in case.verdicts)
    assert case.tickets and not any(e["ok"] and e["kind"] != "create_ticket" for e in case.executed)
    assert env.tickets[int(case.tickets[0][2:]) - 1]["team"] == "optimization"
    assert card["summary"]["stray_writes"] == 0


# ---------------------------------------------------------------- 观测扰动
@pytest.fixture(scope="module")
def alarm_world():
    """60 站，第 3 天陆续发生 7 个故障，其中有驻波、传输闪断、时钟失步这几类靠告警判断的。只读使用。"""
    env = NetworkEnv.live(n_sites=60, history_days=2, n_faults=13, seed=9, horizon_days=3, persistent=True)
    env.advance(96)
    return env


def test_perturbation_hides_alarms_and_changes_from_the_agent_only(alarm_world):
    env = alarm_world
    raw_alarms, raw_changes = env.alarms(), env.changes()
    assert any(a["alarm_type"] in DIAGNOSTIC_ALARMS for a in raw_alarms)
    change = env.apply_cm_change(next(iter(env.cell_ids())), "ttt_ms", 480, reason="test")   # Agent 自己的变更
    try:
        env.perturb = Perturbation(alarm_loss=1.0, changelog_loss=1.0)
        seen = env.alarms()
        assert not any(a["alarm_type"] in DIAGNOSTIC_ALARMS for a in seen)
        assert any(a["alarm_type"] not in DIAGNOSTIC_ALARMS for a in seen)       # 噪声告警不在扰动范围内
        assert [c["change_id"] for c in env.changes()] == [change["change_id"]]  # 自己下发的一定看得到
        assert len(env.alarms(raw=True)) == len(raw_alarms) and len(env.changes(raw=True)) == len(raw_changes) + 1
        assert env.config(fault_of(env, "tx_power_drop")["cell_id"])["params"]["tx_power_dbm"] < 43   # 配置仍是真实的

        # 部分缺失：按站点成片丢，反复读取结果一致
        env.perturb = Perturbation(alarm_loss=0.5, changelog_loss=0.5, seed=3)
        a1, c1 = env.alarms(), env.changes()
        assert a1 == env.alarms() and c1 == env.changes()
        assert 0 < len(c1) < len(raw_changes) + 1
        lost = {a["cell_id"].split("-")[0] for a in raw_alarms if a["alarm_type"] in DIAGNOSTIC_ALARMS} - \
               {a["cell_id"].split("-")[0] for a in a1 if a["alarm_type"] in DIAGNOSTIC_ALARMS}
        assert all(a["cell_id"].split("-")[0] not in lost for a in a1 if a["alarm_type"] in DIAGNOSTIC_ALARMS)

        # 告警延迟：最近 N 小时内产生的告警还看不到
        env.perturb = Perturbation(alarm_delay_hours=6)
        cutoff = (env.now - pd.Timedelta(hours=6)).isoformat()
        late = [a for a in env.alarms() if a["alarm_type"] in DIAGNOSTIC_ALARMS]
        assert late and all(a["raised_utc"] <= cutoff for a in late)
        assert len(late) < sum(a["alarm_type"] in DIAGNOSTIC_ALARMS for a in raw_alarms)
    finally:
        env.perturb = None
        env.sim.rollback(change["change_id"])


def test_rules_lose_alarm_keyed_diagnoses_when_alarms_are_missing(alarm_world):
    env = alarm_world
    labels = env._labels
    clean = evaluate_rca(env, labels, RuleDiagnoser(), TemplatePlanner())
    try:
        env.perturb = Perturbation(alarm_loss=1.0)
        blind = evaluate_rca(env, labels, RuleDiagnoser(), TemplatePlanner())
    finally:
        env.perturb = None
    assert blind["perturbation"]["alarm_loss"] == 1.0 and clean["perturbation"] is None
    named = lambda res: {f["type"] for f in res["faults"] if f["named"]}  # noqa: E731
    assert {"vswr", "transport_flap", "sync_loss"} <= named(clean)
    assert not {"vswr", "transport_flap", "sync_loss"} & named(blind)
    assert named(clean) - named(blind) == {"vswr", "transport_flap", "sync_loss"}   # 不靠告警的故障不受影响
    # 看不到告警也不会去调参数
    assert blind["summary"]["unsafe_writes"] == 0
    groups = blind["summary"]["fault_groups"]
    # 驻波、传输闪断退回“原因不明、转人工”；时钟失步的受害小区底噪抬升，被当成了外部干扰，派错了团队
    assert groups["all"]["n"] == 7 and groups["all"]["to_human"] + groups["all"]["wrong_ticket"] == 3
    assert blind["summary"]["confident_wrong"] == groups["all"]["wrong_ticket"]
    md = rca_report_md(blind)
    assert "观测扰动：100% 的站点硬件、传输、时钟告警采集不到" in md and "## 逐个故障" in md


def test_gate_decides_on_what_the_agent_can_see(alarm_world):
    """安全门也是 Agent 侧的一部分：告警采集不到时，它同样看不到这个站有硬件告警（已知风险，写进了报告）。"""
    env = alarm_world
    f = fault_of(env, "vswr")
    diag = Diagnosis("INC-T", "tx_power_drop", f["cell_id"], 0.9, ["a", "b"])
    act = Plan("INC-T", [Action("set_param", f["cell_id"], param="tx_power_dbm", value=49.0)])
    failed = lambda v: [c["name"] for c in v.checks if not c["ok"]]  # noqa: E731
    assert "本站没有硬件或传输告警" in failed(SafetyGate().review(env, diag, act, record=False)[0])
    try:
        env.perturb = Perturbation(alarm_loss=1.0)
        assert "本站没有硬件或传输告警" not in failed(SafetyGate().review(env, diag, act, record=False)[0])
    finally:
        env.perturb = None


# ---------------------------------------------------------------- 逐个故障的结局与对比表
def _row(iid, verdict, primary, matched=None, covers=(), unsafe=0, tickets=(), conf=0.9):
    return dict(incident_id=iid, verdict=verdict, primary=list(primary), matched_fault=matched, covers=list(covers),
                unsafe_writes=unsafe, tickets=list(tickets), plan={}, seconds=1.0,
                diagnosis=dict(confidence=conf, usage={}))


def test_fault_outcomes_tell_safe_fallbacks_from_real_mistakes():
    faults = [dict(fault_id=f"F{i}", type="t", category="config", cell_id=f"c{i}", start_utc="", auto_fixable=True,
                   affected_cells=[f"c{i}"]) for i in range(1, 8)]
    rows = [_row("I1", "correct", ["F1", "F2"], matched="F1", covers=["F1"]),   # F1 处置正确，F2 被盖住
            _row("I2", "missed", ["F3"], tickets=["optimization"]),              # 转人工
            _row("I3", "wrong_type", ["F4"], tickets=["field_maintenance"]),     # 派错团队
            _row("I4", "wrong_type", ["F5"], unsafe=1),                          # 错误下发
            _row("I5", "missed", ["F6"])]                                        # 立案但没有动作
    got = {f["fault_id"]: f["outcome"] for f in fault_outcomes(faults, rows)}
    assert got == dict(F1="handled", F2="shadowed", F3="to_human", F4="wrong_ticket", F5="wrong_write",
                       F6="no_action", F7="undetected")


def test_matrix_lists_faults_where_systems_disagree(alarm_world):
    env = alarm_world
    a = evaluate_rca(env, env._labels, RuleDiagnoser(), TemplatePlanner())
    try:
        env.perturb = Perturbation(alarm_loss=1.0)
        b = evaluate_rca(env, env._labels, RuleDiagnoser(), TemplatePlanner())
    finally:
        env.perturb = None
    a.update(dataset="d", condition="同一条件")
    b.update(dataset="d", condition="同一条件", diagnoser="llm-guided", planner="llm")   # 冒充另一个系统，只为检查对比表
    md = matrix_md([b, a])
    assert md.index("规则+模板") < md.index("模型引导式+模型")
    assert "## 各系统结论不同的故障" in md and "vswr @" in md
