"""Public regression cases shipped with the repository."""

import json
from pathlib import Path

import numpy as np
import pytest

from kelvinscope.cli import main
from kelvinscope.dc import DCError, solve_project

ROOT = Path(__file__).resolve().parents[2]
PUBLIC = ROOT / "examples/fem/KS-Layers"


def config(name):
    return json.loads((ROOT / f"examples/dc/{name}.json").read_text("utf8"))


def test_adaptive_optimization_and_comparison(tmp_path):
    revision = ROOT / "examples/revision"
    cfg = json.loads((revision / "config.json").read_bytes())
    cfg.update(steps_mm=[0.25], adaptive_vertices=[1500, 2500, 4500])
    job = tmp_path / "config.json"
    job.write_text(json.dumps(cfg), "utf8")
    opt = tmp_path / "opt"
    assert main(["optimize", str(revision / "before"), "--config", str(job), "-o", str(opt)]) == 0
    args = ["compare", str(revision / "before"), str(revision / "after"),
            "--config", str(opt / "config.json"), "--recommendation", str(opt / "recommended.json")]
    out = tmp_path / "compare"
    assert main([*args, "-o", str(out)]) == 0
    result = json.loads((out / "comparison.json").read_bytes())
    assert result["stable"] and result["track_counts"] == {"modified": 1}
    for levels in result["groups"][0]["levels"]:
        assert [r["vertices"] for r in levels[-3:]] == cfg["adaptive_vertices"]
        assert levels[-1]["span_change"] <= 0.01
    assert result["rows"][1]["original_signed_ma"] == pytest.approx(200)
    assert result["rows"][1]["actual_gain_ma"] > 0
    mixed = tmp_path / "mixed"
    assert main([*args, "--refine-mm", "0.1", "-o", str(mixed)]) == 2
    assert json.loads((mixed / "diagnostics.json").read_bytes())["code"] == "MESH_STEP"


def test_public_dual_response():
    result = solve_project(PUBLIC, config("dual"))
    assert result["status"] == "stable"
    assert result["order"] == ["A", "B"]
    level = result["levels"][-1]
    np.testing.assert_allclose(level["matrix"], [[1.04, 0.04], [0.04, 1.04]])
    case = next(item for item in level["cases"] if item["actual_a"] == [0, 5])
    assert case["indicated_a"] == pytest.approx([0.2, 5.2])


def test_public_k01_bar_matches_analytic_reference():
    board = ROOT / "examples/fem/K01-Bar"
    cfg = json.loads((ROOT / "examples/dc/bar.json").read_text("utf8"))
    fvm = solve_project(board, cfg)
    fem = solve_project(board, {**cfg, "engine": "fem"})
    for result in (fvm, fem):
        assert result["status"] in ("verified", "stable")
        assert result["levels"][-1]["r_ohm"] == pytest.approx(0.0005, rel=0.02)


@pytest.mark.parametrize(
    "name,diagnostic", [("open", "OPEN"), ("unfilled", "NO_POURED")]
)
def test_public_fault_cases_remain_rejected(name, diagnostic):
    with pytest.raises(DCError, match=diagnostic):
        solve_project(PUBLIC, config(name))


def test_public_optimize_compare_roundtrip(tmp_path):
    cfg = config("optimize")
    cfg["optimization"].update(radius_mm=2, step_mm=1, refine=1, top=3)
    config_path = tmp_path / "public.json"
    config_path.write_text(json.dumps(cfg), "utf8")
    optimized = tmp_path / "optimized"
    assert (
        main(
            [
                "optimize",
                str(PUBLIC),
                "--config",
                str(config_path),
                "-o",
                str(optimized),
            ]
        )
        == 0
    )

    compared = tmp_path / "compared"
    assert (
        main(
            [
                "compare",
                str(PUBLIC),
                str(PUBLIC),
                "--config",
                str(optimized / "config.json"),
                "--recommendation",
                str(optimized / "recommended.json"),
                "-o",
                str(compared),
            ]
        )
        == 0
    )
    result = json.loads((compared / "comparison.json").read_text("utf8"))
    assert result["stable"] and result["rows"]
