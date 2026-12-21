"""Multi-excitation P1 DC sampling with a separate gauge per conductive component."""

import itertools
import logging

import numpy as np
import scipy
import shapely as sh
from scipy.sparse.csgraph import connected_components
from scipy.sparse.linalg import splu

from .. import __version__
from .adaptive import refine_to
from .attribution import decompose, probe_functionals
from .fem import conductance, mesh_contacts
from .instrumentation import begin, end, factorize, stage, to_list
from .model import DCError, scalar
from .network import TOL
from .sampling import build, keys
from .solve import CHANGE_LIMIT


def assemble(m, cfg, mesh, scale, *, for_refinement=False):
    patches, links, probes, ends, n = mesh
    channels = m.channels
    k = len(channels)
    # Sensitivity reuses only geometry. Reassemble every modified conductance.
    for p in patches:
        p.sheet_s = (
            m.layers[p.island["layer"]]["thickness_um"]
            * scale["copper"]
            * 1e-6
            / (cfg["rho_ohm_m"] * scale["rho"])
        )
    walls = []
    holes = {item["id"]: item for item in m.barrels}
    for x in links:
        item = holes[x["id"]]
        t = cfg["via_plating_um"] * 0.001
        u = t * scale["plating"]
        area = (item["area_mm2"] / t + np.pi * (u - t)) * u
        resistance = x["r_ohm"] * scale["span"] * scale["rho"] * item["area_mm2"] / area
        walls.append(
            dict(x, net=item["net"], area_mm2=float(area), r_ohm=float(resistance))
        )
    edges = [(x["a"], x["b"], x["r_ohm"]) for x in walls]
    shunts = [
        (ends[c["shunt"][0]], ends[c["shunt"][1]], c["ohm"] * scale["shunt"])
        for c in channels
    ]
    mat, i, j, g = conductance(patches, edges + shunts, n)
    count, labels = connected_components(mat, directed=False)
    grounds = {}
    excitation = np.zeros((n, k))
    for col, c in enumerate(channels):
        sink = ends[c["sink"]]
        group = int(labels[sink])
        grounds.setdefault(group, sink)
        for idx, w in c["sources"]:
            if labels[ends[idx]] != group:
                raise DCError("MESH_OPEN", "激励跨越断开的网格")
            excitation[ends[idx], col] += w * c["direction"]
        excitation[sink, col] -= c["direction"]
    if len(grounds) != count:
        raise DCError("MESH_OPEN", "存在无参考端的孤立网格")
    keep = np.ones(n, dtype=bool)
    keep[list(grounds.values())] = False
    try:
        solver = factorize(splu, mat[keep][:, keep].tocsc())
    except RuntimeError as e:
        raise DCError("SINGULAR", "分层方程奇异，请检查接触与端口") from e

    if for_refinement:
        load = np.column_stack((excitation, probe_functionals(n, probes, channels, shunts)))
        fields = np.zeros_like(load)
        fields[keep] = solver.solve(load[keep])
        if not np.isfinite(fields).all():
            raise DCError("NUMERIC", "加密用单位场或伴随场非有限")
        return fields

    def currents(v):
        flow = g * (v[i] - v[j])
        return np.bincount(i, weights=flow, minlength=n) - np.bincount(j, weights=flow, minlength=n)

    def correct(v, rhs):
        # Re-evaluate KCL from branch differences, avoiding cancellation of
        # the assembled diagonal against nearly equal neighbouring voltages.
        residual = rhs - currents(v)
        v[keep] += solver.solve(residual[keep])

    def solve(actual, store):
        rhs = excitation @ actual
        v = np.zeros(n)
        v[keep] = solver.solve(rhs[keep])
        if "adaptive_vertices" in cfg:
            correct(v, rhs)
        if not np.all(np.isfinite(v)):
            raise DCError("NUMERIC", "电位非有限")
        out = currents(v)
        base = float(np.abs(actual).max()) or 1.0
        kcl = float(abs(out - rhs).max() / base)
        imbalance = float(
            abs(np.bincount(labels[ends], weights=out[ends], minlength=count)).max()
            / base
        )
        if not np.any(actual) and np.any(v):
            raise DCError("NUMERIC", "零电流场不为零")
        fields = []
        plane = {layer: 0.0 for layer in m.layers}
        for p in patches:
            values = v[p.nodes]
            dv = values[p.tri]
            field = -np.einsum("ni,nij->nj", dv - dv[:, 0, None], p.grad)
            plane[p.island["layer"]] += float(
                p.sheet_s * np.sum(p.area * np.sum(field**2, axis=1))
            )
            if store:
                density = field * 0.001 / (cfg["rho_ohm_m"] * scale["rho"])
                field_started = begin("field_serialization")
                fields.append(
                    {"v": to_list(values), "j_a_mm2": to_list(density)}
                    if np.any(values)
                    else None
                )
                end(field_started)
        via = []
        for w in walls:
            drop = float(v[w["a"]] - v[w["b"]])
            current = drop / w["r_ohm"]
            via.append(
                {
                    "current_a": current,
                    "drop_v": drop,
                    "power_w": current * drop,
                    "j_a_mm2": current / w["area_mm2"],
                }
            )
        sense = {
            q: float(np.average(v[idx].mean(axis=1), weights=area))
            for q, (idx, area) in probes.items()
        }
        readings = []
        shunt_loss = 0.0
        for row, (c, (a, z, r)) in enumerate(zip(channels, shunts)):
            s = c["direction"]
            polarity = c["polarity"]
            amp = float(actual[row])
            measured_branch = float(s * (v[a] - v[z]) / r)
            if abs(measured_branch - amp) > TOL * base:
                raise DCError(
                    "BYPASS",
                    "分流器实流与支路激励不一致，检查旁路或回路",
                    channel=c["name"],
                )
            shunt_loss += measured_branch**2 * r
            vp, vn = sense[row, 1], sense[row, -1]
            p, n_ = (a, z) if polarity == 1 else (z, a)
            extra_p = float(vp - v[p])
            extra_n = float(v[n_] - vn)
            raw = vp - vn
            indicated = s * polarity * raw / r
            err = indicated - amp
            readings.append(
                {
                    "actual_a": amp,
                    "shunt_a": measured_branch,
                    "ideal_v": amp * r,
                    "ideal_raw_v": amp * r * s * polarity,
                    "plus_v": vp,
                    "minus_v": vn,
                    "shunt_plus_v": float(v[p]),
                    "shunt_minus_v": float(v[n_]),
                    "extra_plus_v": extra_p,
                    "extra_minus_v": extra_n,
                    "measured_v": raw,
                    "indicated_a": indicated,
                    "error_ma": err * 1000,
                    "absolute_error_ma": abs(err) * 1000,
                    "relative_error_pct": 100 * err / amp if amp else None,
                    "dominant": "IN+"
                    if abs(extra_p) > abs(extra_n)
                    else "IN−"
                    if abs(extra_n) > abs(extra_p)
                    else None,
                }
            )
        power = float(rhs @ v)
        barrel_loss = sum(w["power_w"] for w in via)
        loss = sum(plane.values()) + barrel_loss + shunt_loss
        if power <= 0 and np.any(actual):
            raise DCError("NUMERIC", "非零激励无正耗散")
        energy = abs(power - loss) / (power or 1.0)
        if (
            not np.isfinite([kcl, imbalance, energy]).all()
            or max(kcl, imbalance, energy) > TOL
        ):
            raise DCError(
                "CONSERVATION",
                f"守恒超限，端口 {imbalance:.3e}、节点 {kcl:.3e}、功率 {energy:.3e}",
            )
        checks = {
            "max_kcl_per_a": kcl,
            "imbalance_per_a": imbalance,
            "power_relative_error": energy,
            "input_w": power,
            "shunt_w": shunt_loss,
            "layer_w": plane,
            "barrel_w": barrel_loss,
            "electrode_a": to_list(out[ends]),
            "electrode_v": to_list(v[ends]),
        }
        solution = {
            "actual_a": to_list(actual),
            "indicated_a": [r["indicated_a"] for r in readings],
            "readings": readings,
            "checks": checks,
            "via": via,
        }
        if "external_return" in cfg:
            solution["external_balance_a"] = -sum(
                float(x) * c["direction"] for x, c in zip(actual, channels)
            )
        return solution, fields, v

    def attribute(potentials, matrix):
        if "adaptive_vertices" in cfg:
            with stage("error_attribution"):
                return decompose(mat, solver, keep, labels, patches, walls, shunts, probes,
                                 channels, potentials, matrix, correct=correct)
        with stage("error_attribution"):
            return decompose(mat, solver, keep, labels, patches, walls, shunts, probes,
                             channels, potentials, matrix)

    return solve, {
        "nodes": n,
        "matrix_nnz": mat.nnz,
        "reference_nodes": list(grounds.values()),
        "components": count,
        "groups": [int(labels[ends[c["sink"]]]) for c in channels],
        "electrode_nodes": ends,
        "barrels": walls,
    }, attribute


def responses(m, cfg, mesh, step, final=False, variation=None, *, capture=None):
    scale = {"shunt": 1.0, "copper": 1.0, "plating": 1.0, "span": 1.0, "rho": 1.0}
    if variation is not None:
        keys(variation, (), scale)
        for key, v in variation.items():
            scale[key] = scalar(v, key)
        for a, b in itertools.pairwise(m.layers.values()):
            if (b["z_mm"] - a["z_mm"]) * scale["span"] <= (
                a["thickness_um"] + b["thickness_um"]
            ) * scale["copper"] * 0.0005:
                raise DCError("STACK", "敏感性工况中铜层重叠")
    solve, info, attribute = assemble(m, cfg, mesh, scale)
    order = [c["name"] for c in m.channels]
    units, columns, potentials = [], [], []
    for x in np.eye(len(order)):
        unit, fields, voltage = solve(x, final)
        units.append(unit)
        columns.append(fields)
        if final or capture is not None:
            potentials.append(voltage)
    matrix = np.array([u["indicated_a"] for u in units]).T
    gains = matrix.diagonal() - 1
    coupling = [
        [None if i == j else float(x * 1000) for j, x in enumerate(row)]
        for i, row in enumerate(matrix)
    ]
    if variation is not None:
        return {
            "scale": scale,
            "matrix": to_list(matrix),
            "gain_error_pct": to_list(100 * gains),
            "coupling_ma_per_a": coupling,
        }
    cases = []
    for case in cfg["cases_a"]:
        logging.getLogger("kelvinscope.progress").info("联合求解 · %s A", case)
        currents = np.array([case[k] for k in order], float)
        direct, _, _ = solve(currents, False)
        pred = matrix @ currents
        diff = float(abs(pred - direct["indicated_a"]).max())
        if not np.isfinite(diff) or diff > TOL * float(abs(currents).max()):
            raise DCError("SUPERPOSITION", "直接解与矩阵预测不符")
        direct.update(predicted_a=to_list(pred), difference_a=diff)
        cases.append(direct)
    peaks = {
        key: max(sol["checks"][key] for sol in units + cases)
        for key in ("max_kcl_per_a", "imbalance_per_a", "power_relative_error")
    }
    patches = mesh[0]
    row = dict(
        step_mm=step,
        cells=sum(len(p.tri) for p in patches),
        vertices=sum(len(p.xy) for p in patches),
        matrix=to_list(matrix),
        units=units,
        cases=cases,
        gain_error_pct=to_list(100 * gains),
        coupling_ma_per_a=coupling,
        max_difference_a=max(c["difference_a"] for c in cases),
        relative_change=None,
        barrel_change_per_a=None,
        **peaks,
        **info,
    )
    postprocess_started = begin("field_postprocess")
    field = []
    if capture is not None:
        capture(patches, np.column_stack(potentials))
    if final:
        row["attribution"], contributions = attribute(potentials, matrix)
        field_started = begin("field_serialization")
        for idx, p in enumerate(patches):
            field.append(
                {
                    "layer": p.island["layer"],
                    "net": p.island["net"],
                    "island": p.island["id"],
                    "xy_mm": to_list(p.xy),
                    "triangles": to_list(p.tri),
                    "ideal_triangles": to_list(np.flatnonzero(p.ideal)),
                    "units": [col[idx] for col in columns],
                    "error_ma_per_a": contributions[idx],
                }
            )
        end(field_started)
    end(postprocess_started)
    return row, field


def convergence(old, row):
    gain = np.array(old["matrix"]) - np.eye(len(old["matrix"]))
    new = np.array(row["matrix"]) - np.eye(len(row["matrix"]))
    change = np.divide(
        abs(gain - new),
        np.maximum(abs(gain), TOL),
        where=np.maximum(abs(gain), abs(new)) > TOL,
        out=np.zeros_like(gain),
    )
    row["matrix_change"] = float(change.max())
    row["barrel_change_per_a"] = max(
        (
            abs(a["current_a"] - b["current_a"])
            for x, y in zip(old["units"], row["units"], strict=True)
            for a, b in zip(x["via"], y["via"], strict=True)
        ),
        default=0.0,
    )
    row["copper_change"] = max(
        abs(x["checks"]["input_w"] - y["checks"]["input_w"])
        / max(x["checks"]["input_w"] - x["checks"]["shunt_w"], 1e-30)
        for x, y in zip(old["units"], row["units"], strict=True)
    )
    row["relative_change"] = max(
        row["matrix_change"], row["barrel_change_per_a"], row["copper_change"]
    )


def refinement_fields(m, cfg, mesh):
    scale = {"shunt": 1.0, "copper": 1.0, "plating": 1.0, "span": 1.0, "rho": 1.0}
    return assemble(m, cfg, mesh, scale, for_refinement=True)


def solve_differential(board, cfg, *, capture=None):
    from .sampling_view import overview

    m = build(board, cfg)
    levels = []
    targets = cfg.get("adaptive_vertices", [])
    schedule = [(h, None) for h in cfg["steps_mm"]]
    schedule.extend((cfg["steps_mm"][-1], target) for target in targets)
    for index, (h, target) in enumerate(schedule):
        logging.getLogger("kelvinscope.progress").info("第 %d 档 · %s mm · %s",index+1,h,target or "背景网格")
        try:
            with np.errstate(over="raise", invalid="raise", divide="raise"):
                if target is None:
                    mesh = mesh_contacts(m, cfg, h, m.electrodes)
                else:
                    mesh, passes = refine_to(
                        m, cfg, mesh, h, target, refinement_fields,
                        prior_passes=sum(r.get("refinement_passes", 0) for r in levels),
                    )
                row, field = responses(
                    m, cfg, mesh, h,
                    final=capture is None and index == len(schedule) - 1,
                    capture=capture if index >= len(schedule) - 2 else None,
                )
                if target is not None:
                    row.update(adaptive_vertices=target, refinement_passes=passes)
                if levels:
                    convergence(levels[-1], row)
                if len(levels) >= 2:
                    span = dict(row)
                    convergence(levels[-2], span)
                    row["span_change"] = span["relative_change"]
                levels.append(row)
                logging.getLogger("kelvinscope.progress").info("网格 %s mm · %s 节点 · %s 单元", row["step_mm"], row["nodes"], row["cells"])
        except DCError as exc:
            exc.detail["step_mm"] = h
            if target is not None:
                exc.detail["target_vertices"] = target
            raise
        except (ArithmeticError, sh.GEOSException) as exc:
            raise DCError("NUMERIC", str(exc), step_mm=h) from exc
    with np.errstate(over="raise", invalid="raise", divide="raise"):
        try:
            variants = {
                label: responses(m, cfg, mesh, h, variation=v)
                for label, v in cfg.get("sensitivity", {}).items()
            }
        except ArithmeticError as exc:
            raise DCError("NUMERIC", str(exc), step_mm=h) from exc
    refined = len(levels) >= 3 and all(
        x["cells"] < y["cells"] for x, y in itertools.pairwise(levels)
    )
    stable = refined and levels[-1]["relative_change"] <= CHANGE_LIMIT
    if targets:
        stable = stable and max(levels[-1]["span_change"], levels[-2]["relative_change"]) <= CHANGE_LIMIT
    return {
        "schema": "kelvinscope.differential.1",
        "version": __version__,
        "settings": cfg,
        "board": {
            k: board[k]
            for k in (
                "name",
                "uuid",
                "board",
                "edit_version",
                "stack",
                "source",
                "counts",
                "size_mm",
            )
        },
        "diagnostics": board["diagnostics"],
        "numpy": np.__version__,
        "scipy": scipy.__version__,
        "status": "stable" if stable else "review",
        "order": [c["name"] for c in m.channels],
        "levels": levels,
        "field": field,
        "sensitivity": variants,
        "checks": {
            "stable": stable,
            "refined": refined,
            "span_change": levels[-1].get("span_change"),
            "span_required": bool(targets),
            "change_limit": CHANGE_LIMIT,
            "kcl_and_energy_limit": TOL,
        },
        "model": {
            "method": "P1 FEM + axial barrels + differential shunts",
            "channels": m.channels,
            "electrodes": [dict(e.spec, geometry=e.geometry) for e in m.electrodes],
            "links": [{k: v for k, v in x.items() if k != "rim"} for x in m.barrels],
            "corrections": m.corrections,
            "physical": {
                str(l["id"]): l["physical"]
                for l in board["layers"]
                if l["id"] in board["stack"]
            },
        },
        "view": overview(board, m),
    }
