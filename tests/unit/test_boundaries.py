import pytest
from conftest import head, pad, record, shunt

from kelvinscope.api import analyze


@pytest.mark.parametrize("kind", ["footprint", "pad", "symbol"])
def test_dangling_refs(factory, kind):
    rows = shunt()
    if kind == "footprint":
        rows = rows[4:]
    elif kind == "pad":
        rows.pop()
    else:
        rows.append(
            record("ATTR", "sym", {"parentId": "c", "key": "Symbol", "value": "none"})
        )
    b = analyze(factory(rows))["pcbs"][0]
    assert b["blocked"] == (kind != "symbol")
    assert any(
        x["code"]
        == {
            "footprint": "BAD_PRIMITIVE",
            "pad": "NO_PAD_NET",
            "symbol": "MISSING_SYMBOL",
        }[kind]
        for x in b["diagnostics"]
    )


def test_later_obstacle_and_unknown_version(factory):
    rows = [
        head(),
        record(
            "POUR",
            "p",
            {
                "layerId": 1,
                "netName": "RET",
                "pourType": {"pourType": "SOLID", "fineness": 4},
                "path": [["R", 0, 100, 100, 100, 0, 0]],
            },
        ),
        record(
            "POURED",
            ["POURED", "p"],
            {
                "pourFill": [
                    {
                        "fill": True,
                        "path": [[2, 2, "L", 98, 2, 98, 98, 2, 98, 2, 2]],
                        "strokeWidth": 0,
                    }
                ]
            },
            5,
        ),
    ]
    assert not analyze(factory(rows))["pcbs"][0]["blocked"]
    for bad in [
        rows + [record("VIA", "removed", None, 8)],
        [head().replace("4.1.126", "4.1.128"), *rows[1:]],
        [head().replace("4.1.126", "9.0.0"), *rows[1:]],
    ]:
        b = analyze(factory(bad))["pcbs"][0]
        assert (
            b["blocked"]
            and not b["islands"]
            and any(x["code"] == "BAD_POURED" for x in b["diagnostics"])
        )
    b128 = analyze(factory([head().replace("4.1.126", "4.1.128"), *rows[1:]]))["pcbs"][0]
    assert any(x["code"] == "OTHER_VERSION" for x in b128["diagnostics"])


def test_pad_layer_and_config_target(factory):
    f = factory([head(), pad("P")])
    data = analyze(
        f, {"pcbs": {"p": {"ports": {"in": {"net": "N", "layer": 2, "pad": "P"}}}}}
    )
    assert data["pcbs"][0]["blocked"]
    with pytest.raises(ValueError):
        analyze(f, {"pcbs": {"bad": {}}})


def test_wrong_document_isolated(factory):
    rows = [head(), pad("PD"), head(u="other"), record("UNSUPPORTED", "x", {})]
    boards = analyze(factory(rows, ("p", "other")))["pcbs"]
    assert not boards[0]["blocked"] and boards[1]["blocked"]
    assert boards[0]["pads"][0]["source"]["line"] == 2
