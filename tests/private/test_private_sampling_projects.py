from tools.paths import private_root

"""真实输入始终从原始入口读取。网表、凭据和私人工况保存在本机忽略目录。"""

import copy
import json
import shutil
from pathlib import Path

import numpy as np
import pytest

from kelvinscope.api import analyze
from kelvinscope.chains import candidate, identify
from kelvinscope.cli import main
from kelvinscope.dc import DCError, solve_board
from kelvinscope.proof import digest
from tools.check_response import CARDS

ROOT = Path(__file__).resolve().parents[2]
LOCAL = private_root() / "KelvinScope/outputs/stage03"
BOARD = private_root() / "FOC_1123_R02"
PROOF = private_root() / "KelvinScope/outputs/ice015/work-proof.json"


def load(name):
    return json.loads((LOCAL / name).read_bytes())


@pytest.fixture(scope="module")
def real():
    return analyze(next(BOARD.glob("*.eprj3")), pour_proof=PROOF)


def test_editor_to_copper(real):
    first = identify(load("legacy/project.json"), load("old-nets.json"))
    actual = identify(real, load("r02-nets.json"))
    assert not actual["errors"]
    assert "EDITOR_DRC" in {d["code"] for d in first["errors"]}
    assert first["pcb"] != actual["pcb"]
    assert [c["polarity"] for c in first["channels"]] == [-1, 1]
    assert [c["polarity"] for c in actual["channels"]] == [1, 1]
    assert [
        (c["shunt"], c["amp"], c["name"], c["adc"]["ref"], c["adc"]["pad"])
        for c in actual["channels"]
    ] == [("R21", "U3", "MUADC", "U1", "31"), ("R19", "U5", "MWADC", "U1", "30")]
    for c in actual["channels"]:
        assert c["ohm"] == 0.0005
        assert c["amp_part"] == "INA240A2PWR"
        assert c["sense_plus"]["region"] == c["shunt_in"]["region"]
        assert c["sense_minus"]["region"] == c["shunt_out"]["region"]
        assert c["output"]["region"] == c["adc"]["region"]
        assert c["high_rail"] != c["low_rail"]
    assert actual["input_sha256"] == real["pcbs"][0]["pour_proof"]["input_sha256"]
    assert candidate(actual)["channels"] == load("identified.json")["channels"]
    with pytest.raises(ValueError, match="摘要"):
        identify(real, load("old-nets.json"))
    tamper = load("r02-nets.json")
    amp = next(
        p
        for p in tamper["schematic"]["components"].values()
        if p["props"]["Designator"] == "U3"
    )
    amp["pinInfoMap"]["2"]["net"], amp["pinInfoMap"]["3"]["net"] = (
        amp["pinInfoMap"]["3"]["net"],
        amp["pinInfoMap"]["2"]["net"],
    )
    with pytest.raises(ValueError, match="网表与铜面"):
        identify(real, tamper)


def test_actual_multilayer(real):
    cfg = load("config.json")
    assert digest(real["project"]["files"]) == cfg["input_sha256"]
    data = solve_board(real["pcbs"][0], cfg)
    assert data["status"] == "stable"
    assert len(data["levels"]) >= 3
    last = data["levels"][-1]
    assert last["components"] == 2
    assert {p["layer"] for p in data["field"]} == {1, 2}
    assert {x["kind"] for x in last["barrels"]} == {"PTH", "VIA"}
    assert all(
        t["tracks"] and t["pad_entry_mm"] and t["pour_entry_mm"]
        for pair in data["view"]["routes"]
        for t in pair
    )
    for level in data["levels"]:
        assert level["power_relative_error"] <= 1e-8
        assert level["max_kcl_per_a"] <= 1e-8
        assert level["imbalance_per_a"] <= 1e-8
        assert level["matrix"][0][1] == level["matrix"][1][0] == 0
        for sol in level["cases"]:
            assert sol["external_balance_a"] == pytest.approx(-sum(sol["actual_a"]))
            np.testing.assert_allclose(
                sol["indicated_a"], sol["predicted_a"], atol=1e-8
            )
            for i, q in enumerate(sol["readings"]):
                assert q["shunt_a"] == pytest.approx(q["actual_a"], abs=1e-8)
                assert (q["relative_error_pct"] is None) == (q["actual_a"] == 0)
                net = cfg["channels"][i]["shunt_in"]["net"]
                # 上管从底面注入，正端分流焊盘在顶面。独立核对所有孔的层间割集。
                total = sum(
                    w["current_a"]
                    for w, x in zip(sol["via"], level["barrels"], strict=True)
                    if x["net"] == net
                )
                assert total == pytest.approx(-q["actual_a"], abs=1e-8)
    for i, name in enumerate(data["order"]):
        assert last["gain_error_pct"][i] > 0
        for entry in data["sensitivity"].values():
            if entry["scale"]["shunt"] == 2:
                assert entry["gain_error_pct"][i] == pytest.approx(
                    last["gain_error_pct"][i] / 2
                )
            if entry["scale"]["copper"] > 1:
                assert entry["gain_error_pct"][i] < last["gain_error_pct"][i]


def test_revision_lock_and_bad_ports(tmp_path, real):
    folder = shutil.copytree(BOARD, tmp_path / "input")
    entry = next(folder.glob("*.eprj3"))
    entry.write_bytes(entry.read_bytes() + b"\n")
    changed = analyze(entry, pour_proof=PROOF)
    b = changed["pcbs"][0]
    assert b["blocked"] and "BAD_POUR_PROOF" in {d["code"] for d in b["diagnostics"]}
    cfg = load("config.json")
    with pytest.raises(DCError, match="BLOCKED"):
        solve_board(b, cfg)
    for target in ("output", "sense_plus", "sink"):
        wrong = copy.deepcopy(cfg)
        wrong["channels"][0][target] = cfg["channels"][1][target]
        with pytest.raises(DCError, match="OUTPUT|POLARITY|OPEN"):
            solve_board(real["pcbs"][0], wrong)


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
