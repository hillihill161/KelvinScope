"""推荐位置身份及连续几何规则，使用独立仿射场隔离数值求解误差。"""

from collections import Counter
from copy import deepcopy

import numpy as np
import pytest
import shapely as sh
from conftest import fill
from test_differential import config, coupon

from kelvinscope.dc.comparison import prediction_basis, sample
from kelvinscope.dc.fem import mesh_contacts
from kelvinscope.dc.model import DCError
from kelvinscope.dc.pickup import (
    DEFAULTS,
    domains,
    generate,
    identify,
    options,
    validate_location,
)
from kelvinscope.dc.sampling import build


@pytest.fixture
def domain_job(factory):
    def project(records):
        return factory(records + [
            fill("back-metal", [["R", 0, 50, 140, 100, 0, 0]], layer=2, net="X"),
            fill("orphan-X", [["R", 230, 50, 50, 100, 0, 0]], net="X"),
        ])

    board = coupon(project, via=True)
    cfg = config()
    cfg["via_plating_um"] = 20
    model = build(board, cfg)
    search = options(board, cfg, {"layers": [1, 2], "radius_mm": 8,
                                  "step_mm": 0.25, "offset_mm": 0.02})
    land, original = identify(board, model, 0, 1)
    candidates = list(domains(board, [model], 0, 1, land, original, search, Counter()))
    mesh = {}
    for patch in mesh_contacts(model, cfg, 0.32, model.electrodes)[0]:
        # This deliberately uses an affine field, so interpolation has an exact
        # reference independent of the production conductance assembly.
        uid = str(patch.island["id"])
        mesh[uid + "xy"] = patch.xy
        mesh[uid + "tri"] = patch.tri
        mesh[uid + "v"] = np.column_stack((patch.xy[:, 0], 2 * patch.xy[:, 1]))
    return board, cfg, original, candidates, search, mesh


def location_for(domain, search, mesh):
    coords, escape = next(generate(domain, search, Counter()))
    public = domain["public"]
    xy = coords[0]
    return {
        "xy_mm": xy, "offsets_mm": coords[1:], "escape_mm": escape,
        "kind": "焊盘外缘" if escape is not None else "铜面",
        "island": public["island"], "net": public["net"], "layer": public["layer"],
        "sources": [{"id": p["id"]} for p in domain["source"]
                    if sh.dwithin(p["geometry"], sh.Point(xy), 1e-8)],
        "unit_v": [sample(mesh, public["island"], xy).tolist()],
    }


def check(job, location, *, candidates=None, search=None, group=1):
    board, cfg, original, rules, defaults, mesh = job
    return prediction_basis(mesh, {}, location, board, 0, cfg["channels"][0],
                            "plus", original, 0, group,
                            (False, rules if candidates is None else candidates,
                             defaults if search is None else search))


@pytest.mark.parametrize("layer", [1, 2])
def test_accepts_same_region_points_on_allowed_layers(domain_job, layer):
    board, _, _, candidates, search, mesh = domain_job
    domain = next(d for d in candidates if d["public"]["layer"] == layer)
    point = location_for(domain, search, mesh)
    value = check(domain_job, point)
    np.testing.assert_allclose(value, [point["xy_mm"][0], 2 * point["xy_mm"][1]])
    source = board["islands"][candidates[0]["public"]["island"]]
    assert board["islands"][point["island"]]["region"] == source["region"]


def test_rejects_same_net_disconnected_island(domain_job):
    board, _, _, candidates, search, mesh = domain_job
    point = location_for(candidates[0], search, mesh)
    orphan = next(i for i in board["islands"] if i["net"] == "X"
                  and i["id"] not in {d["public"]["island"] for d in candidates})
    point.update(island=orphan["id"], layer=orphan["layer"],
                 xy_mm=list(orphan["geometry"].centroid.coords[0]))
    with pytest.raises(DCError, match="PREDICTION"):
        check(domain_job, point)


@pytest.mark.parametrize("restriction", ["allow", "exclude", "layers", "fixed"])
def test_rejects_points_outside_original_search_rules(domain_job, restriction):
    board, cfg, original, candidates, search, mesh = domain_job
    point = location_for(candidates[0], search, mesh)
    changed = deepcopy(search)
    if restriction == "layers":
        changed["layers"] = [2]
    elif restriction == "fixed":
        with pytest.raises(DCError, match="PREDICTION"):
            prediction_basis(mesh, {}, point, board, 0, cfg["channels"][0],
                             "plus", original, 0, 1, (True, [], changed))
        return
    else:
        x, y = point["xy_mm"]
        region = sh.box(x - 0.1, y - 0.1, x + 0.1, y + 0.1)
        if restriction == "allow":
            region = sh.box(50, 50, 51, 51)
        changed[restriction] = [{"channel": "X", "side": "plus",
                                 "polygon_mm": [list(p) for p in region.exterior.coords]}]
    model = build(board, cfg)
    land, _ = identify(board, model, 0, 1)
    rules = list(domains(board, [model], 0, 1, land, original, changed, Counter()))
    with pytest.raises(DCError, match="PREDICTION"):
        check(domain_job, point, candidates=rules, search=changed)


@pytest.mark.parametrize("mutation", ["source", "offset", "escape", "group"])
def test_rejects_linked_point_metadata_changes(domain_job, mutation):
    _, _, _, candidates, search, mesh = domain_job
    point = location_for(candidates[0], search, mesh)
    group = 1
    if mutation == "source":
        point["sources"] = [{"id": "foreign"}]
    elif mutation == "offset":
        point["offsets_mm"][0][0] += 0.01
    elif mutation == "escape":
        point["escape_mm"] = point["xy_mm"]
    else:
        group = 2
        point["unit_v"].append((np.array(point["unit_v"][0]) + 0.1).tolist())
    with pytest.raises(DCError, match="PREDICTION"):
        check(domain_job, point, group=group)


def test_rejects_candidate_from_another_channel(domain_job):
    board, cfg, _, candidates_x, search, mesh = domain_job
    point = location_for(candidates_x[0], search, mesh)
    model = build(board, cfg)
    land_y, original_y = identify(board, model, 1, 1)
    candidates_y = list(domains(board, [model], 1, 1, land_y, original_y,
                               search, Counter()))
    with pytest.raises(DCError, match="PREDICTION"):
        prediction_basis(mesh, {}, point, board, 1, cfg["channels"][1], "plus",
                         original_y, 0, 1,
                         (False, candidates_y, search))


def test_accepts_continuous_edge_point_and_checks_entire_escape():
    plane = sh.box(-2, -2, 2, 2)
    domain = {"area": sh.Polygon(), "safe": plane, "routing": plane, "escape": plane,
              "edges": [(sh.LineString([(-1, 0), (1, 0)]),
                         np.array([0, 1]), np.array([1, 0]))]}
    point = {"kind": "焊盘外缘", "xy_mm": [0.123456789, 0]}
    result = validate_location(domain, DEFAULTS, point)
    assert result is not None
    np.testing.assert_allclose(result[1], [0.123456789, DEFAULTS["escape_mm"]])
    domain["routing"] = plane.difference(sh.box(-2, 0.02, 2, 0.04))
    assert validate_location(domain, DEFAULTS, point) is None
