"""由统一计数器计算标准 KPI（公式口径参考 3GPP TS 32.450 / 28.554 的思路）。"""
from __future__ import annotations

import numpy as np
import pandas as pd

KPI_DEFS = {
    "rrc_sr": "RRC 建立成功率 = rrc_succ / rrc_att",
    "sess_sr": "业务承载建立成功率 = sess_succ / sess_att",
    "cssr": "接入成功率 = rrc_sr * sess_sr",
    "drop_rate": "掉线率 = sess_drop / sess_rel",
    "ho_sr": "切换成功率 = ho_succ / ho_att",
    "prb_util": "下行 PRB 利用率（%）",
    "dl_user_thp": "下行用户平均速率（Mbps）",
    "ul_noise": "上行平均底噪（dBm）",
    "availability": "小区可用率 = 1 - unavail_s / 900",
    "traffic_users": "平均激活用户数",
}


def _ratio(num, den):
    num = np.asarray(num, dtype=float)
    den = np.asarray(den, dtype=float)
    return np.divide(num, den, out=np.full_like(num, np.nan), where=den > 0)


def compute_kpis(pm: pd.DataFrame) -> pd.DataFrame:
    """pm 可以是逐时段数据，也可以是 groupby 后求和的数据（计数器可加）。"""
    out = pd.DataFrame(index=pm.index)
    for col in ("time_utc", "cell_id"):
        if col in pm:
            out[col] = pm[col]
    out["rrc_sr"] = _ratio(pm["rrc_succ"], pm["rrc_att"])
    out["sess_sr"] = _ratio(pm["sess_succ"], pm["sess_att"])
    out["cssr"] = out["rrc_sr"] * out["sess_sr"]
    out["drop_rate"] = _ratio(pm["sess_drop"], pm["sess_rel"])
    out["ho_sr"] = _ratio(pm["ho_succ"], pm["ho_att"])
    out["prb_util"] = pm["prb_util_pct"]
    out["dl_user_thp"] = pm["dl_user_thp_mbps"]
    out["ul_noise"] = pm["ul_noise_dbm"]
    out["availability"] = 1 - pm["unavail_s"] / 900.0
    out["traffic_users"] = pm["users_avg"]
    return out


def daily_kpis(pm: pd.DataFrame, tz_offset_h: int = 8) -> pd.DataFrame:
    """按小区、本地日期汇总后计算 KPI（计数器求和，比率类指标再计算）。"""
    df = pm.copy()
    df["date"] = (pd.to_datetime(df["time_utc"], utc=True) + pd.Timedelta(hours=tz_offset_h)).dt.date
    sums = df.groupby(["cell_id", "date"])[["rrc_att", "rrc_succ", "sess_att", "sess_succ", "sess_drop",
                                             "sess_rel", "ho_att", "ho_succ", "unavail_s"]].sum()
    means = df.groupby(["cell_id", "date"])[["prb_util_pct", "dl_user_thp_mbps", "ul_noise_dbm", "users_avg"]].mean()
    agg = sums.join(means).reset_index()
    agg["unavail_s"] = agg["unavail_s"] / df.groupby(["cell_id", "date"]).size().values
    k = compute_kpis(agg)
    k.insert(1, "date", agg["date"])
    return k
