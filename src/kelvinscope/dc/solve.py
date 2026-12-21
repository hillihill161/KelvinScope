"""单层两端子工况、求解记录与独立矩形参考。"""

import itertools
import logging
import math
from pathlib import Path

import numpy as np
import scipy
import shapely as sh

from .. import __version__
from ..api import analyze
from .instrumentation import begin, end, stage, to_list
from .mesh import discretize
from .model import DCError, domain, options
from .network import TOL, solve_network

BAR_LIMIT = 0.02
CHANGE_LIMIT = 0.01


def rectangle_reference(region, contacts, sheet_s):
    """仅在有限电阻部分为矩形且两个电极覆盖相对整边时才有解析对照。"""
    if region.geom_type != "Polygon" or not region.equals(region.envelope):
        return None
    x, y, u, v = region.bounds
    for axis in ("x", "y"):
        if axis == "x":
            sides = [sh.LineString([(s, y), (s, v)]) for s in (x, u)]
            length, width = u - x, v - y
        else:
            sides = [sh.LineString([(x, s), (u, s)]) for s in (y, v)]
            length, width = v - y, u - x
        for a, b in (contacts, contacts[::-1]):
            if a.covers(sides[0]) and b.covers(sides[1]):
                if any(
                    abs(c.intersection(region.boundary).length - width) > 1e-8
                    for c in (a, b)
                ):
                    continue
                return {
                    "length_mm": length,
                    "width_mm": width,
                    "axis": axis,
                    "r_ohm": length / (width * sheet_s),
                    "formula": "rho * L / (t * W)",
                }
    return None


def series_metrics(sol, spec, probes, current):
    """按明示的取样极性输出误差，零电流只报告绝对误差。"""
    pos = float(sol.voltage[-1]) * current
    neg = probes[spec["sense_minus"]]
    indicated = (pos - neg) / spec["ohm"]
    error = indicated - current
    return {
        "positive_v": pos,
        "negative_v": neg,
        "measured_v": pos - neg,
        "indicated_a": indicated,
        "error_a": error,
        "absolute_error_a": abs(error),
        "relative_error": error / current if current != 0 else None,
    }


def density(grid, sol, thickness_um, current=1.0):
    # 电流采用相对两个面的有向通量均值，除以面宽和实际铜厚。
    t_mm = thickness_um * 1e-3
    jx = (
        (sol.flux_x[:, :-1] + sol.flux_x[:, 1:])
        * current
        / (2 * t_mm * np.diff(grid.y)[:, None])
    )
    jy = (
        (sol.flux_y[:-1, :] + sol.flux_y[1:, :])
        * current
        / (2 * t_mm * np.diff(grid.x)[None, :])
    )
    return jx, jy


def compute_level(model, cfg, step, sheet_s, reference, previous):
    with stage("grid_construction"):
        grid = discretize(model, step)
    sol = solve_network(grid, model, sheet_s)
    r = float(sol.voltage[0])
    current = cfg["current_a"]
    nodes = grid.nodes
    finite = nodes >= 2
    potential = sol.voltage[np.maximum(nodes, 0)] * current
    jx, jy = density(grid, sol, cfg["thickness_um"], current)
    probes = {
        name: float(np.average(potential[mask], weights=grid.area[mask]))
        for name, mask in grid.probe_masks.items()
    }
    stats = {
        "step_mm": step,
        "nx": len(grid.x) - 1,
        "ny": len(grid.y) - 1,
        "cells": int(finite.sum()),
        "r_ohm": r,
        "drop_v": r * current,
        "copper_power_w": current**2 * r,
        "input_v": float(sol.voltage[-1]) * current,
        "network_power_w": sol.checks["unit_loss_w"] * current**2,
        "source_a": sol.checks["unit_source_a"] * current,
        "sink_a": sol.checks["unit_sink_a"] * current,
        "max_j_a_mm2": float(np.hypot(jx[finite], jy[finite]).max()),
        "probes_v": probes,
        "relative_error": abs(r / reference["r_ohm"] - 1) if reference else None,
        "relative_change": abs(r / previous - 1) if previous else None,
        **sol.checks,
    }
    if model.series:
        stats["sampling"] = series_metrics(sol, model.series, probes, current)
    # 有效格按从下至上、行内从左到右排列。电极的 J 未定义，不显示为零。
    rows, cols = np.nonzero(nodes >= 0)
    field_started = begin("field_serialization")
    field = {
        "flux_x_a": to_list(sol.flux_x * current),
        "flux_y_a": to_list(sol.flux_y * current),
        "step_mm": step,
        "x_edges_mm": to_list(grid.x),
        "y_edges_mm": to_list(grid.y),
        "cells": [
            [
                int(i),
                int(j),
                int(nodes[j, i]),
                float(potential[j, i]),
                float(jx[j, i]) if finite[j, i] else None,
                float(jy[j, i]) if finite[j, i] else None,
            ]
            for j, i in zip(rows, cols)
        ],
    }
    end(field_started)
    return stats, field


def solve_board(board: dict, settings: dict) -> dict:
    if isinstance(settings, dict) and settings.get("engine") == "differential":
        from .differential import solve_differential

        return solve_differential(board, settings)
    if isinstance(settings, dict) and ("channels" in settings or "cases_a" in settings):
        from .response import solve_response

        return solve_response(board, settings)
    if isinstance(settings, dict) and (
        "stackup" in settings or settings.get("engine") == "fem"
    ):
        from .fem import solve_fem

        return solve_fem(board, settings)
    model = domain(board, settings)
    contacts = [model.source, model.sink]
    g = model.copper
    for t in contacts:
        if not t.edge:
            g = g.difference(t.geometry)
    if g.is_empty:
        raise DCError("EMPTY_DOMAIN", "扣除电极后没有铜箔")
    sheet_s = settings["thickness_um"] * 1e-6 / settings["rho_ohm_m"]
    if not math.isfinite(sheet_s) or sheet_s <= 0:
        raise DCError("PARAMETER", "铜厚或电阻率超出数值范围")
    ref = rectangle_reference(g, [t.geometry for t in contacts], sheet_s)
    levels = []
    fields = []
    for step in settings["steps_mm"]:
        try:
            with np.errstate(over="raise", invalid="raise", divide="raise"):
                level, field = compute_level(
                    model,
                    settings,
                    step,
                    sheet_s,
                    ref,
                    levels[-1]["r_ohm"] if levels else None,
                )
        except DCError as e:
            e.detail["step_mm"] = step
            raise
        except ArithmeticError as e:
            raise DCError("NUMERIC", f"数值异常 {e}", step_mm=step) from e
        levels.append(level)
        logging.getLogger("kelvinscope.progress").info("网格 %s mm · %s 节点 · %s 单元", level["step_mm"], level["nodes"], level["cells"])
        fields.append(field)
    refined = len(levels) >= 3 and all(
        y["cells"] > x["cells"] for x, y in itertools.pairwise(levels)
    )
    stable = refined and levels[-1]["relative_change"] <= CHANGE_LIMIT
    passed = (
        stable and all(x["relative_error"] <= BAR_LIMIT for x in levels)
        if ref
        else None
    )
    status = (
        ("verified" if passed else "review")
        if ref
        else ("stable" if stable else "review")
    )
    return {
        "schema": "kelvinscope.dc.1",
        "status": status,
        "version": __version__,
        "scipy": scipy.__version__,
        "numpy": np.__version__,
        "settings": settings,
        "field_units": {
            "v": "V",
            "flux_x_a": "A",
            "flux_y_a": "A",
            "current_density": "A/mm²",
            "power": "W",
            "resistance": "Ω",
            "position": "mm",
        },
        "board": {
            k: board[k] for k in ("uuid", "name", "board", "edit_version", "source")
        },
        "diagnostics": board["diagnostics"],
        "model": {
            "method": "finite_volume_orthogonal",
            "boundary": "equipotential contacts, other boundaries insulated",
            "reference": "sink = 0 V",
            "sheet_ohm": 1 / sheet_s,
            "island": model.source.island,
            "excluded_same_net_islands": [
                i["id"]
                for i in board["islands"]
                if i["net"] == settings["net"] and i["id"] != model.source.island
            ],
            "island_mm2": model.copper.area,
            "resistive_mm2": g.area,
            "geometry": model.copper,
            "member_ids": board["islands"][model.source.island]["members"],
            "source": {**model.source.spec, "geometry": model.source.geometry},
            "sink": {**model.sink.spec, "geometry": model.sink.geometry},
            "probes": {k: v.spec for k, v in model.probes.items()},
            "series_shunt": model.series,
        },
        "checks": {
            "kcl_and_energy_limit": TOL,
            "bar_error_limit": BAR_LIMIT,
            "change_limit": CHANGE_LIMIT,
            "three_or_more_levels": refined,
            "last_change_within_limit": stable,
            "rectangle_passed": passed,
        },
        "analytical": ref,
        "levels": levels,
        "field_columns": ["ix", "iy", "node", "v", "jx_a_mm2", "jy_a_mm2"],
        "fields": fields,
    }


def solve_project(path: str | Path, settings: dict, *, pour_proof=None, source_state=None) -> dict:
    differential = (
        isinstance(settings, dict) and settings.get("engine") == "differential"
    )
    if differential:
        from .sampling import settings as validate

        validate(settings)
    elif isinstance(settings, dict) and (
        "channels" in settings or "cases_a" in settings
    ):
        from .response import response_options

        response_options(settings)
    elif isinstance(settings, dict) and (
        "stackup" in settings or settings.get("engine") == "fem"
    ):
        from .stack import fem_options

        fem_options(settings)
    else:
        options(settings)
    data = analyze(path, pcb=settings["pcb"], pour_proof=pour_proof)
    project = data["project"]
    provenance = {
        "project": project["name"],
        "entry": project["entry"],
        "sha256": project["files"],
        "python": data["python"],
        "shapely": data["shapely"],
        "units": data["units"],
        "diagnostics": project["diagnostics"],
        "pour_proof": data["pcbs"][0].get("pour_proof"),
    }
    if "conversion" in project:
        provenance["conversion"] = project["conversion"]
    try:
        if differential and "input_sha256" in settings:
            from ..proof import digest

            if settings["input_sha256"] != digest(project["files"]):
                raise DCError(
                    "INPUT_CHANGED", "端口核对记录与当前工程摘要不一致，请重新识别"
                )
        result = solve_board(data["pcbs"][0], settings)
    except DCError as e:
        e.detail["input"] = provenance
        raise
    result["input"] = provenance
    from ..provenance import build_source_summary

    result["source_summary"] = build_source_summary(
        data["pcbs"][0], settings, state=source_state, result=result
    )
    return result
