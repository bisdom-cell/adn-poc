"""诺基亚风格：PLMN-PLMN/MRBTS-x/... 层级 DN、M8013C5 式数字计数器 ID、长表 PM、RAML XML 配置。

刻意保留的异构点：
- PM 为长表（一行一个计数器），时间为 Unix 秒、周期开始时刻
- 计数器只有数字 ID，没有可读名称（需映射表）
- 流量单位 kB；管理状态用数字编码（1=解闭塞，3=闭塞）
"""
from __future__ import annotations

import csv
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

import pandas as pd

from ..simulator import COUNTERS
from ..topology import parse_cell_id
from .base import VendorAdapter, is_nan, parse_iso

BTS = {"LTE": "LNBTS", "NR": "NRBTS", "UMTS": "WBTS", "GSM": "BCF"}
CELL = {"LTE": "LNCEL", "NR": "NRCELL", "UMTS": "WCEL", "GSM": "BTS"}
REL = {"LTE": "LNREL", "NR": "NRREL", "UMTS": "ADJS", "GSM": "ADCE"}
CELL_R = {v: k for k, v in CELL.items()}
MEAS = {"LTE": "M8013", "NR": "M55112", "UMTS": "M1006", "GSM": "M1001"}

# canonical -> (计数器序号, scale)
PM_MAP = {
    "rrc_att": (5, 1), "rrc_succ": (17, 1), "sess_att": (21, 1), "sess_succ": (22, 1),
    "sess_drop": (31, 1), "sess_rel": (30, 1), "ho_att": (47, 1), "ho_succ": (48, 1),
    "prb_util_pct": (60, 1), "users_avg": (55, 1), "dl_vol_mb": (11, 1000), "ul_vol_mb": (12, 1000),
    "dl_user_thp_mbps": (70, 1000), "cqi_avg": (80, 1), "ul_noise_dbm": (90, 1), "unavail_s": (99, 1),
}
NUM2C = {v[0]: k for k, v in PM_MAP.items()}

PARAMS = {
    "e_tilt_deg": ("eTiltAngle", lambda v: str(int(round(v * 10))), lambda s: int(s) / 10),
    "tx_power_dbm": ("pMax", lambda v: str(int(round(v * 10))), lambda s: int(s) / 10),
    "a3_offset_db": ("a3Offset", lambda v: str(int(round(v * 2))), lambda s: int(s) / 2),
    "hysteresis_db": ("hysA3Offset", lambda v: str(int(round(v * 2))), lambda s: int(s) / 2),
    "ttt_ms": ("a3TimeToTrigger", lambda v: str(int(v)), int),
    "cio_db": ("cellIndOffServ", lambda v: f"{float(v):g}", float),
    "pci": ("phyCellId", lambda v: str(int(v)), int),
    "mlb_enabled": ("mlbEnabled", lambda v: "1" if v else "0", lambda s: s == "1"),
    "admin_state": ("administrativeState", lambda v: "1" if v == "UNLOCKED" else "3",
                    lambda s: "UNLOCKED" if s == "1" else "LOCKED"),
}
ATTR2P = {v[0]: k for k, v in PARAMS.items()}

ALARMS = {
    "TRANSPORT_LINK_FAILURE": (7652, "BASE STATION TRANSMISSION ALARM"), "RF_UNIT_FAILURE": (7653, "CELL FAULTY"),
    "VSWR_HIGH": (7600, "VSWR MAJOR ALARM"), "SYNC_LOSS": (7108, "GNSS RECEIVER ALARM"),
    "FAN_FAILURE": (7995, "FAN FAILURE"), "HIGH_TEMPERATURE": (7994, "HIGH TEMPERATURE"),
    "DOOR_OPEN": (7401, "EXTERNAL ALARM DOOR OPEN"), "POWER_SUPPLY_WARN": (7650, "POWER SUPPLY WARNING"),
}
ALARM_R = {v[0]: k for k, v in ALARMS.items()}
SEV = {"critical": 1, "major": 2, "minor": 3, "warning": 4}
SEV_R = {v: k for k, v in SEV.items()}


def _epoch(s_iso):
    return int(parse_iso(s_iso).timestamp())


def _iso(epoch):
    return datetime.fromtimestamp(int(epoch), timezone.utc).isoformat()


class NokiaAdapter(VendorAdapter):
    name = "nokia"

    def dn(self, cell_id):
        site, rat, sec = parse_cell_id(cell_id)
        return f"PLMN-PLMN/MRBTS-{site}/{BTS[rat]}-{site}/{CELL[rat]}-{sec}"

    _re = re.compile(r"MRBTS-(\d+)/(?:LNBTS|NRBTS|WBTS|BCF)-\d+/(LNCEL|NRCELL|WCEL|BTS)-(\d)")

    def parse_dn(self, dn):
        m = self._re.search(dn)
        return f"S{int(m.group(1)):04d}-{CELL_R[m.group(2)]}-{m.group(3)}"

    # ---------------- PM（长表）
    def export_pm(self, pm, out_dir):
        out_dir.mkdir(parents=True, exist_ok=True)
        df = pm.copy()
        rat = df["cell_id"].str.split("-").str[1]
        t = pd.to_datetime(df["time_utc"], utc=True)
        df["PERIOD_START_TIME"] = (t - pd.Timestamp(0, tz="UTC")) // pd.Timedelta(seconds=1)
        df["DN"] = df["cell_id"].map(self.dn)
        df["day"] = t.dt.strftime("%Y%m%d")
        long = []
        for c, (num, scale) in PM_MAP.items():
            part = df[["PERIOD_START_TIME", "DN", "day"]].copy()
            part["COUNTER_ID"] = rat.map(MEAS) + f"C{num}"
            part["VALUE"] = (df[c] * scale).round(3)
            long.append(part.dropna(subset=["VALUE"]))
        long = pd.concat(long, ignore_index=True)
        files = []
        for day, g in long.groupby("day"):
            p = out_dir / f"PM_{day}.csv.gz"
            g.drop(columns="day").sort_values(["PERIOD_START_TIME", "DN"]).to_csv(p, index=False)
            files.append(p)
        return files

    def parse_pm(self, in_dir):
        parts = []
        for p in sorted(in_dir.glob("PM_*.csv.gz")):
            raw = pd.read_csv(p)
            raw["num"] = raw["COUNTER_ID"].str.split("C").str[-1].astype(int)
            raw["c"] = raw["num"].map(NUM2C)
            raw["VALUE"] = raw["VALUE"] / raw["c"].map(lambda c: PM_MAP[c][1])
            wide = raw.pivot_table(index=["PERIOD_START_TIME", "DN"], columns="c", values="VALUE", aggfunc="first")
            wide = wide.reset_index()
            df = pd.DataFrame({"time_utc": pd.to_datetime(wide["PERIOD_START_TIME"], unit="s", utc=True),
                               "cell_id": wide["DN"].map(self.parse_dn)})
            for c in COUNTERS:
                df[c] = wide[c] if c in wide else float("nan")
            parts.append(df)
        return pd.concat(parts, ignore_index=True)[["time_utc", "cell_id", *COUNTERS]]

    # ---------------- CM（RAML XML）
    def _rel_dn(self, cid, nb, k):
        return f"{self.dn(cid)}/{REL[parse_cell_id(cid)[1]]}-{k}"

    def export_cm(self, snapshot, rats, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        root = ET.Element("raml", version="2.0", xmlns="raml20.xsd")
        cm = ET.SubElement(root, "cmData", type="actual")
        for cid, cfg in snapshot.items():
            rat = parse_cell_id(cid)[1]
            mo = ET.SubElement(cm, "managedObject", {"class": CELL[rat], "distName": self.dn(cid), "version": "SIM1"})
            for k, (attr, enc, _) in PARAMS.items():
                v = cfg["params"].get(k)
                if v is not None:
                    ET.SubElement(mo, "p", name=attr).text = enc(v)
            for i, nb in enumerate(cfg["neighbors"], 1):
                rel = ET.SubElement(cm, "managedObject", {"class": REL[rat], "distName": self._rel_dn(cid, nb, i), "version": "SIM1"})
                ET.SubElement(rel, "p", name="targetDN").text = self.dn(nb)
        ET.indent(root)
        ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)
        return path

    def parse_cm(self, path):
        snap: dict = {}
        root = ET.parse(path).getroot()
        for mo in root.iter():
            if not mo.tag.endswith("managedObject"):
                continue
            cid = self.parse_dn(mo.get("distName"))
            cfg = snap.setdefault(cid, dict(params={}, neighbors=[]))
            cls = mo.get("class")
            for p in mo:
                name, text = p.get("name"), p.text
                if cls in REL.values() and name == "targetDN":
                    cfg["neighbors"].append(self.parse_dn(text))
                elif name in ATTR2P:
                    k = ATTR2P[name]
                    cfg["params"][k] = PARAMS[k][2](text)
        return snap

    def export_cm_log(self, records, rats, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["EVENT_TIME", "USER", "DN", "PARAMETER", "OLD_VALUE", "NEW_VALUE", "PLAN_ID"])
            for r in records:
                cid, p = r["cell_id"], r["param"]
                rel = REL[parse_cell_id(cid)[1]]
                if p == "neighbor_add":
                    row = [f"{rel}:create", "", self.dn(r["new"])]
                elif p == "neighbor_remove":
                    row = [f"{rel}:delete", self.dn(r["old"]), ""]
                elif p == "cell_reset":
                    row = ["cellReset", "", ""]
                else:
                    attr, enc, _ = PARAMS[p]
                    row = [attr, "" if is_nan(r["old"]) else enc(r["old"]), enc(r["new"])]
                w.writerow([_epoch(r["time_utc"]), r["operator"], self.dn(cid), *row, r["reason"]])
        return path

    def parse_cm_log(self, path):
        out = []
        with open(path) as f:
            for row in csv.DictReader(f):
                rec = dict(time_utc=_iso(row["EVENT_TIME"]), cell_id=self.parse_dn(row["DN"]),
                           operator=row["USER"], reason=row["PLAN_ID"])
                p = row["PARAMETER"]
                if p.endswith(":create"):
                    rec.update(param="neighbor_add", old=None, new=self.parse_dn(row["NEW_VALUE"]))
                elif p.endswith(":delete"):
                    rec.update(param="neighbor_remove", old=self.parse_dn(row["OLD_VALUE"]), new=None)
                elif p == "cellReset":
                    rec.update(param="cell_reset", old=None, new=None)
                else:
                    k = ATTR2P[p]
                    dec = PARAMS[k][2]
                    rec.update(param=k, old=dec(row["OLD_VALUE"]) if row["OLD_VALUE"] else None, new=dec(row["NEW_VALUE"]))
                out.append(rec)
        return out

    # ---------------- FM
    def export_fm(self, alarms, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["NOTIFICATION_ID", "ALARM_NUMBER", "ALARM_TEXT", "SEVERITY", "DN", "ALARM_TIME", "CANCEL_TIME"])
            for a in alarms:
                num, text = ALARMS[a["alarm_type"]]
                w.writerow([a["alarm_id"], num, text, SEV[a["severity"]], self.dn(a["cell_id"]),
                            _epoch(a["raised_utc"]), _epoch(a["cleared_utc"]) if a["cleared_utc"] else ""])
        return path

    def parse_fm(self, path):
        out = []
        with open(path) as f:
            for row in csv.DictReader(f):
                out.append(dict(alarm_id=row["NOTIFICATION_ID"], cell_id=self.parse_dn(row["DN"]),
                                alarm_type=ALARM_R[int(row["ALARM_NUMBER"])], severity=SEV_R[int(row["SEVERITY"])],
                                raised_utc=_iso(row["ALARM_TIME"]),
                                cleared_utc=_iso(row["CANCEL_TIME"]) if row["CANCEL_TIME"] else None))
        return out
