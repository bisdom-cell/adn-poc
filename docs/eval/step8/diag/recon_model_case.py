"""事后重建，不属于被测代码。模型的运行不能原样重跑，所以在同一个种子的仿真世界里（overlapped，种子 967），
在同一时刻做同一次下发（12-06 18:00 把 S0075-NR-2 的 tx_power_dbm 改回 49），6 小时后把“有没有好处”的检验的中间量算出来。
这不是模型那次运行本身：闭环的其余部分由规则基线驱动，噪声也不同。报告 4.3 节的表来自这里。

用法：python docs/eval/step8/diag/recon_model_case.py <输出目录>
"""
import json, sys, io, contextlib
import pandas as pd
import adn.loop as L
from adn import merit
from adn.onset import relief_at, relieved, MIN_SHARE
from adn.agent_cli import main

CELL, PARAM, VALUE = "S0075-NR-2", "tx_power_dbm", 49.0
AT, CHECK = pd.Timestamp("2026-12-06T18:00", tz="UTC"), pd.Timestamp("2026-12-07T00:00", tz="UTC")
OUT = sys.argv[1]
state = {}
orig = L.ClosedLoop.run_cycle

def spy(self):
    env = self.env
    if env.now == AT and "rec" not in state:
        state["rec"] = env.apply_cm_change(CELL, PARAM, VALUE, operator="adn-agent", reason="post-hoc reconstruction")
    if env.now == CHECK and "out" not in state:
        by_id = {c.get("change_id"): c for c in env.changes()}
        rec = by_id[state["rec"]["change_id"]] if isinstance(state["rec"], dict) and state["rec"].get("change_id") in by_id else None
        row = dict(rec=str(state["rec"])[:300])
        if rec:
            series = merit.relief_series(env, [rec], AT)
            test = relief_at(env.pm, series, AT, env.now)
            pol = self.gate.policy
            row.update(series=[f"{c}:{k}" for c, k, _ in series], logged=bool(merit.logged_mistake(env, rec, pol.protected_operators, pol.restore_lookback_hours)),
                       normal=bool(merit.back_to_normal(env, rec)))
            if test is not None:
                e, se = test.eased()
                row.update(gain=round(float(test.gain), 1), eased=round(float(e), 3), se=round(float(se), 3),
                           levels={f"{c}:{k}": dict(before=round(float(x.before), 4), after=round(float(x.after), 4), jump=round(float(x.jump), 4),
                                                     jse=round(float(x.jump_se), 4)) for (c, k), x in test.levels.items()},
                           strict=bool(relieved(test, {CELL})), loose=bool(relieved(test, {CELL}, MIN_SHARE)))
        state["out"] = row
        later = [c for c in env.changes() if c.get("cell_id") == CELL]
        state["changes_on_cell"] = [(str(c.get("time_utc"))[:16], c.get("param"), c.get("old"), c.get("new"), c.get("operator")) for c in later]
    return orig(self)

L.ClosedLoop.run_cycle = spy
with contextlib.redirect_stdout(io.StringIO()):
    main(["loop", "--sites", "200", "--faults", "16", "--seed", "967", "--hours", "120", "--unseen", "6", "--stale-alarms", "0.4",
          "--coincident-changes", "0.4", "--alarm-delay", "3", "--changelog-loss", "0.3", "--overlap", "12",
          "--diagnoser", "rules", "--planner", "template", "--workers", "1", "--label", "recon", "--out", OUT])
print(json.dumps(dict(test=state.get("out"), changes_on_cell=state.get("changes_on_cell")), ensure_ascii=False, indent=1))
