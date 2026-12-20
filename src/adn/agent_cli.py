"""命令行：adn-agent rca | loop

  adn-agent rca  --dataset data/eval --diagnoser llm --mode guided --planner llm --out runs/rca-llm
  adn-agent loop --sites 120 --faults 13 --hours 96 --diagnoser llm --planner llm --out runs/loop-llm

用模型时需要环境变量 ADN_LLM_BASE_URL、ADN_LLM_MODEL、ADN_LLM_API_KEY（见 adn/llm.py）。
--diagnoser rules --planner template 不需要模型，可以离线跑通全流程。
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from .agent.diagnoser import LLMDiagnoser, RuleDiagnoser
from .agent.planner import LLMPlanner, TemplatePlanner
from .env import NetworkEnv
from .evaluate import FaultWatch, evaluate_rca, load_labels, loop_report_md, loop_scorecard, rca_report_md
from .fieldops import FieldOps
from .llm import LLMClient
from .loop import ClosedLoop, LoopConfig
from .safety import SafetyGate, SafetyPolicy


def _components(a):
    gate = SafetyGate(SafetyPolicy(require_approval=a.autonomy == "approval", min_confidence=a.min_confidence))
    chat = None
    if a.diagnoser == "llm" or a.planner == "llm":
        cli = LLMClient()
        print(f"模型：{cli.resolve_model()} @ {cli.base_url}")
        chat = cli.chat
    diagnoser = RuleDiagnoser() if a.diagnoser == "rules" else LLMDiagnoser(chat, a.mode)
    planner = TemplatePlanner() if a.planner == "template" else LLMPlanner(chat, gate)
    return diagnoser, planner, gate


def _dump(path: Path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    json.dump(obj, open(path, "w"), ensure_ascii=False, indent=1, default=str)


def cmd_rca(a) -> int:
    diagnoser, planner, gate = _components(a)
    t = time.time()
    env = NetworkEnv.from_dataset(a.dataset)
    labels = load_labels(a.dataset)
    print(f"数据集 {a.dataset}：{len(env.cell_ids())} 个小区，评测时刻 {env.now}（加载 {time.time() - t:.0f} 秒）")

    def show(r):
        d = r["diagnosis"]
        print(f"  {r['incident_id']} {r['verdict']:<15} 诊断 {d['root_cause_type']} @ {d['root_cause_cell'] or '-'}"
              f"（{d['confidence']}）| 真值 {r['truth_type'] or '-'} @ {r['truth_cell'] or '-'}")

    res = evaluate_rca(env, labels, diagnoser, planner, gate, window_hours=a.window, workers=a.workers,
                       limit=a.limit, on_result=show)
    md = rca_report_md(res, f"RCA 评测：{Path(a.dataset).name}")
    print("\n" + md.split("## 逐个事件")[0])
    if a.out:
        out = Path(a.out)
        traces = {r["incident_id"]: r.pop("traces") for r in res["incidents"]}
        _dump(out / "results.json", res)
        (out / "report.md").write_text(md)
        for iid, tr in traces.items():
            _dump(out / "traces" / f"{iid}.json", tr)
        print(f"结果已写入 {out}/")
    return 0


def cmd_loop(a) -> int:
    diagnoser, planner, gate = _components(a)
    t = time.time()
    horizon = a.history_days + -(-int(a.hours) // 24)
    env = NetworkEnv.live(n_sites=a.sites, history_days=a.history_days, n_faults=a.faults, seed=a.seed,
                          horizon_days=horizon, persistent=True)
    ops = FieldOps(env)
    watch = FaultWatch(env)
    print(f"仿真网络：{len(env.cell_ids())} 个小区，已有 {a.history_days} 天历史，当前 {env.now}（构建 {time.time() - t:.0f} 秒）")
    cfg = LoopConfig(cycle_hours=a.cycle_hours, observe_hours=a.observe_hours, workers=a.workers)
    loop = ClosedLoop(env, diagnoser, planner, gate, cfg, log=print)
    loop.run(a.hours, on_cycle=lambda lp, s: watch.poll())
    card = loop_scorecard(env, loop, watch, ops)
    md = loop_report_md(card, loop, f"L4 闭环评测：{a.sites} 站，{a.faults} 个故障，{a.hours:g} 小时")
    print("\n" + md.split("## 处置时间线")[0])
    if a.out:
        out = Path(a.out)
        _dump(out / "scorecard.json", card)
        _dump(out / "loop.json", loop.report())
        (out / "report.md").write_text(md)
        with open(out / "audit.jsonl", "w") as f:
            for rec in gate.audit:
                f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
        for c in loop.cases:
            tr = {k: dict(usage=v.usage(), stopped=v.stopped, error=v.error, messages=v.messages)
                  for k, v in c.traces.items() if v is not None}
            if tr:
                _dump(out / "traces" / f"{c.case_id}.json", tr)
        print(f"结果已写入 {out}/")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="adn-agent", description="ADN RCA Agent 与 L4 闭环")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--diagnoser", choices=("llm", "rules"), default="llm")
        p.add_argument("--mode", choices=("guided", "autonomous"), default="guided", help="模型诊断方式")
        p.add_argument("--planner", choices=("llm", "template"), default="llm")
        p.add_argument("--autonomy", choices=("auto", "approval"), default="auto",
                       help="auto=安全门通过即自动下发（L4）；approval=写操作一律等人工批准（L3）")
        p.add_argument("--min-confidence", type=float, default=0.7, help="自动下发要求的最低诊断置信度")
        p.add_argument("--workers", type=int, default=4, help="并行诊断的事件数")
        p.add_argument("--out", help="结果输出目录")

    r = sub.add_parser("rca", help="在离线数据集上做 RCA 评测（不下发）")
    r.add_argument("--dataset", required=True)
    r.add_argument("--window", type=float, default=24, help="检测窗口（小时）")
    r.add_argument("--limit", type=int, help="只评测前 N 个事件")
    common(r)
    lp = sub.add_parser("loop", help="在在线仿真网络上跑 L4 闭环")
    lp.add_argument("--sites", type=int, default=120)
    lp.add_argument("--faults", type=int, default=13)
    lp.add_argument("--seed", type=int, default=7)
    lp.add_argument("--history-days", type=int, default=2, help="闭环开始前的健康历史天数")
    lp.add_argument("--hours", type=float, default=96, help="闭环运行的仿真时长")
    lp.add_argument("--cycle-hours", type=float, default=6)
    lp.add_argument("--observe-hours", type=float, default=6)
    common(lp)
    a = ap.parse_args(argv)
    return cmd_rca(a) if a.cmd == "rca" else cmd_loop(a)


if __name__ == "__main__":
    raise SystemExit(main())
