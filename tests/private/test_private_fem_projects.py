import csv
import json
import math
from pathlib import Path

import numpy as np
import pytest
import shapely as sh

from kelvinscope.api import analyze
from kelvinscope.cli import main
from kelvinscope.dc import DCError, solve_project
from tools.check_fem import check_geometry, independent_l4
from tools.paths import private_root

ROOT = Path(__file__).resolve().parents[2]
EX = ROOT / "examples/fem"
L4 = EX / "KS-Layers"
PRIVATE_CARDS = private_root() / "outputs/EDA-test/KelvinScope/ICE-KelvinScope-2752C"
CARDS = PRIVATE_CARDS if PRIVATE_CARDS.exists() else L4


def cfg(case):
    return json.loads((EX / (case + ".json")).read_bytes())


def test_l4_real_file():
    if PRIVATE_CARDS.exists():
        assert len(check_geometry()) == 4
    r = solve_project(L4, cfg("l4"))
    assert r["status"] == "stable" and r["board"]["stack"] == [1, 15, 16, 2]
    l = r["levels"][-1]
    assert len(l["barrels"]) == 12 and len(l["layers"]) == 4
    assert l["max_kcl_per_a"] < 1e-8 and l["power_relative_error"] < 1e-8
    assert sum(p["power_w"] for p in l["layers"]) + l[
        "barrel_power_w"
    ] == pytest.approx(l["drop_v"] * 10)
    independent = independent_l4(1)
    assert l["r_ohm"] == pytest.approx(independent["r_ohm"], rel=0.01)
    parts = [p["section_a"] for p in l["layers"]]
    assert parts == pytest.approx(independent["layer_a"], abs=0.01)
    assert sum(parts) == pytest.approx(10)
    assert sum(
        b["current_a"] for b in l["barrels"] if b["from_layer"] == 1
    ) == pytest.approx(0, abs=1e-9)
    # 沿底层中部独立积分 E 场，避免把孔流守恒的定义当作唯一分流证据。
    patch = next(f for f in r["fields"][-1]["patches"] if f["layer"] == 2)
    xy = np.asarray(patch["xy_mm"])[np.asarray(patch["triangles"])]
    slab = sh.box(11, 0, 19, 30)
    hit = (xy[:, :, 0].max(axis=1) > 11) & (xy[:, :, 0].min(axis=1) < 19)
    areas = sh.area(sh.intersection(sh.polygons(xy[hit]), slab))
    direct = (areas @ np.asarray(patch["j_a_mm2"])[hit, 0]) * 0.035 / 8
    assert direct == pytest.approx(parts[-1], rel=0.01)


@pytest.mark.parametrize(
    "key,expected", [("diagonal", 0.003), ("curve", 0.0005 * math.pi / 2 / math.log(2))]
)
def test_analytic_irregular(key, expected):
    r = solve_project(L4, cfg(key))
    assert r["status"] == "stable"
    assert all(l["r_ohm"] == pytest.approx(expected, rel=0.01) for l in r["levels"])
    assert r["levels"][-1]["r_ohm"] == pytest.approx(expected, rel=0.001)


def test_bend_mesh_covers_copper():
    r = solve_project(L4, cfg("bend"))
    assert r["status"] == "stable"
    b = analyze(L4, pcb="L4-Test")["pcbs"][0]
    metal = next(i["geometry"] for i in b["islands"] if i["net"] == "BEND")
    assert any(p["type"] == "ARC" for p in b["primitives"])
    g = r["fields"][-1]["patches"][0]
    actual = sh.union_all(
        sh.polygons(np.asarray(g["xy_mm"])[np.asarray(g["triangles"])])
    )
    assert actual.symmetric_difference(metal).area / metal.area < 1e-8


def test_555_multilayer_and_slots():
    path = private_root() / "outputs/EDA-test/ICE-BREATH-555-R2-2752C"
    r = solve_project(path, cfg("555"))
    assert r["status"] == "stable"
    assert len(r["model"]["barrels"]) == 22
    assert {b["kind"] for b in r["model"]["barrels"]} == {"VIA", "PTH"}
    assert sum(s["current_a"] for s in r["levels"][-1]["barrels"]) == pytest.approx(1)
    assert r["levels"][-1]["r_ohm"] > 0


@pytest.mark.parametrize("key", ["near", "far", "bar", "window", "open", "unfilled"])
def test_two_engines_cross_check(key):
    source = ROOT / "examples/fem/K01-Bar" if key == "bar" else CARDS
    s = json.loads((ROOT / f"examples/dc/{key}.json").read_bytes())
    if key in ("open", "unfilled"):
        with pytest.raises(DCError, match="BLOCKED"):
            solve_project(source, {**s, "engine": "fem"})
        return
    old = solve_project(source, s)["levels"][-1]
    new = solve_project(source, {**s, "engine": "fem"})["levels"][-1]
    assert old["r_ohm"] == pytest.approx(new["r_ohm"], rel=0.005)
    if "sampling" in old:
        assert new["sampling"]["indicated_a"] == pytest.approx(
            old["sampling"]["indicated_a"], rel=1e-7
        )


def test_cli(tmp_path):
    base = ["solve", str(L4), "-o", str(tmp_path), "--config"]
    assert main([*base, str(EX / "l4.json")]) == 0
    assert (
        len(list(csv.DictReader((tmp_path / "barrels.csv").read_text().splitlines())))
        == 36
    )
    assert (
        len(list(csv.DictReader((tmp_path / "layers.csv").read_text().splitlines())))
        == 12
    )
    invalid = tmp_path / "bad.json"
    c = cfg("l4")
    del c["via_plating_um"]
    invalid.write_text(json.dumps(c))
    assert main([*base, str(invalid)]) == 2
    assert len((tmp_path / "barrels.csv").read_text().splitlines()) == 1
    assert json.loads((tmp_path / "dc.json").read_bytes())["status"] == "rejected"
