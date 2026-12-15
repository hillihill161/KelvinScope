"""在七图工程的完整临时副本中，替换第一张图的试验几何，验证弧线与偏孔。"""

import json
from copy import deepcopy


def modify(file):
    rows = file.read_text(encoding="utf8").splitlines()
    template = json.loads(
        next(
            s.split("||")[1].removesuffix("|")
            for s in rows
            if s.startswith('{"type":"PAD"')
        )
    )
    rows = [s for s in rows if not s.startswith(('{"type":"PAD"', '{"type":"FILL"'))]
    rows[-1] = rows[-1].removesuffix("|") + "|"

    def add(t, body):
        k = 5000 + len(rows)
        rows.append(
            json.dumps(
                {"type": t, "ticket": k, "id": f"{k:016x}"}, separators=(",", ":")
            )
            + "||"
            + json.dumps(body, separators=(",", ":"))
            + "|"
        )

    for i, (x, y, angle) in enumerate([(200, 700, 0), (500, 700, 90), (800, 700, 32)]):
        p = deepcopy(template)
        p.update(
            num=str(i + 1),
            centerX=x,
            centerY=y,
            layerId=12,
            padAngle=angle,
            relativeAngle=27,
            hole={"holeType": "SLOT", "width": 48, "height": 18},
            padOffsetX=16,
            padOffsetY=-8,
            defaultPad={"padType": "RECT", "width": 130, "height": 100, "radius": 0},
            plated=True,
        )
        add("PAD", p)
    for x, t, angle in [(100, "DOT", 90), (400, "CENT", -90)]:
        add(
            "ARC",
            {
                "groupId": 0,
                "netName": "RET",
                "layerId": 1,
                "startX": x,
                "startY": 400,
                "endX": x + 170,
                "endY": 400,
                "angle": angle,
                "width": 14,
                "arcType": t,
                "locked": False,
                "zIndex": -1,
            },
        )
    for seq in [["R", 710, 510, 170, 85, 30, 10], ["CIRCLE", 1000, 400, 50]]:
        add(
            "FILL",
            {
                "groupId": 0,
                "netName": "RET",
                "layerId": 1,
                "width": 0.2,
                "fillStyle": "SOLID",
                "path": [seq],
                "locked": False,
                "zIndex": -1,
                "isBridgingCopper": False,
                "networkList": [],
                "refs": [],
            },
        )
    add(
        "FILL",
        {
            "groupId": 0,
            "netName": "RET",
            "layerId": 1,
            "width": 0.2,
            "fillStyle": "SOLID",
            "path": [[400, 190, "L", 500, 190, "CARC", 90, 400, 90, "L", 400, 190]],
            "locked": False,
            "zIndex": -1,
            "isBridgingCopper": False,
            "networkList": [],
            "refs": [],
        },
    )
    file.write_text("\n".join(rows).removesuffix("|"), encoding="utf8", newline="\n")
