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
