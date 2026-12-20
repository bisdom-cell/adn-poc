"""KPI 劣化检测（统计方法，不用 LLM）。

思路：同一小区“当前窗口”对比“过去几天同一时段”的基线，用中位数和 MAD 做稳健 z 分数，
再叠加每个 KPI 的最小业务显著变化门限，避免小话务小区的统计噪声误报。
LLM 只负责后面的根因推理，数值判断全部在这里完成。
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

COUNT_COLS = ["rrc_att", "rrc_succ", "sess_att", "sess_succ", "sess_drop", "sess_rel", "ho_att", "ho_succ", "unavail_s"]
MEAN_COLS = ["prb_util_pct", "users_avg", "cqi_avg", "ul_noise_dbm", "dl_user_thp_mbps"]


@dataclass(frozen=True)
class KpiRule:
    name: str
    bad: str          # "down" / "up" / "both"
    floor: float      # 最小有意义的绝对变化
    relative: bool = False  # floor 是否为相对比例
    title: str = ""


RULES = [
    KpiRule("rrc_sr", "down", 0.01, title="RRC 建立成功率"),
    KpiRule("drop_rate", "up", 0.004, title="掉线率"),
    KpiRule("ho_sr", "down", 0.015, title="切换成功率"),
    KpiRule("availability", "down", 0.01, title="小区可用率"),
    KpiRule("ul_noise", "up", 2.0, title="上行底噪（dBm）"),
    KpiRule("prb_util", "up", 12.0, title="PRB 利用率（%）"),
    KpiRule("cqi", "down", 0.5, title="平均 CQI"),
    KpiRule("dl_user_thp", "down", 0.15, relative=True, title="下行用户速率"),
    KpiRule("users", "both", 0.35, relative=True, title="平均用户数（话务量）"),
    KpiRule("ho_att_per_sess", "both", 0.35, relative=True, title="每业务切换次数"),
]
RULE_BY_NAME = {r.name: r for r in RULES}


def _ratio(n, d):
    return float(n) / float(d) if d and d > 0 else np.nan


def window_kpis(pm: pd.DataFrame, start, end, min_att: int = 200) -> pd.DataFrame:
    """窗口内按小区汇总：计数器求和后算比率，均值类取平均。"""
    w = pm[(pm["time_utc"] >= start) & (pm["time_utc"] < end)]
    if w.empty:
        return pd.DataFrame()
    s = w.groupby("cell_id")[COUNT_COLS].sum()
    m = w.groupby("cell_id")[MEAN_COLS].mean()
    n = w.groupby("cell_id").size()
    out = pd.DataFrame(index=s.index)
    out["rrc_att"] = s["rrc_att"]
    out["rrc_sr"] = np.where(s.rrc_att > 0, s.rrc_succ / s.rrc_att.where(s.rrc_att > 0), np.nan)
    out["drop_rate"] = np.where(s.sess_rel > 0, s.sess_drop / s.sess_rel.where(s.sess_rel > 0), np.nan)
    out["ho_sr"] = np.where(s.ho_att > 0, s.ho_succ / s.ho_att.where(s.ho_att > 0), np.nan)
    out["ho_att_per_sess"] = np.where(s.sess_succ > 0, s.ho_att / s.sess_succ.where(s.sess_succ > 0), np.nan)
    out["availability"] = 1 - s["unavail_s"] / (n * 900)
    out["ul_noise"] = m["ul_noise_dbm"]
    out["prb_util"] = m["prb_util_pct"]
    out["cqi"] = m["cqi_avg"]
    out["dl_user_thp"] = m["dl_user_thp_mbps"]
    out["users"] = m["users_avg"]
    # 话务太少时比率不可信
    small = s["rrc_att"] < min_att
    for k in ("rrc_sr", "drop_rate", "ho_sr", "ho_att_per_sess"):
        out.loc[small, k] = np.nan
    out.loc[s["ho_att"] < min_att / 4, "ho_sr"] = np.nan
    return out


def baseline_shifts(pm_start: pd.Timestamp, now: pd.Timestamp, window_hours: float, baseline_days: int,
                    mode: str = "reference") -> list[int]:
    """返回作为基线的“往前平移天数”列表。

    reference：只用数据最早的 baseline_days 天（视为“已确认健康”的参考期）。持续多天的故障不会污染基线。
               生产环境里对应可配置的黄金基线（例如上月同期）。
    rolling  ：用紧邻当前窗口之前的 baseline_days 天。适合发现“最近一天才出现”的劣化。
    """
    w = pd.Timedelta(hours=window_hours)
    if mode == "rolling":
        ks = range(1, baseline_days + 1)
        return [k for k in ks if now - w - pd.Timedelta(days=k) >= pm_start]
    ref_end = pm_start + pd.Timedelta(days=baseline_days)
    out = []
    for k in range(1, 60):
        end = now - pd.Timedelta(days=k)
        if end - w < pm_start:
            break
        if end <= ref_end:
            out.append(k)
    return out


def detect(pm: pd.DataFrame, now: pd.Timestamp, window_hours: float = 24, baseline_days: int = 2,
           z_threshold: float = 4.0, cells: list[str] | None = None, mode: str = "reference") -> pd.DataFrame:
    """返回每个（小区, KPI）的异常记录：当前值、基线、变化、稳健 z 分数。"""
    pm_start = pm["time_utc"].min()
    if cells is not None:
        pm = pm[pm["cell_id"].isin(cells)]
    w = pd.Timedelta(hours=window_hours)
    cur = window_kpis(pm, now - w, now)
    bases = []
    for k in baseline_shifts(pm_start, now, window_hours, baseline_days, mode):
        sh = pd.Timedelta(days=k)
        b = window_kpis(pm, now - w - sh, now - sh)
        if not b.empty:
            bases.append(b)
    if cur.empty or not bases:
        return pd.DataFrame(columns=["cell_id", "kpi", "current", "baseline", "delta", "z", "direction"])
    panel = pd.concat(bases, keys=range(len(bases)))
    med = panel.groupby(level=1).median()
    mad = (panel - med.reindex(panel.index, level=1)).abs().groupby(level=1).median()
    rows = []
    for r in RULES:
        c = cur[r.name]
        b = med[r.name].reindex(c.index)
        spread = 1.4826 * mad[r.name].reindex(c.index)
        floor = (b.abs() * r.floor) if r.relative else pd.Series(r.floor, index=c.index)
        scale = np.maximum(spread.fillna(0), floor / 2)  # 把业务门限也折算进尺度，抑制“基线过稳”导致的虚高 z
        delta = c - b
        z = delta / scale.replace(0, np.nan)
        sig = delta.abs() >= floor
        if r.bad == "down":
            hit = (z <= -z_threshold) & sig
        elif r.bad == "up":
            hit = (z >= z_threshold) & sig
        else:
            hit = (z.abs() >= z_threshold) & sig
        for cid in c.index[hit.fillna(False)]:
            rows.append(dict(cell_id=cid, kpi=r.name, current=float(c[cid]), baseline=float(b[cid]),
                             delta=float(delta[cid]), z=float(z[cid]),
                             direction="up" if delta[cid] > 0 else "down"))
    return pd.DataFrame(rows, columns=["cell_id", "kpi", "current", "baseline", "delta", "z", "direction"])


def rank_cells(anoms: pd.DataFrame, topology: pd.DataFrame | None = None, top: int = 30) -> list[dict]:
    """把异常按小区聚合并排序，给 Agent 一个“该先看谁”的清单。"""
    if anoms.empty:
        return []
    out = []
    for cid, g in anoms.groupby("cell_id"):
        score = float(np.clip(g["z"].abs(), 0, 30).sum())
        rec = dict(cell_id=cid, score=round(score, 1),
                   kpis={row.kpi: dict(current=round(row.current, 4), baseline=round(row.baseline, 4),
                                       z=round(row.z, 1)) for row in g.itertuples()})
        if topology is not None and cid in topology.index:
            t = topology.loc[cid]
            rec.update(site_id=t.site_id, vendor=t.vendor, rat=t.rat)
        out.append(rec)
    out.sort(key=lambda r: -r["score"])
    return out[:top]


def estimate_onset(pm: pd.DataFrame, cell_id: str, kpi: str, now: pd.Timestamp, lookback_hours: int = 96,
                   baseline: float | None = None) -> str | None:
    """估计劣化开始时刻（小时粒度）：找最早的一个小时 t，使 t 之后大部分小时都偏离基线。"""
    rule = RULE_BY_NAME[kpi]
    s = pm[(pm["cell_id"] == cell_id) & (pm["time_utc"] >= now - pd.Timedelta(hours=lookback_hours))]
    if s.empty:
        return None
    s = s.set_index("time_utc")
    hourly = s.resample("1h")[COUNT_COLS + MEAN_COLS].agg({**{c: "sum" for c in COUNT_COLS}, **{c: "mean" for c in MEAN_COLS}})
    hk = pd.DataFrame(index=hourly.index)
    hk["rrc_sr"] = hourly.rrc_succ / hourly.rrc_att.where(hourly.rrc_att > 0)
    hk["drop_rate"] = hourly.sess_drop / hourly.sess_rel.where(hourly.sess_rel > 0)
    hk["ho_sr"] = hourly.ho_succ / hourly.ho_att.where(hourly.ho_att > 0)
    hk["ho_att_per_sess"] = hourly.ho_att / hourly.sess_succ.where(hourly.sess_succ > 0)
    hk["availability"] = 1 - hourly.unavail_s / 3600
    hk["ul_noise"] = hourly.ul_noise_dbm
    hk["prb_util"] = hourly.prb_util_pct
    hk["cqi"] = hourly.cqi_avg
    hk["dl_user_thp"] = hourly.dl_user_thp_mbps
    hk["users"] = hourly.users_avg
    v = hk[kpi]
    if baseline is None:
        baseline = float(v.iloc[: max(6, len(v) // 3)].median())
    floor = abs(baseline) * rule.floor if rule.relative else rule.floor
    if kpi == "users":
        # 话务有潮汐：用回看窗口最早两天、同一小时的中位数做参照
        early = v.iloc[:48]
        by_hour = early.groupby(early.index.hour).median()
        ref = pd.Series(v.index.hour.map(by_hour).to_numpy(), index=v.index)
        dev = (v - ref).abs() >= ref.abs() * rule.floor
    else:
        diff = v - baseline
        dev = {"down": diff <= -floor, "up": diff >= floor, "both": diff.abs() >= floor}[rule.bad]
    # 变点：找使“之后偏离、之前正常”最明显的起点，即最大化后缀和 sum(dev - 0.5)；无数据的小时不计分
    score = np.where(v.isna().to_numpy(), 0.0, np.where(dev.fillna(False).to_numpy(), 0.5, -0.5))
    suffix = np.cumsum(score[::-1])[::-1]
    i = int(np.argmax(suffix))
    valid = (~v.isna().to_numpy())[i:]
    if suffix[i] < 1.0 or valid.sum() < 2 or score[i] <= 0:
        return None
    return v.index[i].isoformat()
