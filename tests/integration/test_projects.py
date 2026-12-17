import json
import math

import pytest
import shapely as sh

from kelvinscope.api import analyze
from kelvinscope.connectivity import single_layer
from kelvinscope.geometry import MIL
from tools.public_fixtures import ROOT, TEST


@pytest.fixture(scope="module")
def cards():
    project = analyze(
        TEST, json.loads((ROOT / "examples/ports-layers.json").read_bytes())
    )
    return {b["name"]: b for b in project["pcbs"]}


@pytest.mark.parametrize(
    "name,site", [("K02-far", "K2"), ("K02-near", "K1"), ("K03-dual", "K2")]
)
def test_sense_trace(cards, name, site):
    b = cards[name]
    pads = {p["num"]: p for p in b["pads"]}
    tracks = lambda p: {x["id"] for x in p["contacts"] if x["type"] == "LINE"}
    assert [k for k in ("K1", "K2") if tracks(pads[k]) & tracks(pads["KA"])] == [site]
    if name == "K03-dual":
        assert (pads["PA"]["net"], pads["PB"]["net"]) == ("IA", "IB")


@pytest.mark.parametrize(
    "name,code", [("K03-open", "OPEN"), ("K03-unfilled", "NO_POURED")]
)
def test_reject(cards, name, code):
    b = cards[name]
    with pytest.raises(ValueError, match="阻断"):
        single_layer(b, "RET", 1, [p["id"] for p in b["pads"][:2]])
    diag = next(x for x in b["diagnostics"] if x["code"] == code)
    if code == "OPEN":
        assert math.dist(*diag["gap_mm"]) == pytest.approx(40 * MIL)
    else:
        assert not any(
            i["geometry"].covers(sh.Point(500 * MIL, 550 * MIL)) for i in b["islands"]
        )
        assert all(
            x["role"] == "boundary" for x in b["primitives"] if x["type"] == "POUR"
        )


def test_island(cards):
    b = cards["K04-window"]
    assert not b["blocked"]
    assert [i["area_mm2"] / MIL**2 for i in b["islands"]] == pytest.approx(
        [360000, 10000]
    )
    assert [i["holes"] for i in b["islands"]] == [1, 0]
    assert len(b["nets"][0]["regions"]) == 2
