import json
from pathlib import Path

import numpy as np

from kelvinscope.api import analyze
from kelvinscope.dc import solve_board
from kelvinscope.dc.instrumentation import Recorder, collect

ROOT = Path(__file__).resolve().parents[2]


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_differential_reuses_one_factorization_per_unchanged_level():
    folder = ROOT / "examples/showcase/dual-shunt-crosstalk/before"
    cfg = read_json(ROOT / "examples/showcase/dual-shunt-crosstalk/solve-config.json")
    board = analyze(folder, pcb=cfg["pcb"])["pcbs"][0]
    recorder = Recorder()
    with collect(recorder):
        result = solve_board(board, cfg)

    counts = recorder.snapshot()["operation_counts"]
    assert result["status"] == "stable"
    assert counts["matrix_rebuilds"] == len(result["levels"])
    assert counts["matrix_factorizations"] == len(result["levels"])
    expected_rhs = sum(len(level["units"]) + len(level["cases"]) for level in result["levels"])
    assert counts["factor_solve_calls"] == expected_rhs + 1
    assert counts["right_hand_sides"] == expected_rhs + len(result["order"])
    assert recorder.seconds["matrix_assembly"] > 0
    assert recorder.seconds["matrix_factorization"] > 0
    assert recorder.seconds["triangular_solve"] > 0
    assert recorder.seconds["error_attribution"] > 0
    assert recorder.seconds["field_serialization"] > 0


def test_grid_or_material_change_rebuilds_differential_matrices():
    folder = ROOT / "examples/showcase/dual-shunt-crosstalk/before"
    cfg = read_json(ROOT / "examples/showcase/dual-shunt-crosstalk/solve-config.json")
    board = analyze(folder, pcb=cfg["pcb"])["pcbs"][0]
    first_recorder = Recorder()
    with collect(first_recorder):
        first = solve_board(board, cfg)
    first_counts = first_recorder.snapshot()["operation_counts"]
    assert first_counts["matrix_rebuilds"] == len(first["levels"])
    assert first_counts["matrix_factorizations"] == len(first["levels"])

    changes = (
        {**cfg, "steps_mm": [0.40, 0.25, 0.16]},
        {**cfg, "rho_ohm_m": cfg["rho_ohm_m"] * 1.25},
    )
    for changed in changes:
        changed_recorder = Recorder()
        with collect(changed_recorder):
            result = solve_board(board, changed)
        counts = changed_recorder.snapshot()["operation_counts"]
        assert counts["matrix_rebuilds"] == len(result["levels"])
        assert counts["matrix_factorizations"] == len(result["levels"])
        assert first["levels"][-1]["matrix"] != result["levels"][-1]["matrix"]


def test_fem_reassembles_matrix_and_reports_combined_spsolve_time():
    folder = ROOT / "examples/fem/KS-Layers"
    cfg = read_json(ROOT / "examples/fem/l4.json")
    board = analyze(folder, pcb=cfg["pcb"])["pcbs"][0]
    recorder = Recorder()
    with collect(recorder):
        result = solve_board(board, cfg)
    counts = recorder.snapshot()["operation_counts"]

    assert result["status"] == "stable"
    assert counts["matrix_rebuilds"] == len(result["levels"])
    assert counts["direct_solve_calls"] == len(result["levels"])
    assert counts["direct_factorization_calls"] == len(result["levels"])
    assert "linear_solve_combined" in recorder.seconds
    assert recorder.seconds["mesh_construction"] > 0
    assert recorder.seconds["triangulation"] > 0
    assert recorder.seconds["field_serialization"] > 0

    changed = {**cfg, "rho_ohm_m": cfg["rho_ohm_m"] * 1.1}
    changed_recorder = Recorder()
    with collect(changed_recorder):
        changed_result = solve_board(board, changed)
    assert changed_recorder.calls["matrix_rebuilds"] == len(changed_result["levels"])
    assert not np.isclose(
        result["levels"][-1]["r_ohm"], changed_result["levels"][-1]["r_ohm"]
    )
