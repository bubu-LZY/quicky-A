"""智能体对话日志：按会话隔离、记录每步与错误、重复调用保护、每月自动清除。"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(__file__).resolve().parent / "tmp_agent_log"


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class MockHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):  # noqa: A002
        return

    def _send(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.rstrip("/").endswith("/v1/models"):
            self._send(200, {"object": "list", "data": [{"id": "mock-log-model", "object": "model"}]})
        else:
            self._send(404, {"error": {"message": "not found"}})

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except Exception:
            payload = {}
        if not self.path.rstrip("/").endswith("/chat/completions"):
            self._send(404, {"error": {"message": "not found"}})
            return
        messages = payload.get("messages") or []
        message = self._agent_reply(messages)
        finish = "tool_calls" if message.get("tool_calls") else "stop"
        self._send(200, {
            "id": "chatcmpl-log-agent",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": payload.get("model") or "mock-log-model",
            "choices": [{"index": 0, "message": message, "finish_reason": finish}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
        })

    def _agent_reply(self, messages: list[dict]) -> dict:
        user_index = max((i for i, m in enumerate(messages) if m.get("role") == "user"), default=0)
        user_text = str(messages[user_index].get("content") or "") if messages else ""
        tool_messages = [m for m in messages[user_index + 1 :] if m.get("role") == "tool"]
        if tool_messages:
            last = str(tool_messages[-1].get("content") or "")
            if "重复" in user_text:
                return self._call("list_tasks", {})
            if "缺提示词" in user_text:
                return {"role": "assistant", "content": "收到错误：" + last[:120]}
            return {"role": "assistant", "content": "已完成，共看到 " + str(len(tool_messages)) + " 次工具结果。"}
        if "重复" in user_text:
            return self._call("list_tasks", {})
        if "缺提示词" in user_text:
            return self._call("create_batch_task", {"rows": [["a", "b"]], "model": "mock-log-model"})
        if "正常" in user_text:
            return self._call("read_table", {"path": "不存在的文件.csv"})
        return {"role": "assistant", "content": "你好"}

    @staticmethod
    def _call(name: str, args: dict) -> dict:
        return {
            "role": "assistant",
            "content": "",
            "tool_calls": [{
                "id": "call_" + name,
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
            }],
        }


def wait_server(base: str, timeout: float = 30) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if httpx.get(base + "/api/system", timeout=1.0).status_code == 200:
                return
        except Exception:
            pass
        time.sleep(0.15)
    raise RuntimeError("server did not start")


def wait_turn(client: httpx.Client, base: str, cid: str, timeout: float = 40) -> dict:
    deadline = time.time() + timeout
    last = {}
    while time.time() < deadline:
        last = client.get(f"{base}/api/agent/conversations/{cid}").json()["conversation"]
        if not last.get("running"):
            return last
        time.sleep(0.2)
    raise RuntimeError("agent turn timeout")


def ok(cond: bool, message: str) -> None:
    if not cond:
        raise AssertionError(message)
    print("OK  " + message)


def main() -> None:
    if TMP.exists():
        shutil.rmtree(TMP)
    TMP.mkdir(parents=True)
    data_dir = TMP / "data"
    mock_port = free_port()
    app_port = free_port()
    mock = ThreadingHTTPServer(("127.0.0.1", mock_port), MockHandler)
    threading.Thread(target=mock.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{app_port}"
    env = os.environ.copy()
    env["BATCHSTUDIO_DATA_DIR"] = str(data_dir)
    env["BATCHSTUDIO_PORT"] = str(app_port)
    env["BATCHSTUDIO_NO_BROWSER"] = "1"
    env["QXA_UPDATE_DISABLE"] = "1"
    exe = os.environ.get("QXIAO_TEST_EXE", "").strip()
    if exe:
        env["BATCHSTUDIO_SKIP_LOCK"] = "1"
        cmd = [exe, "--port", str(app_port)]
        cwd = str(Path(exe).resolve().parent)
    else:
        cmd = [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(app_port), "--log-level", "warning"]
        cwd = str(ROOT)
    proc = subprocess.Popen(cmd, cwd=cwd, env=env)
    try:
        wait_server(base)
        with httpx.Client(base_url=base, timeout=30) as client:
            client.put("/api/settings", json={
                "base_url": f"http://127.0.0.1:{mock_port}/v1",
                "api_key": "mock-key",
                "model": "mock-log-model",
                "auto_update": False,
            }).raise_for_status()

            def run(content: str) -> tuple[str, dict]:
                cid = client.post("/api/agent/conversations", json={}).json()["conversation"]["id"]
                client.post(f"/api/agent/conversations/{cid}/messages", json={"content": content}).raise_for_status()
                return cid, wait_turn(client, base, cid)

            # 1. 正常对话：记录每步与工具失败原因
            cid1, conv1 = run("正常 检查这个表格")
            logs1 = client.get(f"/api/agent/conversations/{cid1}/logs").json()
            text1 = logs1["content"]
            ok(logs1["exists"] and logs1["lines"] >= 5, "对话日志可读取且包含多行记录")
            ok("用户消息：正常 检查这个表格" in text1, "日志记录用户消息")
            ok("第 1/12 步：请求模型" in text1 and "第 2/12 步：请求模型" in text1, "日志记录模型请求步骤")
            ok("工具 read_table 失败" in text1 and "不存在" in text1, "日志记录工具失败及具体原因")
            ok("本轮完成" in text1 and "工具调用 1 次" in text1, "日志记录本轮完成与工具调用次数")
            ok(conv1["messages"][-1]["status"] == "done", "正常对话正常结束")

            # 2. 日志跟随对话隔离：另一对话日志不混入上个对话内容
            cid2, conv2 = run("缺提示词 发起任务")
            text2 = client.get(f"/api/agent/conversations/{cid2}/logs").json()["content"]
            ok("正常 检查这个表格" not in text2 and "read_table" not in text2, "日志按会话隔离，不混入其他对话")
            ok("缺少质检提示词" in text2, "日志记录 create_batch_task 缺少提示词的具体错误")
            step2 = conv2["messages"][-1]["steps"][0]
            ok(step2["ok"] is False and "缺少质检提示词" in step2["summary"], "步骤摘要直接显示缺少提示词原因")

            # 3. 重复调用保护：不再空转到 12 步
            cid3, conv3 = run("重复 跑一下")
            steps3 = conv3["messages"][-1]["steps"]
            ok(len(steps3) == 3, f"连续 3 次相同调用后提前停止（实际 {len(steps3)} 步）")
            ok("已提前停止" in str(conv3["messages"][-1]["content"]), "最终回复说明已提前停止")
            text3 = client.get(f"/api/agent/conversations/{cid3}/logs").json()["content"]
            ok("重复调用" in text3, "日志记录重复调用保护原因")

            # 4. 不存在的会话返回 404
            r404 = client.get("/api/agent/conversations/not-a-cid/logs")
            ok(r404.status_code in (404, 422), "不存在或非法会话查询日志返回错误")

            # 5. 每月自动清除：非当前月的旧日志目录在写入/启动时被清理
            old_dir = data_dir / "agent_logs" / "2025-01"
            old_dir.mkdir(parents=True, exist_ok=True)
            (old_dir / f"{cid1}.log").write_text("旧月份日志\n", encoding="utf-8")
            stale_file = data_dir / "agent_logs" / "stale.log"
            stale_file.write_text("旧格式日志\n", encoding="utf-8")
            cid4, _ = run("正常 触发写入清理")
            ok(not old_dir.exists() and not stale_file.exists(), "非当前月份的日志目录与散落日志自动清除")
            current = data_dir / "agent_logs" / time.strftime("%Y-%m")
            ok((current / f"{cid4}.log").exists(), "当前月份日志按会话单独保存")
            ok((current / f"{cid1}.log").exists(), "同月其他会话日志保留")

            # 6. 下载日志中的会话名称与当前会话一致
            info = client.get(f"/api/agent/conversations/{cid2}/logs").json()
            ok(info["title"].startswith("缺提示词"), "日志接口返回对应会话标题")
    finally:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
        else:
            proc.terminate()
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()
        mock.shutdown()
        if TMP.exists():
            shutil.rmtree(TMP, ignore_errors=True)


if __name__ == "__main__":
    main()
