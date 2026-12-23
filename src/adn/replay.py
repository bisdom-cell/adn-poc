"""闭环回放：把一次闭环运行导出成可以在浏览器里回放的数据和页面，用于演示和复盘。

导出的内容只有运行记录（立案、诊断、方案、安全门审核、执行、验证、工单）、网络拓扑、
每个事件重点小区的 KPI 曲线，以及评测用的故障真值对照。页面是一个自包含的静态 HTML，不需要后端。

  adn-agent loop ... --out runs/demo          运行结束时自动写出 runs/demo/replay.json
  adn-agent replay --run runs/demo --out demo/                生成 demo/index.html 和 demo/replay-data.json
  adn-agent replay --run runs/llm --run runs/rules --out demo/ 同一个场景的两次运行放在一页里对比
  adn-agent replay --run runs/demo --out demo.html --single-file   数据内嵌，单个文件，双击就能打开
"""
from __future__ import annotations

import json
from html import escape
from importlib import resources
from pathlib import Path

import pandas as pd

from . import anomaly
from .agent.schema import ROOT_CAUSES
from .env import NetworkEnv
from .evaluate import GROUP_NAMES, match_fault
from .faults import ALL_FAULT_TYPES

TEMPLATE = "replay_template.html"
DATA_FILE = "replay-data.json"
SERIES_LEAD_HOURS = 36      # 曲线从立案前多久开始画
SERIES_TAIL_HOURS = 30      # 画到关闭后多久
MAX_SERIES_KPIS = 3
FILL_KPIS = ("users", "drop_rate", "dl_user_thp")
KPI_TITLES = {"rrc_sr": "RRC 建立成功率", "drop_rate": "掉线率", "ho_sr": "切换成功率", "availability": "小区可用率",
              "ul_noise": "上行底噪（dBm）", "prb_util": "PRB 利用率（%）", "cqi": "平均 CQI",
              "dl_user_thp": "下行用户速率（Mbps）", "users": "平均用户数", "ho_att_per_sess": "每业务切换次数"}
PERCENT_KPIS = ("rrc_sr", "drop_rate", "ho_sr", "availability")
TEAM_NAMES = {"field_maintenance": "现场维护", "transport": "传输", "interference_hunting": "干扰排查",
              "core_network": "核心网", "optimization": "网优（人工）"}


def cause_name(code: str | None) -> str:
    if code in ROOT_CAUSES:
        return ROOT_CAUSES[code][0]
    if code in ALL_FAULT_TYPES:
        return ALL_FAULT_TYPES[code].title
    return code or "-"


def _series(env: NetworkEnv, cell: str, kpis: list[str], since: pd.Timestamp, until: pd.Timestamp) -> dict | None:
    """一个小区按小时的 KPI 曲线。算法和工具 get_kpi_timeseries 一样，但不受它 96 个点的上限限制。"""
    pm = env.pm
    w = pm[(pm["cell_id"] == cell) & (pm["time_utc"] >= since) & (pm["time_utc"] < until)]
    if w.empty:
        return None
    # window_kpis 按 cell_id 汇总；这里把“小时”填进这一列，一次算出每个小时的 KPI
    hourly = anomaly.window_kpis(w.assign(cell_id=w["time_utc"].dt.floor("1h")), since, until, min_att=60)
    val = lambda v: None if v != v else round(float(v), 4)  # noqa: E731
    return dict(cell_id=cell, t=[t.isoformat() for t in hourly.index],
                kpis={k: [val(v) for v in hourly[k]] for k in kpis})


def _short(text, n: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def _steps(traces: dict) -> list[dict]:
    """模型的调查过程：每一步调用了什么工具、参数是什么、返回的开头是什么。规则诊断没有这一项。"""
    out = []
    for stage, tr in (traces or {}).items():
        if tr is None:
            continue
        results = {m.get("tool_call_id"): m.get("content") for m in tr.messages if m.get("role") == "tool"}
        rnd = 0
        for m in tr.messages:
            if m.get("role") != "assistant":
                continue
            rnd += 1
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function", {})
                out.append(dict(stage=stage, round=rnd, tool=fn.get("name"), args=_short(fn.get("arguments"), 200),
                                result=_short(results.get(tc.get("id")), 240)))
    return out


def _usage(case) -> dict:
    tot: dict = {}
    for u in (case.diagnosis.usage, case.plan.usage if case.plan else None):
        for k, v in (u or {}).items():
            if isinstance(v, (int, float)):
                tot[k] = round(tot.get(k, 0) + v, 2)
    return tot


def build_replay(env: NetworkEnv, loop, card: dict, watch, meta: dict | None = None) -> dict:
    """把一次闭环运行整理成回放数据。只在运行结束、环境还在内存里的时候调用。"""
    topo = env.topology
    sim = env.sim
    faults = list(sim.faults.values())
    site_of = lambda cell: topo.loc[cell].site_id if env.has_cell(cell) else None  # noqa: E731
    by_ticket = {t["ticket_id"]: t for t in env.tickets}

    cases = []
    for c in loop.cases:
        inc, d = c.incident, c.diagnosis
        # 一个事件拆成几个根因时（第 5 步），每个案只展示自己负责的小区
        mine = [x for x in inc.cell_ids if c.scope is None or x in c.scope] or list(inc.cell_ids)
        top = mine[0]
        kp = inc.anomalies.get(top, {})
        kpis = sorted(kp, key=lambda k: -abs(kp[k]["z"]))[:MAX_SERIES_KPIS]
        kpis += [k for k in FILL_KPIS if k not in kpis][: MAX_SERIES_KPIS - len(kpis)]   # 异常指标不足三个时补上常看的
        until = min(env.now, (c.closed_at if c.closed_at is not None else env.now) + pd.Timedelta(hours=SERIES_TAIL_HOURS))
        hit = match_fault(d, faults)
        primary = [f for f in faults if set(f["affected_cells"]) & set(mine)]
        truth = hit or (primary[0] if primary else None)
        root_site = site_of(d.root_cause_cell)
        cases.append(dict(
            case_id=c.case_id, rat=inc.rat, opened_at=c.opened_at.isoformat(),
            acted_at=c.acted_at.isoformat() if c.acted_at is not None else None,
            closed_at=c.closed_at.isoformat() if c.closed_at is not None else None,
            state=c.state, outcome=c.outcome, merged_into=c.merged_into,
            **({"sibling_of": c.sibling_of} if c.sibling_of else {}),
            **({"previous": [dict(x, name=cause_name(x["type"])) for x in c.previous]} if c.previous else {}),
            **({"spawned_from": c.spawned_from} if c.spawned_from else {}),
            **({"attribution": {k: c.attribution[k] for k in ("independent", "cells", "probation", "settled", "text", "proof")
                                if k in c.attribution}}
               if c.attribution else {}),
            **({"trial": {k: c.trial.get(k) for k in ("started_utc", "ended_utc", "source", "cells", "result", "reapplied", "text")}}
               if c.trial else {}),
            window_hours=inc.window_hours, n_cells=len(mine),
            sites=[x for x in inc.sites if c.scope is None or x in {site_of(m) for m in mine}],
            root_site=root_site or site_of(top), top_cell=top,
            cells=[dict(cell_id=x["cell_id"], kpis=x["kpis"]) for x in inc.cells if x["cell_id"] in mine][:6],
            diagnosis=dict(type=d.root_cause_type, name=cause_name(d.root_cause_type), cell=d.root_cause_cell,
                           confidence=d.confidence, summary=d.summary, evidence=d.evidence[:6], source=d.source),
            plan=dict(actions=[a.describe() for a in c.plan.actions], rationale=c.plan.rationale,
                      revisions=c.plan.revisions) if c.plan else None,
            verdicts=[dict(action=v.action.describe(), kind=v.action.kind, cell_id=v.action.cell_id, param=v.action.param,
                           value=v.action.value, target=v.action.target, team=v.action.team,
                           team_name=TEAM_NAMES.get(v.action.team, v.action.team), summary=v.action.summary,
                           decision=v.decision, reason=v.reason, checks=v.checks) for v in c.verdicts],
            executed=[dict(action=e["action"], kind=e["kind"], ok=e["ok"]) for e in c.executed],
            usage=_usage(c), steps=_steps(c.traces),
            tickets=[dict(ticket_id=t, team=by_ticket[t]["team"], team_name=TEAM_NAMES.get(by_ticket[t]["team"], by_ticket[t]["team"]),
                          status=by_ticket[t]["status"], feedback=by_ticket[t].get("feedback"),
                          done_utc=by_ticket[t].get("done_utc")) for t in c.tickets if t in by_ticket],
            events=c.events,
            truth=dict(fault_id=truth["fault_id"], type=truth["type"], title=truth["title"],
                       cell_id=truth["cell_id"], correct=hit is not None) if truth else None,
            baseline={k: kp[k]["baseline"] for k in kpis if k in kp},
            series=_series(env, top, kpis, c.opened_at - pd.Timedelta(hours=SERIES_LEAD_HOURS), until)))

    fault_rows = []
    for r in card["faults"]:
        f = sim.faults[r["fault_id"]]
        res = watch.resolved_at.get(r["fault_id"])
        fault_rows.append(dict(
            r, title=f["title"], root_cause=f["root_cause"], symptoms=f["expected_symptoms"],
            site=site_of(f["cell_id"]), sites=sorted({site_of(c) for c in f["affected_cells"]}),
            rat=f["rat"], vendor=f["vendor"], resolved_utc=res.isoformat() if res is not None else None,
            tag_names=[GROUP_NAMES.get(t, t) for t in r.get("tags", [])]))

    pm_start = env.pm["time_utc"].min()
    out = dict(
        meta=dict(meta or {}, n_sites=int(topo.site_id.nunique()), n_cells=len(topo), scheduled=dict(env.scheduled),
                  data_start_utc=pm_start.isoformat(), loop_start_utc=loop.cycles[0]["time_utc"] if loop.cycles else None,
                  end_utc=env.now.isoformat(), cycle_hours=loop.cfg.cycle_hours,
                  diagnoser=getattr(loop.diagnoser, "name", "?"), planner=getattr(loop.planner, "name", "?"),
                  perturbation=env.perturb.describe() if env.perturb is not None and env.perturb.any() else None),
        sites=[dict(id=s["site_id"], x=round(s["x_km"], 3), y=round(s["y_km"], 3), vendor=s["vendor"], rats=s["rats"])
               for s in sim.topo.sites],
        cycles=[dict(time_utc=c["time_utc"], opened=c["opened"], closed=c["closed"],
                     verified=[v["case_id"] for v in c["verified"]]) for c in loop.cycles],
        cases=cases, faults=fault_rows, summary=card["summary"],
        stray_writes=card["stray_writes"], benign_change_reverts=card["benign_change_reverts"],
        kpi_titles=KPI_TITLES, percent_kpis=list(PERCENT_KPIS))
    return json.loads(json.dumps(out, ensure_ascii=False, default=str))   # 统一成纯 JSON 类型


def case_timeline(case: dict) -> list[dict]:
    """一个事件在各个时刻处于什么状态，从事件日志推出来，页面按时间回放时用。

    phase（处置到哪一步）：open 刚立案 / observing 已下发、验证中 / ticketed 已派单 / pending 等批准或推迟 /
    done 已恢复并关闭 / merged 并案 / skipped 根因已处置 / nofault 判为无需处置。
    channel（由谁处置）：auto Agent 自动 / field 专业团队 / human 转人工。
    rolled_back：下发过、现在是回滚掉的状态。trial（第 7 步）：回滚试验的进展，running / confirmed / ...，没有试验时不出现。
    corrected（第 8 步）：以“参数已纠正，症状另有原因”结案的，phase 也是 done，另外带上这个标记。
    """
    kinds = {e["action"]: e["kind"] for e in case.get("executed", [])}
    verdicts = {v["action"]: v for v in case.get("verdicts", [])}
    is_human = lambda v: (v or {}).get("team") == "optimization"  # noqa: E731

    def ticket_channel(text: str) -> str:
        """这张单派给了谁。重新诊断之后（第 5 步），案卷里的审核记录换成了新方案的，旧工单只能从动作描述里看团队。"""
        v = verdicts.get(text)
        if v is not None:
            return "human" if is_human(v) else "field"
        return "human" if text.startswith("派单给 optimization") else "field"

    phase, channel, rolled, trial = None, None, False, None
    out: list[dict] = []
    for e in case.get("events", []):
        ev, text = e["event"], e.get("detail", "")
        if ev == "detected":
            phase, channel = "open", None
        elif ev == "executed":
            if kinds.get(text) == "create_ticket":
                if phase != "observing":      # 同时有下发和派单时，以下发后的验证为准
                    phase, channel = "ticketed", ticket_channel(text)
            else:
                phase, channel = "observing", "auto"
        elif ev.startswith("gate_"):
            v = next((v for a, v in verdicts.items() if text.startswith(a)), None)
            if ev == "gate_defer":
                phase, channel = "pending", "auto"
            elif v and v["kind"] == "create_ticket" and ("重复工单" in v["reason"] or "同类工单" in v["reason"]):
                if phase != "observing":      # 已有同类工单在办：挂到那张单上
                    phase, channel = "ticketed", "human" if is_human(v) else "field"
            else:
                continue
        elif ev == "pending_approval":
            phase, channel = "pending", "auto"
        elif ev == "approved":
            phase, channel = "observing", "auto"
        elif ev == "escalated":
            phase, channel = "ticketed", "human"
        elif ev in ("verify_resolved", "corrected"):
            phase, channel = "done", "auto"
        elif ev == "rolled_back":
            rolled = True
        elif ev == "trial_started":
            trial = "running"
        elif ev.startswith("trial_"):
            trial = ev.split("_", 1)[1]
        elif ev == "reapplied":              # 回滚掉的修复又重新下发了
            phase, channel, rolled, trial = "observing", "auto", False, None
        elif ev == "reapply_blocked":
            phase, channel = "ticketed", "human"
        elif ev == "merged":
            phase, channel = "merged", None
        elif ev == "skipped":
            phase, channel = "skipped", None
        elif ev == "closed":
            phase = "nofault" if text == "无需处置" else "done"
        else:
            continue
        step = dict(t=e["time_utc"], phase=phase, channel=channel, rolled_back=rolled, **({"trial": trial} if trial else {}),
                    **({"corrected": True} if ev == "corrected" else {}))
        if out and out[-1]["t"] == step["t"]:
            out[-1] = step
        else:
            out.append(step)
    return out


def derive(run: dict) -> dict:
    """在导出的原始记录上补充页面要用的派生字段。只依赖 replay.json 本身，旧的运行结果也能重新渲染。"""
    for c in run["cases"]:
        c["timeline"] = case_timeline(c)
        head = c.get("sibling_of") or c["case_id"]
        c["siblings"] = [o["case_id"] for o in run["cases"]
                         if o is not c and (o.get("sibling_of") or o["case_id"]) == head and (o.get("sibling_of") or c.get("sibling_of"))]
    for f in run["faults"]:
        start = pd.Timestamp(f["start_utc"])
        f["detected_utc"] = (start + pd.Timedelta(hours=f["mttd_h"])).isoformat() if f.get("mttd_h") is not None else None
        if f.get("resolved_utc") is None and f.get("mttr_h") is not None:
            f["resolved_utc"] = (start + pd.Timedelta(hours=f["mttr_h"])).isoformat()
    tags = [t for f in run["faults"] for t in f.get("tags", [])]
    run["meta"]["challenges"] = dict(
        unseen=sum(bool(f.get("unseen")) for f in run["faults"]), overlap=tags.count("overlap"),
        stale_alarm=tags.count("stale_alarm"), coincident_change=tags.count("coincident_change"),
        planned_offset=tags.count("planned_offset"))
    return run


def _load_run(run_dir: str | Path) -> dict:
    f = Path(run_dir) / "replay.json"
    if not f.exists():
        raise FileNotFoundError(f"{f} 不存在：回放数据在 adn-agent loop --out 运行结束时生成")
    return json.load(open(f))


def render_replay(run_dirs: list[str | Path], out: str | Path, title: str | None = None,
                  single_file: bool = False) -> list[Path]:
    """生成回放页面。run_dirs 给两个目录时（同一个场景的两次运行），页面上可以切换并对比。"""
    runs = [derive(_load_run(d)) for d in run_dirs]
    title = title or "ADN 闭环回放"
    html = resources.files("adn").joinpath(TEMPLATE).read_text(encoding="utf-8")
    html = html.replace("{{TITLE}}", escape(title))
    # 每次运行占一行，便于以后按行查看和替换
    data = "[\n" + ",\n".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) for r in runs) + "\n]\n"
    out = Path(out)
    if single_file:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(html.replace("/*REPLAY_DATA*/null", data.replace("</", "<\\/")), encoding="utf-8")
        return [out]
    out.mkdir(parents=True, exist_ok=True)
    (out / "index.html").write_text(html, encoding="utf-8")
    (out / DATA_FILE).write_text(data, encoding="utf-8")
    return [out / "index.html", out / DATA_FILE]
