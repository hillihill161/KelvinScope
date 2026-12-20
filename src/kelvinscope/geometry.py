"""绝对坐标、Y 向上；除缓存候选比例外，PCB 与封装记录均以 mil 输入。"""

import math
from dataclasses import dataclass

from shapely import (
    LineString,
    MultiPolygon,
    Point,
    Polygon,
    STRtree,
    box,
    prepare,
    union_all,
)
from shapely.affinity import rotate, scale, translate

from .parser import number

MIL = 0.0254
GRID = 1e-8
QUAD = 48
SAG = 0.00005


def positive(x):
    if number(x) <= 0:
        raise ValueError("长度或直径必须为正")
    return x


def xy(d, x, y):
    return (number(d[x]) * MIL, number(d[y]) * MIL)


def disk(r):
    return Point(0, 0).buffer(positive(r), quad_segs=QUAD)


def stroke(g, w):
    return g.buffer(positive(w) / 2, quad_segs=QUAD)


def rectangle(w, h, r=0):
    positive(w)
    positive(h)
    if not 0 <= r <= min(w, h) / 2:
        raise ValueError("圆角半径越界")
    a, b = w / 2 - r, h / 2 - r
    if not r:
        return box(-a, -b, a, b)
    if a == b == 0:
        return disk(r)
    base = LineString([(-a, -b), (a, b)]) if min(a, b) == 0 else box(-a, -b, a, b)
    return stroke(base, 2 * r)


def arc(a, b, degrees):
    """由弦与有符号圆心角求圆心，正向为逆时针。"""
    theta = math.radians(number(degrees))
    if not 0 < abs(theta) < math.tau or math.dist(a, b) < GRID:
        raise ValueError("退化圆弧")
    k = 0.5 / math.tan(theta / 2)
    u = (a[0] + b[0]) / 2 - k * (b[1] - a[1])
    v = (a[1] + b[1]) / 2 + k * (b[0] - a[0])
    r = math.dist(a, (u, v))
    t = math.atan2(a[1] - v, a[0] - u)
    step = min(math.pi / 90, math.sqrt(8 * SAG / r))
    n = math.ceil(abs(theta) / step)
    if n > 100000:
        raise ValueError("圆弧离散精度超限")
    return (
        [a]
        + [
            (u + r * math.cos(t + theta * i / n), v + r * math.sin(t + theta * i / n))
            for i in range(1, n)
        ]
        + [b]
    )


def cubic_points(controls):
    """用控制点到弦段的距离界限控制三次贝塞尔曲线离散误差。"""
    pending = [controls]
    points = [controls[0]]
    while pending:
        a, b, c, d = pending.pop()
        chord = LineString([a, d])
        if max(Point(b).distance(chord), Point(c).distance(chord)) <= SAG:
            points.append(d)
            continue
        if len(pending) + len(points) >= 100000:
            raise ValueError("贝塞尔曲线离散精度超限")

        def mid(p, q):
            return tuple((x + y) / 2 for x, y in zip(p, q))

        ab, bc, cd = mid(a, b), mid(b, c), mid(c, d)
        abc, bcd = mid(ab, bc), mid(bc, cd)
        center = mid(abc, bcd)
        pending.extend([(center, bcd, cd, d), (a, ab, abc, center)])
    return points


def teardrop(data):
    seq = data["path"]
    if not isinstance(seq, list) or not seq or seq[0] == "R":
        raise ValueError("泪滴需单个连续多边形路径，不支持矩形指令")
    return area(path(seq, bezier=True))


def path(seq, unit=MIL, *, bezier=False):
    """返回中心线，面积图元由 area 显式闭合。"""
    if not isinstance(seq, list) or not seq:
        raise ValueError("空路径")

    def q(i):
        return number(seq[i]) * unit

    def point(i):
        return (q(i), q(i + 1))

    if seq[0] == "CIRCLE" and len(seq) == 4:
        return translate(disk(q(3)), *point(1)).exterior
    if seq[0] == "R" and len(seq) == 7:
        w, h = q(3), q(4)
        g = rectangle(w, h, q(6))
        return translate(
            rotate(translate(g, w / 2, -h / 2), number(seq[5]), origin=(0, 0)),
            q(1),
            q(2),
        ).exterior
    pts = [point(0)]
    i = 2
    op = None
    while i < len(seq):
        if isinstance(seq[i], str):
            op = seq[i]
            i += 1
        if op == "L":
            pts.append(point(i))
            i += 2
        elif op in ("ARC", "CARC"):
            pts.extend(arc(pts[-1], point(i + 1), seq[i])[1:])
            i += 3
        elif op == "C" and bezier:
            controls = [pts[-1], point(i), point(i + 2), point(i + 4)]
            pts.extend(cubic_points(controls)[1:])
            i += 6
        else:
            raise ValueError(f"不支持的路径指令 {op!r}")
    if len(pts) < 2:
        raise ValueError("路径点不足")
    return LineString(pts)


def area(line, strict=False):
    coord = list(line.coords)
    if math.dist(coord[0], coord[-1]) < GRID:
        coord[-1] = coord[0]
    elif strict:
        raise ValueError("缓存轮廓未闭合")
    poly = Polygon(coord)
    if not poly.is_valid or poly.area <= 0:
        raise ValueError("无效或自交多边形")
    return poly


def fill_paths(paths):
    """封装里的单圆有时省去外层子路径数组。其他类型不猜测嵌套。"""
    if not isinstance(paths, list) or not paths:
        raise ValueError("缺少区域路径")
    if paths[0] == "CIRCLE":
        paths = [paths]
    for seq in paths:
        if not isinstance(seq, list) or not seq:
            raise ValueError("空路径或子路径格式错误")
        if seq[0] == "CIRCLE":
            if len(seq) != 4:
                raise ValueError("圆路径需圆心和半径")
            positive(seq[3])
    return paths


def rings(paths, parallel=False):
    paths = fill_paths(paths)
    polys = [area(path(p)) for p in paths]
    if parallel:
        return union_all(polys)
    if not all(polys[0].covers(p) for p in polys[1:]):
        raise ValueError("内孔超出轮廓")
    return polys[0].difference(union_all(polys[1:]))


def solid_fill(data):
    # 实测生成器把单圆作为含线宽的闪光输出，普通多边形按轮廓直接成面。
    paths = fill_paths(data["path"])
    if number(data.get("width", 0)) < 0:
        raise ValueError("负线宽")
    shapes = []
    for seq in paths:
        if seq[0] == "CIRCLE":
            width = number(data["width"])
            seq = [*seq[:3], number(seq[3]) + width / 2]
        shapes.append(area(path(seq)))
    return union_all(shapes)


def pad_shape(shape, *, relative_radius=False):
    t = shape.get("padType", shape.get("holeType"))
    if t == "POLYGON":
        return area(path(shape["path"], bezier=True))
    w = positive(shape["width"]) * MIL
    h = positive(shape["height"]) * MIL
    if t in ("ROUND", "ELLIPSE"):
        if t == "ROUND" and w != h:
            raise ValueError("圆孔直径矛盾")
        return scale(disk(1), w / 2, h / 2, origin=(0, 0))
    if t in ("OVAL", "SLOT"):
        return rectangle(w, h, min(w, h) / 2)
    if t in ("RECT", "ROUND_RECT"):
        if relative_radius and "radius" in shape:
            percent = number(shape["radius"])
            if not 0 <= percent <= 100:
                raise ValueError("焊盘圆角百分比越界")
            return rectangle(w, h, min(w, h) * (percent / 100) / 2)
        return rectangle(
            w, h, number(shape.get("radius", shape.get("cornerRadius", 0))) * MIL
        )
    raise ValueError(f"不支持的焊盘/钻孔 {t}")


@dataclass(frozen=True)
class Pose:
    x: float = 0
    y: float = 0
    degrees: float = 0
    bottom: bool = False

    def apply(self, g):
        if self.bottom:
            g = scale(g, 1, -1, origin=(0, 0))
        if self.degrees:
            g = rotate(g, self.degrees, origin=(0, 0))
        return translate(g, self.x, self.y)

    def layer(self, n):
        return 3 - n if self.bottom and n in (1, 2) else n

    def point(self, xy):
        return list(self.apply(Point(xy)).coords[0])


def copper_path(d, t):
    if t == "POLY":
        return path(d["path"])
    a = xy(d, "startX", "startY")
    b = xy(d, "endX", "endY")
    if t == "ARC":
        if d.get("arcType", "DOT") not in ("DOT", "CENT"):
            raise ValueError("圆弧模式未知")
        return LineString(arc(a, b, d["angle"]))
    return LineString([a, b])


def parity_body(shapes):
    """大批严格嵌套或分离的闭环按深度构面，相切等情况仍用原逐环检查。"""
    if len(shapes) >= 64:
        tree = STRtree(shapes)
        areas = [p.area for p in shapes]
        parents = {}
        depth = {}
        for i in sorted(range(len(shapes)), key=lambda j: -areas[j]):
            poly = shapes[i]
            prepare(poly)
            containers = []
            for j in tree.query(poly):
                if j not in depth:
                    continue
                other = shapes[j]
                if other.contains_properly(poly):
                    containers.append(j)
                elif other.intersects(poly):
                    break
            else:
                depth[i] = len(containers)
                if containers:
                    parent = min(containers, key=areas.__getitem__)
                    parents.setdefault(parent, []).append(poly.exterior)
                continue
            break
        else:
            result = MultiPolygon(
                [
                    Polygon(shapes[i].exterior, parents.get(i, []))
                    for i in depth
                    if depth[i] % 2 == 0
                ]
            )
            if result.is_valid:
                return result
    body = Polygon()
    for p in shapes:
        if body.boundary.crosses(p.boundary):
            raise ValueError("覆铜轮廓相交")
        body = body.symmetric_difference(p)
    return body


def pour(parent, cache, boundary, *, verified_unit=None, checks=None, candidates=None):
    """边界约束单位。内缩只允许使用外部复验过的单位，越界始终拒绝。"""
    if verified_unit is not None and verified_unit not in (1, 10):
        raise ValueError("未标定的覆铜单位")
    kind = parent["pourType"]
    if kind["pourType"] != "SOLID":
        raise ValueError("未验证网格覆铜")
    w = positive(kind["fineness"]) * MIL
    if not isinstance(cache, list) or not cache:
        raise ValueError("缺少有效 POURED，请在副本重铺并保存")
    options = []
    reasons = []
    for factor in (1, 10) if verified_unit is None else (verified_unit,):
        try:
            shapes = []
            traces = []
            lines = []
            for item in cache:
                if type(item["fill"]) != bool or not item["path"]:
                    raise ValueError("空或非法覆铜条目")
                for seq in item["path"]:
                    g = path(seq, MIL * factor)
                    if item["fill"]:
                        if item.get("strokeWidth", 0) != 0:
                            raise ValueError("未标定的实心缓存描边")
                        shapes.append(area(g, strict=True))
                        lines.append(stroke(g, w))
                    else:
                        traces.append(
                            stroke(g, positive(item["strokeWidth"]) * MIL * factor)
                        )
            if not shapes:
                raise ValueError("实心覆铜无填充面")
            # 对嵌套避让环按奇偶处理；轮廓不可相交。
            body = parity_body(shapes)
            metal = union_all([body, *lines, *traces])
            mismatch = max(abs(a - b) for a, b in zip(metal.bounds, boundary.bounds))
            inside = boundary.buffer(0.001).covers(metal)
            # 仅供 OPEN 归因。保留所有未越界的倍率，不能据此采信缓存。
            if inside and candidates is not None:
                candidates.append(metal)
            if checks is not None:
                checks.append(
                    {
                        "mil_per_unit": factor,
                        "inside": bool(inside),
                        "bounds_delta_mm": mismatch,
                    }
                )
            if not inside or (mismatch > 0.001 and verified_unit is None):
                cause = "越界" if not inside else "内缩，需同版重铺和制造层复验"
                raise ValueError(f"{cause}，包围盒最大偏差 {mismatch:.6g} mm")
            options.append(
                (
                    metal,
                    {
                        "mil_per_unit": factor,
                        "contours": len(shapes),
                        "strokes": len(traces),
                        "fineness_mm": w,
                        "bounds_delta_mm": mismatch,
                        "check": "同版重铺与制造层复验"
                        if verified_unit
                        else "边框与细度约束，未证明缓存时效",
                    },
                )
            )
        except (ValueError, ZeroDivisionError) as e:
            reasons.append(f"{factor} mil: {e}")
    if len(options) != 1:
        raise ValueError("无法唯一验证覆铜单位或轮廓。" + " / ".join(reasons))
    return options[0]
