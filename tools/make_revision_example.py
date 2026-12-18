"""构造显式几何的数值回归夹具（兼容嘉立创EDA专业版 4.1.126 直接打开），完整复制后只修改一条取样走线。"""

import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE_PCB = ROOT / "examples/fem/KS-Layers/pcb/K03-dual.epcb2"
TEMPLATE_EPRJ3 = ROOT / "examples/fem/KS-Layers/KS-Layers.eprj3"
CLIENT_ID = "1808f63b895f9abb"
EDIT_VERSION = "4.1.126"
SCH_TS = 1797263072207
PCB_TS = 1797263189303


def _pcb_boilerplate():
    lines = TEMPLATE_PCB.read_text("utf8").splitlines()
    records = []
    for line in lines[2:147]:
        raw = line.removesuffix("|")
        header_s, body_s = raw.split("||", 1)
        header = json.loads(header_s)
        body = json.loads(body_s)
        records.append((header["type"], header.get("id"), body))
    return records


def _dump_line(kind, ticket, ident, body):
    header = {"type": kind, "ticket": ticket}
    if ident is not None:
        header["id"] = ident
    return (
        json.dumps(header, separators=(",", ":"))
        + "||"
        + json.dumps(body, separators=(",", ":"))
    )


def _net_record(name):
    return (
        "NET",
        json.dumps(["NET", name], separators=(",", ":")),
        {
            "netType": None,
            "specialColor": None,
            "retLine": True,
            "differentialName": None,
            "isPositiveNet": False,
            "equalLengthGroupName": None,
        },
    )


def _outline_record(ident, x0, y0, x1, y1):
    return (
        "POLY",
        ident,
        {
            "partitionId": "",
            "groupId": 0,
            "netName": "",
            "layerId": 11,
            "width": 5,
            "path": [x0, y0, "L", x0, y1, x1, y1, x1, y0, x0, y0],
            "locked": False,
            "zIndex": -1,
            "specialColor": None,
            "polyType": "BOARD_OUTLINE",
        },
    )


def _fill_record(ident, net, x0, y0, x1, y1):
    return (
        "FILL",
        ident,
        {
            "partitionId": "",
            "groupId": 0,
            "netName": net,
            "layerId": 1,
            "width": 0.2,
            "fillStyle": "SOLID",
            "path": [[x0, y0, "L", x0, y1, x1, y1, x1, y0, x0, y0]],
            "locked": False,
            "zIndex": -1,
            "isBridgingCopper": False,
            "networkList": [],
            "preNet": "",
            "refs": [None],
            "specialColor": None,
        },
    )


def _pad_record(ident, net, x, y, width, height):
    return (
        "PAD",
        ident,
        {
            "partitionId": "",
            "groupId": 0,
            "netName": net,
            "layerId": 1,
            "num": ident,
            "centerX": x,
            "centerY": y,
            "padAngle": 0,
            "hole": None,
            "defaultPad": {
                "padType": "RECT",
                "width": width,
                "height": height,
                "radius": 0,
            },
            "specialPad": [],
            "padOffsetX": 0,
            "padOffsetY": 0,
            "relativeAngle": None,
            "plated": False,
            "padType": "NORMAL",
            "topSolderExpansion": None,
            "bottomSolderExpansion": None,
            "topPasteExpansion": None,
            "bottomPasteExpansion": None,
            "locked": False,
            "zIndex": -1,
            "connectMode": None,
            "spokeSpace": None,
            "spokeWidth": None,
            "spokeAngle": None,
            "unusedInnerLayers": [],
            "padLen": 0,
            "propagationDelay": 0,
            "attrsMap": {},
        },
    )


def _line_record(ident, net, x0, y0, x1, y1, width):
    return (
        "LINE",
        ident,
        {
            "partitionId": "",
            "groupId": 0,
            "netName": net,
            "layerId": 1,
            "startX": x0,
            "startY": y0,
            "endX": x1,
            "endY": y1,
            "width": width,
            "locked": False,
            "zIndex": -1,
        },
    )


def _silk_record(ident, x, y, text, size=28, stroke=4):
    return (
        "STRING",
        ident,
        {
            "partitionId": "",
            "groupId": 0,
            "layerId": 3,
            "x": x,
            "y": y,
            "text": text,
            "fontFamily": "default",
            "fontSize": size,
            "strokeWidth": stroke,
            "bold": 0,
            "italic": 0,
            "origin": "CENTER_MIDDLE",
            "angle": 0,
            "reverse": False,
            "expansion": 0,
            "mirror": False,
            "locked": False,
            "zIndex": -1,
            "specialColor": None,
        },
    )


def _write_eprj3_project(
    folder,
    project_name,
    board_uuid,
    sch_uuid,
    sheet_uuid,
    pcb_uuid,
    pcb_title,
    design_records,
):
    folder = Path(folder)
    (folder / "pcb").mkdir(parents=True, exist_ok=True)
    sch_dir = folder / "sch/Schematic1"
    sch_dir.mkdir(parents=True, exist_ok=True)

    ecfg_rows = [
        _dump_line(
            "DOCHEAD",
            2,
            None,
            {
                "docType": "SCH",
                "client": CLIENT_ID,
                "uuid": sch_uuid,
                "updateTime": SCH_TS,
                "version": str(SCH_TS),
                "editVersion": EDIT_VERSION,
                "user": {},
            },
        ),
        _dump_line(
            "META",
            2,
            "META",
            {
                "title": "Schematic1",
                "source": "",
                "board": board_uuid,
                "zIndex": None,
            },
        ),
    ]
    (sch_dir / "Schematic1.ecfg").write_text(
        "|\n".join(ecfg_rows) + "|\n", encoding="utf8", newline="\n"
    )

    page_rows = [
        _dump_line(
            "DOCHEAD",
            3,
            None,
            {
                "docType": "SCH_PAGE",
                "client": CLIENT_ID,
                "uuid": sheet_uuid,
                "updateTime": SCH_TS,
                "version": str(SCH_TS),
                "editVersion": EDIT_VERSION,
                "user": {},
            },
        ),
        _dump_line("CANVAS", 1, "CANVAS", {"originX": 0, "originY": 0, "yAxisDirection": "up"}),
        _dump_line(
            "META",
            2,
            "META",
            {"title": "P1", "schematic": sch_uuid, "source": "", "zIndex": 1},
        ),
    ]
    (sch_dir / "P1.esch2").write_text(
        "|\n".join(page_rows) + "|\n", encoding="utf8", newline="\n"
    )

    rows = []
    ticket = 1

    def emit(kind, ident, body):
        nonlocal ticket
        rows.append(_dump_line(kind, ticket, ident, body))
        ticket += 1

    emit(
        "DOCHEAD",
        None,
        {
            "docType": "PCB",
            "client": CLIENT_ID,
            "uuid": pcb_uuid,
            "updateTime": PCB_TS,
            "version": str(PCB_TS),
            "editVersion": EDIT_VERSION,
            "user": {},
        },
    )
    emit(
        "META",
        "META",
        {
            "title": pcb_title,
            "parent": "",
            "source": "",
            "board": board_uuid,
            "zIndex": None,
        },
    )
    for kind, ident, body in _pcb_boilerplate():
        emit(kind, ident, body)
    for kind, ident, body in design_records:
        emit(kind, ident, body)
    (folder / f"pcb/{pcb_title}.epcb2").write_text(
        "|\n".join(rows) + "|\n", encoding="utf8", newline="\n"
    )

    manifest = json.loads(TEMPLATE_EPRJ3.read_text("utf8"))
    manifest["name"] = project_name
    manifest["pcb_count"] = 1
    manifest["profile"]["boards"] = {
        board_uuid: {"uuid": board_uuid, "title": "Board1", "zIndex": 1}
    }
    manifest["profile"]["schematics"] = {
        sch_uuid: {
            "uuid": sch_uuid,
            "name": "Schematic1",
            "board": board_uuid,
            "source": "",
            "version": str(SCH_TS),
            "updateTime": SCH_TS,
        }
    }
    manifest["profile"]["sheets"] = {
        sheet_uuid: {
            "uuid": sheet_uuid,
            "title": "P1",
            "schematic_uuid": sch_uuid,
            "zIndex": 1,
            "source": "",
            "version": str(SCH_TS),
            "updateTime": SCH_TS,
        }
    }
    manifest["profile"]["pcbs"] = {
        pcb_uuid: {
            "uuid": pcb_uuid,
            "title": pcb_title,
            "board": board_uuid,
            "parent_uuid": "",
            "source": "",
            "version": str(PCB_TS),
            "updateTime": PCB_TS,
        }
    }
    manifest["profile"]["panels"] = {}
    (folder / f"{project_name}.eprj3").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf8", newline="\n"
    )


def build_k01_bar(destination):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=False)
    _write_eprj3_project(
        destination,
        project_name="K01-Bar",
        board_uuid="b010000000000010",
        sch_uuid="b010000000000020",
        sheet_uuid="b010000000000030",
        pcb_uuid="b010000000000001",
        pcb_title="K01-bar",
        design_records=[
            _outline_record("BOARD", -100, -200, 200, 100),
            _net_record("RET"),
            _fill_record("RET", "RET", 0, -100, 100, 0),
            _pad_record("IN", "RET", -10, -50, 20, 100),
            _pad_record("OUT", "RET", 110, -50, 20, 100),
            _silk_record("t1", 50, 50, "K01-bar 0.5 mOhm", size=22, stroke=3),
            _silk_record("t2", -55, -50, "IN", size=22, stroke=3),
            _silk_record("t3", 155, -50, "OUT", size=22, stroke=3),
            _silk_record("t4", 50, -150, "100 x 100 mil", size=20, stroke=3),
        ],
    )


def build(destination):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=False)
    before = destination / "before"
    _write_eprj3_project(
        before,
        project_name="revision",
        board_uuid="b020000000000010",
        sch_uuid="b020000000000020",
        sheet_uuid="b020000000000030",
        pcb_uuid="b020000000000001",
        pcb_title="board",
        design_records=[
            _outline_record("BOARD", -150, -300, 750, 600),
            _net_record("X"),
            _net_record("R"),
            _pad_record("Xs", "X", 10, 0, 20, 100),
            _pad_record("Xp", "X", 130, 0, 20, 100),
            _fill_record("src", "X", 0, -50, 140, 50),
            _pad_record("neg", "R", 10, 400, 20, 100),
            _pad_record("out", "R", 70, 400, 20, 100),
            _fill_record("ret", "R", 0, 350, 80, 450),
            _pad_record("sense", "R", 70, 250, 20, 20),
            _line_record("track", "R", 70, 250, 70, 365, 8),
            _silk_record("t1", 300, 540, "KelvinScope / revision", size=34, stroke=4),
            _silk_record("t2", 420, 200, "Rs = 5 mOhm", size=30, stroke=4),
            _silk_record("t3", -55, 0, "Xs", size=26, stroke=3),
            _silk_record("t4", 230, 0, "Xp / S+", size=26, stroke=3),
            _silk_record("t5", -60, 400, "neg", size=26, stroke=3),
            _silk_record("t6", 145, 400, "out", size=26, stroke=3),
            _silk_record("t7", 170, 250, "sense-", size=26, stroke=3),
        ],
    )
    after = shutil.copytree(before, destination / "after")
    edited = after / "pcb/board.epcb2"
    lines = edited.read_text("utf8").split("|\n")
    changed = 0
    for index, row in enumerate(lines):
        if not row:
            continue
        header, body = row.split("||", 1)
        if json.loads(header).get("id") == "track":
            data = json.loads(body)
            data["endX"] = 25
            lines[index] = header + "||" + json.dumps(data, separators=(",", ":"))
            changed += 1
    if changed != 1:
        raise ValueError("预期修改一条走线")
    edited.write_text("|\n".join(lines), encoding="utf8", newline="\n")

    def port(net, ident):
        return {"net": net, "pad": ident, "layer": 1}

    config = {
        "engine": "differential",
        "pcb": "board",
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
        newline="\n",
    )


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("destination", type=Path)
    build(parser.parse_args().destination)
