"""第 7 步：核对异常开始的时间、观察期跟到小区自己恢复、把回滚当作一次试验。模型用测试替身代替，不联网。

场景和第 6 步的测试共用一个小网络（test_step6.fix_then）：一个小区的功率被误调低，闭环把它改回去（正确的修复），
然后看周边另有异常时怎么判。每个场景都成对地检查：第 7 步的缺省行为是什么，FlowPolicy.step6() 关掉之后是不是和原来一样。
"""
import argparse
import json
import re
import subprocess
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from adn import agent_cli
from adn.agent.planner import TemplatePlanner
from adn.agent.prompts import render_verification
from adn.env import NetworkEnv
from adn.evaluate import FaultWatch, _loops_tally, loop_report_md, loop_scorecard, loops_summary_md, stress_text
from adn.faults import fault_resolved, inject_fault
from adn.fieldops import FieldOps
from adn.flow import FlowPolicy, beyond_signature
from adn.loop import ClosedLoop
from adn.onset import onset_class, onset_text, regained, resolvable, rollback_class, rollback_text, shift_at
from adn.replay import build_replay, derive, render_replay
from adn.safety import SafetyGate
from adn.stress import MASK_TYPES, ActionStress

from test_step6 import Recording, events, fix_then

QUARTER = pd.Timedelta(minutes=15)


# ---------------------------------------------------------------- 异常从哪一刻开始（纯统计，不经过仿真器）
def frame(cqi=lambda i: 0.0, drop=lambda i: 0.0, hours=18, acted=12, seed=0, traffic=400, cell="A-1"):
    """一个小区两天的健康历史，再加 hours 小时：第 acted 小时下发。cqi(i)、drop(i) 给出下发前后第 i 个统计周期
    （下发那一刻起的第一个是 0）CQI 降低多少、掉线率抬高多少。返回（PM, 下发时刻, 现在）。"""
    rng = np.random.default_rng(seed)
    start = pd.Timestamp("2026-12-01", tz="UTC")
    n0, n = 2 * 96, 2 * 96 + hours * 4
    at = start + (n0 + acted * 4) * QUARTER
    rows = []
    for k in range(n):
        t, i = start + k * QUARTER, k - n0 - acted * 4
        load = 1 + 0.4 * np.sin(2 * np.pi * (k % 96) / 96)
        rel = int(traffic * load)
        bad = k >= n0
        p = 0.01 + (drop(i) if bad else 0.0)
        rows.append(dict(time_utc=t, cell_id=cell, cqi_avg=10 - 0.3 * load - (cqi(i) if bad else 0.0) + rng.normal(0, 0.3),
                         sess_rel=rel, sess_succ=rel, sess_drop=rng.binomial(rel, p), rrc_att=rel, rrc_succ=rel,
                         ho_att=rel, ho_succ=rel, ul_noise_dbm=-115.0, prb_util_pct=40.0, dl_user_thp_mbps=20.0,
                         users_avg=50.0, unavail_s=0))
    return pd.DataFrame(rows), at, start + n * QUARTER


CQI = {"cqi": dict(current=6.0, baseline=9.7)}
BOTH = {**CQI, "drop_rate": dict(current=0.03, baseline=0.01)}


@pytest.mark.parametrize("start,expected", [(-40, "before"), (-8, "before"), (-2, "before"), (0, "at"), (1, "at"),
                                            (4, "after"), (9, "after"), (14, "after")])
def test_onset_is_told_apart_by_the_quarter_hour(start, expected):
    """同样大小的一次 CQI 下跌，只有正好从下发那一刻（允许晚一个统计周期）开始的才算 at。"""
    for seed in range(5):
        pm, at, now = frame(cqi=lambda i: 3.0 * (i >= start), drop=lambda i: 0.02 * (i >= start), seed=seed)
        test = shift_at(pm, "A-1", BOTH, at, now)
        assert onset_class(test) == expected, (seed, test)


def test_onset_ignores_an_older_problem_that_ended_and_sees_through_a_mix():
    # 下发之前有过另一次异常、已经恢复；新的异常正好从下发开始：仍然是 at
    old_then_at = lambda i: 3.0 * (-30 <= i < -16) + 3.0 * (i >= 0)  # noqa: E731
    # 下发之前就有轻微异常，下发那一刻又明显加重：也是 at，这次动作至少有一部分责任
    worse_at = lambda i: 1.0 + 3.0 * (i >= 0)  # noqa: E731
    # 下发之前就有，下发之后不变，过了两个小时又加重：说不清，不能单凭时间排除
    worse_later = lambda i: 1.0 + 3.0 * (i >= 8)  # noqa: E731
    for shape, expected in ((old_then_at, {"at"}), (worse_at, {"at"}), (worse_later, {"after", "unclear"})):
        for seed in range(5):
            pm, at, now = frame(cqi=shape, seed=seed)
            assert onset_class(shift_at(pm, "A-1", CQI, at, now)) in expected, seed


def test_healthy_or_missing_data_is_never_blamed_on_the_action():
    for seed in range(20):
        pm, at, now = frame(seed=seed)
        assert onset_class(shift_at(pm, "A-1", BOTH, at, now)) != "at"
    assert shift_at(pm, "B-9", BOTH, at, now) is None and onset_class(None) == "unclear"
    assert shift_at(pm, "A-1", BOTH, now - QUARTER, now) is None                    # 下发之后只有一个统计周期
    empty = pm.assign(cqi_avg=np.nan)
    assert shift_at(empty, "A-1", CQI, at, now) is None
    assert "数据太少" in onset_text(None, "unclear") and "数据太少" in rollback_text(None, "unclear")


def test_rollback_effect_is_read_at_the_rollback_itself():
    """at 换成回滚的时刻：异常随着回滚消失是 recovered；一直在，或者过了几个小时才被别的处置修好，是 unchanged。"""
    gone = lambda i: 3.0 * (-24 <= i < 0)          # noqa: E731
    stays = lambda i: 3.0 * (i >= -24)             # noqa: E731
    fixed_later = lambda i: 3.0 * (-24 <= i < 12)  # noqa: E731
    halved = lambda i: 3.0 * (-24 <= i < 0) + 1.5 * (i >= 0)  # noqa: E731
    for shape, expected in ((gone, {"recovered"}), (stays, {"unchanged"}), (fixed_later, {"unchanged"}),
                            (halved, {"recovered", "unclear"})):       # 好了一半：不一定分辨得清，但不能说没有作用
        for seed in range(5):
            pm, at, now = frame(cqi=shape, seed=seed)
            assert rollback_class(shift_at(pm, "A-1", CQI, at, now)) in expected, (seed, expected)
    for seed in range(5):                          # 本来就没有异常：谈不上好转，也谈不上没有好转
        pm, at, now = frame(seed=seed)
        assert rollback_class(shift_at(pm, "A-1", CQI, at, now)) == "unclear"


def test_explanations_name_the_kpi_the_size_and_the_time():
    text = {}
    for key, start in (("before", -8), ("at", 0), ("after", 9)):
        pm, at, now = frame(cqi=lambda i: 3.0 * (i >= start))
        t = shift_at(pm, "A-1", CQI, at, now)
        text[key] = onset_text(t, onset_class(t))
    assert re.search(r"平均 CQI 在下发之前就比基线差 [23]\.\d.*下发之前 2 小时开始", text["before"])
    assert re.search(r"平均 CQI 在下发之前比基线差 0\.\d，下发后 30 分钟以内又变差 [23]\.\d", text["at"])
    assert re.search(r"下发之后大约 2 小时 15 分才开始变差", text["after"])
    pm, at, now = frame(cqi=lambda i: 3.0 * (-24 <= i < 0))
    assert re.search(r"回滚之前比基线差 [23]\.\d，回滚后 30 分钟以内好转 [23]\.\d", rollback_text(shift_at(pm, "A-1", CQI, at, now), "recovered"))


def test_only_a_clear_anomaly_is_worth_a_rollback():
    for size, expected in ((3.0, True), (0.3, False)):
        for seed in range(5):
            pm, at, now = frame(cqi=lambda i: size * (i >= 0), seed=seed)
            assert resolvable(shift_at(pm, "A-1", CQI, at, now)) is expected, (size, seed)
    assert resolvable(None) is False


def test_a_cell_that_only_loses_a_benefit_is_not_degraded_by_the_action():
    """旁边的小区功率被误调低时，这个小区受的干扰变小、比平时还好；把功率调回去，它回到平时的水平，这不是劣化。
    两个小时之后它自己出了问题：开始时间要算到那时候。回滚时好处又回来了，也不能当成异常随着回滚好转。"""
    relief_then_fault = lambda i: -1.0 * (i < 0) + 1.5 * (i >= 8)                       # noqa: E731
    for seed in range(5):
        pm, at, now = frame(cqi=relief_then_fault, seed=seed)
        test = shift_at(pm, "A-1", CQI, at, now)
        assert onset_class(test) == "after" and test.main_cut in (7, 8, 9), (seed, test)
        gave = regained(test)
        assert 0.7 <= gave["cqi"] <= 1.4, (seed, gave)
        # 第 12 小时下发、第 18 小时回滚：回滚只是把下发之前的好处还了回来，故障还在
        both = lambda i: -1.0 * (i < -24) + 1.5 * (i >= -16) - 1.0 * (i >= 0)           # noqa: E731
        pm, back, now = frame(cqi=both, hours=24, acted=18, seed=seed)
        assert rollback_class(shift_at(pm, "A-1", CQI, back, now)) != "unchanged"
        assert rollback_class(shift_at(pm, "A-1", CQI, back, now, expected=gave)) == "unchanged", seed
        # 真的是副作用时，扣掉这一部分照样认得出来
        side = lambda i: -1.0 * (i < -24) + 3.0 * (-24 <= i < 0) - 1.0 * (i >= 0)       # noqa: E731
        pm, back, now = frame(cqi=side, hours=24, acted=18, seed=seed)
        assert rollback_class(shift_at(pm, "A-1", CQI, back, now, expected=gave)) == "recovered", seed
    assert regained(None) == {}


# ---------------------------------------------------------------- 副作用有一个说得通的假解释：时间对得上，不听解释
@pytest.fixture(scope="module")
def alibi():
    """诊断方会把受害小区说成它自己的天馈故障（置信度 0.9）。第 6 步相信了，见 test_step6 里
    test_wrong_attribution_is_rolled_back_once_the_spawned_case_is_refuted：多暴露了两个周期，还白派了一张现场单。"""
    return fix_then(FlowPolicy(), stress=dict(side_effect=1.0), claim=lambda inc: ("vswr", inc.cell_ids[0], 0.9))


def test_side_effect_is_rolled_back_at_the_first_look_whatever_the_alibi(alibi):
    w = alibi
    case, att, victim = w.case, w.case.attribution, w.stress.events[0]["victim"]
    assert not att["independent"] and att["at_action"] == att["suspects"] == [victim]
    assert att["onsets"][victim]["when"] == "at" and "正好从下发那一刻变差" in att["text"]
    # 时间已经说明问题，不需要再花一次诊断，假解释根本没有机会说出来
    assert all(c.verification is None for c in w.diagnoser.calls) and len(w.loop.cases) == 1
    order = events(case)
    assert order.index("not_attributed") < order.index("rolled_back") < order.index("trial_started") \
        < order.index("escalated") < order.index("trial_confirmed")
    # 回滚之后再看 6 小时：受害小区随着回滚好转，坐实是副作用，不再重新下发，结论写进同一张人工单
    t = case.trial
    assert t["source"] == "verify" and t["cells"] == [victim] and t["result"] == "confirmed" and "reapplied" not in t
    assert t["effects"][victim]["effect"] == "recovered" and "好转" in t["text"]
    assert case.outcome == "rolled_back" and w.power() != w.fault["info"]["old"]
    assert [x["team"] for x in w.env.tickets] == ["optimization"] and "坐实是本次动作的副作用" in w.env.tickets[0]["notes"][0]
    # 记分：第一次验证就回滚，只暴露了一个周期
    st = w.stress.scorecard(w.loop)
    s = st["summary"]
    assert (s["side_effects_rolled_back"], s["side_effects_rolled_back_late"], s["side_effects_kept"]) == (1, 0, 0)
    assert s["side_effect_mean_exposure_h"] == 6.0 and (s["trials_right"], s["trials_wrong"]) == (1, 0)
    card = dict(w.card(), stress=st)
    assert (card["summary"]["trials"], card["summary"]["trials_confirmed"], card["summary"]["reapplied"]) == (1, 1, 0)
    md = loop_report_md(card, w.loop)
    assert "因为周边异常而回滚 1 次，坐实是副作用 1 次" in md and "回滚试验有明确结论的 1 次，和真值一致 1 次" in md


def test_a_real_symptom_does_not_cover_for_what_it_cannot_explain():
    """两件事叠在同一个小区上：副作用从下发那一刻起压低了它的 CQI，两小时之后它又真的受了上行干扰。
    上行底噪抬升是它自己的问题，但是解释不了 CQI。第 6 步看到底噪就算“与动作无关”，而且不进观察期，副作用一直留着。"""
    both = dict(stress=dict(side_effect=1.0), second="ul_interference", on_victim=True, cycles=1)
    w = fix_then(FlowPolicy(), **both)
    victim, att = w.stress.events[0]["victim"], w.case.attribution
    assert w.second["cell_id"] == victim and att["at_action"] == [victim]
    assert "平均 CQI" in att["text"] and "它自己上行底噪抬升" in att["text"] and "解释不了这一项" in att["text"]
    assert w.case.trial["result"] == "confirmed" and w.stress.scorecard(w.loop)["summary"]["side_effects_kept"] == 0
    old = fix_then(FlowPolicy.step6(), **both)
    assert [b["how"] for b in old.case.attribution["basis"]] == ["signature"] and not old.case.attribution["probation"]
    assert old.case.outcome == "auto_resolved" and old.stress.scorecard(old.loop)["summary"]["side_effects_kept"] == 1


def test_which_kpis_a_symptom_cannot_explain():
    kpi = lambda cur, base: dict(current=cur, baseline=base, z=-9.0)  # noqa: E731
    noise = {"ul_noise": kpi(-104.0, -114.0), "drop_rate": kpi(0.05, 0.01), "cqi": kpi(6.0, 9.5)}
    assert set(beyond_signature(noise)) == {"cqi"}                          # CQI 是终端测下行得到的，和上行干扰无关
    assert beyond_signature({k: v for k, v in noise.items() if k != "cqi"}) == {}
    assert beyond_signature({**noise, "availability": kpi(0.8, 1.0)}) == {}   # 退服影响整个小区，什么都解释得了


# ---------------------------------------------------------------- 正确的修复旁边正好出了别的故障：回滚只是试一下
@pytest.fixture(scope="module")
def unexplained_neighbour():
    """修好之后两小时，邻区真的出了天馈故障，但是验证时的诊断说不出原因：只能回滚。"""
    return fix_then(FlowPolicy(), "vswr", claim=lambda inc: ("unknown", "", 0.0), cycles=6)


def test_a_correct_fix_is_put_back_when_the_rollback_did_not_help_the_neighbour(unexplained_neighbour):
    w = unexplained_neighbour
    case, t = w.case, w.case.trial
    assert case.attribution["onsets"][w.near]["when"] == "after" and case.attribution["at_action"] == []
    order = events(case)
    assert order.index("rolled_back") < order.index("trial_started") < order.index("trial_exonerated") \
        < order.index("reapplied") < order.index("verify_resolved") < order.index("ticket_withdrawn")
    assert order.count("rolled_back") == 1 and t["result"] == "exonerated" and t["reapplied"] is True
    assert t["effects"][w.near]["effect"] == "unchanged"
    assert case.outcome == "auto_resolved" and case.state == "resolved" and w.power() == w.fault["info"]["old"]
    # 试验期间不耽误邻区：它当时就另外立了案、派了对口的单
    other = w.loop.cases[1]
    assert other.opened_at == pd.Timestamp(t["started_utc"]) and other.diagnosis.root_cause_type == "vswr"
    # 变更日志里留得下来龙去脉：下发、回滚、重新下发，后两条都指回第一条
    log = [c for c in w.env.changes() if c["cell_id"] == w.cell and c["operator"] == "adn-agent"]
    assert [c["reason"].split()[0] for c in log] == [case.case_id, "rollback", "reapply"]
    assert log[1]["reason"].split()[1] == log[2]["reason"].split()[1] == log[0]["change_id"]


def test_the_human_ticket_is_withdrawn_and_nobody_acts_on_it(unexplained_neighbour):
    w = unexplained_neighbour
    ticket = next(x for x in w.env.tickets if x["ticket_id"] in w.case.tickets)
    assert ticket["team"] == "optimization" and ticket["status"] == "closed" and ticket["withdrawn"]
    assert "重新下发" in ticket["notes"][0] and "撤回这张单" in ticket["notes"][-1]
    # 人工处理要 24 小时，单子 12 小时就撤回了：到时候没有人再去改这个小区
    assert w.env.now > pd.Timestamp(ticket["time_utc"]) + pd.Timedelta(hours=30)
    assert {c["operator"] for c in w.env.changes() if c["cell_id"] == w.cell and c["param"] == "tx_power_dbm"
            and pd.Timestamp(c["time_utc"]) > w.case.opened_at} <= {"adn-agent"}
    assert w.watch.resolved_by[w.fault["fault_id"]] == "auto" and w.watch.relapses == {w.fault["fault_id"]: 1}
    s = w.card()["summary"]
    assert (s["trials"], s["trials_exonerated"], s["reapplied"], s["reapplied_ok"], s["reapplied_on_real_fault"]) == (1, 1, 1, 1, 1)
    f = next(r for r in w.card()["faults"] if r["fault_id"] == w.fault["fault_id"])
    assert f["resolved_by"] == "auto" and f["relapses"] == 1 and f["mttr_h"] == 18.0       # 试一次的代价：晚了 12 小时


def test_step6_leaves_the_same_correct_fix_rolled_back():
    w = fix_then(FlowPolicy.step6(), "vswr", claim=lambda inc: ("unknown", "", 0.0))
    assert w.case.outcome == "rolled_back" and w.case.trial is None and w.power() != w.fault["info"]["old"]
    assert "trial" not in w.case.to_dict() and "onsets" not in w.case.attribution
    assert w.watch.relapses == {w.fault["fault_id"]: 1} and w.fault["fault_id"] not in w.watch.resolved_by


@pytest.fixture(scope="module")
def wrongly_named():
    """邻区真的出了故障，但诊断给错了类型：派出去的单被退回。第 6 步因此认定“与动作无关”不成立，把正确的修复撤掉。"""
    return fix_then(FlowPolicy(), "vswr", claim=lambda inc: ("transport_flap", inc.cell_ids[0], 0.9), cycles=4)


def test_a_returned_ticket_starts_a_trial_not_a_verdict(wrongly_named):
    w = wrongly_named
    case, att, t = w.case, w.case.attribution, w.case.trial
    order = events(case)
    assert order.index("attributed") < order.index("verify_resolved") < order.index("attribution_refuted") \
        < order.index("rolled_back") < order.index("trial_exonerated") < order.index("reapplied") < order.index("ticket_withdrawn")
    assert t["source"] == "probation" and t["result"] == "exonerated" and att["settled"] == "refuted"
    assert "工单被退回" in next(e["detail"] for e in case.events if e["event"] == "attribution_refuted")
    assert case.outcome == "auto_resolved" and w.power() == w.fault["info"]["old"]
    s = w.card()["summary"]
    assert (s["deferred_rollbacks"], s["trials_deferred"], s["reapplied_ok"]) == (1, 1, 1)


def test_step6_undoes_the_correct_fix_when_the_ticket_is_returned():
    w = fix_then(FlowPolicy.step6(), "vswr", claim=lambda inc: ("transport_flap", inc.cell_ids[0], 0.9))
    assert events(w.case)[-3:] == ["attribution_refuted", "rolled_back", "escalated"]
    assert w.case.outcome == "rolled_back" and w.power() != w.fault["info"]["old"]


def test_recovery_with_two_possible_causes_is_settled_by_doing_it_again():
    """邻区是睡眠小区：回滚的同一时刻，它自己的案把它复位了。它好转了，但分不清是谁的作用，所以重新下发再看一次。"""
    w = fix_then(FlowPolicy(), "sleeping_cell", claim=lambda inc: ("unknown", "", 0.0))
    case, t, other = w.case, w.case.trial, w.loop.cases[1]
    assert other.diagnosis.root_cause_type == "sleeping_cell" and other.acted_at == pd.Timestamp(t["started_utc"])
    assert t["result"] == "confounded" and t["effects"][w.near]["effect"] == "confounded" and other.case_id in t["text"]
    assert t["reapplied"] is True and case.outcome == "auto_resolved" and w.power() == w.fault["info"]["old"]
    assert events(case).count("rolled_back") == 1


# ---------------------------------------------------------------- 过几个小时才出现的副作用：判错了，事后也要能发现
def test_a_late_side_effect_is_caught_by_the_probation_and_confirmed_by_the_trial():
    w = fix_then(FlowPolicy(), stress=dict(side_effect=1.0, side_delay_hours=3.0), cycles=3,
                 claim=lambda inc: ("vswr", inc.cell_ids[0], 0.9))
    ev, case, t = w.stress.events[0], w.case, w.case.trial
    assert ev["delay_steps"] > 1                                  # 不是立刻出现的，从时间上看不出和下发的关系
    assert case.attribution["onsets"][ev["victim"]]["when"] == "after" and "attributed" in events(case)
    assert t["source"] == "probation" and t["result"] == "confirmed" and t["cells"] == [ev["victim"]]
    assert case.outcome == "rolled_back" and "reapplied" not in events(case) and "dl_extra_db" not in w.env.sim.phys[ev["victim"]]
    s = w.stress.scorecard(w.loop)["summary"]
    assert (s["side_effects_rolled_back"], s["side_effects_rolled_back_late"], s["trials_right"], s["trials_wrong"]) == (1, 1, 1, 0)


def test_a_change_put_back_after_a_tie_is_undone_again_when_the_cell_turns_bad_again():
    """分不清是谁的作用，重新下发再看一次。副作用跟着又来了：这时不再听任何解释，撤掉，不再试。"""
    w = fix_then(FlowPolicy(), stress=dict(side_effect=1.0, side_delay_hours=3.0), claim=lambda inc: ("unknown", "", 0.0), cycles=0)
    case, victim, other = w.case, w.stress.events[0]["victim"], w.loop.cases[1]
    assert case.trial["cells"] == [victim] and case.trial["result"] is None and victim in other.watch
    other.acted_at = w.env.now                                    # 假设另一个案在回滚的同一时刻也动过这个小区
    w.env.advance(24)
    w.cycle()
    assert case.trial["result"] == "confounded" and case.trial["reapplied"] is True and case.state == "observing"
    # 它在回滚之前的异常还留在 24 小时的检测窗口里，但不能算成“本来就有的”，否则再变差时看不见
    assert not any(c == victim for c, _ in case.pre_existing)
    w.env.advance(24)
    w.cycle()
    assert "回滚之后好转了，重新下发之后又变差" in case.attribution["text"] and case.attribution["at_action"] == [victim]
    assert case.outcome == "rolled_back" and case.state == "ticketed" and events(case).count("rolled_back") == 2
    assert events(case).count("trial_started") == 1 and "dl_extra_db" not in w.env.sim.phys[victim]
    assert len([t for t in w.env.tickets if t["ticket_id"] in case.tickets]) == 1             # 还是同一张人工单


def test_a_side_effect_that_looks_minor_at_first_is_followed_and_caught():
    """副作用在验证前不到两小时才出现：验证窗口里看着很轻，算验证通过。观察期接着看，它没有恢复，又说不出别的原因。"""
    w = fix_then(FlowPolicy(), stress=dict(side_effect=1.0, side_db=(4.0, 4.0), side_delay_hours=5.0))
    case, att, victim = w.case, w.case.attribution, w.stress.events[0]["victim"]
    order = events(case)
    assert order.index("verify_resolved") < order.index("minor_watch") < order.index("attribution_refuted") \
        < order.index("trial_started") < order.index("trial_confirmed")
    assert att["minor"] and att["cells"] == [victim] and case.trial["source"] == "probation" and case.outcome == "rolled_back"
    s = w.card()["summary"]
    assert (s["minor_watched"], s["kept_despite_others"], s["trials_confirmed"]) == (1, 0, 1) and w.card()["attributions"] == []
    # 第 6 步：验证通过就结案了，副作用一直留着
    old = fix_then(FlowPolicy.step6(), stress=dict(side_effect=1.0, side_db=(4.0, 4.0), side_delay_hours=5.0))
    assert old.case.outcome == "auto_resolved" and old.case.attribution is None
    assert old.stress.scorecard(old.loop)["summary"]["side_effects_kept"] == 1


def test_an_anomaly_too_faint_to_judge_is_not_worth_a_trial():
    """1.5 dB 的影响回滚了也看不出有没有作用：不拿正确的修复去试，那个小区自己的案会转人工。"""
    w = fix_then(FlowPolicy(), stress=dict(side_effect=1.0, side_db=(1.5, 1.5)), cycles=3)
    assert w.case.attribution["minor"] and w.case.attribution["settled"] is None and w.case.trial is None
    assert w.case.outcome == "auto_resolved" and w.power() == w.fault["info"]["old"]
    assert [c.diagnosis.root_cause_type for c in w.loop.cases[1:]] == ["unknown"]


# ---------------------------------------------------------------- 观察期跟到小区自己恢复
def test_probation_ends_when_the_cells_themselves_have_recovered():
    w = fix_then(FlowPolicy(), "sleeping_cell")
    att = w.case.attribution
    assert att["probation"] and att["settled"] == "confirmed" and att["cell_status"] == {w.near: "recovered"}
    assert events(w.case)[-1] == "attribution_confirmed" and f"{w.near} 已恢复" in w.case.events[-1]["detail"]
    assert w.case.trial is None and w.power() == w.fault["info"]["old"]


def test_probation_follows_whoever_handles_the_cell_now():
    """观察期里逐个小区问：现在有没有一个站得住的解释。案卷直接改成各种状态来问。"""
    w = fix_then(FlowPolicy(), "sleeping_cell", cycles=0)
    loop, case, att, other = w.loop, w.case, w.case.attribution, w.loop.cases[1]
    ask = lambda: loop._unexplained(case, att, w.near)  # noqa: E731
    assert w.near in other.watch and ask() is None                         # 在办，诊断说得通
    other.reviewed.add("TT99999")
    assert "工单被退回" in ask()                                             # 单子被退回：解释站不住了
    other.reviewed.clear()
    other.outcome, other.own_ok = "rolled_back", False
    assert "处置无效" in ask()
    other.own_ok = True                                                    # 它是因为周边才回滚的，自己的目标当时恢复了
    assert ask() is None
    other.outcome = ""
    other.diagnosis.root_cause_type = "unknown"
    assert "没有找到原因" in ask()
    other.diagnosis.root_cause_type, other.state = "sleeping_cell", "closed"
    assert ask() is None and att["unheld_since"] == {w.near: w.env.now.isoformat()}     # 刚放出来：等检测重新立案
    w.env.advance(24)
    assert ask() == "没有在办的案在处理它"
    other.state = "ticketed"                                               # 又有案接手了：重新计时
    assert ask() is None and att["unheld_since"] == {}


# ---------------------------------------------------------------- 只有复位：没有可以回滚的内容
def test_reset_only_action_closes_when_its_own_target_recovered():
    unknown = lambda inc: ("unknown", "", 0.0)  # noqa: E731
    w = fix_then(FlowPolicy(), "vswr", first="sleeping_cell", claim=unknown, cycles=0)
    case = w.case
    assert [e["kind"] for e in case.executed] == ["reset_cell"] and case.outcome == "auto_resolved" and case.tickets == []
    assert events(case)[-2:] == ["released", "verify_resolved"] and "没有可以回滚的内容" in case.events[-2]["detail"]
    assert all(c.verification is None for c in w.diagnoser.calls)          # 归因成不成立都不改变处置，不花这次诊断
    assert w.loop.cases[1].spawned_from == case.case_id and w.loop.cases[1].diagnosis.root_cause_cell == w.near
    assert w.card()["summary"]["released_after_reset"] == 1
    # 第 6 步：归因不成立就走“回滚、转人工”，其实什么也没有撤，多开了一张没有用的人工单
    old = fix_then(FlowPolicy.step6(), "vswr", first="sleeping_cell", claim=unknown, cycles=0)
    assert old.case.outcome == "rolled_back" and "rolled_back" not in events(old.case) and len(old.case.tickets) == 1


# ---------------------------------------------------------------- 两个案同一时刻下发，够得着同一个受害小区
def two_fixes(guilty, cycles=4):
    """两个相距不远的小区功率都被误调低，同一个周期里都改了回去；其中 guilty 那一条下发带坏了它们中间的小区。"""
    env = NetworkEnv.live(n_sites=60, history_days=2, n_faults=0, seed=21, horizon_days=6, persistent=True)
    w = SimpleNamespace(env=env, ops=FieldOps(env))
    w.watch = FaultWatch(env, w.ops)
    layer = [c.cell_id for c in env.sim.topo.layer("LTE")]
    site = lambda c: env.sim.cell(c).site_id  # noqa: E731
    near = {c: [r["cell_id"] for r in env.nearby_cells(c, 6)] for c in layer}
    a = max(env.sim.topo.layer("LTE"), key=lambda c: c.density).cell_id
    b, w.victim = next((b, v) for b in layer if site(b) != site(a) and b not in near[a] and a not in near[b]
                       for v in near[a] if v in near[b] and site(v) not in (site(a), site(b)))
    rng = np.random.default_rng(3)
    faults = {k: inject_fault(env.sim, "tx_power_drop", c, rng) for k, c in (("a", a), ("b", b))}
    env.advance(24)
    cell = dict(a=a, b=b)[guilty]

    def on_write(rec):                       # 回滚就消失，重新下发就再出现
        if rec["operator"] == "adn-agent" and rec["cell_id"] == cell:
            if rec["reason"].startswith("rollback "):
                env.sim.phys[w.victim].pop("dl_extra_db", None)
            else:
                env.sim.phys[w.victim]["dl_extra_db"] = 6.5
    env.on_write = on_write
    w.loop = ClosedLoop(env, Recording(), TemplatePlanner(), SafetyGate(), flow=FlowPolicy())
    for i in range(cycles):
        if i:
            env.advance(24)
        w.loop.run_cycle()
        w.watch.poll()
    by_cell = {c.diagnosis.root_cause_cell: c for c in w.loop.cases}
    w.guilty, w.innocent = by_cell[cell], by_cell[b if cell == a else a]
    w.fixed = {k: fault_resolved(env.sim, f["fault_id"]) for k, f in faults.items()}
    return w


@pytest.mark.parametrize("guilty", ["a", "b"])
def test_cases_that_acted_together_are_tried_one_at_a_time(guilty):
    w = two_fixes(guilty)
    assert w.guilty.trial["result"] == "confirmed" and w.guilty.outcome == "rolled_back"
    assert w.innocent.outcome == "auto_resolved" and w.fixed == {guilty: False, "ab".replace(guilty, ""): True}
    assert "dl_extra_db" not in w.env.sim.phys[w.victim]
    first, second = sorted((w.guilty, w.innocent), key=lambda c: c.case_id)
    assert "verify_waiting" in events(second) and "verify_waiting" not in events(first)       # 先试一个，另一个等着
    if first is w.guilty:
        # 第一个坐实了：第二个的动作不用试，直接保留
        assert second.trial is None and [b["how"] for b in second.attribution["basis"]] == ["trial"]
    else:
        # 第一个没有作用，重新下发；第二个再试。它俩在同一时刻动作，但第一个已经排除了，不算分不清
        assert first.trial["result"] == "exonerated" and first.trial["reapplied"] is True
        assert pd.Timestamp(second.trial["started_utc"]) == first.acted_at


# ---------------------------------------------------------------- 没有条件重新下发时留给人工
@pytest.mark.parametrize("why", ["breaker", "moved"])
def test_the_fix_is_not_put_back_when_the_gate_or_the_network_says_no(why):
    w = fix_then(FlowPolicy(), "vswr", claim=lambda inc: ("unknown", "", 0.0), cycles=0)
    case = w.case
    assert events(case)[-2:] == ["trial_started", "escalated"] and case.trial["result"] is None
    if why == "breaker":
        for _ in range(3):
            w.loop.gate.record_rollback(w.env)                              # 一天之内回滚太多次，安全门熔断
    else:
        w.env.sim.apply_cm_change(w.cell, "tx_power_dbm", 44.0, "noc_engineer", "人工调整")
    w.env.advance(24)
    w.loop.run_cycle()
    assert case.trial["result"] == "exonerated" and case.trial["reapplied"] is False and events(case)[-1] == "reapply_blocked"
    assert case.state == "ticketed" and case.outcome == "rolled_back"
    assert ("安全门没有放行" if why == "breaker" else "又被改过") in case.events[-1]["detail"]
    ticket = next(x for x in w.env.tickets if x["ticket_id"] in case.tickets)
    assert ticket["status"] == "open" and "建议人工恢复原来的修复" in ticket["notes"][-1]
    assert w.power() == (w.fault["info"]["new"] if why == "breaker" else 44.0)
    assert w.card()["summary"]["reapply_blocked"] == 1


# ---------------------------------------------------------------- 考题生成器的新题型
def small_net():
    env = NetworkEnv.live(n_sites=40, history_days=1, n_faults=0, seed=21, horizon_days=3, persistent=True)
    return env, max(env.sim.topo.layer("LTE"), key=lambda c: c.density).cell_id


def test_putting_a_change_back_brings_the_same_side_effect_back_without_a_new_draw():
    env, cell = small_net()
    stress = ActionStress(env, side_effect=1.0, seed=1)
    old = env.config(cell)["params"]["e_tilt_deg"]
    rec = env.apply_cm_change(cell, "e_tilt_deg", old + 1)
    ev = stress.events[0]
    phys = env.sim.phys[ev["victim"]]
    env.advance(24)
    env.rollback(rec["change_id"])
    assert "dl_extra_db" not in phys and ev["undone"]
    env.advance(24)
    env.apply_cm_change(cell, "e_tilt_deg", old + 1, reason=f"reapply {rec['change_id']} C001 overshoot")
    assert len(stress.events) == 1 and phys["dl_extra_db"] == ev["db"] and not ev["undone"]
    env.advance(8)
    row = stress.scorecard(SimpleNamespace(cases=[]))["events"][0]
    assert row["exposure_h"] == 8.0 and row["reapplied_utc"] and not row["rolled_back"]         # 两段加起来：6 + 2 小时


def test_masked_side_effect_comes_with_a_real_fault_next_to_the_victim():
    env, cell = small_net()
    stress = ActionStress(env, masked=1.0, seed=1)
    env.apply_cm_change(cell, "e_tilt_deg", env.config(cell)["params"]["e_tilt_deg"] + 1)
    ev = stress.events[0]
    assert ev["kind"] == "side_effect" and env.sim.phys[ev["victim"]]["dl_extra_db"] == ev["db"]
    env.advance(20)
    f = env.sim.faults[ev["mask"]["fault_id"]]
    assert f["type"] in MASK_TYPES and f["cell_id"] == ev["mask"]["cell_id"] != ev["victim"]
    assert f["cell_id"] in [r["cell_id"] for r in env.nearby_cells(ev["victim"], 6)]
    s = stress.scorecard(SimpleNamespace(cases=[]))
    assert (s["summary"]["side_effects"], s["summary"]["side_effects_masked"], s["summary"]["side_effects_masked_kept"]) == (1, 1, 1)
    assert s["events"][0]["mask"]["fault_type"] == f["type"] and s["summary"]["chained"] == 0


def test_delayed_side_effect_never_appears_when_the_change_is_gone_before_it_starts():
    def run(rollback_after):
        env, cell = small_net()
        stress = ActionStress(env, side_effect=1.0, side_delay_hours=4.0, seed=1)
        rec = env.apply_cm_change(cell, "e_tilt_deg", env.config(cell)["params"]["e_tilt_deg"] + 1)
        ev = stress.events[0]
        assert ev["delay_steps"] >= 2 and "dl_extra_db" not in env.sim.phys[ev["victim"]]
        env.advance(rollback_after(ev))
        seen = "dl_extra_db" in env.sim.phys[ev["victim"]]
        env.rollback(rec["change_id"])
        env.advance(24)
        return seen, "dl_extra_db" in env.sim.phys[ev["victim"]], stress.scorecard(SimpleNamespace(cases=[]))["events"][0]

    seen, after, row = run(lambda ev: ev["delay_steps"] + 4)
    assert seen and not after and row["exposure_h"] == 1.0 and row["delay_h"] >= 0.5
    seen, after, row = run(lambda ev: ev["delay_steps"] - 1)
    assert not seen and not after and row["exposure_h"] == 0.0


# ---------------------------------------------------------------- 命令行、汇总、提示词、回放、评测脚本
def test_presets_and_compat_switches():
    s7, s6 = FlowPolicy.step7().to_dict(), FlowPolicy.step6().to_dict()
    assert {k for k in s7 if s7[k] != s6[k]} == {"onset_check", "probation_by_cell", "trial_rollback"}
    assert all(s7[k] and not s6[k] for k in ("onset_check", "probation_by_cell", "trial_rollback"))
    ns = argparse.Namespace(compat="step7", autonomy="auto", min_confidence=0.7, standing_alarm_days=None, diagnoser="rules",
                            planner="template", mode="guided")
    assert agent_cli._components(ns)[3] == FlowPolicy.step7()       # 缺省行为是哪一步，见 test_step8


def test_summary_groups_old_runs_without_an_arm_as_step6(alibi):
    card = dict(alibi.card(), stress=alibi.stress.scorecard(alibi.loop))
    base = dict(seed=1, hours=24, sites=60, faults=1, history_days=2, stress=dict(chained=0.4, side_effect=0.3))
    old = [dict(meta=dict(base, compat="step5"), card=card), dict(meta=dict(base, compat=None), card=card)]
    new = [dict(meta=dict(base, compat=None, arm="step7"), card=card)]
    head = lambda runs: next(x for x in loops_summary_md(runs).splitlines() if x.startswith("| 指标"))  # noqa: E731
    assert "第 5 步的流程" in head(old) and "第 6 步的流程" in head(old) and "第 7 步" not in head(old)
    assert "第 6 步的流程" in head(old + new) and "第 7 步" in head(old + new)
    md = loops_summary_md(old + new)
    assert "因为周边异常而回滚、当作试验的" in md and "结论（坐实或者无关）和真值不一致的" in md
    assert "　　受害小区被判成与动作无关" in md and "验证通过、但周边有轻微异常而跟着看的" in md


def test_summary_tells_why_side_effects_were_left_and_which_rollbacks_undid_correct_fixes():
    def event(fault, **kw):
        return dict(dict(kind="side_effect", fault_under_repair=fault, rolled_back=False, reapplied_utc=None, deferred=False,
                         attributed=False, outcome="auto_resolved", exposure_h=1.0, mask=None), **kw)

    def fault(fid, relapses, by):
        return dict(fault_id=fid, relapses=relapses, resolved_by=by, expected_handler="auto", mttr_h=5.0, no_service_impact=False)

    events = [event("F1", rolled_back=True, outcome="rolled_back"), event("F2", attributed=True), event("F3"),
              event("F4", outcome="partial"), event("F5", outcome=""), event("F6", outcome=None)]
    faults = [fault("F1", 1, "human"),       # 有副作用，回滚是对的
              fault("F2", 0, "auto"),
              fault("F7", 1, "auto"),        # 正确的修复被误撤，后来又重新下发
              fault("F8", 1, "human")]       # 正确的修复被误撤，由人修好
    summary = dict(llm_usage=dict(llm_calls=0, prompt_tokens=0, cached_tokens=0, completion_tokens=0))
    t = _loops_tally([dict(summary=summary, faults=faults, stress=dict(events=events, summary={}))])
    assert (t["side"], t["side_kept"]) == (6, 5)
    assert [t[f"side_kept_{k}"] for k in ("misjudged", "passed", "partial", "open")] == [1, 1, 1, 2]
    assert (t["relapsed"], t["relapsed_for_side_effect"], t["relapsed_unjust"], t["relapsed_unjust_restored"]) == (3, 1, 2, 1)


def test_a_confounded_trial_is_not_scored_as_right_or_wrong():
    """有没有副作用的真值只有考题说得清；分不清、没有结论的试验不算对也不算错。"""
    env, cell = small_net()
    stress = ActionStress(env, side_effect=1.0, seed=1)
    rec = env.apply_cm_change(cell, "e_tilt_deg", env.config(cell)["params"]["e_tilt_deg"] + 1)

    def score(result):
        case = SimpleNamespace(case_id="C001", executed=[rec], outcome=None, events=[], attribution=None,
                               trial=dict(source="verify", result=result, change_ids=[rec["change_id"]]))
        s = stress.scorecard(SimpleNamespace(cases=[case]))["summary"]
        return s["trials_right"], s["trials_wrong"]

    assert score("confirmed") == (1, 0) and score("exonerated") == (0, 1)
    assert score("confounded") == score("unclear") == (0, 0)


def test_stress_configuration_is_described_in_words():
    assert stress_text(dict(chained=0.4, side_effect=0.3)) == "40% 的概率在附近再出一个独立故障，30% 的概率带来一个只有回滚才会消失的副作用"
    text = stress_text(dict(chained=0.0, side_effect=0.25, masked=0.25, side_delay_hours=4.0))
    assert "带来这样一个副作用、同时旁边还出一个真实的独立故障" in text and "0~4 小时里才出现" in text and "再出一个独立故障，" not in text
    assert stress_text(dict(masked=0.5)) == "50% 的概率带来一个只有回滚才会消失的副作用、同时旁边还出一个真实的独立故障"


def test_the_model_is_told_when_each_anomaly_started_only_in_step7(unexplained_neighbour):
    w = unexplained_neighbour
    ctx = next(c.verification for c in w.diagnoser.calls if c.verification)
    text = render_verification(dict(verification=ctx))
    assert set(ctx["onsets"]) == {w.near} and "按 15 分钟的粒度核对过这些异常是什么时候开始的" in text
    assert "2 小时才开始变差" in text
    without = {k: v for k, v in ctx.items() if k != "onsets"}
    assert "粒度核对过" not in render_verification(dict(verification=without))          # 第 6 步的提示词一个字没变


def test_replay_shows_the_trial_and_the_fix_going_back(unexplained_neighbour, alibi, tmp_path):
    w = unexplained_neighbour
    data = derive(build_replay(w.env, w.loop, w.card(), w.watch, meta=dict(label="回滚试验")))
    c = data["cases"][0]
    steps = [(x["phase"], x["channel"], x["rolled_back"], x.get("trial")) for x in c["timeline"]]
    assert ("ticketed", "human", True, "running") in steps and ("observing", "auto", False, None) in steps
    assert steps[-1] == ("done", "auto", False, None)
    assert c["trial"]["result"] == "exonerated" and c["trial"]["reapplied"] is True
    side = derive(build_replay(alibi.env, alibi.loop, alibi.card(), alibi.watch, meta=dict(label="副作用")))["cases"][0]
    assert side["timeline"][-1]["trial"] == "confirmed" and side["timeline"][-1]["rolled_back"]
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "replay.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    page = render_replay([run_dir], tmp_path / "demo.html", single_file=True)[0].read_text(encoding="utf-8")
    shown = {e["event"] for x in (*w.loop.cases, *alibi.loop.cases) for e in x.events}
    assert {"trial_started", "trial_exonerated", "trial_confirmed", "reapplied", "ticket_withdrawn"} <= shown
    for ev in shown | {"verify_waiting", "released", "minor_watch", "attribution_checked", "attribution_untested",
                       "trial_confounded", "trial_unclear", "trial_superseded", "reapply_blocked"}:
        assert re.search(rf"\b{ev}: '", page), f"回放页面没有给事件 {ev} 起名字"


def test_benchmark_seeds_were_never_used_before():
    """评测脚本里写定的种子：四种配置互不重复，也没有在以前任何一步用过。"""
    root = Path(__file__).resolve().parents[1]
    text = (root / "scripts" / "step7_bench.sh").read_text(encoding="utf-8")
    seeds = [int(x) for line in re.findall(r'\) echo "([\d ]+)"', text) for x in line.split()]
    assert len(seeds) == len(set(seeds)) == 48
    used = {101, 202, 303, 404, 505, 606, 707, 808, 909, 5, 7, 31, 41, 53, 61, 71, 3, 9, 12, 21}
    old = subprocess.run(["bash", "-c", "cat scripts/step5_bench.sh scripts/step6_bench.sh"], cwd=root, capture_output=True, text=True).stdout
    used |= {int(x) for x in re.findall(r"\b\d{1,3}\b", old)}
    assert not set(seeds) & used
