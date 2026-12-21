import json
import subprocess
from types import SimpleNamespace

import pytest

from tools import editor


def fake_reply(*, ok=True, value=None, returncode=0, stdout=None, stderr=b""):
    payload = {"ok": ok, "value": value}
    return SimpleNamespace(
        returncode=returncode,
        stdout=json.dumps(payload).encode("utf8") if stdout is None else stdout,
        stderr=stderr,
    )


def test_cli_uses_explicit_environment_path(monkeypatch):
    calls = []
    monkeypatch.setenv("KELVINSCOPE_EDA_CLI", "eda-cli-explicit.exe")
    monkeypatch.setattr(editor.shutil, "which", lambda name: calls.append(name) or None)
    monkeypatch.setattr(
        editor.subprocess,
        "run",
        lambda command, **kwargs: calls.append((command, kwargs))
        or fake_reply(value={"status": "ok"}),
    )

    assert editor.cli("doctor") == {"status": "ok"}
    assert calls[0] == (["eda-cli-explicit.exe", "doctor"], {
        "capture_output": True,
        "timeout": 150,
        "check": False,
    })


@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [(None, "lceda-pro-fallback", "lceda-pro-fallback"),
     ("lceda-pro-explicit", "easyeda-pro-fallback", "lceda-pro-explicit")],
)
def test_cli_probes_lceda_then_easyeda(monkeypatch, first, second, expected):
    monkeypatch.delenv("KELVINSCOPE_EDA_CLI", raising=False)
    probed = []
    values = iter((first, second))
    monkeypatch.setattr(editor.shutil, "which", lambda name: probed.append(name) or next(values))
    seen = []
    monkeypatch.setattr(
        editor.subprocess,
        "run",
        lambda command, **kwargs: seen.append(command) or fake_reply(value=1),
    )

    assert editor.cli("mode", "query") == 1
    assert seen[0][0] == expected
    expected_probes = ["lceda-pro"] if first else ["lceda-pro", "easyeda-pro"]
    assert probed == expected_probes


def test_cli_reports_missing_executable(monkeypatch):
    monkeypatch.delenv("KELVINSCOPE_EDA_CLI", raising=False)
    monkeypatch.setattr(editor.shutil, "which", lambda _name: None)

    with pytest.raises(FileNotFoundError, match="KELVINSCOPE_EDA_CLI"):
        editor.cli("doctor")


def test_cli_wraps_non_json_output_with_command_and_streams(monkeypatch):
    monkeypatch.setenv("KELVINSCOPE_EDA_CLI", "eda-cli")
    monkeypatch.setattr(
        editor.subprocess,
        "run",
        lambda *_args, **_kwargs: fake_reply(
            returncode=7, stdout=b"not-json", stderr=b"diagnostic"
        ),
    )

    with pytest.raises(RuntimeError) as caught:
        editor.cli("doctor")
    message = str(caught.value)
    assert "eda-cli doctor" in message
    assert "7" in message
    assert "not-json" in message
    assert "diagnostic" in message


def test_cli_wraps_non_utf8_stdout(monkeypatch):
    monkeypatch.setenv("KELVINSCOPE_EDA_CLI", "eda-cli")
    monkeypatch.setattr(
        editor.subprocess,
        "run",
        lambda *_args, **_kwargs: fake_reply(
            returncode=1, stdout=b"\xff\xfe\xfa", stderr=b"decode-error"
        ),
    )

    with pytest.raises(RuntimeError, match="非 JSON") as caught:
        editor.cli("doctor")
    assert "decode-error" in str(caught.value)


def test_cli_rejects_non_object_json(monkeypatch):
    monkeypatch.setenv("KELVINSCOPE_EDA_CLI", "eda-cli")
    monkeypatch.setattr(
        editor.subprocess,
        "run",
        lambda *_args, **_kwargs: fake_reply(stdout=b"[]"),
    )

    with pytest.raises(RuntimeError, match="非 JSON") as caught:
        editor.cli("doctor")
    assert "[]" in str(caught.value)


def test_cli_reports_invalid_explicit_environment_path(monkeypatch):
    monkeypatch.setenv("KELVINSCOPE_EDA_CLI", "missing-eda-cli")

    def missing(*_args, **_kwargs):
        raise FileNotFoundError("missing executable")

    monkeypatch.setattr(editor.subprocess, "run", missing)
    with pytest.raises(FileNotFoundError, match="missing-eda-cli"):
        editor.cli("doctor")


def test_cli_wraps_timeout_with_command_and_streams(monkeypatch):
    monkeypatch.setenv("KELVINSCOPE_EDA_CLI", "eda-cli")

    def timeout(*_args, **_kwargs):
        raise subprocess.TimeoutExpired(
            ["eda-cli", "doctor"], 150, output=b"partial", stderr=b"still-running"
        )

    monkeypatch.setattr(editor.subprocess, "run", timeout)
    with pytest.raises(RuntimeError) as caught:
        editor.cli("doctor")
    message = str(caught.value)
    assert "eda-cli doctor" in message
    assert "partial" in message
    assert "still-running" in message


def test_cli_raw_and_value_return_contract(monkeypatch):
    monkeypatch.setenv("KELVINSCOPE_EDA_CLI", "eda-cli")
    monkeypatch.setattr(
        editor.subprocess,
        "run",
        lambda *_args, **_kwargs: fake_reply(value={"answer": 42}),
    )

    assert editor.cli("doctor") == {"answer": 42}
    assert editor.cli("doctor", raw=True) == {"ok": True, "value": {"answer": 42}}

    monkeypatch.setattr(
        editor.subprocess,
        "run",
        lambda *_args, **_kwargs: fake_reply(ok=False, value={"reason": "offline"}, returncode=3),
    )
    assert editor.cli("doctor", raw=True) == {
        "ok": False,
        "value": {"reason": "offline"},
    }
    with pytest.raises(RuntimeError):
        editor.cli("doctor")
