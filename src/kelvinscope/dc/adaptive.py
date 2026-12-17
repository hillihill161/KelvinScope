"""Conforming P1 refinement driven by edge residuals of unit and probe fields."""

import numpy as np
import shapely as sh

from .fem import mesh_contacts
from .model import DCError
from .triangles import edge_keys, geometry_matrix, triangle_edges


def topology(tri, n):
    keys, inverse = np.unique(edge_keys(triangle_edges(tri), n), return_inverse=True)
    return np.column_stack(divmod(keys, n)), inverse.reshape(3, -1).T


def split(p, edges, ids, marked):
    """Each shared edge gets exactly one midpoint, also on contact boundaries."""
    if not marked.any():
        return p.xy, p.tri, p.area, p.grad
    t = p.tri
    xy = np.vstack((p.xy, p.xy[edges[marked]].mean(axis=1)))
    mid = np.full(len(edges), -1, dtype=np.int64)
    mid[marked] = np.arange(len(p.xy), len(xy))
    mids = mid[ids]
    counts = (mids >= 0).sum(axis=1)
    out = [t[counts == 0]]
    for k in range(3):
        order = [k, (k + 1) % 3, (k + 2) % 3]
        one = (counts == 1) & (mids[:, k] >= 0)
        a, b, c = t[one][:, order].T
        u = mids[one, k]
        out.extend([np.c_[a, u, c], np.c_[u, b, c]])
        two = (counts == 2) & (mids[:, order[2]] < 0)
        a, b, c = t[two][:, order].T
        u, v = mids[two][:, order[:2]].T
        out.append(np.c_[b, v, u])
        # Split the remaining quadrilateral across the shorter diagonal.
        short = np.linalg.norm(xy[a] - xy[v], axis=1) <= np.linalg.norm(xy[u] - xy[c], axis=1)
        out.extend([np.c_[a[short], u[short], v[short]], np.c_[a[short], v[short], c[short]],
                    np.c_[a[~short], u[~short], c[~short]], np.c_[u[~short], v[~short], c[~short]]])
    a, b, c = t[counts == 3].T
    u, v, w = mids[counts == 3].T
    out.extend([np.c_[a, u, w], np.c_[u, b, v], np.c_[w, v, c], np.c_[u, v, w]])
    tri = np.vstack(out)
    area, grad = geometry_matrix(xy, tri)
    if not np.isclose(area.sum(), p.island["geometry"].area, rtol=1e-9, atol=1e-12):
        raise DCError("MESH_AREA", "局部加密后铜面面积不符", island=p.island["id"])
    return xy, tri, area, grad


def indicators(p, model, fields):
    """Rank edges for all excitation / observation pairs, including off-diagonals.

    For the quadratic edge bubble 4*lambda_a*lambda_b the mean gradient is
    4/3*(grad_a+grad_b). Integrate its diagonal stiffness exactly. The score
    allocates vertices only, it never substitutes for an actual convergence test.
    """
    edges, ids = topology(p.tri, len(p.xy))
    k = len(model.channels)
    values = fields[p.nodes[p.tri]]
    grad = np.einsum("tni,tnj->tij", p.grad, values - values[:, :1])
    load = np.zeros((len(p.tri), k))
    for (i, side), probe in model.probes.items():
        if probe.island == p.island["id"]:
            c = model.channels[i]
            inside = sh.contains_xy(probe.geometry, *p.xy[p.tri].mean(axis=1).T)
            load[inside, i] += (side * c["direction"] * c["polarity"] / c["ohm"]
                                * p.area[inside] / (3 * p.area[inside].sum()))
    residual = np.zeros((len(edges), 2 * k))
    diagonal = np.zeros(len(edges))
    for a, b in ((0, 1), (1, 2), (2, 0)):
        ga, gb = p.grad[:, a], p.grad[:, b]
        flux = -4 / 3 * p.sheet_s * p.area[:, None] * np.einsum("ti,tij->tj", ga + gb, grad)
        flux[:, k:] += load
        np.add.at(residual, ids[:, a], flux)
        stiffness = 8 / 3 * p.sheet_s * p.area * (ga * ga + ga * gb + gb * gb).sum(axis=1)
        np.add.at(diagonal, ids[:, a], stiffness)
    score = abs(residual[:, :k]).max(axis=1) * abs(residual[:, k:]).max(axis=1) / diagonal
    score[p.nodes[edges[:, 0]] == p.nodes[edges[:, 1]]] = 0
    if not np.isfinite(score).all():
        raise DCError("NUMERIC", "局部网格残差非有限")
    return edges, ids, score


def pass_budget(count, remaining, available, iteration):
    """Grow the marked set as singular regions become resolved.

    Midpoint subdivision can only halve an edge once per solve. Spending the
    entire allowance in a few large batches under-resolves contact corners,
    especially for a dense seed. Recompute the dual weights after small early
    splits, then double the cap up to the normal bulk limit.
    """
    cap = min(14_000, 2_048 << min(iteration, 3))
    return min(remaining, cap, max(1, count // 3), available)


def refine_to(model, cfg, mesh, h, target, solve_fields, *, prior_passes=0):
    """Rebind electrodes, wall rims and probes after every conforming subdivision."""
    count = sum(len(p.xy) for p in mesh[0])
    if count >= target:
        raise DCError("MESH_STEP", "局部加密目标须大于起始网格顶点数",
                      initial_vertices=count, target_vertices=target)
    passes = 0
    while count < target:
        fields = solve_fields(model, cfg, mesh)
        patches = mesh[0]
        parts = [indicators(p, model, fields) for p in patches]
        scores = np.concatenate([s for _, _, s in parts])
        budget = pass_budget(count, target - count, np.count_nonzero(scores), prior_passes + passes)
        if not budget or passes >= 48:
            raise DCError("MESH_REVIEW", "可细分的有效边不足，无法达到目标",
                          vertices=count, target_vertices=target)
        # Resolve ties by island/edge order so the requested budget is exact.
        cut = np.partition(scores, -budget)[-budget]
        selected = scores > cut
        selected[np.flatnonzero(scores == cut)[:budget - selected.sum()]] = True
        refined = {}
        offset = 0
        for p, (edges, ids, _) in zip(patches, parts, strict=True):
            marked = selected[offset:offset + len(edges)]
            refined[p.island["id"]] = split(p, edges, ids, marked)
            offset += len(edges)
        mesh = mesh_contacts(model, cfg, h, model.electrodes, refined=refined)
        count = sum(len(p.xy) for p in mesh[0])
        passes += 1
    return mesh, passes
