"""独立校验四层夹具，不访问新求解器的剖分或矩阵。"""

import argparse
import hashlib
import json
import math
import subprocess
import sys
import zipfile
from pathlib import Path

import numpy as np
import shapely as sh
from scipy.sparse import coo_matrix
from scipy.sparse.linalg import spsolve

from kelvinscope.api import analyze
from tools.paths import private_root

if __package__:
    from .compare import compare, drills, gerber
else:
    from compare import compare, drills, gerber

ROOT = Path(__file__).resolve().parents[1]
DEST = private_root() / "KelvinScope/outputs/fem"
CASE = ROOT / "examples/fem"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def planar_map(step, feed):
    """归一化四分之一片，单位 mil。右侧反对称零电位，Y 两边绝缘。
    仅顶层左侧为等电位注入，其他层左侧绝缘。端口为左边与一个孔周。
    """
    nx, ny = round(400 / step), round(200 / step)
    x = np.linspace(0, 400, nx + 1)
    y = np.linspace(0, 200, ny + 1)
    xx, yy = np.meshgrid(x, y)
    mask = (xx - 100) ** 2 + (yy - 120) ** 2 <= 8**2
    ids = np.arange(xx.size).reshape(xx.shape)
    # 0 = 截面，1 = 孔，2 = 入口（仅顶层）。
    port_count = 3 if feed else 2
    fixed = np.zeros_like(ids, dtype=bool)
    fixed[:, -1] = True
    ids[:, -1] = 0
    if feed:
        fixed[:, 0] = True
        ids[:, 0] = 2
    ids[mask] = 1
    fixed[mask] = True
    ids[~fixed] = np.arange(port_count, port_count + np.sum(~fixed))

    def links(n, a, b, hole, center_a, center_b):
        left, right = n[:, :-1], n[:, 1:]
        # 相邻节点共用的控制面。边缘半宽，接触孔周时按圆的交点截短路径。
        width = np.full(left.shape, step, dtype=float)
        width[[0, -1], :] *= 0.5
        dist = np.full(left.shape, step, dtype=float)
        cut = hole[:, :-1] ^ hole[:, 1:]
        free_a = np.where(hole[:, :-1], a[:, 1:], a[:, :-1])[cut]
        offset = b[:, :-1][cut] - center_b
        dist[cut] = abs(free_a - center_a) - np.sqrt(64 - offset**2)
        active = left != right
        return left[active], right[active], width[active] / dist[active]

    a, b, g = (
        np.concatenate(pair)
        for pair in zip(
            links(ids, xx, yy, mask, 100, 120),
            links(ids.T, yy.T, xx.T, mask.T, 120, 100),
            strict=True,
        )
    )
    mat = coo_matrix(
        (np.r_[g, g, -g, -g], (np.r_[a, b, a, b], np.r_[a, b, b, a]))
    ).tocsc()
    free = mat[port_count:, port_count:]
    couple = mat[port_count:, 1:port_count].toarray()
    return mat[1:port_count, 1:port_count].toarray() - couple.T @ spsolve(free, couple)


def independent_l4(step):
    # 工况约定外层 35、内层 18 μm，成品孔 16 mil，镀铜 20 μm。材料互不拟合。
    top = planar_map(step, True) * 2000
    inner = planar_map(step, False)[0, 0]
    # 四个孔周电压和一个顶层入口电压。两侧并联、前后串联，镜像后总阻值不变。
    mat = np.diag(
        [
            top[0, 0],
            inner * 18 / 35 * 2000,
            inner * 18 / 35 * 2000,
            inner * 2000,
            top[1, 1],
        ]
    )
    mat[0, 4] = mat[4, 0] = top[0, 1]
    area = math.pi * ((0.4064 / 2 + 0.020) ** 2 - (0.4064 / 2) ** 2)
    for i, length in enumerate((0.2, 1.15, 0.2)):
        mat[i : i + 2, i : i + 2] += (
            np.array([[1.0, -1], [-1, 1.0]]) * area / (1.75e-5 * length)
        )
    volts = np.linalg.solve(mat, [0, 0, 0, 0, 5])
    other = (
        volts[1:4] * [inner * 18 / 35 * 2000, inner * 18 / 35 * 2000, inner * 2000] * 2
    )
    return {
        "step_mil": step,
        "r_ohm": float(volts[-1] / 5),
        "layer_a": [float(10 - sum(other)), *other.tolist()],
    }


def check_geometry():
    board = analyze(CASE / "KS-Layers", pcb="L4-Test")["pcbs"][0]
    target = DEST / "evidence/L4-Gerber.zip"
    ed = json.loads((DEST / "evidence/editor.json").read_bytes())
    require(board["uuid"] == ed["id"], "编辑器目标不一致")
    require(board["counts"]["vias"] == ed["counts"]["Via"] == 4, "过孔数不符")
    require(set(ed["nets"]) == {n["name"] for n in board["nets"]}, "编辑器网络不符")
    results = {}
    with zipfile.ZipFile(target) as z:
        require(z.testzip() is None, "Gerber ZIP 损坏")
        cuts = drills(z.read("Drill_PTH_Through.DRL").decode())
        require(len(cuts) == 4, "钻孔数异常")
        for g in cuts:
            require(abs(g.bounds[2] - g.bounds[0] - 0.4064) < 1e-6, "孔径不符")
        require(
            sorted((round(g.centroid.x, 5), round(g.centroid.y, 5)) for g in cuts)
            == [(7.62, 10.668), (7.62, 14.732), (22.86, 10.668), (22.86, 14.732)],
            "孔位不符",
        )
        for layer, name in zip(
            board["stack"],
            ["TopLayer.GTL", "InnerLayer1.G1", "InnerLayer2.G2", "BottomLayer.GBL"],
            strict=True,
        ):
            ref = gerber(z.read("Gerber_" + name).decode()).difference(
                sh.union_all(cuts)
            )
            copper = sh.union_all(
                [i["geometry"] for i in board["islands"] if i["layer"] == layer]
            )
            results[name] = compare(copper, ref)
            require(results[name]["xor_ratio"] < 0.001, "铜层对照超差")
    return results


def verify(folder=DEST):
    checks = {"geometry": check_geometry()}
    for key in ("l4", "curve", "diagonal", "bend", "555"):
        result = json.loads((folder / key / "dc.json").read_bytes())
        source = (
            CASE / "KS-Layers"
            if key != "555"
            else next((private_root() / "outputs/EDA-test").glob("ICE-BREATH-*"))
        )
        for name, digest in result["input"]["sha256"].items():
            require(
                hashlib.sha256((source / name).read_bytes()).hexdigest() == digest,
                "输入哈希不符",
            )
        require(
            hashlib.sha256((CASE / (key + ".json")).read_bytes()).hexdigest()
            == result["config_sha256"],
            "工况哈希不符",
        )
        require(
            result["status"] == "stable" and len(result["levels"]) >= 3, "加密未通过"
        )
        for lev in result["levels"]:
            require(
                max(
                    lev[k]
                    for k in (
                        "power_relative_error",
                        "max_kcl_per_a",
                        "imbalance_per_a",
                    )
                )
                < 1e-8,
                "守恒异常",
            )
            require(
                abs(
                    sum(r["power_w"] for r in lev["layers"])
                    + lev["barrel_power_w"]
                    - lev["copper_power_w"]
                )
                < 1e-9,
                "损耗不闭合",
            )
            require(
                abs(
                    lev["copper_power_w"]
                    - lev["drop_v"] * result["settings"]["current_a"]
                )
                < 1e-9,
                "输入功率不符",
            )
        fine = result["levels"][-1]
        check = checks[key] = {
            "r_ohm": fine["r_ohm"],
            "relative_change": fine["relative_change"],
        }
        if key == "l4":
            values = [independent_l4(h) for h in (4, 2, 1)]
            reference = values[-1]
            error = abs(fine["r_ohm"] / reference["r_ohm"] - 1)
            amps = [x["section_a"] for x in fine["layers"]]
            distribution = (
                max(abs(x - y) for x, y in zip(amps, reference["layer_a"], strict=True))
                / 10
            )
            require(error < 0.01 and distribution < 0.01, "独立方格网络对照超差")
            require(
                abs(sum(amps) - 10) < 1e-8 and len(fine["barrels"]) == 12,
                "层电流或孔段数异常",
            )
            check.update(
                grid=values,
                r_error=error,
                plane_currents=amps,
                max_difference_per_a=distribution,
            )
        elif key in ("diagonal", "curve"):
            theory = 0.0005 * (6 if key == "diagonal" else (math.pi / 2) / math.log(2))
            errors = [abs(l["r_ohm"] / theory - 1) for l in result["levels"]]
            require(max(errors) < 0.01, "几何解析解超差")
            check.update(analytical_ohm=theory, relative_errors=errors)
    return checks


def overview(folder, checks):
    template = Path(__file__).with_name("fem_overview.html").read_text("utf8")
    rows = []
    for key, name, criterion in (
        ("l4", "四层并联铜面", "四层 Gerber 与独立电阻网络"),
        ("curve", "四分之一圆环", "圆环扇区解析解"),
        ("diagonal", "斜铜条", "旋转直条解析解"),
        ("bend", "直线与圆弧走线", "制造层几何与守恒"),
        ("555", "555 地网", "真实双层文件，材料假设"),
    ):
        info = checks[key]
        rows.append(
            f'<tr><td><a href="{key}/dc.html">{name} ↗</a></td>'
            f"<td>{info['r_ohm'] * 1000:.7g}</td><td>{info['relative_change']:.4%}</td>"
            f'<td>{criterion}</td><td><a href="{key}/convergence.csv">CSV</a> · <a href="{key}/dc.json">JSON</a></td></tr>'
        )
    amps = checks["l4"]["plane_currents"]
    bars = "".join(
        f'<div><b>{label}</b><span><i style="width:{v * 10:.4f}%"></i></span><strong>{v:.4f} A</strong></div>'
        for label, v in zip(
            ["顶层 L1", "内层 L15", "内层 L16", "底层 L2"], amps, strict=True
        )
    )
    text = (
        template.replace("@ROWS@", "".join(rows))
        .replace("@BARS@", bars)
        .replace("@R@", f"{checks['l4']['r_ohm'] * 1000:.7g}")
        .replace("@GAP@", f"{checks['l4']['r_error']:.4%}")
    )
    (folder / "index.html").write_text(text, "utf8")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--results", type=Path, default=DEST)
    p.add_argument("--rerun", action="store_true")
    args = p.parse_args()
    folder = args.results.resolve()
    require(
        not folder.is_relative_to(CASE.resolve())
        and not folder.is_relative_to((private_root() / "outputs/EDA-test").resolve()),
        "不能写入输入工程",
    )
    if args.rerun:
        folder.mkdir(exist_ok=False, parents=True)
        for key in ("l4", "curve", "diagonal", "bend", "555"):
            source = (
                CASE / "KS-Layers"
                if key != "555"
                else next((private_root() / "outputs/EDA-test").glob("ICE-BREATH-*"))
            )
            cmd = [
                sys.executable,
                "-B",
                "-X",
                "utf8",
                "-m",
                "kelvinscope.cli",
                "solve",
                str(source),
                "--config",
                str(CASE / (key + ".json")),
                "--output",
                str(folder / key),
            ]
            result = subprocess.run(
                cmd, check=False, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
            )
            (folder / f"{key}.log").write_bytes(result.stdout)
            require(result.returncode == 0, key + " 复跑有异常，请查阅对应日志")
    checks = verify(folder)
    summary = json.dumps(checks, ensure_ascii=False, indent=2)
    (folder / "evidence").mkdir(exist_ok=True)
    (folder / "evidence/independent.json").write_text(summary, encoding="utf8")
    overview(folder, checks)
    print(summary)
    print(
        "PASS independent geometry, vertical barrel ladder, plane currents, analytical strips and KCL"
    )


if __name__ == "__main__":
    main()
