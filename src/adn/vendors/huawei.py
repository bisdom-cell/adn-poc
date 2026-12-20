"""华为风格：NE + 本地小区号、带制式前缀的计数器（L./N./VS./G.）、MML 命令格式的配置。

刻意保留的异构点：
- 时间为本地时间（UTC+8）且标注“周期开始时刻”
- PRB 以“已用 PRB 数 / 可用 PRB 数”给出，需自行换算成利用率
- 流量单位 bit；A3 偏置和迟滞以 0.5 dB 为单位
- 操作日志只有 MML 命令，没有旧值，也没有变更原因
- 告警为中文名称与中文级别
"""
from __future__ import annotations

import csv
import re
from datetime import datetime, timezone

import pandas as pd

from ..simulator import COUNTERS
from ..topology import parse_cell_id
from .base import CODE_RAT, LOCAL_TZ, RAT_CODE, VendorAdapter, parse_iso

PREFIX = {"LTE": "L.", "NR": "N.", "UMTS": "VS.", "GSM": "G."}
PRB_AVAIL = {"LTE": 100, "NR": 273, "UMTS": 25, "GSM": 8}

PM_MAP = {
    "rrc_att": ("RRC.ConnReq.Att", 1), "rrc_succ": ("RRC.ConnReq.Succ", 1),
    "sess_att": ("E-RAB.AttEst", 1), "sess_succ": ("E-RAB.SuccEst", 1),
    "sess_drop": ("E-RAB.AbnormRel", 1), "sess_rel": ("E-RAB.Rel.Total", 1),
    "ho_att": ("HHO.ExecAttOut", 1), "ho_succ": ("HHO.ExecSuccOut", 1),
    "users_avg": ("User.Avg", 1),
    "dl_vol_mb": ("Thrp.bits.DL", 8_000_000), "ul_vol_mb": ("Thrp.bits.UL", 8_000_000),
    "dl_user_thp_mbps": ("Thrp.DL.User.Avg.kbps", 1000), "cqi_avg": ("ChMeas.CQI.Avg", 1),
    "ul_noise_dbm": ("UL.Interference.Avg", 1), "unavail_s": ("Cell.Unavail.Dur.Sys", 1),
}
PRB_USED, PRB_AV = "ChMeas.PRB.DL.Used.Avg", "ChMeas.PRB.DL.Avail"

# canonical -> (MML 对象, 参数名, 编码, 解码)
PARAMS = {
    "e_tilt_deg": ("RET", "TILT", lambda v: str(int(round(v * 10))), lambda s: int(s) / 10),
    "tx_power_dbm": ("CELLDLPCPDSCH", "MAXTXPWR", lambda v: str(int(round(v * 10))), lambda s: int(s) / 10),
    "a3_offset_db": ("INTRAFREQHOGROUP", "INTRAFREQHOA3OFFSET", lambda v: str(int(round(v * 2))), lambda s: int(s) / 2),
    "hysteresis_db": ("INTRAFREQHOGROUP", "INTRAFREQHOA3HYST", lambda v: str(int(round(v * 2))), lambda s: int(s) / 2),
    "ttt_ms": ("INTRAFREQHOGROUP", "INTRAFREQHOA3TIMETOTRIG", lambda v: f"{int(v)}ms", lambda s: int(s[:-2])),
    "cio_db": ("CELL", "CELLINDIVIDUALOFFSET", lambda v: f"dB{float(v):g}", lambda s: float(s[2:])),
    "pci": ("CELL", "PHYCELLID", lambda v: str(int(v)), int),
    "mlb_enabled": ("CELLALGOSWITCH", "MLBSWITCH", lambda v: "ON" if v else "OFF", lambda s: s == "ON"),
    "admin_state": ("CELL", "CELLADMINSTATE", lambda v: "CELL_UNBLOCK" if v == "UNLOCKED" else "CELL_BLOCK",
                    lambda s: "UNLOCKED" if s == "CELL_UNBLOCK" else "LOCKED"),
}
ATTR2P = {(v[0], v[1]): k for k, v in PARAMS.items()}

ALARMS = {
    "TRANSPORT_LINK_FAILURE": (25880, "以太网链路故障"), "RF_UNIT_FAILURE": (26235, "射频单元维护链路异常"),
    "VSWR_HIGH": (26529, "射频单元驻波告警"), "SYNC_LOSS": (26262, "时钟参考源异常"),
    "FAN_FAILURE": (25672, "风扇故障"), "HIGH_TEMPERATURE": (25670, "单板温度过高"),
    "DOOR_OPEN": (25600, "机柜门禁告警"), "POWER_SUPPLY_WARN": (25621, "电源模块告警"),
}
ALARM_R = {v[0]: k for k, v in ALARMS.items()}
SEV = {"critical": "紧急", "major": "重要", "minor": "次要", "warning": "提示"}
SEV_R = {v: k for k, v in SEV.items()}

_MML = re.compile(r"^(MOD|ADD|RMV|RST) (\w+):(.*);$")


def _args(s: str) -> dict:
    out = {}
    for part in s.split(","):
        if part.strip():
            k, v = part.split("=", 1)
            out[k.strip()] = v.strip().strip('"')
    return out


def _local(s_iso: str) -> str:
    return parse_iso(s_iso).astimezone(LOCAL_TZ).strftime("%Y-%m-%d %H:%M:%S")


def _from_local(s: str) -> str:
    return datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=LOCAL_TZ).astimezone(timezone.utc).isoformat()


class HuaweiAdapter(VendorAdapter):
    name = "huawei"

    @staticmethod
    def ne(cell_id):
        site, rat, _ = parse_cell_id(cell_id)
        return f"S{site:04d}_{RAT_CODE[rat]}"

    def dn(self, cell_id):
        return f"NE={self.ne(cell_id)},LocalCellId={parse_cell_id(cell_id)[2]}"

    _re = re.compile(r"NE=S(\d{4})_([GULN]),LocalCellId=(\d)")

    def parse_dn(self, dn):
        m = self._re.search(dn)
        return f"S{m.group(1)}-{CODE_RAT[m.group(2)]}-{m.group(3)}"

    @staticmethod
    def _cell(ne: str, local_id) -> str:
        return f"S{ne[1:5]}-{CODE_RAT[ne[6]]}-{int(local_id)}"

    # ---------------- PM
    def export_pm(self, pm, out_dir):
        out_dir.mkdir(parents=True, exist_ok=True)
        df = pm.copy()
        df["rat"] = df["cell_id"].str.split("-").str[1]
        t = pd.to_datetime(df["time_utc"], utc=True).dt.tz_convert(LOCAL_TZ)
        df["start"] = t.dt.strftime("%Y-%m-%d %H:%M")
        df["day"] = t.dt.strftime("%Y%m%d")
        files = []
        for (rat, day), g in df.groupby(["rat", "day"]):
            px = PREFIX[rat]
            out = pd.DataFrame({"Start Time": g["start"], "Period(min)": 15,
                                "NE Name": g["cell_id"].map(self.ne),
                                "Cell": "LocalCellId=" + g["cell_id"].str.split("-").str[2]})
            for c, (name, scale) in PM_MAP.items():
                v = g[c] * scale
                out[px + name] = v if c in ("users_avg", "cqi_avg", "ul_noise_dbm") else v.round(0).astype("Int64")
            out[px + PRB_USED] = (g["prb_util_pct"] / 100 * PRB_AVAIL[rat]).round(3)
            out[px + PRB_AV] = PRB_AVAIL[rat]
            p = out_dir / f"pm_{rat}_{day}.csv.gz"
            out.to_csv(p, index=False)
            files.append(p)
        return files

    def parse_pm(self, in_dir):
        parts = []
        for p in sorted(in_dir.glob("pm_*.csv.gz")):
            rat = p.name.split("_")[1]
            px = PREFIX[rat]
            raw = pd.read_csv(p)
            t = pd.to_datetime(raw["Start Time"]).dt.tz_localize(LOCAL_TZ).dt.tz_convert("UTC")
            cells = [self._cell(ne, c.split("=")[1]) for ne, c in zip(raw["NE Name"], raw["Cell"])]
            df = pd.DataFrame({"time_utc": t, "cell_id": cells})
            for c, (name, scale) in PM_MAP.items():
                df[c] = raw[px + name] / scale
            df["prb_util_pct"] = raw[px + PRB_USED] / raw[px + PRB_AV] * 100
            parts.append(df)
        return pd.concat(parts, ignore_index=True)[["time_utc", "cell_id", *COUNTERS]]

    # ---------------- CM（MML 脚本）
    def _cmds(self, cid, params: dict) -> list[str]:
        local = parse_cell_id(cid)[2]
        groups: dict[str, list[str]] = {}
        for k, v in params.items():
            if v is None or k not in PARAMS:
                continue
            obj, attr, enc, _ = PARAMS[k]
            groups.setdefault(obj, []).append(f"{attr}={enc(v)}")
        return [f"MOD {obj}:LOCALCELLID={local},{','.join(a)};" for obj, a in groups.items()]

    def _ncell(self, verb, cid, nb):
        return f'{verb} INTRAFREQNCELL:LOCALCELLID={parse_cell_id(cid)[2]},NBRNE="{self.ne(nb)}",NBRCELLID={parse_cell_id(nb)[2]};'

    def export_cm(self, snapshot, rats, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        by_ne: dict[str, list[str]] = {}
        for cid, cfg in snapshot.items():
            lines = by_ne.setdefault(self.ne(cid), [])
            lines += self._cmds(cid, cfg["params"])
            lines += [self._ncell("ADD", cid, nb) for nb in cfg["neighbors"]]
        with open(path, "w") as f:
            for ne, lines in by_ne.items():
                f.write(f"//NE={ne}\n" + "\n".join(lines) + "\n")
        return path

    def _apply_mml(self, ne, line, snap=None):
        m = _MML.match(line.strip())
        verb, obj, args = m.group(1), m.group(2), _args(m.group(3))
        cid = self._cell(ne, args.pop("LOCALCELLID"))
        changes = []
        if obj == "INTRAFREQNCELL":
            nb = self._cell(args["NBRNE"], args["NBRCELLID"])
            changes.append(("neighbor_add" if verb == "ADD" else "neighbor_remove", nb))
        elif verb == "RST":
            changes.append(("cell_reset", None))
        else:
            for attr, val in args.items():
                k = ATTR2P[(obj, attr)]
                changes.append((k, PARAMS[k][3](val)))
        return cid, changes

    def parse_cm(self, path):
        snap: dict = {}
        ne = None
        for line in open(path):
            line = line.strip()
            if line.startswith("//NE="):
                ne = line[5:]
                continue
            if not line:
                continue
            cid, changes = self._apply_mml(ne, line)
            cfg = snap.setdefault(cid, dict(params={}, neighbors=[]))
            for k, v in changes:
                if k == "neighbor_add":
                    cfg["neighbors"].append(v)
                else:
                    cfg["params"][k] = v
        return snap

    def export_cm_log(self, records, rats, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w") as f:
            for r in records:
                cid, p = r["cell_id"], r["param"]
                if p == "neighbor_add":
                    cmd = self._ncell("ADD", cid, r["new"])
                elif p == "neighbor_remove":
                    cmd = self._ncell("RMV", cid, r["old"])
                elif p == "cell_reset":
                    cmd = f"RST CELL:LOCALCELLID={parse_cell_id(cid)[2]};"
                else:
                    cmd = self._cmds(cid, {p: r["new"]})[0]
                f.write(f"{_local(r['time_utc'])}|{r['operator']}|NE={self.ne(cid)}|{cmd}\n")
        return path

    def parse_cm_log(self, path):
        out = []
        for line in open(path):
            if not line.strip():
                continue
            ts, user, ne, cmd = line.rstrip("\n").split("|", 3)
            cid, changes = self._apply_mml(ne[3:], cmd)
            for k, v in changes:
                rec = dict(time_utc=_from_local(ts), cell_id=cid, param=k, operator=user, reason="")
                if k == "neighbor_remove":
                    rec.update(old=v, new=None)
                else:
                    rec.update(old=None, new=v)  # 华为操作日志不含旧值
                out.append(rec)
        return out

    # ---------------- FM
    def export_fm(self, alarms, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["告警流水号", "告警ID", "告警名称", "级别", "网元", "定位信息", "发生时间", "清除时间"])
            for a in alarms:
                aid, name = ALARMS[a["alarm_type"]]
                w.writerow([a["alarm_id"], aid, name, SEV[a["severity"]], self.ne(a["cell_id"]),
                            f"LocalCellId={parse_cell_id(a['cell_id'])[2]}", _local(a["raised_utc"]),
                            _local(a["cleared_utc"]) if a["cleared_utc"] else ""])
        return path

    def parse_fm(self, path):
        out = []
        with open(path, encoding="utf-8") as f:
            for row in csv.DictReader(f):
                out.append(dict(alarm_id=row["告警流水号"], cell_id=self._cell(row["网元"], row["定位信息"].split("=")[1]),
                                alarm_type=ALARM_R[int(row["告警ID"])], severity=SEV_R[row["级别"]],
                                raised_utc=_from_local(row["发生时间"]),
                                cleared_utc=_from_local(row["清除时间"]) if row["清除时间"] else None))
        return out
