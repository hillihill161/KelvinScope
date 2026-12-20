"""组装导纳拉普拉斯矩阵，并用独立的逐边电流累加检查 KCL 和能量。"""

import warnings
from dataclasses import dataclass

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from scipy.sparse.linalg import MatrixRankWarning, splu, spsolve

from .instrumentation import begin, count, end, factorize, stage, to_list
from .mesh import Grid, faces
from .model import DCError, Domain

TOL = 1e-8


@dataclass
class Solution:
    voltage: np.ndarray
    flux_x: np.ndarray
    flux_y: np.ndarray
    checks: dict


def assemble(grid: Grid, domain: Domain, sheet_s: float, shunts, *, reuse=False):
    """每个 (铜入口节点, Ω) 新增一个独立正端。无分流器时直接激励节点 0。"""
    assembly_started = begin("matrix_assembly")
    ex = faces(grid, domain, sheet_s, horizontal=True)
    ey = faces(grid, domain, sheet_s, horizontal=False)
    a, b, g = (
        np.concatenate([getattr(ex, k), getattr(ey, k)])
        for k in ("tail", "head", "conductance")
    )
    copper_edges = len(g)
    n = int(grid.nodes.max()) + 1
    feeds = np.array([0])
    if shunts:
        feeds = np.arange(n, n + len(shunts))
        n += len(shunts)
        a = np.append(a, feeds)
        b = np.append(b, [node for node, _ in shunts])
        g = np.append(g, [1 / r for _, r in shunts])
    if not np.isfinite(g).all() or np.any(g <= 0):
        raise DCError("CONDUCTANCE", "存在无效支路电导")
    matrix = coo_matrix(
        (np.r_[g, g, -g, -g], (np.r_[a, b, a, b], np.r_[a, b, b, a])), shape=(n, n)
    ).tocsr()
    if connected_components(matrix, directed=False, return_labels=False) != 1:
        raise DCError("MESH_OPEN", "离散网格存在断路或悬空节点")
    keep = np.arange(n) != 1
    reduced = matrix[keep][:, keep]
    end(assembly_started)
    count("matrix_rebuilds")
    count("matrix_nonzeros_total", int(matrix.nnz))
    try:
        factor = factorize(splu, reduced.tocsc()) if reuse else None
    except RuntimeError as e:
        raise DCError("SINGULAR", "网格矩阵分解失败") from e

    def solve(currents):
        # 每次工况重新构造完整右端，含带符号的公共回流。仅复用 LU 分解。
        rhs = np.zeros(n)
        rhs[feeds] = currents
        rhs[1] = -np.sum(currents)
        voltage = np.zeros(n)
        with warnings.catch_warnings():
            warnings.simplefilter("error", MatrixRankWarning)
            try:
                if reuse:
                    voltage[keep] = factor.solve(rhs[keep])
                else:
                    count("direct_factorization_calls")
                    count("direct_solve_calls")
                    with stage("linear_solve_combined"):
                        voltage[keep] = spsolve(reduced, rhs[keep])
            except (MatrixRankWarning, RuntimeError) as e:
                raise DCError(
                    "SINGULAR", "稀疏求解失败，请检查激励、连通性和网格"
                ) from e
        if not np.isfinite(voltage).all():
            raise DCError("NUMERIC", "节点电位非有限")
        dv = voltage[a] - voltage[b]
        flow = g * dv
        outgoing = np.bincount(a, weights=flow, minlength=n) - np.bincount(
            b, weights=flow, minlength=n
        )
        losses = flow * dv
        loss = float(np.sum(losses))
        power = float(voltage[feeds] @ rhs[feeds])
        scale = float(np.max(np.abs(rhs[feeds])))
        if scale and (power <= 0 or not np.isfinite(power)):
            raise DCError("NUMERIC", "非零激励的输入功率必须为有限正数")
        mismatch = abs(outgoing[feeds].sum() + outgoing[1])
        residual = np.max(np.abs(outgoing - rhs))
        # 全零右端必须得到零场。对消工况不能用净回流作分母。
        if not scale and np.any(voltage):
            raise DCError("CONSERVATION", "零激励出现非零电位")
        energy = abs(loss - power) / power if scale else 0.0
        metrics = [mismatch / (scale or 1), residual / (scale or 1), energy]
        if not np.isfinite(metrics).all() or max(metrics) > TOL:
            raise DCError(
                "CONSERVATION",
                f"守恒检查失败，端口 {metrics[0]:.3e}、KCL {metrics[1]:.3e}、功率 {energy:.3e}",
            )
        ix, iy = (np.zeros(e.face.shape) for e in (ex, ey))
        ix[ex.face] = flow[: len(ex.tail)]
        iy[ey.face] = flow[len(ex.tail) : copper_edges]
        return Solution(
            voltage,
            ix,
            iy.T,
            {
                "nodes": n,
                "branches": len(g),
                "matrix_nnz": int(matrix.nnz),
                "source_a": to_list(outgoing[feeds]),
                "sink_a": float(outgoing[1]),
                "imbalance_per_a": float(metrics[0]),
                "max_kcl_per_a": float(metrics[1]),
                "power_relative_error": energy,
                "input_power_w": power,
                "network_power_w": loss,
                "copper_power_w": float(losses[:copper_edges].sum()),
                "shunt_power_w": to_list(losses[copper_edges:]),
            },
        )

    return solve


def solve_network(grid: Grid, domain: Domain, sheet_s: float) -> Solution:
    """单路沿用 1 A 单位解和原有的输出字段。"""
    shunts = [(0, domain.series["ohm"])] if domain.series else []
    sol = assemble(grid, domain, sheet_s, shunts)([1.0])
    if sol.voltage[0] <= 0:
        raise DCError("NUMERIC", "等效铜阻非正")
    checks = sol.checks
    sol.checks = {
        **{
            k: checks[k]
            for k in (
                "nodes",
                "branches",
                "matrix_nnz",
                "imbalance_per_a",
                "max_kcl_per_a",
                "power_relative_error",
            )
        },
        "unit_source_a": checks["source_a"][0],
        "unit_sink_a": checks["sink_a"],
        "unit_loss_w": checks["network_power_w"],
    }
    return sol
