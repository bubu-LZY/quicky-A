from __future__ import annotations

import io
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(__file__).resolve().parent / "tmp_agent"


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


REPORT_CODE = (
    "import json\n"
    "rows = [{'name': 'A', 'value': 3}, {'name': 'B', 'value': 7}]\n"
    "with open('report.html', 'w', encoding='utf-8') as f:\n"
    "    f.write('<html><body><h1>Report</h1>' + ''.join('<p>%s=%s</p>' % (r['name'], r['value']) for r in rows) + '</body></html>')\n"
    "print('report generated', len(rows))\n"
)


class MockHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    SCHEDULE_ID = ""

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
            self._send(200, {"object": "list", "data": [{"id": "mock-agent-model", "object": "model"}]})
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
        tools = payload.get("tools")
        if tools:
            message = self._agent_reply(messages)
            finish = "tool_calls" if message.get("tool_calls") else "stop"
            self._send(200, {
                "id": "chatcmpl-agent",
                "object": "chat.completion",
                "created": int(time.time()),
                "model": payload.get("model") or "mock-agent-model",
                "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 20, "total_tokens": 40},
            })
            return
        # 跑批模型调用（无 tools）
        user_text = ""
        for m in messages:
            if m.get("role") == "user":
                user_text += str(m.get("content", ""))
        content = '{"结论":"合格","风险等级":"低"}' if "合格" not in user_text or True else "{}"
        self._send(200, {
            "id": "chatcmpl-batch",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": payload.get("model") or "mock-model",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
        })

    def _agent_reply(self, messages: list[dict]) -> dict:
        user_index = max((i for i, m in enumerate(messages) if m.get("role") == "user"), default=0)
        user_text = str(messages[user_index].get("content") or "") if messages else ""
        tool_messages = [m for m in messages[user_index + 1 :] if m.get("role") == "tool"]
        if tool_messages:
            last = tool_messages[-1]
            content = last.get("content") or ""
            name = last.get("name") or ""
            if name == "run_python":
                return {"role": "assistant", "content": "报告已生成：[report.html](/api/agent/files/placeholder/report.html)\n\n统计结果来自工具输出。"}
            if name == "create_batch_task":
                return {"role": "assistant", "content": "已创建跑批任务，任务结果如下：\n\n```json\n" + content[:400] + "\n```"}
            if name == "list_tasks":
                return {"role": "assistant", "content": "当前任务列表已获取。"}
            if name == "create_schedule":
                try:
                    MockHandler.SCHEDULE_ID = json.loads(content)["schedule"]["id"]
                except Exception:
                    pass
                return {"role": "assistant", "content": "已设置定时任务：\n\n```json\n" + content[:400] + "\n```"}
            if name == "delete_schedule":
                return {"role": "assistant", "content": "已取消定时任务。"}
            return {"role": "assistant", "content": "工具调用完成。"}
        if "报告" in user_text:
            code = REPORT_CODE
            return {
                "role": "assistant",
                "content": "",
                "tool_calls": [{
                    "id": "call_report",
                    "type": "function",
                    "function": {"name": "run_python", "arguments": json.dumps({"code": code}, ensure_ascii=False)},
                }],
            }
        if "跑批" in user_text:
            rows = [{"对话": "你好，我想查询订单", "意图": "查订单"}, {"对话": "我要退款", "意图": "售后"}]
            return {
                "role": "assistant",
                "content": "",
                "tool_calls": [{
                    "id": "call_batch",
                    "type": "function",
                    "function": {
                        "name": "create_batch_task",
                        "arguments": json.dumps({
                            "rows": rows,
                            "file_name": "agent_对话数据.csv",
                            "prompt": "请判断每行对话是否合格，输出结论和风险等级",
                            "expected_fields": ["结论", "风险等级"],
                        }, ensure_ascii=False),
                    },
                }],
            }
        if "多技能" in user_text:
            system = str(messages[0].get("content") or "") if messages else ""
            if "DEMO_SKILL_BODY" in system and "EXTRA_SKILL_BODY" in system:
                return {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{
                        "id": "call_skills",
                        "type": "function",
                        "function": {"name": "list_skills", "arguments": "{}"},
                    }],
                }
            return {"role": "assistant", "content": "MISSING_SKILLS"}
        if "列" in user_text:
            return {
                "role": "assistant",
                "content": "",
                "tool_calls": [{
                    "id": "call_list",
                    "type": "function",
                    "function": {"name": "list_tasks", "arguments": "{}"},
                }],
            }
        if "技能" in user_text:
            return {
                "role": "assistant",
                "content": "",
                "tool_calls": [{
                    "id": "call_skill",
                    "type": "function",
                    "function": {"name": "read_skill", "arguments": json.dumps({"skill": "demo-skill"}, ensure_ascii=False)},
                }],
            }
        if "设置" in user_text and "定时" in user_text:
            return {
                "role": "assistant",
                "content": "",
                "tool_calls": [{
                    "id": "call_create_sched",
                    "type": "function",
                    "function": {
                        "name": "create_schedule",
                        "arguments": json.dumps({
                            "name": "智能体创建的定时任务",
                            "prompt": "请生成今日质检日报",
                            "mode": "interval",
                            "interval_minutes": 30,
                        }, ensure_ascii=False),
                    },
                }],
            }
        if "取消" in user_text and "定时" in user_text:
            return {
                "role": "assistant",
                "content": "",
                "tool_calls": [{
                    "id": "call_delete_sched",
                    "type": "function",
                    "function": {"name": "delete_schedule", "arguments": json.dumps({"schedule_id": MockHandler.SCHEDULE_ID})},
                }],
            }
        return {"role": "assistant", "content": "你好，我是 Quick小A 智能体。"}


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


def assert_true(cond: bool, message: str) -> None:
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
    log_path = TMP / "server.log"
    exe = os.environ.get("QXIAO_TEST_EXE", "").strip()
    if exe:
        # 冒烟测试打包后的 exe（含 frozen 模式下的 run_python 子进程）
        cmd = [exe, "--port", str(app_port)]
    else:
        cmd = [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(app_port), "--log-level", "warning"]
    env["BATCHSTUDIO_NO_BROWSER"] = "1"
    env["QXA_UPDATE_DISABLE"] = "1"
    if exe:
        env["BATCHSTUDIO_SKIP_LOCK"] = "1"
    proc = subprocess.Popen(
        cmd,
        cwd=str(Path(exe).resolve().parent) if exe else str(ROOT),
        env=env,
        stdout=log_path.open("w", encoding="utf-8"),
        stderr=subprocess.STDOUT,
    )
    client = httpx.Client(timeout=90.0)
    try:
        wait_server(base, 90)
        # 1) 设置
        res = client.put(f"{base}/api/settings", json={
            "base_url": f"http://127.0.0.1:{mock_port}/v1",
            "api_key": "sk-test",
            "model": "mock-model",
            "agent_model": "mock-agent-model",
            "concurrency": 2,
            "retries": 0,
            "timeout": 30,
        })
        assert_true(res.status_code == 200 and res.json()["settings"]["agent_model"] == "mock-agent-model", "保存智能体模型设置")

        # 2) 无内置技能 + 导入用户技能包（解包、自由查看文件）
        data = client.get(f"{base}/api/agent/skills").json()
        assert_true(data["skills"] == [], "启动时不预置任何内置技能")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("demo-skill/SKILL.md", "---\nname: 演示技能\ndescription: 用于验证技能包解包与运行\n---\nDEMO_SKILL_BODY\n1. 读取 references/rules.md\n2. 运行 scripts/demo.py\n")
            zf.writestr("demo-skill/references/rules.md", "# 质检规则\n输出简洁报告。\n")
            zf.writestr("demo-skill/scripts/demo.py", "open('skill_out.txt', 'w', encoding='utf-8').write('skill ran')\nprint('skill ok')\n")
        imp = client.post(f"{base}/api/agent/skills/import", files={"file": ("demo-skill.zip", buf.getvalue(), "application/zip")})
        assert_true(imp.status_code == 200 and imp.json()["skill"]["id"] == "demo-skill", "导入 zip 技能包并解包")
        assert_true(imp.json()["skill"]["file_count"] == 3, "技能包文件清单完整")
        assert_true(len(client.get(f"{base}/api/agent/skills").json()["skills"]) == 1, "技能列表只含用户导入的技能")
        skill_md = client.get(f"{base}/api/agent/skills/demo-skill/file", params={"path": "SKILL.md"}).json()["file"]
        assert_true("DEMO_SKILL_BODY" in skill_md["content"] or "读取 references/rules.md" in skill_md["content"], "自由查看 SKILL.md 正文")
        rules = client.get(f"{base}/api/agent/skills/demo-skill/file", params={"path": "references/rules.md"}).json()["file"]
        assert_true("质检规则" in rules["content"], "自由查看技能包内参考文档")
        buf2 = io.BytesIO()
        with zipfile.ZipFile(buf2, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("extra-skill/SKILL.md", "---\nname: 附加技能\ndescription: 与演示技能组合使用\n---\nEXTRA_SKILL_BODY\n输出附加汇总。\n")
        imp2 = client.post(f"{base}/api/agent/skills/import", files={"file": ("extra-skill.zip", buf2.getvalue(), "application/zip")})
        assert_true(imp2.status_code == 200 and imp2.json()["skill"]["id"] == "extra-skill", "导入第二个技能包")
        created = client.post(f"{base}/api/agent/skills", json={"name": "测试技能", "description": "desc", "content": "步骤1\n步骤2"}).json()["skill"]
        assert_true(bool(created.get("id")), "新建技能")
        updated = client.put(f"{base}/api/agent/skills/{created['id']}", json={"content": "新步骤"}).json()["skill"]
        assert_true(updated["content"] == "新步骤", "更新技能")
        assert_true(client.delete(f"{base}/api/agent/skills/{created['id']}").json()["ok"], "删除技能")

        # 3) 会话 + 报告生成（run_python）
        conv = client.post(f"{base}/api/agent/conversations", json={}).json()["conversation"]
        cid = conv["id"]
        res = client.post(f"{base}/api/agent/conversations/{cid}/messages", json={"content": "请生成一份分析报告"})
        assert_true(res.status_code == 200, "发送消息启动智能体")
        conv = wait_turn(client, base, cid)
        key = conv["messages"][-1]
        assert_true(key["status"] == "done", "智能体回合正常结束")
        assert_true(any(step["name"] == "run_python" and step["ok"] for step in key["steps"]), "调用 run_python 成功")
        assert_true(any(a["name"] == "report.html" for a in key["artifacts"]), "返回 report.html 产物")
        file_res = client.get(f"{base}/api/agent/files/{cid}/report.html")
        assert_true(file_res.status_code == 200 and "Report" in file_res.text, "产物文件可访问")

        # 4) 智能体发起跑批（create_batch_task）
        res = client.post(f"{base}/api/agent/conversations/{cid}/messages", json={"content": "帮我用这两行数据发起跑批"})
        assert_true(res.status_code == 200, "第二轮回合启动")
        conv = wait_turn(client, base, cid)
        last = conv["messages"][-1]
        step = next((s for s in last["steps"] if s["name"] == "create_batch_task"), None)
        assert_true(step is not None and step["ok"], "智能体调用 create_batch_task 成功")
        tasks = client.get(f"{base}/api/tasks").json()["tasks"]
        assert_true(len(tasks) == 1 and tasks[0]["file_name"] == "agent_对话数据.csv", "任务已创建")
        tid = tasks[0]["id"]
        deadline = time.time() + 30
        task = {}
        while time.time() < deadline:
            task = client.get(f"{base}/api/tasks/{tid}").json()["task"]
            if task.get("status") == "completed" and not task.get("active"):
                break
            time.sleep(0.3)
        assert_true(task.get("status") == "completed" and task.get("success") == 2, "智能体创建的跑批任务完成")
        results = client.get(f"{base}/api/tasks/{tid}/results").json()
        assert_true(results["total"] == 2 and len(results["rows"]) == 2, "结果可读取")

        # 5) 列表 / 技能读取工具
        res = client.post(f"{base}/api/agent/conversations/{cid}/messages", json={"content": "列一下任务"})
        conv = wait_turn(client, base, cid)
        assert_true(conv["messages"][-1]["steps"][-1]["name"] == "list_tasks", "list_tasks 工具可用")
        res = client.post(f"{base}/api/agent/conversations/{cid}/messages", json={"content": "按技能来"})
        conv = wait_turn(client, base, cid)
        assert_true(conv["messages"][-1]["steps"][-1]["name"] == "read_skill", "read_skill 工具可用")

        # 5.5) 仅用 /技能名 引用多个技能，全部 SKILL.md 注入本次任务
        res = client.post(f"{base}/api/agent/conversations/{cid}/messages", json={"content": "/演示技能 /附加技能 多技能协作处理"})
        assert_true(res.status_code == 200, "发送多技能斜杠引用消息")
        conv = wait_turn(client, base, cid)
        last = conv["messages"][-1]
        assert_true(last.get("content") != "MISSING_SKILLS", "多个引用技能的 SKILL.md 均注入 system prompt")
        assert_true(last["steps"][-1]["name"] == "list_skills", "多技能消息正常完成回合")
        assert_true(conv["messages"][-2].get("skills") == ["demo-skill", "extra-skill"], "消息保存全部斜杠引用技能")
        assert_true(conv.get("skills") == ["demo-skill", "extra-skill"], "会话记录当前引用的全部技能")

        # 6) 历史会话列表 + 重命名 + 停止
        convs = client.get(f"{base}/api/agent/conversations").json()["conversations"]
        assert_true(len(convs) == 1 and convs[0]["message_count"] >= 8, "会话历史可查看")
        assert_true(client.patch(f"{base}/api/agent/conversations/{cid}", json={"title": "重命名会话"}).json()["conversation"]["title"] == "重命名会话", "会话重命名")

        # 7) 定时任务 CRUD + 立即执行 + 通过智能体设置/取消定时任务
        sched = client.post(f"{base}/api/agent/schedules", json={
            "name": "每日质检", "prompt": "请生成今日质检日报", "skill": "demo-skill",
            "mode": "daily", "daily_time": "09:30", "weekdays": [1, 3, 5], "enabled": True,
        }).json()["schedule"]
        assert_true(bool(sched["id"]) and bool(sched["next_run_at"]), "创建定时任务并计算下次执行时间")
        scheds = client.get(f"{base}/api/agent/schedules").json()["schedules"]
        assert_true(len(scheds) == 1, "定时任务列表")
        upd = client.put(f"{base}/api/agent/schedules/{sched['id']}", json={"enabled": False}).json()["schedule"]
        assert_true(upd["enabled"] is False, "更新定时任务")
        run = client.post(f"{base}/api/agent/schedules/{sched['id']}/run")
        assert_true(run.status_code == 200, "触发定时任务立即执行")
        deadline = time.time() + 30
        scheds = []
        while time.time() < deadline:
            scheds = client.get(f"{base}/api/agent/schedules").json()["schedules"]
            if scheds and scheds[0].get("last_status") in {"success", "error"}:
                break
            time.sleep(0.3)
        assert_true(scheds[0]["last_status"] == "success" and scheds[0]["last_conversation_id"], "定时任务执行成功并关联会话")
        assert_true(client.delete(f"{base}/api/agent/schedules/{sched['id']}").json()["ok"], "删除定时任务")

        res = client.post(f"{base}/api/agent/conversations/{cid}/messages", json={"content": "帮我设置定时任务"})
        assert_true(res.status_code == 200, "通过智能体设置定时任务")
        conv = wait_turn(client, base, cid)
        step = next((s for s in conv["messages"][-1]["steps"] if s["name"] == "create_schedule"), None)
        assert_true(step is not None and step["ok"], "智能体调用 create_schedule 成功")
        assert_true(len(client.get(f"{base}/api/agent/schedules").json()["schedules"]) == 1, "智能体创建的定时任务已保存")
        res = client.post(f"{base}/api/agent/conversations/{cid}/messages", json={"content": "取消这个定时任务"})
        assert_true(res.status_code == 200, "通过智能体取消定时任务")
        conv = wait_turn(client, base, cid)
        step = next((s for s in conv["messages"][-1]["steps"] if s["name"] == "delete_schedule"), None)
        assert_true(step is not None and step["ok"], "智能体调用 delete_schedule 成功")
        assert_true(client.get(f"{base}/api/agent/schedules").json()["schedules"] == [], "定时任务已取消")

        # 8) MCP：HTTP JSON-RPC
        init = client.post(f"{base}/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "test", "version": "0.1"}}}).json()
        assert_true(init["result"]["serverInfo"]["name"] == "quick-xiaoa", "MCP initialize")
        note = client.post(f"{base}/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"})
        assert_true(note.status_code == 202, "MCP 通知返回 202")
        listed = client.post(f"{base}/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"}).json()["result"]["tools"]
        names = {t["name"] for t in listed}
        for required in ("list_tasks", "create_batch_task", "get_task_results", "run_python", "read_table", "save_table", "save_template", "update_settings", "create_schedule", "delete_schedule", "read_skill_file", "run_skill_script"):
            assert_true(required in names, f"MCP 工具包含 {required}")
        call = client.post(f"{base}/mcp", json={"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "get_task", "arguments": {"task_id": tid}}}).json()["result"]
        assert_true(call["isError"] is False and "completed" in call["content"][0]["text"], "MCP 调用 get_task")
        call = client.post(f"{base}/mcp", json={"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "create_batch_task", "arguments": {"rows": [{"对话": "hi"}], "prompt": "质检", "expected_fields": ["结论"]}}}).json()["result"]
        assert_true(call["isError"] is False and "created" in call["content"][0]["text"], "MCP 直接传表格数据发起跑批")
        call = client.post(f"{base}/mcp", json={"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "read_skill_file", "arguments": {"skill": "demo-skill", "path": "references/rules.md"}}}).json()["result"]
        assert_true(call["isError"] is False and "质检规则" in call["content"][0]["text"], "MCP 自由读取技能包内文件")
        call = client.post(f"{base}/mcp", json={"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "run_skill_script", "arguments": {"skill": "demo-skill", "script": "scripts/demo.py"}}}).json()["result"]
        assert_true(call["isError"] is False and "skill ok" in call["content"][0]["text"], "MCP 运行技能包内脚本")

        # 9) 删除会话清理产物
        assert_true(client.delete(f"{base}/api/agent/conversations/{cid}").json()["ok"], "删除会话")
        assert_true(not (TMP / "data" / "agent_files" / cid).exists(), "删除会话同时清理工作目录")

        print("AGENT E2E OK")
    finally:
        try:
            client.close()
        except Exception:
            pass
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
        mock.shutdown()


if __name__ == "__main__":
    main()
