"""独立比较 CLI、制造层和 KelvinScope。仅支持样例的正片、毫米与钻孔语法。"""

import hashlib
import json
import math
import shutil
import tempfile
import zipfile
from pathlib import Path

import shapely as sh
from gerbonara import GerberFile

from kelvinscope.api import analyze
from kelvinscope.cam import compare, drills, gerber
from tools.paths import private_root

ROOT = Path(__file__).resolve().parents[1]
DATA = private_root() / "outputs/EDA-test"
SOURCE = next(DATA.glob("ICE-BREATH-*"), None)
TEST = next((DATA / "KelvinScope").glob("ICE-*"), None)
OUT = private_root() / "KelvinScope/outputs/evidence"


def load(name):
    return json.loads((OUT / name).read_bytes())


def shape_svg(a, b):
    def trace(g):
        return " ".join(
            "M" + " ".join(f"{x:.5f},{y:.5f}" for x, y in ring.coords) + "Z"
            for poly in sh.get_parts(g)
            if poly.geom_type == "Polygon"
            for ring in [poly.exterior, *poly.interiors]
        )

    x, y, u, v = a.union(b).bounds
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{x - 1} {-v - 1} {u - x + 2} {v - y + 2}"><rect x="{x - 1}" y="{-v - 1}" width="{u - x + 2}" height="{v - y + 2}" fill="#081625"/><g transform="scale(1 -1)" fill-rule="evenodd"><path d="{trace(a)}" fill="#ee6444"/><path d="{trace(b)}" fill="#3cf2d6" opacity=".7"/></g></svg>'


def check_layers(board, archive, svg=False):
    with zipfile.ZipFile(archive) as z:
        assert z.testzip() is None
        paths = drills(z.read("Drill_PTH_Through.DRL").decode())
        outline = GerberFile.from_string(
            z.read("Gerber_BoardOutlineLayer.GKO").decode()
        )
        border = sh.union_all(
            [sh.LineString([(q.x1, q.y1), (q.x2, q.y2)]) for q in outline.objects]
        )
        assert board["outline"].boundary.hausdorff_distance(border) < 1e-5
        holes = sh.union_all(paths)
        result = {
            "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
            "drills": len(paths),
            "outline_mm": board["size_mm"],
            "drill_area": compare(
                sh.union_all([c["geometry"] for c in board["cuts"]]), holes
            ),
        }
        for k, file in enumerate(["Gerber_TopLayer.GTL", "Gerber_BottomLayer.GBL"], 1):
            text = z.read(file).decode()
            complete = gerber(text).difference(holes)
            copper = sh.union_all(
                [i["geometry"] for i in board["islands"] if i["layer"] == k]
            )
            result[file] = compare(copper, complete)
            if svg:
                (OUT / f"layer-{k}.svg").write_text(
                    shape_svg(copper, complete), encoding="utf8"
                )
            if k == 2:
                segment = text.split("G04 Copper End*")[0] + "M02*"
                reference = gerber(segment)
                cache = next(i for i in board["primitives"] if i["type"] == "POURED")
                result["pour"] = dict(
                    **cache["calibration"], **compare(cache["geometry"], reference)
                )
                if svg:
                    (OUT / "pour.svg").write_text(
                        shape_svg(cache["geometry"], reference), encoding="utf8"
                    )
    return result


def verify_api(b, name):
    ed = load(name + "-eda.json")
    assert b["uuid"] == ed["id"]
    refs = {x["id"]: x["ref"] for x in b["components"]}
    assert refs == {c["PrimitiveId"]: c["Designator"] for c in ed["components"]}
    assert sorted(x["name"] for x in b["nets"] if x["active"]) == sorted(ed["nets"])
    pads = {p["PrimitiveId"]: p for c in ed["components"] for p in c["pads"]}
    assert len(pads) == len(b["pads"])
    error = 0
    angle = 0
    for p in b["pads"]:
        x = pads.pop(p["id"].replace("/", ""))
        assert (p["num"], p["net"]) == (x["PadNumber"], x["Net"])
        assert (
            p["layers"] == [x["Layer"]]
            or x["Layer"] == 12
            and p["layers"] == b["stack"]
        )
        angle = max(angle, abs(math.remainder(p["angle"] - x["Rotation"], 360)))
        error = max(
            error,
            *(abs(q / 0.0254 - x[key]) for q, key in zip(p["center_mm"], ["X", "Y"])),
        )
    assert not pads
    lines = {x["PrimitiveId"]: x for x in ed["lines"]}
    for r in b["primitives"]:
        if r["type"] == "LINE":
            line = lines.pop(r["id"])
            assert r["net"] == line["Net"] and r["layer"] == line["Layer"]
            for a, c in zip(
                ["startX", "startY", "endX", "endY", "width"],
                ["StartX", "StartY", "EndX", "EndY", "LineWidth"],
            ):
                assert abs(r["raw"][a] - line[c]) <= 0.050001, (r["raw"], line)
    assert not lines
    vias = {x["PrimitiveId"]: x for x in ed["vias"]}
    for r in b["vias"]:
        via = vias.pop(r["id"])
        assert r["net"] == via["Net"]
        assert (
            max(
                abs(x / 0.0254 - via[k])
                for x, k in zip(
                    [*r["center_mm"], r["diameter_mm"], r["hole_mm"]],
                    ["X", "Y", "Diameter", "HoleDiameter"],
                )
            )
            <= 0.050001
        )
    assert not vias
    assert [(q["PourPrimitiveId"], q["Layer"], q["count"]) for q in ed["pours"]] == [
        (q["parent"], q["layer"], len(q["raw"]["pourFill"]))
        for q in b["primitives"]
        if q["type"] == "POURED"
    ]
    return {
        "components": len(refs),
        "pads": len(b["pads"]),
        "nets": len(ed["nets"]),
        "lines": len(ed["lines"]),
        "vias": len(ed["vias"]),
        "max_axis_error_mil": error,
        "max_angle_error_deg": angle,
    }


def bottom_case():
    with tempfile.TemporaryDirectory() as tmp:
        target = shutil.copytree(SOURCE, Path(tmp) / SOURCE.name)
        file = next(target.glob("pcb/*.epcb2"))
        rows = file.read_text(encoding="utf8").splitlines()
        for i, row in enumerate(rows):
            if row.startswith('{"type":"COMPONENT"'):
                head, body = row.split("||", 1)
                v = json.loads(body.removesuffix("|"))
                v.update(layerId=2, angle=37)
                rows[i] = (
                    head
                    + "||"
                    + json.dumps(v, ensure_ascii=False, separators=(",", ":"))
                    + "|"
                )
        file.write_text("\n".join(rows), encoding="utf8", newline="\n")
        assert (
            hashlib.sha256(file.read_bytes()).hexdigest()
            == load("bottom-eda.json")["sha256"]
        )
        return analyze(target)["pcbs"][0]


def check_coupon():
    if __package__:
        from .coupon import modify
    else:
        from coupon import modify
    with tempfile.TemporaryDirectory() as tmp:
        target = shutil.copytree(TEST, Path(tmp) / TEST.name)
        file = next(target.glob("pcb/K01*.epcb2"))
        modify(file)
        assert (
            hashlib.sha256(file.read_bytes()).hexdigest()
            == load("coupon-eda.json")["sha256"]
        )
        b = analyze(target, pcb="K01-bar")["pcbs"][0]
    with zipfile.ZipFile(OUT / "coupon-Gerber.zip") as z:
        reference = gerber(z.read("Gerber_TopLayer.GTL").decode())
        cuts = drills(z.read("Drill_PTH_Through.DRL").decode())
    assert len(cuts) == len(b["cuts"]) == 3
    parsed = sh.union_all([p["geometry"] for p in b["primitives"] if p["layer"] == 1])
    return {
        "top": compare(parsed, reference),
        "offset_slots": compare(
            sh.union_all([c["geometry"] for c in b["cuts"]]), sh.union_all(cuts)
        ),
    }


def run(svg=False):
    data = analyze(SOURCE)
    board = data["pcbs"][0]
    assert (
        data["project"]["files"][board["source"]["file"]]
        == load("original-eda.json")["sha256"]
    )
    results = {
        "coupon": check_coupon(),
        "api": verify_api(board, "original"),
        "mirror": verify_api(bottom_case(), "bottom"),
        "live": check_layers(board, OUT / "original-Gerber.zip", svg),
        "archived": check_layers(board, DATA / "Gerber-test.zip"),
        "controlled": {},
    }
    for b in analyze(TEST)["pcbs"]:
        file = TEST.parent / (b["name"] + ".GTL")
        if file.exists():
            results["controlled"][b["name"]] = compare(
                sh.union_all([i["geometry"] for i in b["islands"]]),
                gerber(file.read_text("utf8")),
            )
    return results


def check(results):
    for k in ("api", "mirror"):
        assert (
            results[k]["max_axis_error_mil"] <= 0.050001
            and results[k]["max_angle_error_deg"] < 1e-6
        ), results[k]
    for k in ("live", "archived"):
        r = results[k]
        assert r["drills"] == 29
        for n in (
            "Gerber_TopLayer.GTL",
            "Gerber_BottomLayer.GBL",
            "drill_area",
            "pour",
        ):
            assert r[n]["xor_ratio"] < 0.001, (k, n, r[n])
    assert all(x["xor_ratio"] < 0.001 for x in results["coupon"].values())
    assert len(results["controlled"]) == 5
    assert all(x["xor_ratio"] < 0.001 for x in results["controlled"].values())


if __name__ == "__main__":
    results = run(True)
    report = json.dumps(results, ensure_ascii=False, indent=2)
    print(report)
    (OUT / "comparison.json").write_text(report, encoding="utf8")
    check(results)
    print("PASS")
