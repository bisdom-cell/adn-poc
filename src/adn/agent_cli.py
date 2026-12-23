"""命令行：adn-agent rca | loop | matrix | replay

  adn-agent rca  --dataset data/eval --diagnoser llm --mode guided --planner llm --out runs/rca-llm
  adn-agent loop --sites 120 --faults 13 --hours 96 --diagnoser llm --planner llm --out runs/loop-llm
  adn-agent matrix --runs runs/step4/rca-* --out runs/step4/matrix.md
  adn-agent replay --run runs/loop-llm --run runs/loop-rules --out demo/   生成可回放的演示页面

用模型时需要环境变量 ADN_LLM_BASE_URL、ADN_LLM_MODEL、ADN_LLM_API_KEY（见 adn/llm.py）。
--diagnoser rules --planner template 不需要模型，可以离线跑通全流程。

鲁棒性评测（第 4 步）：rca 和 loop 都可以加观测扰动（--alarm-loss、--alarm-delay、--changelog-loss），
loop 还可以加场景难题（--unseen、--overlap、--stale-alarms、--coincident-changes）；离线数据集的场景难题在
adn-sim generate 时指定。matrix 把多次 rca 评测的结果汇总成一张对比表。

第 5 步改了安全门的两条规则和诊断之后的流程（见 adn/flow.py、adn/safety.py），第 6 步改了验证环节
（动作目标之外的异常先归因，再决定保留还是回滚），第 7 步修了归因的两处问题（核对异常开始的时间、把回滚当作一次试验），
第 8 步减少误回滚（症状没有恢复时，能证明改对了的修复保留下来），第 9 步改掉第 8 步的评测查出来的三处问题，缺省使用新的。
加 --compat step8 只关掉第 9 步的改动，--compat step7 再关掉第 8 步的，--compat step6 再关掉第 7 步的，--compat step5
再关掉第 6 步的，--compat step4 回到第 4 步的安全门、流程和提示词，用来在同一份数据上做前后对比。
loop 还可以加几类由下发触发的考题（--chained-faults、--side-effects、--masked-effects、--side-effect-delay，
见 adn/stress.py），用来考验证环节。
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from .agent.diagnoser import LLMDiagnoser, RuleDiagnoser
from .agent.planner import LLMPlanner, TemplatePlanner
from .cli import add_variant_args, shortfall_text, variant_from_args
from .env import NetworkEnv
from .evaluate import (ARM_NAMES, FaultWatch, evaluate_rca, load_labels, loop_report_md, loop_scorecard, loops_summary_md,
                       matrix_md, rca_report_md, stress_text)
from .fieldops import FieldOps
from .flow import FlowPolicy
from .llm import LLMClient
from .loop import ClosedLoop, LoopConfig
from .perturb import Perturbation
from .replay import build_replay, render_replay
from .safety import SafetyGate, SafetyPolicy
from .stress import ActionStress


LATEST = "step9"     # 缺省行为对应的步骤


def _components(a):
    old = a.compat == "step4"      # 第 4 步的安全门、流程和提示词
    policy = (SafetyPolicy.step4 if old else SafetyPolicy)(
        require_approval=a.autonomy == "approval", min_confidence=a.min_confidence,
        standing_alarm_days=a.standing_alarm_days)
    gate = SafetyGate(policy)
    flow = getattr(FlowPolicy, a.compat)() if a.compat else FlowPolicy()
    chat = None
    a.model_name = None
    if a.diagnoser == "llm" or a.planner == "llm":
        cli = LLMClient()
        a.model_name = cli.resolve_model()
        print(f"模型：{a.model_name} @ {cli.base_url}")
        chat = cli.chat
    version = 1 if old else 2
    diagnoser = RuleDiagnoser() if a.diagnoser == "rules" else LLMDiagnoser(chat, a.mode, version=version)
    planner = TemplatePlanner() if a.planner == "template" else LLMPlanner(chat, gate, version=version)
    print("安全门和流程：" + (f"{ARM_NAMES[a.compat]}（--compat {a.compat}）" if a.compat else f"{ARM_NAMES[LATEST]}（缺省）")
          + (f"；长期低级别告警超过 {a.standing_alarm_days:g} 天不计入" if a.standing_alarm_days else ""))
    return diagnoser, planner, gate, flow


def _perturbation(a) -> Perturbation | None:
    p = Perturbation(alarm_loss=a.alarm_loss, alarm_delay_hours=a.alarm_delay, changelog_loss=a.changelog_loss,
                     seed=a.perturb_seed)
    return p if p.any() else None


def _dump(path: Path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    json.dump(obj, open(path, "w"), ensure_ascii=False, indent=1, default=str)


def cmd_rca(a) -> int:
    diagnoser, planner, gate, flow = _components(a)
    t = time.time()
    env = NetworkEnv.from_dataset(a.dataset)
    env.perturb = _perturbation(a)
    labels = load_labels(a.dataset)
    print(f"数据集 {a.dataset}：{len(env.cell_ids())} 个小区，评测时刻 {env.now}（加载 {time.time() - t:.0f} 秒）")
    if env.perturb:
        print(f"观测扰动：{env.perturb.describe()}")

    def show(r):
        d = r["diagnosis"]
        print(f"  {r['incident_id']} {r['verdict']:<15} 诊断 {d['root_cause_type']} @ {d['root_cause_cell'] or '-'}"
              f"（{d['confidence']}）| 真值 {r['truth_type'] or '-'} @ {r['truth_cell'] or '-'}")

    res = evaluate_rca(env, labels, diagnoser, planner, gate, window_hours=a.window, workers=a.workers,
                       limit=a.limit, on_result=show, flow=flow)
    res.update(dataset=Path(a.dataset).name, condition=a.condition or ("perturbed" if env.perturb else "clean"),
               compat=a.compat)
    md = rca_report_md(res, f"RCA 评测：{Path(a.dataset).name}" + (f"（{a.condition}）" if a.condition else ""))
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
    diagnoser, planner, gate, flow = _components(a)
    t = time.time()
    horizon = a.history_days + -(-int(a.hours) // 24)
    env = NetworkEnv.live(n_sites=a.sites, history_days=a.history_days, n_faults=a.faults, seed=a.seed,
                          horizon_days=horizon, persistent=True, variant=variant_from_args(a))
    env.perturb = _perturbation(a)
    ops = FieldOps(env)
    watch = FaultWatch(env, ops)
    tests = dict(chained=a.chained_faults, side_effect=a.side_effects, masked=a.masked_effects,
                 side_delay_hours=a.side_effect_delay)
    stress = ActionStress(env, seed=a.seed, **tests) if a.chained_faults or a.side_effects or a.masked_effects else None
    print(f"仿真网络：{len(env.cell_ids())} 个小区，已有 {a.history_days} 天历史，当前 {env.now}（构建 {time.time() - t:.0f} 秒）")
    warn = shortfall_text(variant_from_args(a), env.scheduled)
    if warn:
        print(warn)
    if env.perturb:
        print(f"观测扰动：{env.perturb.describe()}")
    if stress:
        print(f"构造的考题：每次自动下发之后，{stress_text(tests)}")
    cfg = LoopConfig(cycle_hours=a.cycle_hours, observe_hours=a.observe_hours, workers=a.workers)
    loop = ClosedLoop(env, diagnoser, planner, gate, cfg, log=print, flow=flow)
    loop.run(a.hours, on_cycle=lambda lp, s: watch.poll())
    card = loop_scorecard(env, loop, watch, ops)
    if stress:
        card["stress"] = stress.scorecard(loop)
    md = loop_report_md(card, loop, f"L4 闭环评测：{a.sites} 站，{a.faults} 个故障，{a.hours:g} 小时")
    print("\n" + md.split("## 处置时间线")[0])
    if a.out:
        out = Path(a.out)
        _dump(out / "scorecard.json", card)
        _dump(out / "loop.json", loop.report())
        variant = variant_from_args(a)
        meta = dict(
            label=a.label or ("模型" if a.diagnoser == "llm" else "规则"), seed=a.seed, hours=a.hours,
            n_faults=len(env.sim.faults), model=a.model_name, mode=a.mode if a.diagnoser == "llm" else None,
            autonomy=a.autonomy, variant=vars(variant) if variant else None,
            arm=a.compat or LATEST, compat=a.compat, standing_alarm_days=a.standing_alarm_days,
            stress=tests if stress else None)
        _dump(out / "replay.json", build_replay(env, loop, card, watch, meta=meta))
        # 这次运行的配置，供 adn-agent loops 汇总多次运行时分组
        _dump(out / "run.json", dict(meta, sites=a.sites, faults=a.faults, diagnoser=a.diagnoser, planner=a.planner,
                                     perturbation=card["summary"].get("perturbation")))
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


def cmd_matrix(a) -> int:
    runs = []
    for d in a.runs:
        f = Path(d) / "results.json"
        if f.exists():
            runs.append(json.load(open(f)))
    if not runs:
        print("没有找到任何 results.json")
        return 1
    md = matrix_md(runs, a.title)
    print(md)
    if a.out:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(md)
    return 0


def cmd_loops(a) -> int:
    runs = []
    for d in a.runs:
        meta, card = Path(d) / "run.json", Path(d) / "scorecard.json"
        if meta.exists() and card.exists():
            runs.append(dict(meta=json.load(open(meta)), card=json.load(open(card))))
    if not runs:
        print("没有找到任何带 run.json 和 scorecard.json 的运行目录")
        return 1
    md = loops_summary_md(runs, a.title)
    print(md)
    if a.out:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(md)
    return 0


def cmd_replay(a) -> int:
    try:
        files = render_replay(a.run, a.out, a.title, a.single_file)
    except FileNotFoundError as e:
        print(e)
        return 1
    print("已生成：" + "、".join(str(f) for f in files))
    if not a.single_file:
        print("这两个文件要放在一起，通过网页服务访问（例如在该目录下运行 python -m http.server）；"
              "想要双击就能打开的单个文件，加 --single-file。")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="adn-agent", description="ADN RCA Agent 与 L4 闭环")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--alarm-loss", type=float, default=0.0,
                       help="观测扰动：这个比例的站点硬件、传输、时钟告警采集不到（0~1）")
        p.add_argument("--alarm-delay", type=float, default=0.0, help="观测扰动：告警晚多少小时才能看到")
        p.add_argument("--changelog-loss", type=float, default=0.0, help="观测扰动：这个比例的人工变更没有记录（0~1）")
        p.add_argument("--perturb-seed", type=int, default=0)
        p.add_argument("--diagnoser", choices=("llm", "rules"), default="llm")
        p.add_argument("--mode", choices=("guided", "autonomous"), default="guided", help="模型诊断方式")
        p.add_argument("--planner", choices=("llm", "template"), default="llm")
        p.add_argument("--autonomy", choices=("auto", "approval"), default="auto",
                       help="auto=安全门通过即自动下发（L4）；approval=写操作一律等人工批准（L3）")
        p.add_argument("--min-confidence", type=float, default=0.7, help="自动下发要求的最低诊断置信度")
        p.add_argument("--standing-alarm-days", type=float,
                       help="实验性：低级别硬件告警持续超过这么多天后，不再阻止本站的参数调整（缺省不开）")
        p.add_argument("--compat", choices=("step4", "step5", "step6", "step7", "step8"),
                       help="用以前的行为，做前后对比：step8=只关掉第 9 步的改动；step7=再关掉第 8 步的改动；step6=再关掉第 7 步的改动；"
                            "step5=再关掉第 6 步对验证环节的改动；"
                            "step4=用第 4 步的安全门、流程和提示词（之后的改动全部关掉）")
        p.add_argument("--workers", type=int, default=4, help="并行诊断的事件数")
        p.add_argument("--out", help="结果输出目录")

    r = sub.add_parser("rca", help="在离线数据集上做 RCA 评测（不下发）")
    r.add_argument("--dataset", required=True)
    r.add_argument("--window", type=float, default=24, help="检测窗口（小时）")
    r.add_argument("--limit", type=int, help="只评测前 N 个事件")
    r.add_argument("--condition", help="这次评测的条件名称（写进结果，供 matrix 汇总时分组）")
    common(r)
    lp = sub.add_parser("loop", help="在在线仿真网络上跑 L4 闭环")
    lp.add_argument("--sites", type=int, default=120)
    lp.add_argument("--faults", type=int, default=13)
    lp.add_argument("--seed", type=int, default=7)
    lp.add_argument("--history-days", type=int, default=2, help="闭环开始前的健康历史天数")
    lp.add_argument("--hours", type=float, default=96, help="闭环运行的仿真时长")
    lp.add_argument("--cycle-hours", type=float, default=6)
    lp.add_argument("--observe-hours", type=float, default=6)
    lp.add_argument("--label", help="这次运行在回放页面上的名称（缺省按诊断器叫“模型”或“规则”）")
    lp.add_argument("--chained-faults", type=float, default=0.0,
                    help="考题：每次自动下发之后，以这个概率在附近再出一个与它无关的独立故障（0~1）")
    lp.add_argument("--side-effects", type=float, default=0.0,
                    help="考题：每次自动下发以这个概率带来一个副作用（旁边小区下行干扰抬高），只有回滚才会消失（0~1）")
    lp.add_argument("--masked-effects", type=float, default=0.0,
                    help="考题：每次自动下发以这个概率带来一个副作用，同时受害小区旁边还出一个真实的独立故障（0~1）")
    lp.add_argument("--side-effect-delay", type=float, default=0.0,
                    help="考题：副作用在下发之后 0 到这么多小时里才出现（缺省立刻出现）")
    add_variant_args(lp)
    common(lp)
    mx = sub.add_parser("matrix", help="把多次 rca 评测的结果汇总成对比表")
    mx.add_argument("--runs", nargs="+", required=True, help="rca 评测的输出目录（可以多个）")
    mx.add_argument("--title", default="RCA 评测矩阵")
    mx.add_argument("--out", help="把汇总表写到这个 Markdown 文件")
    ls = sub.add_parser("loops", help="把多次闭环运行（不同种子、不同流程）的结果汇总成对比表")
    ls.add_argument("--runs", nargs="+", required=True, help="adn-agent loop 的输出目录（可以多个）")
    ls.add_argument("--title", default="闭环评测汇总")
    ls.add_argument("--out", help="把汇总表写到这个 Markdown 文件")
    rp = sub.add_parser("replay", help="把闭环运行结果生成可回放的演示页面")
    rp.add_argument("--run", action="append", required=True,
                    help="adn-agent loop 的输出目录；给两次（同一个场景的两次运行）可以在页面上对比")
    rp.add_argument("--out", required=True, help="输出目录；加 --single-file 时是输出的 HTML 文件名")
    rp.add_argument("--title", help="页面标题")
    rp.add_argument("--single-file", action="store_true", help="把数据内嵌进页面，生成单个 HTML 文件")
    a = ap.parse_args(argv)
    return {"rca": cmd_rca, "loop": cmd_loop, "matrix": cmd_matrix, "loops": cmd_loops, "replay": cmd_replay}[a.cmd](a)


if __name__ == "__main__":
    raise SystemExit(main())
