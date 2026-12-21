"""用实际差分场、确定性扰动和导出文件验证判据。"""

import csv
import json

import pytest
from test_differential import coupon
from test_optimization import setup

from kelvinscope.dc.optimization import (
    Side,
    candidate_stability,
    compare_candidate_orders,
    optimize_board,
)
from kelvinscope.dc.optimization_report import export_optimization


def test_top_k_tracks_reversals_and_membership():
    fine = [8, 6, 2, 1, 5, 3]
    for coarse, first, order in [
        ([8, 6, 2, 1, 5, 7], False, False),
        ([8, 2, 6, 1, 5, 3], False, True),
        ([6, 8, 2, 1, 5, 3], True, True),
        ([8, 6, 2, 1, 3, 5], False, True),
    ]:
        ranking = compare_candidate_orders(coarse, fine)
        assert ranking["coarse_top_k"] == coarse[:5]
        assert ranking["fine_top_k"] == fine[:5]
        assert ranking["top1_changed"] is first and ranking["order_changed"] is order


def test_strict_gain_and_rank_boundaries():
    assert candidate_stability(3, 2, 1)["reliability_status"] == "reliable"
    assert candidate_stability(3, 2, 1, True)["reliability_status"] == "rank_uncertain"
    assert candidate_stability(3, 2, 0)["reliability_status"] == "insufficient_margin"
    for gain in [0, 1, 2]:
        q = candidate_stability(gain, 2, 1, True)
        assert not q["reliable"] and q["reliability_label"] == "当前网格无法可靠区分"
        assert q["grid_to_improvement_ratio"] == (2 / gain if gain else None)


def test_submerged_gain_cannot_be_recommended(factory, monkeypatch):
    sample = Side.sample

    def perturb(self, seeds=None):
        start = len(self.voltages)
        sample(self, seeds)
        if self.key == "plus":
            for voltage in self.voltages[start:]:
                voltage[:, 0, :, 0] += 0.1

    monkeypatch.setattr(Side, "sample", perturb)
    result = optimize_board(coupon(factory), setup())
    assert result["summary"]["predicted"] == result["summary"]["original"]
    for c in result["channels"]:
        g = c["grid_stability"]
        assert 0 < g["predicted_improvement_a"] <= g["grid_fluctuation_a"]
        assert g["status"] == "indistinguishable_from_grid_noise"
        assert c["recommended"] is None and c["reliable_pairs"] == 0
        assert "当前网格无法可靠区分" in c["reason"]
        assert all(not q["reliable"] for q in c["top"])


@pytest.mark.parametrize("adaptive", [False, True])
def test_last_two_targets_by_channel_and_grid(factory, adaptive):
    cfg = setup()
    if adaptive:
        cfg.update(steps_mm=[0.6], adaptive_vertices=[300, 500, 800])
    result = optimize_board(coupon(factory), cfg)
    for i, c in enumerate(result["channels"]):
        g = c["grid_stability"]
        q = c["recommended"]
        assert q and q["reliable"] and q["margin_ma"] > 0
        assert g["status"] == q["reliability_status"]
        assert g["coarse_top_k"][0] == c["mesh_best"]["pair_id"]
        assert g["fine_top_k"] == c["pair_order"][:5]
        assert g["pair_id"] == q["pair_id"]
        assert g["predicted_improvement_a"] == q["improvement_ma"] / 1000
        assert g["grid_fluctuation_a"] == q["mesh_ma"] / 1000
        assert g["grid_to_improvement_ratio"] < 1
        for run, group in zip(result["groups"], g["groups"], strict=True):
            a, b = group["coarse"], group["fine"]
            if adaptive:
                assert [a["adaptive_vertices"], b["adaptive_vertices"]] == [500, 800]
            for level, original in zip([a, b], run["levels"][-2:], strict=True):
                assert level["step_mm"] == original["step_mm"]
                assert level["vertices"] == original["vertices"]
                assert level["baseline"]["response"] == pytest.approx(
                    original["matrix"][i]
                )
            for key in ("baseline", "best"):
                t = g["target_changes"][key]
                delta = [
                    abs(x - y)
                    for x, y in zip(a[key]["response"], b[key]["response"], strict=True)
                ]
                assert t["response_diagonal_max_delta_a_per_a"] == delta[i]
                assert t["response_coupling_max_delta_ma_per_a"] == delta[1 - i] * 1000
                assert t["worst_case_error_delta_ma"] == abs(
                    a[key]["worst_ma"] - b[key]["worst_ma"]
                )
                assert t["sampling_potential_delta_v"] == max(
                    abs(x - y)
                    for x, y in zip(
                        a[key]["measured_v"], b[key]["measured_v"], strict=True
                    )
                )


@pytest.mark.parametrize("empty", [False, True])
def test_grid_json_csv_html_and_desktop_consistency(factory, tmp_path, empty):
    from kelvinscope.gui.results import candidate_row

    cfg = setup()
    if empty:
        cfg["optimization"]["layers"] = [2]
    data = optimize_board(coupon(factory), cfg)
    out = tmp_path / "report"
    export_optimization(data, out)
    page = (out / "index.html").read_text("utf8")
    embedded = json.loads(page.split('id="data">')[1].split("</script>")[0])
    assert embedded == json.loads((out / "optimization.json").read_bytes())
    assert all(
        k in page
        for k in ("网格波动 mA", "接触/偏移余量 mA", "可靠性状态", "grid_stability.csv")
    )
    with (out / "grid_stability.csv").open(encoding="utf-8-sig") as stream:
        grids = list(csv.DictReader(stream))
    with (out / "candidates.csv").open(encoding="utf-8-sig") as stream:
        rows = list(csv.DictReader(stream))
    for i, c in enumerate(embedded["channels"]):
        g = c["grid_stability"]
        for name in ("recommended", "diagnostics"):
            assert (
                json.loads((out / f"{name}.json").read_bytes())["channels"][i][
                    "grid_stability"
                ]
                == g
            )
        assert json.loads(grids[i]["groups"]) == g["groups"]
        assert json.loads(grids[i]["fine_top_k"]) == g["fine_top_k"]
        assert grids[i]["status"] == g["status"]
        if empty:
            assert (
                not rows
                and g["status"] == "no_candidate"
                and g["target_changes"]["best"] is None
            )
            assert g["target_changes"]["baseline"] and g["grid_fluctuation_a"] is None
        for k, q in enumerate(c["top"]):
            record = rows.pop(0)
            display = candidate_row(k, q)
            assert display[1] == record["reliability_label"] == q["reliability_label"]
            for index, key in [(3, "improvement_ma"), (4, "mesh_ma"), (5, "margin_ma")]:
                assert float(record[key]) == q[key]
                assert display[index] == f"{q[key]:.6g}"
            assert (
                float(record["grid_to_improvement_ratio"])
                == q["grid_to_improvement_ratio"]
            )
