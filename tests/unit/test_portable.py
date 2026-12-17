"""便携包清单、路径及损坏诊断。无需下载运行时。"""

import hashlib
import io
import json
import zipfile

import pytest

from portable import launcher
from tools.build_portable import add_file


@pytest.fixture
def package(tmp_path, monkeypatch):
    files = {
        "app/main.py": b"pass",
        "runtime/runtime.bin": b"runtime",
        "examples/input.txt": b"input",
    }
    for name, content in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    manifest = {
        name: hashlib.sha256(content).hexdigest() for name, content in files.items()
    }
    (tmp_path / "manifest.sha256.json").write_text(json.dumps(manifest), "utf8")
    monkeypatch.setattr(launcher, "ROOT", tmp_path)
    return tmp_path, manifest


def test_manifest_accepts_complete_package(package):
    assert launcher.verify() == 3


@pytest.mark.parametrize("change", ["missing", "tampered", "extra"])
def test_manifest_rejects_damaged_package(package, change):
    root, _ = package
    target = root / "examples/input.txt"
    if change == "missing":
        target.unlink()
    elif change == "tampered":
        target.write_text("changed", "utf8")
    else:
        (root / "app/unlisted.py").write_text("pass", "utf8")
    with pytest.raises(ValueError):
        launcher.verify()


@pytest.mark.parametrize(
    "name",
    ["../escape", "/absolute", "C:/outside", "app//file", "app/./file", "app\\file"],
)
def test_manifest_rejects_unsafe_names(package, name):
    root, manifest = package
    manifest[name] = "0" * 64
    (root / "manifest.sha256.json").write_text(json.dumps(manifest), "utf8")
    with pytest.raises(ValueError, match="格式|越界"):
        launcher.verify()


@pytest.mark.parametrize(
    "name", ["../escape", "/absolute", "C:/outside", "app//file", "app/./file"]
)
def test_archive_writer_rejects_unsafe_names(name):
    with (
        zipfile.ZipFile(io.BytesIO(), "w") as archive,
        pytest.raises(ValueError, match="不安全"),
    ):
        add_file(archive, {}, name, b"content")


def test_archive_writer_rejects_duplicate():
    with zipfile.ZipFile(io.BytesIO(), "w") as archive:
        manifest = {}
        add_file(archive, manifest, "app/one", b"1")
        with pytest.raises(ValueError, match="重复"):
            add_file(archive, manifest, "app/one", b"2")
