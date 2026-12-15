"""可选制造文件对照。限定已验证的毫米制 Gerber 与 Excellon 语法。"""

import re

import shapely as sh
from gerbonara import GerberFile

from .geometry import pour, rings


def require(ok, message):
    if not ok:
        raise ValueError(message)


def gerber(text):
    require(
        "%MOMM*%" in text and "%FSLAX45Y45*%" in text and "%LPC" not in text,
        "仅支持正片毫米 4:5 制造数据",
    )
    shapes = []
    for obj in GerberFile.from_string(text).objects:
        require(obj.polarity_dark, "不支持负片对象")
        if type(obj).__name__ == "Arc":
            pieces = obj.approximate(0.00002)
            line = sh.LineString([(l.x1, l.y1) for l in pieces] + [(obj.x2, obj.y2)])
            shapes.append(line.buffer(obj.aperture.diameter / 2, quad_segs=64))
            continue
        for p in obj.to_primitives():
            require(p.polarity_dark, "不支持负片宏")
            match type(p).__name__:
                case "Line":
                    geom = sh.LineString([(p.x1, p.y1), (p.x2, p.y2)]).buffer(
                        p.width / 2, quad_segs=64
                    )
                case "Circle":
                    geom = sh.Point(p.x, p.y).buffer(p.r, quad_segs=64)
                case "Rectangle":
                    geom = sh.box(
                        p.x - p.w / 2, p.y - p.h / 2, p.x + p.w / 2, p.y + p.h / 2
                    )
                    if p.rotation:
                        geom = sh.affinity.rotate(geom, p.rotation, use_radians=True)
                case "ArcPoly":
                    if any(p.arc_centers):
                        p = p.approximate_arcs(0.00002)
                    geom = sh.Polygon(p.outline).buffer(0)
                case _:
                    raise ValueError(type(p))
            shapes.append(geom)
    return sh.union_all(shapes)


def drills(text):
    rows = text.splitlines()
    require("METRIC,LZ,0000.00000" in rows, "钻孔单位未标定")
    tools = {}
    w = None
    paths = []
    for row in rows:
        if (
            not row
            or row.startswith(";")
            or row in ("M48", "METRIC,LZ,0000.00000", "%", "G05", "G90", "M30")
        ):
            continue
        if definition := re.fullmatch(r"(T\d+)C(\d+\.\d+)", row):
            name, diameter = definition.groups()
            require(name not in tools and float(diameter) > 0, "钻孔刀具重复或无效")
            tools[name] = float(diameter)
            continue
        if row in tools:
            w = tools[row]
            continue
        require(w is not None, "缺少有效钻孔刀具")
        pts = []
        for coord in row.split("G85"):
            m = re.fullmatch(r"X(-?\d+\.\d+)Y(-?\d+\.\d+)", coord)
            require(m, "未知钻孔格式")
            pts.append(tuple(map(float, m.groups())))
        require(len(pts) <= 2, "未知槽孔格式")
        path = sh.Point(pts[0]) if len(pts) == 1 else sh.LineString(pts)
        paths.append(path.buffer(w / 2, quad_segs=64))
    return paths


def compare(a, b):
    xor = a.symmetric_difference(b).area
    return {
        "parser_mm2": a.area,
        "gerber_mm2": b.area,
        "xor_mm2": xor,
        "xor_ratio": xor / b.area,
    }


def calibrate(rows, cache, text):
    # 每层独立比较两种编码。混合或歧义时不发凭据。
    require(
        text.count("G04 Copper Start*") == 1 and text.count("G04 Copper End*") == 1,
        "无法隔离 Copper 区段",
    )
    reference = gerber(text.split("G04 Copper End*")[0] + "M02*")
    require(reference.area > 0, "制造层没有参考覆铜")
    matches = []
    for unit in (1, 10):
        try:
            shapes = [
                pour(
                    r.data,
                    cache[r.id].data["pourFill"],
                    rings(r.data["path"]),
                    verified_unit=unit,
                )[0]
                for r in rows
            ]
        except ValueError:
            continue
        delta = compare(sh.union_all(shapes), reference)
        if delta["xor_ratio"] < 0.001 and all(
            g.difference(reference).area / g.area < 0.001 for g in shapes
        ):
            matches.append((unit, delta))
    require(len(matches) == 1, "无法用制造层唯一验证覆铜单位或轮廓")
    return matches[0]
