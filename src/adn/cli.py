"""命令行：adn-sim generate --out data/sample"""
from __future__ import annotations

import argparse
import json

from .generate import generate_dataset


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
    a = ap.parse_args(argv)
    if a.cmd == "generate":
        m = generate_dataset(a.out, a.sites, a.days, a.faults, a.seed, persistent=a.persistent)
        print(json.dumps(m, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
