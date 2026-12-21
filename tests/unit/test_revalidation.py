"""隔离重铺生命周期。模拟 CLI 边界，使用真实 v2 校验和离线解析。"""

import json

import pytest
from revalidation_stub import EditorStub
from test_preparation import records

from kelvinscope import eda_cli
from kelvinscope import revalidation as rv
from kelvinscope.api import analyze
from kelvinscope.parser import read_project
from kelvinscope.proof import EDA_VERSION, METHOD, digest, proof_path


def test_missing_client(monkeypatch):
    monkeypatch.delenv("KELVINSCOPE_EDA_CLI", raising=False)
    monkeypatch.setattr(eda_cli.shutil, "which", lambda name: None)
    status = rv.probe_eda_revalidation()
    assert not status["available"] and "未安装" in status["reason"]


@pytest.mark.parametrize(
    ("doctor", "mode", "reason"),
    [
        ({"connected": False}, None, "未运行"),
        ({"versionMatch": False}, None, "版本不匹配"),
        ({"bridgeVersion": "4.1.126"}, None, "版本不匹配"),
        ({}, "ONLINE", "在线模式"),
        ({}, "HALF_OFFLINE", ""),
        ({}, "OFFLINE", ""),
    ],
)
def test_probe_is_read_only(doctor, mode, reason):
    def call(*args):
        if args == ("doctor",):
            return {
                "connected": True,
                "versionMatch": True,
                "bridgeVersion": EDA_VERSION,
                **doctor,
            }
        assert args == ("mode", "query") and mode is not None
        return {"mode": mode}

    status = rv.probe_eda_revalidation(call)
    assert status["available"] == (not reason)
    assert reason in status["reason"] and status["mode"] == mode


@pytest.mark.parametrize(
    ("fault", "reason"),
    [
        ("", ""),
        ("unfilled", ""),
        ("empty", "0 个有效覆铜"),
        ("save", "保存失败"),
        ("reopen", "重开回读"),
        ("drc", "未通过编辑器 DRC"),
        ("gerber", "Gerber 对称差"),
        ("metal", "铜面差异超限"),
        ("drill", "钻孔差异超限"),
        ("same", "输入摘要相同"),
        ("timeout", "未重复写入"),
        ("stop", "已取消"),
    ],
)
def test_isolated_revalidation(factory, tmp_path, monkeypatch, fault, reason):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    rows = records()
    missing = rows.pop(4) if fault == "unfilled" else None
    entry = factory(rows)
    (entry.parent / "extra.dat").write_bytes(b"original")
    before = rv.snapshot(entry.parent)
    source, _ = read_project(entry)
    editor = EditorStub(tmp_path, fault)
    editor.missing_row = missing
    monkeypatch.setattr(rv, "cli", editor.cli)
    monkeypatch.setattr(rv, "compare_cam", editor.compare_cam)
    delivery = tmp_path / "out/project"
    target = tmp_path / "out/pour-proof.json"
    stages = []

    def run():
        return rv.run_revalidation(
            entry,
            copy_to=delivery,
            output=target,
            pcb="p",
            cache=True,
            progress=stages.append,
            cancelled=lambda: fault == "stop" and editor.writes > 0,
        )

    if reason:
        with pytest.raises(ValueError, match=reason):
            run()
        assert not target.exists() and not list((tmp_path / "local").rglob("*.json"))
        failure = json.loads((target.parent / "pour-proof-failure.json").read_bytes())
        assert failure["stage"] == stages[-1] and reason in failure["error"]
        assert failure["source_unchanged"] and not failure["proof_generated"]
        if fault in ("empty", "timeout"):
            trace = json.loads(target.with_suffix(".cli.json").read_bytes())
            assert trace["steps"][-1]["stage"].startswith("readback_after_")
    else:
        result = run()
        proof = json.loads(target.read_bytes())
        assert proof["method"] == METHOD and result["status"] == "PASS"
        final, _ = read_project(delivery)
        assert (
            proof["input_sha256"] == digest(final["files"]) != digest(source["files"])
        )
        assert proof["source_input_sha256"] == digest(source["files"])
        assert proof_path(final, "p").read_bytes() == target.read_bytes()
        assert (delivery / "extra.dat").read_bytes() == b"original"
        assert not analyze(delivery, pour_proof=target)["pcbs"][0]["blocked"]
        assert any(
            d["code"] == "BAD_POUR_PROOF"
            for d in analyze(entry, pour_proof=target)["pcbs"][0]["diagnostics"]
        )
    assert analyze(entry)["pcbs"][0]["blocked"]
    assert not proof_path(source, "p").exists()
    assert editor.writes == 1 and not editor.active
    assert rv.snapshot(entry.parent) == before and not list(
        tmp_path.glob("ks-verify-*")
    )


def test_output_guard_runs_before_directory_creation(factory, tmp_path):
    entry = factory(records())
    for copy, proof in [
        (entry.parent / "new", tmp_path / "proof.json"),
        (tmp_path / "copy", entry.parent / "new/proof.json"),
    ]:
        with pytest.raises(ValueError, match="输入目录之外"):
            rv.run_revalidation(entry, copy_to=copy, output=proof)
    assert not (entry.parent / "new").exists()


def test_reused_session_is_never_invoked_or_closed(monkeypatch):
    def reused(*args):
        if args == ("session", "list"):
            return [
                {
                    "sessionId": "busy",
                    "status": "ready",
                    "origin": "cli",
                    "headless": True,
                }
            ]
        assert args == ("open", "--headless", "true")
        return {"sessionId": "busy"}

    monkeypatch.setattr(rv, "cli", reused)
    with pytest.raises(ValueError, match="独立 CLI 会话"), rv.session():
        pytest.fail("复用了已有会话")


def test_open_timeout_closes_only_new_exact_copy(tmp_path, monkeypatch):
    entry = tmp_path / "ks-verify-current" / "example.eprj3"
    active = {}
    closed = []

    def call(*args):
        if args == ("session", "list"):
            return list(active.values())
        if args[0] == "open":
            for sid, path in (("own", entry), ("other", tmp_path / "other.eprj3")):
                active[sid] = {
                    "sessionId": sid,
                    "origin": "cli",
                    "status": "open",
                    "headless": True,
                    "path": str(path),
                }
            raise RuntimeError("模拟打开超时")
        assert args[:2] == ("session", "close")
        closed.append(args[3])
        return {"status": "closed"}

    monkeypatch.setattr(rv, "cli", call)
    with pytest.raises(RuntimeError, match="打开超时"), rv.session(entry):
        pytest.fail("超时后不能继续写入")
    assert closed == ["own"]
