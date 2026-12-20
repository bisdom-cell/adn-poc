"""把工具返回的 JSON 渲染成紧凑文本，供 LLM 阅读。

JSON 里重复的键名、长时间戳、多位小数都很费 token。这里做三件事：
1. 同构的字典列表渲染成带表头的表格（键名只出现一次）；
2. KPI 统一写成“基线→当前（z 分数）”；
3. 时间戳缩写成“月-日 时:分”（UTC），数值按有效位数取整。
程序之间（MCP、测试、评测）仍然使用原始 JSON，这里只影响给模型看的文本。
"""
from __future__ import annotations

import json
import re

_ISO = re.compile(r"\d{4}-(\d\d)-(\d\d)T(\d\d):(\d\d)(?::\d\d(?:\.\d+)?)?(?:\+00:00|Z)?")


def short_time(s: str) -> str:
    return _ISO.sub(lambda m: f"{m.group(1)}-{m.group(2)} {m.group(3)}:{m.group(4)}", s)


def num(v) -> str:
    if v is None:
        return "-"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        if v != v:
            return "-"
        if v == int(v) and abs(v) < 1e9:
            return str(int(v))
        a = abs(v)
        if a < 1:
            return f"{v:.4f}".rstrip("0").rstrip(".")
        return f"{v:.4g}" if a < 1e4 else f"{v:.0f}"
    if isinstance(v, str):
        return short_time(v)
    return str(v)


def _scalar(v) -> bool:
    return v is None or isinstance(v, (str, int, float, bool))


def _is_kpi_dict(v) -> bool:
    return isinstance(v, dict) and bool(v) and all(isinstance(x, dict) and "current" in x for x in v.values())


def kpi_text(kpis: dict) -> str:
    """{kpi: {current, baseline, z}} -> 'rrc_sr 0.9893→0.9145(z-15); ...'"""
    parts = []
    for k, d in kpis.items():
        z = f"(z{num(float(d['z']))})" if d.get("z") is not None else ""
        parts.append(f"{k} {num(d.get('baseline'))}→{num(d.get('current'))}{z}")
    return "; ".join(parts)


def pair_text(current: dict, baseline: dict) -> str:
    return "; ".join(f"{k} {num(baseline.get(k))}→{num(v)}" for k, v in current.items()
                     if v is not None or baseline.get(k) is not None)


def _flat_row(row: dict) -> dict:
    out = {}
    if isinstance(row.get("current"), dict) and isinstance(row.get("baseline"), dict):
        row = dict(row)
        out_k = pair_text(row.pop("current"), row.pop("baseline"))
        row["kpis(基线→当前)"] = out_k
    for k, v in row.items():
        if _is_kpi_dict(v):
            out[f"{k}(基线→当前)"] = kpi_text(v)
        elif _scalar(v):
            out[k] = num(v)
        elif isinstance(v, list) and all(_scalar(x) for x in v):
            out[k] = "/".join(num(x) for x in v) if v else "-"
        elif isinstance(v, dict) and all(_scalar(x) for x in v.values()):
            for a, b in v.items():
                out[f"{k}.{a}"] = num(b)
        else:
            out[k] = short_time(json.dumps(v, ensure_ascii=False, default=str))
    return out


def table(rows: list[dict], pad: str = "") -> str:
    flat = [_flat_row(r) for r in rows]
    keys: list[str] = []
    for r in flat:
        for k in r:
            if k not in keys:
                keys.append(k)
    lines = [pad + " | ".join(keys)]
    lines += [pad + " | ".join(r.get(k, "-") for k in keys) for r in flat]
    return "\n".join(lines)


def compact(obj, indent: int = 0) -> str:
    pad = "  " * indent
    if isinstance(obj, dict):
        lines = []
        for k, v in obj.items():
            if v is None or v == [] or v == {} or v == "":
                continue
            if _is_kpi_dict(v):
                lines.append(f"{pad}{k}(基线→当前): {kpi_text(v)}")
            elif _scalar(v):
                lines.append(f"{pad}{k}: {num(v)}")
            elif isinstance(v, list) and all(_scalar(x) for x in v):
                lines.append(f"{pad}{k}: {', '.join(num(x) for x in v)}")
            elif isinstance(v, dict) and all(_scalar(x) for x in v.values()):
                lines.append(f"{pad}{k}: " + ", ".join(f"{a}={num(b)}" for a, b in v.items() if b is not None))
            else:
                lines.append(f"{pad}{k}:")
                lines.append(compact(v, indent + 1))
        return "\n".join(lines)
    if isinstance(obj, list):
        if obj and all(isinstance(x, dict) for x in obj):
            return table(obj, pad)
        return pad + ", ".join(num(x) if _scalar(x) else json.dumps(x, ensure_ascii=False, default=str) for x in obj)
    return pad + num(obj)


def render_tool_result(name: str, result: dict) -> str:
    """工具结果 -> 给模型看的文本。"""
    if isinstance(result, dict) and "error" in result and len(result) == 1:
        return f"错误：{result['error']}"
    return compact(result)
