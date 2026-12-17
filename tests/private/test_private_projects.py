import json
import math
import shutil
from hashlib import sha256

import pytest
import shapely as sh

from kelvinscope.api import analyze
from kelvinscope.cli import main
from kelvinscope.connectivity import single_layer
from kelvinscope.geometry import MIL, pour, rings
from tools.compare import DATA, OUT, ROOT, SOURCE, TEST, check, gerber, run


@pytest.fixture(scope="module")
def real():
    return analyze(SOURCE)


@pytest.fixture(scope="module")
def cards():
    project = analyze(TEST, json.loads((ROOT / "examples/ports.json").read_bytes()))
    return {b["name"]: b for b in project["pcbs"]}


def test_breath(real):
    b = real["pcbs"][0]
    assert not b["blocked"] and b["size_mm"] == [54.864, 25.908]
    assert [
        b["counts"][k] for k in ("components", "pads", "nets", "tracks", "vias")
    ] == [27, 76, 18, 152, 23]
    assert len(b["links"]) == 29 and len(b["cuts"]) == 29
    assert b["shunts"] == []
    assert (
        len(real["project"]["pages"]) == 1
        and b["board"] in real["project"]["profile"]["boards"]
    )
    assert all(c["sheet"] and c["footprint"] and c["part"] for c in b["components"])
    intent = json.loads((DATA / "intent.json").read_bytes())
    assert {c["ref"]: c["lcsc"] for c in b["components"]} == intent["parts"]
    for p in b["pads"]:
        assert (p["net"] or "NC") == intent["pins"][p["ref"]][p["num"]]
        assert p["islands"] and (p["contacts"] or not p["net"])
    assert all(len(n["regions"]) == 1 for n in b["nets"])
    assert (
        len({p["id"] for p in b["pads"] if p["ref"] == "J1" and p["num"] == "0"}) == 4
    )
    poured = next(x for x in b["primitives"] if x["type"] == "POURED")
    assert (poured["layer"], poured["net"]) == (2, "GND")
    assert [
        poured["calibration"][k] for k in ("contours", "strokes", "mil_per_unit")
    ] == [7, 17, 10]


def test_gerber_and_editor():
    check(run())


def test_pour_negative_controls(real):
    import copy
    import zipfile

    b = real["pcbs"][0]
    parent = next(x["raw"] for x in b["primitives"] if x["type"] == "POUR")
    cache = next(x["raw"]["pourFill"] for x in b["primitives"] if x["type"] == "POURED")
    with zipfile.ZipFile(OUT / "original-Gerber.zip") as z:
        ref = gerber(
            z.read("Gerber_BottomLayer.GBL").decode().split("G04 Copper End*")[0]
            + "M02*"
        )
    for variant in ("strokes", "cutout", "scale"):
        data = copy.deepcopy(cache)
        if variant == "strokes":
            data = [d for d in data if d["fill"]]
        elif variant == "cutout":
            data[0]["path"].pop()
        else:
            for item in data:
                item["strokeWidth"] *= 0.1
        actual, _ = pour(parent, data, rings(parent["path"]))
        assert ref.symmetric_difference(actual).area / ref.area > 0.001


def test_board_inventory(cards):
    assert len(cards) == 7 and sum(bool(b["board"]) for b in cards.values()) == 1
    assert not any(b["shunts"] for b in cards.values())
    assert {k for k, b in cards.items() if b["blocked"]} == {"K03-open", "K03-unfilled"}


def test_bar(cards):
    b = cards["K01-bar"]
    assert b["ports"]["in"]["num"] == "IN"
    copper = single_layer(b, "RET", 1, [p["id"] for p in b["pads"]])
    assert copper.area == pytest.approx(900 * 200 * MIL**2)
    assert next(
        p["geometry"] for p in b["primitives"] if p["type"] == "FILL"
    ).area == pytest.approx(800 * 200 * MIL**2)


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


def test_moved_input_changes_result(tmp_path):
    other = shutil.copytree(TEST, tmp_path / "副本")
    entry = next(other.glob("*.eprj3")).rename(other / "different.eprj3")
    file = next(other.glob("pcb/K01*")).rename(other / "pcb/shifted.epcb2")
    before = analyze(entry, pcb="K01-bar")["pcbs"][0]
    text = file.read_text("utf8")
    file.write_text(text.replace('"centerX":175,', '"centerX":143,'), encoding="utf8")
    after = analyze(other, pcb="K01-bar")["pcbs"][0]
    assert (
        not before["blocked"]
        and after["blocked"]
        and after["pads"][0]["center_mm"][0] == pytest.approx(143 * MIL)
    )


def test_all_commands(tmp_path):
    before = {
        p: sha256(p.read_bytes()).digest() for p in TEST.rglob("*") if p.is_file()
    }
    for cmd in (
        "inspect",
        "validate",
        "list-components",
        "list-nets",
        "parse",
        "render",
    ):
        opts = ["-o", str(tmp_path)] if cmd in ("parse", "render") else []
        assert main([cmd, str(TEST), "--pcb", "K01-bar", *opts]) == 0
    assert main(["validate", str(TEST)]) == 1
    assert (
        json.loads((tmp_path / "project.json").read_bytes())["pcbs"][0]["name"]
        == "K01-bar"
    )
    assert (tmp_path / "index.html").is_file()
    assert before == {
        p: sha256(p.read_bytes()).digest() for p in TEST.rglob("*") if p.is_file()
    }
