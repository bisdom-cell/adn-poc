"""观测扰动：Agent 看到的告警和变更日志不完整，或者来得晚。网络本身（PM、真实配置、故障）不变。

现网里这两类数据经常不齐：告警采集链路中断、告警被屏蔽或映射丢失、近端维护和脚本操作没有留下变更记录、
跨系统同步有延迟。扰动只作用在 Agent 侧读取告警和变更日志的两个入口（NetworkEnv.alarms / changes），
所以诊断、决策、安全门看到的都是扰动后的数据；评测脚本和现场处理仿真读的是没有扰动的原始数据。

哪条记录被拿掉由记录本身的哈希决定，和调用顺序无关：同一个 seed 下反复读取，结果始终一致。
"""
from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass

import pandas as pd

# 对诊断有用的告警类型。风扇、温度一类的噪声告警本来就不作为证据，不在扰动范围内
DIAGNOSTIC_ALARMS = ("RF_UNIT_FAILURE", "VSWR_HIGH", "SYNC_LOSS", "TRANSPORT_LINK_FAILURE")
# Agent 自己下发的变更一定有记录（回滚要靠它），不会被拿掉
PROTECTED_OPERATORS = ("adn-agent",)


def _u(*parts) -> float:
    """由若干字段确定的 [0, 1) 均匀数。"""
    h = hashlib.blake2b("|".join(str(p) for p in parts).encode(), digest_size=8).digest()
    return int.from_bytes(h, "big") / 2 ** 64


@dataclass(frozen=True)
class Perturbation:
    alarm_loss: float = 0.0         # 这个比例的站点，诊断类告警完全采集不到（1.0 表示全网都采集不到）
    alarm_delay_hours: float = 0.0  # 告警（包括告警清除）晚多久才能被看到
    changelog_loss: float = 0.0     # 这个比例的人工变更没有留下记录（当前配置仍然是真实的）
    seed: int = 0
    alarm_types: tuple[str, ...] = DIAGNOSTIC_ALARMS

    def any(self) -> bool:
        return bool(self.alarm_loss or self.alarm_delay_hours or self.changelog_loss)

    def to_dict(self) -> dict:
        return asdict(self)

    def describe(self) -> str:
        parts = []
        if self.alarm_loss:
            parts.append(f"{self.alarm_loss:.0%} 的站点硬件、传输、时钟告警采集不到")
        if self.alarm_delay_hours:
            parts.append(f"告警晚 {self.alarm_delay_hours:g} 小时才能看到")
        if self.changelog_loss:
            parts.append(f"{self.changelog_loss:.0%} 的人工变更没有记录")
        return "；".join(parts) or "无扰动"

    # ------------------------------------------------------------------ 过滤
    def filter_alarms(self, alarms: list[dict], now: pd.Timestamp) -> list[dict]:
        cutoff = (now - pd.Timedelta(hours=self.alarm_delay_hours)).isoformat() if self.alarm_delay_hours else None
        out = []
        for a in alarms:
            if a["alarm_type"] in self.alarm_types:
                if self.alarm_loss and _u(self.seed, "alarm", a["cell_id"].split("-")[0]) < self.alarm_loss:
                    continue
                if cutoff is not None:
                    if a["raised_utc"] > cutoff:
                        continue
                    if a.get("cleared_utc") and a["cleared_utc"] > cutoff:
                        a = dict(a, cleared_utc=None)
            out.append(a)
        return out

    def filter_changes(self, changes: list[dict]) -> list[dict]:
        if not self.changelog_loss:
            return changes
        out = []
        for r in changes:
            if r.get("operator") not in PROTECTED_OPERATORS and \
                    _u(self.seed, "change", r.get("time_utc"), r["cell_id"], r["param"]) < self.changelog_loss:
                continue
            out.append(r)
        return out
