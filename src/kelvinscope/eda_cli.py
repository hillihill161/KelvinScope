"""本机 EDA CLI 定位、进程返回码和外层 JSON 协议。"""

import json
import os
import shlex
import shutil
import subprocess


def _command_text(command):
    return shlex.join(str(item) for item in command)


def _output_summary(value, limit=2000):
    if value is None:
        return "<empty>"
    if isinstance(value, bytes):
        text = value.decode("utf8", errors="replace")
    else:
        text = str(value)
    text = text.strip()
    if not text:
        return "<empty>"
    return text if len(text) <= limit else text[:limit] + "…"


def find_cli():
    explicit = os.environ.get("KELVINSCOPE_EDA_CLI", "").strip()
    if explicit:
        return explicit
    return shutil.which("lceda-pro") or shutil.which("easyeda-pro")


def _cli_executable():
    executable = find_cli()
    if executable:
        return executable
    raise FileNotFoundError(
        "未找到嘉立创 EDA CLI。请设置 KELVINSCOPE_EDA_CLI 为可执行文件路径，"
        "或将 lceda-pro/easyeda-pro 加入 PATH。"
    )


def cli(*args, raw=False, timeout=150):
    command = [_cli_executable(), *args]
    command_text = _command_text(command)
    try:
        r = subprocess.run(command, capture_output=True, timeout=timeout, check=False)
    except FileNotFoundError as exc:
        raise FileNotFoundError(
            f"嘉立创 EDA CLI 不可执行，调用命令：{command_text}。"
            "请检查 KELVINSCOPE_EDA_CLI 或 PATH。"
        ) from exc
    except subprocess.TimeoutExpired as exc:
        stdout = getattr(exc, "stdout", getattr(exc, "output", None))
        stderr = getattr(exc, "stderr", None)
        returncode = getattr(exc, "returncode", None)
        raise RuntimeError(
            f"嘉立创 EDA CLI 调用超时：{command_text}；退出码：{returncode!r}；"
            f"stdout：{_output_summary(stdout)}；stderr：{_output_summary(stderr)}"
        ) from exc
    try:
        data = json.loads(r.stdout)
        if not isinstance(data, dict):
            raise TypeError("CLI JSON 顶层必须是对象")
    except (TypeError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError(
            f"嘉立创 EDA CLI 返回非 JSON：{command_text}；退出码：{getattr(r, 'returncode', None)}；"
            f"stdout：{_output_summary(getattr(r, 'stdout', None))}；"
            f"stderr：{_output_summary(getattr(r, 'stderr', None))}"
        ) from exc
    if r.returncode or data.get("ok") is not True or "value" not in data:
        if raw:
            if data.get("ok") is not False:
                return {
                    "ok": False,
                    "error": {"code": "CLI_INVALID", "exit": r.returncode},
                }
            return data
        raise RuntimeError(data)
    return data if raw else data["value"]
