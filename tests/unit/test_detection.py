import pytest
from conftest import head, pad, shunt

from kelvinscope.api import analyze
from kelvinscope.detection import ohms


@pytest.mark.parametrize(
    "text,r",
    [
        ("R005", 0.005),
        ("5mΩ", 0.005),
        ("0.005Ω", 0.005),
        ("R010", 0.01),
        ("10mR", 0.01),
        ("0R001", 0.001),
        ("1 MΩ", 1e6),
        ("5.1kΩ", 5100),
        ("5 mOhm", 0.005),
        ("5uF", None),
        ("unknown", None),
        ("0R", 0),
    ],
)
def test_ohms(text, r):
    assert ohms(text) == r


def test_manual(factory):
    f = factory(shunt())
    obj = analyze(f)["pcbs"][0]["shunts"][0]
    assert obj["negative"]["net"] == "GND" and obj["needs_confirmation"]
    spec = {
        "ref": "RS8",
        "ohm": 0.003,
        "positive": {"pad": "2", "net": "GND"},
        "negative": {"pad": "1", "net": "BUS"},
    }
    cfg = {
        "pcbs": {
            "P": {
                "targets": [spec],
                "ports": {"sense": {"ref": "RS8", "pad": "2", "net": "GND"}},
            }
        }
    }
    b = analyze(f, cfg)["pcbs"][0]
    assert not b["blocked"] and b["ports"]["sense"]["num"] == "2"
    assert (
        b["shunts"][0]["resistance_ohm"] == 0.003
        and not b["shunts"][0]["needs_confirmation"]
    )
    assert b["components"][0]["resistance_ohm"] == 0.005
    spec["negative"]["net"] = "OUT"
    assert analyze(f, cfg)["pcbs"][0]["blocked"]


def test_point_port_and_ambiguity(factory):
    f = factory([head(), pad("a", num="1"), pad("b", x=20, num="1")])
    cfg = {
        "pcbs": {"p": {"ports": {"in": {"net": "N", "layer": 1, "xy_mm": [0.05, 0]}}}}
    }
    assert analyze(f, cfg)["pcbs"][0]["ports"]["in"]["islands"] == [0]
    for spec in (
        {"net": "N", "layer": 2, "xy_mm": [0.05, 0]},
        {"net": "N", "pad": "1"},
    ):
        cfg["pcbs"]["p"]["ports"]["bad"] = spec
        assert analyze(f, cfg)["pcbs"][0]["blocked"]
