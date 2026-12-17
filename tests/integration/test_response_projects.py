"""只读 K03 工程回归，独立网络和异常工况均不使用历史求解结果。"""

import csv
import hashlib
import json

import numpy as np
import pytest

from kelvinscope.cli import main
from kelvinscope.dc import DCError, solve_project
from tools.check_response import verify
from tools.public_fixtures import CARDS, ROOT


def example():
    return json.loads((ROOT / "examples/dc/dual.json").read_bytes())


def test_real_response_and_cases():
    cfg = example()
    run = solve_project(next(CARDS.glob("*.eprj3")), cfg)
    assert run["schema"] == "kelvinscope.response.1" and run["input"]["sha256"]
    assert run["order"] == ["A", "B"]
    assert len(run["model"]["terminals"]) == 2
    assert run["model"]["channels"][0]["sense_minus"]["num"] == "KA"
    assert run["model"]["channels"][1]["sense_minus"]["num"] == "K2"
    assert run["model"]["terminals"][0]["source"]["line"] > 0
    verify(run, 0.2e-3)
    for level in run["levels"]:
        np.testing.assert_allclose(
            level["matrix"], [[1.04, 0.04], [0.04, 1.04]], rtol=1e-10
        )
        assert level["gain_error"] == pytest.approx([0.04, 0.04])
        for i, j in ((0, 1), (1, 0)):
            assert level["coupling_ma_per_a"][i][i] is None
            assert level["coupling_ma_per_a"][i][j] == pytest.approx(40)
        for case, expected in zip(
            level["cases"],
            [
                [0, 0],
                [0.2, 5.2],
                [10.4, 0.4],
                [10.6, 5.6],
                [-10.6, -5.6],
                [3.08, -7.67],
                [5, -5],
            ],
            strict=True,
        ):
            assert case["indicated_a"] == pytest.approx(expected, abs=1e-11)
            for reading in case["readings"]:
                x = reading["actual_a"]
                assert reading["absolute_error_a"] == pytest.approx(
                    abs(reading["indicated_a"] - x)
                )
                if x:
                    assert reading["relative_error"] == pytest.approx(
                        reading["error_a"] / x
                    )
                else:
                    assert reading["relative_error"] is None
        zero, cross = level["cases"][:2]
        assert zero["checks"]["network_power_w"] == 0
        assert cross["readings"][0]["copper_v"] == pytest.approx(0.001)
        assert cross["readings"][0]["shunt_v"] == pytest.approx(0)
    field = run["field"]
    for values in field["cases"] + field["units"]:
        assert len(values) == len(field["cells"])
    for a, b in zip(field["cases"][3], field["cases"][4], strict=True):
        if a[1] is None:
            assert a[2] is b[1] is b[2] is None
        else:
            np.testing.assert_allclose(a, -np.asarray(b), atol=1e-10)


def test_unequal_resistors_reverse_and_reorder():
    cfg = example()
    cfg["channels"][1].update(direction=-1, ohm=0.008)
    run = solve_project(CARDS, cfg)
    verify(run, 0.0002)
    m = np.array(run["levels"][-1]["matrix"])
    np.testing.assert_allclose(m, [[1.04, -0.04], [-0.025, 1.025]])
    cfg["channels"].reverse()
    other = solve_project(CARDS, cfg)
    assert other["order"] == ["B", "A"]
    np.testing.assert_allclose(other["levels"][-1]["matrix"], m[::-1, ::-1])
    assert other["levels"][-1]["cases"][1]["indicated_a"] == pytest.approx(
        [5.125, -0.2]
    )


def test_change_probe_and_material():
    cfg = example()
    cfg["channels"][0]["sense_minus"] = {"pad": "K1"}
    cfg["thickness_um"] *= 2
    data = solve_project(CARDS, cfg)
    assert data["status"] == "stable"
    np.testing.assert_allclose(
        data["levels"][-1]["matrix"], [[1, 0], [0.02, 1.02]], atol=1e-12
    )


@pytest.mark.parametrize(
    "name,code", [("K03-open", "OPEN"), ("K03-unfilled", "NO_POURED")]
)
def test_real_refusal(name, code):
    cfg = {**example(), "pcb": name}
    with pytest.raises(DCError, match=code) as caught:
        solve_project(CARDS, cfg)
    detail = caught.value.detail
    assert detail["input"]["sha256"]
    assert any(
        d["code"] == code and d["source"]["line"] > 0 for d in detail["diagnostics"]
    )


def test_cli_reports_and_stale_results(tmp_path):
    def hashes():
        return {
            p: hashlib.sha256(p.read_bytes()).digest()
            for p in CARDS.rglob("*")
            if p.is_file()
        }

    def invoke(settings, destination=tmp_path):
        cfg = tmp_path / "config.json"
        cfg.write_text(json.dumps(settings), encoding="utf8")
        return main(["solve", str(CARDS), "--config", str(cfg), "-o", str(destination)])

    before = hashes()
    cfg = example()
    assert invoke(cfg, CARDS / "unwanted") == 2
    assert invoke(cfg) == 0
    report = json.loads((tmp_path / "dc.json").read_bytes())
    assert report["status"] == "stable"
    assert (
        report["config_sha256"]
        == hashlib.sha256((tmp_path / "config.json").read_bytes()).hexdigest()
    )
    rows = list(csv.DictReader((tmp_path / "convergence.csv").read_text().splitlines()))
    assert len(rows) == 3 and float(rows[-1]["M_1_2"]) == pytest.approx(0.04)
    assert invoke({**cfg, "steps_mm": [0.25]}) == 1
    assert json.loads((tmp_path / "dc.json").read_bytes())["status"] == "review"
    cfg["channels"][0]["sense_plus"] = {"pad": "PB"}
    assert invoke(cfg) == 1
    rejected = json.loads((tmp_path / "dc.json").read_bytes())
    assert rejected["error"]["code"] == "PORT"
    assert rejected["error"]["channel"] == "A"
    assert not rejected.keys() & {"levels", "field"}
    assert len((tmp_path / "convergence.csv").read_text().splitlines()) == 1
    assert '"status":"rejected"' in (tmp_path / "dc.html").read_text("utf8")
    assert invoke({**cfg, "cases_a": []}) == 2
    assert before == hashes()
