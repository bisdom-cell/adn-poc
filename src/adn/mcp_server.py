"""把工具层通过 MCP 暴露出去，任何支持 MCP 的 Agent 框架都能直接接入。

  adn-mcp --dataset data/sample            # 离线只读，stdio
  adn-mcp --live --sites 200 --faults 10   # 在线仿真，可下发
  adn-mcp --dataset data/sample --transport streamable-http
"""
from __future__ import annotations

import argparse
import functools
import inspect
import json

from .env import NetworkEnv
from .tools import TOOLS, call_tool

INSTRUCTIONS = (
    "ADN 无线网络运维工具集。数值都由工具算好，不要自己做算术。"
    "先 network_overview 和 detect_degradations，再逐个小区取证；写操作缺省 dry_run。"
)


def build_server(env: NetworkEnv, read_only: bool = False):
    from mcp.server.mcpserver import MCPServer

    server = MCPServer("adn-network", instructions=INSTRUCTIONS)
    for spec in TOOLS.values():
        if spec.writes and (read_only or not env.is_live):
            continue
        sig = inspect.signature(spec.fn)
        params = [p for n, p in sig.parameters.items() if n != "env"]

        def make(spec=spec):
            @functools.wraps(spec.fn)
            def wrapper(**kwargs) -> str:
                return json.dumps(call_tool(env, spec.name, kwargs), ensure_ascii=False, default=str)
            return wrapper

        fn = make()
        fn.__signature__ = sig.replace(parameters=params, return_annotation=str)
        fn.__annotations__ = {k: v for k, v in getattr(spec.fn, "__annotations__", {}).items() if k not in ("env", "return")}
        fn.__annotations__["return"] = str
        doc = spec.description
        if spec.params:
            doc += "\n\n参数：\n" + "\n".join(f"- {k}: {v}" for k, v in spec.params.items())
        server.add_tool(fn, name=spec.name, description=doc)
    return server


def main(argv=None):
    ap = argparse.ArgumentParser(prog="adn-mcp", description="ADN 网络工具 MCP 服务")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--dataset", help="离线数据集目录（只读）")
    src.add_argument("--live", action="store_true", help="在线仿真环境（可下发配置）")
    ap.add_argument("--sites", type=int, default=200)
    ap.add_argument("--days", type=int, default=4, help="在线模式预先仿真的历史天数")
    ap.add_argument("--faults", type=int, default=10)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--read-only", action="store_true")
    ap.add_argument("--transport", default="stdio", choices=["stdio", "sse", "streamable-http"])
    a = ap.parse_args(argv)
    env = (NetworkEnv.live(a.sites, a.days, a.faults, a.seed) if a.live else NetworkEnv.from_dataset(a.dataset))
    build_server(env, a.read_only).run(a.transport)


if __name__ == "__main__":
    main()
