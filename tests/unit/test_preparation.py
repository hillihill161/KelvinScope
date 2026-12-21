"""通过实际解析和物理连通路径核验摘要。凭据夹具仅模拟复验输入。"""

import json
from pathlib import Path

import pytest
from conftest import head, pad, record
from test_reconstruction import project_rows, reference

from kelvinscope.api import analyze
from kelvinscope.gui.preflight import check_ports
from kelvinscope.gui.preparation import summarize
from kelvinscope.gui.service import read
from kelvinscope.proof import digest

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"


def records(**kwargs):
    return project_rows(**kwargs) + [
        record("BOARD", "outline", {"path": [["R", -10, 110, 120, 120, 0, 0]]})
    ]


def board_at(entry, proof=None):
    data = analyze(entry, pour_proof=proof, review_connectivity=True)
    b = data["pcbs"][0]
    b["input_sha256"] = digest(data["project"]["files"])
    return b


def proof_fixture(entry, tmp_path, regions):
    _, proof = reference(entry)
    proof["layers"]["1"].update(regions=regions, cam_regions=regions)
    proof["checksum"] = digest(proof)
    path = tmp_path / "test-proof.json"
    path.write_text(json.dumps(proof), encoding="utf8")
    return path


def opened(b):
    result = summarize(b)
    assert result["status"] == "已阻断"
    assert all(
        all(r[k] for k in ("subject", "evidence", "location", "action"))
        for r in result["items"]
    )
    return next(r for r in result["items"] if r["subject"].startswith("OPEN ·"))


@pytest.mark.parametrize("inside", [2, 4])
def test_counterfactual_open_does_not_supply_copper(
    factory, tmp_path, monkeypatch, inside
):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "empty"))
    entry = factory(records(inside=inside))
    before = analyze(entry)["pcbs"][0]
    b = board_at(entry)
    row = opened(b)
    assert row["status"] == "NEEDS_REVIEW" and "衍生 OPEN" in row["evidence"]
    assert "真实物理断路" not in row["evidence"] and "edge" in row["evidence"]
    assert "隔离副本" in row["action"] and "制造层复验" in row["action"]
    assert b["blocked"] and not b["pour_checks"][0]["accepted"]
    assert all(p["type"] != "POURED" for p in b["primitives"])
    assert b["diagnostics"] == before["diagnostics"] and b["nets"] == before["nets"]
    assert b["counts"]["regions"] == before["counts"]["regions"] == 2
    # 唯一变量为同一输入绑定的夹具凭据。原始 OPEN 在复验分支消失。
    after = board_at(entry, proof_fixture(entry, tmp_path, 1))
    assert not after["blocked"] and after["counts"]["regions"] == 1
    assert not any(d["code"] == "OPEN" for d in after["diagnostics"])


@pytest.mark.parametrize("bridge", [False, True])
def test_pours_on_different_layers_require_physical_link(
    factory, tmp_path, monkeypatch, bridge
):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "empty"))
    rows = records()
    rows[2] = pad("p2", 80, 40, layer=2)
    rows.extend(
        [
            rows[3].replace("edge", "bottom").replace('"layerId": 1', '"layerId": 2'),
            rows[4].replace("edge", "bottom"),
        ]
    )
    if bridge:
        rows.append(
            record(
                "VIA",
                "bridge",
                {
                    "netName": "N",
                    "viaType": "NORMAL",
                    "centerX": 50,
                    "centerY": 50,
                    "holeDiameter": 8,
                    "viaDiameter": 16,
                },
            )
        )
    entry = factory(rows)
    b = board_at(entry)
    before = analyze(entry)["pcbs"][0]
    row = opened(b)
    assert ("衍生 OPEN" in row["evidence"]) == bridge
    assert row["status"] == "NEEDS_REVIEW"
    assert b["pads"] == before["pads"] and b["vias"] == before["vias"]
    assert b["diagnostics"] == before["diagnostics"] and b["links"] == before["links"]


def test_verified_break_retains_gap_and_board_identity(factory, tmp_path):
    entry = factory(records(inside=55))
    b = board_at(entry, proof_fixture(entry, tmp_path, 2))
    assert b["blocked"] and b["pour_checks"][0]["accepted"]
    row = opened(b)
    assert row["status"] == "BLOCKED" and "真实物理断路" in row["evidence"]
    assert all(
        token in row["location"] for token in ("p1", "p2", "缺口", "random.epcb2")
    )
    b["pour_proof"]["input_sha256"] = "different"
    assert opened(b)["status"] == "NEEDS_REVIEW"


@pytest.mark.parametrize(
    "fault",
    [
        "one_side",
        "split",
        "wrong_layer",
        "short",
        "invalid",
        "missing",
        "no_trace",
        "ambiguous",
        "version",
    ],
)
def test_same_net_or_proof_label_alone_cannot_explain_open(
    factory, tmp_path, monkeypatch, fault
):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "empty"))
    rows = records(inside=55 if fault == "one_side" else 4, invalid=fault == "invalid")
    if fault == "split":
        rows[4] = record(
            "POURED",
            ["POURED", "edge"],
            {
                "pourFill": [
                    {
                        "fill": True,
                        "strokeWidth": 0,
                        "path": [
                            [4, 4, "L", 35, 4, 35, 96, 4, 96, 4, 4],
                            [65, 4, "L", 96, 4, 96, 96, 65, 96, 65, 4],
                        ],
                    }
                ]
            },
            5,
        )
    elif fault == "wrong_layer":
        rows[2] = pad("p2", 80, 40, layer=2)
    elif fault == "short":
        rows.append(pad("other", 50, 60, n="other"))
    elif fault == "missing":
        rows.pop(4)
    elif fault == "ambiguous":
        rows[3] = rows[3].replace("0, 100, 100, 100", "0, 1100, 1100, 1100")
    elif fault == "version":
        rows[0] = head().replace("4.1.126", "4.1.128")
    b = board_at(factory(rows))
    if fault == "no_trace":
        b.pop("open_review")
    b["diagnostics"].append(
        {"level": "info", "code": "VERIFIED_POURS", "source": {"doc": "other"}}
    )
    row = opened(b)
    assert row["status"] == "NEEDS_REVIEW" and "证据不足" in row["evidence"]
    if fault == "missing":
        assert any("缺失铜面" in r["subject"] for r in summarize(b)["items"])
    if fault == "version":
        assert any("4.1.128" in r["evidence"] for r in summarize(b)["items"])


def test_confirmed_case_and_stage_precedence():
    b = board_at(EXAMPLES / "fem/K01-Bar")
    config = read(EXAMPLES / "dc/bar.json")
    port_result = check_ports(b, config)

    def summary(**kwargs):
        return summarize(
            b, state={"confirmed": True, "config": config}, ports=port_result, **kwargs
        )["status"]

    assert summary() == "可继续计算"
    assert summarize(b)["status"] == "需确认"
    assert summary(results={"solve": {"status": "review"}}) == "需确认"
    assert summary(results={"optimize": {"status": "NEEDS_REVIEW"}}) == "需确认"
    assert summary(results={"solve": {"status": "BLOCKED"}}) == "已阻断"
    b["stages"] = {"A": "PASS", "C": "WARN", "D": "NEEDS_REVIEW", "E": "PASS"}
    assert summary() == "需确认"
    b["stages"]["B"] = "BLOCKED"
    assert summary() == "已阻断"
    del b["stages"]
    b["blocked"] = True
    assert summary() == "已阻断"


def test_controlled_ks_layers_distinguishes_unfilled_from_physical_open():
    entry = EXAMPLES / "fem/KS-Layers"
    rows = {}
    for name in ("K03-unfilled", "K03-open"):
        data = analyze(entry, pcb=name, review_connectivity=True)
        board = data["pcbs"][0]
        board["input_sha256"] = digest(data["project"]["files"])
        rows[name] = next(
            row for row in summarize(board)["items"] if row["subject"].startswith("OPEN ·")
        )
    assert rows["K03-unfilled"]["status"] == "NEEDS_REVIEW"
    assert "真实物理断路" not in rows["K03-unfilled"]["evidence"]
    assert rows["K03-open"]["status"] == "BLOCKED"
    assert "真实物理断路" in rows["K03-open"]["evidence"]
    assert "缺口定位" in rows["K03-open"]["action"]
    unfilled = analyze(entry, pcb="K03-unfilled", review_connectivity=True)
    unfilled["pcbs"][0]["input_sha256"] = digest(unfilled["project"]["files"])
    credential = next(
        row
        for row in summarize(unfilled["pcbs"][0])["items"]
        if row["subject"].startswith("缺失铜面 ·")
    )
    assert "隔离副本" in credential["action"] and "制造层复验" in credential["action"]
