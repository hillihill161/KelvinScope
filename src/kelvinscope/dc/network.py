"""组装导纳拉普拉斯矩阵，并用独立的逐边电流累加检查 KCL 和能量。"""

import warnings
from dataclasses import dataclass

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from scipy.sparse.linalg import MatrixRankWarning, spsolve

from .mesh import Grid, faces
from .model import DCError, Domain

TOL = 1e-8


@dataclass
class Solution:
    voltage: np.ndarray
    flux_x: np.ndarray
    flux_y: np.ndarray
    checks: dict


def solve_network(grid: Grid, domain: Domain, sheet_s: float) -> Solution:
    """先从 1 A 激励求单位响应，实际电流可以是零或负值。节点 0 为铜入口，1 为地。"""
    ex = faces(grid, domain, sheet_s, horizontal=True)
    ey = faces(grid, domain, sheet_s, horizontal=False)
    a, b, g = (
        np.concatenate([getattr(ex, k), getattr(ey, k)])
        for k in ("tail", "head", "conductance")
    )
    n = int(grid.nodes.max()) + 1
    feed = 0
    if domain.series:
        feed = n
        n += 1
        a = np.append(a, feed)
        b = np.append(b, 0)
        g = np.append(g, 1 / domain.series["ohm"])
    if not np.isfinite(g).all() or np.any(g <= 0):
        raise DCError("CONDUCTANCE", "存在无效支路电导")
    matrix = coo_matrix(
        (np.r_[g, g, -g, -g], (np.r_[a, b, a, b], np.r_[a, b, b, a])), shape=(n, n)
    ).tocsr()
    if connected_components(matrix, directed=False, return_labels=False) != 1:
        raise DCError("MESH_OPEN", "离散网格存在断路或悬空节点")
    keep = np.arange(n) != 1
    rhs = np.zeros(n)
    rhs[feed] = 1.0
    rhs[1] = -1.0
    voltage = np.zeros(n)
    with warnings.catch_warnings():
        warnings.simplefilter("error", MatrixRankWarning)
        try:
            voltage[keep] = spsolve(matrix[keep][:, keep], rhs[keep])
        except (MatrixRankWarning, RuntimeError) as e:
            raise DCError("SINGULAR", "稀疏求解失败，请检查激励、连通性和网格") from e
    if not np.isfinite(voltage).all() or voltage[0] <= 0:
        raise DCError("NUMERIC", "节点电位非有限或等效铜阻非正")
    dv = voltage[a] - voltage[b]
    flow = g * dv
    outgoing = np.bincount(a, weights=flow, minlength=n) - np.bincount(
        b, weights=flow, minlength=n
    )
    loss = float(np.sum(flow * dv))
    mismatch = abs(outgoing[feed] + outgoing[1])
    residual = np.max(np.abs(outgoing - rhs))
    energy = abs(loss - voltage[feed]) / voltage[feed]
    if (
        not np.isfinite([mismatch, residual, energy]).all()
        or max(mismatch, residual, energy) > TOL
    ):
        raise DCError(
            "CONSERVATION",
            f"守恒检查失败，端口 {mismatch:.3e}、KCL {residual:.3e}、功率 {energy:.3e}",
        )
    # 面电流正方向为 +X / +Y，绝缘面及未建模的理想端子内部面置零。
    ix, iy = (np.zeros(e.face.shape) for e in (ex, ey))
    ix[ex.face] = flow[: len(ex.tail)]
    iy[ey.face] = flow[len(ex.tail) : len(ex.tail) + len(ey.tail)]
    return Solution(
        voltage,
        ix,
        iy.T,
        {
            "nodes": n,
            "branches": len(g),
            "matrix_nnz": int(matrix.nnz),
            "unit_source_a": float(outgoing[feed]),
            "unit_sink_a": float(outgoing[1]),
            "imbalance_per_a": float(mismatch),
            "max_kcl_per_a": float(residual),
            "power_relative_error": float(energy),
            "unit_loss_w": loss,
        },
    )
