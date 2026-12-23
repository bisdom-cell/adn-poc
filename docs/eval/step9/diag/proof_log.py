"""事后诊断，不属于被测代码。重跑一次规则基线（确定性，和评测那次逐条相同），把每次“有没有好处”的检验（ClosedLoop._proof）的中间量记下来。

用法：python docs/eval/step9/diag/proof_log.py <配置> <种子> <输出目录>
      配置是 organic、stress、masked、delayed、overlapped、planned 之一；结果写到 <输出目录>/proof_log.json

报告 3.3 节里“好处为什么没有认出来”的说明来自这里。它只读不改：在原来的函数外面包一层，把输入和中间结果抄下来。
"""
import json, sys
import adn.loop as L
from adn import merit
from adn.onset import relief_at, relieved, MIN_SHARE, MIN_Z
from adn.agent_cli import main

cfg, seed, out = sys.argv[1], sys.argv[2], sys.argv[3]
ARGS = {"organic": "--overlap 4", "stress": "--overlap 4 --chained-faults 0.4 --side-effects 0.3", "masked": "--overlap 4 --masked-effects 0.5",
        "delayed": "--overlap 4 --side-effects 0.25 --masked-effects 0.25 --side-effect-delay 4", "overlapped": "--overlap 12",
        "planned": "--overlap 4 --planned-offsets 1.0"}[cfg]
log = []
orig = L.ClosedLoop._proof

def spy(self, case):
    res = orig(self, case)
    env, pol = self.env, self.gate.policy
    by_id = {c.get("change_id"): c for c in env.changes()}
    mine = self._undoable(case)
    recs = [by_id[e["change_id"]] for e in mine if e["change_id"] in by_id]
    row = dict(case=case.case_id, now=str(env.now), acted=str(case.acted_at), recs=[(r["cell_id"], r["param"], r.get("old"), r.get("new")) for r in recs],
               result=res and res["how"])
    if recs and len(recs) == len(mine):
        skipped = []
        def skip(c):
            m = self._moved_together(case, c, case.acted_at)
            if m is not None: skipped.append((c, m))
            return m is not None
        series = merit.relief_series(env, recs, case.acted_at, skip=skip)
        test = relief_at(env.pm, series, case.acted_at, env.now)
        own = {r["cell_id"] for r in recs}
        logged = [merit.logged_mistake(env, r, pol.protected_operators, pol.restore_lookback_hours) for r in recs]
        row.update(series=[f"{c}:{k}" for c, k, _ in series], skipped=skipped, logged=[bool(x) for x in logged],
                   normal=[bool(merit.back_to_normal(env, r)) for r in recs])
        if test is not None:
            e, se = test.eased()
            row.update(gain=round(float(test.gain), 1), eased=round(float(e), 2), se=round(float(se), 3), cuts=test.cuts,
                       levels={f"{c}:{k}": dict(before=round(float(x.before), 3), after=round(float(x.after), 3), jump=round(float(x.jump), 3),
                                                 jse=round(float(x.jump_se), 3)) for (c, k), x in test.levels.items()},
                       strict=bool(relieved(test, own)), loose=bool(relieved(test, own, MIN_SHARE)))
    log.append(row)
    return res

L.ClosedLoop._proof = spy
rc = main(["loop", "--sites", "200", "--faults", "16", "--seed", seed, "--hours", "120", "--unseen", "6", "--stale-alarms", "0.4",
           "--coincident-changes", "0.4", "--alarm-delay", "3", "--changelog-loss", "0.3", *ARGS.split(),
           "--diagnoser", "rules", "--planner", "template", "--workers", "1", "--label", "rules step9", "--out", out])
json.dump(log, open(out + "/proof_log.json", "w"), ensure_ascii=False, indent=1)
print("proof calls", len(log), "rc", rc)
