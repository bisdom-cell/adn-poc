"""流程开关和处置路由（第 5 步）。

第 4 步的评测说明，诊断已经不是短板，短板在诊断之后的流程。这里把流程上的改动集中成几个开关：

- program_routing        被安全门拒绝之后转给谁，由程序决定，不由模型决定。
- multi_cause            一个事件允许报多个独立根因，各出各的方案、各过各的安全门、各自验证。
- reopen_history         立案时，把本区域最近的处置记录（系统自己的工单和下发记录）交给诊断。
- verify_snapshot        验证时不把动作之前就已经存在的异常算作“新增”。
- late_alarm_rediagnosis 已经转人工的事件，之后才看到新的告警时重新诊断一次。

缺省全部打开。FlowPolicy.step4() 全部关掉，行为与第 4 步完全一致，用来在同一份数据上做前后对比。
安全门本身的两条新规则在 safety.SafetyPolicy 里，对应的关法是 SafetyPolicy.step4()。

这个模块里的函数都是确定性的，不调用模型，也不读取故障真值。
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

from .agent.schema import ROOT_CAUSES, TICKET_TEAM, Action, Diagnosis, Plan, category_of
from .safety import WRITE_KINDS, Verdict

HUMAN_TEAM = "optimization"

# 安全门检查分两类。下面这些是“改一下方案就能过”的：取值、步长、目标选错了。决策模型提交方案时这些检查
# 没过，把原因退给它修订。其余的检查（本站有硬件告警、置信度不够、参数不在白名单、冷却时间、
# 影响范围、总开关……）是策略：怎么改方案都过不了，退给模型只会让它去“绕”，所以不告诉模型，直接由程序转人工
REVISABLE_CHECKS = frozenset({
    "动作类型", "只动根因小区", "单个方案动作数", "动作与诊断匹配", "取值范围", "确有变化", "调整方向",
    "新 PCI 不冲突", "步长", "目标小区存在", "同制式", "邻区合理", "处理团队有效"})


@dataclass(frozen=True)
class FlowPolicy:
    program_routing: bool = True
    multi_cause: bool = True
    reopen_history: bool = True
    verify_snapshot: bool = True
    late_alarm_rediagnosis: bool = True
    history_hours: float = 96.0        # 往前看多久的处置记录
    max_rediagnoses: int = 1           # 每个事件最多因为迟到的告警重新诊断几次

    @classmethod
    def step4(cls) -> "FlowPolicy":
        return cls(False, False, False, False, False)

    def any(self) -> bool:
        return any((self.program_routing, self.multi_cause, self.reopen_history, self.verify_snapshot,
                    self.late_alarm_rediagnosis))

    def to_dict(self) -> dict:
        return asdict(self)


def revisable_reason(v: Verdict) -> str | None:
    """这个动作被拒绝的原因里，有没有“改一下方案就能过”的。有就返回那一条（退给决策模型修订），没有返回 None。

    同时还被策略拦下的动作，也只把可修订的那一条告诉模型：它把能改的改对，策略那一条照旧由程序转人工处理，
    这样附在人工单上的是一个取值正确的方案。
    """
    if v.decision != "reject":
        return None
    c = next((c for c in v.checks if not c["ok"] and c["name"] in REVISABLE_CHECKS), None)
    return f"{c['name']}：{c['detail']}" if c else None


def right_team(diag: Diagnosis, team: str | None) -> bool:
    """这张单该不该派给这个团队：人工团队总是可以；专业团队只在诊断本身是对应的物理类故障时才可以。"""
    if team == HUMAN_TEAM:
        return True
    return category_of(diag.root_cause_type) == "physical" and TICKET_TEAM.get(diag.root_cause_type) == team


@dataclass
class Disposition:
    """安全门审核之后，这一轮实际要做什么。"""
    kind: str = "tickets"            # none 无需处置 / execute 下发 / deferred 推迟 / pending_approval 等批准 / tickets 只派单
    writes: list[Action] = field(default_factory=list)      # kind == execute 时要下发的写操作
    tickets: list[Action] = field(default_factory=list)     # 要新建的工单
    existing: list[str] = field(default_factory=list)       # 已有的同类工单，并到本事件
    escalate: str = ""                                      # 非空：转人工，值是原因
    notes: list[str] = field(default_factory=list)          # 程序对方案做了什么改动
    merge_human: bool = True                                # 转人工时如果已经有人工单，并到那张单上（旧流程会再开一张）

    def ticket_teams(self, by_id: dict[str, dict] | None = None) -> list[str]:
        """这一轮之后，本事件挂着哪些团队的单（评测用）。"""
        teams = [a.team for a in self.tickets]
        teams += [(by_id or {}).get(t, {}).get("team", HUMAN_TEAM) for t in self.existing]
        if self.escalate and not (self.merge_human and HUMAN_TEAM in teams):
            teams.append(HUMAN_TEAM)
        return teams


def _dup_ticket_id(v: Verdict) -> str | None:
    if v.action.kind == "create_ticket" and v.decision != "approve" and ("重复工单" in v.reason or "同类工单" in v.reason):
        return v.reason.split()[-1]
    return None


def _why_rejected(writes: list[Verdict]) -> str:
    return "；".join(f"{v.action.describe()}（{v.reason}）" for v in writes if v.decision == "reject")


def legacy_disposition(verdicts: list[Verdict]) -> Disposition:
    """第 4 步的流程在第一轮会做什么。与 ClosedLoop._act_legacy 的分支一一对应，只用于离线评测
    （闭环里旧流程仍然走原来的代码）。"""
    if not verdicts:
        return Disposition(kind="none")
    writes = [v for v in verdicts if v.action.kind in WRITE_KINDS]
    d = Disposition(merge_human=False)
    if writes and all(v.decision == "approve" for v in writes):
        d.kind, d.writes = "execute", [v.action for v in writes]
    elif writes and any(v.decision == "reject" for v in writes):
        d.escalate = f"安全门拒绝自动处置：{_why_rejected(writes)}"
    elif writes and any(v.decision == "defer" for v in writes):
        d.kind = "deferred"
    elif writes:
        d.kind = "pending_approval"
    for v in verdicts:
        if v.action.kind != "create_ticket":
            continue
        if v.decision == "approve":
            d.tickets.append(v.action)
        elif _dup_ticket_id(v):
            d.existing.append(_dup_ticket_id(v))
    if d.kind == "tickets" and not d.escalate and not d.tickets and not d.existing:
        d.escalate = "方案里没有可执行的动作"
    return d


def route(diag: Diagnosis, plan: Plan, verdicts: list[Verdict], site_of=None) -> Disposition:
    """第 5 步的处置路由：审核结果出来之后做什么、转给谁，全部由这里决定。

    1. 派给专业团队的单，只在诊断本身是对应的物理类故障时才派；否则改为转人工，把模型的意见写进人工单。
    2. 写操作要么全部执行，要么都不执行。有一个被拒绝，就整体转给网优人工，并附上原方案和拒绝原因。
    3. 诊断是物理类、对口的单已经派出去时，方案里多余的调参建议直接丢弃，不再另外转人工。

    site_of(小区) 返回这个小区所在的站点和制式，用来合并同一个方案里给同一个站、同一个团队的重复派单
    （和安全门“没有重复工单”检查的范围一致）。不给时只合并小区完全相同的。
    """
    if not verdicts:
        return Disposition(kind="none")
    d = Disposition()
    where = site_of or (lambda cell: cell)
    opened: set[tuple] = set()
    physical = category_of(diag.root_cause_type) == "physical"
    name = ROOT_CAUSES.get(diag.root_cause_type, (diag.root_cause_type,))[0]
    rerouted: list[str] = []
    for v in verdicts:
        a = v.action
        if a.kind != "create_ticket":
            continue
        if not right_team(diag, a.team):
            d.notes.append(f"方案要派单给 {a.team}，但诊断是“{name}”，不属于该团队的专业：改为转网优人工")
            rerouted.append(f"决策模型原本建议派给 {a.team}：{a.summary or ''}"[:160])
        elif v.decision == "approve":
            key = (a.team, where(a.cell_id))
            if key not in opened:           # 同一个方案里，同一个站给同一个团队只派一张
                opened.add(key)
                d.tickets.append(a)
        elif _dup_ticket_id(v):
            d.existing.append(_dup_ticket_id(v))
    writes = [v for v in verdicts if v.action.kind in WRITE_KINDS]
    has_specialist = any(t.team != HUMAN_TEAM for t in d.tickets) or bool(d.existing)
    if writes and all(v.decision == "approve" for v in writes):
        d.kind, d.writes = "execute", [v.action for v in writes]
    elif writes and any(v.decision == "reject" for v in writes):
        if physical and has_specialist:
            d.notes.append("诊断是物理类故障，已派给对口团队；方案里的调参动作被安全门拒绝，不执行：" + _why_rejected(writes))
        else:
            d.escalate = f"安全门拒绝自动处置：{_why_rejected(writes)}"
    elif writes and any(v.decision == "defer" for v in writes):
        d.kind = "deferred"
    elif writes:
        d.kind = "pending_approval"
    if rerouted and d.kind == "tickets" and not d.escalate and not any(t.team == HUMAN_TEAM for t in d.tickets):
        d.escalate = "；".join(rerouted)
    if d.kind == "tickets" and not d.escalate and not d.tickets and not d.existing:
        d.escalate = "方案里没有可执行的动作"
    return d
