"""诊断 Agent：输入一个事件，输出结构化的根因结论。

三种实现，接口相同（diagnose(env, incident, evidence) -> (Diagnosis, AgentTrace | None)）：
- RuleDiagnoser      规则基线，不用模型。
- LLMDiagnoser guided      先跑确定性的取证流程，把标准证据包交给模型判断，模型可以再调工具补充。省 token、稳定。
- LLMDiagnoser autonomous  只给模型事件概况，取证路径完全由模型自己决定。更能体现 Agent 能力，也更贵。

模型只拿到只读工具，结论通过 submit_diagnosis 这个“终止工具”提交，提交内容不合法会被打回重填。
"""
from __future__ import annotations

from typing import Callable

from ..env import NetworkEnv
from ..llm import AgentTrace, run_tool_loop
from ..render import render_tool_result
from ..tools import openai_tools
from .evidence import collect_evidence
from .incidents import Incident
from .prompts import DIAGNOSER_SYSTEM, DIAGNOSER_SYSTEM_V2, diagnoser_user
from .rules import diagnose_rules
from .schema import DIAGNOSIS_TOOL, DIAGNOSIS_TOOL_V2, Diagnosis, validate_diagnosis

# 诊断阶段可用的只读工具。事件已经给定，所以不需要全网检测类工具
DIAGNOSE_TOOLS = ("get_cell_info", "get_kpi_summary", "get_kpi_timeseries", "estimate_onset", "get_alarms",
                  "get_cm_changes", "check_param_baseline", "check_pci", "get_neighbor_analysis", "search_knowledge")


def read_tools(names: tuple[str, ...]) -> list[dict]:
    by_name = {t["function"]["name"]: t for t in openai_tools(include_writes=False)}
    return [by_name[n] for n in names]


class RuleDiagnoser:
    name = "rules"

    def diagnose(self, env: NetworkEnv, inc: Incident, ev: dict | None = None) -> tuple[Diagnosis, None]:
        return diagnose_rules(env, inc, ev or collect_evidence(env, inc)), None


class LLMDiagnoser:
    def __init__(self, chat: Callable[..., dict], mode: str = "guided", max_steps: int | None = None,
                 max_prompt_tokens: int | None = None, version: int = 2, multi: bool | None = None):
        """version=2（缺省）用第 5 步的提示词和提交工具：可以多报独立根因、指明肇事变更、参考处置记录。
        version=1 与第 4 步完全一致。multi=False 时即使模型多报了根因也只取主根因。"""
        if mode not in ("guided", "autonomous"):
            raise ValueError("mode 只能是 guided 或 autonomous")
        self.chat, self.mode = chat, mode
        self.max_steps = max_steps or (7 if mode == "guided" else 14)
        self.max_prompt_tokens = max_prompt_tokens
        self.version = version
        self.multi = version >= 2 if multi is None else (multi and version >= 2)
        self.name = f"llm-{mode}"

    def diagnose(self, env: NetworkEnv, inc: Incident, ev: dict | None = None) -> tuple[Diagnosis, AgentTrace]:
        ev = ev or collect_evidence(env, inc)
        v2 = self.version >= 2
        trace = run_tool_loop(
            self.chat, env, DIAGNOSER_SYSTEM_V2 if v2 else DIAGNOSER_SYSTEM, diagnoser_user(ev, self.mode),
            max_steps=self.max_steps, tools=read_tools(DIAGNOSE_TOOLS) + [DIAGNOSIS_TOOL_V2 if v2 else DIAGNOSIS_TOOL],
            terminal={"submit_diagnosis": lambda a: validate_diagnosis(env, inc.incident_id, a, inc.rat, multi=v2)},
            render=render_tool_result, force_final="submit_diagnosis", max_prompt_tokens=self.max_prompt_tokens)
        diag = trace.result
        if not isinstance(diag, Diagnosis):  # 模型出错或始终没有提交合法结论：按原因不明处理，交给人工
            why = trace.error or f"模型没有提交合法结论（{trace.stopped}）"
            diag = Diagnosis(inc.incident_id, "unknown", inc.cell_ids[0], 0.0, [why], "诊断失败，转人工")
        if not self.multi:
            diag.others = []
        diag.source = self.name
        for o in diag.others:
            o.source = self.name
        diag.usage = trace.usage()
        return diag, trace
