"""从独立矩形解析式验算全部点对，并验证网格与接触不确定时不强荐。"""

from copy import deepcopy
from itertools import product
from types import SimpleNamespace

import numpy as np
import pytest
import shapely as sh
from test_differential import config, coupon

from kelvinscope.dc.model import DCError
from kelvinscope.dc.optimization import optimize_board, rank
from kelvinscope.dc.pickup import Field, options
from kelvinscope.dc.triangles import triangulate
from kelvinscope.geometry import MIL


def setup():
    cfg = config()
    cfg["optimization"] = {
        "layers": [1],
        "step_mm": 0.42,
        "refine": 2,
        "top": 5,
        "merge_mm": 0.01,
    }
    return cfg


def test_interpolation_hole_edges_and_outside():
    metal = sh.box(0, 0, 4, 3).difference(sh.box(1, 1, 3, 2))
    xy, tri, _, grad = triangulate(metal, [], 0.35, 4000, [])
    patch = SimpleNamespace(
        xy=xy,
        tri=tri,
        grad=grad,
        island={"geometry": metal},
        nodes=np.arange(len(xy)),
        ideal=np.zeros(len(tri), dtype=bool),
    )

    def linear(x):
        return np.column_stack([2 * x[:, 0] - 3 * x[:, 1] + 1, x[:, 1] + 2])

    field = Field(patch, linear(xy))
    pts = np.array([[1, 1.4], [0, 0], [3.5, 1.6], [0.5, 2.95], [1.8, 2.000001]])
    np.testing.assert_allclose(field.read(pts), linear(pts), atol=1e-11)
    assert np.isnan(field.read([[2, 1.5], [1.01, 1.999999], [4.01, 2]])).all()
    patch.ideal[:] = True
    assert np.isnan(field.read(pts)).all()
    np.testing.assert_allclose(field.read(pts, original=True), linear(pts), atol=1e-11)


@pytest.mark.parametrize("reverse", [False, True])
def test_bruteforce_asymmetric_gain_and_cross(factory, reverse):
    cfg = setup()
    if reverse:
        for c in cfg["channels"]:
            c["direction"] = -1
            c["polarity"] = -1
            c["sense_plus"], c["sense_minus"] = c["sense_minus"], c["sense_plus"]
    b = coupon(factory)
    data = optimize_board(b, cfg)
    sheet = cfg["rho_ohm_m"] / 35e-6
    for channel in data["channels"]:
        a, z = channel["sides"][::-1] if reverse else channel["sides"]
        name = channel["channel"]

        # 正侧净长 100 mil，回流净长 40 mil；各矩形的电位只与 X 有关。
        def expected(p, n, case, name=name, channel=channel):
            left = (120 * MIL - p["xy_mm"][0]) * case[name]
            right = (n["xy_mm"][0] - 20 * MIL) * sum(case.values())
            return 1000 * sheet * (left + right) / (100 * MIL * channel["ports"]["ohm"])

        values = []
        for p, n in product(a["points"], z["points"]):
            assert (
                20 * MIL < p["xy_mm"][0] < 120 * MIL
                and 20 * MIL < n["xy_mm"][0] < 60 * MIL
            )
            values.append(max(abs(expected(p, n, k)) for k in cfg["cases_a"]))
        assert len(values) == channel["pairs"] > 10
        assert channel["recommended"]
        np.testing.assert_allclose(
            channel["pair_scores_ma"], sorted(values), atol=1e-7, rtol=0
        )
        np.testing.assert_allclose(
            channel["top"][0]["robust_ma"], min(values), atol=1e-7, rtol=0
        )
        assert len(
            {tuple(np.round(q["metrics"][0]["response"], 11)) for q in channel["top"]}
        ) == len(channel["top"])
        for q in channel["top"]:
            p, n = (q["minus"], q["plus"]) if reverse else (q["plus"], q["minus"])
            for k, v in zip(cfg["cases_a"], q["metrics"][0]["cases"], strict=True):
                assert v["error_ma"] == pytest.approx(expected(p, n, k), abs=1e-7)
                assert v["measured_v"] == pytest.approx(v["plus_v"] - v["minus_v"])
                assert (v["relative_error_pct"] is None) == (k[name] == 0)
        for side in (a, z):
            points = [(*p["xy_mm"], p["layer"]) for p in side["points"]]
            assert len(points) == len(set(points))
            assert side["total"] > side["coarse"]
    assert data["summary"]["predicted"]["worst_ma"] == max(
        c["recommended"]["robust_ma"] for c in data["channels"]
    )


def test_rules_and_terminal_diagnostics(factory):
    b = coupon(factory)
    cfg = setup()
    ch = cfg["channels"][0]
    ch["polarity"] = -1
    with pytest.raises(DCError, match="POLARITY"):
        optimize_board(b, cfg)
    ch["polarity"] = 1
    cfg["optimization"]["layers"] = [2]
    r = optimize_board(b, cfg)
    assert all(c["recommended"] is None and not c["top"] for c in r["channels"])
    cfg["steps_mm"] = cfg["steps_mm"][:2]
    with pytest.raises(DCError, match="MESH_REVIEW"):
        optimize_board(b, cfg)


def test_limits_keepout_offset_and_mask(factory):
    b = coupon(factory)
    rule = sh.box(1.85, -2, 2.4, 2)
    b["primitives"].append(
        {
            "type": "REGION",
            "layer": 12,
            "role": "constraint",
            "geometry": rule,
            "raw": {"regionType": "PROHIBIT", "prohibitType": ["TRACK"]},
        }
    )
    cfg = setup()
    cfg["optimization"].update(
        allow=[
            {
                "channel": "X",
                "side": "plus",
                "layer": 1,
                "polygon_mm": [[1, -2], [4, -2], [4, 2], [1, 2]],
            }
        ],
        exclude=[
            {"side": "plus", "polygon_mm": [[2.6, -1], [4, -1], [4, 1], [2.6, 1]]}
        ],
        max_move_mm=3.2,
    )
    data = optimize_board(b, cfg)
    candidates = data["channels"][0]["sides"][0]["points"]
    assert candidates
    for pt in candidates:
        assert pt["net"] == "X" and pt["move_mm"] <= 3.2
        for xy in [pt["xy_mm"], *pt["offsets_mm"]]:
            assert xy[0] >= 1
            assert sh.Point(xy).distance(rule) >= 0.075
            assert sh.Point(xy).distance(sh.box(2.6, -1, 4, 1)) >= 0.075
    cfg["optimization"]["max_move_mm"] = 0.01
    assert all(not c["recommended"] for c in optimize_board(b, cfg)["channels"])


def test_conditions_change_optimum_and_zero(factory):
    b = coupon(factory)
    cfg = setup()
    cfg["cases_a"] = [{"X": 0, "Y": 0}]
    r = optimize_board(b, cfg)
    for c in r["channels"]:
        assert c["recommended"] is None and c["top"][0]["improvement_pct"] is None
        assert c["top"][0]["metrics"][0]["cases"][0]["relative_error_pct"] is None
    cfg["cases_a"] = [{"X": 10, "Y": -10}]
    result = optimize_board(b, cfg)
    neutral = result["channels"][0]
    # 回流抵消时负端等电位，取全部候选中移动最短者。
    assert neutral["recommended"]["minus"]["move_mm"] == min(
        p["move_mm"] for p in neutral["sides"][1]["points"]
    )
    cfg["cases_a"] = [{"X": 10, "Y": 10}]
    changed = optimize_board(b, cfg)
    loaded = changed["channels"][0]
    # 回流叠加时，矩形铜条的 X 向压降严格递增，应取 X 最小者。
    assert loaded["recommended"]["minus"]["xy_mm"][0] == min(
        p["xy_mm"][0] for p in loaded["sides"][1]["points"]
    )
    assert (
        loaded["recommended"]["minus"]["xy_mm"][0]
        < neutral["recommended"]["minus"]["xy_mm"][0]
    )


def test_partial_contact_and_vias(factory):
    b = coupon(factory, via=True)
    cfg = setup()
    cfg["via_plating_um"] = 20
    cfg["optimization"].update(
        layers=[1, 2],
        radius_mm=5,
        width_mm=0.05,
        offset_mm=0.01,
        step_mm=0.12,
        margin_mm=0.01,
        refine=1,
        contacts={"smaller": {"Y": {"shunt_in": [0, 0, 0.4, 2.0]}}},
    )
    c = cfg["channels"][0]
    c["sources"] = [
        dict(c["sources"][0], weight=0.5),
        {"net": "X", "pad": "back", "layer": 2, "weight": 0.5},
    ]
    data = optimize_board(b, cfg)
    assert len(data["groups"]) == 2
    assert len(data["channels"][1]["contact_best"]) == 2
    assert (
        data["channels"][1]["baseline"][1]["gain_error_pct"]
        != data["channels"][1]["baseline"][0]["gain_error_pct"]
    )
    doms = data["channels"][0]["sides"][0]["domains"]
    assert {d["layer"] for d in doms} == {1, 2}
    assert all(not d["area"].intersects(sh.Point(10 * MIL, 0)) for d in doms)


@pytest.mark.parametrize(
    ("contact", "penultimate", "shift"),
    [(0.05, 0.05, 0), (0.4, 0.05, 0), (0.05, 0.6, 0), (0.05, 0.05, 0.4)],
)
def test_margin_independent_of_ranking(contact, penultimate, shift):
    # 两组两档，故意令对照接触、次细网格或偏移后的收益消失。
    v = np.ones((1, 2, 2, 5, 1))
    v[:, 0] += 0.05
    v[:, 1] += contact
    v[:, 0, 0] = 1 + penultimate
    v[:, 0, 1, 1] += shift

    def side(x, arr, original):
        return SimpleNamespace(
            array=arr,
            points=[{"xy_mm": [x, 0], "move_mm": 1, "layer": 1, "escape_mm": None}],
            original=np.full((2, 2, 1), original),
            fields=[0, 1],
        )

    stats = rank(
        side(1, v, 1.2),
        side(3, v * 0, 0.0),
        0,
        1,
        np.array([[1.0], [-1.0], [0.0]]),
        {"width_mm": 0.1, "clearance_mm": 0.1, "min_improvement_ma": 0.0},
    )["stats"]
    assert bool(stats["margin"][0] > 0) == (
        contact < 0.2 and penultimate < 0.2 and not shift
    )


@pytest.mark.parametrize(
    "bad",
    [
        {"top": 0},
        {"layers": [22]},
        {"offset_mm": 0},
        {"step_mm": -1},
        {"unknown": 1},
        {"allow": [{"polygon_mm": [[0, 0], [1, 1], [2, 2]]}]},
        {"fixed": {"A": ["plus"]}},
        {"contacts": {"bad": {"X": {"ohm": 1}}}},
    ],
)
def test_bad_options(bad):
    with pytest.raises(DCError):
        options({"stack": [1, 2]}, deepcopy(config()), bad)


def test_edge_blocks_short_obstacle_at_start():
    from collections import Counter

    from kelvinscope.dc.pickup import DEFAULTS, generate

    # 在离焊盘 0.02 mm 处放一道横向障碍，短线中段与终点均在障碍之外。
    plane = sh.box(-2, -2, 2, 2)
    rule = sh.box(-2, 0.02, 2, 0.04)
    domain = {
        "public": {"edges": []},
        "edges": [
            (sh.LineString([(-1, 0), (1, 0)]), np.array([0, 1]), np.array([1, 0]))
        ],
        "area": sh.Polygon(),
        "safe": plane,
        "routing": plane,
        "escape": plane,
    }
    assert list(generate(domain, DEFAULTS, Counter()))
    domain["routing"] = plane.difference(rule)
    counts = Counter()
    assert not list(generate(domain, DEFAULTS, counts))
    assert counts["局部引出受阻"]


def test_no_recommendation_below_user_threshold(factory):
    cfg = setup()
    cfg["optimization"]["min_improvement_ma"] = 1e4
    for c in optimize_board(coupon(factory), cfg)["channels"]:
        assert c["raw_best"]["improvement_ma"] > 0
        assert not c["recommended"] and "暂时无法可靠区分" in c["reason"]
