"""诊断结论、处置方案的数据结构，以及根因分类表。

根因分类表是 Agent 侧的“业务知识”，与仿真器内部实现无关；评测时用类型名与真值对比。
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

import pandas as pd

from ..env import NetworkEnv

# 类型 -> (中文名, 类别, 判别要点)。类别决定处置方式：
#   config / traffic 可以调参数；software 只能复位；physical 只能派单；none 不操作或转人工。
ROOT_CAUSES: dict[str, tuple[str, str, str]] = {
    "overshoot": ("越区覆盖", "config",
                  "肇事小区下倾角被调小 3 度以上或明显小于同类典型值；其话务和掉线上升，周边小区 CQI 下降。无告警"),
    "tx_power_drop": ("发射功率过低", "config",
                      "最大发射功率被调低 3 dB 以上；RRC 成功率、话务、CQI 下降。没有驻波告警"),
    "missing_neighbor": ("邻区漏配", "config",
                         "邻区关系被删除，或缺少距离近且对打的邻区；掉线上升、每业务切换次数下降，切换成功率基本正常"),
    "ho_late": ("切换过晚", "config", "A3 偏置加迟滞 ≥ 6 dB；切换成功率下降、掉线明显上升"),
    "ho_pingpong": ("乒乓切换", "config", "A3 偏置加迟滞 ≤ 2 dB；每业务切换次数成倍上升、切换成功率下降"),
    "pci_conflict": ("PCI 冲突", "config",
                     "与邻区或附近小区 PCI 相同；切换成功率骤降，周边小区切换成功率也下降。根因小区是近期改过 PCI 的那个"),
    "congestion": ("突发话务拥塞", "traffic",
                   "用户数成倍增长、PRB 利用率很高、RRC 成功率下降，且负载均衡 MLB 未开启；无告警、无相关变更"),
    "sleeping_cell": ("睡眠小区", "software", "话务接近零但可用率仍是 100%，没有任何告警和相关变更"),
    "ul_interference": ("上行外部干扰", "physical",
                        "上行底噪抬升 6 dB 以上、RRC 成功率大幅下降，下行 CQI 基本正常；无告警、无相关变更，附近没有时钟失步"),
    "transport_flap": ("传输链路闪断", "physical", "同站所有小区间歇性不可用，传输链路告警反复出现几十次"),
    "rf_unit_failure": ("射频单元故障", "physical", "小区可用率为 0，有射频单元故障告警"),
    "vswr": ("天馈驻波比异常", "physical", "有驻波告警；RRC 成功率、话务、CQI 下降，但没有功率变更"),
    "sync_loss": ("GNSS 时钟失步", "physical",
                  "仅 NR；某站有时钟或同步告警，该站及周边一片小区 CQI 大幅下降、上行底噪抬升。根因小区在有告警的站"),
    "other_config": ("其他配置变更所致", "config",
                     "不属于以上任何一类，但劣化开始时间与根因小区上某一次参数变更吻合（例如下倾角被调大导致覆盖收缩）。"
                     "结论里要写明是哪一次变更"),
    "unknown": ("原因不明", "none", "证据不足以确定根因"),
    "no_fault": ("无故障", "none", "正常波动或已自行恢复，无需处理"),
}

TICKET_TEAM = {"ul_interference": "interference_hunting", "transport_flap": "transport",
               "rf_unit_failure": "field_maintenance", "vswr": "field_maintenance", "sync_loss": "field_maintenance"}

ACTION_KINDS = ("set_param", "add_neighbor", "remove_neighbor", "reset_cell", "create_ticket")


def category_of(root_cause_type: str) -> str:
    return ROOT_CAUSES.get(root_cause_type, ("", "none", ""))[1]


@dataclass
class Diagnosis:
    incident_id: str
    root_cause_type: str
    root_cause_cell: str
    confidence: float
    evidence: list[str]
    summary: str = ""
    victim_cells: list[str] = field(default_factory=list)
    source: str = ""                      # llm / rules
    usage: dict = field(default_factory=dict)
    # 第 5 步新增。others：同一个事件里另外的独立根因（各自是一个完整的结论）；
    # cited_change：诊断指出的那一次肇事变更（由程序在变更日志里核对后填入，见 validate_diagnosis）
    others: list["Diagnosis"] = field(default_factory=list)
    cited_change: dict | None = None

    @property
    def category(self) -> str:
        return category_of(self.root_cause_type)

    def findings(self) -> list["Diagnosis"]:
        """主根因在前，其余独立根因在后。"""
        return [self, *self.others]

    def to_dict(self) -> dict:
        d = asdict(self)
        d["others"] = [o.to_dict() for o in self.others]
        for k in ("others", "cited_change"):   # 没用到的新字段不输出，和第 4 步的结果文件保持同样的结构
            if not d[k]:
                d.pop(k)
        return d


@dataclass
class Action:
    kind: str                 # set_param / add_neighbor / remove_neighbor / reset_cell / create_ticket
    cell_id: str
    param: str | None = None
    value: Any = None
    target: str | None = None
    team: str | None = None
    summary: str | None = None

    def to_dict(self) -> dict:
        return {k: v for k, v in asdict(self).items() if v is not None}

    def describe(self) -> str:
        if self.kind == "set_param":
            return f"{self.cell_id} 设置 {self.param}={self.value}"
        if self.kind in ("add_neighbor", "remove_neighbor"):
            return f"{self.cell_id} {'增加' if self.kind == 'add_neighbor' else '删除'}邻区 {self.target}"
        if self.kind == "reset_cell":
            return f"复位小区 {self.cell_id}"
        return f"派单给 {self.team}：{self.summary or self.cell_id}"


@dataclass
class Plan:
    incident_id: str
    actions: list[Action]
    rationale: str = ""
    expected_effect: str = ""
    source: str = ""                      # llm / template
    usage: dict = field(default_factory=dict)
    revisions: list[str] = field(default_factory=list)   # 提交前被安全门预检打回的记录（模型据此修改了方案）

    def to_dict(self) -> dict:
        return dict(incident_id=self.incident_id, actions=[a.to_dict() for a in self.actions],
                    rationale=self.rationale, expected_effect=self.expected_effect, source=self.source,
                    usage=self.usage, revisions=self.revisions)


# ---------------------------------------------------------------- 模型提交结果的校验
DIAGNOSIS_TOOL = {"type": "function", "function": {
    "name": "submit_diagnosis",
    "description": "调查完成后提交根因诊断结论。每个事件只提交一次。",
    "parameters": {"type": "object", "properties": {
        "root_cause_type": {"type": "string", "enum": list(ROOT_CAUSES), "description": "根因类别"},
        "root_cause_cell": {"type": "string", "description": "肇事（根因）小区 ID；物理类故障填故障所在站的小区"},
        "confidence": {"type": "number", "description": "0~1，证据越完整越高"},
        "evidence": {"type": "array", "items": {"type": "string"},
                     "description": "2~5 条具体证据，写明数值和时间"},
        "victim_cells": {"type": "array", "items": {"type": "string"}, "description": "受影响但不是根因的小区"},
        "summary": {"type": "string", "description": "一句话结论"}},
        "required": ["root_cause_type", "root_cause_cell", "confidence", "evidence", "summary"]}}}

MAX_EXTRA_CAUSES = 2
_CAUSE_TYPES = [t for t in ROOT_CAUSES if t not in ("unknown", "no_fault")]
_SUSPECT_CHANGE = {"type": "object", "description": "根因是某一次配置变更造成的时候填写：变更日志里的那一条记录。没有就不填",
                   "properties": {"cell_id": {"type": "string"}, "param": {"type": "string", "description": "变更日志里的参数名"},
                                  "time_utc": {"type": "string", "description": "变更时间，照抄变更日志"}},
                   "required": ["param"]}


def _diagnosis_tool_v2() -> dict:
    """第 5 步的提交工具：可以多报独立根因，可以指明肇事变更。"""
    base = DIAGNOSIS_TOOL["function"]["parameters"]["properties"]
    props = dict(base)
    props["victim_cells"] = {"type": "array", "items": {"type": "string"},
                             "description": "被这个根因波及的小区（不含根因小区）。事件里有多个根因时，每个劣化小区只归到一个根因下"}
    props["suspect_change"] = _SUSPECT_CHANGE
    extra = {k: props[k] for k in ("root_cause_cell", "confidence", "evidence", "victim_cells", "summary", "suspect_change")}
    extra["root_cause_type"] = {"type": "string", "enum": _CAUSE_TYPES, "description": "根因类别"}
    props["additional_root_causes"] = {
        "type": "array", "maxItems": MAX_EXTRA_CAUSES,
        "description": "事件里另有与主根因互不相关的独立故障时填写，每个都要有自己的直接证据；没有就不填或填空数组",
        "items": {"type": "object", "properties": extra,
                  "required": ["root_cause_type", "root_cause_cell", "confidence", "evidence", "summary"]}}
    return {"type": "function", "function": {
        "name": "submit_diagnosis",
        "description": "调查完成后提交根因诊断结论。每个事件只提交一次；事件里有多个独立故障时，在同一次提交里一并给出。",
        "parameters": {"type": "object", "properties": props,
                       "required": ["root_cause_type", "root_cause_cell", "confidence", "evidence", "summary"]}}}


DIAGNOSIS_TOOL_V2 = _diagnosis_tool_v2()

PLAN_TOOL = {"type": "function", "function": {
    "name": "submit_plan",
    "description": "提交处置方案。不需要或不应该操作时 actions 为空数组。",
    "parameters": {"type": "object", "properties": {
        "actions": {"type": "array", "items": {"type": "object", "properties": {
            "kind": {"type": "string", "enum": list(ACTION_KINDS)},
            "cell_id": {"type": "string"},
            "param": {"type": "string", "description": "set_param 时的参数名"},
            "value": {"description": "set_param 时的新值（物理单位；开关用 true/false）"},
            "target": {"type": "string", "description": "邻区操作的目标小区"},
            "team": {"type": "string", "description": "create_ticket 时的处理团队"},
            "summary": {"type": "string", "description": "create_ticket 时的问题概述"}},
            "required": ["kind", "cell_id"]}},
        "rationale": {"type": "string", "description": "为什么这样处置"},
        "expected_effect": {"type": "string", "description": "预期哪些 KPI 会恢复"}},
        "required": ["actions", "rationale"]}}}


def resolve_cited_change(env: NetworkEnv, cell: str, cited: Any, lookback_hours: float = 168.0) -> dict | None:
    """模型说的“肇事变更”对应变更日志里的哪一条。对不上就返回 None（当作没有指明），数值一律以日志为准。"""
    if not isinstance(cited, dict) or not cited.get("param"):
        return None
    cell = str(cited.get("cell_id") or cell)
    if not env.has_cell(cell):
        return None
    since = (env.now - pd.Timedelta(hours=lookback_hours)).isoformat()
    recs = [c for c in env.changes() if c["cell_id"] == cell and c["param"] == cited["param"] and c["time_utc"] >= since]
    if not recs:
        return None
    want = str(cited.get("time_utc") or "")[:16].replace(" ", "T")
    hit = next((c for c in reversed(recs) if want and c["time_utc"][:16] == want), recs[-1])
    return dict(cell_id=cell, param=hit["param"], time_utc=hit["time_utc"], old=hit.get("old"), new=hit.get("new"),
                operator=hit.get("operator"))


def validate_diagnosis(env: NetworkEnv, incident_id: str, args: dict, rat: str | None = None,
                       multi: bool = False) -> tuple[bool, Any]:
    """multi=True（第 5 步）：接受 additional_root_causes 和 suspect_change；缺省与第 4 步完全一致。"""
    if not multi:
        return _validate_one(env, incident_id, args, rat)
    ok, diag = _validate_one(env, incident_id, args, rat)
    if not ok:
        return ok, diag
    diag.cited_change = resolve_cited_change(env, diag.root_cause_cell, args.get("suspect_change"))
    extra = args.get("additional_root_causes") or []
    if not isinstance(extra, list):
        return False, "additional_root_causes 必须是数组"
    seen = {(diag.root_cause_type, diag.root_cause_cell)}
    for i, x in enumerate(extra):
        if not isinstance(x, dict):
            return False, f"additional_root_causes[{i}] 必须是对象"
        if x.get("root_cause_type") in ("unknown", "no_fault", None):
            continue   # 不是一个确定的根因，不单独处置
        if diag.root_cause_type in ("unknown", "no_fault"):
            return False, "主根因是 unknown 或 no_fault 时不能再报其他根因：把已经确定的那个填为主根因"
        ok, sub = _validate_one(env, incident_id, x, rat)
        if not ok:
            return False, f"additional_root_causes[{i}]：{sub}"
        if (sub.root_cause_type, sub.root_cause_cell) in seen:
            continue
        seen.add((sub.root_cause_type, sub.root_cause_cell))
        sub.cited_change = resolve_cited_change(env, sub.root_cause_cell, x.get("suspect_change"))
        if len(diag.others) < MAX_EXTRA_CAUSES:
            diag.others.append(sub)
    return True, diag


def _validate_one(env: NetworkEnv, incident_id: str, args: dict, rat: str | None = None) -> tuple[bool, Any]:
    t = args.get("root_cause_type")
    if t not in ROOT_CAUSES:
        return False, f"root_cause_type 必须是以下之一：{', '.join(ROOT_CAUSES)}"
    cell = str(args.get("root_cause_cell") or "").strip()
    if t not in ("unknown", "no_fault") and not env.has_cell(cell):
        return False, f"root_cause_cell “{cell}” 不是有效的小区 ID（格式如 S0001-LTE-1）"
    if rat and env.has_cell(cell) and env.topology.loc[cell].rat != rat:
        return False, f"root_cause_cell “{cell}” 不是 {rat} 小区，本事件只涉及 {rat} 制式"
    try:
        conf = float(args.get("confidence", 0))
    except (TypeError, ValueError):
        return False, "confidence 必须是 0~1 的数字"
    conf = conf / 100 if conf > 1 else conf
    ev = args.get("evidence") or []
    if isinstance(ev, str):
        ev = [ev]
    ev = [str(e) for e in ev if str(e).strip()]
    if t not in ("unknown", "no_fault") and not ev:
        return False, "evidence 不能为空，请给出具体证据"
    victims = [v for v in (args.get("victim_cells") or []) if isinstance(v, str) and env.has_cell(v) and v != cell]
    return True, Diagnosis(incident_id, t, cell if env.has_cell(cell) else "", round(min(max(conf, 0.0), 1.0), 2),
                           ev[:8], str(args.get("summary") or ""), victims)


def validate_plan(env: NetworkEnv, incident_id: str, args: dict) -> tuple[bool, Any]:
    raw = args.get("actions")
    if raw is None or not isinstance(raw, list):
        return False, "actions 必须是数组（不操作时为空数组）"
    actions = []
    for i, a in enumerate(raw):
        if not isinstance(a, dict):
            return False, f"actions[{i}] 必须是对象"
        kind, cell = a.get("kind"), a.get("cell_id")
        if kind not in ACTION_KINDS:
            return False, f"actions[{i}].kind 必须是 {', '.join(ACTION_KINDS)}"
        if not env.has_cell(str(cell)):
            return False, f"actions[{i}].cell_id “{cell}” 不是有效的小区 ID"
        if kind == "set_param" and (not a.get("param") or a.get("value") is None):
            return False, f"actions[{i}]：set_param 需要 param 和 value"
        if kind in ("add_neighbor", "remove_neighbor") and not env.has_cell(str(a.get("target"))):
            return False, f"actions[{i}]：邻区操作需要有效的 target 小区"
        if kind == "create_ticket" and not a.get("team"):
            return False, f"actions[{i}]：create_ticket 需要 team"
        actions.append(Action(kind, cell, a.get("param"), a.get("value"), a.get("target"), a.get("team"),
                              a.get("summary")))
    return True, Plan(incident_id, actions, str(args.get("rationale") or ""), str(args.get("expected_effect") or ""))
