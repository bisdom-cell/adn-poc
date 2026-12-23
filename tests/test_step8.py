"""第 8 步：下发有没有好处、有没有坏处，各看各的证据。模型用测试替身代替，不联网。

第 7 步之后还剩两类错。一类是症状另有原因时，把改对了的参数当成“无效”撤掉；另一类是立案前就异常的小区被本次下发带得
更差，却看不见。场景和前两步共用一个小网络。每个场景都成对地检查：第 8 步的缺省行为是什么，FlowPolicy.step7() 关掉之后
是不是和原来一样。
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

from adn import agent_cli, merit
from adn.agent.planner import TemplatePlanner
from adn.agent.prompts import render_verification
from adn.env import NetworkEnv
from adn.evaluate import FaultWatch, _loops_tally, loop_report_md, loop_scorecard, loops_summary_md
from adn.faults import HUMAN_OPS, fault_resolved, inject_fault
from adn.fieldops import FieldOps
from adn.flow import FlowPolicy, beyond_signature, is_idle, own_fault_signature
from adn.generate import Variant, build_scenario
from adn.loop import ClosedLoop
from adn.onset import MIN_SHARE, MIN_Z, RELIEF_SHARE, Level, ShiftTest, excess, relief_at, relief_text, relieved
from adn.params import RAT_DEFAULTS
from adn.replay import build_replay, derive, render_replay
from adn.safety import SafetyGate
from adn.stress import ActionStress

from test_step6 import Recording, events, fix_then

QUARTER = pd.Timedelta(minutes=15)
START = pd.Timestamp("2026-12-01", tz="UTC")
N0, HOURS, ACTED = 2 * 96, 18, 12                    # 两天的健康历史，再加 18 个小时，第 12 个小时下发
AT, NOW = START + (N0 + ACTED * 4) * QUARTER, START + (N0 + HOURS * 4) * QUARTER
OWN = [("A-1", "rrc_sr", -1), ("A-1", "cqi", -1), ("A-1", "drop_rate", 1), ("A-1", "users", -1)]   # 调高功率之后该好转的曲线


# ---------------------------------------------------------------- 看得见的好转（纯统计，不经过仿真器）
def curves(cell="A-1", seed=0, traffic=400, **worse):
    """一个小区的 PM。worse 里每个指标一个函数 f(i)，给出下发前后第 i 个统计周期（下发那一刻起的第一个是 0）它比健康时
    差多少，负数表示比健康时还好：rrc、drop、ho 是比例，cqi 是档数，users 是少了几成用户。"""
    rng = np.random.default_rng(seed)
    rows = []
    for k in range(N0 + HOURS * 4):
        g = {name: (worse[name](k - N0 - ACTED * 4) if name in worse and k >= N0 else 0.0) for name in ("rrc", "cqi", "drop", "users", "ho")}
        load = 1 + 0.4 * np.sin(2 * np.pi * (k % 96) / 96)
        n = int(traffic * load)
        rows.append(dict(time_utc=START + k * QUARTER, cell_id=cell, cqi_avg=10 - 0.3 * load - g["cqi"] + rng.normal(0, 0.3),
                         sess_rel=n, sess_succ=n, sess_drop=rng.binomial(n, 0.01 + g["drop"]),
                         rrc_att=n, rrc_succ=rng.binomial(n, 0.99 - g["rrc"]), ho_att=n, ho_succ=rng.binomial(n, 0.97 - g["ho"]),
                         ul_noise_dbm=-115.0, prb_util_pct=40.0, dl_user_thp_mbps=20.0,
                         users_avg=50.0 * load * (1 - g["users"]) * (1 + rng.normal(0, 0.05)), unavail_s=0))
    return pd.DataFrame(rows)


def bad(amount, start=-40, stop=0, left=0.0):
    """从下发之前 10 个小时起差 amount，到 stop 为止；之后还剩 left 这么大的比例。"""
    return lambda i: amount * (start <= i < stop) + amount * left * (i >= stop)


def power_fault(seed, stop=0, left=0.0, traffic=400):
    """功率被误调低的样子：接入、CQI、掉线、用户数一起变差，到第 stop 个周期一起好转。"""
    return curves(seed=seed, traffic=traffic, rrc=bad(0.03, stop=stop, left=left), cqi=bad(1.5, stop=stop, left=left),
                  drop=bad(0.02, stop=stop, left=left), users=bad(0.3, stop=stop, left=left))


def test_relief_counts_only_when_the_trouble_goes_away_at_the_action():
    for seed in range(5):
        t = relief_at(power_fault(seed), OWN, AT, NOW)
        assert relieved(t, {"A-1"}), (seed, t)
        share, se = t.eased()
        assert 0.8 < share < 1.2 and se < 0.1
        # 两个小时之前就已经好了，或者过了一个半小时才好：和这次下发对不上
        assert not relieved(relief_at(power_fault(seed, stop=-8), OWN, AT, NOW), {"A-1"})
        assert not relieved(relief_at(power_fault(seed, stop=6), OWN, AT, NOW), {"A-1"})
        # 只好转了三成：症状主要不是这个参数造成的，不能拿来证明改对了
        assert not relieved(relief_at(power_fault(seed, left=0.7), OWN, AT, NOW), {"A-1"})
    assert not relieved(None) and relief_at(power_fault(0), [], AT, NOW) is None


def test_with_a_record_behind_the_write_a_smaller_relief_is_enough():
    """症状另有原因时，合起来能消掉的本来就到不了一半。日志能说明改的是什么的，数据只要证实方向和时间，消掉三成就算。"""
    for seed in range(5):
        t = relief_at(power_fault(seed, left=0.6, traffic=3000), OWN, AT, NOW)          # 消掉了四成
        assert not relieved(t, {"A-1"}) and relieved(t, {"A-1"}, MIN_SHARE), (seed, t.gain, t.eased())
        assert not relieved(relief_at(power_fault(seed, left=0.85, traffic=3000), OWN, AT, NOW), {"A-1"}, MIN_SHARE)
        assert not relieved(relief_at(power_fault(seed, stop=-8, traffic=3000), OWN, AT, NOW), {"A-1"}, MIN_SHARE)


def test_relief_is_explained_with_the_clearest_curve():
    text = relief_text(relief_at(power_fault(0), OWN, AT, NOW))
    assert re.fullmatch(r"A-1 的.+在下发之前比基线差 .+，下发后 30 分钟以内好转 .+", text), text
    # 挑哪些周边小区值得看，只用下发之前的数据：之后才变差的不会被挑中
    pm = curves(cell="B-1", cqi=bad(2.0))
    late = curves(cell="B-1", cqi=lambda i: 2.0 * (i >= 0))
    assert excess(pm, "B-1", "cqi", -1, AT) > 10 and abs(excess(late, "B-1", "cqi", -1, AT)) < 3
    assert excess(pm[pm["time_utc"] < AT], "B-1", "cqi", -1, AT) == excess(pm, "B-1", "cqi", -1, AT)


def level(before, after, se=1.0):
    """下发之前比基线差 before 个标准误，之后差 after 个。"""
    return Level(before=before * se, before_se=0.7 * se, jump=(after - before) * se, jump_se=se, end=after * se, end_se=0.7 * se,
                 lead_in=before * se)


def shift(**levels):
    return ShiftTest("A-1", AT, gain=5.0, levels={("A-1", k): v for k, v in levels.items()})


def loose(t):
    """只看“下发那一刻朝着好的方向变了多少”的旧判据。"""
    share, se = t.eased()
    return t.gain >= 0 and share >= RELIEF_SHARE and share >= MIN_Z * se


def test_making_a_healthy_cell_better_than_normal_is_not_a_repair():
    """给一个本来没有问题的小区加大功率，它自己的指标也会变好。那是补偿，不是修复，不能拿来证明改对了。"""
    repair = shift(rrc_sr=level(6, 0), drop_rate=level(5, 0.3), users=level(4, -0.5), cqi=level(-1, -1))
    assert loose(repair) and relieved(repair, {"A-1"})
    # 之前几乎没有异常：只有“变得比基线还好”才凑得出这么大的好转比例。开发数据里真实出现过的一次，数值照抄
    seen = shift(rrc_sr=level(2.3, -4.1), cqi=level(-1.5, -3.0), drop_rate=level(2.7, -0.1), users=level(1.5, -0.1))
    assert loose(seen) and not relieved(seen, {"A-1"}) and not relieved(seen)
    # 好转分散在几条曲线上，哪一条都没有明显越过基线：之前的异常不够清楚，照样不认
    spread = shift(rrc_sr=level(1.5, -3), drop_rate=level(1.5, -3))
    assert loose(spread) and not relieved(spread, {"A-1"})
    # 之前的异常是真的，也确实消掉了，但被改的小区自己另有一条曲线明显好过了基线（用户数多出一截）
    beyond = shift(drop_rate=level(6, 0), users=level(0, -6))
    assert loose(beyond) and relieved(beyond) and not relieved(beyond, {"A-1"})
    # 或者自己另有一条曲线在同一刻明显变差
    worse = shift(rrc_sr=level(6, 0), drop_rate=level(0, 6))
    assert loose(worse) and relieved(worse) and not relieved(worse, {"A-1"})
    # 这两条只管被改的小区自己：周边小区少受了干扰、比平时还好，不妨碍
    assert relieved(beyond, {"B-9"}) and relieved(worse, {"B-9"})


def test_a_healthy_cell_pushed_beyond_normal_never_passes_whatever_the_noise():
    fooled = 0
    for seed in range(10):
        pm = curves(seed=seed, cqi=lambda i: -1.0 * (i >= 0), users=lambda i: -0.3 * (i >= 0))    # 下发之后 CQI 高一档，用户多三成
        t = relief_at(pm, OWN, AT, NOW)
        fooled += loose(t)
        assert not relieved(t, {"A-1"}) and not relieved(t), seed
    assert fooled >= 3          # 旧判据在这里并不可靠：之前的水平只要碰巧略低于基线，就被当成“消掉了好几倍”


# ---------------------------------------------------------------- 有据可查的误改，和该看哪几条曲线
def small_net():
    env = NetworkEnv.live(n_sites=60, history_days=2, n_faults=0, seed=21, horizon_days=6, persistent=True)
    cell = max(env.sim.topo.layer("LTE"), key=lambda c: c.density).cell_id
    return env, cell


def test_the_log_proves_a_write_right_only_when_it_undoes_a_recorded_mistake():
    env, cell = small_net()
    sim, typ = env.sim, env.typical_params("LTE")["tx_power_dbm"]
    agent = lambda param, value, why="修复": sim.apply_cm_change(cell, param, value, merit.AGENT, why)  # noqa: E731
    sim.apply_cm_change(cell, "tx_power_dbm", typ - 6, "ops_night", "误操作")
    env.advance(8)
    fix = agent("tx_power_dbm", typ)
    assert merit.back_to_normal(env, fix) == f"和同制式的典型值 {typ:g} 差 6"
    text = merit.logged_mistake(env, fix)
    assert f"{cell} 的 tx_power_dbm 在" in text and f"被改成 {typ - 6}" in text and f"现在改成了 {typ}" in text
    # 那次改动是受保护的账号做的（例如值班工程师处理工单），或者早就超出了追溯的期限：不算误改
    assert merit.logged_mistake(env, fix, protected=("ops_night",)) is None
    assert merit.logged_mistake(env, fix, lookback_hours=1.0) is None
    # 修复被闭环自己回滚过、又重新下发：要纠正的仍然是当初那次误改
    sim.rollback(fix["change_id"], merit.AGENT)
    again = agent("tx_power_dbm", typ, "重新下发")
    assert merit.logged_mistake(env, again) == text.replace(fix["time_utc"], again["time_utc"])
    # 日志丢了：配置确实不正常，但查不到是谁什么时候改错的，光凭这个不算
    kept, sim.cm_log[:] = list(sim.cm_log), [c for c in sim.cm_log if c["operator"] != "ops_night"]
    assert merit.back_to_normal(env, again) and merit.logged_mistake(env, again) is None
    sim.cm_log[:] = kept
    # 日常优化的小幅调整（达不到偏离门槛），改回去不算纠错
    sim.apply_cm_change(cell, "tx_power_dbm", typ - 2, "ops_opt", "常规优化")
    small = agent("tx_power_dbm", typ)
    assert merit.back_to_normal(env, small) is None and merit.logged_mistake(env, small) is None
    # 改到的地方仍然明显偏离典型值：不算改回正常
    sim.apply_cm_change(cell, "tx_power_dbm", typ - 6, "ops_night", "误操作")
    half = agent("tx_power_dbm", typ - 3)
    assert merit.back_to_normal(env, half) is None and merit.logged_mistake(env, half) is None


def test_a_deleted_neighbour_and_a_pci_clash_can_be_proven_the_same_way():
    env, cell = small_net()
    sim = env.sim
    nb = next(n for n in env.config(cell)["neighbors"] if cell in env.config(n)["neighbors"])
    sim.remove_neighbor(cell, nb, "ops_night", "误删")
    env.advance(1)
    add = sim.add_neighbor(cell, nb, merit.AGENT, "修复")
    assert "单向邻区" in merit.back_to_normal(env, add) and "被删掉，现在加了回来" in merit.logged_mistake(env, add)
    extra = next(c.cell_id for c in sim.topo.layer("LTE") if c.cell_id not in env.config(cell)["neighbors"] and c.cell_id != cell
                 and cell not in env.config(c.cell_id)["neighbors"])
    new = sim.add_neighbor(cell, extra, merit.AGENT, "新加")              # 从来没有配过的邻区：不是纠错
    assert merit.back_to_normal(env, new) is None and merit.logged_mistake(env, new) is None
    mine, theirs = env.config(cell)["params"]["pci"], env.config(nb)["params"]["pci"]
    sim.apply_cm_change(cell, "pci", theirs, "ops_night", "误操作")
    env.advance(1)
    fix = sim.apply_cm_change(cell, "pci", mine, merit.AGENT, "修复")
    assert merit.back_to_normal(env, fix) == f"和 {nb} 相同" and "被改成" in merit.logged_mistake(env, fix)


def test_which_curves_should_improve_is_fixed_by_what_was_changed():
    env, cell = small_net()
    near = env.nearby_cells(cell, 6)[0]["cell_id"]
    env.sim.phys[near]["dl_extra_db"] = 8.0             # 一个周边小区在下发之前就受了干扰
    env.advance(6)
    at = env.now
    rec = lambda param, old, new: dict(cell_id=cell, param=param, old=old, new=new)  # noqa: E731
    own = lambda *ks: [(cell, k, s) for k, s in ks]  # noqa: E731
    coverage = own(("rrc_sr", -1), ("cqi", -1), ("drop_rate", 1), ("users", -1))
    series = lambda *recs, **kw: merit.relief_series(env, list(recs), at, **kw)  # noqa: E731
    assert series(rec("tx_power_dbm", 40.0, 46.0)) == coverage == series(rec("e_tilt_deg", 10.0, 6.0))
    # 覆盖收回来：自己的掉线，加上周边在下发之前就明显受干扰的小区
    assert series(rec("e_tilt_deg", 2.0, 6.0)) == [(cell, "drop_rate", 1), (near, "cqi", -1)] == series(rec("tx_power_dbm", 49.0, 46.0))
    # 切换门限：调高是因为之前切得太多，调低是因为之前切得太晚，切换次数该往相反的方向变
    assert series(rec("a3_offset_db", 1.0, 3.0)) == own(("ho_sr", -1), ("drop_rate", 1), ("ho_att_per_sess", 1))
    assert series(rec("a3_offset_db", 8.0, 3.0)) == own(("ho_sr", -1), ("drop_rate", 1), ("ho_att_per_sess", -1))
    assert series(rec("neighbor_add", None, near)) == own(("ho_att_per_sess", -1), ("drop_rate", 1))
    assert series(rec("pci", 7, 8)) == own(("ho_sr", -1), ("drop_rate", 1))
    assert series(rec("mlb_enabled", False, True)) == []                # 负载均衡不在这里判断
    # 同一时刻还有别的处置够得着的小区，好转了也说不清是谁的作用：不看
    assert series(rec("tx_power_dbm", 40.0, 46.0), skip=lambda c: c == cell) == []
    assert series(rec("e_tilt_deg", 2.0, 6.0), skip=lambda c: c == near) == [(cell, "drop_rate", 1)]
    # 两条下发合在一起看，重复的曲线只算一次
    assert series(rec("tx_power_dbm", 40.0, 46.0), rec("e_tilt_deg", 10.0, 6.0)) == coverage


# ---------------------------------------------------------------- 判断规则本身
def test_a_cell_with_no_traffic_but_full_availability_is_its_own_fault():
    kpi = lambda cur, base: dict(current=cur, baseline=base, z=-9.0)  # noqa: E731
    asleep = {"users": kpi(1.2, 40.0), "rrc_sr": kpi(0.5, 0.99), "cqi": kpi(6.0, 10.0)}
    assert is_idle(asleep) and "是它自己睡死了" in own_fault_signature(asleep, idle=True)
    assert own_fault_signature(asleep) is None                         # 第 7 步不认这个症状
    assert beyond_signature(asleep, idle=True) == {}                    # 睡死了什么都解释得了
    # 话务只是少了一半：周边调参数就能做到，不算
    half = {"users": kpi(20.0, 40.0), "cqi": kpi(6.0, 10.0)}
    assert not is_idle(half) and own_fault_signature(half, idle=True) is None
    assert not is_idle({"cqi": kpi(6.0, 10.0)}) and not is_idle({"users": kpi(0.0, 0.0)})


def test_a_forgiven_rollback_no_longer_counts_towards_the_breaker():
    env, _ = small_net()
    gate = SafetyGate()
    gate.record_rollback(env)
    first = env.now
    env.advance(6)
    gate.record_rollback(env)
    assert gate.forgive_rollback(first) and gate.rollbacks == [env.now]
    assert not gate.forgive_rollback(first) and gate.rollbacks == [env.now]     # 只抵掉那一次，没有记录的不动


def test_presets_and_compat_switches():
    new = {"keep_proven_fix", "check_preexisting", "watch_reapplied", "forgive_exonerated", "keep_by_cause", "finer_evidence"}
    s8, s7, s6 = FlowPolicy.step8().to_dict(), FlowPolicy.step7().to_dict(), FlowPolicy.step6().to_dict()
    assert {k for k in s8 if s8[k] != s7[k]} == new and all(s8[k] and not s7[k] for k in new)
    assert {k for k in s7 if s7[k] != s6[k]} == {"onset_check", "probation_by_cell", "trial_rollback"}
    # 第 8 步的开关建立在第 6、7 步之上：下面的关掉了，上面的不起作用
    assert all(FlowPolicy.step8().on8(k) for k in new)
    assert not any(FlowPolicy(trial_rollback=False).on8(k) or FlowPolicy(onset_check=False).on8(k) for k in new)
    ns = argparse.Namespace(compat="step8", autonomy="auto", min_confidence=0.7, standing_alarm_days=None, diagnoser="rules",
                            planner="template", mode="guided")
    assert agent_cli._components(ns)[3] == FlowPolicy.step8()       # 缺省行为是哪一步，见 test_step9
    ns.compat = "step7"
    assert agent_cli._components(ns)[3] == FlowPolicy.step7()


# ---------------------------------------------------------------- 场景：同一个小区上叠了两件事
def two_causes(flow, also="ul_interference", stress=None, cycles=2, lost=False):
    """同一个小区先出了 also 指定的问题，8 小时后功率又被误调低。闭环把功率改回去（正确的修复），但症状不会全好。
    lost=True 时变更日志丢了。验证发生在下发 6 小时之后，一共再跑 cycles 个周期。"""
    env = NetworkEnv.live(n_sites=60, history_days=2, n_faults=0, seed=21, horizon_days=6, persistent=True)
    w = SimpleNamespace(env=env, ops=FieldOps(env))
    w.watch = FaultWatch(env, w.ops)
    w.cell = max(env.sim.topo.layer("LTE"), key=lambda c: c.density).cell_id
    rng = np.random.default_rng(3)
    w.second = inject_fault(env.sim, also, w.cell, rng)
    env.advance(8)
    w.fault = inject_fault(env.sim, "tx_power_drop", w.cell, rng)
    if lost:
        env.sim.cm_log.clear()
    env.advance(24)
    w.stress = ActionStress(env, seed=1, **stress) if stress else None
    w.diagnoser = Recording()
    w.loop = ClosedLoop(env, w.diagnoser, TemplatePlanner(), SafetyGate(), flow=flow)
    w.power = lambda: env.config(w.cell)["params"]["tx_power_dbm"]
    w.card = lambda: loop_scorecard(env, w.loop, w.watch, w.ops)

    def cycle():
        w.loop.run_cycle()
        w.watch.poll()

    w.cycle = cycle
    cycle()
    for _ in range(cycles):
        env.advance(24)
        cycle()
    w.case = w.loop.cases[0]
    return w


@pytest.fixture(scope="module")
def fixed_but_still_bad():
    return two_causes(FlowPolicy())


def test_a_fix_with_a_record_behind_it_is_kept_when_the_symptom_has_another_cause(fixed_but_still_bad):
    """功率确实被人改错过，闭环改了回来；小区同时受着上行干扰，症状没有恢复。修复保留，干扰另案处理。"""
    w = fixed_but_still_bad
    case, att, other = w.case, w.case.attribution, w.loop.cases[1]
    assert events(case) == ["detected", "diagnosed", "planned", "executed", "corrected"]
    assert (case.state, case.outcome, case.own_ok) == ("resolved", "corrected", False) and w.power() == w.fault["info"]["old"]
    assert att["independent"] and att["own_ok"] is False and att["cells"] == [w.cell] and att["proof"]["how"] == "log"
    said = case.events[-1]["detail"]
    assert "本案的症状没有恢复，但这次下发改的是真实的错误" in said and att["proof"]["text"] in said and "被改成 40.0" in said
    assert "下发后 30 分钟以内好转" in att["proof"]["text"]              # 日志说明改的是什么，数据证实确实有好处
    # 刚改过的小区放回检测，同一个周期里就重新立案，这次看到的是剩下的那个问题
    assert other.spawned_from == case.case_id and other.diagnosis.root_cause_type == "ul_interference"
    assert other.opened_at == case.closed_at and "改正了一个真实的参数错误" in other.events[0]["detail"]
    assert fault_resolved(w.env.sim, w.fault["fault_id"]) and not fault_resolved(w.env.sim, w.second["fault_id"])
    card = w.card()
    s = card["summary"]
    assert (s["corrected"], s["corrected_on_real_fault"], s["corrected_by_log"], s["corrected_by_relief"], s["rollbacks"]) == (1, 1, 1, 0, 0)
    fixed = next(r for r in card["faults"] if r["type"] == "tx_power_drop")
    assert (fixed["resolved_by"], fixed["mttr_h"], fixed["relapses"]) == ("auto", 6.0, 0)


def test_step7_rolls_the_same_fix_back_as_having_no_effect():
    w = two_causes(FlowPolicy.step7())
    assert events(w.case)[-3:] == ["verify_no_effect", "rolled_back", "escalated"] and w.case.attribution is None
    assert w.power() == w.fault["info"]["new"] and not fault_resolved(w.env.sim, w.fault["fault_id"])
    row = next(r for r in w.card()["faults"] if r["type"] == "tx_power_drop")
    assert row["resolved_by"] is None and row["relapses"] == 1          # 修好了又被撤掉


def test_relief_at_the_action_proves_the_fix_when_the_log_is_lost():
    """同一个小区上两个参数都错了，日志也丢了。功率改回去的那一刻，接入明显好转：凭这个保留，再接着修另一个。"""
    w = two_causes(FlowPolicy(), also="ho_late", lost=True, cycles=3)
    case, other = w.case, w.loop.cases[1]
    proof = case.attribution["proof"]
    assert case.outcome == "corrected" and proof["how"] == "relief" and w.power() == w.fault["info"]["old"]
    assert re.search(rf"{w.cell} 的 .+在下发之前比基线差 .+，下发后 30 分钟以内好转", proof["text"])
    assert (other.diagnosis.root_cause_type, other.outcome, other.spawned_from) == ("ho_late", "auto_resolved", case.case_id)
    assert all(fault_resolved(w.env.sim, f["fault_id"]) for f in (w.fault, w.second))
    s = w.card()["summary"]
    assert (s["corrected_by_log"], s["corrected_by_relief"], s["rollbacks"]) == (0, 1, 0)
    old = two_causes(FlowPolicy.step7(), also="ho_late", lost=True, cycles=3)
    assert old.case.outcome == "rolled_back" and not any(fault_resolved(old.env.sim, f["fault_id"]) for f in (old.fault, old.second))


@pytest.mark.parametrize("flow", [FlowPolicy(), FlowPolicy.step7()], ids=["step8", "step7"])
def test_without_a_record_or_visible_relief_the_write_is_still_rolled_back(flow):
    """日志丢了，上行干扰又把接入压得看不出好转：没有证据说改对了，照旧回滚。只是偏离典型值不算证据。"""
    w = two_causes(flow, lost=True)
    assert w.case.outcome == "rolled_back" and w.power() == w.fault["info"]["new"]
    assert "corrected" not in events(w.case) and w.card()["summary"]["corrected"] == 0


def test_a_proven_fix_that_hurts_a_neighbour_is_still_rolled_back():
    """改对了是一回事，有没有带坏周边是另一回事：有据可查的修复，带出了副作用，照样撤掉，由回滚试验坐实。"""
    w = two_causes(FlowPolicy(), stress=dict(side_effect=1.0), cycles=2)
    case, victim = w.case, w.stress.events[0]["victim"]
    assert case.attribution["proof"]["how"] == "log" and not case.attribution["independent"] and case.attribution["at_action"] == [victim]
    assert case.outcome == "rolled_back" and case.trial["result"] == "confirmed" and "reapplied" not in events(case)
    assert "后有小区随之变差" in next(e["detail"] for e in case.events if e["event"] == "escalated")
    assert w.stress.scorecard(w.loop)["summary"]["side_effects_rolled_back"] == 1


def test_a_record_alone_proves_nothing_and_relief_alone_must_be_strong(monkeypatch):
    """两种依据怎么组合：有日志时消掉三成就算，没有日志要消掉一半以上；只有日志、数据上看不出好转的不算。"""
    from adn import loop as loop_module
    w = two_causes(FlowPolicy(), cycles=0)
    case, cell = w.loop.cases[0], w.cell
    w.env.advance(24)
    partial = ShiftTest(cell, case.acted_at, gain=5.0, levels={(cell, "cqi"): level(10, 6), (cell, "rrc_sr"): level(10, 6.5)})
    strong = ShiftTest(cell, case.acted_at, gain=5.0, levels={(cell, "cqi"): level(10, 2), (cell, "rrc_sr"): level(10, 6)})
    proof = lambda test: (monkeypatch.setattr(loop_module, "relief_at", lambda *a, **k: test), w.loop._proof(case))[1]  # noqa: E731
    assert proof(None) is None and proof(partial)["how"] == "log" and proof(strong)["how"] == "log"
    w.env.sim.cm_log[:] = [c for c in w.env.sim.cm_log if c["operator"] == merit.AGENT]          # 日志丢了
    assert proof(None) is None and proof(partial) is None and proof(strong)["how"] == "relief"


# ---------------------------------------------------------------- 场景：参数按规划就偏离典型值的小区
@pytest.mark.parametrize("flow", [FlowPolicy(), FlowPolicy.step7()], ids=["step8", "step7"])
def test_restoring_a_planned_value_is_never_taken_for_a_repair(flow):
    """这个小区的功率按规划就比典型值低 6 dB，覆盖按它设计，一直正常。它受了上行干扰，规则诊断把账算在“功率偏低”上，
    闭环把功率“改回”了典型值。日志里没有这次“误改”，指标也不是回到基线：没有证据说改对了，撤掉，改回规划值。"""
    env = NetworkEnv.live(n_sites=60, history_days=2, n_faults=0, seed=21, horizon_days=6, persistent=True)
    cell = max(env.sim.topo.layer("LTE"), key=lambda c: c.density)
    cell.plan["tx_power_dbm"] = cell.params["tx_power_dbm"] = 40.0
    env.advance(8)
    inject_fault(env.sim, "ul_interference", cell.cell_id, np.random.default_rng(3))
    env.advance(24)
    loop = ClosedLoop(env, Recording(), TemplatePlanner(), SafetyGate(), flow=flow)
    loop.run_cycle()
    case = loop.cases[0]
    assert case.diagnosis.root_cause_type == "tx_power_drop" and env.config(cell.cell_id)["params"]["tx_power_dbm"] == 46.0
    env.advance(24)
    assert loop._proof(case) is None
    loop.run_cycle()
    assert case.outcome == "rolled_back" and "corrected" not in events(case)
    assert env.config(cell.cell_id)["params"]["tx_power_dbm"] == 40.0


@pytest.mark.parametrize("flow", [FlowPolicy(), FlowPolicy.step7()], ids=["step8", "step7"])
def test_undoing_a_recorded_change_that_was_meant_is_not_kept_on_the_record_alone(flow):
    """功率是 16 小时前有人按规划调低的，日志里有记录，从日志上看和误改一模一样；小区一直正常，后来受了上行干扰。
    闭环把功率“改回”典型值，症状没有好转。日志分不出有意还是误改，数据上又看不出好处：撤掉，回到规划值。"""
    env = NetworkEnv.live(n_sites=60, history_days=2, n_faults=0, seed=21, horizon_days=6, persistent=True)
    cell = max(env.sim.topo.layer("LTE"), key=lambda c: c.density)
    env.advance(8)
    cell.plan["tx_power_dbm"] = 40.0
    env.sim.apply_cm_change(cell.cell_id, "tx_power_dbm", 40.0, "ops_li", "覆盖优化")
    env.advance(32)
    inject_fault(env.sim, "ul_interference", cell.cell_id, np.random.default_rng(3))
    env.advance(24)
    loop = ClosedLoop(env, Recording(), TemplatePlanner(), SafetyGate(), flow=flow)
    loop.run_cycle()
    case = loop.cases[0]
    by_id = {c["change_id"]: c for c in env.changes()}
    assert case.diagnosis.root_cause_type == "tx_power_drop" and env.config(cell.cell_id)["params"]["tx_power_dbm"] == 46.0
    assert "被改成 40.0" in merit.logged_mistake(env, by_id[case.executed[0]["change_id"]])     # 单看日志，它就是一次“误改”
    env.advance(24)
    assert loop._proof(case) is None
    loop.run_cycle()
    assert case.outcome == "rolled_back" and "corrected" not in events(case)
    assert env.config(cell.cell_id)["params"]["tx_power_dbm"] == 40.0


def test_planned_offsets_are_healthy_cells_next_to_a_fault_and_inert_when_off():
    kw = dict(n_sites=60, days=4, n_faults=10, seed=5, warmup_days=2)
    plain, off, on = (build_scenario(**kw, variant=v) for v in (None, Variant(), Variant(planned_offsets=1.0)))
    assert not Variant().any() and Variant(planned_offsets=0.5).any()
    frames = {name: pd.concat([sc.sim.step() for _ in range(sc.total_steps)], ignore_index=True)
              for name, sc in (("plain", plain), ("off", off), ("on", on))}
    # 不打开这个开关时，仿真和以前逐位一致：规划值等于缺省值，覆盖的算法不变
    assert not any(c.plan for sc in (plain, off) for c in sc.sim.topo.cells.values())
    pd.testing.assert_frame_equal(frames["plain"], frames["off"])
    planned = {c.cell_id: c for c in on.sim.topo.cells.values() if c.plan}
    assert len(planned) == on.placed["planned_offsets"] > 0
    human = [c for c in on.sim.cm_log if c["operator"] != merit.AGENT]
    recorded = set()
    for c in planned.values():
        (param, value), = c.plan.items()
        typical = RAT_DEFAULTS[c.rat][param]
        assert c.params[param] == value
        assert (param == "tx_power_dbm" and 4 <= typical - value <= 6) or (param == "e_tilt_deg" and 3 <= typical - value <= 4)
        log = [x for x in human if x["cell_id"] == c.cell_id and x["param"] == param]
        if log:           # 最近才调过去的：日志里有一条记录，账号和误改用的是同一批
            recorded.add(c.cell_id)
            assert len(log) == 1 and log[0]["new"] == value and log[0]["operator"] in HUMAN_OPS
            assert on.cm_start[c.cell_id]["params"][param] != value
        else:             # 从第一天起就是这样：没有任何记录
            assert on.cm_start[c.cell_id]["params"][param] == value
    assert len(recorded) == on.placed.get("planned_logged", 0) and 0 < len(recorded) < len(planned)
    # 基础故障一个不变；每个按规划偏离的小区都挨着一个不是参数原因的故障，自己不出故障
    assert [(f["type"], f["cell_id"]) for f in on.labels] == [(f["type"], f["cell_id"]) for f in plain.labels]
    tagged = [f for f in on.labels if "planned_offset" in f["tags"]]
    assert len(tagged) == len(planned) and not {f["cell_id"] for f in on.labels} & set(planned)
    assert not any("planned_offset" in f["tags"] for f in plain.labels)
    for f in tagged:
        change = next((x for x in human if x["cell_id"] in recorded and x["cell_id"] in on.sim.topo.geo_neighbors[f["cell_id"]]), None)
        assert change is None or change["time_utc"] < f["start_utc"]       # 调整在故障之前
    # 按规划偏离的小区自己是健康的：覆盖按规划值设计，指标和没有偏离时差不多，调整的那一刻也没有变化
    def kpis(name, cell):
        d = frames[name]
        d = d[d["cell_id"] == cell]
        return np.array([d["rrc_succ"].sum() / d["rrc_att"].sum(), 1 - d["sess_drop"].sum() / d["sess_rel"].sum(), d["cqi_avg"].mean() / 15])
    for cell in planned:
        assert np.abs(kpis("on", cell) - kpis("plain", cell)).max() < 0.03, cell


# ---------------------------------------------------------------- 场景：立案前就异常的小区，从下发那一刻又变差
def already_bad(flow, base=6.0, high=8.0, cycles=4):
    """邻区在立案之前就受着 base dB 的下行干扰（有它自己的案）。功率被误调低的小区修好的那一刻，干扰变成 high dB；
    回滚就回到 base。"""
    env = NetworkEnv.live(n_sites=60, history_days=2, n_faults=0, seed=21, horizon_days=6, persistent=True)
    w = SimpleNamespace(env=env, ops=FieldOps(env))
    w.watch = FaultWatch(env, w.ops)
    w.cell = max(env.sim.topo.layer("LTE"), key=lambda c: c.density).cell_id
    w.near = env.nearby_cells(w.cell, 6)[0]["cell_id"]
    env.sim.phys[w.near]["dl_extra_db"] = base
    env.advance(24)
    w.loop = ClosedLoop(env, Recording(), TemplatePlanner(), SafetyGate(), flow=flow)
    w.loop.run_cycle()                              # 邻区先立了案
    w.fault = inject_fault(env.sim, "tx_power_drop", w.cell, np.random.default_rng(3))

    def on_write(rec):
        if rec["operator"] == merit.AGENT and rec["cell_id"] == w.cell:
            env.sim.phys[w.near]["dl_extra_db"] = base if rec["reason"].startswith("rollback ") else high

    env.on_write = on_write
    for _ in range(cycles):
        env.advance(24)
        w.loop.run_cycle()
        w.watch.poll()
    w.case = next(c for c in w.loop.cases if c.diagnosis.root_cause_type == "tx_power_drop")
    w.power = lambda: env.config(w.cell)["params"]["tx_power_dbm"]
    w.card = lambda: loop_scorecard(env, w.loop, w.watch, w.ops)
    return w


def test_a_cell_that_was_already_bad_is_checked_for_getting_worse_at_the_action():
    w = already_bad(FlowPolicy())
    case, att = w.case, w.case.attribution
    assert any(c == w.near for c, _ in case.pre_existing)               # 立案前就异常，验证时不算“本次新增”
    order = events(case)
    assert order.index("executed") < order.index("not_attributed") < order.index("rolled_back") < order.index("trial_confirmed")
    assert att["hidden"] == [w.near] and att["at_action"] == [w.near] and att["onsets"][w.near]["when"] == "at"
    verified = pd.Timestamp(next(e["time_utc"] for e in case.events if e["event"] == "rolled_back"))
    assert verified == case.acted_at + pd.Timedelta(hours=6)             # 第一次验证就发现了
    assert case.outcome == "rolled_back" and case.trial["result"] == "confirmed" and w.env.sim.phys[w.near]["dl_extra_db"] == 6.0
    assert w.card()["summary"]["hidden_worse"] == 1
    # 第 7 步：验证看不到它，算通过；要等观察期再过一轮才撤
    old = already_bad(FlowPolicy.step7())
    first = next(e for e in old.case.events if e["event"].startswith("verify_"))
    assert first["event"] == "verify_resolved" and "hidden" not in (old.case.attribution or {})
    undone = [e["time_utc"] for e in old.case.events if e["event"] == "rolled_back"]
    assert not undone or pd.Timestamp(undone[0]) > old.case.acted_at + pd.Timedelta(hours=6)


# ---------------------------------------------------------------- 场景：重新下发之后继续跟着看；无辜的回滚不计入熔断
def put_back_after_a_tie(flow):
    """副作用随着回滚消失，但同一时刻别的案也动过那个小区，分不清是谁的作用，于是重新下发。这一次副作用过了 7 个半小时
    才再出现，重新下发之后的那次验证看不到它。"""
    w = fix_then(flow, stress=dict(side_effect=1.0, side_delay_hours=3.0), claim=lambda inc: ("unknown", "", 0.0), cycles=0)
    w.victim, other = w.stress.events[0]["victim"], w.loop.cases[1]
    other.acted_at = w.env.now                                  # 假设另一个案在回滚的同一时刻也动过这个小区
    w.stress.events[0]["delay_steps"] = 30
    for _ in range(4):
        w.env.advance(24)
        w.cycle()
    return w


def test_a_change_put_back_after_a_tie_is_still_watched_after_it_passes():
    w = put_back_after_a_tie(FlowPolicy())
    case, order = w.case, events(w.case)
    assert order.index("trial_confounded") < order.index("reapplied") < order.index("verify_resolved") < order.index("watch_again") \
        < order.index("attribution_refuted") < len(order) - 1 - order[::-1].index("rolled_back")
    assert case.attribution["again"] == [w.victim] and case.attribution["settled"] == "refuted"
    assert "同样的情形第二次出现" in next(e["detail"] for e in case.events if e["event"] == "attribution_refuted")
    assert order.count("rolled_back") == 2 and order.count("trial_started") == 1          # 第二次直接撤掉，不再试
    assert case.outcome == "rolled_back" and case.state == "ticketed" and "dl_extra_db" not in w.env.sim.phys[w.victim]
    s = w.card()["summary"]
    assert (s["watched_again"], s["final_rollbacks"]) == (1, 1)
    # 第 7 步：验证通过就结案了，副作用一直留着
    old = put_back_after_a_tie(FlowPolicy.step7())
    assert old.case.outcome == "auto_resolved" and "watch_again" not in events(old.case)
    assert old.env.sim.phys[old.victim]["dl_extra_db"] > 0


@pytest.mark.parametrize("flow,blocked", [(FlowPolicy(), False), (FlowPolicy.step7(), True)], ids=["step8", "step7"])
def test_a_rollback_shown_to_be_needless_does_not_block_putting_the_fix_back(flow, blocked):
    """回滚试验说明周边的异常与下发无关，要把修复重新下发。这一天里另外还有两次回滚：以前连同这一次正好三次，熔断，
    恰恰拦住了重新下发；现在这一次不算。"""
    w = fix_then(flow, "vswr", claim=lambda inc: ("unknown", "", 0.0), cycles=0)
    case = w.case
    for _ in range(2):
        w.loop.gate.record_rollback(w.env)
    w.env.advance(24)
    w.loop.run_cycle()
    assert case.trial["result"] == "exonerated" and case.trial["reapplied"] is not blocked
    assert case.trial.get("forgiven", False) is not blocked and len(w.loop.gate.rollbacks) == (3 if blocked else 2)
    assert events(case)[-1] == ("reapply_blocked" if blocked else "reapplied")
    assert w.power() == w.fault["info"]["new" if blocked else "old"]
    assert w.card()["summary"]["forgiven"] == (0 if blocked else 1)


def test_a_cell_whose_own_parameter_was_changed_at_the_same_moment_is_not_blamed_on_timing_alone():
    w = fix_then(FlowPolicy(), verify=False)
    case, at = w.case, w.case.acted_at
    assert w.loop._touched(case, w.cell, at) is None                     # 本案自己的下发不算
    assert w.loop._touched(case, w.near, at) is None
    w.env.sim.apply_cm_change(w.near, "e_tilt_deg", 9.0, "ops_opt", "常规优化", when=(at + pd.Timedelta(minutes=20)).to_pydatetime())
    said = w.loop._touched(case, w.near, at)
    assert said.startswith(f"{w.near} 自己的 e_tilt_deg 也被修改") and w.loop._moved_together(case, w.near, at) == said
    assert w.loop._touched(case, w.near, at + pd.Timedelta(hours=2)) is None
    assert FlowPolicy.step7().on8("finer_evidence") is False


# ---------------------------------------------------------------- 报告、汇总、回放页面、提示词
def test_reports_and_replay_name_the_new_outcome(fixed_but_still_bad, tmp_path):
    w = fixed_but_still_bad
    card = w.card()
    text = loop_report_md(card, w.loop)
    assert ("第 8 步的保留规则：症状没有恢复、但能证明改对了而保留的 1 次（日志里有据可查的误改、下发那一刻也看得见好转 1 次，"
            "没有日志、单凭看得见的好转 0 次）") in text
    assert _loops_tally([card])["corrected"] == 1
    meta = dict(seed=1, hours=24, sites=60, faults=2, history_days=2, compat=None)
    md = loops_summary_md([dict(meta=dict(meta, arm="step8"), card=card), dict(meta=dict(meta, arm="step7", compat="step7"), card=card)])
    head = next(x for x in md.splitlines() if x.startswith("| 指标"))
    assert "第 7 步的流程" in head and "第 8 步" in head
    assert "症状没有恢复，但能证明改对了：保留修复，症状另行诊断" in md and "　依据是日志里有据可查的误改，下发那一刻也看得见好转" in md
    data = derive(build_replay(w.env, w.loop, card, w.watch, meta=dict(label="参数已纠正")))
    c = data["cases"][0]
    last = c["timeline"][-1]
    assert (last["phase"], last["channel"], last["rolled_back"], last.get("corrected")) == ("done", "auto", False, True)
    assert c["attribution"]["proof"]["how"] == "log"
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "replay.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    page = render_replay([run_dir], tmp_path / "demo.html", single_file=True)[0].read_text(encoding="utf-8")
    for ev in ("corrected", "watch_again"):
        assert re.search(rf"\b{ev}: '", page), f"回放页面没有给事件 {ev} 起名字"
    assert "参数已纠正" in page and "planned_offset" in page


def test_the_model_is_told_that_the_target_did_not_recover_only_in_step8():
    ctx = dict(case_id="C001", acted_utc="2026-12-03T08:00:00+00:00", cells=["S0001-LTE-1"], changes=[],
               actions=["S0001-LTE-1 设置 tx_power_dbm=46.0"])
    text = lambda **kw: render_verification(dict(verification=dict(ctx, **kw)))  # noqa: E731
    plain = text()
    assert "自己的指标已经恢复，而本事件的小区出现了新的异常，或者一直没有恢复" in plain and text(own_ok=True) == plain
    proven = text(own_ok=False, proof="S0001-LTE-1 的 tx_power_dbm 被改成 40.0，现在改成了 46.0")
    assert "自己的指标没有完全恢复，但程序核对过，那次下发改正的是一个真实的参数错误：S0001-LTE-1 的 tx_power_dbm 被改成 40.0" in proven
    unproven = text(own_ok=False, proof="")
    assert "自己的指标没有完全恢复。本事件的小区出现了新的异常" in unproven and "程序核对过，那次下发" not in unproven


def test_benchmark_seeds_were_never_used_before():
    """评测脚本里写定的种子：各种配置互不重复，也没有在以前任何一步用过。"""
    root = Path(__file__).resolve().parents[1]
    text = (root / "scripts" / "step8_bench.sh").read_text(encoding="utf-8")
    seeds = [int(x) for line in re.findall(r'\) echo "([\d ]+)"', text) for x in line.split()]
    assert len(seeds) == len(set(seeds)) >= 48 and min(seeds) >= 617
    used = {101, 202, 303, 404, 505, 606, 707, 808, 909, 5, 7, 31, 41, 53, 61, 71, 3, 9, 12, 21}
    old = subprocess.run(["bash", "-c", "cat scripts/step5_bench.sh scripts/step6_bench.sh scripts/step7_bench.sh"], cwd=root,
                         capture_output=True, text=True).stdout
    used |= {int(x) for x in re.findall(r"\b\d{1,3}\b", old)}
    assert not set(seeds) & used
