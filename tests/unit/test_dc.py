"""独立构造的工程记录，单位 mil。验证离散化与拒算语义。"""

import numpy as np
import pytest
from conftest import fill, head, pad, record

from kelvinscope.api import analyze
from kelvinscope.dc import DCError, network, solve_board
from kelvinscope.dc.model import options
from kelvinscope.geometry import MIL


def config(**updates):
    return {
        "pcb": "P",
        "net": "N",
        "layer": 1,
        "source": {"pad": "s"},
        "sink": {"pad": "g"},
        "current_a": 2,
        "rho_ohm_m": 2e-8,
        "thickness_um": 40,
        "steps_mm": [0.49, 0.223, 0.118],
        **updates,
    }


def records(length=130, width=31):
    shape = {"padType": "RECT", "width": 20, "height": width}
    return [
        head(),
        record("BOARD", "BOARD", {"path": [["R", -100, 300, 900, 600, 0, 0]]}),
        pad("s", -10, 0, defaultPad=shape),
        pad("g", length + 10, 0, defaultPad=shape),
        fill("c", [["R", 0, width / 2, length, width, 0, 0]]),
    ]


def board(factory, rows=None):
    return analyze(factory(rows or records()))["pcbs"][0]


@pytest.mark.parametrize("length,width", [(130, 31), (243, 33), (130, 50)])
def test_off_pitch_bar(factory, length, width):
    r = solve_board(board(factory, records(length, width)), config())
    assert r["status"] == "verified"
    assert r["model"]["resistive_mm2"] == pytest.approx(length * width * MIL**2)
    resistance = (length / width) * 0.0005
    for level in r["levels"]:
        assert level["r_ohm"] == pytest.approx(resistance, rel=1e-9)
        assert level["source_a"] == pytest.approx(2)
        assert level["sink_a"] == pytest.approx(-2)
        assert level["network_power_w"] == pytest.approx(4 * resistance)
        assert level["max_j_a_mm2"] == pytest.approx(2 / (0.04 * width * MIL), rel=1e-9)


def test_one_cell_half_distances(factory):
    r = solve_board(board(factory), config(steps_mm=[10]))
    assert r["status"] == "review"
    assert r["levels"][0]["cells"] == 1
    assert r["levels"][0]["r_ohm"] == pytest.approx(0.0005 * 130 / 31)
    assert r["checks"]["rectangle_passed"] is False


def test_material_and_polarity(factory):
    b = board(factory)
    forward = solve_board(b, config())
    reverse = solve_board(b, config(current_a=-3, thickness_um=20, rho_ohm_m=3e-8))
    a = forward["levels"][-1]
    z = reverse["levels"][-1]
    assert z["r_ohm"] == pytest.approx(3 * a["r_ohm"])
    assert z["drop_v"] == pytest.approx(-4.5 * a["drop_v"])
    assert z["copper_power_w"] == pytest.approx(6.75 * a["copper_power_w"])
    assert np.max(np.asarray(reverse["fields"][-1]["flux_x_a"])) <= 1e-10
    swapped = solve_board(b, config(source={"pad": "g"}, sink={"pad": "s"}))
    assert swapped["levels"][-1]["r_ohm"] == pytest.approx(a["r_ohm"])
    assert np.asarray(swapped["fields"][-1]["flux_x_a"]) == pytest.approx(
        -np.asarray(forward["fields"][-1]["flux_x_a"]), abs=1e-10
    )


def test_vertical_edge_driver(factory):
    rows = records()[:2] + [fill("vertical", [["R", 0, 200, 100, 200, 0, 0]])]
    r = solve_board(
        board(factory, rows),
        config(
            source={"edge_mm": [[0, 0], [2.54, 0]]},
            sink={"edge_mm": [[2.54, 5.08], [0, 5.08]]},
        ),
    )
    assert r["analytical"]["axis"] == "y"
    assert r["levels"][-1]["r_ohm"] == pytest.approx(0.001)
    assert all(y > 0 and abs(x) < 1e-8 for *_, x, y in r["fields"][-1]["cells"])


def test_partial_edge_spreading(factory):
    b = board(factory, records()[:2] + [fill("sq", [["R", 0, 100, 100, 100, 0, 0]])])
    r = solve_board(
        b,
        config(
            source={"edge_mm": [[0, 0.508], [0, 1.016]]},
            sink={"edge_mm": [[2.54, 0], [2.54, 2.54]]},
        ),
    )
    assert r["analytical"] is None
    assert r["levels"][-1]["r_ohm"] > 0.0005
    assert abs(np.asarray(r["fields"][-1]["flux_y_a"])).max() > 0.01


def test_thin_neck_and_cut(factory):
    rows = records(180, 60)[:-1] + [
        fill("left", [["R", 0, 30, 70, 60, 0, 0]]),
        fill("right", [["R", 110, 30, 70, 60, 0, 0]]),
        fill("neck", [["R", 70, 1, 40, 2, 0, 0]]),
    ]
    narrow = solve_board(board(factory, rows), config())
    assert narrow["analytical"] is None
    for level, f in zip(narrow["levels"], narrow["fields"]):
        assert level["r_ohm"] > 0.0005 * 40 / 2
        col = np.argmin(abs(np.asarray(f["x_edges_mm"]) - 90 * MIL))
        assert sum(row[col] for row in f["flux_x_a"]) == pytest.approx(2)
    cut = board(factory, rows + [fill("slot", [["R", 85, 4, 1, 8, 0, 0]], layer=12)])
    with pytest.raises(DCError, match="OPEN"):
        solve_board(cut, config())


@pytest.mark.parametrize(
    "changes,code",
    [
        ({"steps_mm": [1, 1]}, "MESH_STEP"),
        ({"steps_mm": []}, "MESH_STEP"),
        ({"steps_mm": [0]}, "PARAMETER"),
        ({"steps_mm": [1e-12]}, "MESH_LIMIT"),
        ({"layer": True}, "CONFIG"),
        ({"layer": 2}, "NET"),
        ({"net": "invalid"}, "NET"),
        ({"current_a": float("nan")}, "PARAMETER"),
        ({"current_a": False}, "PARAMETER"),
        ({"rho_ohm_m": 0}, "PARAMETER"),
        ({"thickness_um": -1}, "PARAMETER"),
        ({"source": {"pad": "g"}}, "SHORT"),
        ({"source": {"pad": "x"}}, "PORT"),
        ({"source": {"xy_mm": [0, 0]}}, "PORT"),
        ({"source": {"edge_mm": [[0, 0], [0, 0.1]]}}, "EDGE"),
        ({"sink": {"edge_mm": [[0, 0], [1, 1]]}}, "EDGE"),
        ({"source": {"edge_mm": [[0, 0], [0, 0]]}}, "EDGE"),
        ({"series_shunt": {}}, "SHUNT"),
        ({"power_w": 5}, "CONFIG"),
        ({"pcb": "absent"}, "PCB"),
    ],
)
def test_invalid(factory, changes, code):
    with pytest.raises(DCError, match=code):
        solve_board(board(factory), config(**changes))


def test_unknown_terminal_and_missing_material(factory):
    with pytest.raises(DCError, match="thickness_um"):
        options({"net": "N"})
    with pytest.raises(DCError, match="OPEN"):
        solve_board(board(factory, records() + [pad("a", 0, 100, layer=2)]), config())
    with pytest.raises(DCError, match="MULTILAYER"):
        solve_board(
            board(
                factory,
                records() + [fill("other", [["R", 0, 100, 10, 15, 0, 0]], layer=2)],
            ),
            config(),
        )
    with pytest.raises(DCError, match="NON_ORTHOGONAL"):
        solve_board(
            board(
                factory, records() + [fill("bevel", [[0, 0, "L", 0, 40, 30, 0, 0, 0]])]
            ),
            config(),
        )
    with pytest.raises(DCError, match="OUTLINE"):
        solve_board(board(factory, [head(), *records()[2:]]), config())


def test_solver_corruption_stops_quantitative_result(factory, monkeypatch):
    b = board(factory)
    original = network.spsolve
    monkeypatch.setattr(network, "spsolve", lambda m, r: original(m, r) * 1.01)
    with pytest.raises(DCError, match="CONSERVATION"):
        solve_board(b, config())
    monkeypatch.setattr(network, "spsolve", lambda m, r: np.full_like(r, np.nan))
    with pytest.raises(DCError, match="NUMERIC"):
        solve_board(b, config())
