"""提示词与证据渲染。

系统提示词对所有事件完全相同（根因分类表、判别要点、注意事项都在里面），
这样服务端的前缀缓存能命中，后续事件的输入 token 大部分按缓存计费。
"""
from __future__ import annotations

from ..render import kpi_text, num, pair_text, short_time, table
from .schema import ROOT_CAUSES, TICKET_TEAM

_CATEGORY_NAME = {"config": "配置", "traffic": "话务", "software": "软件", "physical": "物理", "none": "-"}


def _cause_table() -> str:
    rows = ["| 类别代码 | 名称 | 性质 | 判别要点 |", "|---|---|---|---|"]
    for code, (name, cat, hint) in ROOT_CAUSES.items():
        rows.append(f"| {code} | {name} | {_CATEGORY_NAME[cat]} | {hint} |")
    return "\n".join(rows)


DIAGNOSER_SYSTEM = f"""你是无线网络优化专家，负责对一个“KPI 劣化事件”做根因分析。网络是 2G/3G/4G/5G、爱立信/华为/诺基亚混合组网。

## 工作方式
- 所有数值都来自工具。工具已经做好了基线对比和统计检验，你不要自己做算术，只做判断。
- KPI 的写法是“基线→当前”，括号里的 z 是偏离程度，绝对值越大越异常。时间都是 UTC。
- 排查顺序：范围（单小区、同站、成片）→ 时间（何时开始）→ 这一片最近变了什么（告警、配置变更）→ 参数是否偏离基线 → PCI 和邻区 → 结论。
- 证据已经足够时立即调用 submit_diagnosis，不要做多余的查询。证据不足时再用工具补充。
- 最后必须调用一次 submit_diagnosis，不要用文字代替。

## 根因类别
{_cause_table()}

## 容易出错的地方
1. 最严重的小区不一定是根因小区。越区覆盖的根因是下倾角被调小的小区，时钟失步的根因在有同步告警的站，PCI 冲突的根因是近期改过 PCI 的小区。
2. 日常优化变更（原因写“常规优化”，例如 ttt_ms、cio_db 调 1 dB、下倾角调 1 度）通常不是根因。变更时间和劣化开始时间对得上，并且变更的方向和幅度能解释症状，才能当作根因。
3. 风扇、温度、门禁、电源类告警（FAN_FAILURE、HIGH_TEMPERATURE、DOOR_OPEN、POWER_SUPPLY_WARN）与业务无关，不能作为证据。
4. 华为的变更日志没有旧值和原因。没有变更记录不代表参数没被改过，要看参数是否偏离同制式典型值。
5. 掉线率上升几乎在所有故障里都会出现，不能单独用来区分根因。
6. 有对应的硬件、传输、时钟告警并且症状吻合时，根因就是物理故障，即使这一片同时有参数变更。
7. root_cause_cell 填根因所在的小区。影响整站的故障（传输闪断、时钟失步）填该站的任意一个小区。
8. 本事件的小区也可能只是附近其他故障的受害者：邻站退服、睡眠或拥塞会让话务涌过来，邻区越区覆盖或时钟失步会让 CQI 下降。这时 root_cause_cell 填真正出问题的那个小区，类别按那个小区的问题来定。
9. 告警、变更、参数基线、PCI、邻区都查过，仍然没有能解释症状的异常时，不要无休止地查下去：症状明显选 unknown，症状很轻选 no_fault。

## 置信度怎么给
- 0.85 以上：有直接证据（对应的告警，或对应的参数异常、变更记录），症状吻合，时间对得上。
- 0.6 到 0.85：症状吻合，但缺少直接证据，或者时间对不上。
- 0.6 以下：只能猜测。这时选 unknown，并在 summary 里写出最可能的方向。
置信度会决定系统是否自动下发，不要虚高。"""


# ---- 第 5 步的提示词：在第 4 步的基础上补充三条。第 4 步的原文保持不动，--compat step4 时原样使用
_V2_PITFALLS = """10. 一个事件里可能叠着两个互不相关的故障，例如同站一个小区的参数被改错，另一个小区的天馈有故障。判断标准：主根因解释不了另一部分小区的症状或起始时间，而那部分小区有它自己的直接证据（自己的告警、自己的变更记录、自己的参数异常或话务突变）。这时主根因照常填，另一个填进 additional_root_causes，并用 victim_cells 说明各自波及哪些小区。只是被主根因波及的小区不要另报根因；没有直接证据、只是“可能还有别的问题”的，不要报。
11. 证据里如果有【本区域最近的处置记录】，那是系统自己的工单和下发记录。已经处理完成的故障，只有在处理完成之后的数据里仍然有它的直接证据时，才能再次作为根因；处理完成之前的数据反映的是当时的故障，不能拿来解释现在的劣化。自己调用工具时，对比窗口不要跨过处理完成的时刻。上一次的工单被专业团队退回，或者处理完成后网络没有恢复，说明上一次的结论很可能不对，要换一个方向。正在处理中的故障不需要重复上报，除非本事件有它解释不了的症状。
12. 根因是某一次配置变更造成的时候，把那一次变更填进 suspect_change（小区、参数名、时间照抄变更日志）。系统据此允许把这一次变更原样回退。"""

_V2_ANCHOR = "\n\n## 置信度怎么给"
assert DIAGNOSER_SYSTEM.count(_V2_ANCHOR) == 1
DIAGNOSER_SYSTEM_V2 = DIAGNOSER_SYSTEM.replace(_V2_ANCHOR, "\n" + _V2_PITFALLS + _V2_ANCHOR)


PLANNER_SYSTEM = f"""你是无线网络优化的决策专家。根因分析已经完成，你要给出处置方案，并调用 submit_plan 提交。

## 原则
1. 只处理根因，不做补偿。物理类故障（硬件、传输、外部干扰、时钟）用参数修不好，只能派单，不允许调任何参数。
2. 配置类故障首选“恢复”：变更日志里有旧值就恢复到旧值；没有旧值（例如华为）就恢复到同制式典型值。不要自创新的取值。
3. 只动根因小区，动作越少越好。
4. 根因不明（unknown）时不调参数，派单给 optimization 团队人工分析。no_fault 时 actions 为空数组。
5. 方案会经过确定性的安全门审核（参数白名单、取值范围、步长、影响范围、证据门槛）。被拒绝时按拒绝原因修订后重新提交；确实无法自动处理时改为派单给 optimization。

## 标准处置
| 根因 | 处置动作 |
|---|---|
| overshoot | set_param e_tilt_deg，恢复下倾角 |
| tx_power_drop | set_param tx_power_dbm，恢复功率 |
| ho_late、ho_pingpong | set_param a3_offset_db 和 hysteresis_db，哪个偏离恢复哪个 |
| pci_conflict | set_param pci：优先恢复旧值；没有旧值时从“可用 PCI”里选一个 |
| missing_neighbor | add_neighbor：把被删除的邻区逐条加回来；没有删除记录时，补上规划上最该配置而未配置的邻区 |
| congestion | set_param mlb_enabled=true |
| sleeping_cell | reset_cell |
| other_config | set_param，把那一次变更回退到变更前的旧值 |
| ul_interference | create_ticket，team={TICKET_TEAM["ul_interference"]} |
| transport_flap | create_ticket，team={TICKET_TEAM["transport_flap"]} |
| rf_unit_failure、vswr、sync_loss | create_ticket，team={TICKET_TEAM["rf_unit_failure"]} |
| unknown | create_ticket，team=optimization |

派单的 summary 要写清楚哪个站或小区、什么问题、关键证据，让接单的人不用再查一遍。"""


_P5_OLD = ("5. 方案会经过确定性的安全门审核（参数白名单、取值范围、步长、影响范围、证据门槛）。"
           "被拒绝时按拒绝原因修订后重新提交；确实无法自动处理时改为派单给 optimization。")
_P5_NEW = """5. 方案会经过确定性的安全门审核。取值、步长、目标小区这类问题会退回给你修订。被策略拦下的动作（例如本站有硬件告警、置信度不够、参数不在白名单）不会退回给你：系统会自动转给网优人工，并附上你的方案和拦截原因。所以你只需要给出正确的处置，不要为了绕开拦截而改派别的团队，也不要因为担心被拦而放弃正确的修复动作。
6. 派单给哪个团队由诊断类别决定：物理类按下表派给对口团队；其余情况需要人工时一律派给 optimization。不要为诊断结论里判定为“与本次无关”的告警派单。
7. 只处置这一条诊断结论指出的根因。事件里如果还有别的问题，会有各自的诊断结论分别处置，不要顺手处理。"""
_ROW_OLD = "| other_config | set_param，把那一次变更回退到变更前的旧值 |"
_ROW_NEW = _ROW_OLD + "\n| 其他配置类诊断，并且诊断结论里写明了“肇事变更” | 也可以 set_param 把那一次变更回退到变更前的旧值，即使这个参数不在上面的标准动作里 |"
assert PLANNER_SYSTEM.count(_P5_OLD) == 1 and PLANNER_SYSTEM.count(_ROW_OLD) == 1
PLANNER_SYSTEM_V2 = PLANNER_SYSTEM.replace(_P5_OLD, _P5_NEW).replace(_ROW_OLD, _ROW_NEW)


def _section(title: str, body: str) -> str:
    return f"【{title}】\n{body if body.strip() else '无'}"


def render_scope(ev: dict) -> str:
    sites = "、".join(f"{s}（{v['degraded']}/{v['total']} 个小区劣化）" for s, v in list(ev["sites"].items())[:10])
    more = f"，另有 {len(ev['sites']) - 10} 个站" if len(ev["sites"]) > 10 else ""
    return (f"事件 {ev['incident_id']}：{ev['rat']} 制式，检测时间 {short_time(ev['detected_at'])}，"
            f"对比窗口 {num(float(ev['window_hours']))} 小时。\n"
            f"共 {ev['n_cells']} 个小区劣化，涉及 {len(ev['sites'])} 个站：{sites}{more}。")


def render_cells(ev: dict) -> str:
    rows = [dict(cell_id=c["cell_id"], vendor=c["vendor"], score=c["score"], **{"异常KPI(基线→当前)": kpi_text(c["kpis"])})
            for c in ev["cells"]]
    out = table(rows)
    if ev.get("more_cells"):
        out += f"\n其余劣化小区：{', '.join(ev['more_cells'])}"
    return out


def render_history(ev: dict) -> str:
    """本区域最近的处置记录（闭环自己的工单和下发记录，不含任何真值）。没有记录时返回空串，不出现这一节。"""
    hist = ev.get("history") or []
    if not hist:
        return ""
    lines = []
    for h in hist:
        d = h["diagnosis"]
        parts = [f"{h['case_id']}（{short_time(h['opened_utc'])} 立案）：诊断 {d['name']}（{d['type']}）@ {d['cell'] or '-'}，"
                 f"置信度 {d['confidence']}"]
        for a in h.get("actions") or []:
            parts.append(f"{short_time(a['time_utc'])} {'下发' if a['ok'] else '下发失败'}：{a['text']}")
        for t in h.get("tickets") or []:
            st = {"open": "处理中", "work_done": f"{short_time(t['done_utc'])} 反馈已处理完成" if t.get("done_utc") else "已处理完成",
                  "returned": f"{short_time(t['done_utc']) if t.get('done_utc') else ''} 被退回（{t.get('feedback') or '不是本专业的问题'}）",
                  "closed": "已关闭"}.get(t["status"], t["status"])
            parts.append(f"工单 {t['ticket_id']} 派给 {t['team']}，{st}")
        parts.append(h["status_text"])
        lines.append("- " + "；".join(p for p in parts if p))
    out = "\n".join(lines)
    post = ev.get("post_fix") or {}
    if post.get("cells"):
        out += (f"\n最近一次处理完成（{short_time(post['since_utc'])}）之后的 KPI，只统计这之后的 {num(float(post['hours']))} 小时（基线→当前）：\n"
                + "\n".join(f"{r['cell_id']}: {pair_text(r['current'], r['baseline'])}" for r in post["cells"]))
    return _section("本区域最近的处置记录（系统自己的工单和下发记录）", out)


def render_verification(ev: dict) -> str:
    """第 6 步：本事件是验证另一个案的处置效果时，在它的动作目标之外发现的。把来历和要回答的问题告诉诊断方。
    只出现在这一种事件里，系统提示词不变，所以其他事件的输入和第 5 步完全相同。"""
    v = ev.get("verification")
    if not v:
        return ""
    recs = "；".join(f"{short_time(c['time_utc'])} {c['cell_id']} 的 {c['param']} 由 {c.get('old')} 改为 {c.get('new')}（{c.get('operator')}）"
                    for c in v.get("changes") or [])
    onsets = "；".join(f"{c} {t}" for c, t in (v.get("onsets") or {}).items())     # 第 7 步
    who = f"被修改的小区（{'、'.join(v['cells'])}）自己的指标"
    # 第 8 步：被修改的小区自己没有恢复时，也会来判断周边的异常
    so_far = (f"{who}已经恢复，而本事件的小区" if v.get("own_ok", True) else
              f"{who}没有完全恢复" + (f"，但程序核对过，那次下发改正的是一个真实的参数错误：{v['proof']}" if v.get("proof") else "")
              + "。本事件的小区")
    return _section("本事件的来历", (
        f"这些小区的异常是在验证 {v['case_id']} 的处置效果时发现的。{v['case_id']} 在 {short_time(v['acted_utc'])} 下发了："
        f"{'；'.join(v['actions'])}。" + (f"变更日志里对应的记录：{recs}。" if recs else "") +
        f"下发之后，{so_far}出现了新的异常，或者一直没有恢复。\n"
        + (f"程序按 15 分钟的粒度核对过这些异常是什么时候开始的：{onsets}。\n" if onsets else "") +
        "请判断本事件的根因。如果就是那次下发造成的（起始时间、范围和被改动的参数对得上），root_cause_cell 填被修改的小区，"
        "并把那次下发填进 suspect_change；如果是另一个独立的故障，按它自己的直接证据照常诊断。"
        "系统会根据你的结论决定保留还是回滚那次下发：证据不足时选 unknown，不要勉强归因。"))


def render_brief(ev: dict) -> str:
    """只有范围和劣化小区清单，供自主模式使用。"""
    parts = [render_scope(ev), _section("劣化小区（按严重度排序）", render_cells(ev))]
    if render_verification(ev):
        parts.insert(1, render_verification(ev))
    if render_history(ev):
        parts.append(render_history(ev))
    return "\n\n".join(parts)


def render_evidence(ev: dict) -> str:
    """标准证据包 -> 给模型看的文本。空的环节明确写“无”，让模型知道这一项查过了。"""
    parts = [render_scope(ev), _section("劣化小区（按严重度排序）", render_cells(ev))]
    if render_verification(ev):
        parts.insert(1, render_verification(ev))
    parts.append(_section("重点小区的全部 KPI（基线→当前）", "\n".join(
        f"{r['cell_id']}: {pair_text(r['current'], r['baseline'])}" for r in ev["kpi_summary"])))
    if ev.get("kpi_recent"):
        parts.append(_section(f"重点小区最近 {num(float(ev['recent_hours']))} 小时的 KPI（基线→当前；故障刚发生时比长窗口均值更能反映现状，“-”表示话务太少无法统计）",
                              "\n".join(f"{r['cell_id']}: {pair_text(r['current'], r['baseline'])}"
                                        for r in ev["kpi_recent"])))
    parts.append(_section("劣化开始时间", "\n".join(
        f"{o['cell_id']} 的 {o['kpi']}：{short_time(o['onset_utc']) if o['onset_utc'] else '未找到明确起点'}"
        for o in ev["onset"])))
    typ = ", ".join(f"{k}={num(v)}" for k, v in ev["typical_params"].items())
    parts.append(_section("重点小区当前参数", table(ev["focus_params"]) + f"\n{ev['rat']} 全网典型值：{typ}"))
    alarms = [dict(site=a["site_id"], alarm_type=a["alarm_type"], severity=a["severity"], cells=a["cells"],
                   count=a["count"], first=a["first"], last=a["last"], active=a["active"]) for a in ev["alarms"]]
    parts.append(_section("这一片的告警（近 120 小时；范围是事件内小区、同站小区和周边小区）",
                          table(alarms) if alarms else ""))
    changes = [dict(time=c["time_utc"], cell_id=c["cell_id"], param=c["param"], old=c["old"], new=c["new"],
                    operator=c["operator"], reason=c["reason"], in_incident=c["in_incident"]) for c in ev["changes"]]
    parts.append(_section("这一片的配置变更（近 120 小时）", table(changes) if changes else ""))
    parts.append(_section("参数明显偏离典型值的小区", table(ev["param_deviations"]) if ev["param_deviations"] else ""))
    parts.append(_section("PCI 冲突", "\n".join(
        f"{p['cell_id']} 与 {', '.join(p['conflicts'])} 使用相同的 PCI {p['pci']}" for p in ev["pci_conflicts"])))
    gaps = []
    for g in ev["neighbor_gaps"]:
        miss = "、".join(f"{m['cell_id']}（第 {m['rank']} 近，{num(float(m['distance_km']))} km）" for m in g["missing"])
        gaps.append(f"{g['cell_id']} 已配置 {g['n_configured']} 个邻区，未配置：{miss}")
    parts.append(_section("邻区缺口（规划上最该配置的前 6 个邻区里没有配置的）", "\n".join(gaps)))
    parts.append(_section("更远范围内下倾角明显偏小的小区（越区覆盖可以干扰到两三圈之外）",
                          table(ev["far_overshooters"]) if ev.get("far_overshooters") else ""))
    if render_history(ev):
        parts.append(render_history(ev))
    return "\n\n".join(parts)


def diagnoser_user(ev: dict, mode: str) -> str:
    if mode == "autonomous":
        return (render_brief(ev) + "\n\n请自己调用工具调查这个事件的根因，然后调用 submit_diagnosis 提交结论。")
    return (render_evidence(ev) + "\n\n以上是自动取证流程收集到的标准证据。请先基于它判断；"
            "某个环节证据不足时再调用工具补充。最后调用 submit_diagnosis 提交结论。")


def planner_user(diag: dict, facts: str) -> str:
    ev = "\n".join(f"- {e}" for e in diag.get("evidence", []))
    name = ROOT_CAUSES.get(diag["root_cause_type"], ("?",))[0]
    c = diag.get("cited_change")
    cited = (f"肇事变更：{c['time_utc']} {c['cell_id']} 的 {c['param']} 由 {c.get('old')} 改为 {c.get('new')}"
             f"（已在变更日志里核对）\n") if c else ""
    return (f"## 诊断结论\n根因类别：{diag['root_cause_type']}（{name}）\n根因小区：{diag['root_cause_cell'] or '无'}\n"
            f"置信度：{diag['confidence']}\n结论：{diag.get('summary', '')}\n{cited}证据：\n{ev}\n\n"
            f"## 相关事实\n{facts}\n\n请调用 submit_plan 提交处置方案。")
