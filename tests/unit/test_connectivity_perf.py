"""阶段 C 无损几何等价性、内存释放与按层索引回归测试。"""

import shapely as sh
from conftest import head, pad, record

from kelvinscope.api import analyze
from kelvinscope.connectivity import (
    PHASES,
    _open_gap_pair,
    clustered_union,
    connect,
    surfaces,
)
from kelvinscope.geometry import GRID


def _linear_open_gap_pair(islands, left_ids, right_ids):
    right_tree = sh.STRtree([islands[j]["geometry"] for j in right_ids])
    choices = []
    for i in left_ids:
        a = islands[i]
        same = [j for j in right_ids if islands[j]["layer"] == a["layer"]]
        j = (
            min(same, key=lambda j: a["geometry"].distance(islands[j]["geometry"]))
            if same
            else right_ids[right_tree.nearest(a["geometry"])]
        )
        choices.append((a, islands[j]))
    return min(
        choices,
        key=lambda pair: (
            pair[0]["layer"] != pair[1]["layer"],
            pair[0]["geometry"].distance(pair[1]["geometry"]),
        ),
    )


def test_clustered_union_exact_equivalence_patterns():
    # 孤立图元、链式重叠、精确紧贴、GRID 容差边界、带孔多边形与孔内嵌套岛。
    outer_ring = sh.box(50, 50, 60, 60).difference(sh.box(52, 52, 58, 58))
    nested_island = sh.box(54, 54, 56, 56)
    geoms = [
        # 孤立圆与矩形
        sh.Point(0, 0).buffer(0.4, quad_segs=24),
        sh.box(10, 10, 12, 11),
        # 链式重叠 A-B-C-D
        sh.box(20, 0, 22, 1),
        sh.box(21.5, 0.2, 24, 1.2),
        sh.box(23.8, 0.5, 26, 1.5),
        sh.box(25.9, 0.1, 28, 1.1),
        # 精确边紧贴
        sh.box(30, 0, 31, 1),
        sh.box(31, 0, 32, 1),
        # GRID 边界：0.4*GRID 应合并，0.6*GRID / 1.5*GRID / 3*GRID 应保持独立
        sh.box(35, 0, 36, 1),
        sh.box(36 + 0.4 * GRID, 0, 37, 1),
        sh.box(40, 0, 41, 1),
        sh.box(41 + 0.6 * GRID, 0, 42, 1),
        sh.box(44, 0, 45, 1),
        sh.box(45 + 1.5 * GRID, 0, 46, 1),
        sh.box(48, 0, 49, 1),
        sh.box(49 + 3.0 * GRID, 0, 50, 1),
        # 带孔多边形与孔内孤岛
        outer_ring,
        nested_island,
    ]
    snapped = [sh.set_precision(g, GRID) for g in geoms]
    for sample_geoms in (geoms, snapped):
        got = clustered_union(sample_geoms, grid_size=GRID)
        ref = sh.union_all(sample_geoms, grid_size=GRID)
        assert got.symmetric_difference(ref).area == 0.0
        got_polys = sorted(surfaces(got), key=lambda g: (-g.area, g.bounds))
        ref_polys = sorted(surfaces(ref), key=lambda g: (-g.area, g.bounds))
        assert len(got_polys) == len(ref_polys)
        for gp, rp in zip(got_polys, ref_polys, strict=True):
            assert gp.symmetric_difference(rp).area == 0.0
            assert len(gp.interiors) == len(rp.interiors)
            assert gp.bounds == rp.bounds


def test_connect_outline_fastpath_and_no_prepared_leak():
    outline = sh.box(0, 0, 20, 20)
    prims = [
        # 完全在板框内（走 contains_properly 快路径）
        {
            "id": "p_in1",
            "role": "copper",
            "type": "FILL",
            "layer": 1,
            "net": "N1",
            "geometry": sh.box(2, 2, 5, 5),
            "source": {"file": "t", "line": 1},
        },
        # 与 p_in1 链式重叠并跨到板框边界外
        {
            "id": "p_edge",
            "role": "copper",
            "type": "FILL",
            "layer": 1,
            "net": "N1",
            "geometry": sh.box(4, 3, 22, 4),
            "source": {"file": "t", "line": 2},
        },
        # 紧贴板框内侧（距离 < GRID）
        {
            "id": "p_near",
            "role": "copper",
            "type": "FILL",
            "layer": 1,
            "net": "N2",
            "geometry": sh.box(0.5 * GRID, 10, 2, 12),
            "source": {"file": "t", "line": 3},
        },
        # 完全在板框外（应被裁为空并报 NO_METAL）
        {
            "id": "p_out",
            "role": "copper",
            "type": "FILL",
            "layer": 1,
            "net": "N3",
            "geometry": sh.box(25, 25, 28, 28),
            "source": {"file": "t", "line": 4},
        },
    ]
    board = {
        "source": {"file": "t", "line": 0},
        "stack": [1, 2],
        "outline": outline,
        "cuts": [{"geometry": sh.Point(3.5, 3.5).buffer(0.4), "layers": [1, 2]}],
        "primitives": prims,
        "pads": [],
        "vias": [],
        "declared_nets": {"N1": {}, "N2": {}, "N3": {}},
        "diagnostics": [],
    }
    seen_phases = []
    connect(
        board,
        on_phase=lambda ev, ph, sec, det: seen_phases.append((ev, ph))
        if ev == "end"
        else None,
    )
    assert [ph for _, ph in seen_phases] == list(PHASES)
    # 所有铜岛结束后均不应残留 PreparedGeometry。
    assert all(not sh.is_prepared(isl["geometry"]) for isl in board["islands"])
    assert any(
        d["code"] == "NO_METAL" and d.get("net") == "N3" for d in board["diagnostics"]
    )
    # 对照原生 outline.intersection + 钻孔差集，几何对称差必须严格为 0.0。
    o = sh.set_precision(outline, GRID)
    hole = sh.set_precision(board["cuts"][0]["geometry"], GRID)
    n1_ref = sh.union_all(
        [
            sh.set_precision(prims[0]["geometry"], GRID).intersection(o).difference(hole),
            sh.set_precision(prims[1]["geometry"], GRID).intersection(o).difference(hole),
        ],
        grid_size=GRID,
    )
    n1_got = next(isl["geometry"] for isl in board["islands"] if isl["net"] == "N1")
    assert n1_got.symmetric_difference(n1_ref).area == 0.0
    n2_ref = sh.set_precision(prims[2]["geometry"], GRID).intersection(o).difference(hole)
    n2_got = next(isl["geometry"] for isl in board["islands"] if isl["net"] == "N2")
    assert n2_got.symmetric_difference(n2_ref).area == 0.0


def test_c4_per_layer_net_contact_and_cross_layer_isolation(factory):
    # 同层异网在 L1、L2 分别短接；异层异网在完全重合坐标处不应误报短接。
    rows = [
        head(),
        record("NET", "A", {"name": "A"}),
        record("NET", "B", {"name": "B"}),
        record("NET", "C", {"name": "C"}),
        record("NET", "D", {"name": "D"}),
        # L1: A 与 B 重叠（应报短接）
        pad("a1", x=0, y=0, n="A", layer=1, defaultPad={"padType": "RECT", "width": 200, "height": 200}),
        pad("b1", x=100, y=0, n="B", layer=1, defaultPad={"padType": "RECT", "width": 200, "height": 200}),
        # L2: C 与 A/B 同坐标但异层（绝不与 L1 误连）；D 与 C 在 L2 相接（应报 L2 短接）
        pad("c2", x=0, y=0, n="C", layer=2, defaultPad={"padType": "RECT", "width": 200, "height": 200}),
        pad("d2", x=180, y=0, n="D", layer=2, defaultPad={"padType": "RECT", "width": 200, "height": 200}),
        # L1: 同网 A 另一孤立焊盘（同网不报 NET_CONTACT）
        pad("a2", x=1000, y=0, n="A", layer=1, defaultPad={"padType": "RECT", "width": 100, "height": 100}),
    ]
    b = analyze(factory(rows))["pcbs"][0]
    shorts = [d for d in b["diagnostics"] if d["code"] == "NET_CONTACT"]
    pairs = {(d["layer"], tuple(sorted(d["nets"]))) for d in shorts}
    assert pairs == {(1, ("A", "B")), (2, ("C", "D"))}
    assert all(not sh.is_prepared(isl["geometry"]) for isl in b["islands"])


def test_c6_open_gap_nearest_matches_linear_scan():
    # 1) 同层优先于更近的跨层岛，且等距时按最小岛 ID 确定性收敛。
    islands = [
        {"id": 0, "layer": 1, "geometry": sh.box(0, 0, 1, 1)},
        {"id": 1, "layer": 2, "geometry": sh.box(1.1, 0, 2, 1)},  # 跨层更近 (0.1)
        {"id": 2, "layer": 1, "geometry": sh.box(5, 0, 6, 1)},  # 同层距离 4.0
        {"id": 3, "layer": 1, "geometry": sh.box(-5, 0, -4, 1)},  # 同层等距 4.0，ID 更大
        {"id": 4, "layer": 1, "geometry": sh.box(3, 0, 4, 1)},  # 同层更近 2.0
        {"id": 5, "layer": 1, "geometry": sh.box(-3, 0, -2, 1)},  # 同层等距 2.0，ID 更大
    ]
    got = _open_gap_pair(islands, [0], [1, 2, 3, 4, 5])
    ref = _linear_open_gap_pair(islands, [0], [1, 2, 3, 4, 5])
    assert (got[0]["id"], got[1]["id"]) == (ref[0]["id"], ref[1]["id"]) == (0, 4)

    # 2) 多左岛同层等距时，按 left_ids 顺序取最小左岛 ID。
    islands_tie = [
        {"id": 0, "layer": 1, "geometry": sh.box(0, 0, 1, 1)},
        {"id": 1, "layer": 1, "geometry": sh.box(10, 0, 11, 1)},
        {"id": 2, "layer": 1, "geometry": sh.box(3, 0, 4, 1)},  # 距 0 为 2.0
        {"id": 3, "layer": 1, "geometry": sh.box(13, 0, 14, 1)},  # 距 1 为 2.0
    ]
    got_tie = _open_gap_pair(islands_tie, [0, 1], [2, 3])
    ref_tie = _linear_open_gap_pair(islands_tie, [0, 1], [2, 3])
    assert (got_tie[0]["id"], got_tie[1]["id"]) == (ref_tie[0]["id"], ref_tie[1]["id"]) == (0, 2)

    # 3) 跨层回退（左右无共同铜层）与等距确定性。
    islands_cross = [
        {"id": 0, "layer": 1, "geometry": sh.box(0, 0, 1, 1)},
        {"id": 1, "layer": 2, "geometry": sh.box(4, 0, 5, 1)},  # 距 0 为 3.0
        {"id": 2, "layer": 2, "geometry": sh.box(-4, 0, -3, 1)},  # 距 0 为 3.0，ID 更大
        {"id": 3, "layer": 3, "geometry": sh.box(2, 0, 3, 1)},  # 距 0 为 1.0，最近
    ]
    got_cross = _open_gap_pair(islands_cross, [0], [1, 2, 3])
    ref_cross = _linear_open_gap_pair(islands_cross, [0], [1, 2, 3])
    assert (got_cross[0]["id"], got_cross[1]["id"]) == (ref_cross[0]["id"], ref_cross[1]["id"]) == (0, 3)

    # 跨层等距时确定性取较小右岛 ID (1 而非 2)
    got_cross_tie = _open_gap_pair(islands_cross, [0], [1, 2])
    assert (got_cross_tie[0]["id"], got_cross_tie[1]["id"]) == (0, 1)


def test_c5_barrel_handles_grid_quantized_chord_vertex_without_hiding_real_notch():
    # 构造带孔铜环：在钻孔一条斜弦上插入偏离 <= 0.5*GRID 的网格量化顶点，不得误报 BAD_BARREL；
    # 若存在真实缺口（如 0.005 mm），则必须继续严格报出 BAD_BARREL。
    drill = sh.set_precision(sh.Point(10.0, 10.0).buffer(0.1, quad_segs=48), GRID)
    annulus = sh.set_precision(sh.Point(10.0, 10.0).buffer(0.25, quad_segs=48), GRID)
    # 取钻孔边界一条斜弦，把中点向铜区外侧偏移约 0.8*GRID 后按 GRID 量化，
    # 使该网格顶点位于钻孔弦外侧 <= GRID 处，复现原生 intersection 漏弦现象。
    coords = list(drill.exterior.coords)
    chosen = None
    for i in range(len(coords) - 1):
        x0, y0 = coords[i]
        x1, y1 = coords[i + 1]
        if x0 == x1 or y0 == y1:
            continue
        mx, my = (x0 + x1) / 2, (y0 + y1) / 2
        dx, dy = mx - 10.0, my - 10.0
        norm = (dx * dx + dy * dy) ** 0.5
        qx = round((mx + dx / norm * (0.8 * GRID)) / GRID) * GRID
        qy = round((my + dy / norm * (0.8 * GRID)) / GRID) * GRID
        cand = sh.Polygon(coords[: i + 1] + [(qx, qy)] + coords[i + 1 :])
        copper = sh.set_precision(annulus.difference(cand), GRID)
        if copper.intersection(drill.boundary).length < drill.boundary.length - 1e-6:
            chosen = (mx, my, copper)
            break
    assert chosen is not None
    mx, my, copper_quantized = chosen

    def run_board(copper_geom):
        board = {
            "source": {"file": "t", "line": 0},
            "stack": [1, 2],
            "outline": sh.box(0, 0, 20, 20),
            "cuts": [],
            "primitives": [
                {
                    "id": "v1",
                    "role": "copper",
                    "type": "VIA",
                    "layer": 1,
                    "net": "N",
                    "geometry": copper_geom,
                    "source": {"file": "t", "line": 1},
                },
                {
                    "id": "v1",
                    "role": "copper",
                    "type": "VIA",
                    "layer": 2,
                    "net": "N",
                    "geometry": sh.set_precision(annulus.difference(drill), GRID),
                    "source": {"file": "t", "line": 2},
                },
            ],
            "pads": [],
            "vias": [
                {
                    "id": "v1",
                    "net": "N",
                    "layers": [1, 2],
                    "plated": True,
                    "drill": drill,
                    "center_mm": [10.0, 10.0],
                    "source": {"file": "t", "line": 1},
                }
            ],
            "declared_nets": {"N": {}},
            "diagnostics": [],
        }
        return connect(board)

    ok_board = run_board(copper_quantized)
    assert not any(d["code"] == "BAD_BARREL" for d in ok_board["diagnostics"])
    assert len(ok_board["links"]) == 1

    # 真实缺口（0.005 mm）必须严格报出 BAD_BARREL 且不得跨层连通。
    notch = sh.Point(mx, my).buffer(0.005)
    broken_board = run_board(sh.set_precision(copper_quantized.difference(notch), GRID))
    assert any(d["code"] == "BAD_BARREL" for d in broken_board["diagnostics"])
    assert len(broken_board["links"]) == 0
