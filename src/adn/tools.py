"""Agent 工具层。

设计原则：
1. 工具返回“已经算好的事实”（数值、对比、排序），LLM 只做推理和决策，不做算术。
2. 返回体积可控（截断、取整），避免把上下文撑爆。
3. 读工具在离线/在线两种模式下都能用；写工具只在在线模式生效，且缺省 dry_run。
4. 同一套工具既能进程内直接调用（OpenAI tools 格式），也能通过 MCP 暴露给任意 Agent 框架。
"""
from __future__ import annotations

import inspect
import typing
from dataclasses import dataclass
from typing import Any, Callable

import numpy as np
import pandas as pd

from . import anomaly
from .env import NetworkEnv, ReadOnlyError
from .knowledge import KnowledgeBase
from .params import PARAM_SPECS, ParamError, validate_param

TICKET_TEAMS = ("field_maintenance", "transport", "interference_hunting", "core_network", "optimization")


@dataclass
class ToolSpec:
    name: str
    fn: Callable
    description: str
    params: dict[str, str]
    writes: bool = False


TOOLS: dict[str, ToolSpec] = {}


def tool(description: str, writes: bool = False, **param_docs):
    def deco(fn):
        TOOLS[fn.__name__] = ToolSpec(fn.__name__, fn, description, param_docs, writes)
        return fn
    return deco


# ---------------------------------------------------------------- 小工具
def _r(v, nd=4):
    if v is None:
        return None
    if isinstance(v, (float, np.floating)):
        return None if np.isnan(v) else round(float(v), nd)
    if isinstance(v, (np.integer,)):
        return int(v)
    return v


def _clean(d: dict) -> dict:
    return {k: _r(v) for k, v in d.items()}


def _check_cell(env: NetworkEnv, cell_id: str):
    if not env.has_cell(cell_id):
        raise ValueError(f"未知小区 {cell_id}，小区 ID 格式如 S0001-LTE-1")


def _since(env, hours):
    return (env.now - pd.Timedelta(hours=hours)).isoformat()


# ---------------------------------------------------------------- 读工具
@tool("网络概况：小区数量（按制式/厂商）、数据时间范围、当前活动告警数、是否可下发配置。每次任务开始先调用。")
def network_overview(env: NetworkEnv) -> dict:
    t = env.topology
    active = [a for a in env.alarms() if not a.get("cleared_utc")]
    return dict(
        n_sites=int(t.site_id.nunique()), n_cells=len(t),
        cells_by_rat=t.rat.value_counts().to_dict(), cells_by_vendor=t.vendor.value_counts().to_dict(),
        data_start_utc=env.pm.time_utc.min().isoformat(), data_end_utc=env.now.isoformat(),
        granularity_min=15, active_alarms=len(active), mode="live" if env.is_live else "offline",
        writable=env.is_live,
        kpis=[dict(name=r.name, title=r.title, bad_direction=r.bad) for r in anomaly.RULES],
    )


@tool("检测 KPI 劣化小区：用最近 window_hours 小时与参考期同时段对比（稳健 z 分数 + 业务门限），按严重度排序。"
      "这是 RCA 的入口。注意：一个根因常常让多个相邻小区同时劣化，最严重的不一定是根因小区。",
      window_hours="对比窗口（小时），默认 24；突发类问题可用 4~6",
      top="返回小区数上限", mode="reference=与最早的健康参考期对比；rolling=与紧邻的前几天对比",
      rat="只看某制式（GSM/UMTS/LTE/NR）", vendor="只看某厂商（ericsson/huawei/nokia）")
def detect_degradations(env: NetworkEnv, window_hours: float = 24, top: int = 20, mode: str = "reference",
                        rat: str | None = None, vendor: str | None = None) -> dict:
    cells = None
    t = env.topology
    if rat or vendor:
        sel = t
        if rat:
            sel = sel[sel.rat == rat]
        if vendor:
            sel = sel[sel.vendor == vendor]
        cells = list(sel.index)
    an = anomaly.detect(env.pm, env.now, window_hours, cells=cells, mode=mode)
    ranked = anomaly.rank_cells(an, t, top=top)
    return dict(window=f"{(env.now - pd.Timedelta(hours=window_hours)).isoformat()} ~ {env.now.isoformat()}",
                mode=mode, n_degraded_cells=int(an.cell_id.nunique()) if len(an) else 0, cells=ranked)


@tool("小区基本信息：厂商、制式、站点、经纬度、方位角、当前配置参数、邻区数量、活动告警。",
      cell_id="小区 ID，如 S0001-LTE-1")
def get_cell_info(env: NetworkEnv, cell_id: str) -> dict:
    _check_cell(env, cell_id)
    t = env.topology.loc[cell_id]
    cfg = env.config(cell_id)
    active = [a["alarm_type"] for a in env.alarms() if a["cell_id"] == cell_id and not a.get("cleared_utc")]
    return dict(cell_id=cell_id, site_id=t.site_id, vendor=t.vendor, rat=t.rat, band=str(t.band),
                sector=int(t.sector), lat=_r(t.lat, 6), lon=_r(t.lon, 6), azimuth=_r(t.azimuth, 1),
                cosite_cells=env.cosite_cells(cell_id), params=cfg["params"],
                n_neighbors=len(cfg["neighbors"]), active_alarms=active)


@tool("小区 KPI 时间序列（按小时或天汇总）。用来看劣化从何时开始、是持续还是间歇。",
      cell_id="小区 ID", kpis="KPI 名称列表，缺省全部；可选 rrc_sr, drop_rate, ho_sr, availability, ul_noise, "
      "prb_util, cqi, dl_user_thp, users, ho_att_per_sess", hours="回看小时数，默认 72",
      granularity="1h 或 1d")
def get_kpi_timeseries(env: NetworkEnv, cell_id: str, kpis: list[str] | None = None, hours: int = 72,
                       granularity: str = "1h") -> dict:
    _check_cell(env, cell_id)
    hours = min(int(hours), 24 * 14)
    pm = env.pm[(env.pm.cell_id == cell_id) & (env.pm.time_utc >= env.now - pd.Timedelta(hours=hours))]
    rows = []
    for ts, g in pm.set_index("time_utc").groupby(pd.Grouper(freq="1D" if granularity == "1d" else "1h")):
        if g.empty:
            continue
        k = anomaly.window_kpis(g.reset_index(), g.index.min(), g.index.max() + pd.Timedelta(minutes=15), min_att=60)
        rec = k.iloc[0].to_dict() if len(k) else {}
        rec = {kk: vv for kk, vv in rec.items() if kk not in anomaly.AUX_COLS and (kpis is None or kk in kpis)}
        rows.append(dict(time_utc=ts.isoformat(), **_clean(rec)))
    if granularity != "1d" and len(rows) > 96:
        rows = rows[-96:]
    return dict(cell_id=cell_id, granularity=granularity, rows=rows)


@tool("多个小区在同一时间窗口内的 KPI 汇总，和参考期对比。适合一次性比较根因小区和它的邻区。",
      cell_ids="小区 ID 列表（最多 30 个）", window_hours="窗口小时数，默认 24")
def get_kpi_summary(env: NetworkEnv, cell_ids: list[str], window_hours: float = 24) -> dict:
    cell_ids = cell_ids[:30]
    for c in cell_ids:
        _check_cell(env, c)
    pm = env.pm[env.pm.cell_id.isin(cell_ids)]
    cur = anomaly.window_kpis(pm, env.now - pd.Timedelta(hours=window_hours), env.now)
    ks = anomaly.baseline_shifts(env.pm.time_utc.min(), env.now, window_hours, 2)
    bases = [anomaly.window_kpis(pm, env.now - pd.Timedelta(hours=window_hours, days=k), env.now - pd.Timedelta(days=k)) for k in ks]
    base = pd.concat(bases).groupby(level=0).median() if bases else pd.DataFrame()
    out = []
    for c in cell_ids:
        cv = cur.loc[c].to_dict() if c in cur.index else {}
        bv = base.loc[c].to_dict() if c in base.index else {}
        out.append(dict(cell_id=c, current=_clean({k: v for k, v in cv.items() if k not in anomaly.AUX_COLS}),
                        baseline=_clean({k: v for k, v in bv.items() if k not in anomaly.AUX_COLS})))
    return dict(window_hours=window_hours, cells=out)


@tool("估计某小区某 KPI 的劣化开始时间（小时粒度）。把它和配置变更、告警时间对齐，是判断因果的关键证据。",
      cell_id="小区 ID", kpi="KPI 名称", lookback_hours="回看小时数，默认 120")
def estimate_onset(env: NetworkEnv, cell_id: str, kpi: str, lookback_hours: int = 120) -> dict:
    _check_cell(env, cell_id)
    if kpi not in anomaly.RULE_BY_NAME:
        raise ValueError(f"未知 KPI {kpi}，可选 {list(anomaly.RULE_BY_NAME)}")
    ref = anomaly.detect(env.pm, env.now, 24, cells=[cell_id], z_threshold=0)
    base = ref[ref.kpi == kpi]["baseline"]
    onset = anomaly.estimate_onset(env.pm, cell_id, kpi, env.now, lookback_hours,
                                   float(base.iloc[0]) if len(base) else None)
    return dict(cell_id=cell_id, kpi=kpi, onset_utc=onset,
                note=None if onset else "回看窗口内没有找到持续性偏离")


@tool("告警查询。可按小区或站点过滤。传输闪断类告警会反复产生和清除，注意看次数而不只看是否活动。",
      cell_id="小区 ID（可选）", site_id="站点 ID，如 S0001（可选）", hours="回看小时数，默认 96",
      active_only="只看未清除告警")
def get_alarms(env: NetworkEnv, cell_id: str | None = None, site_id: str | None = None, hours: int = 96,
               active_only: bool = False) -> dict:
    since = _since(env, hours)
    out = []
    for a in env.alarms():
        if cell_id and a["cell_id"] != cell_id:
            continue
        if site_id and not a["cell_id"].startswith(site_id + "-"):
            continue
        if active_only and a.get("cleared_utc"):
            continue
        if a["raised_utc"] < since and a.get("cleared_utc") and a["cleared_utc"] < since:
            continue
        out.append(dict(cell_id=a["cell_id"], alarm_type=a["alarm_type"], severity=a["severity"],
                        raised_utc=a["raised_utc"], cleared_utc=a.get("cleared_utc")))
    summary: dict[str, dict] = {}
    for a in out:
        s = summary.setdefault(f'{a["cell_id"]}|{a["alarm_type"]}', dict(count=0, first=a["raised_utc"], last=a["raised_utc"], active=False))
        s["count"] += 1
        s["last"] = max(s["last"], a["raised_utc"])
        s["active"] = s["active"] or not a["cleared_utc"]
    return dict(n=len(out), summary=[dict(cell_id=k.split("|")[0], alarm_type=k.split("|")[1], **v) for k, v in summary.items()],
                recent=out[-8:])


@tool("配置变更记录（谁、何时、改了什么、旧值、新值、原因）。注意：华为的操作日志没有旧值和原因；"
      "日常优化也会产生正常变更，变更时间必须和劣化开始时间对得上才能作为根因证据。",
      cell_id="小区 ID（可选）", site_id="站点 ID（可选）", hours="回看小时数，默认 120",
      include_neighbors="同时返回该小区邻区和附近小区的变更（排查越区覆盖、PCI 冲突时有用）")
def get_cm_changes(env: NetworkEnv, cell_id: str | None = None, site_id: str | None = None, hours: int = 120,
                   include_neighbors: bool = False) -> dict:
    since = _since(env, hours)
    cells = None
    if cell_id:
        _check_cell(env, cell_id)
        cells = {cell_id}
        if include_neighbors:
            cells |= set(env.config(cell_id)["neighbors"])
            cells |= {r["cell_id"] for r in env.nearby_cells(cell_id, 12)}
    out = []
    for r in env.changes():
        if r["time_utc"] < since:
            continue
        if cells is not None and r["cell_id"] not in cells:
            continue
        if site_id and not r["cell_id"].startswith(site_id + "-"):
            continue
        out.append({k: _r(r.get(k)) for k in ("change_id", "time_utc", "cell_id", "param", "old", "new", "operator", "reason")
                    if k in r})
    return dict(n=len(out), changes=out[-50:])


@tool("邻区分析：已配置邻区（距离、PCI、是否同站）以及规划库中“附近但未配置”的候选邻区。"
      "排查邻区漏配、PCI 冲突、越区覆盖时使用。",
      cell_id="小区 ID")
def get_neighbor_analysis(env: NetworkEnv, cell_id: str) -> dict:
    _check_cell(env, cell_id)
    cfg = env.config(cell_id)
    me_pci = cfg["params"].get("pci")
    configured = set(cfg["neighbors"])
    near = env.nearby_cells(cell_id, 10)
    def row(cid):
        p = env.config(cid)["params"]
        return dict(cell_id=cid, distance_km=round(env.distance_km(cell_id, cid), 3), pci=p.get("pci"),
                    e_tilt_deg=p.get("e_tilt_deg"), tx_power_dbm=p.get("tx_power_dbm"),
                    vendor=env.topology.loc[cid].vendor)
    cos = env.cosite_cells(cell_id)
    return dict(
        cell_id=cell_id, pci=me_pci, n_configured=len(configured),
        configured=[row(c) for c in cfg["neighbors"]][:20],
        cosite_missing=[c for c in cos if c not in configured],
        nearby_not_configured=[dict(**row(r["cell_id"]), facing=r["facing"]) for r in near
                               if r["cell_id"] not in configured][:10],
        nearby_rank_of_configured={c: i for i, r in enumerate(near) for c in [r["cell_id"]] if c in configured},
    )


@tool("PCI 检查：本小区与已配置邻区、附近小区之间的 PCI 冲突（同 PCI）和混淆（两个邻区同 PCI）。仅 LTE/NR。",
      cell_id="小区 ID")
def check_pci(env: NetworkEnv, cell_id: str) -> dict:
    _check_cell(env, cell_id)
    me = env.config(cell_id)["params"].get("pci")
    if me is None:
        return dict(cell_id=cell_id, applicable=False)
    cands = set(env.config(cell_id)["neighbors"]) | {r["cell_id"] for r in env.nearby_cells(cell_id, 12)}
    pcis = {c: env.config(c)["params"].get("pci") for c in cands}
    conflicts = [c for c, p in pcis.items() if p == me]
    by_pci: dict[int, list] = {}
    for c, p in pcis.items():
        by_pci.setdefault(p, []).append(c)
    confusion = {str(p): cs for p, cs in by_pci.items() if len(cs) > 1}
    used = sorted({p for p in pcis.values() if p is not None})
    return dict(cell_id=cell_id, pci=me, conflicts=conflicts, confusions=confusion, pcis_in_use_nearby=used)


# 参数偏离典型值多少才算“异常”（日常优化的小幅调整不算）
PARAM_DEVIATION = {"e_tilt_deg": 3.0, "tx_power_dbm": 3.0, "a3_offset_db": 2.0, "hysteresis_db": 1.0, "cio_db": 3.0}


def param_deviations(env: NetworkEnv, cell_id: str) -> list[dict]:
    rat = env.topology.loc[cell_id].rat
    typ = env.typical_params(rat)
    cur = env.config(cell_id)["params"]
    out = []
    for p, tol in PARAM_DEVIATION.items():
        if p in cur and p in typ and abs(float(cur[p]) - float(typ[p])) >= tol:
            out.append(dict(param=p, current=cur[p], typical=typ[p]))
    if cur.get("admin_state") == "LOCKED":
        out.append(dict(param="admin_state", current="LOCKED", typical="UNLOCKED"))
    return out


@tool("参数基线核查：把小区当前参数和同制式全网典型值对比，列出明显偏离的参数。"
      "变更日志没有旧值（如华为）或没有变更记录时，用它判断参数是否被误改，以及应该恢复到什么值。",
      cell_id="小区 ID")
def check_param_baseline(env: NetworkEnv, cell_id: str) -> dict:
    _check_cell(env, cell_id)
    rat = env.topology.loc[cell_id].rat
    cur = env.config(cell_id)["params"]
    typ = env.typical_params(rat)
    a3_sum = float(cur.get("a3_offset_db", 0)) + float(cur.get("hysteresis_db", 0))
    return dict(cell_id=cell_id, rat=rat, current={k: v for k, v in cur.items() if k != "pci"}, typical=typ,
                deviations=param_deviations(env, cell_id), a3_offset_plus_hysteresis_db=a3_sum)


@tool("检索专家知识库：故障树、KPI 与计数器定义、参数含义、处置规范、各厂商差异。用自然语言描述症状或问题。",
      query="检索内容，如“切换成功率下降 掉线率上升”", top_k="返回段落数，默认 4")
def search_knowledge(env: NetworkEnv, query: str, top_k: int = 4) -> dict:
    hits = KnowledgeBase.default().search(query, top_k)
    return dict(query=query, hits=[dict(source=h.source, title=h.title, score=round(h.score, 2), text=h.text) for h in hits])


# ---------------------------------------------------------------- 写工具（在线模式）
def _write(fn, dry_run, plan):
    if dry_run:
        return dict(dry_run=True, plan=plan, note="dry_run=True，未下发。确认后以 dry_run=false 再调用。")
    try:
        return dict(dry_run=False, executed=fn())
    except ReadOnlyError as e:
        return dict(error=str(e))


@tool("修改小区参数。先做取值范围校验；dry_run=true 只返回执行计划。参数列表见 params 字段。",
      writes=True, cell_id="小区 ID", param="参数名：" + ", ".join(PARAM_SPECS), value="新值（物理单位）",
      reason="变更原因（写入变更日志）", dry_run="缺省 true")
def apply_cm_change(env: NetworkEnv, cell_id: str, param: str, value: Any, reason: str, dry_run: bool = True) -> dict:
    _check_cell(env, cell_id)
    rat = env.topology.loc[cell_id].rat
    try:
        v = validate_param(rat, param, value)
    except ParamError as e:
        return dict(error=f"参数校验失败：{e}")
    old = env.config(cell_id)["params"].get(param)
    plan = dict(cell_id=cell_id, param=param, old=old, new=v, reason=reason)
    return _write(lambda: env.apply_cm_change(cell_id, param, v, reason=reason), dry_run, plan)


@tool("增加或删除邻区关系（同制式）。", writes=True, cell_id="源小区", target="目标小区",
      action="add 或 remove", reason="原因", dry_run="缺省 true")
def manage_neighbor(env: NetworkEnv, cell_id: str, target: str, action: str, reason: str, dry_run: bool = True) -> dict:
    _check_cell(env, cell_id)
    _check_cell(env, target)
    if env.topology.loc[cell_id].rat != env.topology.loc[target].rat:
        return dict(error="只支持同制式邻区")
    if action not in ("add", "remove"):
        return dict(error="action 只能是 add 或 remove")
    fn = env.add_neighbor if action == "add" else env.remove_neighbor
    return _write(lambda: fn(cell_id, target, reason=reason), dry_run, dict(cell_id=cell_id, target=target, action=action))


@tool("复位小区（可恢复睡眠小区，复位期间约 2 分钟业务中断）。", writes=True, cell_id="小区 ID", reason="原因",
      dry_run="缺省 true")
def reset_cell(env: NetworkEnv, cell_id: str, reason: str, dry_run: bool = True) -> dict:
    _check_cell(env, cell_id)
    return _write(lambda: env.reset_cell(cell_id, reason=reason), dry_run, dict(cell_id=cell_id, action="reset"))


@tool("回滚一次配置变更（按 change_id）。", writes=True, change_id="变更 ID，如 CHG000123", dry_run="缺省 true")
def rollback_change(env: NetworkEnv, change_id: str, dry_run: bool = True) -> dict:
    rec = next((r for r in env.changes() if r.get("change_id") == change_id), None)
    if rec is None:
        return dict(error=f"找不到变更 {change_id}")
    return _write(lambda: env.rollback(change_id), dry_run, dict(rollback=_clean(rec)))


@tool("派发工单（硬件、传输、外部干扰等参数无法解决的问题）。", writes=True, cell_id="小区 ID",
      team="处理团队：" + ", ".join(TICKET_TEAMS), summary="问题概述", evidence="关键证据")
def create_ticket(env: NetworkEnv, cell_id: str, team: str, summary: str, evidence: str = "") -> dict:
    _check_cell(env, cell_id)
    if team not in TICKET_TEAMS:
        return dict(error=f"team 必须是 {TICKET_TEAMS}")
    return dict(ticket=env.create_ticket(cell_id, team, summary, evidence))


@tool("在线模式：推进仿真时间，用于下发后观察效果。", writes=True, hours="推进小时数（1~48）")
def advance_time(env: NetworkEnv, hours: float) -> dict:
    hours = float(min(max(hours, 0.25), 48))
    try:
        now = env.advance(int(round(hours * 4)))
    except ReadOnlyError as e:
        return dict(error=str(e))
    return dict(now_utc=now.isoformat())


# ---------------------------------------------------------------- 调用与 schema
def call_tool(env: NetworkEnv, name: str, args: dict) -> dict:
    spec = TOOLS.get(name)
    if spec is None:
        return dict(error=f"未知工具 {name}")
    try:
        return spec.fn(env, **(args or {}))
    except (ValueError, KeyError, TypeError) as e:
        return dict(error=f"{type(e).__name__}: {e}")


def _json_type(ann) -> dict:
    origin = typing.get_origin(ann)
    args = [a for a in typing.get_args(ann) if a is not type(None)]
    if origin in (typing.Union, getattr(__import__("types"), "UnionType", None)) and args:
        return _json_type(args[0])
    if origin in (list, typing.List):
        return {"type": "array", "items": _json_type(args[0]) if args else {}}
    return {str: {"type": "string"}, int: {"type": "integer"}, float: {"type": "number"},
            bool: {"type": "boolean"}}.get(ann, {})


def openai_tools(include_writes: bool = True) -> list[dict]:
    """OpenAI / vLLM 兼容的 tools 定义。"""
    out = []
    for spec in TOOLS.values():
        if spec.writes and not include_writes:
            continue
        hints = typing.get_type_hints(spec.fn)
        props, required = {}, []
        for pname, p in inspect.signature(spec.fn).parameters.items():
            if pname == "env":
                continue
            schema = dict(_json_type(hints.get(pname, str)))
            if pname in spec.params:
                schema["description"] = spec.params[pname]
            props[pname] = schema
            if p.default is inspect.Parameter.empty:
                required.append(pname)
        out.append({"type": "function", "function": {
            "name": spec.name, "description": spec.description,
            "parameters": {"type": "object", "properties": props, "required": required}}})
    return out
