"""贴合正交边界的矩形控制体。每个内部面只装配一次，外边界默认绝缘。"""

import itertools
from dataclasses import dataclass
from math import ceil

import numpy as np
import shapely as sh

from .model import DCError, Domain

MAX_CELLS = 160_000


@dataclass
class Grid:
    x: np.ndarray
    y: np.ndarray
    nodes: np.ndarray
    probe_masks: dict[str, np.ndarray]

    @property
    def area(self):
        return np.outer(np.diff(self.y), np.diff(self.x))


@dataclass
class Branches:
    tail: np.ndarray
    head: np.ndarray
    conductance: np.ndarray
    face: np.ndarray


def axis(values, step):
    breaks = np.unique(values)
    chunks = []
    count = 0
    for a, b in itertools.pairwise(breaks):
        ratio = (float(b) - float(a)) / step
        if ratio > MAX_CELLS:
            raise DCError("MESH_LIMIT", "单轴网格过多，请增大步长")
        n = max(1, ceil(ratio - 1e-10))
        count += n
        if count > MAX_CELLS:
            raise DCError("MESH_LIMIT", "单轴网格超限")
        chunks.append(np.linspace(a, b, n, endpoint=False))
    return np.concatenate([*chunks, breaks[-1:]])


def discretize(domain: Domain, step: float) -> Grid:
    parts = [
        domain.copper,
        *(s.geometry for s in domain.terminals),
        *(s.geometry for s in domain.probes.values()),
    ]
    coords = []
    for geom in parts:
        # 仅去掉共线点，不近似斜边，保证每个格子的内部材料唯一。
        for line in (
            sh.get_parts(geom.boundary) if geom.geom_type == "Polygon" else [geom]
        ):
            p = sh.get_coordinates(line.simplify(0))
            if np.any(np.all(np.diff(p, axis=0) != 0, axis=1)):
                raise DCError(
                    "NON_ORTHOGONAL",
                    "当前网格仅支持与 XY 轴平行的直边，不能近似斜边、圆弧或孔壁",
                )
            coords.append(p)
    x, y = (axis(v, step) for v in np.concatenate(coords).T)
    nx, ny = len(x) - 1, len(y) - 1
    if nx * ny > MAX_CELLS:
        raise DCError(
            "MESH_LIMIT", f"外框含 {nx * ny} 格，超过 {MAX_CELLS} 格上限，请调大步长"
        )
    cx = (x[:-1] + x[1:])[None, :] * 0.5
    cy = (y[:-1] + y[1:])[:, None] * 0.5

    def mask(g):
        hit = sh.contains_xy(g, cx, cy)
        actual = np.diff(y) @ hit @ np.diff(x)
        if not hit.any() or not np.isclose(actual, g.area, rtol=1e-10, atol=1e-13):
            raise DCError("MESH_AREA", "离散面积与输入多边形不符")
        return hit

    inside = mask(domain.copper)
    nodes = np.full(inside.shape, -1, dtype=np.int64)
    for i, terminal in enumerate(domain.terminals):
        if not terminal.edge:
            electrode = mask(terminal.geometry)
            if (electrode & ~inside).any():
                raise DCError("PORT", "电极超出铜域")
            nodes[electrode] = i
    free = inside & (nodes < 0)
    if not free.any():
        raise DCError("EMPTY_DOMAIN", "没有可求解的有限电阻铜单元")
    nodes[free] = np.arange(free.sum()) + len(domain.terminals)
    return Grid(
        x, y, nodes, {name: mask(p.geometry) for name, p in domain.probes.items()}
    )


def faces(grid: Grid, domain: Domain, sheet_s: float, *, horizontal: bool) -> Branches:
    """沿正 X 或正 Y 定向。电极内部视为零电阻，因此只计相邻自由格的半格距离。"""
    x, y, n = (
        (grid.x, grid.y, grid.nodes) if horizontal else (grid.y, grid.x, grid.nodes.T)
    )
    left = np.pad(n, ((0, 0), (1, 0)), constant_values=-1)
    right = np.pad(n, ((0, 0), (0, 1)), constant_values=-1)
    for idx, contact in enumerate(domain.terminals):
        if not contact.edge:
            continue
        coords = sh.get_coordinates(contact.geometry)
        (x0, y0), (x1, y1) = coords if horizontal else coords[:, ::-1]
        if x0 != x1:
            continue
        col = int(np.searchsorted(x, x0))
        rows = (y[:-1] >= min(y0, y1)) & (y[1:] <= max(y0, y1))
        if not rows.any() or not np.all((left[rows, col] < 0) ^ (right[rows, col] < 0)):
            raise DCError("EDGE", "指定边缺少单侧相邻网格")
        for arr in (left, right):
            arr[rows & (arr[:, col] < 0), col] = idx
    active = (left >= 0) & (right >= 0) & (left != right)
    row, col = np.nonzero(active)
    a, b = left[active], right[active]
    width = np.diff(y)[row]
    dx = np.pad(np.diff(x), (1, 1))
    first_free = len(domain.terminals)
    distance = (dx[col] * (a >= first_free) + dx[col + 1] * (b >= first_free)) * 0.5
    if (distance <= 0).any():
        raise DCError("SHORT", "两理想端子间没有有限电阻")
    return Branches(a, b, sheet_s * width / distance, active)
