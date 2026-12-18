import math
from itertools import pairwise

import pytest
from conftest import fill, head, line, pad, record, shunt
from shapely import Point

from kelvinscope.api import analyze
from kelvinscope.connectivity import single_layer
from kelvinscope.geometry import MIL, arc, area, pad_shape, path, solid_fill


def board(f):
    return analyze(f)["pcbs"][0]


@pytest.mark.parametrize("angle", [0, 30, 45, 90, 173, 180, 270, -90])
@pytest.mark.parametrize("side", [1, 2])
def test_transform(factory, angle, side):
    r = shunt(angle, side)
    r.insert(
        1, record("CANVAS", "CANVAS", {"originX": 123, "originY": 22, "unit": "mm"})
    )
    r.append(record("CANVAS", "CANVAS", {"originX": 420, "originY": 32, "unit": "mm"}))
    b = board(factory(r))
    p = b["pads"][0]
    x, y = -40, 10 if side == 1 else -10
    a = math.radians(angle)
    assert not b["blocked"]
    assert p["center_mm"] == pytest.approx(
        [
            (150 + x * math.cos(a) - y * math.sin(a)) * MIL,
            (120 + x * math.sin(a) + y * math.cos(a)) * MIL,
        ]
    )
    assert p["angle"] == (angle + (30 if side == 1 else -30)) % 360
    assert p["layers"] == [side] and p["net"] == "BUS"
    assert b["components"][0]["lcsc"] == "C42"


@pytest.mark.parametrize(
    "shape,expected",
    [
        ({"padType": "ELLIPSE", "width": 10, "height": 20}, 50 * math.pi),
        ({"padType": "OVAL", "width": 10, "height": 20}, 100 + 25 * math.pi),
        ({"padType": "RECT", "width": 10, "height": 20, "radius": 1}, 196 + math.pi),
        ({"padType": "POLYGON", "path": [0, 0, "L", 10, 0, 0, 10]}, 50),
    ],
)
def test_shapes(shape, expected):
    assert pad_shape(shape).area / MIL**2 == pytest.approx(expected, rel=0.0002)


def test_origin_and_curves():
    assert area(path(["R", 0, 0, 100, 50, 90, 0])).bounds == pytest.approx(
        [0, 0, 50 * MIL, 100 * MIL]
    )
    assert solid_fill({"path": [["CIRCLE", 0, 0, 10]], "width": 2}).bounds[
        2
    ] == pytest.approx(11 * MIL)
    assert min(y for x, y in arc((0, 0), (2, 0), 180)) == pytest.approx(-1, abs=0.00005)
    assert max(y for x, y in arc((0, 0), (2, 0), -180)) == pytest.approx(1, abs=0.00005)
    with pytest.raises(ValueError):
        arc((0, 0), (1, 2), 360)
    assert path([0, 0, "C", 0, 100, 100, 100, 100, 0], bezier=True).bounds[
        3
    ] == pytest.approx(75 * MIL)


def test_notch_and_cut(factory):
    f = factory(
        [
            head(),
            record(
                "BOARD",
                "BOARD",
                {"path": [[0, 0, "L", 100, 0, 100, 60, 60, 60, 60, 100, 0, 100, 0, 0]]},
            ),
            fill("a", [["R", -10, 120, 120, 130, 0, 0]]),
            fill("hole", [["R", 10, 30, 10, 10, 0, 0]], 12),
            record(
                "REGION",
                "r",
                {
                    "layerId": 1,
                    "width": 1,
                    "regionType": "PROHIBIT",
                    "prohibitType": ["TRACK"],
                    "path": [["CIRCLE", 30, 50, 8]],
                },
            ),
        ]
    )
    b = board(f)
    assert not b["blocked"]
    assert b["outline"].area == pytest.approx(8400 * MIL**2)
    assert len(b["islands"]) == 1 and b["islands"][0]["area_mm2"] == pytest.approx(
        8300 * MIL**2
    )
    assert b["islands"][0]["holes"] == 1 and b["primitives"][-1]["role"] == "constraint"
    assert b["islands"][0]["geometry"].covers(Point(30 * MIL, 50 * MIL))


def test_segmented_outline_and_arc(factory):
    pts = [(0, 0), (200, 0), (200, 200), (0, 200), (0, 0)]
    r = [
        head(),
        *[
            line(str(i), layer=11, start=a, end=b)
            for i, (a, b) in enumerate(pairwise(pts))
        ],
    ]
    r.append(
        record(
            "ARC",
            "arc",
            {
                "netName": "X",
                "layerId": 1,
                "width": 10,
                "angle": -180,
                "startX": 50,
                "startY": 50,
                "endX": 150,
                "endY": 50,
                "arcType": "DOT",
            },
        )
    )
    b = board(factory(r))
    assert b["size_mm"] == [5.08, 5.08]
    assert b["islands"][0]["area_mm2"] / MIL**2 == pytest.approx(
        525 * math.pi, rel=0.001
    )
    assert b["islands"][0]["geometry"].bounds[3] / MIL == pytest.approx(105, abs=0.003)


def test_layer_separation_and_via(factory):
    rows = [
        head(),
        record(
            "LAYER", ["LAYER", 15], {"layerId": 15, "layerType": "SIGNAL", "use": True}
        ),
        pad("a", layer=1),
        pad("b", layer=2),
        line(layer=15),
    ]
    b = board(factory(rows))
    assert len(b["nets"][0]["regions"]) == 3 and b["blocked"]
    v = {
        "centerX": 0,
        "centerY": 0,
        "netName": "N",
        "viaDiameter": 14,
        "holeDiameter": 6,
        "viaType": "NORMAL",
    }
    b = board(factory(rows + [record("VIA", "v", v)]))
    assert not b["blocked"] and b["stack"] == [1, 15, 2]
    assert len(b["links"]) == 1 and len(b["nets"][0]["regions"]) == 1
    assert all(not x["geometry"].contains(Point(0, 0)) for x in b["islands"])
    with pytest.raises(ValueError, match="多层"):
        single_layer(b, "N", 1, ["a", "b"])
    assert board(factory(rows + [record("VIA", "v", dict(v, viaType="BLIND"))]))[
        "blocked"
    ]


def test_cross_net_and_point_only(factory):
    b = board(factory([head(), pad("a"), pad("b", 20, 20)]))
    assert b["blocked"] and len(b["islands"]) == 2
    assert b["pads"][0]["contacts"] == []
    b = board(factory([head(), pad("a"), pad("b", 0, 0, "B")]))
    assert "NET_CONTACT" in {x["code"] for x in b["diagnostics"]}


@pytest.mark.parametrize("factor", [1, 10])
def test_pour_calibrates_and_cuts_hole(factory, factor):
    base = [
        head(),
        record(
            "POUR",
            "p",
            {
                "layerId": 1,
                "netName": "A",
                "pourType": {"pourType": "SOLID", "fineness": 4},
                "path": [["R", 0, 100, 100, 100, 0, 0]],
            },
        ),
    ]

    def ring(a, b):
        return [
            a / factor,
            a / factor,
            "L",
            b / factor,
            a / factor,
            b / factor,
            b / factor,
            a / factor,
            b / factor,
            a / factor,
            a / factor,
        ]

    body = {
        "pourFill": [
            {"fill": True, "path": [ring(2, 98), ring(30, 70)], "strokeWidth": 0}
        ]
    }
    b = board(factory(base + [record("POURED", ["POURED", "p"], body, 2)]))
    assert (
        not b["blocked"] and b["primitives"][1]["calibration"]["mil_per_unit"] == factor
    )
    assert not b["islands"][0]["geometry"].covers(Point(50 * MIL, 50 * MIL))
    for cache, ticket in [
        (body, 0),
        (dict(body, isValid=False), 2),
        ({"pourFill": []}, 2),
        ({"pourFill": [{"fill": True, "path": [ring(4, 50)]}]}, 2),
    ]:
        b = board(factory(base + [record("POURED", ["POURED", "p"], cache, ticket)]))
        assert b["blocked"] and len(b["islands"]) == 0


@pytest.mark.parametrize(
    "r",
    [
        fill("f", [[0, 0, "Z", 1, 3]]),
        fill("f", [[0, 0, "L", 20, 20, 20, 0, 0, 20, 0, 0]]),
        record("FILL", "f", {"layerId": 1, "netName": "A", "fillStyle": "GRID"}),
        record("POURED", ["POURED", "x"], {"pourFill": []}),
    ],
)
def test_invalid_geometry_not_used(factory, r):
    b = board(factory([head(), r]))
    assert not b["islands"] and any(d["level"] != "info" for d in b["diagnostics"])


@pytest.mark.parametrize("angle", [0, 90, 180, 270])
@pytest.mark.parametrize("side", [1, 2])
def test_polygon_pad_uses_footprint_coordinates_and_preserves_hole(factory, angle, side):
    # POLYGON 焊盘 path 坐标已在封装坐标系内（围绕 centerX=100, centerY=50），
    # 不得叠加 local.apply 造成二次平移；金属化钻孔仍按 centerX/centerY 定位并被焊盘完整包含。
    poly_path = [80, 30, "L", 120, 30, 120, 70, 80, 70, 80, 30]
    rows = [
        head("FOOTPRINT", "fp"),
        record(
            "PAD",
            "p1",
            {
                "num": "1",
                "netName": "",
                "layerId": 12,
                "centerX": 100,
                "centerY": 50,
                "padAngle": 90,
                "padOffsetX": 0,
                "padOffsetY": 0,
                "relativeAngle": 0,
                "plated": True,
                "hole": {"holeType": "ROUND", "width": 16, "height": 16},
                "defaultPad": {"padType": "POLYGON", "path": poly_path},
                "specialPad": [],
            },
        ),
        record(
            "PAD",
            "p2",
            {
                "num": "2",
                "netName": "",
                "layerId": 1,
                "centerX": -60,
                "centerY": 50,
                "padAngle": 0,
                "padOffsetX": 0,
                "padOffsetY": 0,
                "relativeAngle": 0,
                "plated": False,
                "hole": {"holeType": "ROUND", "width": 0, "height": 0},
                "defaultPad": {"padType": "RECT", "width": 20, "height": 30, "radius": 0},
                "specialPad": [],
            },
        ),
        head(),
        record("COMPONENT", "c1", {"layerId": side, "x": 300, "y": 200, "angle": angle}),
        record("ATTR", "a1", {"parentId": "c1", "key": "Designator", "value": "J1"}),
        record("ATTR", "a2", {"parentId": "c1", "key": "Footprint", "value": "fp"}),
        record("PAD_NET", ["PAD_NET", "c1", "1", "p1"], {"padNet": "VBUS"}),
        record("PAD_NET", ["PAD_NET", "c1", "2", "p2"], {"padNet": "CC1"}),
    ]
    b = board(factory(rows))
    assert not b["blocked"]
    p1 = next(p for p in b["pads"] if p["num"] == "1")
    p2 = next(p for p in b["pads"] if p["num"] == "2")
    a = math.radians(angle)
    lx1, ly1 = 100, (50 if side == 1 else -50)
    expected1 = [
        (300 + lx1 * math.cos(a) - ly1 * math.sin(a)) * MIL,
        (200 + lx1 * math.sin(a) + ly1 * math.cos(a)) * MIL,
    ]
    lx2, ly2 = -60, (50 if side == 1 else -50)
    expected2 = [
        (300 + lx2 * math.cos(a) - ly2 * math.sin(a)) * MIL,
        (200 + lx2 * math.sin(a) + ly2 * math.cos(a)) * MIL,
    ]
    assert p1["center_mm"] == pytest.approx(expected1)
    assert p2["center_mm"] == pytest.approx(expected2)
    vbus_islands = [isl for isl in b["islands"] if isl["net"] == "VBUS"]
    cc1_islands = [isl for isl in b["islands"] if isl["net"] == "CC1"]
    assert len(vbus_islands) == 2 and len(cc1_islands) == 1
    for isl in vbus_islands:
        assert [isl["geometry"].centroid.x, isl["geometry"].centroid.y] == pytest.approx(
            expected1, abs=1e-5
        )
    assert [
        cc1_islands[0]["geometry"].centroid.x,
        cc1_islands[0]["geometry"].centroid.y,
    ] == pytest.approx(expected2, abs=1e-5)
    assert len(b["links"]) == 1 and sorted(b["links"][0]["layers"]) == [1, 2]
