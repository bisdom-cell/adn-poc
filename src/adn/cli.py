"""命令行：adn-sim generate --out data/sample"""
from __future__ import annotations

import argparse
import json

from .generate import Variant, generate_dataset


def add_variant_args(p):
    """第 4 步鲁棒性评测用的场景选项，缺省全部关闭。"""
    p.add_argument("--unseen", type=int, default=0, help="追加多少个 Agent 没见过的故障")
    p.add_argument("--overlap", type=int, default=0, help="给多少个故障在同站或邻站再叠一个不同类型的故障")
    p.add_argument("--stale-alarms", type=float, default=0.0,
                   help="多大比例的无告警故障小区上挂一条与故障无关的长期驻波告警（0~1）")
    p.add_argument("--coincident-changes", type=float, default=0.0,
                   help="多大比例的物理、话务故障在发生前一小时内同小区正好有一次无关的日常变更（0~1）")
    p.add_argument("--planned-offsets", type=float, default=0.0,
                   help="多大比例的物理、话务故障旁边，有一个小区的下倾角或功率按规划就偏离典型值（0~1）")


def variant_from_args(a) -> Variant | None:
    v = Variant(a.unseen, a.overlap, a.stale_alarms, a.coincident_changes, a.planned_offsets)
    return v if v.any() else None


def shortfall_text(variant: Variant | None, scheduled: dict) -> str | None:
    """要求的难题没有全部排上时给一句提示（网络太小、基础故障太多时会这样）。"""
    if variant is None:
        return None
    short = [f"{name}要求 {want} 个，只排上 {scheduled.get(key, 0)} 个"
             for key, name, want in (("unseen", "没见过的故障", variant.unseen), ("overlap", "故障叠加", variant.overlap))
             if scheduled.get(key, 0) < want]
    return ("注意：" + "；".join(short) + "。可以加大 --sites 或者减少 --faults。") if short else None


def main(argv=None):
    ap = argparse.ArgumentParser(prog="adn-sim", description="ADN 多厂商无线网络仿真数据生成")
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("generate", help="生成仿真数据集")
    g.add_argument("--out", required=True)
    g.add_argument("--sites", type=int, default=200)
    g.add_argument("--days", type=int, default=7)
    g.add_argument("--faults", type=int, default=15)
    g.add_argument("--seed", type=int, default=42)
    g.add_argument("--persistent", action="store_true", help="故障持续到数据集结束（评测用，13 类故障都能考到）")
    add_variant_args(g)
    a = ap.parse_args(argv)
    if a.cmd == "generate":
        m = generate_dataset(a.out, a.sites, a.days, a.faults, a.seed, persistent=a.persistent,
                             variant=variant_from_args(a))
        print(json.dumps(m, ensure_ascii=False, indent=1))
        warn = shortfall_text(variant_from_args(a), m["scheduled"])
        if warn:
            print(warn)


if __name__ == "__main__":
    main()
