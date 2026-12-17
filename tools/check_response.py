"""阶段 02 独立验算。只从试片 Gerber、配置和本次 CLI 导出读取数据。"""

import argparse
import hashlib
import html
import json
from pathlib import Path

import numpy as np
import shapely as sh
from gerbonara import GerberFile
from shapely.geometry import shape

from kelvinscope.cam import compare, gerber
from kelvinscope.cli import main as cli
from tools.paths import private_root

ROOT = Path(__file__).resolve().parents[1]
CARDS = private_root() / "outputs/EDA-test/KelvinScope/ICE-KelvinScope-2752C"


def lumped(ohms, shared, directions, currents):
    """节点为各独立输入和公共汇合点，远端接地。稠密节点方程，不使用网格或响应矩阵。"""
    n = len(ohms)
    g = np.zeros((n + 1, n + 1))
    for k, r in enumerate(ohms):
        g[k, k] = 1 / r
        g[k, n] = g[n, k] = -1 / r
        g[n, n] += 1 / r
    g[n, n] += 1 / shared
    injections = np.asarray(currents) * directions
    volts = np.linalg.solve(g, np.append(injections, 0.0))
    return volts[:-1] * directions / ohms


def verify(data, shared):
    settings = data["settings"]
    ohms = np.array([ch["ohm"] for ch in settings["channels"]])
    directions = np.array([ch["direction"] for ch in settings["channels"]])
    reference = np.column_stack(
        [lumped(ohms, shared, directions, x) for x in np.eye(len(ohms))]
    )
    mask = (reference != 0) & ~np.eye(len(ohms), dtype=bool)
    assert mask.any()
    assert data["status"] == "stable" and len(data["levels"]) >= 3
    comparisons = []
    for level in data["levels"]:
        m = np.asarray(level["matrix"])
        reported = np.asarray(level["coupling_ma_per_a"], dtype=float)[mask]
        np.testing.assert_allclose(reported, m[mask] * 1000, rtol=1e-12)
        relative = np.abs(reported / (reference[mask] * 1000) - 1)
        assert relative.max() <= 0.05
        np.testing.assert_allclose(m, reference, rtol=1e-9, atol=1e-12)
        cases = []
        for case in level["cases"]:
            x = np.array(case["actual_a"])
            theory = lumped(ohms, shared, directions, x)
            np.testing.assert_allclose(
                case["indicated_a"], theory, rtol=1e-9, atol=1e-12
            )
            np.testing.assert_allclose(
                case["indicated_a"], m @ x, rtol=1e-9, atol=1e-12
            )
            cases.append(
                {
                    "actual_a": x.tolist(),
                    "theory_a": theory.tolist(),
                    "direct_a": case["indicated_a"],
                    "matrix_a": case["predicted_a"],
                }
            )
        for case in level["units"] + level["cases"]:
            checks = case["checks"]
            x = np.asarray(case["actual_a"])
            net = x @ directions
            power = net**2 * shared + (x**2) @ ohms
            np.testing.assert_allclose(
                checks["source_a"], x * directions, atol=1e-10, rtol=1e-9
            )
            np.testing.assert_allclose(checks["sink_a"], -net, atol=1e-10, rtol=1e-9)
            np.testing.assert_allclose(checks["network_power_w"], power, rtol=1e-9)
            np.testing.assert_allclose(
                checks["copper_power_w"], net**2 * shared, rtol=1e-9, atol=1e-14
            )
            assert all(
                checks[k] <= 1e-8
                for k in ("max_kcl_per_a", "imbalance_per_a", "power_relative_error")
            )
        comparisons.append(
            {
                "step_mm": level["step_mm"],
                "matrix": level["matrix"],
                "coupling_relative_errors": relative.tolist(),
                "cases": cases,
                **{
                    k: level[k]
                    for k in (
                        "cells",
                        "relative_change",
                        "max_kcl_per_a",
                        "power_relative_error",
                        "imbalance_per_a",
                        "max_difference_a",
                    )
                },
            }
        )
    return {"reference": reference.tolist(), "levels": comparisons}


def overview(summary):
    def pair(values):
        return " / ".join(f"{v:.8g}" if v else "0" for v in values)

    sections = []
    for key, title in (("dual", "同向双通道"), ("asymmetric", "不对称阻值与相反方向")):
        result = summary[key]
        levels = result["levels"]
        last = levels[-1]
        worst = max(max(q["coupling_relative_errors"]) for q in levels)
        delta = max(q["max_difference_a"] for q in levels)
        rows = "".join(
            "<tr>"
            + "".join(
                f"<td>{pair(case[k])}</td>"
                for k in ("actual_a", "theory_a", "direct_a", "matrix_a")
            )
            + "</tr>"
            for case in last["cases"]
        )
        sections.append(f"""
        <section><h2><a href="{key}/dc.html">{title} · 查看矩阵与场图 ↗</a></h2>
        <p>分流阻值 {pair(result["ohms_milliohm"])} mΩ，方向 {pair(result["directions"])}。
        末档 B → A 为 {1000 * last["matrix"][0][1]:+.6g} mA/A，
        A → B 为 {1000 * last["matrix"][1][0]:+.6g} mA/A。</p>
        <div><table><thead><tr><th>实际电流</th><th>独立电阻网络</th><th>网格直接求解</th>
        <th>响应矩阵预测</th></tr></thead><tbody>{rows}</tbody></table></div>
        <p>各档最大耦合相对误差 {worst:.3e}（限值 0.05），直接解与预测最大差 {delta:.3e} A。</p>
        <a href="{key}/dc.json">求解 JSON</a>　<a href="{key}/convergence.csv">收敛 CSV</a>
        　<a href="{key}/config.json">工况配置</a></section>""")
    diagnostics = "".join(
        f'<p><a href="{key}/dc.html">{title} ↗</a>　{html.escape(" · ".join(summary[key]["rejected"]))}</p>'
        for key, title in (
            ("open", "断路"),
            ("unfilled", "无有效覆铜"),
            ("bad-port", "跨网误接"),
        )
    )
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1">
    <title>KelvinScope · 双通道独立验算</title>
    <style>
    body{{max-width:920px;margin:36px auto;padding:0 14px;background:#f2f6f7;color:#152c41;
    font:15px/1.7 "Segoe UI","Microsoft YaHei",sans-serif;font-variant-numeric:tabular-nums}}
    section{{background:white;border:1px solid #d7e1e6;padding:18px 22px;margin:16px 0;border-radius:12px}}
    h1,h2{{margin:0}}h1{{font-size:26px}}h2{{font-size:19px}}a{{color:#006b61}}
    div{{overflow:auto}}table{{width:100%;border-collapse:collapse;text-align:right;white-space:nowrap}}
    td,th{{padding:6px 12px;border-bottom:1px solid #d7e1e6}}th{{background:#e7f4f0}}
    </style><h1>KelvinScope · 双通道独立验算</h1>
    <p>受控单层试片 · v{html.escape(summary["version"])} · 各列按 A 路 / B 路排列，电流单位 A。</p>
    <p>顶层 Gerber 中共用铜段长 {summary["length_mm"]:.6g} mm，宽 {summary["width_mm"]:.6g} mm。
    由配置材料算得 {summary["shared_ohm"] * 1000:.6g} mΩ。按此值另建三节点集总网络逐工况求解。
    工程顶铜与制造层不重合面积占比 {summary["dual"]["top"]["xor_ratio"]:.3e}。</p>
    {"".join(sections)}<section><h2>按预期拒算</h2>{diagnostics}</section>
    <p><a href="independent.json">完整验算数据</a>　仅用于指定试片的直流数值复核，未经实板测量。</p></html>"""


def run(folder):
    if not __debug__:
        raise RuntimeError("验算需要启用 Python 断言")
    if folder.resolve().is_relative_to(CARDS.parents[1].resolve()):
        raise ValueError("结果目录不得位于输入工程内")
    folder.mkdir(parents=True, exist_ok=False)
    example = ROOT / "examples/dc/dual.json"
    gtl = CARDS.parent / "K03-dual.GTL"
    text = gtl.read_text("utf8")
    (region,) = [
        obj
        for obj in GerberFile.from_string(text).objects
        if type(obj).__name__ == "Region"
    ]
    (x0, y0), (x1, y1) = region.bounding_box()
    material = json.loads(example.read_bytes())
    shared = (
        (x1 - x0)
        / (y1 - y0)
        * material["rho_ohm_m"]
        / (material["thickness_um"] * 1e-6)
    )
    np.testing.assert_allclose(shared, 0.2e-3, rtol=1e-12)
    summary = {
        "gerber_sha256": hashlib.sha256(gtl.read_bytes()).hexdigest(),
        "length_mm": x1 - x0,
        "width_mm": y1 - y0,
        "shared_ohm": shared,
    }
    for key, reason in (
        ("dual", None),
        ("asymmetric", None),
        ("open", "OPEN"),
        ("unfilled", "NO_POURED"),
        ("bad-port", "PORT"),
    ):
        cfg = json.loads(example.read_bytes())
        if key in ("open", "unfilled"):
            cfg["pcb"] = "K03-" + key
        if key == "bad-port":
            cfg["channels"][0]["sense_plus"] = cfg["channels"][1]["sense_plus"]
        if key == "asymmetric":
            cfg["channels"][1].update(ohm=0.008, direction=-1)
        out = folder / key
        out.mkdir()
        config = out / "config.json"
        if key == "dual":
            config.write_bytes(example.read_bytes())
        else:
            config.write_text(
                json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf8"
            )
        rc = cli(["solve", str(CARDS), "--config", str(config), "-o", str(out)])
        data = json.loads((out / "dc.json").read_bytes())
        assert data["config_sha256"] == hashlib.sha256(config.read_bytes()).hexdigest()
        assert data["settings"] == cfg
        assert rc == int(reason is not None)
        if reason:
            assert (
                data["status"] == "rejected" and not {"field", "levels"} & data.keys()
            )
            error = data["error"]
            codes = [error["code"]] + [d["code"] for d in error.get("diagnostics", [])]
            assert reason in codes
            summary[key] = {"rejected": codes}
        else:
            summary[key] = verify(data, shared)
            summary["version"] = data["version"]
            summary[key]["ohms_milliohm"] = [1000 * ch["ohm"] for ch in cfg["channels"]]
            summary[key]["directions"] = [ch["direction"] for ch in cfg["channels"]]
            model = data["model"]
            copper = sh.union_all(
                [shape(model["geometry"])]
                + [shape(ch["positive_copper"]) for ch in model["channels"]]
            )
            summary[key]["top"] = compare(copper, gerber(text))
            assert summary[key]["top"]["xor_ratio"] < 0.001
        summary[key]["config_sha256"] = data["config_sha256"]
        summary[key]["dc_sha256"] = hashlib.sha256(
            (out / "dc.json").read_bytes()
        ).hexdigest()
        print("PASS", key)
    (folder / "independent.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False),
        encoding="utf8",
    )
    (folder / "index.html").write_text(overview(summary), encoding="utf8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", required=True, type=Path, help="新结果目录")
    run(parser.parse_args().results)
