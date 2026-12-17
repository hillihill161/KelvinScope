"""在七图的完整副本中构造四层、电弧和斜条校验图。仅供几何与数值回归。"""

import json
import shutil
from pathlib import Path

from tools.paths import private_root

ROOT = Path(__file__).resolve().parents[1]
SRC = private_root() / "outputs/EDA-test/KelvinScope/ICE-KelvinScope-2752C"
DEST = ROOT / "examples/fem/KS-Layers"


def build(dest=DEST):
    if dest.exists():
        raise FileExistsError(dest)
    shutil.copytree(SRC, dest)
    entry = next(dest.glob("*.eprj3"))
    obj = json.loads(entry.read_bytes())
    obj["name"] = dest.name
    for item in obj["profile"]["pcbs"].values():
        if item["title"] == "K01-bar":
            item["title"] = "L4-Test"
    entry = entry.rename(dest / (dest.name + ".eprj3"))
    entry.write_text(
        json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf8", newline="\n"
    )
    file = (dest / "pcb/K01-bar.epcb2").rename(dest / "pcb/L4-Test.epcb2")
    rows = []

    def emit(head, body):
        def dump(o):
            return json.dumps(o, ensure_ascii=False, separators=(",", ":"))

        rows.append(dump(head) + "||" + (dump(body) if body is not None else ""))

    def add(kind, body, parts=None):
        k = 7000 + len(rows)
        ident = (
            f"{k:016x}"
            if not parts
            else json.dumps([kind, *parts], separators=(",", ":"))
        )
        emit({"type": kind, "ticket": k, "id": ident}, body)

    for raw in file.read_text(encoding="utf8").splitlines():
        h, d = raw.split("||", 1)
        h = json.loads(h)
        d = json.loads(d.removesuffix("|") or "null")
        kind = h["type"]
        if kind == "META":
            d["title"] = "L4-Test"
        if kind == "FILL" or kind == "STRING":
            continue
        if kind == "PAD":
            pad = d
            continue
        if kind == "NET":
            net = d
        if kind == "LAYER":
            if d["layerId"] in (15, 16):
                d.update(use=True, show=True)
            if d["layerId"] == 361:
                substrate = d
        if kind == "LAYER_PHYS":
            layer = json.loads(h["id"])[1]
            if layer == 1:
                cu = d
            if layer == 361:
                d.update(thickness=6.7913)
                dielectric = d
        emit(h, d)
    for layer, index in ((15, 2000), (16, 3000)):
        add("LAYER_PHYS", {**cu, "thickness": 0.7087, "zIndex": index}, [layer])
    for n, idx, t in [(362, 2001, 44.5669), (363, 3001, 6.7913)]:
        add(
            "LAYER",
            {**substrate, "layerId": n, "layerName": f"Dielectric{n - 360}"},
            [n],
        )
        add("LAYER_PHYS", {**dielectric, "zIndex": idx, "thickness": t}, [n])
    for label in ("CURVE", "DIAG", "BEND"):
        add("NET", net, [label])
    common = {"groupId": 0, "locked": False, "zIndex": -1}

    def fill(layer, name, seq):
        add(
            "FILL",
            {
                **common,
                "layerId": layer,
                "netName": name,
                "width": 0.2,
                "fillStyle": "SOLID",
                "path": [seq],
                "isBridgingCopper": False,
                "networkList": [],
                "refs": [],
            },
        )

    for layer in (1, 15, 16, 2):
        fill(layer, "RET", [200, 300, "L", 200, 700, 1000, 700, 1000, 300, 200, 300])
    for num, x in (("IN", 175), ("OUT", 1025)):
        add(
            "PAD",
            {
                **pad,
                "num": num,
                "centerX": x,
                "centerY": 500,
                "defaultPad": {**pad["defaultPad"], "height": 400},
            },
        )
    for x in (300, 900):
        for y in (420, 580):
            add(
                "VIA",
                {
                    "groupId": 0,
                    "netName": "RET",
                    "ruleName": "",
                    "centerX": x,
                    "centerY": y,
                    "holeDiameter": 16,
                    "viaDiameter": 36,
                    "viaType": "NORMAL",
                    "locked": False,
                    "topSolderExpansion": None,
                    "bottomSolderExpansion": None,
                    "unusedInnerLayers": [],
                },
            )
    fill(
        1,
        "CURVE",
        [
            500,
            80,
            "ARC",
            90,
            300,
            280,
            "L",
            300,
            180,
            "ARC",
            -90,
            400,
            80,
            "L",
            500,
            80,
        ],
    )
    fill(1, "DIAG", [680, 60, "L", 980, 180, 960, 230, 660, 110, 680, 60])
    for num, x in (("S", 200), ("D", 1000)):
        add(
            "PAD",
            {
                **pad,
                "netName": "BEND",
                "num": num,
                "centerX": x,
                "centerY": 800,
                "defaultPad": {"padType": "ELLIPSE", "width": 70, "height": 70},
            },
        )
    for x, u in ((200, 350), (1000, 850)):
        add(
            "LINE",
            {
                **common,
                "layerId": 1,
                "netName": "BEND",
                "startX": x,
                "startY": 800,
                "endX": u,
                "endY": 870,
                "width": 36,
            },
        )
    add(
        "ARC",
        {
            **common,
            "layerId": 1,
            "netName": "BEND",
            "startX": 350,
            "startY": 870,
            "endX": 850,
            "endY": 870,
            "width": 36,
            "angle": -52,
            "arcType": "DOT",
        },
    )
    file.write_text("|\n".join(rows), encoding="utf8", newline="\n")
    return entry


if __name__ == "__main__":
    print(build())
