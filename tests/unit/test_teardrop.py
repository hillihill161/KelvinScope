"""泪滴路径独立几何、变换及缓存时序回归。"""

import math

import numpy as np
import pytest
from conftest import head, record, shunt
from shapely import LineString, Point

from kelvinscope.api import analyze
from kelvinscope.geometry import MIL, SAG, Pose, cubic_points, teardrop


@pytest.mark.parametrize("op", ["ARC", "CARC"])
@pytest.mark.parametrize("angle", [180, -180])
def test_teardrop_signed_arc_and_automatic_closure(op, angle):
    shape = teardrop({"path": [0, 0, op, angle, 100, 0]})
    assert shape.area == pytest.approx(math.pi * (50 * MIL) ** 2 / 2, rel=0.0001)
    assert shape.covers(Point(50 * MIL, -math.copysign(25 * MIL, angle)))
    assert not shape.covers(Point(50 * MIL, math.copysign(25 * MIL, angle)))


def test_teardrop_line_circle_and_cubic():
    triangle = teardrop({"path": [0, 0, "L", 100, 0, 0, 100]})
    assert triangle.area == pytest.approx(5000 * MIL**2)
    circle = teardrop({"path": ["CIRCLE", 10, 20, 30]})
    assert circle.area == pytest.approx(math.pi * (30 * MIL) ** 2, rel=0.0002)
    curve = teardrop({"path": [0, 0, "C", 0, 100, 100, 100, 100, 0]})
    assert curve.area == pytest.approx(6000 * MIL**2, rel=0.0001)


@pytest.mark.parametrize(
    "controls",
    [
        [(0, 0), (0, 100), (100, -100), (100, 0)],
        [(0, 0), (100, 1), (-100, 1), (0, 0)],
        [(0, 0), (0, 100), (100, 100), (100, 0)],
        [(0, 0), (100, 0), (-100, 0), (1, 0)],
        [(0, 0)] * 4,
    ],
)
def test_cubic_distance_bound_with_independent_dense_sampling(controls):
    values = np.array(controls, dtype=float)
    t = np.linspace(0, 1, 20001)[:, None]
    dense = (1 - t) ** 3 * values[0] + 3 * (1 - t) ** 2 * t * values[1]
    dense += 3 * (1 - t) * t**2 * values[2] + t**3 * values[3]
    polyline = LineString(cubic_points(controls))
    import shapely as sh

    assert sh.distance(sh.points(dense), polyline).max() <= SAG + 1e-11
    assert polyline.hausdorff_distance(LineString(dense)) <= SAG + 1e-7


@pytest.mark.parametrize(
    "seq",
    [[], [[0, 0, "L", 1, 0, 0, 1]], ["R", 0, 0, 100, 100, 0, 0],
     [0, 0, "L", 100, 100, 100, 0, 0, 100],
     [0, 0, "Z", 1, 2], [0, 0, "C", 1, 2],
     [0, 0, "L", float("inf"), 1, 2, 3], ["CIRCLE", 0, 0, -1]],
)
def test_invalid_teardrop_is_located_and_blocks_affected_board(factory, seq):
    board = analyze(factory([head(), record("TEARDROP", "drop", {
        "layerId": 1, "netName": "N", "path": seq,
    })]))["pcbs"][0]
    assert board["blocked"] and not board["islands"]
    code = "BAD_RECORD" if any(isinstance(v, float) and not math.isfinite(v) for v in seq) else "BAD_PRIMITIVE"
    error = next(d for d in board["diagnostics"] if d["code"] == code)
    assert error["source"]["line"] == 2


@pytest.mark.parametrize("angle", [0, 37, 90, -143])
@pytest.mark.parametrize("side", [1, 2])
def test_teardrop_component_transform_and_provenance(factory, angle, side):
    seq = [0, 0, "L", 20, 0, 0, 10]
    rows = shunt(angle, side)
    rows.insert(4, record("TEARDROP", "drop", {
        "layerId": 1, "netName": "", "path": seq,
    }))
    board = analyze(factory(rows))["pcbs"][0]
    drop = next(p for p in board["primitives"] if p["type"] == "TEARDROP")
    expected = Pose(150 * MIL, 120 * MIL, angle, side == 2).apply(teardrop({"path": seq}))
    assert drop["geometry"].symmetric_difference(expected).area < 1e-9
    assert drop["layer"] == side and drop["source"]["line"] == 5


@pytest.mark.parametrize("deleted", [False, True])
def test_teardrop_changes_invalidate_older_pour(factory, deleted):
    rows = [head(), record("POUR", "p", {
        "layerId": 1, "netName": "N", "pourType": {"pourType": "SOLID", "fineness": 4},
        "path": [["R", 0, 100, 100, 100, 0, 0]],
    }), record("POURED", ["POURED", "p"], {"pourFill": [{
        "fill": True, "path": [[2, 2, "L", 98, 2, 98, 98, 2, 98, 2, 2]], "strokeWidth": 0,
    }]}, 5)]
    assert analyze(factory(rows))["pcbs"][0]["pour_checks"][0]["accepted"]
    rows.append(record("TEARDROP", "drop", None if deleted else {
        "layerId": 1, "netName": "N", "path": [20, 20, "L", 30, 20, 20, 30],
    }, 8))
    board = analyze(factory(rows))["pcbs"][0]
    assert board["blocked"] and not board["pour_checks"][0]["accepted"]
    assert any(d["code"] == "BAD_POURED" for d in board["diagnostics"])
