"""Windows 文件锁用定向故障注入复现，原件与其他临时目录保持不变。"""

import hashlib
import json
from pathlib import Path

import pytest

from kelvinscope import tempfiles
from kelvinscope.cli import main


def test_temporary_copy_removes_only_owned_directory(tmp_path):
    source = tmp_path / "original.eprj2"
    source.write_bytes(b"original")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    with tempfiles.temporary_copy(source, digest) as copy:
        assert copy != source and copy.read_bytes() == source.read_bytes()
        assert tempfiles.validate(copy.parent)[1]["source_sha256"] == digest
    assert not copy.parent.exists()
    assert source.read_bytes() == b"original"


def test_locked_copy_reports_receipt_then_can_be_cleaned(tmp_path, monkeypatch):
    source = tmp_path / "original.eprj2"
    source.write_bytes(b"design")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    unlink = Path.unlink
    calls = []

    def locked(path, *args, **kwargs):
        if path.name == "source.eprj2":
            calls.append(path)
            raise PermissionError("simulated Windows handle")
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", locked)
    with (
        pytest.warns(RuntimeWarning, match="cleanup-temp"),
        tempfiles.temporary_copy(source, digest) as copy,
    ):
        folder = copy.parent
    receipt = json.loads((folder / tempfiles.RECEIPT).read_text("utf8"))
    assert len(calls) == receipt["attempts"] == 3
    assert receipt["source_sha256"] == digest
    assert receipt["remaining_sha256"] == {"source.eprj2": digest}
    assert receipt["remaining"] == [tempfiles.RECEIPT, "source.eprj2"]
    monkeypatch.setattr(Path, "unlink", unlink)
    assert main(["cleanup-temp", str(folder)]) == 0
    assert not folder.exists() and source.read_bytes() == b"design"


@pytest.mark.parametrize("fault", ["receipt", "identity", "extra"])
def test_cleanup_refuses_unowned_or_unexpected_content(tmp_path, fault):
    folder = tmp_path / "kelvinscope-guard"
    folder.mkdir()
    source = folder / "source.eprj2"
    source.write_bytes(b"keep")
    receipt = {
        "schema": "kelvinscope.temp.1",
        "directory": str(folder.resolve()),
        "source_sha256": "a" * 64,
    }
    if fault == "identity":
        receipt["directory"] = str(tmp_path)
    if fault != "receipt":
        (folder / tempfiles.RECEIPT).write_text(json.dumps(receipt), "utf8")
    if fault == "extra":
        (folder / "user-file").write_text("keep", "utf8")
    assert main(["cleanup-temp", str(folder)]) == 2
    assert source.read_bytes() == b"keep"


def test_cleanup_error_preserves_body_exception(tmp_path):
    source = tmp_path / "original.eprj2"
    source.write_bytes(b"design")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    folder = None

    def fail_in_copy():
        nonlocal folder
        with tempfiles.temporary_copy(source, digest) as copy:
            folder = copy.parent
            (folder / "unexpected").write_text("keep", "utf8")
            raise RuntimeError("original failure")

    with (
        pytest.warns(RuntimeWarning, match="清理失败"),
        pytest.raises(RuntimeError, match="original failure"),
    ):
        fail_in_copy()
    assert (folder / "unexpected").read_text("utf8") == "keep"
    (folder / "unexpected").unlink()
    assert tempfiles.cleanup(folder)["removed"]


def test_cleanup_rechecks_content_after_locked_attempt(tmp_path, monkeypatch):
    folder = tmp_path / "kelvinscope-retry"
    folder.mkdir()
    source = folder / "source.eprj2"
    source.write_bytes(b"design")
    receipt = {
        "schema": "kelvinscope.temp.1",
        "directory": str(folder.resolve()),
        "source_sha256": hashlib.sha256(b"design").hexdigest(),
    }
    (folder / tempfiles.RECEIPT).write_text(json.dumps(receipt), "utf8")
    unlink = Path.unlink

    def inject_file(path, *args, **kwargs):
        if path == source:
            (folder / "user-file").write_bytes(b"preserve")
            raise PermissionError("simulated lock")
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", inject_file)
    with pytest.raises(ValueError, match="非预期"):
        tempfiles.cleanup(folder, delay=0)
    assert source.read_bytes() == b"design"
    assert (folder / "user-file").read_bytes() == b"preserve"


def test_cleanup_refuses_reparse_directory(tmp_path, monkeypatch):
    from types import SimpleNamespace

    folder = tmp_path / "kelvinscope-junction"
    folder.mkdir()
    lstat = Path.lstat

    def reparse(path, *args, **kwargs):
        if path == folder:
            return SimpleNamespace(st_mode=0o40755, st_file_attributes=0x400)
        return lstat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", reparse)
    with pytest.raises(ValueError, match="不是 KelvinScope"):
        tempfiles.validate(folder)
