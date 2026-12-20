"""私有化模型客户端：OpenAI 兼容接口（vLLM），只用标准库，不依赖任何云服务 SDK。

环境变量：
  ADN_LLM_BASE_URL  缺省 http://localhost:8000/v1
  ADN_LLM_MODEL     缺省取服务端 /models 的第一个
  ADN_LLM_API_KEY   缺省 EMPTY（vLLM 本地部署不校验）
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Callable

from .env import NetworkEnv
from .tools import call_tool, openai_tools


class LLMError(RuntimeError):
    pass


@dataclass
class LLMClient:
    base_url: str = field(default_factory=lambda: os.environ.get("ADN_LLM_BASE_URL", "http://localhost:8000/v1"))
    model: str | None = field(default_factory=lambda: os.environ.get("ADN_LLM_MODEL"))
    api_key: str = field(default_factory=lambda: os.environ.get("ADN_LLM_API_KEY", "EMPTY"))
    timeout: float = 300.0
    temperature: float = 0.2
    max_tokens: int = 2048

    def _request(self, path: str, payload: dict | None = None) -> dict:
        req = urllib.request.Request(
            self.base_url.rstrip("/") + path,
            data=json.dumps(payload).encode() if payload is not None else None,
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.api_key}"},
            method="POST" if payload is not None else "GET")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            raise LLMError(f"HTTP {e.code}: {e.read().decode(errors='replace')[:500]}") from None
        except urllib.error.URLError as e:
            raise LLMError(f"无法连接模型服务 {self.base_url}: {e.reason}") from None

    def resolve_model(self) -> str:
        if not self.model:
            self.model = self._request("/models")["data"][0]["id"]
        return self.model

    def chat(self, messages: list[dict], tools: list[dict] | None = None, **kw) -> dict:
        """返回 assistant message（可能带 tool_calls）和 usage。"""
        payload = dict(model=self.resolve_model(), messages=messages, temperature=self.temperature,
                       max_tokens=self.max_tokens, **kw)
        if tools:
            payload.update(tools=tools, tool_choice="auto")
        out = self._request("/chat/completions", payload)
        return dict(message=out["choices"][0]["message"], usage=out.get("usage", {}),
                    finish_reason=out["choices"][0].get("finish_reason"))


@dataclass
class AgentTrace:
    final: str = ""
    steps: list[dict] = field(default_factory=list)   # 每次工具调用：name/args/result/秒
    prompt_tokens: int = 0
    completion_tokens: int = 0
    llm_calls: int = 0
    seconds: float = 0.0
    stopped: str = "done"


def run_tool_loop(chat: Callable[[list[dict], list[dict]], dict], env: NetworkEnv, system: str, user: str,
                  max_steps: int = 25, include_writes: bool = False, result_chars: int = 6000,
                  gate: Callable[[str, dict], str | None] | None = None) -> AgentTrace:
    """最小的工具调用循环：模型决定调用哪个工具，工具返回事实，直到模型给出最终答复。

    chat 是可替换的（真实模型或测试用的脚本模型）。gate 是写操作的安全门钩子：
    返回字符串表示拒绝及原因，返回 None 表示放行。第 3 步的安全门会接在这里。
    """
    tools = openai_tools(include_writes=include_writes)
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    trace = AgentTrace()
    t0 = time.time()
    for _ in range(max_steps):
        out = chat(messages, tools)
        trace.llm_calls += 1
        trace.prompt_tokens += out.get("usage", {}).get("prompt_tokens", 0)
        trace.completion_tokens += out.get("usage", {}).get("completion_tokens", 0)
        msg = out["message"]
        calls = msg.get("tool_calls") or []
        messages.append({"role": "assistant", "content": msg.get("content") or "", **({"tool_calls": calls} if calls else {})})
        if not calls:
            trace.final = msg.get("content") or ""
            break
        for c in calls:
            name = c["function"]["name"]
            try:
                args = json.loads(c["function"].get("arguments") or "{}")
            except json.JSONDecodeError as e:
                args, result = {}, dict(error=f"工具参数不是合法 JSON：{e}")
            else:
                ts = time.time()
                veto = gate(name, args) if gate else None
                result = dict(error=f"安全门拒绝：{veto}") if veto else call_tool(env, name, args)
                trace.steps.append(dict(name=name, args=args, result=result, seconds=round(time.time() - ts, 3)))
            text = json.dumps(result, ensure_ascii=False, default=str)
            if len(text) > result_chars:
                text = text[:result_chars] + "…（结果过长已截断，请缩小查询范围）"
            messages.append({"role": "tool", "tool_call_id": c.get("id", name), "content": text})
    else:
        trace.stopped = "max_steps"
    trace.seconds = round(time.time() - t0, 2)
    return trace


def smoke_test(argv=None) -> int:
    """adn-llm-check：验证私有化模型服务可用、中文正常、工具调用格式正确。"""
    import argparse

    ap = argparse.ArgumentParser(prog="adn-llm-check")
    ap.add_argument("--base-url")
    ap.add_argument("--model")
    a = ap.parse_args(argv)
    cli = LLMClient(**{k: v for k, v in dict(base_url=a.base_url, model=a.model).items() if v})
    try:
        print("模型：", cli.resolve_model())
        t = time.time()
        r = cli.chat([{"role": "user", "content": "用一句话解释什么是 A3 事件。"}], max_tokens=200)
        print(f"对话正常（{time.time() - t:.1f}s）：", (r["message"].get("content") or "").strip()[:120])
        tools = [t for t in openai_tools(False) if t["function"]["name"] in ("get_cell_info", "get_alarms")]
        r = cli.chat([{"role": "user", "content": "查一下小区 S0001-LTE-1 的基本信息。"}], tools=tools)
        calls = r["message"].get("tool_calls") or []
        ok = bool(calls) and calls[0]["function"]["name"] == "get_cell_info" and \
            json.loads(calls[0]["function"]["arguments"]).get("cell_id") == "S0001-LTE-1"
        print("工具调用：", "正常" if ok else f"异常，返回 {r['message']}")
        return 0 if ok else 1
    except LLMError as e:
        print("失败：", e)
        return 2
