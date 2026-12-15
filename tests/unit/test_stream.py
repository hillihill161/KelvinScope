import json

import pytest
from conftest import head, line, pad, record

from kelvinscope.api import analyze, export
from kelvinscope.cli import main
from kelvinscope.parser import read_project


def test_clock_and_deletion(factory):
    f = factory(
        [
            head(client="a"),
            line(),
            record("ATTR", "x", {"value": "a||b", "key": "k", "parentId": ""}, 7),
            record("LINE", "line", None, 9),
            line(),
            record("PAD", "z", {"first": 1}, 5),
            head(client="z"),
            record("VIA", "z", {"winner": True}, 5),
            record("ATTR", "x", None, 6),
            record("LINE", "final", None, 9),
        ]
    )
    project, d = read_project(f.parent)
    pcb = d["PCB", "p"]
    assert not project["diagnostics"]
    assert not pcb.active("LINE")
    assert pcb.rows["z"].type == "VIA" and pcb.rows["z"].data == {"winner": True}
    assert pcb.one("ATTR")["value"] == "a||b"
    assert len(pcb.changes) == 5


def test_document_revive_and_scope(factory):
    r = [
        head(),
        pad("A"),
        head(u="b"),
        pad("A", 300),
        record("DELETE_DOC", None, {"isDelete": True}, 5),
    ]
    project, ds = read_project(factory(r))
    assert len(ds) == 1 and len(project["documents"]) == 2
    f = factory(r + [record("DELETE_DOC", None, {"isDelete": False}, 6)])
    a = analyze(f)
    assert [x["name"] for x in a["pcbs"]] == ["P", "b"]
    assert a["pcbs"][1]["pads"][0]["center_mm"][0] == pytest.approx(7.62)
    assert analyze(f, pcb="b")["pcbs"][0]["uuid"] == "b"
    with pytest.raises(ValueError):
        analyze(f, pcb="absent")


def test_conflict_and_renamed_id(factory):
    f = factory([head(), pad("a"), pad("a"), pad("a", 40)])
    p = analyze(f)
    assert p["pcbs"][0]["blocked"]
    assert p["project"]["diagnostics"][0]["code"] == "CONFLICT"


@pytest.mark.parametrize(
    "broken",
    [
        "bad json",
        "{}",
        '{"type":"VIA","id":"x"}||{',
        '{"type":"LINE","id":"x"}||null',
        '{"type":"META","id":"META"}||',
        '{"type":"LINE","id":"x"}||{"q":NaN}',
    ],
)
def test_corrupt_lines(factory, broken):
    result = analyze(factory([head(), broken, pad("a")]))
    error = result["project"]["diagnostics"][0]
    assert error["code"] == "BAD_RECORD" and error["source"]["line"] == 2
    assert result["pcbs"][0]["blocked"] and len(result["pcbs"][0]["pads"]) == 1


def test_unknown_and_missing(factory):
    result = analyze(
        factory(
            [
                head(),
                record("UNSEEN", "x", {}),
                record("LINE", "y", {"layerId": 1, "netName": "RET"}),
                line(),
            ]
        )
    )
    pcb = result["pcbs"][0]
    assert {x["source"]["id"] for x in pcb["diagnostics"] if x["level"] == "error"} == {
        "x",
        "y",
    }
    assert pcb["counts"]["tracks"] == 1 and pcb["blocked"]


def test_malformed_manifest_and_output_guard(factory):
    f = factory([head(), line()])
    assert main(["parse", str(f), "-o", str(f.parent / "no")]) == 2
    assert not (f.parent / "no").exists()
    f.write_bytes(b"\x80")
    assert main(["validate", str(f)]) == 2
    (f.parent / "second.eprj3").write_bytes(b"{}")
    with pytest.raises(ValueError):
        read_project(f.parent)


def test_invalid_utf8(factory):
    f = factory([head(), pad("a")])
    src = next(f.parent.glob("pcb/*"))
    src.write_bytes(src.read_bytes() + b"|\n\xfe")
    assert analyze(f)["project"]["diagnostics"][0]["source"]["line"] == 3


def test_export_safe(factory, tmp_path):
    text = "</script><script>alert(1)</script>"
    f = factory([head(), line(net=text)])
    r = analyze(f)
    export(r, tmp_path, True)
    assert text not in (tmp_path / "index.html").read_text("utf8")
    assert (
        json.loads((tmp_path / "project.json").read_text("utf8"))["pcbs"][0]["nets"][0][
            "name"
        ]
        == text
    )
