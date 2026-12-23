"""流程开关和处置路由（第 5 步）。

第 4 步的评测说明，诊断已经不是短板，短板在诊断之后的流程。这里把流程上的改动集中成几个开关：

- program_routing        被安全门拒绝之后转给谁，由程序决定，不由模型决定。
- multi_cause            一个事件允许报多个独立根因，各出各的方案、各过各的安全门、各自验证。
- reopen_history         立案时，把本区域最近的处置记录（系统自己的工单和下发记录）交给诊断。
- verify_snapshot        验证时不把动作之前就已经存在的异常算作“新增”。
- late_alarm_rediagnosis 已经转人工的事件，之后才看到新的告警时重新诊断一次。

第 6 步加了一个开关：

- verify_attribution     验证时，动作目标以外的小区上还在的、新出的异常，先分清是不是这次动作带来的。
                         能证明无关的另外立案，原来的动作保留；证明不了的照旧回滚。判断规则见 own_fault_signature
                         和 independent_cause：模型的诊断只是证据之一，保留还是回滚由这里的确定性规则决定。

第 7 步修的是第 6 步的评测暴露的两处问题（一次真正的副作用被判成与动作无关而保留；补回滚误撤了正确的修复）：

- onset_check            判断“与本次动作无关”时，逐个小区核对异常开始的时间（onset 模块）。正好从下发那一刻开始的，
                         不能用别的原因来解释；下发之前就已经是这样的，单凭时间就能排除这次动作，不需要诊断。
                         小区自己也有问题时，那个问题解释不了的指标（beyond_signature）同样要核对。
- probation_by_cell      观察期跟到那些小区自己恢复为止。另案的工单被退回，说明的是故障类型判错了，不等于异常
                         是本次动作造成的；另案正常结束，也不等于每个小区都好了。验证通过、但周边新出现了轻微异常的，
                         也跟着看：副作用过几个小时才出现时，验证那一刻看着就是这样。
- trial_rollback         因为周边异常而回滚是一次试验：回滚之后周边没有好转，说明不是这次动作造成的，把原来的修复
                         重新下发（每个案最多试一次，重新过安全门、重新验证）。分不清是回滚还是别的处置起了作用时，
                         也重新下发再看一次，再变差就撤掉。

第 8 步减少的是误回滚。原则：下发有没有好处、有没有坏处，各看各的证据；没有恢复不等于改错了。

- keep_proven_fix        本案的症状没有恢复，但数据上看得见这次下发有好处（merit 模块：该好转的曲线在下发那一刻明显好转；
                         日志里查得到是谁改错的，可以少看到一些，但只有日志不算），也没有小区从下发那一刻变差：
                         保留修复，以“参数已纠正，症状另有原因”结案，仍然异常的小区放回检测，重新诊断。
- check_preexisting      立案时周边就异常的小区不算本次新增，但如果正好从下发那一刻又变差了，照样算副作用。
- watch_reapplied        回滚时好转过、分不清是谁的作用而重新下发的，验证通过之后继续跟着看，再变差就撤掉，不再试。
- forgive_exonerated     试验证明与下发无关的回滚，不计入安全门的回滚熔断。
- keep_by_cause          负载均衡和“部分改善”不再单靠异常分决定保留：周边的异常和别的动作一样先归因，说不清来历又不轻微的，
                         回滚一次作为试验。负载均衡之后周边只有速率下降的，是把话务分过去的正常结果，仍按原来的分数上限。
- finer_evidence         两条更细的证据：话务接近零、可用率却正常的小区是它自己睡死了，别的小区调参数造成不了；工单系统里
                         同一时刻处理完的现场工单，也会让小区好转，不能都算成回滚的作用。

第 9 步改的是第 8 步的评测在自己身上查出来的三处问题，都在第 8 步的规则里面：

- own_correction         “同一时刻这个小区自己的参数也被别人改过，分不清是谁的作用”（finer_evidence）不再把本次下发要纠正的
                         那次改动算进去：误改发生不到半小时就被修掉时，那条日志正是改对了的旁证，不是干扰。
- strict_leftovers       拿掉 keep_by_cause 里的一条子规则：归因不成立、但剩下说不清来历的异常都很轻微时先保留、跟着看。
                         评测里它用了 5 次，5 次都是真的副作用，每次多留 6 小时。
- flat_is_unrelated      回滚试验下结论时，回滚之后看不到周边有好转（减轻的比例和零分不开，并且数据足以排除“好了一半以上”）
                         也按“与本次下发无关”处理，把修复重新下发。以前要数据多到能排除“好转三成以上”才算无关，轻微的异常
                         达不到这个要求，试验没有结论，一个验证通过的修复就一直撤着。

缺省全部打开。FlowPolicy.step8() 关掉第 9 步的开关，FlowPolicy.step7() 再关掉第 8 步的，FlowPolicy.step6() 再关掉第 7 步的
三个，FlowPolicy.step5() 再关掉第 6 步的，FlowPolicy.step4() 全部关掉，行为分别与第 8、7、6、5、4 步逐条一致，用来在同一份
数据上做前后对比。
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


_STEP9_OFF = dict(own_correction=False, strict_leftovers=False, flat_is_unrelated=False)
_STEP8_OFF = dict(keep_proven_fix=False, check_preexisting=False, watch_reapplied=False, forgive_exonerated=False,
                  keep_by_cause=False, finer_evidence=False, **_STEP9_OFF)
_STEP7_OFF = dict(onset_check=False, probation_by_cell=False, trial_rollback=False, **_STEP8_OFF)


@dataclass(frozen=True)
class FlowPolicy:
    program_routing: bool = True
    multi_cause: bool = True
    reopen_history: bool = True
    verify_snapshot: bool = True
    late_alarm_rediagnosis: bool = True
    history_hours: float = 96.0        # 往前看多久的处置记录
    max_rediagnoses: int = 1           # 每个事件最多因为迟到的告警重新诊断几次
    # ---- 第 6 步
    verify_attribution: bool = True    # 验证时先分清：动作目标之外的异常是不是这次动作带来的
    max_attribution_incidents: int = 2  # 一次验证最多为周边的异常另行诊断几个事件；再多就按解释不了处理
    # ---- 第 7 步（都建立在验证归因之上，verify_attribution 关掉时不起作用）
    onset_check: bool = True           # 逐个小区核对异常是不是正好从下发那一刻开始的
    probation_by_cell: bool = True     # 观察期看那些小区自己有没有恢复，不看另案工单的结局
    trial_rollback: bool = True        # 因为周边异常而回滚之后再看一轮：周边没有好转，就把原来的修复重新下发
    # ---- 第 8 步（都建立在第 7 步之上，第 7 步的三个开关有一个关掉时不起作用）
    keep_proven_fix: bool = True       # 症状没有恢复，但能证明改的是真实的错误：保留，症状另行诊断
    check_preexisting: bool = True     # 立案前就异常的周边小区，也核对是不是从下发那一刻又变差
    watch_reapplied: bool = True       # 重新下发并验证通过之后，回滚时好转过的小区继续跟着看
    forgive_exonerated: bool = True    # 试验证明与下发无关的回滚，不计入回滚熔断
    keep_by_cause: bool = True         # 负载均衡和“部分改善”：周边的异常同样先归因，再决定保留还是回滚
    finer_evidence: bool = True        # 睡死的小区算“自己出了问题”；同一时刻处理完的现场工单也算“别的处置”
    # ---- 第 9 步（改的是第 8 步的规则，第 8 步对应的开关关掉时不起作用）
    own_correction: bool = True        # 本次下发要纠正的那次改动，不算“同一时刻别人也改过这个小区”
    strict_leftovers: bool = True      # 归因不成立时，不再因为剩下的异常轻微就先保留
    flat_is_unrelated: bool = True     # 回滚试验：回滚之后看不到好转，也按与下发无关处理，重新下发

    @classmethod
    def step4(cls) -> "FlowPolicy":
        return cls(False, False, False, False, False, verify_attribution=False, **_STEP7_OFF)

    @classmethod
    def step5(cls) -> "FlowPolicy":
        """第 5 步的流程：关掉第 6 步的验证归因和第 7 步的三个开关。"""
        return cls(verify_attribution=False, **_STEP7_OFF)

    @classmethod
    def step6(cls) -> "FlowPolicy":
        """第 6 步的流程：再关掉第 7 步的三个开关。"""
        return cls(**_STEP7_OFF)

    @classmethod
    def step7(cls) -> "FlowPolicy":
        """第 7 步的流程：只关掉第 8 步的开关。"""
        return cls(**_STEP8_OFF)

    @classmethod
    def step8(cls) -> "FlowPolicy":
        """第 8 步的流程：只关掉第 9 步的开关。"""
        return cls(**_STEP9_OFF)

    def on8(self, name: str) -> bool:
        """第 8 步的某个开关是不是起作用：它自己打开，并且第 6、7 步的开关都开着。"""
        return bool(getattr(self, name) and self.verify_attribution and self.onset_check and self.probation_by_cell
                    and self.trial_rollback)

    def on9(self, name: str) -> bool:
        """第 9 步的某个开关是不是起作用：它自己打开，并且它修改的那条规则也开着（回滚试验是第 7 步的，另外两条是第 8 步的）。"""
        base = {"own_correction": "finer_evidence", "strict_leftovers": "keep_by_cause", "flat_is_unrelated": "trial_rollback"}[name]
        return bool(getattr(self, name) and self.on8(base))

    def any(self) -> bool:
        return any((self.program_routing, self.multi_cause, self.reopen_history, self.verify_snapshot,
                    self.late_alarm_rediagnosis, self.verify_attribution))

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


# ---------------------------------------------------------------- 第 6 步：验证归因
# 上行底噪抬升到这个幅度，说明小区自己受到了外部干扰（或时钟失步的交叉干扰）。对别的小区调参数只会通过话务
# 的重新分布影响上行，量级是 1 到 3 dB。门限和规则诊断器判上行干扰用的一致；现网要按实际的底噪分布校准
UL_NOISE_RISE_DB = 5.0
# 这些参数会改变小区之间的话务分布：调整之后周边小区变得拥塞，可能就是这次调整造成的
LOAD_SHIFTING_PARAMS = frozenset({"mlb_enabled", "e_tilt_deg", "tx_power_dbm", "a3_offset_db", "hysteresis_db",
                                  "cio_db", "ttt_ms"})


# 平均用户数降到基线的这个比例以下，算“几乎没有话务”。和规则诊断器判睡眠小区用的一致
IDLE_USERS_RATIO = 0.15


def own_fault_signature(kpis: dict[str, dict], idle: bool = False) -> str | None:
    """这个小区现在的异常里，有没有“只能是它自己出了问题”的症状。有就返回一句说明，没有返回 None。

    kpis 是这个小区当前异常的指标：{指标: {current, baseline, ...}}。目前认三种症状，它们不在任何一种
    参数调整的影响范围里（安全门的参数白名单不含管理状态，所以闭环不可能把别的小区弄退服）：
    - 可用率下降：小区自己退服或者间歇性中断（硬件、传输、被闭塞）。
    - 上行底噪大幅抬升：外部干扰或时钟失步。
    - 可用率正常、话务却几乎归零（第 8 步新增，idle=True 时才认）：小区睡死了。别的小区调参数会让话务此消彼长，
      但不会让一个正常的小区一个用户都接不到。
    有这种症状的小区，接入、掉线、速率跟着变差是它的后果，整个小区都按“另有原因”处理。
    """
    a = kpis.get("availability")
    if a is not None and a["current"] < a["baseline"]:
        return f"可用率从 {a['baseline']:.1%} 降到 {a['current']:.1%}"
    u = kpis.get("ul_noise")
    if u is not None and u["current"] - u["baseline"] >= UL_NOISE_RISE_DB:
        return f"上行底噪抬升 {u['current'] - u['baseline']:.1f} dB"
    if idle and is_idle(kpis):
        n = kpis["users"]
        return f"平均用户数从 {n['baseline']:.1f} 降到 {n['current']:.1f}、可用率却正常，是它自己睡死了"
    return None


def is_idle(kpis: dict[str, dict]) -> bool:
    n = kpis.get("users")
    return n is not None and n["baseline"] > 0 and n["current"] <= IDLE_USERS_RATIO * n["baseline"]


def beyond_signature(kpis: dict[str, dict], idle: bool = False) -> dict[str, dict]:
    """小区带着 own_fault_signature 的症状时，那个症状解释不了的异常指标（第 7 步）。

    可用率下降影响整个小区，什么都解释得了，小区睡死了也一样。上行底噪抬升解释不了 CQI：它是终端测下行信号得到的，
    和上行干扰无关。同一个小区上叠了两件事时（它自己受了上行干扰，同时又被本次动作带坏了下行），靠这个分得开。
    """
    a = kpis.get("availability")
    if (a is not None and a["current"] < a["baseline"]) or (idle and is_idle(kpis)):
        return {}
    return {k: v for k, v in kpis.items() if k == "cqi"}


def independent_cause(finding: Diagnosis, writes: list[Action], min_confidence: float = 0.7,
                      protected_operators: tuple[str, ...] = ("adn-agent",)) -> tuple[bool, str]:
    """验证时在动作目标之外发现了异常，另行诊断得到 finding。它能不能证明这些异常与本次动作（writes）无关。

    返回 (能不能, 原因)。要同时满足：是一个确定的根因、置信度达到自动下发的门槛、根因不在刚改过的小区上、
    指出的肇事变更不是闭环自己的下发，并且这类根因不是本次动作可能带出来的：
    - 刚改过 PCI，周边诊断出 PCI 冲突：按本次动作的副作用处理，不管诊断把根因指给了谁。
    - 刚做过会搬移话务的调整（负载均衡、功率、下倾角、切换参数），周边诊断出拥塞：同样按副作用处理。
    任何一条不满足都返回 False：解释不了的，交回原来的规则（通常是回滚）。
    """
    t = finding.root_cause_type
    name = ROOT_CAUSES.get(t, (t,))[0]
    targets = {a.cell_id for a in writes}
    where = f"{name}（{t}）@ {finding.root_cause_cell or '-'}，置信度 {finding.confidence}"
    if t in ("unknown", "no_fault"):
        return False, f"另行诊断没有找到原因（{where}）"
    if finding.confidence < min_confidence:
        return False, f"另行诊断的置信度不够（{where}，门槛 {min_confidence}）"
    if finding.root_cause_cell in targets:
        return False, f"另行诊断把根因指回了刚修改过的小区（{where}）"
    cited = finding.cited_change or {}
    if cited and (cited.get("operator") in protected_operators or cited.get("cell_id") in targets):
        return False, f"另行诊断指出的肇事变更就是闭环自己的下发（{where}）"
    params = {a.param for a in writes if a.kind == "set_param"}
    if t == "pci_conflict" and "pci" in params:
        return False, f"刚修改过 PCI，周边出现的 PCI 冲突按本次动作的副作用处理（{where}）"
    if t == "congestion" and params & LOAD_SHIFTING_PARAMS:
        return False, f"刚做过会搬移话务的调整，周边出现的拥塞按本次动作的副作用处理（{where}）"
    return True, f"另行诊断为{where}，根因不在本次修改的小区上"
