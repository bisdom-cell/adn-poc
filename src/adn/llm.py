"""模型客户端与工具调用循环。只用标准库，接任何 OpenAI 兼容接口（vLLM、Ollama、各家云端网关）。

环境变量：
  ADN_LLM_BASE_URL    缺省 http://localhost:8000/v1
  ADN_LLM_MODEL       缺省取服务端 /models 的第一个
  ADN_LLM_API_KEY     缺省 EMPTY（本地 vLLM 不校验）。密钥只放环境变量，不要写进仓库
  ADN_LLM_EXTRA_BODY  可选，JSON，原样并入每个请求。例如关闭思考：
                      DeepSeek 用 {"thinking": {"type": "disabled"}}，
                      vLLM 上的 Qwen 用 {"chat_template_kwargs": {"enable_thinking": false}}
  ADN_LLM_CONTEXT     可选，模型上下文长度（token）。服务端 /models 没有给出时用它
  ADN_LLM_MAX_TOKENS  可选，单次输出上限，缺省 8192。带思考的模型，思考内容也算在输出里，不能给得太小
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable

from .env import NetworkEnv
from .tools import call_tool, openai_tools


class LLMError(RuntimeError):
    pass


def _env_json(name: str) -> dict:
    raw = os.environ.get(name)
    if not raw:
        return {}
    try:
        val = json.loads(raw)
    except json.JSONDecodeError as e:
        raise LLMError(f"环境变量 {name} 不是合法 JSON：{e}") from None
    if not isinstance(val, dict):
        raise LLMError(f"环境变量 {name} 必须是 JSON 对象")
    return val


# ---------------------------------------------------------------- 响应归一化
_THINK = re.compile(r"<think>(.*?)</think>", re.S)
_TOOL_BLOCK = re.compile(r"<tool_call>(.*?)</tool_call>", re.S)
_XML_FN = re.compile(r"<function=([\w.-]+)>(.*?)</function>", re.S)
_XML_PARAM = re.compile(r"<parameter=([\w.-]+)>(.*?)</parameter>", re.S)


def parse_text_tool_calls(content: str) -> tuple[list[dict], str]:
    """服务端没有解析工具调用时的兜底：从正文里解析 <tool_call> 块。

    支持两种常见写法：Hermes 风格的 JSON，以及 Qwen-Coder 风格的 <function=..><parameter=..> XML。
    """
    calls = []
    for block in _TOOL_BLOCK.findall(content):
        block = block.strip()
        name, args = None, {}
        m = _XML_FN.search(block)
        if m:
            name = m.group(1)
            for k, v in _XML_PARAM.findall(m.group(2)):
                v = v.strip()
                try:
                    args[k] = json.loads(v)
                except json.JSONDecodeError:
                    args[k] = v
        else:
            try:
                obj = json.loads(block)
                name, args = obj.get("name"), obj.get("arguments") or obj.get("parameters") or {}
                if isinstance(args, str):
                    args = json.loads(args)
            except (json.JSONDecodeError, AttributeError):
                continue
        if name:
            calls.append({"function": {"name": name, "arguments": args}})
    return calls, _TOOL_BLOCK.sub("", content).strip()


def normalize_message(msg: dict) -> dict:
    """把各家服务端的 assistant 消息统一成 {role, content, reasoning, tool_calls}。"""
    content = msg.get("content") or ""
    if isinstance(content, list):  # 少数服务端返回分段内容
        content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
    reasoning = msg.get("reasoning_content") or msg.get("reasoning") or ""
    m = _THINK.search(content)
    if m:
        reasoning = reasoning or m.group(1).strip()
        content = _THINK.sub("", content).strip()
    elif "</think>" in content:  # 模板只输出了结束标签
        head, _, content = content.partition("</think>")
        reasoning, content = reasoning or head.strip(), content.strip()
    calls = msg.get("tool_calls") or []
    if not calls and "<tool_call>" in content:
        calls, content = parse_text_tool_calls(content)
    norm = []
    for i, c in enumerate(calls):
        fn = c.get("function") or {}
        args = fn.get("arguments")
        if not isinstance(args, str):
            args = json.dumps(args or {}, ensure_ascii=False)
        norm.append({"id": c.get("id") or f"call_{i}", "type": "function",
                     "function": {"name": fn.get("name") or "", "arguments": args}})
    return {"role": "assistant", "content": content, "reasoning": reasoning, "tool_calls": norm}


# ---------------------------------------------------------------- 客户端
@dataclass
class LLMClient:
    base_url: str = field(default_factory=lambda: os.environ.get("ADN_LLM_BASE_URL", "http://localhost:8000/v1"))
    model: str | None = field(default_factory=lambda: os.environ.get("ADN_LLM_MODEL"))
    api_key: str = field(default_factory=lambda: os.environ.get("ADN_LLM_API_KEY", "EMPTY"))
    timeout: float = 300.0
    temperature: float = 0.2
    max_tokens: int = field(default_factory=lambda: int(os.environ.get("ADN_LLM_MAX_TOKENS", "8192")))
    extra_body: dict = field(default_factory=lambda: _env_json("ADN_LLM_EXTRA_BODY"))
    retries: int = 2

    def _request(self, path: str, payload: dict | None = None) -> dict:
        data = json.dumps(payload).encode() if payload is not None else None
        last = None
        for attempt in range(self.retries + 1):
            req = urllib.request.Request(
                self.base_url.rstrip("/") + path, data=data,
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.api_key}"},
                method="POST" if payload is not None else "GET")
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    return json.loads(r.read())
            except urllib.error.HTTPError as e:
                body = e.read().decode(errors="replace")[:500]
                last = LLMError(f"HTTP {e.code}: {body}")
                if e.code not in (408, 409, 429, 500, 502, 503, 504):
                    raise last from None
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                last = LLMError(f"无法连接模型服务 {self.base_url}: {getattr(e, 'reason', e)}")
            except json.JSONDecodeError as e:
                last = LLMError(f"模型服务返回的不是 JSON：{e}")
            if attempt < self.retries:
                time.sleep(2 * (attempt + 1))
        raise last

    def resolve_model(self) -> str:
        if not self.model:
            self.model = self._request("/models")["data"][0]["id"]
        return self.model

    def context_length(self) -> int | None:
        """模型上下文长度。vLLM 的 /models 会给 max_model_len；拿不到时看环境变量。"""
        if os.environ.get("ADN_LLM_CONTEXT"):
            return int(os.environ["ADN_LLM_CONTEXT"])
        try:
            for m in self._request("/models").get("data", []):
                if m.get("id") == self.resolve_model():
                    for k in ("max_model_len", "context_length", "context_window"):
                        if m.get(k):
                            return int(m[k])
        except (LLMError, KeyError, TypeError, ValueError):
            pass
        return None

    def chat(self, messages: list[dict], tools: list[dict] | None = None, tool_choice: Any = None, **kw) -> dict:
        """返回 {message（已归一化）, usage, finish_reason}。"""
        payload = dict(model=self.resolve_model(), messages=messages, temperature=self.temperature,
                       max_tokens=self.max_tokens)
        payload.update(self.extra_body)
        payload.update(kw)
        if tools:
            payload.update(tools=tools, tool_choice=tool_choice or "auto")
        out = self._request("/chat/completions", payload)
        try:
            choice = out["choices"][0]
        except (KeyError, IndexError, TypeError):
            raise LLMError(f"模型服务返回了意外的结构：{json.dumps(out, ensure_ascii=False)[:300]}") from None
        u = out.get("usage") or {}
        usage = dict(prompt_tokens=u.get("prompt_tokens", 0), completion_tokens=u.get("completion_tokens", 0),
                     cached_tokens=(u.get("prompt_tokens_details") or {}).get("cached_tokens", 0),
                     reasoning_tokens=(u.get("completion_tokens_details") or {}).get("reasoning_tokens", 0))
        return dict(message=normalize_message(choice.get("message") or {}), usage=usage,
                    finish_reason=choice.get("finish_reason"))


# ---------------------------------------------------------------- 工具调用循环
@dataclass
class AgentTrace:
    final: str = ""                                   # 模型最后的文字答复
    result: Any = None                                # 终止工具（如 submit_diagnosis）通过校验后的结果
    steps: list[dict] = field(default_factory=list)   # 每次工具调用：name/args/result/seconds
    messages: list[dict] = field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    reasoning_tokens: int = 0
    llm_calls: int = 0
    compactions: int = 0
    seconds: float = 0.0
    stopped: str = "done"                             # done / max_steps / no_result / error
    error: str = ""

    def usage(self) -> dict:
        return dict(llm_calls=self.llm_calls, tool_calls=len(self.steps), prompt_tokens=self.prompt_tokens,
                    completion_tokens=self.completion_tokens, cached_tokens=self.cached_tokens,
                    reasoning_tokens=self.reasoning_tokens, seconds=self.seconds)


COMPACTED = "…（较早的工具结果已压缩，需要时请重新查询）"


def _chars(messages: list[dict]) -> int:
    return sum(len(m.get("content") or "") + len(json.dumps(m.get("tool_calls") or "", ensure_ascii=False))
               for m in messages)


def _compact_history(messages: list[dict], target_chars: int, keep_last: int = 2) -> int:
    """从最旧的工具结果开始压缩，直到总字符数不超过 target_chars。返回压缩条数。"""
    tool_idx = [i for i, m in enumerate(messages) if m["role"] == "tool"]
    n = 0
    for i in tool_idx[:-keep_last] if keep_last else tool_idx:
        if _chars(messages) <= target_chars:
            break
        c = messages[i]["content"]
        if len(c) > 260 and not c.endswith(COMPACTED):
            messages[i]["content"] = c[:200] + COMPACTED
            n += 1
    return n


def _call_chat(chat: Callable, messages: list[dict], tools: list[dict], tool_choice: Any = None) -> dict:
    if tool_choice is not None:
        try:
            return chat(messages, tools, tool_choice=tool_choice)
        except TypeError:  # 测试用的脚本模型只接受 (messages, tools)
            pass
        except LLMError:   # 服务端不支持强制工具调用时退回普通调用
            pass
    return chat(messages, tools)


def run_tool_loop(chat: Callable[..., dict], env: NetworkEnv, system: str, user: str,
                  max_steps: int = 25, include_writes: bool = False, result_chars: int = 6000,
                  gate: Callable[[str, dict], str | None] | None = None,
                  tools: list[dict] | None = None,
                  terminal: dict[str, Callable[[dict], tuple[bool, Any]]] | None = None,
                  render: Callable[[str, dict], str] | None = None,
                  max_prompt_tokens: int | None = None,
                  force_final: str | None = None,
                  keep_reasoning: bool = False,
                  final_attempts: int = 3) -> AgentTrace:
    """工具调用循环：模型决定调用哪个工具，工具返回事实，直到模型给出结论。

    chat           可替换的模型调用（真实客户端的 chat 方法，或测试用的脚本模型）。
    gate           写操作的安全门钩子：返回字符串表示拒绝及原因，返回 None 表示放行。
    tools          工具定义；缺省取 openai_tools(include_writes)。
    terminal       终止工具：{名称: 校验函数}。校验函数返回 (True, 结果) 时循环结束，
                   返回 (False, 错误说明) 时把错误交还模型，让它修正后重新提交。
    render         把工具结果渲染成给模型看的文本；缺省是 JSON。
    max_prompt_tokens  提示词预算。超出时压缩最旧的工具结果（按服务端回报的 token 数自动校准估算）。
    force_final    收尾用的终止工具名。给了它，循环分成两个阶段：
                   调查阶段最多 max_steps - 1 轮，可以用全部工具；用完或模型不再调用工具时进入收尾阶段，
                   只提供这个终止工具，最多 final_attempts 次（第一次让模型自己提交，之后强制调用），
                   提交内容没通过校验可以重填。
    keep_reasoning 是否把模型的思考内容回传给服务端（个别服务端在工具调用链中要求回传）。
    """
    tools = tools if tools is not None else openai_tools(include_writes=include_writes)
    terminal = terminal or {}
    render = render or (lambda name, result: json.dumps(result, ensure_ascii=False, default=str))
    final_tools = [t for t in tools if t["function"]["name"] == force_final] if force_final else []
    tools_chars = len(json.dumps(tools, ensure_ascii=False))
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    trace = AgentTrace(messages=messages)
    tokens_per_char = 0.7  # 中文和 JSON 混排的保守初值，首次调用后按实际用量校准
    work_steps = max_steps - 1 if final_tools else max_steps
    phase, final_try, step = "work", 0, 0
    t0 = time.time()

    def enter_final(text: str):
        nonlocal phase
        phase = "final"
        messages.append({"role": "user", "content": text})

    try:
        while True:
            if phase == "work" and step >= work_steps:
                if not final_tools:
                    trace.stopped = "max_steps"
                    break
                enter_final(f"调查轮次已经用完。请现在调用 {force_final} 提交结论；证据不足就如实说明，不要编造。")
            if phase == "final":
                final_try += 1
                if final_try > final_attempts:
                    trace.stopped = "no_result"
                    break
            if max_prompt_tokens:
                target = int(max_prompt_tokens / tokens_per_char) - tools_chars
                trace.compactions += _compact_history(messages, max(target, 2000))
            now_tools = final_tools if phase == "final" else tools
            choice = {"type": "function", "function": {"name": force_final}} if phase == "final" and final_try > 1 else None
            sent_chars = _chars(messages) + len(json.dumps(now_tools, ensure_ascii=False))
            out = _call_chat(chat, messages, now_tools, choice)
            step += 1
            u = out.get("usage") or {}
            trace.llm_calls += 1
            trace.prompt_tokens += u.get("prompt_tokens", 0)
            trace.completion_tokens += u.get("completion_tokens", 0)
            trace.cached_tokens += u.get("cached_tokens", 0)
            trace.reasoning_tokens += u.get("reasoning_tokens", 0)
            if u.get("prompt_tokens") and sent_chars:
                tokens_per_char = 0.5 * tokens_per_char + 0.5 * u["prompt_tokens"] / sent_chars
            msg = out["message"] if "reasoning" in out["message"] else normalize_message(out["message"])
            calls = msg["tool_calls"]
            entry = {"role": "assistant", "content": msg["content"]}
            if calls:
                entry["tool_calls"] = calls
            if keep_reasoning and msg["reasoning"]:
                entry["reasoning_content"] = msg["reasoning"]
            messages.append(entry)
            if not calls:
                if out.get("finish_reason") == "length" and phase == "work":
                    messages.append({"role": "user", "content": "上一次输出因为长度限制被截断了。请减少思考篇幅，直接调用工具或提交结论。"})
                    continue
                if phase == "final":
                    continue  # 下一次改为强制调用
                if final_tools:
                    enter_final(f"请调用 {force_final} 提交结构化结论。")
                    continue
                trace.final = msg["content"]
                break
            done = False
            for c in calls:
                name = c["function"]["name"]
                ts = time.time()
                try:
                    args = json.loads(c["function"].get("arguments") or "{}")
                    if not isinstance(args, dict):
                        raise ValueError("参数必须是 JSON 对象")
                except (json.JSONDecodeError, ValueError) as e:
                    args, result = {}, dict(error=f"工具参数不是合法 JSON 对象：{e}")
                else:
                    if name in terminal:
                        ok, payload = terminal[name](args)
                        if ok:
                            trace.result, result, done = payload, dict(status="accepted"), True
                        else:
                            result = dict(error=str(payload))
                    elif phase == "final":
                        result = dict(error=f"调查轮次已经用完，现在只能调用 {force_final}")
                    else:
                        veto = gate(name, args) if gate else None
                        result = dict(error=f"安全门拒绝：{veto}") if veto else call_tool(env, name, args)
                trace.steps.append(dict(name=name, args=args, result=result, seconds=round(time.time() - ts, 3)))
                text = render(name, result)
                if len(text) > result_chars:
                    text = text[:result_chars] + "…（结果过长已截断，请缩小查询范围）"
                messages.append({"role": "tool", "tool_call_id": c["id"], "content": text})
            if done:
                break
            if phase == "work" and final_tools and work_steps - step == 1:
                messages[-1]["content"] += f"\n\n（提示：还可以再调用一轮工具，之后必须调用 {force_final} 提交结论。）"
    except LLMError as e:
        trace.stopped, trace.error = "error", str(e)
    trace.seconds = round(time.time() - t0, 2)
    return trace


# ---------------------------------------------------------------- 连通性自检
def smoke_test(argv=None) -> int:
    """adn-llm-check：验证模型服务可用、中文正常、工具调用格式正确。"""
    import argparse

    ap = argparse.ArgumentParser(prog="adn-llm-check")
    ap.add_argument("--base-url")
    ap.add_argument("--model")
    a = ap.parse_args(argv)
    cli = LLMClient(**{k: v for k, v in dict(base_url=a.base_url, model=a.model).items() if v})
    try:
        print("模型：", cli.resolve_model(), "| 上下文长度：", cli.context_length() or "服务端未给出")
        t = time.time()
        r = cli.chat([{"role": "user", "content": "用一句话解释 LTE 切换中的 A3 事件。"}], max_tokens=600)
        print(f"对话正常（{time.time() - t:.1f}s，思考 {r['usage']['reasoning_tokens']} token）：",
              r["message"]["content"].strip()[:120])
        tools = [t for t in openai_tools(False) if t["function"]["name"] in ("get_cell_info", "get_alarms")]
        r = cli.chat([{"role": "user", "content": "查一下小区 S0001-LTE-1 的基本信息。"}], tools=tools)
        calls = r["message"]["tool_calls"]
        ok = bool(calls) and calls[0]["function"]["name"] == "get_cell_info" and \
            json.loads(calls[0]["function"]["arguments"]).get("cell_id") == "S0001-LTE-1"
        print("工具调用：", "正常" if ok else f"异常，返回 {r['message']}")
        forced = cli.chat([{"role": "user", "content": "S0001 站有告警吗？"}], tools=tools,
                          tool_choice={"type": "function", "function": {"name": "get_alarms"}})
        fc = forced["message"]["tool_calls"]
        print("强制工具调用：", "正常" if fc and fc[0]["function"]["name"] == "get_alarms" else "服务端不支持（会自动退回提示方式）")
        return 0 if ok else 1
    except LLMError as e:
        print("失败：", e)
        return 2
