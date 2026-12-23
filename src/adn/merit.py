"""这次下发本身改对了没有（第 8 步）。

本案的症状没有恢复，有两种可能：下发没有用（或者改错了），和下发改对了、只是症状另有原因。以前一律回滚，第二种也
跟着撤了：附近有小区退服或者受干扰，闭环在它旁边找到并修好了一个真实的参数误改，因为退服的小区没有恢复，又把误改放了回去。

“改对了”要有数据作证：按下发的内容，事先定好该看哪几条曲线（relief_series），它们正好在下发那一刻明显好转
（onset.relief_at、onset.relieved）。好转到什么程度才算，看有没有旁证：

1. 没有旁证：合起来要消掉之前异常的一半以上。
2. 有据可查的误改（logged_mistake）：变更日志里，别人最近一次改动把这个参数从正常值改到了明显偏离典型值的地方，
   这次下发正是把它改回去；或者邻区刚被删掉，这次加了回来；或者 PCI 刚被改成和邻居相同，这次改开了。这时消掉三成就算：
   症状另有原因的时候，合起来能消掉的本来就到不了一半，日志说明了改的是什么，数据只要证实方向和时间。

下面三种都不算，照旧回滚：
- 只是偏离典型值，日志里没有记录，也看不出好转。有的小区按规划就和别人不一样，“改回典型值”反而是改错了。
- 只有日志，数据上看不出好转。那条记录也可能是别人有意做的调整（规划、优化），日志本身分不出有意还是误改。
- 指标变得比基线还好。给一个本来没有问题的小区加大功率，它自己的指标也会变好，那是补偿，不是修复。

这个模块里的函数都是确定性的，不调用模型，也不读取故障真值。它们只回答“改对了没有”，周边有没有被带坏是另一件事，
由验证归因（loop.ClosedLoop._attribute）回答。
"""
from __future__ import annotations

from typing import Callable

import pandas as pd

from .env import NetworkEnv
from .onset import excess
from .tools import PARAM_DEVIATION

AGENT = "adn-agent"  # 闭环自己的账号
NEAR_K = 12          # 好处可能落在多大范围的周边小区上
VICTIM_Z = 3.0       # 周边小区在下发之前至少比基线差几个标准误，才值得看它有没有好转


def _near(env: NetworkEnv, cell: str) -> list[str]:
    return [r["cell_id"] for r in env.nearby_cells(cell, NEAR_K)]


def _number(x) -> float | None:
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None


def _shared_pci(env: NetworkEnv, cell: str, pci) -> list[str]:
    """附近（规划上的近邻加上已配置的邻区）还有谁在用这个 PCI。"""
    around = dict.fromkeys([*_near(env, cell), *env.cosite_cells(cell), *env.config(cell)["neighbors"]])
    return [c for c in around if c != cell and env.config(c)["params"].get("pci") == pci]


def back_to_normal(env: NetworkEnv, rec: dict) -> str | None:
    """这次下发是不是把一个明显不正常的配置改回了正常。只看配置，不看是谁、什么时候弄成那样的。

    rec 是本次下发的变更记录：{cell_id, param, old, new, ...}。门槛是 tools.PARAM_DEVIATION，日常优化的小幅调整达不到。
    """
    cell, param, old, new = rec["cell_id"], rec["param"], rec.get("old"), rec.get("new")
    if param == "neighbor_add":
        if env.has_cell(new) and cell in env.config(new)["neighbors"]:
            return f"{new} 的邻区表里有 {cell}，反过来却没有，是一条单向邻区"
        return None
    if param == "pci":
        same = _shared_pci(env, cell, old)
        return f"和 {'、'.join(same[:3])} 相同" if same and not _shared_pci(env, cell, new) else None
    tol, a, b = PARAM_DEVIATION.get(param), _number(old), _number(new)
    typ = _number(env.typical_params(env.topology.loc[cell].rat).get(param))
    if None in (tol, a, b, typ) or abs(a - typ) < tol or abs(b - typ) >= tol:
        return None
    return f"和同制式的典型值 {typ:g} 差 {abs(a - typ):g}"


def logged_mistake(env: NetworkEnv, rec: dict, protected: tuple[str, ...] = (), lookback_hours: float = 168.0) -> str | None:
    """本次下发纠正的，是不是变更日志里有据可查的一次误改。是就返回一句说明。

    protected：这些账号做的变更不算误改（例如值班工程师处理工单时做的修复），和安全门的账号保护一致。
    闭环自己的下发和回滚跳过不看：修复被回滚过、又重新下发的，要纠正的仍然是当初那次误改。
    """
    cell, param = rec["cell_id"], rec["param"]
    since = (pd.Timestamp(rec["time_utc"]) - pd.Timedelta(hours=lookback_hours)).isoformat()
    log = [c for c in env.changes() if c["cell_id"] == cell and since <= c["time_utc"] <= rec["time_utc"] and c.get("operator") != AGENT]
    when = lambda c: f"{pd.Timestamp(c['time_utc']):%m-%d %H:%M}"  # noqa: E731
    if param == "neighbor_add":
        last = next((c for c in reversed(log) if c["param"] == "neighbor_remove" and c.get("old") == rec["new"]), None)
        if last is None or last.get("operator") in protected:
            return None
        return f"{cell} 的邻区 {rec['new']} 在 {when(last)} 被删掉，现在加了回来"
    last = next((c for c in reversed(log) if c["param"] == param), None)     # 下发之前最后一次改动这个参数的变更
    if last is None or last.get("operator") in protected or last.get("new") != rec.get("old"):
        return None
    wrong = back_to_normal(env, rec)
    if wrong is None:
        return None
    if param != "pci":
        was = _number(last.get("old"))
        if was is None or abs(was - _number(rec["new"])) >= PARAM_DEVIATION[param]:
            return None                     # 日志里没有旧值，或者改回去的不是那次改动之前的水平
    return f"{cell} 的 {param} 在 {when(last)} 被改成 {last['new']}（{wrong}），现在改成了 {rec['new']}"


def corrects(rec: dict, earlier: dict) -> bool:
    """第 9 步：rec 这条下发是不是把 earlier 那一次变更改了回去。同一个小区，earlier 在前，rec 接着它留下的值改，改回到
    它之前的水平（差不到 PARAM_DEVIATION）；或者它删掉的邻区被加了回来；或者它改出来的 PCI 又被改掉了。

    和 logged_mistake 认误改的口径一致，但不管 earlier 是谁做的、典型值是多少：这里只回答“这两条是不是一改一还”。
    """
    if rec["cell_id"] != earlier["cell_id"] or earlier.get("change_id") == rec.get("change_id") or earlier["time_utc"] > rec["time_utc"]:
        return False
    if rec["param"] == "neighbor_add":
        return earlier["param"] == "neighbor_remove" and earlier.get("old") == rec.get("new")
    if rec["param"] != earlier["param"] or earlier.get("new") != rec.get("old"):
        return False
    if rec["param"] == "pci":
        return True
    was, now, tol = _number(earlier.get("old")), _number(rec.get("new")), PARAM_DEVIATION.get(rec["param"])
    if was is None or now is None or tol is None:
        return earlier.get("old") == rec.get("new")
    return abs(was - now) < tol


def relief_series(env: NetworkEnv, recs: list[dict], at: pd.Timestamp, skip: Callable[[str], bool] = lambda c: False) -> list[tuple[str, str, int]]:
    """按下发的内容，定好该看哪几条曲线：[(小区, 指标, 往哪个方向算变差)]。

    只由“改了什么”和下发之前的数据决定，不看下发之后的数据。skip(小区)：同一时刻还有别的处置够得着它，好转了也说不清
    是谁的作用，不看。
    """
    pm = env.pm
    out: list[tuple[str, str, int]] = []

    def victims(cells: list[str], kpi: str) -> list[tuple[str, str, int]]:
        return [(c, kpi, -1) for c in cells if not skip(c) and excess(pm, c, kpi, -1, at) >= VICTIM_Z]

    for r in recs:
        cell, param, old, new = r["cell_id"], r["param"], _number(r.get("old")), _number(r.get("new"))
        mine = not skip(cell)
        own = lambda *ks: [(cell, k, sign) for k, sign in ks] if mine else []  # noqa: E731, B023
        if param == "neighbor_add":              # 邻区补上了：切得出去了，掉线减少
            out += own(("ho_att_per_sess", -1), ("drop_rate", 1))
        elif param == "pci":                     # 冲突解除：自己和邻居的切换都恢复
            out += own(("ho_sr", -1), ("drop_rate", 1)) + victims(_shared_pci(env, cell, r.get("old")), "ho_sr")
        elif old is None or new is None:
            continue
        elif param in ("a3_offset_db", "hysteresis_db", "cio_db", "ttt_ms"):
            # 门限调高：之前切得太早、来回切，切换次数应该降下来；门限调低：之前切得太晚
            out += own(("ho_sr", -1), ("drop_rate", 1), ("ho_att_per_sess", 1 if new > old else -1))
        elif (param == "tx_power_dbm" and new > old) or (param == "e_tilt_deg" and new < old):      # 覆盖恢复：自己变好
            out += own(("rrc_sr", -1), ("cqi", -1), ("drop_rate", 1), ("users", -1))
        elif param in ("tx_power_dbm", "e_tilt_deg"):                                               # 覆盖收回来：周边受的干扰变小
            out += own(("drop_rate", 1)) + victims(_near(env, cell), "cqi")
    return list(dict.fromkeys(out))
