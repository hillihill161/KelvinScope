"""单层共回流响应矩阵。行按取样通道，列按独立激励支路。"""

import itertools
import logging
from dataclasses import dataclass

import numpy as np
import scipy

from .. import __version__
from .instrumentation import begin, end, stage, to_list
from .mesh import discretize
from .model import DCError, Domain, check_layer, contact, options, pad_contact, scalar
from .network import TOL, assemble
from .solve import CHANGE_LIMIT, density


def response_options(cfg):
    options(cfg, response=True)
    channels = cfg["channels"]
    if not isinstance(channels, list) or len(channels) < 2:
        raise DCError("CONFIG", "channels 需要至少两路独立激励")
    names = set()
    required = {"name", "positive", "source", "sense_minus", "ohm", "direction"}
    for i, ch in enumerate(channels):
        if not isinstance(ch, dict) or ch.keys() - required - {"sense_plus"}:
            raise DCError("CONFIG", f"channels[{i}] 需要通道对象，含未知字段或格式错误")
        if missing := required - ch.keys():
            raise DCError(
                "MISSING", f"channels[{i}] 缺少 " + ", ".join(sorted(missing))
            )
        name = ch["name"]
        if (
            not isinstance(name, str)
            or not name.strip()
            or name != name.strip()
            or name in names
        ):
            raise DCError("CONFIG", "通道名称应非空、无首尾空格且唯一")
        names.add(name)
        scalar(ch["ohm"], name + ".ohm")
        if type(ch["direction"]) != int or ch["direction"] not in (-1, 1):
            raise DCError("CONFIG", f"{name} 的 direction 必须为 1 或 -1")
    if not isinstance(cfg["cases_a"], list) or not cfg["cases_a"]:
        raise DCError("CONFIG", "cases_a 需要至少一组有符号电流")
    for i, case in enumerate(cfg["cases_a"]):
        if not isinstance(case, dict) or case.keys() != names:
            raise DCError(
                "CONFIG", f"cases_a[{i}] 必须且只能指定 " + ", ".join(sorted(names))
            )
        for name, value in case.items():
            scalar(value, f"cases_a[{i}].{name}", signed=True)


@dataclass
class Channel:
    name: str
    ohm: float
    direction: int
    node: int
    positive: dict
    sense_plus: dict


def describe(port):
    return {**port.spec, "geometry": port.geometry}


def response_domain(board, cfg):
    check_layer(board, cfg)
    net, layer = cfg["net"], cfg["layer"]
    sink = contact(board, net, layer, cfg["sink"])
    sources, probes, channels = {}, {}, []
    positive_nets = set()
    for ch in cfg["channels"]:
        name = ch["name"]
        try:
            pos = ch["positive"]
            pnet = pos.get("net") if isinstance(pos, dict) else None
            if (
                not isinstance(pnet, str)
                or not pnet.strip()
                or pnet == net
                or pnet in positive_nets
            ):
                raise DCError("SHUNT", "分流正端需在独立、非空且不重复的入口网络")
            positive_nets.add(pnet)
            if any(
                i["net"] == pnet and i["layer"] != layer for i in board["islands"]
            ) or any(
                p["net"] == pnet and p["plated"] for p in board["pads"] + board["vias"]
            ):
                raise DCError("MULTILAYER", "正端存在跨层路径")
            selector = {k: v for k, v in pos.items() if k != "net"}
            positive = pad_contact(board, pnet, layer, selector)
            plus = pad_contact(board, pnet, layer, ch.get("sense_plus", selector))
            if plus.island != positive.island:
                raise DCError("PROBE_OPEN", "正取样焊盘不在本路正端铜岛")
            src = pad_contact(board, net, layer, ch["source"])
            minus = pad_contact(board, net, layer, ch["sense_minus"])
            if src.island != sink.island:
                raise DCError("OPEN", "入口与公共出口分属断开的铜岛")
            if minus.island != sink.island:
                raise DCError("PROBE_OPEN", "负取样焊盘不在回流铜岛")
            # 只合并同一实体焊盘。两个相交的独立端子无法确定接触边界。
            key = src.spec["id"]
            if key not in sources:
                if src.geometry.intersects(sink.geometry) or any(
                    src.geometry.intersects(other.geometry)
                    for _, other in sources.values()
                ):
                    raise DCError("SHORT", "不同理想端子相接或重叠")
                sources[key] = (len(sources) + 1 if sources else 0, src)
            probes[name] = minus
            channels.append(
                Channel(
                    name,
                    ch["ohm"],
                    ch["direction"],
                    sources[key][0],
                    describe(positive),
                    describe(plus),
                )
            )
        except DCError as e:
            context = {
                k: v for k, v in e.detail.items() if k not in ("message", "code")
            }
            raise DCError(
                e.code, f"通道 {name} · {e.detail['message']}", channel=name, **context
            ) from e
    first, *others = [src for _, src in sources.values()]
    copper = board["islands"][sink.island]["geometry"]
    return Domain(copper, first, sink, probes, None, tuple(others)), channels


def sample(sol, channels, grid, current):
    rows = []
    area = grid.area
    for i, (ch, actual) in enumerate(zip(channels, current)):
        mask = grid.probe_masks[ch.name]
        neg = np.average(sol.voltage[grid.nodes[mask]], weights=area[mask])
        # 独立正端按通道顺序追加在所有铜节点之后。
        pos = sol.voltage[-len(channels) :][i]
        drop = pos - neg
        indicated = ch.direction * drop / ch.ohm if drop else 0.0
        error = indicated - actual
        relative = float(error / actual) if actual else None
        if not np.isfinite([indicated, error, relative or 0]).all():
            raise DCError("NUMERIC", "取样结果超出数值范围", channel=ch.name)
        rows.append(
            {
                "name": ch.name,
                "actual_a": float(actual),
                "positive_v": float(pos),
                "negative_v": float(neg),
                "measured_v": float(drop),
                "shunt_v": float(pos - sol.voltage[ch.node]),
                "copper_v": float(sol.voltage[ch.node] - neg),
                "indicated_a": float(indicated),
                "error_a": float(error),
                "absolute_error_a": float(abs(error)),
                "relative_error": relative,
            }
        )
    return rows


def field_values(sol, grid, cfg, first_free):
    field_started = begin("field_serialization")
    jx, jy = density(grid, sol, cfg["thickness_um"])
    inside = grid.nodes >= 0
    nodes = grid.nodes[inside]
    values = [
        [
            float(v),
            float(x) if n >= first_free else None,
            float(y) if n >= first_free else None,
        ]
        for n, v, x, y in zip(nodes, sol.voltage[nodes], jx[inside], jy[inside])
    ]
    end(field_started)
    return values


def change(previous, matrix, impedances):
    """逐项比较增益偏差、耦合及入口铜阻。数值零附近采用绝对容差。"""
    if previous is None:
        return None
    ratios = []
    for key, values in (("matrix", matrix), ("transfer_ohm", impedances)):
        old = np.asarray(previous[key])
        if key == "matrix":
            old = old - np.eye(len(old))
            values = values - np.eye(len(values))
            floor = TOL
        else:
            floor = TOL * np.max(abs(old))
        diff = abs(values - old)
        near_zero = (abs(old) <= floor) & (abs(values) <= floor)
        ratios.append(
            float(np.max(np.where(near_zero, 0, diff / np.maximum(abs(old), floor))))
        )
    return max(ratios)


def compute_response(model, channels, cfg, step, sheet_s, previous, save_field):
    with stage("grid_construction"):
        grid = discretize(model, step)
    shunts = [(ch.node, ch.ohm) for ch in channels]
    solve = assemble(grid, model, sheet_s, shunts, reuse=True)
    directions = np.array([ch.direction for ch in channels])
    count = len(channels)
    first_free = len(model.terminals)
    rows, cols = np.nonzero(grid.nodes >= 0)
    field_started = begin("field_serialization")
    field = {
        "step_mm": step,
        "x_edges_mm": to_list(grid.x),
        "y_edges_mm": to_list(grid.y),
        "cells": to_list(np.column_stack([cols, rows, grid.nodes[rows, cols]]))
        if save_field
        else [],
        "cell_columns": ["ix", "iy", "node"],
        "value_columns": ["v", "jx_a_mm2", "jy_a_mm2"],
        "units": [],
        "cases": [],
    }
    end(field_started)

    def run(current, group):
        sol = solve(current * directions)
        readings = sample(sol, channels, grid, current)
        if save_field:
            field[group].append(field_values(sol, grid, cfg, first_free))
        return {
            "actual_a": to_list(current),
            "indicated_a": [r["indicated_a"] for r in readings],
            "readings": readings,
            "entry_v": [float(sol.voltage[ch.node]) for ch in channels],
            "checks": sol.checks,
        }

    units = [run(test, "units") for test in np.eye(count)]
    matrix = np.asarray([u["indicated_a"] for u in units]).T
    impedances = np.asarray([u["entry_v"] for u in units]).T * directions
    if np.any(impedances.diagonal() <= 0):
        raise DCError("NUMERIC", "非正的入口等效铜阻")
    cases = []
    for i, case in enumerate(cfg["cases_a"]):
        current = np.array([case[ch.name] for ch in channels], dtype=float)
        result = run(current, "cases")
        predicted = matrix @ current
        delta = float(np.max(abs(predicted - result["indicated_a"])))
        if not np.isfinite(delta) or delta > TOL * np.max(abs(current)):
            raise DCError("SUPERPOSITION", "直接求解与矩阵预测不一致", case_index=i)
        result.update(predicted_a=to_list(predicted), max_difference_a=delta)
        cases.append(result)
    checks = [r["checks"] for r in units + cases]
    level = {
        "step_mm": step,
        "cells": int((grid.nodes >= first_free).sum()),
        "nodes": checks[0]["nodes"],
        "matrix": to_list(matrix),
        "gain_error": to_list(matrix.diagonal() - 1),
        "coupling_ma_per_a": [
            [None if i == j else float(1000 * v) for j, v in enumerate(row)]
            for i, row in enumerate(matrix)
        ],
        "transfer_ohm": to_list(impedances),
        "units": units,
        "cases": cases,
        "relative_change": change(previous, matrix, impedances),
        "max_difference_a": max(c["max_difference_a"] for c in cases),
        **{
            k: max(c[k] for c in checks)
            for k in ("max_kcl_per_a", "imbalance_per_a", "power_relative_error")
        },
    }
    return level, field


def solve_response(board, cfg):
    response_options(cfg)
    model, channels = response_domain(board, cfg)
    sheet_s = cfg["thickness_um"] * 1e-6 / cfg["rho_ohm_m"]
    if not np.isfinite(sheet_s) or sheet_s <= 0 or not np.isfinite(1 / sheet_s):
        raise DCError("PARAMETER", "铜厚或电阻率超出数值范围")
    levels = []
    for step in cfg["steps_mm"]:
        try:
            with np.errstate(over="raise", invalid="raise", divide="raise"):
                level, field = compute_response(
                    model,
                    channels,
                    cfg,
                    step,
                    sheet_s,
                    levels[-1] if levels else None,
                    step == cfg["steps_mm"][-1],
                )
        except DCError as e:
            e.detail["step_mm"] = step
            raise
        except ArithmeticError as e:
            raise DCError("NUMERIC", f"数值异常 {e}", step_mm=step) from e
        levels.append(level)
        logging.getLogger("kelvinscope.progress").info("网格 %s mm · %s 节点 · %s 单元", level["step_mm"], level["nodes"], level["cells"])
    refined = len(levels) >= 3 and all(
        b["cells"] > a["cells"] for a, b in itertools.pairwise(levels)
    )
    stable = refined and levels[-1]["relative_change"] <= CHANGE_LIMIT
    island = model.sink.island
    return {
        "schema": "kelvinscope.response.1",
        "version": __version__,
        "status": "stable" if stable else "review",
        "scipy": scipy.__version__,
        "numpy": np.__version__,
        "settings": cfg,
        "order": [ch.name for ch in channels],
        "units": {
            "matrix": "A/A",
            "gain_error": "1",
            "coupling_ma_per_a": "mA/A",
            "current": "A",
            "voltage": "V",
            "resistance": "Ω",
            "power": "W",
            "position": "mm",
            "current_density": "A/mm²",
        },
        "board": {
            k: board[k] for k in ("uuid", "name", "board", "edit_version", "source")
        },
        "diagnostics": board["diagnostics"],
        "model": {
            "method": "finite_volume_orthogonal",
            "reference": "sink = 0 V",
            "assumptions": "单层均匀直流，端子等电位，独立正端铜岛理想化，外边绝缘，取样高阻",
            "sheet_ohm": 1 / sheet_s,
            "island": island,
            "geometry": model.copper,
            "member_ids": board["islands"][island]["members"],
            "excluded_same_net_islands": [
                i["id"]
                for i in board["islands"]
                if i["net"] == cfg["net"] and i["id"] != island
            ],
            "terminals": [describe(t) for t in model.terminals],
            "channels": [
                {
                    **vars(ch),
                    "sense_minus": describe(model.probes[ch.name]),
                    "positive_copper": board["islands"][ch.positive["islands"][0]][
                        "geometry"
                    ],
                }
                for ch in channels
            ],
        },
        "checks": {
            "kcl_and_energy_limit": TOL,
            "prediction_limit_per_a": TOL,
            "change_limit": CHANGE_LIMIT,
            "refined": refined,
            "stable": stable,
        },
        "levels": levels,
        "field": field,
    }
