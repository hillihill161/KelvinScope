"""源码候选包只收录复现所需文件。"""

import hashlib
import json
import shutil
import zipfile

import pytest

from kelvinscope.api import analyze
from tools.build_source import FILES, ROOT, build, collect


def test_source_package_manifest_and_exclusions(tmp_path):
    files = collect()
    assert set(FILES) <= files.keys()
    assert "tests/private/test_private_projects.py" in files
    assert "tests/conftest.py" in files
    assert "tools/public_demo.py" in files
    assert "tools/dc_overview.html" in files
    assert "tools/fem_overview.html" in files
    assert files["LICENSE"] == (ROOT / "LICENSE").read_bytes()
    assert (
        files["requirements-lint.lock"]
        == (ROOT / "requirements-lint.lock").read_bytes()
    )
    assert files["tools/LICENSE.APACHE"] == (ROOT / "tools/LICENSE.APACHE").read_bytes()
    assert "examples/fem/K01-Bar/K01-Bar.eprj3" in files
    assert all(not ({".venv", ".work", "outputs", "__pycache__"} & set(name.split("/"))) for name in files)
    target, digest, count = build(tmp_path / "source.zip")
    assert digest == hashlib.sha256(target.read_bytes()).hexdigest()
    assert count == len(files)
    with zipfile.ZipFile(target) as archive:
        manifest = json.loads(archive.read("KelvinScope/manifest.sha256.json"))
        assert set(archive.namelist()) == {"KelvinScope/" + name for name in [*manifest, "manifest.sha256.json"]}
        for name, expected in manifest.items():
            assert hashlib.sha256(archive.read("KelvinScope/" + name)).hexdigest() == expected
    with pytest.raises(FileExistsError):
        build(target)


def test_source_package_requires_declared_files(tmp_path):
    for name in (*FILES, "tests/conftest.py"):
        dest = tmp_path / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, dest)
    (tmp_path / "README.md").unlink()
    with pytest.raises(FileNotFoundError):
        collect(tmp_path)


def test_source_package_preserves_all_public_project_documents(tmp_path):
    target, _, _ = build(tmp_path / "source.zip")
    with zipfile.ZipFile(target) as archive:
        archive.extractall(tmp_path / "中文 独立目录")
    extracted = tmp_path / "中文 独立目录/KelvinScope"
    for entry in (ROOT / "examples").rglob("*.eprj3"):
        relative = entry.relative_to(ROOT)
        before, after = analyze(entry), analyze(extracted / relative)
        assert before["project"]["diagnostics"] == after["project"]["diagnostics"]
        assert [
            (b["uuid"], b["blocked"], b["counts"], b["diagnostics"])
            for b in before["pcbs"]
        ] == [
            (b["uuid"], b["blocked"], b["counts"], b["diagnostics"])
            for b in after["pcbs"]
        ]


def test_repository_and_standalone_workflow_must_match(tmp_path):
    root = tmp_path / "KelvinScope"
    (tmp_path / ".git").mkdir()
    for name in (*FILES, "tests/conftest.py"):
        dest = root / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, dest)
    workflow = tmp_path / ".github/workflows/kelvinscope.yml"
    workflow.parent.mkdir(parents=True)
    workflow.write_bytes((root / ".github/workflows/ci.yml").read_bytes())
    assert collect(root)
    workflow.write_text("name: drift\n", encoding="utf8")
    with pytest.raises(ValueError, match="工作流不一致"):
        collect(root)
