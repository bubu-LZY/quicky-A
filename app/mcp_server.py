from __future__ import annotations

import asyncio
import json
import sys
from typing import Any, Optional

from . import agent, storage

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "quick-xiaoa", "version": storage.VERSION}
INSTRUCTIONS = (
    "Quick小A 批量质检工具的 MCP 服务：可以列出/创建/暂停/继续/停止/删除跑批任务，"
    "读取任务结果与失败明细，管理模板与运行设置，读取表格文件、直接传入表格数据发起跑批，"
    "执行 Python 代码生成报告，管理技能与定时任务。"
)


def _workspace_ctx() -> agent.TurnContext:
    workspace = storage.AGENT_FILES_DIR / "mcp"
    workspace.mkdir(parents=True, exist_ok=True)
    return agent.TurnContext(conversation_id="mcp", workspace=workspace)


async def call_tool(name: str, arguments: Any) -> dict[str, Any]:
    args = arguments if isinstance(arguments, dict) else {}
    try:
        result = await agent.execute_tool(name, args, _workspace_ctx())
        text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, default=str)
        return {"content": [{"type": "text", "text": text}], "isError": False}
    except Exception as exc:
        return {"content": [{"type": "text", "text": f"错误：{exc}"}], "isError": True}


async def handle_request(payload: Any) -> Optional[dict[str, Any]]:
    """处理单条 JSON-RPC 请求；通知消息返回 None。"""
    if isinstance(payload, list):
        results = [await handle_request(item) for item in payload]
        return {"batch": [r for r in results if r is not None]}
    if not isinstance(payload, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
    method = str(payload.get("method") or "")
    req_id = payload.get("id")
    params = payload.get("params") if isinstance(payload.get("params"), dict) else {}

    def ok(result: Any) -> Optional[dict[str, Any]]:
        if req_id is None:
            return None
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    def fail(code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}

    if method == "initialize":
        return ok({
            "protocolVersion": params.get("protocolVersion") or PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": SERVER_INFO,
            "instructions": INSTRUCTIONS,
        })
    if method in {"notifications/initialized", "notifications/cancelled", "initialized"}:
        return None
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": agent.mcp_tool_definitions()})
    if method == "tools/call":
        name = str(params.get("name") or "")
        if name not in agent.TOOL_HANDLERS:
            return fail(-32602, f"Unknown tool: {name}")
        result = await call_tool(name, params.get("arguments"))
        return ok(result)
    if method in {"resources/list", "prompts/list"}:
        key = "resources" if method.startswith("resources") else "prompts"
        return ok({key: []})
    return fail(-32601, f"Method not found: {method}")


def handle_http(payload: Any) -> Any:
    """HTTP 入口使用的同步包装。"""
    data = asyncio.run(handle_request(payload))
    if isinstance(data, dict) and "batch" in data:
        return data["batch"]
    return data


def stdio_main() -> None:
    """MCP stdio 传输：逐行读取 JSON-RPC 请求并输出响应。"""
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except Exception:
            print(json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}), flush=True)
            continue
        response = handle_http(payload)
        if response is not None:
            print(json.dumps(response, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    stdio_main()
