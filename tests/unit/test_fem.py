"""几何、孔阻、分流、参数校验和拒算回归。"""

import math

import numpy as np
import pytest
from conftest import fill, head, pad, record

from kelvinscope.api import analyze
from kelvinscope.dc import DCError, fem, solve_board
from kelvinscope.geometry import MIL


def layers():
    return [
        {"layer": k, "z_mm": z, "thickness_um": 35}
        for k, z in [(1, 0), (15, 0.17), (16, 1.12), (2, 1.52)]
    ]


def config(**other):
    return {
        "engine": "fem",
        "pcb": "P",
        "net": "N",
        "current_a": 7,
        "rho_ohm_m": 1.75e-8,
        "steps_mm": [0.65, 0.32, 0.16],
        "stackup": layers(),
        "via_plating_um": 20,
        "source": {"pad": "s", "layer": 1},
        "sink": {"pad": "d", "layer": 2},
        **other,
    }


def vertical(factory, diameters=(12, 22), skip=(), npth=False, hide=()):
    # 顶、底两块整面理想电极，中间两铜层不作电极。各孔的轴向压降线性且与孔径无关。
    rec = [
        head(),
        record("BOARD", "BOARD", {"path": [["R", -200, 130, 400, 260, 0, 0]]}),
    ]
    for s in layers():
        k = s["layer"]
        if k in (15, 16):
            rec += [
                record(
                    "LAYER",
                    ["LAYER", k],
                    {"layerId": k, "layerType": "SIGNAL", "use": True},
                )
            ]
            if k not in skip:
                rec += [fill(f"plane{k}", [["R", -150, 80, 300, 160, 0, 0]], layer=k)]
    for name, k in (("s", 1), ("d", 2)):
        rec += [
            pad(
                name,
                layer=k,
                defaultPad={"padType": "RECT", "width": 300, "height": 160},
            )
        ]
    for index, d in enumerate(diameters):
        rec += [
            record(
                "VIA",
                f"via-{index}",
                {
                    "netName": "N",
                    "viaType": "NORMAL",
                    "centerX": -65 + 130 * index,
                    "centerY": 0,
                    "holeDiameter": d,
                    "viaDiameter": d + 15,
                    "unusedInnerLayers": [*skip, *hide],
                },
            )
        ]
    if npth:
        rec += [
            pad(
                "hole",
                x=0,
                y=0,
                layer=12,
                plated=False,
                padOffsetX=0,
                padOffsetY=0,
                hole={"holeType": "ROUND", "width": 10, "height": 10},
            )
        ]
    return analyze(factory(rec))["pcbs"][0]


@pytest.mark.parametrize("diameters", [(12,), (12, 12), (12, 22)])
def test_parallel_vertical_barrels(factory, diameters):
    b = vertical(factory, diameters)
    r = solve_board(b, config())
    areas = [math.pi * 0.02 * (d * MIL + 0.02) for d in diameters]
    theoretical = 1.75e-5 * 1.52 / sum(areas)
    assert r["status"] == "stable"
    for l in r["levels"]:
        assert l["r_ohm"] == pytest.approx(theoretical, rel=1e-9)
        assert len(l["barrels"]) == len(diameters) * 3
        assert l["barrel_power_w"] == pytest.approx(theoretical * 49, rel=1e-9)
        for j, a in enumerate(areas):
            seg = [s for s in l["barrels"] if s["id"] == f"via-{j}"]
            assert [s["current_a"] for s in seg] == pytest.approx(
                [7 * a / sum(areas)] * 3, rel=1e-9
            )
            assert sum(s["drop_v"] for s in seg) == pytest.approx(
                theoretical * 7, rel=1e-9
            )


def test_inactive_contact_spans_physical_distance(factory):
    b = vertical(factory, diameters=(15,), skip=(15, 16))
    l = solve_board(b, config())["levels"][-1]
    assert len(l["barrels"]) == 1
    assert l["barrels"][0]["length_mm"] == 1.52
    assert l["barrels"][0]["current_a"] == pytest.approx(7)


def test_plated_rim_contacts_plane_without_annulus(factory):
    board = vertical(factory, diameters=(15,), hide=(15, 16))
    assert board["vias"][0]["layers"] == [1, 2]
    assert board["links"][0]["layers"] == [1, 15, 16, 2]
    result = solve_board(board, config())
    for level in result["levels"]:
        assert len(level["barrels"]) == 3
        assert [b["current_a"] for b in level["barrels"]] == pytest.approx([7] * 3)
        assert sum(b["length_mm"] for b in level["barrels"]) == pytest.approx(1.52)


def test_no_link_no_conduction(factory):
    for npth in (False, True):
        b = vertical(factory, diameters=(), npth=npth)
        with pytest.raises(DCError, match="OPEN"):
            solve_board(b, config())


def test_reverse_polarity_plating_and_zero(factory):
    b = vertical(factory)
    ref = solve_board(b, config())["levels"][-1]
    swapped = solve_board(b, config(source=config()["sink"], sink=config()["source"]))[
        "levels"
    ][-1]
    assert swapped["r_ohm"] == pytest.approx(ref["r_ohm"])
    assert swapped["barrels"][0]["current_a"] == pytest.approx(
        -ref["barrels"][0]["current_a"]
    )
    for amps in (0, -10):
        q = solve_board(b, config(current_a=amps))["levels"][-1]
        assert q["r_ohm"] == pytest.approx(ref["r_ohm"])
        assert q["drop_v"] == pytest.approx(amps * q["r_ohm"])
        assert q["copper_power_w"] == pytest.approx(amps**2 * q["r_ohm"])
    thin = solve_board(b, config(via_plating_um=10))["levels"][-1]
    assert thin["r_ohm"] > ref["r_ohm"] * 2
    high = solve_board(b, config(via_rho_ohm_m=3.5e-8))["levels"][-1]
    assert high["r_ohm"] == pytest.approx(2 * ref["r_ohm"])


@pytest.mark.parametrize(
    "bad,code",
    [
        ({"source": {"pad": "s"}}, "PORT"),
        ({"stackup": layers()[1:]}, "STACK"),
        ({"stackup": list(reversed(layers()))}, "STACK"),
        ({"stackup": [*layers()[:-1], layers()[1]]}, "STACK"),
        ({"layer": 1}, "STACK"),
        ({"via_plating_um": 0}, "PARAMETER"),
        ({"via_rho_ohm_m": -1}, "PARAMETER"),
        ({"via_plating_um": False}, "PARAMETER"),
        ({"section": {"axis": "y", "mm": 0}}, "SECTION"),
        ({"steps_mm": [1e-6]}, "MESH_LIMIT"),
        ({"engine": "unknown"}, "CONFIG"),
    ],
)
def test_invalid_inputs(factory, bad, code):
    with pytest.raises(DCError, match=code):
        solve_board(vertical(factory), config(**bad))


def test_missing_plating(factory):
    cfg = config()
    del cfg["via_plating_um"]
    with pytest.raises(DCError, match="via_plating_um"):
        solve_board(vertical(factory), cfg)


def test_corrupt_equation(factory, monkeypatch):
    b = vertical(factory)
    real = fem.spsolve
    monkeypatch.setattr(fem, "spsolve", lambda a, v: real(a, v) * 0.99)
    with pytest.raises(DCError, match="CONSERVATION"):
        solve_board(b, config())
    monkeypatch.setattr(fem, "spsolve", lambda a, v: np.full_like(v, np.nan))
    with pytest.raises(DCError, match="NUMERIC"):
        solve_board(b, config())
