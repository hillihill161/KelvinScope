"""桌面预检与现有端口模型一致，不调用求解器。"""

import json
from copy import deepcopy
from pathlib import Path

import pytest
from conftest import fill, head, record

from kelvinscope.api import analyze, serialize
from kelvinscope.gui.preflight import check_ports
from kelvinscope.gui.service import cache_ports, compact_board, port_review, read
from kelvinscope.proof import digest

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"


@pytest.mark.parametrize(
    "project,config",
    [
        ("fem/K01-Bar", "dc/bar.json"),
        ("fem/KS-Layers", "dc/dual.json"),
        ("fem/KS-Layers", "fem/l4.json"),
        ("revision/before", "revision/config.json"),
    ],
)
def test_preflight_models_match_temporary_geometry(tmp_path, project, config):
    cfg = read(EXAMPLES / config)
    board = analyze(EXAMPLES / project, pcb=cfg["pcb"])["pcbs"][0]
    expected = check_ports(board, cfg)
    assert expected["status"] == "PASS", expected
    path = tmp_path / "ports.bin"
    cache_ports(board, path)
    display = json.loads(serialize(compact_board(board, tmp_path / "display.bin")))
    assert port_review(display, path, cfg, "主接触") == expected
    assert "geometry" not in display["islands"][0]
    path.write_bytes(path.read_bytes()[:-1])
    assert port_review(display, path, cfg, "主接触")["status"] == "NEEDS_REVIEW"


def test_disconnected_edge_ports_block_even_without_board_open(factory):
    entry = factory(
        [
            head(),
            record("BOARD", "BOARD", {"path": [["R", -10, 110, 320, 120, 0, 0]]}),
            fill("a", [["R", 0, 100, 100, 100, 0, 0]]),
            fill("b", [["R", 200, 100, 100, 100, 0, 0]]),
        ]
    )
    board = analyze(entry)["pcbs"][0]
    assert not board["blocked"]
    cfg = read(EXAMPLES / "dc/bar.json")
    cfg.update(
        pcb="P",
        net="N",
        source={"edge_mm": [[0, 0], [0, 2.54]]},
        sink={"edge_mm": [[7.62, 0], [7.62, 2.54]]},
    )
    fault = check_ports(board, cfg)
    assert (fault["status"], fault["code"]) == ("BLOCKED", "OPEN")
    assert "islands" in fault["location"] and "网络 N" in fault["location"]


def test_selected_contact_and_input_identity_are_rechecked():
    data = analyze(EXAMPLES / "revision/before")
    board = data["pcbs"][0]
    cfg = read(EXAMPLES / "revision/config.json")
    board["input_sha256"] = digest(data["project"]["files"])
    cfg["input_sha256"] = board["input_sha256"]
    cfg["optimization"]["contacts"] = {"超界": {"X": {"shunt_in": [0, 0, 99, 99]}}}
    original = deepcopy(cfg)
    fault = check_ports(board, cfg, "超界")
    assert (fault["status"], fault["code"]) == ("BLOCKED", "PORT")
    assert "通道 X" in fault["location"] and "Xp" in fault["location"]
    assert cfg == original and check_ports(board, cfg)["status"] == "PASS"
    stale = check_ports(board, dict(cfg, input_sha256="stale"))
    assert (stale["status"], stale["code"]) == ("BLOCKED", "INPUT_CHANGED")
    assert check_ports(board, {})["status"] == "NEEDS_REVIEW"
    assert check_ports(dict(board, blocked=True), cfg)["status"] == "BLOCKED"
