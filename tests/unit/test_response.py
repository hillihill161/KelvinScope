"""独立构造带中间入口的铜条，两个自由段可手算。"""

import numpy as np
import pytest
from conftest import fill, head, pad, record

from kelvinscope.api import analyze
from kelvinscope.dc import DCError, response, solve_board
from kelvinscope.dc.instrumentation import Recorder, collect


def strip(factory, width=100, extra=()):
    shape = {"padType": "RECT", "width": 20, "height": width}
    records = [
        head(),
        record("BOARD", "BOARD", {"path": [["R", -100, 300, 800, 600, 0, 0]]}),
        fill("metal", [["R", 0, width / 2, 360, width, 0, 0]]),
        pad("left", 10, 0, defaultPad=shape),
        pad("mid", 130, 0, defaultPad=shape),
        pad("end", 350, 0, defaultPad=shape),
        pad("one", 10, 190, n="north"),
        pad("two", 130, 190, n="south"),
        pad("three", 220, 190, n="other"),
        *extra,
    ]
    return analyze(factory(records))["pcbs"][0]


def channel(name, net, source, ohm):
    return {
        "name": name,
        "direction": 1,
        "ohm": ohm,
        "positive": {"net": net, "pad": name},
        "source": {"pad": source},
        "sense_minus": {"pad": "end"},
    }


def settings():
    return {
        "pcb": "P",
        "net": "N",
        "layer": 1,
        "sink": {"pad": "end"},
        "rho_ohm_m": 2e-8,
        "thickness_um": 40,
        "steps_mm": [0.6, 0.33, 0.18],
        "channels": [
            channel("one", "north", "left", 0.002),
            channel("two", "south", "mid", 0.004),
        ],
        "cases_a": [{"two": -3.0, "one": 2.0}],
    }


@pytest.mark.parametrize("width", [50, 100, 135])
def test_two_different_copper_entries(factory, width):
    data = solve_board(strip(factory, width), settings())
    assert data["status"] == "stable"
    assert data["order"] == ["one", "two"]
    assert len(data["model"]["terminals"]) == 3
    m = np.eye(2) + np.array([[0.75, 0.50], [0.25, 0.25]]) * 100 / width
    for level in data["levels"]:
        np.testing.assert_allclose(level["matrix"], m, rtol=1e-10)
        case = level["cases"][0]
        np.testing.assert_allclose(case["indicated_a"], m @ [2, -3], atol=1e-11)
        assert case["checks"]["sink_a"] == pytest.approx(1)
        assert case["checks"]["copper_power_w"] == pytest.approx(0.003 * 100 / width)
        assert case["checks"]["network_power_w"] == pytest.approx(
            0.044 + 0.003 * 100 / width
        )
    # 两段净电流分别为 +2 A 和 -1 A，用真实几何的截面核对场值。
    f = data["field"]
    x = np.asarray(f["x_edges_mm"])
    dy = np.diff(f["y_edges_mm"])
    for mm, expected in [(1.5, 2), (6.0, -1)]:
        col = np.searchsorted(x, mm) - 1
        amps = sum(
            jx * dy[j] * 0.04
            for (i, j, _), (_, jx, _) in zip(f["cells"], f["cases"][0])
            if i == col
        )
        assert amps == pytest.approx(expected)


def test_more_channels_reuse_same_electrode(factory):
    cfg = settings()
    cfg["channels"].append(channel("three", "other", "mid", 0.008))
    cfg["cases_a"][0]["three"] = 1.0
    data = solve_board(strip(factory), cfg)
    assert len(data["model"]["terminals"]) == 3
    level = data["levels"][-1]
    np.testing.assert_allclose(
        level["matrix"], [[1.75, 0.5, 0.5], [0.25, 1.25, 0.25], [0.125, 0.125, 1.125]]
    )
    case = level["cases"][0]
    assert case["checks"]["sink_a"] == pytest.approx(0, abs=1e-12)
    assert case["checks"]["copper_power_w"] == pytest.approx(0.002)
    assert case["indicated_a"] == pytest.approx([2.5, -3, 1])


def test_network_response_reuses_factorization_for_all_right_hand_sides(factory):
    recorder = Recorder()
    with collect(recorder):
        result = solve_board(strip(factory), settings())

    counts = recorder.snapshot()["operation_counts"]
    expected = sum(len(level["units"]) + len(level["cases"]) for level in result["levels"])
    assert result["status"] == "stable"
    assert counts["matrix_rebuilds"] == len(result["levels"])
    assert counts["matrix_factorizations"] == len(result["levels"])
    assert counts["factor_solve_calls"] == expected
    assert counts["right_hand_sides"] == expected


def test_near_sense_and_unconverged_mesh(factory):
    cfg = settings()
    cfg["channels"][0]["sense_minus"] = {"pad": "left"}
    cfg["steps_mm"] = [0.3]
    run = solve_board(strip(factory), cfg)
    assert run["status"] == "review"
    assert run["levels"][0]["matrix"][0] == pytest.approx([1, 0], abs=1e-12)


def test_separate_positive_sense_requires_physical_contact(factory):
    cfg = settings()
    cfg["channels"][0]["sense_plus"] = {"pad": "tap"}
    extra = [pad("tap", 80, 190, n="north")]
    with pytest.raises(DCError, match="OPEN"):
        solve_board(strip(factory, extra=extra), cfg)
    extra.append(fill("link", [["R", 10, 195, 70, 10, 0, 0]], net="north"))
    data = solve_board(strip(factory, extra=extra), cfg)
    assert data["model"]["channels"][0]["sense_plus"]["num"] == "tap"
    assert data["levels"][-1]["matrix"][0] == pytest.approx([1.75, 0.5])


def test_repeated_and_changing_mesh_not_stable(factory):
    cfg = settings()
    cfg["steps_mm"] = [50, 40, 30]
    data = solve_board(strip(factory), cfg)
    assert data["status"] == "review" and not data["checks"]["refined"]
    level = data["levels"][-1]
    changed = np.array(level["matrix"])
    changed[0, 1] *= 1.02
    assert response.change(
        level, changed, np.array(level["transfer_ohm"])
    ) == pytest.approx(0.02)


def test_edge_sink(factory):
    cfg = settings()
    cfg["sink"] = {"edge_mm": [[9.144, -1.27], [9.144, 1.27]]}
    data = solve_board(strip(factory), cfg)
    assert data["status"] == "stable"
    assert data["levels"][-1]["transfer_ohm"][0] == pytest.approx([0.0016, 0.0011])


@pytest.mark.parametrize(
    "field,value,code",
    [
        ("positive", {"net": "N", "pad": "left"}, "SHUNT"),
        ("positive", {"net": "south", "pad": "two"}, "SHUNT"),
        ("source", {"pad": "end"}, "SHORT"),
        ("source", {"pad": "missing"}, "PORT"),
        ("sense_minus", {"pad": "one"}, "PORT"),
        ("sense_plus", {"pad": "two"}, "PORT"),
        ("name", "two", "CONFIG"),
        ("name", "", "CONFIG"),
        ("direction", True, "CONFIG"),
        ("direction", 0, "CONFIG"),
        ("ohm", -1, "PARAMETER"),
        ("ohm", float("inf"), "PARAMETER"),
        ("unknown", 2, "CONFIG"),
    ],
)
def test_bad_channel(factory, field, value, code):
    cfg = settings()
    cfg["channels"][0][field] = value
    with pytest.raises(DCError, match=code):
        solve_board(strip(factory), cfg)


@pytest.mark.parametrize(
    "update,code",
    [
        ({"cases_a": []}, "CONFIG"),
        ({"cases_a": [{"one": 1}]}, "CONFIG"),
        ({"cases_a": [{"one": False, "two": 0}]}, "PARAMETER"),
        ({"cases_a": [{"one": float("nan"), "two": 0}]}, "PARAMETER"),
        ({"channels": []}, "CONFIG"),
        ({"current_a": 1}, "CONFIG"),
        ({"engine": "fem"}, "CONFIG"),
        ({"stackup": []}, "CONFIG"),
        ({"sink": {"pad": "one"}}, "PORT"),
    ],
)
def test_invalid_config(factory, update, code):
    with pytest.raises(DCError, match=code):
        solve_board(strip(factory), {**settings(), **update})


def test_missing_shunt(factory):
    cfg = settings()
    del cfg["channels"][0]["ohm"]
    with pytest.raises(DCError, match="MISSING.*ohm"):
        solve_board(strip(factory), cfg)


def test_direct_check_is_independent(factory, monkeypatch):
    original = response.sample

    def corrupt(sol, channels, grid, current):
        result = original(sol, channels, grid, current)
        if np.count_nonzero(current) > 1:
            result[0]["indicated_a"] += 0.01
        return result

    monkeypatch.setattr(response, "sample", corrupt)
    with pytest.raises(DCError, match="SUPERPOSITION"):
        solve_board(strip(factory), settings())


def test_perturbed_factorization_rejected(factory, monkeypatch):
    from kelvinscope.dc import network

    factor = network.splu

    class Corrupt:
        def __init__(self, matrix):
            self.original = factor(matrix)

        def solve(self, rhs):
            return self.original.solve(rhs) * 1.01

    monkeypatch.setattr(network, "splu", Corrupt)
    with pytest.raises(DCError, match="CONSERVATION"):
        solve_board(strip(factory), settings())
