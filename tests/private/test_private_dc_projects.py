import csv
import hashlib
import json

import numpy as np
import pytest

from kelvinscope.cli import main
from kelvinscope.dc import DCError, solve_project
from tools.compare import ROOT, SOURCE, TEST


def example(name):
    return json.loads((ROOT / "examples" / "dc" / f"{name}.json").read_bytes())


def test_bar_real():
    r = solve_project(next(TEST.glob("*.eprj3")), example("bar"))
    assert r["status"] == "verified"
    assert r["model"]["resistive_mm2"] == pytest.approx(103.2256)
    assert r["model"]["island_mm2"] == pytest.approx(116.1288)
    assert [q["cells"] for q in r["levels"]] == [400, 1600, 6400]
    for q in r["levels"]:
        assert abs(q["r_ohm"] / 0.002 - 1) <= 0.02
        assert q["max_kcl_per_a"] < 1e-8 and q["imbalance_per_a"] < 1e-8
        assert q["power_relative_error"] < 1e-8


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


def test_non_modelable_real_network():
    cfg = {**example("bar"), "pcb": "PCB1", "net": "GND"}
    with pytest.raises(DCError, match="MULTILAYER"):
        solve_project(SOURCE, cfg)


def test_cli_and_reject_stale_file(tmp_path):
    before = {
        p: hashlib.sha256(p.read_bytes()).digest()
        for p in TEST.rglob("*")
        if p.is_file()
    }

    def run(case, out):
        return main(
            [
                "solve",
                str(TEST),
                "--config",
                str(ROOT / f"examples/dc/{case}.json"),
                "-o",
                str(out),
            ]
        )

    assert run("bar", TEST / "unexpected") == 2
    assert run("bar", tmp_path) == 0
    assert (
        len(
            list(
                csv.DictReader((tmp_path / "convergence.csv").read_text().splitlines())
            )
        )
        == 3
    )
    assert json.loads((tmp_path / "dc.json").read_bytes())["status"] == "verified"
    assert run("open", tmp_path) == 1
    rejected = json.loads((tmp_path / "dc.json").read_bytes())
    assert rejected["status"] == "rejected" and "levels" not in rejected
    assert len((tmp_path / "convergence.csv").read_text().splitlines()) == 1
    assert '"status":"rejected"' in (tmp_path / "dc.html").read_text("utf8")
    assert before == {
        p: hashlib.sha256(p.read_bytes()).digest()
        for p in TEST.rglob("*")
        if p.is_file()
    }
