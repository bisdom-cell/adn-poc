"""第 2 步：数据访问层、异常检测、工具层、知识库、工具调用循环、MCP 服务。"""
import asyncio
import json

import numpy as np
import pandas as pd
import pytest

from adn import anomaly
from adn.env import NetworkEnv
from adn.faults import inject_fault
from adn.knowledge import KnowledgeBase
from adn.llm import run_tool_loop
from adn.tools import TOOLS, call_tool, openai_tools


@pytest.fixture(scope="module")
def live_env():
    """3 天健康历史 + 第 4 天注入一个已知故障。"""
    env = NetworkEnv.live(n_sites=40, history_days=3, n_faults=0, seed=11)
    cell = max(env.sim.topo.layer("LTE"), key=lambda c: c.density).cell_id
    rec = inject_fault(env.sim, "ho_late", cell, np.random.default_rng(0))
    env.advance(96)
    return env, rec


@pytest.fixture(scope="module")
def offline_env(small_dataset):
    return NetworkEnv.from_dataset(small_dataset[0])


def test_offline_config_replays_change_log(small_dataset, offline_env):
    out, _ = small_dataset
    end = json.load(open(out / "canonical/cm_end.json"))
    for cid in offline_env.cell_ids():
        got = offline_env.config(cid)
        for k, v in end[cid]["params"].items():
            assert got["params"][k] == v, (cid, k)
        assert sorted(got["neighbors"]) == sorted(end[cid]["neighbors"])


def test_detection_finds_injected_fault_first(live_env):
    env, rec = live_env
    r = call_tool(env, "detect_degradations", dict(top=5))
    assert r["cells"], r
    assert r["cells"][0]["cell_id"] == rec["cell_id"]
    assert "ho_sr" in r["cells"][0]["kpis"]


def test_no_false_alarms_on_healthy_network():
    env = NetworkEnv.live(n_sites=40, history_days=4, n_faults=0, seed=12)
    an = anomaly.detect(env.pm, env.now, 24)
    assert an.cell_id.nunique() <= 0.03 * len(env.cell_ids())


def test_onset_matches_fault_start(live_env):
    env, rec = live_env
    r = call_tool(env, "estimate_onset", dict(cell_id=rec["cell_id"], kpi="ho_sr"))
    gap = abs(pd.Timestamp(r["onset_utc"]) - pd.Timestamp(rec["start_utc"]))
    assert gap <= pd.Timedelta(hours=3), r


def test_evidence_tools(live_env):
    env, rec = live_env
    cid = rec["cell_id"]
    ch = call_tool(env, "get_cm_changes", dict(cell_id=cid))
    assert any(c["param"] == "a3_offset_db" for c in ch["changes"])
    info = call_tool(env, "get_cell_info", dict(cell_id=cid))
    assert info["params"]["a3_offset_db"] >= 8
    ts = call_tool(env, "get_kpi_timeseries", dict(cell_id=cid, kpis=["ho_sr"], hours=12))
    assert 1 <= len(ts["rows"]) <= 13
    assert "error" in call_tool(env, "get_cell_info", dict(cell_id="nope"))
    assert "error" in call_tool(env, "no_such_tool", {})


def test_write_tools_dry_run_then_closed_loop(live_env):
    env, rec = live_env
    cid = rec["cell_id"]
    fix = rec["remediation"]["changes"][0]
    args = dict(cell_id=cid, param=fix["param"], value=fix["value"], reason="恢复 A3 偏置")
    plan = call_tool(env, "apply_cm_change", args)
    assert plan["dry_run"] and env.config(cid)["params"]["a3_offset_db"] >= 8
    assert "error" in call_tool(env, "apply_cm_change", dict(args, value=99))
    done = call_tool(env, "apply_cm_change", dict(args, dry_run=False))
    assert done["executed"]["change_id"]
    call_tool(env, "advance_time", dict(hours=24))
    r = call_tool(env, "detect_degradations", dict(top=50))
    assert cid not in [c["cell_id"] for c in r["cells"]]
    rb = call_tool(env, "rollback_change", dict(change_id=done["executed"]["change_id"], dry_run=False))
    assert env.config(cid)["params"]["a3_offset_db"] >= 8 and rb["executed"]
    call_tool(env, "apply_cm_change", dict(args, dry_run=False))


def test_offline_is_read_only(offline_env):
    cid = offline_env.cell_ids()[0]
    r = call_tool(offline_env, "apply_cm_change", dict(cell_id=cid, param="cio_db", value=1, reason="x", dry_run=False))
    assert "error" in r


def test_ticket(live_env):
    env, rec = live_env
    r = call_tool(env, "create_ticket", dict(cell_id=rec["cell_id"], team="transport", summary="传输闪断"))
    assert r["ticket"]["ticket_id"] and env.tickets
    assert "error" in call_tool(env, "create_ticket", dict(cell_id=rec["cell_id"], team="nobody", summary="x"))


@pytest.mark.parametrize("query,expect", [
    ("切换次数成倍上升 切换成功率下降", "乒乓切换"),
    ("上行底噪抬升 无告警", "上行外部干扰"),
    ("业务量为零 可用率100% 没有告警", "睡眠小区"),
    ("同站所有小区间歇性不可用", "传输链路闪断"),
])
def test_knowledge_search(query, expect):
    hits = KnowledgeBase.default().search(query, 2)
    assert any(expect in h.title for h in hits)


def test_openai_tool_schema():
    tools = openai_tools()
    assert len(tools) == len(TOOLS)
    for t in tools:
        f = t["function"]
        assert f["description"] and f["parameters"]["type"] == "object"
        assert "env" not in f["parameters"]["properties"]
    assert all(not TOOLS[t["function"]["name"]].writes for t in openai_tools(include_writes=False))
    assert len(json.dumps(tools, ensure_ascii=False)) < 9000  # 工具定义不能吃掉太多上下文


def test_tool_loop_with_scripted_model(live_env):
    """用脚本模型代替真实 LLM，验证循环、工具结果回填、安全门钩子。"""
    env, rec = live_env
    script = [
        [("detect_degradations", {"top": 3})],
        [("get_cm_changes", {"cell_id": rec["cell_id"]}), ("apply_cm_change", {"cell_id": rec["cell_id"], "param": "cio_db", "value": 2, "reason": "x", "dry_run": False})],
        "根因：A3 偏置过大",
    ]
    seen = []

    def chat(messages, tools):
        seen.append(len(messages))
        step = script[len(seen) - 1]
        if isinstance(step, str):
            return dict(message=dict(role="assistant", content=step), usage=dict(prompt_tokens=10, completion_tokens=5))
        calls = [dict(id=f"c{i}", type="function", function=dict(name=n, arguments=json.dumps(a))) for i, (n, a) in enumerate(step)]
        return dict(message=dict(role="assistant", content="", tool_calls=calls), usage=dict(prompt_tokens=10, completion_tokens=5))

    before = env.config(rec["cell_id"])["params"]["cio_db"]
    tr = run_tool_loop(chat, env, "sys", "user", include_writes=True,
                       gate=lambda name, args: "未经批准的写操作" if TOOLS[name].writes else None)
    assert tr.final.startswith("根因") and tr.llm_calls == 3 and tr.prompt_tokens == 30
    assert [s["name"] for s in tr.steps] == ["detect_degradations", "get_cm_changes", "apply_cm_change"]
    assert "安全门拒绝" in tr.steps[2]["result"]["error"]
    assert env.config(rec["cell_id"])["params"]["cio_db"] == before
    assert seen == [2, 4, 7]


def test_mcp_server_exposes_tools(live_env, offline_env):
    pytest.importorskip("mcp")
    from adn.mcp_server import build_server

    async def names(env, **kw):
        return {t.name for t in await build_server(env, **kw).list_tools()}

    live = asyncio.run(names(live_env[0]))
    assert live == set(TOOLS)
    ro = asyncio.run(names(offline_env))
    assert "apply_cm_change" not in ro and "detect_degradations" in ro

    async def call():
        return await build_server(offline_env).call_tool("network_overview", {})
    assert "n_cells" in str(asyncio.run(call()))
