"""统一（厂商无关）的配置参数模型。

所有参数都用物理单位表示（dB、dBm、度、毫秒），厂商适配层负责与各厂商的单位、命名互转。
L4 闭环中的“安全门”会用这里的取值范围做第一道校验。
"""
from __future__ import annotations

RATS = ("GSM", "UMTS", "LTE", "NR")

# 各制式的缺省参数（仿真基线）
RAT_DEFAULTS: dict[str, dict] = {
    "GSM": dict(tx_power_dbm=43.0, e_tilt_deg=4.0, a3_offset_db=3.0, hysteresis_db=1.0, ttt_ms=320, cio_db=0.0),
    "UMTS": dict(tx_power_dbm=43.0, e_tilt_deg=5.0, a3_offset_db=3.0, hysteresis_db=1.0, ttt_ms=320, cio_db=0.0),
    "LTE": dict(tx_power_dbm=46.0, e_tilt_deg=6.0, a3_offset_db=3.0, hysteresis_db=1.0, ttt_ms=320, cio_db=0.0),
    "NR": dict(tx_power_dbm=49.0, e_tilt_deg=8.0, a3_offset_db=3.0, hysteresis_db=1.0, ttt_ms=320, cio_db=0.0),
}

RAT_BAND = {"GSM": "900", "UMTS": "2100", "LTE": "1800", "NR": "3500"}
PCI_MAX = {"LTE": 503, "NR": 1007}

TTT_CHOICES = (0, 40, 64, 80, 100, 128, 160, 256, 320, 480, 512, 640, 1024, 1280, 2560, 5120)

# name -> spec
PARAM_SPECS: dict[str, dict] = {
    "e_tilt_deg": dict(kind="float", min=0.0, max=15.0, desc="电子下倾角（度）"),
    "tx_power_dbm": dict(kind="float", min=30.0, max=53.0, desc="最大发射功率（dBm）"),
    "a3_offset_db": dict(kind="float", min=-3.0, max=15.0, desc="A3 事件偏置（dB），切换门限"),
    "hysteresis_db": dict(kind="float", min=0.0, max=10.0, desc="A3 迟滞（dB）"),
    "ttt_ms": dict(kind="choice", choices=TTT_CHOICES, desc="A3 触发时间（ms）"),
    "cio_db": dict(kind="float", min=-10.0, max=10.0, desc="小区个体偏置（dB）"),
    "pci": dict(kind="int", min=0, max=1007, rats=("LTE", "NR"), desc="物理小区标识"),
    "mlb_enabled": dict(kind="bool", desc="负载均衡（MLB）开关"),
    "admin_state": dict(kind="choice", choices=("UNLOCKED", "LOCKED"), desc="管理状态"),
}


class ParamError(ValueError):
    pass


def validate_param(rat: str, name: str, value):
    """校验并规整参数值；非法时抛 ParamError。"""
    spec = PARAM_SPECS.get(name)
    if spec is None:
        raise ParamError(f"unknown parameter: {name}")
    if "rats" in spec and rat not in spec["rats"]:
        raise ParamError(f"parameter {name} not applicable to {rat}")
    kind = spec["kind"]
    if kind == "float":
        v = float(value)
        if not spec["min"] <= v <= spec["max"]:
            raise ParamError(f"{name}={v} out of range [{spec['min']}, {spec['max']}]")
        return round(v, 1)
    if kind == "int":
        v = int(value)
        hi = PCI_MAX.get(rat, spec["max"]) if name == "pci" else spec["max"]
        if not spec["min"] <= v <= hi:
            raise ParamError(f"{name}={v} out of range [{spec['min']}, {hi}]")
        return v
    if kind == "bool":
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "on", "yes")
        return bool(value)
    if kind == "choice":
        v = int(value) if name == "ttt_ms" else value
        if v not in spec["choices"]:
            raise ParamError(f"{name}={value} not in {spec['choices']}")
        return v
    raise ParamError(f"bad spec for {name}")
