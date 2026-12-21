"""session.1 到 session.2 的来源快照和失败保护。"""

import hashlib
import json
import zipfile

import pytest

from kelvinscope.gui import service


def write_session(path, fmt, state):
    raw = json.dumps(
        {"format": fmt, "software_version": "0.8.0", "state": state},
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode()
    manifest = {"session.json": hashlib.sha256(raw).hexdigest()}
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("session.json", raw)
        archive.writestr("sha256.json", json.dumps(manifest))


def test_session1_migrates_in_memory_without_replacing_source(tmp_path, monkeypatch):
    entry = tmp_path / "board.eprj3"
    entry.write_text("{}", encoding="utf8")
    target = tmp_path / "old.kscope"
    state = {"path": str(entry), "stamps": [{"files": {}}], "config": {}}
    write_session(target, service.LEGACY_SESSION_FORMAT, state)
    before = hashlib.sha256(target.read_bytes()).hexdigest()
    monkeypatch.setattr(
        service,
        "load",
        lambda saved, root, validate_explicit_proof=False: saved.update(
            stamps=[{"files": {}}],
            source_summary={
                "schema": "kelvinscope.source-summary.2",
                "parameters": [{"key": "mesh", "source": "missing"}],
            },
        ),
    )

    restored, dirs = service.reopen(target, tmp_path / "restore")

    assert not dirs
    assert restored["migration_pending"]
    assert restored["migrated_from"] == service.LEGACY_SESSION_FORMAT
    assert restored["provenance"]["parameters"][0]["key"] == "mesh"
    assert hashlib.sha256(target.read_bytes()).hexdigest() == before


def test_session2_save_persists_provenance_without_runtime_alias(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "missing_inputs", lambda state: [])
    monkeypatch.setattr(service, "stamps", lambda state: [])
    target = tmp_path / "new.kscope"
    state = {
        "name": "demo",
        "source_summary": {
            "schema": "kelvinscope.source-summary.2",
            "parameters": [
                {
                    "key": "engineering_version",
                    "value": "4.1.126",
                    "raw_value": "4.1.126",
                    "conversion": "原样",
                    "source": "extracted",
                }
            ],
        },
        "migration_pending": True,
        "migrated_from": service.LEGACY_SESSION_FORMAT,
    }
    task = tmp_path / "task"
    task.mkdir()
    service.save(state, {}, target, task)

    with zipfile.ZipFile(target) as archive:
        raw = json.loads(archive.read("session.json"))
    assert raw["format"] == service.SESSION_FORMAT
    assert "source_summary" not in raw["state"]
    assert raw["state"]["provenance"]["parameters"][0]["key"] == "engineering_version"
    assert "migration_pending" not in raw["state"]


def test_session2_roundtrip_reads_persisted_provenance(tmp_path, monkeypatch):
    entry = tmp_path / "board.eprj3"
    entry.write_text("{}", encoding="utf8")
    target = tmp_path.parent / (tmp_path.name + "-roundtrip.kscope")
    task = tmp_path / "save-task"
    task.mkdir()
    state = {
        "path": str(entry),
        "stamps": [{"files": {}}],
        "config": {},
        "source_summary": {
            "schema": "kelvinscope.source-summary.2",
            "parameters": [{"key": "mesh", "source": "missing", "value": None}],
        },
    }
    monkeypatch.setattr(service, "missing_inputs", lambda saved: [])
    monkeypatch.setattr(service, "stamps", lambda saved: [{"files": {}}])
    service.save(state, {}, target, task)
    monkeypatch.setattr(
        service,
        "load",
        lambda saved, root, validate_explicit_proof=False: saved.update(
            stamps=[{"files": {}}]
        ),
    )

    restored, dirs = service.reopen(target, tmp_path / "restore")

    assert not dirs
    assert "migration_pending" not in restored
    assert restored["provenance"]["schema"] == "kelvinscope.source-summary.2"
    assert restored["provenance"]["parameters"][0]["key"] == "mesh"


def test_migration_failure_does_not_change_original(tmp_path, monkeypatch):
    entry = tmp_path / "board.eprj3"
    entry.write_text("{}", encoding="utf8")
    target = tmp_path / "bad-input.kscope"
    write_session(
        target,
        service.LEGACY_SESSION_FORMAT,
        {"path": str(entry), "stamps": [{"files": {}}]},
    )
    before = target.read_bytes()

    def fail_load(*args, **kwargs):
        raise ValueError("工程输入摘要变化")

    monkeypatch.setattr(service, "load", fail_load)
    with pytest.raises(ValueError, match="工程输入摘要变化"):
        service.reopen(target, tmp_path / "restore")
    assert target.read_bytes() == before


def test_config_digest_change_keeps_session_but_discards_old_results(
    tmp_path, monkeypatch
):
    entry = tmp_path / "board.eprj3"
    entry.write_text("{}", encoding="utf8")
    target = tmp_path / "changed-config.kscope"
    state = {
        "path": str(entry),
        "config": {"pcb": "PCB1", "steps_mm": [1.0]},
        "stamps": [{"files": {}}],
        "provenance": {
            "schema": "kelvinscope.source-summary.2",
            "config_sha256": "old-config",
            "parameters": [],
        },
    }
    write_session(target, service.SESSION_FORMAT, state)
    monkeypatch.setattr(
        service,
        "load",
        lambda saved, root, validate_explicit_proof=False: saved.update(
            stamps=[{"files": {}}]
        ),
    )

    restored, dirs = service.reopen(target, tmp_path / "restore")

    assert not dirs
    assert restored.get("stale") is True
    assert restored.get("confirmed") is False


def test_corrupt_session_is_rejected_before_loading(tmp_path, monkeypatch):
    target = tmp_path / "corrupt.kscope"
    target.write_bytes(b"not a zip")
    called = False

    def fail_load(*args, **kwargs):
        nonlocal called
        called = True

    monkeypatch.setattr(service, "load", fail_load)
    with pytest.raises(ValueError, match="不是有效 ZIP"):
        service.reopen(target, tmp_path / "restore")
    assert not called


def test_real_project_move_change_and_failed_save_preserve_archive(tmp_path):
    import shutil
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    original = tmp_path / "bundle"
    board = shutil.copytree(root / "examples/fem/K01-Bar", original / "board")
    state = {
        "path": str(board),
        "config": service.read(root / "examples/dc/bar.json"),
        "confirmed": True,
    }
    task = tmp_path / "load"
    task.mkdir()
    service.load(state, task)
    state["board_name"] = state["config"]["pcb"]
    service.compute("solve", state, {}, task)
    service.save(
        state, {"solve": task / "solve"}, original / "bar.kscope", tmp_path / "s"
    )
    moved = original.rename(tmp_path / "moved")
    target = moved / "bar.kscope"
    before = service.sha(target)
    restored, dirs = service.reopen(target, tmp_path / "restore")
    assert Path(restored["path"]).parent == moved / "board"
    assert restored["source_summary"] == state["source_summary"]
    assert "solve" in dirs
    entry = Path(restored["path"])
    entry.write_bytes(entry.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="INPUT_CHANGED"):
        service.save(restored, dirs, target, tmp_path / "race")
    stale, invalid = service.reopen(target, tmp_path / "stale")
    assert not invalid and stale["stale"]
    with pytest.raises(ValueError, match="另存"):
        service.save(stale, invalid, target, tmp_path / "blocked")
    assert service.sha(target) == before
    assert stale["config"] == state["config"]
    with zipfile.ZipFile(target) as archive:
        assert "solve/dc.json" in archive.namelist()


def test_migration_rejects_unlisted_payload(tmp_path):
    target = tmp_path / "broken.kscope"
    write_session(target, service.LEGACY_SESSION_FORMAT, {"path": "not-loaded.eprj3"})
    with zipfile.ZipFile(target, "a") as archive:
        archive.writestr("solve/extra.csv", "unlisted data")
    before = service.sha(target)
    with pytest.raises(ValueError, match="sha256.json"):
        service.reopen(target, tmp_path / "restore")
    assert service.sha(target) == before
