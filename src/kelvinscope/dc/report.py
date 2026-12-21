"""导出自包含结果。失败时也更新三个直流文件，避免混入上次成功的数值。"""

import csv
import hashlib
import io
import sys
from pathlib import Path

from shapely import GEOSException

from .. import __version__
from ..api import _write, serialize
from ..parser import check_output, loads, project_entry
from ..provenance import build_source_summary, source_html
from .model import DCError
from .solve import solve_project


def export_dc(result: dict, folder: str | Path):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    fields = [
        "step_mm",
        "nx",
        "ny",
        "cells",
        "nodes",
        "branches",
        "matrix_nnz",
        "r_ohm",
        "drop_v",
        "copper_power_w",
        "source_a",
        "sink_a",
        "imbalance_per_a",
        "max_kcl_per_a",
        "power_relative_error",
        "relative_change",
        "relative_error",
        "max_j_a_mm2",
    ]
    if any("sampling" in x for x in result.get("levels", [])):
        fields += ["indicated_a", "error_a", "absolute_error_a"]
    fem = result["schema"] == "kelvinscope.fem.1"
    differential = result["schema"] == "kelvinscope.differential.1"
    response = result["schema"] == "kelvinscope.response.1" or differential
    if response:
        fields = [
            "step_mm",
            "cells",
            "nodes",
            "relative_change",
            "max_kcl_per_a",
            "imbalance_per_a",
            "power_relative_error",
            "max_difference_a",
        ]
        if differential:
            fields += ["vertices", "adaptive_vertices", "refinement_passes", "span_change",
                       "matrix_change", "copper_change", "barrel_change_per_a"]
        for i, _ in enumerate(result.get("order", [])):
            fields.extend(f"M_{i + 1}_{j + 1}" for j in range(len(result["order"])))
    if fem:
        fields = [
            name
            for name in fields
            if name not in ("nx", "ny", "branches", "relative_error")
        ]
        fields += ["vertices", "barrel_power_w", "barrel_change_per_a"]
    table = io.StringIO(newline="")
    writer = csv.DictWriter(table, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    for row in result.get("levels", []):
        values = {**row, **row.get("sampling", {})}
        if response:
            for i, entries in enumerate(row["matrix"], 1):
                values.update(
                    {f"M_{i}_{j}": value for j, value in enumerate(entries, 1)}
                )
        writer.writerow(values)
    data = serialize(result)
    filename = "response.html" if response else "fem.html" if fem else "dc.html"
    if differential and result["status"] != "rejected":
        filename = "differential.html"
    elif differential:
        filename = "response.html"
    template = Path(__file__).with_name(filename).read_text("utf8")
    for name, headers in (
        (
            "layers",
            [
                "layer",
                "area_mm2",
                "power_w",
                "max_j_a_mm2",
                "barrel_out_a",
                "section_a",
            ],
        ),
        (
            "barrels",
            [
                "id",
                "kind",
                "center_mm",
                "from_layer",
                "to_layer",
                "length_mm",
                "area_mm2",
                "r_ohm",
                "current_a",
                "drop_v",
                "power_w",
                "j_a_mm2",
                "from_v",
                "to_v",
            ],
        ),
    ):
        file = folder / (name + ".csv")
        if not fem:
            if not file.is_file() or file.is_symlink():
                continue
            with file.open("rb") as stream:
                if (
                    stream.readline(512).strip()
                    != (",".join(["step_mm", *headers])).encode()
                ):
                    continue
        detail = io.StringIO(newline="")
        rows = csv.DictWriter(
            detail, fieldnames=["step_mm", *headers], extrasaction="ignore"
        )
        rows.writeheader()
        for level in result.get("levels", []):
            for item in level.get(name, []):
                row = {"step_mm": level["step_mm"], **item}
                if str(row.get("id", "")).lstrip().startswith(("=", "+", "-", "@")):
                    row["id"] = "'" + row["id"]
                rows.writerow(row)
        _write(file, detail.getvalue())
    _write(folder / "dc.json", data)
    _write(folder / "source-summary.json", serialize(result.get("source_summary", {})))
    _write(folder / "convergence.csv", table.getvalue())
    page = template.replace("DC_DATA", data.replace("<", "\\u003c"))
    source_block = source_html(result.get("source_summary"))
    page = page.replace("</body>", source_block + "</body>")
    page = page.replace("</html>", source_block + "</html>") if "</body>" not in page else page
    _write(folder / "dc.html", page)


def command(path: Path, config: Path, output: Path, *, pour_proof=None, source_state=None) -> int:
    if path.exists():
        check_output(project_entry(path), output)
    if config.resolve() in {
        (output / n).resolve()
        for n in ("dc.html", "dc.json", "convergence.csv", "layers.csv", "barrels.csv", "source-summary.json")
    }:
        raise ValueError("不能覆盖工况配置")
    settings = None
    digest = None
    try:
        raw = config.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        settings = loads(raw.decode("utf-8-sig"))
        result = solve_project(path, settings, pour_proof=pour_proof, source_state=source_state)
        rc = int(result["status"] == "review")
    except (DCError, ValueError, OSError, GEOSException) as exc:
        err = (
            exc.detail
            if isinstance(exc, DCError)
            else {"code": "INPUT", "message": str(exc)}
        )
        rc = (
            2
            if err["code"] in ("CONFIG", "MISSING", "PARAMETER", "MESH_STEP", "INPUT")
            else 1
        )
        response = isinstance(settings, dict) and (
            "channels" in settings or "cases_a" in settings
        )
        result = {
            "schema": "kelvinscope.response.1" if response else "kelvinscope.dc.1",
            "version": __version__,
            "status": "rejected",
            "error": err,
            "settings": settings,
            "entry": path.name,
        }
        if response and settings.get("engine") == "differential":
            result["schema"] = "kelvinscope.differential.1"
        print(str(exc), file=sys.stderr)
    result["config_sha256"] = digest
    if "source_summary" not in result:
        result["source_summary"] = build_source_summary(
            config=settings or {}, state=source_state, result=result
        )
    export_dc(result, output)
    if "order" in result:
        if settings.get("engine") == "differential":
            print(result["board"]["name"], "差分采样 · 层", result["board"]["stack"])
        else:
            print(
                f"{result['board']['name']}  {settings['net']}  层 {settings['layer']}"
            )
        print("响应矩阵（行读数，列激励）", *result["order"])
        last = result["levels"][-1]
        for name, row in zip(result["order"], last["matrix"]):
            print(name, *(f"{value:.9g}" for value in row))
        for case in last["cases"]:
            print(
                "实际 A",
                *case["actual_a"],
                "  读数 A",
                *(f"{v:.9g}" for v in case["indicated_a"]),
            )
        if result["status"] == "review":
            print("请复核响应矩阵网格收敛，暂不验收", file=sys.stderr)
    elif "levels" in result:
        unit = "三角形" if result["schema"] == "kelvinscope.fem.1" else "格"
        print(
            f"{result['board']['name']}  {settings['net']}  层 {settings.get('layer', result['board'].get('stack'))}  {settings['current_a']} A"
        )
        for row in result["levels"]:
            print(
                f"{row['step_mm']:g} mm   {row['cells']:6d} {unit}   {row['r_ohm'] * 1e3:.9g} mΩ   "
                f"{row['drop_v'] * 1e3:.9g} mV   KCL {row['max_kcl_per_a']:.3e} A/A"
            )
        if result["status"] == "review":
            print("请复核网格加密或解析误差，暂不验收", file=sys.stderr)
        row = result["levels"][-1]
        if "sampling" in row:
            print(
                f"取样读数 {row['sampling']['indicated_a']:.9g} A，绝对误差 {row['sampling']['absolute_error_a']:.6g} A"
            )
    print(result["status"], (output / "dc.html").resolve())
    return rc
