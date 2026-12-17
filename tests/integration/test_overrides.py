from kelvinscope.api import analyze
from tools.public_fixtures import TEST


def test_invalid_assumption_does_not_supply_shunt():
    x = analyze(
        TEST,
        {"pcbs": {"K02-far": {"targets": [{"ref": "R1", "ohm": 0.005}]}}},
        pcb="K02-far",
    )["pcbs"][0]
    assert x["blocked"] and not x["shunts"]
    assert any(d["code"] == "BAD_CONFIG" for d in x["diagnostics"])
