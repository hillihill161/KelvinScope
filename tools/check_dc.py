"""只读验收。用制造图层和独立的顶点有限元复核导出的直流场。"""

import argparse
import hashlib
import html
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import shapely as sh
from gerbonara import GerberFile
from scipy.sparse import coo_matrix
from scipy.sparse.linalg import spsolve

from tools.paths import private_root

ROOT = Path(__file__).resolve().parents[1]
INPUT = private_root() / "outputs/EDA-test/KelvinScope"
OUTPUT = ROOT / "outputs/dc"
CASES = ("bar", "near", "far", "window", "open", "unfilled")
PROJECT = INPUT / "ICE-KelvinScope-2752C"


def require(test, msg):
    if not test:
        raise ValueError(msg)


def fem_reference(geom, step, sheet_s):
    """均匀正方格等分为两个 P1 三角形，固定左右边电压，以场能量求电阻。"""
    x0, y0, x1, y1 = geom.bounds
    x = np.linspace(x0, x1, round((x1 - x0) / step) + 1)
    y = np.linspace(y0, y1, round((y1 - y0) / step) + 1)
    for px, py in sh.get_coordinates(geom):
        require(
            abs(x - px).min() < 1e-9 and abs(y - py).min() < 1e-9,
            "制造层顶点不在参考网格",
        )
    active = sh.contains_xy(
        geom, (x[:-1] + x[1:]) / 2, (y[1:, None] + y[:-1, None]) / 2
    )
    require(abs(geom.area - active.sum() * step**2) < 1e-8, "参考网格面积异常")
    j, i = np.nonzero(active)
    start = j * len(x) + i
    tri = np.vstack(
        [start[:, None] + ids for ids in ([0, 1, len(x)], [1, len(x) + 1, len(x)])]
    )
    vertices, nodes = np.unique(tri.ravel(), return_inverse=True)
    nodes = nodes.reshape(-1, 3)
    px = x[vertices % len(x)]
    py = y[vertices // len(x)]

    # 每个三角形形函数梯度的分子，面积为 step²/2。
    def diff(q):
        return q[nodes[:, [1, 2, 0]]] - q[nodes[:, [2, 0, 1]]]

    grad = np.stack([diff(py), -diff(px)], axis=-1)
    elem = sheet_s * (grad @ grad.swapaxes(1, 2)) / (2 * step**2)
    indices = (np.repeat(nodes, 3, axis=1).ravel(), np.tile(nodes, (1, 3)).ravel())
    a = coo_matrix((elem.ravel(), indices)).tocsr()
    v = (px == x0).astype(float)
    mask = (px != x0) & (px != x1)
    v[mask] = spsolve(a[mask][:, mask], -(a @ v)[mask])
    energy = float(np.einsum("ij,ijk,ik->", v[nodes], elem, v[nodes]))
    require(energy > 0, "参考能量无效")
    return {
        "step_mm": step,
        "triangles": len(nodes),
        "vertices": len(v),
        "r_ohm": 1 / energy,
    }


def verify(folder=OUTPUT):
    params = json.loads((INPUT / "inputs.json").read_bytes())
    sheet = params["thickness_um"] * 1e-6 / params["rho_ohm_m"]
    hashes = {
        p.relative_to(PROJECT).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in PROJECT.rglob("*")
        if p.suffix in {".eprj3", ".epcb2", ".esch2", ".ecfg"}
    }
    checks = {}
    for key in CASES:
        data = json.loads((folder / key / "dc.json").read_bytes())
        provenance = data.get("input") or data["error"]["input"]
        require(provenance["sha256"] == hashes, f"{key} 输入工程与结果文件不匹配")
        settings = data["settings"]
        config = (ROOT / f"examples/dc/{key}.json").read_bytes()
        require(
            hashlib.sha256(config).hexdigest() == data["config_sha256"]
            and json.loads(config) == settings,
            "配置变更，需重跑",
        )
        snapshot = (
            (folder / key / "dc.html")
            .read_text("utf8")
            .split('<script type="application/json" id="snapshot">')[1]
            .split("</script>")[0]
        )
        require(json.loads(snapshot) == data, f"{key} HTML 数据与 JSON 不一致")
        if key in ("open", "unfilled"):
            codes = {d["code"] for d in data["error"]["diagnostics"]}
            require(
                data["status"] == "rejected"
                and "fields" not in data
                and "levels" not in data,
                "异常输出数值",
            )
            require(("OPEN" if key == "open" else "NO_POURED") in codes, "拒绝原因不符")
            checks[key] = {
                "codes": sorted(codes),
                "gap_mm": next(
                    d["gap_mm"]
                    for d in data["error"]["diagnostics"]
                    if d["code"] == "OPEN"
                ),
            }
            continue
        levels = data["levels"]
        require(len(levels) == 3 and len(data["fields"]) == 3, "缺少三档")
        require(data["status"] in ("verified", "stable"), "网格未通过")
        for l in levels:
            for k in ("max_kcl_per_a", "power_relative_error", "imbalance_per_a"):
                require(l[k] < 1e-8, f"{k} 超差")
        file = INPUT / (settings["pcb"] + ".GTL")
        items = GerberFile.from_string(file.read_text("utf8")).objects
        shapes = [sh.Polygon(i.outline) for i in items if type(i).__name__ == "Region"]
        check = checks[key] = {
            "gtl_sha256": hashlib.sha256(file.read_bytes()).hexdigest()
        }
        if key == "window":
            regions = sorted(
                sh.get_parts(sh.union_all(shapes)), key=lambda p: p.area, reverse=True
            )
            require(
                len(regions) == 2 and len(regions[0].interiors) == 1, "窗口制造层异常"
            )
            main = regions[0]
            require(
                main.symmetric_difference(
                    sh.geometry.shape(data["model"]["geometry"])
                ).area
                < 1e-8,
                "铜面未对齐",
            )
            fem = [fem_reference(main, h, sheet) for h in (0.254, 0.127, 0.0635)]
            gap = abs(levels[-1]["r_ohm"] / fem[-1]["r_ohm"] - 1)
            require(gap < 0.005, "窗口有限元与有限体积结果相差超过 0.5%")
            split = []
            for f in data["fields"]:
                xs = np.asarray(f["x_edges_mm"])
                ys = np.asarray(f["y_edges_mm"])
                row = np.asarray(f["flux_x_a"])[:, np.argmin(abs(xs - main.centroid.x))]
                low = (ys[:-1] + ys[1:]) / 2 < main.centroid.y
                split.append([float(row[low].sum()), float(row[~low].sum())])
                require(
                    np.allclose(split[-1], [0.5, 0.5], rtol=0, atol=1e-8),
                    "对称分流偏离 0.5 A",
                )
            check.update(fem=fem, fine_relative_difference=gap, lower_upper_a=split)
        else:
            require(
                len(shapes) == 1 and shapes[0].equals(shapes[0].envelope),
                "制造层不是矩形",
            )
            x, y, u, v = shapes[0].bounds
            reference = (u - x) / (v - y) / sheet
            err = max(abs(l["r_ohm"] / reference - 1) for l in levels)
            require(err <= (0.02 if key == "bar" else 0.05), "整边解析对照失败")
            check.update(
                length_mm=u - x,
                width_mm=v - y,
                analytical_ohm=reference,
                max_relative_error=err,
            )
            if key == "bar":
                require(
                    [l["cells"] for l in levels] == [400, 1600, 6400], "电极边界未对齐"
                )
                for f in data["fields"]:
                    for i, j, node, voltage, jx, jy in f["cells"]:
                        if node < 2:
                            continue
                        cx = sum(f["x_edges_mm"][i : i + 2]) / 2
                        require(
                            abs(voltage - (u - cx) / (u - x) * reference) < 1e-10,
                            "端口间电位非线性",
                        )
                        require(
                            abs(jy) < 1e-8
                            and abs(jx - 1 / ((v - y) * params["thickness_um"] * 0.001))
                            < 1e-8,
                            "电流密度不均",
                        )
            else:
                (trace,) = [o for o in items if type(o).__name__ == "Line"]
                is_far = trace.x1 > u
                require(is_far if key == "far" else trace.x1 < x, "Gerber 端点不符")
                shunt = params["shunt_mohm"] * 0.001
                expected = params["single_A"] * (1 + reference / shunt if is_far else 1)
                actual = levels[-1]["sampling"]["indicated_a"]
                require(abs(actual - expected) < 1e-8, "取样回路读数不符")
                check.update(reference_a=expected, computed_a=actual)
    return checks


def rerun(folder):
    """拒绝复用已有目录，避免失败时意外使用旧工况快照。"""
    require(not folder.exists(), "重新计算请指定不存在的输出目录")
    folder.mkdir(parents=True)
    for key in CASES:
        command = [
            sys.executable,
            "-B",
            "-X",
            "utf8",
            "-m",
            "kelvinscope.cli",
            "solve",
            str(PROJECT),
            "--config",
            str(ROOT / f"examples/dc/{key}.json"),
            "-o",
            str(folder / key),
        ]
        proc = subprocess.run(
            command, check=False, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
        )
        (folder / f"{key}.log").write_bytes(proc.stdout)
        require(
            proc.returncode == int(key in ("open", "unfilled")),
            f"{key} 退出码异常，查看 {folder / key}.log",
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=Path, default=OUTPUT)
    parser.add_argument(
        "--rerun", action="store_true", help="先在新目录重算，再独立复核"
    )
    args = parser.parse_args()
    folder = args.results.resolve()
    require(not folder.is_relative_to(INPUT.parent.resolve()), "结果必须在原始样例之外")
    if args.rerun:
        rerun(folder)
    results = verify(folder)
    text = json.dumps(results, ensure_ascii=False, indent=2)
    (folder / "evidence").mkdir(exist_ok=True)
    (folder / "evidence/independent.json").write_text(text, encoding="utf8")
    (folder / "index.html").write_text(overview(folder, results), encoding="utf8")
    print(text)
    print("PASS  Gerber / P1 FEM / KCL / 断路与覆铜拒算")


def overview(folder, results):
    data = {key: json.loads((folder / key / "dc.json").read_bytes()) for key in CASES}
    bar = data["bar"]
    fine = bar["levels"][-1]
    gap = results["window"]["fine_relative_difference"]
    readings = [
        data[key]["levels"][-1]["sampling"]["indicated_a"] for key in ("near", "far")
    ]
    kcl = max(r["max_kcl_per_a"] for q in data.values() for r in q.get("levels", []))
    rows = []
    for key, label in zip(
        CASES,
        ("整边铜条", "近端取样", "远端取样", "窗口分流", "回流断路", "未铺铜"),
        strict=True,
    ):
        d = data[key]
        pcb = html.escape(d["settings"]["pcb"])
        if d["status"] == "rejected":
            outcome = "按预期拒绝"
            detail = " · ".join(html.escape(x) for x in results[key]["codes"])
            metrics = ["—"] * 3
        else:
            lev = d["levels"][-1]
            outcome = "复核通过"
            metrics = [
                f"{lev['r_ohm'] * 1000:.7g}",
                f"{lev['drop_v'] * 1000:.6g}",
                f"{lev['max_kcl_per_a']:.2e}",
            ]
            if key == "window":
                detail = f"与有限元相差 {gap:.3%}"
            elif key == "bar":
                detail = f"三档最大误差 {results[key]['max_relative_error']:.2e}"
            else:
                detail = f"读数 {lev['sampling']['indicated_a']:.6g} A"
        row = f'<tr><td><a href="{key}/dc.html">{label} ↗</a><small>{pcb}</small></td>'
        row += "".join(f"<td>{x}</td>" for x in metrics)
        row += f'<td>{outcome}<small>{detail}</small></td><td><a href="{key}/dc.json">JSON</a>'
        if d.get("levels"):
            row += f' · <a href="{key}/convergence.csv">CSV</a>'
        rows.append(row + "</td></tr>")
    template = Path(__file__).with_name("dc_overview.html").read_text("utf8")
    return (
        template.replace("@BAR@", f"{fine['r_ohm'] * 1e3:.6g}")
        .replace("@KCL@", f"{kcl:.2e}")
        .replace("@DELTA@", f"{readings[1] - readings[0]:+.6g}")
        .replace("@VERSION@", html.escape(bar["version"]))
        .replace("@ROWS@", "".join(rows))
    )


if __name__ == "__main__":
    main()
