"""分层 P1 薄片有限元与分段孔壁电阻耦合。每个铜岛使用独立的自由度。"""

import logging
import warnings
from dataclasses import dataclass
from itertools import pairwise

import numpy as np
import scipy
import shapely as sh
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from scipy.sparse.linalg import MatrixRankWarning, spsolve

from .. import __version__
from .instrumentation import begin, count, end, stage, to_list
from .model import DCError
from .network import TOL
from .solve import CHANGE_LIMIT
from .stack import make_model
from .triangles import EPS, MAX_NODES, triangulate


@dataclass
class Patch:
    island: dict
    xy: np.ndarray
    tri: np.ndarray
    area: np.ndarray
    grad: np.ndarray
    nodes: np.ndarray
    sheet_s: float
    ideal: np.ndarray


def select(xy, shape):
    x, y, u, v = shape.bounds
    candidates = np.flatnonzero(
        (xy[:, 0] >= x - EPS)
        & (xy[:, 0] <= u + EPS)
        & (xy[:, 1] >= y - EPS)
        & (xy[:, 1] <= v + EPS)
    )
    return candidates[sh.dwithin(sh.points(xy[candidates]), shape, EPS)]


def mesh_contacts(m, cfg, h, electrodes, *, refined=None):
    mesh_started = begin("mesh_construction")
    patches = []
    ties = []
    n = 0
    ends = [None] * len(electrodes)
    rims = {}
    probes = {}
    for island in m.islands:
        uid = island["id"]
        contacts = [c for c in (*electrodes, *m.probes.values()) if c.island == uid]
        drill_rims = [
            obj["rim"]
            for obj in m.barrels
            if any(sid == uid for layer, sid in obj["contacts"])
        ]
        if refined is None:
            xy, t, area, grad = triangulate(
                island["geometry"], contacts, h, MAX_NODES - n, drill_rims
            )
        else:
            xy, t, area, grad = refined[uid]
            if n + len(xy) > MAX_NODES:
                raise DCError("MESH_LIMIT", "局部加密超出节点预算", refinement="adaptive",
                              requested_nodes=n + len(xy), available_nodes=MAX_NODES)
        ix = np.arange(n, n + len(xy))
        n += len(xy)
        for i, c in enumerate(electrodes):
            if c.island != uid:
                continue
            hits = ix[select(xy, c.geometry)]
            if len(hits) < 2:
                raise DCError("PORT", "端子未覆盖有效网格边")
            ties.append(hits)
            ends[i] = hits[0]
        for obj in m.barrels:
            for layer, sid in obj["contacts"]:
                if uid != sid:
                    continue
                ring = ix[select(xy, obj["rim"])]
                if len(ring) < 3:
                    raise DCError("VIA_CONTACT", "孔周网格不足", id=obj["id"])
                ties.append(ring)
                rims[obj["id"], layer] = ring[0]
        for name, c in m.probes.items():
            if c.island != uid:
                continue
            chosen = sh.contains_xy(c.geometry, *xy[t].mean(axis=1).T)
            if not np.isclose(
                area[chosen].sum(), c.geometry.area, rtol=1e-8, atol=1e-12
            ):
                raise DCError("PROBE_OPEN", f"探针 {name} 面积未恢复")
            probes[name] = (ix[t[chosen]], area[chosen])
        sheet = m.layers[island["layer"]]["thickness_um"] * 1e-6 / cfg["rho_ohm_m"]
        patches.append(
            Patch(island, xy, t, area, grad, ix, sheet, np.zeros(len(t), dtype=bool))
        )
    # 只有本层同一理想电极或同一孔周的节点可以合并。孔的上下层始终保留各自电位。
    link = np.hstack(ties)
    leader = np.hstack([np.full(len(t), t[0]) for t in ties])
    groups = coo_matrix((np.ones(len(link)), (leader, link)), shape=(n, n))
    size, mapping = connected_components(groups, directed=False)
    terminals = mapping[ends]
    if len(set(terminals)) != len(ends):
        raise DCError("SHORT", "两端被同一理想接触短接")
    for p in patches:
        p.nodes = mapping[p.nodes]
        ids = p.nodes[p.tri]
        p.ideal = np.all(ids == ids[:, :1], axis=1) & np.isin(ids[:, 0], terminals)
    weights = {key: (mapping[nodes], area) for key, (nodes, area) in probes.items()}
    barrels = []
    for obj in m.barrels:
        for (a, _), (b, _) in pairwise(obj["contacts"]):
            length = m.layers[b]["z_mm"] - m.layers[a]["z_mm"]
            resistance = obj["rho_ohm_m"] * 1000 * length / obj["area_mm2"]
            barrels.append(
                {
                    "id": obj["id"],
                    "kind": obj["kind"],
                    "center_mm": obj["center_mm"],
                    "from_layer": a,
                    "to_layer": b,
                    "length_mm": length,
                    "area_mm2": obj["area_mm2"],
                    "r_ohm": resistance,
                    "a": int(mapping[rims[obj["id"], a]]),
                    "b": int(mapping[rims[obj["id"], b]]),
                }
            )
    end(mesh_started)
    return patches, barrels, weights, list(map(int, terminals)), int(size)


def mesh_model(m, cfg, h):
    patches, links, weights, ends, size = mesh_contacts(m, cfg, h, (m.source, m.sink))
    return patches, links, weights, *ends, size


def conductance(patches, resistors, n):
    assembly_started = begin("matrix_assembly")
    ii = []
    jj = []
    vv = []
    # 直接装配每个三角形的三个成对电导。按电位差复算各节点流出量。
    for p in patches:
        ids = p.nodes[p.tri]
        for a, b in [(0, 1), (1, 2), (2, 0)]:
            ii.append(ids[:, a])
            jj.append(ids[:, b])
            vv.append(
                -p.sheet_s
                * p.area
                * np.einsum("ij,ij->i", p.grad[:, a, :], p.grad[:, b, :])
            )
    if resistors:
        a, b, r = zip(*resistors)
        ii.append(np.array(a))
        jj.append(np.array(b))
        vv.append(1 / np.array(r))
    i, j, g = map(np.concatenate, (ii, jj, vv))
    valid = i != j
    i, j, g = i[valid], j[valid], g[valid]
    if not np.isfinite(g).all():
        raise DCError("NUMERIC", "非有限单元系数")
    mat = coo_matrix(
        (np.r_[g, g, -g, -g], (np.r_[i, j, i, j], np.r_[i, j, j, i])), shape=(n, n)
    ).tocsr()
    mat.eliminate_zeros()
    end(assembly_started)
    count("matrix_rebuilds")
    count("matrix_nonzeros_total", int(mat.nnz))
    return mat, i, j, g


def solve_level(m, cfg, h):
    patches, barrels, probes, source, sink, n = mesh_model(m, cfg, h)
    feed = source
    resistors = [(s["a"], s["b"], s["r_ohm"]) for s in barrels]
    if m.series:
        feed = n
        n += 1
        resistors.append((feed, source, m.series["ohm"]))
    mat, i, j, g = conductance(patches, resistors, n)
    if connected_components(mat, directed=False, return_labels=False) != 1:
        raise DCError("MESH_OPEN", "耦合后的三角网存在悬空节点")
    keep = np.arange(n) != sink
    rhs = np.zeros(n)
    rhs[feed] = 1
    rhs[sink] = -1
    v = np.zeros(n)
    with warnings.catch_warnings():
        warnings.simplefilter("error", MatrixRankWarning)
        try:
            count("direct_factorization_calls")
            count("direct_solve_calls")
            with stage("linear_solve_combined"):
                v[keep] = spsolve(mat[keep][:, keep], rhs[keep])
        except (MatrixRankWarning, RuntimeError) as e:
            raise DCError("SINGULAR", "多层方程奇异，检查接触定义和连通性") from e
    if not np.isfinite(v).all() or v[source] <= 0:
        raise DCError("NUMERIC", "电位非有限或两端间没有有限电阻")
    branch = (v[i] - v[j]) * g
    out = np.bincount(i, weights=branch, minlength=n) - np.bincount(
        j, weights=branch, minlength=n
    )
    residual = float(abs(out - rhs).max())
    imbalance = float(abs(out[feed] + out[sink]))
    amp = cfg["current_a"]
    fields = []
    loss = 0.0
    peak = 0.0
    node_count = 0
    cells = 0
    layer_totals = {
        k: {
            "layer": k,
            "power_w": 0.0,
            "barrel_out_a": 0.0,
            "area_mm2": 0.0,
            "max_j_a_mm2": 0.0,
        }
        for k in m.layers
    }
    for p in patches:
        k = p.island["layer"]
        postprocess_started = begin("field_postprocess")
        values = v[p.nodes]
        # 使用相对局部电位消除公共参考电位产生的舍入消减误差。
        dv = values[p.tri]
        electric = -np.einsum("ni,nij->nj", dv - dv[:, 0, None], p.grad)
        unit_power = float(p.sheet_s * np.sum(p.area * np.sum(electric**2, axis=1)))
        loss += unit_power
        current_density = electric * (amp * 0.001 / cfg["rho_ohm_m"])
        mx = float(np.linalg.norm(current_density, axis=1).max())
        peak = max(peak, mx)
        summary = layer_totals[k]
        summary["area_mm2"] += float(p.area.sum())
        summary["power_w"] += unit_power * amp**2
        summary["max_j_a_mm2"] = max(summary["max_j_a_mm2"], mx)
        node_count += len(p.xy)
        cells += len(p.tri)
        field_started = begin("field_serialization")
        fields.append(
            {
                "island": p.island["id"],
                "layer": k,
                "xy_mm": to_list(p.xy),
                "triangles": to_list(p.tri),
                "v": to_list(values * amp),
                "j_a_mm2": to_list(current_density),
                "ideal_triangles": to_list(np.flatnonzero(p.ideal)),
            }
        )
        end(field_started)
        end(postprocess_started)
    for s in barrels:
        drop = float(v[s["a"]] - v[s["b"]])
        flow = drop / s["r_ohm"]
        loss += flow * drop
        s.update(
            current_a=flow * amp,
            unit_current_a=flow,
            drop_v=drop * amp,
            power_w=flow * drop * amp**2,
            j_a_mm2=flow * amp / s["area_mm2"],
            from_v=float(v[s["a"]]) * amp,
            to_v=float(v[s["b"]]) * amp,
        )
        layer_totals[s["from_layer"]]["barrel_out_a"] += s["current_a"]
        layer_totals[s["to_layer"]]["barrel_out_a"] -= s["current_a"]
    # 对截面负坐标侧应用基尔霍夫定律。内部三角形通量抵消，只剩端子和孔壁。
    if "section" in cfg:
        axis = "xy".index(cfg["section"]["axis"])
        cut = cfg["section"]["mm"]
        for layer in layer_totals.values():
            layer["section_a"] = 0.0
        for port, sign in ((m.source, 1), (m.sink, -1)):
            if port.geometry.bounds[axis] < cut:
                layer_totals[port.spec["layer"]]["section_a"] += sign * amp
        for seg in barrels:
            if seg["center_mm"][axis] < cut:
                layer_totals[seg["from_layer"]]["section_a"] -= seg["current_a"]
                layer_totals[seg["to_layer"]]["section_a"] += seg["current_a"]
    energy = abs(loss + (m.series["ohm"] if m.series else 0) - v[feed]) / v[feed]
    if (
        not np.isfinite([imbalance, residual, energy]).all()
        or max(imbalance, residual, energy) > TOL
    ):
        raise DCError(
            "CONSERVATION",
            f"守恒超限，端口 {imbalance:.3e}、节点 {residual:.3e}、功率 {energy:.3e}",
        )
    sense = {
        key: float(np.average(v[ids].mean(axis=1), weights=area)) * amp
        for key, (ids, area) in probes.items()
    }
    stats = {
        "step_mm": h,
        "cells": cells,
        "vertices": node_count,
        "nodes": int(n),
        "matrix_nnz": int(mat.nnz),
        "r_ohm": float(v[source]),
        "drop_v": float(v[source]) * amp,
        "input_v": float(v[feed]) * amp,
        "source_a": float(out[feed]) * amp,
        "sink_a": float(out[sink]) * amp,
        "max_j_a_mm2": peak,
        "imbalance_per_a": imbalance,
        "max_kcl_per_a": residual,
        "power_relative_error": float(energy),
        "copper_power_w": loss * amp**2,
        "network_power_w": float(v[feed]) * amp**2,
        "barrel_power_w": sum(b["power_w"] for b in barrels),
        "layers": list(layer_totals.values()),
        "barrels": barrels,
        "probes_v": sense,
        "relative_change": None,
        "barrel_change_per_a": None,
    }
    if m.series:
        pos = stats["input_v"]
        neg = sense[m.series["sense_minus"]]
        indicated = (pos - neg) / m.series["ohm"]
        err = indicated - amp
        stats["sampling"] = {
            "positive_v": pos,
            "negative_v": neg,
            "measured_v": pos - neg,
            "indicated_a": indicated,
            "error_a": err,
            "absolute_error_a": abs(err),
            "relative_error": err / amp if amp else None,
        }
    return stats, {"step_mm": h, "patches": fields}


def solve_fem(board, cfg):
    m = make_model(board, cfg)
    levels = []
    fields = []
    for step in cfg["steps_mm"]:
        try:
            with np.errstate(over="raise", invalid="raise", divide="raise"):
                stats, field = solve_level(m, cfg, step)
        except DCError as exc:
            exc.detail["step_mm"] = step
            raise
        except (ArithmeticError, sh.GEOSException) as exc:
            raise DCError("NUMERIC", str(exc), step_mm=step) from exc
        if levels:
            old = levels[-1]
            stats["relative_change"] = abs(stats["r_ohm"] / old["r_ohm"] - 1)
            stats["barrel_change_per_a"] = max(
                (
                    abs(a["unit_current_a"] - b["unit_current_a"])
                    for a, b in zip(stats["barrels"], old["barrels"], strict=True)
                ),
                default=0,
            )
        levels.append(stats)
        logging.getLogger("kelvinscope.progress").info("网格 %s mm · %s 节点 · %s 单元", stats["step_mm"], stats["nodes"], stats["cells"])
        fields.append(field)
    refined = len(levels) >= 3 and all(
        b["cells"] > a["cells"] for a, b in pairwise(levels)
    )
    stable = (
        refined
        and max(levels[-1]["relative_change"], levels[-1]["barrel_change_per_a"])
        <= CHANGE_LIMIT
    )
    selected = {i["id"] for i in m.islands}
    return {
        "schema": "kelvinscope.fem.1",
        "version": __version__,
        "status": "stable" if stable else "review",
        "numpy": np.__version__,
        "scipy": scipy.__version__,
        "settings": cfg,
        "board": {
            k: board[k]
            for k in ("uuid", "name", "board", "edit_version", "source", "stack")
        },
        "diagnostics": board["diagnostics"],
        "model": {
            "method": "P1 planar FEM + segmented axial barrels",
            "source": m.source.spec,
            "sink": m.sink.spec,
            "series_shunt": m.series,
            "probes": {k: c.spec for k, c in m.probes.items()},
            "layers": list(m.layers.values()),
            "barrels": [
                {k: v for k, v in obj.items() if k != "rim"} for obj in m.barrels
            ],
            "islands": [
                {k: i[k] for k in ("id", "layer", "area_mm2", "members")}
                for i in m.islands
            ],
            "excluded_islands": [
                i["id"]
                for i in board["islands"]
                if i["net"] == cfg["net"] and i["id"] not in selected
            ],
        },
        "checks": {
            "kcl_and_energy_limit": TOL,
            "change_limit": CHANGE_LIMIT,
            "refined": refined,
            "stable": stable,
        },
        "levels": levels,
        "fields": fields,
    }
