"""便携包清单、路径及损坏诊断。无需下载运行时。"""

import hashlib
import io
import json
import shutil
import zipfile
from pathlib import Path

import pytest

from kelvinscope.api import analyze
from kelvinscope.parser import read_project
from kelvinscope.proof import digest as proof_digest
from portable import launcher
from tools import build_portable
from tools.build_portable import (
    PREFIX,
    add_file,
    example_file_bytes,
    pack_examples,
    proof_bound_eprj3,
)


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


def test_portable_preserves_proof_bound_eprj3_and_strips_unbound(tmp_path):
    examples_root = Path(__file__).resolve().parents[2] / "examples"
    showcase_src = examples_root / "showcase/b41-ina219"
    archive_path = tmp_path / "examples-portable.zip"
    manifest = {}
    with zipfile.ZipFile(archive_path, "x", compression=zipfile.ZIP_DEFLATED) as out:
        pack_examples(out, manifest, examples_root)

    extracted_root = tmp_path / "extracted"
    with zipfile.ZipFile(archive_path) as zf:
        zf.extractall(extracted_root)
    packed_showcase = extracted_root / PREFIX / "examples/showcase/b41-ina219"
    packed_entry = packed_showcase / "project/B41 低压功耗与温漂记录仪.eprj3"
    assert packed_entry.read_bytes() == (
        showcase_src / "project/B41 低压功耗与温漂记录仪.eprj3"
    ).read_bytes()
    proof = json.loads((packed_showcase / "pour-proof.json").read_text("utf8"))
    project, _ = read_project(packed_entry)
    assert proof_digest(project["files"]) == proof["input_sha256"]
    analyzed = analyze(
        packed_showcase / "project", pour_proof=packed_showcase / "pour-proof.json"
    )
    assert analyzed["pcbs"][0]["blocked"] is False
    assert analyzed["pcbs"][0]["pour_proof"]["input_sha256"] == proof["input_sha256"]
    for variant in ("before", "after"):
        dual_packed = (
            extracted_root / PREFIX / f"examples/showcase/dual-shunt-crosstalk/{variant}"
        )
        dual_analyzed = analyze(dual_packed)
        assert dual_analyzed["pcbs"][0]["blocked"] is False

    # 仅 checksum 自洽但未通过 read_proof 完整校验的伪造凭据，不得绕过 UUID 剥离
    fake_root = tmp_path / "fake-examples"
    shutil.copytree(examples_root / "fem/K01-Bar", fake_root / "K01-Bar")
    fake_entry = fake_root / "K01-Bar/K01-Bar.eprj3"
    entry_obj = json.loads(fake_entry.read_text("utf8"))
    entry_obj.update(owner_uuid="a" * 32, creator_uuid="b" * 32, modifier_uuid="c" * 32)
    fake_entry.write_text(json.dumps(entry_obj), "utf8")
    fake_project, _ = read_project(fake_entry)
    fake_payload = {"method": "fake/1", "input_sha256": proof_digest(fake_project["files"])}
    fake_payload["checksum"] = proof_digest(fake_payload)
    (fake_root / "pour-proof.json").write_text(json.dumps(fake_payload), "utf8")

    bound_fake = proof_bound_eprj3(fake_root)
    assert fake_entry.resolve() not in bound_fake
    stripped = json.loads(example_file_bytes(fake_entry, bound_fake).decode("utf8"))
    assert not ({"owner_uuid", "creator_uuid", "modifier_uuid"} & stripped.keys())


def test_built_portable_cmd_entries_are_manifested_and_runs_is_exempt(
    tmp_path, monkeypatch
):
    # 用固定摘要的最小输入构造真实 build_portable.build 产物，避免单测下载运行时。
    project_root = tmp_path / "project"
    for relative in ("portable", "examples", "docs", "tools"):
        (project_root / relative).mkdir(parents=True, exist_ok=True)
    (project_root / "portable/launcher.py").write_bytes(
        (Path(__file__).resolve().parents[2] / "portable/launcher.py").read_bytes()
    )
    (project_root / "portable/requirements-runtime.lock").write_bytes(b"runtime\n")
    (project_root / "portable/THIRD-PARTY-NOTICES.md").write_bytes(b"notices\n")
    (project_root / "tools/public_demo.py").write_bytes(b"def run(*args): pass\n")
    (project_root / "LICENSE").write_bytes(b"license\n")
    (project_root / "docs/桌面使用说明.md").write_bytes(b"desktop\n")
    (project_root / "docs/批量核验.md").write_bytes(b"batch\n")
    monkeypatch.setattr(build_portable, "ROOT", project_root)

    cache = tmp_path / "cache"
    wheelhouse = tmp_path / "wheelhouse"
    cache.mkdir()
    wheelhouse.mkdir()

    runtime_name = "runtime.zip"
    runtime_path = cache / runtime_name
    with zipfile.ZipFile(runtime_path, "w") as runtime:
        runtime.writestr("python.exe", b"python")
    monkeypatch.setattr(
        build_portable,
        "RUNTIME",
        {runtime_name: hashlib.sha256(runtime_path.read_bytes()).hexdigest()},
    )

    wheel_tops = {
        "shiboken6.whl": "shiboken6",
        "pyside6_essentials.whl": "PySide6",
        "numpy.whl": "numpy",
        "scipy.whl": "scipy",
        "shapely.whl": "shapely",
    }
    wheel_hashes = {}
    for filename, top in wheel_tops.items():
        path = wheelhouse / filename
        with zipfile.ZipFile(path, "w") as wheel:
            wheel.writestr(f"{top}/stub.py", b"pass\n")
        wheel_hashes[filename] = hashlib.sha256(path.read_bytes()).hexdigest()
    monkeypatch.setattr(build_portable, "WHEELS", wheel_hashes)

    project_wheel = tmp_path / (
        f"kelvinscope-{build_portable.VERSION}-py3-none-any.whl"
    )
    with zipfile.ZipFile(project_wheel, "w") as wheel:
        wheel.writestr("kelvinscope/__init__.py", b"__version__ = 'test'\n")
        wheel.writestr(
            f"kelvinscope-{build_portable.VERSION}.dist-info/METADATA", b"metadata\n"
        )

    target = tmp_path / "portable.zip"
    build_portable.build(target, cache, wheelhouse, project_wheel)
    extracted = tmp_path / "extracted"
    with zipfile.ZipFile(target) as archive:
        archive.extractall(extracted)
    package_root = extracted / PREFIX.rstrip("/")
    manifest = json.loads((package_root / "manifest.sha256.json").read_text("utf8"))
    command_files = {path.name for path in package_root.glob("*.cmd")}
    assert command_files == {"KelvinScope.cmd", "RUN-DEMO.cmd", "RUN-CLI.cmd", "SELF-TEST.cmd"}
    assert command_files <= manifest.keys()

    runs_file = package_root / "runs/runtime-state.json"
    runs_file.parent.mkdir()
    runs_file.write_text("runtime state", encoding="utf8")
    monkeypatch.setattr(launcher, "ROOT", package_root)
    assert launcher.verify() == len(manifest)
    assert "runs/runtime-state.json" not in manifest
