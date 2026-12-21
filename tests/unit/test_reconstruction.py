"""ICE-015 格式、覆铜凭据、跨文档焊盘与内层接触反例。"""

import json
from collections import defaultdict

import pytest
import shapely as sh
from conftest import fill, head, pad, record

from kelvinscope.api import analyze
from kelvinscope.board import Builder
from kelvinscope.geometry import MIL, Pose, rings, solid_fill
from kelvinscope.parser import read_project, read_stream
from kelvinscope.proof import (
    EDA_VERSION,
    METHOD,
    digest,
    proof_path,
    proof_times,
    source_fills,
)
from tools.verify_pours import check_endpoints, verify_records


def inner(n):
    return record("LAYER", ["LAYER", n], {"layerId": n, "layerType": "SIGNAL"})


def via():
    return record(
        "VIA",
        "v",
        {
            "netName": "N",
            "viaType": "NORMAL",
            "centerX": 0,
            "centerY": 0,
            "holeDiameter": 8,
            "viaDiameter": 16,
            "unusedInnerLayers": [15],
        },
    )


@pytest.mark.parametrize("bottom", [True, False])
def test_circle_cut_and_copper_differ(bottom):
    circle = ["CIRCLE", 15, 12, 10]
    pose = Pose(2, 3, 37, bottom)
    a = pose.apply(rings(circle, True))
    assert a.equals_exact(pose.apply(rings([circle], True)), 0)
    b = pose.apply(solid_fill({"path": circle, "width": 2}))
    assert b.equals_exact(pose.apply(solid_fill({"path": [circle], "width": 2})), 0)
    assert b.area / a.area == pytest.approx(1.21)
    assert next(iter(a.centroid.coords)) == pytest.approx(
        pose.point((15 * MIL, 12 * MIL))
    )
    assert len(rings([circle, ["CIRCLE", -40, 0, 5]], True).geoms) == 2


@pytest.mark.parametrize(
    "seq,width",
    [
        ([], 0),
        ([[]], 0),
        (["CIRCLE", 1, 2, 0], 4),
        (["CIRCLE", 1, 2, -2], 8),
        (["CIRCLE", 1, 2, 2], -1),
        (["CIRCLE", 1, 2, 3, 4], 1),
    ],
)
def test_bad_circle_never_contributes(factory, seq, width):
    for layer in (1, 12):
        data = {
            "netName": "",
            "layerId": layer,
            "width": width,
            "path": seq,
            "fillStyle": "SOLID",
        }
        board = analyze(factory([head(), record("FILL", "circle", data)]))["pcbs"][0]
        assert board["blocked"] and not board["cuts"] and not board["islands"]
        assert "BAD_PRIMITIVE" in {x["code"] for x in board["diagnostics"]}


@pytest.mark.parametrize(
    "net,x,code",
    [
        ("N", -32, None),
        ("N", 12, None),
        ("N", 0, "BAD_BARREL"),
        ("OTHER", -32, "NET_CONTACT"),
    ],
)
def test_hidden_annulus(factory, net, x, code):
    rows = [
        head(),
        inner(15),
        pad("src"),
        pad("dst", layer=2),
        via(),
        fill("plane", [["R", x, 32, 64, 64, 0, 0]], 15, net),
    ]
    b = analyze(factory(rows))["pcbs"][0]
    assert b["vias"][0]["layers"] == [1, 2]
    assert b["blocked"] == (code is not None)
    if code:
        assert code in {x["code"] for x in b["diagnostics"]}
    link = b["links"][0]
    if net == "N" and x < 0:
        assert link["layers"] == [1, 15, 2]
        assert link["contacts"][1]["contact"] == "direct"
    else:
        assert link["layers"] == [1, 2]


def test_unplated_hole_cannot_bridge(factory):
    rows = [
        head(),
        inner(15),
        fill("plane", [["R", -30, 30, 60, 60, 0, 0]], 15),
        pad(
            "p",
            layer=12,
            plated=False,
            unusedInnerLayers=[15],
            padOffsetX=0,
            padOffsetY=0,
            hole={"holeType": "ROUND", "width": 8, "height": 8},
        ),
    ]
    b = analyze(factory(rows))["pcbs"][0]
    assert not b["links"] and len(b["nets"][0]["regions"]) == 3


@pytest.mark.parametrize("flag", [None, 1, "false"])
def test_unknown_plating_stops_connectivity(factory, flag):
    p = pad(
        "p",
        layer=12,
        plated=flag,
        padOffsetX=0,
        padOffsetY=0,
        hole={"holeType": "ROUND", "width": 8, "height": 8},
    )
    b = analyze(factory([head(), p]))["pcbs"][0]
    assert b["blocked"] and not b["links"]
    assert any(
        d["code"] == "BAD_PRIMITIVE" and "金属化" in d["message"]
        for d in b["diagnostics"]
    )


def test_endpoint_must_match_the_correct_cam_island(factory):
    b = analyze(factory([head(), pad("a"), pad("b", x=100, n="OTHER")]))["pcbs"][0]
    matches = {i["id"]: i["geometry"] for i in b["islands"]}
    assert check_endpoints(b, 1, sh.GeometryCollection(), [], {}, matches) == 2
    with pytest.raises(ValueError, match="制造层铜岛不符"):
        check_endpoints(
            b, 1, sh.GeometryCollection(), [], {}, {0: matches[1], 1: matches[0]}
        )


def test_orphan_and_deleted(factory):
    rows = [head(), record("POUR", "old", None, 8)]
    rows += [
        record("POURED", ["POURED", uid], {"pourFill": []}, 3)
        for uid in ("old", "other")
    ]
    b = analyze(factory(rows))["pcbs"][0]
    by_code = {d["code"]: d for d in b["diagnostics"]}
    assert by_code["ORPHAN_CACHE"]["parent"] == "other"
    history = by_code["DELETED_POUR_CACHE"]
    assert history["level"] == "info" and history["count"] == 1
    assert history["records"][0]["deletion"]["line"] == 2
    assert not b["islands"]


@pytest.mark.parametrize("reverse", [True, False])
@pytest.mark.parametrize("duplicate", [True, False])
@pytest.mark.parametrize("diff", [{}, {"centerX": 18}, {"unusedInnerLayers": [15]}])
def test_context_pad_order(reverse, duplicate, diff):
    pcb = [
        head(),
        inner(15),
        inner(16),
        record(
            "COMPONENT",
            "c",
            {
                "x": 0,
                "y": 0,
                "angle": 0,
                "layerId": 1,
                "attrs": {"Designator": "J", "Footprint": "fp"},
            },
        ),
        record("PAD_NET", ["PAD_NET", "c", "1", "a"], {"padNet": "N"}),
    ]

    def fp(**extra):
        return [head("FOOTPRINT", "fp"), pad("a", layer=12, num="1", **extra)]

    files = [
        ("pcb/x.epcb2", pcb + fp(unusedInnerLayers=[15, 16])),
        ("sch/x.esch2", fp(**diff)),
    ]
    if duplicate:
        files.insert(0, ("pcb/y.epcb2", fp(unusedInnerLayers=[15, 16])))
    docs = {}
    log = []
    for file, rows in files[:: (-1 if reverse else 1)]:
        read_stream("|\n".join(rows).encode(), file, docs, log)
    b = Builder(
        docs["PCB", "p"],
        {"diagnostics": log, "profile": {"pcbs": {}}},
        docs,
        defaultdict(list),
    ).build()
    if diff:
        assert any(x["code"] == "CONFLICT" for x in b["diagnostics"])
        assert not b["pads"]
    else:
        assert b["pads"][0]["layers"] == [1, 2]
        assert b["pads"][0]["source"]["file"] == "pcb/x.epcb2"


def project_rows(*, inside=4, ticket=5, **extra):
    return [
        head(),
        pad("p1", 20, 40),
        pad("p2", 80, 40),
        record(
            "POUR",
            "edge",
            {
                "layerId": 1,
                "netName": "N",
                "pourType": {"pourType": "SOLID", "fineness": 4},
                "path": [["R", 0, 100, 100, 100, 0, 0]],
            },
            9,
        ),
        record(
            "POURED",
            ["POURED", "edge"],
            {
                "pourFill": [
                    {
                        "fill": True,
                        "strokeWidth": 0,
                        "path": [
                            [inside, 4, "L", 96, 4, 96, 96, inside, 96, inside, 4]
                        ],
                    }
                ],
                **extra,
            },
            ticket,
        ),
    ]


def reference(entry):
    pr, docs = read_project(entry)
    f = source_fills(docs["PCB", "p"])
    issued, expires = proof_times()
    proof = {
        "method": METHOD,
        "input_sha256": digest(pr["files"]),
        "pcb": "p",
        "project_uuid": "project-fixture",
        "edit_version": "4.1.126",
        "eda_version": EDA_VERSION,
        "client": EDA_VERSION,
        "created_at_utc": issued,
        "expires_at_utc": expires,
        "stack": [1, 2],
        "units": {"edge": 1},
        "rebuilt_sha256": digest(f),
        "saved_sha256": digest(f),
        "saved": True,
        "reopened": True,
        "drc": True,
        "endpoints": 2,
        "drills": {"xor_ratio": 0, "count": 0},
        "layers": {
            k: {
                "metal": {"xor_ratio": 0},
                "pours": {"xor_ratio": 0},
                "regions": 1,
                "cam_regions": 1,
                "unmatched": 0,
                "plated_contacts": 0,
                "endpoint_contacts": 2 if k == "1" else 0,
            }
            for k in ("1", "2")
        },
    }
    return pr, proof


def test_proof_is_bound_to_all_inputs(factory, monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    entry = factory(project_rows())
    original = analyze(entry)["pcbs"][0]
    assert original["blocked"] and len(original["pour_checks"][0]["candidates"]) == 2
    fail = next(d for d in original["diagnostics"] if d["code"] == "OPEN")
    assert fail["missing_pours"] == ["edge"]
    pr, proof = reference(entry)
    target = proof_path(pr, "p")
    target.parent.mkdir(parents=True)
    proof["checksum"] = digest(proof)
    target.write_text(json.dumps(proof))
    b = analyze(entry)["pcbs"][0]
    assert not b["blocked"] and b["pour_checks"][0]["accepted"]
    assert b["pour_proof"]["source"] == "local"
    changed = factory(project_rows() + [record("VIA", "removed", None, 15)])
    assert analyze(changed)["pcbs"][0]["blocked"]
    invalid = analyze(changed, pour_proof=target)["pcbs"][0]
    assert invalid["blocked"] and any(
        x["code"] == "BAD_POUR_PROOF" for x in invalid["diagnostics"]
    )
    assert not invalid["pour_checks"][0]["accepted"]


@pytest.mark.parametrize(
    "fault",
    [
        "drc",
        "reopened",
        "unit",
        "layer",
        "hash",
        "region",
        "bad-json",
        "outside",
        "checksum",
        "contacts",
        "endpoints",
        "drills",
        "save",
        "expired",
        "client",
        "eda-version",
        "invalid",
        "isValid",
    ],
)
def test_bad_proof_or_outside(factory, tmp_path, fault):
    rows = project_rows(inside=-10 if fault == "outside" else 4)
    entry = factory(rows)
    _, proof = reference(entry)
    if fault in ("invalid", "isValid"):
        entry = factory(project_rows(**{fault: fault == "invalid"}))
        proof["input_sha256"] = digest(read_project(entry)[0]["files"])
    if fault in ("drc", "reopened"):
        proof[fault] = False
    if fault == "save":
        proof["saved"] = False
    if fault == "unit":
        proof["units"]["edge"] = 3
    if fault == "layer":
        proof["layers"]["1"]["pours"]["xor_ratio"] = 0.002
    if fault == "hash":
        proof["saved_sha256"] = "bad"
    if fault == "region":
        proof["layers"]["1"]["cam_regions"] = 3
    if fault == "contacts":
        proof["layers"]["1"]["plated_contacts"] = 1
    if fault == "endpoints":
        proof["layers"]["1"]["endpoint_contacts"] = 1
    if fault == "drills":
        proof["drills"]["xor_ratio"] = 0.001
    if fault == "expired":
        proof["created_at_utc"] = "2020-01-01T00:00:00Z"
        proof["expires_at_utc"] = "2020-04-01T00:00:00Z"
    if fault == "client":
        proof["client"] = "4.1.128.unknown"
    if fault == "eda-version":
        proof["eda_version"] = "4.1.128.unknown"
    proof["checksum"] = digest(proof)
    if fault == "checksum":
        proof["layers"]["1"]["metal"]["xor_ratio"] = 1e-6
    target = tmp_path / "ref.json"
    target.write_text("[" if fault == "bad-json" else json.dumps(proof))
    b = analyze(entry, pour_proof=target)["pcbs"][0]
    assert b["blocked"] and not b["pour_checks"][0]["accepted"]
    assert not any(x["type"] == "POURED" for x in b["primitives"])
    assert any(x["code"] == "BAD_POUR_PROOF" for x in b["diagnostics"]) == (
        fault != "outside"
    )


def test_editor_roundtrip_requires_identical_geometry():
    expected = {"a": {"layer": 1, "fill": [{"path": [1, "L", 2], "fill": True}]}}
    row = {
        "parent": "a",
        "layer": 1,
        "fill": [{"path": [1 + 1e-13, "L", 2], "fill": True}],
    }
    verify_records(expected, [row], "重开")
    for records in ([], [row, row], [dict(row, parent="b")], [dict(row, layer=2)]):
        with pytest.raises(ValueError):
            verify_records(expected, records, "重铺")
    for path in ([1.000001, "L", 2], [1, "ARC", 2], [True, "L", 2], [1, "L"]):
        row["fill"][0]["path"] = path
        with pytest.raises(ValueError, match="实铜不一致"):
            verify_records(expected, [row], "重开")


def test_ambiguous_pcb_name(factory):
    entry = factory([head(), head(u="q")], ("p", "q"))
    data = json.loads(entry.read_bytes())
    data["profile"]["pcbs"]["q"]["title"] = "P"
    data["pcb_count"] = 0
    entry.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="UUID"):
        analyze(entry, pcb="P")
    assert analyze(entry, pcb="q")["pcbs"][0]["uuid"] == "q"
    assert any(
        x["code"] == "PCB_COUNT" and x["level"] == "info"
        for x in analyze(entry)["project"]["diagnostics"]
    )
