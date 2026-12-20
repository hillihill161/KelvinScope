import hashlib
import json
import zipfile

import pytest

from kelvinscope.gui import service


def test_save_atomic_failure_keeps_previous_file(tmp_path, monkeypatch):
    target = tmp_path / "项目.kscope"
    target.write_bytes(b"previous")
    root = tmp_path / "task"
    root.mkdir()

    def fail_replace(source, destination):
        raise OSError("simulated replace failure")

    monkeypatch.setattr(service.os, "replace", fail_replace)
    monkeypatch.setattr(service, "missing_inputs", lambda state: [])
    monkeypatch.setattr(service, "stamps", lambda state: [])
    with pytest.raises(OSError, match="simulated replace failure"):
        service.save({"name": "demo"}, {}, target, root)
    assert target.read_bytes() == b"previous"
    assert not list(tmp_path.glob(".*.save-tmp"))


def test_save_session1_does_not_persist_runtime_source_summary(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "missing_inputs", lambda state: [])
    monkeypatch.setattr(service, "stamps", lambda state: [])
    target = tmp_path / "source.kscope"
    state = {
        "name": "demo",
        "source_summary": {
            "schema": "kelvinscope.source-summary.1",
            "parameters": [],
        },
    }
    task = tmp_path / "task"
    task.mkdir()
    service.save(state, {}, target, task)
    with zipfile.ZipFile(target) as archive:
        saved = json.loads(archive.read("session.json"))
    assert saved["format"] == service.SESSION_FORMAT
    assert "source_summary" not in saved["state"]


def test_relocate_candidates_uses_recorded_relative_path(tmp_path):
    moved = tmp_path / "moved"
    moved.mkdir()
    entry = moved / "board.eprj3"
    entry.write_text(json.dumps({"format": "folder", "profile": {}}), encoding="utf8")
    state = {
        "path": str(tmp_path / "old" / "board.eprj3"),
        "locations": {"path": {"relative_path": "moved/board.eprj3", "entry_name": "board.eprj3"}},
    }
    assert service.relocate_candidates(state, tmp_path / "analysis.kscope") == {"path": str(entry.resolve())}


def test_reopen_v070_marks_result_for_review(tmp_path, monkeypatch):
    target = tmp_path / "legacy.kscope"
    state = {"path": str(tmp_path / "board.eprj3"), "stamps": [{"files": {}}]}
    entry = tmp_path / "board.eprj3"
    entry.write_text("{}", encoding="utf8")
    state["path"] = str(entry)
    raw = json.dumps({"format": service.SESSION_FORMAT, "software_version": "0.7.0", "state": state}, ensure_ascii=False, separators=(",", ":")).encode()
    manifest = {"session.json": hashlib.sha256(raw).hexdigest()}
    with zipfile.ZipFile(target, "w") as archive:
        archive.writestr("session.json", raw)
        archive.writestr("sha256.json", json.dumps(manifest))

    monkeypatch.setattr(service, "load", lambda saved, root, validate_explicit_proof=False: saved.update(stamps=[{"files": {}}]))
    restored, dirs = service.reopen(target, tmp_path / "restore")
    assert not dirs
    assert restored["stale"] and restored["result_review"]


def test_session1_preserves_legacy_state_without_persisting_runtime_summary(
    tmp_path, monkeypatch
):
    target = tmp_path / "legacy-state.kscope"
    entry = tmp_path / "board.eprj3"
    entry.write_text("{}", encoding="utf8")
    state = {
        "path": str(entry),
        "stamps": [{"files": {}}],
        "legacy_ui": {"tab": 3},
    }
    raw = json.dumps(
        {
            "format": service.SESSION_FORMAT,
            "software_version": "0.8.0",
            "state": state,
        },
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode()
    manifest = {"session.json": hashlib.sha256(raw).hexdigest()}
    with zipfile.ZipFile(target, "w") as archive:
        archive.writestr("session.json", raw)
        archive.writestr("sha256.json", json.dumps(manifest))

    monkeypatch.setattr(
        service,
        "load",
        lambda saved, root, validate_explicit_proof=False: saved.update(
            stamps=[{"files": {}}]
        ),
    )
    restored, dirs = service.reopen(target, tmp_path / "restore")
    assert not dirs and restored["legacy_ui"] == {"tab": 3}


def test_unknown_session_format_is_rejected_before_loading(tmp_path, monkeypatch):
    target = tmp_path / "future.kscope"
    raw = json.dumps(
        {
            "format": "kelvinscope.session.999",
            "software_version": "9.9.9",
            "state": {},
        },
        separators=(",", ":"),
    ).encode()
    manifest = {"session.json": hashlib.sha256(raw).hexdigest()}
    with zipfile.ZipFile(target, "w") as archive:
        archive.writestr("session.json", raw)
        archive.writestr("sha256.json", json.dumps(manifest))
    load_called = False

    def fail_load(*args, **kwargs):
        nonlocal load_called
        load_called = True
        raise AssertionError("未知格式不应进入工程加载")

    monkeypatch.setattr(service, "load", fail_load)
    with pytest.raises(ValueError, match="不支持的分析文件格式"):
        service.reopen(target, tmp_path / "restore")
    assert not load_called


def test_export_localized_source_categories(tmp_path):
    entry = tmp_path / "board.eprj3"
    entry.write_text('{"format":"folder","profile":{"pcbs":{}}}', "utf8")
    target = tmp_path.parent / (tmp_path.name + "-report")
    source_summary = {
        "schema": "kelvinscope.source-summary.1",
        "parameters": [
            {
                "key": "shunt_resistance",
                "label": "分流电阻值",
                "value": 0.1,
                "unit": "Ω",
                "source": "extracted",
                "basis": "工程提取的分流候选与工况阻值一致",
            },
            {
                "key": "copper_thickness",
                "label": "铜厚",
                "value": 35,
                "unit": "µm",
                "source": "assumption",
                "basis": "受控示范模型参数",
            },
        ],
    }
    state = {
        "path": str(entry),
        "name": "B41 示范",
        "board_name": "PCB1",
        "summary": "stable",
        "config": {},
        "stamps": [],
        "diagnostics": [],
        "times": {},
        "source_summary": source_summary,
    }
    service.export(state, {}, target, tmp_path / "task")
    page = (target / "index.html").read_text("utf8")
    assert "工程提取的分流候选" in page
    assert "用户输入/确认" not in page
    assert "模型假设" in page and "受控示范模型参数" in page
    assert "<td>extracted</td>" not in page
    assert "<td>assumption</td>" not in page
