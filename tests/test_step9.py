"""第 9 步：改掉第 8 步的评测在自己身上查出来的三处问题。模型用测试替身代替，不联网。

1. 误改发生不到半小时就被修掉时，那条变更记录被当成“别人同时也在改”，改对了的证据反而被排除。
2. “归因不成立、但剩下的异常都很轻微，先保留、跟着看”这条子规则，评测里 5 次全错。
3. 回滚试验对轻微的异常下不了结论，一个验证通过的修复就一直撤着。

场景和前几步共用一个小网络。每个场景都成对地检查：第 9 步的缺省行为是什么，FlowPolicy.step8() 关掉之后是不是和原来一样。
"""
import argparse
import re
import subprocess
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from adn import agent_cli, merit
from adn import loop as loop_module
from adn.agent.planner import TemplatePlanner
from adn.env import NetworkEnv
from adn.evaluate import FaultWatch, _loops_tally, loop_report_md, loop_scorecard, loops_summary_md
from adn.faults import fault_resolved, inject_fault
from adn.fieldops import FieldOps
from adn.flow import FlowPolicy
from adn.loop import ClosedLoop
from adn.onset import MIN_SHARE, RELIEF_SHARE, Level, ShiftTest, resolvable, rollback_class, rollback_text
from adn.safety import SafetyGate

from test_step6 import Recording, events, fix_then

NEW = {"own_correction", "strict_leftovers", "flat_is_unrelated"}


# ---------------------------------------------------------------- 开关
def test_presets_and_compat_switches():
    s9, s8, s7 = FlowPolicy().to_dict(), FlowPolicy.step8().to_dict(), FlowPolicy.step7().to_dict()
    assert {k for k in s9 if s9[k] != s8[k]} == NEW and all(s9[k] and not s8[k] for k in NEW)
    assert not any(s7[k] for k in NEW)
    # 每个开关改的是前面某一步的一条规则：那条规则关掉了，它也不起作用
    assert all(FlowPolicy().on9(k) for k in NEW) and not any(FlowPolicy.step8().on9(k) or FlowPolicy.step7().on9(k) for k in NEW)
    assert not FlowPolicy(finer_evidence=False).on9("own_correction") and FlowPolicy(finer_evidence=False).on9("strict_leftovers")
    assert not FlowPolicy(keep_by_cause=False).on9("strict_leftovers") and FlowPolicy(keep_by_cause=False).on9("flat_is_unrelated")
    assert not FlowPolicy(trial_rollback=False).on9("flat_is_unrelated")
    ns = argparse.Namespace(compat=None, autonomy="auto", min_confidence=0.7, standing_alarm_days=None, diagnoser="rules",
                            planner="template", mode="guided")
    assert agent_cli._components(ns)[3] == FlowPolicy() and agent_cli.LATEST == "step9"
    ns.compat = "step8"
    assert agent_cli._components(ns)[3] == FlowPolicy.step8()


# ---------------------------------------------------------------- 第 1 处：本次下发要纠正的那次改动，不算别人的干扰
def test_a_write_corrects_an_earlier_change_only_when_it_puts_things_back():
    rec = lambda t, param, old, new, cell="A-1", cid=None: dict(  # noqa: E731
        cell_id=cell, param=param, old=old, new=new, time_utc=f"2026-12-03T0{t}:00:00+00:00", change_id=cid or f"C{t}{param}")
    wrong, fix = rec(1, "tx_power_dbm", 46.0, 40.0), rec(2, "tx_power_dbm", 40.0, 46.0)
    assert merit.corrects(fix, wrong)
    assert not merit.corrects(wrong, fix)                                           # 先后不能反过来
    assert not merit.corrects(fix, fix)                                             # 不是它自己
    assert merit.corrects(rec(2, "tx_power_dbm", 40.0, 45.0), wrong)                # 改回到原来的水平附近也算
    assert not merit.corrects(rec(2, "tx_power_dbm", 40.0, 43.0), wrong)            # 只改回去一半：不是一改一还
    assert not merit.corrects(rec(2, "tx_power_dbm", 42.0, 46.0), wrong)            # 中间还隔着别的改动
    assert not merit.corrects(rec(2, "e_tilt_deg", 40.0, 46.0), wrong)              # 不是同一个参数
    assert not merit.corrects(rec(2, "tx_power_dbm", 40.0, 46.0, cell="B-1"), wrong)
    # 邻区被删掉又加回来；PCI 被改成冲突的值又改开（改成什么不要求和原来一样）
    gone = rec(1, "neighbor_remove", "B-1", None)
    assert merit.corrects(rec(2, "neighbor_add", None, "B-1"), gone) and not merit.corrects(rec(2, "neighbor_add", None, "B-2"), gone)
    assert merit.corrects(rec(2, "pci", 7, 9), rec(1, "pci", 8, 7)) and not merit.corrects(rec(2, "pci", 5, 9), rec(1, "pci", 8, 7))
    # 开关类的参数：取值改回原样才算
    off = rec(1, "mlb_enabled", True, False)
    assert merit.corrects(rec(2, "mlb_enabled", False, True), off) and not merit.corrects(rec(2, "mlb_enabled", False, False), off)


def fixed_within_half_an_hour(flow, quarters=2, cycles=1):
    """小区先受了上行干扰；之后功率被误调低，quarters 个统计周期之后闭环就把它改了回来（正确的修复）。干扰还在，
    症状不会全好。验证发生在下发 6 小时之后，一共再跑 cycles 个周期。"""
    env = NetworkEnv.live(n_sites=60, history_days=2, n_faults=0, seed=21, horizon_days=6, persistent=True)
    w = SimpleNamespace(env=env, ops=FieldOps(env))
    w.watch = FaultWatch(env, w.ops)
    w.cell = max(env.sim.topo.layer("LTE"), key=lambda c: c.density).cell_id
    rng = np.random.default_rng(3)
    w.second = inject_fault(env.sim, "ul_interference", w.cell, rng)
    env.advance(32 - quarters)
    w.fault = inject_fault(env.sim, "tx_power_drop", w.cell, rng)
    env.advance(quarters)
    w.loop = ClosedLoop(env, Recording(), TemplatePlanner(), SafetyGate(), flow=flow)
    w.power = lambda: env.config(w.cell)["params"]["tx_power_dbm"]
    w.card = lambda: loop_scorecard(env, w.loop, w.watch, w.ops)

    def cycle():
        w.loop.run_cycle()
        w.watch.poll()

    cycle()
    w.case = w.loop.cases[0]
    for _ in range(cycles):
        env.advance(24)
        cycle()
    return w


@pytest.mark.parametrize("quarters", [1, 2])
def test_a_mistake_fixed_within_half_an_hour_still_counts_as_evidence(quarters):
    """误改刚发生 15 或 30 分钟就被闭环改了回来。那条记录落在“同一时刻别人也改过”的时间窗里，但它正是本次下发纠正的那一次。"""
    w = fixed_within_half_an_hour(FlowPolicy(), quarters)
    case, att = w.case, w.case.attribution
    wrong = next(c for c in w.env.changes() if c["cell_id"] == w.cell and c["param"] == "tx_power_dbm" and c["operator"] != merit.AGENT)
    assert case.acted_at - pd.Timestamp(wrong["time_utc"]) == pd.Timedelta(minutes=15 * quarters)
    assert events(case) == ["detected", "diagnosed", "planned", "executed", "corrected"]
    assert (case.outcome, case.own_ok, att["proof"]["how"]) == ("corrected", False, "log") and w.power() == w.fault["info"]["old"]
    assert "被改成 40.0" in att["proof"]["text"] and "下发后 30 分钟以内好转" in att["proof"]["text"]
    assert case.spared == {wrong["change_id"]} and case.to_dict()["spared"] == [wrong["change_id"]]
    assert w.loop._touched(case, w.cell, case.acted_at) is None and w.loop._moved_together(case, w.cell, case.acted_at) is None
    assert fault_resolved(w.env.sim, w.fault["fault_id"]) and not fault_resolved(w.env.sim, w.second["fault_id"])
    # 剩下的干扰在同一个周期里另行立案
    other = w.loop.cases[1]
    assert (other.spawned_from, other.diagnosis.root_cause_type) == (case.case_id, "ul_interference")
    s = w.card()["summary"]
    assert (s["own_corrections"], s["own_corrections_kept"], s["corrected_by_log"], s["rollbacks"]) == (1, 1, 1, 0)


def test_step8_threw_that_evidence_away_and_undid_the_fix():
    w = fixed_within_half_an_hour(FlowPolicy.step8())
    case = w.case
    assert events(case)[-2:] == ["rolled_back", "escalated"] and "corrected" not in events(case) and case.attribution is None
    assert w.power() == w.fault["info"]["new"] and not fault_resolved(w.env.sim, w.fault["fault_id"])
    said = w.loop._touched(case, w.cell, case.acted_at)
    assert said.startswith(f"{w.cell} 自己的 tx_power_dbm 也被修改（46.0 改为 40.0）") and case.spared == set()
    s = w.card()["summary"]
    assert (s["own_corrections"], s["own_corrections_kept"], s["rollbacks"]) == (0, 0, 1)


def test_someone_elses_change_at_the_same_moment_still_confuses_the_evidence():
    """只放过本次下发纠正的那一次。同一时刻别的账号改了这个小区的另一个参数，或者改了别的小区，照旧算分不清。"""
    w = fixed_within_half_an_hour(FlowPolicy(), cycles=0)
    case, at = w.case, w.case.acted_at
    assert w.loop._touched(case, w.cell, at) is None and len(case.spared) == 1
    when = (at + pd.Timedelta(minutes=15)).to_pydatetime()
    w.env.sim.apply_cm_change(w.cell, "e_tilt_deg", 9.0, "ops_opt", "常规优化", when=when)
    assert w.loop._touched(case, w.cell, at).startswith(f"{w.cell} 自己的 e_tilt_deg 也被修改")
    w.env.advance(24)
    assert w.loop._proof(case) is None          # 被改小区自己的曲线不看了，证据不够


def test_a_benign_change_reverted_within_half_an_hour_gets_no_credit_from_the_new_rule():
    """放过那条记录只是让被改小区的曲线可以拿来看，证据的要求没有变：数据上看不出好转，照旧不算改对了。
    这里的功率是有人按规划调低的（小区一直正常），闭环半小时后把它“改回”典型值。"""
    env = NetworkEnv.live(n_sites=60, history_days=2, n_faults=0, seed=21, horizon_days=6, persistent=True)
    cell = max(env.sim.topo.layer("LTE"), key=lambda c: c.density)
    inject_fault(env.sim, "ul_interference", cell.cell_id, np.random.default_rng(3))
    env.advance(30)
    cell.plan["tx_power_dbm"] = 40.0
    env.sim.apply_cm_change(cell.cell_id, "tx_power_dbm", 40.0, "ops_li", "覆盖优化")
    env.advance(2)
    loop = ClosedLoop(env, Recording(), TemplatePlanner(), SafetyGate(), flow=FlowPolicy())
    loop.run_cycle()
    case = loop.cases[0]
    assert case.diagnosis.root_cause_type == "tx_power_drop" and env.config(cell.cell_id)["params"]["tx_power_dbm"] == 46.0
    env.advance(24)
    assert loop._proof(case) is None and len(case.spared) == 1          # 记录放过了，但没有看得见的好转
    loop.run_cycle()
    assert case.outcome == "rolled_back" and "corrected" not in events(case)
    assert env.config(cell.cell_id)["params"]["tx_power_dbm"] == 40.0


# ---------------------------------------------------------------- 第 2 处：剩下的异常轻微，不再因此先保留
def mild_leftover(flow):
    """功率修好之后，旁边一个小区受了上行干扰（带着它自己出问题的症状，新增异常分很高）；同时这次下发带来一个副作用，
    4 个多小时之后才出现，验证时看着很轻，另行诊断也说不出原因。"""
    return fix_then(flow, second="ul_interference", stress=dict(side_effect=1.0, side_db=(4.0, 4.0), side_delay_hours=5.0),
                    claim=lambda inc: ("unknown", "", 0.0), cycles=3)


def test_mild_leftovers_no_longer_keep_a_change_whose_attribution_failed():
    w = mild_leftover(FlowPolicy())
    case, att, victim = w.case, w.case.attribution, w.stress.events[0]["victim"]
    order = events(case)
    assert order.index("verify_regressed") < order.index("not_attributed") < order.index("rolled_back") < order.index("trial_confirmed")
    assert not att["independent"] and att["mild_leftovers"] == [victim] and [b["how"] for b in att["basis"]] == ["signature"]
    assert "minor" not in {b["how"] for b in att["basis"]} and "attributed" not in order
    rolled = pd.Timestamp(next(e["time_utc"] for e in case.events if e["event"] == "rolled_back"))
    assert rolled == case.acted_at + pd.Timedelta(hours=6)                # 第一次验证就撤了
    assert (case.trial["source"], case.trial["result"], case.outcome) == ("verify", "confirmed", "rolled_back")
    side = w.stress.scorecard(w.loop)["summary"]
    assert (side["side_effects_rolled_back"], side["side_effects_rolled_back_late"]) == (1, 0)
    card = w.card()
    assert card["summary"]["mild_leftovers"] == 1 and card["attributions"][0]["mild_leftovers"] == [victim]


def test_step8_kept_it_for_another_round_and_the_side_effect_lasted_six_hours_longer():
    new, old = mild_leftover(FlowPolicy()), mild_leftover(FlowPolicy.step8())
    case, att, victim = old.case, old.case.attribution, old.stress.events[0]["victim"]
    order = events(case)
    assert order.index("attributed") < order.index("verify_resolved") < order.index("attribution_refuted") < order.index("trial_confirmed")
    assert att["independent"] and "mild_leftovers" not in att and (victim, "minor") in {(b["cells"][0], b["how"]) for b in att["basis"]}
    assert "只有轻微的异常，先保留变更、跟着看" in next(e["detail"] for e in case.events if e["event"] == "attributed")
    rolled = pd.Timestamp(next(e["time_utc"] for e in case.events if e["event"] == "rolled_back"))
    assert rolled == case.acted_at + pd.Timedelta(hours=12) and case.trial["source"] == "probation"
    exposure = lambda w: w.stress.scorecard(w.loop)["summary"]["side_effect_mean_exposure_h"]  # noqa: E731
    assert exposure(old) - exposure(new) == 6.0
    assert old.card()["summary"]["mild_leftovers"] == 1                     # 两组流程数的是同一种情形，可以直接对比
    # 第 7 步本来就是当场撤的：这条子规则是第 8 步加的
    seven = mild_leftover(FlowPolicy.step7())
    assert exposure(seven) == exposure(new) and seven.case.trial["source"] == "verify"


# ---------------------------------------------------------------- 第 3 处：回滚之后看不到好转
def level(before, after, se, long=1.0):
    """回滚之前比基线差 before，之后差 after；台阶的标准误是 se。"""
    return Level(before=before, before_se=0.7 * se, jump=after - before, jump_se=se, end=after, end_se=0.7 * se * long, lead_in=before)


def trial(gain=-5.0, **levels):
    return ShiftTest("B-1", pd.Timestamp("2026-12-06T12:00", tz="UTC"), gain=gain, levels=levels)


SEEN = trial(gain=-12.7, drop_rate=level(0.027, 0.023, 0.004))       # 开发数据里真实出现过的一次，数值照抄：减轻 15%，标准误 15%


def test_no_visible_relief_after_a_rollback_counts_as_unrelated_only_when_asked():
    share, se = SEEN.eased()
    assert 0.14 < share < 0.16 and 0.14 < se < 0.15
    # 以前：要排除“好了三成以上”（share + 2se <= 0.3）才算没有作用，这里做不到，于是没有结论
    assert share + 2 * se > MIN_SHARE and rollback_class(SEEN) == "unclear"
    # 现在：和零分不开，又排除得了“好了一半以上”
    assert share <= 2 * se and share + 2 * se <= RELIEF_SHARE and rollback_class(SEEN, flat=True) == "flat"
    text = rollback_text(SEEN, "flat")
    assert re.fullmatch(r"掉线率在回滚之前比基线差 2.7 个百分点，回滚之后仍然差 2.3 个百分点，看不到好转（合起来减轻 15%，在误差 ±30% 以内）", text), text
    # 数据足够的时候，两种口径没有区别
    clean = trial(cqi=level(3.0, 2.9, 0.1))
    assert rollback_class(clean) == rollback_class(clean, flat=True) == "unchanged"
    better = trial(gain=200.0, cqi=level(3.0, 0.1, 0.1))
    assert rollback_class(better) == rollback_class(better, flat=True) == "recovered"
    assert rollback_class(None, flat=True) == "unclear"


def test_flat_needs_enough_data_to_rule_out_half_a_recovery_and_no_sign_of_one():
    # 明显好转了一大半，只是达不到“坐实”的门槛（开发数据里两次真的副作用就是这样）：不能算看不到好转
    for seen in (trial(gain=4.7, cqi=level(3.1, 1.23, 0.114)), trial(gain=3.4, drop_rate=level(0.019, 0.001, 0.003))):
        assert rollback_class(seen) == rollback_class(seen, flat=True) == "unclear"
    # 好转了四成、和零也分得开
    assert rollback_class(trial(dl_user_thp=level(0.255, 0.143, 0.031)), flat=True) == "unclear"
    # 数据太少：连“好了一半以上”都排除不了，这样的试验什么都说明不了
    faint = trial(drop_rate=level(0.012, 0.011, 0.004))
    share, se = faint.eased()
    assert share <= 2 * se and share + 2 * se > RELIEF_SHARE and rollback_class(faint, flat=True) == "unclear"
    # 和零分不开，但估计值本身已经到了三成，同样排除不了一半
    assert rollback_class(trial(drop_rate=level(0.027, 0.018, 0.006)), flat=True) == "unclear"
    # 靠近边界的两个：减轻一成、标准误一成九，算；减轻两成、标准误只有 8%，排除得了一半，但和零分得开，不算
    assert rollback_class(trial(drop_rate=level(0.027, 0.0243, 0.0051)), flat=True) == "flat"
    small = trial(drop_rate=level(0.027, 0.0216, 0.00216))
    share, se = small.eased()
    assert MIN_SHARE < share + 2 * se <= RELIEF_SHARE and share > 2 * se and rollback_class(small, flat=True) == "unclear"
    # 回滚那一刻有一个清楚的台阶，方向是好转：不算
    assert rollback_class(trial(gain=30.0, drop_rate=level(0.027, 0.023, 0.004)), flat=True) == "unclear"
    # 回滚之后反而更差：以前就算没有作用，现在也一样
    worse = trial(gain=30.0, drop_rate=level(0.027, 0.035, 0.004))
    assert rollback_class(worse) == rollback_class(worse, flat=True) == "unchanged"
    # 开始试验之前的那道门槛（resolvable）保证的正是两倍误差不超过三成：过了这道门槛的试验，现在两头都下得了结论
    assert resolvable(trial(drop_rate=level(0.027, 0.027, 0.004, long=0.5)))


def needless_rollback(flow, monkeypatch, seen=SEEN):
    """功率修好之后旁边的小区出了它自己的故障，另行诊断说不出原因：回滚一次作为试验。回滚之后那个小区没有好转，
    seen 不为空时把试验看到的数据换成它（一个很轻的异常，减轻的比例和零分不开）。"""
    w = fix_then(flow, "vswr", claim=lambda inc: ("unknown", "", 0.0), cycles=0)
    real = loop_module.shift_at
    if seen is not None:
        monkeypatch.setattr(loop_module, "shift_at", lambda *a, **kw: seen if "expected" in kw else real(*a, **kw))
    w.env.advance(24)
    w.cycle()
    return w


def test_a_trial_that_shows_no_relief_puts_the_fix_back(monkeypatch):
    w = needless_rollback(FlowPolicy(), monkeypatch)
    case, t = w.case, w.case.trial
    assert (t["result"], t["flat"], t["reapplied"], t.get("forgiven")) == ("exonerated", t["cells"], True, True)
    assert t["effects"][t["cells"][0]]["effect"] == "flat"
    said = next(e["detail"] for e in case.events if e["event"] == "trial_exonerated")
    assert "回滚之后看不到周边有好转，那些异常主要不是本次动作造成的" in said and "合起来减轻 15%" in said and "重新下发" in said
    assert events(case)[-3:] == ["trial_exonerated", "executed", "reapplied"] and case.state == "observing"
    assert w.power() == w.fault["info"]["old"]
    w.env.advance(24)
    w.cycle()
    assert case.outcome == "auto_resolved" and fault_resolved(w.env.sim, w.fault["fault_id"])
    card = w.card()
    s = card["summary"]
    assert (s["trials_exonerated"], s["trials_exonerated_flat"], s["reapplied"], s["reapplied_ok"]) == (1, 1, 1, 1)
    assert card["trials"][0]["flat"] == t["cells"]


def test_step8_left_the_same_trial_without_a_conclusion_and_the_fix_undone(monkeypatch):
    w = needless_rollback(FlowPolicy.step8(), monkeypatch)
    case, t = w.case, w.case.trial
    assert (t["result"], t.get("reapplied"), "flat" in t) == ("unclear", None, False)
    assert events(case)[-1] == "trial_unclear" and "留给人工判断" in case.events[-1]["detail"]
    assert case.state == "ticketed" and w.power() == w.fault["info"]["new"] and not fault_resolved(w.env.sim, w.fault["fault_id"])
    s = w.card()["summary"]
    assert (s["trials_unclear"], s["trials_exonerated"], s["trials_exonerated_flat"], s["reapplied"]) == (1, 0, 0, 0)


@pytest.mark.parametrize("flow", [FlowPolicy(), FlowPolicy.step8()], ids=["step9", "step8"])
def test_a_clear_trial_ends_the_same_way_in_both_flows(flow, monkeypatch):
    """数据足够的时候，新口径不起作用：照旧是“回滚对周边没有作用”，重新下发。"""
    w = needless_rollback(flow, monkeypatch, seen=None)
    t = w.case.trial
    assert (t["result"], t["reapplied"], "flat" in t) == ("exonerated", True, False)
    assert "回滚对周边没有作用" in next(e["detail"] for e in w.case.events if e["event"] == "trial_exonerated")
    assert w.card()["summary"]["trials_exonerated_flat"] == 0


def test_a_side_effect_is_still_confirmed_and_never_put_back():
    """真的副作用随着回滚消失：不管哪种口径都是坐实，不会被当成“看不到好转”。"""
    w = fix_then(FlowPolicy(), stress=dict(side_effect=1.0), cycles=2)
    assert (w.case.trial["result"], w.case.outcome) == ("confirmed", "rolled_back") and "reapplied" not in events(w.case)
    assert "flat" not in w.case.trial and w.card()["summary"]["trials_exonerated_flat"] == 0


# ---------------------------------------------------------------- 报告、汇总、评测脚本
def test_reports_and_summaries_count_the_three_changes(monkeypatch):
    w = fixed_within_half_an_hour(FlowPolicy())
    card = w.card()
    text = loop_report_md(card, w.loop)
    assert ("第 9 步改的三处：本次下发纠正的改动离下发不到半小时、核对证据时没有当成别人的干扰 1 次（其中据此保留了修复 1 次）；"
            "归因不成立、但剩下的异常都很轻微 0 次（按原来的规则处理）；回滚之后看不到周边有好转、按与下发无关重新下发 0 次") in text
    old = fixed_within_half_an_hour(FlowPolicy.step8())
    before = loop_report_md(old.card(), old.loop)
    assert "本次下发纠正的改动仍然算作别人的干扰（开关关着）" in before and "先保留、跟着看" in before
    assert "回滚之后看不到好转的仍算没有结论（开关关着）" in before
    seven = fixed_within_half_an_hour(FlowPolicy.step7(), cycles=0)
    assert "第 9 步改的三处" not in loop_report_md(seven.card(), seven.loop)
    flat = needless_rollback(FlowPolicy(), monkeypatch).card()
    tally = _loops_tally([card, flat])
    assert (tally["own_corrections"], tally["own_corrections_kept"], tally["mild_leftovers"], tally["trials_exonerated_flat"]) == (1, 1, 0, 1)
    meta = dict(seed=1, hours=24, sites=60, faults=2, history_days=2, compat=None)
    md = loops_summary_md([dict(meta=dict(meta, arm="step9"), card=flat), dict(meta=dict(meta, arm="step8", compat="step8"), card=flat)])
    head = next(x for x in md.splitlines() if x.startswith("| 指标"))
    assert "第 8 步的流程" in head and "第 9 步" in head and head.index("第 8 步的流程") < head.index("第 9 步")
    assert "| 　　其中只排除得了“好了一半以上”、看不到好转的 | 1 | 1 |" in md
    assert "本次下发纠正的改动离下发不到半小时：核对证据时不再当成别人的干扰" in md
    assert "归因不成立、但剩下说不清来历的异常都很轻微（第 8 步先保留，第 9 步按原来的规则处理）" in md


def test_benchmark_seeds_were_never_used_before():
    """评测脚本里写定的种子：各种配置互不重复，也没有在以前任何一步用过。"""
    root = Path(__file__).resolve().parents[1]
    text = (root / "scripts" / "step9_bench.sh").read_text(encoding="utf-8")
    seeds = [int(x) for line in re.findall(r'\) echo "([\d ]+)"', text) for x in line.split()]
    assert len(seeds) == len(set(seeds)) == 72 and min(seeds) >= 1103
    used = {101, 202, 303, 404, 505, 606, 707, 808, 909, 5, 7, 31, 41, 53, 61, 71, 3, 9, 12, 21}
    old = subprocess.run(["bash", "-c", "cat scripts/step5_bench.sh scripts/step6_bench.sh scripts/step7_bench.sh scripts/step8_bench.sh"],
                         cwd=root, capture_output=True, text=True).stdout
    used |= {int(x) for x in re.findall(r"\b\d{1,4}\b", old)}
    assert not set(seeds) & used
    assert "--compat $arm" in text and "step8 step9" in text
