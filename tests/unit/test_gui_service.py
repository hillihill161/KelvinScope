import ast
import hashlib
import json
import zipfile
from pathlib import Path

import pytest

from kelvinscope.gui import service


def test_gui_service_has_no_cli_import():
    tree = ast.parse(Path(service.__file__).read_text("utf8"))
    imported = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    imported.update(
        node.module or ""
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
    )
    assert not any(name == "kelvinscope.cli" or name.endswith(".cli") for name in imported)


def test_compute_uses_application_result_and_source_state(tmp_path, monkeypatch):
    from kelvinscope.dc import application
    from kelvinscope.gui import field

    entry = tmp_path / "board.eprj3"
    entry.write_text("{}", encoding="utf8")
    root = tmp_path / "worker"
    root.mkdir()
    state = {
        "path": str(entry),
        "pcb": "PCB1",
        "board_name": "PCB1",
        "config": {"pcb": "PCB1", "steps_mm": [0.5]},
        "source": "用户确认",
        "demo": False,
        "confirmed": True,
    }
    seen = {}

    def execute(kind, **kwargs):
        seen.update(kind=kind, **kwargs)
        output = Path(kwargs["output"])
        output.mkdir(parents=True, exist_ok=True)
        data = {"status": "stable", "source_summary": {"parameters": []}}
        (output / "dc.json").write_text(json.dumps(data), encoding="utf8")
        return {
            "kind": kind,
            "status": "stable",
            "returncode": 0,
            "data": data,
            "error": None,
            "output": output,
            "result": output / "dc.json",
        }

    monkeypatch.setattr(application, "execute", execute)
    monkeypatch.setattr(field, "prepare", lambda data, folder: None)
    service.compute("solve", state, {}, root)

    assert seen["kind"] == "solve"
    assert seen["path"] == str(entry)
    assert seen["source_state"] == {
        "source": "用户确认",
        "demo": False,
        "confirmed": True,
        "contact": "主接触",
    }
    assert (root / "input.json").is_file()
    assert json.loads((root / "solve" / "view.json").read_text("utf8"))["status"] == "stable"


@pytest.mark.parametrize("kind", ["solve", "optimize"])
@pytest.mark.parametrize(
    "changes, code, returncode",
    [
        ({"steps_mm": []}, "MESH_STEP", 2),
        ({"input_sha256": "0" * 64}, "INPUT_CHANGED", 1),
    ],
)
def test_real_rejection_matches_application_gui_and_cli(
    tmp_path, kind, changes, code, returncode
):
    from kelvinscope import cli
    from kelvinscope.dc import application
    from kelvinscope.proof import digest

    demo = Path(__file__).resolve().parents[2] / "examples/showcase/kelvin-shunt-demo"
    path = demo / "before"
    cfg = service.read(demo / "solve-config.json")
    cfg.pop("origins")  # 本次来源由会话提供，避免示例的假设标签覆盖它。
    cfg.update(changes)
    config = tmp_path / "config.json"
    service.write(config, cfg)
    context = {"source": "拒绝路径复核", "confirmed": True, "demo": False}
    state = dict(
        context, path=str(path), pcb=cfg["pcb"], board_name=cfg["pcb"], config=cfg
    )
    if kind == "solve":
        context["contact"] = "主接触"

    direct, worker, command = (tmp_path / name for name in ("direct", "worker", "cli"))
    execution = application.execute(
        kind, path=path, config=config, output=direct, source_state=context
    )
    assert execution["status"] == "rejected"
    assert execution["returncode"] == returncode
    assert execution["error"]["code"] == code
    worker.mkdir()
    with pytest.raises(ValueError, match=code) as exc:
        service.compute(kind, state, {}, worker)
    assert execution["error"]["message"] in str(exc.value)
    assert not (worker / kind / "view.json").exists()
    assert cli.main(
        [kind, str(path), "--config", str(config), "-o", str(command)],
        source_state=context,
    ) == returncode

    data = execution["data"]
    summary = data["source_summary"]
    domain = next(row for row in summary["parameters"] if row["key"] == "domain")
    assert domain["source_object"]["session_source"] == context["source"]
    expected = execution["error"]
    if kind == "optimize":
        expected = {
            "version": data["version"],
            "status": "rejected",
            "config_digest": digest(cfg),
            "input": execution["error"]["input"],
            "error": execution["error"],
            "source_summary": summary,
            "groups": [],
            "channels": [],
            "diagnostics": [],
        }
    for out in (direct, worker / kind, command):
        assert service.read(out / service.RESULT[kind]) == data
        assert service.read(out / "source-summary.json") == summary
        assert service.read(out / "diagnostics.json") == expected


@pytest.mark.parametrize(
    "kind, has_error", [("solve", True), ("solve", False), ("optimize", False)]
)
def test_compute_surfaces_structured_rejection_and_diagnostics(
    tmp_path, monkeypatch, kind, has_error
):
    from kelvinscope.dc import application

    entry = tmp_path / "board.eprj3"
    entry.write_text("{}", encoding="utf8")
    root = tmp_path / "worker"
    root.mkdir()
    state = {
        "path": str(entry),
        "pcb": "PCB1",
        "board_name": "PCB1",
        "config": {"pcb": "PCB1", "steps_mm": [0.5]},
    }
    detail = {"code": "MISSING", "message": "测试拒绝"}
    diagnostics = {"status": "rejected", "error": detail} if kind == "optimize" else detail

    def execute(kind, **kwargs):
        output = Path(kwargs["output"])
        output.mkdir(parents=True, exist_ok=True)
        service.write(output / "diagnostics.json", diagnostics)
        return {
            "kind": kind,
            "status": "rejected",
            "returncode": 2,
            "data": None,
            "error": detail if has_error else None,
            "output": output,
            "result": output / service.RESULT[kind],
        }

    monkeypatch.setattr(application, "execute", execute)
    with pytest.raises(ValueError, match="MISSING · 测试拒绝"):
        service.compute(kind, state, {}, root)
    assert service.read(root / kind / "diagnostics.json") == diagnostics


def test_cli_uses_same_application_entry_and_source_state(tmp_path, monkeypatch):
    from kelvinscope import cli
    from kelvinscope.dc import application

    entry = tmp_path / "board.eprj3"
    config = tmp_path / "config.json"
    output = tmp_path / "cli"
    entry.write_text("{}", encoding="utf8")
    config.write_text("{}", encoding="utf8")
    source_state = {"source": "CLI 测试", "confirmed": True}
    seen = {}

    def execute(kind, **kwargs):
        seen.update(kind=kind, **kwargs)
        return {
            "kind": kind,
            "status": "stable",
            "returncode": 0,
            "data": {},
            "error": None,
            "output": output,
            "result": output / "dc.json",
        }

    monkeypatch.setattr(application, "execute", execute)
    assert (
        cli.main(
            ["solve", str(entry), "--config", str(config), "-o", str(output)],
            source_state=source_state,
        )
        == 0
    )
    assert seen["kind"] == "solve"
    assert seen["source_state"] is source_state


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
