"""安全门：决定 Agent 提议的每个动作能不能自动执行。全部是确定性规则，不调用模型。

L4 闭环的核心设计：模型只提议，安全门说了算。模型手里没有任何写工具，
方案里的每个动作都要逐条通过这里的检查才会下发；任何一条不过就拒绝并转人工。
所有审核结果（包括每一项检查的明细）都写入审计日志。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pandas as pd

from . import tools
from .agent.schema import ROOT_CAUSES, Action, Diagnosis, Plan, category_of
from .env import NetworkEnv
from .params import ParamError, validate_param
from .simulator import LOCAL_TZ_OFFSET_H

HARD_ALARMS = ("RF_UNIT_FAILURE", "VSWR_HIGH", "SYNC_LOSS")
FLAP_ALARM = "TRANSPORT_LINK_FAILURE"
STANDING_SEVERITIES = ("minor", "warning")   # 只有这两个级别的告警可能被当作“长期挂着、与本次无关”
WRITE_KINDS = ("set_param", "add_neighbor", "remove_neighbor", "reset_cell")

# 每种根因允许的动作（动作类型, 参数名）。诊断是 A 却去动与 A 无关的参数，一律拒绝
ALLOWED: dict[str, set[tuple[str, str | None]]] = {
    "overshoot": {("set_param", "e_tilt_deg")},
    "tx_power_drop": {("set_param", "tx_power_dbm")},
    "ho_late": {("set_param", "a3_offset_db"), ("set_param", "hysteresis_db")},
    "ho_pingpong": {("set_param", "a3_offset_db"), ("set_param", "hysteresis_db")},
    "pci_conflict": {("set_param", "pci")},
    "missing_neighbor": {("add_neighbor", None)},
    "congestion": {("set_param", "mlb_enabled")},
    "sleeping_cell": {("reset_cell", None)},
}
# 调整方向必须和诊断一致：+1 只能调大，-1 只能调小
DIRECTION = {("overshoot", "e_tilt_deg"): 1, ("tx_power_drop", "tx_power_dbm"): 1,
             ("ho_late", "a3_offset_db"): -1, ("ho_late", "hysteresis_db"): -1,
             ("ho_pingpong", "a3_offset_db"): 1, ("ho_pingpong", "hysteresis_db"): 1}


@dataclass
class SafetyPolicy:
    writes_enabled: bool = True                 # 总开关。关掉后所有写操作都拒绝，只允许派单
    require_approval: bool = False              # True 相当于 L3：检查全过也要人工批准才执行
    allowed_params: tuple[str, ...] = ("e_tilt_deg", "tx_power_dbm", "a3_offset_db", "hysteresis_db", "ttt_ms",
                                       "cio_db", "pci", "mlb_enabled")   # 不含 admin_state：闭塞小区等于人为制造退服
    max_step: dict[str, float] = field(default_factory=lambda: {
        "e_tilt_deg": 2.0, "tx_power_dbm": 3.0, "a3_offset_db": 2.0, "hysteresis_db": 1.0, "cio_db": 3.0})
    min_confidence: float = 0.7
    min_evidence: int = 2
    max_actions_per_plan: int = 4
    max_cells_per_day: int = 10                 # 24 小时内自动修改的小区数上限（影响范围）
    cooldown_hours: float = 6.0                 # 同一小区两次自动修改的最小间隔
    max_rollbacks_per_day: int = 3              # 熔断：一天内回滚达到这个次数后，写操作全部改为人工批准
    restore_lookback_hours: float = 168.0       # 在多长时间内的变更记录可以作为“恢复旧值”的依据
    neighbor_rank_limit: int = 12               # 只允许添加规划上排名靠前的邻区，或近期被删除的邻区
    reset_max_traffic_ratio: float = 0.2        # 复位前小区话务必须低于基线的这个比例，避免打断正常业务
    maintenance_window: tuple[int, int] | None = None   # 本地时间 (开始小时, 结束小时)。设置后，中断业务的动作只能在窗口内执行
    # 实验性开关，缺省关闭（任何活动的硬件告警都阻止本站的参数调整）。设置为天数 N 之后：
    # 级别是 minor / warning、并且已经持续超过 N 天的硬件告警不再阻止。major / critical 或者近期才出现的告警照旧阻止
    standing_alarm_days: float | None = None
    # 第 5 步新增，缺省打开；SafetyPolicy.step4() 把它们关掉，行为回到第 4 步
    # 把日志里的近期变更原样回退时，同站其他小区的硬件告警不再阻止（本小区自己有告警、全站传输闪断照旧阻止）。
    # 那条检查要防的是“用调参数去补偿物理故障”，原样回退不是补偿
    revert_past_other_cell_alarm: bool = True
    # 诊断指出了是哪一次变更造成的，就允许把那一次变更原样回退，不受“这类根因只能动哪几个参数”的限制
    # （参数白名单照旧生效，所以管理状态这类参数仍然不能自动改）
    revert_cited_change: bool = True
    # “原样回退”不认这些账号做的变更：闭环自己的下发（由验证和回滚环节负责），以及值班工程师处理工单时做的修复。
    # 放宽了回退的条件，就要防止一次误诊把刚修好的故障又改回去。现网里填实际的账号
    protected_operators: tuple[str, ...] = ("adn-agent", "noc_engineer")

    @classmethod
    def step4(cls, **kw) -> "SafetyPolicy":
        """第 4 步的安全门：第 5 步新增的两条放行规则和账号保护都关掉。"""
        return cls(**{**dict(revert_past_other_cell_alarm=False, revert_cited_change=False, protected_operators=()), **kw})


@dataclass
class Verdict:
    action: Action
    decision: str                # approve / reject / needs_approval / defer
    reason: str
    checks: list[dict]

    def to_dict(self) -> dict:
        return dict(action=self.action.to_dict(), decision=self.decision, reason=self.reason, checks=self.checks)


class SafetyGate:
    def __init__(self, policy: SafetyPolicy | None = None):
        self.policy = policy or SafetyPolicy()
        self.journal: list[dict] = []   # 已执行的写操作
        self.rollbacks: list[pd.Timestamp] = []
        self.audit: list[dict] = []     # 每一次审核

    # ------------------------------------------------------------------ 执行记录（闭环编排回填）
    def record_execution(self, env: NetworkEnv, action: Action, incident_id: str, change_id: str | None):
        self.journal.append(dict(time=env.now, cell_id=action.cell_id, kind=action.kind, param=action.param,
                                 incident_id=incident_id, change_id=change_id))

    def record_rollback(self, env: NetworkEnv):
        self.rollbacks.append(env.now)

    def forgive_rollback(self, when: pd.Timestamp) -> bool:
        """when 那一次回滚后来证明没有必要（第 8 步：回滚试验说明周边的异常与下发无关），不再计入熔断。

        熔断防的是“自动下发接连出错”。下发没有错、只是当时分不清才撤掉的，不是出错；算进去的话，恰恰会拦住把它
        重新下发的那一步。"""
        if when in self.rollbacks:
            self.rollbacks.remove(when)
            return True
        return False

    def _recent(self, env: NetworkEnv, hours: float) -> list[dict]:
        since = env.now - pd.Timedelta(hours=hours)
        return [j for j in self.journal if j["time"] > since]

    # ------------------------------------------------------------------ 审核
    def review(self, env: NetworkEnv, diag: Diagnosis, plan: Plan, record: bool = True) -> list[Verdict]:
        out = []
        n_writes = 0
        plan_cells = {a.cell_id for a in plan.actions if a.kind in WRITE_KINDS}
        for a in plan.actions:
            if a.kind in WRITE_KINDS:
                n_writes += 1
            v = self._review_action(env, diag, a, n_writes, plan_cells)
            out.append(v)
            if record:
                self.audit.append(dict(time_utc=env.now.isoformat(), incident_id=plan.incident_id,
                                       diagnosis=dict(type=diag.root_cause_type, cell=diag.root_cause_cell,
                                                      confidence=diag.confidence), **v.to_dict()))
        return out

    def _review_action(self, env: NetworkEnv, diag: Diagnosis, a: Action, n_writes: int, plan_cells: set[str]) -> Verdict:
        pol = self.policy
        checks: list[dict] = []
        outcome = {"decision": "approve"}

        def check(name: str, ok: bool, detail: str, on_fail: str = "reject") -> bool:
            checks.append(dict(name=name, ok=bool(ok), detail=detail))
            if not ok and outcome["decision"] == "approve":
                outcome.update(decision=on_fail, reason=f"{name}：{detail}")
            return bool(ok)

        def finish() -> Verdict:
            return Verdict(a, outcome["decision"], outcome.get("reason", "全部检查通过"), checks)

        if not check("小区存在", env.has_cell(a.cell_id), a.cell_id):
            return finish()
        if a.kind == "create_ticket":
            check("处理团队有效", a.team in tools.TICKET_TEAMS, str(a.team))
            site, rat = env.topology.loc[a.cell_id].site_id, env.topology.loc[a.cell_id].rat
            dup = next((t for t in env.tickets if t["status"] == "open" and t["team"] == a.team
                        and env.topology.loc[t["cell_id"]].site_id == site and env.topology.loc[t["cell_id"]].rat == rat), None)
            check("没有重复工单", dup is None, f"已有未关闭的同类工单 {dup['ticket_id']}" if dup else "无")
            return finish()
        if not check("动作类型", a.kind in WRITE_KINDS, a.kind):
            return finish()

        # ---- 以下都是写操作
        t = diag.root_cause_type
        cat = category_of(t)
        check("自动下发总开关", pol.writes_enabled, "已开启" if pol.writes_enabled else "已关闭，只允许派单")
        nature = {"physical": "是物理类故障，只能派单", "none": "没有定位到根因，不能操作"}.get(cat, "可以自动处置")
        check("根因性质允许调整", cat in ("config", "traffic", "software"), f"{ROOT_CAUSES.get(t, ('?',))[0]}{nature}")
        check("置信度", diag.confidence >= pol.min_confidence, f"{diag.confidence}，门槛 {pol.min_confidence}")
        check("证据条数", len(diag.evidence) >= pol.min_evidence, f"{len(diag.evidence)} 条，至少 {pol.min_evidence} 条")
        check("只动根因小区", a.cell_id == diag.root_cause_cell, f"动作目标 {a.cell_id}，根因小区 {diag.root_cause_cell}")
        check("单个方案动作数", n_writes <= pol.max_actions_per_plan, f"第 {n_writes} 个写动作，上限 {pol.max_actions_per_plan}")

        rat = env.topology.loc[a.cell_id].rat
        site = env.topology.loc[a.cell_id].site_id
        cur = env.config(a.cell_id)
        params = cur["params"]

        # 动作与诊断是否匹配
        key = (a.kind, a.param if a.kind == "set_param" else None)
        is_revert = a.kind == "set_param" and self._logged_old_value(env, a.cell_id, a.param, a.value)
        restores_nb = a.kind == "add_neighbor" and self._logged_removed(env, a.cell_id, a.target)
        what = f"{a.kind}{' ' + a.param if a.param else ''}"
        # 日志里确实有这样一条变更，但它是闭环自己或值班工程师做的：不算可以原样回退的变更，把原因说清楚
        guarded = ("。日志里对应的那次变更是闭环自己下发的或值班工程师处理工单时做的，不自动回退，请转人工确认"
                   if a.kind == "set_param" and not is_revert and pol.protected_operators
                   and self._logged_old_value(env, a.cell_id, a.param, a.value, any_operator=True) else "")
        if t == "other_config":
            ok = a.kind == "set_param" and is_revert
            check("动作与诊断匹配", ok, f"{what} 是把近期变更回退到日志里的旧值" if ok
                  else "这类诊断只允许把近期变更原样回退到日志里的旧值" + guarded)
        else:
            ok = key in ALLOWED.get(t, set())
            cited = None if ok or not pol.revert_cited_change or cat != "config" else self._cited_revert(env, diag, a)
            if cited:
                check("动作与诊断匹配", True, f"{what} 是把诊断指出的那次变更（{cited['time_utc']}）原样回退到日志里的旧值")
            else:
                check("动作与诊断匹配", ok, f"{t} {'允许' if ok else '不允许'} {what}" + ("" if ok else guarded))

        # 硬件、传输告警
        site_cells = set(env.site_cells(site, rat))
        hard = [x for x in env.alarms() if x["cell_id"] in site_cells
                and not x.get("cleared_utc") and x["alarm_type"] in HARD_ALARMS]
        standing = [x for x in hard if self._is_standing(env, x)]
        blocking = [x for x in hard if not self._is_standing(env, x)]
        elsewhere: list[dict] = []
        if pol.revert_past_other_cell_alarm and (is_revert or restores_nb):
            # 原样回退不是“用参数补偿硬件故障”：只有本小区自己的硬件告警才阻止
            elsewhere = [x for x in blocking if x["cell_id"] != a.cell_id]
            blocking = [x for x in blocking if x["cell_id"] == a.cell_id]
        active = sorted({x["alarm_type"] for x in blocking})
        since = (env.now - pd.Timedelta(hours=24)).isoformat()
        flaps = sum(1 for x in env.alarms() if x["cell_id"] in site_cells and x["alarm_type"] == FLAP_ALARM
                    and x["raised_utc"] >= since)
        detail = f"活动告警 {', '.join(active) or '无'}；近 24 小时传输告警 {flaps} 次"
        if standing:
            detail += (f"；另有 {len(standing)} 条低级别告警已持续超过 {pol.standing_alarm_days:g} 天，按策略不计入"
                       f"（{', '.join(sorted({x['alarm_type'] for x in standing}))}）")
        if elsewhere:
            where = "、".join(sorted({f"{x['cell_id']} {x['alarm_type']}" for x in elsewhere}))
            detail += f"；同站其他小区有硬件告警（{where}），本动作是把日志里的近期变更原样回退，不是用参数补偿硬件故障，按策略不阻止"
        check("本站没有硬件或传输告警", not active and flaps < 5, detail)

        # 频率与影响范围
        recent_same = [j for j in self._recent(env, pol.cooldown_hours) if j["cell_id"] == a.cell_id]
        check("冷却时间", not recent_same, f"{pol.cooldown_hours} 小时内已自动修改过 {len(recent_same)} 次" if recent_same else "无近期修改")
        day_cells = {j["cell_id"] for j in self._recent(env, 24)} | plan_cells
        check("影响范围", len(day_cells) <= pol.max_cells_per_day, f"24 小时内涉及 {len(day_cells)} 个小区，上限 {pol.max_cells_per_day}")

        if a.kind == "set_param":
            self._check_param(env, diag, a, rat, params, is_revert, check)
        elif a.kind == "add_neighbor":
            self._check_neighbor(env, a, rat, cur["neighbors"], check)
        elif a.kind == "remove_neighbor":
            check("允许的动作", False, "当前策略不允许自动删除邻区")
        elif a.kind == "reset_cell":
            self._check_reset(env, a, check)

        # 维护窗口：中断业务的动作（复位、改 PCI）
        if pol.maintenance_window and (a.kind == "reset_cell" or a.param == "pci"):
            hour = (env.now + pd.Timedelta(hours=LOCAL_TZ_OFFSET_H)).hour
            lo, hi = pol.maintenance_window
            inside = lo <= hour < hi if lo <= hi else (hour >= lo or hour < hi)
            check("维护窗口", inside, f"本地时间 {hour} 点，窗口 {lo}~{hi} 点", on_fail="defer")

        # 熔断与人工批准
        since_day = env.now - pd.Timedelta(hours=24)
        n_rb = sum(1 for x in self.rollbacks if x > since_day)
        check("回滚熔断", n_rb < pol.max_rollbacks_per_day, f"24 小时内已回滚 {n_rb} 次，达到上限后需人工批准",
              on_fail="needs_approval")
        check("自治等级", not pol.require_approval, "当前策略要求人工批准" if pol.require_approval else "允许自动执行",
              on_fail="needs_approval")
        return finish()

    # ------------------------------------------------------------------ 分项检查
    def _is_standing(self, env: NetworkEnv, alarm: dict) -> bool:
        """长期挂着的低级别硬件告警（例如几周前就有的驻波比轻微超标）。只有打开 standing_alarm_days 才会认。"""
        days = self.policy.standing_alarm_days
        if days is None or alarm.get("severity") not in STANDING_SEVERITIES:
            return False
        return pd.Timestamp(alarm["raised_utc"]) <= env.now - pd.Timedelta(days=days)

    def _logged_old_value(self, env: NetworkEnv, cell: str, param: str | None, value: Any, any_operator: bool = False) -> bool:
        """新值是否等于变更日志里记录的旧值（即原样回退）。any_operator=True 时不看是谁做的变更，只用来给出拒绝原因。"""
        if param is None or value is None:
            return False
        since = (env.now - pd.Timedelta(hours=self.policy.restore_lookback_hours)).isoformat()
        for c in env.changes():
            if (c["cell_id"] == cell and c["param"] == param and c["time_utc"] >= since and c.get("old") is not None
                    and (any_operator or self._revertible(c))):
                try:
                    if abs(float(c["old"]) - float(value)) < 0.05:
                        return True
                except (TypeError, ValueError):
                    if c["old"] == value:
                        return True
        return False

    def _revertible(self, change: dict) -> bool:
        """这条变更能不能被“原样回退”：闭环自己和值班工程师做的变更不能（见 SafetyPolicy.protected_operators）。"""
        return change.get("operator") not in self.policy.protected_operators

    def _logged_removed(self, env: NetworkEnv, cell: str, target: str | None) -> bool:
        """target 是不是变更日志里近期从 cell 的邻区表里删掉的（把它加回来属于原样回退）。"""
        if not target:
            return False
        since = (env.now - pd.Timedelta(hours=self.policy.restore_lookback_hours)).isoformat()
        return any(c["cell_id"] == cell and c["param"] == "neighbor_remove" and c.get("old") == target
                   and c["time_utc"] >= since and self._revertible(c) for c in env.changes())

    def _cited_revert(self, env: NetworkEnv, diag: Diagnosis, a: Action) -> dict | None:
        """动作是不是“把诊断指出的那一次变更原样回退”。不相信诊断里带的数值，回到变更日志里核对。"""
        cited = getattr(diag, "cited_change", None)
        if a.kind != "set_param" or not cited or cited.get("cell_id") != a.cell_id or cited.get("param") != a.param:
            return None
        since = (env.now - pd.Timedelta(hours=self.policy.restore_lookback_hours)).isoformat()
        for c in env.changes():
            if c["cell_id"] != a.cell_id or c["param"] != a.param or c["time_utc"] < since or c.get("old") is None:
                continue
            if not self._revertible(c):
                continue
            if cited.get("time_utc") and c["time_utc"] != cited["time_utc"]:
                continue
            try:
                same = abs(float(c["old"]) - float(a.value)) < 0.05
            except (TypeError, ValueError):
                same = c["old"] == a.value
            if same:
                return c
        return None

    def _check_param(self, env, diag, a: Action, rat: str, params: dict, is_revert: bool, check):
        pol = self.policy
        if not check("参数白名单", a.param in pol.allowed_params, str(a.param)):
            return
        try:
            new = validate_param(rat, a.param, a.value)
        except (ParamError, TypeError, ValueError) as e:
            check("取值范围", False, str(e))
            return
        check("取值范围", True, f"{a.param}={new}")
        old = params.get(a.param)
        if not check("确有变化", new != old, f"当前值 {old}，目标值 {new}"):
            return
        if a.param == "mlb_enabled":
            check("调整方向", new is True, "只允许开启负载均衡")
            return
        if a.param == "pci":
            info = tools.check_pci(env, a.cell_id)
            used = set(info.get("pcis_in_use_nearby") or [])
            check("新 PCI 不冲突", new not in used, f"PCI {new} {'已被附近小区使用' if new in used else '附近无人使用'}")
            return
        if not isinstance(new, (int, float)) or isinstance(new, bool) or old is None:
            return
        d = DIRECTION.get((diag.root_cause_type, a.param))
        if d:
            check("调整方向", (new - old) * d > 0, f"{old} → {new}，该诊断下只能{'调大' if d > 0 else '调小'}")
        typ = env.typical_params(rat).get(a.param)
        toward_typical = typ is not None and min(old, typ) - 1e-9 <= new <= max(old, typ) + 1e-9
        step = pol.max_step.get(a.param)
        if is_revert:
            check("步长", True, f"{old} → {new}，等于变更日志里的旧值，属于恢复")
        elif toward_typical:
            check("步长", True, f"{old} → {new}，向典型值 {typ} 靠拢且不越过，属于恢复")
        elif step is not None:
            check("步长", abs(new - old) <= step + 1e-9, f"{old} → {new}，既不是恢复旧值也不是回到典型值，单次最多调 {step}")
        else:
            check("步长", False, f"{a.param} 只允许恢复到旧值")

    def _check_neighbor(self, env, a: Action, rat: str, configured: list[str], check):
        if not check("目标小区存在", bool(a.target) and env.has_cell(a.target), str(a.target)):
            return
        check("同制式", env.topology.loc[a.target].rat == rat and a.target != a.cell_id, f"{a.target}")
        check("确有变化", a.target not in configured, "已经是邻区" if a.target in configured else "尚未配置")
        near = [r["cell_id"] for r in env.nearby_cells(a.cell_id, self.policy.neighbor_rank_limit)]
        cosite = env.cosite_cells(a.cell_id)
        removed = self._logged_removed(env, a.cell_id, a.target)
        check("邻区合理", a.target in near or a.target in cosite or removed,
              "近期被删除的邻区" if removed else ("规划上的近邻" if a.target in near or a.target in cosite else
                                         f"不在规划上最近的 {self.policy.neighbor_rank_limit} 个邻区内，也不是近期被删除的"))

    def _check_reset(self, env, a: Action, check):
        pol = self.policy
        r = tools.get_kpi_summary(env, [a.cell_id], 3)["cells"][0]
        cur, base = r["current"].get("users"), r["baseline"].get("users")
        idle = cur is not None and base and cur <= pol.reset_max_traffic_ratio * base
        check("复位不打断业务", bool(idle), f"最近 3 小时平均用户数 {cur}，基线 {base}，要求低于基线的 {pol.reset_max_traffic_ratio:.0%}")
        again = [j for j in self._recent(env, 24) if j["cell_id"] == a.cell_id and j["kind"] == "reset_cell"]
        check("不重复复位", not again, "24 小时内已复位过" if again else "24 小时内未复位")
