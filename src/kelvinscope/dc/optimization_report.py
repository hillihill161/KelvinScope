"""一次性导出独立的离线报告和下一阶段的预测输入。"""

import csv
import io
import sys
from pathlib import Path

from shapely import GEOSException

from .. import __version__
from ..api import _write, serialize
from ..parser import check_output, loads, project_entry
from ..proof import digest
from ..provenance import build_source_summary, source_html
from .model import DCError
from .optimization import SIDES, optimize_project


def tables(data, folder):
    pairs = io.StringIO(newline="")
    rows = io.StringIO(newline="")
    points = io.StringIO(newline="")
    stability = io.StringIO(newline="")
    grid = csv.writer(stability)
    change_fields = (
        "sampling_potential_delta_v",
        "response_matrix_max_delta_a_per_a",
        "response_diagonal_max_delta_a_per_a",
        "response_coupling_max_delta_ma_per_a",
        "worst_case_error_delta_ma",
    )
    summary_fields = (
        "pair_id",
        "status",
        "label",
        "predicted_improvement_a",
        "grid_fluctuation_a",
        "grid_to_improvement_ratio",
        "margin_ma",
        "top1_changed",
        "order_changed",
        "rank_uncertain",
    )
    grid.writerow(
        [
            "channel",
            *summary_fields,
            "coarse_top_k",
            "fine_top_k",
            *[
                f"{target}_{k}"
                for target in ("baseline", "best")
                for k in change_fields
            ],
            "groups",
        ]
    )
    p = csv.writer(pairs)
    r = csv.writer(rows)
    w = csv.writer(points)
    p.writerow(
        [
            "channel",
            "rank",
            "reliable",
            "pair_id",
            "reliability_status",
            "reliability_label",
            "robust_ma",
            "improvement_ma",
            "improvement_pct",
            "predicted_improvement_a",
            "grid_fluctuation_a",
            "margin_ma",
            "grid_to_improvement_ratio",
            "mesh_ma",
            "offset_ma",
            "total_move_mm",
            *[
                f"{s}_{k}"
                for s in SIDES
                for k in ("net", "layer", "x_mm", "y_mm", "move_mm", "source_ids")
            ],
        ]
    )
    w.writerow(
        [
            "channel",
            "side",
            "index",
            "best_pair_ma",
            "net",
            "layer",
            "x_mm",
            "y_mm",
            "move_mm",
            "source_ids",
        ]
    )
    cols = [
        "case",
        "actual_a",
        "ideal_raw_v",
        "plus_v",
        "minus_v",
        "measured_v",
        "indicated_a",
        "error_ma",
        "absolute_error_ma",
        "relative_error_pct",
        "extra_plus_ma",
        "extra_minus_ma",
    ]
    r.writerow(
        [
            "channel",
            "rank",
            "group",
            "contact",
            "label",
            "original_ma",
            "original_indicated_a",
            *cols,
        ]
    )

    def fields(q):
        return [
            q["net"],
            q["layer"],
            *q["xy_mm"],
            q["move_mm"],
            serialize([x["id"] for x in q["sources"]]),
        ]

    for c in data.get("channels", []):
        name = c["channel"]
        summary = c["grid_stability"]
        grid.writerow(
            [
                name,
                *[summary[k] for k in summary_fields],
                serialize(summary["coarse_top_k"]),
                serialize(summary["fine_top_k"]),
                *[
                    (summary["target_changes"][target] or {}).get(k)
                    for target in ("baseline", "best")
                    for k in change_fields
                ],
                serialize(summary["groups"]),
            ]
        )
        for k, s in enumerate(c["sides"]):
            for i, q in enumerate(s["points"]):
                w.writerow([name, SIDES[k], i, q["best_pair_ma"], *fields(q)])
        for i, q in enumerate(c["top"], 1):
            p.writerow(
                [
                    name,
                    i,
                    q["reliable"],
                    q["pair_id"],
                    q["reliability_status"],
                    q["reliability_label"],
                    q["robust_ma"],
                    q["improvement_ma"],
                    q["improvement_pct"],
                    q.get("predicted_improvement_a"),
                    q.get("grid_fluctuation_a"),
                    q.get("margin_ma"),
                    q.get("grid_to_improvement_ratio"),
                    q["mesh_ma"],
                    q["offset_ma"],
                    q["total_move_mm"],
                    *fields(q["plus"]),
                    *fields(q["minus"]),
                ]
            )
            for g, metric in enumerate(q["metrics"]):
                for j, case in enumerate(metric["cases"]):
                    old = c["baseline"][g]["cases"][j]
                    r.writerow(
                        [
                            name,
                            i,
                            g + 1,
                            data["groups"][g]["label"],
                            data["settings"]["optimization"]["case_labels"][j],
                            old["error_ma"],
                            old["indicated_a"],
                            *[case[k] for k in cols],
                        ]
                    )
    for file, buf in (
        ("grid_stability", stability),
        ("candidates", pairs),
        ("comparison", rows),
        ("points", points),
    ):
        _write(folder / (file + ".csv"), "\ufeff" + buf.getvalue())


def export_optimization(data, folder):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    data["config_digest"] = digest(data["settings"])
    info = {
        k: data[k]
        for k in (
            "version",
            "status",
            "config_digest",
            "input",
            "error",
            "scope",
            "board",
            "summary",
            "source_summary",
        )
        if k in data
    }
    rec = dict(
        info,
        schema="kelvinscope.recommended.1",
        settings=data["settings"],
        channels=[],
        modified_board_result=None,
    )
    diag = dict(
        info,
        groups=data.get("groups", []),
        channels=[],
        diagnostics=data.get("diagnostics", []),
    )
    for c in data.get("channels", []):
        rec["channels"].append(
            {
                "channel": c["channel"],
                "ports": c["ports"],
                "action": c["action"],
                "reason": c["reason"],
                "grid_stability": c.get("grid_stability"),
                "reliability_status": c.get("grid_stability", {}).get("status"),
                "original": [s["original"] for s in c["sides"]],
                "terminals": [s["terminal"] for s in c["sides"]],
                "baseline": c["baseline"],
                "predicted": c["recommended"],
                "alternatives": c["top"][1:] if c["recommended"] else [],
            }
        )
        diag["channels"].append(
            {
                k: v
                for k, v in c.items()
                if k
                not in (
                    "top",
                    "sides",
                    "baseline",
                    "recommended",
                    "pair_order",
                    "pair_scores_ma",
                )
            }
            | {
                "sides": [
                    {
                        k: s[k]
                        for k in ("counts", "total", "coarse", "fixed", "consistency")
                    }
                    for s in c["sides"]
                ]
            }
        )
    raw = serialize(data)
    html = Path(__file__).with_name("optimization.html").read_text("utf8")
    for file, obj in (
        ("config", data["settings"]),
        ("recommended", rec),
        ("diagnostics", diag),
    ):
        _write(folder / (file + ".json"), serialize(obj))
    tables(data, folder)
    _write(folder / "optimization.json", raw)
    _write(folder / "source-summary.json", serialize(data.get("source_summary", {})))
    page = html.replace("DATA_BLOCK", raw.replace("<", "\\u003c"))
    page = page.replace("</body>", source_html(data.get("source_summary")) + "</body>")
    page = (
        page.replace("</html>", source_html(data.get("source_summary")) + "</html>")
        if "</body>" not in page
        else page
    )
    _write(folder / "index.html", page)


def command(path, config, output, *, pour_proof=None, source_state=None):
    entry = project_entry(path)
    if entry.suffix.lower() != ".eprj3":
        raise ValueError("优化入口需要离线 .eprj3 工程")
    check_output(entry, output)
    if output.exists() and any(output.iterdir()):
        raise ValueError("请指定新的优化目录，已有结果保持不变")
    cfg = loads(config.read_text("utf-8-sig"))
    try:
        data = optimize_project(
            entry, cfg, pour_proof=pour_proof, source_state=source_state
        )
    except (DCError, GEOSException, ArithmeticError) as e:
        error = (
            e.detail
            if isinstance(e, DCError)
            else {"code": "NUMERIC", "message": str(e)}
        )
        data = {
            "schema": "kelvinscope.optimization.1",
            "version": __version__,
            "status": "rejected",
            "settings": cfg,
            "error": error,
            "input": error.get("input"),
        }
        data["source_summary"] = build_source_summary(
            config=cfg, state=source_state, result=data
        )
        print(str(e), file=sys.stderr)
        export_optimization(data, output)
        return (
            2 if error["code"] in ("CONFIG", "PARAMETER", "MISSING", "MESH_STEP") else 1
        )
    export_optimization(data, output)
    for c in data["channels"]:
        q = c["recommended"]
        print(
            c["channel"],
            c["action"],
            c["pairs"],
            "对",
            c["baseline_ma"],
            "→",
            q["robust_ma"] if q else c["baseline_ma"],
            "mA",
        )
    print(f"计算 {data['seconds']:.2f} s ·", (output / "index.html").resolve())
    return 0
