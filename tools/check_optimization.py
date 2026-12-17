"""独立核对正交试片。只读取原 PCB 和已有端口定义，结果写入新目录。"""

import argparse
import csv
import json
from pathlib import Path

import numpy as np
import shapely as sh

from kelvinscope.api import analyze
from kelvinscope.cam import compare, gerber
from kelvinscope.cli import main
from kelvinscope.dc.pickup import copper_domain
from tools.check_response import CARDS

ROOT = Path(__file__).resolve().parents[1]


def coupon_config(name):
    cfg = json.loads((ROOT / "examples/dc/differential.json").read_bytes())
    if name != "dual":
        unit = json.loads((ROOT / f"examples/dc/{name}.json").read_bytes())
        cfg["pcb"] = unit["pcb"]
        cfg["channels"] = cfg["channels"][:1]
        cfg["cases_a"] = [{"A": x} for x in (unit["current_a"], 0, -unit["current_a"])]
    cfg["origins"] = {
        "assumed": "试片正端为原独立焊盘，保持面积均值。负端在实际回流铜上搜索。"
    }
    cfg["optimization"] = {
        "radius_mm": 9,
        "step_mm": 0.5,
        "layers": [1],
        "refine": 4,
        "fixed": {c["name"]: ["plus"] for c in cfg["channels"]},
    }
    return cfg


def check_window(cards=CARDS):
    cfg = json.loads((ROOT / "examples/dc/window.json").read_bytes())
    board = analyze(cards, pcb=cfg["pcb"])["pcbs"][0]
    main_island = max(board["islands"], key=lambda p: p["geometry"].area)
    selected = list(copper_domain(board, main_island, [main_island["layer"]]))
    assert len(selected) == 1 and len(board["islands"]) > len(selected)
    exterior = selected[0]["geometry"]
    assert len(exterior.interiors) > 0
    for ring in exterior.interiors:
        assert not exterior.covers(sh.Polygon(ring).representative_point())
    for i in board["islands"]:
        if i["id"] != main_island["id"]:
            assert not exterior.intersects(i["geometry"])
    return {
        "area_mm2": exterior.area,
        "holes": len(exterior.interiors),
        "excluded": len(board["islands"]) - 1,
    }


def verify(data):
    # 从实际端子几何而非推荐位置读取整边长度与宽度。
    cfg = data["settings"]
    electrodes = data["groups"][0]["electrodes"]

    def shape(idx):
        return sh.from_geojson(json.dumps(electrodes[idx]["geometry"]))

    reference = gerber((CARDS.parent / (cfg["pcb"] + ".GTL")).read_text("utf8"))
    copper = sh.union_all(
        [
            sh.from_geojson(json.dumps(i["geometry"]))
            for i in data["view"]["islands"]
            if i["layer"] == 1
        ]
    )
    diff = compare(copper, reference)
    assert diff["xor_ratio"] < 0.001
    out = []
    for c in data["channels"]:
        neg = shape(c["ports"]["shunt"][1])
        ref = shape(c["ports"]["sink"])
        x0 = neg.bounds[2]
        x1 = ref.bounds[0]
        w = neg.bounds[3] - neg.bounds[1]
        factor = (
            cfg["rho_ohm_m"]
            / (cfg["stackup"][0]["thickness_um"] * 1e-6)
            / w
            / c["ports"]["ohm"]
        )
        cases = cfg["cases_a"]
        result = []
        for point in c["sides"][1]["points"]:
            assert reference.covers(sh.Point(point["xy_mm"]))
            x = point["xy_mm"][0]
            assert x0 < x < x1
            errors = [1000 * (x - x0) * factor * sum(case.values()) for case in cases]
            expected = max(map(abs, errors))
            np.testing.assert_allclose(
                point["best_pair_ma"], expected, rtol=1e-8, atol=1e-7
            )
            result.append(expected)
        assert result
        np.testing.assert_allclose(c["raw_best"]["robust_ma"], min(result), atol=1e-7)
        for q in c["top"]:
            x = q["minus"]["xy_mm"][0]
            metrics = q["metrics"][0]
            np.testing.assert_allclose(
                [r["error_ma"] for r in metrics["cases"]],
                [1000 * (x - x0) * factor * sum(case.values()) for case in cases],
                atol=1e-7,
            )
            for val in metrics["coupling_ma_per_a"]:
                if val is not None:
                    np.testing.assert_allclose(val, 1000 * (x - x0) * factor, atol=1e-7)
        out.append(
            {
                "channel": c["channel"],
                "tested": len(result),
                "cam_xor_ratio": diff["xor_ratio"],
                "minimum_ma": min(result),
                "sheet_gain": factor * (x1 - x0),
            }
        )
    return out


def check_files(folder):
    data = json.loads((folder / "optimization.json").read_bytes())
    html = (folder / "index.html").read_text("utf8")
    assert (
        json.loads(
            html.split('<script type="application/json" id="data">')[1].split(
                "</script>"
            )[0]
        )
        == data
    )
    with (folder / "comparison.csv").open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    with (folder / "candidates.csv").open(encoding="utf-8-sig", newline="") as f:
        pairs = list(csv.DictReader(f))
    expected = 0
    for c in data.get("channels", []):
        expected += (
            len(c["top"]) * len(data["groups"]) * len(data["settings"]["cases_a"])
        )
        for row in [r for r in rows if r["channel"] == c["channel"]]:
            g = int(row["group"]) - 1
            case = int(row["case"]) - 1
            q = c["top"][int(row["rank"]) - 1]
            origin = c["baseline"][g]["cases"][case]
            pred = q["metrics"][g]["cases"][case]
            assert float(row["original_ma"]) == origin["error_ma"]
            assert float(row["error_ma"]) == pred["error_ma"]
            assert float(row["indicated_a"]) == pred["indicated_a"]
            assert row["relative_error_pct"] == (
                ""
                if pred["relative_error_pct"] is None
                else str(pred["relative_error_pct"])
            )
        for pair in [r for r in pairs if r["channel"] == c["channel"]]:
            q = c["top"][int(pair["rank"]) - 1]
            assert float(pair["robust_ma"]) == q["robust_ma"]
            for side in ("plus", "minus"):
                assert [float(pair[f"{side}_{k}_mm"]) for k in "xy"] == q[side]["xy_mm"]
    assert len(rows) == expected
    assert len(pairs) == sum(len(c["top"]) for c in data.get("channels", []))
    return data


def check(folder):
    folder.mkdir(parents=True, exist_ok=False)
    evidence = {}
    for name in ("near", "far", "dual", "open", "unfilled"):
        cfg = coupon_config(name)
        path = folder / f"{name}.json"
        path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), "utf8")
        failed = name in ("open", "unfilled")
        assert main(
            ["optimize", str(CARDS), "--config", str(path), "-o", str(folder / name)]
        ) == int(failed)
        data = check_files(folder / name)
        if failed:
            codes = [x["code"] for x in data["error"]["diagnostics"]]
            assert ("OPEN" if name == "open" else "NO_POURED") in codes
            evidence[name] = codes
        else:
            assert all(
                bool(c["recommended"]) == (name != "near") for c in data["channels"]
            )
            evidence[name] = verify(data)
    evidence["window"] = check_window()
    (folder / "checks.json").write_text(
        json.dumps(evidence, indent=2, ensure_ascii=False), "utf8"
    )
    print(evidence)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("folder", type=Path)
    check(cli.parse_args().folder)
