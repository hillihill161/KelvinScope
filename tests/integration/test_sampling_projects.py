import json

import numpy as np
import pytest

from kelvinscope.cli import main
from tools.public_fixtures import CARDS, ROOT


def shared(pcb):
    raw = json.loads((ROOT / "examples/dc/dual.json").read_bytes())
    channels = []
    for c in raw["channels"]:
        pos = dict(c["positive"], layer=1)
        neg = dict(c["source"], net=raw["net"], layer=1)
        channels.append(
            {
                "name": c["name"],
                "direction": 1,
                "polarity": 1,
                "ohm": c["ohm"],
                "sources": [dict(pos, weight=1)],
                "shunt_in": pos,
                "shunt_out": neg,
                "sink": dict(raw["sink"], net=raw["net"], layer=1),
                "sense_plus": pos,
                "sense_minus": dict(c["sense_minus"], net=raw["net"], layer=1),
            }
        )
    return {
        "engine": "differential",
        "pcb": pcb,
        "channels": channels,
        "steps_mm": raw["steps_mm"],
        "cases_a": raw["cases_a"],
        "rho_ohm_m": raw["rho_ohm_m"],
        "stackup": [
            {"layer": k, "z_mm": z, "thickness_um": raw["thickness_um"]}
            for k, z in ((1, 0), (2, 1.5))
        ],
    }


@pytest.mark.parametrize(
    "pcb,reason",
    [("K03-dual", None), ("K03-open", "OPEN"), ("K03-unfilled", "NO_POURED")],
)
def test_cli(tmp_path, pcb, reason):
    path = tmp_path / "config.json"
    path.write_text(json.dumps(shared(pcb)), encoding="utf8")
    out = tmp_path / "result"
    rc = main(["solve", str(CARDS), "--config", str(path), "-o", str(out)])
    r = json.loads((out / "dc.json").read_bytes())
    assert (out / "dc.html").is_file()
    if reason:
        assert rc == 1 and r["status"] == "rejected"
        assert reason in str(r["error"]) and "levels" not in r
    else:
        assert rc == 0 and r["status"] == "stable"
        np.testing.assert_allclose(
            r["levels"][-1]["matrix"], [[1.04, 0.04], [0.04, 1.04]], rtol=0.05
        )
