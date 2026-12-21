"""第 4 步：闭环回放的数据导出和页面生成。"""
import json
from importlib import resources

import pandas as pd
import pytest

from adn import tools
from adn.agent.diagnoser import RuleDiagnoser
from adn.agent.planner import TemplatePlanner
from adn.cli import shortfall_text
from adn.env import NetworkEnv
from adn.evaluate import FaultWatch, loop_scorecard
from adn.fieldops import FieldOps
from adn.generate import Variant, build_scenario
from adn.loop import ClosedLoop
from adn.perturb import Perturbation
from adn.replay import DATA_FILE, SERIES_LEAD_HOURS, TEMPLATE, build_replay, case_timeline, derive, render_replay

# 闭环里事件的最终状态 -> 回放时间线上允许的最后一个阶段
PHASES = {"observing": {"observing"}, "ticketed": {"ticketed"}, "pending_approval": {"pending"}, "deferred": {"pending"},
          "resolved": {"done"}, "closed": {"done"}, "no_action": {"skipped", "nofault"}, "merged": {"merged"}}


@pytest.fixture(scope="module")
def replayed(tmp_path_factory):
    env = NetworkEnv.live(n_sites=60, history_days=2, n_faults=6, seed=12, horizon_days=4, persistent=True,
                          variant=Variant(unseen=2, stale_alarms=0.5))
    env.perturb = Perturbation(alarm_delay_hours=3)
    ops, watch = FieldOps(env), FaultWatch(env)
    loop = ClosedLoop(env, RuleDiagnoser(), TemplatePlanner())
    loop.run(48, on_cycle=lambda lp, s: watch.poll())
    card = loop_scorecard(env, loop, watch, ops)
    data = build_replay(env, loop, card, watch, meta=dict(label="规则", seed=12, hours=48))
    run_dir = tmp_path_factory.mktemp("run")
    (run_dir / "replay.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return env, loop, card, data, run_dir


def test_replay_export_is_plain_json_and_matches_the_run(replayed):
    env, loop, card, data, _ = replayed
    assert json.loads(json.dumps(data)) == data
    assert len(data["cases"]) == len(loop.cases) > 0 and len(data["faults"]) == len(card["faults"]) > 0
    assert len(data["sites"]) == 60 and len(data["cycles"]) == len(loop.cycles) == 9
    m = data["meta"]
    assert m["label"] == "规则" and m["diagnoser"] == "rules" and m["n_cells"] == len(env.cell_ids())
    assert m["scheduled"]["unseen"] == 1 and "告警晚 3 小时" in m["perturbation"]   # 60 个站只排得下 1 个没见过的故障
    assert data["summary"] == card["summary"]
    for c, case in zip(data["cases"], loop.cases):
        assert c["case_id"] == case.case_id and c["diagnosis"]["type"] == case.diagnosis.root_cause_type
        assert [v["decision"] for v in c["verdicts"]] == [v.decision for v in case.verdicts]
        assert all(v["team_name"] for v in c["verdicts"] if v["kind"] == "create_ticket")
        assert c["steps"] == [] and c["usage"].get("llm_calls", 0) == 0     # 规则诊断没有模型调用
    # 故障真值只出现在对照字段里，供页面显示“判对 / 判错”
    assert any(c["truth"] for c in data["cases"])
    assert {f["fault_id"] for f in data["faults"]} == set(env.sim.faults)


def test_series_start_before_the_case_opened_and_match_the_kpi_tool(replayed):
    env, loop, _, data, _ = replayed
    for c, case in zip(data["cases"], loop.cases):
        s = c["series"]
        assert s["cell_id"] == c["top_cell"] and len(s["kpis"]) == 3
        first = max(case.opened_at - pd.Timedelta(hours=SERIES_LEAD_HOURS), env.pm["time_utc"].min())
        assert pd.Timestamp(s["t"][0]) == first                      # 不受工具 96 个点上限的影响
        assert all(len(v) == len(s["t"]) for v in s["kpis"].values())
        assert set(c["baseline"]) <= set(s["kpis"])
    # 和 Agent 用的工具同一个算法：最近 24 小时逐点相同
    c = data["cases"][-1]
    kpis = list(c["series"]["kpis"])
    rows = {r["time_utc"]: r for r in tools.get_kpi_timeseries(env, c["top_cell"], kpis, hours=24)["rows"]}
    hit = 0
    for i, t in enumerate(c["series"]["t"]):
        for k in kpis:
            if t in rows and rows[t].get(k) is not None:
                assert c["series"]["kpis"][k][i] == pytest.approx(rows[t][k], abs=1e-3)
                hit += 1
    assert hit > 20


def test_timeline_ends_in_the_state_the_loop_recorded(replayed):
    _, loop, _, data, _ = replayed
    run = derive(json.loads(json.dumps(data)))
    for c in run["cases"]:
        tl = c["timeline"]
        assert tl and [x["t"] for x in tl] == sorted({x["t"] for x in tl})
        assert tl[-1]["phase"] in PHASES[c["state"]], (c["case_id"], c["state"], tl[-1])
        if c["state"] == "resolved":
            assert tl[-1]["channel"] == "auto"
    assert {"auto", "human"} <= {x["channel"] for c in run["cases"] for x in c["timeline"]}
    f = next(f for f in run["faults"] if f["mttd_h"] is not None)
    assert pd.Timestamp(f["detected_utc"]) - pd.Timestamp(f["start_utc"]) == pd.Timedelta(hours=f["mttd_h"])
    assert run["meta"]["challenges"]["unseen"] == sum(f["unseen"] for f in run["faults"]) <= 1


def test_timeline_reads_who_is_handling_a_case_from_its_events():
    ticket = "派单给 field_maintenance：射频单元故障"
    ev = lambda t, name, detail="": dict(time_utc=f"2026-12-03T{t:02d}:00:00+00:00", event=name, detail=detail)  # noqa: E731
    case = dict(
        executed=[dict(action=ticket, kind="create_ticket", ok=True)],
        verdicts=[dict(action=ticket, kind="create_ticket", team="field_maintenance", decision="approve", reason="全部检查通过")],
        events=[ev(6, "detected"), ev(6, "diagnosed"), ev(6, "planned"), ev(6, "executed", ticket),
                ev(12, "escalated", "工单被退回"), ev(18, "closed", "网络已恢复")])
    assert [(x["phase"], x["channel"]) for x in case_timeline(case)] == [
        ("ticketed", "field"), ("ticketed", "human"), ("done", "human")]
    # 下发后验证无效：回滚并转人工
    write = "S0001-LTE-1 设置 ttt_ms=320"
    case = dict(executed=[dict(action=write, kind="set_param", ok=True)],
                verdicts=[dict(action=write, kind="set_param", team=None, decision="approve", reason="全部检查通过")],
                events=[ev(6, "detected"), ev(6, "executed", write), ev(12, "verify_no_effect"), ev(12, "rolled_back", write),
                        ev(12, "escalated", "自动处置无效")])
    tl = case_timeline(case)
    assert [(x["phase"], x["channel"], x["rolled_back"]) for x in tl] == [("observing", "auto", False), ("ticketed", "human", True)]
    # 已有同类工单：安全门拒绝重复派单，事件挂到那张单上
    dup = dict(executed=[], verdicts=[dict(action=ticket, kind="create_ticket", team="field_maintenance", decision="reject",
                                           reason="没有重复工单：已有未关闭的同类工单 TT00001")],
               events=[ev(6, "detected"), ev(6, "gate_reject", ticket + "：没有重复工单：已有未关闭的同类工单 TT00001")])
    assert [(x["phase"], x["channel"]) for x in case_timeline(dup)] == [("ticketed", "field")]
    assert case_timeline(dict(events=[ev(6, "detected"), ev(6, "closed", "无需处置")]))[-1]["phase"] == "nofault"


def test_render_writes_a_page_with_data_beside_it_or_inside_it(replayed, tmp_path):
    *_, data, run_dir = replayed
    page, blob = render_replay([run_dir, run_dir], tmp_path / "site", title="回放 <A&B>")
    html = page.read_text(encoding="utf-8")
    assert "<title>回放 &lt;A&amp;B&gt;</title>" in html and "/*REPLAY_DATA*/null" in html and "{{TITLE}}" not in html
    assert blob.name == DATA_FILE
    lines = blob.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "[" and lines[-1] == "]" and len(lines) == 4          # 每次运行占一行
    runs = json.loads(blob.read_text(encoding="utf-8"))
    assert len(runs) == 2 and all("timeline" in c for r in runs for c in r["cases"])

    # 单文件：数据内嵌，文本里的 </script> 不能把脚本截断
    evil = json.loads(json.dumps(data))
    evil["cases"][0]["diagnosis"]["summary"] = "</script><script>alert(1)</script>"
    (tmp_path / "evil").mkdir()
    (tmp_path / "evil" / "replay.json").write_text(json.dumps(evil, ensure_ascii=False), encoding="utf-8")
    (one,) = render_replay([tmp_path / "evil"], tmp_path / "one.html", single_file=True)
    html = one.read_text(encoding="utf-8")
    assert "/*REPLAY_DATA*/null" not in html and "<\\/script><script>alert(1)" in html
    assert html.count("</script>") == 2                                       # 只有模板自己的两个脚本块
    inline = html.split("const INLINE=", 1)[1].split(";</script>", 1)[0]
    assert json.loads(inline.replace("<\\/", "</"))[0]["cases"][0]["diagnosis"]["summary"].startswith("</script>")


def test_render_needs_a_finished_loop_run(tmp_path):
    with pytest.raises(FileNotFoundError, match="replay.json"):
        render_replay([tmp_path], tmp_path / "out")


def test_template_is_self_contained():
    html = resources.files("adn").joinpath(TEMPLATE).read_text(encoding="utf-8")
    assert html.startswith("<!DOCTYPE html>") and html.count("{{TITLE}}") == 1 and html.count("/*REPLAY_DATA*/null") == 1
    assert 'name="claude:search"' in html
    for needle in ("http://", "https://", "innerHTML", "alert(", "100vh"):   # 不引用外部资源，不拼接 HTML
        assert needle not in html.replace("http://www.w3.org/2000/svg", ""), needle


def test_shortfall_text_warns_when_the_network_has_no_room_for_unseen_faults():
    v = Variant(unseen=6, overlap=4)
    crowded = build_scenario(150, 7, 16, 41, persistent=True, variant=v).placed
    assert crowded["unseen"] == 0 and crowded["overlap"] == 4
    assert "没见过的故障要求 6 个，只排上 0 个" in shortfall_text(v, crowded)
    roomy = build_scenario(200, 7, 16, 53, persistent=True, variant=v).placed
    assert roomy == dict(base=16, unseen=6, overlap=4, stale_alarms=0, coincident_changes=0)
    assert shortfall_text(v, roomy) is None and shortfall_text(None, {}) is None
