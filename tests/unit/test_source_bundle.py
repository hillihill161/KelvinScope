"""源码候选包只收录复现所需文件。"""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import zipfile

import pytest

from kelvinscope.api import analyze
from tools.build_source import FILES, ROOT, TOOLS_FILES, build, collect


def test_source_package_manifest_and_exclusions(tmp_path):
    files = collect()
    assert set(FILES) <= files.keys()
    assert not any(name.startswith("tests/private/") for name in files)
    assert "tests/conftest.py" in files
    assert "tools/public_demo.py" in files
    assert "tools/benchmark.py" in files
    assert "tools/benchmark_cases.json" in files
    assert "tools/benchmark_schema.json" in files
    assert "tools/dc_overview.html" in files
    assert "tools/fem_overview.html" in files
    assert b"r02-contact" not in files["tools/contact_sensitivity.py"]
    allowed_tools = set(TOOLS_FILES) | {"tools/LICENSE.APACHE"}
    assert {name for name in files if name.startswith("tools/")} == allowed_tools
    assert not {
        "tools/foc_check.py",
        "tools/build_foc_kit.py",
        "tools/portable_dc.py",
        "tools/sampling_ui.py",
    } & files.keys()
    assert files["LICENSE"] == (ROOT / "LICENSE").read_bytes()
    assert (
        files["requirements-lint.lock"]
        == (ROOT / "requirements-lint.lock").read_bytes()
    )
    assert files["tools/LICENSE.APACHE"] == (ROOT / "tools/LICENSE.APACHE").read_bytes()
    assert "examples/fem/K01-Bar/K01-Bar.eprj3" in files
    expected_showcase = {
        "examples/showcase/kelvin-shunt-demo/README.md",
        "examples/showcase/kelvin-shunt-demo/config.json",
        "examples/showcase/kelvin-shunt-demo/solve-config.json",
        "examples/showcase/kelvin-shunt-demo/before/kelvin-shunt-demo.eprj3",
        "examples/showcase/kelvin-shunt-demo/before/pcb/PCB1.epcb2",
        "examples/showcase/kelvin-shunt-demo/before/sch/Schematic1/P1.esch2",
        "examples/showcase/kelvin-shunt-demo/before/sch/Schematic1/Schematic1.ecfg",
        "examples/showcase/kelvin-shunt-demo/after/kelvin-shunt-demo.eprj3",
        "examples/showcase/kelvin-shunt-demo/after/pcb/PCB1.epcb2",
        "examples/showcase/kelvin-shunt-demo/after/sch/Schematic1/P1.esch2",
        "examples/showcase/kelvin-shunt-demo/after/sch/Schematic1/Schematic1.ecfg",
        "examples/showcase/dual-shunt-crosstalk/README.md",
        "examples/showcase/dual-shunt-crosstalk/config.json",
        "examples/showcase/dual-shunt-crosstalk/solve-config.json",
        "examples/showcase/dual-shunt-crosstalk/before/dual-shunt-crosstalk.eprj3",
        "examples/showcase/dual-shunt-crosstalk/before/pcb/PCB1.epcb2",
        "examples/showcase/dual-shunt-crosstalk/before/sch/Schematic1/P1.esch2",
        "examples/showcase/dual-shunt-crosstalk/before/sch/Schematic1/Schematic1.ecfg",
        "examples/showcase/dual-shunt-crosstalk/after/dual-shunt-crosstalk.eprj3",
        "examples/showcase/dual-shunt-crosstalk/after/pcb/PCB1.epcb2",
        "examples/showcase/dual-shunt-crosstalk/after/sch/Schematic1/P1.esch2",
        "examples/showcase/dual-shunt-crosstalk/after/sch/Schematic1/Schematic1.ecfg",
        "examples/showcase/b41-ina219/LICENSE.md",
        "examples/showcase/b41-ina219/README.md",
        "examples/showcase/b41-ina219/config.json",
        "examples/showcase/b41-ina219/solve-config.json",
        "examples/showcase/b41-ina219/pour-proof.json",
        "examples/showcase/b41-ina219/project/B41 低压功耗与温漂记录仪.eprj3",
        "examples/showcase/b41-ina219/project/pcb/PCB1.epcb2",
        "examples/showcase/b41-ina219/project/sch/Schematic1/P1.esch2",
        "examples/showcase/b41-ina219/project/sch/Schematic1/Schematic1.ecfg",
    }
    actual_showcase = {
        name for name in files if name.startswith("examples/showcase/")
    }
    assert actual_showcase == expected_showcase
    assert max(len(files[name]) for name in expected_showcase) < 2 * 1024 * 1024
    forbidden_parts = {".venv", ".work", "outputs", "__pycache__", "runs", "samples"}
    forbidden_suffixes = {".kscope", ".zip", ".png", ".jpg", ".jpeg", ".pdf", ".7z"}
    assert all(not (forbidden_parts & set(name.split("/"))) for name in files)
    assert all(not name.startswith("tests/private/") for name in files)
    assert all(
        not any(name.lower().endswith(ext) for ext in forbidden_suffixes)
        for name in files
    )
    assert all(
        "foc_1123" not in name.lower() and "cyt2bl3" not in name.lower()
        for name in files
    )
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


def test_source_package_collects_public_tests(tmp_path):
    target, _, _ = build(tmp_path / "source.zip")
    with zipfile.ZipFile(target) as archive:
        archive.extractall(tmp_path)
    extracted = tmp_path / "KelvinScope"
    result = subprocess.run(
        [sys.executable, "-B", "-X", "utf8", "-m", "pytest", "--collect-only", "-q"],
        cwd=extracted,
        env={**os.environ, "PYTHONPATH": str(extracted / "src"), "PYTEST_ADDOPTS": ""},
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf8",
    )
    assert result.returncode == 0, result.stdout[-4000:]
    assert "tests/unit/" in result.stdout
    assert "tests/integration/test_fem_projects.py::" in result.stdout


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
    b41_root = extracted / "examples/showcase/b41-ina219"
    b41_verified = analyze(
        b41_root / "project", pour_proof=b41_root / "pour-proof.json"
    )
    assert b41_verified["pcbs"][0]["blocked"] is False
    assert any(
        d.get("code") == "VERIFIED_POURS"
        for d in b41_verified["pcbs"][0]["diagnostics"]
    )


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
