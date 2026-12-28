from __future__ import annotations

"""v1.0.1 智能体稳定性回归：空回复 / 截断自动翻倍 max_tokens 重试、历史滚动摘要压缩。

直接驱动 app.agent._run_turn（用 FakeClient 替换真实模型请求），不依赖网络。
运行：python tests/test_agent_resilience.py
"""
import asyncio
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(__file__).resolve().parent / "tmp_agent_resilience"
if TMP.exists():
    shutil.rmtree(TMP)
TMP.mkdir(parents=True)
os.environ["BATCHSTUDIO_DATA_DIR"] = str(TMP / "data")
os.environ.setdefault("QXA_UPDATE_DISABLE", "1")
sys.path.insert(0, str(ROOT))

from app import agent, storage  # noqa: E402

PASS = 0
FAIL = 0


def check(cond: bool, message: str, extra: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print("OK  " + message)
    else:
        FAIL += 1
        print("FAIL " + message + ((" | " + str(extra)[:300]) if extra != "" else ""))


class _Msg:
    def __init__(self, content: str = "", tool_calls=None):
        self.content = content
        self.tool_calls = tool_calls or []


class _Choice:
    def __init__(self, message, finish_reason):
        self.message = message
        self.finish_reason = finish_reason


class _Completion:
    def __init__(self, message, finish_reason="stop"):
        self.choices = [_Choice(message, finish_reason)]


class _FakeCompletions:
    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        if not self.script:
            raise AssertionError("FakeCompletions 脚本已耗尽，收到多余请求")
        step = self.script.pop(0)
        if isinstance(step, BaseException):
            raise step
        return step(kwargs) if callable(step) else step


class _FakeChat:
    def __init__(self, script):
        self.completions = _FakeCompletions(script)


class _FakeClient:
    def __init__(self, script):
        self.chat = _FakeChat(script)


def _answer(text: str, finish: str = "stop"):
    return lambda kw: _Completion(_Msg(text), finish)


def _summary(text: str):
    return lambda kw: _Completion(_Msg(text), "stop")


def _setup_model(script, max_tokens=None):
    settings = {
        "base_url": "http://127.0.0.1:9/v1",
        "api_key": "sk-test",
        "model": "mock-model",
        "agent_model": "mock-agent-model",
        "timeout": 30,
    }
    if max_tokens:
        settings["max_tokens"] = max_tokens
    storage.write_settings(settings)
    client = _FakeClient(script)
    agent._make_client = lambda cfg: (client, None)  # type: ignore[assignment]
    return client


def _new_conv(cid: str):
    conv = {
        "id": cid,
        "title": "t",
        "skill": "",
        "created_at": storage.now_iso(),
        "updated_at": storage.now_iso(),
        "messages": [],
        "history": [],
    }
    agent.write_conversation(conv)
    return conv


async def _run_turn(cid: str, content: str = "问题"):
    agent.start_turn(cid, content)
    task = agent.RUNNING.get(cid)
    if task is not None:
        await asyncio.gather(task, return_exceptions=True)
    return agent.read_conversation(cid)


def _last_assistant(conv):
    for m in reversed(conv.get("messages") or []):
        if m.get("role") == "assistant":
            return m
    return {}


def _tools_calls(client):
    return [c for c in client.chat.completions.calls if c.get("tools")]


def _summary_calls(client):
    return [c for c in client.chat.completions.calls if not c.get("tools")]


def test_truncated_reply_retries_with_doubled_max_tokens():
    client = _setup_model([
        _answer("", "length"),          # 第一次：被 max_tokens 截断，正文为空
        _answer("单日最高约 35 张。"),    # 追问后给出最终文字回答
    ], max_tokens=800)
    cid = storage.new_id()
    _new_conv(cid)
    conv = asyncio.run(_run_turn(cid))
    assistant = _last_assistant(conv)
    calls = _tools_calls(client)
    check(len(calls) == 2, "截断后自动重试一次（共 2 次模型请求）", len(calls))
    check(calls[0].get("max_tokens") == 800, "首次请求沿用设置里的 max_tokens=800", calls[0].get("max_tokens"))
    check(calls[1].get("max_tokens") >= 4096, "截断后 max_tokens 自动提升到 >=4096", calls[1].get("max_tokens"))
    nudge = [m for m in calls[1]["messages"] if m.get("role") == "user" and "截断" in str(m.get("content"))]
    check(len(nudge) == 1, "重试时附带「被截断，请直接给最终文字回答」的追问", nudge)
    check("单日最高约 35 张" in (assistant.get("content") or ""), "最终回复是真实答案而不是占位", assistant.get("content"))
    check(not any(m.get("_nudge") for m in conv.get("history") or []), "内部追问标记 _nudge 不落盘到历史")


def test_empty_reply_nudges_instead_of_placeholder():
    client = _setup_model([
        _answer("", "stop"),            # 第一次：空回复
        _answer("这是最终回答。"),       # 追问后回答
    ], max_tokens=1200)
    cid = storage.new_id()
    _new_conv(cid)
    conv = asyncio.run(_run_turn(cid))
    assistant = _last_assistant(conv)
    calls = _tools_calls(client)
    check(len(calls) == 2, "空回复会追问一次（共 2 次模型请求）", len(calls))
    check(any("没有输出任何文字" in str(m.get("content")) for m in calls[1]["messages"] if m.get("role") == "user"), "追问内容说明上次没有输出文字")
    check(assistant.get("content") == "这是最终回答。", "最终用追问后的文字作答", assistant.get("content"))


def test_empty_reply_twice_falls_back_after_limit():
    client = _setup_model([_answer("", "stop"), _answer("", "stop"), _answer("", "stop")], max_tokens=1000)
    cid = storage.new_id()
    _new_conv(cid)
    conv = asyncio.run(_run_turn(cid))
    assistant = _last_assistant(conv)
    check(len(_tools_calls(client)) == 3, "最多追问 MAX_EMPTY_RETRIES=2 次（共 3 次请求）", len(_tools_calls(client)))
    check("模型没有返回内容" in (assistant.get("content") or ""), "追问耗尽后才显示兜底占位", assistant.get("content"))


def test_history_compaction_writes_rolling_summary():
    client = _setup_model([
        _summary("摘要：用户在做质检，已跑完 3 个任务，结论是合格率 87%。"),
        _answer("根据摘要，结论是合格率 87%。"),
    ])
    cid = storage.new_id()
    conv = _new_conv(cid)
    history = []
    for i in range(60):
        role = "user" if i % 2 == 0 else "assistant"
        history.append({"role": role, "content": f"第{i}轮 " + ("内容" * 1200)})
    conv["history"] = history
    agent.write_conversation(conv)
    conv = asyncio.run(_run_turn(cid))
    check(conv.get("summary") == "摘要：用户在做质检，已跑完 3 个任务，结论是合格率 87%。", "压缩后摘要写入会话 summary 字段", conv.get("summary"))
    sum_calls = _summary_calls(client)
    check(len(sum_calls) >= 1, "压缩调用了一次无工具摘要请求", len(sum_calls))
    agent_calls = _tools_calls(client)
    sys_prompt = str(agent_calls[0]["messages"][0]["content"])
    check("此前对话摘要" in sys_prompt and "合格率 87%" in sys_prompt, "后续请求的系统提示里带上摘要", sys_prompt[-160:])
    sent = agent_calls[0]["messages"]
    check(len(sent) < 45 and not any("第0轮" in str(m.get("content")) for m in sent), "已压缩的最早轮次不再逐条发送给模型", len(sent))
    check(any("已压缩" in line or "压缩成摘要" in line for line in storage.read_agent_log(cid).splitlines()), "日志记录了历史压缩事件")


def test_compaction_failure_keeps_full_history():
    client = _setup_model([
        RuntimeError("summary endpoint unavailable"),
        _answer("仍然可以回答。"),
    ])
    cid = storage.new_id()
    conv = _new_conv(cid)
    history = []
    for i in range(56):
        role = "user" if i % 2 == 0 else "assistant"
        history.append({"role": role, "content": f"第{i}轮 " + ("字" * 4000)})
    conv["history"] = history
    agent.write_conversation(conv)
    conv = asyncio.run(_run_turn(cid))
    assistant = _last_assistant(conv)
    check(not conv.get("summary"), "摘要失败时不写入空摘要")
    check(assistant.get("content") == "仍然可以回答。", "摘要失败不影响正常回答", assistant.get("content"))


def test_trim_history_still_pairs_tool_messages():
    msgs = [{"role": "user", "content": "u1"}, {"role": "assistant", "content": "a1"},
            {"role": "user", "content": "u2"}, {"role": "assistant", "content": "a2"},
            {"role": "user", "content": "u3"}]
    trimmed = agent._trim_history(msgs, budget=10, max_messages=2)
    check(trimmed and trimmed[0]["role"] == "user", "_trim_history 仍在 user 边界裁剪（不破坏 tool 配对）", trimmed)


def main() -> None:
    test_truncated_reply_retries_with_doubled_max_tokens()
    test_empty_reply_nudges_instead_of_placeholder()
    test_empty_reply_twice_falls_back_after_limit()
    test_history_compaction_writes_rolling_summary()
    test_compaction_failure_keeps_full_history()
    test_trim_history_still_pairs_tool_messages()
    print(f"RESILIENCE PASS {PASS}, FAIL {FAIL}")
    if FAIL:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
