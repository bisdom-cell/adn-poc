"""爱立信风格：MO 路径式 DN、pm* 计数器、宽表 CSV、时间为 UTC 且标注“周期结束时刻”。

刻意保留的异构点：
- 只上报正常释放 pmErabRelNormalEnb，总释放需 正常+异常 自行相加
- PRB 利用率为千分比，流量单位 kbit，速率单位 kbps，底噪单位 0.1 dBm
- 发射功率以 mW 表示
"""
from __future__ import annotations

import csv
import math
import re
from datetime import timedelta
from pathlib import Path

import pandas as pd

from ..simulator import COUNTERS
from ..topology import parse_cell_id
from .base import CODE_RAT, RAT_CODE, VendorAdapter, is_nan, parse_iso

CELL_CLS = {"LTE": "EUtranCellFDD", "NR": "NRCellDU", "UMTS": "UtranCell", "GSM": "GeranCell"}
FUNC = {"LTE": "ENodeBFunction=1", "NR": "GNBDUFunction=1", "UMTS": "NodeBFunction=1", "GSM": "BtsFunction=1"}
REL_CLS = {"LTE": "EUtranCellRelation", "NR": "NRCellRelation", "UMTS": "UtranRelation", "GSM": "GeranCellRelation"}

# canonical -> (counter, scale)
PM_MAP = {
    "rrc_att": ("pmRrcConnEstabAtt", 1), "rrc_succ": ("pmRrcConnEstabSucc", 1),
    "sess_att": ("pmErabEstabAttInit", 1), "sess_succ": ("pmErabEstabSuccInit", 1),
    "sess_drop": ("pmErabRelAbnormalEnbAct", 1),
    "ho_att": ("pmHoExeAtt", 1), "ho_succ": ("pmHoExeSucc", 1),
    "prb_util_pct": ("pmPrbUtilDlPermille", 10), "users_avg": ("pmActiveUeDlAvg", 1),
    "dl_vol_mb": ("pmPdcpVolDlDrbKbit", 8000), "ul_vol_mb": ("pmPdcpVolUlDrbKbit", 8000),
    "dl_user_thp_mbps": ("pmUeThpDlKbps", 1000), "cqi_avg": ("pmCqiAvg", 1),
    "ul_noise_dbm": ("pmUlInterferenceAvgDeciDbm", 10), "unavail_s": ("pmCellDowntimeAuto", 1),
}
REL_NORMAL = "pmErabRelNormalEnb"

PARAMS = {
    "e_tilt_deg": ("electricalAntennaTilt", lambda v: int(round(v * 10)), lambda s: int(s) / 10),
    "tx_power_dbm": ("configuredMaxTxPower", lambda v: int(round(10 ** (v / 10))), lambda s: round(10 * math.log10(int(s)), 1)),
    "a3_offset_db": ("a3offset", lambda v: int(round(v * 10)), lambda s: int(s) / 10),
    "hysteresis_db": ("hysteresisA3", lambda v: int(round(v * 10)), lambda s: int(s) / 10),
    "ttt_ms": ("timeToTriggerA3", int, int),
    "cio_db": ("cellIndividualOffset", lambda v: f"{float(v):g}", float),
    "pci": ("physicalLayerCellId", int, int),
    "mlb_enabled": ("mlbEnabled", lambda v: "true" if v else "false", lambda s: s == "true"),
    "admin_state": ("administrativeState", str, str),
}
ATTR2P = {v[0]: k for k, v in PARAMS.items()}

ALARMS = {
    "TRANSPORT_LINK_FAILURE": "Link Failure", "RF_UNIT_FAILURE": "RF Unit HW Fault",
    "VSWR_HIGH": "VSWR Over Threshold", "SYNC_LOSS": "GNSS Synchronization Lost",
    "FAN_FAILURE": "Fan Failure", "HIGH_TEMPERATURE": "Temperature Exceptional",
    "DOOR_OPEN": "Cabinet Door Open", "POWER_SUPPLY_WARN": "Power Supply Degraded",
}
ALARM_R = {v: k for k, v in ALARMS.items()}


class EricssonAdapter(VendorAdapter):
    name = "ericsson"

    def dn(self, cell_id):
        site, rat, sec = parse_cell_id(cell_id)
        return (f"SubNetwork=ONRM_ROOT,MeContext=S{site:04d},ManagedElement=1,{FUNC[rat]},"
                f"{CELL_CLS[rat]}=S{site:04d}_{RAT_CODE[rat]}{sec}")

    _re = re.compile(r",(?:EUtranCellFDD|NRCellDU|UtranCell|GeranCell)=S(\d{4})_([GULN])(\d)")

    def parse_dn(self, dn):
        """解析小区 DN；若是邻区关系 DN，返回其所属（源）小区。"""
        m = self._re.search(dn)
        return f"S{m.group(1)}-{CODE_RAT[m.group(2)]}-{m.group(3)}"

    # ---------------- PM
    def export_pm(self, pm, out_dir):
        out_dir.mkdir(parents=True, exist_ok=True)
        df = pm.copy()
        df["rat"] = df["cell_id"].str.split("-").str[1]
        t = pd.to_datetime(df["time_utc"], utc=True)
        df["PeriodEnd"] = (t + timedelta(minutes=15)).dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        df["day"] = t.dt.strftime("%Y%m%d")
        df["MOID"] = df["cell_id"].map(self.dn)
        out = pd.DataFrame({"MOID": df["MOID"], "PeriodEnd": df["PeriodEnd"]})
        for c, (name, scale) in PM_MAP.items():
            v = df[c] * scale
            out[name] = v.round(0).astype("Int64") if c not in ("users_avg", "cqi_avg") else v
        out[REL_NORMAL] = (df["sess_rel"] - df["sess_drop"]).astype(int)
        files = []
        for (rat, day), idx in df.groupby(["rat", "day"]).groups.items():
            p = out_dir / f"A{day}.{rat}.pm.csv.gz"
            out.loc[idx].to_csv(p, index=False)
            files.append(p)
        return files

    def parse_pm(self, in_dir):
        parts = []
        for p in sorted(in_dir.glob("A*.pm.csv.gz")):
            raw = pd.read_csv(p)
            df = pd.DataFrame({"time_utc": pd.to_datetime(raw["PeriodEnd"], utc=True) - timedelta(minutes=15),
                               "cell_id": raw["MOID"].map(self.parse_dn)})
            for c, (name, scale) in PM_MAP.items():
                df[c] = raw[name] / scale
            df["sess_rel"] = raw[REL_NORMAL] + raw[PM_MAP["sess_drop"][0]]
            parts.append(df)
        return pd.concat(parts, ignore_index=True)[["time_utc", "cell_id", *COUNTERS]]

    # ---------------- CM
    def export_cm(self, snapshot, rats, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["MO", "attribute", "value"])
            for cid, cfg in snapshot.items():
                dn = self.dn(cid)
                for k, (attr, enc, _) in PARAMS.items():
                    v = cfg["params"].get(k)
                    if v is not None:
                        w.writerow([dn, attr, enc(v)])
                for nb in cfg["neighbors"]:
                    w.writerow([self._rel_dn(cid, nb), "neighborCellRef", self.dn(nb)])
        return path

    def _rel_dn(self, cid, nb):
        site, rat, sec = parse_cell_id(nb)
        return f"{self.dn(cid)},{REL_CLS[rat]}=S{site:04d}_{RAT_CODE[rat]}{sec}"

    def parse_cm(self, path):
        snap: dict = {}
        with open(path) as f:
            for row in csv.DictReader(f):
                cid = self.parse_dn(row["MO"])
                cfg = snap.setdefault(cid, dict(params={}, neighbors=[]))
                if row["attribute"] == "neighborCellRef":
                    cfg["neighbors"].append(self.parse_dn(row["value"]))
                else:
                    k = ATTR2P[row["attribute"]]
                    cfg["params"][k] = PARAMS[k][2](row["value"])
        return snap

    # ---------------- CM 变更日志
    def export_cm_log(self, records, rats, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["timestamp", "user", "MO", "operation", "attribute", "oldValue", "newValue", "comment"])
            for r in records:
                ts = parse_iso(r["time_utc"]).strftime("%Y-%m-%dT%H:%M:%SZ")
                cid, p = r["cell_id"], r["param"]
                if p == "neighbor_add":
                    w.writerow([ts, r["operator"], self._rel_dn(cid, r["new"]), "CREATE", "neighborCellRef", "", self.dn(r["new"]), r["reason"]])
                elif p == "neighbor_remove":
                    w.writerow([ts, r["operator"], self._rel_dn(cid, r["old"]), "DELETE", "neighborCellRef", self.dn(r["old"]), "", r["reason"]])
                elif p == "cell_reset":
                    w.writerow([ts, r["operator"], self.dn(cid), "ACTION", "restart", "", "", r["reason"]])
                else:
                    attr, enc, _ = PARAMS[p]
                    old = "" if is_nan(r["old"]) else enc(r["old"])
                    w.writerow([ts, r["operator"], self.dn(cid), "SET", attr, old, enc(r["new"]), r["reason"]])
        return path

    def parse_cm_log(self, path):
        out = []
        with open(path) as f:
            for row in csv.DictReader(f):
                rec = dict(time_utc=parse_iso(row["timestamp"]).isoformat(), cell_id=self.parse_dn(row["MO"]),
                           operator=row["user"], reason=row["comment"])
                op = row["operation"]
                if op == "CREATE":
                    rec.update(param="neighbor_add", old=None, new=self.parse_dn(row["newValue"]))
                elif op == "DELETE":
                    rec.update(param="neighbor_remove", old=self.parse_dn(row["oldValue"]), new=None)
                elif op == "ACTION":
                    rec.update(param="cell_reset", old=None, new=None)
                else:
                    k = ATTR2P[row["attribute"]]
                    dec = PARAMS[k][2]
                    rec.update(param=k, old=dec(row["oldValue"]) if row["oldValue"] else None, new=dec(row["newValue"]))
                out.append(rec)
        return out

    # ---------------- FM
    def export_fm(self, alarms, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["alarmId", "eventTime", "ceaseTime", "MO", "specificProblem", "perceivedSeverity"])
            for a in alarms:
                fmt = lambda s: parse_iso(s).strftime("%Y-%m-%dT%H:%M:%SZ") if s else ""  # noqa: E731
                w.writerow([a["alarm_id"], fmt(a["raised_utc"]), fmt(a["cleared_utc"]), self.dn(a["cell_id"]),
                            ALARMS[a["alarm_type"]], a["severity"].upper()])
        return path

    def parse_fm(self, path):
        out = []
        with open(path) as f:
            for row in csv.DictReader(f):
                out.append(dict(alarm_id=row["alarmId"], cell_id=self.parse_dn(row["MO"]),
                                alarm_type=ALARM_R[row["specificProblem"]], severity=row["perceivedSeverity"].lower(),
                                raised_utc=parse_iso(row["eventTime"]).isoformat(),
                                cleared_utc=parse_iso(row["ceaseTime"]).isoformat() if row["ceaseTime"] else None))
        return out
