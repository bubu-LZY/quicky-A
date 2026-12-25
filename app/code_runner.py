from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import time
import traceback
from pathlib import Path
from typing import Any, Optional

MAX_OUTPUT = 20000


def _child_cmd(script: Path, result: Path) -> list[str]:
    """复用当前程序自带的 Python 解释器执行用户代码。

    开发模式下调用 run.py；打包后直接调用 exe 自身的 --run-code 入口，
    这样即使机器上没有安装 Python 也能运行智能体生成的代码。
    """
    if getattr(sys, "frozen", False):
        return [sys.executable, "--run-code", str(script), str(result)]
    runner = Path(__file__).resolve().parent.parent / "run.py"
    return [sys.executable, str(runner), "--run-code", str(script), str(result)]


def child_main(script_path: str, result_path: str) -> int:
    """子进程入口：执行脚本并把 stdout/stderr/异常写入结果文件。"""
    script = Path(script_path)
    result = Path(result_path)
    payload: dict[str, Any] = {"ok": False, "stdout": "", "stderr": "", "error": "", "duration": 0.0}
    out = io.StringIO()
    err = io.StringIO()
    old_out, old_err = sys.stdout, sys.stderr
    sys.stdout, sys.stderr = out, err
    started = time.monotonic()
    code = 0
    try:
        source = script.read_text(encoding="utf-8")
        namespace: dict[str, Any] = {"__name__": "__main__", "__file__": str(script)}
        exec(compile(source, str(script), "exec"), namespace)
        payload["ok"] = True
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 0
        payload["ok"] = code == 0
        if code:
            payload["error"] = f"程序以退出码 {code} 结束"
    except BaseException as exc:  # noqa: BLE001 - 用户代码的任何异常都要回报
        payload["error"] = f"{type(exc).__name__}: {exc}\n{traceback.format_exc(limit=8)}"
    finally:
        sys.stdout, sys.stderr = old_out, old_err
    payload["stdout"] = out.getvalue()[-MAX_OUTPUT:]
    payload["stderr"] = err.getvalue()[-MAX_OUTPUT:]
    payload["duration"] = round(time.monotonic() - started, 3)
    try:
        result.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass
    return code


def execute_code(
    script_path: Path,
    cwd: Path,
    timeout: float = 60.0,
    env: Optional[dict[str, str]] = None,
) -> dict[str, Any]:
    """父进程调用：启动子进程执行脚本，返回执行结果。

    result 文件放在工作目录的 .scripts 下，不会污染脚本所在目录（例如技能包目录）。
    """
    scripts_dir = cwd / ".scripts"
    scripts_dir.mkdir(parents=True, exist_ok=True)
    result_path = scripts_dir / f"{script_path.stem}.{int(time.time() * 1000)}.result.json"
    started = time.monotonic()
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    run_env = os.environ.copy()
    if env:
        run_env.update({str(k): str(v) for k, v in env.items()})
    try:
        proc = subprocess.run(
            _child_cmd(script_path, result_path),
            cwd=str(cwd),
            capture_output=True,
            timeout=timeout,
            creationflags=creationflags,
            env=run_env,
        )
    except subprocess.TimeoutExpired:
        _cleanup(result_path)
        return {
            "ok": False,
            "stdout": "",
            "stderr": "",
            "error": f"代码执行超时（{timeout:.0f} 秒）",
            "duration": round(time.monotonic() - started, 3),
        }
    except Exception as exc:
        _cleanup(result_path)
        return {
            "ok": False,
            "stdout": "",
            "stderr": "",
            "error": f"无法启动 Python 子进程：{exc}",
            "duration": round(time.monotonic() - started, 3),
        }
    if result_path.exists():
        try:
            data = json.loads(result_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("duration", round(time.monotonic() - started, 3))
                _cleanup(result_path)
                return data
        except Exception:
            pass
    _cleanup(result_path)
    stdout = (proc.stdout or b"").decode("utf-8", "ignore")[-4000:]
    stderr = (proc.stderr or b"").decode("utf-8", "ignore")[-4000:]
    return {
        "ok": proc.returncode == 0,
        "stdout": stdout,
        "stderr": stderr,
        "error": "" if proc.returncode == 0 else f"子进程退出码 {proc.returncode}",
        "duration": round(time.monotonic() - started, 3),
    }


def _cleanup(path: Path) -> None:
    try:
        if path.exists():
            path.unlink()
    except OSError:
        pass
