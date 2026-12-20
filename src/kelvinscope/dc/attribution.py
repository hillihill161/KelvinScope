"""Reciprocal-field decomposition of signed sampling error on a fixed DC mesh."""

import numpy as np

from .instrumentation import to_list
from .model import DCError
from .network import TOL


def probe_functionals(n, probes, channels, shunts):
    """Nodal weights for each signed differential probe average."""
    k = len(channels)
    functionals = np.zeros((n, k))
    for row, (c, (_, _, r)) in enumerate(zip(channels, shunts, strict=True)):
        factor = c["direction"] * c["polarity"] / r
        for side in (1, -1):
            idx, area = probes[row, side]
            weights = np.repeat(area / (3 * area.sum()), 3)
            np.add.at(functionals[:, row], idx.ravel(), side * factor * weights)
    return functionals


def decompose(mat, solver, keep, labels, patches, walls, shunts, probes, channels,
              potentials, matrix, *, correct=None):
    """Sum signed element contributions after subtracting the ideal shunt drop."""
    n, k = mat.shape[0], len(channels)
    functionals = probe_functionals(n, probes, channels, shunts)
    for row, (c, (a, b, r)) in enumerate(zip(channels, shunts, strict=True)):
        factor = c["direction"] * c["polarity"] / r
        plus, minus = (a, b) if c["polarity"] == 1 else (b, a)
        functionals[plus, row] -= factor
        functionals[minus, row] += factor
    base = max(float(abs(functionals).max()), 1.0)
    if max(abs(np.bincount(labels, weights=q)).max() for q in functionals.T) > TOL * base:
        raise DCError("ATTRIBUTION", "误差泛函未在各导电分量内平衡")
    adjoint = np.zeros_like(functionals)
    adjoint[keep] = solver.solve(functionals[keep])
    if correct is not None:
        for v, rhs in zip(adjoint.T, functionals.T, strict=True):
            correct(v, rhs)
    residual = float(abs(mat @ adjoint - functionals).max() / base)
    if not np.isfinite(adjoint).all() or residual > TOL:
        raise DCError("ATTRIBUTION", "误差定位伴随解残差超限")
    volts = np.array(potentials).T
    expected = 1000 * (np.array(matrix) - np.eye(k))
    observed = 1000 * functionals.T @ volts
    grid = []
    regions = []
    for p in patches:
        ids = p.nodes[p.tri]
        v, z = volts[ids], adjoint[ids]
        gv = np.einsum("tni,tnj->tij", p.grad, v - v[:, :1])
        gz = np.einsum("tni,tnj->tij", p.grad, z - z[:, :1])
        values = 1000 * p.sheet_s * p.area[:, None, None] * np.einsum(
            "tir,tic->trc", gz, gv
        )
        grid.append(values.transpose(1, 2, 0))
        # Fixed board-axis 1 mm bins only aggregate existing elements. No
        # electrical contact, geometry or material is inferred from the bins.
        centers = p.xy[p.tri].mean(axis=1)
        bins, mapping = np.unique(np.floor(centers).astype(int), axis=0, return_inverse=True)
        for index, (x, y) in enumerate(bins):
            chosen = mapping == index
            regions.append({
                "kind": "copper", "layer": p.island["layer"],
                "net": p.island["net"], "island": p.island["id"],
                "center_mm": [float(x) + 0.5, float(y) + 0.5],
                "bin_mm": [int(x), int(y), int(x) + 1, int(y) + 1],
                "cells": int(chosen.sum()),
                "matrix_ma_per_a": to_list(values[chosen].sum(axis=0)),
            })
    copper = sum((v.sum(axis=2) for v in grid), start=np.zeros((k, k)))

    def resistors(items):
        return np.array([
            1000 * np.outer(adjoint[a] - adjoint[b], volts[a] - volts[b]) / r
            for a, b, r in items
        ]).reshape((-1, k, k))

    via = resistors([(w["a"], w["b"], w["r_ohm"]) for w in walls])
    shunt = resistors(shunts)
    total = copper + via.sum(axis=0) + shunt.sum(axis=0)
    reading_closure = float(abs(observed - expected).max())
    decomposition_closure = float(abs(total - observed).max())
    end_to_end_closure = float(abs(total - expected).max())
    closure = max(reading_closure, decomposition_closure, end_to_end_closure)
    if not np.isfinite(total).all() or closure > TOL * max(1, float(abs(expected).max())):
        raise DCError("ATTRIBUTION", "局部误差贡献之和与直接读数不一致",
                      closure_ma_per_a=closure, limit_ma_per_a=TOL * max(1, float(abs(expected).max())),
                      expected_ma_per_a=to_list(expected), observed_ma_per_a=to_list(observed),
                      decomposed_ma_per_a=to_list(total), end_to_end_closure_ma_per_a=end_to_end_closure)
    return {
        "method": "adjoint bilinear element decomposition",
        "bin_size_mm": 1,
        "expected_ma_per_a": to_list(expected),
        "reading_closure_ma_per_a": reading_closure,
        "decomposition_closure_ma_per_a": decomposition_closure,
        "end_to_end_closure_ma_per_a": end_to_end_closure,
        "copper_ma_per_a": to_list(copper),
        "barrel_ma_per_a": to_list(via.sum(axis=0)),
        "shunt_ma_per_a": to_list(shunt.sum(axis=0)),
        "total_ma_per_a": to_list(total),
        "closure_ma_per_a": closure,
        "limit_ma_per_a": TOL * max(1, float(abs(expected).max())),
        "adjoint_residual": residual,
        "regions": regions,
        "via_ma_per_a": to_list(via),
        "shunts_ma_per_a": to_list(shunt),
    }, [
        [[to_list(v) if np.any(v) else None for v in row] for row in patch]
        for patch in grid
    ]
