"""厂商适配层基类。

每个厂商适配器负责两件事：
1. export_*：把统一模型的数据写成“该厂商风格”的原始文件（仿真网管北向接口的输出）
2. parse_*：把该厂商的原始文件解析回统一模型（这就是真实项目里最费工夫的“多厂商归一化”）

注意：计数器名、告警号、MML 命令、XML 结构均为“风格化模拟”，参考了各厂商公开资料的命名习惯，
但不是官方清单，不能直接对接真实网管。真实对接时只需替换映射表与解析器，上层不变。
"""
from __future__ import annotations

import math
from abc import ABC, abstractmethod
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

LOCAL_TZ = timezone(timedelta(hours=8))
RAT_CODE = {"GSM": "G", "UMTS": "U", "LTE": "L", "NR": "N"}
CODE_RAT = {v: k for k, v in RAT_CODE.items()}
SEVERITIES = ("critical", "major", "minor", "warning")


def is_nan(v) -> bool:
    return v is None or (isinstance(v, float) and math.isnan(v))


def parse_iso(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)


class VendorAdapter(ABC):
    name: str

    # ---------- 对象命名
    @abstractmethod
    def dn(self, cell_id: str) -> str: ...

    @abstractmethod
    def parse_dn(self, dn: str) -> str: ...

    # ---------- PM
    @abstractmethod
    def export_pm(self, pm: pd.DataFrame, out_dir: Path) -> list[Path]: ...

    @abstractmethod
    def parse_pm(self, in_dir: Path) -> pd.DataFrame: ...

    # ---------- CM 全量快照
    @abstractmethod
    def export_cm(self, snapshot: dict, rats: dict, path: Path) -> Path: ...

    @abstractmethod
    def parse_cm(self, path: Path) -> dict: ...

    # ---------- CM 变更日志
    @abstractmethod
    def export_cm_log(self, records: list[dict], rats: dict, path: Path) -> Path: ...

    @abstractmethod
    def parse_cm_log(self, path: Path) -> list[dict]: ...

    # ---------- FM
    @abstractmethod
    def export_fm(self, alarms: list[dict], path: Path) -> Path: ...

    @abstractmethod
    def parse_fm(self, path: Path) -> list[dict]: ...
