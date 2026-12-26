"""对话附件上传 → 智能体读取路径 → 发起跑批的端到端测试。"""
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
TMP = Path(__file__).resolve().parent / "tmp_agent_attachments"
CSV_TEXT = "对话,意图\n你好，我要查订单,查订单\n我要申请退款,售后\n"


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
            self._send(200, {"object": "list", "data": [{"id": "mock-attach-model", "object": "model"}]})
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
        if payload.get("tools"):
            message = self._agent_reply(messages)
            finish = "tool_calls" if message.get("tool_calls") else "stop"
            self._send(200, {
                "id": "chatcmpl-attachment-agent",
                "object": "chat.completion",
                "created": int(time.time()),
                "model": payload.get("model") or "mock-attach-model",
                "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
            })
            return
        self._send(200, {
            "id": "chatcmpl-attachment-batch",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": payload.get("model") or "mock-batch-model",
            "choices": [{
                "index": 0,
                "message": {"role": "assistant", "content": '{"结论":"合格","意图":"查订单"}'},
                "finish_reason": "stop",
            }],
            "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
        })

    def _agent_reply(self, messages: list[dict]) -> dict:
        user_index = max((i for i, m in enumerate(messages) if m.get("role") == "user"), default=0)
        user_text = str(messages[user_index].get("content") or "") if messages else ""
        system_text = str(messages[0].get("content") or "") if messages else ""
        tool_messages = [m for m in messages[user_index + 1 :] if m.get("role") == "tool"]
        if tool_messages:
            last = tool_messages[-1]
            return {"role": "assistant", "content": "已用上传附件创建跑批任务：\n\n```json\n" + str(last.get("content") or "")[:500] + "\n```"}
        if "附件跑批" in user_text:
            if "uploads/uploaded_dialog.csv" not in system_text:
                return {"role": "assistant", "content": "PATH_MISSING_IN_SYSTEM_PROMPT"}
            return {
                "role": "assistant",
                "content": "",
                "tool_calls": [{
                    "id": "call_attach_batch",
                    "type": "function",
                    "function": {
                        "name": "create_batch_task",
                        "arguments": json.dumps({
                            "attachment": "uploaded_dialog.csv",
                            "prompt": "判断用户意图",
                            "expected_fields": ["结论", "意图"],
                        }, ensure_ascii=False),
                    },
                }],
            }
        return {"role": "assistant", "content": "收到"}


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


def wait_turn(client: httpx.Client, base: str, cid: str, timeout: float = 60) -> dict:
    deadline = time.time() + timeout
    last = {}
    while time.time() < deadline:
        last = client.get(f"{base}/api/agent/conversations/{cid}").json()["conversation"]
        if not last.get("running"):
            return last
        time.sleep(0.25)
    raise RuntimeError(f"agent turn timeout: {json.dumps(last, ensure_ascii=False)[:500]}")


def ok(cond: bool, message: str) -> None:
    if not cond:
        raise AssertionError(message)
    print("OK  " + message)


def main() -> None:
    if TMP.exists():
        shutil.rmtree(TMP)
    TMP.mkdir(parents=True)
    mock_port = free_port()
    app_port = free_port()
    mock = ThreadingHTTPServer(("127.0.0.1", mock_port), MockHandler)
    threading.Thread(target=mock.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{app_port}"
    env = os.environ.copy()
    env["BATCHSTUDIO_DATA_DIR"] = str(TMP / "data")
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
                "model": "mock-attach-model",
                "auto_update": False,
            }).raise_for_status()

            # 1. 上传文件附件
            up = client.post("/api/agent/attachments", files={"file": ("uploaded_dialog.csv", CSV_TEXT.encode("utf-8"), "text/csv")})
            up.raise_for_status()
            att = up.json()["attachment"]
            ok(att["name"] == "uploaded_dialog.csv" and att["tabular"] is True, "上传表格附件成功")
            draft = client.get(att["url"])
            ok(draft.status_code == 200 and draft.text == CSV_TEXT, "草稿附件可直接预览")
            bad = client.post("/api/agent/attachments", files={"file": ("evil.exe", b"MZ", "application/octet-stream")})
            ok(bad.status_code == 400, "拒绝可执行类型附件")

            # 2. 粘贴表格文本保存附件
            pasted = client.post("/api/agent/attachments/text", json={
                "text": "对话\t意图\n你好\t查订单\n退款\t售后\n",
            })
            pasted.raise_for_status()
            pasted_att = pasted.json()["attachment"]
            ok(pasted_att["suffix"] == ".tsv" and pasted_att["tabular"] is True, "粘贴表格文本保存为 TSV 附件")

            # 3. 会话中附带上载文件发起跑批
            cid = client.post("/api/agent/conversations", json={}).json()["conversation"]["id"]
            bad_token = client.post(f"/api/agent/conversations/{cid}/messages", json={
                "content": "跑批", "attachments": [{"file_token": "0" * 32}],
            })
            ok(bad_token.status_code == 400, "无效附件 token 被拒绝")

            sent = client.post(f"/api/agent/conversations/{cid}/messages", json={
                "content": "用附件跑批",
                "attachments": [{"file_token": att["file_token"]}],
            })
            sent.raise_for_status()
            conv = wait_turn(client, base, cid)
            user_msg = conv["messages"][0]
            assistant_msg = conv["messages"][-1]
            ok(assistant_msg.get("status") != "error", f"智能体执行无报错：{assistant_msg.get('error')}")
            ok("PATH_MISSING" not in str(assistant_msg.get("content")), "系统提示词包含本轮附件路径")
            ok("已用上传附件创建跑批任务" in str(assistant_msg.get("content")), "智能体成功用附件创建跑批")
            ok(user_msg.get("attachments") and user_msg["attachments"][0]["path"] == "uploads/uploaded_dialog.csv", "用户消息记录附件相对路径")
            saved = client.get(f"/api/agent/files/{cid}/uploads/uploaded_dialog.csv")
            ok(saved.status_code == 200 and saved.text == CSV_TEXT, "附件已归入会话工作目录且内容一致")

            tasks = client.get("/api/tasks").json()["tasks"]
            created = [t for t in tasks if "uploaded_dialog.csv" in str(t.get("file_name"))]
            ok(bool(created), "生成了以附件为数据源的跑批任务")
            tid = created[0]["id"]
            deadline = time.time() + 40
            while time.time() < deadline:
                detail = client.get(f"/api/tasks/{tid}").json()["task"]
                if detail.get("status") in ("completed", "error", "stopped"):
                    break
                time.sleep(0.25)
            ok(detail.get("status") == "completed", f"跑批任务完成：{detail.get('status')}")
            ok(int(detail.get("total") or 0) == 2, f"跑批读取到上传表格的 2 条数据：{detail.get('total')}")

            # 4. 仅上传附件、不输入文字也能发起对话
            att2 = client.post("/api/agent/attachments", files={"file": ("only.csv", CSV_TEXT.encode("utf-8"), "text/csv")}).json()["attachment"]
            sent2 = client.post(f"/api/agent/conversations/{cid}/messages", json={
                "content": "", "attachments": [{"file_token": att2["file_token"]}],
            })
            sent2.raise_for_status()
            ok("请处理我上传的附件" in sent2.json()["conversation"]["messages"][-2]["content"], "仅附带文件时自动生成默认提示")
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
