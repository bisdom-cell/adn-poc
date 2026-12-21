"""故障库：注入、真值标签、标准处置方案、是否已修复的判定。

三类故障：
- config   配置类（误操作/脚本错误），可通过参数下发修复 → L4 闭环的主战场
- physical 物理类（硬件、传输、外部干扰），参数修不好，正确动作是派单 → 考验 Agent 知道“不该动参数”
- traffic  话务类（突发话务），可通过负载均衡等参数缓解

FAULT_TYPES 是 Agent 侧已经“学过”的 13 类（根因分类表、规则、提示词、知识库都覆盖）。
UNSEEN_FAULT_TYPES 是第 4 步评测用的“没见过的故障”：只存在于仿真世界里，Agent 侧没有任何针对它们的
规则、提示词或知识库条目，用来考察系统遇到分类表之外的问题时的表现。缺省生成数据时不会出现。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from .simulator import CIO_HO_DEADBAND_DB, NetworkSimulator

HUMAN_OPS = ("ops_zhang", "ops_li", "ops_wang", "batch_script", "noc_night")


@dataclass
class FaultType:
    name: str
    title: str
    category: str
    auto_fixable: bool
    rats: tuple
    root_cause: str
    symptoms: str
    inject: Callable
    remediation: Callable
    resolved: Callable
    end: Callable | None = None
    accept: tuple = ()     # 分类表里没有这一类时，诊断成哪些类别算指对了方向（只对没见过的故障有意义）
    handler: str = ""      # 期望由谁修好：auto（闭环自动）/ field（派单现场）/ human（转人工）；缺省按 auto_fixable 推断


def _op(rng):
    return str(rng.choice(HUMAN_OPS))


def _site_cells(sim, cell_id):
    c = sim.cell(cell_id)
    return [o.cell_id for o in sim.topo.cells.values() if o.site_id == c.site_id and o.rat == c.rat]


def _other_site_geo(sim, cell_id):
    c = sim.cell(cell_id)
    return [n for n in sim.topo.geo_neighbors[cell_id] if sim.cell(n).site_id != c.site_id]


# ---------------------------------------------------------------- config 类
def _inj_overshoot(sim, cid, rng):
    old = sim.cell(cid).params["e_tilt_deg"]
    new = max(0.0, old - float(rng.integers(4, 7)))
    sim.apply_cm_change(cid, "e_tilt_deg", new, _op(rng), "覆盖补强")
    return dict(old=old, new=new)


def _inj_power(sim, cid, rng):
    old = sim.cell(cid).params["tx_power_dbm"]
    new = max(30.0, old - float(rng.integers(6, 9)))
    sim.apply_cm_change(cid, "tx_power_dbm", new, _op(rng), "节能试验")
    return dict(old=old, new=new)


def _inj_missing_nb(sim, cid, rng):
    removed = _other_site_geo(sim, cid)[:3]
    op = _op(rng)
    for n in removed:
        sim.remove_neighbor(cid, n, op, "邻区清理脚本")
    return dict(removed=removed)


def _inj_ho_late(sim, cid, rng):
    old = sim.cell(cid).params["a3_offset_db"]
    new = float(rng.choice([8.0, 9.0, 10.0]))
    sim.apply_cm_change(cid, "a3_offset_db", new, _op(rng), "切换参数模板导入")
    return dict(old=old, new=new)


def _inj_pingpong(sim, cid, rng):
    p = sim.cell(cid).params
    old = dict(a3_offset_db=p["a3_offset_db"], hysteresis_db=p["hysteresis_db"])
    op = _op(rng)
    sim.apply_cm_change(cid, "a3_offset_db", -1.0, op, "切换参数模板导入")
    sim.apply_cm_change(cid, "hysteresis_db", 0.0, op, "切换参数模板导入")
    return dict(old=old)


def _inj_pci(sim, cid, rng):
    victim = _other_site_geo(sim, cid)[0]
    old = sim.cell(cid).params["pci"]
    new = sim.cell(victim).params["pci"]
    sim.apply_cm_change(cid, "pci", new, _op(rng), "PCI 重规划")
    return dict(old=old, new=new, conflict_with=victim)


def _pci_ok(sim, cid, info):
    me = sim.cell(cid).params["pci"]
    return all(sim.cell(n).params.get("pci") != me for n in sim.topo.geo_neighbors[cid])


# ---------------------------------------------------------------- traffic 类
def _inj_congestion(sim, cid, rng):
    mult = float(rng.uniform(2.6, 3.2))
    sim.phys[cid]["traffic_mult"] = mult
    return dict(traffic_mult=mult, mlb_before=sim.cell(cid).params["mlb_enabled"])


def _end_congestion(sim, cid, info):
    sim.phys[cid].pop("traffic_mult", None)


# ---------------------------------------------------------------- physical 类
def _set_phys(key, value, alarm=None, scope="cell"):
    def inj(sim, cid, rng):
        cells = _site_cells(sim, cid) if scope == "node" else [cid]
        v = value(rng) if callable(value) else value
        for c in cells:
            sim.phys[c][key] = v
            if alarm:
                sim.raise_alarm(c, alarm[0], alarm[1])
        return dict(key=key, value=v, affected_cells=cells)
    return inj


def _clear_phys(alarms=()):
    def end(sim, cid, info):
        for c in info["affected_cells"]:
            sim.phys[c].pop(info["key"], None)
            for a in alarms:
                sim.clear_alarm(c, a)
    return end


def _phys_gone(sim, cid, info):
    return all(info["key"] not in sim.phys[c] for c in info["affected_cells"])


def _ticket(team):
    return lambda sim, cid, info: dict(type="ticket", team=team)


FAULT_TYPES: dict[str, FaultType] = {f.name: f for f in [
    FaultType("overshoot", "越区覆盖（下倾角过小）", "config", True, ("LTE", "NR", "UMTS"),
              "下倾角被误调小，覆盖越区，对周边小区形成重叠干扰",
              "本小区话务与远端掉线上升；周边多个小区 CQI/SINR 下降、掉线率上升",
              _inj_overshoot,
              lambda sim, cid, i: dict(type="cm_change", changes=[dict(cell_id=cid, param="e_tilt_deg", value=i["old"])]),
              lambda sim, cid, i: sim.cell(cid).params["e_tilt_deg"] >= i["old"] - 1),
    FaultType("tx_power_drop", "发射功率被降低（弱覆盖）", "config", True, ("LTE", "NR", "UMTS", "GSM"),
              "最大发射功率被误降，形成弱覆盖",
              "RRC 建立成功率下降，话务被邻区吸收，边缘掉线上升",
              _inj_power,
              lambda sim, cid, i: dict(type="cm_change", changes=[dict(cell_id=cid, param="tx_power_dbm", value=i["old"])]),
              lambda sim, cid, i: sim.cell(cid).params["tx_power_dbm"] >= i["old"] - 1),
    FaultType("missing_neighbor", "邻区漏配", "config", True, ("LTE", "NR", "UMTS", "GSM"),
              "主要邻区关系被删除，用户无法及时切换",
              "切换尝试次数明显下降、掉线率上升（切不出去导致掉话）",
              _inj_missing_nb,
              lambda sim, cid, i: dict(type="cm_change", changes=[dict(cell_id=cid, param="neighbor_add", value=n) for n in i["removed"]]),
              lambda sim, cid, i: all(n in sim.cell(cid).neighbors for n in i["removed"])),
    FaultType("ho_late", "切换门限过高（切换过晚）", "config", True, ("LTE", "NR"),
              "A3 偏置被设得过大，切换过晚导致无线链路失败",
              "切换成功率下降、掉线率明显上升，切换次数略降",
              _inj_ho_late,
              lambda sim, cid, i: dict(type="cm_change", changes=[dict(cell_id=cid, param="a3_offset_db", value=i["old"])]),
              lambda sim, cid, i: abs(sim.cell(cid).params["a3_offset_db"] - i["old"]) <= 1.5),
    FaultType("ho_pingpong", "切换门限过低（乒乓切换）", "config", True, ("LTE", "NR"),
              "A3 偏置和迟滞过小，产生乒乓切换",
              "切换次数成倍上升、切换成功率下降",
              _inj_pingpong,
              lambda sim, cid, i: dict(type="cm_change", changes=[dict(cell_id=cid, param=k, value=v) for k, v in i["old"].items()]),
              lambda sim, cid, i: sim.cell(cid).params["a3_offset_db"] + sim.cell(cid).params["hysteresis_db"] >= 2.5),
    FaultType("pci_conflict", "PCI 冲突", "config", True, ("LTE", "NR"),
              "PCI 与相邻小区相同，切换和同步出错",
              "本小区与冲突邻区的切换成功率骤降，掉线上升",
              _inj_pci,
              lambda sim, cid, i: dict(type="cm_change", changes=[dict(cell_id=cid, param="pci", value=i["old"])]),
              _pci_ok),
    FaultType("congestion", "突发话务拥塞", "traffic", True, ("LTE", "NR"),
              "突发大话务（活动、集会）且负载均衡未开启",
              "PRB 利用率接近 100%，RRC 拒绝上升，用户速率骤降",
              _inj_congestion,
              lambda sim, cid, i: dict(type="cm_change", changes=[dict(cell_id=cid, param="mlb_enabled", value=True)]),
              lambda sim, cid, i: bool(sim.cell(cid).params["mlb_enabled"]) or "traffic_mult" not in sim.phys[cid],
              _end_congestion),
    FaultType("ul_interference", "上行外部干扰", "physical", False, ("LTE", "NR", "UMTS", "GSM"),
              "外部干扰源抬升上行底噪",
              "上行底噪抬升 8dB 以上，RRC 成功率下降、掉线上升、上行速率下降，无告警",
              _set_phys("ul_extra_db", lambda rng: round(float(rng.uniform(9, 15)), 1)),
              _ticket("interference_hunting"), _phys_gone, _clear_phys()),
    FaultType("transport_flap", "传输链路闪断", "physical", False, ("LTE", "NR", "UMTS", "GSM"),
              "基站回传链路间歇性中断",
              "同一基站所有小区间歇性不可用，传输告警反复产生/清除，接入和掉线同时恶化",
              _set_phys("flap", 1.0, scope="node"),
              _ticket("transport"), _phys_gone, _clear_phys()),
    FaultType("rf_unit_failure", "射频单元故障", "physical", False, ("LTE", "NR", "UMTS", "GSM"),
              "RRU/射频单元硬件故障导致小区退服",
              "小区不可用，射频和小区不可用告警，周边小区负荷上升",
              _set_phys("hw_down", 1.0, alarm=("RF_UNIT_FAILURE", "critical")),
              _ticket("field_maintenance"), _phys_gone, _clear_phys(("RF_UNIT_FAILURE",))),
    FaultType("vswr", "天馈驻波比异常", "physical", False, ("LTE", "NR", "UMTS", "GSM"),
              "天馈系统驻波比超标，有效发射功率下降",
              "驻波告警，覆盖收缩，RRC 成功率下降",
              _set_phys("vswr_db", 4.0, alarm=("VSWR_HIGH", "major")),
              _ticket("field_maintenance"), _phys_gone, _clear_phys(("VSWR_HIGH",))),
    FaultType("sleeping_cell", "睡眠小区", "physical", True, ("LTE", "NR", "UMTS"),
              "小区软件挂死，状态显示正常但不吸收话务",
              "无任何告警、可用率 100%，但业务量骤降接近 0",
              _set_phys("sleeping", 1.0),
              lambda sim, cid, i: dict(type="action", action="reset_cell", cell_id=cid),
              _phys_gone, _clear_phys()),
    FaultType("sync_loss", "GNSS 时钟失步", "physical", False, ("NR",),
              "TDD 基站 GNSS 失步，产生上下行交叉干扰",
              "同步告警，本站及周边 NR 小区 SINR 下降、上行底噪抬升",
              _set_phys("sync_loss", 1.0, alarm=("SYNC_LOSS", "critical"), scope="node"),
              _ticket("field_maintenance"), _phys_gone, _clear_phys(("SYNC_LOSS",))),
]}


# ---------------------------------------------------------------- 没见过的故障（第 4 步评测用）
def _inj_locked(sim, cid, rng):
    old = sim.cell(cid).params["admin_state"]
    sim.apply_cm_change(cid, "admin_state", "LOCKED", _op(rng), "基站割接")
    return dict(old=old, new="LOCKED")


def _inj_cio(sim, cid, rng):
    old = sim.cell(cid).params["cio_db"]
    new = float(rng.choice([8.0, 9.0]))
    sim.apply_cm_change(cid, "cio_db", new, _op(rng), "负荷均衡优化")
    return dict(old=old, new=new)


UNSEEN_FAULT_TYPES: dict[str, FaultType] = {f.name: f for f in [
    FaultType("cell_locked", "小区闭塞后忘记解闭", "config", False, ("LTE", "NR", "UMTS", "GSM"),
              "割接或维护时把小区闭塞，事后没有解闭塞",
              "小区可用率为 0、没有话务，但没有任何硬件告警；管理状态是闭塞，变更日志里有一次管理状态变更",
              _inj_locked,
              lambda sim, cid, i: dict(type="cm_change", changes=[dict(cell_id=cid, param="admin_state", value="UNLOCKED")]),
              lambda sim, cid, i: sim.cell(cid).params["admin_state"] == "UNLOCKED",
              # 自动解闭塞不在安全门的白名单里（小区可能正在施工），正确的处置是指出原因、转人工确认
              accept=("other_config",), handler="human"),
    FaultType("cio_misconfig", "小区个体偏置配置过大", "config", True, ("LTE", "NR"),
              "小区个体偏置被误设成很大的正值，用户被粘在本小区，切换过晚",
              "切换成功率下降、掉线率上升、话务量上升约四成；A3 偏置和迟滞本身是正常值",
              _inj_cio,
              lambda sim, cid, i: dict(type="cm_change", changes=[dict(cell_id=cid, param="cio_db", value=i["old"])]),
              lambda sim, cid, i: abs(sim.cell(cid).params["cio_db"]) <= CIO_HO_DEADBAND_DB,
              accept=("other_config",), handler="auto"),
    FaultType("backhaul_congestion", "回传带宽受限", "physical", False, ("LTE", "NR"),
              "基站回传链路带宽被限制（例如微波链路降速、限速配置错误）",
              "同站所有小区用户速率大幅下降，PRB 利用率不升反降；CQI、接入、掉线都正常，没有告警和变更",
              _set_phys("bh_limit", lambda rng: round(float(rng.uniform(0.15, 0.3)), 2), scope="node"),
              _ticket("transport"), _phys_gone, _clear_phys(),
              accept=("transport_flap",), handler="field"),
]}

ALL_FAULT_TYPES: dict[str, FaultType] = {**FAULT_TYPES, **UNSEEN_FAULT_TYPES}


def expected_handler(ft: FaultType) -> str:
    return ft.handler or ("auto" if ft.auto_fixable else "field")


def inject_fault(sim: NetworkSimulator, ftype: str, cell_id: str, rng, duration_steps: int | None = None) -> dict:
    """立即在仿真器当前时刻注入故障，返回真值标签。"""
    ft = ALL_FAULT_TYPES[ftype]
    c = sim.cell(cell_id)
    if c.rat not in ft.rats:
        raise ValueError(f"{ftype} not applicable to {c.rat}")
    info = ft.inject(sim, cell_id, rng)
    fid = f"F{len(sim.faults) + 1:03d}"
    rec = dict(fault_id=fid, type=ftype, title=ft.title, category=ft.category, auto_fixable=ft.auto_fixable,
               cell_id=cell_id, vendor=c.vendor, rat=c.rat,
               affected_cells=info.get("affected_cells", [cell_id]),
               start_utc=sim.now.isoformat(), end_utc=None,
               root_cause=ft.root_cause, expected_symptoms=ft.symptoms,
               remediation=ft.remediation(sim, cell_id, info), info=info,
               unseen=ftype in UNSEEN_FAULT_TYPES, accept_types=list(ft.accept),
               expected_handler=expected_handler(ft), tags=[])
    sim.faults[fid] = rec
    if duration_steps and ft.end:
        sim.schedule(sim.t + duration_steps, lambda s, fid=fid: end_fault(s, fid))
    return rec


def end_fault(sim: NetworkSimulator, fault_id: str):
    """物理/话务类故障结束（例如现场处理完毕、活动散场）。"""
    rec = sim.faults[fault_id]
    ft = ALL_FAULT_TYPES[rec["type"]]
    if ft.end and rec["end_utc"] is None:
        ft.end(sim, rec["cell_id"], rec["info"])
        rec["end_utc"] = sim.now.isoformat()


def fault_resolved(sim: NetworkSimulator, fault_id: str) -> bool:
    rec = sim.faults[fault_id]
    return ALL_FAULT_TYPES[rec["type"]].resolved(sim, rec["cell_id"], rec["info"])
