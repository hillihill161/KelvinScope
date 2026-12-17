"""分流器两侧均有铜阻，通过独立的五节点集总网络交叉核验。"""

import copy
import math

import numpy as np
import pytest
from conftest import fill, head, pad, record

from kelvinscope.api import analyze
from kelvinscope.dc import DCError, differential, solve_board
from kelvinscope.geometry import MIL


def port(net, pad, layer=1):
    return {"net": net, "pad": pad, "layer": layer}


def branch(n, r):
    return {
        "name": n,
        "sources": [dict(port(n, n + "s"), weight=1)],
        "sink": port("R", "out"),
        "shunt_in": port(n, n + "p"),
        "shunt_out": port("R", "neg"),
        "ohm": r,
        "direction": 1,
        "polarity": 1,
        "sense_plus": port(n, n + "s"),
        "sense_minus": port("R", "out"),
    }


def config():
    return {
        "engine": "differential",
        "pcb": "P",
        "rho_ohm_m": 1.75e-8,
        "stackup": [
            {"layer": 1, "z_mm": 0, "thickness_um": 35},
            {"layer": 2, "z_mm": 1.5, "thickness_um": 35},
        ],
        "steps_mm": [0.6, 0.32, 0.18],
        "channels": [branch("X", 0.005), branch("Y", 0.008)],
        "cases_a": [
            {"X": x, "Y": y}
            for x, y in [(0, 0), (0, 5), (10, 0), (10, 5), (-10, -5), (5, -5)]
        ],
    }


def coupon(factory, via=False, broken=False):
    rec = [
        head(),
        record("BOARD", "BOARD", {"path": [["R", -100, 600, 800, 800, 0, 0]]}),
    ]
    for n, y in (("X", 0), ("Y", 200), ("R", 400)):
        # 电极宽 20 mil，净跨度分别为 100/100/40 mil，铜宽 100 mil。
        w = 80 if n == "R" else 140
        if not broken or n != "Y":
            rec.append(fill(n, [["R", 0, y + 50, w, 100, 0, 0]], net=n))
        shape = {"padType": "RECT", "width": 20, "height": 100}
        rec.extend(
            [
                pad("neg" if n == "R" else n + "s", 10, y, n=n, defaultPad=shape),
                pad("out" if n == "R" else n + "p", w - 10, y, n=n, defaultPad=shape),
            ]
        )
    if via:
        rec.extend(
            [
                pad("back", 10, 0, n="X", layer=2, defaultPad=shape),
                record(
                    "VIA",
                    "via-x",
                    {
                        "netName": "X",
                        "viaType": "NORMAL",
                        "centerX": 10,
                        "centerY": 0,
                        "holeDiameter": 10,
                        "viaDiameter": 16,
                    },
                ),
            ]
        )
    return analyze(factory(rec))["pcbs"][0]


def independent(extra=0.0):
    # 未知量是两个入口、两个分流正端和公共负端。出口接地。
    g = np.zeros((5, 5))
    sheet = 1.75e-8 / 35e-6
    for a, b, r in [(0, 2, sheet + extra), (1, 3, sheet), (2, 4, 0.005), (3, 4, 0.008)]:
        g[a, a] += 1 / r
        g[b, b] += 1 / r
        g[a, b] -= 1 / r
        g[b, a] -= 1 / r
    g[4, 4] += 1 / (0.4 * sheet)
    return np.linalg.solve(g, np.eye(5, 2))[:2] / np.array([[0.005], [0.008]])


@pytest.mark.parametrize("via", [False, True])
def test_independent(factory, via):
    cfg = config()
    extra = 0.0
    if via:
        cfg["via_plating_um"] = 20
        # 两面的整边电极各给一半电流。若只在底面给流，顶面不是等电位，
        # 还会产生孔口扩展电阻，不能用一维铜条作参考。
        cfg["channels"][0]["sources"] = [
            dict(port("X", "back", 2), weight=0.5),
            dict(port("X", "Xs"), weight=0.5),
        ]
        cfg["channels"][0]["sense_plus"] = port("X", "back", 2)
        extra = (
            cfg["rho_ohm_m"] * 1.5e-3 / (math.pi * 20e-6 * (10 * MIL * 1e-3 + 20e-6))
        )
    data = solve_board(coupon(factory, via), cfg)
    ref = independent(0.5 * extra)
    assert data["status"] == "stable"
    for level in data["levels"]:
        for i, j in ((0, 1), (1, 0)):
            assert (
                abs(level["coupling_ma_per_a"][i][j] / (1000 * ref[i, j]) - 1) <= 0.05
            )
        np.testing.assert_allclose(level["matrix"], ref, rtol=1e-9)
        assert (
            max(
                level[k]
                for k in (
                    "max_kcl_per_a",
                    "imbalance_per_a",
                    "power_relative_error",
                    "max_difference_a",
                )
            )
            < 1e-8
        )
        for case in level["cases"]:
            np.testing.assert_allclose(
                case["indicated_a"], ref @ case["actual_a"], atol=1e-10
            )
            for q in case["readings"]:
                assert (q["relative_error_pct"] is None) == (q["actual_a"] == 0)
                assert q["measured_v"] == pytest.approx(
                    q["ideal_raw_v"] + q["extra_plus_v"] + q["extra_minus_v"]
                )
        cross = level["cases"][1]["readings"][0]
        assert cross["absolute_error_ma"] == pytest.approx(200)
        assert cross["relative_error_pct"] is None
        if via:
            assert level["units"][0]["via"][0]["current_a"] == pytest.approx(-0.5)
            assert level["units"][0]["via"][0]["drop_v"] == pytest.approx(-0.5 * extra)
        assert level["cases"][5]["readings"][0]["extra_minus_v"] == pytest.approx(
            0, abs=1e-11
        )


def test_spreading_resistance(factory):
    cfg = config()
    cfg["via_plating_um"] = 20
    cfg["channels"][0]["sources"][0].update(pad="back", layer=2)
    cfg["channels"][0]["sense_plus"] = port("X", "back", 2)
    wall = cfg["rho_ohm_m"] * 1.5e-3 / (math.pi * 20e-6 * (10 * MIL * 1e-3 + 20e-6))
    levels = solve_board(coupon(factory, True), cfg)["levels"]
    for level in levels:
        assert level["units"][0]["via"][0]["current_a"] == pytest.approx(-1)
        assert level["units"][0]["via"][0]["drop_v"] == pytest.approx(-wall)
        assert level["matrix"][0][0] > independent(wall)[0, 0]
        assert level["matrix"][0][1] == pytest.approx(independent(wall)[0, 1])


def test_scaling_and_position(factory):
    cfg = config()
    b = coupon(factory)
    cfg["sensitivity"] = {
        "twice": {"copper": 2},
        "shunt": {"shunt": 2},
        "resistivity": {"rho": 2},
    }
    sol = solve_board(b, cfg)
    for name, factor in [("twice", 0.5), ("shunt", 0.5), ("resistivity", 2)]:
        np.testing.assert_allclose(
            np.array(sol["sensitivity"][name]["matrix"]) - np.eye(2),
            factor * (independent() - np.eye(2)),
        )
    cfg.pop("sensitivity")
    cfg["channels"][0].update(sense_plus=port("X", "Xp"), sense_minus=port("R", "neg"))
    near = solve_board(b, cfg)["levels"][-1]
    np.testing.assert_allclose(near["matrix"][0], [1, 0], atol=1e-11)
    assert near["cases"][3]["checks"]["input_w"] == pytest.approx(
        sol["levels"][-1]["cases"][3]["checks"]["input_w"]
    )


@pytest.mark.parametrize("via", [False, True])
def test_local_error_matches_independent_segments(factory, via):
    cfg = config()
    wall = 0.0
    if via:
        cfg["via_plating_um"] = 20
        cfg["channels"][0]["sources"] = [
            dict(port("X", "back", 2), weight=0.5),
            dict(port("X", "Xs"), weight=0.5),
        ]
        cfg["channels"][0]["sense_plus"] = port("X", "back", 2)
        wall = cfg["rho_ohm_m"] * 1.5e-3 / (math.pi * 20e-6 * (10 * MIL * 1e-3 + 20e-6))
    data = solve_board(coupon(factory, via), cfg)
    last = data["levels"][-1]
    attr = last["attribution"]
    # The independent series strips have known signed transfer contributions.
    expected = {
        "X": [[100, 0], [0, 0]],
        "Y": [[0, 0], [0, 62.5]],
        "R": [[40, 40], [25, 25]],
    }
    sums = {net: np.zeros((2, 2)) for net in expected}
    for patch in data["field"]:
        for i in range(2):
            for j in range(2):
                values = patch["error_ma_per_a"][i][j]
                if values is not None:
                    assert len(values) == len(patch["triangles"])
                    sums[patch["net"]][i, j] += sum(values)
    for net, reference in expected.items():
        np.testing.assert_allclose(sums[net], reference, atol=1e-8)
    np.testing.assert_allclose(attr["barrel_ma_per_a"], [[0.5 * wall / 0.005 * 1000, 0], [0, 0]], atol=1e-8)
    np.testing.assert_allclose(attr["shunt_ma_per_a"], 0, atol=1e-8)
    np.testing.assert_allclose(attr["total_ma_per_a"], 1000 * (independent(wall * 0.5) - np.eye(2)), atol=1e-8)
    np.testing.assert_allclose(sum(np.array(r["matrix_ma_per_a"]) for r in attr["regions"]), attr["copper_ma_per_a"], atol=1e-8)
    assert attr["closure_ma_per_a"] < 1e-8
    assert attr["end_to_end_closure_ma_per_a"] < 1e-8
    assert attr["closure_ma_per_a"] == max(
        attr["reading_closure_ma_per_a"],
        attr["decomposition_closure_ma_per_a"],
        attr["end_to_end_closure_ma_per_a"],
    )
    assert attr["adjoint_residual"] < 1e-8
    for case in last["cases"]:
        np.testing.assert_allclose(np.array(attr["total_ma_per_a"]) @ case["actual_a"], [r["error_ma"] for r in case["readings"]], atol=1e-8)


def test_local_error_sign_and_ideal_sense(factory):
    cfg = config()
    cfg["channels"][0]["direction"] = -1
    result = solve_board(coupon(factory), cfg)
    attr = result["levels"][-1]["attribution"]
    assert attr["copper_ma_per_a"][0][1] == pytest.approx(-40)
    assert attr["copper_ma_per_a"][1][0] == pytest.approx(-25)
    cfg["channels"][0].update(sense_plus=port("X", "Xp"), sense_minus=port("R", "neg"))
    ideal = solve_board(coupon(factory), cfg)["levels"][-1]["attribution"]
    np.testing.assert_allclose(ideal["total_ma_per_a"][0], 0, atol=1e-8)


def test_local_error_wrong_sum_rejected(factory, monkeypatch):
    original = differential.decompose

    def bad(*args):
        args = list(args)
        matrix = np.array(args[-1])
        matrix[0, 0] += 0.001
        args[-1] = matrix
        return original(*args)

    monkeypatch.setattr(differential, "decompose", bad)
    with pytest.raises(DCError, match="ATTRIBUTION"):
        solve_board(coupon(factory), config())


def test_swapped_inputs_and_reference(factory):
    b = coupon(factory)
    cfg = config()
    x = cfg["channels"][0]
    x["sense_plus"], x["sense_minus"] = x["sense_minus"], x["sense_plus"]
    with pytest.raises(DCError, match="POLARITY"):
        solve_board(b, cfg)
    x["polarity"] = -1
    raw = solve_board(b, cfg)["levels"][-1]
    assert raw["units"][0]["readings"][0]["measured_v"] < 0
    np.testing.assert_allclose(raw["matrix"], independent())
    x["direction"] = -1
    flip = solve_board(b, cfg)["levels"][-1]
    np.testing.assert_allclose(flip["matrix"], independent() * [[1, -1], [-1, 1]])


@pytest.mark.parametrize(
    "key,bad,code",
    [
        ("polarity", True, "CONFIG"),
        ("direction", 0, "CONFIG"),
        ("sources", [], "PORT"),
        ("sources", [dict(port("Y", "Ys"), weight=1)], "OPEN"),
        ("sink", port("R", "missing"), "PORT"),
        ("sense_plus", port("Y", "Ys"), "POLARITY"),
        ("ohm", 0, "PARAMETER"),
        ("shunt_in", dict(port("X", "Xp"), contact_mm=[1, 0, 2, 2]), "PORT"),
        ("sources", [dict(port("X", "Xs"), weight=0.9)], "PORT"),
    ],
)
def test_bad_boundary(factory, key, bad, code):
    cfg = config()
    cfg["channels"][0][key] = bad
    with pytest.raises(DCError, match=code):
        solve_board(coupon(factory), cfg)


def test_open(factory):
    with pytest.raises(DCError, match="OPEN"):
        solve_board(coupon(factory, broken=True), config())


def test_false_solution_rejected(factory, monkeypatch):
    cfg = config()
    original = differential.splu

    class Bad:
        def __init__(self, m):
            self.lu = original(m)

        def solve(self, b):
            return self.lu.solve(b) * 1.001

    monkeypatch.setattr(differential, "splu", Bad)
    with pytest.raises(DCError, match="BYPASS|CONSERVATION"):
        solve_board(coupon(factory), cfg)


def test_uncertain_and_missing_stack(factory):
    b = coupon(factory)
    cfg = config()
    cfg["steps_mm"] = [0.4]
    assert solve_board(b, cfg)["status"] == "review"
    missing = copy.deepcopy(cfg)
    del missing["stackup"]
    with pytest.raises(DCError, match="MISSING"):
        solve_board(b, missing)


def test_via_effective_diameter(factory):
    cfg = config()
    cfg.update(via_plating_um=20, steps_mm=[0.45], via_diameters_mm={"via-x": 0.3})
    b = coupon(factory, via=True)
    cfg["channels"][0]["sources"][0].update(pad="back", layer=2)
    result = solve_board(b, cfg)
    expected = cfg["rho_ohm_m"] * 1.5e-3 / (math.pi * 20e-6 * 0.32e-3)
    assert result["levels"][0]["barrels"][0]["r_ohm"] == pytest.approx(expected)
    assert result["model"]["links"][0]["nominal_diameter_mm"] == pytest.approx(10 * MIL)
    for invalid in ({"missing": 0.25}, {"via-x": 0.5}):
        with pytest.raises(DCError, match="VIA_SHAPE"):
            solve_board(b, dict(cfg, via_diameters_mm=invalid))


def test_external_return_not_in_domain(factory):
    with pytest.raises(DCError, match="PORT"):
        solve_board(coupon(factory), dict(config(), external_return=port("R", "out")))
