import json

import numpy as np
import pytest

from kelvinscope.dc import DCError, solve_project
from tools.public_fixtures import ROOT, TEST


def example(name):
    return json.loads((ROOT / "examples" / "dc" / f"{name}.json").read_bytes())


@pytest.mark.parametrize("current", [0, -3.75, 10])
def test_shunt_real(current):
    cases = []
    for name in ("near", "far"):
        s = example(name)
        s["current_a"] = current
        data = solve_project(TEST, s)
        q = data["levels"][-1]
        assert q["r_ohm"] == pytest.approx(0.0002)
        assert q["input_v"] == pytest.approx(0.0052 * current)
        assert q["network_power_w"] == pytest.approx(0.0052 * current**2)
        assert q["copper_power_w"] == pytest.approx(0.0002 * current**2)
        if current == 0:
            assert q["sampling"]["absolute_error_a"] == 0
            assert q["sampling"]["relative_error"] is None
        cases.append(q["sampling"]["indicated_a"])
    assert cases == pytest.approx([current, 1.04 * current], abs=1e-9)


def test_window():
    r = solve_project(TEST, example("window"))
    assert r["status"] == "stable" and r["analytical"] is None
    assert r["model"]["excluded_same_net_islands"] == [1]
    assert r["model"]["resistive_mm2"] == pytest.approx(232.2576)
    for field in r["fields"]:
        x = np.asarray(field["x_edges_mm"])
        i = np.argmin(abs(x - 15.24))
        fx = np.asarray(field["flux_x_a"])
        fy = np.asarray(field["flux_y_a"])
        assert np.max(abs(np.diff(fx, axis=1) + np.diff(fy, axis=0))) < 1e-8
        assert fx[:, i].sum() == pytest.approx(1)
        assert fx[: len(fx) // 2, i].sum() == pytest.approx(0.5)
        assert abs(fy).max() > 0.001
        assert not any(
            10.16 < x[a] < 20.32 and 8.89 < field["y_edges_mm"][b] < 16.51
            for a, b, *_ in field["cells"]
        )


@pytest.mark.parametrize("key,code", [("open", "OPEN"), ("unfilled", "NO_POURED")])
def test_rejection(key, code):
    with pytest.raises(DCError, match=code) as error:
        solve_project(TEST, example(key))
    assert error.value.detail["diagnostics"][0]["source"]["line"] > 0
    assert error.value.detail["input"]["sha256"]
