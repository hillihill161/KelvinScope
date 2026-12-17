"""实际 eprj3 回归。R02 私有输入沿用阶段 03 本机复验条件。"""

import json
from pathlib import Path

import pytest

from kelvinscope.cli import main
from kelvinscope.dc.model import DCError
from kelvinscope.dc.optimization import optimize_project
from kelvinscope.proof import digest
from tools.check_optimization import (
    check_files,
    coupon_config,
    verify,
)
from tools.public_fixtures import CARDS, ROOT, check_window


@pytest.mark.parametrize("name", ["open", "unfilled"])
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
