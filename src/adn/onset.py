"""异常是不是正好从某个时刻开始的（第 7 步）。

第 6 步判断“周边的异常和本次动作有没有关系”时，看的是有没有另一个说得通的原因。这不够：附近恰好有一个真实的
独立故障时，它会把动作的副作用遮住。时间是更硬的证据：

- 下发之前就已经是这样，下发之后也没有再变差：不可能是这次动作造成的。
- 正好从下发那一刻变差：别处一个更早或者更晚开始的故障解释不了它。
- 回滚之后立刻好了：就是这次动作造成的。回滚之后一点没变：不是它造成的。

做法：按 15 分钟的统计周期，算出一个小区每个异常指标相对健康基线（同一时刻）的偏离，用动态规划拟合成若干段
水平不变的台阶，看“在这个时刻有一个台阶”和“这个时刻没有台阶、台阶在别处”哪个更符合数据，以及这个台阶有多大。
检测用的是 6 小时、24 小时的窗口均值，起点估计（anomaly.estimate_onset）是小时粒度，都分不清“正好在下发时”
和“下发之后一两个小时”，所以这里单独做。

第 8 步把同一套检验用在相反的方向上（relief_at）：下发那一刻，之前的异常有没有随之消退。这是“这次下发确实有好处”的
直接证据，用来区分“改对了、只是症状另有原因”和“改了没有用”。

全部是确定性的统计计算，不调用模型，也不读取故障真值。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

import numpy as np
import pandas as pd

from .anomaly import RULE_BY_NAME
from .simulator import STEP_MIN

QUARTER = pd.Timedelta(minutes=STEP_MIN)
SLOTS = 24 * 60 // STEP_MIN
LOOKBACK_HOURS = 12.0    # 从这个时刻往前看多久
LAG = 1                  # 影响允许晚一个统计周期才显现：下发可能落在周期中间，干扰的变化也要经过邻区负荷传一拍
MIN_GAIN = 10.0          # “在这个时刻有台阶”至少要比“没有”多解释这么多加权残差平方和（已扣除多一个台阶的代价）
MIN_Z = 4.0              # 台阶至少是它自己标准误的几倍
MIN_SHARE = 0.3          # 台阶至少占现在这个异常的多大比例，才算和这个时刻有关
SAME_SHARE = 0.7         # 之前的水平至少有现在的这么多，才算“之前就已经是这样”
RELIEF_SHARE = 0.5       # 下发那一刻至少消掉之前异常的这么多，才算“确实有好处”

_RATIO = {"rrc_sr": ("rrc_succ", "rrc_att"), "drop_rate": ("sess_drop", "sess_rel"), "ho_sr": ("ho_succ", "ho_att"),
          "ho_att_per_sess": ("ho_att", "sess_succ")}
_MEAN = {"cqi": "cqi_avg", "ul_noise": "ul_noise_dbm", "prb_util": "prb_util_pct", "dl_user_thp": "dl_user_thp_mbps",
         "users": "users_avg"}
# 均值类指标每个周期的噪声下限（相对类指标是比例）：参考期只有两天，估出来的噪声可能偏小
_NOISE_FLOOR = {"cqi": 0.1, "ul_noise": 0.3, "prb_util": 1.0, "dl_user_thp": 0.03, "users": 0.05}


@dataclass(frozen=True)
class Level:
    """一个指标在这个时刻前后的水平，都是相对健康基线的偏离，正数表示比基线差（相对类指标是比例）。"""
    before: float      # 紧挨着这个时刻之前的一段
    before_se: float
    jump: float        # 这个时刻的台阶：正数是变差，负数是变好
    jump_se: float
    end: float         # 现在的水平
    end_se: float
    lead_in: float     # 这个时刻之前至少两个小时的平均水平：紧挨着的一段很短时，它的水平不太准

    @property
    def after(self) -> float:
        return self.before + self.jump

    @property
    def rise(self) -> float:
        """这个台阶里比基线差的那一部分。只看高出基线的部分：旁边的小区功率被误调低时，这个小区受的干扰变小、比平时还好，
        把功率调回去只是让它回到平时的水平，这样的台阶不是劣化。"""
        return max(self.after, 0.0) - max(self.before, 0.0)

    @property
    def regained(self) -> float:
        """这个台阶里从“比平时还好”回到平时水平的那一部分。撤销这次动作时，它会原样再好回去，不能算作异常好转。"""
        return max(0.0, min(self.after, 0.0) - min(max(self.before, self.lead_in), 0.0))


@dataclass
class ShiftTest:
    cell_id: str
    at: pd.Timestamp
    gain: float                                   # 在这个时刻放一个台阶，比不放多解释了多少；负数表示不需要这个台阶
    levels: dict = field(default_factory=dict)    # {指标: Level}；几个小区合在一起检验时是 {(小区, 指标): Level}
    cuts: list[int] = field(default_factory=list)  # 最合适的分段里各个台阶的位置，相对这个时刻，单位是统计周期
    main_cut: int | None = None                   # 其中变差最多的那个台阶的位置

    def lead(self) -> str:
        """分辨力最高的指标：现在的偏离相对台阶的误差最大。"""
        return max(self.levels, key=lambda k: self.levels[k].end / max(self.levels[k].jump_se, 1e-9))

    def eased(self) -> tuple[float, float]:
        """这个时刻之前的异常，有多大比例随着这个台阶消失了，和它的标准误。几个指标按各自的分辨力合起来估计，
        免得一个本来就看不清的指标自己上下浮动，左右了结论。之前没有异常时返回（0, 无穷大）。"""
        bad = [x for x in self.levels.values() if x.before > 0]
        info = sum((x.before / x.jump_se) ** 2 for x in bad)
        return (-sum(x.before * x.jump / x.jump_se ** 2 for x in bad) / info, info ** -0.5) if info > 0 else (0.0, np.inf)


# ---------------------------------------------------------------- 相对基线的偏离
def _slots(ix: pd.DatetimeIndex) -> np.ndarray:
    return ((ix.hour * 60 + ix.minute) // STEP_MIN).to_numpy()


def _profile(slot: np.ndarray, num: np.ndarray, den: np.ndarray) -> np.ndarray:
    """参考期里一天中每个统计周期的基线：同一时刻和前后各一个周期合在一起，num 之和除以 den 之和。"""
    a, b = np.zeros(SLOTS), np.zeros(SLOTS)
    np.add.at(a, slot, num)
    np.add.at(b, slot, den)
    a, b = (v + np.roll(v, 1) + np.roll(v, -1) for v in (a, b))
    return np.divide(a, b, out=np.full(SLOTS, np.nan), where=b > 0)


def _deviation(ref: pd.DataFrame, win: pd.DataFrame, kpi: str, sign: int) -> tuple[np.ndarray, np.ndarray]:
    """窗口里每个统计周期的偏离（正数表示变差）和它的方差。没有数据的周期是 nan。"""
    n = len(win)
    if kpi == "availability":
        # 正常时就是 100%，不需要基线；2% 是单个周期的噪声
        return win["unavail_s"].to_numpy(float) / (STEP_MIN * 60), np.full(n, 0.02 ** 2)
    slot, relative = _slots(win.index), RULE_BY_NAME[kpi].relative
    if kpi in _RATIO:
        num, den = _RATIO[kpi]
        base = _profile(_slots(ref.index), ref[num].to_numpy(float), ref[den].to_numpy(float))[slot]
        x, m = win[num].to_numpy(float), win[den].to_numpy(float)
        value = np.divide(x, m, out=np.full(n, np.nan), where=m > 0)
        rate = x.sum() / max(1.0, m.sum())
        per_sample = rate if kpi == "ho_att_per_sess" else np.clip(rate, 0.0005, 0.9995) * (1 - np.clip(rate, 0.0005, 0.9995))
        var = np.divide(per_sample, m, out=np.full(n, np.nan), where=m > 0)      # 抽样误差：样本越少越不准
    else:
        xr = ref[_MEAN[kpi]].to_numpy(float)
        ok = ~np.isnan(xr)
        prof = _profile(_slots(ref.index)[ok], xr[ok], np.ones(ok.sum()))
        base, value = prof[slot], win[_MEAN[kpi]].to_numpy(float)
        rest = xr - prof[_slots(ref.index)]
        if relative:
            rest = rest / np.abs(prof[_slots(ref.index)])
        rest = rest[~np.isnan(rest)]
        # 参考期自己参与了基线的计算（每个点占六分之一），残差略偏小，乘 1.15 补回来
        noise = 1.15 * 1.4826 * np.median(np.abs(rest - np.median(rest))) if len(rest) else 0.0
        noise = max(noise, _NOISE_FLOOR[kpi])
        var = np.full(n, noise ** 2 * (np.abs(base) ** 2 if relative else 1.0))
    dev = sign * (value - base)
    if relative:
        scale = np.where(np.abs(base) > 0, np.abs(base), np.nan)
        dev, var = dev / scale, var / scale ** 2
    return dev, var


# ---------------------------------------------------------------- 分段拟合
def _segment_costs(y: np.ndarray, w: np.ndarray) -> np.ndarray:
    """cost[i, j]：把 [i, j) 当成水平不变的一段，各个指标的加权残差平方和之和。y、w 的形状是（指标数, 周期数）。"""
    n = y.shape[1]
    cum = lambda a: np.concatenate([np.zeros((len(a), 1)), np.cumsum(a, axis=1)], axis=1)  # noqa: E731
    cw, cy, cyy = cum(w), cum(w * y), cum(w * y * y)
    cost = np.zeros((n + 1, n + 1))
    for i in range(n):
        sw, sy, syy = (c[:, i + 1:] - c[:, i:i + 1] for c in (cw, cy, cyy))
        cost[i, i + 1:] = (syy - np.divide(sy ** 2, sw, out=np.zeros_like(sy), where=sw > 0)).sum(axis=0)
    return cost


def _partition(cost: np.ndarray, penalty: float, forbid: set[int] = frozenset(), must: int | None = None) -> tuple[float, list[int]]:
    """代价最小的分段：各段代价之和，加上每个台阶一份 penalty。返回（总代价, 台阶位置）。

    forbid 里的位置不允许有台阶；must 这个位置必须有台阶。
    """
    n = len(cost) - 1
    if must is not None:
        left, a = _partition(cost[: must + 1, : must + 1], penalty, forbid)
        right, b = _partition(cost[must:, must:], penalty, {f - must for f in forbid if f > must})
        return left + penalty + right, [*a, must, *(must + c for c in b)]
    best, prev = np.full(n + 1, np.inf), np.zeros(n + 1, dtype=int)
    best[0] = -penalty
    for j in range(1, n + 1):
        if j in forbid and j != n:
            continue
        total = best[:j] + cost[:j, j] + penalty
        prev[j] = int(np.argmin(total))
        best[j] = total[prev[j]]
    cuts, j = [], int(prev[n])
    while j > 0:
        cuts.append(j)
        j = int(prev[j])
    return float(best[n]), cuts[::-1]


def shift_at(pm: pd.DataFrame, cell_id: str, kpis: dict[str, dict], at: pd.Timestamp, now: pd.Timestamp,
             expected: dict[str, float] | None = None, lookback_hours: float = LOOKBACK_HOURS, baseline_days: int = 2) -> ShiftTest | None:
    """小区 cell_id 的这些异常指标，在 at 这个时刻有没有一个台阶。

    kpis 是 {指标: {current, baseline, ...}}（anomaly.detect 的结果），用来确定往哪个方向算变差。
    几个指标共用台阶的位置，各自有各自的水平。expected 是已经知道这个时刻本来就会有的好转（见 regained），先扣掉。
    数据太少、判断不了时返回 None。
    """
    series = [(kpi, cell_id, kpi, 1 if v["current"] > v["baseline"] else -1) for kpi, v in kpis.items()]
    return _shift(pm, cell_id, series, at, now, expected, lookback_hours, baseline_days)


def _windows(pm: pd.DataFrame, cell_id: str, start: pd.Timestamp, now: pd.Timestamp, baseline_days: int) -> tuple[pd.DataFrame, pd.DataFrame]:
    """一个小区的（参考期, 检验窗口）数据。"""
    d = pm[pm["cell_id"] == cell_id].set_index("time_utc").sort_index()
    return d[d.index < pm["time_utc"].min() + pd.Timedelta(days=baseline_days)], d[(d.index >= start) & (d.index < now)]


def _shift(pm: pd.DataFrame, label: str, series: list[tuple], at: pd.Timestamp, now: pd.Timestamp, expected: dict | None,
           lookback_hours: float, baseline_days: int) -> ShiftTest | None:
    """series：要一起检验的曲线 [(名称, 小区, 指标, 往哪个方向算变差)]，共用台阶的位置，各自有各自的水平。"""
    start = max(at - pd.Timedelta(hours=lookback_hours), pm["time_utc"].min())
    n, t = int((now - start) / QUARTER), int((at - start) / QUARTER)
    if t < 2 or n - t < 2 + LAG:
        return None
    data: dict[str, tuple] = {}
    names, ys, ws = [], [], []
    for name, cell, kpi, sign in series:
        if cell not in data:
            data[cell] = _windows(pm, cell, start, now, baseline_days)
        ref, win = data[cell]
        if ref.empty:
            continue
        pos = ((win.index - start) / QUARTER).astype(int)
        dev, var = _deviation(ref, win, kpi, sign)
        ok = ~(np.isnan(dev) | np.isnan(var)) & (var > 0)
        y, w = np.zeros(n), np.zeros(n)
        y[pos[ok]], w[pos[ok]] = dev[ok], 1 / var[ok]
        y[t:] += (expected or {}).get(name, 0.0)
        if (w[:t] > 0).sum() < 2 or (w[t:] > 0).sum() < 2:
            continue
        names.append(name)
        ys.append(y)
        ws.append(w)
    if not names:
        return None
    y, w = np.array(ys), np.array(ws)
    penalty = 3 * np.log(n) + len(names)      # 每多一个台阶，要多定一个位置和每个指标一个水平

    def level(k: int, lo: int, hi: int) -> tuple[float, float]:
        s = w[k, lo:hi].sum()
        return (float((w[k, lo:hi] * y[k, lo:hi]).sum() / s), float(1 / s)) if s > 0 else (0.0, np.inf)

    # 实际的起伏比名义噪声大（例如随话务变化）时，按残差放大方差，免得把起伏拟合成一堆台阶
    _, cuts = _partition(_segment_costs(y, w), penalty)
    edges = [0, *cuts, n]
    for k in range(len(names)):
        res = sum((w[k, a:b] * (y[k, a:b] - level(k, a, b)[0]) ** 2).sum() for a, b in zip(edges, edges[1:]))
        w[k] /= max(1.0, res / max(1, (w[k] > 0).sum() - len(edges) + 1))

    cost = _segment_costs(y, w)
    zone = [t + i for i in range(LAG + 1)]
    without, cuts = _partition(cost, penalty, forbid=set(zone))
    with_, cuts_at, cut = min(((*_partition(cost, penalty, forbid=set(zone) - {z}, must=z), z) for z in zone), key=lambda x: x[0])
    out = ShiftTest(label, at, gain=without - with_)
    edges = [0, *cuts_at, n]
    i = edges.index(cut)
    tail = min(edges[-2], n - 8)              # 现在的水平：最后一段，至少两个小时
    head = max(0, min(edges[i - 1], cut - 8))
    for k, name in enumerate(names):
        (m0, v0), (m1, v1), (m2, v2) = level(k, edges[i - 1], cut), level(k, cut, edges[i + 1]), level(k, tail, n)
        out.levels[name] = Level(m0, float(np.sqrt(v0)), m1 - m0, float(np.sqrt(v0 + v1)), m2, float(np.sqrt(v2)), level(k, head, cut)[0])
    best = cuts_at if out.gain > 0 else cuts
    out.cuts = [c - t for c in best]
    lead, edges = names.index(out.lead()), [0, *best, n]
    above = lambda lo, hi: max(level(lead, lo, hi)[0], 0.0)  # noqa: E731
    rises = {c: above(c, edges[j + 2]) - above(edges[j], c) for j, c in enumerate(best)}
    if rises and max(rises.values()) > 0:
        out.main_cut = max(rises, key=rises.get) - t
    return out


# ---------------------------------------------------------------- 两种用法
def regained(test: ShiftTest | None) -> dict[str, float]:
    """下发那一刻，各个指标里有多少只是从“比平时还好”回到平时水平。给看回滚效果时的 shift_at(expected=...) 用。"""
    return {k: round(x.regained, 4) for k, x in test.levels.items() if x.regained > 0} if test else {}


def _worse(x: Level) -> bool:
    return x.end > 0 and x.rise >= MIN_SHARE * x.end and x.rise >= MIN_Z * x.jump_se


def _better(x: Level) -> bool:
    return x.before > 0 and -x.jump >= MIN_SHARE * x.before and -x.jump >= MIN_Z * x.jump_se


def onset_class(test: ShiftTest | None) -> str:
    """at 是下发的时刻：这个小区现在的异常是什么时候开始的。

    before   下发之前就已经是这样，之后也没有明显变差：和这次动作无关，单凭时间就能排除
    at       下发那一刻有一个明显的变差：更早或更晚开始的别的原因解释不了
    after    下发之后过了一阵才开始
    unclear  数据分辨不出来
    """
    if test is None:
        return "unclear"
    lv = test.levels
    if test.gain >= MIN_GAIN and any(_worse(x) for x in lv.values()):
        return "at"
    worse_since = any(x.end - x.before >= MIN_SHARE * x.end and x.end - x.before >= MIN_Z * np.hypot(x.end_se, x.before_se)
                      for x in lv.values() if x.end > 0)
    was_bad = any(x.end > 0 and x.before >= SAME_SHARE * x.end and x.before >= MIN_Z * x.before_se for x in lv.values())
    if test.gain < MIN_GAIN and was_bad and not worse_since:
        return "before"
    lead = lv[test.lead()]
    if test.main_cut is not None and test.main_cut > LAG and lead.after + 2 * lead.jump_se < MIN_SHARE * lead.end:
        return "after"
    return "unclear"


def rollback_class(test: ShiftTest | None, flat: bool = False) -> str:
    """at 是回滚的时刻：回滚对这个小区的异常有没有作用。

    recovered  回滚那一刻明显好转：异常就是那次动作造成的（至少有一部分是）
    unchanged  回滚之后和回滚之前一样差：不是那次动作造成的
    flat       看不到好转（和零分不开），排除得了“好了一半以上”，只是还排除不了“好了三成以上”
               （第 9 步，flat=True 时才会给出，否则算 unclear）
    unclear    数据分辨不出来
    """
    if test is None:
        return "unclear"
    lv = test.levels
    if test.gain >= MIN_GAIN and any(_better(x) for x in lv.values()):
        return "recovered"
    # 没有明显的好转还不够，要数据足够多、足以排除“好了三成以上”，才能说没有作用
    share, se = test.eased()
    still = test.gain < MIN_GAIN or share <= 0
    if share + 2 * se <= MIN_SHARE and still:
        return "unchanged"
    # 轻微的异常达不到上面的要求：resolvable 只保证两倍误差不超过三成，实际减轻的比例只要略大于零，就既不算好转也不算
    # 没有作用。但假如异常主要是那次动作造成的，回滚之后至少该好一半；减轻的比例和零分不开，同时数据足以排除
    # “好了一半以上”（RELIEF_SHARE），这已经说明主要原因不在那次动作上
    if flat and still and share <= 2 * se and share + 2 * se <= RELIEF_SHARE:
        return "flat"
    return "unclear"


def excess(pm: pd.DataFrame, cell_id: str, kpi: str, sign: int, at: pd.Timestamp, hours: float = 6.0, baseline_days: int = 2) -> float:
    """这个指标在 at 之前的几个小时里比基线差多少，单位是标准误。只看 at 之前的数据，用来挑哪些小区值得检验有没有好转：
    先挑好再检验，挑选本身不会偏向有好转的小区。"""
    ref, win = _windows(pm, cell_id, at - pd.Timedelta(hours=hours), at, baseline_days)
    if ref.empty or len(win) < 4:
        return 0.0
    dev, var = _deviation(ref, win, kpi, sign)
    ok = ~(np.isnan(dev) | np.isnan(var)) & (var > 0)
    w = 1 / var[ok]
    return float((w * dev[ok]).sum() / np.sqrt(w.sum())) if ok.sum() >= 4 else 0.0


def relief_at(pm: pd.DataFrame, series: list[tuple[str, str, int]], at: pd.Timestamp, now: pd.Timestamp,
              lookback_hours: float = LOOKBACK_HOURS, baseline_days: int = 2) -> ShiftTest | None:
    """series 是几条曲线 [(小区, 指标, 往哪个方向算变差)]，合在一起看 at 之前的异常有没有在这一刻随之消退。
    一次下发的好处常常分散在几个小区、几个指标上，单独看哪一条都不够明显，合起来才看得清。"""
    if not series:
        return None
    return _shift(pm, series[0][0], [((c, k), c, k, sign) for c, k, sign in series], at, now, None, lookback_hours, baseline_days)


def relieved(test: ShiftTest | None, own: Iterable[str] = (), share: float = RELIEF_SHARE) -> bool:
    """at 是下发的时刻：之前的异常有没有随着这次下发明显消退。own 是这次下发改了参数的那些小区。

    要求台阶放在这一刻不比放在别的时刻差，消掉了一半以上（share），而且远远超出误差。这里不要求 MIN_GAIN：要看哪几条
    曲线、往哪个方向变，是由下发的内容事先定好的，随机时刻很难凑巧全部对上。

    另外三条防的是“补偿”：给一个本来没有问题的小区加大功率，它自己的指标也会变好，但那不是修复。
    - 之前的异常要足够清楚：清楚到假如它正好全部消掉（比例为 1），就能超出误差。之前几乎没有异常时，只有“变得比基线
      还好”才凑得出一个很大的比例，那正是补偿的样子。
    - 被改的小区自己，下发之后不能有哪条曲线明显好过基线：修复是回到基线，不是越过基线。
    - 被改的小区自己，下发那一刻不能有哪条曲线明显变差。

    在开发用的种子上（share 取缺省值）：同样的曲线挪到没有下发的 559 个随机时刻，没有一次误判；47 次把按规划偏离的
    参数“改回典型值”的错误下发，没有一次被认成好转；284 次真的修好了参数错误的下发里，认得出好转的有 238 次。
    """
    if test is None:
        return False
    eased, se = test.eased()
    if not (test.gain >= 0 and eased >= share and eased >= MIN_Z * se and se <= 1 / MIN_Z):
        return False
    own = set(own)
    mine = [x for (cell, _), x in test.levels.items() if cell in own]
    return not any(x.after <= -MIN_Z * x.jump_se or x.jump >= MIN_Z * x.jump_se for x in mine)


def resolvable(test: ShiftTest | None) -> bool:
    """现在的异常够不够清楚：回滚一次、再看差不多长的时间，能不能分得清回滚有没有作用。
    太轻微的异常，回滚前后的差别会淹没在正常的起伏里，试了也是白试。"""
    if test is None:
        return False
    z = np.sqrt(sum((x.end / x.end_se) ** 2 for x in test.levels.values() if x.end > 0))
    return bool(2 * np.sqrt(2) / max(z, 1e-9) <= MIN_SHARE)      # 前后两段各有一份误差，rollback_class 要求两倍误差以内


# ---------------------------------------------------------------- 写进案卷和工单的说明
def _amount(kpi: str, x: float) -> str:
    rule = RULE_BY_NAME[kpi]
    if rule.relative:
        return f"{x:.0%}"
    if kpi in ("rrc_sr", "drop_rate", "ho_sr", "availability"):
        return f"{x * 100:.1f} 个百分点"
    return f"{x:.1f} dB" if kpi == "ul_noise" else f"{x:.1f}"


def _span(cut: int) -> str:
    """台阶离这个时刻有多远，例如“2 小时 15 分”。"""
    m = abs(cut) * STEP_MIN
    return (f"{m // 60} 小时" if m >= 60 else "") + (f"{' ' if m >= 60 else ''}{m % 60} 分" if m % 60 else "")


def _title(kpi: str) -> str:
    t = RULE_BY_NAME[kpi].title.split("（")[0]
    return t + " " if t[-1].isascii() else t


def onset_text(test: ShiftTest | None, when: str) -> str:
    """一句话说明异常是什么时候开始的（when 是 onset_class 的结果）。"""
    if test is None:
        return "下发前后的数据太少，分辨不出从什么时候开始"
    if when == "at":
        k = max((k for k, x in test.levels.items() if _worse(x)), key=lambda k: test.levels[k].rise / test.levels[k].jump_se)
        x = test.levels[k]
        return (f"{_title(k)}在下发之前比基线差 {_amount(k, max(x.before, 0.0))}，下发后 {(LAG + 1) * STEP_MIN} 分钟以内"
                f"又变差 {_amount(k, x.rise)}")
    k = test.lead()
    x = test.levels[k]
    if when == "before":
        ago = f"，大约从下发之前 {_span(test.main_cut)}开始" if test.main_cut is not None and test.main_cut < 0 else ""
        return f"{_title(k)}在下发之前就比基线差 {_amount(k, x.before)}，现在差 {_amount(k, x.end)}{ago}"
    if when == "after":
        return f"{_title(k)}在下发之后大约 {_span(test.main_cut)}才开始变差，现在比基线差 {_amount(k, x.end)}"
    return "从数据上分辨不出是下发那一刻还是别的时候开始的"


def relief_text(test: ShiftTest) -> str:
    """一句话说明下发之后好转了什么（relieved 成立时用），举最明显的一条曲线。"""
    c, k = max((n for n, x in test.levels.items() if x.before > 0), key=lambda n: -test.levels[n].jump / test.levels[n].jump_se)
    x = test.levels[c, k]
    name = _title(k)
    return (f"{c} 的{' ' if name[:1].isascii() else ''}{name}在下发之前比基线差 {_amount(k, x.before)}，"
            f"下发后 {(LAG + 1) * STEP_MIN} 分钟以内好转 {_amount(k, min(-x.jump, x.before))}")


def rollback_text(test: ShiftTest | None, effect: str) -> str:
    """一句话说明回滚有没有作用（effect 是 rollback_class 的结果）。"""
    if test is None:
        return "回滚前后的数据太少，看不出变化"
    if effect == "recovered":
        k = max((k for k, x in test.levels.items() if _better(x)), key=lambda k: -test.levels[k].jump / test.levels[k].jump_se)
        x = test.levels[k]
        return (f"{_title(k)}在回滚之前比基线差 {_amount(k, x.before)}，回滚后 {(LAG + 1) * STEP_MIN} 分钟以内"
                f"好转 {_amount(k, -x.jump)}")
    if effect in ("unchanged", "flat"):
        k = test.lead()
        x = test.levels[k]
        text = f"{_title(k)}在回滚之前比基线差 {_amount(k, x.before)}，回滚之后仍然差 {_amount(k, x.after)}"
        if effect == "flat":
            share, se = test.eased()
            text += f"，看不到好转（合起来减轻 {max(share, 0.0):.0%}，在误差 ±{2 * se:.0%} 以内）"
        return text
    return "回滚前后看不出明确的变化"
