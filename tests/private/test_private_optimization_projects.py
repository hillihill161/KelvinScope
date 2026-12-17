from tools.paths import private_root

"""实际 eprj3 回归。R02 私有输入沿用阶段 03 本机复验条件。"""

import hashlib
import json
from pathlib import Path

import numpy as np
import pytest
import shapely as sh

from kelvinscope.cli import main
from kelvinscope.dc.model import DCError
from kelvinscope.dc.optimization import optimize_project
from kelvinscope.proof import digest
from tools.check_optimization import (
    CARDS,
    ROOT,
    check_files,
    check_window,
    coupon_config,
    verify,
)


@pytest.mark.parametrize("name", ["near", "far", "dual", "open", "unfilled"])
def test_cli_against_bar(name, tmp_path):
    cfg = coupon_config(name)
    file = tmp_path / "run.json"
    file.write_text(json.dumps(cfg), "utf8")
    out = tmp_path / "run"
    result = main(["optimize", str(CARDS), "--config", str(file), "-o", str(out)])
    data = check_files(out)
    rec = json.loads((out / "recommended.json").read_bytes())
    assert rec["modified_board_result"] is None
    assert rec["config_digest"] == digest(data["settings"])
    if name in ("open", "unfilled"):
        assert result == 1 and data["error"]["code"] == "BLOCKED"
        assert ("OPEN" if name == "open" else "NO_POURED") in str(data["error"])
        assert rec["channels"] == []
        return
    assert result == 0
    assert verify(data)
    for ch, saved in zip(data["channels"], rec["channels"], strict=True):
        assert saved["predicted"] == ch["recommended"]
        if name == "near":
            assert not ch["recommended"] and ch["baseline_ma"] == 0
            assert ch["top"][0]["improvement_pct"] is None
        else:
            q = ch["recommended"]
            assert q and q["improvement_ma"] > q["mesh_ma"]
            assert q["plus"]["kind"] == "保留原焊盘面积均值"
            assert q["minus"]["sources"]
            assert ch["sides"][1]["original"]["kind"] in (
                "中心线入焊盘",
                "取样焊盘中心参考",
            )
    if name == "dual":
        assert data["channels"][0]["baseline"][0]["cases"][1][
            "error_ma"
        ] == pytest.approx(200)
        assert (
            data["channels"][0]["recommended"]["metrics"][0]["coupling_ma_per_a"][1]
            < 40
        )


def test_window_and_guards(tmp_path):
    window = check_window()
    assert window["holes"] and window["excluded"]
    cfg = coupon_config("far")
    with pytest.raises(DCError, match="INPUT_CHANGED"):
        optimize_project(CARDS, dict(cfg, input_sha256="0" * 64))
    file = ROOT / "examples/dc/optimize.json"
    assert main(["optimize", str(CARDS), "--config", str(file), "-o", str(CARDS)]) == 2
    assert (
        main(["optimize", str(CARDS), "--config", str(file), "-o", str(file.parent)])
        == 2
    )
    cfg["optimization"]["allow"] = [
        {"side": "minus", "polygon_mm": [[0, 0], [1, 0], [1, 1], [0, 1]]}
    ]
    cfg["optimization"]["case_labels"] = ["<script>bad</script>", "zero", "negative"]
    path = tmp_path / "empty.json"
    out = tmp_path / "empty"
    path.write_text(json.dumps(cfg), "utf8")
    assert main(["optimize", str(CARDS), "--config", str(path), "-o", str(out)]) == 0
    assert check_files(out)["channels"][0]["top"] == []
    assert "<script>bad</script>" not in (out / "index.html").read_text("utf8")


def read(path: Path):
    return json.loads(path.read_bytes())


def test_private_reference():
    folder = private_root() / "KelvinScope/outputs/stage03/five-questions"
    cfg = read(folder / "config.json")
    alternate = read(folder / "contact.json")
    expected = read(folder / "report.json")
    proof = private_root() / "KelvinScope/outputs/ice015/work-proof.json"
    cfg["optimization"] = {
        "mode": "pad_edge",
        "layers": [1],
        "width_mm": 0.2,
        "step_mm": 0.2,
        "max_move_mm": 4,
        "contacts": {
            "small": {
                c["name"]: {k: c[k]["contact_mm"] for k in ("shunt_in", "shunt_out")}
                for c in alternate["channels"]
            }
        },
    }
    entry = next((private_root() / "FOC_1123_R02").glob("*.eprj3"))
    data = optimize_project(entry, cfg, pour_proof=proof)
    assert data["input"]["sha256"] == expected["input"]["sha256"]
    assert (
        data["input"]["pour_proof"]["sha256"]
        == hashlib.sha256(proof.read_bytes()).hexdigest()
    )
    assert data["board"]["uuid"] == cfg["pcb"]
    for group in data["groups"]:
        assert group["levels"][-1]["components"] == 2
        assert group["checks"]["stable"]
    for ch in data["channels"]:
        chosen = ch["recommended"]
        assert chosen and chosen["margin_ma"] > 0
        assert len(ch["top"]) == 5
        assert all(v["improvement_ma"] > 0 for v in chosen["metrics"])
        assert all(
            all(x in (0, None) for x in v["coupling_ma_per_a"])
            for v in chosen["metrics"]
        )
        for g, metric in enumerate(chosen["metrics"]):
            assert metric["offset_worst_ma"] < ch["baseline"][g]["worst_ma"]
            assert np.isfinite(metric["coarse_ma"])
        for key, side in zip(("plus", "minus"), ch["sides"]):
            q = chosen[key]
            assert q["layer"] == side["terminal"]["layer"]
            assert q["net"] == side["terminal"]["net"]
            assert q["sources"] and q["escape_mm"]
            pt = sh.Point(q["xy_mm"])
            assert pt.distance(side["pad"].boundary) < 1e-8
            for g in data["groups"]:
                assert all(
                    pt.distance(e["geometry"]) > 0.1
                    for e in g["electrodes"]
                    if e["layer"] == q["layer"]
                )
            assert all(i["available"] for i in side["consistency"])
