from __future__ import annotations

import csv
import io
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
TMP = Path(__file__).resolve().parent / "tmp_e2e"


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
            self._send(200, {"object": "list", "data": [{"id": "mock-model", "object": "model"}]})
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
        user_text = ""
        for message in payload.get("messages", []):
            if message.get("role") == "user":
                user_text += str(message.get("content", ""))
        if "FAILME" in user_text:
            self._send(400, {"error": {"message": "mock invalid request", "type": "invalid_request_error"}})
            return
        if "SLOW" in user_text:
            time.sleep(0.22)
        if "不合格" in user_text:
            content = '{"结论":"不合格","风险等级":"高","原因":"mock 判定"}'
        else:
            content = '```json\n{"结论":"合格","风险等级":"低","原因":"mock 判定"}\n```'
        self._send(
            200,
            {
                "id": "chatcmpl-mock",
                "object": "chat.completion",
                "created": int(time.time()),
                "model": "mock-model",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": content},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
            },
        )


def wait_server(base: str, timeout: float = 30) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            response = httpx.get(base + "/api/system", timeout=1.0)
            if response.status_code == 200:
                return
        except Exception:
            pass
        time.sleep(0.15)
    raise RuntimeError("server did not start")


def wait_task(client: httpx.Client, base: str, task_id: str, timeout: float = 60) -> dict:
    deadline = time.time() + timeout
    last = {}
    while time.time() < deadline:
        last = client.get(f"{base}/api/tasks/{task_id}").json()["task"]
        if last.get("status") in {"completed", "error", "stopped", "interrupted"} and not last.get("active"):
            return last
        time.sleep(0.35)
    raise RuntimeError(f"task timeout: {last}")


def make_csv(rows: list[list[str]]) -> bytes:
    buf = io.StringIO()
    csv.writer(buf).writerows(rows)
    return buf.getvalue().encode("utf-8")


def main() -> None:
    if TMP.exists():
        shutil.rmtree(TMP)
    TMP.mkdir(parents=True)
    mock_port = free_port()
    app_port = free_port()
    mock = ThreadingHTTPServer(("127.0.0.1", mock_port), MockHandler)
    threading.Thread(target=mock.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{app_port}"
    log_path = TMP / "server.log"
    env = os.environ.copy()
    env["BATCHSTUDIO_DATA_DIR"] = str(TMP / "data")
    env["BATCHSTUDIO_PORT"] = str(app_port)
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(app_port), "--log-level", "warning"],
        cwd=str(ROOT),
        env=env,
        stdout=log_path.open("w", encoding="utf-8"),
        stderr=subprocess.STDOUT,
    )
    client = httpx.Client(timeout=60.0)
    try:
        wait_server(base)
        print("server started", base)

        # 1) 上传 GBK CSV 并自动识别
        gbk = "工单号,城市,结论\nG001,北京,合格\nG002,上海,不合格\n".encode("gbk")
        response = client.post(base + "/api/upload", files={"file": ("gbk.csv", gbk, "text/csv")})
        response.raise_for_status()
        upload = response.json()
        print("upload gbk:", upload["columns"], upload["encoding"], upload["total_rows"], upload["warnings"])
        assert upload["columns"] == ["工单号", "城市", "结论"], upload
        assert len(upload["preview"]) == 2

        # 2) 重新解析：手动指定编码
        response = client.post(
            base + "/api/preview",
            json={"file_token": upload["file_token"], "encoding": "gbk", "header_mode": "first"},
        )
        response.raise_for_status()
        assert response.json()["columns"] == ["工单号", "城市", "结论"]

        # 3) 模型列表与连接测试
        models = client.post(base + "/api/models", json={"api_key": "sk-mock", "base_url": f"http://127.0.0.1:{mock_port}/v1"})
        models.raise_for_status()
        print("models:", models.json())
        assert models.json()["models"] == ["mock-model"]
        test_conn = client.post(
            base + "/api/test",
            json={"api_key": "sk-mock", "base_url": f"http://127.0.0.1:{mock_port}/v1", "model": "mock-model"},
        )
        test_conn.raise_for_status()
        print("test connection:", test_conn.json())

        # 4) 模板 CRUD
        tpl_payload = {
            "name": "E2E 模板",
            "api_key": "sk-mock",
            "base_url": f"http://127.0.0.1:{mock_port}/v1",
            "model": "mock-model",
            "prompt": "判断结论",
            "expected_fields": ["结论", "风险等级", "原因"],
            "concurrency": 3,
            "response_format_json": True,
        }
        created = client.post(base + "/api/templates", json=tpl_payload)
        created.raise_for_status()
        template = created.json()["template"]
        print("template created:", template["id"], template["name"])
        assert template["expected_fields"] == ["结论", "风险等级", "原因"]
        updated = client.put(base + f"/api/templates/{template['id']}", json={**tpl_payload, "name": "E2E 模板2"})
        updated.raise_for_status()
        assert updated.json()["template"]["name"] == "E2E 模板2"
        assert len(client.get(base + "/api/templates").json()["templates"]) == 1

        # 4.5) 保存运行设置，后续任务不再单独传 API 配置
        saved_settings = client.put(
            base + "/api/settings",
            json={
                "base_url": f"http://127.0.0.1:{mock_port}/v1",
                "api_key": "sk-mock",
                "model": "mock-model",
                "temperature": 0.2,
                "concurrency": 2,
                "retries": 1,
                "timeout": 30,
                "response_format_json": True,
            },
        )
        saved_settings.raise_for_status()
        assert saved_settings.json()["settings"]["model"] == "mock-model"
        assert client.get(base + "/api/settings").json()["settings"]["api_key"] == "sk-mock"

        # 5) 创建主任务
        rows = [
            ["工单号", "城市", "描述"],
            ["A001", "北京", "正常咨询"],
            ["A002", "上海", "客户表示不合格"],
            ["A003", "广州", "FAILME"],
            ["A004", "深圳", "正常回访"],
        ]
        response = client.post(base + "/api/upload", files={"file": ("tasks.csv", make_csv(rows), "text/csv")})
        response.raise_for_status()
        upload = response.json()
        create = client.post(
            base + "/api/tasks",
            json={
                "file_token": upload["file_token"],
                "file_name": "tasks.csv",
                "header_mode": "auto",
                "prompt": "判断该工单是否合格，输出 JSON。",
                "expected_fields": ["结论", "风险等级", "原因"],
            },
        )
        create.raise_for_status()
        task = create.json()["task"]
        task_id = task["id"]
        print("task created:", task_id, task["status"])
        final = wait_task(client, base, task_id)
        print("task final:", {k: final.get(k) for k in ("status", "total", "completed", "success", "failed", "progress", "output_file")})
        assert final["status"] == "completed", final
        assert final["total"] == 4 and final["success"] == 3 and final["failed"] == 1, final
        assert final["output_file"], final

        results = client.get(base + f"/api/tasks/{task_id}/results?offset=0&limit=10").json()
        print("results columns:", results["columns"])
        print("results fields:", results["fields"], "stats:", results["stats"])
        assert results["total"] == 4
        assert set(results["fields"]) >= {"结论", "风险等级", "原因"}
        by_id = {row["工单号"]: row for row in results["rows"]}
        assert by_id["A001"]["分析状态"] == "成功"
        assert by_id["A002"]["结论"] == "不合格"
        assert by_id["A003"]["分析状态"] == "失败"
        assert results["rows"][0]["工单号"] == "A001"
        assert results["rows"][3]["工单号"] == "A004"

        # 懒加载分页：只读目标页，但 total 仍是完整总数
        page1 = client.get(base + f"/api/tasks/{task_id}/results?offset=0&limit=2").json()
        page2 = client.get(base + f"/api/tasks/{task_id}/results?offset=2&limit=2").json()
        assert page1["total"] == 4 and len(page1["rows"]) == 2, page1
        assert page2["total"] == 4 and [r["工单号"] for r in page2["rows"]] == ["A003", "A004"], page2
        assert [r["工单号"] for r in page1["rows"]] == ["A001", "A002"], page1

        errors = client.get(base + f"/api/tasks/{task_id}/errors").json()
        print("errors:", errors["total"], errors["errors"][0]["error"] if errors["errors"] else "")
        assert errors["total"] == 1

        download = client.get(base + f"/api/tasks/{task_id}/download")
        download.raise_for_status()
        xlsx_path = TMP / "result.xlsx"
        xlsx_path.write_bytes(download.content)
        assert xlsx_path.stat().st_size > 0
        from openpyxl import load_workbook

        wb = load_workbook(xlsx_path)
        ws = wb["分析结果"]
        excel_rows = list(ws.iter_rows(values_only=True))
        print("excel header:", excel_rows[0])
        print("excel row1:", excel_rows[1])
        assert excel_rows[0][:4] == ("工单号", "城市", "描述", "分析状态")
        assert len(excel_rows) == 5
        assert excel_rows[1][3] == "成功"

        jsonl = client.get(base + f"/api/tasks/{task_id}/download-jsonl")
        jsonl.raise_for_status()
        assert len(jsonl.text.strip().splitlines()) == 4

        # 5.5) 双模型质检 + 速度统计
        response = client.post(base + "/api/upload", files={"file": ("dual.csv", make_csv(rows), "text/csv")})
        response.raise_for_status()
        dual_upload = response.json()
        create = client.post(
            base + "/api/tasks",
            json={
                "file_token": dual_upload["file_token"],
                "file_name": "dual.csv",
                "prompt": "判断该工单是否合格，输出 JSON。",
                "expected_fields": ["结论", "风险等级", "原因"],
                "dual_model_enabled": True,
                "second_model": "mock-model-b",
            },
        )
        create.raise_for_status()
        dual_id = create.json()["task"]["id"]
        dual_final = wait_task(client, base, dual_id)
        print(
            "dual final:",
            {k: dual_final.get(k) for k in ("status", "completed", "success", "failed", "success_b", "failed_b", "items_per_second", "avg_per_second")},
        )
        assert dual_final["status"] == "completed", dual_final
        assert dual_final["success"] == 3 and dual_final["failed"] == 1, dual_final
        assert dual_final["success_b"] == 3 and dual_final["failed_b"] == 1, dual_final
        assert float(dual_final["avg_per_second"]) > 0, dual_final
        assert abs(float(dual_final["items_per_second"]) - float(dual_final["avg_per_second"])) <= 0.05, dual_final
        dual_results = client.get(base + f"/api/tasks/{dual_id}/results?offset=0&limit=10").json()
        print("dual columns:", dual_results["columns"])
        assert dual_results["dual_model_enabled"] is True
        assert dual_results["second_model"] == "mock-model-b"
        assert "分析状态（mock-model-b）" in dual_results["columns"]
        assert "结论（mock-model-b）" in dual_results["columns"]
        dual_by_id = {row["工单号"]: row for row in dual_results["rows"]}
        assert dual_by_id["A001"]["结论（mock-model-b）"] == "合格"
        assert dual_by_id["A003"]["分析状态（mock-model-b）"] == "失败"
        dual_dl = client.get(base + f"/api/tasks/{dual_id}/download")
        dual_dl.raise_for_status()
        dual_xlsx = TMP / "dual.xlsx"
        dual_xlsx.write_bytes(dual_dl.content)
        dual_wb = load_workbook(dual_xlsx)
        dual_rows = list(dual_wb["分析结果"].iter_rows(values_only=True))
        print("dual excel header:", dual_rows[0])
        assert "结论（mock-model-b）" in dual_rows[0]
        assert "成功（模型 2）" in [r[0] for r in dual_wb["运行概览"].iter_rows(values_only=True) if r and r[0]]
        client.delete(base + f"/api/tasks/{dual_id}").raise_for_status()

        # 6) 暂停 / 继续 / 停止
        slow_rows = [["编号", "内容"]] + [[f"S{i:03d}", "SLOW 分析"] for i in range(24)]
        response = client.post(base + "/api/upload", files={"file": ("slow.csv", make_csv(slow_rows), "text/csv")})
        response.raise_for_status()
        slow_upload = response.json()
        create = client.post(
            base + "/api/tasks",
            json={
                "file_token": slow_upload["file_token"],
                "file_name": "slow.csv",
                "prompt": "输出结论",
            },
        )
        create.raise_for_status()
        slow_id = create.json()["task"]["id"]
        time.sleep(0.7)
        paused = client.post(base + f"/api/tasks/{slow_id}/pause")
        if paused.status_code == 200:
            time.sleep(0.5)
            status = client.get(base + f"/api/tasks/{slow_id}").json()["task"]
            print("paused:", status["status"], status["completed"])
            assert status["status"] == "paused", status
            resumed = client.post(base + f"/api/tasks/{slow_id}/resume")
            assert resumed.status_code == 200
        else:
            print("pause skipped:", paused.text)
        time.sleep(0.4)
        stopped = client.post(base + f"/api/tasks/{slow_id}/stop")
        stopped.raise_for_status()
        slow_final = wait_task(client, base, slow_id)
        print("slow final:", {k: slow_final.get(k) for k in ("status", "completed", "total", "output_file")})
        assert slow_final["status"] == "stopped", slow_final
        assert slow_final["completed"] < slow_final["total"], slow_final

        # 7) 多工作表预览
        from openpyxl import Workbook

        wb2 = Workbook()
        ws1 = wb2.active
        ws1.title = "第一页"
        ws1.append(["A", "B"])
        ws1.append([1, 2])
        ws2 = wb2.create_sheet("第二页")
        ws2.append(["X", "Y", "Z"])
        ws2.append([1, 2, 3])
        buffer = io.BytesIO()
        wb2.save(buffer)
        response = client.post(base + "/api/upload", files={"file": ("book.xlsx", buffer.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})
        response.raise_for_status()
        book = response.json()
        assert book["sheet_names"] == ["第一页", "第二页"]
        preview = client.post(base + "/api/preview", json={"file_token": book["file_token"], "sheet": "第二页"})
        preview.raise_for_status()
        assert preview.json()["columns"] == ["X", "Y", "Z"], preview.json()

        # 8) 删除任务与模板
        client.delete(base + f"/api/tasks/{task_id}").raise_for_status()
        assert client.get(base + f"/api/tasks/{task_id}").status_code == 404
        client.delete(base + f"/api/templates/{template['id']}").raise_for_status()
        assert client.get(base + "/api/templates").json()["templates"] == []

        print("\nALL E2E TESTS PASSED")
    finally:
        client.close()
        proc.terminate()
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()
        mock.shutdown()


if __name__ == "__main__":
    main()
