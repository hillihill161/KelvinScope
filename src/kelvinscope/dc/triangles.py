"""对原始折线域做边界恢复三角剖分，检查每一段约束和覆盖面积。"""

import numpy as np
import shapely as sh
from scipy.spatial import Delaunay, QhullError, cKDTree

from .instrumentation import begin, end, to_list
from .model import DCError

MAX_NODES = 181_000
EPS = 1e-8


def edge_keys(ids, n):
    return np.minimum(ids[:, 0], ids[:, 1]) * n + np.maximum(ids[:, 0], ids[:, 1])


def triangle_edges(t):
    return np.vstack((t[:, [0, 1]], t[:, [1, 2]], t[:, [2, 0]]))


def geometry_matrix(xy, tri):
    """每个三角形的面积 mm² 及线性形函数梯度 mm⁻¹。"""
    p = xy[tri]
    a = p[:, 1] - p[:, 0]
    b = p[:, 2] - p[:, 0]
    det = a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0]
    if np.any(det <= 1e-18):
        raise DCError("MESH_SHAPE", "存在退化三角形")
    delta = p[:, [1, 2, 0]] - p[:, [2, 0, 1]]
    gradients = np.stack([delta[:, :, 1], -delta[:, :, 0]], axis=2) / det[:, None, None]
    return det * 0.5, gradients


def triangulate(copper, contacts, h, limit=MAX_NODES, rims=()):
    triangulation_started = begin("triangulation")
    """网格内部由规则采样填充。边界、接触区和取样焊盘边都必须出现在三角网中。"""
    # 转回双精度，避免 GEOS 的固定精度模型把细分点再次吸附到相邻线段。
    copper = sh.set_precision(copper, 0)
    features = [copper.boundary]
    fine_contacts = []
    for c in contacts:
        g = sh.set_precision(c.geometry, 0)
        if "contact_mm" in c.spec:
            fine_contacts.append(g)
            if h <= EPS or g.length / h * 5 > limit:
                raise DCError("MESH_LIMIT", "接触区细分超限")
            features.append(sh.segmentize(g.boundary, h / 5))
        else:
            features.append(g if c.edge else g.boundary)
    lines = sh.union_all(features)
    x, y, u, v = copper.bounds
    if (
        h <= EPS
        or (u - x) * (v - y) / h**2 > MAX_NODES * 10
        or lines.length / h > limit * 3
    ):
        raise DCError("MESH_LIMIT", "网格预估超限，请增大 steps_mm")
    q, part = sh.get_coordinates(
        sh.get_parts(sh.segmentize(lines, h)), return_index=True
    )
    # 配对相邻点，不连接不同子线串。
    ends = np.stack([q[:-1], q[1:]], axis=1)[part[:-1] == part[1:]]
    xy, indices = np.unique(ends.reshape(-1, 2), axis=0, return_inverse=True)
    segments = indices.reshape(-1, 2)
    if np.any(segments[:, 0] == segments[:, 1]):
        raise DCError("MESH_SHAPE", "边界段退化")
    nx, ny = max(1, int(np.ceil((u - x) / h))), max(1, int(np.ceil((v - y) / h)))
    if nx * ny > MAX_NODES * 10:
        raise DCError("MESH_LIMIT", "三角网格外框预估超限",
                      requested_nodes_estimate=nx * ny, available_nodes=limit,
                      refinement="outer_grid")
    if len(xy) > limit:
        raise DCError("MESH_LIMIT", "三角网格边界或外框超限",
                      requested_nodes=len(xy), available_nodes=limit,
                      refinement="boundary")
    cx = x + (np.arange(nx) + 0.5) * (u - x) / nx
    cy = y + (np.arange(ny) + 0.5) * (v - y) / ny
    sh.prepare(copper)
    j, i = np.nonzero(sh.contains_xy(copper, cx[None, :], cy[:, None]))
    if len(i) > limit:
        raise DCError("MESH_LIMIT", "三角网格节点超限",
                      requested_nodes=len(i) + len(xy), available_nodes=limit,
                      refinement="interior")
    pts = np.stack([cx[i], cy[j]], axis=1)
    # 仅测到顶点的距离会漏掉恰落在长边内部的采样点（尤其是槽孔）。
    tree = sh.STRtree(sh.linestrings(ends))

    def separated(points, d):
        hit = tree.query(sh.points(points), predicate="dwithin", distance=d)[0]
        return np.delete(points, np.unique(hit), axis=0)

    if len(pts):
        pts = pts[cKDTree(xy).query(pts)[0] > 0.18 * h]
        pts = separated(pts, max(0.09 * h, EPS))
    # 分流接触区边缘两侧梯度不连续。外侧布置五圈等距的细网格，
    # 保留原始铜界、孔周与焊盘约束，不跨越绝缘区域。
    for g in fine_contacts:
        spacing = h / 5
        for k in range(1, 6):
            ring = g.buffer(k * spacing, join_style="mitre").exterior
            samples = sh.get_coordinates(sh.segmentize(ring, spacing))[:-1]
            samples = separated(
                samples[sh.contains_xy(copper, *samples.T)], 0.25 * spacing
            )
            if len(samples):
                samples = samples[cKDTree(pts).query(samples)[0] > 0.4 * spacing]
                pts = np.vstack([pts, samples])
                if len(pts) + len(xy) > limit:
                    raise DCError("MESH_LIMIT", "接触区加密后节点超限",
                                  requested_nodes=len(pts) + len(xy),
                                  available_nodes=limit, refinement="contact")
    lattice = cKDTree(pts)
    new_points = []
    total = len(pts) + len(xy)
    # 孔壁附近电位梯度较大。用递增的偏移环加密，远处仍按指定步长。
    for rim in rims:
        hole = sh.Polygon(rim)
        r = min(np.ptp(sh.get_coordinates(rim), axis=0)) * 0.5
        spacing = min(0.24 * h, 0.35 * r)
        offset = spacing
        while offset < h and spacing > EPS:
            ring = hole.buffer(offset).exterior
            count = max(12, int(np.ceil(ring.length / spacing)))
            if count > limit:
                raise DCError("MESH_LIMIT", "孔壁网格过密")
            samples = sh.get_coordinates(
                sh.line_interpolate_point(
                    ring, np.arange(count) / count, normalized=True
                )
            )
            samples = separated(
                samples[sh.contains_xy(copper, *samples.T)], 0.22 * spacing
            )
            if len(samples):
                samples = samples[lattice.query(samples)[0] > 0.38 * spacing]
                if new_points and len(samples):
                    previous = np.vstack(new_points)
                    x0, y0, x1, y1 = ring.bounds
                    nearby = previous[
                        (
                            (previous[:, 0] >= x0 - spacing)
                            & (previous[:, 0] <= x1 + spacing)
                            & (previous[:, 1] >= y0 - spacing)
                            & (previous[:, 1] <= y1 + spacing)
                        )
                    ]
                    if len(nearby):
                        samples = samples[
                            cKDTree(nearby).query(samples)[0] > 0.38 * spacing
                        ]
                if len(samples):
                    total += len(samples)
                    if total > limit:
                        raise DCError("MESH_LIMIT", "孔周加密后节点超限",
                                      requested_nodes=total, available_nodes=limit,
                                      refinement="via_rim")
                    new_points.append(samples)
            offset += spacing
            spacing *= 1.6
    xy = np.vstack([xy, pts, *new_points])
    # 逐次二分缺失的约束段，不能把 Delaunay 凸包误当成铜域。
    for _ in range(24):
        n = len(xy)
        if n > limit:
            raise DCError("MESH_LIMIT", "网格节点超限，增大步长或缩小所选网络",
                          requested_nodes=n, available_nodes=limit,
                          refinement="constraint")
        try:
            tri = Delaunay(xy - xy.mean(axis=0)).simplices.astype(np.int64)
        except QhullError as exc:
            raise DCError("MESH_SHAPE", "铜面无法三角化") from exc
        wanted = edge_keys(segments, n)
        missing = ~np.isin(wanted, edge_keys(triangle_edges(tri), n))
        if not missing.any():
            break
        pair = segments[missing]
        mid = xy[pair].mean(axis=1)
        if np.any(np.linalg.norm(xy[pair[:, 0]] - mid, axis=1) < 1e-10):
            raise DCError(
                "MESH_CONSTRAINT", "无法恢复极小边界段", xy_mm=to_list(mid[0])
            )
        extra = np.arange(n, n + len(mid))
        segments = np.vstack(
            [segments[~missing], np.c_[pair[:, 0], extra], np.c_[extra, pair[:, 1]]]
        )
        xy = np.vstack([xy, mid])
    else:
        raise DCError("MESH_CONSTRAINT", "约束边恢复未收敛")
    # 斜直线上的浮点插值点可能在凸包外形成共线伪单元。按坐标 ULP 检验高度，
    # 之后仍须恢复全部边界、约束和面积。绝不按固定面积阈值删除微小铜箔。
    p = xy[tri]
    a = p[:, 1] - p[:, 0]
    b = p[:, 2] - p[:, 0]
    height_bound = (
        32
        * np.spacing(np.abs(xy).max())
        * np.maximum(np.abs(a).max(axis=1), np.abs(b).max(axis=1))
    )
    tri = tri[
        (np.abs(a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0]) > height_bound)
        & sh.contains_xy(copper, *p.mean(axis=1).T)
    ]
    edges, count = np.unique(edge_keys(triangle_edges(tri), n), return_counts=True)
    if (
        not len(tri)
        or not np.isin(wanted, edges).all()
        or not np.isin(edges[count == 1], wanted).all()
        or np.any(count > 2)
    ):
        raise DCError("MESH_BOUNDARY", "网格丢失边界或内部约束")
    area, grad = geometry_matrix(xy, tri)
    if (
        not np.isclose(area.sum(), copper.area, rtol=1e-9, atol=1e-12)
        or len(np.unique(tri)) != n
    ):
        raise DCError("MESH_AREA", "网格面积或顶点覆盖与铜面不符")
    end(triangulation_started)
    return xy, tri, area, grad
