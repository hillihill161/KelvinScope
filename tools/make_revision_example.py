"""构造显式几何的数值回归夹具，完整复制后只修改一条取样走线。"""

import json
import shutil
from pathlib import Path


def build(destination):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=False)
    before = destination / "before"
    (before / "pcb").mkdir(parents=True)
    rows = []

    def record(kind, ident, data):
        header = {"type": kind, "ticket": 1}
        if ident is not None:
            header["id"] = ident
        rows.append(json.dumps(header) + "||" + json.dumps(data))

    def pad(ident, x, y, net, height=100):
        record(
            "PAD",
            ident,
            {
                "centerX": x,
                "centerY": y,
                "netName": net,
                "layerId": 1,
                "num": ident,
                "padAngle": 0,
                "plated": False,
                "hole": None,
                "defaultPad": {"padType": "RECT", "width": 20, "height": height},
            },
        )

    def fill(ident, path, net):
        record(
            "FILL",
            ident,
            {
                "layerId": 1,
                "netName": net,
                "fillStyle": "SOLID",
                "path": path,
            },
        )

    record(
        "DOCHEAD",
        None,
        {
            "docType": "PCB",
            "uuid": "p",
            "client": "synthetic-regression",
            "editVersion": "4.1.126",
        },
    )
    record("BOARD", "BOARD", {"path": [["R", -150, 600, 900, 900, 0, 0]]})
    pad("Xs", 10, 0, "X")
    pad("Xp", 130, 0, "X")
    fill("src", [["R", 0, 50, 140, 100, 0, 0]], "X")
    pad("neg", 10, 400, "R")
    pad("out", 70, 400, "R")
    fill("ret", [["R", 0, 450, 80, 100, 0, 0]], "R")
    pad("sense", 70, 250, "R", 20)
    record(
        "LINE",
        "track",
        {
            "layerId": 1,
            "netName": "R",
            "startX": 70,
            "startY": 250,
            "endX": 70,
            "endY": 365,
            "width": 8,
        },
    )
    (before / "revision.eprj3").write_text(
        json.dumps(
            {
                "format": "folder",
                "profile": {"pcbs": {"p": {"title": "P"}}},
            },
            indent=2,
        )
        + "\n",
        encoding="utf8",
    )
    file = before / "pcb/board.epcb2"
    file.write_text("|\n".join(rows), encoding="utf8")
    after = shutil.copytree(before, destination / "after")
    edited = after / "pcb/board.epcb2"
    lines = edited.read_text("utf8").split("|\n")
    changed = 0
    for index, row in enumerate(lines):
        header, body = row.split("||", 1)
        if json.loads(header).get("id") == "track":
            data = json.loads(body)
            data["endX"] = 25
            lines[index] = header + "||" + json.dumps(data)
            changed += 1
    if changed != 1:
        raise ValueError("预期修改一条走线")
    edited.write_text("|\n".join(lines), encoding="utf8")

    def port(net, ident):
        return {"net": net, "pad": ident, "layer": 1}

    config = {
        "engine": "differential",
        "pcb": "P",
        "rho_ohm_m": 1.75e-8,
        "stackup": [
            {"layer": 1, "z_mm": 0, "thickness_um": 35},
            {"layer": 2, "z_mm": 1.5, "thickness_um": 35},
        ],
        "steps_mm": [0.25, 0.15, 0.1],
        "channels": [
            {
                "name": "X",
                "sources": [dict(port("X", "Xs"), weight=1)],
                "sink": port("R", "out"),
                "shunt_in": port("X", "Xp"),
                "shunt_out": port("R", "neg"),
                "ohm": 0.005,
                "direction": 1,
                "polarity": 1,
                "sense_plus": port("X", "Xp"),
                "sense_minus": port("R", "sense"),
            }
        ],
        "cases_a": [{"X": value} for value in (0, 5, -5)],
        "optimization": {"fixed": {"X": ["plus"]}, "step_mm": 0.32, "radius_mm": 6},
        "origins": {"assumed": "合成单层直流回归夹具，接触及材料均为指定模型参数"},
    }
    (destination / "config.json").write_text(
        json.dumps(config, ensure_ascii=False, indent=2) + "\n",
        encoding="utf8",
    )


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("destination", type=Path)
    build(parser.parse_args().destination)
