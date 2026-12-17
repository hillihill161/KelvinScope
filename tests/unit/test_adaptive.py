"""Check conformity, contact rebinding, analytic response and stability gates."""

from types import SimpleNamespace

import numpy as np
import pytest
import shapely as sh
from test_differential import config, coupon, independent

from kelvinscope.dc import DCError, differential, solve_board
from kelvinscope.dc.adaptive import pass_budget, split, topology
from kelvinscope.dc.sampling import settings
from kelvinscope.dc.triangles import MAX_NODES, geometry_matrix, triangle_edges


def test_dense_seed_preserves_early_residual_updates():
    count = 74_000
    batches = []
    while count < 110_000:
        step = pass_budget(count, 110_000 - count, 200_000, len(batches))
        batches.append(step)
        count += step
    assert len(batches) >= 5 and count == 110_000
    assert batches[0] < batches[1] < batches[2] < batches[3]
    assert pass_budget(count, 28_000, 200_000, len(batches)) == 14_000
    assert pass_budget(30, 50, 100, 0) == 10
    assert pass_budget(30, 50, 2, 1) == 2


def test_midpoints_conform_for_all_shared_edge_patterns():
    xy = np.array([[0., 0.], [3., 0.], [2., 1.], [0., 2.]])
    tri = np.array([[0, 1, 2], [0, 2, 3]])
    area, grad = geometry_matrix(xy, tri)
    shape = sh.Polygon(xy)
    p = SimpleNamespace(xy=xy, tri=tri, area=area, grad=grad, island={"geometry": shape})
    edges, ids = topology(tri, len(xy))
    for mask in range(32):
        flags = (mask >> np.arange(len(edges))) % 2 == 1
        points, t, areas, gradients = split(p, edges, ids, flags)
        assert len(points) == len(xy) + mask.bit_count()
        assert areas.sum() == pytest.approx(shape.area)
        assert np.all(areas > 0)
        segments, multiplicity = np.unique(np.sort(triangle_edges(t), axis=1), axis=0, return_counts=True)
        assert multiplicity.max() <= 2
        assert all(shape.boundary.covers(sh.LineString(points[e])) for e in segments[multiplicity == 1])
        values = points @ [2., -3.] + 5.
        expected = np.tile([2., -3.], (len(t), 1))
        np.testing.assert_allclose(np.einsum("tn,tni->ti", values[t], gradients), expected)


@pytest.mark.parametrize("targets", [None, [100, 200], [1, 2, 2], [1, 2, 3.5], [True, 2, 3],
                                      [0, 1, 2], [100, 110, 120], [1, 2, MAX_NODES + 1]])
def test_invalid_refinement_schedule(targets):
    with pytest.raises(DCError) as exc:
        settings(dict(config(), adaptive_vertices=targets))
    assert exc.value.code == ("MESH_LIMIT" if targets and targets[-1] > MAX_NODES else "MESH_STEP")


def test_reject_target_smaller_than_seed(factory):
    with pytest.raises(DCError, match="MESH_STEP") as exc:
        solve_board(coupon(factory), dict(config(), steps_mm=[0.6], adaptive_vertices=[2, 4, 8]))
    assert exc.value.detail["initial_vertices"] > exc.value.detail["target_vertices"] == 2


def test_nested_fields_match_asymmetric_circuit(factory):
    cfg = dict(config(), steps_mm=[0.6], adaptive_vertices=[300, 500, 800])
    board = coupon(factory)
    result = solve_board(board, cfg)
    assert result["status"] == "stable"
    assert result["checks"]["span_required"]
    levels = result["levels"]
    assert [r["vertices"] for r in levels[1:]] == cfg["adaptive_vertices"]
    for level in levels:
        np.testing.assert_allclose(level["matrix"], independent(), atol=1e-10, rtol=0)
        for case in level["cases"]:
            np.testing.assert_allclose(case["indicated_a"], independent() @ case["actual_a"], atol=1e-10)
    attr = levels[-1]["attribution"]
    assert attr["closure_ma_per_a"] <= attr["limit_ma_per_a"]
    assert levels[-1]["span_change"] <= 0.01
    grids = []
    differential.solve_differential(board, cfg, capture=lambda patches, v: grids.append(sum(len(p.xy) for p in patches)))
    assert grids == cfg["adaptive_vertices"][-2:]


def test_span_can_block_despite_small_adjacent_changes(factory, monkeypatch):
    real = differential.responses

    def drift(*args, **kwargs):
        row, field = real(*args, **kwargs)
        # Perturb only the reported trend to exercise the three-level guard.
        if row["vertices"] == 300:
            row["matrix"][0][0] += 0.0018
        elif row["vertices"] == 500:
            row["matrix"][0][0] += 0.0009
        return row, field

    monkeypatch.setattr(differential, "responses", drift)
    cfg = dict(config(), steps_mm=[0.6], adaptive_vertices=[300, 500, 800])
    result = solve_board(coupon(factory), cfg)
    assert all(x["relative_change"] <= 0.01 for x in result["levels"][-2:])
    assert result["checks"]["span_change"] > 0.01
    assert result["status"] == "review"
