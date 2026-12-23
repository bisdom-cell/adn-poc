"""事后拆分，不属于被测代码。只关掉第 9 步的某几个开关，其余照常，跑一条 adn-agent 命令。

用法：python docs/eval/step9/diag/ablate.py <要关掉的开关，逗号分隔> <adn-agent 的参数...>
      开关是 own_correction（第 1 处）、strict_leftovers（第 2 处）、flat_is_unrelated（第 3 处）。
      例：python docs/eval/step9/diag/ablate.py strict_leftovers loop --sites 200 --faults 16 --seed 1399 --hours 120 ...

报告 3.6 节用它核对了两处改动各自的账：在两组流程有差别的 7 个种子和种子 1229 上各关掉一处重跑（16 次运行）。
只关第 2 处时，第 2 处起过作用的 4 个种子和第 8 步的流程逐案相同，第 1 处起过作用的 3 个种子和第 9 步逐案相同；
只关第 1 处时正好反过来；种子 1229 怎么开都相同。
命令行上不要再加 --compat（那会把三处一起关掉）。
"""
import sys

import adn.agent_cli as cli
from adn.flow import FlowPolicy

off = [k for k in sys.argv[1].split(",") if k]


class Patched:
    """代替 FlowPolicy()：缺省的流程，只把点名的开关关掉。"""

    def __new__(cls):
        return FlowPolicy(**{k: False for k in off})


cli.FlowPolicy = Patched
sys.exit(cli.main(sys.argv[2:]))
