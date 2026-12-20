"""公开交付必须能运行完整链路，异常和缺件均显式失败。"""

import json
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from kelvinscope.dc import solve_project
from tools.make_revision_example import build
from tools.public_demo import run

ROOT = Path(__file__).resolve().parents[2]


def test_release_version_matches_build_and_cli(capsys):
    from kelvinscope import __version__
    from kelvinscope.cli import main
    from tools.build_portable import VERSION

    project = tomllib.loads((ROOT / "pyproject.toml").read_text("utf8"))["project"]
    assert VERSION == project["version"] == __version__
    assert project.get("license") == "MIT"
    assert (ROOT / "LICENSE").is_file()
    assert __version__ in (ROOT / "CHANGELOG.md").read_text("utf8")
    ci_text = (ROOT / ".github/workflows/ci.yml").read_text("utf8")
    assert f"kelvinscope-{VERSION}-py3-none-any.whl" in ci_text
    assert "requirements-lint.lock" in ci_text
    assert "ruff check src tests" in ci_text
    with pytest.raises(SystemExit) as exit_info:
        main(["--version"])
    assert exit_info.value.code == 0
    assert capsys.readouterr().out.strip().endswith(__version__)


def test_public_revision_demo(tmp_path):
    output = run(ROOT / "examples", tmp_path)
    result = json.loads((output / "verified.json").read_text("utf8"))
    assert result["modified_tracks"] == {"modified": 1}
    assert result["comparison_rows"] == 3
    assert 0 < result["after_error_ma"] < result["before_error_ma"]
    assert result["gain_ma"] == pytest.approx(
        result["before_error_ma"] - result["after_error_ma"]
    )


def test_revision_generator_changes_only_track(tmp_path):
    folder = tmp_path / "new"
    build(folder)
    expected = ROOT / "examples/revision"
    for name in (
        "before/revision.eprj3",
        "after/revision.eprj3",
        "before/pcb/board.epcb2",
        "after/pcb/board.epcb2",
        "before/sch/Schematic1/Schematic1.ecfg",
        "before/sch/Schematic1/P1.esch2",
        "after/sch/Schematic1/Schematic1.ecfg",
        "after/sch/Schematic1/P1.esch2",
        "config.json",
    ):
        assert (folder / name).read_text("utf8") == (expected / name).read_text("utf8")
    before = (folder / "before/pcb/board.epcb2").read_text("utf8").split("|\n")
    after = (folder / "after/pcb/board.epcb2").read_text("utf8").split("|\n")
    edits = [(a, b) for a, b in zip(before, after, strict=True) if a != b]
    assert len(edits) == 1
    old, new = [json.loads(row.split("||")[1]) for row in edits[0]]
    assert old.pop("endX") == 70 and new.pop("endX") == 25 and old == new
    with pytest.raises(FileExistsError):
        build(folder)


def test_missing_public_board_is_failure(tmp_path):
    board = tmp_path / "missing-board"
    shutil.copytree(ROOT / "examples/fem/K01-Bar", board)
    (board / "pcb/K01-bar.epcb2").unlink()
    config = json.loads((ROOT / "examples/dc/bar.json").read_text("utf8"))
    with pytest.raises(ValueError, match="PCB 名称缺失"):
        solve_project(board, config)


def test_private_suite_requires_explicit_data():
    if not (ROOT / "tests/private").is_dir():
        assert not any(
            (ROOT / "tests").rglob("test_private_*.py")
        )
        return
    env = {k: v for k, v in os.environ.items() if k != "KELVINSCOPE_PRIVATE_DATA"}
    proc = subprocess.run(
        [
            sys.executable,
            "-B",
            "-X",
            "utf8",
            "-m",
            "pytest",
            "tests/private",
            "--collect-only",
            "-q",
            "-p",
            "no:cacheprovider",
        ],
        cwd=ROOT,
        check=False,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf8",
        timeout=30,
    )
    assert proc.returncode == 4
    assert "私有回归需要" in proc.stdout + proc.stderr


def test_strict_runner_rejects_skips(tmp_path):
    shutil.copyfile(ROOT / "tests/conftest.py", tmp_path / "conftest.py")
    (tmp_path / "test_skip.py").write_text(
        "import pytest\ndef test_skip():\n    pytest.skip('injected skip')\n", "utf8"
    )
    proc = subprocess.run(
        [
            sys.executable,
            "-B",
            "-X",
            "utf8",
            "-m",
            "pytest",
            "-q",
            "--fail-on-skip",
            "-p",
            "no:cacheprovider",
        ],
        cwd=tmp_path,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf8",
        timeout=30,
    )
    assert proc.returncode == 1 and "1 skipped" in proc.stdout
